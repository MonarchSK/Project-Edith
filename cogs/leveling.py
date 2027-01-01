import os
import re
import stat
import shutil
import time
import math
import random
import asyncio
import collections
import discord
from core.presentation import make_embed, styled_embed, member_header, member_embed
from core.member_hud import hud_message, weekly_hud_message
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timezone, timedelta
import imageio_ffmpeg
import config
from core.routing import configured_channel, is_command_message, dedicated_backup_guild, is_backup_channel
from core.security import safe_self_role,unique_named_role,allowed
from core.role_hub import safe_milestone_role
from core.progression import MAX_LEVEL, MILESTONE_ROLES, xp_for_level as calculate_xp_for_level, advance_level
from core.activity_stats import record_activity, member_activity, weekly_activity, prune_activity, utc_day

MSG_COOLDOWN_SECONDS = 60
MSG_XP_MIN = 15
MSG_XP_MAX = 25
VOICE_XP_PER_MINUTE = 10
BOOSTER_XP_MULTIPLIER = 1.5

DROP_CHANCE = 0.03
DROP_XP_MIN = 10
DROP_XP_MAX = 1000
DROP_TIMEOUT_SECONDS = 90
CLAIM_AUTODELETE_SECONDS = 10

EMOJI_SPAM_THRESHOLD = 4

CUSTOM_EMOJI_PATTERN = re.compile(r"<a?:\w+:(\d+)>")
UNICODE_EMOJI_PATTERN = re.compile(
    r"[\U0001F1E6-\U0001F1FF"
    r"\U0001F300-\U0001F3FA"
    r"\U0001F400-\U0001F5FF"
    r"\U0001F600-\U0001F64F"
    r"\U0001F680-\U0001F6FF"
    r"\U0001F700-\U0001F77F"
    r"\U0001F780-\U0001F7FF"
    r"\U0001F800-\U0001F8FF"
    r"\U0001F900-\U0001F9FF"
    r"\U0001FA00-\U0001FA6F"
    r"\U0001FA70-\U0001FAFF"
    r"\u2600-\u26FF"
    r"\u2700-\u27BF"
    r"\u231A-\u231B"
    r"\u23E9-\u23FA"
    r"\u25AA-\u25FE"
    r"\u2B50\u2B55]"
)


def has_emoji_spam(content: str, threshold: int = EMOJI_SPAM_THRESHOLD) -> bool:
    """Checks if any single custom emoji ID or Unicode emoji appears >= threshold times."""
    custom_ids = [f"custom_{eid}" for eid in CUSTOM_EMOJI_PATTERN.findall(content)]
    text_without_custom = CUSTOM_EMOJI_PATTERN.sub("", content)
    unicode_matches = UNICODE_EMOJI_PATTERN.findall(text_without_custom)

    counts = collections.Counter(custom_ids + unicode_matches)
    return any(count >= threshold for count in counts.values())


def is_mod_exempt(member: discord.Member) -> bool:
    if not isinstance(member, discord.Member):
        return False
    if member.guild_permissions.administrator or member.guild_permissions.ban_members or member.guild_permissions.moderate_members:
        return True
    director_role = getattr(config, "DIRECTOR_ROLE_NAME", "Director").lower()
    allowed_roles = {director_role, "authority", "admin", "administrator", "moderator", "mod", "head mod"}
    return any(r.name.lower() in allowed_roles for r in member.roles)


