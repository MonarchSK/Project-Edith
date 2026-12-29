import asyncio
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock
import discord

from core.database import create_snapshot, initialize_database, restore_database, validate_database


class Attachment:
    filename = "backup.db"

    def __init__(self, source):
        self.source = source

    async def save(self, target):
        shutil.copyfile(self.source, target)


class Channel:
    def __init__(self, messages):
        self.messages = messages

    async def history(self, limit):
        for message in self.messages[:limit]:
            yield message


class Bot:
    user = SimpleNamespace(id=1234)

    def __init__(self, messages=()):
        self.channel = Channel(messages)

    def get_channel(self, channel_id):
        return self.channel


def message(author, source):
    return SimpleNamespace(author=SimpleNamespace(id=author), webhook_id=None,
                           attachments=[Attachment(source)], created_at=datetime.now(timezone.utc))


def vault_bot(messages, *, source=None, private=True, guild_id=42):
    bot = Bot()
    channel = MagicMock(spec=discord.TextChannel)
    channel.guild = SimpleNamespace(id=guild_id)
    channel.overwrites_for.return_value = discord.PermissionOverwrite(view_channel=not private)
    async def history(limit):
        for item in messages[:limit]:
            yield item
    channel.history = history
    channel.fetch_message = AsyncMock(return_value=source)
    bot.channel = channel
    bot.fetch_guild = AsyncMock(return_value=SimpleNamespace(
        id=guild_id, default_role=SimpleNamespace(id=guild_id)))
    bot.application_info = AsyncMock(return_value=SimpleNamespace(
        team=None, owner=SimpleNamespace(id=9999)))
    return bot


