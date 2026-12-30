import os
import re
import asyncio
import collections
from core.presentation import styled_embed
import discord
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone, timedelta
from typing import Union
import config
from core.routing import configured_channel, private_log_channel
from core.security import allowed, can_target

MAX_PURGE_LIMIT = 100
CONFIRMATION_DELETE_DELAY = 5
EMOJI_SPAM_THRESHOLD = 4

# Captures (full_emoji_tag, emoji_id) so random emoji names with the same ID are grouped together
CUSTOM_EMOJI_PATTERN = re.compile(r"(<a?:\w+:(\d+)>)")

# Matches individual Unicode emojis (excluding skin-tone modifiers/variation selectors so 👍🏻 and 👍 count as the same emoji)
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


def find_repeated_emoji(content: str, threshold: int = EMOJI_SPAM_THRESHOLD) -> str | None:
    """
    Detects if the same emoji appears >= threshold times in a message.
    Groups custom Discord emojis by their unique numeric ID (ignoring random emoji names).
    """
    counts = collections.Counter()
    display_map = {}

    for full_tag, emoji_id in CUSTOM_EMOJI_PATTERN.findall(content):
        key = f"custom_{emoji_id}"
        counts[key] += 1
        display_map[key] = full_tag

    text_without_custom = CUSTOM_EMOJI_PATTERN.sub("", content)
    for uni_emoji in UNICODE_EMOJI_PATTERN.findall(text_without_custom):
        counts[uni_emoji] += 1
        display_map[uni_emoji] = uni_emoji

    for key, count in counts.items():
        if count >= threshold:
            return display_map[key]

    return None


def parse_time_duration(time_str: str) -> int:
    time_str = time_str.strip()
    if not time_str:
        return 0
    unit = time_str[-1].lower()
    try:
        val = int(time_str[:-1])
    except ValueError:
        return 0

    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    return val * multipliers.get(unit, 0)


