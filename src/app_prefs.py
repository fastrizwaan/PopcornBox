# app_prefs.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Central registry of user-changeable behaviour defaults.

Every entry's default is the value the app used before it became a preference,
so a fresh profile behaves exactly as before. Values live in the JSON database
settings (``database.get_setting``): those are memory-cached, safe to read from
worker threads and atexit handlers, and are already included in backups.

The older player/UI keys (subtitle style, player clicks, ...) live in
app_settings, stored in the same database;
this module only covers what used to be hard-coded.
"""

from dataclasses import dataclass, field
from gettext import gettext as _

QUALITY_TIERS = ("1080p", "720p", "More", "4K")

EXIT_CLEANUP_DELETE_ALL = "delete_all"
EXIT_CLEANUP_KEEP_COMPLETED = "keep_completed"
EXIT_CLEANUP_KEEP_ALL = "keep_all"

LISTEN_ALWAYS = "always"
LISTEN_FILES = "files"
LISTEN_NEVER = "never"

STORAGE_LIMIT_PERCENT = "percent"
STORAGE_LIMIT_SIZE = "size"
STORAGE_LIMIT_OFF = "off"


@dataclass(frozen=True)
class Pref:
    key: str
    kind: str  # bool | int | float | choice | str | list
    default: object
    page: str = ""
    title: str = ""
    subtitle: str = ""
    minimum: float | None = None
    maximum: float | None = None
    step: float = 1
    digits: int = 0
    # (value, label) pairs for kind == "choice"
    choices: tuple = field(default_factory=tuple)
    # (old stored value, current value) pairs for values saved by an earlier
    # version of the pref, e.g. a switch that became a choice.
    legacy: tuple = field(default_factory=tuple)


def _p(*args, **kwargs):
    pref = Pref(*args, **kwargs)
    PREFS[pref.key] = pref
    return pref


PREFS: dict[str, Pref] = {}

# --- Streams & quality ---------------------------------------------------
_p("stream_quality_order", "list", list(QUALITY_TIERS), "streams",
   _("Quality Priority"), _("Order used to rank streams; the first entry is preferred"))
_p("stream_provider_priority", "list", [], "streams",
   _("Provider Priority"),
   _("Stream providers, best first; only the audio language ranks above them, and within "
     "your audio languages also the resolution. "
     "By default ID-based providers come first, then catalog-provided titles, then title search"))
_p("streams_disable_torrents", "bool", False, "streams",
   _("Disable Torrents"),
   _("Never search for, list or play torrent and magnet streams; only direct links are used"))
_p("streams_search_addon_catalogs", "bool", False, "streams",
   _("Search Addon Catalogs by Title"),
   _("Also find the title by name in each stream addon's own catalogs and ask for those "
     "entries' streams. Finds titles an addon lists under its own IDs, "
     "at the cost of more requests to each addon"))
_p("streams_direct_for_torrent_catalogs", "bool", True, "streams",
   _("Find Direct Links for Torrent Catalogs"),
   _("When a title opened from a torrent provider's catalog has only "
     "torrents, also search every other source for direct links"))
_p("stream_prefer_direct", "bool", True, "streams",
   _("Prefer Direct Links over Torrents"),
   _("Rank direct HTTP streams above torrents of the same quality"))
_p("stream_healthy_seed_threshold", "int", 50, "streams",
   _("Healthy Torrent Seeders"),
   _("Torrents with more seeders than this rank with direct links"),
   minimum=1, maximum=1000, step=5)
_p("stream_preferred_max_size_gb", "float", 4.0, "streams",
   _("Preferred Maximum Size (GB)"),
   _("Smaller files win ties between equal streams; 0 disables the preference"),
   minimum=0, maximum=100, step=0.5, digits=1)
_p("stream_sort_by_addon_priority", "bool", False, "streams",
   _("Rank Streams by Addon Priority"),
   _("Within the same title match, list streams from higher priority addons first"))
_p("stream_search_delay_seconds", "int", 0, "streams",
   _("Stream Search Delay"),
   _("Seconds a details page waits, once its details, artwork and cast are in, "
     "before searching for streams. Playing or picking an episode searches at once"),
   minimum=0, maximum=30)
_p("stream_tier_size", "int", 4, "streams",
   _("Providers per Set"),
   _("Providers are split into sets of this many: ID-based ones (IMDb/TMDB) "
     "first, then catalog ones, then the rest, torrent addons last. A details "
     "page asks a set at a time and the next only when no stream is in your first-choice quality "
     "and audio; 0 asks every provider at once"),
   minimum=0, maximum=50)
_p("stream_preferred_target", "int", 3, "streams",
   _("Preferred Providers to Find"),
   _("The search asks provider sets until this many providers had a direct "
     "stream in your first-choice resolution and any of your audio languages "
     "(several streams of one provider count once). The provider whose catalog "
     "you opened the title from always counts as one. With fewer providers it "
     "ends after the last set"),
   minimum=1, maximum=20)
_p("stream_first_round_id_sets", "int", 1, "streams",
   _("ID Sets in First Round"),
   _("How many sets of ID-based providers the first search round asks; each "
     "title starts at a different set"),
   minimum=0, maximum=10)
_p("stream_first_round_catalog_sets", "int", 1, "streams",
   _("Catalog Sets in First Round"),
   _("0 asks catalog providers only after every ID set; 1 asks one set of "
     "catalog providers together with the first ID set (two sets at once)"),
   minimum=0, maximum=10)
_p("stream_tier_mix_catalog", "bool", False, "streams",
   _("Mix Catalog Providers into ID Sets"),
   _("Put one catalog provider in each ID set instead of giving catalog "
     "providers sets of their own (Catalog Sets in First Round is then unused)"))
_p("stream_loading_timeout_seconds", "int", 30, "streams",
   _("Direct Stream Start Timeout"),
   _("Seconds to wait for a direct stream to start before trying the next one"),
   minimum=5, maximum=180)
_p("torrent_loading_timeout_seconds", "int", 180, "streams",
   _("Torrent Start Timeout"),
   _("Seconds to wait for a torrent to start playing before trying the next stream"),
   minimum=30, maximum=900, step=10)
_p("torrent_metadata_timeout_seconds", "int", 120, "streams",
   _("Torrent Metadata Timeout"),
   _("Seconds to wait for peers to send torrent metadata"),
   minimum=15, maximum=900, step=5)
_p("torrent_buffer_stall_timeout_seconds", "int", 90, "streams",
   _("Torrent Stall Timeout"),
   _("Seconds without download progress before a torrent is given up"),
   minimum=15, maximum=900, step=5)

# --- Playback ----------------------------------------------------------------
_p("resume_min_position_seconds", "int", 10, "playback",
   _("Resume Threshold"),
   _("Only offer to resume when more than this many seconds were watched"),
   minimum=0, maximum=600, step=5)
_p("player_content_advisory", "bool", True, "playback",
   _("Content Advisory"),
   _("When a title starts, briefly show its nudity, violence, profanity, drug and frightening-scene levels from the IMDb Parents Guide"))

# --- Subtitles ---------------------------------------------------------------
_p("subtitles_enabled", "bool", True, "subtitles",
   _("Show Subtitles"),
   _("Turn subtitles on when a video starts: the video's own track (SDH too) or a downloaded one. "
     "When off, videos start without subtitles; you can still pick one from the player menu"))
_p("subtitles_auto_download", "bool", True, "subtitles",
   _("Download Subtitles Automatically"),
   _("Fetch subtitles in your preferred languages from subtitle addons when playback starts"))
_p("subtitles_prefer_embedded", "bool", True, "subtitles",
   _("Prefer Embedded Subtitles"),
   _("Use a matching subtitle track inside the video instead of downloading one"))
_p("subtitles_autosync", "bool", True, "subtitles",
   _("Sync Subtitles Automatically"),
   _("Correct the timing of downloaded subtitles made for another version of the video, "
     "by comparing them with the video's own subtitles in any language"))
_p("subtitles_autosync_listen", "choice", LISTEN_ALWAYS, "subtitles",
   _("Sync Subtitles by Listening"),
   _("For videos without subtitles of their own: compare with where people speak. "
     "A stream is read in ten short parts, as much data as five minutes of playing it"),
   choices=(
       (LISTEN_ALWAYS, _("All Videos")),
       (LISTEN_FILES, _("Only Files on This Computer")),
       (LISTEN_NEVER, _("Off")),
   ))
_p("subtitles_download_count", "int", 3, "subtitles",
   _("Subtitles Downloaded per Video"),
   _("How many of the best matching subtitle files to fetch"),
   minimum=1, maximum=10)

# --- Torrents & downloads ----------------------------------------------------
_p("torrent_exit_cleanup", "choice", EXIT_CLEANUP_KEEP_ALL, "downloads",
   _("On Exit"),
   _("What to do with torrent data when PopcornBox closes. Kept torrents resume or seed "
     "in the background on the next launch (see Startup below)"),
   choices=(
       (EXIT_CLEANUP_DELETE_ALL, _("Delete All Torrent Data")),
       (EXIT_CLEANUP_KEEP_COMPLETED, _("Keep Completed Downloads")),
       (EXIT_CLEANUP_KEEP_ALL, _("Keep Everything")),
   ))
_p("torrent_keep_days", "int", 7, "downloads",
   _("Delete Downloads After (Days)"),
   _("Kept torrents and finished downloads older than this are deleted at startup and on exit; "
     "0 keeps them until you delete them"),
   minimum=0, maximum=99)
_p("torrent_storage_limit", "choice", STORAGE_LIMIT_PERCENT, "downloads",
   _("Storage Limit"),
   _("When kept torrents and finished downloads use more than this, the oldest are deleted. "
     "The newest is always kept, even if it is larger"),
   choices=(
       (STORAGE_LIMIT_SIZE, _("Fixed Size")),
       (STORAGE_LIMIT_PERCENT, _("Percent of Disk")),
       (STORAGE_LIMIT_OFF, _("No Limit")),
   ))
_p("torrent_storage_limit_percent", "int", 10, "downloads",
   _("Maximum Storage (% of Disk)"),
   _("Share of the drive that holds the downloads"),
   minimum=1, maximum=90)
_p("torrent_storage_limit_gb", "int", 10, "downloads",
   _("Maximum Storage (GB)"),
   minimum=1, maximum=10000)
_p("torrent_keep_free_gb", "int", 5, "downloads",
   _("Keep Free Disk Space (GB)"),
   _("When the drive has less free space than this, the oldest kept torrents and finished downloads "
     "are deleted, even under the storage limit; 0 turns this off"),
   minimum=0, maximum=500)
_p("streaming_download_limit_kbps", "int", 50, "downloads",
   _("Download Limit While Streaming (KiB/s)"),
   _("All torrents and downloads together while streams are searched or one plays, so that it gets the rest "
     "of the connection; 0 is unlimited"),
   minimum=0, maximum=1048576, step=50)
_p("season_parallel_downloads", "int", 2, "downloads",
   _("Episodes Downloaded at Once"),
   _("When downloading a whole season; the other episodes wait their turn"),
   minimum=1, maximum=5)
_p("torrent_background_limit_kbps", "int", 2048, "downloads",
   _("Background Download Limit (KiB/s)"),
   _("Speed limit for torrents downloading in the background or after you stop watching; 0 is unlimited"),
   minimum=0, maximum=1048576, step=256)
_p("torrent_download_limit_kbps", "int", 0, "downloads",
   _("Download Limit (KiB/s)"), _("Per torrent; 0 is unlimited"),
   minimum=0, maximum=1048576, step=256)
_p("torrent_upload_limit_kbps", "int", 50, "downloads",
   _("Upload Limit (KiB/s)"),
   _("Per torrent; 0 is unlimited. Uploads that fill the connection slow everything else on it"),
   minimum=0, maximum=1048576, step=64)
_p("torrent_connections_limit", "int", 500, "downloads",
   _("Maximum Peer Connections"), _("Per torrent"),
   minimum=20, maximum=5000, step=10)
_p("torrent_max_resumed_downloads", "int", 5, "downloads",
   _("Downloads Resumed at Startup"),
   _("Unfinished downloads restarted automatically when the app opens"),
   minimum=0, maximum=50)
_p("torrent_max_seeding", "int", 50, "downloads",
   _("Completed Torrents Seeded at Startup"), "",
   minimum=0, maximum=500)
_p("torrent_enable_dht", "bool", True, "downloads",
   _("DHT Peer Discovery"), _("Find peers without trackers"))
_p("torrent_enable_lsd", "bool", True, "downloads",
   _("Local Peer Discovery"), _("Find peers on your local network"))
_p("torrent_enable_port_mapping", "bool", True, "downloads",
   _("Router Port Mapping"), _("Open a port with UPnP and NAT-PMP for incoming peers"))

# --- Content & catalogs ------------------------------------------------------
_p("tmdb_watch_region", "str", "IN", "content",
   _("Streaming Service Region"),
   _("Two-letter country code used for streaming service catalogs (e.g. US, GB, IN)"))
_p("history_limit", "int", 100, "content",
   _("History Size"), _("Number of items kept in History"),
   minimum=10, maximum=2000, step=10)
_p("search_people", "bool", True, "content",
   _("Search People"), _("Show actors and crew whose names match a search, as cards before the titles"))
_p("discover_custom_plugin_catalogs", "bool", True, "content",
   _("Custom Plugins in All Catalogs"),
   _("Discover's All Catalogs also lists custom plugin catalogs, and searches "
     "without a catalog picked also search them. Plugins can be slow, so their "
     "rows come after the addons'"))
_p("addon_priority_order", "list", [], "addons")
_p("catalog_order", "list", [], "addons")
_p("hidden_catalogs", "list", [], "addons")

# --- Appearance ----------------------------------------------------------------
# Theme ids match appearance.THEMES; "default" leaves the stock look untouched.
_p("appearance_theme", "choice", "default", "appearance",
   _("Theme Color"), _("Accent used for selection, progress bars and switches"),
   choices=(
       ("default", _("Default")),
       ("custom", _("Custom")),
       ("white", _("White")),
       ("crimson", _("Crimson")),
       ("ocean", _("Ocean")),
       ("violet", _("Violet")),
       ("emerald", _("Emerald")),
       ("amber", _("Amber")),
       ("rose", _("Rose")),
   ))
_p("appearance_custom_color", "str", "#F06292", "appearance",
   _("Custom Theme Color"), _("Accent used when the Custom theme is selected"))
_p("appearance_amoled", "bool", False, "appearance",
   _("AMOLED Black"), _("Use pure black backgrounds for OLED screens"))
_p("appearance_blur", "bool", True, "appearance",
   _("Blur Effects"),
   _("Blur what is behind menus, dialogs, tooltips, notifications and floating widgets, and "
     "show the blurred desktop behind Downloads, Addons, Preferences and other plain pages. "
     "Off uses the standard GNOME colours"))
_p("appearance_blur_radius", "int", 12, "appearance",
   _("Blur Amount"),
   _("Blur radius in pixels for dialogs, notifications and floating widgets; the "
     "see-through window, menus and tooltips use the desktop's own blur"),
   minimum=1, maximum=40)
_p("home_show_hero", "bool", True, "appearance",
   _("Hero Banner"), _("Show a rotating featured title with its backdrop at the top of Home"))
_p("home_show_catalog_type", "bool", True, "appearance",
   _("Show Catalog Type"), _("Show the type suffix next to catalog names (Movie/Series)"))
_p("home_hide_unreleased", "bool", True, "appearance",
   _("Hide Unreleased Content"), _("Hide movies and shows that haven't been released yet"))
_HOME_ROW_CHOICES = (
    (1, _("1 Row")),
    (2, _("2 Rows")),
    (3, _("3 Rows")),
    (4, _("4 Rows")),
)
_p("home_cw_other_sources", "bool", False, "appearance",
   _("Continue Watching on Other Sources"),
   _("Also show Continue Watching when Home shows a single addon or plugin, "
     "not just PopcornBox"))
_p("home_cw_rows", "choice", 1, "appearance",
   _("Continue Watching Rows"),
   _("Stack Continue Watching into more rows that scroll together"),
   # 0 leaves the section out of Home; its own page still lists everything.
   choices=((0, _("Hide")),) + _HOME_ROW_CHOICES)
_p("home_catalog_rows", "choice", 2, "appearance",
   _("Catalog Rows"),
   _("Stack each catalog on Home and Discover (Unique off) into more rows that scroll together"),
   choices=_HOME_ROW_CHOICES)
_p("home_hide_watched", "bool", True, "appearance",
   _("Hide Watched Titles"),
   _("Hide titles marked as watched from Home, Discover and catalogs; search and your library still show them"))
_p("poster_card_auto", "bool", True, "appearance",
   _("Auto Card Size"),
   _("Adjust card width to window size so full cards fit each row"))
_p("poster_card_width", "int", 150, "appearance",
   _("Card Width"), "", minimum=96, maximum=200)
_p("poster_card_radius", "int", 8, "appearance",
   _("Corner Radius"), "", minimum=0, maximum=24)
_p("poster_landscape", "bool", False, "appearance",
   _("Landscape Posters"), _("Show catalog cards as wide backdrops instead of posters"))
_p("continue_watching_landscape", "bool", True, "appearance",
   _("Landscape Continue Watching"),
   _("Show Continue Watching cards as wide backdrops, separately from catalog rows"))
_p("live_tv_landscape", "bool", True, "appearance",
   _("Landscape Live TV & Radio"),
   _("Show Live TV and Radio cards in a wide landscape layout, separately from poster catalogs"))
_p("poster_hide_labels", "bool", True, "appearance",
   _("Hide Labels"), _("Show only the artwork, without title, year and rating"))
# Where a card shows its title, per kind of card. Year and rating appear on
# hover whenever they are not shown under the card.
CARD_LABEL_STYLES = (
    ("overlay", _("Title on Card")),
    ("artwork", _("Artwork Only")),
    ("title_below", _("Title Under Card")),
    ("full_below", _("Title, Year and Rating Under Card")),
)
CARD_LABEL_KEYS = {
    "movie": "poster_labels_movie",
    "series": "poster_labels_series",
    "anime": "poster_labels_anime",
    "live": "poster_labels_live",
}
_p("poster_labels_movie", "choice", "artwork", "appearance",
   _("Movie Cards"), _("Where movie cards show their title"), choices=CARD_LABEL_STYLES)
_p("poster_labels_series", "choice", "artwork", "appearance",
   _("Series Cards"), _("Where series cards show their title"), choices=CARD_LABEL_STYLES)
# Anime posters seldom carry their title, so their cards name it.
_p("poster_labels_anime", "choice", "overlay", "appearance",
   _("Anime Cards"), _("Where anime cards show their title"), choices=CARD_LABEL_STYLES)
_p("poster_labels_live", "choice", "artwork", "appearance",
   _("TV and Music Cards"), _("Where live TV, radio and music cards show their title"),
   choices=CARD_LABEL_STYLES)
_p("poster_title_only", "bool", False, "appearance",
   _("Title Only Labels"),
   _("Show just the title under cards, on up to two lines; year and rating appear on hover"))
_p("poster_title_image", "bool", True, "appearance",
   _("Use Image Title"),
   _("Show the title artwork on wide cards and the Home banner"))
_p("poster_text_title", "bool", True, "appearance",
   _("Show Text Title"),
   _("Show the title as text on wide cards with hidden labels when there is no artwork, or when image titles are off"))
_p("poster_hover_play", "bool", False, "appearance",
   _("Play Button on Hover"), _("Show a play button when hovering a card with hidden labels"))
_p("poster_live_play", "bool", True, "appearance",
   _("Play Button on TV and Music"),
   _("Show a play button when hovering a live TV or music card; it starts playing right away"))
_p("poster_card_tooltips", "bool", False, "appearance",
   _("Card Tooltips"), _("Show title details in a tooltip when hovering a card"))
_p("poster_depth_effect", "choice", "none", "appearance",
   _("Depth Style"),
   _("How card artwork stands off the page"),
   choices=(
       ("none", _("Flat")),
       ("lifted", _("Lifted")),
       ("floating", _("Floating")),
       ("glass", _("Glass")),
       ("bevel", _("Bevel")),
       ("framed", _("Framed")),
       ("cinematic", _("Cinematic Vignette")),
       ("spotlight", _("Spotlight")),
       ("glow", _("Accent Glow")),
       ("neon", _("Neon Edge")),
   ),
   # It was an on/off switch; on was the "Lifted" look.
   legacy=((True, "lifted"), (False, "none")))
_p("poster_hover_effect", "choice", "zoom", "appearance",
   _("Hover Effect"),
   _("What a card does under the pointer"),
   choices=(
       ("none", _("None")),
       ("zoom", _("Zoom")),
       ("rise", _("Rise")),
       ("pop", _("Pop Out")),
       ("tilt", _("3D Tilt")),
       ("swing", _("Swing")),
       ("brighten", _("Brighten")),
       ("dim", _("Dim")),
       ("outline", _("Outline & Shadow")),
       ("glow", _("Accent Glow")),
       ("spotlight", _("Spotlight Dim")),
   ))

# --- Storage -----------------------------------------------------------------
_p("disk_cache_max_mb", "int", 1024, "storage",
   _("Network Cache Size Limit (MiB)"),
   _("Oldest cached responses are removed once the cache grows past this size"),
   minimum=64, maximum=65536, step=64)


def _coerce(pref: Pref, value):
    """Return ``value`` as the pref's type, or the default when it is unusable."""
    try:
        if pref.kind == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            raise ValueError
        if pref.kind in ("int", "float"):
            if isinstance(value, bool):
                raise ValueError
            num = int(value) if pref.kind == "int" else float(value)
            if pref.minimum is not None and num < pref.minimum:
                num = type(num)(pref.minimum)
            if pref.maximum is not None and num > pref.maximum:
                num = type(num)(pref.maximum)
            return num
        if pref.kind == "choice":
            for old, new in pref.legacy:
                if type(value) is type(old) and value == old:
                    return new
            if value in {c[0] for c in pref.choices}:
                return value
            raise ValueError
        if pref.kind == "str":
            if isinstance(value, str):
                return value
            raise ValueError
        if pref.kind == "list":
            if isinstance(value, (list, tuple)):
                return [str(v) for v in value if v is not None]
            raise ValueError
    except (TypeError, ValueError):
        pass
    return _default(pref)


