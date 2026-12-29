"""Offline startup integration: never connects to Discord or plays audio."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import config
from main import bot


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_cogs_and_commands_load(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(config, "BACKUP_CHANNEL_ID", 0):
            bot.db_path = str(Path(directory) / "startup.db")
            async with bot:
                with patch.object(bot.tree, "sync", new=AsyncMock(return_value=[])):
                    await bot.setup_hook()
                    self.assertEqual(len(bot.cogs), 17)
                    self.assertTrue(all(v == "OK" for v in bot.cog_load_status.values()))
                    self.assertIsNotNone(bot.guild_settings)
                    for name in ("help", "sync", "rank", "afk", "play", "backup"):
                        self.assertIsNotNone(bot.get_command(name), name)
                    names = {command.name for command in bot.tree.get_commands()}
                    self.assertTrue({"rank", "afk", "play", "backup"}.issubset(names))
                    print(f"[TEST] {len(bot.cogs)} cogs, {len(bot.commands)} prefix commands, {len(names)} slash commands")
