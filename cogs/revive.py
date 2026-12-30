import time
import random
import asyncio
from core.presentation import styled_embed
import discord
from core.presentation import make_embed
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone
import config
from core.security import allowed,selected_role,safe_self_role,manageable_role
from core.role_hub import safe_public_role
from core.routing import dedicated_backup_guild, is_backup_channel

REVIVE_COOLDOWN_SECONDS = 7200
REVIVE_ROLE_NAME = getattr(config, "REVIVE_ROLE_NAME", "Revive Pings")

# 16+ Engaging Conversation Starters
ENGAGING_CONVERSATION_TOPICS = [
    "What game or show has everyone been completely hooked on recently?",
    "If you could travel anywhere tomorrow with all expenses paid, where are you heading?",
    "Drop your current favorite song, album, or artist recommendation right now!",
    "Hot take time: What is an opinion you have that would start a debate here?",
    "What is the best meal or dessert you've eaten all month?",
    "If you could master any skill or superpower instantly, what are you picking?",
    "What has been the absolute highlight of your week so far?",
    "PC, Console, or Mobile? What is your primary gaming setup and why?",
    "What is the most overrated movie or TV show everyone seems to love?",
    "If you had to eat only one cuisine (Italian, Mexican, Japanese, etc.) forever, which one wins?",
    "What's a weird habit or pet peeve you have that nobody else seems to understand?",
    "What was the first video game you ever played that made you love gaming?",
    "Are you an early bird or a night owl? What does your sleep schedule look like?",
    "What is something on your bucket list that you plan on doing this year?",
    "If you were handed $10,000 cash right now to spend in 24 hours, what are you buying?",
    "What upcoming game, movie, or event are you most hyped for right now?"
]


async def get_or_create_revive_role(bot,guild: discord.Guild) -> discord.Role | None:
    role = await selected_role(bot,guild,"revive_role",REVIVE_ROLE_NAME)
    if not role:
        if await bot.guild_settings.get(guild.id,"revive_role") is not None or any(r.name.casefold()==REVIVE_ROLE_NAME.casefold() for r in guild.roles):
            return None
        try:
            role = await guild.create_role(
                name=REVIVE_ROLE_NAME,
                color=discord.Color.from_rgb(255, 107, 107),
                mentionable=True,
                reason="Automated Chat Revive Notification Role"
            )
        except discord.Forbidden:
            return None
    return role


