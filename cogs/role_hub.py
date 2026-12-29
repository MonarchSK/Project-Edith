"""Compact persistent self-role hub; all assignments are local, opt-in and permissionless."""
import discord
import config
from discord.ext import commands
from core.role_hub import NEON, GROUPS, catalog, safe_public_role, role_locks
from core.routing import dedicated_backup_guild, is_backup_channel

TITLE="EDITH · Role Nexus"

def nexus_embed(title=TITLE,description=None):
    if title == TITLE:
        embed = discord.Embed(title=title,description="**Customize your community identity.**\nPick a color, interests, pronouns or opt-in alerts. Staff-managed bump access is separate.",color=NEON)
        embed.set_image(url=config.COLOR_BANNER)
        return embed
    return discord.Embed(title=title,description=description,color=NEON)

def allowed_channel(guild,channel):
    return bool(guild and channel and not dedicated_backup_guild(guild.id)
                and not is_backup_channel(channel) and channel.guild.id==guild.id)

class RoleCategory(discord.ui.Select):
    def __init__(self,cog):
        super().__init__(placeholder="Select module",custom_id="edith:role-nexus:v1",
            options=[discord.SelectOption(label=label,value=group) for group,label in GROUPS.items()])
        self.cog=cog

    async def callback(self,interaction):
        group=self.values[0]
        if not allowed_channel(interaction.guild,interaction.channel):
            return await interaction.response.send_message("Unavailable here.",ephemeral=True)
        if not await self.cog.allowed_member(interaction.guild,interaction.user):
            return await interaction.response.send_message("Role Nexus is disabled or membership is incomplete.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        options=await self.cog.options(interaction.guild,interaction.user,group)
        if not options:
            return await interaction.followup.send("No safe roles available. Ask an administrator.",ephemeral=True)
        description="Choices are visible on your Discord profile." if group=="profile" else None
        await interaction.followup.send(embed=nexus_embed(GROUPS[group],description),
            view=RoleChoices(self.cog,interaction,group,options),ephemeral=True)

class NexusView(discord.ui.View):
    def __init__(self,cog):
        super().__init__(timeout=None)
        self.add_item(RoleCategory(cog))

class ChoicesSelect(discord.ui.Select):
    def __init__(self,cog,group,options):
        self.cog=cog; self.group=group
        single=group=="color"
        # A clear entry is explicit, including clients that cannot submit an empty selection.
        options.append(discord.SelectOption(label="Clear",value="__clear__"))
        if single:
            options.append(discord.SelectOption(label="Custom hex",value="__hex__"))
        super().__init__(placeholder="Choose color" if single else "Select roles",
            options=options,min_values=1,max_values=1 if single else len(options))

    async def callback(self,interaction):
        values=list(self.values)
        if values==["__hex__"] and self.group=="color":
            if not await self.cog.allowed_member(interaction.guild,interaction.user):
                return await interaction.response.send_message("Role Nexus is unavailable.",ephemeral=True)
            color=self.cog.bot.get_cog("ColorRoles")
            if color is None:
                return await interaction.response.send_message("Color studio unavailable.",ephemeral=True)
            from cogs.color_roles import HexColorModal
            return await interaction.response.send_modal(HexColorModal(color,hub=self.cog))
        if "__clear__" in values and len(values)>1:
            return await interaction.response.send_message("Select Clear by itself.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.cog.apply(interaction.guild,interaction.user,self.group,values)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

class RoleChoices(discord.ui.View):
    def __init__(self,cog,interaction,group,options):
        super().__init__(timeout=180)
        self.owner=interaction.user.id; self.guild_id=interaction.guild.id
        self.add_item(ChoicesSelect(cog,group,options))
    async def interaction_check(self,interaction):
        return bool(interaction.guild and interaction.user.id==self.owner and interaction.guild.id==self.guild_id
                    and allowed_channel(interaction.guild,interaction.channel))

class RoleHub(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.locks=role_locks(bot)
        self.view=NexusView(self)

    async def cog_load(self):
        self.bot.add_view(self.view)

    async def allowed_member(self,guild,member):
        if not guild or not isinstance(member,discord.Member) or member.bot or member.guild.id!=guild.id or member.pending or dedicated_backup_guild(guild.id):
            return False
        if not await self.bot.guild_settings.get(guild.id,"rolehub_enabled",False):
            return False
        if await self.bot.guild_settings.get(guild.id,"onboarding_mode","off")=="required":
            welcome=self.bot.get_cog("Welcome")
            # Preserve existing verified members; new members must have the actual Member role.
            role=await welcome.member_role(guild) if welcome else None
            if role is None or role not in member.roles:
                return False
        return True

    async def resolve(self,guild,group,key,roles,*,create=False):
        spec=catalog(group,guild).get(key)
        if spec is None:
            return None
        name,color=spec
        if group=="alerts" and key=="Chat Revive":
            selected=await self.bot.guild_settings.get(guild.id,"revive_role")
        else:
            selected=None
        if selected is not None:
            role=next((r for r in roles if r.id==selected),None)
            if role is None:
                return None
        else:
            matches=[r for r in roles if r.name.casefold()==name.casefold()]
            if len(matches)>1:
                return None
            role=matches[0] if matches else None
            if role is None and create:
                role=await guild.create_role(name=name,color=discord.Color(color),
                    permissions=discord.Permissions.none(),hoist=False,mentionable=False,
                    reason="EDITH Role Nexus user selection")
                roles.append(role)
        if group=="alerts" and key=="Chat Revive" and role and role.name.casefold() in {
                name.casefold() for category in ("color","hobbies","profile","alerts") for other_key,(name,_) in catalog(category,guild).items() if other_key!="Chat Revive"}:
            return None
        if role and not await safe_public_role(self.bot,guild,role,allow_revive=group=="alerts" and key=="Chat Revive"):
            return None
        return role

    async def options(self,guild,member,group):
        options=[]
        for key,(name,color) in catalog(group,guild).items():
            role=await self.resolve(guild,group,key,list(guild.roles))
            # Missing roles can be created when selected, except a broken explicit mapping.
            if role is None:
                matching=any(r.name.casefold()==name.casefold() for r in guild.roles)
                if matching or (key=="Chat Revive" and await self.bot.guild_settings.get(guild.id,"revive_role") is not None):
                    continue
            options.append(discord.SelectOption(label=key,value=key,
                default=bool(role and role in member.roles) if group!="color" else False))
        return options

    async def apply(self,guild,member,group,values):
        values=set(values)
        keys=set(catalog(group,guild))
        if not values or not values<=keys|{"__clear__"} or ("__clear__" in values and len(values)>1) or (group=="color" and len(values)!=1):
            return "Invalid selection."
        async with self.locks[guild.id]:
            try:
                member=await guild.fetch_member(member.id)
                if not await self.allowed_member(guild,member):
                    return "Role Nexus is unavailable."
                if not guild.me or not guild.me.guild_permissions.manage_roles:
                    return "EDITH needs Manage Roles."
                roles=await guild.fetch_roles()
                exempt_ids=set()
                if guild.me.guild_permissions.manage_guild:
                    exempt_ids={rid for rule in await guild.fetch_automod_rules() for rid in rule.exempt_role_ids}
                existing={}
                for key in keys:
                    role=await self.resolve(guild,group,key,roles)
                    if role and role.id not in exempt_ids:
                        existing[key]=role
                chosen=values-{"__clear__"}
                target=[]
                for key in chosen:
                    role=existing.get(key) or await self.resolve(guild,group,key,roles,create=True)
                    if not role or role.id in exempt_ids:
                        return "One role is unavailable or unsafe. No membership roles changed."
                    target.append(role)
                owned={r.id:r for r in member.roles}
                current={r.id:r for r in existing.values() if r.id in owned}
                if group=="color":
                    # Keep legacy custom-hex behavior compatible, never touch unsafe roles.
                    for role in member.roles:
                        if role.name.startswith("Custom #") and role.id not in exempt_ids and await safe_public_role(self.bot,guild,role):
                            current[role.id]=role
                want={r.id:r for r in target}
                add=[r for rid,r in want.items() if rid not in owned]
                remove=[r for rid,r in current.items() if rid not in want]
                # Recheck each role: a partial failure never deletes the role itself.
                for role in add+remove:
                    if not await safe_public_role(self.bot,guild,role,allow_revive=group=="alerts"):
                        return "Role permissions changed. Try again."
                if add:
                    await member.add_roles(*add,reason="EDITH Role Nexus selection")
                if remove:
                    await member.remove_roles(*remove,reason="EDITH Role Nexus selection")
                if group=="alerts" and "Chat Revive" in chosen and await self.bot.guild_settings.get(guild.id,"revive_role") is None:
                    selected=next((r for r in target if r.name.casefold() in ("chat revive","revive pings")),None)
                    if selected:
                        await self.bot.guild_settings.set(guild.id,"revive_role",selected.id)
                        self.dirty()
                managed=set(await self.bot.guild_settings.get(guild.id,"edith_role_ids",[]) or [])
                new_ids={r.id for r in target}-managed
                if new_ids:
                    await self.bot.guild_settings.set(guild.id,"edith_role_ids",sorted(managed|new_ids))
                    self.dirty()
                return "Roles updated."
            except discord.HTTPException:
                return "Role update incomplete. Check EDITH's role position and try again."

    def dirty(self):
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup:
            backup.mark_dirty(reason="Role Nexus configuration")

    async def refresh(self,guild,channel=None):
        if not await self.bot.guild_settings.get(guild.id,"rolehub_enabled",False):
            return False
        stored=await self.bot.guild_settings.get(guild.id,"rolehub_channel")
        channel=channel or guild.get_channel(stored or 0)
        if not isinstance(channel,discord.TextChannel) or not allowed_channel(guild,channel):
            return False
        if not channel.permissions_for(guild.me).send_messages or not channel.permissions_for(guild.me).embed_links:
            return False
        message_id=await self.bot.guild_settings.get(guild.id,"rolehub_message")
        if stored==channel.id and message_id:
            try:
                message=await channel.fetch_message(message_id)
                if message.author.id==self.bot.user.id:
                    await message.edit(embed=nexus_embed(),view=NexusView(self))
                    return True
            except discord.NotFound:
                pass
        message=await channel.send(embed=nexus_embed(),view=NexusView(self))
        await self.bot.guild_settings.set_many(guild.id,{"rolehub_channel":channel.id,"rolehub_message":message.id})
        self.dirty()
        return True

    @commands.hybrid_command(name="rolespanel",description="Administrator: enable or disable the compact role hub in an existing channel.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def rolespanel(self,ctx,mode:str="enable"):
        if not allowed_channel(ctx.guild,ctx.channel):
            return await ctx.send("Unavailable here.",ephemeral=True)
        if mode not in ("enable","disable"):
            return await ctx.send("Choose enable or disable.",ephemeral=True)
        if mode=="enable" and not isinstance(ctx.channel,discord.TextChannel):
            return await ctx.send("Choose an existing text channel.",ephemeral=True)
        await ctx.defer(ephemeral=True)
        async with self.locks[ctx.guild.id]:
            await self.bot.guild_settings.set(ctx.guild.id,"rolehub_enabled",mode=="enable")
            self.dirty()
            if mode=="disable":
                return await ctx.send("Role Nexus disabled. Existing roles kept.",ephemeral=True)
            try:
                ok=await self.refresh(ctx.guild,ctx.channel)
            except discord.HTTPException:
                ok=False
            await ctx.send("Role Nexus online." if ok else "Enabled, but could not post panel. Check channel permissions.",ephemeral=True)

    @commands.hybrid_command(name="roles",description="Open the compact role selection hub.")
    @commands.guild_only()
    async def roles(self,ctx):
        if not allowed_channel(ctx.guild,ctx.channel) or not await self.allowed_member(ctx.guild,ctx.author):
            return await ctx.send("Role Nexus is disabled or membership is incomplete.",ephemeral=True)
        await ctx.send(embed=nexus_embed(),view=NexusView(self),ephemeral=True)

async def setup(bot):
    await bot.add_cog(RoleHub(bot))
