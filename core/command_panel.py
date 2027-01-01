"""Persistent command navigator. Selection never executes or bypasses command checks."""
import discord
import config
from core.presentation import make_embed, panel_embed
from core.routing import guild_prefixes, dedicated_backup_guild, is_backup_channel

PANEL_TITLE = "EDITH // Command Matrix"

SECTIONS = {
    "Community": ("AFK", "Birthdays", "Confessions", "ColorRoles", "RoleHub", "Nicknames", "Welcome"),
    "Activity": ("Leveling", "Bumping", "Revive"),
    "Events": ("Giveaways", "Competitions", "Announcements"),
    "Voice & music": ("Music", "PrivateVC"),
    "Support & safety": ("Tickets", "Moderation", "AutoMod", "AuditLogs"),
    "AI & dashboard": ("AIAssistant", "WebDashboard"),
    "Server administration": ("ServerSettings", "SecuritySetup", "ServerAudit", "LayoutSetup", "DiscordMemoryBackup", "RoleManager", "PanelDispatch"),
}

def command_groups(bot):
    prefix = {c.name: c for c in bot.commands if not c.hidden}
    slash = {c.name: c for c in bot.tree.get_commands()}
    groups = {}
    seen = set()
    for label, cogs in SECTIONS.items():
        names = {name for name, c in prefix.items() if c.cog_name in cogs}
        names.update(name for name, c in slash.items()
                     if getattr(getattr(c, "binding", None), "qualified_name", None) in cogs)
        names -= seen
        if names:
            groups[label] = sorted(names)
            seen.update(names)
    rest = (set(prefix) | set(slash)) - seen
    if rest:
        groups["Other commands"] = sorted(rest)
    return groups, prefix, slash

def panel_pages(bot):
    groups, _, _ = command_groups(bot)
    pages = []
    for label, names in groups.items():
        for i in range(0, len(names), 12):
            page_label = f"{label} ({i//12+1})" if len(names)>12 else label
            pages.append((f"{label}:{i//12}", page_label, names[i:i+12]))
    return pages

async def panel_home(bot, guild):
    return panel_embed("commands", PANEL_TITLE,
        "**Your community control center.**\nBrowse commands by category or open a quick action below. Slash and prefix commands supported.")

def command_link(bot, name, prefix, slash, p):
    if name in slash:
        ids = getattr(bot, "slash_command_ids", {})
        return f"</{name}:{ids[name]}>" if name in ids else f"`/{name}`"
    return f"`{p}{name}`"

async def page_embed(bot, guild, key):
    _, prefix, slash = command_groups(bot)
    p = (await guild_prefixes(bot, guild))[0]
    page = next((page for page in panel_pages(bot) if page[0]==key), None)
    if not page:
        return make_embed("Command center", "This menu has changed. Reopen /panel.", tone="warning")
    links = [command_link(bot,name,prefix,slash,p) for name in page[2]]
    return make_embed(page[1], " · ".join(links), section="Command Matrix")

async def detail_embed(bot,guild,name):
    _,prefix,slash=command_groups(bot)
    p=(await guild_prefixes(bot,guild))[0]
    if name not in prefix and name not in slash:
        return make_embed("Command unavailable","Reopen /panel.",tone="warning")
    parts=[]
    if name in slash:
        parts.append(command_link(bot,name,prefix,slash,p))
    if name in prefix:
        signature=prefix[name].signature
        parts.append(f"`{p}{name}{' '+signature if signature else ''}`")
    desc=getattr(slash.get(name),"description",None) or getattr(prefix.get(name),"short_doc","")
    return make_embed(name, " · ".join(parts)[:500]+("\n"+desc[:200] if desc else ""), section="Command Matrix")

class CommandDetailSelect(discord.ui.Select):
    def __init__(self,bot,key):
        self.bot=bot
        names=next((names for page_key,_,names in panel_pages(bot) if key==page_key),[])
        super().__init__(placeholder="Command details",options=[discord.SelectOption(label=name,value=name) for name in names])
    async def callback(self,interaction):
        embed=await detail_embed(self.bot,interaction.guild,self.values[0])
        await interaction.response.edit_message(embed=embed,view=self.view,allowed_mentions=discord.AllowedMentions.none())

