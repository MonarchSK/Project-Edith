import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from PIL import Image
from core.member_hud import render_hud, hud_message, SIZE, RANK_SIZE, render_rank_hud
from core.presentation import member_embed, make_embed


def sample_avatar():
    buf = io.BytesIO()
    Image.new("RGB", (128, 128), "#4962A1").save(buf, format="PNG")
    return buf.getvalue()


class MemberHudTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        asset = discord.Asset(None, url="https://cdn.discordapp.com/avatars/42/example.png",
                              key="example", animated=False)
        member = SimpleNamespace(display_name="Member", display_avatar=asset)
        channel = SimpleNamespace(guild=SimpleNamespace(me=object()),
                                  permissions_for=lambda _: SimpleNamespace(attach_files=True))
        return member, channel

    def test_graphics_and_identity(self):
        member, _ = self.fixture()
        for module in ("PROGRESSION", "DISBOARD", "BIRTHDAY"):
            with Image.open(render_hud(sample_avatar(), module=module, name=member.display_name,
                                      headline="LEVEL 25", metrics=(("XP", "1,234"),), progress=.7)) as card:
                self.assertEqual(card.size, SIZE)
                self.assertEqual(card.format, "PNG")
        embed = member_embed("Rank profile", member, section="Leveling")
        self.assertIn("Member", embed.author.name)
        self.assertEqual(embed.thumbnail.url, member.display_avatar.url)
        self.assertIsNone(make_embed("Anonymous confession").author.name)
        self.assertIsNone(member_embed("Unknown bumper", None, section="DISBOARD").thumbnail.url)

    async def test_attachment_and_fallback(self):
        member, channel = self.fixture()
        def embed():
            return member_embed("Rank", member, section="Leveling")
        with patch.object(discord.Asset, "read", new=AsyncMock(return_value=sample_avatar())):
            payload = await hud_message(embed(), member, channel, module="PROGRESSION", headline="LEVEL 25")
            self.assertEqual(payload["file"].filename, "edith-hud.png")
            self.assertEqual(payload["embed"].image.url, "attachment://edith-hud.png")
            self.assertFalse(payload["embed"].thumbnail.url)
            payload["file"].close()
        with patch.object(discord.Asset, "read", new=AsyncMock(side_effect=OSError("CDN unavailable"))):
            payload = await hud_message(embed(), member, channel, module="PROGRESSION", headline="LEVEL 25")
            self.assertNotIn("file", payload)
            self.assertTrue(payload["embed"].thumbnail.url)
        channel.permissions_for = lambda _: SimpleNamespace(attach_files=False)
        with patch.object(discord.Asset, "read", new=AsyncMock()) as read:
            self.assertNotIn("file", await hud_message(embed(), member, channel, module="PROGRESSION", headline="LEVEL 25"))
            read.assert_not_awaited()


    async def test_landscape_rank_has_no_duplicate_vertical_summary(self):
        member, channel = self.fixture()
        details = dict(rank=2,total=1236,level=50,maximum=100,xp=0,needed=15100,
            messages=938,voice_minutes=153,multiplier="1.0x",next_role="LVL 60 · Nova",progress=0.0)
        with Image.open(render_rank_hud(sample_avatar(),name=member.display_name,**details)) as im:
            self.assertEqual(im.size,RANK_SIZE)
        from cogs.leveling import Leveling
        cog=Leveling.__new__(Leveling)
        def make_readout():
            embed=member_embed("Rank profile",member,"Full compact fallback",section="Leveling")
            embed.add_field(name="Rank",value="2")
            return embed,details
        cog._rank_readout=AsyncMock(side_effect=lambda _:make_readout())
        with patch.object(discord.Asset,"read",new=AsyncMock(return_value=sample_avatar())):
            payload=await cog.rank_message(member,channel)
            self.assertFalse(payload["embed"].fields)
            self.assertIsNone(payload["embed"].description)
            self.assertIsNone(payload["embed"].title)
            self.assertIn("voice time 153 minutes",payload["file"].description)
            self.assertIn("server rank 2 of 1236",payload["file"].description)
            payload["file"].close()
        with patch.object(discord.Asset,"read",new=AsyncMock(side_effect=OSError("CDN"))):
            payload=await cog.rank_message(member,channel)
            self.assertNotIn("file",payload)
            self.assertEqual(payload["embed"].description,"Full compact fallback")
