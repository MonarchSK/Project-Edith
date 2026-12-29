import os
import io
import re
import random
import asyncio
import discord
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone
import config
from core.routing import configured_channel, private_log_channel
from core.security import allowed, staff_map

TEAM_QUESTION_POOL = [
    "What motivated you to apply for our staff team?",
    "How many hours per week can you actively dedicate to the server?",
    "How would you handle a member who refuses to stop arguing in public chat?",
    "What prior moderation or community management experience do you possess?",
    "If two staff members disagree in chat, what actions would you take?",
    "What timezone are you located in and during what hours are you most active?",
    "How would you react if an unauthorized user attempts to spam server channels?",
    "Tell us about a time you resolved a conflict peacefully."
]

TICKET_CATEGORY_NAME = "📂 TICKETS & DISPATCH"


def sanitize_channel_name(name: str) -> str:
    """Sanitizes username strings into Discord-safe channel names."""
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", name.lower())
    return clean[:12] if clean else "user"


async def get_director_log_channel(bot, guild: discord.Guild):
    """Finds the most suitable channel for archiving transcripts."""
    channel = await configured_channel(bot,guild,"ticket_logs")
    if private_log_channel(channel,guild):
        return channel

    for name in ["ticket-logs", "mod-logs", "audit-logs", "bot-errors"]:
        chan = discord.utils.get(guild.text_channels, name=name)
        if private_log_channel(chan,guild):
            return chan

    return None


async def get_or_create_ticket_category(bot, guild: discord.Guild) -> discord.CategoryChannel | None:
    """Locates or provisions the ticket dispatch category."""
    category = await configured_channel(bot,guild,"ticket_category")
    if category:
        return category

    category = discord.utils.get(guild.categories, name=TICKET_CATEGORY_NAME)
    if not category:
        try:
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False)
            }
            category = await guild.create_category(name=TICKET_CATEGORY_NAME, overwrites=overwrites)
        except Exception:
            category = None
    return category


async def generate_channel_transcript(channel: discord.TextChannel) -> tuple[io.BytesIO, int]:
    """Scrapes message history chronologically and formats into a UTF-8 text file."""
    messages = []
    async for msg in channel.history(limit=1001, oldest_first=True):
        time_str = msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        author_str = f"{msg.author} ({msg.author.id})"
        content = msg.content or "[No Text Content]"

        attachments_str = ""
        if msg.attachments:
            att_urls = [a.url for a in msg.attachments]
            attachments_str = f"\n  [Attachments: {' | '.join(att_urls)}]"

        embeds_str = ""
        if msg.embeds:
            embed_summaries = []
            for e in msg.embeds:
                title = e.title or "Untitled Embed"
                embed_summaries.append(f"Embed: {title}")
            embeds_str = f"\n  [{' | '.join(embed_summaries)}]"

        messages.append(f"[{time_str}] {author_str}:\n  {content}{attachments_str}{embeds_str}\n")

    if len(messages)>1000:
        raise ValueError("Ticket exceeds the 1000-message archive limit; export manually before closing.")
    transcript_text = (
        f"=====================================================\n"
        f"TRANSCRIPT FOR CHANNEL: #{channel.name}\n"
        f"SERVER: {channel.guild.name} ({channel.guild.id})\n"
        f"EXPORTED AT: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
        f"TOTAL ARCHIVED MESSAGES: {len(messages)}\n"
        f"=====================================================\n\n"
        + "\n".join(messages)
    )

    buffer = io.BytesIO(transcript_text.encode("utf-8"))
    buffer.seek(0)
    return buffer, len(messages)


def extract_creator_id(topic: str) -> int | None:
    if not topic:
        return None
    match = re.search(r"\((\d{15,21})\)", topic)
    return int(match.group(1)) if match else None


