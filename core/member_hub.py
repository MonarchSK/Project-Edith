"""One public entry point for the six owner-selected community panels."""
import discord
import asyncio

from core.presentation import panel_embed
from core.routing import dedicated_backup_guild, is_backup_channel
from core.presentation import make_embed

HUB_NAME = "edith-nexus"
HUB_TITLE = "EDITH // NEXUS"
HUB_TOPIC = "EDITH-managed member hub • identity, birthdays, ranks and commands"
MODULES = {
    "nicknames": ("Nickname Studio", "Change or reset your display name"),
    "colors": ("Color Studio", "Choose or reset your name color"),
    "birthdays": ("Birthday Registry", "Register or check birthdays"),
    "roles": ("Role Nexus", "Interests, pronouns and alerts"),
    "levels": ("Rank Milestones", "View rank, XP and level rewards"),
    "commands": ("Command Matrix", "Browse all EDITH commands"),
}

def hub_embed():
    return panel_embed("nexus", HUB_TITLE,
        "**Your community. One interface.**\nSelect a module below to open your private control panel.")

async def hub_access(dispatcher, interaction):
    guild, member = interaction.guild, interaction.user
    if (not guild or not isinstance(member, discord.Member) or member.bot or member.pending
            or member.guild.id != guild.id or dedicated_backup_guild(guild.id)
            or is_backup_channel(interaction.channel)
            or not await dispatcher.hub_enabled(guild)):
        return False
    channel = await dispatcher.hub_channel(guild, create=False)
    if not channel:
        return False
    perms = channel.permissions_for(member)
    if not (perms.view_channel and perms.read_message_history):
        return False
    welcome = dispatcher.bot.get_cog("Welcome")
    if welcome and await welcome.onboarding_mode(guild.id) == "required":
        role = await welcome.member_role(guild)
        return bool(role and (role in member.roles or member.guild_permissions.administrator))
    return True


async def reboot_access(dispatcher, guild, member, channel):
    """Only the Discord application owner (or team owner) in the actual Nexus."""
    if (not dispatcher or not guild or not isinstance(member, discord.Member)
            or member.bot or member.pending or member.guild.id != guild.id
            or dedicated_backup_guild(guild.id) or not channel or is_backup_channel(channel)
            or not await dispatcher.hub_enabled(guild)):
        return False
    hub = await dispatcher.hub_channel(guild, create=False)
    if not hub or channel.id != hub.id:
        return False
    perms = hub.permissions_for(member)
    if not (perms.view_channel and perms.read_message_history):
        return False
    try:
        app = getattr(dispatcher.bot, "application", None)
        if app is None:
            app = await asyncio.wait_for(dispatcher.bot.application_info(), timeout=5)
        owner_id = app.team.owner_id if app.team else app.owner.id
        return member.id == owner_id
    except (discord.HTTPException, asyncio.TimeoutError, AttributeError):
        return False


def reboot_confirmation():
    return make_embed("EDITH // Reboot", "Restart the bot for all servers? Active music sessions will end. The SQLite database is committed before restart.",
                      tone="warning", section="Owner maintenance")


