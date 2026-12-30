import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import config
from core.presentation import make_embed, COLORS, PANEL_COLORS, panel_embed, styled_embed, panel_art_url
from main import UtilityBot, resolve_or_create_commands_channel


class PresentationTests(unittest.TestCase):
    def test_consistent_embed(self):
        for tone, color in COLORS.items():
            embed = make_embed("Test", "Message", tone=tone, section="Test module")
            self.assertEqual(embed.color.value, color)
            self.assertEqual(embed.footer.text, "EDITH • Test module")
            self.assertEqual(embed.description, "Message")


    def test_panel_identity_and_semantic_colors(self):
        import discord
        for module, color in PANEL_COLORS.items():
            embed = panel_embed(module, "Panel", "Action")
            self.assertEqual(embed.color.value, color)
            self.assertEqual(embed.image.url, panel_art_url(module))
            self.assertTrue(embed.footer.text.startswith("EDITH 2.0"))
        self.assertFalse(panel_embed("rules", "Rules", "Accept", banner=False).image.url)
        self.assertEqual(styled_embed(color=discord.Color.red()).color.value, COLORS["danger"])
        self.assertEqual(styled_embed(color=0x123456).color.value, 0x123456)


class ChannelPreservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_does_not_create_commands_channel(self):
        guild = SimpleNamespace(id=123, text_channels=[], create_text_channel=AsyncMock())
        bot = SimpleNamespace(guild_settings=None)
        with patch.object(config, "OPERATOR_BACKUP_GUILD_ID", 0), patch("main.configured_channel", new=AsyncMock(return_value=None)):
            self.assertIsNone(await resolve_or_create_commands_channel(bot, guild))
        guild.create_text_channel.assert_not_awaited()

    async def test_disabled_commands_mapping_does_not_create_channel(self):
        guild = SimpleNamespace(id=123, text_channels=[], create_text_channel=AsyncMock())
        bot = SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(return_value=0)))
        with patch.object(config, "OPERATOR_BACKUP_GUILD_ID", 0), patch("main.configured_channel", new=AsyncMock(return_value=None)):
            self.assertIsNone(await resolve_or_create_commands_channel(bot, guild, create=True))
        guild.create_text_channel.assert_not_awaited()

    async def test_shared_legacy_vault_keeps_existing_commands_channel(self):
        backup=SimpleNamespace(id=50,name="bot-commands-backup")
        command=SimpleNamespace(id=51,name="bot-commands")
        guild=SimpleNamespace(id=123,text_channels=[backup,command],create_text_channel=AsyncMock())
        bot=SimpleNamespace(guild_settings=None)
        with patch.object(config,"OPERATOR_BACKUP_GUILD_ID",123), patch.object(config,"LEGACY_GUILD_ID",123), patch.object(config,"BACKUP_CHANNEL_ID",50), patch("main.configured_channel",new=AsyncMock(return_value=None)):
            self.assertIs(await resolve_or_create_commands_channel(bot,guild),command)
        guild.create_text_channel.assert_not_awaited()

    async def test_separate_backup_vault_still_has_no_directory(self):
        guild=SimpleNamespace(id=123,text_channels=[],create_text_channel=AsyncMock())
        bot=SimpleNamespace(guild_settings=None)
        with patch.object(config,"OPERATOR_BACKUP_GUILD_ID",123), patch.object(config,"LEGACY_GUILD_ID",456):
            self.assertIsNone(await resolve_or_create_commands_channel(bot,guild,create=True))
        guild.create_text_channel.assert_not_awaited()

    async def test_diagnostics_do_not_create_error_channel(self):
        guild = SimpleNamespace(id=123, text_channels=[], create_text_channel=AsyncMock())
        bot = SimpleNamespace(guild_settings=None)
        with patch("main.configured_channel", new=AsyncMock(return_value=None)):
            self.assertIsNone(await UtilityBot.get_or_create_error_log_channel(bot, guild))
        guild.create_text_channel.assert_not_awaited()