async def create_locked_channel(
    interaction: discord.Interaction,
    prefix: str,
    title: str,
    fields: list[tuple[str, str]],
    color: discord.Color
) -> discord.TextChannel | None:
    """Provisions a private locked channel, alerts Directors, and provides active controls."""
    guild = interaction.guild
    member = interaction.user
    timestamp = datetime.now(timezone.utc).strftime("%H%M")
    safe_name = sanitize_channel_name(member.name)
    channel_name = f"{prefix}-{safe_name}-{timestamp}"

    category = await get_or_create_ticket_category(interaction.client,guild)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, read_messages=False),
        member: discord.PermissionOverwrite(
            view_channel=True,
            read_messages=True,
            send_messages=True,
            attach_files=True,
            embed_links=True
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            read_messages=True,
            send_messages=True,
            manage_channels=True,
            manage_messages=True,
            embed_links=True,
            attach_files=True
        )
    }

    mapping = await staff_map(interaction.client,guild)
    for role in guild.roles:
        tier = (mapping or {}).get(str(role.id),0)
        eligible = (tier >= 2 or (tier == 1 and prefix == "ticket")) if mapping is not None else role.permissions.manage_channels
        if not role.is_default() and not role.managed and eligible and (role.permissions.manage_messages or role.permissions.manage_channels):
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True, read_messages=True, send_messages=True, attach_files=True, read_message_history=True
            )

    try:
        channel = await guild.create_text_channel(
            name=channel_name,
            category=category,
            overwrites=overwrites,
            topic=f"Private Desk // Creator: {member.name} ({member.id})"
        )
    except Exception as e:
        print(f"[TICKET CREATION ERROR] {e}")
        return None

    if hasattr(interaction.client, "db") and interaction.client.db:
        try:
            await interaction.client.db.execute("""
                INSERT OR REPLACE INTO tickets (channel_id, guild_id, user_id, ticket_type)
                VALUES (?, ?, ?, ?)
            """, (channel.id, guild.id, member.id, prefix))
            await interaction.client.db.commit()
        except Exception:
            await channel.delete(reason="Ticket registration failed")
            return None

    embed = discord.Embed(
        title=title,
        description=f"🔒 **Locked Private Session**\nAuthorized Viewers: {member.mention}, Authorized staff & Server Administrators.\n",
        color=color,
        timestamp=datetime.now(timezone.utc)
    )

    for name, value in fields:
        embed.add_field(name=name, value=value or "*No details provided*", inline=False)

    embed.set_footer(text="Project-Edith • Private Dispatch")

    notification_content = f"🔔 Notification: {member.mention}"

    await channel.send(
        content=notification_content,
        embed=embed,
        view=ActiveTicketControls(),
        allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[member],replied_user=False)
    )
    return channel


