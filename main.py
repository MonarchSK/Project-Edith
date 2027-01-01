import os
import sys
import time
import asyncio
import traceback
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone
import config
from core.database import open_database, restore_database
from core.settings import GuildSettings
from core.routing import configured_channel, guild_prefixes, resolve_prefix, private_log_channel, dedicated_backup_guild
from core.presentation import make_embed
from core.command_panel import CommandPanel, panel_home, command_groups, PANEL_TITLE
from core.version import VERSION

DB_PATH = getattr(config, "DB_PATH", "bot_database.db")
KEEP_DIAGNOSTIC_REPORTS_COUNT = 3

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.voice_states = True


async def generate_command_directory_embed(bot: commands.Bot, guild: discord.Guild) -> discord.Embed:
    """Show registered command names in compact, stable feature groups."""
    prefixes = await guild_prefixes(bot, guild)
    prefix_display = " or ".join(f"`{prefix}`" for prefix in prefixes)
    prefix = prefixes[0]
    embed = make_embed(
        "EDITH command directory",
        f"**{discord.utils.escape_markdown(guild.name)}**\n"
        f"Prefix: {prefix_display} • Slash: `/`\n"
        f"Use `{prefix}help` or `/help` to open this directory.\n"
        "Commands marked with both forms support either. Staff and feature-specific restrictions still apply.",
        section=f"Commands • {VERSION}",
    )
    groups, all_prefix, slash_commands = command_groups(bot)
    slash = set(slash_commands)
    def render(names):
        items = []
        for name in sorted(names):
            if name in slash and name in all_prefix:
                items.append(f"`{prefix}{name}` / `/{name}`")
            elif name in slash:
                items.append(f"`/{name}`")
            else:
                items.append(f"`{prefix}{name}`")
        return items
    def add_section(label, names):
        chunk = ""
        for item in render(names):
            candidate = f"{chunk} · {item}" if chunk else item
            if len(candidate) > 1024:
                embed.add_field(name=label, value=chunk, inline=False)
                chunk = item
            else:
                chunk = candidate
        if chunk:
            embed.add_field(name=label, value=chunk, inline=False)
    for label, names in groups.items():
        add_section(label, names)
    return embed


async def resolve_or_create_commands_channel(bot, guild: discord.Guild, *, create=False) -> discord.TextChannel | None:
    """Find an existing channel; provision only on an explicit administrator request."""
    if dedicated_backup_guild(guild.id):
        return None
    channel = await configured_channel(bot, guild, "commands")
    if channel:
        return channel

    if bot.guild_settings and await bot.guild_settings.get(guild.id, "commands") is not None:
        return None

    candidates = [
        "bot-commands", "commands", "bot-cmd", "bot-directives",
        "cmd-list", "bot-spam", "terminal", "directives"
    ]
    for c in guild.text_channels:
        lower_name = c.name.lower()
        if c.id != config.BACKUP_CHANNEL_ID and any(term in lower_name for term in candidates):
            return c

    if not create:
        return None

    target_category = None
    for cat in guild.categories:
        if any(keyword in cat.name.upper() for keyword in ["BACKUP", "CONTROL", "BOT", "SYSTEM", "GENERAL"]):
            target_category = cat
            break

    try:
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, manage_messages=True)
        }
        channel = await guild.create_text_channel(
            name="bot-commands",
            category=target_category,
            overwrites=overwrites,
            topic="Official bot commands hub. Dynamic command matrix updates here automatically."
        )
        print(f"[AUTO-CHANNEL] Provisioned #{channel.name} in {guild.name}")
        return channel
    except Exception as e:
        print(f"[AUTO-CHANNEL ERROR] Could not auto-create #bot-commands in {guild.name}: {e}")
        return None


