================================================================================
POPCORNBOX - AI AGENT ARCHITECTURE, WORKFLOW & PERFORMANCE MANUAL
================================================================================

This document provides mandatory architecture details, repository layout, build
workflows, design patterns, and performance standards for AI coding assistants
working on the PopcornBox codebase. Read this first to avoid token-heavy scans.

--------------------------------------------------------------------------------
1. PROJECT OVERVIEW & ARCHITECTURE
--------------------------------------------------------------------------------
PopcornBox is a modern, responsive streaming client built with GTK4 and Libadwaita
(Python). It aggregates media (Movies, Series, Anime) via Stremio addons, provides
bit-torrent streaming via libtorrent, and handles high-performance video playback
via MPV (python-mpv).

Key Source Files (`src/`):
- `src/window.py`:
  Core application window (`PopcornBoxWindow`): the GTK template class with its
  `Template.Child` widgets, `@Gtk.Template.Callback` handlers, `__init__`,
  actions, widget setup and `do_close_request`. Everything else
  is inherited from feature mixins (plain Python classes listed before
  `Adw.ApplicationWindow` in the bases), one module each:
    `window_player_ui.py`     fullscreen/OSD, track menus, switching streams, progress, chapters
    `window_player_dialogs.py` open/add dialogs: files, folders, subtitles, audio, URLs, sessions
    `window_seek_preview.py`  the seek bar's thumbnail preview player
    `window_tracks.py`        audio/subtitle preferences, external subtitles, sub delay, audio switching
    `window_player_input.py`  play/pause, seeking, loop/shuffle, drag-and-drop, keys/mouse, GL render area
    `window_catalogs.py`      initial catalog load, background refresh triggers, fetch cancellation
    `window_discover_filters.py` the Discover filter toolbar: building it, filter changes, reloading the grid
    `window_library_filters.py` library sort/genre dropdowns
    `window_discover_search.py` Discover results search, quick filter, people toggle, empty state
    `window_discover_dropdowns.py` filling the Discover dropdowns from what the catalog supports
    `window_unique.py`        the deduplicated Unique view: toggling, scrolling, person cards
    `window_unique_batches.py` loading the Unique view's batches and delivering their cards
    `window_grid_resume.py` carrying on with a Unique / See All grid that was left while loading
    `title_ratings.py`     age rating of a card known only by name and year (same-name films)
    `title_identity.py`    which TMDb title a plugin card is: picked, by its page, or by name
    `title_identity_dialog.py` the "Wrong title?" dialog
    `title_search_entry.py`    the title search on the cast and studio pages
    `window_content.py`       See All grid, Continue Watching activation, flowbox, opening details
    `window_discover.py`      Home/Discover feed: refreshing, cached views, scrolling for more
    `window_discover_batches.py` loading the feed's rows in batches on a worker thread
    `window_discover_rows.py` filling a row: cards, TMDB pages, topping up stacked rows
    `window_card_layout.py`   card sizes, stacked rows and reflow on resize, restyling cards
    `window_discover_catalogs.py` the Home/Discover catalog list and its order
    `window_continue_watching.py` Continue Watching row, its grid and background refresh
    `window_discover_loading.py` Home/Discover loading screen, feed reveal, empty state
    `window_home_hero.py`     Home hero banner: slides, attaching, height fit
    `window_menus.py`         category menu models
    `window_playback.py`      starting a stream in mpv, YouTube safe mode
    `window_play_queue.py`    building a title's stream queue and playing its current stream
    `window_player_close.py`  closing the player and returning to the page it came from
    `window_player_loading.py` loading overlay, loading watchdogs, wrong-file check
    `window_failover.py`      failover queue, stall detection, next stream, streams exhausted
    `window_subtitles.py`     subtitle discovery and injection during playback
    `window_track_save.py`    saving the shown subtitle or the audio (done by `clips.py`)
    `download_checks.py`      what is no video (pages, DRM, live), and DASH manifests
    `subtitle_sidecars.py`    the subtitles saved next to a downloaded video
    `window_next_episode.py`  next-episode banner/autoplay/prefetch, skip segments, EOF
    `window_addons.py`        Addons page
    `window_plugins.py`       Nuvio and custom plugin pages
    `window_navigation.py`    back navigation, import/export, backup/restore, local library pages
    `window_search.py`        header and Discover search
    `window_header.py`        header bar app icon, section buttons, Discover filter row, spinner slots
    `window_close.py`         close cleanup: stop background work, save progress, shut mpv down
    `window_observers.py`     mpv event callbacks, property observers and message handlers
  `window_common.py` holds the module-level constants, stream-ranking helpers and
  GL entry points; `window.py` re-exports them so `src.window.<name>` still works.
- `src/details_page.py` & its mixins:
  `MovieDetailsPage` (re-exported from `window.py`): `__init__`, `build_ui`,
  loading details, collections/channels and teardown. Feature mixins, one
  module each:
    `details_stream_fetch.py` stream search: title language, provider sets and
                              tiers, a catalog's own source, provider dropdown
    `details_stream_list.py`  stream rows and summary chips, the remembered
                              stream, streams menu, resolution/audio filters
    `details_streams.py`      Watch, waiting for an episode, downloads, copying
                              a link and starting playback
    `details_layout.py`       building the page's widgets (`__init__` calls its
                              `_build_*` steps in order)
    `details_episodes.py`     season switcher, episode rows, the picked episode,
                              the Download Season button
    `details_streams_panel.py` showing the streams panel, audio/quality filters,
                              the gate that delays the first stream search
    `details_actions.py`      share, favourite/watched, Continue/Restart/Best
                              stream and stream history, trailer
    `details_hero.py`         rating badges, title logo, hero fit, facts lookup
    `details_credits.py`      cast, crew, companies, More Like This
- MODULE LAYOUT RULES (window and details page mixins; module size applies
  to every file in `src/`):
  - Template children, template callbacks, `__init__` (the only `super()` user),
    GObject vfuncs (`do_*`) and class constants stay on `PopcornBoxWindow`.
  - Put a new method in the mixin for its feature; keep each module under
    ~1.5k lines and split by feature when one grows past that.
  - Explicit class calls that tests rely on (`Mixin._x(self)`) name the owning
    mixin; across modules use `from . import window_x` + `window_x.XMixin._x(self)`
    (attribute access at call time, so mixin modules can import each other).
  - Patch names where they are looked up: e.g. a test of a `window_unique`
    method patches `src.window_unique.cancel_pending_image_downloads`.
  - Every new module goes in `popcornbox_sources` (`src/meson.build`) and, if
    it has `_()` strings, in `po/POTFILES.in`.
- `src/window.blp` & `src/window.ui`:
  Main UI layout declared in Blueprint (`.blp`) and compiled to GtkBuilder XML (`.ui`).
  Contains headerbars, search bars, `library_stack`, details views, and controls.
  Stack sizing: `main_stack` and `library_stack` must have `hhomogeneous: false` and
  `vhomogeneous: false` so wide child views do not inflate bounds of compact views or player.
- `src/style.css`:
  Global GTK4 CSS stylesheets (dark theme, cards, headers, buttons, player OSD).
