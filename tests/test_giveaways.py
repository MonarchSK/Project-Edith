"""Offline tests for giveaway persistence, fairness, authorization and delivery."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from weakref import WeakValueDictionary
import discord

from core.database import initialize_database
from core.giveaway_store import GiveawayStore,parse_duration
from core.security import allowed
from cogs.giveaways import Giveaways, GiveawayView, GiveawayCreateView, GiveawayCreateModal, eligible_member, giveaway_embed


class GiveawayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.db"
        initialize_database(self.path)
        self.store=GiveawayStore(self.path)
        self.end=int(time.time())+120
        self.store.create(1,10,100,50,"Test prize",self.end,2)

    def test_level_100_requirement(self):
        self.store.create(1,11,100,50,"High-level prize",self.end,1,min_level=100)
        self.assertEqual(self.store.get(1,11)["min_level"],100)
        with self.assertRaises(ValueError):
            self.store.create(1,12,100,50,"Invalid level",self.end,1,min_level=101)

    def test_duration_validation(self):
        self.assertEqual(parse_duration("1h30m"),5400)
        self.assertEqual(parse_duration("30d"),2592000)
        for value in ["0m","31d","30s","1h1h","1x","abc","-5m","1h?"]:
            with self.subTest(value=value),self.assertRaises(ValueError):
                parse_duration(value)

    def test_join_leave_and_server_isolation(self):
        self.assertEqual(self.store.enter(1,10,51),"joined")
        self.assertEqual(self.store.enter(1,10,51),"duplicate")
        self.assertEqual(self.store.enter(1,10,50),"host")
        self.assertEqual(self.store.enter(2,10,51),"closed")
        self.assertEqual(self.store.leave(2,10,51),"closed")
        self.assertEqual(self.store.summary(1,10)["entries"],1)
        self.assertEqual(self.store.leave(1,10,51),"left")
        self.assertEqual(self.store.leave(1,10,51),"missing")
        self.assertEqual(self.store.summary(1,10)["entries"],0)

    def test_concurrent_join_one_entry(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            results=list(executor.map(lambda _:self.store.enter(1,10,51),range(16)))
        self.assertEqual(results.count("joined"),1)
        self.assertEqual(self.store.summary(1,10)["entries"],1)

    def test_deadline_and_restart_recovery(self):
        for uid in (51,52,53):
            self.assertEqual(self.store.enter(1,10,uid),"joined")
        self.assertIsNone(self.store.claim_close(1,10,now=self.end-1))
        self.assertEqual(self.store.enter(1,10,54,now=self.end),"closed")
        self.assertEqual(self.store.leave(1,10,51,now=self.end),"closed")
        self.assertEqual(self.store.claim_close(1,10,now=self.end)["state"],"closing")
        # Simulate a process restart between freezing entries and drawing.
        initialize_database(self.path)
        resumed=GiveawayStore(self.path)
        self.assertIn((1,10),resumed.pending(self.end))
        winners=resumed.draw(1,10,[51,52,999])
        self.assertEqual(set(winners),{51,52})
        self.assertEqual(resumed.get(1,10)["state"],"ended")
        self.assertIsNone(resumed.draw(1,10,[51,52,53]))
        self.assertEqual(resumed.summary(1,10)["rounds"][0][2],[51,52])

    def test_reroll_excludes_all_previous_winners_and_nonentrants(self):
        for uid in range(51,55):
            self.store.enter(1,10,uid)
        self.store.claim_close(1,10,force=True,actor=88)
        first=self.store.draw(1,10,[51,52,53,54],actor=88)
        reroll=self.store.draw(1,10,[51,52,53,54,999],actor=89,count=2,reroll=True)
        self.assertEqual(len(first),2)
        self.assertEqual(len(reroll),2)
        self.assertFalse(set(first)&set(reroll))
        self.assertEqual(set(first+reroll),{51,52,53,54})
        self.assertEqual(self.store.draw(1,10,[51,52,53,54],count=1,reroll=True),[])
        self.assertEqual(self.store.get(1,10)["closed_by"],88)

    def test_cancel_no_winner_and_no_late_joins(self):
        self.store.enter(1,10,51)
        self.assertTrue(self.store.cancel(1,10,actor=88))
        self.assertFalse(self.store.cancel(1,10))
        self.assertEqual(self.store.enter(1,10,52),"closed")
        self.assertIsNone(self.store.draw(1,10,[51]))
        self.assertEqual(self.store.summary(1,10)["rounds"],[])
        self.assertEqual(self.store.get(1,10)["closed_by"],88)

    def test_level_requirement_checked_atomically(self):
        self.store.create(1,11,100,50,"Level prize",self.end,1,min_level=5)
        self.assertEqual(self.store.enter(1,11,51),"level")
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name,level) VALUES(1,51,'member',5)")
            conn.commit()
        self.assertEqual(self.store.enter(1,11,51),"joined")
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("UPDATE levels SET level=2 WHERE guild_id=1 AND user_id=51")
            conn.commit()
        self.store.claim_close(1,11,force=True)
        self.assertEqual(self.store.draw(1,11,[51]),[])

    def test_publication_pending_and_revision(self):
        self.store.publish(1,10,1)
        self.assertNotIn((1,10),self.store.pending(int(time.time())))
        self.store.enter(1,10,51)
        self.assertIn((1,10),self.store.pending(int(time.time())))
        self.store.claim_close(1,10,force=True)
        self.store.draw(1,10,[51])
        g=self.store.summary(1,10)
        self.store.publish(1,10,g["revision"])
        self.assertIn((1,10),self.store.pending(int(time.time())))
        self.store.announce(1,10,1)
        self.assertNotIn((1,10),self.store.pending(int(time.time())))
        self.assertEqual(self.store.summary(1,10)["rounds"],[(1,True,[51])])

    def test_max_active_is_per_guild(self):
        for i in range(11,20):
            self.store.create(1,i,100,50,"Prize",self.end,1)
        with self.assertRaises(ValueError):
            self.store.create(1,99,100,50,"Prize",self.end,1)
        self.store.create(2,99,200,50,"Prize",self.end,1)


class GiveawayIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.db"
        initialize_database(self.path)
        self.store=GiveawayStore(self.path)
        self.guild=MagicMock(spec=discord.Guild)
        self.guild.id=1
        self.channel=MagicMock(spec=discord.TextChannel)
        self.channel.guild=self.guild
        self.channel.id=100
        self.channel.send=AsyncMock()
        self.channel.get_partial_message.return_value=SimpleNamespace(edit=AsyncMock())
        self.guild.get_channel.return_value=self.channel
        self.cog=Giveaways.__new__(Giveaways)
        self.cog.store=self.store
        self.cog.bot=SimpleNamespace(get_cog=lambda _:None,guild_settings=SimpleNamespace(get=AsyncMock(return_value={"3":3,"4":4})))
        self.cog.locks=WeakValueDictionary()
        self.store.create(1,10,100,50,"Test prize",int(time.time())+120,1)

    def member(self,id,role=3,days=10):
        member=MagicMock(spec=discord.Member)
        member.id=id;member.guild=self.guild;member.bot=False
        member.roles=[SimpleNamespace(id=role)]
        member.joined_at=datetime.now(timezone.utc)-timedelta(days=days)
        member.guild_permissions=discord.Permissions(manage_messages=True)
        return member

    async def test_staff_policy(self):
        self.assertTrue(await allowed(self.cog.bot,self.member(52,3),"giveaway_manage"))
        self.assertFalse(await allowed(self.cog.bot,self.member(52,3),"giveaway_reroll"))
        self.assertTrue(await allowed(self.cog.bot,self.member(52,4),"giveaway_reroll"))
        self.assertFalse(await allowed(self.cog.bot,self.member(52,1),"giveaway_manage"))

    async def test_create_panel_access_and_revoked_role(self):
        self.channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True)
        self.cog.resolve_panel_destination=AsyncMock(return_value=self.channel)
        view=GiveawayCreateView(self.cog)
        self.assertTrue(view.is_persistent())
        callback=view.children[0].callback
        response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock())
        interaction=SimpleNamespace(guild=self.guild,channel=self.channel,user=self.member(52,2),response=response)
        await callback(interaction)
        response.send_message.assert_awaited_once()
        response.send_modal.assert_not_awaited()
        interaction.user=self.member(52,3)
        await callback(interaction)
        response.send_modal.assert_awaited_once()
        modal=response.send_modal.call_args.args[0]
        self.assertIsInstance(modal,GiveawayCreateModal)
        interaction.user=self.member(52,2)
        response.send_message.reset_mock()
        self.cog.create_giveaway=AsyncMock()
        await modal.on_submit(interaction)
        response.send_message.assert_awaited_once()
        self.cog.create_giveaway.assert_not_awaited()

    async def test_direct_panel_repair_is_staff_guarded(self):
        from collections import defaultdict
        dispatcher=SimpleNamespace(locks=defaultdict(asyncio.Lock),target=AsyncMock(return_value=self.channel),
            upsert=AsyncMock(return_value="posted"),dirty=lambda:None)
        self.cog.bot.get_cog=lambda name: dispatcher if name=="PanelDispatch" else None
        self.cog.bot.guild_settings.set_many=AsyncMock()
        self.cog.create_view=GiveawayCreateView(self.cog)
        self.cog.respond=AsyncMock()
        self.channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True,embed_links=True,read_message_history=True)
        ctx=SimpleNamespace(guild=self.guild,channel=self.channel,author=self.member(52,2),defer=AsyncMock())
        callback=Giveaways.giveawaypanel.callback
        await callback(self.cog,ctx)
        dispatcher.upsert.assert_not_awaited()
        ctx.author=self.member(52,3)
        await callback(self.cog,ctx)
        dispatcher.upsert.assert_awaited_once()
        self.cog.bot.guild_settings.set_many.assert_not_awaited()
        await callback(self.cog,ctx,self.channel)
        self.assertEqual(dispatcher.upsert.await_count,1)
        ctx.author.guild_permissions=discord.Permissions(administrator=True)
        await callback(self.cog,ctx,self.channel)
        self.cog.bot.guild_settings.set_many.assert_awaited_once()
        self.assertEqual(dispatcher.upsert.await_count,2)

    async def test_panel_destination_uses_dispatch_route_not_default_command_route(self):
        dispatcher=SimpleNamespace(target=AsyncMock(return_value=self.channel))
        self.cog.bot.get_cog=lambda name:dispatcher if name=="PanelDispatch" else None
        i=SimpleNamespace(guild=self.guild,channel=self.channel)
        self.assertIs(await self.cog.resolve_panel_destination(i),self.channel)
        i.channel=SimpleNamespace(id=999)
        self.assertIsNone(await self.cog.resolve_panel_destination(i))

    async def test_giveaway_management_requires_mapped_staff_and_native_permission(self):
        self.channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True)
        self.assertTrue(await self.cog.can_manage(self.member(52,3),self.channel))
        self.assertTrue(await self.cog.can_manage(self.member(52,4),self.channel))
        self.assertFalse(await self.cog.can_manage(self.member(52,2),self.channel))
        self.cog.bot.guild_settings.get.return_value=None
        self.assertFalse(await self.cog.can_manage(self.member(52,3),self.channel))
        admin=self.member(52,2)
        admin.guild_permissions=discord.Permissions(administrator=True)
        self.assertTrue(await self.cog.can_manage(admin,self.channel))
        self.cog.bot.guild_settings.get.return_value={"3":3}
        actor=self.member(52,3)
        actor.guild_permissions=discord.Permissions.none()
        self.assertFalse(await self.cog.can_manage(actor,self.channel))

    async def test_shared_creation_records_only_authorized_host(self):
        self.channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True,embed_links=True)
        self.channel.send.return_value=SimpleNamespace(id=11)
        self.cog.safe_sync=AsyncMock()
        self.cog.mark_dirty=lambda:None
        denied=await self.cog.create_giveaway(self.guild,self.member(52,2),self.channel,"1h",1,"Prize")
        self.assertIn("Head Moderator",denied)
        self.channel.send.assert_not_awaited()
        with patch("cogs.giveaways.private_security_log",new=AsyncMock()):
            result=await self.cog.create_giveaway(self.guild,self.member(52,3),self.channel,"1h",1,"Prize",min_level=5)
        self.assertIn("Giveaway created",result)
        g=self.store.get(1,11)
        self.assertEqual((g["host_id"],g["min_level"]),(52,5))

    async def test_membership_role_and_host_rechecked(self):
        g=self.store.get(1,10)
        g["role_id"]=3;g["min_days"]=5
        self.assertIsNone(eligible_member(self.member(51),g,1))
        self.assertIsNotNone(eligible_member(self.member(51,role=2),g,1))
        self.assertIsNotNone(eligible_member(self.member(51,days=2),g,1))
        self.assertIsNotNone(eligible_member(self.member(50),g,1))
        outsider=self.member(51)
        outsider.guild=SimpleNamespace(id=2)
        self.assertIsNotNone(eligible_member(outsider,g,1))

    async def test_auto_draw_and_restart_safe_announcement(self):
        self.store.enter(1,10,51)
        self.store.enter(1,10,52)
        self.guild.get_member.side_effect=lambda uid: self.member(uid) if uid==51 else None
        self.guild.fetch_member=AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404,reason="gone"),"gone"))
        winners=await self.cog.finish(self.guild,10,force=True)
        self.assertEqual(winners,[51])
        self.channel.send.side_effect=discord.HTTPException(SimpleNamespace(status=500,reason="test"),"failed")
        await self.cog.safe_sync(self.guild,10)
        self.assertEqual(self.store.summary(1,10)["rounds"],[(1,False,[51])])
        self.channel.send.side_effect=None
        await self.cog.sync_message(self.guild,10)
        self.assertEqual(self.store.summary(1,10)["rounds"],[(1,True,[51])])
        await self.cog.sync_message(self.guild,10)
        self.assertEqual(self.channel.send.await_count,2)
        mentions=self.channel.send.await_args.kwargs["allowed_mentions"]
        self.assertFalse(mentions.everyone)
        self.assertEqual([u.id for u in mentions.users],[51])

    async def test_persistent_view_and_closed_embed(self):
        view=GiveawayView(self.cog)
        self.assertTrue(view.is_persistent())
        self.assertTrue(all(not b.disabled for b in view.children))
        self.assertTrue(all(b.disabled for b in GiveawayView(self.cog,True).children))
        self.store.cancel(1,10)
        self.assertIn("cancelled",giveaway_embed(self.store.summary(1,10)).title)

    async def test_button_validates_guild_and_persists_entry(self):
        interaction=SimpleNamespace(guild=self.guild,guild_id=1,channel_id=100,
            user=self.member(51),message=SimpleNamespace(id=10),
            response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        await self.cog.handle_entry(interaction,True)
        self.assertEqual(self.store.summary(1,10)["entries"],1)
        interaction.guild_id=2
        await self.cog.handle_entry(interaction,True)
        self.assertEqual(self.store.summary(1,10)["entries"],1)