async def update_command_channel_panel(bot: commands.Bot, guild: discord.Guild, *, create=False) -> tuple[bool, str]:
    """Refresh the existing panel or post one in the chosen channel."""
    dispatcher = bot.get_cog("PanelDispatch")
    if dispatcher and await dispatcher.hub_enabled(guild):
        async with dispatcher.locks[guild.id]:
            try:
                result = await dispatcher.refresh_member_hub(guild)
            except discord.HTTPException:
                result = None
        return (True, f"EDITH Nexus {result}.") if result else (False, "EDITH Nexus unavailable; existing panels preserved.")
    channel = await resolve_or_create_commands_channel(bot, guild, create=create)
    if not channel:
        return False, "No commands channel is available. Configure one with /serverconfig."

    perms = channel.permissions_for(guild.me)
    if not perms.send_messages or not perms.embed_links:
        return False, f"Missing Send Messages or Embed Links permissions in #{channel.name}."

    embed = await panel_home(bot, guild)
    view = CommandPanel(bot)

    try:
        target_msg = None

        try:
            async for p in channel.pins():
                if p.author == bot.user and p.embeds:
                    title = p.embeds[0].title or ""
                    if any(term in title for term in ["Active Command Roster", "Command Matrix", "Command Roster", "EDITH command directory", "EDITH · Commands", PANEL_TITLE]):
                        target_msg = p
                        break
        except Exception:
            pass

        if not target_msg:
            async for msg in channel.history(limit=50):
                if msg.author == bot.user and msg.embeds:
                    title = msg.embeds[0].title or ""
                    if any(term in title for term in ["Active Command Roster", "Command Matrix", "Command Roster", "EDITH command directory", "EDITH · Commands", PANEL_TITLE]):
                        target_msg = msg
                        break

        if target_msg:
            await target_msg.edit(embed=embed, view=view)
            return True, f"Successfully edited existing command panel in #{channel.name} (ID: `{target_msg.id}`)."
        else:
            new_msg = await channel.send(embed=embed, view=view)
            if perms.manage_messages:
                try:
                    await new_msg.pin(reason="Persistent Command Roster")
                except Exception:
                    pass
            return True, f"Created and pinned a fresh command panel in #{channel.name} (ID: `{new_msg.id}`)."
    except Exception as e:
        return False, f"Error updating #{channel.name}: {e}"


async def prune_stale_diagnostic_reports(channel: discord.TextChannel, bot_user: discord.ClientUser):
    """Retains strictly the newest 3 startup/restore report embeds and deletes older ones."""
    try:
        startup_messages = []
        async for msg in channel.history(limit=50):
            if msg.author == bot_user and msg.embeds:
                embed_title = msg.embeds[0].title or ""
                if "Startup Self-Test" in embed_title or "Operational Report" in embed_title:
                    startup_messages.append(msg)

        startup_messages.sort(key=lambda m: m.created_at, reverse=True)
        to_delete = startup_messages[KEEP_DIAGNOSTIC_REPORTS_COUNT - 1:]

        for old_msg in to_delete:
            try:
                await old_msg.delete()
                await asyncio.sleep(0.4)
            except discord.NotFound:
                pass
            except Exception as e:
                print(f"[REPORT PRUNE ERROR] {e}")

        if to_delete:
            print(f"[CLEANUP] Pruned {len(to_delete)} older diagnostic startup reports from #{channel.name}")
    except Exception as e:
        print(f"[REPORT CLEANUP ERROR] {e}")


class UtilityBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=resolve_prefix,
            intents=intents,
            help_command=None
        )
        self.db: aiosqlite.Connection | None = None
        self.guild_settings: GuildSettings | None = None
        self.db_path: str = DB_PATH
        self._extensions_loaded = False
        self._initial_ready_done = False
        self.reboot_requested = False
        self.reboot_task = None
        self.boot_start_time = time.time()
        self.cog_load_status = {}
        self.slash_sync_count = 0
        self.slash_command_ids = {}
        self.restore_report = {
            "success": False,
            "filename": None,
            "timestamp": None,
            "filesize_kb": 0.0,
            "is_fresh": False,
            "error": None
        }

    async def refresh_command_panel(self, guild):
        return await update_command_channel_panel(self, guild)

    async def restore_database_from_discord(self):
        self.restore_report = await restore_database(
            self, self.db_path, config.BACKUP_CHANNEL_ID,
            operator_guild_id=config.OPERATOR_BACKUP_GUILD_ID,
            import_message_id=config.BACKUP_IMPORT_MESSAGE_ID,
            require_restore=config.BACKUP_REQUIRE_RESTORE,
            legacy_guild_id=config.LEGACY_GUILD_ID,
        )

    async def setup_hook(self):
        await self.restore_database_from_discord()
        self.db = await open_database(self.db_path, config.LEGACY_GUILD_ID)
        self.guild_settings = GuildSettings(self.db)

        # Dynamic cog loading with duplicate protection
        if not self._extensions_loaded:
            cogs_dir = os.path.join(os.path.dirname(__file__), "cogs")
            if os.path.exists(cogs_dir):
                for filename in sorted(os.listdir(cogs_dir)):
                    if filename.endswith(".py") and not filename.startswith("__"):
                        cog_name = f"cogs.{filename[:-3]}"
                        if cog_name not in self.extensions:
                            try:
                                await self.load_extension(cog_name)
                                self.cog_load_status[filename[:-3]] = "OK"
                                print(f"[COG LOADED] {cog_name}")
                            except Exception as e:
                                self.cog_load_status[filename[:-3]] = f"FAILED: {e}"
                                print(f"[COG ERROR] Failed loading {cog_name}: {e}", file=sys.stderr)
            self._extensions_loaded = True

        self.add_view(CommandPanel(self))

        # Global slash command sync
        try:
            synced = await self.tree.sync()
            self.slash_sync_count = len(synced)
            self.slash_command_ids = {c.name: c.id for c in synced}
            print(f"[SLASH] Globally synced {len(synced)} slash commands.")
        except Exception as e:
            self.slash_sync_count = -1
            print(f"[SLASH ERROR] Slash command sync failed: {e}", file=sys.stderr)

        self.tree.on_error = self.on_tree_error
        self.tree.interaction_check = self.guild_interaction_check
        self.add_check(lambda ctx: ctx.guild is not None)

    async def guild_interaction_check(self, interaction):
        if interaction.guild is None:
            await interaction.response.send_message("EDITH commands are available in servers only.", ephemeral=True)
            return False
        return True

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        orig = getattr(error, "original", error)
        if isinstance(orig, app_commands.MissingPermissions):
            msg = "⛔ **Access Denied:** You lack the required permissions for this slash directive."
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(msg, ephemeral=True)
                else:
                    await interaction.followup.send(msg, ephemeral=True)
            except Exception:
                pass
            return

        err_tb = "".join(traceback.format_exception(type(orig), orig, orig.__traceback__))
        print(f"[SLASH ERROR in /{interaction.command.name if interaction.command else 'Unknown'}] {err_tb}", file=sys.stderr)

        msg = "Something went wrong while running this command."
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(msg, ephemeral=True)
            else:
                await interaction.followup.send(msg, ephemeral=True)
        except Exception:
            pass

        if interaction.guild:
            err_chan = await self.get_or_create_error_log_channel(interaction.guild)
            if err_chan:
                embed = discord.Embed(
                    title=f"⚠️ Slash Command Error: `/{interaction.command.name if interaction.command else 'Unknown'}`",
                    description=f"**User:** {interaction.user.mention} (`{interaction.user.id}`)\n**Channel:** {interaction.channel.mention}\n```python\n{type(orig).__name__}\n```",
                    color=discord.Color.red(),
                    timestamp=datetime.now(timezone.utc)
                )
                try:
                    await err_chan.send(embed=embed)
                except Exception:
                    pass

    async def get_or_create_error_log_channel(self, guild: discord.Guild) -> discord.TextChannel | None:
        channel = await configured_channel(self, guild, "errors")
        if channel:
            return channel

        if self.guild_settings and await self.guild_settings.get(guild.id, "errors") is not None:
            return None

        for chan in guild.text_channels:
            if chan.name in ["bot-errors", "bot-error-logs", "error-logs", "edith-errors"] and private_log_channel(chan,guild):
                return chan

        return None

    async def run_diagnostic_suite(self, guild: discord.Guild) -> tuple[discord.Embed, bool]:
        tests = []
        overall_healthy = True

        try:
            start_t = time.perf_counter()
            async with self.db.execute("SELECT 1") as cursor:
                row = await cursor.fetchone()
            db_ms = round((time.perf_counter() - start_t) * 1000, 2)
            if row and row[0] == 1:
                tests.append(("Database Engine", f"✅ PASS ({db_ms}ms)"))
            else:
                tests.append(("Database Engine", "❌ FAIL"))
                overall_healthy = False
        except Exception as e:
            tests.append(("Database Engine", f"❌ FAIL ({e})"))
            overall_healthy = False

        director_name = getattr(config, "DIRECTOR_ROLE_NAME", "Director")
        director_role = discord.utils.get(guild.roles, name=director_name)
        if director_role:
            tests.append(("Authority Hierarchy", f"✅ PASS (@{director_name})"))
        else:
            tests.append(("Authority Hierarchy", f"⚠️ WARN (@{director_name} missing)"))

        failed_cogs = [name for name, status in self.cog_load_status.items() if status != "OK"]
        if not failed_cogs:
            tests.append(("Plugin Cog Suite", f"✅ PASS ({len(self.cog_load_status)} active)"))
        else:
            tests.append(("Plugin Cog Suite", f"❌ FAIL ({', '.join(failed_cogs)})"))
            overall_healthy = False

        boot_duration = round(time.time() - self.boot_start_time, 2)

        embed = discord.Embed(
            title="🛠️ Edith Subsystem Startup Self-Test",
            description=(
                f"**Environment:** Python on Render\n"
                f"**Guild Scope:** {guild.name} (`{guild.id}`)\n"
                f"**Boot Elapsed:** `{boot_duration}s` • **Gateway Latency:** `{round(self.latency * 1000, 1)}ms`"
            ),
            color=discord.Color.green() if overall_healthy else discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )

        for name, result in tests:
            embed.add_field(name=name, value=result, inline=True)

        embed.set_footer(
            text=f"Project-Edith • Startup Diagnostics | Status: {'ALL SYSTEMS GO' if overall_healthy else 'OPERATING WITH WARNINGS'}"
        )
        return embed, overall_healthy

    async def on_ready(self):
        print(f"[READY] Operational as {self.user} (ID: {self.user.id})")
        await self.change_presence(
            activity=discord.Activity(type=discord.ActivityType.watching, name="/help • EDITH 2.0")
        )

        if self._initial_ready_done:
            return
        self._initial_ready_done = True

        for guild in self.guilds:
            dispatcher=self.get_cog("PanelDispatch")
            try:
                if dispatcher:
                    await dispatcher.prepare(guild)
            except Exception as e:
                print(f"[AUTO-DISPATCH PREP ERROR in {guild.id}] {type(e).__name__}")
            try:
                manager=self.get_cog("RoleManager")
                if manager:
                    result=await manager.startup(guild)
                    print(f"[ROLE SETUP in {guild.id}] {result}")
            except Exception as e:
                print(f"[ROLE SETUP ERROR in {guild.id}] {type(e).__name__}")
            dispatched=False
            try:
                if dispatcher and await dispatcher.enabled(guild):
                    await dispatcher.dispatch(guild)
                    dispatched=True
            except Exception as e:
                print(f"[AUTO-DISPATCH ERROR in {guild.id}] {type(e).__name__}")
            try:
                hub=self.get_cog("RoleHub")
                if not dispatched and hub and await hub.refresh(guild):
                    print(f"[ROLE NEXUS in {guild.id}] Panel refreshed")
            except Exception as e:
                print(f"[ROLE NEXUS ERROR in {guild.id}] {type(e).__name__}")
            try:
                if not dispatched:
                    success, msg = await update_command_channel_panel(self, guild)
                    print(f"[AUTO-PANEL in {guild.name}] {msg}")
            except Exception as e:
                print(f"[AUTO-PANEL ERROR in {guild.name}] {e}")

            err_channel = await self.get_or_create_error_log_channel(guild)
            if err_channel:
                try:
                    await prune_stale_diagnostic_reports(err_channel, self.user)
                    report_embed, _ = await self.run_diagnostic_suite(guild)
                    await err_channel.send(embed=report_embed)
                except Exception as e:
                    print(f"[DIAGNOSTICS DISPATCH ERROR] {e}")

    async def on_command_error(self, ctx: commands.Context, error: Exception):
        orig = getattr(error, "original", error)
        if isinstance(orig, commands.CommandNotFound):
            return
        if ctx.guild is None:
            await ctx.send("EDITH commands are available in servers only.")
            return
        if isinstance(orig, commands.MissingPermissions):
            await ctx.send("⛔ **Access Denied:** You do not have the required permissions.", delete_after=5)
            return

        if isinstance(orig, commands.MissingRequiredArgument):
            await ctx.send(f"❌ Missing required parameter: `{orig.param.name}`. Try the slash command menu for supported options.", delete_after=6)
            return

        err_tb = "".join(traceback.format_exception(type(orig), orig, orig.__traceback__))
        print(f"[COMMAND ERROR in {ctx.command}] {err_tb}", file=sys.stderr)

        err_chan = await self.get_or_create_error_log_channel(ctx.guild)
        if err_chan:
            embed = discord.Embed(
                title=f"⚠️ Command Failure: `.{ctx.command}`",
                description=f"**User:** {ctx.author.mention} (`{ctx.author.id}`)\n**Channel:** {ctx.channel.mention}\n```python\n{type(orig).__name__}\n```",
                color=discord.Color.red(),
                timestamp=datetime.now(timezone.utc)
            )
            try:
                await err_chan.send(embed=embed)
            except Exception:
                pass

        await ctx.send(f"Something went wrong while running `.{ctx.command}`.", delete_after=6)

    def schedule_reboot(self):
        if self.reboot_requested or self.is_closed():
            return False
        self.reboot_requested = True
        self.reboot_task = asyncio.create_task(self._graceful_reboot())
        return True

    async def _graceful_reboot(self):
        await asyncio.sleep(2)
        print("[REBOOT] Owner-confirmed restart; closing gateway and database.", flush=True)
        await self.close()

    async def close(self):
        try:
            # Stop cogs and gateway before closing their shared connection.
            await super().close()
        finally:
            if self.db is not None:
                db, self.db = self.db, None
                try:
                    await db.commit()
                finally:
                    await db.close()


