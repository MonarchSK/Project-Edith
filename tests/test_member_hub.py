import unittest
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import config
from cogs.panel_dispatch import PanelDispatch, TARGETS
from core.member_hub import HUB_NAME, HUB_TOPIC, MODULES, MemberHubView, hub_embed, hub_access, reboot_access, RebootConfirmView

class Settings:
    def __init__(self):
        self.data = {}
    async def get(self,gid,key,default=None):
        return self.data.get((gid,key),default)
    async def set_many(self,gid,values):
        self.data.update({(gid,k):v for k,v in values.items()})

class HubTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s = Settings()
        self.bot = SimpleNamespace(guild_settings=self.s, get_cog=lambda _:None, user=SimpleNamespace(id=5))
        self.cog = PanelDispatch(self.bot)
        self.scope = patch.object(config,"LEGACY_GUILD_ID",123)
        self.scope.start()
        self.addCleanup(self.scope.stop)

    def test_exact_six_selected_modules_and_persistent_menu(self):
        self.assertEqual(set(MODULES),{"nicknames","colors","birthdays","roles","levels","commands"})
        view = MemberHubView(self.cog)
        self.assertTrue(view.is_persistent())
        self.assertEqual({option.value for option in view.children[0].options},set(MODULES))
        self.assertEqual(view.children[1].custom_id,"edith:member-nexus:reboot:v1")
        self.assertIn("/panel/nexus.png", hub_embed().image.url)

    async def test_dispatch_skips_only_selected_panels_after_success(self):
        guild=SimpleNamespace(id=123)
        self.cog.refresh_member_hub=AsyncMock(return_value="posted")
        self.cog.target=AsyncMock(return_value=None)
        self.cog.activate_registration=AsyncMock()
        await self.cog.dispatch(guild)
        self.assertEqual({call.args[1] for call in self.cog.target.await_args_list},set(TARGETS)-set(MODULES))

    async def test_failed_hub_keeps_old_dispatch(self):
        guild=SimpleNamespace(id=123)
        self.cog.refresh_member_hub=AsyncMock(return_value=None)
        self.cog.target=AsyncMock(return_value=None)
        self.cog.activate_registration=AsyncMock()
        await self.cog.dispatch(guild)
        self.assertEqual({call.args[1] for call in self.cog.target.await_args_list},set(TARGETS))

    async def test_no_auto_create_other_servers(self):
        guild=SimpleNamespace(id=456,create_text_channel=AsyncMock())
        self.assertIsNone(await self.cog.hub_channel(guild,create=True))
        guild.create_text_channel.assert_not_awaited()

    async def test_create_once_with_verified_member_only(self):
        guild=SimpleNamespace(id=123,categories=[],text_channels=[],get_channel=MagicMock(return_value=None))
        guild.me=MagicMock(spec=discord.Member)
        guild.me.guild_permissions=discord.Permissions(manage_channels=True)
        guild.default_role=MagicMock(spec=discord.Role)
        member_role=MagicMock(spec=discord.Role)
        welcome=SimpleNamespace(onboarding_mode=AsyncMock(return_value="required"),member_role=AsyncMock(return_value=member_role))
        self.bot.get_cog=lambda name:welcome if name=="Welcome" else None
        channel=MagicMock(spec=discord.TextChannel)
        channel.guild=guild; channel.name=HUB_NAME; channel.id=88; channel.topic=HUB_TOPIC
        channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True,embed_links=True,read_message_history=True)
        guild.create_text_channel=AsyncMock(return_value=channel)
        self.assertIs(await self.cog.hub_channel(guild,create=True),channel)
        kwargs=guild.create_text_channel.await_args.kwargs
        self.assertFalse(kwargs["overwrites"][guild.default_role].view_channel)
        self.assertTrue(kwargs["overwrites"][member_role].view_channel)
        self.assertFalse(kwargs["overwrites"][member_role].send_messages)
        guild.get_channel.return_value=channel
        self.assertIs(await self.cog.hub_channel(guild,create=True),channel)
        guild.create_text_channel.assert_awaited_once()

    async def test_does_not_adopt_unmarked_channel(self):
        channel=SimpleNamespace(name=HUB_NAME,topic="unrelated")
        guild=SimpleNamespace(id=123,text_channels=[channel],create_text_channel=AsyncMock())
        self.assertIsNone(await self.cog.hub_channel(guild,create=True))
        guild.create_text_channel.assert_not_awaited()

    async def test_hub_rejects_unregistered_member(self):
        guild=SimpleNamespace(id=123)
        member=MagicMock(spec=discord.Member)
        member.guild=guild; member.bot=False; member.pending=False
        member.roles=[]; member.guild_permissions=discord.Permissions.none()
        channel=SimpleNamespace(id=88,permissions_for=lambda who:discord.Permissions(view_channel=True,read_message_history=True))
        self.cog.hub_channel=AsyncMock(return_value=channel)
        role=object()
        welcome=SimpleNamespace(onboarding_mode=AsyncMock(return_value="required"),member_role=AsyncMock(return_value=role))
        self.bot.get_cog=lambda name:welcome if name=="Welcome" else None
        interaction=SimpleNamespace(guild=guild,user=member,channel=channel)
        self.assertFalse(await hub_access(self.cog,interaction))
        member.roles=[role]
        self.assertTrue(await hub_access(self.cog,interaction))

    def reboot_fixture(self):
        guild=SimpleNamespace(id=123)
        member=MagicMock(spec=discord.Member)
        member.guild=guild; member.bot=False; member.pending=False; member.id=7
        member.guild_permissions=discord.Permissions(administrator=True)
        channel=SimpleNamespace(id=88,permissions_for=lambda who:discord.Permissions(view_channel=True,read_message_history=True))
        self.cog.hub_channel=AsyncMock(return_value=channel)
        self.bot.application=SimpleNamespace(team=None,owner=SimpleNamespace(id=7))
        self.bot.schedule_reboot=MagicMock(return_value=True)
        self.bot.reboot_requested=False
        interaction=SimpleNamespace(guild=guild,user=member,channel=channel,
            data={"values":["levels"]},response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock(),is_done=lambda:True),
            followup=SimpleNamespace(send=AsyncMock()),edit_original_response=AsyncMock())
        return interaction

    async def test_reboot_owner_only_and_exact_channel(self):
        i=self.reboot_fixture()
        self.assertTrue(await reboot_access(self.cog,i.guild,i.user,i.channel))
        self.assertFalse(await reboot_access(self.cog,i.guild,i.user,SimpleNamespace(id=99)))
        i.user.id=8
        self.assertFalse(await reboot_access(self.cog,i.guild,i.user,i.channel))
        self.bot.application.team=SimpleNamespace(owner_id=8)
        self.assertTrue(await reboot_access(self.cog,i.guild,i.user,i.channel))
        i.guild.id=456
        self.assertFalse(await reboot_access(self.cog,i.guild,i.user,i.channel))

    async def test_reboot_confirm_once_and_cancel(self):
        i=self.reboot_fixture()
        await MemberHubView(self.cog).reboot(i)
        view=i.followup.send.await_args.kwargs["view"]
        self.assertIsInstance(view,RebootConfirmView)
        i.user.id=8
        await view.confirm.callback(i)
        self.bot.schedule_reboot.assert_not_called()
        i.user.id=7
        await view.confirm.callback(i)
        await view.confirm.callback(i)
        self.bot.schedule_reboot.assert_called_once()
        self.bot.schedule_reboot.reset_mock()
        view=RebootConfirmView(self.cog,7,123,88)
        await view.cancel.callback(i)
        await view.confirm.callback(i)
        self.bot.schedule_reboot.assert_not_called()

    async def test_module_acknowledges_before_access_and_load(self):
        i=self.reboot_fixture()
        view=MemberHubView(self.cog)
        async def access(*args):
            i.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
            await asyncio.sleep(0)
            return True
        self.cog.content=AsyncMock(return_value=(discord.Embed(title="Rank"),None))
        with patch("core.member_hub.hub_access",side_effect=access):
            await view.children[0].callback(i)
        self.assertEqual(i.followup.send.await_args.kwargs["embed"].title,"Rank")
        self.assertTrue(i.followup.send.await_args.kwargs["ephemeral"])
        self.assertEqual(i.followup.send.await_args.kwargs["view"].timeout,300)

    async def test_module_denial_and_error_are_private(self):
        i=self.reboot_fixture()
        view=MemberHubView(self.cog)
        self.cog.content=AsyncMock()
        with patch("core.member_hub.hub_access",new=AsyncMock(return_value=False)):
            await view.children[0].callback(i)
        self.cog.content.assert_not_awaited()
        self.assertTrue(i.followup.send.await_args.kwargs["ephemeral"])
        i.followup.send.reset_mock()
        with patch("core.member_hub.hub_access",new=AsyncMock(side_effect=RuntimeError("simulated failure"))),patch("core.member_hub.traceback.print_exception"):
            await view.children[0].callback(i)
        self.assertIn("could not complete",i.followup.send.await_args.args[0])
        self.assertTrue(i.followup.send.await_args.kwargs["ephemeral"])

    async def test_reboot_acknowledges_before_owner_lookup(self):
        i=self.reboot_fixture()
        async def access(*args):
            i.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
            return False
        with patch("core.member_hub.reboot_access",side_effect=access):
            await MemberHubView(self.cog).reboot(i)
        self.assertIn("Only the application owner",i.followup.send.await_args.args[0])
        self.bot.schedule_reboot.assert_not_called()
