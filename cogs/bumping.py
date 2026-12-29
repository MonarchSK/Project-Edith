import time
import re
import math
import asyncio
import discord
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timezone
import config
from core.routing import configured_channel
from core.bump_rewards import BUMP_COOLDOWN_SECONDS, BUMP_REWARD_XP, record_verified_bump
from cogs.leveling import BOOSTER_XP_MULTIPLIER, is_server_booster
from core.security import selected_role,safe_self_role,manageable_role

BUMP_PRE_REMINDER_SECONDS = 6300   # 1 Hour 45 Minutes (15 min warning)
DISBOARD_BOT_ID = 302050872383242240


class BumpView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Toggle Bump Pings",
        style=discord.ButtonStyle.secondary,
        emoji="🔔",
        custom_id="btn_toggle_bump_ping_role"
    )
    async def toggle_role(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        member = interaction.user
        role_name = getattr(config, "BUMP_PING_ROLE_NAME", "Bump Pings")

        role = await selected_role(interaction.client,guild,"bump_role",role_name)
        if not role:
            if await interaction.client.guild_settings.get(guild.id,"bump_role") is not None or any(r.name.casefold()==role_name.casefold() for r in guild.roles):
                return await interaction.followup.send("Configured bump role missing or ambiguous.",ephemeral=True)
            try:
                role = await guild.create_role(
                    name=role_name,
                    color=discord.Color.from_rgb(0, 168, 252),
                    mentionable=True,
                    reason="Automated Bump Notification Role"
                )
            except discord.Forbidden:
                await interaction.followup.send("⚠️ Lacking permissions to manage roles.", ephemeral=True)
                return

        if not manageable_role(role,guild):
            return await interaction.followup.send("Bump role cannot be managed safely.",ephemeral=True)
        role_name=role.name
        if role in member.roles:
            try:
                await member.remove_roles(role, reason="Self-service bump ping opt-out")
                await interaction.followup.send(f"🔕 You have removed the **{role_name}** role.", ephemeral=True)
            except discord.Forbidden:
                await interaction.followup.send("❌ Discord rejected role change. Ensure Edith's role is above Bump Pings.", ephemeral=True)
        else:
            bump_channel=await configured_channel(interaction.client,guild,"bump")
            if not safe_self_role(role,guild,True,[bump_channel.id] if bump_channel else []):
                return await interaction.followup.send("Bump role has unsafe permissions. Ask an administrator to remove elevated permissions such as Mention Everyone and Create Invite.",ephemeral=True)
            try:
                await member.add_roles(role, reason="Self-service bump ping opt-in")
                await interaction.followup.send(f"🔔 **{role_name} role assigned!** You'll be notified when the server can be bumped.", ephemeral=True)
            except discord.Forbidden:
                await interaction.followup.send("❌ Discord rejected role change. Ensure Edith's role is above Bump Pings.", ephemeral=True)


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
        self.bot.add_view(BumpView())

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
        embed=discord.Embed(title="Server bump status",
            description=f"{timing}\nUse **DISBOARD's /bump** to promote the server.\n"
                f"Last recorded bumper: {f'<@{bumper}>' if bumper else 'Unknown'}",
            color=discord.Color.blurple())
        embed.add_field(name="Your current streak",value=str(streak))
        embed.add_field(name="Personal best",value=str(best))
        embed.add_field(name="Verified bumps",value=str(total))
        embed.set_footer(text="200 base XP per verified bump • Streak = consecutive server bumps by the same member")
        return embed

    @commands.command(name="bumpstatus",aliases=["bump"])
    @commands.guild_only()
    async def prefix_bump(self,ctx):
        await ctx.send(embed=await self.status_embed(ctx.guild,ctx.author),view=BumpView(),
            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="bumpstatus",description="Check DISBOARD cooldown, last bumper and your streak.")
    @app_commands.guild_only()
    async def slash_bump(self,interaction):
        await interaction.response.send_message(embed=await self.status_embed(interaction.guild,interaction.user),
            view=BumpView(),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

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
        embed=discord.Embed(title="Bump successful",color=discord.Color.green(),
            description=f"**Bumped by:** {member.mention if member else 'Unknown (Discord did not identify the bumper)'}")
        if member:
            embed.add_field(name="XP reward",value=f"+{result.xp:,} XP" if result.xp else "0 XP (maximum level)")
            embed.add_field(name="Current streak",value=f"🔥 {result.streak} consecutive")
            embed.add_field(name="Total verified bumps",value=str(result.total))
            embed.add_field(name="Personal best",value=str(result.best))
            embed.set_thumbnail(url=member.display_avatar.url)
        else:
            embed.add_field(name="XP reward",value="Not awarded — bumper could not be verified.",inline=False)
        embed.add_field(name="Next bump",value=f"<t:{ready}:R> (<t:{ready}:t>)",inline=False)
        embed.set_footer(text="EDITH • DISBOARD")
        try:
            await message.channel.send(embed=embed,view=BumpView(),allowed_mentions=discord.AllowedMentions.none())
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
            embed=discord.Embed(title="Bump ready" if final else "Bump reminder • 15 minutes",
                description=("Use **DISBOARD's /bump** now to earn 200 base XP."
                    if final else f"Next bump available <t:{last+BUMP_COOLDOWN_SECONDS}:R>."),
                color=discord.Color.green() if final else discord.Color.gold())
            embed.set_footer(text="EDITH • DISBOARD")
            try:
                await channel.send(content=role.mention if role else None,embed=embed,view=BumpView(),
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