- `src/api.py`:
  Stremio protocol client and the app's single API entry point: request cache
  and host pacing, provider cooldowns, addon manifests and health, catalog and
  search fetching, metadata, stream resolution and subtitle providers. Pure,
  state-free helpers live in their own modules and are re-exported by `api.py`,
  so callers keep using `api.<name>`:
    `net_utils.py`            TLS context, chunked decoding, Retry-After, URL checks, capped decompression
    `content_filters.py`      media-type, kids-safe/mature/adult, genre and country filtering
    `catalog_capabilities.py` what a catalog declares it supports (extras, genres, languages, pagination)
    `stream_types.py`         torrent/direct/YouTube classification, torrent-addon registry
    `stream_matching.py`      title matching, movie verdicts, trust order, adult/language checks
    `stream_release_names.py` release names: file names, episode tags, movie title/year matching
    `stream_processing.py`    `process_raw_streams()` and stream identity/expiry/magnet helpers
    `media_languages.py`      subtitle/audio language matching and track selection
    `metadata_utils.py`       metadata validation/merging, trailer IDs, hydration listeners
  The rest of the client is split by topic into `api_*.py` modules
  (`api_requests` cache/pacing/cooldowns, `api_dns`, `api_catalog_pages`,
  `api_addon_health`, `api_addon_resources`, `api_items`, `api_hydration`,
  `api_routes`, `api_details`, `api_stream_checks`, `api_stream_search`,
  `api_subtitles`). `api.py` keeps the code that rebinds module state with
  `global` and re-exports every moved name. Tests patch through
  `src.api.<name>`, so the split modules read every name they do not define
  themselves, and every patched name, as `_api.<name>` (`from . import api as
  _api`, imported at the bottom of each), looked up when the call runs. New
  code in those modules should do the same for anything tests patch on `api`.
  `api_stream_search._get_torrents_streamed_all` keeps the order of one
  stream search; what its steps share lives on a `_StreamSearch` object
  (`search.<name>`, in `api_stream_search_state.py`), and those steps
  (fetching from addons/plugins, catalog-first lookups, tiering, filtering)
  are its methods. A value a step needs from the search goes on `search`;
  plain locals of the function are not visible to the methods.
- `src/database.py`:
  JSON database (`data.json`) and SQLite cache (`metadata.db`) for user state:
  history, watched status, continue watching queue, favorites, downloaded items,
  cached catalogs, working streams, and addon states. Uses double-checked in-memory
  caching, O(1) set lookups for watched/favorites, and a non-blocking background
  `DbFsyncWorker` to keep all physical disk writes and `os.fsync` off the GTK main thread.
  `database.py` keeps the JSON read/write path, the writer thread and the SQLite
  connection; the rest is split by topic into `db_*.py` modules (library,
  continue watching, downloads, settings, addons, progress, working streams,
  stream history, plugin code, metadata, genres/countries, cached items,
  dropdowns, stream cache, catalog cache), all re-exported by `database.py`.
  They read shared names and module state as `_db.<name>` (`from . import
  database as _db`, imported at the bottom of each), so patches on
  `database.<name>` still reach them; module state is written the same way
  (`_db._cw_write_gen += 1`) instead of with a `global` statement.
- `src/movie_widget.py`:
  Item cards: `MovieWidget` (standard posters) and `ContinueWatchingWidget` (progress
  bars, quick play button, remove button). Handles async cover loading and caching.
  The cards' own parts live in mixins: `movie_widget_card.py` (labels, hover
  layer, favourite/watched buttons, tooltip) and `continue_watching_card.py`;
  `movie_card_parts.py` holds the overlay, logo, metric and rating helpers.
  Image loading, the blank-tile repair and anything tests patch stay in
  `movie_widget.py`.
- `src/player.py`:
  MPV player integration (`python-mpv`). Manages playback, subtitle tracks, audio
  tracks, chapter navigation, buffering states, and fullscreen OSD overlays.
- `src/libtorrent_stream.py`:
  BitTorrent sequential streaming engine: peer exchange, piece prioritizing,
  smart buffer management, and automated disk cleanup.
- `src/preferences.py` & `src/preferences.blp`:
  `Adw.PreferencesDialog` with pages (General, Playback, Streams, Subtitles,
  Downloads, Content, Addons, Storage, Account). Recompile `preferences.ui`
  after editing the `.blp`.
- `src/i18n.py` & `po/`:
  Wrap every string the user sees: `_("Loading {name}...").format(name=x)`,
  `ngettext(...)` for counts, never `_(f"...")`. Filter options, genres,
  languages, countries and catalog titles double as identifiers: keep them
  English in data, comparisons and dropdown models, and translate only what is
  drawn with `i18n.display()` (`display_expression()` for dropdowns). New ones
  go in `_VOCABULARY`. Language and country names come from iso-codes. List new
  files in `po/POTFILES.in`, then run `./update_translations.sh`.
  `tmdb_languages.py` derives the primary catalog language from the locale.
- `src/app_prefs.py` & `src/preferences_defaults.py`:
  Registry of user-changeable behaviour defaults (quality order, exit cleanup,
  subtitle auto-download, torrent limits, timeouts, history size, cache budget,
  addon/catalog order). Values live in the JSON settings (`database.get_setting`),
  so they are cheap to read from workers/atexit and included in backups. EVERY
  DEFAULT EQUALS THE OLD HARD-CODED VALUE; read prefs at call time with
  `app_prefs.get()` instead of copying them into module constants. The old
  constants (`TORRENT_METADATA_TIMEOUT_SECONDS`, `RESUME_MIN_POSITION_SECONDS`,
  ...) remain only as the documented defaults. To add a preference: register
  it with `_p(...)` in `app_prefs.py`, list its key in `GROUP_KEYS` of
  `preferences_defaults.py` (a row is generated), read it where the behaviour
  lives, and cover it in `tests/test_app_prefs.py`.
- `src/tmdb_helper.py`:
  TMDB metadata enrichment (posters, backdrops, episode descriptions, cast/crew).
  Split by topic into `tmdb_ids.py`, `tmdb_people.py`, `tmdb_discover.py`,
  `tmdb_catalogs.py`, `tmdb_search.py`, `tmdb_ratings.py` and
  `tmdb_metadata.py`; `tmdb_helper.py` keeps the API key, language/release
  helpers, trailers, collections and the user's country, and re-exports
  everything. The split modules reach shared names as `_th.<name>`
  (`from . import tmdb_helper as _th`, imported at the bottom) so a patch
  on `tmdb_helper.<name>` reaches every caller, as before the split.
- `src/plugins.py` & `src/nuvio_runner.bundle.js`:
  Nuvio plugin repositories and scrapers. Scraper JS runs out-of-process in
  Deno through the runner bundle (`getStreams`, `getCatalog`/`getHome`,
  `search`, `onSettings`), with per-scraper network host allow-lists.
  Helpers split out of `plugins.py` (re-exported by it): `plugins_runner.py`
  (runner path, subprocess env, loopback deny list), `plugins_state.py`
  (health/cooldown, settings, toggles), `plugins_types.py` (media types,
  catalog items) and `plugins_inspect.py` (static JS capability checks).
- `src/custom_plugins.py` & `src/custom_plugins_runner.py`:
  Drop-in Python plugins (streams and/or catalogs), isolated in a separate process.
  `README_CONTENT` in `custom_plugins_files.py` is the plugin-author contract
  written to the plugins folder as README.txt (only when missing). That module
  also reads, imports and downloads plugin files; `custom_plugins_settings.py`
  holds the enable switches, capabilities and `BaseCustomScraper`.