class ReviveRoleToggleView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Revive alerts",
        style=discord.ButtonStyle.secondary,
        custom_id="btn_toggle_revive_ping_role"
    )
    async def toggle_role(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        member = interaction.user

        if not guild or not isinstance(member,discord.Member) or member.bot or member.pending or dedicated_backup_guild(guild.id) or is_backup_channel(interaction.channel):
            return await interaction.followup.send("Unavailable here.",ephemeral=True)
        role = await get_or_create_revive_role(interaction.client,guild)
        if not role:
            await interaction.followup.send("⚠️ Lacking bot permissions to manage roles.", ephemeral=True)
            return

        # Even if an administrator accidentally maps both features to one role,
        # the revive self-service panel must not modify the staff-only bump role.
        bump_role=await selected_role(interaction.client,guild,"bump_role",getattr(config,"BUMP_PING_ROLE_NAME","Bump Pings"))
        if (bump_role and bump_role.id==role.id) or role.name.casefold()=="bump pings":
            return await interaction.followup.send("Bump Pings is managed by server staff.",ephemeral=True)
        if not await safe_public_role(interaction.client,guild,role,allow_revive=True):
            return await interaction.followup.send("Revive role cannot be managed safely.",ephemeral=True)
        if guild.me.guild_permissions.manage_guild:
            try:
                if any(role.id in rule.exempt_role_ids for rule in await guild.fetch_automod_rules()):
                    return await interaction.followup.send("Revive role is protected.",ephemeral=True)
            except discord.HTTPException:
                return await interaction.followup.send("Could not verify role safety.",ephemeral=True)
        if role in member.roles:
            try:
                await member.remove_roles(role, reason="Self-service revive ping opt-out")
                await interaction.followup.send(f"🔕 You have removed the **{role.name}** role.", ephemeral=True)
            except discord.Forbidden:
                await interaction.followup.send("❌ Discord rejected role change. Ensure Edith's role is above Revive Pings.", ephemeral=True)
        else:
            if not safe_self_role(role,guild):
                return await interaction.followup.send("Revive role contains unsafe permissions.",ephemeral=True)
            try:
                await member.add_roles(role, reason="Self-service revive ping opt-in")
                await interaction.followup.send(f"🔔 **{role.name} role assigned!**", ephemeral=True)
            except discord.Forbidden:
                await interaction.followup.send("❌ Discord rejected role change. Ensure Edith's role is above Revive Pings.", ephemeral=True)


class Revive(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_view = ReviveRoleToggleView()

    async def cog_load(self):
        self.bot.add_view(self.active_view)
        if hasattr(self.bot, "db") and self.bot.db:
            await self.init_db()

    async def init_db(self):
        await self.bot.db.execute("""
            CREATE TABLE IF NOT EXISTS revive_status (
                guild_id INTEGER PRIMARY KEY,
                last_revive_timestamp INTEGER NOT NULL,
                last_reviver_id INTEGER NOT NULL
            )
        """)
        await self.bot.db.commit()

    async def get_cooldown_status(self, guild_id: int) -> tuple[bool, int, str]:
        now = int(time.time())
        if not hasattr(self.bot, "db") or not self.bot.db:
            return True, 0, ""

        await self.init_db()
        try:
            async with self.bot.db.execute(
                "SELECT last_revive_timestamp FROM revive_status WHERE guild_id = ?",
                (guild_id,)
            ) as cursor:
                row = await cursor.fetchone()
        except Exception:
            return True, 0, ""

        if row and row[0]:
            last_timestamp = row[0]
            diff = now - last_timestamp
            if diff < REVIVE_COOLDOWN_SECONDS:
                remaining = REVIVE_COOLDOWN_SECONDS - diff
                minutes, seconds = divmod(remaining, 60)
                hours, minutes = divmod(minutes, 60)
                time_str = f"{hours}h {minutes}m {seconds}s" if hours > 0 else f"{minutes}m {seconds}s"
                return False, remaining, time_str

        return True, 0, ""

    async def save_revive_timestamp(self, guild_id: int, user_id: int):
        now = int(time.time())
        await self.init_db()
        await self.bot.db.execute("""
            INSERT INTO revive_status (guild_id, last_revive_timestamp, last_reviver_id)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                last_revive_timestamp = excluded.last_revive_timestamp,
                last_reviver_id = excluded.last_reviver_id
        """, (guild_id, now, user_id))
        await self.bot.db.commit()

        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty(reason="Chat Revive Triggered")

    def create_revive_embed(self, guild: discord.Guild, author: discord.Member, custom_topic: str = None) -> discord.Embed:
        chosen_topic = custom_topic or random.choice(ENGAGING_CONVERSATION_TOPICS)

        embed = make_embed(
            "Chat revive",
            description=(
                f"Start a conversation with today’s topic.\n\n"
                f"**Discussion starter**\n"
                f"> *\"{chosen_topic}\"*\n\n"
                f"Share your answer below."
            ),
            section="Chat revive",
            timestamp=datetime.now(timezone.utc)
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        if getattr(config, "COLOR_BANNER", None):
            embed.set_image(url=config.COLOR_BANNER)

        embed.add_field(name="Initiated By", value=author.mention, inline=True)
        embed.set_footer(text="EDITH • Chat revive • Next revive in 2 hours")
        return embed

    # --- Slash Command: /revive [topic] ---
    @app_commands.command(name="revive", description="Alert opt-in revive members to awaken chat discussions (Authority only).")
    @app_commands.describe(topic="Optional custom question or topic to start discussion")
    async def slash_revive(self, interaction: discord.Interaction, topic: str = None):
        if not await allowed(self.bot,interaction.user,"revive"):
            embed = styled_embed(
                title="⛔ Authority Clearance Required",
                description="The chat revive command is restricted to **Administrators**, **Directors**, and **Authority Staff**.",
                color=discord.Color.red()
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        can_revive, remaining, time_str = await self.get_cooldown_status(interaction.guild_id)
        if not can_revive:
            ready_epoch = int(time.time()) + remaining
            embed = styled_embed(
                title="⏳ Revive Cooldown Active",
                description=f"The chat revive protocol is on cooldown.\nYou can awaken chat again in **{time_str}** (<t:{ready_epoch}:R>).",
                color=discord.Color.orange()
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        role = await get_or_create_revive_role(self.bot,interaction.guild)
        role_mention = role.mention if role else "Chat revive"

        await self.save_revive_timestamp(interaction.guild_id, interaction.user.id)

        embed = self.create_revive_embed(interaction.guild, interaction.user, topic)

        try:
            await interaction.channel.send(
                content=role_mention,
                embed=embed,
                view=self.active_view,
                allowed_mentions=discord.AllowedMentions(roles=[role] if role else False, users=False, everyone=False)
            )
            await interaction.followup.send("✅ Chat revive broadcast dispatched successfully.", ephemeral=True)
        except Exception:
            await interaction.followup.send("❌ Discord blocked the broadcast. Verify Edith's permissions to mention roles.", ephemeral=True)

    # --- Prefix Command: .revive [topic] or ;revive [topic] ---
    @commands.command(name="revive", aliases=["chatrevive", "wake"])
    async def prefix_revive(self, ctx: commands.Context, *, topic: str = None):
        """Broadcast chat revive: .revive [optional topic]"""
        if not await allowed(self.bot,ctx.author,"revive"):
            try:
                await ctx.message.delete()
            except Exception:
                pass
            await ctx.send("⛔ **Access Denied:** Only Administrators, Directors, and Authority roles may use this command.", delete_after=5)
            return

        can_revive, remaining, time_str = await self.get_cooldown_status(ctx.guild.id)
        if not can_revive:
            ready_epoch = int(time.time()) + remaining
            embed = styled_embed(
                title="⏳ Revive Cooldown Active",
                description=f"Chat revive is cooling down.\nYou can awaken chat again in **{time_str}** (<t:{ready_epoch}:R>).",
                color=discord.Color.orange()
            )
            try:
                await ctx.message.delete()
            except Exception:
                pass
            await ctx.send(embed=embed, delete_after=8)
            return

        try:
            await ctx.message.delete()
        except Exception:
            pass

        role = await get_or_create_revive_role(self.bot,ctx.guild)
        role_mention = role.mention if role else "Chat revive"

        await self.save_revive_timestamp(ctx.guild.id, ctx.author.id)

        embed = self.create_revive_embed(ctx.guild, ctx.author, topic)

        await ctx.channel.send(
            content=role_mention,
            embed=embed,
            view=self.active_view,
            allowed_mentions=discord.AllowedMentions(roles=[role] if role else False, users=False, everyone=False)
        )


async def setup(bot):
    await bot.add_cog(Revive(bot))