def _default(pref: Pref):
    return list(pref.default) if isinstance(pref.default, list) else pref.default


def default(key: str):
    return _default(PREFS[key])


def get(key: str):
    """Current value of ``key``, falling back to its default."""
    pref = PREFS[key]
    try:
        from . import database
        if database._is_testing() and database._under_user_data(database.DB_FILE):
            # Tests that do not redirect DB_FILE must not depend on whatever
            # the user chose in the real profile (writes there are blocked too).
            return _default(pref)
        raw = database.get_setting(key, None)
    except Exception:
        raw = None
    if raw is None:
        if key in _LEGACY_LABEL_KEYS:
            legacy = _legacy_label_style()
            if legacy:
                return legacy
        return _default(pref)
    return _coerce(pref, raw)


# Card labels used to be two switches for every card. Someone who turned
# "Hide Labels" off keeps labels under movie, series and TV cards.
_LEGACY_LABEL_KEYS = ("poster_labels_movie", "poster_labels_series", "poster_labels_live")


def _legacy_label_style():
    try:
        from . import database
        if database.get_setting("poster_hide_labels", None) is not False:
            return None
        return "title_below" if database.get_setting("poster_title_only", None) is True else "full_below"
    except Exception:
        return None


def set(key: str, value):  # noqa: A001 - module-level API mirrors get()
    pref = PREFS[key]
    from . import database
    database.set_setting(key, _coerce(pref, value))
    _notify(key)


