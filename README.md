# 🎵 Discord Music Bot (YouTube & Spotify)

Ein moderner Discord-Musikbot in Python (`discord.py` + `yt-dlp` + `spotipy`) mit Slash-Commands, Warteschlange, Loop, Shuffle, Lautstärke-Regelung und fertigem `Dockerfile` für 24/7 Cloud-Hosting.

## ✨ Features

- **YouTube**: Einzelne Videos, YouTube-Music-Links, Playlists und direkte Textsuche (`/play Daft Punk One More Time`)
- **Spotify**: Einzelne Tracks (funktioniert sogar **ohne** Spotify-API-Key!), sowie komplette **Alben & Playlists** (mit kostenlosem Spotify Client ID & Secret)
- **Slash-Commands**: `/play`, `/pause`, `/resume`, `/skip`, `/stop`, `/queue`, `/nowplaying`, `/volume`, `/shuffle`, `/loop`, `/remove`, `/leave`, `/help`
- **Auto-Disconnect**: Verlässt den Voice-Channel automatisch nach 5 Minuten Inaktivität oder wenn niemand mehr im Channel ist
- **24/7 Hosting-Ready**: Enthält `Dockerfile`, `Procfile` und einen optionalen HTTP-Healthcheck (`PORT`)

---

## ⚠️ Wichtig: Warum GitHub allein den Bot nicht 24/7 online hält

**GitHub speichert nur deinen Code** – es führt keine Discord-Bots dauerhaft aus.
Damit dein Bot wirklich **24/7 online** ist, machst du 2 Schritte:
1. Du lädst diesen Ordner in ein **GitHub-Repository** hoch.
2. Du verbindest dieses GitHub-Repository mit einem **Cloud-Hoster** (z.B. **Railway**, **Koyeb**, **Fly.io**, **Render** oder einem günstigen **VPS**), der das enthaltene `Dockerfile` automatisch startet und rund um die Uhr laufen lässt.

Jedes Mal, wenn du später Änderungen auf GitHub hochlädst, aktualisiert der Hoster den Bot automatisch!

---

## 🛠️ Schritt 1: Discord Bot erstellen

1. Öffne das [Discord Developer Portal](https://discord.com/developers/applications) und klicke auf **New Application**.
2. Gehe links auf **Bot** → **Reset Token** und kopiere dir den **Bot-Token** (geheim halten!).
3. Gehe auf **OAuth2 → URL Generator**:
   - Scopes: `bot`, `applications.commands`
   - Bot Permissions: `Connect`, `Speak`, `View Channels`, `Send Messages`, `Embed Links`
4. Öffne die generierte URL im Browser und lade den Bot auf deinen Server ein.

---

## 🟢 Schritt 2: Spotify API einrichten (optional, für Playlists & Alben)

Einzelne Spotify-Tracks funktionieren bereits ohne Einrichtung. Wenn du auch **Spotify-Playlists und Alben** abspielen willst:

1. Öffne das [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) und erstelle eine neue App (kostenlos).
2. Kopiere dir **Client ID** und **Client Secret**.

---

## 🚀 Schritt 3: Auf GitHub hochladen & 24/7 hosten

> **WICHTIG:** Lade **niemals** deine `.env`-Datei mit deinem Discord-Token auf GitHub hoch! Die Datei `.gitignore` schützt dich bereits davor. Deine Tokens trägst du später direkt beim Hoster als **Environment Variables** ein.

### Auf GitHub hochladen
1. Erstelle auf [github.com](https://github.com/new) ein neues Repository (am besten **Private**).
2. Lade alle Dateien aus diesem Ordner hoch (entweder über **GitHub Desktop**, die GitHub-Weboberfläche „uploading an existing file“ oder per `git push`).

### 24/7 Hosten (mit Docker direkt aus GitHub)
Da dieses Projekt ein fertiges **`Dockerfile`** (inkl. Python + FFmpeg) mitbringt, kannst du das GitHub-Repo direkt bei einem Hoster verknüpfen:

- **Railway** ([railway.com](https://railway.com)): *New Project → Deploy from GitHub Repo* → Erkennt das `Dockerfile` automatisch.
- **Koyeb** ([koyeb.com](https://www.koyeb.com)): *Create Service → GitHub* → Builder: **Dockerfile**.
- **Fly.io** ([fly.io](https://fly.io)): Mit `fly launch` direkt aus dem Ordner deployen.

Trage beim Hoster unter **Variables / Environment Variables** ein:
- `DISCORD_TOKEN` = dein Discord Bot Token
- `SPOTIFY_CLIENT_ID` = *(optional)* deine Spotify Client ID
- `SPOTIFY_CLIENT_SECRET` = *(optional)* dein Spotify Client Secret

---

## 💻 Lokal auf Windows testen

1. **FFmpeg installieren** (einmalig in PowerShell):
   ```powershell
   winget install Gyan.FFmpeg
   ```
   *(Danach PowerShell einmal neu starten.)*

2. **Abhängigkeiten installieren**:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. **`.env` Datei erstellen**:
   Kopiere `.env.example` zu `.env` und trage deinen `DISCORD_TOKEN` ein.

4. **Bot starten**:
   ```powershell
   python bot.py
   ```
