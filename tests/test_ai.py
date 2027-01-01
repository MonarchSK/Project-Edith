"""AI quota, memory, privacy and provider integration tests; no external API calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import discord

from core.ai_service import AIConfig, AIService, AIProviderError, AIContentBlocked, ConversationMemory
from core.ai_store import AIUsage
from core.database import initialize_database
from cogs.ai_assistant import AIAssistant


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.db"
        initialize_database(self.path)
        self.store=AIUsage(self.path)
        self.now=100000

    def reserve(self,guild=1,user=2,now=None,**kwargs):
        opts=dict(global_limit=3,guild_limit=2,user_limit=1,cooldown=20,
                  now=self.now if now is None else now)
        opts.update(kwargs)
        return self.store.reserve(guild,user,**opts)

    def test_user_guild_global_limits_restart(self):
        self.assertEqual(self.reserve(),"ok")
        self.assertEqual(self.reserve(now=self.now+1),"cooldown")
        self.assertEqual(self.reserve(now=self.now+21),"user")
        self.assertEqual(self.reserve(user=3),"ok")
        self.assertEqual(self.reserve(user=4),"guild")
        self.assertEqual(self.reserve(guild=10,user=2),"ok")
        self.assertEqual(self.reserve(guild=20,user=2),"global")
        initialize_database(self.path)
        restarted=AIUsage(self.path)
        self.assertEqual(restarted.usage(1,2,self.now),(1,2))
        self.assertEqual(restarted.usage(10,2,self.now),(1,1))
        self.assertEqual(restarted.usage(20,2,self.now),(0,0))

    def test_concurrent_global_cap(self):
        with ThreadPoolExecutor(max_workers=10) as pool:
            results=list(pool.map(lambda u:self.reserve(guild=u,user=u),range(1,11)))
        self.assertEqual(results.count("ok"),3)
        self.assertEqual(results.count("global"),7)

    def test_utc_reset_and_cooldown_across_midnight(self):
        t=int(datetime(2026,12,29,23,59,55,tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.reserve(now=t),"ok")
        self.assertEqual(self.reserve(now=t+10),"cooldown")
        self.assertEqual(self.reserve(now=t+25),"ok")
        self.assertEqual(self.store.usage(1,2,t+25),(1,1))


class MemoryTests(unittest.TestCase):
    def test_visibility_guild_member_and_channel_isolated(self):
        m=ConversationMemory()
        key=(1,10,5,True)
        m.remember(key,"private","answer",now=100)
        self.assertEqual(m.get(key,101),[("user","private"),("assistant","answer")])
        for other in [(1,10,5,False),(1,11,5,True),(2,10,5,True),(1,10,6,True)]:
            self.assertEqual(m.get(other,101),[])
        m.clear(2,5)
        self.assertTrue(m.get(key,101))
        m.clear(1,5)
        self.assertFalse(m.get(key,101))

    def test_expiry_and_capacity(self):
        m=ConversationMemory(max_sessions=2,ttl=15,max_turns=1,max_chars=100)
        a=(1,10,5,True);b=(1,10,6,True);c=(1,10,7,True)
        m.remember(a,"old","answer",1)
        m.remember(a,"new","new answer",2)
        self.assertEqual(m.get(a,3),[("user","new"),("assistant","new answer")])
        m.remember(b,"b","answer",3)
        m.remember(c,"c","answer",4)
        self.assertFalse(m.get(a,4))
        self.assertFalse(m.get(b,19))
        self.assertFalse(m.get(c,19))


def response(text="Hello from EDITH"):
    return {"status":"completed","output":[{"type":"reasoning","summary":[]},
        {"type":"message","role":"assistant","content":[{"type":"output_text","text":text}]}]}

SAFE={"results":[{"flagged":False}]}


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_prompt_payload_only_and_safety_checks(self):
        service=AIService(AIConfig(enabled=True,api_key="dummy-test-only"))
        service._post=AsyncMock(side_effect=[SAFE,response(),SAFE])
        answer=await service.answer("question",[("user","earlier"),("assistant","earlier answer")])
        self.assertEqual(answer,"Hello from EDITH")
        calls=service._post.await_args_list
        self.assertEqual([c.args[1] for c in calls],["/moderations","/responses","/moderations"])
        payload=calls[1].args[2]
        self.assertFalse(payload["store"])
        self.assertEqual(payload["input"],[{"role":"user","content":"earlier"},{"role":"assistant","content":"earlier answer"},{"role":"user","content":"question"}])
        self.assertNotIn("tools",payload)
        self.assertNotIn("dummy-test-only",str(payload))
        self.assertLessEqual(payload["max_output_tokens"],650)

    async def test_flagged_input_skips_generation_and_flagged_output_blocked(self):
        service=AIService(AIConfig(enabled=True,api_key="test"))
        service._post=AsyncMock(return_value={"results":[{"flagged":True}]})
        with self.assertRaises(AIContentBlocked):
            await service.answer("question",[])
        self.assertEqual(service._post.await_count,1)
        service._post=AsyncMock(side_effect=[SAFE,response(),{"results":[{"flagged":True}]}])
        with self.assertRaises(AIContentBlocked):
            await service.answer("question",[])
        self.assertEqual(service._post.await_count,3)

    async def test_failed_moderation_or_generation_fails_closed(self):
        service=AIService(AIConfig(enabled=True,api_key="test"))
        service._post=AsyncMock(return_value={})
        with self.assertRaises(AIProviderError):
            await service.answer("question",[])
        self.assertEqual(service._post.await_count,1)
        service._post=AsyncMock(side_effect=[SAFE,{"status":"failed"}])
        with self.assertRaises(AIProviderError):
            await service.answer("question",[])
        self.assertEqual(service._post.await_count,2)

    async def test_disabled_provider_and_invalid_limits(self):
        service=AIService(AIConfig())
        service._post=AsyncMock()
        with self.assertRaises(AIProviderError):
            await service.answer("question",[])
        service._post.assert_not_awaited()
        with patch.dict("os.environ",{"EDITH_AI_ENABLED":"1","OPENAI_API_KEY":"secret","AI_GLOBAL_DAILY_LIMIT":"oops"},clear=True):
            self.assertFalse(AIConfig.from_env().ready)
        self.assertNotIn("supersecret",repr(AIConfig(api_key="supersecret")))


class CogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.db"
        initialize_database(self.path)
        self.cog=AIAssistant.__new__(AIAssistant)
        self.cog.config=AIConfig(enabled=True,api_key="dummy",cooldown=20)
        self.cog.service=SimpleNamespace(answer=AsyncMock(return_value="Safe answer"))
        self.cog.usage=AIUsage(self.path)
        self.cog.memory=ConversationMemory()
        self.cog.active={}
        self.cog.invalidated=set()
        self.guild=SimpleNamespace(id=1)
        self.channel=MagicMock(spec=discord.TextChannel)
        self.channel.guild=self.guild;self.channel.id=20
        self.channel.permissions_for.return_value=discord.Permissions(view_channel=True,send_messages=True)
        self.member=MagicMock(spec=discord.Member)
        self.member.guild=self.guild;self.member.id=30;self.member.bot=False
        self.settings={"ai_enabled":True,"ai_memory":True,"ai_mode":"mentions"}
        async def setting(guild,key,default=None):
            return self.settings.get(key,default)
        self.cog.bot=SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(side_effect=setting)),
            user=SimpleNamespace(id=100),get_context=AsyncMock(return_value=SimpleNamespace(valid=False)))

    async def ask(self,question="hello",private=True):
        send=AsyncMock()
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=self.channel)):
            await self.cog.handle_question(self.guild,self.channel,self.member,question,private,send)
        return send

    async def test_slash_ai_public_reply_does_not_use_old_private_context(self):
        self.cog.memory.remember((1,20,30,True),"old private question","old private answer")
        ctx=SimpleNamespace(guild=self.guild,channel=self.channel,author=self.member,
                            interaction=object(),defer=AsyncMock(),send=AsyncMock())
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=self.channel)):
            await AIAssistant.ai.callback(self.cog,ctx,question="public question")
        ctx.defer.assert_awaited_once_with(ephemeral=False)
        self.assertFalse(ctx.send.await_args.kwargs["ephemeral"])
        self.cog.service.answer.assert_awaited_once_with("public question",[])
        self.assertEqual(self.cog.memory.get((1,20,30,False)),[("user","public question"),("assistant","Safe answer")])

    async def test_wrong_channel_slash_notice_remains_private(self):
        ctx=SimpleNamespace(guild=self.guild,channel=self.channel,author=self.member,
                            interaction=object(),defer=AsyncMock(),send=AsyncMock())
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=None)):
            await AIAssistant.ai.callback(self.cog,ctx,question="hello")
        ctx.defer.assert_not_awaited()
        self.assertTrue(ctx.send.await_args.kwargs["ephemeral"])
        self.cog.service.answer.assert_not_awaited()

    async def test_ai_off_and_wrong_channel_do_not_charge_or_forward(self):
        self.settings["ai_enabled"]=False
        await self.ask()
        self.cog.service.answer.assert_not_awaited()
        self.settings["ai_enabled"]=True
        wrong=MagicMock(spec=discord.TextChannel);wrong.guild=self.guild;wrong.id=21
        send=AsyncMock()
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=self.channel)):
            await self.cog.handle_question(self.guild,wrong,self.member,"hello",False,send)
        self.cog.service.answer.assert_not_awaited()
        self.assertEqual(self.cog.usage.usage(1,30),(0,0))

    async def test_secret_blocked_before_quota(self):
        await self.ask("my key is sk-1234567890123456789012345")
        self.cog.service.answer.assert_not_awaited()
        self.assertEqual(self.cog.usage.usage(1,30),(0,0))

    async def test_private_history_not_sent_publicly(self):
        self.cog.memory.remember((1,20,30,True),"private question","private answer")
        sent=await self.ask("public question",private=False)
        self.cog.service.answer.assert_awaited_once_with("public question",[])
        embed=sent.await_args.kwargs["embed"]
        self.assertEqual(embed.description,"Safe answer")
        self.assertEqual(self.cog.usage.usage(1,30),(1,1))
        self.assertEqual(self.cog.memory.get((1,20,30,False)),[("user","public question"),("assistant","Safe answer")])

    async def test_clear_during_inflight_does_not_restore_context(self):
        entered=asyncio.Event()
        release=asyncio.Event()
        async def answer(*args):
            entered.set()
            await release.wait()
            return "answer"
        self.cog.service.answer.side_effect=answer
        job=asyncio.create_task(self.ask())
        await entered.wait()
        self.cog.clear_memory(1,30)
        release.set()
        await job
        self.assertEqual(self.cog.memory.get((1,20,30,True)),[])
        self.assertEqual(self.cog.active,{})

    async def test_failed_provider_counts_attempt_and_releases_slot(self):
        self.cog.service.answer.side_effect=AIProviderError("provider down")
        send=await self.ask()
        self.assertIn("unavailable",send.await_args.args[0])
        self.assertEqual(self.cog.active,{})
        self.assertEqual(self.cog.usage.usage(1,30),(1,1))

    async def test_plain_chat_only_in_disclosed_channel(self):
        from cogs.ai_assistant import CHAT_NOTICE
        self.settings.update(ai_mode="chat",ai_chat_channel_id=20)
        self.channel.topic=CHAT_NOTICE
        msg=SimpleNamespace(guild=self.guild,channel=self.channel,author=self.member,
            content="Hello",webhook_id=None,reply=AsyncMock())
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=self.channel)):
            await self.cog.on_message(msg)
        self.cog.service.answer.assert_awaited_once_with("Hello",[])
        self.assertEqual(msg.reply.await_args.kwargs["embed"].description,"Safe answer")

    async def test_plain_chat_skips_missing_notice_changed_channel_and_commands(self):
        from cogs.ai_assistant import CHAT_NOTICE
        self.settings.update(ai_mode="chat",ai_chat_channel_id=20)
        msg=SimpleNamespace(guild=self.guild,channel=self.channel,author=self.member,
            content="Hello",webhook_id=None,reply=AsyncMock())
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=self.channel)):
            self.channel.topic=""
            await self.cog.on_message(msg)
            self.channel.topic=CHAT_NOTICE
            self.settings["ai_chat_channel_id"]=21
            await self.cog.on_message(msg)
            self.settings["ai_chat_channel_id"]=20
            msg.content=".unknown"
            await self.cog.on_message(msg)
            msg.content="Hello"
            msg.attachments=[object()]
            await self.cog.on_message(msg)
            msg.attachments=[]
            msg.mentions=[object()]
            await self.cog.on_message(msg)
        self.cog.service.answer.assert_not_awaited()
        self.assertEqual(self.cog.usage.usage(1,30),(0,0))

    async def test_ordinary_chat_and_existing_mention_commands_not_forwarded(self):
        msg=SimpleNamespace(guild=self.guild,channel=self.channel,author=self.member,
            content="ordinary chat",webhook_id=None,reply=AsyncMock())
        with patch("cogs.ai_assistant.configured_channel",new=AsyncMock(return_value=self.channel)):
            await self.cog.on_message(msg)
            msg.content="<@100> help"
            self.cog.bot.get_context.return_value=SimpleNamespace(valid=True)
            await self.cog.on_message(msg)
        self.cog.service.answer.assert_not_awaited()
        self.assertEqual(self.cog.usage.usage(1,30),(0,0))


def groq_response(content, finish="stop"):
    return {"choices":[{"message":{"role":"assistant","content":content,
            "reasoning":"internal reasoning never returned"},"finish_reason":finish}]}


class GroqProviderTests(unittest.IsolatedAsyncioTestCase):
    def config(self):
        return AIConfig(provider="groq",enabled=True,api_key="dummy-groq",model="openai/gpt-oss-20b")

    async def test_generation_and_two_safety_checks(self):
        service=AIService(self.config())
        service._post=AsyncMock(side_effect=[groq_response('{"violation":0}'),
            groq_response("Hello community"),groq_response('{"violation":0}')])
        self.assertEqual(await service.answer("hello",[]),"Hello community")
        calls=service._post.await_args_list
        self.assertEqual([c.args[1] for c in calls],["/chat/completions"]*3)
        self.assertEqual([c.args[2]["model"] for c in calls],["openai/gpt-oss-safeguard-20b","openai/gpt-oss-20b","openai/gpt-oss-safeguard-20b"])
        self.assertNotIn("tools",calls[1].args[2])
        self.assertNotIn("dummy-groq",str(calls[1].args[2]))

    async def test_block_or_invalid_verdict_fails_closed(self):
        service=AIService(self.config())
        for verdict in ('{"violation":1}','{"violation":false}','{"violation":0,"extra":1}','not JSON'):
            service._post=AsyncMock(return_value=groq_response(verdict))
            with self.assertRaises((AIContentBlocked,AIProviderError)):
                await service.answer("hello",[])
            service._post.assert_awaited_once()
        service._post=AsyncMock(side_effect=[groq_response('{"violation":0}'),
            groq_response("unsafe answer"),groq_response('{"violation":1}')])
        with self.assertRaises(AIContentBlocked):
            await service.answer("hello",[])

    async def test_provider_never_falls_back_and_key_is_not_mixed(self):
        from core.ai_service import GROQ_ROOT
        service=AIService(self.config())
        response=SimpleNamespace(status=200,json=AsyncMock(return_value={"ok":True}))
        cm=MagicMock();cm.__aenter__=AsyncMock(return_value=response);cm.__aexit__=AsyncMock()
        session=SimpleNamespace(post=MagicMock(return_value=cm))
        await service._post(session,"/chat/completions",{},10)
        self.assertEqual(session.post.call_args.args[0],GROQ_ROOT+"/chat/completions")
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.post.call_args.kwargs["headers"]["Authorization"],"Bearer dummy-groq")
        with patch.dict("os.environ",{"EDITH_AI_ENABLED":"1","EDITH_AI_PROVIDER":"groq","OPENAI_API_KEY":"other"},clear=True):
            self.assertFalse(AIConfig.from_env().ready)
        with patch.dict("os.environ",{"EDITH_AI_ENABLED":"1","EDITH_AI_PROVIDER":"groq","GROQ_API_KEY":"dummy"},clear=True):
            c=AIConfig.from_env()
            self.assertTrue(c.ready)
            self.assertEqual(c.model,"openai/gpt-oss-20b")
            self.assertEqual(c.max_concurrent,1)
            self.assertEqual(c.user_limit,3)

    async def test_groq_global_cooldown_blocks_another_member_before_quota(self):
        from dataclasses import replace
        fixture=CogTests()
        fixture.setUp()
        try:
            fixture.cog.config=replace(self.config(),max_concurrent=1)
            await fixture.ask()
            fixture.member.id=31
            sent=await fixture.ask()
            self.assertIn("cooling down",sent.await_args.args[0])
            fixture.cog.service.answer.assert_awaited_once()
            self.assertEqual(fixture.cog.usage.usage(1,31),(0,1))
        finally:
            fixture.doCleanups()

class CloudflareProviderTests(unittest.IsolatedAsyncioTestCase):
    def config(self):
        from core.ai_service import CF_MODEL
        return AIConfig(provider="cloudflare",enabled=True,api_key="test-cf",
                        account_id="a"*32,free_plan_confirmed=True,model=CF_MODEL)

    async def test_guard_before_and_after_generation(self):
        from core.ai_service import CF_GUARD,CF_MODEL
        service=AIService(self.config())
        safe={"success":True,"result":{"response":"safe"}}
        service._post=AsyncMock(side_effect=[safe,groq_response("Hello"),safe])
        self.assertEqual(await service.answer("Hello?",[]),"Hello")
        calls=service._post.await_args_list
        self.assertEqual([c.args[1] for c in calls],["/run/"+CF_GUARD,"/v1/chat/completions","/run/"+CF_GUARD])
        self.assertEqual(calls[1].args[2]["model"],CF_MODEL)
        self.assertNotIn("tools",calls[1].args[2])
        self.assertNotIn("test-cf",str(calls))

    async def test_invalid_or_unsafe_guard_blocks(self):
        service=AIService(self.config())
        for result in ({},{"success":False,"result":{"response":"safe"}},
                       {"success":True,"result":{"response":"safe maybe"}},
                       {"success":True,"result":{"response":"unsafe\nS1"}}):
            service._post=AsyncMock(return_value=result)
            with self.assertRaises((AIContentBlocked,AIProviderError)):
                await service.answer("Hello?",[])
            service._post.assert_awaited_once()
        service._post=AsyncMock(side_effect=[{"success":True,"result":{"response":"safe"}},
            groq_response("unsafe"),{"success":True,"result":{"response":"unsafe\nS1"}}])
        with self.assertRaises(AIContentBlocked):
            await service.answer("Hello?",[])

    async def test_requires_free_plan_attestation_and_valid_account(self):
        env={"EDITH_AI_ENABLED":"1","EDITH_AI_PROVIDER":"cloudflare",
             "CLOUDFLARE_ACCOUNT_ID":"a"*32,"CLOUDFLARE_API_TOKEN":"test-cf"}
        with patch.dict("os.environ",env,clear=True):
            self.assertFalse(AIConfig.from_env().ready)
        with patch.dict("os.environ",dict(env,CLOUDFLARE_FREE_PLAN_CONFIRMED="1"),clear=True):
            self.assertTrue(AIConfig.from_env().ready)
            self.assertEqual(AIConfig.from_env().max_concurrent,1)
        for overrides in ({"CLOUDFLARE_ACCOUNT_ID":"../redirect"},
                          {"CLOUDFLARE_MODEL":"paid-model"},{"CLOUDFLARE_API_TOKEN":""}):
            with patch.dict("os.environ",{**env,"CLOUDFLARE_FREE_PLAN_CONFIRMED":"1",**overrides},clear=True):
                self.assertFalse(AIConfig.from_env().ready)

    async def test_fixed_endpoint_and_no_redirect(self):
        from core.ai_service import CF_ROOT
        service=AIService(self.config())
        response=SimpleNamespace(status=200,json=AsyncMock(return_value={"ok":True}))
        cm=MagicMock();cm.__aenter__=AsyncMock(return_value=response);cm.__aexit__=AsyncMock()
        session=SimpleNamespace(post=MagicMock(return_value=cm))
        await service._post(session,"/v1/chat/completions",{},10)
        self.assertEqual(session.post.call_args.args[0],CF_ROOT+"/"+"a"*32+"/ai/v1/chat/completions")
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.post.call_args.kwargs["headers"]["Authorization"],"Bearer test-cf")
