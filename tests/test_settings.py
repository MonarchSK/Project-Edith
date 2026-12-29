import tempfile
from pathlib import Path
import unittest

from core.database import open_database
from core.settings import GuildSettings


class GuildSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_guild_isolation_update_and_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            db = await open_database(Path(directory) / "test.db")
            try:
                settings = GuildSettings(db)
                self.assertEqual(await settings.get(1, "prefix", "."), ".")
                await settings.set(1, "prefix", "!")
                await settings.set(2, "prefix", "?")
                await settings.set(1, "prefix", "$")
                self.assertEqual(await settings.get(1, "prefix"), "$")
                self.assertEqual(await settings.get(2, "prefix"), "?")
                await settings.set(1, "features", {"xp": False})
                self.assertEqual(await settings.get(1, "features"), {"xp": False})
                await settings.delete(1, "prefix")
                self.assertIsNone(await settings.get(1, "prefix"))
                self.assertEqual(await settings.get(2, "prefix"), "?")
                async with db.execute("PRAGMA journal_mode") as cursor:
                    self.assertEqual((await cursor.fetchone())[0], "wal")
            finally:
                await db.close()