class CommandDetailView(discord.ui.View):
    def __init__(self,bot,key,interaction):
        super().__init__(timeout=180)
        self.bot, self.key = bot, key
        self.user_id=interaction.user.id
        self.guild_id=interaction.guild.id
        self.add_item(CommandDetailSelect(bot,key))
    async def interaction_check(self,interaction):
        return bool(interaction.guild and interaction.guild.id==self.guild_id
                    and interaction.user.id==self.user_id and not is_backup_channel(interaction.channel))

    @discord.ui.button(label="Back to category", style=discord.ButtonStyle.secondary, row=1)
    async def back(self, interaction, button):
        await interaction.response.edit_message(embed=await page_embed(self.bot, interaction.guild, self.key),
                                                view=self, allowed_mentions=discord.AllowedMentions.none())

class CategorySelect(discord.ui.Select):
    def __init__(self, bot):
        options = [discord.SelectOption(label=label, value=key, description=f"{len(names)} commands") for key,label,names in panel_pages(bot)]
        if len(options)>25:
            # Current command set fits. Do not create an invalid component if future cogs grow.
            options = options[:24] + [discord.SelectOption(label="Full command list", value="full")]
        super().__init__(placeholder="Select category", options=options,
                         custom_id="edith:command-panel:category:v1", row=0)
        self.bot = bot

    async def callback(self, interaction):
        if not interaction.guild or dedicated_backup_guild(interaction.guild.id) or is_backup_channel(interaction.channel):
            return await interaction.response.send_message("Command center is unavailable here.", ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        key=self.values[0]
        view=None
        if key=="full":
            groups, prefix, slash = command_groups(self.bot)
            embed=make_embed("All commands", "Open /panel for the interactive categories.", section="Command center")
            for label,names in groups.items():
                commands=" · ".join(f"/{name}" if name in slash else f".{name}" for name in names)
                for start in range(0,len(commands),1000):
                    embed.add_field(name=label,value=commands[start:start+1000],inline=False)
        else:
            embed=await page_embed(self.bot, interaction.guild, key)
            if any(k==key for k,_,_ in panel_pages(self.bot)):
                view=CommandDetailView(self.bot,key,interaction)
        kwargs={"view": view} if view is not None else {}
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **kwargs)

class CommandPanel(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot
        self.add_item(CategorySelect(bot))

    async def interaction_check(self, interaction):
        if not interaction.guild or dedicated_backup_guild(interaction.guild.id) or is_backup_channel(interaction.channel):
            await interaction.response.send_message("Command center is unavailable here.", ephemeral=True)
            return False
        return True

    async def on_error(self,interaction,error,item):
        from core.member_hub import interaction_failure
        await interaction_failure(interaction,error,label="Command Matrix")

    @discord.ui.button(label="My rank", emoji="📊", style=discord.ButtonStyle.primary,
                       custom_id="edith:command-panel:rank:v1", row=1)
    async def rank(self, interaction, button):
        from cogs.panel_dispatch import ActivityView
        await ActivityView(self.bot, "levels").show(interaction)

    @discord.ui.button(label="My roles", emoji="🎛️", style=discord.ButtonStyle.secondary,
                       custom_id="edith:command-panel:roles:v1", row=1)
    async def roles(self, interaction, button):
        from cogs.role_hub import allowed_channel, nexus_embed, NexusView
        cog = self.bot.get_cog("RoleHub")
        if not cog or not allowed_channel(interaction.guild, interaction.channel):
            return await interaction.response.send_message("Role Nexus is unavailable.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await cog.allowed_member(interaction.guild, interaction.user):
            return await interaction.followup.send("Role Nexus is disabled or membership is incomplete.", ephemeral=True)
        await interaction.followup.send(embed=nexus_embed(), view=NexusView(cog), ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Bump status", emoji="⏱️", style=discord.ButtonStyle.secondary,
                       custom_id="edith:command-panel:bump:v1", row=1)
    async def bump(self, interaction, button):
        from cogs.panel_dispatch import ActivityView
        await ActivityView(self.bot, "bump").show(interaction)
