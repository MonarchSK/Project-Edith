import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from core.database import initialize_database
from core.onboarding import accepted_for, membership_key, parse_registration, profile_for, register, safe_member_role
from cogs.welcome import Welcome
from core.onboarding_ui import OnboardingButton, RegistrationModal


class RegistrationTests(TestCase):
    def test_birthday_validation(self):
        self.assertEqual(parse_registration(" Alex ", "29/02", " Gaming "), ("Alex", (29, 2), "Gaming"))
        for value in ("", " ", "31/02", "00/05", "24/12/2000", "1/13", "invalid"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_registration("Alex", value, "Gaming")
        for name, reason in (("", "Gaming"), ("Alex", ""), ("x"*33, "Gaming"), ("Alex", "x"*301)):
            with self.assertRaises(ValueError):
                parse_registration(name, "25/12", reason)

    def test_guild_isolation_and_preserve_birthdays(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d)/"onboarding.db")
            initialize_database(path)
            with sqlite3.connect(path) as conn:
                conn.execute("INSERT INTO birthdays(guild_id,user_id,user_name,day,month) VALUES(?,?,?,?,?)",
                             (1, 42, "Original", 5, 9))
            self.assertEqual(register(path, 1, 42, "join1", "Alex", (1, 2), "Gaming"), (True, False))
            self.assertEqual(register(path, 2, 42, "join1", "Different", (3, 4), "Friends"), (True, True))
            self.assertEqual(register(path, 1, 42, "join1", "Replacement", (6, 7), "Changed"), (False, False))
            self.assertEqual(profile_for(path, 1, 42)["preferred_name"], "Alex")
            self.assertEqual(profile_for(path, 2, 42)["join_reason"], "Friends")
            initialize_database(path)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT guild_id,day,month FROM birthdays ORDER BY guild_id").fetchall(),
                                 [(1, 5, 9), (2, 3, 4)])
            self.assertEqual(register(path, 1, 42, "join2", "New", (5, 9), "Returning"), (True, False))
            self.assertEqual(profile_for(path, 1, 42)["joined_at"], "join2")

    def test_missing_or_invalid_birthday_cannot_create_registration(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d)/"onboarding.db")
            initialize_database(path)
            for birthday in (None, (), (31, 2), (5, 13)):
                with self.subTest(birthday=birthday), self.assertRaises(ValueError):
                    register(path, 1, 42, "join1", "Alex", birthday, "Gaming")
            self.assertIsNone(profile_for(path, 1, 42))
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM birthdays").fetchone()[0], 0)

    def test_role_permissions(self):
        guild = MagicMock(spec=discord.Guild)
        guild.id = 1
        guild.me.guild_permissions.manage_roles = True
        role = MagicMock(spec=discord.Role)
        role.guild = guild
        role.id = 50
        role.managed = False
        role.is_default.return_value = False
        role.__lt__.return_value = True
        role.permissions = discord.Permissions(view_channel=True, send_messages=True)
        channel = MagicMock()
        channel.id = 123
        channel.overwrites_for.return_value = discord.PermissionOverwrite()
        guild.channels = [channel]
        self.assertTrue(safe_member_role(role, guild))
        self.assertFalse(safe_member_role(role, guild, {"50": 3}))
        role.permissions = discord.Permissions(administrator=True)
        self.assertFalse(safe_member_role(role, guild))
        role.permissions = discord.Permissions(view_channel=True)
        channel.overwrites_for.return_value = discord.PermissionOverwrite(manage_messages=True)
        self.assertFalse(safe_member_role(role, guild))
        channel.overwrites_for.return_value = discord.PermissionOverwrite(view_channel=True)
        with patch("config.BACKUP_CHANNEL_ID", 123):
            self.assertFalse(safe_member_role(role, guild))


class DiscordFlowTests(IsolatedAsyncioTestCase):
    def member(self, pending=False):
        return SimpleNamespace(id=42, guild=SimpleNamespace(id=1), bot=False, pending=pending,
                               joined_at=datetime(2026, 12, 30, tzinfo=timezone.utc),
                               roles=[], add_roles=AsyncMock(), send=AsyncMock())

    async def test_modal_requires_birthday(self):
        modal = RegistrationModal(None, 1, 42)
        self.assertTrue(modal.birthday.required)

    async def test_required_join_only_sends_dm(self):
        member = self.member()
        cog = SimpleNamespace(onboarding_mode=AsyncMock(return_value="required"),
                              onboarding_embed=MagicMock(return_value=discord.Embed()))
        await Welcome.on_member_join(cog, member)
        member.send.assert_awaited_once()
        member.add_roles.assert_not_awaited()

    async def test_required_grant_needs_current_consent_and_screening(self):
        member = self.member(pending=True)
        role = SimpleNamespace(name="Member")
        cog = SimpleNamespace(onboarding_mode=AsyncMock(return_value="required"),
                              member_role=AsyncMock(return_value=role))
        profile = {"joined_at": membership_key(member), "rules_version": "1"}
        self.assertTrue(accepted_for(profile, member))
        await Welcome.grant_member(cog, member, profile)
        member.add_roles.assert_not_awaited()
        member.pending = False
        await Welcome.grant_member(cog, member, {"joined_at": "old", "rules_version": "1"})
        member.add_roles.assert_not_awaited()
        await Welcome.grant_member(cog, member, profile)
        member.add_roles.assert_awaited_once()

    async def test_button_cannot_be_used_by_other_user_or_guild(self):
        button = OnboardingButton(1, 42)
        response = SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock())
        for uid, gid in ((9, None), (42, 2)):
            interaction = SimpleNamespace(user=SimpleNamespace(id=uid), guild_id=gid, response=response)
            await button.callback(interaction)
        self.assertEqual(response.send_message.await_count, 2)
        response.send_modal.assert_not_awaited()
