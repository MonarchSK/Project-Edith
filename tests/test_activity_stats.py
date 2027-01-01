import io
import tempfile
import unittest
from pathlib import Path
from datetime import date,timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
import discord
from PIL import Image

from core.activity_stats import record_activity, member_activity, weekly_activity, prune_activity
from core.database import open_database,initialize_database
from core.member_hud import render_rank_hud,render_weekly_hud,RANK_SIZE,WEEKLY_SIZE
from cogs.leveling import Leveling


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/"stats.db"
        self.db=await open_database(self.path)
        self.addCleanup(self.temp.cleanup)
        self.addAsyncCleanup(self.db.close)
        self.today=date(2027,1,14)
        await self.db.execute("UPDATE activity_tracking SET started='2027-01-05T00:00:00+00:00'")
        await self.db.execute("""INSERT INTO levels(guild_id,user_id,user_name,xp,level,messages_count,voice_minutes)
            VALUES(1,7,'Legacy',900,50,123,456)""")
        await self.db.commit()

    async def add(self,guild,user,channel,kind,xp,delta=0):
        await record_activity(self.db,guild,user,"Member",channel,kind,xp,
                              day=self.today-timedelta(days=delta))

    async def test_cumulative_data_and_weekly_windows(self):
        await self.add(1,7,99,"message",25)
        await self.add(1,7,99,"message",30)
        await self.add(1,7,88,"voice",10,1)
        await self.add(1,7,88,"voice",15,7)
        await self.add(2,7,88,"message",20)
        await self.add(1,8,88,"voice",10)
        a=await member_activity(self.db,1,7,today=self.today)
        self.assertEqual(a["periods"],{1:(2,0),7:(2,1),14:(2,2)})
        self.assertEqual(a["message_track"]["total_xp"],55)
        self.assertEqual(a["voice_track"]["total_xp"],25)
        self.assertEqual(a["trend"][0][1:],(None,None))
        self.assertEqual(a["message_rank"],1)
        self.assertEqual(a["voice_rank"],1)
        self.assertIn((99,2,0),a["channels"])
        other=await member_activity(self.db,2,7,today=self.today)
        self.assertEqual(other["periods"][7],(1,0))
        async with self.db.execute("SELECT xp,level,messages_count,voice_minutes FROM levels WHERE guild_id=1 AND user_id=7") as c:
            self.assertEqual(await c.fetchone(),(900,50,125,458))
        w=await weekly_activity(self.db,1,end=self.today)
        self.assertEqual((w["active"],w["messages"],w["voice_minutes"]),(2,2,2))
        self.assertEqual(w["chat_top"][0][0],7)
        self.assertEqual(w["voice_top"][0][0],7)
        self.assertEqual((await weekly_activity(self.db,2,end=self.today))["messages"],1)

    async def test_prune_preserves_lifetime_and_reopen(self):
        await self.add(1,7,99,"message",20,40)
        await self.add(1,7,99,"message",25)
        await prune_activity(self.db,day=self.today)
        async with self.db.execute("SELECT day FROM activity_days ORDER BY day") as c:
            self.assertEqual(await c.fetchall(),[(self.today.isoformat(),)])
        a=await member_activity(self.db,1,7,today=self.today)
        self.assertEqual(a["message_track"]["total_xp"],45)
        self.assertEqual(a["periods"][14],(1,0))
        await self.db.commit()
        initialize_database(self.path)
        await self.add(1,7,99,"message",5)
        a=await member_activity(self.db,1,7,today=self.today)
        self.assertEqual(a["message_track"]["total_xp"],50)
        self.assertEqual(a["periods"][1],(2,0))

    async def test_rank_and_weekly_render_real_aggregates(self):
        await self.add(1,7,99,"message",25)
        a=await member_activity(self.db,1,7,today=self.today)
        a.update(top_channels=[("chat",1),("No visible activity",0)],created="2024-01-01",
                 joined="2026-12-01",username="legacy",guild="Chill-Verse")
        buf=io.BytesIO()
        Image.new("RGB",(128,128),"#123456").save(buf,format="PNG")
        with Image.open(render_rank_hud(buf.getvalue(),name="Legacy",rank=1,total=1,level=50,
            maximum=100,xp=900,needed=15100,messages=124,voice_minutes=456,
            multiplier="1.5x",next_role="Nova",progress=.06,activity=a)) as im:
            self.assertEqual(im.size,RANK_SIZE)
        w=await weekly_activity(self.db,1,end=self.today)
        w["top_channels"]=[("chat",1),("No visible activity",0)]
        with Image.open(render_weekly_hud("Chill-Verse",w)) as im:
            self.assertEqual(im.size,WEEKLY_SIZE)

    def test_private_channel_names_fail_closed_for_public_report(self):
        public=MagicMock(spec=discord.TextChannel)
        public.id=11;public.name="chat";public.overwrites={}
        public.permissions_for.return_value=discord.Permissions(view_channel=True)
        private=MagicMock(spec=discord.VoiceChannel)
        private.id=12;private.name="private";private.overwrites={1:discord.PermissionOverwrite(view_channel=False)}
        default=object();owner=object()
        private.permissions_for.side_effect=lambda who:discord.Permissions(view_channel=who is owner)
        guild=SimpleNamespace(default_role=default,get_channel=lambda id:{11:public,12:private}.get(id))
        rows=[(11,10,0),(12,0,50)]
        self.assertEqual(Leveling.visible_top_channels(guild,rows),[("chat",10),("No visible activity",0)])
        self.assertEqual(Leveling.visible_top_channels(guild,rows,viewer=owner),[("chat",10),("private",50)])