class GeneralSupportModal(discord.ui.Modal, title="🎫 General Support Request"):
    subject = discord.ui.TextInput(
        label="Inquiry / Subject",
        placeholder="Brief subject of your question or issue...",
        max_length=100,
        required=True
    )
    details = discord.ui.TextInput(
        label="Details & Information",
        style=discord.TextStyle.paragraph,
        placeholder="Explain what you need assistance with...",
        max_length=1000,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        channel = await create_locked_channel(
            interaction=interaction,
            prefix="ticket",
            title=f"🎫 Support Ticket: {self.subject.value}",
            fields=[
                ("Requester", interaction.user.mention),
                ("Subject", self.subject.value),
                ("Details", self.details.value)
            ],
            color=discord.Color.blue()
        )
        if channel:
            await interaction.followup.send(f"✅ Your private support channel has been created: {channel.mention}", ephemeral=True)
        else:
            await interaction.followup.send("⚠️ Failed to provision support channel. Check bot permissions.", ephemeral=True)


class TeamApplicationModal(discord.ui.Modal, title="📝 Staff Team Application"):
    def __init__(self):
        super().__init__()
        selected = random.sample(TEAM_QUESTION_POOL, 3)

        self.age_tz = discord.ui.TextInput(
            label="Age & Preferred Role",
            placeholder="e.g. 19 / Chat Moderator or Event Coordinator",
            max_length=80,
            required=True
        )
        self.q1 = discord.ui.TextInput(
            label=selected[0][:45],
            style=discord.TextStyle.paragraph,
            placeholder="Type your answer...",
            max_length=500,
            required=True
        )
        self.q2 = discord.ui.TextInput(
            label=selected[1][:45],
            style=discord.TextStyle.paragraph,
            placeholder="Type your answer...",
            max_length=500,
            required=True
        )
        self.q3 = discord.ui.TextInput(
            label=selected[2][:45],
            style=discord.TextStyle.paragraph,
            placeholder="Type your answer...",
            max_length=500,
            required=True
        )

        self.add_item(self.age_tz)
        self.add_item(self.q1)
        self.add_item(self.q2)
        self.add_item(self.q3)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        channel = await create_locked_channel(
            interaction=interaction,
            prefix="apply",
            title=f"📝 Staff Application: {interaction.user.name}",
            fields=[
                ("Applicant", interaction.user.mention),
                ("Profile & Desired Position", self.age_tz.value),
                (f"Question 1: {self.q1.label}", self.q1.value),
                (f"Question 2: {self.q2.label}", self.q2.value),
                (f"Question 3: {self.q3.label}", self.q3.value)
            ],
            color=discord.Color.gold()
        )
        if channel:
            await interaction.followup.send(f"✅ Your staff application has been dispatched: {channel.mention}", ephemeral=True)
        else:
            await interaction.followup.send("⚠️ Failed to provision application room. Check bot permissions.", ephemeral=True)


class SuggestionModal(discord.ui.Modal, title="💡 Community Suggestion"):
    title_input = discord.ui.TextInput(
        label="Suggestion Title",
        placeholder="Short headline for your idea...",
        max_length=100,
        required=True
    )
    details = discord.ui.TextInput(
        label="Suggestion Description",
        style=discord.TextStyle.paragraph,
        placeholder="How would this benefit the server? Provide details...",
        max_length=1000,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        channel = await create_locked_channel(
            interaction=interaction,
            prefix="suggest",
            title=f"💡 Server Suggestion: {self.title_input.value}",
            fields=[
                ("Submitted By", interaction.user.mention),
                ("Concept", self.title_input.value),
                ("Proposal", self.details.value)
            ],
            color=discord.Color.green()
        )
        if channel:
            await interaction.followup.send(f"✅ Your suggestion room has been initialized: {channel.mention}", ephemeral=True)
        else:
            await interaction.followup.send("⚠️ Failed to initialize suggestion room. Check bot permissions.", ephemeral=True)


class BotComplaintModal(discord.ui.Modal, title="⚠️ Bot Complaint / Bug Report"):
    issue_type = discord.ui.TextInput(
        label="Issue Type / Command",
        placeholder="e.g. Birthday Button Error, Color Bug, Downtime",
        max_length=80,
        required=True
    )
    details = discord.ui.TextInput(
        label="Complaint Description",
        style=discord.TextStyle.paragraph,
        placeholder="Describe what occurred, any error messages, or issues...",
        max_length=1000,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        channel = await create_locked_channel(
            interaction=interaction,
            prefix="complaint",
            title=f"⚠️ Bot Complaint: {self.issue_type.value}",
            fields=[
                ("Filed By", interaction.user.mention),
                ("Error / Problem Focus", self.issue_type.value),
                ("Full Report", self.details.value)
            ],
            color=discord.Color.red()
        )
        if channel:
            await interaction.followup.send(f"✅ Your complaint has been submitted privately: {channel.mention}", ephemeral=True)
        else:
            await interaction.followup.send("⚠️ Failed to submit complaint room. Check bot permissions.", ephemeral=True)


async def ticket_record(interaction):
    if not interaction.guild or not isinstance(interaction.channel,discord.TextChannel):
        return None
    async with interaction.client.db.execute(
        "SELECT user_id,ticket_type FROM tickets WHERE guild_id=? AND channel_id=?",
        (interaction.guild_id,interaction.channel.id)) as cur:
        return await cur.fetchone()


class ActiveTicketControls(discord.ui.View):
    closing = set()

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Claim Channel", style=discord.ButtonStyle.secondary, emoji="📌", custom_id="claim_ticket_btn")
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        record = await ticket_record(interaction)
        action = "ticket_claim" if record and record[1]=="ticket" else "ticket_close"
        if not record or not await allowed(interaction.client,interaction.user,action):
            await interaction.response.send_message("Only authorized staff can claim tracked tickets.",ephemeral=True)
            return
        button.disabled=True
        button.label=f"Claimed by {interaction.user.display_name[:16]}"
        button.style=discord.ButtonStyle.success
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Close & Delete", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="close_ticket_btn")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        record=await ticket_record(interaction)
        channel=interaction.channel
        if not record or (interaction.user.id!=record[0] and not await allowed(interaction.client,interaction.user,"ticket_close")):
            await interaction.response.send_message("Only authorized staff or the registered ticket creator may close this ticket.",ephemeral=True)
            return
        key=(interaction.guild_id,channel.id)
        if key in self.closing:
            await interaction.response.send_message("Ticket closure is already in progress.",ephemeral=True)
            return
        self.closing.add(key)
        try:
            await interaction.response.defer(ephemeral=True)
            log_channel=await get_director_log_channel(interaction.client,interaction.guild)
            if not log_channel or log_channel.id==channel.id:
                await interaction.followup.send("No separate private archive channel is configured. Ticket retained.",ephemeral=True)
                return
            buffer,count=await generate_channel_transcript(channel)
            data=buffer.getvalue()
            filename=f"transcript-{channel.id}.txt"
            await log_channel.send(
                content=f"Ticket archive: {channel.name} | closed by {interaction.user.id} | {count} messages",
                file=discord.File(io.BytesIO(data),filename=filename),allowed_mentions=discord.AllowedMentions.none())
            creator=interaction.guild.get_member(record[0])
            if creator:
                try:
                    await creator.send("Your ticket transcript:",file=discord.File(io.BytesIO(data),filename=filename))
                except discord.HTTPException:
                    pass
            await channel.delete(reason=f"Archived ticket closed by {interaction.user.id}")
            await interaction.client.db.execute("DELETE FROM tickets WHERE guild_id=? AND channel_id=?",key)
            await interaction.client.db.commit()
        except (discord.HTTPException,ValueError) as error:
            await interaction.followup.send(f"Closure could not finish: {error}. No unarchived ticket was intentionally deleted.",ephemeral=True)
        finally:
            self.closing.discard(key)


class TicketPluginView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="General Support", style=discord.ButtonStyle.primary, emoji="🎫", custom_id="btn_open_general_ticket", row=0)
    async def support_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(GeneralSupportModal())

    @discord.ui.button(label="Apply Team", style=discord.ButtonStyle.success, emoji="📝", custom_id="btn_open_team_apply", row=0)
    async def apply_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TeamApplicationModal())

    @discord.ui.button(label="Suggestion", style=discord.ButtonStyle.secondary, emoji="💡", custom_id="btn_open_suggestion", row=1)
    async def suggest_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SuggestionModal())

    @discord.ui.button(label="Bot Complaints", style=discord.ButtonStyle.danger, emoji="⚠️", custom_id="btn_open_bot_complaint", row=1)
    async def complaint_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(BotComplaintModal())


