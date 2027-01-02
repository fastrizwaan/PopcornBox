<div align="center">
  <img src="data/icons/scalable/apps/io.github.fastrizwaan.PopcornBox.svg" alt="PopcornBox logo" width="112" height="112">
  <h1>PopcornBox</h1>
  <p>Discover movies, series and anime on Linux.<br>
  A native GTK4 and Libadwaita app with an mpv-powered player and support for addons.</p>
</div>

![Home](screenshots/home.webp)

| | |
|:---:|:---:|
| ![Discover](screenshots/discover.webp)<br>**Discover** | ![Search](screenshots/search.webp)<br>**Search** |
| ![Movie details](screenshots/movie.webp)<br>**Movie details** | ![Series and episodes](screenshots/series.webp)<br>**Series and episodes** |

![Player](screenshots/player.webp)

## Features

- **Discover:** built-in movie and series catalogs from [TMDB](https://www.themoviedb.org/), filtered by genre, year, language, country and network. Addons can add more, such as anime and live TV.
- **Search:** find titles across your catalogs by name or by IMDb/TMDB ID or link, and find people.
- **Library:** favorites, history, watched titles and Continue Watching, with optional Stremio account sync.
- **Player:** hardware decoding, seek previews, chapters, subtitle search, automatic subtitle sync, volume normalization, intro and credits skipping, and next-episode autoplay.
- **Local playback:** open your own files, folders, URLs and playlists.
- **Content filters:** hide adult titles or turn on Kids Safe Mode.
- **Languages:** interface fully translated into 24 languages.
- **Backup:** save and restore your addons, plugins, library and settings.

## Disclaimer

PopcornBox is a media player and catalog browser. It does not host, provide,
index or link to any video content, and it comes with no stream sources.

- Addons and plugins are made by third parties and are not affiliated with or
  endorsed by PopcornBox, including any that use its name.
- You are responsible for what you install and watch. Only use sources you
  have the right to access, and follow the copyright laws of your country.

## Install

Download it from the [latest release](https://github.com/fastrizwaan/PopcornBox/releases/latest), for x86_64 or ARM (aarch64):

- **Flatpak:** `flatpak install --user PopcornBox-<version>-<arch>.flatpak`. Flatpak installs the GNOME 51 runtime from Flathub if needed.
- **AppImage:** make it executable and run it: `chmod +x PopcornBox-<version>-<arch>.AppImage`. Custom and CloudStream plugins run in a bubblewrap sandbox; on systems that don't allow one, they are off.
- **Tarball:** `popcornbox-<version>-<arch>.tar.gz` holds the app's files, for repackaging.

### Build from source

PopcornBox is built as a Flatpak. You need `flatpak`, `flatpak-builder` and the GNOME 51 runtime and SDK:

```bash
git clone https://github.com/fastrizwaan/PopcornBox.git
cd PopcornBox
./build_bundle.sh
flatpak run io.github.fastrizwaan.PopcornBox
```

#### Flatpak bundle

To share the installed build as a single file, run this after building:

```bash
flatpak build-bundle ~/.local/share/flatpak/repo io.github.fastrizwaan.PopcornBox.flatpak io.github.fastrizwaan.PopcornBox
```

Install it on another computer with:

```bash
flatpak install --user io.github.fastrizwaan.PopcornBox.flatpak
```

### Engine without the window

The catalogs, search, addons, plugins and library also run without GTK, as a local service for other interfaces:

```bash
python3 -m src.engine_server --data DIR --cache DIR
```

It prints its port and access token, then answers `POST /v1/call`. The methods are in [`src/engine.py`](src/engine.py).
It finds streams; playing them is up to the interface.

## Credits

- The CloudStream bridge includes code adapted from [Devuz](https://github.com/devadobe11-pixel/Devuz) and [Stream Goat](https://github.com/sherazi5110/stream-goat); see its [NOTICE](cloudstream-bridge/NOTICE.md).
- Movie and series data and images come from [TMDB](https://www.themoviedb.org/). This product uses the TMDB API but is not endorsed or certified by TMDB.
- Streaming availability data is provided by [JustWatch](https://www.justwatch.com/) through TMDB.
- Intro and credits times come from [AniSkip](https://github.com/aniskip/aniskip-extension), [IntroDB](https://introdb.app/) and [TheIntroDB](https://theintrodb.org/), with anime details from [Kitsu](https://kitsu.app/).
- Subtitles come from [OpenSubtitles](https://www.opensubtitles.org/) through its Stremio addon.
- Developed with the help of AI coding assistants: Claude, Gemini, DeepSeek and Qwen.
- Player screenshot: *Sintel*, © Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).

## License

[GPL-3.0-or-later](LICENSE) · [Report an issue](https://github.com/fastrizwaan/PopcornBox/issues)
