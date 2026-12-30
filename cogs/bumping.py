import time
import re
import math
import asyncio
import discord
from core.presentation import make_embed, member_header, member_embed
from core.member_hud import hud_message
from discord import app_commands
from discord.ext import commands, tasks
import config
from core.routing import configured_channel
from core.bump_rewards import BUMP_COOLDOWN_SECONDS, BUMP_REWARD_XP, record_verified_bump
from cogs.leveling import BOOSTER_XP_MULTIPLIER, is_server_booster
from core.security import selected_role, manageable_role, safe_self_role, can_target, staff_map, private_security_log
from cogs.security_setup import channel_match

BUMP_PRE_REMINDER_SECONDS = 6300   # 1 Hour 45 Minutes (15 min warning)
DISBOARD_BOT_ID = 302050872383242240


class RetiredBumpView(discord.ui.View):
    """Only registered for pre-upgrade messages; never sent on new messages."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Bump Pings (staff managed)",style=discord.ButtonStyle.secondary,
                       custom_id="btn_toggle_bump_ping_role")
    async def retired_toggle(self,interaction:discord.Interaction,button:discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        # A legacy button can clean up its own EDITH message, never edit any roles.
        message=interaction.message
        if interaction.guild and message and interaction.client.user and message.author.id==interaction.client.user.id:
            try:
                await message.edit(view=None)
            except discord.HTTPException:
                pass
        await interaction.followup.send("Bump Pings is managed by server staff. Members cannot change it through EDITH.",ephemeral=True)


# Confirm only a positive result from the known bot, never a member's text or a cooldown response.
SUCCESS = re.compile(r"^\s*(?:\*\*|__)?bump done\s*!",re.IGNORECASE)


def disboard_success(message):
    return bool(message.guild and message.author.bot and message.author.id == DISBOARD_BOT_ID
        and message.webhook_id in (None, DISBOARD_BOT_ID)
        and any(SUCCESS.match(embed.description or "") or SUCCESS.match(embed.title or "")
                for embed in message.embeds))


def interaction_identity(message):
    metadata = getattr(message,"interaction_metadata",None)
    if metadata:
        if metadata.type != discord.InteractionType.application_command:
            return None,None
        return metadata.id,getattr(metadata.user,"id",None)
    # Older Discord messages may still expose the original command name.
    legacy = getattr(message,"interaction",None)
    if legacy and legacy.type == discord.InteractionType.application_command and legacy.name == "bump":
        return legacy.id,getattr(legacy.user,"id",None)
    return None,None


class Bumping(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.bump_lock = asyncio.Lock()
        self.bump_reminder_loop.start()

    async def cog_load(self):
        self.bot.add_view(RetiredBumpView())

    def cog_unload(self):
        self.bump_reminder_loop.cancel()

    async def get_bump_status(self, guild_id):
        async with self.bot.db.execute("""SELECT last_bump_timestamp,last_bumper_id,reminder_sent,
            last_channel_id,pre_reminder_sent FROM bump_status WHERE guild_id=?""",(guild_id,)) as cur:
            row=await cur.fetchone()
        return row or (0,0,1,0,1)

    async def member_stats(self,guild_id,user_id):
        async with self.bot.db.execute("""SELECT total,best_streak FROM disboard_bumper_stats
            WHERE guild_id=? AND user_id=?""",(guild_id,user_id)) as cur:
            stats=await cur.fetchone() or (0,0)
        async with self.bot.db.execute("""SELECT bumper_id,streak FROM disboard_bump_events
            WHERE guild_id=? ORDER BY timestamp DESC LIMIT 1""",(guild_id,)) as cur:
            last=await cur.fetchone()
        return stats[0],stats[1],last[1] if last and last[0]==user_id else 0

    async def status_embed(self,guild,member):
        last,bumper,_,_,_=await self.get_bump_status(guild.id)
        next_bump=last+BUMP_COOLDOWN_SECONDS
        if not last:
            timing="Waiting for the first confirmed DISBOARD bump."
        elif next_bump>int(time.time()):
            timing=f"Next estimated bump: <t:{next_bump}:R> (<t:{next_bump}:t>)"
        else:
            timing="Estimated bump window is open."
        total,best,streak=await self.member_stats(guild.id,member.id)
        embed=member_embed("Bump status",member,
            description=f"{timing}\nUse **DISBOARD's /bump** to promote the server.\n"
                f"Last recorded bumper: {f'<@{bumper}>' if bumper else 'Unknown'}",
            section="DISBOARD")
        embed.description += f"\n\n**Streak** {streak} · **Best** {best} · **Bumps** {total}"
        embed.set_footer(text="200 base XP per verified bump • Streak = consecutive server bumps by the same member")
        return embed

    @commands.command(name="bumpstatus",aliases=["bump"])
    @commands.guild_only()
    async def prefix_bump(self,ctx):
        await ctx.send(embed=await self.status_embed(ctx.guild,ctx.author),
            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="bumpstatus",description="Check DISBOARD cooldown, last bumper and your streak.")
    @app_commands.guild_only()
    async def slash_bump(self,interaction):
        await interaction.response.send_message(embed=await self.status_embed(interaction.guild,interaction.user),
            ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    async def change_bump_access(self,guild,actor,member,action):
        """Only a real Discord administrator may assign the configured access role."""
        if (not isinstance(actor,discord.Member) or actor.bot or actor.guild.id!=guild.id
                or not actor.guild_permissions.administrator):
            return "Only server administrators can manage bump access.",False
        action=action.strip().lower()
        if action not in ("grant","revoke"):
            return "Choose grant or revoke.",False
        permitted,reason=can_target(actor,member)
        if not permitted:
            return reason,False
        role=await selected_role(self.bot,guild,"bump_role",getattr(config,"BUMP_PING_ROLE_NAME","Bump Pings"))
        if not manageable_role(role,guild):
            return "The existing Bump Pings role is missing, ambiguous, managed, or above EDITH.",False
        if actor.id!=guild.owner_id and role>=actor.top_role:
            return "The role is at or above your highest role.",False
        mapping=await staff_map(self.bot,guild)
        if mapping and str(role.id) in mapping:
            return "The selected role is a staff role; select a dedicated Bump Pings role.",False
        if action=="revoke":
            if role not in member.roles:
                return "This member does not have the Bump Pings role.",False
            try:
                await member.remove_roles(role,reason=f"Bump access revoked by administrator {actor.id}")
            except discord.HTTPException:
                return "Discord rejected the role change. Check EDITH's permissions and hierarchy.",False
            return "Bump Pings removed. Other independent channel permissions are unchanged.",True

        channel=await configured_channel(self.bot,guild,"bump")
        if channel is None and await self.bot.guild_settings.get(guild.id,"bump") is None:
            channel=channel_match(guild,"bump","bump")
        if not channel:
            return "Configure the existing bump channel with /serverconfig bump first.",False
        # An assignment must not grant unrelated powers or access elsewhere.
        if not safe_self_role(role,guild,notification=True,allowed_channel_ids=[channel.id]):
            return ("Bump Pings has unsafe permissions. Remove elevated permissions such as Mention Everyone "
                    "and Create Invite, and preserve only the intended bump-channel access. No role was changed."),False
        role_overwrite=channel.overwrites_for(role)
        if role_overwrite.view_channel is not True or role_overwrite.send_messages is not True:
            return "Bump Pings must explicitly allow View Channel and Send Messages in the configured bump channel.",False
        member_overwrite=channel.overwrites_for(member)
        if any(getattr(member_overwrite,p) is False for p in ("view_channel","send_messages","use_application_commands")):
            return "A member-specific deny blocks bump access. Review it manually; no permissions were changed.",False
        if role in member.roles:
            return "This member already has the Bump Pings role.",False
        try:
            await member.add_roles(role,reason=f"Bump access granted by administrator {actor.id}")
        except discord.HTTPException:
            return "Discord rejected the role change. Check EDITH's permissions and hierarchy.",False
        return "Bump Pings assigned. The member can use the access and reminders granted by that role.",True

    @commands.hybrid_command(name="bumpaccess",description="Grant or revoke a member's staff-managed bump access.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def bumpaccess(self,ctx,member:discord.Member,action:str="grant"):
        """Administrator only: .bumpaccess @member [grant/revoke]"""
        if not ctx.guild:
            return
        await ctx.defer(ephemeral=True)
        async with self.bump_lock:
            message,changed=await self.change_bump_access(ctx.guild,ctx.author,member,action)
        if changed:
            await private_security_log(self.bot,ctx.guild,"Bump access changed",
                f"Action: {action.strip().lower()}\nAdministrator: {ctx.author.id}\nMember: {member.id}")
        await ctx.send(message,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    async def handle_confirmation(self,message):
        if not disboard_success(message) or not isinstance(message.channel,discord.TextChannel):
            return
        guild=message.guild
        interaction_id,member_id=interaction_identity(message)
        member=guild.get_member(member_id) if member_id else None
        if member_id and not member:
            try:
                member=await guild.fetch_member(member_id)
            except discord.HTTPException:
                pass
        if not isinstance(member,discord.Member) or member.bot or member.guild.id!=guild.id:
            member=None
        level_cog=self.bot.get_cog("Leveling")
        if not level_cog:
            # Startup is incomplete. Do not register a reward until the leveling system is ready.
            return
        amount=math.ceil(BUMP_REWARD_XP*BOOSTER_XP_MULTIPLIER) if member and is_server_booster(member) else BUMP_REWARD_XP
        timestamp=int(message.created_at.timestamp())
        async with self.bump_lock,level_cog.xp_lock:
            result=await asyncio.to_thread(record_verified_bump,self.bot.db_path,
                guild_id=guild.id,message_id=message.id,interaction_id=interaction_id,
                timestamp=timestamp,channel_id=message.channel.id,bumper_id=member.id if member else 0,
                display_name=member.display_name if member else "",reward=amount)
        if not result:
            return
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup and hasattr(backup,"mark_dirty"):
            backup.mark_dirty(reason="Verified DISBOARD bump")
        ready=timestamp+BUMP_COOLDOWN_SECONDS
        embed=member_embed("Bump verified",member,tone="success",section="DISBOARD",
            description=f"**Bumped by:** {member.mention if member else 'Unknown (Discord did not identify the bumper)'}")
        if member:
            embed.description += (f"\n**XP** +{result.xp:,} · **Streak** {result.streak} · "
                                  f"**Bumps** {result.total} · **Best** {result.best}")
        else:
            embed.add_field(name="XP reward",value="Not awarded — bumper could not be verified.",inline=False)
        embed.add_field(name="Next bump",value=f"<t:{ready}:R> (<t:{ready}:t>)",inline=False)
        embed.set_footer(text="EDITH • DISBOARD")
        try:
            payload = await hud_message(embed, member, message.channel, module="DISBOARD",
                headline="BUMP VERIFIED", metrics=(("XP reward", f"+{result.xp:,}"), ("Streak", str(result.streak)),
                ("Verified bumps", str(result.total))),
                alt=f"Bump verified for {member.display_name}. XP reward {result.xp}; current streak {result.streak}; total verified bumps {result.total}; personal best {result.best}.") if member else {"embed": embed}
            if "file" in payload:
                embed.description=f"**Personal best** {result.best} · **Next bump** <t:{ready}:R>"
                embed.clear_fields()
            await message.channel.send(**payload,allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
        if member and result.level>result.old_level:
            await level_cog.notify_level_up(member,result.old_level,result.level,message.channel)

    @commands.Cog.listener()
    async def on_message(self,message):
        await self.handle_confirmation(message)

    @commands.Cog.listener()
    async def on_message_edit(self,before,after):
        await self.handle_confirmation(after)

    async def send_due_reminder(self,guild,now):
        async with self.bump_lock:
            last,_,sent,last_channel,pre_sent=await self.get_bump_status(guild.id)
            if not last:
                return
            elapsed=now-last
            final=elapsed>=BUMP_COOLDOWN_SECONDS and not sent
            early=BUMP_PRE_REMINDER_SECONDS<=elapsed<BUMP_COOLDOWN_SECONDS and not pre_sent
            if not (final or early):
                return
            channel=await configured_channel(self.bot,guild,"bump")
            if not channel:
                # An explicit off/deleted mapping must not redirect notices elsewhere.
                mapping=await self.bot.guild_settings.get(guild.id,"bump")
                if mapping is not None:
                    return
                channel=guild.get_channel(last_channel)
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id:
                return
            role=await selected_role(self.bot,guild,"bump_role",getattr(config,"BUMP_PING_ROLE_NAME","Bump Pings"))
            if not role or role.is_default() or role.managed:
                role=None
            embed=make_embed("Bump ready" if final else "Bump reminder • 15 minutes",
                description=("Use **DISBOARD's /bump** now to earn 200 base XP."
                    if final else f"Next bump available <t:{last+BUMP_COOLDOWN_SECONDS}:R>."),
                tone="success" if final else "warning", section="DISBOARD")
            embed.set_footer(text="EDITH • DISBOARD")
            try:
                await channel.send(content=role.mention if role else None,embed=embed,
                    allowed_mentions=discord.AllowedMentions(roles=[role] if role else [],users=False,everyone=False))
            except discord.HTTPException:
                return  # Retry later; never mark a failed reminder as sent.
            column="reminder_sent" if final else "pre_reminder_sent"
            await self.bot.db.execute(f"""UPDATE bump_status SET {column}=1
                WHERE guild_id=? AND last_bump_timestamp=?""",(guild.id,last))
            await self.bot.db.commit()

    @tasks.loop(minutes=1)
    async def bump_reminder_loop(self):
        if not self.bot.db:
            return
        now=int(time.time())
        for guild in self.bot.guilds:
            try:
                await self.send_due_reminder(guild,now)
            except Exception as exc:
                print(f"[BUMP REMINDER] {guild.id}: {type(exc).__name__}")

    @bump_reminder_loop.before_loop
    async def before_bump_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Bumping(bot))
