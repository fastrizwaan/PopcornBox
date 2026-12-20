<div align="center">
  <img src="data/icons/scalable/apps/io.github.fastrizwaan.PopcornBox.svg" alt="PopcornBox logo" width="112" height="112">
  <h1>PopcornBox</h1>
  <p>Discover, organize and play movies, series and anime on Linux.<br>
  A GTK4 / Libadwaita app with a built-in MPV player and support for Stremio-compatible addons.</p>
</div>

![Home](screenshots/home.webp)

| | |
|:---:|:---:|
| ![Discover](screenshots/discover.webp)<br>**Discover** | ![Search](screenshots/search.webp)<br>**Search** |
| ![Movie details](screenshots/movie.webp)<br>**Movie details** | ![Series and episodes](screenshots/series.webp)<br>**Series and episodes** |

![Player](screenshots/player.webp)

## Features

- **Discover:** browse movies, series and anime, and filter by type, genre, year, language, country and network.
- **Search:** search all your catalogs at once.
- **Library:** favorites, history, watched, continue watching and downloads.
- **Player:** hardware decoding, audio and subtitle tracks, subtitle search, chapters, resume and next-episode autoplay.
- **Local files:** play your own videos, folders, URLs and playlists.
- **Extensible:** Stremio addons, Nuvio plugins, CloudStream repositories and your own Python plugins.
- **Sync:** optional Stremio or Nuvio account sync.

Movie and series catalogs from [TMDB](https://www.themoviedb.org/) work out of the box. PopcornBox does not host or provide any streams and ships no stream plugins; streams come only from the addons and plugins you choose to install. Plugins are third-party code, so only install ones you trust.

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
