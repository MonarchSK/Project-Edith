"""Dashboard offline security and integration tests with mocked Discord OAuth."""
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
from urllib.parse import urlsplit,parse_qs
import unittest
from unittest.mock import AsyncMock,MagicMock,patch
from aiohttp.test_utils import TestClient,TestServer
import discord

from core.database import initialize_database
from dashboard.auth import DashboardConfig,DiscordOAuth,Sessions,OAuthError
from dashboard.store import DashboardStore
from dashboard.webapp import Dashboard,validate_settings
from core.routing import CHANNEL_FIELDS


def fixture_guild(gid,name):
    guild=MagicMock(spec=discord.Guild)
    guild.id=gid;guild.name=name;guild.member_count=42;guild.unavailable=False
    guild.default_role=MagicMock(spec=discord.Role)
    guild.default_role.id=gid
    guild.default_role.name="@everyone"
    guild.default_role.is_default.return_value=True
    guild.default_role.managed=False
    role=MagicMock(spec=discord.Role)
    role.id=gid*100+1;role.name="Staff <role>";role.guild=guild
    role.is_default.return_value=False;role.managed=False
    guild.roles=[guild.default_role,role]
    guild.get_role.side_effect=lambda rid: role if rid==role.id else None
    public=MagicMock(spec=discord.TextChannel)
    public.id=gid*10+1;public.name="general";public.guild=guild
    public.permissions_for.return_value=discord.Permissions(view_channel=True)
    private=MagicMock(spec=discord.TextChannel)
    private.id=gid*10+2;private.name="audit";private.guild=guild
    private.permissions_for.return_value=discord.Permissions.none()
    guild.channels=[public,private]
    guild.text_channels=[public,private]
    guild.get_channel.side_effect=lambda cid: next((c for c in guild.channels if c.id==cid),None)
    member=MagicMock(spec=discord.Member)
    member.id=99;member.guild=guild;member.bot=False;member.display_name="Admin"
    member.guild_permissions=discord.Permissions(administrator=True)
    guild.fetch_member=AsyncMock(return_value=member)
    guild.get_member.return_value=member
    return guild


class SessionTests(unittest.TestCase):
    def test_state_one_time_and_session_rotation(self):
        sessions=Sessions(limit=2)
        k,s=sessions.begin()
        self.assertTrue(sessions.consume(k,s))
        self.assertFalse(sessions.consume(k,s))
        k,s=sessions.begin()
        self.assertFalse(sessions.consume(k,"bad"))
        self.assertFalse(sessions.consume(k,s))
        sid=sessions.create(1,"user","private-token",3600)
        session=sessions.get(sid)
        self.assertNotIn("private-token",repr(session))
        new=sessions.create(1,"user","new-token",3600,old=sid)
        self.assertIsNone(sessions.get(sid))
        self.assertIsNotNone(sessions.get(new))
        sessions.logout(new)
        self.assertIsNone(sessions.get(new))

    def test_https_or_loopback_only(self):
        env={"DASHBOARD_ENABLED":"1","DASHBOARD_CLIENT_ID":"123","DASHBOARD_CLIENT_SECRET":"secret",
             "DASHBOARD_PUBLIC_URL":"http://example.com","DASHBOARD_HOST":"0.0.0.0"}
        with patch.dict("os.environ",env,clear=True):
            self.assertFalse(DashboardConfig.from_env().enabled)
        env.update(DASHBOARD_PUBLIC_URL="https://example.com")
        with patch.dict("os.environ",env,clear=True):
            self.assertTrue(DashboardConfig.from_env().secure)
        env.update(DASHBOARD_PUBLIC_URL="http://127.0.0.1:8080",DASHBOARD_HOST="127.0.0.1")
        with patch.dict("os.environ",env,clear=True):
            self.assertTrue(DashboardConfig.from_env().enabled)


class OAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_oauth_admin_pagination_and_nonadmin_filter(self):
        oauth=DiscordOAuth(DashboardConfig(True,"123","secret","https://example.com"))
        oauth.request=AsyncMock(side_effect=[
            [{"id":str(i),"permissions":"0","owner":False} for i in range(1,201)],
            [{"id":"201","permissions":"8","owner":False},{"id":"202","permissions":"0","owner":True},
             {"id":"203","permissions":"32","owner":False}]])
        result=await oauth.admin_guilds("token")
        self.assertEqual(result,{201,202})
        self.assertEqual(oauth.request.await_args.kwargs["params"]["after"],"200")

    async def test_token_exchange_scopes_and_identity(self):
        oauth=DiscordOAuth(DashboardConfig(True,"123","secret","https://example.com"))
        oauth.request=AsyncMock(side_effect=[{"access_token":"token","expires_in":100,"scope":"identify guilds"},
            {"id":"99","username":"Tester"}])
        self.assertEqual(await oauth.exchange("code"),(99,"Tester","token",100))
        oauth.request=AsyncMock(return_value={"access_token":"token","expires_in":100,"scope":"identify"})
        with self.assertRaises(OAuthError):
            await oauth.exchange("code")


class DashboardWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path=Path(self.tmp.name)/"test.db";initialize_database(path)
        self.a=fixture_guild(11,"Chill <script>alert(1)</script>")
        self.b=fixture_guild(22,"Unrelated private server")
        self.bot=SimpleNamespace(db_path=str(path),is_ready=lambda:True,
            guilds=[self.a,self.b],get_guild=lambda id: self.a if id==11 else self.b if id==22 else None,
            get_cog=lambda name:None)
        self.settings=DashboardConfig(True,"123","secret","http://127.0.0.1:8080")
        self.oauth=SimpleNamespace(admin_guilds=AsyncMock(return_value={11}),
            authorize_url=lambda state:"https://discord.com/oauth2/authorize?state="+state,
            exchange=AsyncMock(return_value=(99,"<user>","TOKEN-NEVER-EXPOSE",3600)))
        self.dash=Dashboard(self.bot,self.settings,oauth=self.oauth)
        self.sid=self.dash.sessions.create(99,"<user>","TOKEN-NEVER-EXPOSE",3600)
        self.session=self.dash.sessions.get(self.sid)
        self.client=TestClient(TestServer(self.dash.app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.headers={"Cookie":f"{self.dash.cookie}={self.sid}","Origin":self.settings.public_url}
        self.store=self.dash.store
        self.store.save(22,99,{"prefix":"private-unrelated"})
        with sqlite3.connect(path) as conn:
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name) VALUES(11,7,'one')")
            conn.execute("INSERT INTO levels(guild_id,user_id,user_name) VALUES(22,8,'other')")
            conn.execute("INSERT INTO warnings(guild_id,user_id,moderator_id,reason) VALUES(22,8,99,'private reason')")

    async def get(self,path,headers=None):
        return await self.client.get(path,headers=self.headers if headers is None else headers,allow_redirects=False)

    async def post(self,path,fields,headers=None):
        return await self.client.post(path,data=fields,headers=self.headers if headers is None else headers,allow_redirects=False)

    async def test_public_legal_pages_no_signin_or_private_data(self):
        with patch.dict("os.environ", {"EDITH_CONTACT_EMAIL":"privacy@example.com"}):
            for path,title in (("/terms","Terms of Service"),("/privacy","Privacy Policy")):
                r=await self.get(path,{})
                self.assertEqual(r.status,200)
                self.assertEqual(r.content_type,"text/html")
                body=await r.text()
                self.assertIn(title,body)
                self.assertIn("mailto:privacy@example.com",body)
                self.assertIn('href="/terms"',body)
                self.assertIn('href="/privacy"',body)
                self.assertNotIn("TOKEN-NEVER-EXPOSE",body)
                self.assertNotIn("private-unrelated",body)
                self.assertNotIn("Unrelated private server",body)
                self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.oauth.admin_guilds.assert_not_awaited()
        self.assertEqual((await self.get("/servers",{})).status,303)

    async def test_public_brand_asset_and_login(self):
        r = await self.get("/", {})
        self.assertEqual(r.status, 200)
        self.assertIn('src="/assets/edith-banner.jpg"', await r.text())
        r = await self.get("/assets/edith-banner.jpg", {})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.content_type, "image/jpeg")
        self.assertTrue((await r.read()).startswith(b"\xff\xd8"))
        self.oauth.admin_guilds.assert_not_awaited()

    async def test_public_module_art_is_allowlisted_and_requires_no_session(self):
        from core.presentation import PANEL_LABELS
        for key in PANEL_LABELS:
            r = await self.get(f"/assets/panel/{key}.png", {})
            self.assertEqual(r.status, 200)
            self.assertEqual(r.content_type, "image/png")
            self.assertTrue((await r.read()).startswith(b"\x89PNG"))
        self.assertEqual((await self.get("/assets/panel/unknown.png", {})).status,404)
        self.oauth.admin_guilds.assert_not_awaited()

    async def test_contact_is_not_an_arbitrary_html_or_url(self):
        with patch.dict("os.environ", {"EDITH_CONTACT_EMAIL":'bad"><script>alert(1)</script>'}):
            body=await (await self.get("/privacy",{})).text()
            self.assertNotIn("<script>",body)
            self.assertNotIn("mailto:",body)
            self.assertIn("before public launch",body)

    async def test_unauthenticated_access_and_server_intersection(self):
        r=await self.get("/servers",{})
        self.assertEqual(r.status,303)
        r=await self.get("/servers")
        body=await r.text()
        self.assertEqual(r.status,200)
        self.assertIn("Chill &lt;script&gt;",body)
        self.assertNotIn("Unrelated private server",body)
        self.assertNotIn("TOKEN-NEVER-EXPOSE",body)
        self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.assertIn("frame-ancestors 'none'",r.headers["Content-Security-Policy"])
        self.assertEqual((await self.get("/servers/22")).status,403)
        r=await self.get("/servers/11")
        self.assertEqual(r.status,200)
        self.assertIn("Ranked members",await r.text())
        self.assertEqual(self.store.snapshot(11)[0]["ranked"],1)
        self.assertEqual(self.store.snapshot(11)[0]["warnings"],0)
        self.a.fetch_member.assert_awaited_with(99)

    async def test_legacy_community_can_share_backup_vault_without_exposing_channel(self):
        with patch("config.OPERATOR_BACKUP_GUILD_ID",11), patch("config.LEGACY_GUILD_ID",11), patch("config.BACKUP_CHANNEL_ID",112):
            response=await self.get("/servers")
            self.assertIn("Chill &lt;script&gt;",await response.text())
            response=await self.get("/servers/11?tab=channels")
            self.assertEqual(response.status,200)
            self.assertNotIn('value="112"',await response.text())
            fields={k:"auto" for k in CHANNEL_FIELDS}
            fields.update(csrf=self.session.csrf,bump="112")
            self.assertEqual((await self.post("/servers/11/settings/channels",fields)).status,400)
            self.assertEqual((await self.get("/servers/22")).status,403)

    async def test_dedicated_backup_guild_remains_unavailable(self):
        with patch("config.OPERATOR_BACKUP_GUILD_ID",11), patch("config.LEGACY_GUILD_ID",22):
            self.assertNotIn("Chill &lt;script&gt;",await (await self.get("/servers")).text())
            self.assertEqual((await self.get("/servers/11")).status,403)

    async def test_permission_revocation_blocks_every_request(self):
        self.oauth.admin_guilds.return_value=set()
        self.assertEqual((await self.get("/servers/11")).status,403)
        self.oauth.admin_guilds.return_value={11}
        self.a.fetch_member.return_value.guild_permissions=discord.Permissions(manage_guild=True)
        self.assertEqual((await self.get("/servers/11")).status,403)
        r=await self.post("/servers/11/settings/general",{"csrf":self.session.csrf,"prefix":"!"})
        self.assertEqual(r.status,403)
        self.assertNotIn("prefix",self.store.settings(11))

    async def test_csrf_origin_and_valid_local_save(self):
        path="/servers/11/settings/general"
        self.assertEqual((await self.post(path,{"prefix":"!"})).status,403)
        bad={**self.headers,"Origin":"https://evil.example"}
        self.assertEqual((await self.post(path,{"csrf":self.session.csrf,"prefix":"!"},bad)).status,403)
        self.assertEqual((await self.post(path,[("csrf",self.session.csrf),("prefix","!"),("prefix","?")])).status,403)
        with patch("dashboard.webapp.private_security_log",new=AsyncMock()) as log:
            response=await self.post(path,{"csrf":self.session.csrf,"prefix":"!"})
        self.assertEqual(response.status,303)
        self.assertEqual(self.store.settings(11)["prefix"],"!")
        self.assertEqual(self.store.settings(22)["prefix"],"private-unrelated")
        self.assertEqual(self.store.snapshot(11)[2][0]["fields"],"prefix")
        log.assert_awaited_once()

    async def test_channels_reject_foreign_and_public_log(self):
        fields={k:"auto" for k in CHANNEL_FIELDS}
        fields["csrf"]=self.session.csrf
        fields["bump"]="221"
        self.assertEqual((await self.post("/servers/11/settings/channels",fields)).status,400)
        fields["bump"]="111"
        fields["audit"]="111"
        self.assertEqual((await self.post("/servers/11/settings/channels",fields)).status,400)
        fields["audit"]="112"
        with patch("dashboard.webapp.private_security_log",new=AsyncMock()):
            self.assertEqual((await self.post("/servers/11/settings/channels",fields)).status,303)
        self.assertEqual(self.store.settings(11)["bump"],111)
        self.assertEqual(self.store.settings(11)["audit"],112)

    async def test_ai_disabled_and_unknown_fields_no_write(self):
        r=await self.post("/servers/11/settings/ai",{"csrf":self.session.csrf,"ai_enabled":"on",
            "ai_mode":"commands","ai_memory":"off","ai_daily_limit":"20"})
        self.assertEqual(r.status,400)
        r=await self.post("/servers/11/settings/general",{"csrf":self.session.csrf,"prefix":"?","BACKUP_CHANNEL_ID":"99"})
        self.assertEqual(r.status,400)
        self.assertNotIn("prefix",self.store.settings(11))

    async def test_oauth_callback_state_and_secret_cookie(self):
        r=await self.get("/login",{})
        state=parse_qs(urlsplit(r.headers["Location"]).query)["state"][0]
        challenge=r.cookies[self.dash.state_cookie].value
        cookie={"Cookie":f"{self.dash.state_cookie}={challenge}"}
        response=await self.get(f"/auth/callback?state={state}&code=test",cookie)
        self.assertEqual(response.status,303)
        sid=response.cookies[self.dash.cookie]
        self.assertTrue(sid["httponly"])
        self.assertEqual(sid["samesite"],"Lax")
        self.assertNotEqual(sid.value,"TOKEN-NEVER-EXPOSE")
        response=await self.get(f"/auth/callback?state={state}&code=test",cookie)
        self.assertEqual(response.status,400)
        self.oauth.exchange.assert_awaited_once()

    async def test_every_tab_renders_and_logout(self):
        for tab in ("overview","general","channels","staff","automod","ai","giveaways","activity"):
            response=await self.get(f"/servers/11?tab={tab}")
            self.assertEqual(response.status,200,tab)
            self.assertNotIn("TOKEN-NEVER-EXPOSE",await response.text())
        r=await self.post("/logout",{"csrf":self.session.csrf})
        self.assertEqual(r.status,303)
        self.assertIsNone(self.dash.sessions.get(self.sid))
