import asyncio
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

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

    def test_future_schema_rejected_without_edit(self):
        self.seed(self.path)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA user_version=99")
        with self.assertRaises(ValueError):
            initialize_database(self.path)


if __name__ == "__main__":
    unittest.main()
