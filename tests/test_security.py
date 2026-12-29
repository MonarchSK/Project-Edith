import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import discord
from core.security import allowed, safe_self_role, can_target
from cogs.automod import BurstDetector
from cogs.security_setup import channel_match
from cogs.tickets import generate_channel_transcript


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild=SimpleNamespace(id=100,owner_id=90,channels=[])
        self.guild.me=SimpleNamespace(top_role=100,guild_permissions=discord.Permissions(manage_roles=True))
        self.bot=SimpleNamespace(guild_settings=SimpleNamespace(get=AsyncMock(return_value={"10":1,"20":4})))

    def member(self,role_id,**perms):
        member=MagicMock(spec=discord.Member)
        member.guild=self.guild
        member.bot=False
        member.id=30
        member.roles=[SimpleNamespace(id=role_id)]
        member.guild_permissions=discord.Permissions(**perms)
        return member

    async def test_staff_rank_limits_native_permissions(self):
        trial=self.member(10,manage_messages=True,ban_members=True)
        self.assertTrue(await allowed(self.bot,trial,"warn"))
        self.assertFalse(await allowed(self.bot,trial,"ban"))
        authority=self.member(20,manage_messages=True)
        self.assertFalse(await allowed(self.bot,authority,"ban"))
        self.assertTrue(await allowed(self.bot,authority,"broadcast"))
        impostor=self.member(999,manage_messages=True)
        self.assertFalse(await allowed(self.bot,impostor,"warn"))
        self.assertFalse(await allowed(self.bot,authority,"broadcast",SimpleNamespace(guild=SimpleNamespace(id=101))))

    async def test_unconfigured_and_admin(self):
        self.bot.guild_settings.get.return_value=None
        self.assertTrue(await allowed(self.bot,self.member(999,manage_messages=True),"warn"))
        self.assertFalse(await allowed(self.bot,self.member(999),"warn"))
        self.assertTrue(await allowed(self.bot,self.member(999,administrator=True),"configure"))

    def test_unsafe_role_permissions_and_overwrites(self):
        role=MagicMock(spec=discord.Role)
        role.guild=self.guild
        role.is_default.return_value=False
        role.managed=False
        role.__lt__.return_value=True
        role.permissions=discord.Permissions.none()
        self.assertTrue(safe_self_role(role,self.guild))
        role.permissions=discord.Permissions(mention_everyone=True,create_instant_invite=True)
        self.assertFalse(safe_self_role(role,self.guild,True,[5]))
        role.permissions=discord.Permissions.none()
        channel=MagicMock()
        channel.id=5
        channel.overwrites_for.return_value=discord.PermissionOverwrite(view_channel=True)
        self.guild.channels=[channel]
        self.assertFalse(safe_self_role(role,self.guild))
        self.assertTrue(safe_self_role(role,self.guild,True,[5]))
        self.assertFalse(safe_self_role(role,self.guild,True,[6]))
        channel.overwrites_for.return_value=discord.PermissionOverwrite(manage_channels=True)
        self.assertFalse(safe_self_role(role,self.guild,True,[5]))

    def test_channel_name_mapping_is_exact_and_unambiguous(self):
        c=MagicMock(spec=discord.TextChannel)
        c.guild=self.guild
        c.name="👋・welcome"
        c.id=2
        self.guild.channels=[c]
        self.assertIs(channel_match(self.guild,"welcome","welcome"),c)
        d=MagicMock(spec=discord.TextChannel)
        d.guild=self.guild; d.name="welcome"; d.id=3
        self.guild.channels.append(d)
        self.assertIsNone(channel_match(self.guild,"welcome","welcome"))

    def test_burst_isolated_and_bounded(self):
        detector=BurstDetector(limit=2)
        for i in range(3):
            self.assertIsNone(detector.check((1,1),"same",i))
        self.assertIsNone(detector.check((2,1),"same",3))
        self.assertEqual(detector.check((1,1),"same",4),"Repeated messages")
        self.assertIsNone(detector.check((1,2),"same",5))
        self.assertEqual(len(detector.events),2)

    async def test_transcript_does_not_silently_truncate(self):
        from datetime import datetime,timezone
        channel=MagicMock(spec=discord.TextChannel)
        async def history(**kwargs):
            for _ in range(1001):
                yield SimpleNamespace(created_at=datetime.now(timezone.utc),author=SimpleNamespace(id=1),content="x",attachments=[],embeds=[])
        channel.history=history
        with self.assertRaises(ValueError):
            await generate_channel_transcript(channel)
