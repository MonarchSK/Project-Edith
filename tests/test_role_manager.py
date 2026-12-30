from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch
import discord
from cogs.role_manager import RoleManager, cleanup_eligible, role_specs, fingerprint, collect_ids, raw_overwrite_ids, channel_overwrite_refs, raw_role_overwrites, VIEW_CHANNEL, rank_role_positions, staff_ceiling
import config

def fake_guild():
    g=MagicMock(spec=discord.Guild)
    g.id=123
    g.owner_id=1
    g.me.guild_permissions.manage_roles=True
    g.channels=[]
    return g

def fake_role(guild,name="Extra",id=100):
    r=MagicMock(spec=discord.Role)
    r.guild=guild; r.name=name; r.id=id; r.position=1
    r.is_default.return_value=False; r.managed=False; r.tags=None
    r.hoist=False; r.mentionable=False; r.permissions=discord.Permissions.none()
    r.color=discord.Color.default(); r.__lt__.return_value=True
    r.delete=AsyncMock()
    return r

class RoleSafety(TestCase):
    def test_preserves_assigned_referenced_privileged_and_protected(self):
        g=fake_guild(); r=fake_role(g)
        self.assertTrue(cleanup_eligible(r,g,0,set()))
        self.assertFalse(cleanup_eligible(r,g,1,set()))
        self.assertTrue(cleanup_eligible(r,g,1,set(),allow_assigned=True))
        self.assertFalse(cleanup_eligible(r,g,1,{r.id},allow_assigned=True))
        self.assertFalse(cleanup_eligible(r,g,None,set()))
        self.assertFalse(cleanup_eligible(r,g,0,{r.id}))
        r.permissions=discord.Permissions(manage_messages=True)
        self.assertFalse(cleanup_eligible(r,g,0,set()))
        r.permissions=discord.Permissions.none()
        for name in ("Member","Director","Chat Revive","Gold Operative","Bump Pings","Custom #123456","Booster"):
            r.name=name
            self.assertFalse(cleanup_eligible(r,g,0,set()),name)
        r.name="Extra";r.managed=True
        self.assertFalse(cleanup_eligible(r,g,0,set()))

    def test_explicit_level_retirement_only_exact_cosmetic_names(self):
        g=fake_guild(); role=fake_role(g,"Silver Operative",100)
        self.assertTrue(cleanup_eligible(role,g,2,set(),allow_assigned=True,retirement=True))
        self.assertFalse(cleanup_eligible(role,g,2,{role.id},allow_assigned=True,retirement=True))
        role.permissions=discord.Permissions(manage_channels=True)
        self.assertFalse(cleanup_eligible(role,g,2,set(),allow_assigned=True,retirement=True))
        role.permissions=discord.Permissions.none();role.name="Member"
        self.assertFalse(cleanup_eligible(role,g,2,set(),allow_assigned=True,retirement=True))

    def test_raw_unknown_channel_refs_fail_closed(self):
        self.assertEqual(raw_overwrite_ids([{"id":"1","type":99,"permission_overwrites":[{"id":"456"}]}]),{456})
        with self.assertRaises(RuntimeError):
            raw_overwrite_ids([{"type":99}])

    def test_setting_references(self):
        refs=set(); collect_ids({"staff_roles":{"123":3},"role_ids":[456],"bool":True},refs)
        self.assertTrue({123,456}.issubset(refs))

