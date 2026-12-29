import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

spec = importlib.util.spec_from_file_location(
    "server_audit", Path(__file__).resolve().parents[1] / "cogs" / "server_audit.py"
)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def fixture():
    role = MagicMock(spec=discord.Role)
    role.id = 31
    role.name = "Moderator"
    role.position = 4
    role.color = discord.Color.blue()
    role.permissions = discord.Permissions(manage_messages=True)
    role.hoist = True
    role.mentionable = False
    role.managed = False
    role.tags = None
    human = SimpleNamespace(id=9999, name="human-private-name", bot=False)
    # Member override identifiers must not be emitted.
    human_target = MagicMock(spec=discord.Member)
    human_target.id = 9999
    channel = SimpleNamespace(
        id=41, name="staff", type=discord.ChannelType.text, category=None,
        position=1, permissions_synced=False, nsfw=False, slowmode_delay=0,
        overwrites={role: discord.PermissionOverwrite(view_channel=True),
                    human_target: discord.PermissionOverwrite(send_messages=False)},
        permissions_for=lambda _: discord.Permissions(view_channel=True),
        topic="PRIVATE TOPIC",
    )
    bot = SimpleNamespace(id=51, name="EDITH", bot=True, top_role=role, roles=[role],
                          guild_permissions=discord.Permissions(view_channel=True))
    guild = SimpleNamespace(
        id=123, name="Test server", member_count=2, features=[],
        verification_level=discord.VerificationLevel.high,
        explicit_content_filter=discord.ContentFilter.all_members,
        default_notifications=discord.NotificationLevel.only_mentions,
        mfa_level="disabled", preferred_locale=discord.Locale.american_english,
        system_channel=channel, rules_channel=None, afk_channel=None, afk_timeout=300,
        roles=[role], channels=[channel], me=bot, members=[human,bot], chunked=True,
        fetch_automod_rules=AsyncMock(return_value=[]),
    )
    return guild


class AuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_excludes_human_details_and_topics(self):
        guild=fixture()
        report=await audit.build_server_audit(guild)
        self.assertEqual(report["roles"][0]["id"],"31")
        self.assertIn("manage_messages", report["roles"][0]["permissions"]["enabled"])
        self.assertEqual(report["channels"][0]["role_overwrites"][0]["role_id"],"31")
        self.assertEqual(report["channels"][0]["member_overwrite_count"],1)
        self.assertEqual(report["bots"][0]["name"],"EDITH")
        serialized=json.dumps(report)
        self.assertNotIn("9999",serialized)
        self.assertNotIn("human-private-name",serialized)
        self.assertNotIn("PRIVATE TOPIC",serialized)
        guild.fetch_automod_rules.assert_awaited_once()

    async def test_missing_automod_permission_still_exports(self):
        guild=fixture()
        guild.fetch_automod_rules.side_effect=discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "denied"
        )
        report=await audit.build_server_audit(guild)
        self.assertFalse(report["automod"]["available"])
        self.assertEqual(len(report["roles"]),1)

    def ctx(self, admin=True, slash=False, guild=True):
        author=SimpleNamespace(guild_permissions=SimpleNamespace(administrator=admin),
                               send=AsyncMock())
        return SimpleNamespace(guild=fixture() if guild else None, author=author,
                               interaction=object() if slash else None, send=AsyncMock(), defer=AsyncMock())

    async def invoke(self, ctx):
        cog=audit.ServerAudit(None)
        await cog.serveraudit.callback(cog,ctx)

    async def test_non_admin_cannot_export(self):
        ctx=self.ctx(admin=False)
        with patch.object(audit,"build_server_audit",new=AsyncMock()) as build:
            await self.invoke(ctx)
            build.assert_not_awaited()
        ctx.author.send.assert_not_awaited()

    async def test_dm_context_cannot_export(self):
        ctx=self.ctx(guild=False)
        with patch.object(audit,"build_server_audit",new=AsyncMock()) as build:
            await self.invoke(ctx)
            build.assert_not_awaited()

    async def test_prefix_private_dm_only(self):
        ctx=self.ctx()
        payload={}
        async def deliver(caption, *, file):
            payload.update(json.load(file.fp))
        ctx.author.send.side_effect=deliver
        await self.invoke(ctx)
        self.assertEqual(payload["server"]["id"],"123")
        ctx.author.send.assert_awaited_once()
        self.assertNotIn("file",ctx.send.await_args.kwargs)

    async def test_slash_private_ephemeral_only(self):
        ctx=self.ctx(slash=True)
        await self.invoke(ctx)
        ctx.defer.assert_awaited_once_with(ephemeral=True)
        ctx.author.send.assert_not_awaited()
        self.assertTrue(ctx.send.await_args.kwargs["ephemeral"])
        self.assertIn("file",ctx.send.await_args.kwargs)

    async def test_dm_failure_never_uploads_publicly(self):
        ctx=self.ctx()
        ctx.author.send.side_effect=discord.Forbidden(
            SimpleNamespace(status=403,reason="Forbidden"),"DMs blocked")
        await self.invoke(ctx)
        self.assertNotIn("file",ctx.send.await_args.kwargs)
        self.assertIn("/serveraudit",ctx.send.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