bot = UtilityBot()


@bot.hybrid_command(name="updatepanel", aliases=["refreshpanel", "fixpanel"], description="Administrator: refresh the command center in your configured channel.")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def manual_update_panel(ctx: commands.Context):
    """Forces an immediate refresh of the command directory in the bot commands channel."""
    await ctx.defer(ephemeral=True)
    msg = await ctx.send("Locating commands channel and refreshing panel...", ephemeral=True)
    success, detail = await update_command_channel_panel(bot, ctx.guild, create=True)
    if success:
        await msg.edit(content=f"✅ **Panel Updated:** {detail}")
    else:
        await msg.edit(content=f"❌ **Panel Update Failed:** {detail}")


@bot.command(name="sync")
@commands.is_owner()
async def instant_sync(ctx: commands.Context):
    """Syncs global slash commands and clears duplicate guild-scoped copies."""
    msg = await ctx.send("⏳ Synchronizing slash commands and updating command roster...")
    try:
        bot.tree.clear_commands(guild=ctx.guild)
        await bot.tree.sync(guild=ctx.guild)
        synced = await bot.tree.sync()
        bot.slash_command_ids = {c.name: c.id for c in synced}

        success, detail = await update_command_channel_panel(bot, ctx.guild)

        status_text = f"✅ **Synced {len(synced)} global slash commands!**"
        if success:
            status_text += f"\n📋 **Directory:** {detail}"
        else:
            status_text += f"\n⚠️ **Directory Warning:** {detail}"

        await msg.edit(content=status_text)
    except Exception as e:
        await msg.edit(content=f"❌ Sync failed: `{e}`")


