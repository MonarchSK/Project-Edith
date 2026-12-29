"""DISBOARD integration tests; no Discord connection or actual bump is performed."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import discord
import aiosqlite

from core.database import initialize_database
from core.bump_rewards import record_verified_bump
from cogs.bumping import Bumping, RetiredBumpView, disboard_success, interaction_identity, DISBOARD_BOT_ID
from core.settings import GuildSettings


class BumpStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"edith.db"
        initialize_database(self.path)

    def record(self,message=1,member=7,guild=11,timestamp=1000,interaction=None,reward=200):
        return record_verified_bump(self.path,guild_id=guild,message_id=message,
            interaction_id=interaction,timestamp=timestamp,channel_id=55,bumper_id=member,
            display_name="Tester",reward=reward)

    def query(self,sql,args=()):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(sql,args).fetchall()

    def test_real_reward_advances_existing_level_once(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name,xp,level,messages_count) VALUES(11,7,'old',50,1,31)")
            conn.commit()
        result=self.record(interaction=888)
        self.assertEqual((result.xp,result.old_level,result.level,result.streak,result.total),(200,1,2,1,1))
        self.assertIsNone(self.record(interaction=888))
        self.assertIsNone(self.record(message=2,interaction=888,timestamp=8200))
        self.assertEqual(self.query("SELECT xp,level,messages_count FROM levels"),[(95,2,31)])

    def test_streak_resets_and_best_persists_per_guild(self):
        self.assertEqual(self.record(1,7).streak,1)
        self.assertEqual(self.record(2,7,timestamp=8200).streak,2)
        self.assertEqual(self.record(3,8,timestamp=15400).streak,1)
        result=self.record(4,7,timestamp=22600)
        self.assertEqual((result.streak,result.best,result.total),(1,2,3))
        self.assertEqual(self.record(5,7,guild=22,timestamp=22600).total,1)
        initialize_database(self.path)
        self.assertEqual(self.query("SELECT total,best_streak FROM disboard_bumper_stats WHERE guild_id=11 AND user_id=7"),[(3,2)])

    def test_unknown_bumper_resets_timer_without_reward(self):
        self.record()
        result=self.record(message=2,member=0,timestamp=8200)
        self.assertEqual((result.xp,result.streak),(0,0))
        self.assertEqual(self.query("SELECT last_bumper_id,last_bump_timestamp FROM bump_status"),[(0,8200)])
        self.assertEqual(self.query("SELECT count(*) FROM levels"),[(1,)])
        self.assertEqual(self.record(3,7,timestamp=15400).streak,1)

    def test_legacy_cooldown_and_xp_retained_no_fake_streak(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("INSERT INTO bump_status VALUES(11,900,7,0,55,0)")
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name,xp) VALUES(11,7,'old',25)")
            conn.commit()
        initialize_database(self.path)
        self.assertEqual(self.query("SELECT last_bump_timestamp FROM bump_status"),[(900,)])
        self.assertEqual(self.query("SELECT count(*) FROM disboard_bumper_stats"),[(0,)])
        self.assertEqual(self.record().streak,1)

    def test_concurrent_duplicate_is_atomic(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.record(interaction=123),range(4)))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(self.query("SELECT count(*) FROM disboard_bump_events"),[(1,)])
        self.assertEqual(self.query("SELECT total FROM disboard_bumper_stats"),[(1,)])

    def test_bump_continues_legacy_level_50(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name,xp,level) VALUES(11,7,'old',15100,50)")
            conn.commit()
        result=self.record()
        self.assertEqual((result.old_level,result.level,result.xp),(50,51,200))
        self.assertEqual(self.query("SELECT level,xp FROM levels"),[(51,200)])

    def test_max_level_and_booster_reward(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name,xp,level) VALUES(11,7,'old',100,100)")
            conn.commit()
        self.assertEqual(self.record().xp,0)
        self.assertEqual(self.record(2,8,timestamp=8200,reward=300).xp,300)


class ConfirmationTests(unittest.TestCase):
    def message(self,desc="Bump done! :thumbsup:",author=DISBOARD_BOT_ID,bot=True,hook=None,metadata=None):
        return SimpleNamespace(guild=object(),author=SimpleNamespace(id=author,bot=bot),
            webhook_id=hook,embeds=[discord.Embed(description=desc)],interaction_metadata=metadata,interaction=None)

    def test_only_authentic_positive_confirmation(self):
        self.assertTrue(disboard_success(self.message()))
        self.assertTrue(disboard_success(self.message("**Bump done!**",hook=DISBOARD_BOT_ID)))
        self.assertFalse(disboard_success(self.message("Check it on DISBOARD")))
        self.assertFalse(disboard_success(self.message("Please wait 30 minutes")))
        self.assertFalse(disboard_success(self.message(author=2)))
        self.assertFalse(disboard_success(self.message(bot=False)))
        self.assertFalse(disboard_success(self.message(hook=2)))

    def test_current_metadata_and_no_guess(self):
        metadata=SimpleNamespace(id=912,type=discord.InteractionType.application_command,user=SimpleNamespace(id=7))
        self.assertEqual(interaction_identity(self.message(metadata=metadata)),(912,7))
        self.assertEqual(interaction_identity(self.message()),(None,None))
        metadata.type=discord.InteractionType.component
        self.assertEqual(interaction_identity(self.message(metadata=metadata)),(None,None))


class ReminderTests(unittest.IsolatedAsyncioTestCase):
    async def test_reminder_flags_are_persistent_and_failed_sends_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"edith.db"
            initialize_database(path)
            record_verified_bump(path,guild_id=11,message_id=1,interaction_id=2,timestamp=1000,
                channel_id=55,bumper_id=7,display_name="Tester")
            async with aiosqlite.connect(path) as db:
                guild=SimpleNamespace(id=11)
                channel=MagicMock(spec=discord.TextChannel)
                channel.guild=guild
                channel.send=AsyncMock()
                cog=Bumping.__new__(Bumping)
                import asyncio
                cog.bump_lock=asyncio.Lock()
                cog.bot=SimpleNamespace(db=db,guild_settings=GuildSettings(db))
                with patch("cogs.bumping.configured_channel",new=AsyncMock(return_value=channel)),patch("cogs.bumping.selected_role",new=AsyncMock(return_value=None)):
                    channel.send.side_effect=discord.HTTPException(SimpleNamespace(status=500,reason="test"),"failed")
                    await cog.send_due_reminder(guild,7300)
                    self.assertEqual((await cog.get_bump_status(11))[4],0)
                    channel.send.side_effect=None
                    await cog.send_due_reminder(guild,7310)
                    self.assertEqual((await cog.get_bump_status(11))[4],1)
                    await cog.send_due_reminder(guild,7400)
                    self.assertEqual(channel.send.await_count,2)
                    await cog.send_due_reminder(guild,8200)
                    self.assertEqual((await cog.get_bump_status(11))[2],1)
                    await cog.send_due_reminder(guild,8300)
                    self.assertEqual(channel.send.await_count,3)
                    self.assertTrue(all("view" not in call.kwargs for call in channel.send.await_args_list))


class BumpRoleLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_button_only_removes_old_component(self):
        view=RetiredBumpView()
        member=SimpleNamespace(add_roles=AsyncMock(),remove_roles=AsyncMock())
        message=SimpleNamespace(author=SimpleNamespace(id=100),edit=AsyncMock())
        interaction=SimpleNamespace(guild=object(),user=member,message=message,
            client=SimpleNamespace(user=SimpleNamespace(id=100)),
            response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        await view.children[0].callback(interaction)
        message.edit.assert_awaited_once_with(view=None)
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()

    async def test_status_commands_have_no_toggle(self):
        cog=Bumping.__new__(Bumping)
        cog.status_embed=AsyncMock(return_value=discord.Embed(title="Bump status"))
        ctx=SimpleNamespace(guild=object(),author=object(),send=AsyncMock())
        await Bumping.prefix_bump.callback(cog,ctx)
        self.assertNotIn("view",ctx.send.await_args.kwargs)
        interaction=SimpleNamespace(guild=object(),user=object(),response=SimpleNamespace(send_message=AsyncMock()))
        await Bumping.slash_bump.callback(cog,interaction)
        self.assertNotIn("view",interaction.response.send_message.await_args.kwargs)


    async def test_revive_toggle_cannot_modify_shared_bump_role(self):
        from cogs.revive import ReviveRoleToggleView
        role=SimpleNamespace(id=99,name="Bump Pings")
        member=MagicMock(spec=discord.Member)
        member.add_roles=AsyncMock(); member.remove_roles=AsyncMock(); member.roles=[role]; member.bot=False; member.pending=False
        interaction=SimpleNamespace(guild=SimpleNamespace(id=11),channel=None,user=member,client=object(),
            response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch("cogs.revive.get_or_create_revive_role",new=AsyncMock(return_value=role)),patch("cogs.revive.selected_role",new=AsyncMock(return_value=role)):
            await ReviveRoleToggleView().children[0].callback(interaction)
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()
        self.assertIn("Bump Pings",interaction.followup.send.await_args.args[0])


class BumpAccessCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild=SimpleNamespace(id=11,owner_id=900,me=SimpleNamespace(
            top_role=90,guild_permissions=discord.Permissions(manage_roles=True)))
        self.actor=MagicMock(spec=discord.Member)
        self.actor.guild=self.guild;self.actor.id=900;self.actor.bot=False
        self.actor.guild_permissions=discord.Permissions(administrator=True)
        self.actor.top_role=100
        self.member=MagicMock(spec=discord.Member)
        self.member.guild=self.guild;self.member.id=12;self.member.bot=False
        self.member.top_role=1;self.member.roles=[]
        self.member.guild_permissions=discord.Permissions.none()
        self.member.add_roles=AsyncMock();self.member.remove_roles=AsyncMock()
        self.role=MagicMock(spec=discord.Role)
        self.role.guild=self.guild;self.role.id=21;self.role.name="Bump Pings"
        self.role.managed=False;self.role.is_default.return_value=False
        self.role.__lt__.return_value=True;self.role.__ge__.return_value=False
        self.role.permissions=discord.Permissions(read_messages=True,read_message_history=True)
        self.channel=MagicMock(spec=discord.TextChannel)
        self.channel.id=55;self.channel.guild=self.guild
        self.channel.overwrites_for.side_effect=lambda target: (
            discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
            if target is self.role else discord.PermissionOverwrite())
        self.guild.channels=[self.channel]
        self.cog=Bumping.__new__(Bumping)
        self.cog.bot=SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(return_value=None)))

    async def change(self,action):
        with patch("cogs.bumping.selected_role",new=AsyncMock(return_value=self.role)),patch("cogs.bumping.configured_channel",new=AsyncMock(return_value=self.channel)):
            return await self.cog.change_bump_access(self.guild,self.actor,self.member,action)

    async def test_admin_grants_and_revokes_only_existing_role(self):
        message,changed=await self.change("grant")
        self.assertTrue(changed,message)
        self.member.add_roles.assert_awaited_once()
        self.assertIs(self.member.add_roles.await_args.args[0],self.role)
        self.member.roles=[self.role]
        self.role.permissions=discord.Permissions(mention_everyone=True,create_instant_invite=True)
        message,changed=await self.change("revoke")
        self.assertTrue(changed,message)
        self.member.remove_roles.assert_awaited_once()
        self.assertIs(self.member.remove_roles.await_args.args[0],self.role)

    async def test_unsafe_role_and_other_guild_denied(self):
        self.role.permissions=discord.Permissions(mention_everyone=True,create_instant_invite=True)
        message,changed=await self.change("grant")
        self.assertFalse(changed)
        self.assertIn("unsafe",message)
        self.member.add_roles.assert_not_awaited()
        self.role.permissions=discord.Permissions.none()
        self.member.guild=SimpleNamespace(id=99)
        self.assertFalse((await self.change("grant"))[1])
        self.member.add_roles.assert_not_awaited()

    async def test_non_admin_and_member_specific_deny(self):
        self.actor.guild_permissions=discord.Permissions(manage_roles=True)
        self.assertFalse((await self.change("grant"))[1])
        self.actor.guild_permissions=discord.Permissions(administrator=True)
        self.channel.overwrites_for.side_effect=lambda target: (
            discord.PermissionOverwrite(view_channel=True,send_messages=True)
            if target is self.role else discord.PermissionOverwrite(view_channel=False))
        self.assertFalse((await self.change("grant"))[1])
        self.member.add_roles.assert_not_awaited()
