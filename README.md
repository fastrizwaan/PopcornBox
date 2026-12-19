<div align="center">
  <img src="data/icons/scalable/apps/io.github.fastrizwaan.PopcornBox.svg" alt="PopcornBox logo" width="128" height="128">
  <h1>PopcornBox 4.0</h1>
</div>

A Linux media client for discovering and playing movies, series, anime, and other media through Stremio-compatible addons. PopcornBox combines catalog browsing, search, a local library, and an integrated MPV-based player in a GTK4 and Libadwaita desktop app.

## Features

### Discover and search

- Browse Home and Discover feeds built from installed addon catalogs.
- Browse movies, series, anime, live TV, and other catalog types when supported by your addons.
- Filter Discover by media type, addon catalog, section, genre, year, language, and country.
- Use **Unique** to combine matching catalog results while removing duplicates. Discover opens with Unique enabled by default.
- Search while filtering. Search checks titles across addon catalogs, handles punctuation and Unicode in search terms, supports title-only matching, and loads additional pages as you scroll.
- Use the separate search view to search available catalogs and browse results by media type.
- Direct stream results are checked against the complete title in order using consistent punctuation and symbol normalization, to avoid unrelated matches. Torrent retrieval keeps its separate existing matching behavior.

### Library and addons

- Keep Favorites, History, Watched, and Continue Watching lists, with progress saved for playback.
- Search and filter local library lists by media type.
- Share a title from its details page: copy a message with its IMDb, TMDB, Stremio and Nuvio links, send it through WhatsApp Web, Telegram, X, Facebook, Reddit, or email, or copy any single link.
- Open `stremio://` and `nuvio://` title links (for example `nuvio://meta?type=movie&id=tt0111161`) straight into PopcornBox's details page.
- Browse Community, Official, and Stremio-Addons.net directories to find compatible addons; install by manifest URL and import or export addon configurations.
- Install Nuvio plugin repositories and search results from plugins that provide a search handler.
- Add your own Python plugins for streams and browsable catalogs: drop `.py` files into the plugins folder, or import a `.py` or `.zip` from a file or a URL (`https://`, `file://`, or a GitHub file link) under **Preferences → Custom Plugins**. Each plugin's Stream and Catalog roles can be switched on and off separately. PopcornBox ships no plugins; the plugins folder's `README.txt` documents how to write one.
- Install CloudStream repositories and their `.cs3` provider plugins under **Addons/Plugins → CloudStream**: their home-page sections appear as Discover rows, their search joins the app search, and their links join the stream list (for other titles only when the provider page names the same IMDb or TMDb id). Plugins run in a Java sidecar (`cloudstream-bridge/`, self-contained; it includes code adapted from [Devuz](https://github.com/devadobe11-pixel/Devuz) and [Stream Goat](https://github.com/sherazi5110/stream-goat), credited in its NOTICE.md); plugins whose own settings screens need Android parts still load.
- Optionally sync supported library, playback progress, and addon data with a connected Stremio or Nuvio account.
- Manage downloads and resume saved playback sessions.

### Playback

- Play streams from addons, torrent-backed streams, local video files, folders, URLs, and playlists.
- Use the integrated MPV-based player with hardware decoding when available.
- Select audio and subtitle tracks, load external tracks, search for subtitles, and navigate chapters.
- Adjust playback and picture options such as volume, speed, brightness, contrast, zoom, and aspect ratio.
- Resume playback and optionally play the next episode automatically.
- Integrate with desktop media controls through MPRIS.

### Safety

- Nuvio scrapers run in a Deno sandbox with network access only: no file system, environment, or subprocess access. They cannot reach PopcornBox's own stream servers, and with DNS-over-HTTPS off they cannot reach any service on `127.0.0.1`/`localhost`.
- CloudStream plugins are third-party Java code. They run in a separate process, sandboxed by `flatpak-spawn --sandbox` when the Flatpak portal allows it, with network access and only their own data folder. Only add repositories you trust.
- Custom Python plugins run with your user privileges inside the Flatpak sandbox, so PopcornBox asks before installing one. Only install plugins you trust.
- Stream, subtitle, and download URLs from addons and plugins must be `http(s)://` (or magnet links); local `file://` paths from addons are ignored. Local files open through the app's own file and playlist dialogs.
- The local servers that feed the player listen only on `127.0.0.1`, reject requests addressed to any other host name, and use random session tokens, so web pages cannot read your streams.

## Install or build

PopcornBox is packaged as a Flatpak. To build and install the current source locally, use a Linux system with Flatpak, Flatpak Builder, and the GNOME 51 runtime/SDK available:

```bash
git clone https://github.com/fastrizwaan/PopcornBox.git
cd PopcornBox
./build_bundle.sh
```

Then launch it with:

```bash
flatpak run io.github.fastrizwaan.PopcornBox
```

The build script uses the project Flatpak manifest and installs the app for your user; it first installs the `org.freedesktop.Sdk.Extension.openjdk21//26.08` SDK extension if it is missing. flatpak-builder builds the CloudStream bridge and its trimmed Java runtime (`cloudstream-bridge/install.sh`) offline, with the extension's Gradle and the Maven artifacts listed (URL and sha256) in `cloudstream-bridge/maven-sources.json`, which flatpak-builder downloads once. To build directly instead, pack the bridge source first:

```bash
./cloudstream-bridge/tools/pack-source.sh
flatpak-builder --user --install --force-clean --disable-rofiles-fuse \
  build-dir build-aux/flatpak/io.github.fastrizwaan.PopcornBox.json
```

### Flatpak bundle
```bash
flatpak build-bundle ~/.local/share/flatpak/repo io.github.fastrizwaan.PopcornBox.flatpak io.github.fastrizwaan.PopcornBox

```

## Project details

- **Version:** 4.0
- **Platform:** GNU/Linux (Flatpak)
- **UI:** Python, GTK4, Libadwaita
- **Playback:** MPV with libtorrent-backed streaming support
- **License:** GPL-3.0-or-later

Addon catalogs and streams are provided by the addons you choose to install. Availability and metadata can vary between providers.

## AI assistance

PopcornBox is developed with the help of AI coding assistants, which were used for writing, refactoring, debugging, testing and reviewing code:

- Claude Opus 5.5
- Gemini Flash 3.8
- Gemini Hydrogen
- DeepSeek 4.1
- Qwen 3.7

## Links

- [Source code](https://github.com/fastrizwaan/PopcornBox)
- [Report an issue](https://github.com/fastrizwaan/PopcornBox/issues)
