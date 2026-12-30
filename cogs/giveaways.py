"""Free-entry giveaways with persistent controls, eligibility and audited random draws."""
import asyncio
import time
from weakref import WeakValueDictionary
import discord
from core.presentation import make_embed
from core.progression import MAX_LEVEL
import config
from discord.ext import commands, tasks
from core.giveaway_store import GiveawayStore, parse_duration, MAX_WINNERS
from core.routing import configured_channel, dedicated_backup_guild, is_backup_channel
from core.security import allowed, private_security_log
from cogs.security_setup import channel_match

NO_MENTIONS=discord.AllowedMentions.none()


def eligible_member(member,g,level,now=None):
    if not isinstance(member,discord.Member) or member.bot or member.guild.id!=g["guild_id"]:
        return "Only current server members may enter."
    if member.id==g["host_id"]:
        return "The giveaway host cannot enter."
    if g["role_id"] and not any(r.id==g["role_id"] for r in member.roles):
        return "You don't have the required role."
    if level<g["min_level"]:
        return f"You must reach level {g['min_level']}."
    now=time.time() if now is None else now
    if g["min_days"] and (not member.joined_at or now-member.joined_at.timestamp()<g["min_days"]*86400):
        return f"You must have been in the server for at least {g['min_days']} days."
    return None


class GiveawayView(discord.ui.View):
    def __init__(self,cog,disabled=False):
        super().__init__(timeout=None)
        self.cog=cog
        for item in self.children:
            item.disabled=disabled

    @discord.ui.button(label="Join giveaway",style=discord.ButtonStyle.success,custom_id="edith:giveaway:join:v1")
    async def join(self,interaction,button):
        await self.cog.handle_entry(interaction,True)

    @discord.ui.button(label="Leave",style=discord.ButtonStyle.secondary,custom_id="edith:giveaway:leave:v1")
    async def leave(self,interaction,button):
        await self.cog.handle_entry(interaction,False)



GIVEAWAY_PANEL_TITLE = "EDITH // Giveaway Control"
STAFF_ONLY = "Giveaway creation requires Head Moderator or higher, with permission to post in the giveaway channel."


def giveaway_panel_embed():
    return make_embed(GIVEAWAY_PANEL_TITLE,
        "**Create a giveaway**\nSet the prize, duration and winner count. EDITH handles entries and draws.\n"
        "Access: Head Moderator and above.", section="Giveaways")


class GiveawayCreateModal(discord.ui.Modal, title="Create giveaway"):
    prize = discord.ui.TextInput(label="Prize", max_length=150)
    duration = discord.ui.TextInput(label="Duration (e.g. 2h, 1d)", default="2h", max_length=30)
    winners = discord.ui.TextInput(label="Number of winners", default="1", max_length=2)
    min_level = discord.ui.TextInput(label="Minimum level (0 = none)", default="0", max_length=3, required=False)
    min_days = discord.ui.TextInput(label="Minimum membership days", default="0", max_length=4, required=False)

    def __init__(self, cog, guild_id, user_id, destination_id):
        super().__init__(timeout=300)
        self.cog, self.guild_id, self.user_id = cog, guild_id, user_id
        self.destination_id = destination_id

    async def on_submit(self, interaction):
        if (not interaction.guild or interaction.guild.id != self.guild_id
                or interaction.user.id != self.user_id or is_backup_channel(interaction.channel)):
            return await interaction.response.send_message(STAFF_ONLY, ephemeral=True)
        destination = await self.cog.resolve_panel_destination(interaction)
        if (not destination or destination.id != self.destination_id
                or not await self.cog.can_manage(interaction.user, destination)):
            return await interaction.response.send_message(STAFF_ONLY, ephemeral=True)
        try:
            winners = int(self.winners.value)
            level = int(self.min_level.value or "0")
            days = int(self.min_days.value or "0")
        except ValueError:
            return await interaction.response.send_message("Enter whole numbers for eligibility and winners.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.cog.create_giveaway(interaction.guild, interaction.user, destination,
            self.duration.value, winners, self.prize.value, min_level=level, min_days=days)
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=NO_MENTIONS)