--------------------------------------------------------------------------------
2. UI STRUCTURE & VIEW HIERARCHY
--------------------------------------------------------------------------------
`library_stack` (AdwViewStack) switches between primary library screens:
1. `"discover"`:
   Scrollable feed (`discover_box`) containing horizontal scrolling carousels:
   - "Continue Watching" row (top-most when active).
   - Addon catalog rows (Popular, Trending, Top, etc.) loaded lazily in batches.
2. `"content"`:
   Grid view (`content_flowbox`) with `discover_back_box` header (`< Section Title`).
   Activated by See All on regular provider catalogs or Continue Watching.
   Network See All opens the paginated TMDb network results in the full Discover grid.
3. `"search_results"`:
   Categorized search grids (Movies, Series, Anime).

Search and plugin retrieval:
- Search catalog discovery includes enabled Nuvio plugins only when their inspected
  code exports a real `search` handler. Catalog browsing still requires a real
  `getCatalog` / `getHome` handler.
- Nuvio catalogs use `nuvio://catalog/<encoded plugin id>` virtual URLs. Both the
  search picker and Unique search must pass those URLs through `api.fetch_items()`
  to `plugins.fetch_catalog_items()`; do not treat them as HTTP manifest URLs.
- Stremio catalog search terms are URL path components. Encode them with
  `urllib.parse.quote(term, safe="")` so `/`, `?`, `#`, `%`, `&`, `+`, spaces,
  and non-ASCII text cannot change the route. Keep catalog IDs encoded separately.
- Search matching folds case and accents and treats punctuation as a separator,
  including joined/split title forms such as `Spider-Man` and `SpiderMan`. SQL
  `LIKE` searches must escape literal `%`, `_`, and backslashes.
- Nuvio search passes the original trimmed query in the runner's JSON payload.
  Poll cancellation while a catalog runner is active and terminate it promptly
  when the search is superseded.
- Exclude anime-focused Nuvio scrapers from non-anime movie and TV-series stream
  requests, even when a legacy manifest declares broad `movie`/`tv` support. For
  mixed searches, preserve torrent results from torrent-capable anime scrapers
  but discard their direct results; remove matching cached direct cards too.
- Keep custom-plugin route searches bound to the route's owning provider so an
  unrelated provider cannot add streams to another plugin's route. Clean
  release slugs by extracting an embedded year before title matching. When a
  custom catalog route supplies its own title and year, use those values for
  stream matching instead of a potentially ambiguous metadata-provider title.
- For direct streams from Nuvio, Stremio, and custom providers,
  validate any informative title or filename against the complete requested
  title-token sequence, in order and at the start of the title after recognized
  provider, CDN, and release labels are removed. Normalize case, accents, punctuation,
  and symbols consistently; preserve short and repeated title words. Reject
  partial and out-of-order matches, and apply the same check to cached direct
  streams. Generic provider labels and opaque URLs provide no title evidence, so
  they remain subject to the existing checks. Keep torrent results on their
  existing matching path; do not apply this stricter direct-stream check to them.

Nuvio plugins (reference: NuvioDesktop/ `features/plugins`):
- Calls match Nuvio's runtime: `getStreams(tmdbId, mediaType, season, episode)`
  with the bare TMDb ID (`plugin_content_id()` strips `tmdb:` and `:S:E`),
  `mediaType` normalized to `movie`/`tv`, restored to `series` when the
  scraper declares `series` (`js_plugin_media_type()`). Results accept a
  string or `{url}` object URL, headers, subtitles, torrent fields.
- Manifest `enabled: false` scrapers start disabled; `supportedPlatforms` /
  `disabledPlatforms` are honoured; user toggles survive a refresh.
- Installed repositories refresh automatically when older than 6 h
  (`plugins.refresh_due_repositories()`, as Nuvio's
  `PLUGIN_REPOSITORY_REFRESH_INTERVAL_MS`). The window starts the first pass
  45 s after launch and rechecks hourly, one repository at a time on a
  background thread.
- A stream-only scraper has no Discover rows. Do not synthesize TMDb rows
  for it; tests assert this.

Custom Python plugins (`src/custom_plugins.py`):
- Plugins live in `<data dir>/custom_plugins/*.py` (Flatpak:
  `~/.var/app/io.github.fastrizwaan.PopcornBox/data/popcorn-box/custom_plugins`).
  Files starting with `_` or `.` are ignored; sub-folders are not scanned.
- Name files after the source in lowercase (`example_site.py`, not
  `example_site_scraper.py`). The class `name` is the `[tag]` shown after each stream
  in the stream list; stream `name` values should start with the same spelling.
- User state (enabled, Stream/Catalog roles) is keyed by the plugin `id`, never by
  file name, so files can be renamed freely. Never change an existing `id`.
- `import_plugin_file()` accepts a `.py` or a `.zip`. Zips are flattened; README,
  `_`/hidden files, `__MACOSX`, files over 5 MB and files that do not compile are
  skipped. An imported file whose plugin `id` belongs to an installed file with a
  different name replaces that file (`_remove_renamed_duplicates()`), so renamed
  plugins never load twice.
- `import_plugin_url()` accepts `https://`, `http://`, `file://` or a plain path to
  a `.py`/`.zip` (GitHub `/blob/` links are rewritten to raw). It downloads once
  (50 MB cap, zip detected by magic bytes, HTML pages rejected) and hands off to
  `import_plugin_file()`. There is deliberately no repository/manifest system and
  no automatic updating of custom plugins.
- The UI runs imports on a background thread and always confirms first, because
  plugins execute with the user's privileges.

CloudStream plugins (`src/cloudstream.py`, `src/window_cloudstream.py`,
`cloudstream-bridge/`; `cloudstream_repos.py` holds the settings, folders and
repository parsing, `cloudstream_titles.py` turns provider data into items):
- Real CloudStream `.cs3` plugins (Kotlin/Android dex) run in a Java sidecar,
  `popcornbox-cloudstream-bridge` (`cloudstream-bridge/`, Kotlin). It builds on
  Devuz's `core`/`shared` (GPL-3, pinned commit in the Flatpak manifest; the
  `Devuz/` checkout is gitignored and only a build input): `Cs3Converter`
  (dex2jar), `PluginLoader`, `PluginCompatibility`, `DomainTracker`, the
  Android shims, NiceHttp with DoH and `StreamRelay`. Do not hand-port
  providers to Python again (3.2 and earlier did; removed in 9119acc).