class RoleWorkflow(IsolatedAsyncioTestCase):
    def make_manager(self):
        settings={}
        async def get(g,k,default=None): return settings.get((g,k),default)
        async def set_(g,k,v): settings[g,k]=v
        async def set_many(g,values):
            for k,v in values.items(): settings[g,k]=v
        bot=SimpleNamespace(guild_settings=SimpleNamespace(get=get,set=set_,set_many=set_many),
                            get_cog=MagicMock(return_value=None))
        return RoleManager(bot), settings

    async def test_startup_opt_in_and_idempotent_additive_setup(self):
        manager,settings=self.make_manager();g=fake_guild()
        roles=[fake_role(g,"Member",99),fake_role(g,"Admin",98)]
        roles[1].permissions=discord.Permissions(administrator=True)
        g.fetch_roles=AsyncMock(side_effect=lambda:list(roles))
        async def create_role(**kwargs):
            role=fake_role(g,kwargs["name"],1000+len(roles))
            self.assertEqual(kwargs["permissions"].value,0)
            roles.append(role);return role
        g.create_role=AsyncMock(side_effect=create_role)
        self.assertEqual(await manager.startup(g),"Disabled")
        g.create_role.assert_not_awaited()
        settings[g.id,"role_autosetup"]=True
        await manager.startup(g)
        created=g.create_role.await_count
        self.assertGreater(created,0)
        await manager.startup(g)
        self.assertEqual(g.create_role.await_count,created)
        self.assertTrue(roles[1].permissions.administrator)
        roles[0].delete.assert_not_awaited()
        self.assertIn("98", settings[g.id,"staff_roles"])

    async def test_level_migration_backfills_before_deleting_only_verified_old_roles(self):
        from core.progression import MILESTONE_ROLES
        manager,settings=self.make_manager(); g=fake_guild()
        reward_roles=[fake_role(g,name,1000+level) for level,(name,_) in MILESTONE_ROLES.items()]
        old=fake_role(g,"Silver Operative",500)
        protected=fake_role(g,"Bronze Operative",501)
        other=fake_role(g,"Member",502)
        g.fetch_roles=AsyncMock(return_value=[*reward_roles,old,protected,other])
        g.fetch_automod_rules=AsyncMock(return_value=[])
        member=SimpleNamespace(bot=False,roles=[],add_roles=AsyncMock())
        g.get_member.return_value=member
        cursor=SimpleNamespace(fetchall=AsyncMock(return_value=[(77,20)]))
        context=MagicMock()
        context.__aenter__=AsyncMock(return_value=cursor)
        context.__aexit__=AsyncMock(return_value=False)
        manager.bot.db=SimpleNamespace(execute=MagicMock(return_value=context))
        settings[g.id,"edith_role_ids"]=[500,501,502]
        async def snapshot(guild,role_id,**kwargs):
            self.assertTrue(kwargs["retirement"])
            member.add_roles.assert_awaited_once()
            return [(old,1)] if role_id==500 else []
        manager.snapshot=AsyncMock(side_effect=snapshot)
        manager.transfer_bronze_giveaway=AsyncMock(return_value=False)
        with patch.object(config,"LEGACY_GUILD_ID",g.id),patch("cogs.role_manager.safe_milestone_role",new=AsyncMock(return_value=True)),patch("cogs.role_manager.private_security_log",new=AsyncMock()):
            await manager.retire_legacy_levels(g)
        self.assertEqual(member.add_roles.await_args.args,tuple(reward_roles[:3]))
        old.delete.assert_awaited_once()
        protected.delete.assert_not_awaited()
        other.delete.assert_not_awaited()
        self.assertEqual(settings[g.id,"edith_role_ids"],[501,502])
        self.assertFalse(settings[g.id,"level_roles_v3_complete"])

    async def test_align_rank_roles_only_milestone_slots_and_backfill_earned(self):
        from core.progression import MILESTONE_ROLES
        manager,settings=self.make_manager();g=fake_guild()
        ranks=[fake_role(g,name,1000+lvl) for lvl,(name,_) in MILESTONE_ROLES.items()]
        for role,pos in zip(ranks,range(11,0,-1)):role.position=pos
        staff=fake_role(g,"Moderator",90);staff.position=15
        botrole=fake_role(g,"EDITH",91);botrole.position=20
        memberrole=fake_role(g,"Member",99);memberrole.position=12
        g.me.top_role=botrole
        roles=[*ranks,staff,botrole,memberrole]
        g.fetch_roles=AsyncMock(return_value=roles)
        g.fetch_automod_rules=AsyncMock(return_value=[])
        async def reorder(positions,**kwargs):
            self.assertEqual(set(positions),set(ranks))
            self.assertEqual(list(positions.values()),list(range(1,12)))
            for role,pos in positions.items():role.position=pos
            return roles
        g.edit_role_positions=AsyncMock(side_effect=reorder)
        member=SimpleNamespace(bot=False,roles=[],add_roles=AsyncMock())
        g.get_member.return_value=member
        cursor=SimpleNamespace(fetchall=AsyncMock(return_value=[(77,20)]))
        context=MagicMock()
        context.__aenter__=AsyncMock(return_value=cursor);context.__aexit__=AsyncMock(return_value=False)
        manager.bot.db=SimpleNamespace(execute=MagicMock(return_value=context))
        with patch.object(config,"LEGACY_GUILD_ID",g.id),patch("cogs.role_manager.safe_milestone_role",new=AsyncMock(return_value=True)),patch("cogs.role_manager.private_security_log",new=AsyncMock()):
            await manager.align_rank_roles(g)
            member.roles=ranks[:3]
            await manager.align_rank_roles(g)
        g.edit_role_positions.assert_awaited_once()
        self.assertEqual(staff.position,15)
        self.assertEqual(member.add_roles.await_args.args,tuple(ranks[:3]))

    async def test_align_rank_roles_refuses_staff_crossing(self):
        from core.progression import MILESTONE_ROLES
        manager,_=self.make_manager();g=fake_guild()
        ranks=[fake_role(g,n,1000+lvl) for lvl,(n,_) in MILESTONE_ROLES.items()]
        for r,pos in zip(ranks,range(1,12)):r.position=pos
        staff=fake_role(g,"Moderator",2);staff.position=7
        botrole=fake_role(g,"EDITH",3);botrole.position=20;g.me.top_role=botrole
        g.fetch_roles=AsyncMock(return_value=[*ranks,staff,botrole]);g.edit_role_positions=AsyncMock()
        with patch.object(config,"LEGACY_GUILD_ID",g.id):
            await manager.align_rank_roles(g)
        g.edit_role_positions.assert_not_awaited()

    async def test_bronze_transfer_verifies_new_overwrite_before_deletion(self):
        manager,settings=self.make_manager(); g=fake_guild()
        bronze=fake_role(g,"Bronze Operative",500)
        cadet=fake_role(g,"LVL 05 · Cadet",505)
        channel=MagicMock(spec=discord.TextChannel);channel.id=20;channel.name="🎉・giveaways";channel.guild=g
        old_overwrite={"id":"500","type":0,"allow":str(VIEW_CHANNEL),"deny":"0"}
        new_overwrite={"id":"505","type":0,"allow":str(VIEW_CHANNEL),"deny":"0"}
        before=[{"id":"20","permission_overwrites":[old_overwrite]}]
        after=[{"id":"20","permission_overwrites":[old_overwrite,new_overwrite]}]
        g._state.http.get_all_guild_channels=AsyncMock(side_effect=[before,after])
        manager.snapshot=AsyncMock(return_value=[(bronze,1)])
        channel.set_permissions=AsyncMock()
        with patch.object(config,"LEGACY_GUILD_ID",g.id),patch("cogs.role_manager.configured_channel",new=AsyncMock(return_value=channel)):
            self.assertTrue(await manager.transfer_bronze_giveaway(g,bronze,cadet))
        self.assertEqual(channel.set_permissions.await_args.kwargs["overwrite"],discord.PermissionOverwrite(view_channel=True))
        bronze.delete.assert_awaited_once()
        self.assertEqual(settings[g.id,"cadet_giveaway_view"],{"role_id":505,"channel_id":20})
        self.assertEqual(manager.snapshot.await_count,2)

    async def test_bronze_transfer_retains_role_if_result_not_verified(self):
        manager,settings=self.make_manager();g=fake_guild()
        bronze=fake_role(g,"Bronze Operative",500);cadet=fake_role(g,"LVL 05 · Cadet",505)
        channel=MagicMock(spec=discord.TextChannel);channel.id=20;channel.name="giveaways";channel.guild=g
        channel.set_permissions=AsyncMock()
        before=[{"id":"20","permission_overwrites":[{"id":"500","type":0,"allow":str(VIEW_CHANNEL),"deny":"0"}]}]
        g._state.http.get_all_guild_channels=AsyncMock(return_value=before)
        manager.snapshot=AsyncMock(return_value=[(bronze,1)])
        with patch.object(config,"LEGACY_GUILD_ID",g.id),patch("cogs.role_manager.configured_channel",new=AsyncMock(return_value=channel)):
            self.assertFalse(await manager.transfer_bronze_giveaway(g,bronze,cadet))
        bronze.delete.assert_not_awaited()

    async def test_unknown_channel_type_reads_raw_permission_references(self):
        g=SimpleNamespace(id=123,fetch_channels=AsyncMock(side_effect=discord.InvalidData("new channel type")),
            _state=SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=[
                {"type":99,"permission_overwrites":[{"id":"567"}]}]))))
        self.assertEqual(await channel_overwrite_refs(g),{567})

    async def test_preview_then_confirm_only_verified_roles(self):
        manager,_=self.make_manager();g=fake_guild();role=fake_role(g)
        manager.snapshot=AsyncMock(return_value=[(role,0)])
        ctx=SimpleNamespace(guild=g,author=SimpleNamespace(id=1),channel=None,
                            defer=AsyncMock(),send=AsyncMock())
        with patch("cogs.role_manager.private_security_log",new=AsyncMock()):
            await manager.roleclean.callback(manager,ctx,"preview")
            role.delete.assert_not_awaited()
            token=manager.previews[g.id][2]
            await manager.roleclean.callback(manager,ctx,"wrong")
            role.delete.assert_not_awaited()
            # Owner confirmation, but the selected role changed before deletion.
            role.name="Changed"
            await manager.roleclean.callback(manager,ctx,token)
            role.delete.assert_not_awaited()
            await manager.roleclean.callback(manager,ctx,"preview")
            await manager.roleclean.callback(manager,ctx,manager.previews[g.id][2])
            role.delete.assert_awaited_once()

    async def test_assigned_retirement_is_individual_and_bound_to_count(self):
        manager,_=self.make_manager();g=fake_guild();role=fake_role(g)
        manager.snapshot=AsyncMock(return_value=[(role,3)])
        ctx=SimpleNamespace(guild=g,author=SimpleNamespace(id=1),channel=None,
                            defer=AsyncMock(),send=AsyncMock())
        with patch("cogs.role_manager.private_security_log",new=AsyncMock()):
            await manager.roleclean.callback(manager,ctx,"preview",role)
            manager.snapshot.assert_awaited_with(g,role.id)
            role.delete.assert_not_awaited()
            token=manager.previews[g.id][2]
            manager.snapshot.return_value=[(role,4)]
            await manager.roleclean.callback(manager,ctx,token)
            role.delete.assert_not_awaited()
            await manager.roleclean.callback(manager,ctx,"preview",role)
            await manager.roleclean.callback(manager,ctx,manager.previews[g.id][2])
            role.delete.assert_awaited_once()

    async def test_member_role_cannot_be_granted_manually(self):
        manager,_=self.make_manager();g=fake_guild()
        role=fake_role(g,config.MEMBER_ROLE_NAME)
        member=SimpleNamespace(id=2,guild=g,bot=False,add_roles=AsyncMock(),remove_roles=AsyncMock())
        g.fetch_role=AsyncMock(return_value=role)
        g.fetch_member=AsyncMock(return_value=member)
        ctx=SimpleNamespace(guild=g,author=SimpleNamespace(id=1),channel=None,defer=AsyncMock(),send=AsyncMock())
        await manager.rolemanage.callback(manager,ctx,member,role,"grant")
        member.add_roles.assert_not_awaited()

    async def test_staff_role_is_protected_in_shared_backup_guild(self):
        manager,settings=self.make_manager();g=fake_guild()
        role=fake_role(g,"Admin")
        role.permissions=discord.Permissions(administrator=True)
        settings[g.id,"staff_roles"]={str(role.id):5}
        member=SimpleNamespace(id=2,guild=g,bot=False,add_roles=AsyncMock(),remove_roles=AsyncMock())
        g.fetch_role=AsyncMock(return_value=role)
        g.fetch_member=AsyncMock(return_value=member)
        ctx=SimpleNamespace(guild=g,author=SimpleNamespace(id=1),channel=None,defer=AsyncMock(),send=AsyncMock())
        with patch("config.OPERATOR_BACKUP_GUILD_ID",g.id),patch("config.LEGACY_GUILD_ID",g.id):
            await manager.rolemanage.callback(manager,ctx,member,role,"grant")
        member.add_roles.assert_not_awaited()

    async def test_nonowner_cannot_preview(self):
        manager,_=self.make_manager();g=fake_guild()
        manager.snapshot=AsyncMock()
        ctx=SimpleNamespace(guild=g,author=SimpleNamespace(id=42),channel=None,send=AsyncMock())
        await manager.roleclean.callback(manager,ctx,"preview")
        manager.snapshot.assert_not_awaited()
