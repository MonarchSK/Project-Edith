"""Discord OAuth2 authorization-code flow and bounded server-side sessions."""
from collections import OrderedDict
from dataclasses import dataclass,field
import asyncio
import hmac
import os
import secrets
import time
from urllib.parse import urlencode,urlsplit
import aiohttp

API="https://discord.com/api/v10"
AUTHORIZE="https://discord.com/oauth2/authorize"
ADMIN_BIT=1<<3


class OAuthError(Exception):
    def __init__(self,expired=False):
        super().__init__("Discord authorization could not be verified.")
        self.expired=expired


@dataclass(frozen=True)
class DashboardConfig:
    enabled: bool=False
    client_id: str=""
    client_secret: str=field(default="",repr=False)
    public_url: str=""
    host: str="127.0.0.1"
    port: int=8080

    @property
    def secure(self):
        return self.public_url.startswith("https://")

    @property
    def redirect_uri(self):
        return self.public_url+"/auth/callback"

    @classmethod
    def from_env(cls):
        if os.getenv("DASHBOARD_ENABLED","0").strip().lower() not in ("1","true","yes","on"):
            return cls()
        client=os.getenv("DASHBOARD_CLIENT_ID","").strip()
        secret=os.getenv("DASHBOARD_CLIENT_SECRET","").strip()
        public=os.getenv("DASHBOARD_PUBLIC_URL","").strip().rstrip("/")
        host=os.getenv("DASHBOARD_HOST","127.0.0.1").strip()
        try:
            port=int(os.getenv("DASHBOARD_PORT") or os.getenv("PORT") or "8080")
            p=urlsplit(public)
            if (not client.isascii() or not client.isdecimal() or not 0<int(client)<2**63
                or not secret or not p.hostname or p.username or p.password or p.path or p.query or p.fragment
                or not 1<=port<=65535 or not host):
                raise ValueError
            if p.scheme!="https":
                if p.scheme!="http" or p.hostname not in ("localhost","127.0.0.1","::1") or host not in ("localhost","127.0.0.1","::1"):
                    raise ValueError
            # Accessing the parsed port validates malformed URL ports.
            _=p.port
            return cls(True,client,secret,public,host,port)
        except (ValueError,OverflowError):
            print("[DASHBOARD] Invalid configuration; dashboard disabled.")
            return cls()


@dataclass
class Session:
    user_id: int
    name: str
    access_token: str=field(repr=False)
    csrf: str=field(repr=False)
    expires: float


class Sessions:
    def __init__(self,limit=500,login_limit=1000):
        self.sessions=OrderedDict()
        self.states=OrderedDict()
        self.limit=limit
        self.login_limit=login_limit

    def prune(self):
        now=time.monotonic()
        for k,s in list(self.sessions.items()):
            if s.expires<=now:
                self.sessions.pop(k,None)
        for k,(_,expiry) in list(self.states.items()):
            if expiry<=now:
                self.states.pop(k,None)

    def begin(self):
        self.prune()
        key=secrets.token_urlsafe(32)
        state=secrets.token_urlsafe(32)
        self.states[key]=(state,time.monotonic()+300)
        while len(self.states)>self.login_limit:
            self.states.popitem(last=False)
        return key,state

    def consume(self,key,state):
        self.prune()
        record=self.states.pop(key,None)
        return bool(record and state and hmac.compare_digest(record[0],state))

    def create(self,user_id,name,token,expires_in,old=None):
        self.prune()
        if old:
            self.sessions.pop(old,None)
        key=secrets.token_urlsafe(32)
        self.sessions[key]=Session(user_id,name[:80],token,secrets.token_urlsafe(32),
            time.monotonic()+min(expires_in,3600))
        while len(self.sessions)>self.limit:
            self.sessions.popitem(last=False)
        return key

    def get(self,key):
        self.prune()
        return self.sessions.get(key)

    def logout(self,key):
        self.sessions.pop(key,None)


class DiscordOAuth:
    def __init__(self,config):
        self.config=config

    def authorize_url(self,state):
        return AUTHORIZE+"?"+urlencode({"client_id":self.config.client_id,"response_type":"code",
            "redirect_uri":self.config.redirect_uri,"scope":"identify guilds","state":state})

    async def request(self,method,path,token=None,data=None,auth=None,params=None):
        headers={"Authorization":"Bearer "+token} if token else {}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.request(method,API+path,headers=headers,data=data,auth=auth,
                                           params=params,allow_redirects=False) as response:
                    if response.status!=200:
                        raise OAuthError(expired=response.status==401)
                    return await response.json()
        except OAuthError:
            raise
        except (aiohttp.ClientError,asyncio.TimeoutError,ValueError,TypeError):
            raise OAuthError() from None

    async def exchange(self,code):
        data=await self.request("POST","/oauth2/token",
            auth=aiohttp.BasicAuth(self.config.client_id,self.config.client_secret),
            data={"grant_type":"authorization_code","code":code,"redirect_uri":self.config.redirect_uri})
        try:
            token=data["access_token"]
            expires=int(data["expires_in"])
            scopes=set(data["scope"].split())
            if not isinstance(token,str) or not token or expires<=0 or not {"identify","guilds"}<=scopes:
                raise ValueError
        except (KeyError,TypeError,ValueError,AttributeError):
            raise OAuthError() from None
        user=await self.request("GET","/users/@me",token=token)
        try:
            uid=int(user["id"])
            if not 0<uid<2**63 or user.get("bot"):
                raise ValueError
            name=user.get("global_name") or user["username"]
            if not isinstance(name,str):
                raise ValueError
        except (KeyError,TypeError,ValueError,AttributeError):
            raise OAuthError() from None
        return uid,name,token,expires

    async def admin_guilds(self,token):
        """Fresh Discord permission bits, not the login-time cache; paginate up to 20 pages."""
        admins=set()
        after=None
        for _ in range(20):
            params={"limit":"200"}
            if after is not None:
                params["after"]=str(after)
            items=await self.request("GET","/users/@me/guilds",token=token,params=params)
            if not isinstance(items,list) or len(items)>200:
                raise OAuthError()
            try:
                for item in items:
                    gid=int(item["id"])
                    perms=int(item.get("permissions","0"))
                    if not 0<gid<2**63 or perms<0:
                        raise ValueError
                    if item.get("owner") is True or perms&ADMIN_BIT:
                        admins.add(gid)
                if len(items)<200:
                    return admins
                next_after=max(int(item["id"]) for item in items)
                if after is not None and next_after<=after:
                    raise ValueError
                after=next_after
            except (KeyError,TypeError,ValueError,AttributeError):
                raise OAuthError() from None
        raise OAuthError()
