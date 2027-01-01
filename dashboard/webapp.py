"""Aiohttp dashboard, using the running bot for guild presence and permission checks."""
import asyncio
import hmac
from pathlib import Path
import discord
from aiohttp import web
import config
from core.routing import CHANNEL_FIELDS, configured_channel, private_log_channel, dedicated_backup_guild
from core.security import private_security_log
from core.panel_art import panel_art
from core.presentation import PANEL_LABELS
from .auth import DiscordOAuth, Sessions, OAuthError
from .store import DashboardStore
from . import views

STATIC=Path(__file__).with_name("dashboard.css")
SETTINGS_TABS={"general","channels","staff","automod","ai"}


def valid_id(value):
    return isinstance(value,str) and 1<=len(value)<=19 and value.isascii() and value.isdecimal() and 0<int(value)<2**63


def matches_secret(expected,actual):
    return isinstance(actual,str) and actual.isascii() and hmac.compare_digest(expected,actual)


def validate_settings(guild,section,data,current,ai_state):
    """Validate the complete form before any write; reject unknown and cross-guild IDs."""
    updates={};deletes=[]
    def exact(keys):
        if set(data)!=set(keys):
            raise ValueError("Unexpected or missing form fields. Reload this page and try again.")
    def boolean(key):
        if data[key] not in ("on","off"):
            raise ValueError("Choose a valid enabled or disabled value.")
        return data[key]=="on"
    if section=="general":
        exact(["prefix"])
        value=data["prefix"].strip()
        if not value:
            deletes.append("prefix")
        elif len(value)>8 or any(c.isspace() or c in "`@<>" for c in value):
            raise ValueError("Use a prefix of 1–8 non-space characters without mentions or backticks.")
        else:
            updates["prefix"]=value
    elif section=="channels":
        exact(CHANNEL_FIELDS)
        for key,value in data.items():
            if value=="auto":
                deletes.append(key)
                continue
            if value=="off":
                updates[key]=0
                continue
            if not valid_id(value):
                raise ValueError("Invalid channel selection.")
            channel=guild.get_channel(int(value))
            expected=discord.CategoryChannel if key=="ticket_category" else discord.TextChannel
            if not isinstance(channel,expected) or channel.guild.id!=guild.id or channel.id==config.BACKUP_CHANNEL_ID:
                raise ValueError("Select a channel belonging to this server, outside the backup vault.")
            if key in ("errors","audit","ticket_logs") and not private_log_channel(channel,guild):
                raise ValueError("Audit, error and ticket archive channels must be private to ordinary members.")
            updates[key]=channel.id
    elif section=="staff":
        roles={f"role_{r.id}":r for r in guild.roles if not r.managed and not r.is_default()}
        exact(["policy","bump_role","revive_role",*roles])
        if data["policy"] not in ("native","mapped"):
            raise ValueError("Choose a valid staff policy.")
        mapping={}
        for key,role in roles.items():
            tier=data[key]
            if tier not in ("0","1","2","3","4","5"):
                raise ValueError("Choose a valid staff tier.")
            if tier!="0":
                mapping[str(role.id)]=int(tier)
        if data["policy"]=="mapped":
            updates["staff_roles"]=mapping
        else:
            deletes.append("staff_roles")
        choices={}
        for key in ("bump_role","revive_role"):
            value=data[key]
            if value=="auto":
                deletes.append(key)
                continue
            if not valid_id(value):
                raise ValueError("Invalid notification role.")
            role=guild.get_role(int(value))
            if not role or role.guild.id!=guild.id or role.is_default() or role.managed:
                raise ValueError("Choose an existing normal role in this server.")
            if data["policy"]=="mapped" and str(role.id) in mapping:
                raise ValueError("Notification roles must be separate from staff tiers.")
            choices[key]=role.id
            updates[key]=role.id
        if len(choices)==2 and choices["bump_role"]==choices["revive_role"]:
            raise ValueError("Choose different bump and revive roles.")
    elif section=="automod":
        exact(["automod_mode","anti_raid","automod_invites","automod_links"])
        if data["automod_mode"] not in ("off","monitor","enforce"):
            raise ValueError("Choose a valid AutoMod mode.")
        updates["automod_mode"]=data["automod_mode"]
        for key in ("anti_raid","automod_invites","automod_links"):
            updates[key]=boolean(key)
    elif section=="ai":
        exact(["ai_enabled","ai_mode","ai_memory","ai_daily_limit"])
        ready,cap=ai_state
        value=data["ai_daily_limit"]
        if not value.isascii() or not value.isdecimal() or len(value)>5 or not 1<=int(value)<=cap:
            raise ValueError("AI limit exceeds the operator's permitted range.")
        if data["ai_mode"]=="chat" and current.get("ai_mode")!="chat":
            raise ValueError("Enable chat mode in Discord with /aiconfig mode chat so EDITH can post a privacy notice.")
        if data["ai_mode"] not in ("commands","mentions","chat"):
            raise ValueError("Choose a valid AI mode.")
        enabled=boolean("ai_enabled")
        if enabled and not ready:
            raise ValueError("The operator must configure and enable the AI service first.")
        updates.update(ai_enabled=enabled,ai_mode=data["ai_mode"],ai_memory=boolean("ai_memory"),ai_daily_limit=int(value))
    else:
        raise ValueError("Invalid settings section.")
    return updates,deletes


