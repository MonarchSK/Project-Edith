from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch
import discord
from cogs.role_hub import RoleHub, NexusView, nexus_embed, ChoicesSelect
from core.role_hub import catalog, safe_public_role, safe_milestone_role, extra_role_specs
from test_role_manager import fake_guild, fake_role

class RoleNexusTests(IsolatedAsyncioTestCase):
    def setup_objects(self):
        guild=fake_guild()
        guild.roles=[]; guild.me.guild_permissions.manage_guild=False
        settings={(guild.id,"rolehub_enabled"):True}
        async def get(g,k,default=None): return settings.get((g,k),default)
        async def set_(g,k,v): settings[g,k]=v
        bot=SimpleNamespace(guild_settings=SimpleNamespace(get=get,set=set_),get_cog=MagicMock(return_value=None))
        cog=RoleHub(bot)
        member=MagicMock(spec=discord.Member)
        member.id=42;member.guild=guild;member.bot=False;member.pending=False;member.roles=[]
        member.add_roles=AsyncMock();member.remove_roles=AsyncMock()
        guild.fetch_member=AsyncMock(return_value=member)
        guild.fetch_roles=AsyncMock(side_effect=lambda:list(guild.roles))
        async def create_role(**kwargs):
            self.assertEqual(kwargs["permissions"].value,0)
            role=fake_role(guild,kwargs["name"],1000+len(guild.roles));guild.roles.append(role);return role
        guild.create_role=AsyncMock(side_effect=create_role)
        return cog,guild,member,settings

    async def test_compact_persistent_panel_and_catalog(self):
        cog,guild,member,settings=self.setup_objects()
        self.assertTrue(NexusView(cog).is_persistent())
        self.assertEqual(len(NexusView(cog).children),1)
        self.assertIn("Customize your community identity",nexus_embed().description)
        self.assertTrue(nexus_embed().image.url)
        self.assertEqual(len(catalog("color",guild)),20)
        self.assertNotIn("Bump Pings",catalog("alerts",guild))
        self.assertTrue(all("age" not in r.casefold() for r in extra_role_specs()))
        options=await cog.options(guild,member,"color")
        self.assertLessEqual(len(ChoicesSelect(cog,"color",options).options),25)

    async def test_block_bump_staff_permissions_and_overwrites(self):
        cog,guild,member,settings=self.setup_objects()
        role=fake_role(guild,"Red",1000)
        settings[guild.id,"bump_role"]=role.id
        self.assertFalse(await safe_public_role(cog.bot,guild,role))
        settings.pop((guild.id,"bump_role"))
        settings[guild.id,"staff_roles"]={str(role.id):3}
        self.assertFalse(await safe_public_role(cog.bot,guild,role))
        settings.pop((guild.id,"staff_roles"))
        role.permissions=discord.Permissions(manage_messages=True)
        self.assertFalse(await safe_public_role(cog.bot,guild,role))
        role.permissions=discord.Permissions.none()
        channel=MagicMock()
        channel.overwrites_for.return_value=discord.PermissionOverwrite(view_channel=False)
        guild.channels=[channel]
        self.assertFalse(await safe_public_role(cog.bot,guild,role))
        guild.channels=[]
        settings[guild.id,"automod_exempt_roles"]=[role.id]
        self.assertFalse(await safe_public_role(cog.bot,guild,role))

    async def test_cadet_view_exception_is_exact_and_legacy_only(self):
        cog,guild,member,settings=self.setup_objects()
        role=fake_role(guild,"LVL 05 · Cadet",505)
        channel=MagicMock(spec=discord.TextChannel);channel.id=20;channel.guild=guild
        guild.channels=[channel]
        channel.overwrites_for.return_value=discord.PermissionOverwrite(view_channel=True)
        settings[guild.id,"cadet_giveaway_view"]={"role_id":role.id,"channel_id":channel.id}
        import config
        with patch.object(config,"LEGACY_GUILD_ID",guild.id),patch("core.role_hub.configured_channel",new=AsyncMock(return_value=channel)):
            self.assertTrue(await safe_milestone_role(cog.bot,guild,role))
            self.assertFalse(await safe_public_role(cog.bot,guild,role))
            channel.overwrites_for.return_value=discord.PermissionOverwrite(view_channel=True,send_messages=True)
            self.assertFalse(await safe_milestone_role(cog.bot,guild,role))
            channel.overwrites_for.return_value=discord.PermissionOverwrite(view_channel=True,send_messages=False)
            self.assertFalse(await safe_milestone_role(cog.bot,guild,role))

    async def test_native_automod_exemption_and_staff_hierarchy(self):
        cog,guild,member,settings=self.setup_objects()
        role=fake_role(guild,"Red",1000)
        staff=fake_role(guild,"Moderator",1001)
        staff.permissions=discord.Permissions(moderate_members=True)
        guild.roles=[role,staff]
        role.__lt__.side_effect=lambda other: other.id!=staff.id
        self.assertFalse(await safe_public_role(cog.bot,guild,role))
        role.__lt__.side_effect=None
        guild.me.guild_permissions.manage_guild=True
        guild.fetch_automod_rules=AsyncMock(return_value=[SimpleNamespace(exempt_role_ids=[role.id])])
        self.assertIn("unsafe",await cog.apply(guild,member,"color",["Red"]))
        member.add_roles.assert_not_awaited()

    async def test_assign_one_color_and_do_not_remove_unrelated_roles(self):
        cog,guild,member,settings=self.setup_objects()
        old=fake_role(guild,"Blue",101); other=fake_role(guild,"Member",102)
        new=fake_role(guild,"Cyan",103)
        guild.roles=[old,other,new];member.roles=[old,other]
        result=await cog.apply(guild,member,"color",["Cyan"])
        self.assertEqual(result,"Roles updated.")
        self.assertEqual(member.add_roles.await_args.args,(new,))
        self.assertEqual(member.remove_roles.await_args.args,(old,))
        self.assertIn(new.id,settings[guild.id,"edith_role_ids"])

    async def test_multiple_hobbies_and_clear(self):
        cog,guild,member,settings=self.setup_objects()
        result=await cog.apply(guild,member,"hobbies",["Gaming","Poetry"])
        self.assertEqual(result,"Roles updated.")
        self.assertEqual({r.name for r in member.add_roles.await_args.args},{"Interest · Gaming","Interest · Poetry"})
        member.roles=list(member.add_roles.await_args.args)
        result=await cog.apply(guild,member,"hobbies",["__clear__"])
        self.assertEqual(result,"Roles updated.")
        self.assertEqual(set(member.remove_roles.await_args.args),set(member.roles))

    async def test_protected_revive_mapping_cannot_assign_or_remove_bump(self):
        cog,guild,member,settings=self.setup_objects()
        bump=fake_role(guild,"Bump Pings",1000)
        guild.roles=[bump];member.roles=[bump]
        settings[guild.id,"bump_role"]=bump.id;settings[guild.id,"revive_role"]=bump.id
        result=await cog.apply(guild,member,"alerts",["Chat Revive"])
        self.assertIn("unsafe",result)
        member.add_roles.assert_not_awaited();member.remove_roles.assert_not_awaited()
        await cog.apply(guild,member,"alerts",["__clear__"])
        member.remove_roles.assert_not_awaited()

    async def test_disabled_or_unverified_member_cannot_create_roles(self):
        cog,guild,member,settings=self.setup_objects()
        settings[guild.id,"rolehub_enabled"]=False
        self.assertIn("unavailable",await cog.apply(guild,member,"hobbies",["Gaming"]))
        settings[guild.id,"rolehub_enabled"]=True;settings[guild.id,"onboarding_mode"]="required"
        self.assertIn("unavailable",await cog.apply(guild,member,"hobbies",["Gaming"]))
        guild.create_role.assert_not_awaited()