- Flatpak: prebuilt, like Stream Goat's app image. `cloudstream-bridge/
  build-dist.sh` (run by `build_bundle.sh` when bridge sources are newer than
  the tarball) fetches Devuz at the pinned commit, builds with Gradle on the
  host, trims a Java 21 runtime with jlink (Stream Goat's module list; prefers the
  openjdk21 SDK extension matching the runtime, JAVA_HOME as fallback; Devuz
  is cloned into cloudstream-bridge/build/devuz) and
  packs `dist/popcornbox-cloudstream-bridge.tar.gz` (lib/, jre/, notices; ~78
  MB). The manifest only unpacks it to `/app/share/popcorn-box/
  cloudstream-bridge` (no SDK extension, no network in flatpak-builder).
  Running flatpak-builder by hand needs that tarball first. Outside Flatpak
  set `POPCORNBOX_JAVA` and `POPCORNBOX_CS_BRIDGE_LIB`, or build in place:
  `cd cloudstream-bridge && ./gradlew installDist :testplugin:jar` (JDK 21).
- Protocol: JSON lines on stdin/stdout. The bridge prints
  `{"event":"ready","protocol":1}`, then answers `{"id","method","params"}`
  with `{"id","ok","result"|"error"}`; requests run concurrently, each with
  `params.timeout_ms`. Plugin stdout is redirected to stderr
  (`<data>/cloudstream/bridge.log`). Methods: ping, configure, convert, check,
  load_plugins, providers, main_page, search, load, links, shutdown. It exits
  on stdin EOF, so it never outlives the app.
- `_Bridge` starts lazily on first use, runs under `flatpak-spawn --sandbox`
  when available (only `<data>/cloudstream` exposed), and stops after 20 idle
  minutes unless it issued relayed links that may still be playing.
- Data: `<data dir>/cloudstream/{packages,plugins,runtime}`; settings
  `cloudstream_enabled`, `cloudstream_repositories`, `cloudstream_installed`
  (keyed `"<repo url>#<internalName>"`), `cloudstream_title_match`,
  `cloudstream_auto_update`, `cloudstream_doh`. Backups carry the settings;
  `restore_missing_files()` re-downloads packages after a restore.
- Install runs `INSTALL_WORKERS` (4) plugins at a time (download + bridge
  `convert`, which is safe to run concurrently); file names are claimed under
  `_CLAIM_LOCK`, settings saved once and the plugins loaded once at the end.
- Install: prefer the repository's desktop `jarUrl` (checked with `jarHash`;
  falls back to the `.cs3`), download (50 MB cap), check `fileHash`, check the
  zip has a manifest, convert `.cs3` -> jar in the bridge. Repositories refresh
  with the Nuvio ones (6 h); auto-update installs newer versions.
- Loading and the install check are the bridge's own (`PluginRuntime.kt`,
  ported from Stream Goat, GPL-3), not Devuz's `PluginLoader`/
  `PluginCompatibility`: a plugin loader falls back to generated empty classes
  for missing `android.*`/`androidx.*`/`com.lagradost.cloudstream3.*` types,
  Compose `$stable` reads from host classes become 0, and `Linkage.check`
  resolves classes, methods and fields. Its result never refuses a plugin
  (as in CloudStream and Stream Goat): real plugins reference WebView,
  Handler etc. in fallbacks their main paths never reach, and a strict gate
  refused every one of the 94 in one large repository. Gaps outside screen code and the
  plugin's own catch-alls are stored as `missing` and shown in the provider
  row's tooltip; screen-only ones are `warnings`. Only a plugin that fails to load is
  reported (load errors on the page).
  `testpluginui` (with compile-only `teststubs`) is the regression plugin.
- Each provider is a scraper in the custom-plugin registry
  (`CloudStreamScraper`, id `cloudstream.<slug>`, `is_cloudstream`), so the
  Stream/Catalog toggles, Discover rows, search, details and stream list work
  as for custom plugins. The `Custom plugins` switch does not hide CloudStream
  (`custom_plugins.scrapers_enabled()`); the CloudStream page has its own.
- Cards are routes `cloudstream.<slug>:<page url>`; episodes append
  `:<season>:<episode>` (`route_meta()` builds the Stremio-like meta).
  Main-page sections are browse rows, typed by name ("Movies" -> movie,
  "Series"/"Anime" -> series), else by the provider's types, else
  `movie_series` (mixed: listed for movie and series requests, each card kept
  by its own type). Their fetch timeout is 45 s, and the window prewarms the
  bridge 3 s after launch when plugins are installed; search uses the search-only sections
  `__search__movie`/`__search__series`, which `get_catalogs()` returns only
  with `include_search_only=True`. Rows of providers of anime (and films), and
  rows named so of mixed ones, also carry `is_anime`: `get_catalogs("anime")`
  lists them, search sections included, besides their own type.
- Provider health (`cloudstream_health.py`, `<data>/cloudstream/health.json`):
  a provider is offline when two home rows and a search all fail, twice, while
  another provider answers (else the connection is at fault and nothing is
  recorded); "setup" when its error asks for a login or settings. A plugin its
  repository marks `status: 0` counts as offline until it answers. Offline and
  setup providers are left out of `get_catalogs()` and
  `get_enabled_scrapers_for_type()`, never of `get_scrapers()`: saved cards
  must still find their provider. Verdicts are checked again after 6 h
  (offline) or 24 h, 4 at a time; any answer brings a provider back at once.
- Which plugins a stream search asks (`provider_focus.py`): what a plugin is
  about is read from all its types together ("Anime" + "Movie" = anime films).
  A live-action title skips anime, cartoon and audio plugins; other animation
  skips anime ones; an anime title asks plugins with anime first and the rest
  after them; when TMDb does not know the title, anime plugins come last. The
  opened card's and the remembered stream's plugin are always asked.
- An opened card's own plugin is waited for alone for 8 s
  (`CATALOG_ALONE_SECONDS`), then every provider is asked while it goes on.
- While the player opens a stream and its queue has another, a running search
  starts no further provider group (`TierGate._hold`, 45 s per search at most):
  on a slow line the searches kept the stream from opening in time. A stream
  whose playlist came gets 20 s more once, and one that timed out is not
  started again with other headers.
- While streams are searched or one plays, torrents and downloads share 50 KiB/s
  (`download_hold.py`, "Download Limit While Streaming"); those FFmpeg does
  stop and go on after it. Not the torrent being watched, live recordings and
  clips. The season queue stands still meanwhile: it would start others in
  their place, and it deletes a download that does not move.
- "Reset This Title" (the Continue/Play dropdown) forgets a title through
  `database.reset_title`. A new setting or cache kept per title belongs in
  its lists too, or the title does not really open as new.
- Do not add `android.os.Handler`/`Looper` shims: without them a plugin's
  WebView fallback fails at once; with them it waits for a callback that
  never comes (tried: ~10 s more per call, and no provider gained).
- Streams for other cards (IMDb/TMDb ids): search by title, load up to 3 exact
  title+type matches and accept only a page naming the same IMDb or TMDb id.
  Failing that, a page naming no id at all may match by exact title+year
  (`cloudstream_title_match`, on by default; its streams are not `id_lookup`). NSFW providers never do ID lookups
  and are hidden with the adult filter.
- Bridge behaviour from Stream Goat: provider calls use the provider's own
  `getMainPageTimeoutMs`/`searchTimeoutMs`/`loadTimeoutMs` (else 45 s;
  `PROVIDER_TIMEOUT` on the Python side) and `loadLinksTimeoutMs` when it is
  shorter than the caller's budget. Link searches are shared per provider +
  data, and a complete one with links is reused for 20 min (`"cached": true`;
  `"fresh": true` or `forget_links` skip it). A stream refresh (api.py
  `force_refresh`) reaches CloudStream as `execute_custom_scraper(fresh=True)`. `CookieStore` (a network
  interceptor, not a CookieJar, so a plugin's own Cookie header survives) keeps
  sites' cookies for later requests and in `<data>/cloudstream/runtime/
  cookies.json`, and mirrors them into Android's CookieManager.
- A home section answering with several lists becomes one row per list
  (ids `<section>.<list>`), as in CloudStream; names are learned on the first
  fetch (`rows.json`) and the catalog views refresh. Rows share one cached
  request (`_main_page`, 10 min).
- Metadata: `route_meta` passes the page's logo and YouTube trailer; anime
  pages with an AniList or MAL id in their sync data get AniList's English
  title (`aliases`, also tried for the TMDb match in api.py), banner, cover,
  score, synopsis, genres and year (cached a week). TMDb matching itself is
  the custom-plugin route path in api.py.
- Links of providers with a video interceptor are served through the
  bridge's 127.0.0.1 `StreamRelay`; all links carry
  `has_expiring_credentials`. `.torrent` file links are skipped.
- Tests: `tests/test_cloudstream.py` (fake bridge; one real-bridge test with
  the offline `cloudstream-bridge/testplugin`, skipped without Java or a built
  bridge). Never run third-party plugins in tests.

Stack Homogeneity & Layout Integrity:
- Both `main_stack` and `library_stack` must have `hhomogeneous: false` and
  `vhomogeneous: false` in `.blp`, `.ui`, and runtime window initialization.
  If either stack is homogeneous, GTK sizes the entire stack to match its widest
  or tallest child widget (such as a wide FlowBox grid or detailed series cast list),
  forcing the video player or toast overlays to exceed window bounds and generating
  `AdwToastOverlay exceeds PopcornBoxWindow width` warnings.

UI Spacing & Layout Guidelines:
- Headerbar gap to first section: 12px. The first section header must have
  `margin-top: 0px` (`.discover-section-header:first-child`, `.first-section-header`).
- Within a section: ~8px between section label and cards (both Discover carousels and See All grid).
- Between sections: ~22px vertical distance between cards of Section N and the
  title of Section N+1 (fairly distanced, not cramped, not overly spacy).
- Card sizing: Posters have size request 130x240px (`.pt-card`). Row scroll
  containers have `min-height: 250px`. Padding in `.discover-row-box` (4px top,
  6px bottom) accommodates the 1.04x card hover scale without clipping.

Discover data sources and filters:
- Regular Popular, Featured, New, and addon-specific rows come from the selected
  Stremio catalog providers. Cinemeta is one provider and also supplies metadata
  by IMDb ID; it is not the source for every Discover catalog.
- TMDb supplies direct country/language-filtered results and direct Network
  results. Broadcast networks use TMDb's TV-network relation for series and the
  corresponding production-company relation for movies: TMDb movies do not use
  the TV-network field. Indian OTT services such as JioHotstar, ZEE5, SonyLIV,
  Sun NXT, aha, hoichoi, Lionsgate Play, ManoramaMAX, Chaupal, and Hungama Play
  use TMDb's regional watch-provider availability filters for India where those
  providers are listed. Provider names are resolved from TMDb's regional
  provider list rather than relying on stale numeric IDs. These availability
  catalog pages refresh daily. Some services also have TMDb TV network records:
  Amazon MX Player (network 7774), MX Player (network 2964), and Eros Now
  (network 2716) use those for series, while their movie catalogs use
  production-company IDs. Amazon MX Player and MX Player are separate entries.
  Chaupal falls back to its production-company relation when TMDb has no
  matching India watch-provider entry. This avoids treating an OTT service as
  a production studio or claiming a movie is available from its production
  company. The dropdown lists the popular services first, then every other TMDb
  TV network, each part by number of titles. `src/tmdb_networks.tsv` has those
  counts, for Kids mode and the "Only" modes too: networks without a card to show
  in the mode in use are left out. It is made from TMDb's daily network id export;
  names shared by several networks carry their country.
  The Network, Language and Country lists open with the user's own
  (`preferred_order.py`: Preferences > Audio languages, region and locale). The
  Movies type has the popular ones only: other networks show films only when TMDb
  has a production company of exactly that name and country.
- Network, media type, genre, year, original language, and country can be
  combined. These filters are passed to TMDb Discover when a TMDb Network or
  country/language catalog is active. In global views, supported country or
  language filters use direct TMDb rows, combining genre and year without also
  loading addon catalogs or the hydrated local genre cache. Addon-scoped views
  continue to use that addon's catalogs. A type change keeps other selections
  if they are still offered; Reset returns dropdowns to their All values and
  turns off Unique.
- Title searches use TMDb's movie and TV search endpoints, with unified
  multi-search as a fallback when those endpoints return no usable cards.
  TMDb may return typo-tolerant title matches; Title Only must not remove those
  matches with a second exact-substring check.
- Network See All opens the full paginated results view. Unique uses the direct
  TMDb network feed when a network is selected, rather than scanning every addon
  catalog and waiting for its metadata to hydrate. Pages are fetched as the user
  scrolls; TMDb's 500-page API ceiling is the hard upper bound, not a number of
  cards preloaded into GTK at once.
- A TV series can have a network, a production studio, or both. Only the
  `networks` field is used to match the Network filter for TV; `production_companies`
  is retained as separate metadata and is not treated as a network alias.

--------------------------------------------------------------------------------
3. FLATPAK BUILD & DEVELOPMENT WORKFLOW
--------------------------------------------------------------------------------
Our primary build, test, and runtime target is Flatpak:
App ID: `io.github.fastrizwaan.PopcornBox`
Runtime: `org.gnome.Platform//51` | SDK: `org.gnome.Sdk//51`