class GiveawayCreateView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Create giveaway", emoji="🎁", style=discord.ButtonStyle.primary,
                       custom_id="edith:giveaway:create:v1")
    async def create(self, interaction, button):
        if not interaction.guild or is_backup_channel(interaction.channel):
            return await interaction.response.send_message(STAFF_ONLY, ephemeral=True)
        destination = await self.cog.resolve_panel_destination(interaction)
        if not await self.cog.can_manage(interaction.user, destination):
            return await interaction.response.send_message(STAFF_ONLY, ephemeral=True)
        await interaction.response.send_modal(GiveawayCreateModal(
            self.cog, interaction.guild.id, interaction.user.id, destination.id))


def giveaway_embed(g):
    state=g["state"]
    caption={"active":"Giveaway","closing":"Giveaway • drawing","ended":"Giveaway • ended","cancelled":"Giveaway • cancelled"}[state]
    embed=make_embed(caption,description=f"**{discord.utils.escape_markdown(g['prize'])}**",
        tone="neutral" if state=="active" else "success" if state=="ended" else "muted", section="Giveaways")
    embed.add_field(name="Host",value=f"<@{g['host_id']}>")
    embed.add_field(name="Winner slots",value=str(g["winner_count"]))
    embed.add_field(name="Entries",value=str(g.get("entries",0)))
    if state=="active":
        embed.add_field(name="Ends",value=f"<t:{g['ends_at']}:R> • <t:{g['ends_at']}:f>",inline=False)
    elif g.get("closed_at"):
        embed.add_field(name="Closed",value=f"<t:{g['closed_at']}:f>",inline=False)
    requirements=[]
    if g["role_id"]:
        requirements.append(f"Role: <@&{g['role_id']}>")
    if g["min_level"]:
        requirements.append(f"Level {g['min_level']}+")
    if g["min_days"]:
        requirements.append(f"{g['min_days']}+ days in this server")
    embed.add_field(name="Eligibility",value=" • ".join(requirements) if requirements else "Open to current members",inline=False)
    if state=="active":
        embed.add_field(name="How to enter",value="Select Join giveaway. One free entry per member. Host and bots cannot enter.",inline=False)
    rounds=g.get("rounds",[])
    if rounds:
        for number,_,ids in rounds[-3:]:
            label="Winners" if number==1 else f"Reroll {number-1}"
            embed.add_field(name=label,value=" ".join(f"<@{i}>" for i in ids) or "No eligible entries.",inline=False)
        if len(rounds)>3:
            embed.add_field(name="Earlier draws",value="See the earlier winner announcements in this channel.",inline=False)
    embed.set_footer(text=f"EDITH • Giveaway ID: {g['message_id']}")
    return embed


