from __future__ import annotations

import asyncio
import logging
import random
from collections import deque
from enum import Enum
from typing import Optional

import discord

from sources import MediaResolver, SourceError, Track

logger = logging.getLogger("music-bot.player")

FFMPEG_BEFORE_OPTIONS = (
    "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -nostdin"
)
FFMPEG_OPTIONS = "-vn"
IDLE_TIMEOUT_SECONDS = 300  # Nach 5 Minuten Inaktivität automatisch trennen


class LoopMode(Enum):
    OFF = "aus"
    TRACK = "track"
    QUEUE = "queue"


class GuildPlayer:
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        resolver: MediaResolver,
    ) -> None:
        self.bot = bot
        self.guild = guild
        self.resolver = resolver

        self.queue: deque[Track] = deque()
        self.current: Optional[Track] = None
        self.volume: float = 0.5
        self.loop_mode: LoopMode = LoopMode.OFF
        self.text_channel: Optional[discord.abc.Messageable] = None

        self._queue_event = asyncio.Event()
        self._track_done_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._closing = False

    @property
    def voice_client(self) -> Optional[discord.VoiceClient]:
        vc = self.guild.voice_client
        return vc if isinstance(vc, discord.VoiceClient) else None

    def ensure_loop(self) -> None:
        if self._task is None or self._task.done():
            self._closing = False
            self._task = self.bot.loop.create_task(
                self._player_loop(), name=f"player-{self.guild.id}"
            )

    async def enqueue(self, tracks: list[Track]) -> None:
        self.queue.extend(tracks)
        self._queue_event.set()
        self.ensure_loop()

    async def _player_loop(self) -> None:
        try:
            while not self._closing:
                if not self.queue:
                    self._queue_event.clear()
                    try:
                        await asyncio.wait_for(
                            self._queue_event.wait(), timeout=IDLE_TIMEOUT_SECONDS
                        )
                    except asyncio.TimeoutError:
                        await self._send_info(
                            "⏹️ Keine Aktivität seit 5 Minuten – ich verlasse den Voice-Channel."
                        )
                        await self.disconnect()
                        return

                if self._closing or not self.queue:
                    continue

                vc = self.voice_client
                if vc is None or not vc.is_connected():
                    self.queue.clear()
                    self.current = None
                    return

                track = self.queue.popleft()
                self.current = track

                try:
                    resolved = await self.resolver.resolve_stream(track)
                except SourceError as exc:
                    logger.warning("Track übersprungen (%s): %s", track.title, exc)
                    await self._send_info(f"⚠️ Überspringe **{track.title}**: {exc}")
                    self.current = None
                    continue
                except Exception as exc:
                    logger.exception("Unerwarteter Fehler beim Laden von %s", track.title)
                    await self._send_info(
                        f"⚠️ Fehler beim Laden von **{track.title}**: {exc}"
                    )
                    self.current = None
                    continue

                # Metadaten aktualisieren, falls vorher noch unvollständig
                track.title = resolved.title
                track.webpage_url = resolved.webpage_url
                track.duration = resolved.duration
                track.thumbnail = resolved.thumbnail

                vc = self.voice_client
                if vc is None or not vc.is_connected():
                    self.current = None
                    return

                audio = discord.FFmpegPCMAudio(
                    resolved.stream_url,
                    before_options=FFMPEG_BEFORE_OPTIONS,
                    options=FFMPEG_OPTIONS,
                )
                source = discord.PCMVolumeTransformer(audio, volume=self.volume)

                self._track_done_event.clear()

                def after_playback(error: Optional[Exception]) -> None:
                    if error:
                        logger.error("Fehler bei der Wiedergabe: %s", error)
                    self.bot.loop.call_soon_threadsafe(self._track_done_event.set)

                vc.play(source, after=after_playback)
                await self._send_now_playing(track)

                await self._track_done_event.wait()

                if not self._closing:
                    if self.loop_mode == LoopMode.TRACK:
                        self.queue.appendleft(track)
                    elif self.loop_mode == LoopMode.QUEUE:
                        self.queue.append(track)

                self.current = None
        except asyncio.CancelledError:
            pass
        finally:
            self.current = None

    def set_volume(self, percent: int) -> None:
        self.volume = max(0.0, min(percent / 100.0, 1.0))
        vc = self.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = self.volume

    def skip(self) -> bool:
        vc = self.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
            return True
        return False

    def pause(self) -> bool:
        vc = self.voice_client
        if vc and vc.is_playing():
            vc.pause()
            return True
        return False

    def resume(self) -> bool:
        vc = self.voice_client
        if vc and vc.is_paused():
            vc.resume()
            return True
        return False

    def shuffle(self) -> None:
        items = list(self.queue)
        random.shuffle(items)
        self.queue = deque(items)

    def remove(self, index_1_based: int) -> Optional[Track]:
        if index_1_based < 1 or index_1_based > len(self.queue):
            return None
        items = list(self.queue)
        removed = items.pop(index_1_based - 1)
        self.queue = deque(items)
        return removed

    def clear_and_stop(self) -> None:
        self.queue.clear()
        self.loop_mode = LoopMode.OFF
        vc = self.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()

    async def disconnect(self) -> None:
        self._closing = True
        self.queue.clear()
        self.current = None
        self._queue_event.set()
        self._track_done_event.set()

        vc = self.voice_client
        if vc and vc.is_connected():
            if vc.is_playing() or vc.is_paused():
                vc.stop()
            await vc.disconnect(force=True)

        if self._task and not self._task.done() and self._task is not asyncio.current_task():
            self._task.cancel()

    async def _send_info(self, text: str) -> None:
        if self.text_channel is None:
            return
        try:
            await self.text_channel.send(text)
        except Exception:
            pass

    async def _send_now_playing(self, track: Track) -> None:
        if self.text_channel is None:
            return
        embed = build_now_playing_embed(track, self.volume, self.loop_mode)
        try:
            await self.text_channel.send(embed=embed)
        except Exception:
            pass


def build_now_playing_embed(
    track: Track,
    volume: float,
    loop_mode: LoopMode,
) -> discord.Embed:
    color = discord.Color.green() if track.source == "spotify" else discord.Color.red()
    source_label = "Spotify" if track.source == "spotify" else "YouTube"

    embed = discord.Embed(
        title="🎵 Läuft gerade",
        description=f"[{track.title}]({track.webpage_url})"
        if track.webpage_url
        else f"**{track.title}**",
        color=color,
    )
    embed.add_field(name="Dauer", value=track.format_duration(), inline=True)
    embed.add_field(name="Quelle", value=source_label, inline=True)
    embed.add_field(name="Lautstärke", value=f"{int(volume * 100)}%", inline=True)
    embed.add_field(name="Loop", value=loop_mode.value.capitalize(), inline=True)
    embed.add_field(name="Gewünscht von", value=track.requester_name, inline=True)
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed
