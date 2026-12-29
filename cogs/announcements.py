import re
import discord
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone
import config
from core.routing import configured_channel
from core.security import allowed, unique_named_role


async def broadcast_allowed(bot,member,channel):
    if not channel or not await allowed(bot,member,"broadcast",channel):
        return False
    perms=channel.permissions_for(member)
    return perms.view_channel and perms.send_messages


async def get_target_channel(bot, guild: discord.Guild, channel: discord.TextChannel = None) -> discord.TextChannel:
    if channel and channel.guild.id == guild.id:
        return channel
    target = await configured_channel(bot,guild,"announcements")
    if target:
        return target
    for name in ["announcements", "updates", "news"]:
        target = discord.utils.get(guild.text_channels, name=name)
        if target:
            return target
    return guild.system_channel or next(iter(guild.text_channels),None)


def resolve_ping_mention(guild: discord.Guild, raw_ping: str) -> str | None:
    if not raw_ping:
        return None
    raw = raw_ping.strip()
    if not raw:
        return None

    if raw in ("@everyone", "everyone"):
        return "@everyone"
    if raw in ("@here", "here"):
        return "@here"

    role_mention_match = re.match(r"^<@&(\d+)>$", raw)
    if role_mention_match:
        role_id = int(role_mention_match.group(1))
        role = guild.get_role(role_id)
        if role:
            return role.mention

    role=unique_named_role(guild,raw.lstrip("@"))
    return role.mention if role and not role.is_default() else None


class BroadcastConfirmView(discord.ui.View):
    def __init__(self, author: discord.Member, target_channel: discord.TextChannel, embed: discord.Embed, ping_str: str = None):
        super().__init__(timeout=180)
        self.author = author
        self.target_channel = target_channel
        self.embed = embed
        self.ping_str = ping_str

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id or not await broadcast_allowed(interaction.client,interaction.user,self.target_channel):
            await interaction.response.send_message("⛔ Only the drafting author can confirm this broadcast.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Broadcast Now", style=discord.ButtonStyle.success, emoji="🚀")
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        for item in self.children:
            item.disabled = True
        try:
            await interaction.edit_original_response(view=self)
        except Exception:
            pass

        my_perms = self.target_channel.permissions_for(interaction.guild.me)
        if not my_perms.send_messages or not my_perms.embed_links:
            await interaction.followup.send(
                f"❌ Lacking permissions (`Send Messages` or `Embed Links`) in {self.target_channel.mention}.",
                ephemeral=True
            )
            return

        content = self.ping_str or None
        perms=self.target_channel.permissions_for(interaction.user)
        role_match=re.fullmatch(r"<@&(\d+)>",content or "")
        role=interaction.guild.get_role(int(role_match[1])) if role_match else None
        if content in ("@everyone","@here") and not perms.mention_everyone or role and not (role.mentionable or perms.mention_everyone):
            await interaction.followup.send("You are not permitted to send this ping.",ephemeral=True)
            return
        allowed_mentions=discord.AllowedMentions(everyone=bool(content in ("@everyone","@here") and perms.mention_everyone),roles=[role] if role else [],users=False,replied_user=False)

        try:
            await self.target_channel.send(content=content, embed=self.embed, allowed_mentions=allowed_mentions)
            await interaction.followup.send(f"✅ Announcement successfully broadcasted to {self.target_channel.mention}!", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"⚠️ Broadcast error: `{e}`", ephemeral=True)

    @discord.ui.button(label="Discard", style=discord.ButtonStyle.danger, emoji="❌")
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(content="🗑️ Announcement preview discarded.", embed=None, view=self)