class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_view = TicketPluginView()

    async def cog_load(self):
        self.bot.add_view(self.active_view)
        self.bot.add_view(ActiveTicketControls())

    def create_panel_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🛠️ Server Dispatch & Assistance Hub",
            description=(
                "Choose the appropriate category below to open a private session.\n\n"
                "• **🎫 General Support:** Get direct assistance from server staff.\n"
                "• **📝 Apply Team:** Fill out a staff interview questionnaire.\n"
                "• **💡 Suggestion:** Submit ideas and features for the community.\n"
                "• **⚠️ Bot Complaints:** Privately report bot bugs, failures, or issues."
            ),
            color=discord.Color.from_rgb(88, 101, 242)
        )
        if getattr(config, "DEFAULT_ICON", None):
            embed.set_thumbnail(url=config.DEFAULT_ICON)
        if getattr(config, "TICKET_BANNER", None):
            embed.set_image(url=config.TICKET_BANNER)

        embed.add_field(
            name="🔒 Privacy & Security",
            value=(
                "All channels are restricted exclusively to **you**, the **Directorate**, and **Server Administrators**.\n"
                "Upon closing, an audit transcript is logged to staff records and a copy is sent to your DMs."
            ),
            inline=False
        )
        embed.set_footer(text="Click a button below to launch a private channel")
        return embed

    @commands.command(name="ticket_panel")
    @commands.has_permissions(administrator=True)
    async def prefix_panel(self, ctx: commands.Context):
        """Deploy the complete Dispatch Hub: .ticket_panel"""
        embed = self.create_panel_embed()
        try:
            await ctx.message.delete()
        except Exception:
            pass
        await ctx.channel.send(embed=embed, view=self.active_view)

    @app_commands.command(name="ticket_panel", description="Deploy the Server Dispatch & Assistance Hub panel.")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        embed = self.create_panel_embed()
        await interaction.channel.send(embed=embed, view=self.active_view)
        await interaction.followup.send("Dispatch hub deployed successfully.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Tickets(bot))