@bot.command(name="list", aliases=["commands", "help"])
async def list_commands(ctx: commands.Context):
    """Generates an on-demand command directory embed in the active channel."""
    embed = await panel_home(bot, ctx.guild)
    await ctx.send(embed=embed, view=CommandPanel(bot))


@bot.tree.command(name="help", description="View EDITH's command directory.")
async def slash_help(interaction: discord.Interaction):
    await interaction.response.send_message(
        embed=await panel_home(bot, interaction.guild), view=CommandPanel(bot), ephemeral=True)


@bot.hybrid_command(name="panel", description="Open the interactive EDITH command center.")
@commands.guild_only()
async def command_panel(ctx):
    await ctx.defer(ephemeral=True)
    from core.routing import is_backup_channel
    if dedicated_backup_guild(ctx.guild.id) or is_backup_channel(ctx.channel):
        return await ctx.send("Command center is unavailable here.", ephemeral=True)
    dispatcher = bot.get_cog("PanelDispatch")
    if dispatcher and await dispatcher.hub_enabled(ctx.guild):
        from core.member_hub import MemberHubView, hub_embed
        channel = await dispatcher.hub_channel(ctx.guild, create=False)
        if channel:
            perms = channel.permissions_for(ctx.author)
            if perms.view_channel and perms.read_message_history:
                await ctx.send(embed=hub_embed(), view=MemberHubView(dispatcher), ephemeral=True)
                return
    await ctx.send(embed=await panel_home(bot, ctx.guild), view=CommandPanel(bot), ephemeral=True)