class AnnouncementModal(discord.ui.Modal):
    announcement_title = discord.ui.TextInput(
        label="Announcement Title",
        placeholder="e.g. Major Server Update & Event Kickoff",
        max_length=150,
        required=True
    )
    announcement_body = discord.ui.TextInput(
        label="Message Content (Supports Markdown)",
        style=discord.TextStyle.paragraph,
        placeholder="Type announcement content here...",
        max_length=3500,
        required=True
    )
    ping_mention = discord.ui.TextInput(
        label="Ping Option (@everyone, @here, Role, None)",
        placeholder="e.g. @everyone or Member (leave blank for none)",
        max_length=80,
        required=False
    )
    banner_url = discord.ui.TextInput(
        label="Banner Image URL (Optional)",
        placeholder="https://example.com/banner.png",
        max_length=300,
        required=False
    )

    def __init__(self, target_channel: discord.TextChannel, studio_message: discord.Message = None):
        super().__init__(title="Draft Server Announcement")
        self.target_channel = target_channel
        self.studio_message = studio_message

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        if not await broadcast_allowed(interaction.client,interaction.user,self.target_channel):
            await interaction.followup.send("Not authorized for the destination.",ephemeral=True)
            return

        if self.studio_message:
            try:
                await self.studio_message.delete()
            except Exception:
                pass

        embed = discord.Embed(
            title=f"📢 {self.announcement_title.value.strip()}",
            description=self.announcement_body.value.strip(),
            color=discord.Color.from_rgb(88, 101, 242),
            timestamp=datetime.now(timezone.utc)
        )

        banner = self.banner_url.value.strip() if self.banner_url.value else ""
        if banner and (banner.startswith("http://") or banner.startswith("https://")):
            embed.set_image(url=banner)
        elif getattr(config, "COLOR_BANNER", None):
            embed.set_image(url=config.COLOR_BANNER)

        if interaction.guild.icon:
            embed.set_thumbnail(url=interaction.guild.icon.url)

        embed.set_footer(
            text=f"Authorized Broadcast by {interaction.user.display_name} • {interaction.guild.name}",
            icon_url=interaction.user.display_avatar.url
        )

        ping_str = resolve_ping_mention(interaction.guild, self.ping_mention.value)

        preview_view = BroadcastConfirmView(
            author=interaction.user,
            target_channel=self.target_channel,
            embed=embed,
            ping_str=ping_str
        )

        preview_text = (
            f"🔍 **Announcement Preview Mode**\n"
            f"• **Target Destination:** {self.target_channel.mention}\n"
            f"• **Assigned Ping:** `{ping_str or 'None'}`\n\n"
            f"Review the embed below and click **Broadcast Now** to publish:"
        )

        await interaction.followup.send(content=preview_text, embed=embed, view=preview_view, ephemeral=True)


class Announcements(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="announce", description="Broadcast a formal server announcement (High Authority only).")
    @app_commands.describe(channel="Target channel for announcement")
    async def slash_announce(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        if not await allowed(self.bot,interaction.user,"broadcast"):
            embed = discord.Embed(
                title="⛔ Authority Clearance Required",
                description="This protocol is strictly reserved for **Administrators**, **Directors**, and **Authority Staff**.",
                color=discord.Color.red()
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        destination = await get_target_channel(self.bot, interaction.guild, channel)
        if not await broadcast_allowed(self.bot,interaction.user,destination):
            await interaction.response.send_message("Not authorized for the destination.",ephemeral=True)
            return
        await interaction.response.send_modal(AnnouncementModal(target_channel=destination))

    @commands.command(name="announce", aliases=["broadcast"])
    async def prefix_announce(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if not await allowed(self.bot,ctx.author,"broadcast"):
            try:
                await ctx.message.delete()
            except Exception:
                pass
            await ctx.send("⛔ **Access Denied:** Only Administrators, Directors, and Authority roles may broadcast.", delete_after=5)
            return

        destination = await get_target_channel(self.bot, ctx.guild, channel)
        if not await broadcast_allowed(self.bot,ctx.author,destination):
            await ctx.send("Not authorized for the destination.")
            return
        try:
            await ctx.message.delete()
        except Exception:
            pass

        embed = discord.Embed(
            title="📢 Launch Announcement Studio",
            description=f"Ready to draft an official broadcast for {destination.mention}.\nClick the button below to open the **Draft Studio**.",
            color=discord.Color.blue()
        )

        view = discord.ui.View(timeout=120)
        btn = discord.ui.Button(label="Open Draft Studio", style=discord.ButtonStyle.primary, emoji="📝")

        studio_msg = None

        async def btn_callback(interaction: discord.Interaction):
            if interaction.user.id != ctx.author.id or not await broadcast_allowed(self.bot,interaction.user,destination):
                await interaction.response.send_message("⛔ Only the command invoker can open this studio prompt.", ephemeral=True)
                return
            await interaction.response.send_modal(AnnouncementModal(target_channel=destination, studio_message=studio_msg))

        btn.callback = btn_callback
        view.add_item(btn)
        studio_msg = await ctx.send(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(Announcements(bot))