class Dashboard:
    def __init__(self,bot,settings,oauth=None,sessions=None):
        self.bot=bot
        self.config=settings
        self.oauth=oauth or DiscordOAuth(settings)
        self.sessions=sessions or Sessions()
        self.store=DashboardStore(bot.db_path)
        prefix="__Host-" if settings.secure else ""
        self.cookie=prefix+"edith_session"
        self.state_cookie=prefix+"edith_oauth"
        self.runner=None

    @web.middleware
    async def security_headers(self,request,handler):
        try:
            response=await handler(request)
        except web.HTTPException as error:
            response=web.Response(status=error.status,body=error.body,headers=error.headers)
        except Exception as error:
            print(f"[DASHBOARD] Request failed: {type(error).__name__}")
            response=web.Response(status=500,text="Dashboard temporarily unavailable.")
        response.headers.update({
            "Cache-Control":"no-store",
            "Referrer-Policy":"no-referrer",
            "X-Content-Type-Options":"nosniff",
            "X-Frame-Options":"DENY",
            "Content-Security-Policy":"default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            "Permissions-Policy":"camera=(), microphone=(), geolocation=()"
        })
        if self.config.secure:
            response.headers["Strict-Transport-Security"]="max-age=31536000"
        return response

    def app(self):
        app=web.Application(middlewares=[self.security_headers],client_max_size=64*1024)
        app.add_routes([
            web.get("/",self.index),web.get("/terms",self.terms),web.get("/privacy",self.privacy),web.get("/login",self.login),web.get("/auth/callback",self.callback),
            web.post("/logout",self.logout),web.get("/servers",self.servers),
            web.get(r"/servers/{guild_id:\d+}",self.guild_page),
            web.post(r"/servers/{guild_id:\d+}/settings/{section}",self.save_settings),
            web.get("/assets/dashboard.css",self.css),web.get("/assets/edith-banner.jpg",self.banner),web.get("/assets/panel/{module}.png",self.module_banner),web.get("/healthz",self.health)
        ])
        return app

    async def start(self):
        self.runner=web.AppRunner(self.app(),access_log=None)
        await self.runner.setup()
        try:
            site=web.TCPSite(self.runner,self.config.host,self.config.port)
            await site.start()
        except BaseException:
            await self.runner.cleanup()
            self.runner=None
            raise

    async def close(self):
        if self.runner:
            await self.runner.cleanup()
            self.runner=None
        self.sessions.sessions.clear()
        self.sessions.states.clear()

    @staticmethod
    def html(body,status=200):
        return web.Response(text=body,content_type="text/html",status=status)

    @staticmethod
    def redirect(path):
        return web.Response(status=303,headers={"Location":path})

    def set_cookie(self,response,name,value,age):
        response.set_cookie(name,value,max_age=age,httponly=True,secure=self.config.secure,samesite="Lax",path="/")

    def clear_cookie(self,response,name):
        response.set_cookie(name,"",max_age=0,httponly=True,secure=self.config.secure,samesite="Lax",path="/")

    def session(self,request):
        return self.sessions.get(request.cookies.get(self.cookie))

    def require_session(self,request):
        session=self.session(request)
        if not session:
            raise web.HTTPSeeOther(location="/")
        return session

    async def index(self,request):
        if self.session(request):
            return self.redirect("/servers")
        return self.html(views.login())

    async def terms(self,request):
        return self.html(views.legal_page("terms"))

    async def privacy(self,request):
        return self.html(views.legal_page("privacy"))

    async def css(self,request):
        return web.Response(text=STATIC.read_text(encoding="utf-8"),content_type="text/css")

    async def banner(self,request):
        return web.FileResponse(Path(__file__).with_name("edith-banner.jpg"))

    async def module_banner(self,request):
        module=request.match_info["module"]
        if module not in PANEL_LABELS:
            raise web.HTTPNotFound()
        return web.Response(body=await asyncio.to_thread(panel_art,module),content_type="image/png")

    async def health(self,request):
        return web.Response(text="ok" if self.bot.is_ready() else "starting",status=200 if self.bot.is_ready() else 503)

    async def login(self,request):
        key,state=self.sessions.begin()
        response=self.redirect(self.oauth.authorize_url(state))
        self.set_cookie(response,self.state_cookie,key,300)
        return response

    async def callback(self,request):
        state=request.query.get("state","")
        key=request.cookies.get(self.state_cookie)
        # Pop on the first callback, including a rejected callback.
        valid=self.sessions.consume(key,state if state.isascii() else "")
        if not valid or "error" in request.query or not 1<=len(request.query.get("code",""))<=2048:
            response=self.html(views.login("Sign-in expired or was cancelled. Please retry."),400)
            self.clear_cookie(response,self.state_cookie)
            return response
        try:
            uid,name,token,expiry=await self.oauth.exchange(request.query["code"])
        except OAuthError:
            response=self.html(views.login("Discord sign-in failed. Please try again."),502)
            self.clear_cookie(response,self.state_cookie)
            return response
        sid=self.sessions.create(uid,name,token,expiry,request.cookies.get(self.cookie))
        response=self.redirect("/servers")
        self.clear_cookie(response,self.state_cookie)
        self.set_cookie(response,self.cookie,sid,min(expiry,3600))
        return response

    async def form_data(self,request,session):
        if request.headers.get("Origin")!=self.config.public_url:
            raise web.HTTPForbidden(text="Invalid form origin.")
        data=await request.post()
        if any(len(data.getall(k))!=1 for k in data) or not matches_secret(session.csrf,data.get("csrf")):
            raise web.HTTPForbidden(text="Invalid form token.")
        result={k:v for k,v in data.items() if k!="csrf"}
        if any(not isinstance(v,str) for v in result.values()):
            raise web.HTTPBadRequest(text="Invalid form.")
        return result

    async def logout(self,request):
        session=self.require_session(request)
        if await self.form_data(request,session):
            raise web.HTTPBadRequest(text="Invalid logout request.")
        self.sessions.logout(request.cookies.get(self.cookie))
        response=self.redirect("/")
        self.clear_cookie(response,self.cookie)
        return response

    async def admin_ids(self,request,session):
        if not self.bot.is_ready():
            raise web.HTTPServiceUnavailable(text="EDITH is still connecting to Discord.")
        try:
            return await self.oauth.admin_guilds(session.access_token)
        except OAuthError as error:
            if error.expired:
                self.sessions.logout(request.cookies.get(self.cookie))
                raise web.HTTPSeeOther(location="/")
            raise web.HTTPServiceUnavailable(text="Discord server permissions could not be verified.")

    def visible_guild(self,guild):
        return guild and not guild.unavailable and not dedicated_backup_guild(guild.id)

    async def servers(self,request):
        session=self.require_session(request)
        admins=await self.admin_ids(request,session)
        guilds=sorted([g for g in self.bot.guilds if g.id in admins and self.visible_guild(g)],key=lambda g:g.name.casefold())
        return self.html(views.chooser(session,guilds))

    async def authorize(self,request):
        session=self.require_session(request)
        value=request.match_info["guild_id"]
        if not valid_id(value):
            raise web.HTTPNotFound()
        gid=int(value)
        admins=await self.admin_ids(request,session)
        guild=self.bot.get_guild(gid)
        if gid not in admins or not self.visible_guild(guild):
            raise web.HTTPForbidden(text="Server access denied.")
        # Independent live membership check using the bot, not a client-submitted role.
        try:
            member=await guild.fetch_member(session.user_id)
        except (discord.NotFound,discord.Forbidden):
            raise web.HTTPForbidden(text="Server access denied.")
        except discord.HTTPException:
            raise web.HTTPServiceUnavailable(text="Discord membership could not be verified.")
        if member.id!=session.user_id or member.guild.id!=gid or member.bot or not member.guild_permissions.administrator:
            raise web.HTTPForbidden(text="Server access denied.")
        return session,guild

    def ai_state(self):
        ai=self.bot.get_cog("AIAssistant")
        return (bool(ai and ai.config.ready),min(ai.config.guild_limit,ai.config.global_limit) if ai else 30)

    async def render_guild(self,session,guild,tab,notice="",error=False):
        s=await asyncio.to_thread(self.store.settings,guild.id)
        stats,records,changes=await asyncio.to_thread(self.store.snapshot,guild.id)
        return self.html(views.server_page(session,guild,tab,s,stats,records,changes,self.ai_state(),notice,error),400 if error else 200)

    async def guild_page(self,request):
        session,guild=await self.authorize(request)
        tab=request.query.get("tab","overview")
        if tab not in views.TABS:
            raise web.HTTPNotFound()
        notice="Changes saved." if request.query.get("saved")=="1" else ""
        return await self.render_guild(session,guild,tab,notice)

    async def save_settings(self,request):
        session,guild=await self.authorize(request)
        tab=request.match_info["section"]
        if tab not in SETTINGS_TABS:
            raise web.HTTPNotFound()
        data=await self.form_data(request,session)
        current=await asyncio.to_thread(self.store.settings,guild.id)
        try:
            updates,deletes=validate_settings(guild,tab,data,current,self.ai_state())
            if tab=="ai" and updates["ai_enabled"] and not await configured_channel(self.bot,guild,"ai"):
                raise ValueError("Configure an AI text channel in Channels before enabling AI.")
        except ValueError as exc:
            return await self.render_guild(session,guild,tab,str(exc),True)
        changed=await asyncio.to_thread(self.store.save,guild.id,session.user_id,updates,deletes)
        if changed:
            ai=self.bot.get_cog("AIAssistant")
            if ai and ("ai" in changed or "ai_enabled" in changed or "ai_memory" in changed):
                ai.clear_memory(guild.id)
            backup=self.bot.get_cog("DiscordMemoryBackup")
            if backup and hasattr(backup,"mark_dirty"):
                backup.mark_dirty(reason="Dashboard setting update")
            await private_security_log(self.bot,guild,"Dashboard settings updated",
                f"Administrator: {session.user_id}\nFields: {', '.join(changed)}")
        return self.redirect(f"/servers/{guild.id}?tab={tab}&saved=1")
