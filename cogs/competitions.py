"""Persistent competition hub: submission, community vote, staff judging, fixed XP prizes."""
import asyncio
import json
import re
import time
from weakref import WeakValueDictionary

import discord
from discord.ext import commands, tasks

from core.competition_store import CompetitionStore, CATEGORIES, MAX_REWARD, phase, publication_key
from core.giveaway_store import parse_duration
from core.presentation import make_embed
from core.routing import dedicated_backup_guild, is_backup_channel
from core.security import allowed, private_security_log
from cogs.panel_dispatch import find_channel, TARGETS

NO_MENTIONS = discord.AllowedMentions.none()
STAFF_ONLY = "Head Moderator or higher with staff permissions is required."
HUB_TITLE = "EDITH // Competition Hub"
RULE = "50% community (votes relative to most-voted entry) · 50% average staff score. Complete judge ballots only. Ties: staff score, then votes; exact ties share the win."
REPLIES = {"closed":"That phase is closed.", "host":"Hosts cannot enter.", "full":"The limit has been reached.",
           "duplicate":"That message is already registered.", "self":"You cannot vote for yourself.",
           "missing":"Entry unavailable.", "conflict":"Entrants cannot judge this competition.",
           "invalid":"Score must be 0–100.", "submitted":"Entry saved. You can replace it until entries close.",
           "voted":"Vote saved privately. You may change it until voting closes.",
           "scored":"Score saved. Score every eligible entry to complete your ballot."}


def panel_embed():
    return make_embed(HUB_TITLE, "**Competitions**\nGaming · Art · Photography · Poetry · Music\n"
        "Enter, vote and earn rewards. Staff can create events below.", section="Competitions")


def entry_message_id(text,guild,channel):
    text=text.strip()
    if re.fullmatch(r"[0-9]{1,19}",text):
        value=int(text)
    else:
        match=re.fullmatch(r"https://(?:www\.)?(?:discord\.com|discordapp\.com)/channels/(\d{1,19})/(\d{1,19})/(\d{1,19})",text)
        if not match or (int(match[1]),int(match[2]))!=(guild,channel):
            raise ValueError("Use a message ID or Discord message link from this competition channel.")
        value=int(match[3])
    if not 0<value<2**63: raise ValueError("Invalid message ID.")
    return value


def valid_entry_message(message, entrant_id, g):
    """A live original entry may be amended only before the submission deadline."""
    return bool(message.author.id==entrant_id and not message.author.bot and not message.webhook_id
                and message.id>g["message_id"] and (message.content or message.attachments)
                and (not message.edited_at or message.edited_at.timestamp()<g["entry_end"]))


def event_embed(g, count, now=None):
    now=int(time.time()) if now is None else now
    stage=phase(g,now)
    names={"entries":"Entries open","voting":"Voting & judging","judging":"Awaiting complete staff ballot",
           "ended":"Results","cancelled":"Cancelled"}
    text=f"**{discord.utils.escape_markdown(g['title'])}** · {g['category']}\n{names[stage]} · {count}/25 entries"
    if stage=="entries":
        text+=f"\nEnter by <t:{g['entry_end']}:R>. Post your entry here, then register its message link. Do not edit after the deadline."
    elif stage=="voting":
        text+=f"\nVote by <t:{g['vote_end']}:R>. Staff may score each entry."
    elif stage=="judging":
        text+="\nVoting is closed. A complete eligible staff ballot is required."
    if stage in ("entries","voting"):
        deadline=g["entry_end"] if stage=="entries" else g["vote_end"]
        if 0<deadline-now<=3600: text+="\n**Final hour reminder**"
    if stage in ("entries","voting","judging"):
        text+=f"\n**Winner reward:** {g['reward']} fixed XP\n{RULE}"
    if stage=="ended":
        results=json.loads(g["results"])
        winners=[f"<@{r['user_id']}> · {r['score']}/100 · +{r['xp']} XP" for r in results if r["winner"]]
        text+="\n**Winner(s)**\n"+("\n".join(winners) or "No eligible entries.")
        if results:
            text+="\n\n**Top results**\n"+"\n".join(f"{i+1}. <@{r['user_id']}> — {r['score']}/100 ({r['votes']} votes)" for i,r in enumerate(results[:5]))
    embed=make_embed(f"EDITH // {names[stage]}", text, tone="success" if stage=="ended" else "neutral",section="Competitions")
    embed.set_footer(text=f"EDITH • Competition ID: {g['message_id']}")
    return embed


