import struct
import inspect
import davey
from importlib.metadata import version
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock, patch
import discord
from cogs.music import DiagnosticTone, MeteredPCM, voice_blocker, wait_voice_encryption, Music, Song, stream_needs_refresh, extract_track, lookup_track, music_directory_links, MusicSearchModal, MusicPanelContext, catalog_recommendation, close_reply_view, find_uploaded_song
from urllib.parse import urlparse, parse_qs, unquote
import asyncio
import time

class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_control_panel_persistent_and_modal_buttons_do_not_fetch_audio(self):
        cog = Music(MagicMock())
        self.assertTrue(cog.control_view.is_persistent())
        self.assertEqual(len(cog.control_view.children), 11)
        self.assertEqual(len({b.custom_id for b in cog.control_view.children}), 11)
        cog.panel_allowed = AsyncMock(return_value=True)
        interaction = MagicMock()
        interaction.response.send_modal = AsyncMock()
        with patch("cogs.music.lookup_track", new=AsyncMock()) as lookup:
            for action in ("play", "find", "directories"):
                await cog.panel_action(interaction, action)
                modal = interaction.response.send_modal.await_args.args[0]
                self.assertIsInstance(modal, MusicSearchModal)
                self.assertEqual(modal.directory, action == "directories")
                self.assertEqual(modal.library, action == "find")
            lookup.assert_not_awaited()

    async def test_idle_controls_never_delete_permanent_panel(self):
        cog = Music(MagicMock())
        cog.panel_allowed = AsyncMock(return_value=True)
        interaction = MagicMock()
        interaction.guild.id = 77
        interaction.guild.voice_client = None
        interaction.response.send_message = AsyncMock()
        interaction.response.is_done.return_value = False
        interaction.message.delete = AsyncMock()
        await cog.panel_action(interaction, "stop")
        interaction.response.send_message.assert_awaited_once()
        interaction.message.delete.assert_not_awaited()
        self.assertEqual(cog.states, {})

    async def test_panel_requires_same_voice_channel_for_playback(self):
        cog = Music(MagicMock())
        guild = MagicMock(spec=discord.Guild)
        guild.id = 777
        channel = MagicMock(spec=discord.VoiceChannel)
        channel.id = 123
        channel.permissions_for.return_value = discord.Permissions(view_channel=True)
        user = MagicMock(spec=discord.Member)
        user.guild = guild
        user.bot = user.pending = False
        user.voice = SimpleNamespace(channel=object())
        guild.voice_client = None
        user.id = 10
        interaction = SimpleNamespace(guild=guild, user=user, channel=channel,
                                      response=SimpleNamespace(send_message=AsyncMock(), is_done=lambda:False))
        self.assertFalse(await cog.panel_allowed(interaction, voice=True))
        self.assertTrue(await cog.panel_allowed(interaction, voice=False))
        user.voice.channel = channel
        self.assertTrue(await cog.panel_allowed(interaction, voice=True))

    def test_music_directory_encodes_queries_and_uses_official_hosts(self):
        query = "Artist & track #1 / original"
        links = music_directory_links(query)
        self.assertEqual(set(links), {"YouTube", "YouTube Music", "Spotify", "Apple Music", "SoundCloud", "Bandcamp", "Deezer", "MusicBrainz"})
        self.assertEqual({urlparse(url).netloc for url in links.values()},
                         {"www.youtube.com", "music.youtube.com", "open.spotify.com", "music.apple.com",
                          "soundcloud.com", "bandcamp.com", "www.deezer.com", "musicbrainz.org"})
        self.assertEqual(parse_qs(urlparse(links["YouTube"]).query)["search_query"], [query + " official audio"])
        self.assertEqual(unquote(urlparse(links["Spotify"]).path.removeprefix("/search/")), query)
        self.assertTrue(all(url.startswith("https://") and len(url) <= 512 for url in links.values()))
        with self.assertRaises(ValueError):
            music_directory_links("  ")
        with self.assertRaises(ValueError):
            music_directory_links("🎵" * 100)

    async def test_music_search_sends_compact_link_only_panel(self):
        cog = Music(MagicMock())
        ctx = MagicMock()
        ctx.send = AsyncMock()
        ctx.defer = AsyncMock()
        ctx.interaction = None
        with patch("cogs.music.lookup_track", new=AsyncMock()) as lookup, patch(
                "cogs.music.fetch_catalog_metadata", new=AsyncMock(return_value=None)) as catalog:
            await cog.music_search.callback(cog, ctx, query="Artist track")
            lookup.assert_not_awaited()
            catalog.assert_awaited_once_with("Artist track")
        args = ctx.send.await_args.kwargs
        self.assertTrue(args["ephemeral"])
        self.assertEqual(len(args["view"].children), 1)
        self.assertTrue(all(item.style is discord.ButtonStyle.link for item in args["view"].children))
        self.assertIn("does not queue audio", args["embed"].description)
        self.assertEqual(args["view"].children[0].label, "Open YouTube Music")

    def test_catalog_prefers_original_and_rejects_untrusted_links(self):
        def track(title, artist, url="https://music.apple.com/us/album/test"):
            return {"kind": "song", "trackName": title, "artistName": artist, "trackViewUrl": url,
                    "previewUrl": "https://example.invalid/never-use"}
        rows = [track("Test Track (Slowed)", "Artist"), track("Test Track", "Wrong"),
                track("Test Track", "Artist", "https://music.apple.com.example.invalid/test"),
                track("Test Track", "Artist")]
        match = catalog_recommendation("Test Track Artist", rows)
        self.assertEqual(match, {"title": "Test Track", "artist": "Artist",
                                  "url": "https://music.apple.com/us/album/test"})
        self.assertIsNone(catalog_recommendation("Test Track Artist", rows[:3]))
        self.assertEqual(catalog_recommendation("Test Track Slowed Artist", rows)["title"], "Test Track (Slowed)")

    async def test_automatic_recommendation_cache_and_explicit_provider(self):
        cog=Music(MagicMock())
        recommendation={"title":"Test","artist":"Artist","url":"https://music.apple.com/us/album/test"}
        with patch("cogs.music.fetch_catalog_metadata", new=AsyncMock(return_value=recommendation)) as fetch:
            first=await cog.smart_directory("Test Artist",guild_id=1)
            second=await cog.smart_directory("Test Artist",guild_id=1)
            explicit=await cog.smart_directory("Test Artist",provider="Spotify",guild_id=1)
            self.assertEqual(fetch.await_count,1)
            self.assertEqual(first["view"].children[0].url,recommendation["url"])
            self.assertEqual(second["view"].children[0].url,recommendation["url"])
            self.assertEqual(explicit["view"].children[0].label,"Open Spotify")
            other=await cog.smart_directory("Test Artist",guild_id=2)
            self.assertEqual(other["view"].children[0].label,"Open YouTube Music")
        modal=MusicSearchModal(cog,directory=True)
        self.assertFalse(modal.provider.required)
        self.assertEqual(modal.provider.min_values,0)

    async def test_close_clears_only_requesters_ephemeral_reply(self):
        view=close_reply_view(7)
        interaction=SimpleNamespace(user=SimpleNamespace(id=7),
            message=SimpleNamespace(flags=SimpleNamespace(ephemeral=True)),
            response=SimpleNamespace(edit_message=AsyncMock(),send_message=AsyncMock()),
            delete_original_response=AsyncMock())
        await view.children[0].callback(interaction)
        interaction.response.edit_message.assert_awaited_once_with(content="Closed.",embeds=[],view=None)
        interaction.delete_original_response.assert_awaited_once()
        interaction.user.id=8
        await view.children[0].callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertEqual(interaction.delete_original_response.await_count,1)

    async def test_find_uploaded_song_uses_only_matching_audio_attachments(self):
        requester=object()
        def attachment(filename, aid, url="https://cdn.discordapp.com/attachments/1/2/test.mp3"):
            return SimpleNamespace(filename=filename,id=aid,url=url,size=1000)
        message=SimpleNamespace(author=SimpleNamespace(bot=False),id=9,jump_url="https://discord.com/channels/7/1/9",
            attachments=[attachment("Test Song Slowed.mp3",1),attachment("Test Song.mp3",2,"https://example.invalid/attachments/1/2/test.mp3"),attachment("Test Song.mp3",3)])
        async def history(**kwargs):
            yield message
        channel=SimpleNamespace(id=1,history=history,permissions_for=lambda _:discord.Permissions(read_message_history=True))
        song=await find_uploaded_song(channel,requester,"Test Song")
        self.assertEqual(song.title,"Test Song")
        self.assertEqual(song.attachment_ref,(1,9,3))
        self.assertIsNone(await find_uploaded_song(channel,requester,"Unknown"))

    async def test_find_play_queues_upload_without_external_extraction(self):
        cog=Music(MagicMock())
        interaction=MagicMock()
        interaction.response.defer=AsyncMock()
        interaction.response.is_done.return_value=True
        interaction.followup.send=AsyncMock()
        song=Song({"title":"Test","attachment_ref":(1,2,3)},interaction.user)
        state=SimpleNamespace(queue=[])
        cog.get_music_state=MagicMock(return_value=state)
        cog.ensure_voice_connection=AsyncMock(return_value=object())
        with patch("cogs.music.find_uploaded_song",new=AsyncMock(return_value=song)), patch("cogs.music.lookup_track",new=AsyncMock()) as lookup:
            await cog.play_uploaded(interaction,"Test")
            lookup.assert_not_awaited()
        self.assertEqual(state.queue,[song])
        self.assertIn("Queued",interaction.followup.send.await_args.args[0])

    async def test_search_cache_is_guild_isolated_and_preserves_requester_and_age(self):
        cog = Music(SimpleNamespace(loop=asyncio.get_running_loop()))
        first, second = object(), object()
        with patch("cogs.music.lookup_track", new=AsyncMock(return_value={"title": "Test", "url": "https://example.invalid/manifest"})) as lookup:
            a = await cog.resolve_song(1, "Test Track", first)
            b = await cog.resolve_song(1, "test track", second)
            self.assertEqual(lookup.await_count, 1)
            self.assertIs(b.requester, second)
            self.assertIsNot(a, b)
            self.assertEqual(a.extracted_at, b.extracted_at)
            await cog.resolve_song(2, "test track", second)
            self.assertEqual(lookup.await_count, 2)
            data, age, _ = cog.search_cache[(1, "test track")]
            cog.search_cache[(1, "test track")] = (data, age, time.monotonic()-1)
            await cog.resolve_song(1, "test track", second)
            self.assertEqual(lookup.await_count, 3)
            await cog.resolve_song(1, "https://example.invalid/private", first)
            await cog.resolve_song(1, "https://example.invalid/private", second)
            self.assertEqual(lookup.await_count, 5)
            lookup.assert_any_await("scsearch1:Test Track", cog.bot.loop)

    def test_manifest_and_stale_streams_are_refreshed(self):
        song = Song({"url": "https://example.invalid/manifest"}, object())
        self.assertTrue(stream_needs_refresh(song))
        song.stream_url = "https://example.invalid/audio"
        self.assertFalse(stream_needs_refresh(song))
        song.extracted_at -= 601
        self.assertTrue(stream_needs_refresh(song))
        song.extracted_at = time.time()
        song.stream_url = ""
        self.assertTrue(stream_needs_refresh(song))

    def test_meter_checks_every_frame_until_non_silent(self):
        source = MagicMock()
        silence = b"\x00" * 3840
        audible = struct.pack("<1920h", *([10] * 1920))
        source.read.side_effect = [silence] * 101 + [audible]
        meter = MeteredPCM(source)
        for _ in range(101):
            meter.read()
        self.assertEqual(meter.peak, 0)
        meter.read()
        self.assertEqual(meter.peak, 10)

    def test_extract_single_result_and_never_downloads(self):
        with patch("cogs.music.yt_dlp.YoutubeDL") as factory:
            extractor = factory.return_value.__enter__.return_value
            extractor.extract_info.return_value = {"entries": [None, {"url": "https://example.invalid/test"}]}
            self.assertEqual(extract_track("scsearch1:Test")["url"], "https://example.invalid/test")
            extractor.extract_info.assert_called_once_with("scsearch1:Test", download=False)
            extractor.extract_info.return_value = {"entries": []}
            with self.assertRaises(ValueError):
                extract_track("scsearch1:missing")

    async def test_lookup_has_deadline(self):
        with patch("cogs.music.SEARCH_TIMEOUT", 0.001), patch("cogs.music.extract_track", side_effect=lambda _: time.sleep(0.05)):
            with self.assertRaises(asyncio.TimeoutError):
                await lookup_track("test")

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