class RebootConfirmView(discord.ui.View):
    def __init__(self, dispatcher, owner_id, guild_id, channel_id):
        super().__init__(timeout=45)
        self.dispatcher = dispatcher
        self.owner_id, self.guild_id, self.channel_id = owner_id, guild_id, channel_id
        self.used = False

    async def allowed(self, interaction):
        valid = (not self.used and not self.is_finished() and interaction.guild
                 and interaction.guild.id == self.guild_id and interaction.channel
                 and interaction.channel.id == self.channel_id and interaction.user.id == self.owner_id
                 and await reboot_access(self.dispatcher, interaction.guild, interaction.user, interaction.channel))
        valid = valid and not self.used and not self.is_finished()
        if not valid:
            await interaction.response.send_message("This reboot confirmation is unavailable.", ephemeral=True)
        return bool(valid)

    @discord.ui.button(label="Confirm reboot", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not await self.allowed(interaction):
            return
        self.used = True
        if not self.dispatcher.bot.schedule_reboot():
            await interaction.response.edit_message(content="A reboot is already scheduled.", embed=None, view=None)
            self.stop()
            return
        await interaction.response.edit_message(
            embed=make_embed("EDITH // Restart requested", "The bot will reconnect shortly.",
                             tone="warning", section="Owner maintenance"), view=None)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if not await self.allowed(interaction):
            return
        self.used = True
        await interaction.response.edit_message(
            embed=make_embed("Reboot cancelled", "EDITH remains online.", section="Owner maintenance"), view=None)
        self.stop()

def fresh_view(dispatcher, key):
    """Create a per-message view; never mutate the globally registered persistent views."""
    bot = dispatcher.bot
    if key == "nicknames":
        from cogs.nicknames import NicknamePanelView
        return NicknamePanelView(bot.get_cog("Nicknames"))
    if key == "colors":
        from cogs.color_roles import ColorPluginPanel
        return ColorPluginPanel(bot.get_cog("ColorRoles"))
    if key == "birthdays":
        from cogs.birthdays import CleanBirthdayView
        return CleanBirthdayView(bot.get_cog("Birthdays"))
    if key == "roles":
        from cogs.role_hub import NexusView
        return NexusView(bot.get_cog("RoleHub"))
    if key == "levels":
        from cogs.panel_dispatch import ActivityView
        return ActivityView(bot, "levels")
    if key == "commands":
        from core.command_panel import CommandPanel
        return CommandPanel(bot)
    raise ValueError("Unknown module")

class ModuleSelector(discord.ui.Select):
    def __init__(self, dispatcher):
        self.dispatcher = dispatcher
        super().__init__(placeholder="Select a module",
            custom_id="edith:member-nexus:module:v1",
            options=[discord.SelectOption(label=label, value=key, description=description)
                     for key, (label, description) in MODULES.items()])

    async def callback(self, interaction):
        dispatcher = self.dispatcher
        key = self.values[0]
        if key not in MODULES or not await hub_access(dispatcher, interaction):
            return await interaction.response.send_message("Nexus is unavailable here.", ephemeral=True)
        # The birthday roster includes member dates. Do not expose a previously
        # private roster to users who cannot view its original channel.
        if key == "birthdays":
            old = await dispatcher.target(interaction.guild, key)
            if old and not old.permissions_for(interaction.user).view_channel:
                return await interaction.response.send_message("Birthday registry is restricted.", ephemeral=True)
        if key == "roles":
            cog = dispatcher.bot.get_cog("RoleHub")
            if not cog or not await cog.allowed_member(interaction.guild, interaction.user):
                return await interaction.response.send_message("Role Nexus is unavailable.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        content = await dispatcher.content(interaction.guild, key)
        if not content:
            return await interaction.followup.send("Module is unavailable.", ephemeral=True)
        embed, _ = content
        view = fresh_view(dispatcher, key)
        view.timeout = 300
        await interaction.followup.send(embed=embed, view=view, ephemeral=True,
                                       allowed_mentions=discord.AllowedMentions.none())

class MemberHubView(discord.ui.View):
    def __init__(self, dispatcher):
        super().__init__(timeout=None)
        self.dispatcher = dispatcher
        self.add_item(ModuleSelector(dispatcher))
        reboot = discord.ui.Button(label="Reboot bot", emoji="🔄", style=discord.ButtonStyle.secondary,
                                   custom_id="edith:member-nexus:reboot:v1", row=1)
        reboot.callback = self.reboot
        self.add_item(reboot)

    async def reboot(self, interaction):
        if not await reboot_access(self.dispatcher, interaction.guild, interaction.user, interaction.channel):
            return await interaction.response.send_message("Only the application owner can reboot EDITH from Nexus.", ephemeral=True)
        if self.dispatcher.bot.reboot_requested:
            return await interaction.response.send_message("A reboot is already scheduled.", ephemeral=True)
        await interaction.response.send_message(embed=reboot_confirmation(), ephemeral=True,
            view=RebootConfirmView(self.dispatcher, interaction.user.id, interaction.guild.id, interaction.channel.id))