def reset(keys=None):
    """Restore ``keys`` (default: every registered pref) to their defaults."""
    from . import database
    keys = list(PREFS) if keys is None else list(keys)
    database.set_settings_batch({k: _default(PREFS[k]) for k in keys})
    for k in keys:
        _notify(k)


def is_default(key: str) -> bool:
    return get(key) == default(key)


def keys_for_page(page: str) -> list[str]:
    return [k for k, p in PREFS.items() if p.page == page]


# --- change listeners -----------------------------------------------------------
_listeners: dict[str, list] = {}


def connect(key: str, callback):
    """Call ``callback(key, value)`` after ``key`` changes through this module."""
    _listeners.setdefault(key, []).append(callback)
    return (key, callback)


def disconnect(handle):
    key, callback = handle
    try:
        _listeners.get(key, []).remove(callback)
    except ValueError:
        pass


def _notify(key):
    value = get(key)
    for cb in list(_listeners.get(key, [])):
        try:
            cb(key, value)
        except Exception:
            pass


# --- typed helpers used by ranking code -------------------------------------


def quality_order() -> list[str]:
    """User's quality ranking, always a permutation of ``QUALITY_TIERS``."""
    order = [q for q in get("stream_quality_order") if q in QUALITY_TIERS]
    seen = []
    for q in order:
        if q not in seen:
            seen.append(q)
    for q in QUALITY_TIERS:
        if q not in seen:
            seen.append(q)
    return seen


