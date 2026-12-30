import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import config
from cogs.panel_dispatch import PanelDispatch, find_channel, levels_embed, normalized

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

    async def test_levels_match_current_implementation(self):
        from cogs.leveling import MILESTONE_ROLES
        for level,(name,_) in MILESTONE_ROLES.items():
            self.assertIn(name.split(" · ",1)[-1],levels_embed().fields[0].value)
        self.assertIn("LVL 100", levels_embed().fields[0].value)