def resolve_ffmpeg_binary() -> str:
    try:
        binary_path = imageio_ffmpeg.get_ffmpeg_exe()
        if os.path.exists(binary_path):
            current_perms = os.stat(binary_path).st_mode
            os.chmod(binary_path, current_perms | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            return binary_path
    except Exception:
        pass
    return shutil.which("ffmpeg") or "ffmpeg"


FFMPEG_EXECUTABLE = resolve_ffmpeg_binary()


def get_progress_bar(current: int, target: int, length: int = 10) -> str:
    if target <= 0:
        return "▰" * length
    ratio = min(max(current / target, 0.0), 1.0)
    filled = int(ratio * length)
    empty = length - filled
    return f"{'▰' * filled}{'▱' * empty} {int(ratio * 100)}%"


def is_server_booster(member: discord.Member) -> bool:
    if not isinstance(member, discord.Member):
        return False
    return member.premium_since is not None


class XpDropClaimView(discord.ui.View):
    def __init__(self, cog, xp_amount: int):
        super().__init__(timeout=DROP_TIMEOUT_SECONDS)
        self.cog = cog
        self.xp_amount = xp_amount
        self.claimed = False
        self.message = None

    async def _auto_delete_after_delay(self, msg: discord.Message, delay: int = CLAIM_AUTODELETE_SECONDS):
        await asyncio.sleep(delay)
        try:
            if msg:
                await msg.delete()
        except Exception:
            pass

    @discord.ui.button(label="Claim XP Drop", style=discord.ButtonStyle.success, custom_id="btn_claim_xp_drop")
    async def claim_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.claimed:
            await interaction.response.send_message("❌ This XP Drop has already been claimed!", ephemeral=True)
            return

        self.claimed = True
        button.disabled = True
        button.label = f"Claimed by {interaction.user.display_name[:16]}"
        button.style = discord.ButtonStyle.secondary

        user = interaction.user
        awarded_xp = self.xp_amount
        if is_server_booster(user):
            awarded_xp = math.ceil(self.xp_amount * BOOSTER_XP_MULTIPLIER)

        await self.cog.add_xp(user, self.xp_amount, reason="Random XP Drop Claim", channel=interaction.channel)

        embed = styled_embed(
            title="🎁 XP Drop Claimed!",
            description=(
                f"**{user.mention}** reacted first and claimed **+{self.xp_amount} XP**!\n"
                + (f"🚀 *Booster 1.5x Multiplier applied: Received **+{awarded_xp} XP**!*\n" if is_server_booster(user) else "")
                + f"\n⏳ *This message will automatically disappear in {CLAIM_AUTODELETE_SECONDS} seconds.*"
            ),
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )
        member_header(embed, user, "Leveling", accent=True)
        embed.set_footer(text=f"Project-Edith • Purging in {CLAIM_AUTODELETE_SECONDS}s")

        await interaction.response.edit_message(embed=embed, view=self)

        target_msg = self.message or interaction.message
        asyncio.create_task(self._auto_delete_after_delay(target_msg, delay=CLAIM_AUTODELETE_SECONDS))

    async def on_timeout(self):
        if not self.claimed and self.message:
            for child in self.children:
                child.disabled = True
                child.label = "Expired"
            embed = styled_embed(
                title="📦 XP Drop Expired",
                description="Nobody claimed this supply drop in time.\n\n⏳ *Disappearing in 5 seconds.*",
                color=discord.Color.dark_grey()
            )
            try:
                await self.message.edit(embed=embed, view=self)
                asyncio.create_task(self._auto_delete_after_delay(self.message, delay=5))
            except Exception:
                pass


class Leveling(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.msg_cooldowns = {}
        self.xp_lock = asyncio.Lock()
        self.last_prune_day = None
        self.voice_xp_loop.start()
        self.weekly_report_loop.start()

    async def cog_load(self):
        if hasattr(self.bot, "db") and self.bot.db:
            await self.init_db()

    async def init_db(self):
        # Core migrations own schema creation.
        return

    def cog_unload(self):
        self.voice_xp_loop.cancel()
        self.weekly_report_loop.cancel()

    async def _play_voice_chime(self, member: discord.Member):
        if not member.voice or not member.voice.channel:
            return

        sound_path = getattr(config, "LEVEL_UP_SOUND_FILE", "assets/levelup.mp3")
        if not os.path.exists(sound_path):
            return

        vc_channel = member.voice.channel
        guild = member.guild
        voice_client = guild.voice_client

        if voice_client and (voice_client.is_playing() or voice_client.is_paused()):
            return

        music_cog = self.bot.get_cog("Music")
        if music_cog and guild.id in getattr(music_cog, "states", {}):
            state = music_cog.states[guild.id]
            if state.queue or state.current_song:
                return

        connected_specifically_for_chime = False
        try:
            if voice_client is None:
                voice_client = await vc_channel.connect(timeout=10.0, reconnect=False, self_deaf=True)
                connected_specifically_for_chime = True
            elif voice_client.channel != vc_channel:
                return

            if not voice_client.is_playing():
                source = discord.FFmpegPCMAudio(sound_path, executable=FFMPEG_EXECUTABLE)
                voice_client.play(source)

                timeout_counter = 0
                while voice_client.is_playing() and timeout_counter < 16:
                    await asyncio.sleep(0.5)
                    timeout_counter += 1

                if connected_specifically_for_chime:
                    await voice_client.disconnect(force=True)
        except Exception as e:
            print(f"[VOICE CHIME NOTICE] Could not play level up audio: {e}")
            if connected_specifically_for_chime and voice_client and voice_client.is_connected():
                try:
                    await voice_client.disconnect(force=True)
                except Exception:
                    pass

    async def _assign_milestone_roles(self, member: discord.Member, current_level: int) -> list[str]:
        awarded_role_names = []
        guild = member.guild

        for milestone_lvl, (role_name, role_color) in sorted(MILESTONE_ROLES.items()):
            if current_level >= milestone_lvl:
                role = unique_named_role(guild,role_name)
                if not role and any(r.name.casefold()==role_name.casefold() for r in guild.roles):
                    continue
                if not role:
                    try:
                        role = await guild.create_role(
                            name=role_name,
                            color=discord.Color(role_color),
                            reason=f"Automated Level {milestone_lvl} Milestone Role"
                        )
                    except discord.Forbidden:
                        continue

                if await safe_milestone_role(self.bot,guild,role) and role not in member.roles:
                    try:
                        await member.add_roles(role, reason=f"Level {milestone_lvl} milestone reached")
                        awarded_role_names.append(role.name)
                    except discord.Forbidden:
                        pass

        return awarded_role_names

    async def get_or_create_user(self, guild_id: int, user_id: int, username: str) -> dict:
        await self.bot.db.execute("""INSERT OR IGNORE INTO levels
            (guild_id,user_id,user_name,xp,level,messages_count,voice_minutes)
            VALUES (?,?,?,0,1,0,0)""", (guild_id,user_id,username))
        await self.bot.db.commit()
        async with self.bot.db.execute("""SELECT user_id,user_name,xp,level,messages_count,voice_minutes
            FROM levels WHERE guild_id=? AND user_id=?""", (guild_id,user_id)) as cursor:
            row = await cursor.fetchone()
        return dict(zip(("user_id","user_name","xp","level","messages_count","voice_minutes"),row))

    async def add_xp(self, user: discord.Member, amount: int, reason: str = "Activity", channel: discord.TextChannel = None):
        if user.bot or not isinstance(user, discord.Member):
            return

        final_xp = amount
        if is_server_booster(user):
            final_xp = math.ceil(amount * BOOSTER_XP_MULTIPLIER)

        async with self.xp_lock:
            data = await self.get_or_create_user(user.guild.id, user.id, user.display_name)
            if data["level"] >= MAX_LEVEL:
                return

            old_level = data["level"]
            current_level, new_xp = advance_level(old_level, data["xp"], final_xp)
            leveled_up = current_level > old_level

            await self.bot.db.execute("""
                UPDATE levels
                SET xp = ?, level = ?, user_name = ?
                WHERE guild_id = ? AND user_id = ?
            """, (new_xp, current_level, user.display_name, user.guild.id, user.id))
            await self.bot.db.commit()

        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty()

        if leveled_up:
            await self.notify_level_up(user, old_level, current_level, channel)

    async def notify_level_up(self, user, old_level, current_level, channel=None):
        if current_level > old_level:
            new_roles_awarded = await self._assign_milestone_roles(user, current_level)

            target_chan = await configured_channel(self.bot, user.guild, "announcements")
            if not target_chan and channel and channel.guild.id == user.guild.id:
                target_chan = channel

            if target_chan:
                embed = member_embed(
                    "Level unlocked", user,
                    description=f"Congratulations {user.mention}! You advanced from **Level {old_level}** to **Level {current_level} / {MAX_LEVEL}**!",
                    tone="success", section="Leveling",
                    timestamp=datetime.now(timezone.utc)
                )

                if is_server_booster(user):
                    embed.add_field(
                        name="Booster multiplier",
                        value="`1.5x XP Multiplier` applied to all activities!",
                        inline=False
                    )

                if new_roles_awarded:
                    roles_formatted = ", ".join([f"**{r}**" for r in new_roles_awarded])
                    embed.add_field(
                        name="Milestone unlocked",
                        value=f"You have been granted: {roles_formatted}",
                        inline=False
                    )

                if current_level == MAX_LEVEL:
                    embed.add_field(
                        name="Maximum level reached",
                        value=f"You have achieved the ultimate rank of Level {MAX_LEVEL}!",
                        inline=False
                    )

                member_header(embed, user, "Leveling", accent=True)
                embed.set_footer(text="EDITH • Leveling")

                ping_content = f"📢 Attention {user.mention}!"
                alert_role_name = getattr(config, "LEVEL_UP_PING_ROLE_NAME", None)
                if alert_role_name:
                    alert_role = unique_named_role(user.guild,alert_role_name)
                    if safe_self_role(alert_role,user.guild):
                        ping_content += f" | {alert_role.mention}"

                try:
                    await target_chan.send(
                        content=ping_content,
                        **await hud_message(embed, user, target_chan, module="PROGRESSION",
                            headline=f"LEVEL {current_level:02d} UNLOCKED",
                            metrics=(("Previous level", str(old_level)), ("Current level", f"{current_level}/{MAX_LEVEL}"))),
                        allowed_mentions=discord.AllowedMentions(roles=True, users=True)
                    )
                except Exception as e:
                    print(f"[LEVEL UP DISPATCH ERROR] {e}")

            asyncio.create_task(self._play_voice_chime(user))

    async def trigger_xp_drop(self, channel: discord.TextChannel, amount: int = None):
        drop_val = amount or random.randint(DROP_XP_MIN, DROP_XP_MAX)

        if drop_val >= 600:
            rarity = "🌟 LEGENDARY SUPPLY CRATE"
            color = discord.Color.gold()
        elif drop_val >= 250:
            rarity = "💎 RARE XP CACHE"
            color = discord.Color.purple()
        else:
            rarity = "📦 XP SUPPLY DROP"
            color = discord.Color.teal()

        embed = styled_embed(
            title=rarity,
            description=(
                f"A wild supply drop has appeared in chat!\n\n"
                f"• **Potential Reward:** **`+{drop_val} XP`**\n"
                f"• **Status:** Unclaimed\n"
                f"• **Instruction:** Click the button below first to claim it!\n"
                f"*(Disappears <t:{int(time.time()) + DROP_TIMEOUT_SECONDS}:R>)*"
            ),
            color=color,
            timestamp=datetime.now(timezone.utc)
        )
        embed.set_footer(text="Project-Edith • Random Supply Drops")

        view = XpDropClaimView(self, drop_val)
        msg = await channel.send(embed=embed, view=view)
        view.message = msg

    async def weekly_readout(self, guild, *, end=None):
        stats = await weekly_activity(self.bot.db, guild.id, end=end)
        stats["top_channels"]=self.visible_top_channels(guild,stats.pop("channels"))
        def leaderboard(rows, ix, suffix):
            return "\n".join(f"{i}. <@{r[0]}> · **{r[ix]:,} {suffix}**"
                              for i,r in enumerate(rows,1)) or "No recorded activity"
        embed = make_embed("EDITH // Weekly signal",
            f"**{stats['start']} – {stats['end']} UTC**\n"
            f"**{stats['active']:,}** active members · **{stats['messages']:,}** messages · "
            f"**{stats['voice_minutes']:,} min** voice\n"
            f"Activity history available since {stats['tracked_since']}.",
            section="Weekly activity", timestamp=datetime.now(timezone.utc))
        embed.add_field(name="Message leaders",value=leaderboard(stats["chat_top"],2,"msgs"),inline=True)
        embed.add_field(name="Voice leaders",value=leaderboard(stats["voice_top"],3,"min"),inline=True)
        chat,voice=stats["top_channels"]
        embed.add_field(name="Top visible channels",value=f"Chat: {discord.utils.escape_markdown(chat[0])} ({chat[1]:,} msgs)\nVoice: {discord.utils.escape_markdown(voice[0])} ({voice[1]:,} min)",inline=False)
        return embed,stats

    async def generate_weekly_report_embed(self, guild):
        return (await self.weekly_readout(guild))[0]

    async def weekly_message(self, guild, channel, *, end=None):
        embed,stats=await self.weekly_readout(guild,end=end)
        return await weekly_hud_message(embed,guild,channel,stats)

    @tasks.loop(hours=1)
    async def weekly_report_loop(self):
        now = datetime.now(timezone.utc)
        today=utc_day(now)
        if self.last_prune_day != today:
            try:
                await prune_activity(self.bot.db,day=today)
                self.last_prune_day=today
            except Exception as e:
                print(f"[ACTIVITY PRUNE ERROR] {e}")
        if now.weekday() == 6 and now.hour == 0:
            for guild in self.bot.guilds:
                if dedicated_backup_guild(guild.id):
                    continue
                channel = await configured_channel(self.bot, guild, "announcements")
                if channel:
                    # Seven completed UTC days; durable marker prevents repeated
                    # startup sends during the same scheduled reporting window.
                    end=today-timedelta(days=1)
                    if await self.bot.guild_settings.get(guild.id,"weekly_report_end") == end.isoformat():
                        continue
                    try:
                        await channel.send(**await self.weekly_message(guild,channel,end=end),
                                           allowed_mentions=discord.AllowedMentions.none())
                        await self.bot.guild_settings.set(guild.id,"weekly_report_end",end.isoformat())
                    except Exception as e:
                        print(f"[WEEKLY REPORT ERROR] Could not send report: {e}")

    @weekly_report_loop.before_loop
    async def before_weekly_report(self):
        await self.bot.wait_until_ready()

    @commands.command(name="weeklyreport", aliases=["levelreport", "weekly_report","weekly"])
    @commands.has_permissions(administrator=True)
    @commands.guild_only()
    async def prefix_weekly_report(self, ctx: commands.Context):
        await ctx.send(**await self.weekly_message(ctx.guild,ctx.channel),
                       allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="weekly_report", description="Show the last seven UTC days of recorded server activity.")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_weekly_report(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await interaction.followup.send(**await self.weekly_message(interaction.guild,interaction.channel),
                                        allowed_mentions=discord.AllowedMentions.none())

    async def log_activity(self, member, channel, kind, base_xp):
        amount=math.ceil(base_xp*BOOSTER_XP_MULTIPLIER) if is_server_booster(member) else base_xp
        await record_activity(self.bot.db,member.guild.id,member.id,member.display_name,
                              channel.id,kind,amount)
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup:
            backup.mark_dirty()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if (message.author.bot or not message.guild or dedicated_backup_guild(message.guild.id)
                or is_backup_channel(message.channel)):
            return

        if await is_command_message(self.bot, message):
            return

        if not await allowed(self.bot,message.author,"warn") and has_emoji_spam(message.content):
            return

        now = time.time()
        last_time = self.msg_cooldowns.get((message.guild.id, message.author.id), 0)
        if now - last_time < MSG_COOLDOWN_SECONDS:
            return

        self.msg_cooldowns[(message.guild.id, message.author.id)] = now
        base_xp = random.randint(MSG_XP_MIN, MSG_XP_MAX)

        await self.log_activity(message.author,message.channel,"message",base_xp)

        await self.add_xp(message.author, base_xp, reason="Message XP", channel=message.channel)

        if random.random() < DROP_CHANCE:
            asyncio.create_task(self.trigger_xp_drop(message.channel))

    @tasks.loop(minutes=1)
    async def voice_xp_loop(self):
        if not hasattr(self.bot, "db") or not self.bot.db:
            return

        for guild in self.bot.guilds:
            if dedicated_backup_guild(guild.id):
                continue
            for vc in guild.voice_channels:
                non_bot_members = [m for m in vc.members if not m.bot]
                if len(non_bot_members) < 2 or vc == guild.afk_channel:
                    continue

                for member in non_bot_members:
                    if not member.voice or member.voice.self_deaf or member.voice.deaf:
                        continue

                    await self.log_activity(member,vc,"voice",VOICE_XP_PER_MINUTE)

                    await self.add_xp(member, VOICE_XP_PER_MINUTE, reason="Voice Channel XP")

    @voice_xp_loop.before_loop
    async def before_voice_loop(self):
        await self.bot.wait_until_ready()

    async def _rank_readout(self, target: discord.Member, *, private=False):
        data = await self.get_or_create_user(target.guild.id, target.id, target.display_name)
        needed = calculate_xp_for_level(data["level"])
        ratio = 1.0 if data["level"] >= MAX_LEVEL else min(1.0, max(0.0, data["xp"] / max(1, needed)))
        bar = get_progress_bar(1, 1) if data["level"] >= MAX_LEVEL else get_progress_bar(data["xp"], needed)

        async with self.bot.db.execute("""SELECT COUNT(*),
            1+SUM(CASE WHEN level>? OR (level=? AND xp>?) OR
                (level=? AND xp=? AND user_id<?) THEN 1 ELSE 0 END)
            FROM levels WHERE guild_id=?""",
            (data["level"],data["level"],data["xp"],data["level"],data["xp"],target.id,target.guild.id)) as cursor:
            total,rank_pos=await cursor.fetchone()
        activity=await member_activity(self.bot.db,target.guild.id,target.id)
        # Public profiles must never reveal channel names restricted to some viewers.
        # Private own-profile requests may show channels the requester can still see.
        activity["top_channels"]=self.visible_top_channels(target.guild,activity.pop("channels"),viewer=target if private else None)
        activity["created"]=target.created_at.date().isoformat()
        activity["joined"]=target.joined_at.date().isoformat() if target.joined_at else "Unknown"
        activity["username"]=str(target.name)
        activity["guild"]=target.guild.name

        embed = member_embed(
            "Rank profile", target,
            section="Leveling",
            timestamp=datetime.now(timezone.utc)
        )
        upcoming = [lvl for lvl in sorted(MILESTONE_ROLES) if lvl > data["level"]]
        perk = MILESTONE_ROLES[upcoming[0]][0] if upcoming else "All milestones unlocked"
        boost = "1.5x" if is_server_booster(target) else "1.0x"
        details = dict(rank=rank_pos, total=total, level=data["level"], maximum=MAX_LEVEL,
                       xp=data["xp"], needed=needed, messages=data["messages_count"],
                       voice_minutes=data["voice_minutes"], multiplier=boost, next_role=perk, progress=ratio, activity=activity)
        # Compact readable fallback; Discord mobile stacks inline fields vertically.
        embed.description = (
            f"**LVL {data['level']} / {MAX_LEVEL}** · **Rank #{rank_pos:,} / {total:,}** · {boost} XP\n"
            f"**XP** {data['xp']:,} / {needed:,} · {int(ratio*100)}%\n"
            f"`{bar}`\n"
            f"**Messages** {data['messages_count']:,} · **Voice** {data['voice_minutes']:,} min\n"
            f"**Next milestone** {perk}\n"
            f"**Message rank** #{activity['message_rank']:,} · **Voice rank** #{activity['voice_rank']:,}\n"
            f"**Today** {activity['periods'][1][0]:,} msgs / {activity['periods'][1][1]:,} min\n"
            f"**7 days** {activity['periods'][7][0]:,} msgs / {activity['periods'][7][1]:,} min\n"
            f"**14 days** {activity['periods'][14][0]:,} msgs / {activity['periods'][14][1]:,} min\n"
            f"**Activity tracks** Chat LVL {activity['message_track']['level']} ({activity['message_track']['total_xp']:,} XP) · "
            f"Voice LVL {activity['voice_track']['level']} ({activity['voice_track']['total_xp']:,} XP)\n"
            f"**Top visible chat** {discord.utils.escape_markdown(activity['top_channels'][0][0])} ({activity['top_channels'][0][1]:,} msgs)\n"
            f"**Top visible voice** {discord.utils.escape_markdown(activity['top_channels'][1][0])} ({activity['top_channels'][1][1]:,} min)\n"
            f"**Created** {activity['created']} · **Joined** {activity['joined']}\n"
            f"Recorded since {activity['tracked_since']} (UTC)."
        )
        embed.set_footer(text="EDITH • Leveling")
        return embed, details

    @staticmethod
    def visible_top_channels(guild, rows, *, viewer=None):
        best=[]
        for ix in (1,2):
            chosen=("No visible activity",0)
            for row in sorted(rows,key=lambda r:(-r[ix],r[0])):
                if not row[ix]:
                    break
                ch=guild.get_channel(row[0])
                if not isinstance(ch,(discord.TextChannel,discord.VoiceChannel,discord.StageChannel)) or is_backup_channel(ch):
                    continue
                # Global visibility requires default access and no explicit view denies.
                # Private own-profile views can show current member-visible channels.
                public=ch.permissions_for(guild.default_role).view_channel and not any(
                    o.view_channel is False for o in ch.overwrites.values())
                if (ch.permissions_for(viewer).view_channel if viewer is not None else public):
                    chosen=(ch.name,row[ix])
                    break
            best.append(chosen)
        return best

    async def _build_rank_embed(self, target: discord.Member) -> discord.Embed:
        return (await self._rank_readout(target))[0]

    async def rank_message(self, target, channel, *, private=False):
        embed, details = await self._rank_readout(target,private=True) if private else await self._rank_readout(target)
        alt = (f"EDITH rank profile for {target.display_name}. Level {details['level']} of {details['maximum']}; "
               f"server rank {details['rank']} of {details['total']}; XP {details['xp']} of {details['needed']}, "
               f"{int(details['progress']*100)} percent; XP multiplier {details['multiplier']}; "
               f"messages {details['messages']}; voice time {details['voice_minutes']} minutes; "
               f"next milestone: {details['next_role']}.")
        a=details.get("activity")
        if a:
            alt += (f" Message rank #{a['message_rank']}; voice rank #{a['voice_rank']}. "
                    f"Today {a['periods'][1][0]} messages, {a['periods'][1][1]} voice min; "
                    f"7 days {a['periods'][7][0]} messages, {a['periods'][7][1]} voice min; "
                    f"14 days {a['periods'][14][0]} messages, {a['periods'][14][1]} voice min. "
                    f"Chat track level {a['message_track']['level']}, {a['message_track']['total_xp']} XP; "
                    f"voice track level {a['voice_track']['level']}, {a['voice_track']['total_xp']} XP. "
                    f"Top channels: {a['top_channels'][0][0]} ({a['top_channels'][0][1]} msgs), "
                    f"{a['top_channels'][1][0]} ({a['top_channels'][1][1]} min). "
                    f"Created {a['created']}; joined {a['joined']}. Tracking since {a['tracked_since']} UTC.")
        return await hud_message(embed, target, channel, module="PROGRESSION",
            headline=f"LEVEL {details['level']:02d}", rank_details=details, alt=alt, image_only=True)

    @commands.command(name="rank")
    async def rank_cmd(self, ctx: commands.Context, member: discord.Member = None):
        target = member or ctx.author
        await ctx.send(**await self.rank_message(target, ctx.channel),allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="rank", description="Check your rank, level, and XP progression.")
    @app_commands.describe(member="Member to inspect")
    async def slash_rank(self, interaction: discord.Interaction, member: discord.Member = None, private: bool = False):
        target = member or interaction.user
        await interaction.response.defer(ephemeral=private)
        await interaction.followup.send(**await self.rank_message(target, interaction.channel,
                                        private=private and target.id==interaction.user.id),ephemeral=private,allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="dropxp")
    @commands.has_permissions(administrator=True)
    async def manual_drop_cmd(self, ctx: commands.Context, amount: int = None):
        if amount and not (10 <= amount <= 1000):
            await ctx.send("❌ XP Drop amount must be between 10 and 1,000 XP.")
            return

        try:
            await ctx.message.delete()
        except Exception:
            pass

        await self.trigger_xp_drop(ctx.channel, amount)

    @app_commands.command(name="dropxp", description="Spawn a manual XP Drop supply crate.")
    @app_commands.describe(amount="Amount of XP in crate (10-1000)")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_drop_cmd(self, interaction: discord.Interaction, amount: int = None):
        if amount and not (10 <= amount <= 1000):
            await interaction.response.send_message("❌ Amount must be between 10 and 1,000 XP.", ephemeral=True)
            return

        await interaction.response.send_message("📦 Spawning supply crate in chat...", ephemeral=True)
        await self.trigger_xp_drop(interaction.channel, amount)

    @commands.command(name="setlevel")
    @commands.has_permissions(administrator=True)
    async def set_level_cmd(self, ctx: commands.Context, member: discord.Member, target_level: int):
        if not (1 <= target_level <= MAX_LEVEL):
            await ctx.send(f"❌ Level must be between 1 and {MAX_LEVEL}.")
            return

        async with self.xp_lock:
            await self.get_or_create_user(member.guild.id, member.id, member.display_name)
            await self.bot.db.execute("""
                UPDATE levels
                SET level = ?, xp = 0
                WHERE guild_id = ? AND user_id = ?
            """, (target_level, member.guild.id, member.id))
            await self.bot.db.commit()

        awarded = await self._assign_milestone_roles(member, target_level)
        msg = f"✅ Set {member.mention}'s rank to **Level {target_level}**."
        if awarded:
            msg += f" Assigned roles: {', '.join(awarded)}"
        await ctx.send(msg)

    @app_commands.command(name="setlevel", description="Manually set a member's level.")
    @app_commands.describe(member="Member to adjust", target_level=f"Target level (1-{MAX_LEVEL})")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_set_level(self, interaction: discord.Interaction, member: discord.Member, target_level: int):
        if not (1 <= target_level <= MAX_LEVEL):
            await interaction.response.send_message(f"❌ Level must be between 1 and {MAX_LEVEL}.", ephemeral=True)
            return

        async with self.xp_lock:
            await self.get_or_create_user(member.guild.id, member.id, member.display_name)
            await self.bot.db.execute("""
                UPDATE levels
                SET level = ?, xp = 0
                WHERE guild_id = ? AND user_id = ?
            """, (target_level, member.guild.id, member.id))
            await self.bot.db.commit()

        awarded = await self._assign_milestone_roles(member, target_level)
        msg = f"✅ Set {member.mention}'s rank to **Level {target_level}**."
        if awarded:
            msg += f" Assigned roles: {', '.join(awarded)}"
        await interaction.response.send_message(msg, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Leveling(bot))