def numbered(author, source, mid):
    msg = message(author, source)
    msg.id = mid
    return msg


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "edith.db"

    def seed(self, path):
        initialize_database(path)
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name,xp) VALUES(1,123,'member',87)")
            conn.commit()

    def xp(self, path):
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("SELECT xp FROM levels WHERE guild_id=1 AND user_id=123").fetchone()[0]

    def test_new_database_and_repeat_migration(self):
        self.seed(self.path)
        initialize_database(self.path)
        validate_database(self.path)
        self.assertEqual(self.xp(self.path), 87)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (2,))
            conn.execute("INSERT INTO guild_settings VALUES(1,'prefix','\"!\"')")
            conn.execute("INSERT INTO guild_settings VALUES(2,'prefix','\"?\"')")
            self.assertEqual(conn.execute("SELECT count(*) FROM guild_settings").fetchone(), (2,))

    def test_legacy_bump_migration_preserves_rows(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("""CREATE TABLE bump_status (guild_id INTEGER PRIMARY KEY,
                last_bump_timestamp INTEGER DEFAULT 0, last_bumper_id INTEGER DEFAULT 0,
                reminder_sent INTEGER DEFAULT 1, last_channel_id INTEGER DEFAULT 0)""")
            conn.execute("INSERT INTO bump_status VALUES(1,2,3,0,4)")
            conn.commit()
        initialize_database(self.path)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT * FROM bump_status").fetchone(), (1,2,3,0,4,0))

    def test_local_database_wins_over_backup(self):
        self.seed(self.path)
        report = asyncio.run(restore_database(Bot(), self.path, 999))
        self.assertTrue(report["local"])
        self.assertEqual(self.xp(self.path), 87)

    def test_restore_skips_untrusted_and_corrupt_backup(self):
        good = self.path.with_name("good.db")
        self.seed(good)
        bad = self.path.with_name("bad.db")
        bad.write_bytes(b"not a database")
        bot = Bot([message(9999, good), message(1234, bad), message(1234, good)])
        report = asyncio.run(restore_database(bot, self.path, 999))
        self.assertTrue(report["success"])
        self.assertEqual(self.xp(self.path), 87)
        self.assertFalse(list(self.path.parent.glob(".edith-restore-*")))

    def test_failed_restore_does_not_create_database(self):
        bad = self.path.with_name("bad.db")
        bad.write_bytes(b"corrupt")
        with self.assertRaises(RuntimeError):
            asyncio.run(restore_database(Bot([message(1234, bad)]), self.path, 999))
        self.assertFalse(self.path.exists())

    def test_untrusted_only_is_not_restored(self):
        backup = self.path.with_name("other.db")
        self.seed(backup)
        report = asyncio.run(restore_database(Bot([message(9999, backup)]), self.path, 999))
        self.assertTrue(report["is_fresh"])
        self.assertFalse(self.path.exists())

    def test_corrupt_local_file_is_preserved(self):
        self.path.write_bytes(b"corrupt")
        with self.assertRaises((sqlite3.Error, ValueError)):
            asyncio.run(restore_database(Bot(), self.path, 0))
        self.assertEqual(self.path.read_bytes(), b"corrupt")

    def test_no_backup_configured_can_initialize_fresh(self):
        report = asyncio.run(restore_database(Bot(), self.path, 0))
        self.assertTrue(report["is_fresh"])
        self.assertFalse(self.path.exists())

    def test_orphaned_wal_fails_closed(self):
        Path(str(self.path) + "-wal").touch()
        with self.assertRaises(RuntimeError):
            asyncio.run(restore_database(Bot(), self.path, 0))

    def test_snapshot_includes_committed_wal_data(self):
        self.seed(self.path)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("UPDATE levels SET xp=101 WHERE guild_id=1 AND user_id=123")
            conn.commit()
            snap = Path(create_snapshot(self.path))
            self.addCleanup(snap.unlink, missing_ok=True)
            self.assertEqual(self.xp(snap), 101)

    def test_owner_legacy_import_migrates_and_preserves_original_file(self):
        old = self.path.with_name("legacy.db")
        with closing(sqlite3.connect(old)) as conn:
            conn.execute("CREATE TABLE levels(user_id INTEGER PRIMARY KEY,user_name TEXT,xp INTEGER DEFAULT 0,level INTEGER DEFAULT 1,messages_count INTEGER DEFAULT 0,voice_minutes INTEGER DEFAULT 0)")
            conn.execute("INSERT INTO levels VALUES(123,'member',87,2,10,5)")
            conn.commit()
        original = old.read_bytes()
        upload = numbered(9999, old, 100)
        bot = vault_bot([upload], source=upload)
        report = asyncio.run(restore_database(bot, self.path, 999,
            operator_guild_id=42, import_message_id=100, require_restore=True, legacy_guild_id=77))
        self.assertTrue(report["imported"])
        self.assertEqual(old.read_bytes(), original)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT guild_id,user_id,xp FROM levels").fetchall(),[(77,123,87)])
        bot.channel.fetch_message.assert_awaited_once_with(100)

    def test_later_bot_snapshot_preferred_to_old_import(self):
        good = self.path.with_name("new.db")
        self.seed(good)
        newer = numbered(1234, good, 101)
        bot = vault_bot([newer])
        report = asyncio.run(restore_database(bot,self.path,999,operator_guild_id=42,
            import_message_id=100, require_restore=True, legacy_guild_id=77))
        self.assertTrue(report["success"])
        self.assertFalse(report["imported"])
        self.assertEqual(self.xp(self.path),87)
        bot.channel.fetch_message.assert_not_awaited()

    def test_import_rejects_nonowner_and_webhook(self):
        good = self.path.with_name("legacy.db")
        self.seed(good)
        for author,webhook in ((777, None),(9999, 55)):
            with self.subTest(author=author,webhook=webhook):
                upload=numbered(author,good,100)
                upload.webhook_id=webhook
                bot=vault_bot([upload],source=upload)
                with self.assertRaises(RuntimeError):
                    asyncio.run(restore_database(bot,self.path,999,operator_guild_id=42,
                        import_message_id=100,legacy_guild_id=77))
                self.assertFalse(self.path.exists())

    def test_import_rejects_public_or_wrong_vault(self):
        good = self.path.with_name("legacy.db")
        self.seed(good)
        upload=numbered(9999,good,100)
        for private,guild_id in ((False,42),(True,43)):
            with self.subTest(private=private,guild_id=guild_id):
                bot=vault_bot([upload],source=upload,private=private,guild_id=guild_id)
                with self.assertRaises(RuntimeError):
                    asyncio.run(restore_database(bot,self.path,999,operator_guild_id=42,
                        import_message_id=100,legacy_guild_id=77))
                self.assertFalse(self.path.exists())

    def test_import_rejects_corrupt_and_multiple_files(self):
        bad=self.path.with_name("bad.db")
        bad.write_bytes(b"corrupt")
        upload=numbered(9999,bad,100)
        for count in (1,2):
            upload.attachments=[Attachment(bad)]*count
            bot=vault_bot([upload],source=upload)
            with self.assertRaises(RuntimeError):
                asyncio.run(restore_database(bot,self.path,999,operator_guild_id=42,
                    import_message_id=100,legacy_guild_id=77))
            self.assertFalse(self.path.exists())
            self.assertFalse(list(self.path.parent.glob(".edith-restore-*")))

    def test_strict_restore_refuses_empty_or_missing_channel(self):
        with self.assertRaises(RuntimeError):
            asyncio.run(restore_database(Bot(),self.path,0,require_restore=True))
        with self.assertRaises(RuntimeError):
            asyncio.run(restore_database(vault_bot([]),self.path,999,
                operator_guild_id=42,require_restore=True))
        self.assertFalse(self.path.exists())

    def test_existing_db_never_overwritten_by_import(self):
        self.seed(self.path)
        bot=Bot()
        report=asyncio.run(restore_database(bot,self.path,999,import_message_id=100))
        self.assertTrue(report["local"])
        self.assertEqual(self.xp(self.path),87)

    def test_future_schema_rejected_without_edit(self):
        self.seed(self.path)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA user_version=99")
        with self.assertRaises(ValueError):
            initialize_database(self.path)


if __name__ == "__main__":
    unittest.main()
