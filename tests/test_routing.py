from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import unittest

import discord
from core.routing import configured_channel, guild_prefixes, is_command_message
import config


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def guild(self, gid):
        return SimpleNamespace(id=gid,get_channel=lambda cid: None)

    async def test_cross_guild_channel_never_returned_even_if_cache_incorrect(self):
        a=self.guild(1001)
        b=self.guild(1002)
        foreign=SimpleNamespace(guild=b,id=456)
        a.get_channel=lambda cid: foreign
        bot=SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(return_value=456)))
        with patch("core.routing.discord.TextChannel",SimpleNamespace):
            self.assertIsNone(await configured_channel(bot,a,"announcements"))

    async def test_local_settings_and_prefixes(self):
        a=self.guild(1001)
        b=self.guild(1002)
        channel=SimpleNamespace(guild=a,id=456)
        a.get_channel=lambda cid: channel if cid==456 else None
        async def setting(gid,key):
            return { (1001,"announcements"):456,(1001,"prefix"):"!",(1002,"prefix"):"?" }.get((gid,key))
        bot=SimpleNamespace(guild_settings=SimpleNamespace(get=setting),user=SimpleNamespace(id=12))
        with patch("core.routing.discord.TextChannel",SimpleNamespace), patch.object(config,"BACKUP_CHANNEL_ID",0):
            self.assertIs(await configured_channel(bot,a,"announcements"),channel)
            self.assertIsNone(await configured_channel(bot,b,"announcements"))
            self.assertIn("!",await guild_prefixes(bot,a))
            self.assertNotIn("!",await guild_prefixes(bot,b))
            self.assertTrue(await is_command_message(bot,SimpleNamespace(guild=b,content="?rank")))
            self.assertFalse(await is_command_message(bot,SimpleNamespace(guild=a,content="?rank")))

    async def test_backup_vault_not_a_server_destination(self):
        a=self.guild(1001)
        a.get_channel=lambda cid: SimpleNamespace(guild=a,id=456)
        bot=SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(return_value=456)))
        with patch("core.routing.discord.TextChannel",SimpleNamespace),patch.object(config,"BACKUP_CHANNEL_ID",456):
            self.assertIsNone(await configured_channel(bot,a,"announcements"))
