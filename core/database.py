"""SQLite lifecycle, versioned migrations and non-destructive backup recovery."""
from __future__ import annotations

import asyncio
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile

import discord

from core.schema import BASE_SCHEMA
from core.bump_rewards import init_bump_schema
from core.giveaway_store import init_giveaway_schema
from core.competition_store import init_competition_schema
from core.ai_store import init_ai_schema
from core.onboarding import init_onboarding_schema
from dashboard.store import init_dashboard_schema
from core.guild_migration import migrate_guild_schema
from core.activity_stats import init_activity_schema

SCHEMA_VERSION = 2
LEGACY_TABLES = frozenset({
    "birthdays", "confessions", "levels", "bump_status", "revive_status",
    "warnings", "afk_users", "tickets", "private_vcs",
})


def validate_database(path: str | Path) -> None:
    """Reject empty, corrupt, unrelated or unsupported databases without editing them."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError("Database is missing or empty")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError(f"Unsupported database schema version {version}")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        if not LEGACY_TABLES.intersection(tables):
            raise ValueError("Database contains no recognized EDITH tables")


def initialize_database(path: str | Path, legacy_guild_id: int = 0) -> None:
    """Upgrade additively in one transaction; retain all existing rows and IDs."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        validate_database(path)
    with closing(sqlite3.connect(path, timeout=30)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ValueError(f"Unsupported database schema version {version}")
            for statement in BASE_SCHEMA:
                conn.execute(statement)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(bump_status)")}
            if "pre_reminder_sent" not in columns:
                conn.execute("ALTER TABLE bump_status ADD COLUMN pre_reminder_sent INTEGER DEFAULT 0")
            conn.execute("""CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER NOT NULL,
                setting_key TEXT NOT NULL,
                setting_value TEXT NOT NULL,
                PRIMARY KEY (guild_id, setting_key)
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_warnings_guild_user ON warnings(guild_id, user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tickets_guild_user ON tickets(guild_id, user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_private_vcs_guild_owner ON private_vcs(guild_id, owner_id)")
            migrate_guild_schema(conn, version, legacy_guild_id)
            init_bump_schema(conn)
            init_giveaway_schema(conn)
            init_competition_schema(conn)
            init_ai_schema(conn)
            init_dashboard_schema(conn)
            init_onboarding_schema(conn)
            init_activity_schema(conn)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def create_snapshot(path: str | Path) -> str:
    """Use SQLite's online backup API to capture committed WAL data safely."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError("Active database does not exist")
    fd, tmp = tempfile.mkstemp(prefix=".edith-backup-", suffix=".db", dir=path.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as src:
            with closing(sqlite3.connect(tmp, timeout=30)) as dst:
                src.backup(dst, pages=100)
        validate_database(tmp)
        return tmp
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


async def open_database(path: str | Path, legacy_guild_id: int = 0):
    """Prepare the legacy-compatible database before the cogs receive it."""
    import aiosqlite

    await asyncio.to_thread(initialize_database, path, legacy_guild_id)
    db = await aiosqlite.connect(path, timeout=30)
    try:
        await db.execute("PRAGMA busy_timeout=30000")
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        return db
    except BaseException:
        await db.close()
        raise


async def restore_database(bot, path: str | Path, backup_channel_id: int, *,
                           operator_guild_id: int = 0, import_message_id: int = 0,
                           require_restore: bool = False, legacy_guild_id: int = 0) -> dict:
    """Keep local storage first; optionally bootstrap a specifically selected owner upload."""
    path = Path(path)
    report = dict(success=False, filename=None, timestamp=None, filesize_kb=0.0,
                  is_fresh=False, local=False, imported=False, error=None)
    if path.exists():
        await asyncio.to_thread(validate_database, path)
        report["local"] = True
        print("[RESTORE] Retained existing local database.")
        if import_message_id:
            print("[RESTORE] Explicit import skipped because DB_PATH already exists; use a new path to migrate without overwriting.")
        return report

    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise RuntimeError("Database is missing but SQLite sidecar files exist; recover manually.")
    if not backup_channel_id:
        if import_message_id or require_restore:
            raise RuntimeError("Backup recovery is required but no backup channel is configured.")
        report["is_fresh"] = True
        return report

    path.parent.mkdir(parents=True, exist_ok=True)
    channel = bot.get_channel(backup_channel_id) or await bot.fetch_channel(backup_channel_id)
    if not callable(getattr(channel, "history", None)):
        raise RuntimeError("Configured backup channel is not readable.")

    if import_message_id or require_restore:
        # setup_hook runs before the gateway populates the guild cache. Fetch the guild
        # explicitly and require a direct @everyone deny in the configured text channel.
        if (not operator_guild_id or not isinstance(channel, discord.TextChannel)
                or channel.guild.id != operator_guild_id):
            raise RuntimeError("Backup recovery requires the configured private operator vault.")
        vault = await bot.fetch_guild(operator_guild_id)
        if (vault.id != operator_guild_id or not vault.default_role
                or channel.overwrites_for(vault.default_role).view_channel is not False):
            raise RuntimeError("Backup vault must explicitly deny View Channel to @everyone.")
        if import_message_id and not legacy_guild_id:
            raise RuntimeError("Set LEGACY_GUILD_ID before importing an old database.")

    async def install(message, attachment, *, imported=False):
        fd, tmp = tempfile.mkstemp(prefix=".edith-restore-", suffix=".db", dir=path.parent)
        os.close(fd)
        try:
            await attachment.save(tmp)
            await asyncio.to_thread(validate_database, tmp)
            if imported:
                # Complete migration on the temporary copy before installing it.
                await asyncio.to_thread(initialize_database, tmp, legacy_guild_id)
            # No-clobber installation: never replace an existing local database.
            os.link(tmp, path)
        except FileExistsError:
            raise RuntimeError("Local database appeared during recovery; refusing to overwrite.")
        finally:
            Path(tmp).unlink(missing_ok=True)
        report.update(success=True, imported=imported, filename=attachment.filename,
                      timestamp=message.created_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
                      filesize_kb=round(path.stat().st_size / 1024, 2))
        return report

    rejected = 0
    scanned = 0
    async for message in channel.history(limit=100):
        scanned += 1
        # An explicit import is a cutover boundary. Prefer bot snapshots posted after it.
        if import_message_id and message.id <= import_message_id:
            break
        if message.author.id != bot.user.id or getattr(message, "webhook_id", None):
            continue
        for attachment in message.attachments:
            if not attachment.filename.lower().endswith(".db"):
                continue
            try:
                await install(message, attachment)
            except (OSError, sqlite3.Error, ValueError) as exc:
                rejected += 1
                print(f"[RESTORE] Rejected snapshot {attachment.filename}: {type(exc).__name__}")
                continue
            print(f"[RESTORE] Recovered validated backup; skipped {rejected} invalid candidate(s).")
            return report

    if import_message_id:
        if rejected or scanned >= 100:
            raise RuntimeError("Newer recovery candidates were invalid or the recovery window was exhausted; refusing stale import.")
        # Fetch only the precise message ID selected through operator environment settings.
        source = await channel.fetch_message(import_message_id)
        app = await bot.application_info()
        owner_id = app.team.owner_id if app.team else app.owner.id
        if source.id != import_message_id or source.author.id != owner_id or getattr(source, "webhook_id", None):
            raise RuntimeError("Selected backup must be uploaded directly by the application owner or team owner.")
        attachments = [a for a in source.attachments if a.filename.lower().endswith(".db")]
        if len(attachments) != 1:
            raise RuntimeError("Selected backup message must contain exactly one .db attachment.")
        try:
            await install(source, attachments[0], imported=True)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise RuntimeError("Selected backup failed SQLite validation or migration; no database was installed.") from exc
        print("[RESTORE] Imported and migrated the selected operator backup.")
        return report

    if rejected or scanned >= 100 or require_restore:
        raise RuntimeError("No valid trusted backup found in the recovery window; refusing to start empty.")
    report["is_fresh"] = True
    return report