@bot.hybrid_command(name="version", description="Show the current EDITH release.")
async def version_command(ctx: commands.Context):
    await ctx.send(embed=make_embed("EDITH " + VERSION,
        "Release candidate. Live deployment and validation are separate.",
        section="Version"), ephemeral=True)


@bot.hybrid_command(name="reboot", description="Owner: restart EDITH from Nexus.")
@commands.guild_only()
async def reboot_command(ctx: commands.Context):
    from core.member_hub import reboot_access, reboot_confirmation, RebootConfirmView
    dispatcher = bot.get_cog("PanelDispatch")
    await ctx.defer(ephemeral=True)
    if not await reboot_access(dispatcher, ctx.guild, ctx.author, ctx.channel):
        return await ctx.send("Only the application owner can reboot EDITH from Nexus.", ephemeral=True)
    if bot.reboot_requested:
        return await ctx.send("A reboot is already scheduled.", ephemeral=True)
    await ctx.send(embed=reboot_confirmation(), ephemeral=True,
                   view=RebootConfirmView(dispatcher, ctx.author.id, ctx.guild.id, ctx.channel.id))


async def main():
    token = getattr(config, "TOKEN", None) or os.getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("CRITICAL: DISCORD_TOKEN is missing from config.py and environment variables.")
    async with bot:
        await bot.start(token)
        if bot.reboot_task is not None:
            await bot.reboot_task
    return bot.reboot_requested


if __name__ == "__main__":
    try:
        if asyncio.run(main()):
            print("[REBOOT] Relaunching EDITH process.", flush=True)
            os.execv(sys.executable, [sys.executable, *sys.argv])
    except (KeyboardInterrupt, SystemExit):
        print("[SHUTDOWN] Bot process terminated cleanly.")

