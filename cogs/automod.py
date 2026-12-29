"""Guild-local spam detection and anti-raid alerts; native AutoMod is never modified."""
import collections
import re
import time
import discord
from discord.ext import commands
from core.security import allowed,private_security_log
from cogs.moderation import find_repeated_emoji

INVITE=re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.gg/|discord(?:app)?\.com/invite/)[\w-]+",re.I)
LINK=re.compile(r"https?://\S+",re.I)


class BurstDetector:
    """Bound memory, use monotonic time, track each guild/member separately."""
    def __init__(self,limit=20000):
        self.events=collections.OrderedDict()
        self.limit=limit

    def check(self,key,text,now,window=12):
        queue=self.events.pop(key,collections.deque(maxlen=12))
        while queue and now-queue[0][0]>window:
            queue.popleft()
        queue.append((now,text))
        self.events[key]=queue
        while len(self.events)>self.limit:
            self.events.popitem(last=False)
        if len(queue)>=7 and now-queue[-7][0]<=8:
            return "Message burst"
        if text and sum(t==text for _,t in queue)>=4:
            return "Repeated messages"
        return None


class AutoMod(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.detector=BurstDetector()
        self.joins=collections.OrderedDict()
        self.alerts=collections.OrderedDict()

    async def setting(self,guild,key,default=None):
        return await self.bot.guild_settings.get(guild.id,key,default)

    def allow_alert(self,key,seconds=30):
        now=time.monotonic()
        last=self.alerts.pop(key,None)
        if last is not None and now-last<seconds:
            self.alerts[key]=last
            return False
        self.alerts[key]=now
        while len(self.alerts)>20000:
            self.alerts.popitem(last=False)
        return True

    async def inspect_message(self,message,edited=False):
        guild=message.guild
        if not guild or message.author.bot or not isinstance(message.author,discord.Member):
            return
        mode=await self.setting(guild,"automod_mode","off")
        if mode not in ("monitor","enforce") or await allowed(self.bot,message.author,"warn"):
            return
        role_exempt=await self.setting(guild,"automod_exempt_roles",[])
        channel_exempt=await self.setting(guild,"automod_exempt_channels",[])
        if message.channel.id in channel_exempt or any(r.id in role_exempt for r in message.author.roles):
            return
        normalized=" ".join(message.content.casefold().split())[:2000]
        violation=None
        if find_repeated_emoji(message.content):
            violation="Repeated emoji"
        elif await self.setting(guild,"automod_invites",False) and INVITE.search(message.content):
            violation="Discord invite"
        elif await self.setting(guild,"automod_links",False) and LINK.search(message.content):
            violation="External link"
        elif any(term and term in normalized for term in await self.setting(guild,"automod_terms",[])):
            violation="Configured blocked term"
        if not edited:
            burst=self.detector.check((guild.id,message.author.id),normalized,time.monotonic())
            violation=violation or burst
        if not violation:
            return
        outcome="Observed (monitor-only)"
        if mode=="enforce":
            try:
                await message.delete()
                outcome="Message removed"
            except discord.NotFound:
                # Native Discord AutoMod or another moderator may already have deleted it.
                return
            except discord.HTTPException:
                outcome="Could not remove message"
        if self.allow_alert((guild.id,message.author.id,violation),30):
            await private_security_log(self.bot,guild,"AutoMod event",
                f"Rule: {violation}\nResult: {outcome}\nMember ID: {message.author.id}\nChannel ID: {message.channel.id}")
        if outcome=="Message removed":
            # Preserve a record (one warning per alert window), not a duplicate for every spam message.
            if self.allow_alert((guild.id,message.author.id,"warning"),30):
                await self.bot.db.execute("INSERT INTO warnings(guild_id,user_id,moderator_id,reason) VALUES(?,?,?,?)",
                    (guild.id,message.author.id,self.bot.user.id,"AutoMod: "+violation))
                await self.bot.db.commit()

    @commands.Cog.listener()
    async def on_message(self,message):
        await self.inspect_message(message)

    @commands.Cog.listener()
    async def on_message_edit(self,before,after):
        if before.content!=after.content:
            await self.inspect_message(after,edited=True)

    @commands.Cog.listener()
    async def on_member_join(self,member):
        if member.bot or not await self.setting(member.guild,"anti_raid",False):
            return
        gid=member.guild.id
        now=time.monotonic()
        q=self.joins.pop(gid,collections.deque(maxlen=30))
        while q and now-q[0]>20:q.popleft()
        q.append(now);self.joins[gid]=q
        while len(self.joins)>10000:self.joins.popitem(last=False)
        if len(q)>=8 and self.allow_alert((gid,"raid"),120):
            await private_security_log(self.bot,member.guild,"Possible join raid",
                f"{len(q)} non-bot joins within 20 seconds. Review the join activity. No members were punished automatically.")

    @commands.hybrid_command(name="automod",description="Configure EDITH's additional AutoMod safeguards.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def automod(self,ctx,setting:str="",value:str=""):
        if not ctx.guild or not ctx.author.guild_permissions.administrator:
            return await ctx.send("Administrators only.",ephemeral=True)
        guild=ctx.guild;setting=setting.strip().lower();value=value.strip()
        if not setting:
            mode=await self.setting(guild,"automod_mode","off")
            raid=await self.setting(guild,"anti_raid",False)
            return await ctx.send(f"Mode: {mode}; raid alerts: {raid}. Options: mode off/monitor/enforce, raid on/off, invites on/off, links on/off, term_add/term_remove <term>, exempt_role/exempt_channel <ID>, unexempt_role/unexempt_channel <ID>.",ephemeral=True)
        if setting=="mode" and value.lower() in ("off","monitor","enforce"):
            await self.bot.guild_settings.set(guild.id,"automod_mode",value.lower())
        elif setting in ("raid","invites","links") and value.lower() in ("on","off"):
            key={"raid":"anti_raid","invites":"automod_invites","links":"automod_links"}[setting]
            await self.bot.guild_settings.set(guild.id,key,value.lower()=="on")
        elif setting in ("term_add","term_remove") and 1<=len(value)<=100:
            terms=await self.setting(guild,"automod_terms",[])
            word=" ".join(value.casefold().split())
            if setting=="term_add" and word not in terms and len(terms)<100:
                terms.append(word)
            elif setting=="term_remove" and word in terms:terms.remove(word)
            await self.bot.guild_settings.set(guild.id,"automod_terms",terms)
        elif setting in ("exempt_role","unexempt_role","exempt_channel","unexempt_channel") and value.isdigit():
            is_role=setting.endswith("role");oid=int(value)
            obj=guild.get_role(oid) if is_role else guild.get_channel(oid)
            if not obj or obj.guild.id!=guild.id:
                return await ctx.send("Select an ID from this server.",ephemeral=True)
            key="automod_exempt_roles" if is_role else "automod_exempt_channels"
            ids=await self.setting(guild,key,[])
            if setting.startswith("unexempt"):
                ids=[x for x in ids if x!=oid]
            elif oid not in ids and len(ids)<100:ids.append(oid)
            await self.bot.guild_settings.set(guild.id,key,ids)
        else:
            return await ctx.send("Invalid option. Run /automod without arguments.",ephemeral=True)
        await ctx.send("AutoMod setting saved for this server. Discord's native rules are unchanged.",ephemeral=True)


async def setup(bot):
    await bot.add_cog(AutoMod(bot))