def provider_priority() -> list[str]:
    """Provider names the user ordered by hand, best first (empty: the
    default order, see ``effective_provider_priority``)."""
    seen = []
    for name in get("stream_provider_priority") or []:
        name = str(name).strip()
        if name and name not in seen:
            seen.append(name)
    return seen


PROVIDER_ID = "id"
PROVIDER_CATALOG = "catalog"
PROVIDER_TITLE = "title"


def _addon_stream_kind(addon) -> str:
    """PROVIDER_ID for a Stremio addon that answers IMDb/TMDB IDs (it declares
    no ID prefixes, or tt/tmdb ones); PROVIDER_CATALOG for one that only knows
    the IDs of its own catalog ("abc:"), so the title is found in that
    catalog first."""
    prefixes = list(addon.get("idPrefixes") or [])
    for resource in addon.get("resources") or []:
        if isinstance(resource, dict) and resource.get("name") == "stream":
            prefixes.extend(resource.get("idPrefixes") or [])
    prefixes = [str(p).lower() for p in prefixes if p]
    if not prefixes or any(p.startswith(("tt", "tmdb")) for p in prefixes):
        return PROVIDER_ID
    return PROVIDER_CATALOG


def known_stream_providers() -> list[tuple[str, str]]:
    """(name, kind) for every provider that can return streams, in the
    default Provider Priority order:

    1. PROVIDER_ID: look titles up by IMDb/TMDB ID (custom plugins with
       lookup = "id", Stremio addons that take IMDb/TMDB IDs, Nuvio plugins
       that ask their site by ID).
    2. PROVIDER_CATALOG: find the title in their own catalog (Stremio addons
       keyed by their own IDs, custom plugins with a catalog).
    3. PROVIDER_TITLE: search by title (other custom plugins, Nuvio plugins
       that search their site by name), then providers only known from
       earlier playback.
    """
    import re
    from .app_log import logger
    from . import database
    id_custom, id_addons, nuvio, catalog_addons, catalog_custom, title_custom, played = \
        [], [], [], [], [], [], []
    title_nuvio = []
    try:
        if database._is_testing() and database._under_user_data(database.DB_FILE):
            # As in get(): tests must not rank by the real profile's providers.
            return []
    except Exception:
        pass
    try:
        for addon in database.get_addons():
            resources = addon.get("resources") or []
            if any((r == "stream") or (isinstance(r, dict) and r.get("name") == "stream") for r in resources):
                if _addon_stream_kind(addon) == PROVIDER_ID:
                    id_addons.append(addon.get("name"))
                else:
                    catalog_addons.append(addon.get("name"))
    except Exception as e:
        logger.debug(f"[PREFS] addon providers: {e}")
    try:
        # Nuvio plugins are handed a TMDB id, but many only read the title's
        # name with it and search their site (see plugin_lookup).
        from .plugin_lookup import searches_by_title
        for sc in database.get_plugin_scrapers():
            (title_nuvio if searches_by_title(sc.get("code")) else nuvio).append(sc.get("name"))
    except Exception as e:
        logger.debug(f"[PREFS] plugin providers: {e}")
    try:
        from . import custom_plugins
        for sc in custom_plugins.get_all_custom_scrapers():
            if not sc.get("stream_enabled", True):
                continue
            if str(sc.get("lookup") or "").lower() == "id":
                id_custom.append(sc.get("name"))
            elif sc.get("catalog_enabled") and custom_plugins.CAPABILITY_CATALOG in (sc.get("capabilities") or []):
                catalog_custom.append(sc.get("name"))
            else:
                title_custom.append(sc.get("name"))
    except Exception as e:
        logger.debug(f"[PREFS] custom plugin providers: {e}")
    try:
        for k, v in (database.get_all_settings() or {}).items():
            if str(k).startswith(("preferred_provider_", "preferred_direct_provider_", "last_provider",
                                  "last_direct_provider")) and isinstance(v, str):
                played.append(v)
    except Exception as e:
        logger.debug(f"[PREFS] played providers: {e}")

    def _sorted(names):
        return sorted((str(n or "").strip() for n in names if str(n or "").strip()),
                      key=lambda n: re.sub(r"^\W+", "", n).lower())

    seen, result = {""}, []
    for names, kind in ((id_custom, PROVIDER_ID), (id_addons, PROVIDER_ID), (nuvio, PROVIDER_ID),
                        (catalog_addons, PROVIDER_CATALOG), (catalog_custom, PROVIDER_CATALOG),
                        (title_custom, PROVIDER_TITLE), (title_nuvio, PROVIDER_TITLE),
                        (played, PROVIDER_TITLE)):
        for n in _sorted(names):
            if n.lower() not in seen:
                seen.add(n.lower())
                result.append((n, kind))
    return result