class Giveaways(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.store=GiveawayStore(bot.db_path)
        self.locks=WeakValueDictionary()
        self.draw_loop.start()

    async def cog_load(self):
        self.bot.add_view(GiveawayView(self))
        self.create_view = GiveawayCreateView(self)
        self.bot.add_view(self.create_view)

    def cog_unload(self):
        self.draw_loop.cancel()

    async def db(self,method,*args,**kwargs):
        return await asyncio.to_thread(getattr(self.store,method),*args,**kwargs)

    def lock_for(self,guild_id,message_id):
        key=(guild_id,message_id)
        lock=self.locks.get(key)
        if lock is None:
            lock=asyncio.Lock()
            self.locks[key]=lock
        return lock

    def mark_dirty(self):
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup and hasattr(backup,"mark_dirty"):
            backup.mark_dirty(reason="Giveaway update")

    async def can_manage(self,member,channel,action="giveaway_manage"):
        if (not channel or is_backup_channel(channel) or dedicated_backup_guild(channel.guild.id)
                or not isinstance(member, discord.Member) or member.bot or member.guild.id != channel.guild.id):
            return False
        if not await allowed(self.bot,member,action,channel):
            return False
        perms=channel.permissions_for(member)
        return perms.view_channel and perms.send_messages

    async def resolve_destination(self,ctx,channel):
        if channel:
            return channel if channel.guild.id==ctx.guild.id else None
        stored=await self.bot.guild_settings.get(ctx.guild.id,"giveaways")
        if stored is not None:
            return await configured_channel(self.bot,ctx.guild,"giveaways")
        return channel_match(ctx.guild,"giveaways","giveaways") or (ctx.channel if isinstance(ctx.channel,discord.TextChannel) else None)

    async def resolve_panel_destination(self, interaction):
        """The persistent control must create in the channel where it is dispatched."""
        dispatcher=self.bot.get_cog("PanelDispatch")
        if not dispatcher or not interaction.guild or is_backup_channel(interaction.channel):
            return None
        channel=await dispatcher.target(interaction.guild,"giveaways")
        return channel if channel and interaction.channel and channel.id==interaction.channel.id else None

    async def handle_entry(self,interaction,join):
        await interaction.response.defer(ephemeral=True)
        if not interaction.guild or not interaction.message or not isinstance(interaction.user,discord.Member) or interaction.user.bot:
            return await interaction.followup.send("This is a server-only giveaway.",ephemeral=True)
        guild_id=interaction.guild_id; message_id=interaction.message.id
        g=await self.db("get",guild_id,message_id)
        if not g or g["channel_id"]!=interaction.channel_id:
            return await interaction.followup.send("Giveaway unavailable.",ephemeral=True)
        if g["state"]!="active" or int(time.time())>=g["ends_at"]:
            return await interaction.followup.send("This giveaway is closed.",ephemeral=True)
        if join:
            level=await self.db("level",guild_id,interaction.user.id)
            reason=eligible_member(interaction.user,g,level)
            if reason:
                return await interaction.followup.send(reason,ephemeral=True)
        result=await self.db("enter" if join else "leave",guild_id,message_id,interaction.user.id)
        replies={"joined":"You're entered! Good luck.","left":"You left the giveaway.",
            "duplicate":"You're already entered.","missing":"You haven't entered this giveaway.",
            "closed":"This giveaway is closed.","host":"The host cannot enter.",
            "level":"You don't meet the level requirement.","full":"This giveaway has reached its entry limit."}
        if result in ("joined","left"):
            self.mark_dirty()
        await interaction.followup.send(replies[result],ephemeral=True)

    async def eligible_entrants(self,guild,g):
        eligible=[]
        for uid,level in await self.db("entrants",guild.id,g["message_id"]):
            member=guild.get_member(uid)
            if member is None:
                try:
                    member=await guild.fetch_member(uid)
                except discord.NotFound:
                    continue
                # Any other Discord API failure aborts this draw rather than biasing a winner pool.
            if not eligible_member(member,g,level):
                eligible.append(uid)
        return eligible

    async def finish(self,guild,message_id,force=False,actor=0):
        g=await self.db("claim_close",guild.id,message_id,force=force,actor=actor)
        if not g:
            return None
        eligible=await self.eligible_entrants(guild,g)
        winners=await self.db("draw",guild.id,message_id,eligible,actor=g["closed_by"])
        if winners is not None:
            self.mark_dirty()
        return winners

    async def sync_message(self,guild,message_id):
        g=await self.db("summary",guild.id,message_id)
        if not g:
            return
        channel=guild.get_channel(g["channel_id"])
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or channel.id==config.BACKUP_CHANNEL_ID:
            await self.db("retry",guild.id,message_id,300)
            return
        if g["revision"]>g["published_revision"]:
            try:
                await channel.get_partial_message(message_id).edit(content=None,embed=giveaway_embed(g),
                    view=GiveawayView(self,disabled=g["state"]!="active"),allowed_mentions=NO_MENTIONS)
            except discord.NotFound:
                # If the original message was deleted, keep the records and still announce a completed draw.
                pass
            await self.db("publish",guild.id,message_id,g["revision"])
        for number,announced,ids in g["rounds"]:
            if announced:
                continue
            label="Giveaway winners" if number==1 else f"Giveaway reroll {number-1}"
            names=" ".join(f"<@{uid}>" for uid in ids)
            await channel.send(f"**{label} — {discord.utils.escape_markdown(g['prize'])}**\n"
                +(f"Congratulations {names}!" if names else "No eligible entries."),
                allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,
                    users=[discord.Object(id=uid) for uid in ids],replied_user=False))
            await self.db("announce",guild.id,message_id,number)
            self.mark_dirty()

    async def safe_sync(self,guild,message_id):
        try:
            await self.sync_message(guild,message_id)
        except discord.HTTPException:
            await self.db("retry",guild.id,message_id)

    async def respond(self,ctx,message):
        if ctx.interaction:
            await ctx.send(message,ephemeral=True,allowed_mentions=NO_MENTIONS)
        else:
            # Prefix responses are visible to everyone in the invoking channel; do not
            # reveal the destination or metadata of a giveaway held in a private channel.
            try:
                await ctx.author.send(message,allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                await ctx.send("Enable DMs or use the slash command for a private response.",allowed_mentions=NO_MENTIONS)

    @commands.hybrid_command(name="giveawaypanel",description="Staff: restore or refresh the giveaway creation panel.")
    @commands.guild_only()
    async def giveawaypanel(self,ctx,channel:discord.TextChannel=None):
        """Refresh the existing panel; administrators may explicitly repair its destination."""
        from cogs.panel_dispatch import permitted
        if (is_backup_channel(ctx.channel) or dedicated_backup_guild(ctx.guild.id)
                or not await allowed(self.bot,ctx.author,"giveaway_manage")):
            return await self.respond(ctx,STAFF_ONLY)
        if channel is not None and not ctx.author.guild_permissions.administrator:
            return await self.respond(ctx,"Only a server administrator can select a new giveaway channel. Run /giveawaypanel without a channel.")
        dispatcher=self.bot.get_cog("PanelDispatch")
        if not dispatcher:
            return await self.respond(ctx,"Panel dispatcher is unavailable.")
        await ctx.defer(ephemeral=True)
        async with dispatcher.locks[ctx.guild.id]:
            destination=channel or await dispatcher.target(ctx.guild,"giveaways")
            if destination is None:
                return await self.respond(ctx,"No giveaway channel is configured. An administrator can run /giveawaypanel channel:#giveaways.")
            if not permitted(destination,ctx.guild):
                return await self.respond(ctx,"EDITH needs View Channel, Send Messages, Embed Links and Read Message History in the chosen giveaway channel.")
            if not await self.can_manage(ctx.author,destination):
                return await self.respond(ctx,STAFF_ONLY)
            try:
                action=await dispatcher.upsert(ctx.guild,destination,"giveaways",giveaway_panel_embed(),self.create_view)
                if channel is not None:
                    await self.bot.guild_settings.set_many(ctx.guild.id,{"giveaways":destination.id,"panel_target_giveaways":destination.id,
                        "giveaway_panel_route_repaired_v1":True})
                dispatcher.dirty()
            except discord.HTTPException:
                return await self.respond(ctx,"Discord rejected the panel update. Check EDITH's channel permissions and try again.")
        await self.respond(ctx,f"Giveaway panel {action} in {destination.mention}.")

    @commands.hybrid_command(name="giveawaystart",aliases=["gstart"],description="Host a free-entry giveaway in this server.")
    @commands.guild_only()
    async def giveawaystart(self,ctx,duration:str,winners:int,prize:str,required_role:discord.Role=None,
                            min_level:int=0,min_days:int=0,channel:discord.TextChannel=None):
        """Start: .giveawaystart 2h 1 "Prize name" [role] [min_level] [min_days] [channel]"""
        destination=await self.resolve_destination(ctx,channel)
        if not await self.can_manage(ctx.author,destination):
            return await self.respond(ctx,STAFF_ONLY)
        await ctx.defer(ephemeral=True)
        result = await self.create_giveaway(ctx.guild, ctx.author, destination, duration,
            winners, prize, required_role, min_level, min_days)
        await self.respond(ctx,result)

    async def create_giveaway(self,guild,member,destination,duration,winners,prize,
                              required_role=None,min_level=0,min_days=0):
        """One guarded creation path for prefix, slash and the persistent form."""
        if (not destination or destination.guild.id != guild.id
                or not await self.can_manage(member,destination)):
            return STAFF_ONLY
        try:
            seconds=parse_duration(duration)
            if not 1<=winners<=MAX_WINNERS or not 0<=min_level<=MAX_LEVEL or not 0<=min_days<=3650:
                raise ValueError(f"Use 1–20 winners, level 0–{MAX_LEVEL}, and 0–3650 membership days.")
            if not prize.strip() or len(prize)>150:
                raise ValueError("Prize must contain 1–150 characters.")
            if required_role and required_role.guild.id!=guild.id:
                raise ValueError("Select a role in this server.")
        except ValueError as error:
            return str(error)
        perms=destination.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            return "EDITH needs View Channel, Send Messages and Embed Links there."
        try:
            message=await destination.send("Preparing giveaway…",allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            return "EDITH could not post in that channel."
        try:
            await self.db("create",guild.id,message.id,destination.id,member.id,prize.strip(),
                int(time.time())+seconds,winners,required_role.id if required_role else 0,min_level,min_days)
        except Exception as exc:
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            return str(exc) if isinstance(exc,ValueError) else "Giveaway registration failed."
        self.mark_dirty()
        async with self.lock_for(guild.id,message.id):
            await self.safe_sync(guild,message.id)
        await private_security_log(self.bot,guild,"Giveaway created",f"Host: {member.id}\nGiveaway: {message.id}")
        return f"Giveaway created in {destination.mention}. ID: {message.id}"

    async def managed_record(self,ctx,message_id,action):
        try:
            mid=int(message_id)
            if not 0<mid<2**63:
                raise ValueError
        except ValueError:
            await self.respond(ctx,"Provide the giveaway message ID.")
            return None
        g=await self.db("get",ctx.guild.id,mid)
        channel=ctx.guild.get_channel(g["channel_id"]) if g else None
        if not g or not await self.can_manage(ctx.author,channel,action):
            await self.respond(ctx,"No accessible giveaway was found or you lack permission.")
            return None
        return g

    @commands.hybrid_command(name="giveawayend",aliases=["gend"],description="End a tracked giveaway and draw winners early.")
    @commands.guild_only()
    async def giveawayend(self,ctx,message_id:str):
        g=await self.managed_record(ctx,message_id,"giveaway_manage")
        if not g:
            return
        await ctx.defer(ephemeral=True)
        async with self.lock_for(ctx.guild.id,g["message_id"]):
            try:
                winners=await self.finish(ctx.guild,g["message_id"],force=True,actor=ctx.author.id)
            except discord.HTTPException:
                await self.db("retry",ctx.guild.id,g["message_id"])
                return await self.respond(ctx,"Entries are closed. Eligibility verification will retry automatically.")
            await self.safe_sync(ctx.guild,g["message_id"])
        if winners is None:
            return await self.respond(ctx,"This giveaway is already closed.")
        await private_security_log(self.bot,ctx.guild,"Giveaway ended early",f"Staff: {ctx.author.id}\nGiveaway: {g['message_id']}")
        await self.respond(ctx,f"Giveaway ended. {len(winners)} eligible winner(s) selected.")

    @commands.hybrid_command(name="giveawayreroll",aliases=["greroll"],description="Draw additional winners without repeating previous recipients.")
    @commands.guild_only()
    async def giveawayreroll(self,ctx,message_id:str,count:int=1):
        g=await self.managed_record(ctx,message_id,"giveaway_reroll")
        if not g:
            return
        if not 1<=count<=MAX_WINNERS or g["state"]!="ended":
            return await self.respond(ctx,"Choose an ended giveaway and 1–20 additional winners.")
        await ctx.defer(ephemeral=True)
        async with self.lock_for(ctx.guild.id,g["message_id"]):
            try:
                eligible=await self.eligible_entrants(ctx.guild,g)
                winners=await self.db("draw",ctx.guild.id,g["message_id"],eligible,actor=ctx.author.id,count=count,reroll=True)
            except discord.HTTPException:
                return await self.respond(ctx,"Eligibility could not be verified. Please retry later.")
            except ValueError as exc:
                return await self.respond(ctx,str(exc))
            if not winners:
                return await self.respond(ctx,"No new eligible winners remain.")
            self.mark_dirty()
            await self.safe_sync(ctx.guild,g["message_id"])
        await private_security_log(self.bot,ctx.guild,"Giveaway rerolled",f"Staff: {ctx.author.id}\nGiveaway: {g['message_id']}\nNew winners: {len(winners)}")
        await self.respond(ctx,f"Reroll completed. {len(winners)} additional winner(s) selected; previous draw history is preserved.")

    @commands.hybrid_command(name="giveawaycancel",aliases=["gcancel"],description="Cancel an open giveaway without selecting winners.")
    @commands.guild_only()
    async def giveawaycancel(self,ctx,message_id:str):
        g=await self.managed_record(ctx,message_id,"giveaway_manage")
        if not g:
            return
        await ctx.defer(ephemeral=True)
        async with self.lock_for(ctx.guild.id,g["message_id"]):
            cancelled=await self.db("cancel",ctx.guild.id,g["message_id"],actor=ctx.author.id)
            if not cancelled:
                return await self.respond(ctx,"Only open giveaways can be cancelled.")
            self.mark_dirty()
            await self.safe_sync(ctx.guild,g["message_id"])
        await private_security_log(self.bot,ctx.guild,"Giveaway cancelled",f"Staff: {ctx.author.id}\nGiveaway: {g['message_id']}")
        await self.respond(ctx,"Giveaway cancelled.")

    @commands.hybrid_command(name="giveawaylist",aliases=["glist"],description="List visible active giveaways in this server.")
    @commands.guild_only()
    async def giveawaylist(self,ctx):
        lines=[]
        for g in await self.db("active",ctx.guild.id):
            channel=ctx.guild.get_channel(g["channel_id"])
            if channel and channel.permissions_for(ctx.author).view_channel:
                lines.append(f"**{discord.utils.escape_markdown(g['prize'])}** — [Open](https://discord.com/channels/{ctx.guild.id}/{g['channel_id']}/{g['message_id']}) • <t:{g['ends_at']}:R>")
        # Use DMs for prefix queries, as a public reply could leak private giveaways.
        embed=make_embed("Active giveaways",description="\n".join(lines) or "No visible active giveaways.",
            section="Giveaways")
        await self.send_private_embed(ctx,embed)

    async def send_private_embed(self,ctx,embed):
        if ctx.interaction:
            await ctx.send(embed=embed,ephemeral=True,allowed_mentions=NO_MENTIONS)
        else:
            try:
                await ctx.author.send(embed=embed,allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                await ctx.send("Enable DMs or use the slash command.",allowed_mentions=NO_MENTIONS)

    @commands.hybrid_command(name="giveawayinfo",aliases=["ginfo"],description="Show the status and recent draws of a visible giveaway.")
    @commands.guild_only()
    async def giveawayinfo(self,ctx,message_id:str):
        if not message_id.isdecimal() or len(message_id)>19 or not 0<int(message_id)<2**63:
            return await self.respond(ctx,"Provide the giveaway message ID.")
        g=await self.db("summary",ctx.guild.id,int(message_id))
        channel=ctx.guild.get_channel(g["channel_id"]) if g else None
        if not channel or not channel.permissions_for(ctx.author).view_channel:
            return await self.respond(ctx,"No accessible giveaway was found.")
        await self.send_private_embed(ctx,giveaway_embed(g))

    async def process_pending(self,guild_id,message_id):
        guild=self.bot.get_guild(guild_id)
        if guild is None:
            await self.db("retry",guild_id,message_id,300)
            return
        try:
            async with self.lock_for(guild_id,message_id):
                await self.finish(guild,message_id)
                await self.sync_message(guild,message_id)
        except Exception as exc:
            print(f"[GIVEAWAY] {guild_id}/{message_id}: {type(exc).__name__}")
            await self.db("retry",guild_id,message_id)

    @tasks.loop(seconds=30)
    async def draw_loop(self):
        # Bound simultaneous work without holding a lock across unrelated guilds.
        jobs=await self.db("pending",int(time.time()))
        gate=asyncio.Semaphore(8)
        async def run(job):
            async with gate:
                await self.process_pending(*job)
        await asyncio.gather(*(run(job) for job in jobs))

    @draw_loop.before_loop
    async def before_draw_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Giveaways(bot))