- Host OS vs Flatpak Runtime:
  Native dependencies (such as `libmpv`, `libtorrent`, and `blueprint-compiler`)
  reside inside the Flatpak container. Running code directly on host Python may
  fail if host packages are absent.

- Building & Installing Flatpak:
  ```bash
  ./build_bundle.sh
  # OR directly via flatpak-builder:
  flatpak-builder --user --install --force-clean --disable-rofiles-fuse build-dir build-aux/flatpak/io.github.fastrizwaan.PopcornBox.json
  ```

- Running Flatpak:
  ```bash
  flatpak run io.github.fastrizwaan.PopcornBox
  ```

- Compiling Blueprint Files (`.blp` -> `.ui`):
  Whenever modifying `src/window.blp` or any `.blp` file, always recompile to
  the corresponding `.ui` XML file so both stay in sync:
  ```bash
  flatpak run --filesystem=$(pwd) --command=blueprint-compiler org.gnome.Sdk//51 compile src/window.blp --output src/window.ui
  ```

--------------------------------------------------------------------------------
4. CORE PERFORMANCE PHILOSOPHY
--------------------------------------------------------------------------------
- Prioritize responsive input and scrolling, especially while loading details,
  starting playback, changing pages, and opening menus.
- Keep main-thread work bounded so GTK can process events and render between
  updates. Set performance budgets from measurements on representative hardware;
  do not promise a fixed frame rate or zero CPU use for every workload.
- Test with large addon sets and libraries. Avoid assuming the visible dataset is
  small, but do not materialize every possible result as a widget at once.

