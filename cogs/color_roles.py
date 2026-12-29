import re
import discord
from discord import app_commands
from discord.ext import commands
import config
from core.security import unique_named_role
from core.role_hub import NEON, safe_public_role
from core.routing import dedicated_backup_guild, is_backup_channel


class HexColorModal(discord.ui.Modal, title="EDITH · Hex"):
    hex_code = discord.ui.TextInput(
        label="Hex Color Code",
        placeholder="#RRGGBB (e.g. #FF5733 or #3498DB)",
        min_length=3,
        max_length=7,
        required=True
    )

    def __init__(self, cog, hub=None):
        super().__init__()
        self.cog = cog
        self.hub = hub

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not await self.cog.member_allowed(interaction):
            return await interaction.followup.send("Color studio is unavailable.",ephemeral=True)
        if self.hub and not await self.hub.allowed_member(interaction.guild,interaction.user):
            return await interaction.followup.send("Role Nexus is unavailable.",ephemeral=True)
        raw_hex = self.hex_code.value.strip().lstrip("#")

        # Support 3-digit shorthand (e.g. F00 -> FF0000)
        if len(raw_hex) == 3:
            raw_hex = "".join([c * 2 for c in raw_hex])

        if not re.fullmatch(r"^[0-9a-fA-F]{6}$", raw_hex):
            await interaction.followup.send("❌ Invalid hex format. Please use standard 6-digit hex codes like `#3498DB` or `#FF5733`.", ephemeral=True)
            return

        try:
            color_int = int(raw_hex, 16)
        except ValueError:
            await interaction.followup.send("❌ Could not parse color code.", ephemeral=True)
            return

        # Discord interprets exact 0 (#000000) as transparent default color
        if color_int == 0:
            color_int = 0x000001

        role_name = f"Custom #{raw_hex.upper()}"
        member = interaction.user


        guild = interaction.guild
        custom_role = unique_named_role(guild,role_name)
        if not custom_role and any(r.name.casefold()==role_name.casefold() for r in guild.roles):
            return await interaction.followup.send("Ambiguous color role. Ask an administrator.",ephemeral=True)

        if not custom_role:
            try:
                custom_role = await guild.create_role(
                    name=role_name,
                    color=discord.Color(color_int),
                    reason=f"Custom color for {member.name}"
                )
            except discord.Forbidden:
                await interaction.followup.send("⚠️ Bot lacks permission to create or position roles.", ephemeral=True)
                return
            except Exception as e:
                print(f"[HEX ROLE CREATION ERROR] {e}")

        if not await self.cog.color_safe(guild,custom_role):
            return await interaction.followup.send("Unsafe color role permissions or hierarchy.",ephemeral=True)
        try:
            await member.add_roles(custom_role, reason="User applied custom hex color")
            await self.cog.strip_existing_color_roles(member,except_id=custom_role.id)
            await interaction.followup.send(f"✨ Custom color **#{raw_hex.upper()}** assigned successfully!", ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("⚠️ Failed assigning role. Ensure Edith's role is positioned above the color roles.", ephemeral=True)


class ColorDropdown(discord.ui.Select):
    def __init__(self, cog):
        self.cog = cog
        options = []
        palette = getattr(config, "COLOR_PALETTE", {})
        for name, data in palette.items():
            emoji = data[1] if isinstance(data, (list, tuple)) and len(data) > 1 else "🎨"
            options.append(
                discord.SelectOption(
                    label=name,
                    value=name,
                    emoji=emoji
                )
            )

        options.append(
            discord.SelectOption(
                label="Clear",
                value="REMOVE",
                emoji=None
            )
        )

        super().__init__(
            placeholder="Select color",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="color_palette_select"
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not await self.cog.member_allowed(interaction):
            return await interaction.followup.send("Color studio is unavailable.",ephemeral=True)
        choice = self.values[0]
        member = interaction.user

        if choice == "REMOVE":
            try:
                await self.cog.strip_existing_color_roles(member)
            except discord.HTTPException:
                return await interaction.followup.send("Color reset incomplete.",ephemeral=True)
            await interaction.followup.send("Color cleared.", ephemeral=True)
            return
        if choice not in config.COLOR_PALETTE:
            return await interaction.followup.send("Invalid color.",ephemeral=True)

        guild = interaction.guild
        target_role = unique_named_role(guild,choice)
        if not target_role and any(r.name.casefold()==choice.casefold() for r in guild.roles):
            return await interaction.followup.send("Ambiguous color role.",ephemeral=True)
        palette = getattr(config, "COLOR_PALETTE", {})

        if not target_role and choice in palette:
            hex_val, _ = palette[choice]
            try:
                target_role = await guild.create_role(
                    name=choice,
                    color=discord.Color(hex_val),
                    reason="Auto-created preset color role"
                )
            except discord.Forbidden:
                await interaction.followup.send("⚠️ Missing `Manage Roles` permission to create preset color.", ephemeral=True)
                return

        if not target_role:
            await interaction.followup.send("❌ Target color role could not be resolved.", ephemeral=True)
            return

        if not await self.cog.color_safe(guild,target_role):
            return await interaction.followup.send("Unsafe color role permissions or hierarchy.",ephemeral=True)
        try:
            await member.add_roles(target_role, reason="User selected preset color")
            await self.cog.strip_existing_color_roles(member,except_id=target_role.id)
            emoji = palette.get(choice, (None, "✨"))[1]
            await interaction.followup.send(f"{emoji} Equipped **{choice}** role!", ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("⚠️ Hierarchy error: Move Edith's bot role higher than color roles.", ephemeral=True)


class ColorPluginPanel(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(ColorDropdown(cog))

    @discord.ui.button(label="Custom hex", style=discord.ButtonStyle.secondary, custom_id="custom_hex_btn")
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.cog.member_allowed(interaction):
            return await interaction.response.send_message("Color studio is unavailable.",ephemeral=True)
        await interaction.response.send_modal(HexColorModal(self.cog))

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.secondary, custom_id="reset_color_btn")
    async def reset(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        if not await self.cog.member_allowed(interaction):
            return await interaction.followup.send("Color studio is unavailable.",ephemeral=True)
        try:
            await self.cog.strip_existing_color_roles(interaction.user, purge_empty_custom=True)
        except discord.HTTPException:
            return await interaction.followup.send("Color reset incomplete.",ephemeral=True)
        await interaction.followup.send("Color cleared.", ephemeral=True)


class ColorRoles(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_view = ColorPluginPanel(self)

    async def cog_load(self):
        """Self-registers persistent view once to ensure buttons and select menus stay alive after reboot."""
        self.bot.add_view(self.active_view)

    async def member_allowed(self,interaction):
        guild=interaction.guild; member=interaction.user
        if not guild or not isinstance(member,discord.Member) or member.bot or member.pending or dedicated_backup_guild(guild.id) or is_backup_channel(interaction.channel):
            return False
        if await self.bot.guild_settings.get(guild.id,"onboarding_mode","off")=="required":
            welcome=self.bot.get_cog("Welcome")
            role=await welcome.member_role(guild) if welcome else None
            if role is None or role not in member.roles:
                return False
        return True

    async def color_safe(self,guild,role):
        if not await safe_public_role(self.bot,guild,role):
            return False
        if guild.me.guild_permissions.manage_guild:
            try:
                rules=await guild.fetch_automod_rules()
            except discord.HTTPException:
                return False
            if any(role.id in rule.exempt_role_ids for rule in rules):
                return False
        return True

    async def strip_existing_color_roles(self, member: discord.Member, purge_empty_custom: bool = False, except_id=None):
        palette = getattr(config, "COLOR_PALETTE", {})
        to_strip = [r for r in member.roles if (r.name in palette or r.name.startswith("Custom #"))
                    and r.id!=except_id and await self.color_safe(member.guild,r)]
        if to_strip:
            await member.remove_roles(*to_strip, reason="Clearing color roles")

    def create_panel_embed(self) -> discord.Embed:
        embed = discord.Embed(title="EDITH · Color Studio", color=NEON, description="**Personalize your profile.**\nSelect a preset, enter a custom hex code, or reset your color.")
        embed.set_image(url=config.COLOR_BANNER)
        return embed

    def compact_view(self):
        view=ColorPluginPanel(self)
        return view

    @commands.command(name="color_panel")
    @commands.has_permissions(manage_roles=True)
    async def prefix_panel(self, ctx: commands.Context):
        if not ctx.guild or dedicated_backup_guild(ctx.guild.id) or is_backup_channel(ctx.channel):
            return
        try:
            await ctx.message.delete()
        except Exception:
            pass
        await ctx.channel.send(embed=self.create_panel_embed(), view=self.compact_view())

    @app_commands.command(name="color_panel", description="Deploy the Color Studio Plugin.")
    @app_commands.checks.has_permissions(manage_roles=True)
    async def slash_panel(self, interaction: discord.Interaction):
        if not interaction.guild or dedicated_backup_guild(interaction.guild.id) or is_backup_channel(interaction.channel):
            return await interaction.response.send_message("Unavailable here.",ephemeral=True)
        await interaction.channel.send(embed=self.create_panel_embed(), view=self.compact_view())
        await interaction.response.send_message("Color panel posted.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(ColorRoles(bot))

