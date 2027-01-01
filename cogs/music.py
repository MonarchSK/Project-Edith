import os
import time
import stat
import shutil
import asyncio
import collections
from concurrent.futures import ThreadPoolExecutor
import random
import math
import struct
from importlib.metadata import version, PackageNotFoundError
import re
import json
from pathlib import PurePath
from urllib.parse import quote, urlencode, urlsplit
from typing import Optional, Union
from core.routing import dedicated_backup_guild, is_backup_channel
from core.presentation import styled_embed
import discord
from discord import app_commands
from discord.ext import commands
import yt_dlp
import imageio_ffmpeg
import aiohttp


def initialize_opus():
    if discord.opus.is_loaded():
        return True

    opus_candidates = [
        os.path.join(os.getcwd(), "lib", "libopus.so"),
        os.path.join(os.getcwd(), "libopus.so"),
        "libopus.so.0",
        "libopus.so",
        "/usr/lib/x86_64-linux-gnu/libopus.so.0",
        "/usr/lib/libopus.so.0",
        "/usr/local/lib/libopus.so"
    ]

    for path in opus_candidates:
        if os.path.exists(path) or not path.startswith("/"):
            try:
                discord.opus.load_opus(path)
                if discord.opus.is_loaded():
                    print(f"[VOICE INIT] Successfully loaded Opus library from: {path}")
                    return True
            except Exception:
                continue

    print("[VOICE WARNING] Could not bind Opus library. Audio transmission will fail.")
    return False


OPUS_INITIALIZED = initialize_opus()
try:
    print(f"[VOICE INIT] discord.py={discord.__version__} davey={version('davey')}")
except PackageNotFoundError:
    print("[VOICE WARNING] DAVE voice dependency is unavailable.")


