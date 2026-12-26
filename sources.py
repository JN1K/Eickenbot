from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import Optional

import aiohttp
import spotipy
import yt_dlp
from spotipy.oauth2 import SpotifyClientCredentials

SPOTIFY_URL_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-zA-Z-]+/)?(track|album|playlist)/([a-zA-Z0-9]+)"
)
SPOTIFY_SHORT_RE = re.compile(r"https?://(?:spotify\.link|spoti\.fi)/\S+")
URL_RE = re.compile(r"^https?://", re.IGNORECASE)

MAX_PLAYLIST_TRACKS = 100


@dataclass
class Track:
    title: str
    query: str
    requester_id: int
    requester_name: str
    source: str = "youtube"  # "youtube" oder "spotify"
    webpage_url: Optional[str] = None
    duration: Optional[int] = None
    thumbnail: Optional[str] = None
    artist: Optional[str] = None

    def format_duration(self) -> str:
        if self.duration is None:
            return "Unbekannt"
        if self.duration == 0:
            return "Live"
        hours, remainder = divmod(int(self.duration), 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours > 0:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"


@dataclass
class ResolvedStream:
    stream_url: str
    title: str
    webpage_url: Optional[str] = None
    duration: Optional[int] = None
    thumbnail: Optional[str] = None


class SourceError(Exception):
    """Benutzerfreundlicher Fehler beim Laden eines Tracks oder einer Playlist."""


class MediaResolver:
    def __init__(self) -> None:
        self.cookies_file = os.getenv("YTDLP_COOKIES_FILE", "").strip() or None
        self.spotify = self._init_spotify()

    @staticmethod
    def _init_spotify() -> Optional[spotipy.Spotify]:
        client_id = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
        client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
        if not client_id or not client_secret:
            return None
        auth_manager = SpotifyClientCredentials(
            client_id=client_id,
            client_secret=client_secret,
        )
        return spotipy.Spotify(auth_manager=auth_manager)

    def _base_ytdl_opts(self, *, extract_flat: str | bool = False) -> dict:
        opts: dict = {
            "format": "bestaudio/best",
            "quiet": True,
            "no_warnings": True,
            "default_search": "ytsearch",
            "source_address": "0.0.0.0",
            "nocheckcertificate": True,
            "ignoreerrors": True,
            "geo_bypass": True,
        }
        if extract_flat:
            opts["extract_flat"] = extract_flat
        else:
            opts["noplaylist"] = True
        if self.cookies_file and os.path.isfile(self.cookies_file):
            opts["cookiefile"] = self.cookies_file
        return opts

    async def resolve_query(
        self,
        query: str,
        requester_id: int,
        requester_name: str,
    ) -> tuple[list[Track], Optional[str]]:
        """
        Löst eine YouTube-URL, Spotify-URL oder Suchanfrage in eine Liste von Tracks auf.
        Gibt (tracks, collection_name) zurück.
        """
        cleaned = query.strip()
        if not cleaned:
            raise SourceError("Bitte gib einen Songnamen oder einen Link an.")

        if SPOTIFY_SHORT_RE.match(cleaned):
            cleaned = await self._expand_short_url(cleaned)

        spotify_match = SPOTIFY_URL_RE.match(cleaned)
        if spotify_match:
            kind, item_id = spotify_match.group(1), spotify_match.group(2)
            return await self._resolve_spotify(
                kind, item_id, cleaned, requester_id, requester_name
            )

        return await self._resolve_youtube(cleaned, requester_id, requester_name)

    async def _expand_short_url(self, url: str) -> str:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url,
                    allow_redirects=True,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    return str(resp.url)
        except Exception:
            return url

    async def _resolve_spotify(
        self,
        kind: str,
        item_id: str,
        original_url: str,
        requester_id: int,
        requester_name: str,
    ) -> tuple[list[Track], Optional[str]]:
        if self.spotify is None:
            if kind == "track":
                track = await self._resolve_spotify_track_fallback(
                    original_url, requester_id, requester_name
                )
                return [track], None
            raise SourceError(
                "Für Spotify-Playlists und Alben müssen `SPOTIFY_CLIENT_ID` und "
                "`SPOTIFY_CLIENT_SECRET` in den Umgebungsvariablen gesetzt sein. "
                "(Einzelne Spotify-Tracks funktionieren auch ohne API-Daten!)"
            )

        return await asyncio.to_thread(
            self._resolve_spotify_sync,
            kind,
            item_id,
            requester_id,
            requester_name,
        )

    def _resolve_spotify_sync(
        self,
        kind: str,
        item_id: str,
        requester_id: int,
        requester_name: str,
    ) -> tuple[list[Track], Optional[str]]:
        assert self.spotify is not None
        try:
            if kind == "track":
                data = self.spotify.track(item_id)
                track = self._spotify_item_to_track(data, requester_id, requester_name)
                return [track], None

            if kind == "album":
                album = self.spotify.album(item_id)
                album_name = album.get("name", "Spotify Album")
                album_cover = (
                    album["images"][0]["url"] if album.get("images") else None
                )
                tracks: list[Track] = []
                results = album["tracks"]
                while results and len(tracks) < MAX_PLAYLIST_TRACKS:
                    for item in results.get("items", []):
                        if not item:
                            continue
                        tracks.append(
                            self._spotify_item_to_track(
                                item,
                                requester_id,
                                requester_name,
                                fallback_thumb=album_cover,
                            )
                        )
                        if len(tracks) >= MAX_PLAYLIST_TRACKS:
                            break
                    results = (
                        self.spotify.next(results)
                        if results.get("next") and len(tracks) < MAX_PLAYLIST_TRACKS
                        else None
                    )
                if not tracks:
                    raise SourceError("Das Spotify-Album enthält keine abspielbaren Tracks.")
                return tracks, album_name

            if kind == "playlist":
                playlist = self.spotify.playlist(item_id)
                playlist_name = playlist.get("name", "Spotify Playlist")
                tracks = []
                results = playlist["tracks"]
                while results and len(tracks) < MAX_PLAYLIST_TRACKS:
                    for entry in results.get("items", []):
                        item = entry.get("track") if entry else None
                        if not item or item.get("is_local"):
                            continue
                        tracks.append(
                            self._spotify_item_to_track(
                                item, requester_id, requester_name
                            )
                        )
                        if len(tracks) >= MAX_PLAYLIST_TRACKS:
                            break
                    results = (
                        self.spotify.next(results)
                        if results.get("next") and len(tracks) < MAX_PLAYLIST_TRACKS
                        else None
                    )
                if not tracks:
                    raise SourceError(
                        "Die Spotify-Playlist enthält keine abspielbaren Tracks."
                    )
                return tracks, playlist_name

        except SourceError:
            raise
        except Exception as exc:
            raise SourceError(f"Spotify-Link konnte nicht geladen werden: {exc}") from exc

        raise SourceError("Nicht unterstützter Spotify-Link.")

    @staticmethod
    def _spotify_item_to_track(
        item: dict,
        requester_id: int,
        requester_name: str,
        fallback_thumb: Optional[str] = None,
    ) -> Track:
        title = item.get("name", "Unbekannter Track")
        artists = ", ".join(a.get("name", "") for a in item.get("artists", []) if a.get("name"))
        display_title = f"{artists} - {title}" if artists else title
        duration_ms = item.get("duration_ms")
        duration = int(duration_ms // 1000) if duration_ms else None
        images = item.get("album", {}).get("images", [])
        thumbnail = images[0]["url"] if images else fallback_thumb
        webpage_url = item.get("external_urls", {}).get("spotify")
        search_query = f"ytsearch1:{artists} {title} audio" if artists else f"ytsearch1:{title} audio"

        return Track(
            title=display_title,
            query=search_query,
            requester_id=requester_id,
            requester_name=requester_name,
            source="spotify",
            webpage_url=webpage_url,
            duration=duration,
            thumbnail=thumbnail,
            artist=artists or None,
        )

    async def _resolve_spotify_track_fallback(
        self,
        url: str,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        """Lädt einzelne Spotify-Tracks über Spotifys öffentliches oEmbed (ohne API-Key)."""
        oembed_url = "https://open.spotify.com/oembed"
        title: Optional[str] = None
        thumbnail: Optional[str] = None
        artist: Optional[str] = None

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    oembed_url,
                    params={"url": url},
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        title = data.get("title")
                        thumbnail = data.get("thumbnail_url")

                # Versuche optional den Künstlernamen aus den OpenGraph-Metadaten zu holen
                headers = {"User-Agent": "Mozilla/5.0"}
                async with session.get(
                    url,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as page_resp:
                    if page_resp.status == 200:
                        html = await page_resp.text(errors="ignore")
                        desc_match = re.search(
                            r'<meta\s+property="og:description"\s+content="([^"]+)"',
                            html,
                        )
                        if desc_match:
                            # Format z.B.: "Artist · Song · 2023" oder "Artist · Album · Song · 2023"
                            parts = [p.strip() for p in desc_match.group(1).split("·")]
                            if parts and parts[0]:
                                artist = parts[0]
        except Exception as exc:
            raise SourceError(
                f"Spotify-Track konnte nicht ohne API-Zugangsdaten gelesen werden: {exc}"
            ) from exc

        if not title:
            raise SourceError(
                "Spotify-Track konnte nicht gefunden werden. Ist der Link gültig?"
            )

        display_title = f"{artist} - {title}" if artist else title
        search_query = (
            f"ytsearch1:{artist} {title} audio" if artist else f"ytsearch1:{title} audio"
        )
        return Track(
            title=display_title,
            query=search_query,
            requester_id=requester_id,
            requester_name=requester_name,
            source="spotify",
            webpage_url=url,
            thumbnail=thumbnail,
            artist=artist,
        )

    async def _resolve_youtube(
        self,
        query: str,
        requester_id: int,
        requester_name: str,
    ) -> tuple[list[Track], Optional[str]]:
        return await asyncio.to_thread(
            self._resolve_youtube_sync,
            query,
            requester_id,
            requester_name,
        )

    def _resolve_youtube_sync(
        self,
        query: str,
        requester_id: int,
        requester_name: str,
    ) -> tuple[list[Track], Optional[str]]:
        is_url = bool(URL_RE.match(query))
        target = query if is_url else f"ytsearch1:{query}"
        is_playlist_url = is_url and ("list=" in query or "/playlist" in query)

        opts = self._base_ytdl_opts(
            extract_flat="in_playlist" if is_playlist_url else False
        )
        if is_playlist_url:
            opts["playlistend"] = MAX_PLAYLIST_TRACKS

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False)
        except Exception as exc:
            raise SourceError(f"YouTube-Suche fehlgeschlagen: {exc}") from exc

        if not info:
            raise SourceError("Keine Ergebnisse gefunden.")

        if "entries" in info:
            entries = [e for e in (info.get("entries") or []) if e]
            if not entries:
                raise SourceError("Keine abspielbaren Videos gefunden.")

            # Bei einer einfachen Suche (ytsearch1:) das erste Ergebnis als Einzeltrack behandeln
            if not is_playlist_url:
                entry = entries[0]
                return [self._yt_entry_to_track(entry, requester_id, requester_name)], None

            playlist_title = info.get("title") or "YouTube Playlist"
            tracks = [
                self._yt_entry_to_track(entry, requester_id, requester_name)
                for entry in entries[:MAX_PLAYLIST_TRACKS]
            ]
            return tracks, playlist_title

        return [self._yt_entry_to_track(info, requester_id, requester_name)], None

    @staticmethod
    def _yt_entry_to_track(
        entry: dict,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        video_id = entry.get("id")
        webpage_url = entry.get("webpage_url") or entry.get("url")
        if webpage_url and not URL_RE.match(webpage_url) and video_id:
            webpage_url = f"https://www.youtube.com/watch?v={video_id}"
        elif not webpage_url and video_id:
            webpage_url = f"https://www.youtube.com/watch?v={video_id}"

        title = entry.get("title") or "Unbekanntes Video"
        duration = entry.get("duration")
        if duration is not None:
            duration = int(duration)

        thumbnail = entry.get("thumbnail")
        if not thumbnail and entry.get("thumbnails"):
            thumbnail = entry["thumbnails"][-1].get("url")

        artist = entry.get("uploader") or entry.get("channel")
        return Track(
            title=title,
            query=webpage_url or f"ytsearch1:{title}",
            requester_id=requester_id,
            requester_name=requester_name,
            source="youtube",
            webpage_url=webpage_url,
            duration=duration,
            thumbnail=thumbnail,
            artist=artist,
        )

    async def resolve_stream(self, track: Track) -> ResolvedStream:
        """Holt kurz vor dem Abspielen eine frische Audio-Stream-URL über yt-dlp."""
        return await asyncio.to_thread(self._resolve_stream_sync, track)

    def _resolve_stream_sync(self, track: Track) -> ResolvedStream:
        opts = self._base_ytdl_opts(extract_flat=False)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(track.query, download=False)
        except Exception as exc:
            raise SourceError(
                f"Audio-Stream für '{track.title}' konnte nicht geladen werden: {exc}"
            ) from exc

        if not info:
            raise SourceError(f"Kein Audio-Stream für '{track.title}' gefunden.")

        if "entries" in info:
            entries = [e for e in (info.get("entries") or []) if e]
            if not entries:
                raise SourceError(f"Kein YouTube-Treffer für '{track.title}' gefunden.")
            info = entries[0]

        stream_url = info.get("url")
        if not stream_url:
            raise SourceError(f"Ungültige Stream-URL für '{track.title}'.")

        duration = info.get("duration")
        return ResolvedStream(
            stream_url=stream_url,
            title=track.title if track.source == "spotify" else (info.get("title") or track.title),
            webpage_url=track.webpage_url or info.get("webpage_url"),
            duration=track.duration if track.duration is not None else (int(duration) if duration else None),
            thumbnail=track.thumbnail or info.get("thumbnail"),
        )
