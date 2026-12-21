<div align="center">
  <img src="data/icons/scalable/apps/io.github.fastrizwaan.PopcornBox.svg" alt="PopcornBox logo" width="112" height="112">
  <h1>PopcornBox</h1>
  <p>Discover and play movies, series and anime on Linux.<br>
  A GTK4 / Libadwaita app with a built-in mpv player, extensible with addons and plugins.</p>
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
- **Streams:** direct, HLS and torrent streams, filtered by audio language, resolution and provider. If one fails, the next is tried.
- **Player:** hardware decoding, seek previews, chapters, subtitle search, volume normalization, intro and credits skipping, and next-episode autoplay.
- **Downloads:** save movies, episodes or whole seasons.
- **Local playback:** open your own files, folders, URLs and playlists.
- **Content filters:** hide adult titles or turn on Kids Safe Mode.
- **Languages:** interface fully translated into 24 languages.
- **Backup:** save and restore your addons, plugins, library and settings.

## Addons and plugins

PopcornBox does not host or provide streams. They come only from what you install:

- Stremio addons
- Nuvio plugins
- CloudStream repositories
- Your own Python plugins

Plugins are third-party code, so only install ones you trust.

## Install

PopcornBox is built as a Flatpak. You need `flatpak`, `flatpak-builder` and the GNOME 51 runtime and SDK:

```bash
git clone https://github.com/fastrizwaan/PopcornBox.git
cd PopcornBox
./build_bundle.sh
flatpak run io.github.fastrizwaan.PopcornBox
```

### Flatpak bundle

To share the installed build as a single file, run this after building:

```bash
flatpak build-bundle ~/.local/share/flatpak/repo io.github.fastrizwaan.PopcornBox.flatpak io.github.fastrizwaan.PopcornBox
```

Install it on another computer with:

```bash
flatpak install --user io.github.fastrizwaan.PopcornBox.flatpak
```

## Credits

- The CloudStream bridge includes code adapted from [Devuz](https://github.com/devadobe11-pixel/Devuz) and [Stream Goat](https://github.com/sherazi5110/stream-goat); see its [NOTICE](cloudstream-bridge/NOTICE.md).
- Movie and series data and images come from [TMDB](https://www.themoviedb.org/). This product uses the TMDB API but is not endorsed or certified by TMDB.
- Streaming availability data is provided by [JustWatch](https://www.justwatch.com/) through TMDB.
- Developed with the help of AI coding assistants: Claude, Gemini, DeepSeek and Qwen.
- Player screenshot: *Sintel*, © Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).

## License

[GPL-3.0-or-later](LICENSE) · [Report an issue](https://github.com/fastrizwaan/PopcornBox/issues)