def resolve_ffmpeg_binary() -> str:
    """Discovers and guarantees executable permissions on the static FFmpeg binary."""
    try:
        binary_path = imageio_ffmpeg.get_ffmpeg_exe()
        if os.path.exists(binary_path):
            current_perms = os.stat(binary_path).st_mode
            os.chmod(binary_path, current_perms | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            return binary_path
    except Exception as e:
        print(f"[FFMPEG DISCOVERY WARNING] imageio_ffmpeg path failed: {e}")

    candidates = [
        shutil.which("ffmpeg"),
        os.path.join(os.getcwd(), "bin", "ffmpeg"),
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg"
    ]
    for path in candidates:
        if path and os.path.exists(path):
            try:
                current_perms = os.stat(path).st_mode
                os.chmod(path, current_perms | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            except Exception:
                pass
            return path

    return "ffmpeg"


FFMPEG_EXECUTABLE = resolve_ffmpeg_binary()

YTDL_OPTIONS = {
    'format': 'bestaudio/best',
    'outtmpl': '%(extractor)s-%(id)s-%(title)s.%(ext)s',
    'restrictfilenames': True,
    'noplaylist': True,
    'nocheckcertificate': True,
    'ignoreerrors': False,
    'logtostderr': False,
    'quiet': True,
    'no_warnings': True,
    'default_search': 'scsearch1',
    'socket_timeout': 8,
    'retries': 1,
    'extractor_retries': 1,
    'source_address': '0.0.0.0',
    'http_headers': {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    }
}

FFMPEG_OPTIONS = {
    'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -nostdin',
    'options': '-vn',  # discord.py sets PCM format, channel count and sample rate
}


class DiagnosticTone(discord.AudioSource):
    """Four seconds of locally generated, moderate-volume test tone; no music/network."""
    def __init__(self, frames=200):
        self.frame_count = 0
        self.total_frames = frames

    def read(self):
        if self.frame_count >= self.total_frames:
            return b""
        start = self.frame_count * 960
        self.frame_count += 1
        # 48 kHz stereo signed 16-bit PCM, one 20 ms Discord audio frame.
        samples = []
        for index in range(960):
            at = start + index
            envelope = min(1.0, at / 480, (self.total_frames * 960 - at) / 480)
            value = int(4200 * envelope * math.sin(2 * math.pi * 440 * at / 48000))
            samples.extend((value, value))
        return struct.pack("<1920h", *samples)


class MeteredPCM(discord.AudioSource):
    """Count PCM frames and sample their peak; never log or retain audio data."""
    def __init__(self, source):
        self.source = source
        self.frames = 0
        self.peak = 0

    def read(self):
        data = self.source.read()
        if data:
            self.frames += 1
            # Meter the first few seconds and thereafter one frame per second.
            if self.peak == 0 or self.frames <= 100 or self.frames % 50 == 0:
                self.peak = max(self.peak, max((abs(v[0]) for v in struct.iter_unpack("<h", data)), default=0))
        return data

    def cleanup(self):
        self.source.cleanup()

    def is_opus(self):
        return False


def voice_blocker(guild, channel):
    me = guild.me
    if me is None:
        return "EDITH's server voice state is unavailable."
    permissions = channel.permissions_for(me)
    if not permissions.connect or not permissions.speak:
        return "EDITH needs Connect and Speak permissions in this voice channel."
    voice = me.voice
    if voice and voice.channel == channel:
        if voice.mute or voice.self_mute:
            return "EDITH is muted. Unmute the bot in the voice channel."
        if voice.suppress:
            return "EDITH is suppressed on this stage. Make it a speaker."
    return None


def voice_encryption_status(vc):
    """Optional discord.py 2.7 DAVE diagnostics; never read or log key material."""
    connection = getattr(vc, "_connection", None)
    version = getattr(connection, "dave_protocol_version", None)
    ready = getattr(connection, "can_encrypt", None)
    return version, ready


async def wait_voice_encryption(vc, timeout=8.0):
    """If DAVE was negotiated, do not start audio before encryption is ready."""
    deadline = asyncio.get_running_loop().time() + timeout
    while vc.is_connected():
        version, ready = voice_encryption_status(vc)
        if not isinstance(version, int) or version == 0 or ready:
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.25)
    return False


SEARCH_TIMEOUT = 25.0
SEARCH_CACHE_TTL = 60.0
SEARCH_CACHE_LIMIT = 128
STREAM_MAX_AGE = 600.0
SEARCH_EXECUTOR = ThreadPoolExecutor(max_workers=3, thread_name_prefix="edith-search")


def music_directory_links(query):
    """Official discovery links only; do not request or extract provider audio."""
    query = " ".join(query.split())
    if not query:
        raise ValueError("Enter a song title and artist.")
    encoded = quote(query, safe="")
    if len(encoded) > 350:
        raise ValueError("Search is too long. Enter a shorter title and artist.")
    return {
        "YouTube": "https://www.youtube.com/results?" + urlencode({"search_query": query + " official audio"}),
        "YouTube Music": "https://music.youtube.com/search?" + urlencode({"q": query}),
        "Spotify": "https://open.spotify.com/search/" + encoded,
        "Apple Music": "https://music.apple.com/us/search?" + urlencode({"term": query}),
        "SoundCloud": "https://soundcloud.com/search/sounds?" + urlencode({"q": query}),
        "Bandcamp": "https://bandcamp.com/search?" + urlencode({"q": query}),
        "Deezer": "https://www.deezer.com/search/" + encoded,
        "MusicBrainz": "https://musicbrainz.org/search?" + urlencode({"query": query, "type": "recording", "method": "indexed"}),
    }


DIRECTORY_PROVIDERS = ("Auto", "YouTube", "YouTube Music", "Spotify", "Apple Music",
                       "SoundCloud", "Bandcamp", "Deezer", "MusicBrainz")
VERSION_WORDS = {"slowed", "sped", "speedup", "reverb", "nightcore", "remix",
                 "karaoke", "instrumental", "cover", "live"}


def catalog_recommendation(query, results):
    """Rank metadata matches without fetching previews or audio."""
    def words(s):
        return set(re.findall(r"\w+", s.casefold()))
    requested = words(query)
    if not requested:
        return None
    candidates = []
    for item in results:
        if not isinstance(item, dict) or item.get("kind") != "song":
            continue
        title, artist, url = (item.get(k) for k in ("trackName", "artistName", "trackViewUrl"))
        if not all(isinstance(v, str) and v for v in (title, artist, url)) or len(url) > 512:
            continue
        try:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc not in ("music.apple.com", "itunes.apple.com"):
                continue
        except ValueError:
            continue
        title_words, artist_words = words(title), words(artist)
        if (title_words & VERSION_WORDS) - requested:
            continue
        coverage = len(requested & (title_words | artist_words)) / len(requested)
        if coverage < 0.8 or not requested & title_words:
            continue
        score = (coverage, len(requested & artist_words), len(requested & title_words),
                 -len(title_words - requested))
        candidates.append((score, {"title": title[:120], "artist": artist[:120], "url": url}))
    return max(candidates, key=lambda candidate: candidate[0])[1] if candidates else None


async def fetch_catalog_metadata(query):
    """A bounded request to Apple's public search metadata API; no media requests."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
        async with session.get("https://itunes.apple.com/search",
            params={"term": query, "media": "music", "entity": "song", "limit": 12, "country": "US"},
            allow_redirects=False) as response:
            response.raise_for_status()
            chunks = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                chunks.extend(chunk)
                if len(chunks) > 262144:
                    raise ValueError("Catalog response too large")
            data = json.loads(chunks)
            results = data.get("results", []) if isinstance(data, dict) else []
            return catalog_recommendation(query, results if isinstance(results, list) else [])


def extract_track(query):
    """Resolve a single result without downloading media."""
    with yt_dlp.YoutubeDL(dict(YTDL_OPTIONS)) as ydl:
        data = ydl.extract_info(query, download=False)
        if data and 'entries' in data:
            data = next((entry for entry in (data['entries'] or []) if entry), None)
    if not data or not data.get('url'):
        raise ValueError("No playable audio track could be located.")
    return data


async def lookup_track(query, loop=None):
    loop = loop or asyncio.get_running_loop()
    return await asyncio.wait_for(
        loop.run_in_executor(SEARCH_EXECUTOR, extract_track, query), timeout=SEARCH_TIMEOUT
    )


def stream_needs_refresh(song):
    # Manifest streams need a fresh resolution at playback time, even
    # if the search just completed. Keep the known-working voice path.
    return not song.stream_url or "manifest" in song.stream_url or time.time() - song.extracted_at > STREAM_MAX_AGE


class Song:
    def __init__(self, data: dict, requester: discord.Member):
        self.data = data
        self.requester = requester
        self.title = data.get('title', 'Unknown Track')
        self.webpage_url = data.get('webpage_url', '')
        self.stream_url = data.get('url', '')
        self.duration = data.get('duration', 0)
        self.thumbnail = data.get('thumbnail', None)
        self.uploader = data.get('uploader', 'SoundCloud / Artist')
        self.extracted_at = time.time()
        self.attachment_ref = data.get("attachment_ref")

    @classmethod
    async def from_query(cls, query: str, requester: discord.Member, loop=None):
        query = query.strip()
        if not query:
            raise ValueError("Enter a track title or URL.")
        search_query = query if query.startswith(("http://", "https://")) else f"scsearch1:{query}"
        data = await lookup_track(search_query, loop)
        return cls(data, requester)

    def format_duration(self) -> str:
        if not self.duration:
            return "Audio file" if self.attachment_ref else "🔴 Live / Stream"
        mins, secs = divmod(int(self.duration), 60)
        hours, mins = divmod(mins, 60)
        if hours > 0:
            return f"{hours:d}:{mins:02d}:{secs:02d}"
        return f"{mins:d}:{secs:02d}"


class MusicPlayerControllerView(discord.ui.View):
    def __init__(self, guild_music_state=None):
        super().__init__(timeout=None)
        self.state = guild_music_state

    def _resolve_state(self, interaction: discord.Interaction):
        if self.state:
            return self.state
        music_cog = interaction.client.get_cog("Music")
        if music_cog:
            return music_cog.get_music_state(interaction.guild)
        return None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        vc = interaction.guild.voice_client if interaction.guild else None
        if not vc or not vc.is_connected():
            try:
                await interaction.message.delete()
            except Exception:
                pass
            await music_reply(interaction, "⏹️ This audio session has ended.", ephemeral=True)
            return False

        if interaction.user.guild_permissions.administrator:
            return True

        if not interaction.user.voice or interaction.user.voice.channel != vc.channel:
            await music_reply(interaction, 
                f"⛔ You must be in {vc.channel.mention} to use the player controls.",
                ephemeral=True
            )
            return False
        return True

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, custom_id="btn_music_prev")
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self._resolve_state(interaction)
        if not state or not state.history:
            await music_reply(interaction, "❌ No previously played track in history.", ephemeral=True)
            return

        prev_song = state.history.pop()
        if state.current_song:
            state.queue.appendleft(state.current_song)
        state.queue.appendleft(prev_song)
        if state.voice_client:
            state.voice_client.stop()
        await music_reply(interaction, "⏮️ Returning to previous track.", ephemeral=True)

    @discord.ui.button(emoji="⏯️", style=discord.ButtonStyle.primary, custom_id="btn_music_pause_resume")
    async def btn_pause_resume(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self._resolve_state(interaction)
        if not state or not state.voice_client:
            await music_reply(interaction, "❌ Bot is not connected to a voice channel.", ephemeral=True)
            return

        vc = state.voice_client
        if vc.is_playing():
            vc.pause()
            await music_reply(interaction, "⏸️ Playback paused.", ephemeral=True)
        elif vc.is_paused():
            vc.resume()
            await music_reply(interaction, "▶️ Playback resumed.", ephemeral=True)
        else:
            await music_reply(interaction, "❌ Nothing is currently playing.", ephemeral=True)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="btn_music_skip")
    async def btn_skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self._resolve_state(interaction)
        if not state or not state.voice_client or not (state.voice_client.is_playing() or state.voice_client.is_paused()):
            await music_reply(interaction, "❌ Nothing to skip.", ephemeral=True)
            return

        state.voice_client.stop()
        await music_reply(interaction, "⏭️ Skipped current track.", ephemeral=True)

    @discord.ui.button(emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="btn_music_shuffle")
    async def btn_shuffle(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self._resolve_state(interaction)
        if not state or len(state.queue) < 2:
            await music_reply(interaction, "❌ Need at least 2 tracks in queue to shuffle.", ephemeral=True)
            return

        queue_list = list(state.queue)
        random.shuffle(queue_list)
        state.queue = collections.deque(queue_list)
        await state.update_controller_ui()
        await music_reply(interaction, "🔀 Queue shuffled randomly.", ephemeral=True)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="btn_music_stop")
    async def btn_stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self._resolve_state(interaction)
        if state:
            state.queue.clear()
            if state.voice_client:
                await state.voice_client.disconnect()
            if state.current_message:
                try:
                    await state.current_message.delete()
                except Exception:
                    pass
        await music_reply(interaction, "⏹️ Playback stopped and disconnected.", ephemeral=True)


def close_reply_view(owner_id, view=None):
    """A private reply can be cleared without affecting the permanent panel."""
    view = view or discord.ui.View(timeout=840)
    view.timeout = 840
    button = discord.ui.Button(label="Close", style=discord.ButtonStyle.secondary, emoji="✖️")
    async def close(interaction):
        if (interaction.user.id != owner_id or not interaction.message
                or not interaction.message.flags.ephemeral):
            return await interaction.response.send_message("Only the requester can close this private reply.", ephemeral=True)
        await interaction.response.edit_message(content="Closed.", embeds=[], view=None)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass  # The reply has already been cleared; client deletion may be unavailable.
    button.callback = close
    view.add_item(button)
    return view


async def music_reply(interaction, content=None, **kwargs):
    kwargs["ephemeral"] = True
    kwargs["view"] = close_reply_view(interaction.user.id, kwargs.get("view"))
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
    if interaction.response.is_done():
        return await interaction.followup.send(content, **kwargs)
    return await interaction.response.send_message(content, **kwargs)


AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".opus", ".flac", ".m4a", ".aac"}


def uploaded_audio(attachment):
    """Accept only Discord-hosted audio attachments from actual messages."""
    try:
        parsed = urlsplit(attachment.url)
        return (parsed.scheme == "https" and parsed.netloc in ("cdn.discordapp.com", "media.discordapp.net")
                and parsed.path.startswith("/attachments/")
                and PurePath(attachment.filename).suffix.lower() in AUDIO_EXTENSIONS
                and 0 < attachment.size <= 25 * 1024 * 1024)
    except (AttributeError, ValueError, TypeError):
        return False


async def find_uploaded_song(channel, requester, query):
    """Search only recent uploads in the invoking music chat, not other channels."""
    words = set(re.findall(r"\w+", query.casefold()))
    if not words:
        raise ValueError("Enter the title of an uploaded audio file.")
    if not channel.permissions_for(requester).read_message_history:
        raise ValueError("You need access to the music chat history.")
    matches = []
    async for message in channel.history(limit=100):
        if message.author.bot:
            continue
        for attachment in message.attachments:
            if not uploaded_audio(attachment):
                continue
            title = PurePath(attachment.filename).stem
            tokens = set(re.findall(r"\w+", title.casefold().replace("_", " ")))
            if not words.issubset(tokens) or ((tokens & VERSION_WORDS) - words):
                continue
            matches.append((len(tokens - words), message, attachment, title))
    if not matches:
        return None
    _, message, attachment, title = min(matches, key=lambda item: item[0])
    return Song({"title": title[:120], "url": attachment.url, "webpage_url": message.jump_url,
                 "uploader": "Discord upload", "attachment_ref": (channel.id, message.id, attachment.id)}, requester)


async def refresh_uploaded_song(guild, song, voice_channel):
    channel_id, message_id, attachment_id = song.attachment_ref
    channel = guild.get_channel(channel_id)
    if (not channel or channel.guild.id != guild.id or is_backup_channel(channel)
            or (isinstance(channel, discord.VoiceChannel) and channel != voice_channel)
            or not channel.permissions_for(song.requester).view_channel
            or not channel.permissions_for(song.requester).read_message_history):
        raise ValueError("Uploaded audio is no longer accessible.")
    message = await channel.fetch_message(message_id)
    attachment = next((item for item in message.attachments if item.id == attachment_id and uploaded_audio(item)), None)
    if not attachment or message.author.bot:
        raise ValueError("Uploaded audio was removed.")
    return attachment.url


def music_control_embed():
    return styled_embed(title="EDITH // MUSIC CONTROL",
        description="**Play** queues authorized audio. **Find music** finds and plays audio uploaded in this chat. **Directories** searches official releases.",
        section="Music")


def directory_payload(query, provider="Auto", recommendation=None):
    links = music_directory_links(query)
    if provider not in DIRECTORY_PROVIDERS:
        raise ValueError("Choose Auto or a supported music provider.")
    view = discord.ui.View(timeout=180)
    if provider == "Auto" and recommendation:
        title = discord.utils.escape_markdown(recommendation["title"])
        artist = discord.utils.escape_markdown(recommendation["artist"])
        description = f"**{title}** — {artist}\nRecommended catalog match • Apple Music"
        label, url = "Open recommended release", recommendation["url"]
    else:
        chosen = "YouTube Music" if provider == "Auto" else provider
        label, url = f"Open {chosen}", links[chosen]
        description = f"**{discord.utils.escape_markdown(' '.join(query.split()))}**\n"
        description += ("No confident catalog match; automatic search on " if provider == "Auto" else "Selected provider: ") + chosen
    view.add_item(discord.ui.Button(label=label, url=url))
    embed = styled_embed(title="EDITH // Music Directory",
        description=description + "\nOpens official results; does not queue audio.",
        section="Music")
    return dict(embed=embed, view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class MusicPanelContext:
    """Context adapter for the existing diagnostic flow on button interactions."""
    def __init__(self, interaction):
        self.interaction = interaction
        self.guild, self.author, self.channel = interaction.guild, interaction.user, interaction.channel

    async def defer(self, *, ephemeral=True):
        if not self.interaction.response.is_done():
            await self.interaction.response.defer(ephemeral=ephemeral, thinking=True)

    async def send(self, content, **kwargs):
        kwargs.pop("delete_after", None)
        return await music_reply(self.interaction, content, **kwargs)


class MusicSearchModal(discord.ui.Modal):
    def __init__(self, cog, directory=False, library=False):
        super().__init__(title="Music directories" if directory else "Find & play" if library else "Play authorized audio", timeout=180)
        self.cog, self.directory, self.library = cog, directory, library
        self.query = discord.ui.TextInput(
            placeholder="Title — artist" if directory or library else "Audio you have permission to play",
            max_length=200)
        self.add_item(discord.ui.Label(text="Uploaded file title" if library else "Track title and artist" if directory else "Authorized audio title or URL", component=self.query))
        if directory:
            self.provider = discord.ui.Select(placeholder="Auto (recommended)", min_values=0,
                max_values=1, required=False, options=[
                    discord.SelectOption(label=name, value=name) for name in DIRECTORY_PROVIDERS])
            self.add_item(discord.ui.Label(text="Music provider (optional)", component=self.provider))

    async def on_submit(self, interaction):
        if not await self.cog.panel_allowed(interaction, voice=not self.directory):
            return
        if self.directory:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                payload = await self.cog.smart_directory(str(self.query.value),
                    self.provider.values[0] if self.provider.values else "Auto",
                    interaction.guild.id)
            except ValueError as exc:
                return await music_reply(interaction, str(exc))
            return await music_reply(interaction, **payload)
        if self.library:
            return await self.cog.play_uploaded(interaction, str(self.query.value))
        if str(self.query.value).strip().casefold() == "testaudio":
            return await self.cog.run_audio_test(MusicPanelContext(interaction))
        await self.cog.slash_play.callback(self.cog, interaction, str(self.query.value))


class MusicControlView(discord.ui.View):
    """Persistent entry point; unlike the temporary player, never deletes itself."""
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog
        controls = [
            ("play", "Play", "▶️", discord.ButtonStyle.primary, 0),
            ("find", "Find music", "🔎", discord.ButtonStyle.primary, 0),
            ("queue", "Queue", "📋", discord.ButtonStyle.secondary, 0),
            ("join", "Join", "🔊", discord.ButtonStyle.secondary, 0),
            ("previous", "Previous", "⏮️", discord.ButtonStyle.secondary, 1),
            ("pause", "Pause/Resume", "⏯️", discord.ButtonStyle.primary, 1),
            ("skip", "Skip", "⏭️", discord.ButtonStyle.secondary, 1),
            ("shuffle", "Shuffle", "🔀", discord.ButtonStyle.secondary, 1),
            ("stop", "Stop", "⏹️", discord.ButtonStyle.danger, 2),
            ("test", "Test audio", "🎚️", discord.ButtonStyle.secondary, 2),
            ("directories", "Directories", "🌐", discord.ButtonStyle.secondary, 2),
        ]
        for action, label, emoji, style, row in controls:
            button = discord.ui.Button(label=label, emoji=emoji, style=style,
                custom_id=f"edith:music:control:{action}:v1", row=row)
            async def callback(interaction, action=action):
                await self.cog.panel_action(interaction, action)
            button.callback = callback
            self.add_item(button)


class GuildMusicState:
    def __init__(self, bot, guild: discord.Guild):
        self.bot = bot
        self.guild = guild
        self.queue = collections.deque()
        self.history = collections.deque(maxlen=10)
        self.current_song: Song = None
        self.voice_client: discord.VoiceClient = None
        self.current_message: discord.Message = None
        self.text_channel: discord.TextChannel = None
        self.play_next_song = asyncio.Event()
        self.audio_loop_task = bot.loop.create_task(self.audio_player_loop())

    async def audio_player_loop(self):
        await self.bot.wait_until_ready()

        while not self.bot.is_closed():
            self.play_next_song.clear()

            if not self.queue:
                try:
                    await asyncio.wait_for(self._wait_for_queue(), timeout=180.0)
                except asyncio.TimeoutError:
                    if self.voice_client and self.voice_client.is_connected():
                        await self.voice_client.disconnect()
                    if self.current_message:
                        try:
                            await self.current_message.delete()
                        except Exception:
                            pass
                    break

            if not self.queue:
                continue

            self.current_song = self.queue.popleft()

            stream_url = self.current_song.stream_url
            if self.current_song.attachment_ref:
                try:
                    stream_url = await refresh_uploaded_song(self.guild, self.current_song, self.voice_client.channel)
                    self.current_song.stream_url = stream_url
                except Exception as exc:
                    print(f"[MUSIC UPLOAD {self.guild.id}] unavailable: {type(exc).__name__}")
                    if self.text_channel:
                        await self.text_channel.send("The uploaded audio is no longer accessible.")
                    continue
            elif stream_needs_refresh(self.current_song):
                try:
                    print(f"[MUSIC STREAM {self.guild.id}] refreshing stream")
                    refreshed = await lookup_track(self.current_song.webpage_url, self.bot.loop)
                    stream_url = refreshed.get('url', stream_url)
                    self.current_song.stream_url = stream_url
                    self.current_song.extracted_at = time.time()
                except Exception as e:
                    print(f"[STREAM REFRESH ERROR] {type(e).__name__}")

            try:
                raw_source = discord.FFmpegPCMAudio(
                    stream_url,
                    executable=FFMPEG_EXECUTABLE,
                    **FFMPEG_OPTIONS
                )
                source = MeteredPCM(discord.PCMVolumeTransformer(raw_source, volume=0.8))
            except Exception as e:
                print(f"[FFMPEG RUNTIME ERROR] {e}")
                if self.text_channel:
                    await self.text_channel.send(f"⚠️ Audio decode failure: `{e}`", delete_after=8)
                continue

            vc = self.voice_client
            if not vc or not vc.is_connected():
                source.cleanup()
                break
            blocker = voice_blocker(self.guild, vc.channel)
            if blocker:
                source.cleanup()
                if self.text_channel:
                    await self.text_channel.send(blocker)
                continue

            if not await wait_voice_encryption(vc):
                source.cleanup()
                print(f"[MUSIC DAVE {self.guild.id}] encryption not ready: {voice_encryption_status(vc)}")
                if self.text_channel:
                    await self.text_channel.send("Discord voice encryption is not ready. Rejoin voice and try /testaudio.")
                continue
            result = {}
            def after_playback(err):
                result["error"] = type(err).__name__ if err else None
                print(f"[MUSIC AUDIO {self.guild.id}] frames={source.frames} peak={source.peak} "
                      f"error={result['error'] or 'none'}")
                self.bot.loop.call_soon_threadsafe(self.play_next_song.set)

            try:
                vc.play(source, after=after_playback)
            except Exception as exc:
                source.cleanup()
                print(f"[MUSIC START {self.guild.id}] {type(exc).__name__}")
                if self.text_channel:
                    await self.text_channel.send("Audio could not start. Try /testaudio to diagnose the voice connection.")
                continue
            await self.update_controller_ui()

            await self.play_next_song.wait()
            if source.frames == 0 or result.get("error"):
                if self.text_channel:
                    await self.text_channel.send("Audio stopped before successful decoding or hit a voice error. Use /testaudio.")
            elif source.peak == 0:
                if self.text_channel:
                    await self.text_channel.send("This source returned silent audio. Try another audio source you have permission to play. Use /testaudio to check voice.")
            elif self.current_song:
                self.history.append(self.current_song)

    async def _wait_for_queue(self):
        while not self.queue:
            await asyncio.sleep(2)

    async def update_controller_ui(self):
        if not self.current_song or not self.text_channel:
            return

        embed = styled_embed(
            title="🎵 AtomMusic // Active Playback",
            description=f"[{self.current_song.title}]({self.current_song.webpage_url})",
            color=discord.Color.from_rgb(0, 204, 255)
        )
        if self.current_song.thumbnail:
            embed.set_thumbnail(url=self.current_song.thumbnail)

        embed.add_field(name="Source / Platform", value="`Discord upload`" if self.current_song.attachment_ref else "`SoundCloud / Direct`", inline=True)
        embed.add_field(name="Duration", value=f"`{self.current_song.format_duration()}`", inline=True)
        embed.add_field(name="Requested By", value=self.current_song.requester.mention, inline=True)

        if self.queue:
            next_up = list(self.queue)[:3]
            lines = [f"`{idx+1}.` [{s.title[:38]}]({s.webpage_url}) (`{s.format_duration()}`)" for idx, s in enumerate(next_up)]
            remaining = len(self.queue) - len(next_up)
            queue_str = "\n".join(lines)
            if remaining > 0:
                queue_str += f"\n*...and {remaining} more tracks*"
            embed.add_field(name="📑 Next In Queue", value=queue_str, inline=False)
        else:
            embed.add_field(name="📑 Next In Queue", value="*Queue empty — add more songs!*", inline=False)

        embed.set_footer(text="Project-Edith • AtomMusic Controller System")
        view = MusicPlayerControllerView(self)

        if self.current_message:
            try:
                await self.current_message.edit(embed=embed, view=view)
                return
            except Exception:
                pass

        try:
            self.current_message = await self.text_channel.send(embed=embed, view=view)
        except Exception as e:
            print(f"[UI CONTROLLER DISPATCH ERROR] {e}")


class Music(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.states: dict[int, GuildMusicState] = {}
        self.voice_test_times: dict[int, float] = {}
        self.search_cache = collections.OrderedDict()
        self.catalog_cache = collections.OrderedDict()
        self.catalog_next_request = 0.0
        self.music_channel_locks = collections.defaultdict(asyncio.Lock)
        self.persistent_view = MusicPlayerControllerView()
        self.control_view = MusicControlView(self)

    async def cog_load(self):
        self.bot.add_view(self.persistent_view)
        self.bot.add_view(self.control_view)

    @commands.hybrid_command(name="musicsearch", description="Find official recordings across music directories.")
    @app_commands.describe(query="Track title and artist", provider="Optional search provider; Auto by default")
    @app_commands.choices(provider=[app_commands.Choice(name=name, value=name) for name in DIRECTORY_PROVIDERS])
    async def music_search(self, ctx: commands.Context, *, query: str, provider: str = "Auto"):
        """Open official service search results; does not start playback."""
        await ctx.defer(ephemeral=True)
        try:
            payload = await self.smart_directory(query, provider, ctx.guild.id if ctx.guild else None)
        except ValueError as exc:
            return await ctx.send(str(exc), ephemeral=True)
        if ctx.interaction:
            payload["view"] = close_reply_view(ctx.author.id, payload["view"])
        await ctx.send(**payload)

    async def smart_directory(self, query, provider="Auto", guild_id=None):
        query = " ".join(query.split())
        music_directory_links(query)  # validate before any external metadata request
        if provider not in DIRECTORY_PROVIDERS:
            raise ValueError("Choose Auto or a supported music provider.")
        recommendation = None
        if provider == "Auto" and not re.search(r"https?://", query, re.I):
            key = (guild_id, query.casefold())
            now = time.monotonic()
            cached = self.catalog_cache.get(key)
            if cached and cached[0] > now:
                recommendation = cached[1]
                self.catalog_cache.move_to_end(key)
            elif now >= self.catalog_next_request:
                # Apple's documented approximate 20 requests/minute limit.
                self.catalog_next_request = now + 3.2
                try:
                    recommendation = await fetch_catalog_metadata(query)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    recommendation = None
                self.catalog_cache[key] = (time.monotonic() + 120, recommendation)
                self.catalog_cache.move_to_end(key)
                while len(self.catalog_cache) > 128:
                    self.catalog_cache.popitem(last=False)
        return directory_payload(query, provider, recommendation)

    async def panel_allowed(self, interaction, *, voice=False):
        guild, member = interaction.guild, interaction.user
        channel = interaction.channel
        if (not guild or not isinstance(member, discord.Member) or member.bot or member.pending
                or member.guild.id != guild.id or dedicated_backup_guild(guild.id)
                or is_backup_channel(channel) or not channel or not channel.permissions_for(member).view_channel):
            await music_reply(interaction, "Music controls are unavailable here.")
            return False
        if voice:
            member_channel = member.voice.channel if member.voice else None
            vc = guild.voice_client
            if (not member_channel or (isinstance(channel, discord.VoiceChannel) and member_channel != channel)
                    or (vc and vc.is_connected() and vc.channel != member_channel)):
                await music_reply(interaction, "Join EDITH's music voice channel first.")
                return False
        return True

    async def panel_action(self, interaction, action):
        if not await self.panel_allowed(interaction, voice=action != "directories"):
            return
        if action in ("play", "find", "directories"):
            return await interaction.response.send_modal(MusicSearchModal(self, directory=action == "directories", library=action == "find"))
        if action == "test":
            return await self.run_audio_test(MusicPanelContext(interaction))
        if action == "join":
            await interaction.response.defer(ephemeral=True, thinking=True)
            vc = await self.ensure_voice_connection(interaction)
            if vc:
                state = self.get_music_state(interaction.guild)
                state.voice_client = vc
                state.text_channel = interaction.channel
                await music_reply(interaction, "Connected. Choose Play or Find music.")
            return
        state = self.states.get(interaction.guild.id)
        vc = interaction.guild.voice_client
        if action == "queue":
            if not state or (not state.queue and not (vc and (vc.is_playing() or vc.is_paused()))):
                return await music_reply(interaction, "Queue is empty.")
            lines = []
            if state.current_song and vc and (vc.is_playing() or vc.is_paused()):
                lines.append("**Now:** " + discord.utils.escape_markdown(state.current_song.title[:100]))
            lines.extend(f"`{i}.` {discord.utils.escape_markdown(song.title[:100])}"
                         for i, song in enumerate(list(state.queue)[:10], 1))
            if len(state.queue) > 10:
                lines.append(f"+ {len(state.queue)-10} more")
            return await music_reply(interaction, embed=styled_embed(
                title="EDITH // Queue", description="\n".join(lines), section="Music"),
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        if not state or not vc or not vc.is_connected() or state.voice_client is not vc:
            return await music_reply(interaction, "No active player. Choose Play first.")
        # Reuse the established playback controls after checking the member's voice channel.
        controller = MusicPlayerControllerView(state)
        callbacks = {"previous": controller.btn_prev, "pause": controller.btn_pause_resume,
                     "skip": controller.btn_skip, "shuffle": controller.btn_shuffle, "stop": controller.btn_stop}
        if action in callbacks:
            await callbacks[action].callback(interaction)

    async def play_uploaded(self, interaction, query):
        """Find a matching upload and enqueue it without sending a catalog link."""
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            song = await asyncio.wait_for(find_uploaded_song(interaction.channel, interaction.user, query), timeout=12)
        except (discord.HTTPException, asyncio.TimeoutError, ValueError):
            return await music_reply(interaction, "Could not search the music chat. Check history access and try again.")
        if not song:
            return await music_reply(interaction, "No matching audio upload found. Upload an MP3, WAV, FLAC or other supported audio file you have permission to share in this chat, then try Find music again.")
        vc = await self.ensure_voice_connection(interaction)
        if not vc:
            return
        state = self.get_music_state(interaction.guild)
        state.voice_client = vc
        state.text_channel = interaction.channel
        state.queue.append(song)
        await music_reply(interaction, f"Queued **{discord.utils.escape_markdown(song.title)}** from the music chat.")

    async def resolve_song(self, guild_id, query, requester):
        """Short, bounded, guild-isolated cache of named searches only."""
        query = query.strip()
        key = (guild_id, query.casefold()) if query and not query.lower().startswith(("http://", "https://")) else None
        started = time.monotonic()
        cached = self.search_cache.get(key) if key is not None else None
        if cached:
            data, extracted_at, expires = cached
            if started < expires:
                self.search_cache.move_to_end(key)
                song = Song(dict(data), requester)
                song.extracted_at = extracted_at
                print(f"[MUSIC SEARCH {guild_id}] cache=hit seconds={time.monotonic()-started:.2f}")
                return song
            self.search_cache.pop(key, None)
        song = await Song.from_query(query, requester=requester, loop=self.bot.loop)
        if key is not None:
            data = {field: song.data[field] for field in
                    ("title", "webpage_url", "url", "duration", "thumbnail", "uploader")
                    if field in song.data}
            self.search_cache[key] = (data, song.extracted_at, time.monotonic() + SEARCH_CACHE_TTL)
            self.search_cache.move_to_end(key)
            while len(self.search_cache) > SEARCH_CACHE_LIMIT:
                self.search_cache.popitem(last=False)
        print(f"[MUSIC SEARCH {guild_id}] cache=miss seconds={time.monotonic()-started:.2f}")
        return song

    def get_music_state(self, guild: discord.Guild) -> GuildMusicState:
        if guild.id not in self.states or self.states[guild.id].audio_loop_task.done():
            self.states[guild.id] = GuildMusicState(self.bot, guild)
        return self.states[guild.id]

    async def ensure_voice_connection(self, ctx_or_interaction) -> discord.VoiceClient | None:
        interaction = isinstance(ctx_or_interaction, discord.Interaction)
        user = ctx_or_interaction.user if interaction else ctx_or_interaction.author
        guild = ctx_or_interaction.guild

        async def reply(message):
            if interaction:
                if ctx_or_interaction.response.is_done():
                    await ctx_or_interaction.followup.send(message, ephemeral=True)
                else:
                    await ctx_or_interaction.response.send_message(message, ephemeral=True)
            else:
                await ctx_or_interaction.send(message, delete_after=10)

        if not guild or not isinstance(user, discord.Member) or not user.voice or not user.voice.channel:
            await reply("Join a voice channel before using music commands.")
            return None
        target_channel = user.voice.channel
        blocker = voice_blocker(guild, target_channel)
        if blocker:
            await reply(blocker)
            return None
        vc = guild.voice_client
        try:
            if vc is None:
                vc = await target_channel.connect(timeout=15.0, self_deaf=True)
            elif not vc.is_connected():
                await vc.disconnect(force=True)
                vc = await target_channel.connect(timeout=15.0, self_deaf=True)
            elif vc.channel != target_channel:
                if vc.is_playing() or vc.is_paused():
                    await reply("EDITH is already playing in another voice channel.")
                    return None
                await vc.move_to(target_channel)
        except Exception as exc:
            print(f"[MUSIC VOICE {guild.id}] {type(exc).__name__}")
            await reply("EDITH could not connect to Discord voice. Check channel permissions and try again.")
            return None
        blocker = voice_blocker(guild, target_channel)
        if blocker:
            await reply(blocker)
            return None
        return vc

    @commands.hybrid_command(name="musicchannel", description="Administrator: create a regular voice channel from EDITH Music.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.describe(name="New voice channel name", source="Optional existing voice or Stage channel to copy")
    async def music_channel(self, ctx: commands.Context, name: str = "🎵・Edith Music",
                            source: Optional[Union[discord.VoiceChannel, discord.StageChannel]] = None):
        """Copy the music channel configuration without deleting or changing the original."""
        guild = ctx.guild
        if not guild or dedicated_backup_guild(guild.id) or is_backup_channel(ctx.channel):
            return await ctx.send("Unavailable here.", ephemeral=True)
        name = name.strip()
        if not name or len(name) > 100:
            return await ctx.send("Choose a channel name of 1–100 characters.", ephemeral=True)
        def norm(value):
            return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
        if source is None:
            # Exact normalized names only; never guess a private voice channel.
            matches = [c for c in guild.channels if isinstance(c, (discord.VoiceChannel, discord.StageChannel))
                       and norm(c.name) == "edith-music-beta"]
            if not matches:
                matches = [c for c in guild.channels if isinstance(c, (discord.VoiceChannel, discord.StageChannel))
                           and norm(c.name) == "edith-music"]
            if len(matches) != 1:
                return await ctx.send("Select the existing EDITH Music channel using the source option.", ephemeral=True)
            source = matches[0]
        if not isinstance(source, (discord.VoiceChannel, discord.StageChannel)) or source.guild.id != guild.id:
            return await ctx.send("Choose an existing voice or Stage channel in this server.", ephemeral=True)
        if not guild.me or not source.permissions_for(guild.me).view_channel:
            return await ctx.send("EDITH cannot view the source channel.", ephemeral=True)
        if not source.permissions_for(ctx.author).view_channel:
            return await ctx.send("You cannot view the source channel.", ephemeral=True)
        await ctx.defer(ephemeral=True)
        async with self.music_channel_locks[guild.id]:
            duplicate = next((c for c in guild.channels if c.category_id == source.category_id
                              and norm(c.name) == norm(name)), None)
            if duplicate:
                return await ctx.send("A channel with that name already exists in the source category. Choose a different name.", ephemeral=True)
            try:
                channel = await guild.create_voice_channel(
                    name, category=source.category, overwrites=source.overwrites,
                    bitrate=source.bitrate, user_limit=getattr(source, "user_limit", 0),
                    rtc_region=None, nsfw=source.nsfw, reason=f"EDITH Music copy requested by administrator {ctx.author.id}")
            except (discord.Forbidden, discord.HTTPException):
                return await ctx.send("Discord rejected channel creation. Check EDITH's Manage Channels permission and role hierarchy.", ephemeral=True)
        print(f"[MUSIC CHANNEL {guild.id}] created regular voice channel {channel.id}, source={source.id}")
        perms = channel.permissions_for(guild.me)
        warning = "" if perms.connect and perms.speak else " EDITH still needs Connect and Speak in the new channel."
        await ctx.send(f"Created {channel.mention} as a regular voice channel. Original unchanged; region set to Automatic.{warning}", ephemeral=True,
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.hybrid_command(name="testaudio", description="Test Discord voice using a four-second local tone.")
    @commands.guild_only()
    async def test_audio(self, ctx: commands.Context):
        """Tests PCM/Opus/voice independently of FFmpeg and external music sites."""
        await self.run_audio_test(ctx)

    async def run_audio_test(self, ctx: commands.Context):
        if not ctx.guild:
            return await ctx.send("Join a server voice channel to test audio.", ephemeral=True)
        print(f"[MUSIC TEST REQUEST {ctx.guild.id}]")
        now = time.monotonic()
        if now - self.voice_test_times.get(ctx.guild.id, -60) < 15:
            return await ctx.send("Please wait 15 seconds between voice tests.", ephemeral=True)
        self.voice_test_times[ctx.guild.id] = now
        await ctx.defer(ephemeral=True)
        existing = ctx.guild.voice_client
        state = self.states.get(ctx.guild.id)
        if ((existing and (existing.is_playing() or existing.is_paused()))
                or (state and state.queue)):
            return await ctx.send("Stop existing playback before running the voice test.", ephemeral=True)
        vc = await self.ensure_voice_connection(ctx)
        if not vc:
            return
        if not discord.opus.is_loaded() and not initialize_opus():
            return await ctx.send("Voice test failed: Opus is unavailable.", ephemeral=True)
        if vc.is_playing() or vc.is_paused() or (state and state.queue):
            return await ctx.send("Stop existing playback before running the voice test.", ephemeral=True)

        if not await wait_voice_encryption(vc):
            version, ready = voice_encryption_status(vc)
            print(f"[MUSIC TEST {ctx.guild.id}] DAVE version={version} ready={ready}")
            return await ctx.send("Discord voice encryption did not become ready. Rejoin the voice channel and retry.", ephemeral=True)
        tone = DiagnosticTone()
        finished = asyncio.get_running_loop().create_future()
        loop = asyncio.get_running_loop()
        initial_sequence = getattr(vc, "sequence", None)

        def after_test(err):
            def complete():
                if not finished.done():
                    finished.set_result(type(err).__name__ if err else None)
            loop.call_soon_threadsafe(complete)

        await ctx.send("Voice test: listen for a four-second test tone.", ephemeral=True)
        try:
            vc.play(tone, after=after_test)
            error = await asyncio.wait_for(finished, timeout=12)
        except Exception as exc:
            error = type(exc).__name__
            if vc.source is tone:
                vc.stop()
        sequence = getattr(vc, "sequence", None)
        attempts = ((sequence - initial_sequence) % 65536
                    if isinstance(sequence, int) and isinstance(initial_sequence, int) else None)
        packet_text = str(attempts) if attempts is not None else "unavailable"
        version, ready = voice_encryption_status(vc)
        print(f"[MUSIC TEST {ctx.guild.id}] frames={tone.frame_count} sequence_delta={packet_text} "
              f"error={error or 'none'} connected={vc.is_connected()} DAVE={version} ready={ready} "
              f"mode={getattr(vc, 'mode', 'unknown')}")
        await ctx.send(
            f"**Voice test results**\nPCM frames: {tone.frame_count}/{tone.total_frames}\n"
            f"Voice sequence advances: {packet_text} (not confirmed delivery)\n"
            f"Connected: {vc.is_connected()} • Opus: {discord.opus.is_loaded()}\n"
            f"DAVE version: {version} • Ready: {ready}\n"
            f"Error: {error or 'none'}\nDid you hear the tone?",
            ephemeral=True)

    @app_commands.command(name="play", description="Play a track or add it to the AtomMusic player queue.")
    @app_commands.describe(query="Song title, artist name, direct URL, or testaudio for voice diagnostics")
    async def slash_play(self, interaction: discord.Interaction, query: str):
        if query.strip().casefold() == "testaudio":
            ctx = await commands.Context.from_interaction(interaction)
            return await self.run_audio_test(ctx)
        await interaction.response.defer(ephemeral=True)
        vc = await self.ensure_voice_connection(interaction)
        if not vc:
            return

        state = self.get_music_state(interaction.guild)
        state.voice_client = vc
        state.text_channel = interaction.channel

        try:
            song = await self.resolve_song(interaction.guild.id, query, interaction.user)
        except asyncio.TimeoutError:
            await music_reply(interaction, "Search timed out. Try again shortly.")
            return
        except Exception as e:
            print(f"[MUSIC SEARCH {interaction.guild.id}] error={type(e).__name__}")
            await music_reply(interaction, "Could not resolve the track. Try a more specific title or valid link.")
            return

        state.queue.append(song)

        if vc.is_playing() or vc.is_paused():
            embed = styled_embed(
                title="📑 Added to Queue",
                description=f"[{song.title}]({song.webpage_url})\n\n• **Duration:** `{song.format_duration()}`\n• **Queue Position:** `#{len(state.queue)}`",
                color=discord.Color.green()
            )
            if song.thumbnail:
                embed.set_thumbnail(url=song.thumbnail)
            await music_reply(interaction, embed=embed)
            await state.update_controller_ui()
        else:
            await music_reply(interaction, f"▶️ Loaded **{song.title}** into the audio controller.")

    @commands.command(name="play", aliases=["p"])
    async def prefix_play(self, ctx: commands.Context, *, query: str):
        """Play a track, or use .play testaudio to test voice."""
        if query.strip().casefold() == "testaudio":
            return await self.run_audio_test(ctx)
        vc = await self.ensure_voice_connection(ctx)
        if not vc:
            return

        state = self.get_music_state(ctx.guild)
        state.voice_client = vc
        state.text_channel = ctx.channel

        load_msg = await ctx.send("🔍 *Searching stream tracks...*")
        try:
            song = await self.resolve_song(ctx.guild.id, query, ctx.author)
        except asyncio.TimeoutError:
            await load_msg.edit(content="Search timed out. Try again shortly.")
            return
        except Exception as e:
            print(f"[MUSIC SEARCH {ctx.guild.id}] error={type(e).__name__}")
            await load_msg.edit(content="Could not resolve the track. Try a more specific title or valid link.")
            return

        state.queue.append(song)
        try:
            await load_msg.delete()
        except Exception:
            pass

        if vc.is_playing() or vc.is_paused():
            embed = styled_embed(
                title="📑 Added to Queue",
                description=f"[{song.title}]({song.webpage_url})\n\n• **Duration:** `{song.format_duration()}`\n• **Queue Position:** `#{len(state.queue)}`",
                color=discord.Color.green()
            )
            if song.thumbnail:
                embed.set_thumbnail(url=song.thumbnail)
            await ctx.send(embed=embed, delete_after=10)
            await state.update_controller_ui()

    @commands.command(name="stop", aliases=["disconnect", "dc"])
    async def prefix_stop(self, ctx: commands.Context):
        """Stop playback and disconnect: .stop"""
        state = self.get_music_state(ctx.guild)
        state.queue.clear()
        if ctx.guild.voice_client:
            await ctx.guild.voice_client.disconnect()
        if state.current_message:
            try:
                await state.current_message.delete()
            except Exception:
                pass
        await ctx.send("⏹️ Playback stopped and disconnected.", delete_after=6)

    @commands.command(name="skip", aliases=["s", "next"])
    async def prefix_skip(self, ctx: commands.Context):
        """Skip currently playing track: .skip"""
        vc = ctx.guild.voice_client
        if not vc or not vc.is_playing():
            await ctx.send("❌ Nothing is currently playing.", delete_after=4)
            return
        vc.stop()
        await ctx.send("⏭️ Skipped current track.", delete_after=5)

    @commands.command(name="queue", aliases=["q"])
    async def prefix_queue(self, ctx: commands.Context):
        """View the current playback queue."""
        state = self.get_music_state(ctx.guild)
        if not state.current_song and not state.queue:
            await ctx.send("❌ The music queue is currently empty.", delete_after=5)
            return

        embed = styled_embed(
            title="🎼 Active Playback Queue",
            color=discord.Color.blue()
        )
        if state.current_song:
            embed.add_field(
                name="▶️ Currently Playing",
                value=f"[{state.current_song.title}]({state.current_song.webpage_url}) | `{state.current_song.format_duration()}` (Requested by {state.current_song.requester.mention})",
                inline=False
            )

        if state.queue:
            lines = [f"`{idx+1}.` [{s.title}]({s.webpage_url}) (`{s.format_duration()}`)" for idx, s in enumerate(list(state.queue)[:10])]
            embed.add_field(name="Upcoming Tracks", value="\n".join(lines), inline=False)

        await ctx.send(embed=embed, delete_after=15)


async def setup(bot):
    await bot.add_cog(Music(bot))

