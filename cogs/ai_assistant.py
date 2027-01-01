"""Explicit AI chat in a configured guild channel; never a moderation or admin agent."""
import asyncio
import re
import time
import discord
from core.presentation import member_embed
from discord import app_commands
from discord.ext import commands, tasks
from core.ai_service import (AIConfig, AIService, AIProviderError, AIContentBlocked,
                             ConversationMemory, MAX_PROMPT_CHARS)
from core.ai_store import AIUsage
from core.routing import configured_channel, guild_prefixes

NO_MENTIONS=discord.AllowedMentions.none()
CHAT_NOTICE="EDITH AI chat: text messages here may be sent to the AI provider and answered publicly. Do not share private information."
SECRET_LIKE=re.compile(r"(?i)(?:\b(?:gsk_|xai-)[a-z0-9_-]{16,}|\bsk-[a-z0-9_-]{16,}|\b(?:mfa\.)[a-z0-9_-]{20,}|\b[a-z0-9_-]{20,}\.[a-z0-9_-]{6,}\.[a-z0-9_-]{20,}\b|\bauthorization\s*:\s*bearer\s+\S+)")


class AIAssistant(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.config=AIConfig.from_env()
        self.service=AIService(self.config)
        self.usage=AIUsage(bot.db_path)
        self.memory=ConversationMemory()
        # No unbounded waiting queue; one live question per guild member.
        self.active={}
        self.invalidated=set()
        self.groq_next=0.0
        print(f"[AI CONFIG] Provider={self.config.provider}; {'ready (key configured)' if self.config.ready else 'disabled or key missing'}",flush=True)
        self.prune_memory.start()

    def cog_unload(self):
        self.prune_memory.cancel()
        for key in list(self.memory.sessions):
            self.memory.sessions.pop(key,None)
        self.invalidated.update(self.active.values())

    @tasks.loop(minutes=1)
    async def prune_memory(self):
        self.memory.prune()

    async def setting(self,guild_id,key,default=None):
        return await self.bot.guild_settings.get(guild_id,key,default)

    async def limits(self,guild_id):
        max_guild=min(self.config.guild_limit,self.config.global_limit)
        saved=await self.setting(guild_id,"ai_daily_limit",max_guild)
        if not isinstance(saved,int) or isinstance(saved,bool) or saved<=0:
            saved=max_guild
        return min(saved,max_guild),min(self.config.user_limit,saved,max_guild)

    def clear_memory(self,guild_id,user_id=None):
        self.memory.clear(guild_id,user_id)
        for (g,u),token in self.active.items():
            if g==guild_id and (user_id is None or user_id==u):
                self.invalidated.add(token)

    async def allowed_channel(self,guild,channel,member,private):
        if (not guild or not isinstance(channel,discord.TextChannel) or not isinstance(member,discord.Member)
                or member.bot or channel.guild.id!=guild.id or member.guild.id!=guild.id):
            return False
        target=await configured_channel(self.bot,guild,"ai")
        if not target or target.id!=channel.id:
            return False
        perms=channel.permissions_for(member)
        return bool(perms.view_channel and (private or perms.send_messages))

    async def chat_authorized(self,guild,channel):
        # Opt-in is tied to the exact channel and a visible disclosure; changing
        # channels or removing the topic cannot silently forward ordinary chat.
        return (await self.setting(guild.id,"ai_mode","commands")=="chat"
                and await self.setting(guild.id,"ai_chat_channel_id",0)==channel.id
                and CHAT_NOTICE in (getattr(channel,"topic",None) or ""))

    async def handle_question(self,guild,channel,member,question,private,send,*,chat_mode=False):
        """Unified request path; send accepts either text or embed and never allows mentions."""
        if not self.config.ready:
            return await send("AI is not enabled by the bot operator.")
        if not guild or not await self.setting(guild.id,"ai_enabled",False):
            return await send("AI is disabled in this server.")
        if not await self.allowed_channel(guild,channel,member,private):
            return await send("Use EDITH's configured AI channel.")
        if chat_mode and not await self.chat_authorized(guild,channel):
            return
        question=question.strip()
        if not 1<=len(question)<=MAX_PROMPT_CHARS:
            return await send("Enter a question of 1–1500 characters.")
        if SECRET_LIKE.search(question) or (self.config.api_key and self.config.api_key in question):
            return await send("That message may contain a secret. Remove credentials and try again.")
        guild_id=guild.id; user_id=member.id
        active_key=(guild_id,user_id)
        if active_key in self.active:
            return await send("Your previous AI request is still running.")
        if len(self.active)>=self.config.max_concurrent:
            return await send("EDITH is busy. Try again shortly.")
        if self.config.provider in ("groq","cloudflare") and time.monotonic()<getattr(self,"groq_next",0):
            return await send("Free AI is cooling down. Try again in a minute.")
        token=object()
        self.active[active_key]=token
        # Separate visibility scopes prevent a private slash answer resurfacing in public.
        memory_key=(guild_id,channel.id,user_id,private)
        submitted=False
        try:
            guild_limit,user_limit=await self.limits(guild_id)
            reservation=await asyncio.to_thread(self.usage.reserve,guild_id,user_id,
                global_limit=self.config.global_limit,guild_limit=guild_limit,user_limit=user_limit,
                cooldown=self.config.cooldown)
            if reservation!="ok":
                messages={"cooldown":f"Wait at least {self.config.cooldown} seconds between AI requests.",
                    "user":"You reached your daily AI request limit. It resets at 00:00 UTC.",
                    "guild":"This server reached its daily AI request limit.",
                    "global":"The bot's daily AI allowance is used up."}
                return await send(messages[reservation])
            # Recheck before sending anything externally if an administrator disabled the service.
            if not await self.setting(guild_id,"ai_enabled",False) or not await self.allowed_channel(guild,channel,member,private):
                return await send("AI access changed. No question was submitted.")
            if chat_mode and not await self.chat_authorized(guild,channel):
                return
            remember=bool(await self.setting(guild_id,"ai_memory",True)) and token not in self.invalidated
            history=self.memory.get(memory_key) if remember else []
            submitted=True
            answer=await self.service.answer(question,history)
            if not await self.setting(guild_id,"ai_enabled",False) or not await self.allowed_channel(guild,channel,member,private):
                return await send("AI access changed while the request was running.")
            embed=member_embed("EDITH AI",member,description=answer,section=f"AI · {self.config.provider_name}")
            embed.set_footer(text="AI-generated; may be inaccurate • /aiclear resets conversation context")
            await send(embed=embed)
            if remember and token not in self.invalidated and await self.setting(guild_id,"ai_memory",True):
                self.memory.remember(memory_key,question,answer)
        except AIContentBlocked:
            await send("I can't process that content in this community chat. Try a safer, general question.")
        except AIProviderError:
            # Provider errors intentionally contain no raw payload, secret or question.
            await send("EDITH AI is temporarily unavailable. Please try again later.")
        except discord.HTTPException:
            # A Discord delivery failure must never cause a second billable generation.
            pass
        except Exception as exc:
            print(f"[AI] Request failed: {type(exc).__name__}")
            await send("EDITH AI could not complete this request.")
        finally:
            if submitted and self.config.provider in ("groq","cloudflare"):
                self.groq_next=time.monotonic()+65
            if self.active.get(active_key) is token:
                self.active.pop(active_key,None)
            self.invalidated.discard(token)

    @commands.hybrid_command(name="ai",aliases=["ask"],description="Ask EDITH AI publicly in the AI channel (prompts sent to the configured provider).")
    @commands.guild_only()
    async def ai(self,ctx,*,question:str):
        """Ask in the configured AI channel. Slash and prefix answers are public."""
        # Keep wrong-channel slash notices private; do not publish a question or
        # reuse the old private slash history when switching to public replies.
        if ctx.interaction and not await self.allowed_channel(ctx.guild,ctx.channel,ctx.author,False):
            return await ctx.send("Use EDITH's configured AI channel with permission to send messages.",
                ephemeral=True,allowed_mentions=NO_MENTIONS)
        await ctx.defer(ephemeral=False)
        async def send(text=None,*,embed=None):
            if embed:
                await ctx.send(embed=embed,ephemeral=False,allowed_mentions=NO_MENTIONS)
            else:
                await ctx.send(text,ephemeral=False,allowed_mentions=NO_MENTIONS)
        await self.handle_question(ctx.guild,ctx.channel,ctx.author,question,False,send)

    @commands.Cog.listener()
    async def on_message(self,message):
        # Only explicit mentions, or new text in the specifically disclosed chat channel.
        # Never forward bots, webhooks, history, attachments, or other channels.
        if not self.config.ready or not message.guild or message.author.bot or message.webhook_id or not self.bot.user:
            return
        if not await self.setting(message.guild.id,"ai_enabled",False):
            return
        mode=await self.setting(message.guild.id,"ai_mode","commands")
        if mode not in ("mentions","chat"):
            return
        prefix=next((p for p in (f"<@{self.bot.user.id}>",f"<@!{self.bot.user.id}>") if message.content.startswith(p)),None)
        if not prefix and mode!="chat":
            return
        if not await self.allowed_channel(message.guild,message.channel,message.author,False):
            return
        ctx=await self.bot.get_context(message)
        if ctx.valid:
            return
        automatic=not prefix
        if automatic:
            if not await self.chat_authorized(message.guild,message.channel):
                return
            if message.content.startswith((*await guild_prefixes(self.bot,message.guild), "!", "/")):
                return
            if (getattr(message,"attachments",[]) or getattr(message,"stickers",[])
                    or getattr(message,"mentions",[]) or getattr(message,"role_mentions",[])
                    or getattr(message,"mention_everyone",False)):
                return
        question=(message.content[len(prefix):] if prefix else message.content).strip()
        if not question:
            return
        async def send(text=None,*,embed=None):
            if embed:
                await message.reply(embed=embed,mention_author=False,allowed_mentions=NO_MENTIONS)
            else:
                await message.reply(text,mention_author=False,allowed_mentions=NO_MENTIONS)
        await self.handle_question(message.guild,message.channel,message.author,question,False,send,chat_mode=automatic)

    @commands.hybrid_command(name="aiclear",description="Clear your temporary AI conversation context in this server.")
    @commands.guild_only()
    async def aiclear(self,ctx):
        self.clear_memory(ctx.guild.id,ctx.author.id)
        await ctx.send("Your EDITH conversation context for this server was cleared. An already submitted request cannot be undone.",
            ephemeral=True,allowed_mentions=NO_MENTIONS)

    @commands.hybrid_command(name="aiusage",description="Check your remaining daily AI requests.")
    @commands.guild_only()
    async def aiusage(self,ctx):
        cap,user_cap=await self.limits(ctx.guild.id)
        used,total=await asyncio.to_thread(self.usage.usage,ctx.guild.id,ctx.author.id)
        text=f"Your AI requests today: {used}/{user_cap}. Remaining: {max(0,user_cap-used)}. Resets at 00:00 UTC."
        if ctx.author.guild_permissions.administrator:
            text+=f"\nThis server: {total}/{cap} requests."
        await ctx.send(text,ephemeral=True,allowed_mentions=NO_MENTIONS)

    @commands.hybrid_command(name="aiprivacy",description="See what EDITH AI sends and retains.")
    @commands.guild_only()
    async def aiprivacy(self,ctx):
        await ctx.send(f"EDITH sends your explicit question, or plain text you post in an enabled and visibly marked AI chat channel, and your recent scoped AI conversation (if memory is on) to {self.config.provider_name}. "
            "Input and output are safety-checked. No server records, messages from other channels, or unrelated history are sent. Use only for safe, lawful community conversation. "
            "Temporary conversation context is kept in RAM and expires after 15 minutes of inactivity; /aiclear resets it. "
            f"Request counts are stored in SQLite for quotas, not transcripts. {self.config.provider_name}'s data policy applies. "
            "Slash, prefix and mention AI conversations are public to everyone who can view the configured AI channel. Existing server logs may apply. "
            "Do not share passwords, tokens, financial details, or sensitive personal information.",
            ephemeral=True,allowed_mentions=NO_MENTIONS)

    @commands.hybrid_command(name="aiconfig",description="Administrator: enable AI and control mode, memory and daily limit.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def aiconfig(self,ctx,setting:str="",value:str=""):
        if not ctx.guild or not ctx.author.guild_permissions.administrator:
            return
        gid=ctx.guild.id
        setting=setting.strip().lower();value=value.strip().lower()
        if not setting:
            channel=await configured_channel(self.bot,ctx.guild,"ai")
            limit,_=await self.limits(gid)
            enabled=await self.setting(gid,"ai_enabled",False)
            mode=await self.setting(gid,"ai_mode","commands")
            memory=await self.setting(gid,"ai_memory",True)
            return await ctx.send(f"Operator: {'ready' if self.config.ready else 'disabled or not configured'}\n"
                f"Provider: {self.config.provider_name} ({self.config.model})\nServer enabled: {enabled}\nAI channel: {channel.mention if channel else 'not configured'}\n"
                f"Mode: {mode}\nTemporary memory: {memory}\nServer daily limit: {limit}\n"
                "Options: enabled on/off, mode commands/mentions/chat, memory on/off, limit <number>. "
                "Configure the channel with /serverconfig ai.",ephemeral=True,allowed_mentions=NO_MENTIONS)
        if setting=="enabled" and value in ("on","off"):
            if value=="on" and (not self.config.ready or not await configured_channel(self.bot,ctx.guild,"ai")):
                return await ctx.send("The operator must enable AI and configure an API key, and this server must set an AI channel.",
                    ephemeral=True,allowed_mentions=NO_MENTIONS)
            await self.bot.guild_settings.set(gid,"ai_enabled",value=="on")
            if value=="off":
                self.clear_memory(gid)
        elif setting=="mode" and value in ("commands","mentions","chat"):
            if value=="chat":
                channel=await configured_channel(self.bot,ctx.guild,"ai")
                if not self.config.ready or not channel or not await self.setting(gid,"ai_enabled",False):
                    return await ctx.send("Enable AI and configure its dedicated text channel first.",ephemeral=True,allowed_mentions=NO_MENTIONS)
                topic=channel.topic or ""
                new_topic=topic if CHAT_NOTICE in topic else (topic+" | " if topic else "")+CHAT_NOTICE
                if len(new_topic)>1024:
                    return await ctx.send("Shorten the AI channel topic to leave room for the privacy notice, then retry.",ephemeral=True,allowed_mentions=NO_MENTIONS)
                # A visible notice is required before forwarding any unmentioned messages.
                try:
                    if new_topic!=topic:
                        await channel.edit(topic=new_topic,reason="EDITH AI chat privacy notice")
                    await channel.send(f"**EDITH AI chat enabled**\n{CHAT_NOTICE} Type a question without a mention. "
                        "Use /aiprivacy for details and /aiclear to reset your conversation.",allowed_mentions=NO_MENTIONS)
                except discord.HTTPException:
                    return await ctx.send("I need permission to edit the AI channel topic and send its privacy notice. Chat mode was not enabled.",ephemeral=True,allowed_mentions=NO_MENTIONS)
                await self.bot.guild_settings.set_many(gid,{"ai_mode":"chat","ai_chat_channel_id":channel.id})
            else:
                await self.bot.guild_settings.set_many(gid,{"ai_mode":value,"ai_chat_channel_id":0})
            self.clear_memory(gid)
        elif setting=="memory" and value in ("on","off"):
            await self.bot.guild_settings.set(gid,"ai_memory",value=="on")
            if value=="off":
                self.clear_memory(gid)
        elif setting=="limit" and value.isdecimal() and len(value)<=5 and 1<=int(value)<=min(self.config.guild_limit,self.config.global_limit):
            await self.bot.guild_settings.set(gid,"ai_daily_limit",int(value))
        else:
            return await ctx.send("Invalid setting or value; use /aiconfig to view options and limits.",ephemeral=True,allowed_mentions=NO_MENTIONS)
        await ctx.send(f"AI configuration saved for this server only. AI prompts and text in enabled dedicated chat mode are sent to {self.config.provider_name} when enabled.",
            ephemeral=True,allowed_mentions=NO_MENTIONS)


async def setup(bot):
    await bot.add_cog(AIAssistant(bot))
