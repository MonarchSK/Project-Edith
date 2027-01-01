import struct
import inspect
import davey
from importlib.metadata import version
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

    async def test_musicchannel_copies_stage_as_regular_voice_without_mutating_source(self):
        guild=MagicMock(spec=discord.Guild)
        guild.id=123
        guild.me=MagicMock(spec=discord.Member)
        source=MagicMock(spec=discord.StageChannel)
        source.guild=guild
        source.id=77
        source.name="🎵・Edith Music (Beta)"
        source.category_id=88
        source.category=object()
        source.overwrites={object(): discord.PermissionOverwrite(view_channel=False)}
        source.bitrate=96000
        source.nsfw=False
        source.user_limit=0
        source.permissions_for.return_value=discord.Permissions(view_channel=True,connect=True,speak=True)
        guild.channels=[source]
        created=MagicMock(spec=discord.VoiceChannel)
        created.id=99
        created.mention="<#99>"
        created.permissions_for.return_value=discord.Permissions(connect=True,speak=True)
        guild.create_voice_channel=AsyncMock(return_value=created)
        ctx=MagicMock()
        ctx.guild=guild
        ctx.author.id=5
        ctx.defer=AsyncMock()
        ctx.send=AsyncMock()
        cog=Music(MagicMock())
        await cog.music_channel.callback(cog,ctx)
        guild.create_voice_channel.assert_awaited_once()
        args=guild.create_voice_channel.await_args
        self.assertEqual(args.args,("🎵・Edith Music",))
        self.assertIs(args.kwargs["category"],source.category)
        self.assertEqual(args.kwargs["overwrites"],source.overwrites)
        self.assertEqual(args.kwargs["bitrate"],96000)
        self.assertIsNone(args.kwargs["rtc_region"])
        source.edit.assert_not_called()
        source.delete.assert_not_called()
        # Same-name duplicate is never cloned or modified.
        created.name="🎵・Edith Music"
        created.category_id=source.category_id
        guild.channels.append(created)
        await cog.music_channel.callback(cog,ctx)
        guild.create_voice_channel.assert_awaited_once()

    def test_davey_api_matches_discord_py_release(self):
        # 0.2 introduces a separate key-transition step absent from 2.7.1.
        self.assertEqual(version("discord.py"), "2.7.1")
        self.assertEqual(version("davey"), "0.1.7")
        self.assertEqual(list(inspect.signature(davey.DaveSession.process_welcome).parameters), ["self", "welcome"])
        self.assertEqual(list(inspect.signature(davey.DaveSession.process_commit).parameters), ["self", "commit"])
        self.assertGreaterEqual(davey.DAVE_PROTOCOL_VERSION, 1)