class Moderation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        if hasattr(self.bot, "db") and self.bot.db:
            await self.init_db()

    async def init_db(self):
        await self.bot.db.execute("""
            CREATE TABLE IF NOT EXISTS warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                timestamp TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await self.bot.db.execute("""CREATE TABLE IF NOT EXISTS moderation_cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,
            actor_id INTEGER NOT NULL, target_id INTEGER, action TEXT NOT NULL,
            reason TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        await self.bot.db.execute("CREATE INDEX IF NOT EXISTS idx_mod_cases_guild ON moderation_cases(guild_id,id)")
        await self.bot.db.commit()

    async def log_mod_action(self, embed: discord.Embed, guild: discord.Guild, actor_id:int, action:str, target_id=None, reason=""):
        await self.bot.db.execute("INSERT INTO moderation_cases(guild_id,actor_id,target_id,action,reason) VALUES(?,?,?,?,?)",(guild.id,actor_id,target_id,action,str(reason)[:1000]))
        await self.bot.db.commit()
        try:
            channel = None
            if guild:
                for name in ["mod-logs", "audit-logs", "server-logs"]:
                    found = discord.utils.get(guild.text_channels, name=name)
                    if private_log_channel(found,guild):
                        channel = found
                        break

            if guild:
                channel = (await configured_channel(self.bot,guild,"audit")
                           or await configured_channel(self.bot,guild,"ticket_logs") or channel)

            if channel and isinstance(channel, discord.TextChannel):
                await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            print(f"[MOD LOG ERROR] Could not dispatch mod log: {e}")

    def can_moderate(self,actor,target):
        return can_target(actor,target)

    async def execute_purge(self, channel: discord.TextChannel, amount: int, target_member: discord.Member = None) -> int:
        deleted_count = 0
        scan_limit = min(amount * 5, 250) if target_member else amount

        def check_filter(msg: discord.Message) -> bool:
            nonlocal deleted_count
            if deleted_count >= amount:
                return False
            if target_member and msg.author.id != target_member.id:
                return False
            deleted_count += 1
            return True

        deleted_messages = await channel.purge(limit=scan_limit, check=check_filter, bulk=True)
        return len(deleted_messages)

    # --- Purge / Clear ---

    @commands.command(name="purge", aliases=["clear", "clean"])
    async def prefix_purge(self, ctx: commands.Context, amount: int, member: discord.Member = None):
        """Purge messages: .purge 20 [@user]"""
        if not await allowed(self.bot,ctx.author,"purge",ctx.channel):
            await ctx.send("Access denied for this action.",delete_after=5)
            return

        if not (1 <= amount <= MAX_PURGE_LIMIT):
            await ctx.send(f"❌ Enter an amount between `1` and `{MAX_PURGE_LIMIT}`.", delete_after=4)
            return

        try:
            await ctx.message.delete()
        except Exception:
            pass

        if member and member.id != ctx.author.id and not can_target(ctx.author,member)[0]:
            await ctx.send("Target is protected.",delete_after=5)
            return
        try:
            count = await self.execute_purge(ctx.channel, amount, member)
        except discord.HTTPException:
            await ctx.send("Purge was interrupted; some messages may have been deleted.",delete_after=5)
            return
        embed = styled_embed(
            member=member, section="Moderation",
            title="⚡ Messages Purged",
            description=f"Purged **{count}** messages from {ctx.channel.mention}." + (f" (Author: {member.mention})" if member else "") + f"\n\n⏳ *Self-destructing in {CONFIRMATION_DELETE_DELAY}s.*",
            color=discord.Color.teal(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.log_mod_action(embed,ctx.guild,ctx.author.id,"purge",member.id if member else None,f"Deleted {count} messages")
        msg = await ctx.send(embed=embed)
        await asyncio.sleep(CONFIRMATION_DELETE_DELAY)
        try:
            await msg.delete()
        except Exception:
            pass

    @app_commands.command(name="purge", description="Bulk delete messages with optional member filtering.")
    @app_commands.describe(amount="Number of messages to delete (1-100)", member="Filter deletions to a specific member")
    async def slash_purge(self, interaction: discord.Interaction, amount: int, member: discord.Member = None):
        if not await allowed(self.bot,interaction.user,"purge",interaction.channel):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        if not (1 <= amount <= MAX_PURGE_LIMIT):
            await interaction.response.send_message(f"❌ Enter an amount between `1` and `{MAX_PURGE_LIMIT}`.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        if member and member.id!=interaction.user.id and not can_target(interaction.user,member)[0]:
            await interaction.followup.send("Target is protected.",ephemeral=True)
            return
        try:
            count = await self.execute_purge(interaction.channel, amount, member)
        except discord.HTTPException:
            await interaction.followup.send("Purge was interrupted; some messages may have been deleted.",ephemeral=True)
            return
        embed = styled_embed(
            member=member, section="Moderation",
            title="⚡ Messages Purged",
            description=f"Purged **{count}** messages from {interaction.channel.mention}." + (f" (Author: {member.mention})" if member else ""),
            color=discord.Color.teal(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.log_mod_action(embed,interaction.guild,interaction.user.id,"purge",member.id if member else None,f"Deleted {count} messages")
        await interaction.followup.send(embed=embed, ephemeral=True)

    # --- Warnings Engine ---

    @commands.command(name="warn")
    async def prefix_warn(self, ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
        """Issue a warning: .warn @member breaking chat rules"""
        if not await allowed(self.bot,ctx.author,"warn"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return

        can_act, err_msg = self.can_moderate(ctx.author, member)
        if not can_act:
            await ctx.send(f"❌ {err_msg}", delete_after=6)
            return

        await self.init_db()
        await self.bot.db.execute("""
            INSERT INTO warnings (guild_id, user_id, moderator_id, reason, timestamp)
            VALUES (?, ?, ?, ?, ?)
        """, (ctx.guild.id, member.id, ctx.author.id, reason, datetime.now(timezone.utc).isoformat()))
        await self.bot.db.commit()

        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty(reason="User Warning Registered")

        async with self.bot.db.execute(
            "SELECT COUNT(*) FROM warnings WHERE guild_id = ? AND user_id = ?",
            (ctx.guild.id, member.id)
        ) as cur:
            warn_count = (await cur.fetchone())[0]

        try:
            await member.send(f"⚠️ You received an official warning in **{ctx.guild.name}**:\n**Reason:** {reason}\n**Total Warnings:** {warn_count}")
        except Exception:
            pass

        embed = styled_embed(
            member=member, section="Moderation",
            title="⚠️ Infraction Issued",
            description=f"{member.mention} was warned by {ctx.author.mention}.\n\n• **Reason:** {reason}\n• **Total Warnings:** `{warn_count}`",
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )
        await ctx.send(embed=embed)
        await self.log_mod_action(embed,ctx.guild,ctx.author.id,"warn",member.id,reason)

    @app_commands.command(name="warn", description="Issue an official warning to a server member.")
    @app_commands.describe(member="Member to warn", reason="Reason for infraction")
    async def slash_warn(self, interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
        if not await allowed(self.bot,interaction.user,"warn"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        can_act, err_msg = self.can_moderate(interaction.user, member)
        if not can_act:
            await interaction.response.send_message(f"❌ {err_msg}", ephemeral=True)
            return

        await self.init_db()
        await self.bot.db.execute("""
            INSERT INTO warnings (guild_id, user_id, moderator_id, reason, timestamp)
            VALUES (?, ?, ?, ?, ?)
        """, (interaction.guild_id, member.id, interaction.user.id, reason, datetime.now(timezone.utc).isoformat()))
        await self.bot.db.commit()

        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty(reason="User Warning Registered")

        async with self.bot.db.execute(
            "SELECT COUNT(*) FROM warnings WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, member.id)
        ) as cur:
            warn_count = (await cur.fetchone())[0]

        try:
            await member.send(f"⚠️ You received an official warning in **{interaction.guild.name}**:\n**Reason:** {reason}\n**Total Warnings:** {warn_count}")
        except Exception:
            pass

        embed = styled_embed(
            member=member, section="Moderation",
            title="⚠️ Infraction Issued",
            description=f"{member.mention} was warned by {interaction.user.mention}.\n\n• **Reason:** {reason}\n• **Total Warnings:** `{warn_count}`",
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )
        await interaction.response.send_message(embed=embed)
        await self.log_mod_action(embed,interaction.guild,interaction.user.id,"warn",member.id,reason)

    @commands.command(name="warnings", aliases=["warns"])
    async def prefix_warnings(self, ctx: commands.Context, member: discord.Member = None):
        """View infractions: .warnings [@member]"""
        if not ctx.guild:
            return
        target = member or ctx.author
        if target.guild.id!=ctx.author.guild.id or (target.id!=ctx.author.id and not await allowed(self.bot,ctx.author,"warnings")):
            await ctx.send("Only staff may inspect another member.",delete_after=5)
            return
        await self.init_db()
        async with self.bot.db.execute("""
            SELECT id, moderator_id, reason, timestamp FROM warnings
            WHERE guild_id = ? AND user_id = ?
            ORDER BY id DESC
        """, (ctx.guild.id, target.id)) as cur:
            rows = await cur.fetchall()

        if not rows:
            try:
                await ctx.author.send(f"{target.display_name} has no warnings.")
            except discord.HTTPException:
                await ctx.send("Enable DMs or use /warnings.",delete_after=5)
            return

        embed = styled_embed(
            member=target, section="Moderation",
            title=f"📋 Infraction History — {target.display_name}",
            color=discord.Color.orange(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        entries = []
        for wid, mod_id, reason, stamp in rows[:10]:
            try:
                epoch = int(datetime.fromisoformat(stamp).timestamp())
                time_display = f"<t:{epoch}:R>"
            except Exception:
                time_display = stamp
            entries.append(f"• **ID #{wid}** | Mod: <@{mod_id}> — `{reason}` ({time_display})")

        embed.description = f"Total Infractions: **{len(rows)}**\n\n" + "\n".join(entries)
        try:
            await ctx.author.send(embed=embed)
        except discord.HTTPException:
            await ctx.send("Enable DMs or use /warnings.",delete_after=5)

    @app_commands.command(name="warnings", description="Inspect a member's warning history.")
    @app_commands.describe(member="Member to inspect")
    async def slash_warnings(self, interaction: discord.Interaction, member: discord.Member = None):
        if not interaction.guild:
            return await interaction.response.send_message("Server only.",ephemeral=True)
        target = member or interaction.user
        if target.guild.id!=interaction.user.guild.id or (target.id!=interaction.user.id and not await allowed(self.bot,interaction.user,"warnings")):
            await interaction.response.send_message("Only staff may inspect another member.",ephemeral=True)
            return
        await self.init_db()
        async with self.bot.db.execute("""
            SELECT id, moderator_id, reason, timestamp FROM warnings
            WHERE guild_id = ? AND user_id = ?
            ORDER BY id DESC
        """, (interaction.guild_id, target.id)) as cur:
            rows = await cur.fetchall()

        if not rows:
            await interaction.response.send_message(f"✅ {target.mention} has a spotless record (0 warnings).", ephemeral=True)
            return

        embed = styled_embed(
            member=target, section="Moderation",
            title=f"📋 Infraction History — {target.display_name}",
            color=discord.Color.orange(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        entries = []
        for wid, mod_id, reason, stamp in rows[:10]:
            try:
                epoch = int(datetime.fromisoformat(stamp).timestamp())
                time_display = f"<t:{epoch}:R>"
            except Exception:
                time_display = stamp
            entries.append(f"• **ID #{wid}** | Mod: <@{mod_id}> — `{reason}` ({time_display})")

        embed.description = f"Total Infractions: **{len(rows)}**\n\n" + "\n".join(entries)
        await interaction.response.send_message(embed=embed,ephemeral=True)

    @commands.command(name="clearwarns")
    @commands.has_permissions(administrator=True)
    async def prefix_clearwarns(self, ctx: commands.Context, member: discord.Member):
        """Clear all infractions: .clearwarns @member"""
        if not await allowed(self.bot,ctx.author,"configure"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return
        can_act,err_msg=self.can_moderate(ctx.author,member)
        if not can_act:
            await ctx.send(err_msg,delete_after=5)
            return
        await self.init_db()
        await self.bot.db.execute("DELETE FROM warnings WHERE guild_id = ? AND user_id = ?", (ctx.guild.id, member.id))
        await self.bot.db.commit()

        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty(reason="Cleared User Warnings")

        embed = styled_embed(
            member=member, section="Moderation",
            title="🧹 Infractions Wiped",
            description=f"All recorded infractions for {member.mention} have been cleared by {ctx.author.mention}.",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        await ctx.send(embed=embed)
        await self.log_mod_action(embed,ctx.guild,ctx.author.id,"clearwarns",member.id,"Cleared warnings")

    @app_commands.command(name="clearwarns", description="Clear all recorded warnings for a member.")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_clearwarns(self, interaction: discord.Interaction, member: discord.Member):
        if not await allowed(self.bot,interaction.user,"configure"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        can_act,err_msg=self.can_moderate(interaction.user,member)
        if not can_act:
            await interaction.response.send_message(err_msg,ephemeral=True)
            return
        await self.init_db()
        await self.bot.db.execute("DELETE FROM warnings WHERE guild_id = ? AND user_id = ?", (interaction.guild_id, member.id))
        await self.bot.db.commit()

        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty(reason="Cleared User Warnings")

        embed = styled_embed(
            member=member, section="Moderation",
            title="🧹 Infractions Wiped",
            description=f"All recorded infractions for {member.mention} have been cleared by {interaction.user.mention}.",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        await interaction.response.send_message(embed=embed)
        await self.log_mod_action(embed,interaction.guild,interaction.user.id,"clearwarns",member.id,"Cleared warnings")

    # --- Timeout / Mute ---

    @commands.command(name="mute", aliases=["timeout"])
    async def prefix_mute(self, ctx: commands.Context, member: discord.Member, duration: str = "10m", *, reason: str = "Rule violation"):
        """Timeout member: .mute @user 30m [reason]"""
        if not await allowed(self.bot,ctx.author,"timeout"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return

        can_act, err_msg = self.can_moderate(ctx.author, member)
        if not can_act:
            await ctx.send(f"❌ {err_msg}", delete_after=6)
            return

        secs = parse_time_duration(duration)
        if secs <= 0 or secs > 2419200:
            await ctx.send("❌ Invalid duration. Use formats like `10m`, `2h`, `1d` (maximum is 28 days).", delete_after=5)
            return

        until = datetime.now(timezone.utc) + timedelta(seconds=secs)

        try:
            await member.send(f"🔇 You have been muted in **{ctx.guild.name}** for **{duration}**.\n**Reason:** {reason}")
        except Exception:
            pass

        try:
            await member.timeout(until, reason=f"By {ctx.author.name}: {reason}")
            embed = styled_embed(
                member=member, section="Moderation",
                title="🔇 Member Timed Out",
                description=f"{member.mention} has been silenced for **{duration}** (<t:{int(until.timestamp())}:R>).\n\n• **Reason:** {reason}\n• **Moderator:** {ctx.author.mention}",
                color=discord.Color.red(),
                timestamp=datetime.now(timezone.utc)
            )
            await ctx.send(embed=embed)
            await self.log_mod_action(embed,ctx.guild,ctx.author.id,"mute",member.id,reason)
        except discord.Forbidden:
            await ctx.send("❌ Discord rejected timeout. Verify Edith has the **Moderate Members** permission and her role is above the target.", delete_after=7)
        except Exception as e:
            await ctx.send(f"❌ Failed to mute member: `{e}`", delete_after=6)

    @app_commands.command(name="mute", description="Timeout a member for a specified duration (e.g. 10m, 2h, 1d).")
    async def slash_mute(self, interaction: discord.Interaction, member: discord.Member, duration: str = "10m", reason: str = "Rule violation"):
        if not await allowed(self.bot,interaction.user,"timeout"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        can_act, err_msg = self.can_moderate(interaction.user, member)
        if not can_act:
            await interaction.response.send_message(f"❌ {err_msg}", ephemeral=True)
            return

        secs = parse_time_duration(duration)
        if secs <= 0 or secs > 2419200:
            await interaction.response.send_message("❌ Invalid duration. Use formats like `10m`, `2h`, `1d` (max 28d).", ephemeral=True)
            return

        until = datetime.now(timezone.utc) + timedelta(seconds=secs)
        try:
            await member.timeout(until, reason=f"By {interaction.user.name}: {reason}")
            embed = styled_embed(
                member=member, section="Moderation",
                title="🔇 Member Timed Out",
                description=f"{member.mention} has been silenced for **{duration}** (<t:{int(until.timestamp())}:R>).\n\n• **Reason:** {reason}\n• **Moderator:** {interaction.user.mention}",
                color=discord.Color.red(),
                timestamp=datetime.now(timezone.utc)
            )
            await interaction.response.send_message(embed=embed)
            await self.log_mod_action(embed,interaction.guild,interaction.user.id,"mute",member.id,reason)
        except Exception as e:
            await interaction.response.send_message(f"❌ Failed to mute member: `{e}`", ephemeral=True)

    @commands.command(name="unmute", aliases=["untimeout"])
    async def prefix_unmute(self, ctx: commands.Context, member: discord.Member, *, reason: str = "Timeout lifted early"):
        """Lift timeout: .unmute @user"""
        if not await allowed(self.bot,ctx.author,"timeout"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return
        can_act,err_msg=self.can_moderate(ctx.author,member)
        if not can_act:
            await ctx.send(err_msg,delete_after=5)
            return

        try:
            await member.timeout(None, reason=f"Lifted by {ctx.author.name}: {reason}")
            embed = styled_embed(
                member=member, section="Moderation",
                title="🔊 Timeout Lifted",
                description=f"{member.mention}'s timeout was removed by {ctx.author.mention}.\n**Reason:** {reason}",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            await ctx.send(embed=embed)
            await self.log_mod_action(embed,ctx.guild,ctx.author.id,"unmute",member.id,reason)
        except Exception as e:
            await ctx.send(f"❌ Failed to lift timeout: `{e}`", delete_after=5)

    @app_commands.command(name="unmute", description="Remove an active timeout from a member.")
    async def slash_unmute(self, interaction: discord.Interaction, member: discord.Member, reason: str = "Timeout lifted early"):
        if not await allowed(self.bot,interaction.user,"timeout"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        can_act,err_msg=self.can_moderate(interaction.user,member)
        if not can_act:
            await interaction.response.send_message(err_msg,ephemeral=True)
            return
        try:
            await member.timeout(None, reason=f"Lifted by {interaction.user.name}: {reason}")
            embed = styled_embed(
                member=member, section="Moderation",
                title="🔊 Timeout Lifted",
                description=f"{member.mention}'s timeout was removed by {interaction.user.mention}.\n**Reason:** {reason}",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            await interaction.response.send_message(embed=embed)
            await self.log_mod_action(embed,interaction.guild,interaction.user.id,"unmute",member.id,reason)
        except Exception as e:
            await interaction.response.send_message(f"❌ Failed to lift timeout: `{e}`", ephemeral=True)

    # --- Kick & Ban ---

    @commands.command(name="kick")
    async def prefix_kick(self, ctx: commands.Context, member: discord.Member, *, reason: str = "Violating server directives"):
        """Kick member: .kick @user [reason]"""
        if not await allowed(self.bot,ctx.author,"kick"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return

        can_act, err_msg = self.can_moderate(ctx.author, member)
        if not can_act:
            await ctx.send(f"❌ {err_msg}", delete_after=6)
            return

        try:
            await member.send(f"👢 You have been kicked from **{ctx.guild.name}**.\n**Reason:** {reason}")
        except Exception:
            pass

        try:
            await member.kick(reason=f"Kicked by {ctx.author.name}: {reason}")
            embed = styled_embed(
                member=member, section="Moderation",
                title="👢 Member Kicked",
                description=f"{member.mention} (`{member.id}`) was kicked by {ctx.author.mention}.\n**Reason:** {reason}",
                color=discord.Color.orange(),
                timestamp=datetime.now(timezone.utc)
            )
            await ctx.send(embed=embed)
            await self.log_mod_action(embed,ctx.guild,ctx.author.id,"kick",member.id,reason)
        except discord.Forbidden:
            await ctx.send("❌ Discord rejected kick. Ensure Edith's role is positioned higher than the member.", delete_after=6)

    @app_commands.command(name="kick", description="Kick a member from the server.")
    async def slash_kick(self, interaction: discord.Interaction, member: discord.Member, reason: str = "Violating server directives"):
        if not await allowed(self.bot,interaction.user,"kick"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        can_act, err_msg = self.can_moderate(interaction.user, member)
        if not can_act:
            await interaction.response.send_message(f"❌ {err_msg}", ephemeral=True)
            return

        try:
            await member.kick(reason=f"Kicked by {interaction.user.name}: {reason}")
            embed = styled_embed(
                member=member, section="Moderation",
                title="👢 Member Kicked",
                description=f"{member.mention} (`{member.id}`) was kicked by {interaction.user.mention}.\n**Reason:** {reason}",
                color=discord.Color.orange(),
                timestamp=datetime.now(timezone.utc)
            )
            await interaction.response.send_message(embed=embed)
            await self.log_mod_action(embed,interaction.guild,interaction.user.id,"kick",member.id,reason)
        except Exception as e:
            await interaction.response.send_message(f"❌ Failed to kick: `{e}`", ephemeral=True)

    @commands.command(name="ban")
    async def prefix_ban(self, ctx: commands.Context, target: Union[discord.Member, discord.User], *, reason: str = "Severe infraction"):
        """Ban member or user ID: .ban @user [reason]"""
        if not await allowed(self.bot,ctx.author,"ban"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return

        if not isinstance(target,discord.Member):
            try:
                target=await ctx.guild.fetch_member(target.id)
            except discord.NotFound:
                # Only administrators may ban users who are not confirmed members.
                if not ctx.author.guild_permissions.administrator or target.id==ctx.guild.owner_id:
                    await ctx.send("Only administrators may ban a non-member.",delete_after=5)
                    return
            except discord.HTTPException:
                await ctx.send("Could not verify target membership.",delete_after=5)
                return
        if isinstance(target, discord.Member):
            can_act, err_msg = self.can_moderate(ctx.author, target)
            if not can_act:
                await ctx.send(f"❌ {err_msg}", delete_after=6)
                return

        try:
            await target.send(f"🔨 You have been banned from **{ctx.guild.name}**.\n**Reason:** {reason}")
        except Exception:
            pass

        try:
            await ctx.guild.ban(target, reason=f"Banned by {ctx.author.name}: {reason}", delete_message_days=1)
            embed = styled_embed(
                member=target, section="Moderation",
                title="🔨 Member Banned",
                description=f"**Target:** {target.mention} (`{target.id}`)\n**Enforcing Mod:** {ctx.author.mention}\n**Reason:** {reason}",
                color=discord.Color.dark_red(),
                timestamp=datetime.now(timezone.utc)
            )
            await ctx.send(embed=embed)
            await self.log_mod_action(embed,ctx.guild,ctx.author.id,"ban",target.id,reason)
        except discord.Forbidden:
            await ctx.send("❌ Discord rejected ban. Ensure Edith has the **Ban Members** permission and her role is above the target.", delete_after=7)
        except Exception as e:
            await ctx.send(f"❌ Failed to ban: `{e}`", delete_after=5)

    @app_commands.command(name="ban", description="Ban a member from the server.")
    async def slash_ban(self, interaction: discord.Interaction, member: discord.Member, reason: str = "Severe infraction"):
        if not await allowed(self.bot,interaction.user,"ban"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        can_act, err_msg = self.can_moderate(interaction.user, member)
        if not can_act:
            await interaction.response.send_message(f"❌ {err_msg}", ephemeral=True)
            return

        try:
            await interaction.guild.ban(member, reason=f"Banned by {interaction.user.name}: {reason}", delete_message_days=1)
            embed = styled_embed(
                member=member, section="Moderation",
                title="🔨 Member Banned",
                description=f"**Target:** {member.mention} (`{member.id}`)\n**Enforcing Mod:** {interaction.user.mention}\n**Reason:** {reason}",
                color=discord.Color.dark_red(),
                timestamp=datetime.now(timezone.utc)
            )
            await interaction.response.send_message(embed=embed)
            await self.log_mod_action(embed,interaction.guild,interaction.user.id,"ban",member.id,reason)
        except Exception as e:
            await interaction.response.send_message(f"❌ Failed to ban: `{e}`", ephemeral=True)

    @commands.command(name="unban")
    async def prefix_unban(self, ctx: commands.Context, user_id: int, *, reason: str = "Pardon / Appeal accepted"):
        """Unban a user by ID: .unban 1234567890 [reason]"""
        if not await allowed(self.bot,ctx.author,"ban"):
            await ctx.send("Access denied for this action.",delete_after=5)
            return

        try:
            user = await self.bot.fetch_user(user_id)
            await ctx.guild.unban(user, reason=f"Pardoned by {ctx.author.name}: {reason}")
            embed = styled_embed(
                member=user, section="Moderation",
                title="🔓 Member Unbanned",
                description=f"**User:** {user.name} (`{user.id}`)\n**Authorized By:** {ctx.author.mention}\n**Reason:** {reason}",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            await ctx.send(embed=embed)
            await self.log_mod_action(embed,ctx.guild,ctx.author.id,"unban",user.id,reason)
        except discord.NotFound:
            await ctx.send(f"❌ User ID `{user_id}` is not currently banned.", delete_after=5)
        except Exception as e:
            await ctx.send(f"❌ Failed to unban: `{e}`", delete_after=5)

    @app_commands.command(name="unban", description="Unban a user by their Discord User ID.")
    async def slash_unban(self, interaction: discord.Interaction, user_id: str, reason: str = "Pardon / Appeal accepted"):
        if not await allowed(self.bot,interaction.user,"ban"):
            await interaction.response.send_message("Access denied for this action.",ephemeral=True)
            return
        try:
            uid = int(user_id.strip())
            user = await self.bot.fetch_user(uid)
            await interaction.guild.unban(user, reason=f"Pardoned by {interaction.user.name}: {reason}")
            embed = styled_embed(
                member=user, section="Moderation",
                title="🔓 Member Unbanned",
                description=f"**User:** {user.name} (`{user.id}`)\n**Authorized By:** {interaction.user.mention}\n**Reason:** {reason}",
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            await interaction.response.send_message(embed=embed)
            await self.log_mod_action(embed,interaction.guild,interaction.user.id,"unban",uid,reason)
        except Exception as e:
            await interaction.response.send_message(f"❌ Failed to unban: `{e}`", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Moderation(bot))