class CreateModal(discord.ui.Modal,title="Create competition"):
    name=discord.ui.TextInput(label="Competition name",max_length=100)
    category=discord.ui.TextInput(label="Category (Gaming, Art, Poetry, etc.)",default="Gaming",max_length=20)
    entry_time=discord.ui.TextInput(label="Entry period (e.g. 2d)",default="2d",max_length=30)
    vote_time=discord.ui.TextInput(label="Voting period (e.g. 1d)",default="1d",max_length=30)
    reward=discord.ui.TextInput(label="Winner XP (0–1000)",default="200",max_length=4)

    def __init__(self,cog,guild_id,actor_id,channel_id):
        super().__init__(timeout=300)
        self.cog,self.guild_id,self.actor_id,self.channel_id=cog,guild_id,actor_id,channel_id

    async def on_submit(self,i):
        if not i.guild or i.guild.id!=self.guild_id or i.user.id!=self.actor_id or is_backup_channel(i.channel):
            return await i.response.send_message(STAFF_ONLY,ephemeral=True)
        channel=await self.cog.destination(i.guild)
        if not channel or channel.id!=self.channel_id or not await self.cog.staff(i.user,channel):
            return await i.response.send_message(STAFF_ONLY,ephemeral=True)
        try: reward=int(self.reward.value)
        except ValueError: return await i.response.send_message("XP must be a whole number.",ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        result=await self.cog.create(i.guild,i.user,channel,self.name.value,self.category.value,self.entry_time.value,self.vote_time.value,reward)
        await i.followup.send(result,ephemeral=True,allowed_mentions=NO_MENTIONS)


class HubView(discord.ui.View):
    def __init__(self,cog):
        super().__init__(timeout=None)
        self.cog=cog

    @discord.ui.button(label="Create competition",emoji="🏆",style=discord.ButtonStyle.primary,custom_id="edith:competition:create:v1")
    async def create(self,i,button):
        channel=await self.cog.destination(i.guild) if i.guild and not is_backup_channel(i.channel) else None
        if not await self.cog.staff(i.user,channel):
            return await i.response.send_message(STAFF_ONLY,ephemeral=True)
        await i.response.send_modal(CreateModal(self.cog,i.guild.id,i.user.id,channel.id))


class EntryModal(discord.ui.Modal,title="Register your entry"):
    source=discord.ui.TextInput(label="Your message link or ID",max_length=150)
    def __init__(self,cog,guild,mid,user):
        super().__init__(timeout=300)
        self.cog,self.guild,self.mid,self.user=cog,guild,mid,user

    async def on_submit(self,i):
        if not i.guild or i.guild.id!=self.guild or i.user.id!=self.user:
            return await i.response.send_message("Unavailable.",ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        g,channel=await self.cog.visible(i.guild,i.user,self.mid)
        if not g or phase(g)!="entries" or is_backup_channel(i.channel):
            return await i.followup.send("Entries are closed or inaccessible.",ephemeral=True)
        try:
            source=entry_message_id(self.source.value,i.guild.id,channel.id)
            message=await channel.fetch_message(source)
        except (ValueError,discord.HTTPException):
            return await i.followup.send("Provide an accessible message from this competition channel.",ephemeral=True)
        # Only the entrant's own ordinary message, posted after the competition started.
        if not valid_entry_message(message,i.user.id,g):
            return await i.followup.send("Post your own text or attachment here after the competition starts.",ephemeral=True)
        result=await self.cog.db("submit",i.guild.id,self.mid,i.user.id,source)
        self.cog.dirty()
        await i.followup.send(REPLIES[result],ephemeral=True)


class ScoreModal(discord.ui.Modal,title="Staff judging"):
    points=discord.ui.TextInput(label="Score 0–100",max_length=3)
    def __init__(self,cog,guild,mid,user,entrant):
        super().__init__(timeout=300)
        self.cog,self.guild,self.mid,self.user,self.entrant=cog,guild,mid,user,entrant

    async def on_submit(self,i):
        if not i.guild or i.guild.id!=self.guild or i.user.id!=self.user or is_backup_channel(i.channel):
            return await i.response.send_message(STAFF_ONLY,ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        g,channel=await self.cog.visible(i.guild,i.user,self.mid)
        if not g or not await self.cog.staff(i.user,channel):
            return await i.followup.send(STAFF_ONLY,ephemeral=True)
        try: points=int(self.points.value)
        except ValueError: points=-1
        result=await self.cog.db("score",self.guild,self.mid,self.user,self.entrant,points)
        self.cog.dirty()
        await i.followup.send(REPLIES[result],ephemeral=True)


class ChooseEntry(discord.ui.Select):
    def __init__(self,cog,guild,mid,user,entries,judging):
        self.cog,self.guild,self.mid,self.user,self.judging=cog,guild.id,mid,user,judging
        options=[]
        for n,e in enumerate(entries,1):
            member=guild.get_member(e["user_id"])
            name=member.display_name if member else str(e["user_id"])
            options.append(discord.SelectOption(label=f"{n}. {name}"[:100],value=str(e["user_id"])))
        super().__init__(placeholder="Choose an entry to score" if judging else "Choose your vote",options=options)

    async def callback(self,i):
        if not i.guild or i.guild.id!=self.guild or i.user.id!=self.user or is_backup_channel(i.channel):
            return await i.response.send_message("Unavailable.",ephemeral=True)
        g,channel=await self.cog.visible(i.guild,i.user,self.mid)
        if not g: return await i.response.send_message("Unavailable.",ephemeral=True)
        entrant=int(self.values[0])
        if self.judging:
            if not await self.cog.staff(i.user,channel) or phase(g) not in ("voting","judging"):
                return await i.response.send_message(STAFF_ONLY,ephemeral=True)
            return await i.response.send_modal(ScoreModal(self.cog,self.guild,self.mid,self.user,entrant))
        await i.response.defer(ephemeral=True,thinking=True)
        result=await self.cog.db("vote",self.guild,self.mid,self.user,entrant)
        self.cog.dirty()
        await i.followup.send(REPLIES[result],ephemeral=True)


class EventView(discord.ui.View):
    def __init__(self,cog,stage=None):
        super().__init__(timeout=None)
        self.cog=cog
        if stage is not None:
            self.submit.disabled=stage!="entries"
            self.judge.disabled=stage not in ("voting","judging")
            self.entries.disabled=stage=="cancelled"
            if stage=="ended": self.entries.label="Full results"

    async def record(self,i):
        if not i.guild or not i.message or is_backup_channel(i.channel):
            return None,None
        g,channel=await self.cog.visible(i.guild,i.user,i.message.id)
        if not channel or i.channel_id!=channel.id: return None,None
        return g,channel

    @discord.ui.button(label="Submit entry",style=discord.ButtonStyle.primary,custom_id="edith:competition:submit:v1")
    async def submit(self,i,button):
        g,channel=await self.record(i)
        if not g or phase(g)!="entries" or g["host_id"]==i.user.id:
            return await i.response.send_message("Entry registration unavailable.",ephemeral=True)
        await i.response.send_modal(EntryModal(self.cog,i.guild.id,g["message_id"],i.user.id))

    async def show_entries(self,i,judging):
        await i.response.defer(ephemeral=True,thinking=True)
        g,channel=await self.record(i)
        if not g or (judging and (not await self.cog.staff(i.user,channel) or phase(g) not in ("voting","judging"))):
            return await i.followup.send("Unavailable or staff access required.",ephemeral=True)
        if not judging and phase(g)=="ended":
            results=json.loads(g["results"])
            lines=[f"{n}. <@{r['user_id']}> · **{r['score']}/100** · {r['votes']} votes · Staff {r['staff']}/100"
                   for n,r in enumerate(results,1)]
            return await i.followup.send(embed=make_embed("Full results","\n".join(lines) or "No eligible entries.",section="Competitions"),
                                         ephemeral=True,allowed_mentions=NO_MENTIONS)
        entries=await self.cog.db("entries",i.guild.id,g["message_id"])
        if not entries: return await i.followup.send("No entries yet.",ephemeral=True)
        # Links point only to submitted messages in this same visible channel. Never republish user content.
        links=[f"{n}. <@{e['user_id']}> · [View entry](https://discord.com/channels/{i.guild.id}/{channel.id}/{e['source_id']})" for n,e in enumerate(entries,1)]
        if judging and any(e["user_id"]==i.user.id for e in entries):
            return await i.followup.send("Entrants cannot judge this competition.",ephemeral=True)
        if judging:
            scores=await self.cog.db("judge_progress",i.guild.id,g["message_id"],i.user.id)
            links=[line+f" · {scores[e['user_id']]}/100" if e["user_id"] in scores else line+" · Unscored"
                   for line,e in zip(links,entries)]
        embed=make_embed("Competition entries","\n".join(links),section="Competitions")
        if judging or phase(g)=="voting":
            view=discord.ui.View(timeout=180)
            view.add_item(ChooseEntry(self.cog,i.guild,g["message_id"],i.user.id,entries,judging))
            return await i.followup.send(embed=embed,view=view,ephemeral=True,allowed_mentions=NO_MENTIONS)
        await i.followup.send(embed=embed,ephemeral=True,allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Entries / Vote",style=discord.ButtonStyle.success,custom_id="edith:competition:entries:v1")
    async def entries(self,i,button):
        await self.show_entries(i,False)

    @discord.ui.button(label="Judge",style=discord.ButtonStyle.secondary,custom_id="edith:competition:judge:v1")
    async def judge(self,i,button):
        await self.show_entries(i,True)


class Competitions(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.store=CompetitionStore(bot.db_path)
        self.locks=WeakValueDictionary()

    async def cog_load(self):
        self.hub_view=HubView(self)
        self.bot.add_view(self.hub_view)
        self.bot.add_view(EventView(self))
        self.lifecycle.start()

    def cog_unload(self):
        self.lifecycle.cancel()

    async def db(self,method,*args):
        return await asyncio.to_thread(getattr(self.store,method),*args)

    def lock(self,guild,mid):
        key=(guild,mid)
        lock=self.locks.get(key)
        if lock is None:
            lock=asyncio.Lock()
            self.locks[key]=lock
        return lock

    def dirty(self):
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup: backup.mark_dirty(reason="Competition update")

    async def destination(self,guild):
        if not guild or dedicated_backup_guild(guild.id): return None
        selected=await self.bot.guild_settings.get(guild.id,"panel_target_competitions")
        return guild.get_channel(selected) if selected else (None if selected is not None else find_channel(guild,TARGETS["competitions"]))

    @staticmethod
    def readable(member,channel):
        return bool(isinstance(member,discord.Member) and not member.bot and isinstance(channel,discord.TextChannel)
                    and member.guild.id==channel.guild.id and not dedicated_backup_guild(channel.guild.id)
                    and not is_backup_channel(channel) and channel.permissions_for(member).view_channel
                    and channel.permissions_for(member).read_message_history)

    async def staff(self,member,channel):
        return bool(self.readable(member,channel) and await allowed(self.bot,member,"competition_manage",channel))

    async def visible(self,guild,member,mid):
        g=await self.db("get",guild.id,mid)
        channel=guild.get_channel(g["channel_id"]) if g else None
        return (g,channel) if self.readable(member,channel) else (None,None)

    async def create(self,guild,member,channel,title,category,entry_time,vote_time,reward):
        if (not channel or channel.guild.id!=guild.id or not await self.staff(member,channel)):
            return STAFF_ONLY
        category=next((c for c in CATEGORIES if c.casefold()==category.strip().casefold()),None)
        try:
            entry_seconds=parse_duration(entry_time)
            vote_seconds=parse_duration(vote_time)
            if not category or not title.strip() or len(title)>100 or not 0<=reward<=MAX_REWARD:
                raise ValueError("Use a name up to 100 characters, one of "+", ".join(CATEGORIES)+", and 0–1000 XP.")
        except ValueError as e: return str(e)
        perms=channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history):
            return "EDITH needs View Channel, Send Messages, Embed Links and Read Message History."
        try:
            msg=await channel.send("Preparing competition…",allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            return "EDITH could not post there."
        now=int(time.time())
        try:
            await self.db("create",guild.id,msg.id,channel.id,member.id,title,category,now+entry_seconds,now+entry_seconds+vote_seconds,reward,now)
        except Exception as exc:
            try: await msg.delete()
            except discord.HTTPException: pass
            return str(exc) if isinstance(exc,ValueError) else "Competition registration failed."
        self.dirty()
        try:
            async with self.lock(guild.id,msg.id):
                await self.refresh(guild,await self.db("get",guild.id,msg.id))
        except discord.HTTPException: pass
        await private_security_log(self.bot,guild,"Competition created",f"Host: {member.id}\nCompetition: {msg.id}")
        return f"Competition created in {channel.mention}. ID: {msg.id}"

    async def private(self,ctx,text):
        if ctx.interaction: await ctx.send(text,ephemeral=True,allowed_mentions=NO_MENTIONS)
        else:
            try: await ctx.author.send(text,allowed_mentions=NO_MENTIONS)
            except discord.HTTPException: await ctx.send("Use the slash command or enable DMs.",allowed_mentions=NO_MENTIONS)

    @commands.hybrid_command(name="competitionstart",description="Staff: create a community competition.")
    @commands.guild_only()
    async def competitionstart(self,ctx,title:str,category:str="Gaming",entry_time:str="2d",vote_time:str="1d",reward:int=200,channel:discord.TextChannel=None):
        if is_backup_channel(ctx.channel): return await self.private(ctx,STAFF_ONLY)
        destination=channel or await self.destination(ctx.guild)
        if not await self.staff(ctx.author,destination): return await self.private(ctx,STAFF_ONLY)
        await ctx.defer(ephemeral=True)
        result=await self.create(ctx.guild,ctx.author,destination,title,category,entry_time,vote_time,reward)
        await self.private(ctx,result)

    @commands.hybrid_command(name="competitioncancel",description="Staff: cancel an open competition.")
    @commands.guild_only()
    async def competitioncancel(self,ctx,message_id:str):
        if is_backup_channel(ctx.channel): return await self.private(ctx,STAFF_ONLY)
        if not message_id.isdecimal() or len(message_id)>19 or not 0<int(message_id)<2**63:
            return await self.private(ctx,"Provide a competition message ID.")
        mid=int(message_id)
        g,channel=await self.visible(ctx.guild,ctx.author,mid)
        if not g or not await self.staff(ctx.author,channel): return await self.private(ctx,STAFF_ONLY)
        await ctx.defer(ephemeral=True)
        async with self.lock(ctx.guild.id,mid):
            if not await self.db("cancel",ctx.guild.id,mid): return await self.private(ctx,"Competition is already closed.")
            self.dirty()
            try: await self.refresh(ctx.guild,await self.db("get",ctx.guild.id,mid))
            except discord.HTTPException: pass
        await private_security_log(self.bot,ctx.guild,"Competition cancelled",f"Staff: {ctx.author.id}\nCompetition: {mid}")
        await self.private(ctx,"Competition cancelled.")

    @commands.hybrid_command(name="competitionlist",description="View recent accessible competitions and results.")
    @commands.guild_only()
    async def competitionlist(self,ctx):
        if is_backup_channel(ctx.channel): return await self.private(ctx,"Unavailable.")
        await ctx.defer(ephemeral=True)
        lines=[]
        for g in await self.db("history",ctx.guild.id):
            channel=ctx.guild.get_channel(g["channel_id"])
            if self.readable(ctx.author,channel):
                lines.append(f"[{discord.utils.escape_markdown(g['title'])[:80]}](https://discord.com/channels/{ctx.guild.id}/{channel.id}/{g['message_id']}) · {phase(g)}")
        # Keep prefix private and Discord message length bounded.
        text="\n".join(lines) or "No accessible competitions."
        if len(text)>1900: text="\n".join(lines[:10])+"\nMore results remain in the competition channels."
        await self.private(ctx,text)

    async def refresh(self,guild,g):
        channel=guild.get_channel(g["channel_id"])
        if not isinstance(channel,discord.TextChannel) or is_backup_channel(channel) or dedicated_backup_guild(guild.id): return
        key=publication_key(g)
        if key==g["published_key"]: return
        entries=await self.db("entries",guild.id,g["message_id"])
        try:
            await channel.get_partial_message(g["message_id"]).edit(content=None,embed=event_embed(g,len(entries)),view=EventView(self,phase(g)),allowed_mentions=NO_MENTIONS)
        except discord.NotFound:
            # Do not award prizes or recreate a deliberately deleted active event.
            if g["state"]=="open": await self.db("cancel",guild.id,g["message_id"])
            else: await self.db("published",guild.id,g["message_id"],key)
            self.dirty()
            return
        await self.db("published",guild.id,g["message_id"],key)
        self.dirty()

    async def notices(self,guild,channel,g):
        stage=phase(g)
        now=int(time.time())
        if stage=="entries" and 0<g["entry_end"]-now<=3600:
            kind="entry_reminder"
            description=f"Entries close <t:{g['entry_end']}:R>."
        elif stage=="voting" and 0<g["vote_end"]-now<=3600:
            kind="vote_reminder"
            description=f"Voting closes <t:{g['vote_end']}:R>."
        elif stage=="ended":
            kind="results"
            winners=[f"<@{r['user_id']}> · +{r['xp']} XP" for r in json.loads(g["results"]) if r["winner"]]
            description="**Winner(s):** "+(", ".join(winners) if winners else "No eligible entries.")
        else:
            return
        if await self.db("notified",guild.id,g["message_id"],kind): return
        try:
            await channel.fetch_message(g["message_id"])
        except discord.NotFound:
            # Do not send a reminder/results notice for a deliberately deleted event.
            await self.db("mark_notified",guild.id,g["message_id"],kind)
            self.dirty()
            return
        link=f"https://discord.com/channels/{guild.id}/{channel.id}/{g['message_id']}"
        title="Competition results" if kind=="results" else "Competition reminder"
        embed=make_embed(title,f"**{discord.utils.escape_markdown(g['title'])}**\n{description}\n[Open competition]({link})",
                         tone="success" if kind=="results" else "warning",section="Competitions")
        await channel.send(embed=embed,allowed_mentions=NO_MENTIONS)
        await self.db("mark_notified",guild.id,g["message_id"],kind)
        self.dirty()

    async def finish(self,guild,channel,g):
        # Require the public event still exists before awarding XP.
        try: await channel.fetch_message(g["message_id"])
        except discord.NotFound:
            await self.db("cancel",guild.id,g["message_id"])
            self.dirty()
            return
        eligible={}
        members={}
        for e in await self.db("entries",guild.id,g["message_id"]):
            try:
                member=await guild.fetch_member(e["user_id"])
                source=await channel.fetch_message(e["source_id"])
            except discord.NotFound: continue
            if self.readable(member,channel) and valid_entry_message(source,member.id,g):
                eligible[member.id]=member.display_name
                members[member.id]=member
        judges=set()
        for uid in await self.db("judge_ids",guild.id,g["message_id"]):
            try: member=await guild.fetch_member(uid)
            except discord.NotFound: continue
            if await self.staff(member,channel): judges.add(uid)
        leveling=self.bot.get_cog("Leveling")
        if g["reward"] and not leveling: return
        if leveling:
            async with leveling.xp_lock:
                results=await self.db("finalize",guild.id,g["message_id"],eligible,judges)
        else:
            results=await self.db("finalize",guild.id,g["message_id"],eligible,judges)
        if results is None: return
        self.dirty()
        if leveling:
            for r in results:
                if r["level"]>r["old_level"]:
                    try: await leveling._assign_milestone_roles(members[r["user_id"]],r["level"])
                    except discord.HTTPException: pass
        await private_security_log(self.bot,guild,"Competition finalized",f"Competition: {g['message_id']}")

    @tasks.loop(seconds=45)
    async def lifecycle(self):
        for record in await self.db("pending"):
            guild=self.bot.get_guild(record["guild_id"])
            if not guild or dedicated_backup_guild(guild.id): continue
            channel=guild.get_channel(record["channel_id"])
            if not isinstance(channel,discord.TextChannel) or is_backup_channel(channel): continue
            try:
                async with self.lock(guild.id,record["message_id"]):
                    g=await self.db("get",guild.id,record["message_id"])
                    if phase(g)=="judging":
                        await self.finish(guild,channel,g)
                        g=await self.db("get",guild.id,record["message_id"])
                    await self.refresh(guild,g)
                    await self.notices(guild,channel,await self.db("get",guild.id,g["message_id"]))
            except Exception as exc:
                print(f"[COMPETITION] {guild.id}/{record['message_id']}: {type(exc).__name__}")

    @lifecycle.before_loop
    async def before_lifecycle(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Competitions(bot))