_effective_cache = {"key": None, "at": 0.0, "order": [], "kinds": {}}


def _refresh_provider_cache():
    import time
    user = provider_priority()
    key = tuple(user)
    now = time.monotonic()
    cache = _effective_cache
    if cache["key"] == key and now - cache["at"] < 10.0:
        return cache
    known = known_stream_providers()
    order = list(user)
    chosen = {n.lower() for n in user}
    for name, _kind in known:
        if name.lower() not in chosen:
            chosen.add(name.lower())
            order.append(name)
    cache.update(key=key, at=now, order=order, kinds={n.lower(): k for n, k in known})
    return cache


def effective_provider_priority() -> list[str]:
    """The provider order streams are ranked by: the user's own order, then
    every other known provider in the default order (ID-based search, then
    catalog-provided titles, then title search). Cached for a few seconds:
    stream sort keys call this once per stream."""
    return _refresh_provider_cache()["order"]


def provider_kind(name) -> str | None:
    """PROVIDER_ID / PROVIDER_CATALOG / PROVIDER_TITLE for a known provider
    name, None when it is not known."""
    return _refresh_provider_cache()["kinds"].get(str(name or "").strip().lower())


def catalog_row_key(manifest_url, catalog_id, catalog_type) -> str:
    return f"{manifest_url or ''}|{catalog_id or ''}|{str(catalog_type or '').strip().lower()}"


def addon_rank_map() -> dict[str, int]:
    """manifest_url -> rank score (higher is better); empty when unset."""
    order = get("addon_priority_order")
    n = len(order)
    return {url: n - i for i, url in enumerate(order)}
