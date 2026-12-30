import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

import discord
from core.database import initialize_database
from core.competition_store import CompetitionStore,phase,publication_key
from cogs.competitions import Competitions, HubView, EventView, CreateModal, entry_message_id,event_embed,valid_entry_message


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"test.db"
        initialize_database(self.path)
        self.s=CompetitionStore(self.path)
        self.s.create(1,100,20,9,"Art contest","Art",200,300,200,100)
        self.s.submit(1,100,1,101,110)
        self.s.submit(1,100,2,102,110)

    def test_stages_isolation_and_entry_replacement(self):
        self.assertEqual(phase(self.s.get(1,100),199),"entries")
        self.assertEqual(phase(self.s.get(1,100),200),"voting")
        self.assertEqual(phase(self.s.get(1,100),300),"judging")
        self.assertEqual(self.s.submit(1,100,1,103,150),"submitted")
        self.assertEqual(self.s.submit(1,100,9,104,150),"host")
        self.assertEqual(self.s.submit(1,100,3,103,150),"duplicate")
        self.assertEqual(self.s.submit(1,100,3,104,200),"closed")
        self.assertEqual(self.s.submit(2,100,3,104,130),"closed")
        self.assertEqual(len(self.s.entries(1,100)),2)
        self.assertEqual(self.s.entries(2,100),[])

    def test_vote_deadlines_one_vote_self_and_concurrency(self):
        self.assertEqual(self.s.vote(1,100,3,2,199),"closed")
        self.assertEqual(self.s.vote(1,100,1,1,201),"self")
        self.assertEqual(self.s.vote(1,100,3,999,201),"missing")
        with ThreadPoolExecutor(max_workers=5) as pool:
            results=list(pool.map(lambda _:self.s.vote(1,100,3,1,210),range(8)))
        self.assertTrue(all(r=="voted" for r in results))
        self.assertEqual(self.s.vote(1,100,3,2,220),"voted")
        self.assertEqual(self.s.vote(1,100,3,1,300),"closed")
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT entrant_id FROM competition_votes").fetchall(),[(2,)])

    def test_complete_authorized_ballot_and_exactly_once_xp(self):
        self.s.vote(1,100,3,1,220)
        self.s.vote(1,100,4,1,220)
        self.s.vote(1,100,5,2,220)
        self.assertEqual(self.s.score(1,100,1,2,100,220),"conflict")
        self.assertEqual(self.s.score(1,100,8,1,101,220),"invalid")
        self.s.score(1,100,8,1,60,220)
        self.assertIsNone(self.s.finalize(1,100,{1:"A",2:"B"},{8},300))
        self.s.score(1,100,8,2,90,301)
        self.assertIsNone(self.s.finalize(1,100,{1:"A",2:"B"},set(),302))
        self.assertIsNone(self.s.finalize(1,100,{1:"A",2:"B"},{8},299))
        result=self.s.finalize(1,100,{1:"A",2:"B"},{8},303)
        self.assertEqual([(r["user_id"],r["score"],r["winner"]) for r in result],[(1,80.0,True),(2,70.0,False)])
        self.assertEqual(result[0]["xp"],200)
        self.assertIsNone(self.s.finalize(1,100,{1:"A",2:"B"},{8},304))
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT guild_id,user_id,level,xp FROM levels").fetchall(),[(1,1,2,45)])
        initialize_database(self.path)
        self.assertEqual(CompetitionStore(self.path).get(1,100)["state"],"ended")

    def test_tie_no_votes_and_cancellation(self):
        self.s.score(1,100,8,1,80,220)
        self.s.score(1,100,8,2,80,220)
        results=self.s.finalize(1,100,{1:"A",2:"B"},{8},300)
        self.assertTrue(all(r["winner"] and r["score"]==40 for r in results))
        self.s.create(2,100,20,9,"Other","Art",200,300,200,100)
        self.assertTrue(self.s.cancel(2,100))
        self.assertFalse(self.s.cancel(2,100))
        self.assertIsNone(self.s.finalize(2,100,{},set(),300))

    def test_no_eligible_entries_and_publication(self):
        g=self.s.get(1,100)
        self.assertNotEqual(publication_key(g,199),publication_key(g,200))
        self.assertEqual(self.s.finalize(1,100,{},set(),301),[])
        g=self.s.get(1,100)
        self.assertEqual(len(self.s.pending()),1)
        self.s.published(1,100,publication_key(g,302))
        self.assertEqual(len(self.s.pending()),1)
        self.s.mark_notified(1,100,"results")
        self.assertTrue(self.s.notified(1,100,"results"))
        self.assertEqual(self.s.pending(),[])
        self.assertIn("No eligible entries",event_embed(g,2,302).description)

    def test_entry_message_owner_and_edit_deadline(self):
        message=SimpleNamespace(id=101,author=SimpleNamespace(id=1,bot=False),webhook_id=None,content="art",attachments=[],edited_at=None)
        g=self.s.get(1,100)
        self.assertTrue(valid_entry_message(message,1,g))
        self.assertFalse(valid_entry_message(message,2,g))
        message.edited_at=SimpleNamespace(timestamp=lambda:201)
        self.assertFalse(valid_entry_message(message,1,g))

    def test_message_link_restricts_channel(self):
        self.assertEqual(entry_message_id("https://discord.com/channels/1/20/103",1,20),103)
        self.assertEqual(entry_message_id("103",1,20),103)
        for invalid in ("https://discord.com/channels/2/20/103","https://discord.com/channels/1/21/103","https://example.com/103","0"):
            with self.assertRaises(ValueError): entry_message_id(invalid,1,20)


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_staff_and_persistent_views(self):
        bot=SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(return_value={"3":3,"2":2})))
        cog=Competitions.__new__(Competitions)
        cog.bot=bot
        guild=SimpleNamespace(id=123)
        channel=MagicMock(spec=discord.TextChannel)
        channel.id=10
        channel.guild=guild
        channel.permissions_for.return_value=discord.Permissions(view_channel=True,read_message_history=True)
        member=MagicMock(spec=discord.Member)
        member.id=5;member.guild=guild;member.bot=False
        member.guild_permissions=discord.Permissions(manage_messages=True)
        member.roles=[SimpleNamespace(id=3)]
        self.assertTrue(await cog.staff(member,channel))
        member.roles=[SimpleNamespace(id=2)]
        self.assertFalse(await cog.staff(member,channel))
        bot.guild_settings.get.return_value=None
        member.roles=[SimpleNamespace(id=3)]
        self.assertFalse(await cog.staff(member,channel))
        self.assertTrue(HubView(cog).is_persistent())
        self.assertEqual(len(CreateModal(cog,123,5,10).children),5)
        self.assertTrue(EventView(cog).is_persistent())
        self.assertTrue(EventView(cog,"ended").submit.disabled)
        self.assertTrue(EventView(cog,"entries").judge.disabled)

    async def test_hub_denies_lower_staff_before_modal(self):
        cog=SimpleNamespace(destination=AsyncMock(return_value=SimpleNamespace(id=2)),staff=AsyncMock(return_value=False))
        view=HubView(cog)
        i=SimpleNamespace(guild=SimpleNamespace(id=1),channel=SimpleNamespace(id=2),user=SimpleNamespace(id=10),
                          response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock()))
        await view.children[0].callback(i)
        i.response.send_modal.assert_not_awaited()
        i.response.send_message.assert_awaited_once()
