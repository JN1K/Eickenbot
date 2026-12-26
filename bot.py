from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from music import GuildPlayer, LoopMode, build_now_playing_embed
from sources import MediaResolver, SourceError

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("music-bot")


class MusicBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.voice_states = True

        prefix = os.getenv("COMMAND_PREFIX", "!")
        super().__init__(command_prefix=prefix, intents=intents, help_command=None)

        self.resolver = MediaResolver()
        self.players: dict[int, GuildPlayer] = {}
        self._health_runner: Optional[web.AppRunner] = None

    def get_player(self, guild: discord.Guild) -> GuildPlayer:
        player = self.players.get(guild.id)
        if player is None:
            player = GuildPlayer(self, guild, self.resolver)
            self.players[guild.id] = player
        return player

    async def setup_hook(self) -> None:
        await self._start_health_server()
        synced = await self.tree.sync()
        logger.info("%d Slash-Commands synchronisiert.", len(synced))

    async def _start_health_server(self) -> None:
        """Optionaler HTTP-Healthcheck für Cloud-Hoster (z.B. Render, Koyeb, Fly.io)."""
        port_raw = os.getenv("PORT", "").strip()
        if not port_raw:
            return
        try:
            port = int(port_raw)
        except ValueError:
            logger.warning("Ungültiger PORT-Wert '%s' – Healthcheck übersprungen.", port_raw)
            return

        app = web.Application()
        app.router.add_get("/", lambda _: web.Response(text="Discord Music Bot läuft!"))
        app.router.add_get("/health", lambda _: web.Response(text="ok"))

        self._health_runner = web.AppRunner(app)
        await self._health_runner.setup()
        site = web.TCPSite(self._health_runner, "0.0.0.0", port)
        await site.start()
        logger.info("Healthcheck-Server aktiv auf Port %d", port)

    async def close(self) -> None:
        for player in list(self.players.values()):
            await player.disconnect()
        if self._health_runner:
            await self._health_runner.cleanup()
        await super().close()

    async def on_ready(self) -> None:
        assert self.user is not None
        logger.info("Eingeloggt als %s (ID: %s)", self.user, self.user.id)
        spotify_status = "aktiv (API)" if self.resolver.spotify else "Fallback (nur Einzeltracks)"
        logger.info("Spotify-Modus: %s", spotify_status)
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.listening,
                name="/play | YouTube & Spotify",
            )
        )

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Trennt den Bot automatisch, wenn er allein im Voice-Channel zurückbleibt."""
        if member.bot:
            return
        vc = member.guild.voice_client
        if not isinstance(vc, discord.VoiceClient) or not vc.is_connected():
            return
        if before.channel != vc.channel:
            return

        non_bots = [m for m in vc.channel.members if not m.bot]
        if not non_bots:
            await asyncio.sleep(30)
            vc = member.guild.voice_client
            if isinstance(vc, discord.VoiceClient) and vc.is_connected():
                if not [m for m in vc.channel.members if not m.bot]:
                    player = self.players.get(member.guild.id)
                    if player:
                        await player.disconnect()


bot = MusicBot()


async def _ensure_voice(interaction: discord.Interaction) -> Optional[discord.VoiceClient]:
    """Stellt sicher, dass der User im Voice-Channel ist und verbindet den Bot."""
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        await interaction.followup.send(
            "❌ Dieser Befehl funktioniert nur auf einem Server.", ephemeral=True
        )
        return None

    user_voice = interaction.user.voice
    if user_voice is None or user_voice.channel is None:
        await interaction.followup.send(
            "❌ Bitte geh zuerst in einen Voice-Channel!", ephemeral=True
        )
        return None

    target_channel = user_voice.channel
    vc = interaction.guild.voice_client

    if isinstance(vc, discord.VoiceClient) and vc.is_connected():
        if vc.channel != target_channel:
            if vc.is_playing() or vc.is_paused():
                await interaction.followup.send(
                    f"❌ Ich spiele bereits Musik in **{vc.channel.name}**.",
                    ephemeral=True,
                )
                return None
            await vc.move_to(target_channel)
        return vc

    try:
        return await target_channel.connect(self_deaf=True)
    except discord.Forbidden:
        await interaction.followup.send(
            "❌ Mir fehlen die Berechtigungen, um deinem Voice-Channel beizutreten.",
            ephemeral=True,
        )
        return None
    except Exception as exc:
        await interaction.followup.send(
            f"❌ Konnte nicht mit dem Voice-Channel verbinden: {exc}",
            ephemeral=True,
        )
        return None


@bot.tree.command(
    name="play",
    description="Spielt einen YouTube- oder Spotify-Link bzw. eine Suchanfrage ab.",
)
@app_commands.describe(query="YouTube-Link, Spotify-Link (Track/Album/Playlist) oder Suchbegriff")
async def play_cmd(interaction: discord.Interaction, query: str) -> None:
    await interaction.response.defer()

    vc = await _ensure_voice(interaction)
    if vc is None or interaction.guild is None:
        return

    player = bot.get_player(interaction.guild)
    if isinstance(interaction.channel, discord.abc.Messageable):
        player.text_channel = interaction.channel

    try:
        tracks, collection_name = await bot.resolver.resolve_query(
            query,
            requester_id=interaction.user.id,
            requester_name=interaction.user.display_name,
        )
    except SourceError as exc:
        await interaction.followup.send(f"❌ {exc}")
        return
    except Exception as exc:
        logger.exception("Fehler bei /play")
        await interaction.followup.send(f"❌ Unerwarteter Fehler: {exc}")
        return

    await player.enqueue(tracks)

    if collection_name:
        await interaction.followup.send(
            f"✅ **{len(tracks)} Tracks** aus **{collection_name}** zur Warteschlange hinzugefügt!"
        )
    else:
        track = tracks[0]
        title_text = (
            f"[{track.title}]({track.webpage_url})"
            if track.webpage_url
            else f"**{track.title}**"
        )
        await interaction.followup.send(
            f"✅ Zur Warteschlange hinzugefügt: {title_text} (`{track.format_duration()}`)"
        )


@bot.tree.command(name="pause", description="Pausiert die aktuelle Wiedergabe.")
async def pause_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    if player.pause():
        await interaction.response.send_message("⏸️ Wiedergabe pausiert.")
    else:
        await interaction.response.send_message(
            "❌ Es läuft gerade nichts.", ephemeral=True
        )


@bot.tree.command(name="resume", description="Setzt die pausierte Wiedergabe fort.")
async def resume_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    if player.resume():
        await interaction.response.send_message("▶️ Wiedergabe fortgesetzt.")
    else:
        await interaction.response.send_message(
            "❌ Die Wiedergabe ist nicht pausiert.", ephemeral=True
        )


@bot.tree.command(name="skip", description="Überspringt den aktuellen Track.")
async def skip_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    skipped = player.current.title if player.current else None
    if player.skip():
        await interaction.response.send_message(
            f"⏭️ Übersprungen: **{skipped}**" if skipped else "⏭️ Übersprungen."
        )
    else:
        await interaction.response.send_message(
            "❌ Es läuft gerade kein Track.", ephemeral=True
        )


@bot.tree.command(
    name="stop",
    description="Stoppt die Musik und leert die gesamte Warteschlange.",
)
async def stop_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    player.clear_and_stop()
    await interaction.response.send_message("⏹️ Wiedergabe gestoppt und Warteschlange geleert.")


@bot.tree.command(name="leave", description="Verlässt den Voice-Channel.")
async def leave_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    await player.disconnect()
    await interaction.response.send_message("👋 Voice-Channel verlassen.")


@bot.tree.command(name="nowplaying", description="Zeigt den aktuell laufenden Track.")
async def nowplaying_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    if not player.current:
        await interaction.response.send_message(
            "❌ Es läuft gerade kein Track.", ephemeral=True
        )
        return
    embed = build_now_playing_embed(player.current, player.volume, player.loop_mode)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="queue", description="Zeigt die aktuelle Warteschlange.")
async def queue_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)

    if not player.current and not player.queue:
        await interaction.response.send_message("📭 Die Warteschlange ist leer.")
        return

    embed = discord.Embed(title="📜 Warteschlange", color=discord.Color.blurple())
    if player.current:
        embed.add_field(
            name="🎵 Läuft gerade",
            value=f"**{player.current.title}** (`{player.current.format_duration()}`)",
            inline=False,
        )

    if player.queue:
        lines = []
        for idx, track in enumerate(list(player.queue)[:15], start=1):
            lines.append(f"`{idx}.` **{track.title}** (`{track.format_duration()}`)")
        if len(player.queue) > 15:
            lines.append(f"\n*... und {len(player.queue) - 15} weitere Tracks*")
        embed.add_field(name="Als Nächstes", value="\n".join(lines), inline=False)

    embed.set_footer(
        text=f"Insgesamt {len(player.queue)} in der Warteschlange • Loop: {player.loop_mode.value}"
    )
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="volume", description="Ändert die Lautstärke (0 bis 100%).")
@app_commands.describe(percent="Lautstärke in Prozent (0 - 100)")
async def volume_cmd(
    interaction: discord.Interaction,
    percent: app_commands.Range[int, 0, 100],
) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    player.set_volume(percent)
    await interaction.response.send_message(f"🔊 Lautstärke auf **{percent}%** gesetzt.")


@bot.tree.command(name="shuffle", description="Mischt die aktuelle Warteschlange.")
async def shuffle_cmd(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    if len(player.queue) < 2:
        await interaction.response.send_message(
            "❌ Es müssen mindestens 2 Tracks in der Warteschlange sein.",
            ephemeral=True,
        )
        return
    player.shuffle()
    await interaction.response.send_message("🔀 Warteschlange gemischt!")


@bot.tree.command(name="loop", description="Ändert den Wiederholungsmodus.")
@app_commands.describe(mode="Aus, aktueller Track oder gesamte Warteschlange")
@app_commands.choices(
    mode=[
        app_commands.Choice(name="Aus", value="aus"),
        app_commands.Choice(name="Track wiederholen", value="track"),
        app_commands.Choice(name="Warteschlange wiederholen", value="queue"),
    ]
)
async def loop_cmd(
    interaction: discord.Interaction,
    mode: app_commands.Choice[str],
) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    player.loop_mode = LoopMode(mode.value)
    await interaction.response.send_message(
        f"🔁 Loop-Modus auf **{mode.name}** gesetzt."
    )


@bot.tree.command(name="remove", description="Entfernt einen Track aus der Warteschlange.")
@app_commands.describe(position="Position aus /queue (z.B. 1)")
async def remove_cmd(
    interaction: discord.Interaction,
    position: app_commands.Range[int, 1, 100],
) -> None:
    if not interaction.guild:
        return
    player = bot.get_player(interaction.guild)
    removed = player.remove(position)
    if removed:
        await interaction.response.send_message(
            f"🗑️ Entfernt: **{removed.title}**"
        )
    else:
        await interaction.response.send_message(
            "❌ Ungültige Position in der Warteschlange.", ephemeral=True
        )


@bot.tree.command(name="help", description="Zeigt alle verfügbaren Musik-Befehle.")
async def help_cmd(interaction: discord.Interaction) -> None:
    embed = discord.Embed(
        title="🎧 Discord Music Bot – Hilfe",
        description="Unterstützt **YouTube** (Videos, Playlists, Suche) und **Spotify** (Tracks, Alben, Playlists).",
        color=discord.Color.blurple(),
    )
    commands_list = [
        ("`/play <query>`", "Spielt einen YouTube-/Spotify-Link oder Suchbegriff ab"),
        ("`/pause` / `/resume`", "Pausiert oder setzt die Wiedergabe fort"),
        ("`/skip`", "Überspringt den aktuellen Track"),
        ("`/stop`", "Stoppt die Musik und leert die Warteschlange"),
        ("`/queue`", "Zeigt die aktuelle Warteschlange"),
        ("`/nowplaying`", "Zeigt Infos zum laufenden Track"),
        ("`/volume <0-100>`", "Stellt die Lautstärke ein"),
        ("`/shuffle`", "Mischt die Warteschlange"),
        ("`/loop`", "Wiederholt Track, Warteschlange oder aus"),
        ("`/remove <nr>`", "Entfernt einen Song aus der Warteschlange"),
        ("`/leave`", "Verlässt den Voice-Channel"),
    ]
    for name, desc in commands_list:
        embed.add_field(name=name, value=desc, inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "FEHLER: DISCORD_TOKEN ist nicht gesetzt! "
            "Lege eine .env Datei an (siehe .env.example) oder setze die Umgebungsvariable beim Hoster."
        )
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