--------------------------------------------------------------------------------
5. UI THREAD HYGIENE & ASYNCHRONOUS WORK
--------------------------------------------------------------------------------
- Keep the GTK main thread free of work that can wait: network requests, torrent
  shutdown or startup waits, disk writes, fsync, and unbounded parsing or loops.
  Playback clicks must show the loading/player state promptly, then continue setup
  without waiting for persistence or cleanup.
- Main-Thread Disk I/O Ban: `src/database.py` enforces that physical disk writes,
  `json.dump`, and `os.fsync` must never execute synchronously on the GTK main thread.
  Calls to `_write_db()` from the main thread immediately update the in-memory cache
  (`_json_cache`) and offload file writing + `os.fsync` to a background worker
  (`DbFsyncWorker`). Background threads execute writes synchronously. Only testing
  environments (`_is_testing()`) execute synchronously on the main thread for
  deterministic assertions.
- Double-Checked Locking in Database Reads: `_read_db()` employs double-checked
  in-memory locking (`if _json_cache_valid and _json_cache is not None: return _json_cache`).
  Readers never block on `_db_lock` or disk I/O when the in-memory cache is valid,
  eliminating lock contention and UI micro-stutters.
- O(1) Set Lookups for Status Checks: `is_watched()` and `is_favorite()` must never
  run O(N) linear scans with string splits or regex parsing over database arrays on
  the UI thread. In-memory set caches (`_watched_ids_cache`, `_favorites_ids_cache`)
  provide O(1) lookups and are invalidated on write.
- Use background workers for network and blocking I/O. Always prefer async APIs
  such as `database.save_continue_watching_async()` over synchronous saves when
  updating playback progress or user state from UI events. When several related
  values must be persisted, batch them into one locked write instead of issuing
  multiple full-file rewrites.
- Small, bounded reads from an in-memory cache or indexed local database can stay
  on the main thread only when they are known to be fast and do not contend with a
  long write. Move them off-thread if profiling shows lock waits or UI stalls.
- GTK widgets and view mutations belong on the GTK main thread. Workers should
  return plain data; apply it with `GLib.idle_add()` in bounded chunks. Idle
  callbacks still run on the UI thread, so they must not contain blocking I/O or
  large widget-building loops.
- Avoid starting duplicate work for the same item. Cancel or invalidate stale
  requests and coalesce repeated saves/fetches where possible.

6. MENU BUTTONS & GTK MENU MODELS
--------------------------------------------------------------------------------
- Keep menu models modest and avoid rebuilding them in a click/active callback.
  Reuse stable models when their contents have not changed.
- If menu contents depend on slow data, prepare plain menu-item data in a worker.
  Create and update `Gio.Menu`, GTK widgets, and popovers on the GTK main thread;
  do that work before the menu is opened and in bounded slices when the menu is
  large. Do not call GTK APIs from a worker thread.
- Keep menu hierarchies shallow and avoid repeating large sets of choices under
  every catalog. Put filters in the dedicated filter controls where practical.
  Measure the actual menu build and open time; do not rely on fixed item-count
  percentages or sub-millisecond timing claims.
- If a menu update completes while its popover is open, defer replacing its model
  until the popover closes so the active interaction is not torn down.

7. FAST STARTUP & RESPONSIVE NAVIGATION
--------------------------------------------------------------------------------
- Keep window construction limited to essential widgets and cached state. Start
  network refreshes and expensive derived work after the first frame, with clear
  cancellation when the user changes pages.
- Zero-Latency Tab & Category Switching: Switching between Movies, Series, and
  Anime categories must reuse existing cached `DiscoverView` instances
  (`self._discover_views`) with `force_refresh=False`. Passing `force_refresh=True`
  on normal category navigation forces full catalog destruction and network
  re-querying, causing several-second UI freezes. Only an explicit user reload
  should force a fresh fetch. Dropdown model population for hidden filter drawers
  must be scheduled via `GLib.idle_add` so tab switches and animations complete
  with zero latency.
- Responsive Details Transitions: Navigating to movie or series details must
  switch `main_stack` to `details_box` or `series_box` immediately. Never trigger
  expensive home-screen updates (such as rebuilding the Continue Watching carousel)
  while navigating to details.
- Smooth Back Navigation: Pressing Back must restore the previous view stack
  instantaneously. Guard Continue Watching rebuilds (`_update_continue_watching_section()`)
  so they only execute if the Library stack is actually visible, and defer the rebuild
  via `GLib.idle_add` so the visual view flip completes without any frame stutter.
- Do not use a fixed delay as a substitute for measuring startup work. Schedule
  optional work when the main loop is idle, and keep each main-thread slice small
  enough to avoid visible stalls.
- Page switches should update the visible stack promptly. Reuse already-rendered
  pages where practical, and fetch or build only the data needed for the current
  page and its near-viewport buffer.

8. STREAM & IMAGE HANDLING
--------------------------------------------------------------------------------
- Cancel pending image downloads (`cancel_pending_image_downloads()`) whenever
  switching tabs or navigating views to avoid background network/CPU waste. That
  also drops the pending blank-tile repairs below: a rebuilt grid fetches its own
  pictures.
- A CARD WITH NO PICTURE IS A BUG, NOT AN END STATE. `movie_widget` keeps a repair
  queue of the tiles that ended up empty - the host's image window ran out of
  patience, the CDN timed out, the response could not be decoded - and one slow
  GLib tick re-issues them, a slice at a time, through the same polite window.
  Tiles with no poster URL at all are queued too: `fetch_fallback_poster()` notes
  the card when every lookup came back empty, and the tick re-runs that lookup, so
  a title the addons could not answer once gets asked again later. Because it is
  the same code path, a repair costs cached reads unless the provider really has
  something new. The attempt count lives on the tile, so a dead URL gets a bounded
  number of tries and then rests; a tile that filled itself, moved on to another
  picture or was discarded with its card simply leaves the queue. A re-ask only
  paints the tile while it still carries the same card's stamp, so a widget the
  flowbox recycled for another title is never painted with the old poster.
- FAILED IMAGE URLs EXPIRE. `FAILED_IMAGE_URLS` remembers the last failure per URL
  for `_FAILED_IMAGE_RETRY_SECONDS`, it is not a process-lifetime ban: one
  timeout during a fast scroll used to leave that poster blank until the app was
  restarted. A successful download clears the mark.
- CARDS PAUSE WHILE ANOTHER PAGE HAS THE SCREEN, AND FINISH ON THE WAY BACK. A tile
  that is attached to a window but not mapped - hidden tab, movie details, the
  player - does not start a download: no request, no decode, and the two image
  permits of its host stay free for the page the user is actually looking at. The
  tile records what it still owes and GTK's own `map` signal re-issues it when the
  page returns, so pressing Back finishes the grid by itself. This is per tile, not
  a global pause flag: no navigation path can forget to resume. (GTK4 emits `map`
  on that switch; `notify::mapped` does NOT fire - use `map`.) A card click still
  cancels in-flight downloads to keep the details page fast, and those tiles are
  then finished the same way, which is what used to leave "many blank cards whose
  images were not fetched" after a details visit. Tiles parked this way never spend
  one of their bounded repair tries. A widget that has no window root yet is a grid
  on its way to the screen and downloads immediately, exactly as before.
- The poster fallback resolver can repaint a blank tile through
  `_apply_resolved_meta`; it does so only while the tile is still blank, so a
  card that already shows a picture is never flickered. This is separate from
  metadata hydration, which is disabled.
- Streaming providers and torrent resolution must run asynchronously with clean
  timeouts and failover mechanisms.

--------------------------------------------------------------------------------
8b. PERFORMANCE DIAGNOSTICS & LESSONS LEARNED
--------------------------------------------------------------------------------
How to find a freeze (measure first, then fix):
- Stall log: launch with
    flatpak run --env=POPCORNBOX_STALL_LOG=1 --env=POPCORNBOX_STALL_MS=100 \
        io.github.fastrizwaan.PopcornBox
  `src/stall_watch.py` beats a 10 ms GLib heartbeat; when the main loop is late by
  more than the threshold it samples the main thread's Python stack every ~30 ms
  and, when the loop recovers, writes one report per stall to stderr and to
  ~/.var/app/io.github.fastrizwaan.PopcornBox/cache/stalls.log (replaced at each
  start). Each report has its length, its sample count, the top stacks, and the
  other threads that were running Python meanwhile ("busy threads").
- Reading it: weigh stacks by sample count, not by how many distinct stacks there
  are. A stack that ends in `Gio.py run` / `main` with no app frame is time inside
  GTK (layout, CSS, rendering) or waiting for the GIL. Few samples over a long
  stall means the main thread (and the sampler) were starved by other threads.
  Busy-thread entries for `doh.py _pipe` (select) and `mpv.py _event_generator`
  are threads parked in C calls, not load.
- cProfile: `flatpak run --command=python3 io.github.fastrizwaan.PopcornBox -m
  cProfile -o ~/.var/app/io.github.fastrizwaan.PopcornBox/cache/startup.prof
  /app/bin/popcornbox`. On Python 3.14 it mixes all threads, so cumulative times
  and caller attribution are unreliable; use it for per-call self costs and call
  counts, and the stall log for what blocks the UI.
- Reproduce pieces headless (worker thread for network: `_get_cached_request`
  refuses to wait on the main thread). Network timings swing a lot between runs;
  compare alternating runs before trusting a difference.

Lessons (each was a measured freeze; keep them fixed):
- Never repeat expensive work per call that only changes with its input: custom
  plugin probes are cached by file sha256 + runner sha256 (plugin_probe_cache.json),
  Nuvio static JS inspection is memoized per source text, stream sort keys are
  cached per stream while their inputs (episode, preferred provider, pinned
  stream, sort prefs) are unchanged.
- Build widgets ahead of the reader only: Home stops building rows once ~1.5
  screens wait below the view and continues on scroll; a card builds its hover
  layer on first hover (`_defer_hover_overlay`).
- Whole-cache scans never run on the UI thread: the language and year dropdowns
  use `_background_dropdown_scan` (worker, at most every 30 s after new metadata)
  and read through `_private_cache_reader()`, a connection of their own. On the
  shared connection a scan held `_cache_db_lock` for its whole run and the
  window's first query waited behind it (4.6 s at launch). The cache database is
  opened in `do_startup`, before any worker can be its first opener.
- Do not ask libmpv for state the app already mirrors: mpv property reads wait
  for its core (0.2-0.4 s while a file loads); `_is_window_fullscreen_or_maximized`
  uses `is_fs`.
- The GL vendor probe makes a GL context (0.4-1.5 s of the UI thread): it runs
  only when sysfs shows an NVIDIA display controller (`utils.gpu_is_nvidia`), and
  only when the video area first realizes.
- Load order of a details page: details and artwork, then (series) the episode
  list, then the cast, then after Preferences > Streams > Stream Search Delay
  (default 2 s) the first automatic stream search. Play, auto-play and an episode
  click search at once. Stream results arriving early took the UI thread from
  slice-built lists and the network from artwork.
- Series episodes: Cinemeta lists every episode in one request; each season whose
  episode count equals TMDb's comes from it, only the others from TMDb's
  per-season endpoint (`_cinemeta_episodes_matching`). First open went from ~4.5 s
  to ~1.5 s. One TMDb request appending all seasons is slower (~3 s, 1 MB).
- Membership tests over fixed lists use sets (`is_language_genre`).

Known remaining stalls (last measured 2026-12-16):
- Launch: ~1.4-2 s inside window construction (`do_activate`, mostly GTK), plus
  ~0.3 s of first Home cards reading cached metadata on the UI thread.
- Home rows: 0.2-0.6 s per row (card construction, `hydrate_items_from_metadata`).
- Playback: 0.2-0.4 s from mpv property reads in progress/track updates.
- Quit: ~0.7 s of cleanup joins and the final database flush.

--------------------------------------------------------------------------------
9. GENTLE FETCHING (DO NOT HAMMER SERVERS)
--------------------------------------------------------------------------------
- EVERY REQUEST PACES ITS HOST. Catalog, metadata and manifest traffic goes
  through `api._acquire_catalog_window(host)` inside `_get_cached_request()`;
  posters and backdrops go through `api._acquire_image_window(host)` in
  `src/movie_widget.py`; streams go through `api._acquire_provider_slot(host)`.
  All three pace themselves on ONE per-host clock (`_PROVIDER_LAST_REQUEST_TIME`),
  so a host never sees the rates added together. Feature modules must never issue
  a bare `urlopen`.
- Search and subtitle catalog lookups use `_get_cached_request()` too. A new
  search URL must retain its bounded cache lifetime and the host pacing/cancel
  behavior; do not add a direct `urlopen` just for a search fallback.
- THE CATALOG WINDOW IS BOUNDED, NOT SERIAL: at most `_CATALOG_HOST_PERMITS` (3)
  requests in flight per host, starts at least `_CATALOG_MIN_INTERVAL` (250 ms)
  apart, queueing capped at `_CATALOG_SLOT_WAIT` (4 s). Streams stay stricter at
  one request per host with 400 ms spacing. Images get their own class: TWO
  posters per host at a time (`_IMAGE_HOST_PERMITS`), 60 ms spacing, and a
  generous 15 s queue because a narrow window makes the last tile of a page wait
  for the whole page. One permit was tried and measured - it serialised a page of
  posters to ~0.8 s each - so two is the settled size; change the number, do not
  remove the window. A poster that still misses its slot stays blank and is
  retried by the repair tick in `src/movie_widget.py` (section 8).
- TUNE PAGINATION AND CONCURRENCY SEPARATELY. A missing row can come from the
  provider page limit, request queue deadline, cancellation, or rendering cost.
  Diagnose which limit is reached before changing it. Fetch additional result
  pages as the user approaches the end of the visible results; do not increase
  page depth or concurrency blindly to make a grid feel fuller.
- AUTOMATIC METADATA HYDRATION IS DISABLED. Catalog cards use fields supplied by
  their source; the app does not enrich them from the local metadata cache or
  queue Cinemeta backfills. Existing metadata remains stored, and explicit
  metadata/detail requests are separate. Poster fallback and image repair remain
  active. Request caches still have explicit freshness rules: streams and
  subtitles are 24 h, IPTV playlists 24 h, searches 2 h, addon directory 12 h,
  and manifests a week.
  `api._prune_disk_cache_if_needed()` only trims past `_DISK_CACHE_MAX_BYTES`,
  least recently read first; it does not delete cached metadata by age.
