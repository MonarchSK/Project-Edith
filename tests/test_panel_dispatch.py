import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import config
from cogs.panel_dispatch import PanelDispatch, find_channel, levels_embed, normalized, permitted

class Settings:
    def __init__(self): self.data = {}
    async def get(self, guild, key, default=None): return self.data.get((guild,key),default)
    async def set_many(self,guild,values):
        self.data.update({(guild,k):v for k,v in values.items()})

async def items(seq):
    for i in seq: yield i

class DispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = Settings()
        self.bot = SimpleNamespace(guild_settings=self.settings, get_cog=lambda _:None,user=SimpleNamespace(id=5))
        self.cog = PanelDispatch(self.bot)

    async def test_scope_and_alias(self):
        g = SimpleNamespace(id=123,text_channels=[SimpleNamespace(id=1,name="🎫・tickets"),SimpleNamespace(id=2,name="team-tickets")])
        with patch.object(config,"LEGACY_GUILD_ID",123),patch.object(config,"OPERATOR_BACKUP_GUILD_ID",456):
            self.assertTrue(await self.cog.enabled(g))
            self.assertFalse(await self.cog.enabled(SimpleNamespace(id=789)))
            self.assertFalse(await self.cog.enabled(SimpleNamespace(id=456)))
            self.assertEqual(find_channel(g,("tickets",)).id,1)
            g.text_channels.append(SimpleNamespace(id=3,name="tickets"))
            self.assertIsNone(find_channel(g,("tickets",)))
        self.assertEqual(normalized("🏷️・change-nickname"),"change-nickname")

    async def test_upsert_edits_existing_not_duplicate(self):
        guild=SimpleNamespace(id=123)
        embed=discord.Embed(title="🛠️ Server Dispatch & Assistance Hub")
        msg=SimpleNamespace(id=44,author=self.bot.user,embeds=[embed],edit=AsyncMock())
        unrelated=SimpleNamespace(id=77,author=SimpleNamespace(id=99),embeds=[embed])
        channel=SimpleNamespace(id=10,pins=lambda:items([unrelated]),history=lambda **kw:items([msg]),fetch_message=AsyncMock(return_value=msg),send=AsyncMock())
        self.assertEqual(await self.cog.upsert(guild,channel,"tickets",discord.Embed(title="EDITH // Support Dispatch"),None),"refreshed")
        self.assertEqual(await self.cog.upsert(guild,channel,"tickets",discord.Embed(title="EDITH // Support Dispatch"),None),"refreshed")
        self.assertEqual(msg.edit.await_count,2)
        channel.send.assert_not_awaited()

    async def test_giveaway_panel_routing_and_content(self):
        from cogs.panel_dispatch import TARGETS
        from cogs.giveaways import GIVEAWAY_PANEL_TITLE
        view=object()
        self.bot.get_cog=lambda name: SimpleNamespace(create_view=view) if name=="Giveaways" else None
        channel=SimpleNamespace(id=17,name="🎁・giveaways")
        guild=SimpleNamespace(id=123,text_channels=[channel],get_channel=lambda _:None)
        self.assertIn("giveaways",TARGETS)
        self.assertIs(await self.cog.target(guild,"giveaways"),channel)
        embed,result_view=await self.cog.content(guild,"giveaways")
        self.assertEqual(embed.title,GIVEAWAY_PANEL_TITLE)
        self.assertIs(result_view,view)

    async def test_legacy_giveaway_route_repair_is_one_time_and_local(self):
        guild=SimpleNamespace(id=123,me=object())
        channel=MagicMock(spec=discord.TextChannel)
        channel.id=17; channel.guild=guild; channel.name="🎁・giveaways"
        channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True,embed_links=True,read_message_history=True)
        guild.text_channels=[channel]
        guild.get_channel=lambda cid:channel if cid==17 else None
        self.settings.data[(123,"giveaways")]=999
        self.settings.data[(123,"panel_target_giveaways")]=0
        with patch.object(config,"LEGACY_GUILD_ID",123),patch.object(config,"OPERATOR_BACKUP_GUILD_ID",456):
            self.assertTrue(await self.cog.repair_giveaway_route(guild))
            self.assertEqual(await self.settings.get(123,"giveaways"),17)
            self.assertEqual(await self.settings.get(123,"panel_target_giveaways"),17)
            self.settings.data[(123,"panel_target_giveaways")]=0
            self.assertFalse(await self.cog.repair_giveaway_route(guild))
            self.assertEqual(await self.settings.get(123,"panel_target_giveaways"),0)
            other=SimpleNamespace(id=789)
            self.assertFalse(await self.cog.repair_giveaway_route(other))

    async def test_legacy_giveaway_repair_preserves_valid_but_inaccessible_target(self):
        guild=SimpleNamespace(id=123,me=object())
        channel=MagicMock(spec=discord.TextChannel)
        channel.id=19; channel.guild=guild
        channel.permissions_for.return_value=discord.Permissions.none()
        guild.get_channel=lambda cid:channel if cid==19 else None
        guild.text_channels=[]
        self.settings.data[(123,"giveaways")]=19
        with patch.object(config,"LEGACY_GUILD_ID",123):
            self.assertFalse(await self.cog.repair_giveaway_route(guild))
            self.assertEqual(await self.settings.get(123,"giveaways"),19)

    async def test_competition_panel_routes_to_existing_channel(self):
        from cogs.competitions import HUB_TITLE
        view=object()
        self.bot.get_cog=lambda name: SimpleNamespace(hub_view=view) if name=="Competitions" else None
        channel=SimpleNamespace(id=30,name="🏆・competitions")
        guild=SimpleNamespace(id=123,text_channels=[channel],get_channel=lambda _:channel)
        self.assertIs(await self.cog.target(guild,"competitions"),channel)
        embed,result_view=await self.cog.content(guild,"competitions")
        self.assertEqual(embed.title,HUB_TITLE)
        self.assertIs(result_view,view)

    async def test_music_targets_existing_regular_voice_only_and_keeps_other_panels_text_only(self):
        from cogs.music import Music
        guild = SimpleNamespace(id=123, me=object(), text_channels=[])
        voice = MagicMock(spec=discord.VoiceChannel)
        voice.id=12; voice.name="🎵・Edith Music"; voice.guild=guild
        voice.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True,embed_links=True,read_message_history=True)
        beta = SimpleNamespace(id=13,name="🎵・Edith Music (Beta)")
        guild.voice_channels=[voice]
        guild.stage_channels=[beta]
        guild.get_channel=lambda cid:voice if cid==12 else None
        self.assertIs(await self.cog.target(guild,"music"),voice)
        self.assertTrue(permitted(voice,guild,music=True))
        self.assertFalse(permitted(voice,guild))
        music=Music(MagicMock())
        self.bot.get_cog=lambda name:music if name=="Music" else None
        embed,view=await self.cog.content(guild,"music")
        self.assertEqual(embed.title,"EDITH // MUSIC CONTROL")
        self.assertIs(view,music.control_view)
        guild.voice_channels.append(SimpleNamespace(id=14,name="Edith Music"))
        self.assertIsNone(await self.cog.target(guild,"music"))

    async def test_levels_match_current_implementation(self):
        from cogs.leveling import MILESTONE_ROLES
        for level,(name,_) in MILESTONE_ROLES.items():
            self.assertIn(name.split(" · ",1)[-1],levels_embed().fields[0].value)
        self.assertIn("LVL 100", levels_embed().fields[0].value)
