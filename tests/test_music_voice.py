import struct
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock, patch
import discord
from cogs.music import DiagnosticTone, MeteredPCM, voice_blocker, wait_voice_encryption, Music

class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_tone_is_finite_non_silent_discord_pcm(self):
        tone = DiagnosticTone(frames=3)
        meter = MeteredPCM(tone)
        frames = [meter.read() for _ in range(3)]
        self.assertTrue(all(len(f)==3840 for f in frames))
        for frame in frames:
            samples=struct.unpack("<1920h",frame)
            self.assertTrue(any(samples))
            self.assertEqual(samples[::2],samples[1::2])
        self.assertEqual(meter.read(),b"")
        self.assertEqual(meter.frames,3)
        self.assertGreater(meter.peak,0)
        self.assertLessEqual(meter.peak,4200)
        meter.cleanup()

    def test_missing_speak_and_server_mute_are_reported(self):
        channel = MagicMock()
        member = SimpleNamespace(voice=None)
        guild = SimpleNamespace(me=member)
        channel.permissions_for.return_value=discord.Permissions(connect=True)
        self.assertIn("Speak",voice_blocker(guild,channel))
        channel.permissions_for.return_value=discord.Permissions(connect=True,speak=True)
        member.voice=SimpleNamespace(channel=channel,mute=True,self_mute=False,suppress=False)
        self.assertIn("muted",voice_blocker(guild,channel))
        member.voice.mute=False
        self.assertIsNone(voice_blocker(guild,channel))
        member.voice.suppress=True
        self.assertIn("suppressed",voice_blocker(guild,channel))

    async def test_negotiated_dave_must_be_ready(self):
        vc=SimpleNamespace(is_connected=lambda:True,_connection=SimpleNamespace(dave_protocol_version=1,can_encrypt=False))
        self.assertFalse(await wait_voice_encryption(vc,timeout=0))
        vc._connection.can_encrypt=True
        self.assertTrue(await wait_voice_encryption(vc,timeout=0))
        vc._connection.dave_protocol_version=0
        vc._connection.can_encrypt=False
        self.assertTrue(await wait_voice_encryption(vc,timeout=0))

    async def test_existing_play_commands_route_exact_diagnostic_query(self):
        cog=Music(MagicMock())
        cog.run_audio_test=AsyncMock()
        context=MagicMock()
        interaction=MagicMock()
        with patch("discord.ext.commands.Context.from_interaction",new=AsyncMock(return_value=context)) as convert:
            await cog.slash_play.callback(cog,interaction," TestAudio ")
            convert.assert_awaited_once_with(interaction)
        await cog.prefix_play.callback(cog,context,query="testaudio")
        self.assertEqual(cog.run_audio_test.await_count,2)