- A HOST THAT SAYS "SLOW DOWN" IS BELIEVED: HTTP 429 with `Retry-After`, and
  provider rate-limit notices, set a cooldown via `api.set_provider_cooldown()`.
  While a host cools, the app serves the disk cache instead of requesting, and
  cache TTLs are never cut to dodge it or to squeeze out more cards.
- WAITING IS FOR BACKGROUND THREADS ONLY. The GTK main thread never sleeps for
  pacing: it makes one non-blocking attempt and is answered from cache (or with
  nothing). Every fetch belongs on a daemon thread, so reaching that path is a
  bug in the caller, not a policy to widen.
- KEEP FETCHING AND RENDERING BOUNDED. `tmdb_helper._MAX_DISCOVER_PAGES` and
  `_MAX_NETWORK_PAGES` both allow browsing up to TMDb's 500-page API ceiling.
  These are upper bounds, not preload targets. Fetch the next page as the user
  approaches the end of the visible results. Keep widget creation near the
  viewport plus a small buffer, and measure scrolling, memory use, and time to
  first useful content before changing page size or concurrency.
- CACHED FIRST, NETWORK AFTER. Read the cache before the network and never ask for
  a page already held fresh. `fetch_country_catalog_page()` probes every URL with
  `cache_only=True` and fetches only the gaps, so re-browsing a filter costs zero
  requests. The Unique loader normally submits local sources first and appends a
  network slice behind cached slices it is waiting on. For supported global
  country/language filters, it uses direct TMDb rows and skips addon and local
  cache sources so metadata hydration does not delay the filtered results.
  Inside one row the order stays TMDb's popularity sort - cached-before-network
  is about when results reach the UI, not a ranking.
- SIZE FAN-OUT POOLS TO THE WINDOW where they are created (see the TMDb
  country/language fan-out in `src/tmdb_helper.py`), so workers queue on the
  window instead of piling up behind it, and submit the must-have URLs first so
  they get the early slots when a shed happens.
- BUDGET CHECK before adding any fetch: how many requests does one filter, tab
  switch or scroll make, per host? Stay inside the pacing rate, cache the result
  (forever for catalog pages and card metadata, 24 h for streams), propagate
  `is_cancelled` so an abandoned batch stops queuing, and verify against the live
  endpoint with recorded request times.

--------------------------------------------------------------------------------
10. SECURITY BOUNDARIES (DO NOT WEAKEN)
--------------------------------------------------------------------------------
- UNTRUSTED URLS ARE HTTP(S) ONLY. Addon, scraper, plugin, manifest and
  subtitle URLs are untrusted, and urllib/FFmpeg/libmpv also open `file://`,
  `ftp://` and `data:` URLs. The checks live at each sink:
  `api.process_raw_streams()` (streams to libmpv; magnet also allowed),
  `api._is_remote_http_url()` (subtitle downloads, `http_downloader`
  start/resume), and `hls_inspect._remote_request()` (every URI resolved from a
  remote HLS manifest; extracted subtitle tracks for `sub-add` are http(s)
  only). FFmpeg HLS downloads pass
  `-protocol_whitelist http,https,httpproxy,tcp,tls,crypto`.
  Extend `tests/test_stream_url_scheme_boundary.py` when adding a new sink.
- BOUNDED DECOMPRESSION. Never call `gzip.decompress`/`zlib.decompress` on a
  remote body. Use `api._decompress_capped()` with an explicit limit
  (`_SUBTITLE_MAX_*`, `_MAX_DECODED_RESPONSE_BYTES`) and read remote bodies with
  `response.read(limit + 1)`.
- LOOPBACK SERVERS. The HLS proxy, seek proxy and torrent stream server bind
  127.0.0.1 and must call `local_server.reject_foreign_host(self)` first in
  every `do_*` handler (blocks DNS rebinding), mint session IDs with
  `local_server.new_session_id()`, register their port with
  `local_server.register_port()`, and must not send
  `Access-Control-Allow-Origin`. mpv does not need CORS.
- SCRAPER NETWORK SANDBOX. `plugins.build_scraper_command()` adds
  `--deny-net` for loopback. Deno applies `--deny-net` to the HTTP proxy hop
  too, so while the DoH proxy (127.0.0.1:<port>) is active only the registered
  app-server ports are denied on 127.0.0.1; `localhost`, `[::1]` and `0.0.0.0`
  stay denied. Do not add a blanket `--deny-net=127.0.0.1` in DoH mode: it
  silently breaks every scraper fetch. LAN addresses are not denied (Deno has
  no CIDR deny); do not grant `--allow-read`, `--allow-env` or `--allow-run`.
- TLS VERIFICATION STAYS ON for app-side fetches: urllib uses
  `api._SSL_CONTEXT` (CA store + hostname checks) and yt-dlp runs without
  `--no-check-certificates`; the GNOME runtime CA store works for both.
  libmpv/FFmpeg playback still uses their default (`tls-verify=no`); enabling
  it is an open item because some stream providers may break.

--------------------------------------------------------------------------------
11. TESTING & VERIFICATION
--------------------------------------------------------------------------------
- DO NOT RUN ALL UNIT TESTS AT ONCE (`unittest discover` or bulk test runners):
  PopcornBox tests initialize GTK4, Libadwaita, image loaders, thread pools,
  and in-memory mock databases. Running the entire test suite simultaneously or
  in bulk discovery mode exhausts system memory, causes severe swap thrashing,
  and freezes the host operating system.
- ALWAYS RUN INDIVIDUAL TESTS SEPARATELY:
  All unit tests live in `tests/`. Only execute the single test file relevant
  to the modified component, inside the Flatpak runtime. From the repository
  root, expose the checkout and run one test file at a time, e.g.:
    project_dir="$(pwd)"
    flatpak run --filesystem="$project_dir" --command=sh io.github.fastrizwaan.PopcornBox \
      -c 'cd "$1" && PYTHONPATH=. python3 "$2"' sh "$project_dir" tests/test_genre_dropdown.py
  Substitute the relevant test path, for example
  `tests/test_media_type_genre_separation.py`,
  `tests/test_catalog_filter_empty_recovery.py`, or
  `tests/test_robust_filter_and_spinners.py`.
- RUN SPECIFIC METHODS WHEN DEBUGGING:
  For fast turnaround and minimal memory overhead, isolate specific test cases:
    project_dir="$(pwd)"
    flatpak run --filesystem="$project_dir" --command=sh io.github.fastrizwaan.PopcornBox \
      -c 'cd "$1" && PYTHONPATH=. python3 -m unittest -k "$3" "$2"' \
      sh "$project_dir" tests/test_file.py TestClass.test_method
- SERIAL EXECUTION ONLY:
  Never run multiple unit test files in parallel background jobs or loops. Always
  wait for one test process to finish cleanly before launching another.
- RUN FOCUSED CHECKS FOR BEHAVIOR CHANGED:
  Run focused checks for the specific behavior changed, plus nearby regression
  coverage when available. Avoid running unrelated suites as a substitute for
  profiling.
- MEASURE REAL-WORLD PERFORMANCE:
  For responsiveness work, measure the user-visible interaction before and after:
  time to first frame, input-to-response delay, main-thread callback duration, and
  memory/widget count for representative large libraries. Record the dataset and
  machine used; use the results to set realistic budgets rather than fixed timing
  promises that do not account for hardware or workload.
