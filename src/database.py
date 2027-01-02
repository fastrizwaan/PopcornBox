import json
import os
import sys
import threading
import sqlite3
import shutil
import tempfile
import time
import logging
import re
import unicodedata
import atexit
import contextlib
import copy
import hashlib
from pathlib import Path

from .app_paths import DATA_DIR_OVERRIDE

# Moved out of this module. Re-exported because code here, other modules,
# tests, or the new modules themselves (as _db.<name>) reach them here.
from .db_stream_history import (  # noqa: F401
    WORKING_STREAM_LIMIT, _prune_working_streams, STREAM_HISTORY_PER_ITEM,
    _record_stream_history, _forget_stream_history, get_stream_history,
    _extract_all_item_ids, _compact_stream_queue,
)
from .db_working_streams import (  # noqa: F401
    _normalize_stream_for_storage, is_stream_stale, save_torrent_files,
    get_torrent_files, save_series_pack_torrent, get_series_pack_torrent,
    save_working_stream, save_playback_preferences, clear_working_stream,
    get_working_stream,
)
from .db_plugin_code import (  # noqa: F401
    _plugin_code_for_disk, _write_plugin_code_files,
    _prune_plugin_code_files, _inline_plugin_code,
)
from .db_library import (  # noqa: F401
    get_favorites, add_favorite, remove_favorite, is_favorite,
    add_favorites_batch, get_watched, add_watched, remove_watched,
    is_watched, is_hidden_watched, add_watched_batch, get_history,
    add_history, clear_history, add_history_batch, remove_history,
)
from .db_continue_watching import (  # noqa: F401
    is_scraper_image_url, is_canonical_image_url,
    _continue_watching_item_ids, get_continue_watching_dismissals,
    get_continue_watching, get_continue_watching_item,
    save_continue_watching, save_continue_watching_async,
    remove_continue_watching, add_continue_watching_batch,
    add_continue_watching_dismissals_batch,
)
from .db_downloads import (  # noqa: F401
    get_downloads, add_download, update_http_download_status, set_record_seconds,
    set_download_paused, set_download_finished, _download_stats_unsaved,
    update_download_stats, remove_download, clear_downloads,
    retain_downloads, add_downloads_batch, mark_download_episode_done,
    get_season_queue, save_season_queue,
)
from .db_settings import (  # noqa: F401
    get_setting, get_all_settings, set_setting, set_settings_batch,
    is_kids_safe_mode, set_kids_safe_mode, is_restricted_content_hidden,
    is_18_only_mode, is_r_only_mode, is_adults_only_mode, rating_mode,
    is_adult_content_hidden, set_adult_content_hidden, get_addon_health,
    update_addon_health, set_all_addons_health,
)
from .db_addons import (  # noqa: F401
    get_addons, add_addon, update_addon_catalogs, remove_addon,
    clear_title_cached_streams, clear_all_cached_streams,
    clear_all_cached_streams_async, set_addon_enabled,
    set_addon_catalogs_enabled, set_addon_streams_enabled,
    get_plugin_repositories, save_plugin_repository,
    remove_plugin_repository, get_plugin_scrapers, save_plugin_scrapers,
    toggle_plugin_scraper,
)
from .db_metadata import (  # noqa: F401
    register_genre_listener, unregister_genre_listener,
    _notify_genre_listeners, extract_clean_year, record_tmdb_language_fix,
    get_tmdb_language_fixes, get_cached_metadata,
    get_metadata_needing_hydration, get_cached_item_ratings,
    save_item_ratings, hydrate_items_from_metadata, save_cached_metadata, forget_title,
)
from .db_title_reset import reset_title, title_setting_key  # noqa: F401
from .db_genres_countries import (  # noqa: F401
    IMDB_MOVIE_GENRES, IMDB_SERIES_GENRES, DEFAULT_ANIME_GENRES,
    ALL_LANGUAGE_GENRES, LANGUAGE_CODE_MAP, LANGUAGE_NAME_TO_CODE,
    is_language_genre, get_language_code, normalize_imdb_genre,
    _extract_metadata_genres, get_country_iso_code, get_country_languages,
    get_fetch_languages, get_countries_for_language,
    normalize_country_name, name_country_codes, _extract_metadata_countries, is_clean_genre,
    get_stored_genres,
)
from .db_cached_items import (  # noqa: F401
    get_cached_items_by_country, get_cached_items_by_genre,
    get_cached_items_by_year, _normalized_search_tokens, _escape_like,
    get_cached_items_by_search, get_stored_years,
)
from .db_dropdowns import (  # noqa: F401
    invalidate_dropdown_caches, _DROPDOWN_SCANS, get_available_countries,
    get_available_years, get_available_sort_options,
    get_available_languages, _scan_stored_languages, get_available_genres,
)
from .db_stream_cache import (  # noqa: F401
    get_cached_streams, save_cached_streams, save_stream_cache_gaps,
    get_stream_cache_gaps, _is_torrent_stream, save_cached_streams_partial,
    save_cached_streams_full, delete_cached_metadata,
    delete_cached_streams, get_cached_trailer_stream,
    save_cached_trailer_stream, get_cached_subtitles,
    save_cached_subtitles,
)
from .db_catalog_cache import (  # noqa: F401
    _MEM_CATALOG_CACHE, _MEM_CATALOG_LOCK, CATALOG_CACHE_HOURS,
    get_cached_catalog, is_catalog_cache_fresh, save_cached_catalog,
    clear_all_cached_catalogs,
)
from .db_progress import (  # noqa: F401
    flush_progress,
)

_db_lock = threading.RLock()
_cache_db_lock = threading.RLock()
_db_corrupted = False

# Metadata hydration is disabled to avoid per-card SQLite enrichment and
# background metadata work during catalog rendering.
METADATA_HYDRATION_ENABLED = False

# Continue-watching writes are the only ones that fire on a timer during
# playback. They go through a single background worker so the fsync-backed
# data.json rewrite never blocks the GTK thread. The generation counter makes
# any pending async write obsolete as soon as a newer sync write (close player,
# dismissal, episode advance) happens, preserving write order.
_cw_write_gen_lock = threading.Lock()
_cw_write_gen = 0
_cw_save_executor = None

# In-memory cache for data.json to avoid repeated file reads
_json_cache = None
_json_cache_valid = False

# Persistent SQLite connection (reused across all cache calls)
_cache_conn = None
_cache_db_initialized = False
# The main thread's own read-only connection, paired with the shared
# connection it was opened beside: (shared, reader).
_main_reader = None
# The shared connection and the file it opened: (connection, path).
_cache_conn_path = None
_test_cache_dir = None
_stream_cache_clear_pending = 0
_stream_cache_clear_pending_lock = threading.Lock()

def _is_testing():
    return (
        "unittest" in sys.modules
        or "pytest" in sys.modules
        or bool(os.environ.get("POPCORN_TEST"))
    )

# PopcornBox keeps its data (database, custom plugins, downloads, torrents)
# only in the Flatpak's data directory, never in ~/.local/share: run from a
# source checkout it uses the same folder as the installed Flatpak.
FLATPAK_DATA_DIR = Path.home() / ".var/app/io.github.fastrizwaan.PopcornBox/data/popcorn-box"
if _is_testing():
    # Unit tests get a throwaway data directory; suites re-point it further.
    BASE_DIR = Path(tempfile.mkdtemp(prefix="popcornbox-test-data-"))
    atexit.register(shutil.rmtree, str(BASE_DIR), True)
elif DATA_DIR_OVERRIDE:
    BASE_DIR = Path(DATA_DIR_OVERRIDE)
elif os.environ.get("FLATPAK_ID"):
    _xdg_data = os.environ.get("XDG_DATA_HOME")
    BASE_DIR = Path(_xdg_data) / "popcorn-box" if _xdg_data else FLATPAK_DATA_DIR
else:
    BASE_DIR = FLATPAK_DATA_DIR

CONFIG_DIR = BASE_DIR / "config"
os.makedirs(CONFIG_DIR, exist_ok=True)

DB_FILE = CONFIG_DIR / "data.json"

HISTORY_LIMIT = 100

DEFAULT_ADDONS = [
    {
        "id": "popcornbox.catalog",
        "name": "PopcornBox Catalog",
        "version": "1.0.0",
        "description": "Movie and series catalogs powered by TMDB.",
        "manifest_url": "builtin://popcornbox-catalog",
        "enabled": True,
        "catalogs_enabled": True,
        "resources": ["catalog"],
        "types": ["movie", "series"],
        "catalogs": [
            {"type": "movie", "id": "popular", "name": "Popular"},
            {"type": "movie", "id": "new-on-streaming", "name": "New on streaming"},
            {"type": "movie", "id": "top-rated", "name": "Top Rated"},
            {"type": "series", "id": "popular", "name": "Popular"},
            {"type": "series", "id": "new-on-streaming", "name": "New on streaming"},
            {"type": "series", "id": "top-rated", "name": "Top Rated"},
        ],
    },
    {
        # The secondary language (tmdb_languages), Hindi by default. Off until the user turns it on.
        "id": "popcornbox.hindi",
        "name": "PopcornBox Secondary",
        "version": "1.0.0",
        "description": "Movie and series catalogs in your second language, powered by TMDB.",
        "manifest_url": "builtin://popcornbox-hindi",
        "enabled": False,
        "catalogs_enabled": True,
        "resources": ["catalog"],
        "types": ["movie", "series"],
        "catalogs": [
            {"type": "movie", "id": "hindi-popular", "name": "Popular"},
            {"type": "movie", "id": "hindi-trending", "name": "Trending"},
            {"type": "movie", "id": "hindi-new-on-streaming", "name": "New on streaming"},
            {"type": "movie", "id": "hindi-top-rated", "name": "Top Rated"},
            {"type": "series", "id": "hindi-popular", "name": "Popular"},
            {"type": "series", "id": "hindi-trending", "name": "Trending"},
            {"type": "series", "id": "hindi-new-on-streaming", "name": "New on streaming"},
            {"type": "series", "id": "hindi-top-rated", "name": "Top Rated"},
        ],
    },
    {
        # Bundled but optional: subtitles come only from enabled addons, so
        # turning this off (or removing it) stops every OpenSubtitles lookup.
        "id": "org.stremio.opensubtitlesv3",
        "name": "OpenSubtitles v3",
        "version": "1.0.0",
        "description": "Subtitles for movies and series from OpenSubtitles.",
        "manifest_url": "https://opensubtitles-v3.strem.io/manifest.json",
        "enabled": True,
        "resources": ["subtitles"],
        "types": ["movie", "series"],
        "idPrefixes": ["tt"],
        "catalogs": [],
        "logo": "https://www.strem.io/images/addons/opensubtitles-logo.png",
    },
    {
        "id": "cinemeta",
        "name": "Cinemeta",
        "version": "3.0.0",
        "description": "Provides movies and series catalogs from IMDb.",
        "manifest_url": "https://v3-cinemeta.strem.io/manifest.json",
        "enabled": False,
        "resources": ["catalog", "meta"],
        "types": ["movie", "series"],
        "idPrefixes": ["tt"],
        "catalogs": [
            {"type": "movie", "id": "top", "genres": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western"], "extra": [{"name": "genre", "options": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western"]}, {"name": "search"}, {"name": "skip"}], "name": "Popular"},
            {"type": "movie", "id": "year", "genres": ["2026","2025","2024","2023","2022","2021","2020","2019","2018","2017","2016","2015","2014","2013","2012","2011","2010","2009","2008","2007","2006","2005","2004","2003","2002","2001","2000","1999","1998","1997","1996","1995","1994","1993","1992","1991","1990","1989","1988","1987","1986","1985","1984","1983","1982","1981","1980","1979","1978","1977","1976","1975","1974","1973","1972","1971","1970","1969","1968","1967","1966","1965","1964","1963","1962","1961","1960","1959","1958","1957","1956","1955","1954","1953","1952","1951","1950","1949","1948","1947","1946","1945","1944","1943","1942","1941","1940","1939","1938","1937","1936","1935","1934","1933","1932","1931","1930","1929","1928","1927","1926","1925","1924","1923","1922","1921","1920"], "extra": [{"name": "genre", "options": ["2026","2025","2024","2023","2022","2021","2020","2019","2018","2017","2016","2015","2014","2013","2012","2011","2010","2009","2008","2007","2006","2005","2004","2003","2002","2001","2000","1999","1998","1997","1996","1995","1994","1993","1992","1991","1990","1989","1988","1987","1986","1985","1984","1983","1982","1981","1980","1979","1978","1977","1976","1975","1974","1973","1972","1971","1970","1969","1968","1967","1966","1965","1964","1963","1962","1961","1960","1959","1958","1957","1956","1955","1954","1953","1952","1951","1950","1949","1948","1947","1946","1945","1944","1943","1942","1941","1940","1939","1938","1937","1936","1935","1934","1933","1932","1931","1930","1929","1928","1927","1926","1925","1924","1923","1922","1921","1920"]}, {"name": "skip"}], "name": "New"},
            {"type": "movie", "id": "imdbRating", "genres": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western"], "extra": [{"name": "genre", "options": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western"]}, {"name": "skip"}], "name": "Featured"},
            {"type": "series", "id": "top", "genres": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western","Reality-TV","Talk-Show","Game-Show"], "extra": [{"name": "genre", "options": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western","Reality-TV","Talk-Show","Game-Show"]}, {"name": "search"}, {"name": "skip"}], "name": "Popular"},
            {"type": "series", "id": "year", "genres": ["2026","2025","2024","2023","2022","2021","2020","2019","2018","2017","2016","2015","2014","2013","2012","2011","2010","2009","2008","2007","2006","2005","2004","2003","2002","2001","2000","1999","1998","1997","1996","1995","1994","1993","1992","1991","1990","1989","1988","1987","1986","1985","1984","1983","1982","1981","1980","1979","1978","1977","1976","1975","1974","1973","1972","1971","1970","1969","1968","1967","1966","1965","1964","1963","1962","1961","1960"], "extra": [{"name": "genre", "options": ["2026","2025","2024","2023","2022","2021","2020","2019","2018","2017","2016","2015","2014","2013","2012","2011","2010","2009","2008","2007","2006","2005","2004","2003","2002","2001","2000","1999","1998","1997","1996","1995","1994","1993","1992","1991","1990","1989","1988","1987","1986","1985","1984","1983","1982","1981","1980","1979","1978","1977","1976","1975","1974","1973","1972","1971","1970","1969","1968","1967","1966","1965","1964","1963","1962","1961","1960"]}, {"name": "skip"}], "name": "New"},
            {"type": "series", "id": "imdbRating", "genres": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western","Reality-TV","Talk-Show","Game-Show"], "extra": [{"name": "genre", "options": ["Action","Adventure","Animation","Biography","Comedy","Crime","Documentary","Drama","Family","Fantasy","History","Horror","Mystery","Romance","Sci-Fi","Sport","Thriller","War","Western","Reality-TV","Talk-Show","Game-Show"]}, {"name": "skip"}], "name": "Featured"}
        ]
    }
]

def _default_addons():
    """A private copy of DEFAULT_ADDONS: the user's addon dicts get mutated
    (enabled flags, catalogs), which must never reach the module constant."""
    return copy.deepcopy(DEFAULT_ADDONS)


class _FallbackDB(dict):
    """Stand-in returned when data.json could not be read. It holds defaults,
    not the user's data, so _write_db refuses to save it over data.json."""


def _fallback_db():
    return _FallbackDB({"favorites": [], "watched": [], "history": [], "downloads": [],
                        "settings": {}, "addons": _default_addons()})


def _ensure_db():
    if not CONFIG_DIR.exists():
        CONFIG_DIR.mkdir(parents=True)
    if not DB_FILE.exists():
        # Atomic initial creation: a crash mid-write must not leave a truncated
        # data.json that would latch the corruption path on next start.
        temp_file = DB_FILE.with_name(f"data.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(temp_file, "w") as f:
                json.dump({"favorites": [], "watched": [], "history": [], "continue_watching": [], "downloads": [], "settings": {}, "addons": DEFAULT_ADDONS}, f, indent=2)
            temp_file.replace(DB_FILE)
        except Exception:
            try:
                if temp_file.exists():
                    temp_file.unlink()
            except Exception:
                pass
            raise

def _sanitize_for_json(obj, depth=0):
    """Recursively clean objects for json serialization, stripping callables and non-serializables."""
    if depth > 30:
        return None
    if isinstance(obj, dict):
        clean = {}
        for k, v in list(obj.items()):
            if callable(v) or k == "_on_hydrated":
                continue
            clean_v = _sanitize_for_json(v, depth + 1)
            if clean_v is not None or v is None:
                clean[str(k)] = clean_v
        return clean
    elif isinstance(obj, (list, tuple, set)):
        clean_list = []
        for item in list(obj):
            if callable(item):
                continue
            clean_item = _sanitize_for_json(item, depth + 1)
            clean_list.append(clean_item)
        return clean_list
    elif isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    elif hasattr(obj, "__str__"):
        return str(obj)
    return None

def _reject_non_json(obj):
    raise TypeError(f"{type(obj).__name__} is not JSON data")


def _read_db():
    global _db_corrupted, _json_cache, _json_cache_valid
    if _json_cache_valid and _json_cache is not None:
        return _json_cache
    with _db_lock:
        if _json_cache_valid and _json_cache is not None:
            return _json_cache
        _ensure_db()
        try:
            with open(DB_FILE, "r") as f:
                data = json.load(f)
            _inline_plugin_code(data, DB_FILE)
            migrated = False
            # Migrate older databases
            if "history" not in data:
                data["history"] = []
            if "continue_watching" not in data:
                data["continue_watching"] = []
            else:
                # Prune bloated stream_queue and selected_torrent from continue_watching
                for item in data.get("continue_watching", []):
                    if isinstance(item, dict):
                        q = item.get("stream_queue")
                        if isinstance(q, list) and len(q) > 2:
                            _compact_stream_queue(item)
                            migrated = True
                        elif isinstance(q, list) and q:
                            norm_q = [_normalize_stream_for_storage(s) or s for s in q]
                            if norm_q != q:
                                item["stream_queue"] = norm_q
                                migrated = True
                        st = item.get("selected_torrent")
                        if isinstance(st, dict):
                            norm_st = _normalize_stream_for_storage(st) or st
                            if norm_st != st:
                                item["selected_torrent"] = norm_st
                                migrated = True
            # History entries kept the whole failover queue (up to ~70
            # streams) that nothing reads back; trim it like continue_watching.
            for item in data.get("history", []):
                if isinstance(item, dict) and _compact_stream_queue(item):
                    migrated = True
            if "downloads" not in data:
                data["downloads"] = []
            if "plugin_repositories" not in data:
                data["plugin_repositories"] = []
            if "plugin_scrapers" not in data:
                data["plugin_scrapers"] = []
            # The first CloudStream support kept these beside the settings; drop the
            # leftovers. The current one lives in settings["cloudstream_*"]: keep those.
            for stale_key in ("cloudstream_repositories", "cloudstream_plugins"):
                if stale_key in data:
                    data.pop(stale_key)
                    migrated = True
            if "settings" not in data:
                data["settings"] = {}
            if "hide_adult_content" not in data["settings"]:
                data["settings"]["hide_adult_content"] = False
            if "kids_safe_mode" not in data["settings"]:
                data["settings"]["kids_safe_mode"] = False
            if "addons" not in data:
                data["addons"] = _default_addons()
                # Nothing bundled to remove on a fresh install.
                data["settings"]["unbundled_addons_removed_v1"] = True
                migrated = True
            else:
                # If popcornbox.catalog was previously marked as removed during retirement, restore it
                settings = data.setdefault("settings", {})
                if "removed_default_addons" in settings and "popcornbox.catalog" in settings["removed_default_addons"]:
                    settings["removed_default_addons"].remove("popcornbox.catalog")
                    migrated = True

                # Remove the formerly bundled Anime Kitsu and IPTV Org addons,
                # once: an install that already went through this keeps the
                # copies the user added back themselves.
                unbundled_ids = {"anime-kitsu", "local.iptv-org"}
                unbundle_marker = "unbundled_addons_removed_v1"
                unbundle_settings = data.setdefault("settings", {})
                unbundled_removed = False
                already_unbundled = (
                    unbundle_settings.get(unbundle_marker)
                    or unbundled_ids <= set(unbundle_settings.get("removed_default_addons", []))
                )
                if not already_unbundled:
                    initial_count = len(data["addons"])
                    data["addons"] = [
                        a for a in data["addons"]
                        if a.get("id") not in unbundled_ids
                        and "anime-kitsu.strem.fun" not in str(a.get("manifest_url", "")).lower()
                        and "iptv-org.github.io" not in str(a.get("manifest_url", "")).lower()
                    ]
                    unbundled_removed = len(data["addons"]) != initial_count
                if not unbundle_settings.get(unbundle_marker):
                    unbundle_settings[unbundle_marker] = True
                    migrated = True
                migrated = migrated or unbundled_removed
                if unbundled_removed:
                    removed_defs = set(data.get("settings", {}).get("removed_default_addons", []))
                    removed_defs.update(unbundled_ids)
                    data.setdefault("settings", {})["removed_default_addons"] = list(removed_defs)
                    try:
                        with _cache_db_lock:
                            conn = _get_cache_db()
                            c = conn.cursor()
                            c.execute("DELETE FROM addon_catalog_cache WHERE manifest_url LIKE '%anime-kitsu%' OR manifest_url LIKE '%iptv-org%'")
                            c.execute("DELETE FROM catalog_cache WHERE catalog_url LIKE '%anime-kitsu%' OR catalog_url LIKE '%iptv-org%'")
                            conn.commit()
                    except Exception:
                        pass

                # Ensure default/bundled addons are present in the user database unless intentionally removed
                removed_defaults = set(data.get("settings", {}).get("removed_default_addons", []))
                for default_addon in DEFAULT_ADDONS:
                    if default_addon.get("id") in removed_defaults:
                        continue
                    found = False
                    for a in data["addons"]:
                        # Match the URL too: an addon pulled from Stremio may
                        # carry the same manifest under a different id.
                        if (a.get("id") == default_addon["id"]
                                or a.get("manifest_url") == default_addon["manifest_url"]):
                            found = True
                            if a.get("name") == "PopcornBox Hindi":
                                # Renamed when its language became a choice
                                a["name"] = default_addon["name"]
                                a["description"] = default_addon["description"]
                                migrated = True
                            # Migrate missing resources/types/idPrefixes to existing default addons
                            if "resources" in default_addon and "resources" not in a:
                                a["resources"] = default_addon["resources"]
                                migrated = True
                            if "types" in default_addon and "types" not in a:
                                a["types"] = default_addon["types"]
                                migrated = True
                            if "idPrefixes" in default_addon and "idPrefixes" not in a:
                                a["idPrefixes"] = default_addon["idPrefixes"]
                                migrated = True

                            # Migrate missing catalogs to existing addons
                            if "catalogs" in default_addon and "catalogs" not in a:
                                a["catalogs"] = default_addon["catalogs"]
                                migrated = True
                                
                            # Migrate Cinemeta to have genres, 'year' catalog, and updated 'Featured' name
                            if a.get("id") == "cinemeta" and "catalogs" in a:
                                has_extra = any("extra" in cat for cat in a["catalogs"])
                                has_year = any(cat.get("id") == "year" for cat in a["catalogs"])
                                has_old_imdb_name = any(cat.get("id") == "imdbRating" and cat.get("name") == "IMDb Rating" for cat in a["catalogs"])
                                if not has_extra or not has_year or has_old_imdb_name:
                                    a["catalogs"] = default_addon["catalogs"]
                                    migrated = True
                            # Migrate dead TMDB url
                            if a.get("id") == "org.stremio.tmdb" and ("tmdb.strem.fun" in a.get("manifest_url", "") or "tmdb-addon.strem.io" in a.get("manifest_url", "")):
                                a["manifest_url"] = "https://94c8cb9f702d-tmdb-addon.baby-beamup.club/manifest.json"
                                migrated = True
                            break
                    if not found:
                        data["addons"].append(copy.deepcopy(default_addon))
                        migrated = True

                # Apply the disabled-by-default change for Cinemeta once to existing installs.
                # Subsequent reads preserve the user's own toggle choice.
                settings = data.setdefault("settings", {})
                cinemeta_default_marker = "cinemeta_disabled_by_default_v3"
                if not settings.get(cinemeta_default_marker):
                    for addon in data.get("addons", []):
                        if (
                            addon.get("id") == "cinemeta"
                            or "cinemeta" in str(addon.get("manifest_url", "")).lower()
                        ):
                            addon["enabled"] = False
                            migrated = True
                    settings[cinemeta_default_marker] = True
                    migrated = True

                # Ensure stream-only addons do not retain stale catalogs
                for a in data["addons"]:
                    resources = a.get("resources")
                    if a.get("catalogs") and isinstance(resources, list) and resources and not any(
                        (r.get("name") if isinstance(r, dict) else r) == "catalog" for r in resources
                    ):
                        a["catalogs"] = []
                        migrated = True

                # Deduplicate addons by ID or name
                unique_addons = []
                seen_addon_ids = set()
                seen_addon_names = set()
                for a in data["addons"]:
                    aid = a.get("id")
                    aname = a.get("name")
                    if aid and aid in seen_addon_ids:
                        continue
                    if aname and aname in seen_addon_names and ("tmdb" in str(aid).lower() or "tmdb" in str(aname).lower()):
                        continue
                    if aid:
                        seen_addon_ids.add(aid)
                    if aname:
                        seen_addon_names.add(aname)
                    unique_addons.append(a)
                if len(unique_addons) != len(data["addons"]):
                    data["addons"] = unique_addons
                    migrated = True
                else:
                    data["addons"] = unique_addons

                # Ensure all addons have valid types, resources, catalogs conforming to Stremio spec
                for a in data.get("addons", []):
                    if not isinstance(a.get("catalogs"), list):
                        a["catalogs"] = []
                        migrated = True
                    if not isinstance(a.get("resources"), list) or not a["resources"]:
                        a["resources"] = ["catalog", "meta"] if a["catalogs"] else ["stream"]
                        migrated = True
                    raw_types = a.get("types")
                    if not isinstance(raw_types, list) or not raw_types:
                        found_types = set()
                        for cat in a.get("catalogs", []):
                            if isinstance(cat, dict) and cat.get("type"):
                                found_types.add(str(cat["type"]))
                        if found_types:
                            a["types"] = sorted(list(found_types))
                        elif any((isinstance(r, str) and r == "stream") or (isinstance(r, dict) and r.get("name") == "stream") for r in a.get("resources", [])):
                            a["types"] = ["movie", "series", "anime", "other"]
                        else:
                            a["types"] = ["movie", "series"]
                        migrated = True

            if migrated:
                _write_db(data)
            _json_cache = data
            _json_cache_valid = True
            return data
        except json.JSONDecodeError as e:
            logging.error(f"Database file is corrupted: {e}. Attempting recovery from backup or defaults.")
            try:
                bak = DB_FILE.with_suffix(".corrupt.bak")
                if DB_FILE.exists():
                    DB_FILE.rename(bak)
            except Exception:
                pass
            _ensure_db()
            try:
                with open(DB_FILE, "r") as f:
                    _json_cache = json.load(f)
                    _inline_plugin_code(_json_cache, DB_FILE)
                    _json_cache_valid = True
                    return _json_cache
            except Exception:
                pass
            _db_corrupted = True
            logging.error("Database recovery failed. Writes are disabled to protect existing data.")
            return _fallback_db()
        except Exception as e:
            # Transient I/O problems (permissions, disk full, FUSE hiccups) must
            # not permanently disable writes for the whole session; only real
            # corruption latches _db_corrupted above.
            # The defaults returned here are marked so that a caller's
            # read-modify-write cannot save them over the real data.json.
            logging.warning(f"Transient database read failure: {e}")
            return _fallback_db()

_watched_ids_cache = None
_favorites_ids_cache = None

def _invalidate_id_sets():
    global _watched_ids_cache, _favorites_ids_cache
    _watched_ids_cache = None
    _favorites_ids_cache = None

def _get_watched_ids_set():
    global _watched_ids_cache
    if _watched_ids_cache is not None:
        return _watched_ids_cache
    s = set()
    for w in _read_db().get("watched", []):
        s.update(_extract_all_item_ids(w))
    _watched_ids_cache = s
    return s

def _get_favorites_ids_set():
    global _favorites_ids_cache
    if _favorites_ids_cache is not None:
        return _favorites_ids_cache
    s = set()
    for f in _read_db().get("favorites", []):
        s.update(_extract_all_item_ids(f))
    _favorites_ids_cache = s
    return s

def reset_json_cache():
    global _json_cache, _json_cache_valid
    # Synchronize with readers/writers: _read_db checks _json_cache_valid and
    # returns _json_cache under _db_lock, so invalidation must hold it too.
    with _db_lock:
        _json_cache = None
        _json_cache_valid = False
        _invalidate_id_sets()

def _under_user_data(path):
    """True when writing here would touch the real user data directories."""
    text = str(path)
    return (str(Path.home() / ".local/share/popcorn-box") in text
            or ".var/app/io.github.fastrizwaan.PopcornBox/data/popcorn-box" in text)

def _db_trace(label, started, detail=""):
    """Add slow database work to the active playback timeline (no-op otherwise)."""
    elapsed = time.perf_counter() - started
    if elapsed < 0.1:
        return
    try:
        from . import utils
        message = f"{detail} {elapsed:.3f}s".strip()
        utils.playback_trace(label, f"{message} [{threading.current_thread().name}]")
    except Exception:
        pass

# Every data.json write is serialized on one background worker. Callers only
# update the in-memory database and enqueue a snapshot; JSON encoding + fsync
# (0.6-0.9 s for a 14 MB database) previously ran while holding _db_lock, which
# stalled the GTK main loop for seconds whenever playback saved its state.
_db_writer_cv = threading.Condition()
_db_writer_queue = []
_db_writer_thread = None
_db_writer_stop = False
_db_writer_busy = False


def _db_writer_loop():
    global _db_writer_busy
    while True:
        with _db_writer_cv:
            while not _db_writer_queue and not _db_writer_stop:
                _db_writer_cv.wait()
            if not _db_writer_queue and _db_writer_stop:
                return
            target, payload, caller = _db_writer_queue.pop(0)
            _db_writer_busy = True
        try:
            _write_db_file(target, payload, caller)
        finally:
            with _db_writer_cv:
                _db_writer_busy = False
                _db_writer_cv.notify_all()


def _write_db_file(target, payload, caller=""):
    global _json_cache, _json_cache_valid
    started = time.perf_counter()
    if _db_corrupted:
        return
    # Mutations happen under _db_lock, so the text is encoded there; the
    # write+fsync below runs without it so readers and savers keep moving.
    with _db_lock:
        encode_started = time.perf_counter()
        try:
            # The C encoder turns a clean database into text in a few ms and
            # never yields the GIL midway. The Python sanitize pass below costs
            # several times that and, while the UI and stream workers compete
            # for the GIL, stretched to 0.4 s with _db_lock held, so every
            # save from the main thread waited behind it.
            disk_payload, pending_code, used_code = _plugin_code_for_disk(payload)
            text = json.dumps(disk_payload, indent=2, default=_reject_non_json)
        except (TypeError, ValueError):
            # A callback, set or other object slipped in: strip it, and
            # serve the cleaned copy from now on.
            clean_data = _sanitize_for_json(payload)
            if _json_cache is payload:
                _json_cache = clean_data
                _json_cache_valid = True
                _invalidate_id_sets()
            disk_payload, pending_code, used_code = _plugin_code_for_disk(clean_data)
            text = json.dumps(disk_payload, indent=2, default=str)
        encode_secs = time.perf_counter() - encode_started
        _ensure_db()
    unique_suffix = f".{os.getpid()}.{threading.get_ident()}.tmp"
    temp_file = target.with_name(f"data{unique_suffix}")
    dump_started = time.perf_counter()
    try:
        _write_plugin_code_files(target, pending_code)
        with open(temp_file, "w") as f:
            f.write(text)
            f.flush()
            written = f.tell()
            os.fsync(f.fileno())
        temp_file.replace(target)
        _prune_plugin_code_files(target, used_code)
        _db_trace(
            "db write (worker)",
            started,
            f"encode={encode_secs:.3f}s write+fsync={time.perf_counter() - dump_started:.3f}s bytes={written}"
            f" by={caller}",
        )
    except Exception as e:
        try:
            if temp_file.exists():
                temp_file.unlink()
        except Exception:
            pass
        logging.error(f"Error writing database: {e}")
        _db_trace("db write (worker) failed", started, str(e))


def _enqueue_db_write(target, payload, caller=""):
    global _db_writer_thread
    with _db_writer_cv:
        # Each snapshot is the whole database, and callers keep mutating the
        # same cached dict, so a newer snapshot of that object supersedes any
        # queued one.
        if _db_writer_queue and _db_writer_queue[-1][1] is payload:
            merged = _db_writer_queue[-1][2]
            if caller and caller not in merged.split(","):
                merged = f"{merged},{caller}" if merged else caller
            _db_writer_queue[-1] = (target, payload, merged)
        else:
            _db_writer_queue.append((target, payload, caller))
        if _db_writer_thread is None or not _db_writer_thread.is_alive():
            _db_writer_thread = threading.Thread(
                target=_db_writer_loop, daemon=True, name="DbWriteWorker"
            )
            _db_writer_thread.start()
        _db_writer_cv.notify()


def flush_writes(timeout=5.0):
    """Wait until queued background DB writes have been flushed to disk."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _db_writer_cv:
            if not _db_writer_queue and not _db_writer_busy:
                break
        time.sleep(0.02)


def _flush_db_writes(timeout=5.0):
    global _db_writer_stop
    flush_writes(timeout=timeout)
    with _db_writer_cv:
        _db_writer_stop = True
        _db_writer_cv.notify_all()
    thread = _db_writer_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=3.0)

atexit.register(_flush_db_writes)


def _write_db(data):
    global _json_cache, _json_cache_valid
    op_started = time.perf_counter()
    if _db_corrupted:
        print("Database read failed previously. Refusing to write to avoid overwriting with defaults.")
        return False
    if isinstance(data, _FallbackDB):
        logging.error("data.json could not be read; refusing to overwrite it with default data.")
        return False
    # Read the destination once. Tests re-point DB_FILE between suites while a
    # writer from an earlier one is still running, and reading it twice made the
    # temp file land in the user's real config directory while the rename aimed at
    # the test's copy: a cross-device move that failed and left debris behind.
    target = DB_FILE
    if _is_testing() and _under_user_data(target):
        print(f"[SECURITY] Blocked unittests from writing to user database: {target}")
        return False

    if _is_testing():
        with _db_lock:
            lock_wait = time.perf_counter() - op_started
            sanitize_started = time.perf_counter()
            clean_data = _sanitize_for_json(data)
            sanitize_secs = time.perf_counter() - sanitize_started
            _json_cache = clean_data
            _json_cache_valid = True
            _invalidate_id_sets()
            _ensure_db()
            unique_suffix = f".{os.getpid()}.{threading.get_ident()}.tmp"
            temp_file = target.with_name(f"data{unique_suffix}")
            dump_started = time.perf_counter()
            try:
                disk_data, pending_code, used_code = _plugin_code_for_disk(clean_data)
                _write_plugin_code_files(target, pending_code)
                with open(temp_file, "w") as f:
                    json.dump(disk_data, f, indent=2, default=str)
                    # Flush to disk before the rename: without fsync a crash can
                    # persist the rename while the contents are still unwritten,
                    # leaving a truncated data.json behind.
                    f.flush()
                    os.fsync(f.fileno())
                temp_file.replace(target)
                _prune_plugin_code_files(target, used_code)
                _db_trace(
                    "db write (sync)",
                    op_started,
                    f"lock_wait={lock_wait:.3f}s sanitize={sanitize_secs:.3f}s dump+fsync={time.perf_counter() - dump_started:.3f}s",
                )
                return True
            except Exception as e:
                try:
                    if temp_file.exists():
                        temp_file.unlink()
                except Exception:
                    pass
                _json_cache_valid = False
                logging.error(f"Error writing database: {e}")
                return False

    with _db_lock:
        lock_wait = time.perf_counter() - op_started
        # Point readers at the live dict immediately; the writer swaps in a
        # sanitized copy once it actually encodes the file.
        _json_cache = data
        _json_cache_valid = True
        _invalidate_id_sets()
    # Which database function asked (shown in the playback timeline).
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_name.startswith("_") and frame.f_back is not None:
        frame = frame.f_back
    _enqueue_db_write(target, data, frame.f_code.co_name if frame is not None else "")
    _db_trace("db write queued", op_started, f"lock_wait={lock_wait:.3f}s")
    return True

# --- Favorites ---


# --- Watched ---


# --- History ---


# --- Continue Watching ---


# --- Downloads ---


_download_stats_written_at = 0.0


# --- Settings ---


# --- Progress ---

_progress_buffer = {}
_progress_last_flush = 0
_PROGRESS_FLUSH_INTERVAL = 10  # seconds


# --- Addons ---


clear_cached_streams = clear_all_cached_streams_async


# --- Nuvio Plugins ---


# --- SQLite Metadata & Stream Cache ---

def _get_cache_db():
    """Return persistent SQLite connection, initializing schema once."""
    global _cache_conn, _cache_db_initialized, _test_cache_dir, _cache_conn_path
    if _cache_conn is not None and _cache_db_initialized:
        return _cache_conn
    with _cache_db_lock:
        if _cache_conn is not None and _cache_db_initialized:
            return _cache_conn
        _ensure_db()
        db_path = CONFIG_DIR / "cache.db"
        if _is_testing() and _under_user_data(db_path):
            # A suite that never re-pointed CONFIG_DIR still must not open the
            # user's cache for writing, and must not read rows the real app put
            # there: give the process its own throwaway database instead.
            if _test_cache_dir is None:
                _test_cache_dir = Path(tempfile.mkdtemp(prefix="popcornbox-test-cache-"))
            print(f"[SECURITY] Redirected unittest cache database away from {db_path}")
            db_path = _test_cache_dir / "cache.db"
        _cache_conn = sqlite3.connect(str(db_path), check_same_thread=False)
        _cache_conn_path = (_cache_conn, str(db_path))
        _cache_conn.execute("PRAGMA journal_mode=WAL;")
        # Titles whose TMDB original_language contradicts their spoken
        # languages (see tmdb_helper.tmdb_original_language), keyed
        # "tv:<id>" / "movie:<id>". Kept apart from metadata_cache, which
        # catalog saves overwrite with TMDB's list data.
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS tmdb_language_fix (
                tmdb_key TEXT PRIMARY KEY,
                language TEXT,
                updated_at REAL
            )
        """)
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS metadata_cache (
                id TEXT PRIMARY KEY,
                media_type TEXT,
                data TEXT,
                updated_at REAL
            )
        """)
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS stream_cache (
                cache_key TEXT PRIMARY KEY,
                data TEXT,
                updated_at REAL
            )
        """)
        # Migration: Purge any contaminated rate-limit / banned messages from cache
        try:
            _cache_conn.execute("DELETE FROM stream_cache WHERE data LIKE '%ratelimit%' OR data LIKE '%Aguarde 5 Minutos%' OR data LIKE '%(Banned)%'")
            _cache_conn.commit()
        except Exception:
            pass
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS trailer_stream_cache (
                youtube_id TEXT PRIMARY KEY,
                stream_url TEXT,
                user_agent TEXT DEFAULT '',
                updated_at REAL
            )
        """)
        # Migration: add user_agent column if missing
        try:
            _cache_conn.execute("ALTER TABLE trailer_stream_cache ADD COLUMN user_agent TEXT DEFAULT ''")
        except Exception:
            pass
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS subtitle_cache (
                cache_key TEXT PRIMARY KEY,
                data TEXT,
                updated_at REAL
            )
        """)
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS catalog_cache (
                cache_key TEXT PRIMARY KEY,
                data TEXT,
                updated_at REAL
            )
        """)
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS item_genres (
                item_id TEXT,
                media_type TEXT,
                genre TEXT,
                year TEXT,
                PRIMARY KEY (item_id, genre)
            )
        """)
        try:
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_genres_type ON item_genres(media_type, genre)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_genres_genre ON item_genres(genre)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_genres_genre_nocase ON item_genres(genre COLLATE NOCASE, media_type)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_genres_year ON item_genres(year)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_metadata_year ON metadata_cache(json_extract(data, '$.year'))")
        except Exception:
            pass

        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS item_countries (
                item_id TEXT,
                media_type TEXT,
                country TEXT,
                year TEXT,
                PRIMARY KEY (item_id, country)
            )
        """)
        try:
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_countries_type ON item_countries(media_type, country)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_countries_country ON item_countries(country)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_countries_country_nocase ON item_countries(country COLLATE NOCASE, media_type)")
            _cache_conn.execute("CREATE INDEX IF NOT EXISTS idx_item_countries_year ON item_countries(year)")
        except Exception:
            pass

        # Age ratings looked up for catalog titles (Kids Safe Mode, R-Rated &
        # 18+ Only), keyed "<movie|tv>:<item id>", so a title is asked about
        # once a week and cached rows read on the UI thread can be judged.
        _cache_conn.execute("""
            CREATE TABLE IF NOT EXISTS item_ratings (
                rating_key TEXT PRIMARY KEY,
                data TEXT,
                updated_at REAL
            )
        """)

    # Migration: Backfill item_genres from metadata_cache if empty
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT COUNT(*) FROM item_genres")
        row = cur.fetchone()
        if row and row[0] == 0:
            _cache_conn.execute("""
                INSERT OR IGNORE INTO item_genres (item_id, media_type, genre, year)
                SELECT m.id, m.media_type, trim(j.value), json_extract(m.data, '$.year')
                FROM metadata_cache m, json_each(m.data, '$.genres') j
                WHERE j.value IS NOT NULL AND trim(j.value) != ''
            """)
            _cache_conn.commit()
    except Exception:
        pass

    # Migration: Clean adult items and non-clean genres from item_genres
    try:
        _cache_conn.execute("CREATE TABLE IF NOT EXISTS cache_meta (key TEXT PRIMARY KEY, val TEXT)")
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'clean_item_genres_v3'")
        if not cur.fetchone():
            from .api import is_adult_item
            cur.execute("SELECT id, data FROM metadata_cache")
            adult_ids = []
            for r in cur.fetchall():
                try:
                    d = json.loads(r[1])
                    if is_adult_item(d):
                        adult_ids.append(r[0])
                except Exception:
                    pass
            for aid in adult_ids:
                cur.execute("DELETE FROM item_genres WHERE item_id = ?", (str(aid),))

            cur.execute("SELECT DISTINCT genre FROM item_genres WHERE genre != ''")
            to_delete = []
            for r in cur.fetchall():
                if not is_clean_genre(r[0]):
                    to_delete.append(r[0])
            for g in to_delete:
                cur.execute("DELETE FROM item_genres WHERE genre = ?", (g,))
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('clean_item_genres_v3', '1')")
            _cache_conn.commit()
    except Exception:
        pass

    # Migration: ratings stored under the old Kids rule (strictest rating in
    # any country) would keep hiding titles the new rule allows. Forget them;
    # they are worked out again from cached TMDb responses when needed.
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'kids_rating_rule_v1'")
        if not cur.fetchone():
            cur.execute("SELECT id, data FROM metadata_cache WHERE data LIKE '%certification%'")
            for r_id, d_str in cur.fetchall():
                try:
                    d = json.loads(d_str)
                    if d.pop("certification", None) is None and d.pop("all_certifications", None) is None:
                        continue
                    d.pop("all_certifications", None)
                    _cache_conn.execute("UPDATE metadata_cache SET data=? WHERE id=?", (json.dumps(d), r_id))
                except Exception:
                    pass
            _cache_conn.execute("DELETE FROM catalog_cache WHERE data LIKE '%certification%'")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('kids_rating_rule_v1', '1')")
            _cache_conn.commit()
    except Exception:
        pass

    # Migration: of several US ratings the first was saved (a festival's "NR",
    # TV-14 of a TV-14 / TV-MA show). Forget those; they are looked up again.
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'us_rating_rule_v1'")
        if not cur.fetchone():
            _cache_conn.execute("""DELETE FROM item_ratings WHERE data LIKE '%"us_certification": "NR"%'
                                   OR data LIKE '%"us_certification": "TV-14"%'""")
            cur.execute("SELECT id, data FROM metadata_cache WHERE data LIKE '%certification%'")
            for r_id, d_str in cur.fetchall():
                try:
                    d = json.loads(d_str)
                    us = d.get("us_certification") or (
                        d.get("certification") if d.get("certification_country") == "US" else "")
                    if us not in ("NR", "TV-14"):
                        continue
                    for key in ("certification", "certification_country", "us_certification", "all_certifications"):
                        d.pop(key, None)
                    _cache_conn.execute("UPDATE metadata_cache SET data=? WHERE id=?", (json.dumps(d), r_id))
                except Exception:
                    pass
            _cache_conn.execute("DELETE FROM catalog_cache WHERE data LIKE '%certification%'")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('us_rating_rule_v1', '1')")
            _cache_conn.commit()
    except Exception:
        pass

    # Migration: Purge temporary scraper poster URLs from canonical IMDb metadata
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'clean_scraper_posters_v2'")
        if not cur.fetchone():
            cur.execute("SELECT id, data FROM metadata_cache WHERE (id LIKE 'tt%' OR id LIKE 'tmdb:%') AND (data LIKE '%wp-content/uploads%' OR data LIKE '%cdn.jsdelivr.net/gh/%')")
            for r_id, d_str in cur.fetchall():
                try:
                    d = json.loads(d_str)
                    if r_id.startswith("tt"):
                        clean_poster = f"https://images.metahub.space/poster/medium/{r_id}/img"
                        d["poster"] = clean_poster
                        d["medium_cover_image"] = clean_poster
                    elif r_id.startswith("tmdb:"):
                        d.pop("poster", None)
                        d.pop("medium_cover_image", None)
                    _cache_conn.execute("UPDATE metadata_cache SET data=? WHERE id=?", (json.dumps(d), r_id))
                except Exception:
                    pass
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('clean_scraper_posters_v2', '1')")
            _cache_conn.commit()
    except Exception:
        pass

    # Migration: Invalidate catalog_cache entries where series catalogs were corrupted with movies
    try:
        _cache_conn.execute("CREATE TABLE IF NOT EXISTS cache_meta (key TEXT PRIMARY KEY, val TEXT)")
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'series_catalog_fix_v1'")
        if not cur.fetchone():
            _cache_conn.execute("DELETE FROM catalog_cache WHERE cache_key LIKE '%:series%' OR cache_key LIKE '%:series:%'")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('series_catalog_fix_v1', '1')")
        cur.execute("SELECT val FROM cache_meta WHERE key = 'clean_empty_catalog_cache_v1'")
        if not cur.fetchone():
            _cache_conn.execute("DELETE FROM catalog_cache WHERE data = '[]' OR data = '' OR data IS NULL")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('clean_empty_catalog_cache_v1', '1')")
        cur.execute("SELECT val FROM cache_meta WHERE key = 'merge_same_film_posts_v1'")
        if not cur.fetchone():
            # Plugin lists saved with a card for each post of one film (see
            # same_film_posts); they do not expire, so they are fetched anew.
            _cache_conn.execute("DELETE FROM catalog_cache WHERE cache_key LIKE '%custom://catalog/%'")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('merge_same_film_posts_v1', '1')")
            _cache_conn.commit()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'clean_item_years_v2'")
        if not cur.fetchone():
            cur.execute("SELECT item_id, genre, year FROM item_genres WHERE year IS NOT NULL AND (length(year) != 4 OR year NOT GLOB '[1-2][0-9][0-9][0-9]')")
            bad_rows = cur.fetchall()
            for iid, g, yr in bad_rows:
                clean_y = ""
                m = re.search(r'\b(19\d\d|20\d\d)\b', str(yr or ""))
                if m:
                    clean_y = m.group(1)
                elif len(str(yr or "")) >= 4 and str(yr)[:4].isdigit():
                    clean_y = str(yr)[:4]
                if clean_y:
                    cur.execute("UPDATE item_genres SET year = ? WHERE item_id = ? AND genre = ?", (clean_y, iid, g))
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('clean_item_years_v2', '1')")
            _cache_conn.commit()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'strict_imdb_genres_v2'")
        if not cur.fetchone():
            cur.execute("SELECT DISTINCT genre FROM item_genres WHERE genre != ''")
            to_delete = []
            to_update = []
            for r in cur.fetchall():
                orig = r[0]
                norm = normalize_imdb_genre(orig)
                if not norm:
                    to_delete.append(orig)
                elif norm != orig:
                    to_update.append((norm, orig))
            for g in to_delete:
                cur.execute("DELETE FROM item_genres WHERE genre = ?", (g,))
            for norm, orig in to_update:
                cur.execute("UPDATE OR IGNORE item_genres SET genre = ? WHERE genre = ?", (norm, orig))
                cur.execute("DELETE FROM item_genres WHERE genre = ?", (orig,))
            # Evict catalog cache to clear poisoned rows
            _cache_conn.execute("DELETE FROM catalog_cache")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('strict_imdb_genres_v2', '1')")
            _cache_conn.commit()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'clean_future_items_v1'")
        if not cur.fetchone():
            from datetime import date
            current_year = date.today().year
            _cache_conn.execute("DELETE FROM item_genres WHERE CAST(year AS INTEGER) > ?", (current_year,))
            _cache_conn.execute("DELETE FROM item_countries WHERE CAST(year AS INTEGER) > ?", (current_year,))
            _cache_conn.execute("DELETE FROM catalog_cache WHERE cache_key LIKE 'tmdb-%'")
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('clean_future_items_v1', '1')")
            _cache_conn.commit()
    except Exception:
        pass

    # Migration: Backfill genres from catalog_cache into item_genres and metadata_cache
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'backfill_catalog_genres_to_db_v1'")
        if not cur.fetchone():
            cur.execute("SELECT cache_key, data FROM catalog_cache WHERE data IS NOT NULL AND data != '' AND data != '[]'")
            rows = cur.fetchall()
            meta_batch = []
            genre_batch = []
            seen_ids = set()
            now_t = time.time()
            for ckey, data_str in rows:
                try:
                    cat_items = json.loads(data_str)
                    if isinstance(cat_items, list):
                        for it in cat_items:
                            if not isinstance(it, dict):
                                continue
                            iid = it.get("id") or it.get("imdb_id")
                            if not iid:
                                continue
                            mtype = it.get("type") or "movie"
                            yr = str(it.get("year") or "")
                            genres = it.get("genres") or []
                            if isinstance(genres, str):
                                genres = [genres]
                            if iid not in seen_ids:
                                seen_ids.add(iid)
                                meta_batch.append((str(iid), str(mtype), json.dumps(it), now_t))
                            for g in genres:
                                norm = normalize_imdb_genre(str(g).strip(), media_type=mtype)
                                if norm:
                                    genre_batch.append((str(iid), str(mtype), norm, yr))
                except Exception:
                    pass
            if meta_batch:
                _cache_conn.executemany("INSERT OR IGNORE INTO metadata_cache VALUES (?, ?, ?, ?)", meta_batch)
            if genre_batch:
                _cache_conn.executemany("INSERT OR IGNORE INTO item_genres VALUES (?, ?, ?, ?)", genre_batch)
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('backfill_catalog_genres_to_db_v1', '1')")
            _cache_conn.commit()
    except Exception as e:
        print(f"Error in backfill_catalog_genres migration: {e}")

    # Rebuild missing genre index rows from all cached metadata. Older app
    # versions only indexed string-valued `genres`, which missed TMDB IDs and
    # Stremio `{id, name}` genre objects.
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'genre_index_metadata_v2'")
        if not cur.fetchone():
            cur.execute("SELECT id, media_type, data FROM metadata_cache WHERE data IS NOT NULL AND data != ''")
            genre_rows = []
            alias_metadata_rows = []
            for item_id, media_type, data_json in cur.fetchall():
                try:
                    details = json.loads(data_json)
                except Exception:
                    continue
                if not isinstance(details, dict):
                    continue
                year = extract_clean_year(details)
                indexed_ids = {str(item_id)}
                for alias_id in [details.get("imdb_id")] + list(details.get("alias_ids") or []):
                    if alias_id:
                        indexed_ids.add(str(alias_id))
                for alias_id in indexed_ids:
                    if alias_id != str(item_id):
                        alias_metadata_rows.append((alias_id, str(media_type or "movie"), data_json, time.time()))
                for genre in _extract_metadata_genres(details, media_type):
                    for alias_id in indexed_ids:
                        genre_rows.append((alias_id, str(media_type or "movie"), genre, year))
            if alias_metadata_rows:
                _cache_conn.executemany(
                    "INSERT OR IGNORE INTO metadata_cache (id, media_type, data, updated_at) VALUES (?, ?, ?, ?)",
                    alias_metadata_rows,
                )
            if genre_rows:
                _cache_conn.executemany("INSERT OR IGNORE INTO item_genres VALUES (?, ?, ?, ?)", genre_rows)
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('genre_index_metadata_v2', '1')")
            _cache_conn.commit()
    except Exception as e:
        print(f"Error rebuilding metadata genre index: {e}")

    # Migration: Backfill language genres into item_genres from metadata_cache
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'backfill_languages_to_item_genres_v2'")
        if not cur.fetchone():
            cur.execute("""
                SELECT id, media_type, data FROM metadata_cache
                WHERE json_extract(data, '$.language') IS NOT NULL
                   OR json_extract(data, '$.original_language') IS NOT NULL
                   OR json_extract(data, '$.spoken_languages') IS NOT NULL
                   OR json_extract(data, '$.country') LIKE '%India%'
            """)
            rows = cur.fetchall()
            lang_batch = []
            for item_id, media_type, data_json in rows:
                if not data_json:
                    continue
                try:
                    d = json.loads(data_json)
                except Exception:
                    continue
                if not isinstance(d, dict):
                    continue
                clean_yr = extract_clean_year(d)
                mtype = media_type or d.get("type") or "movie"
                for g in _extract_metadata_genres(d, mtype):
                    if is_language_genre(g) and g.lower() != "english":
                        lang_batch.append((str(item_id), str(mtype), g, clean_yr))
            if lang_batch:
                _cache_conn.executemany("""
                    INSERT INTO item_genres (item_id, media_type, genre, year)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(item_id, genre) DO UPDATE SET
                        year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                        media_type = excluded.media_type
                """, lang_batch)
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('backfill_languages_to_item_genres_v2', '1')")
            _cache_conn.commit()
    except Exception as e:
        print(f"Error in backfill_languages migration: {e}")

    name_country_codes(_cache_conn)

    # Migration: Backfill countries into item_countries from metadata_cache
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'backfill_countries_to_item_countries_v1'")
        if not cur.fetchone():
            cur.execute("""
                SELECT id, media_type, data FROM metadata_cache
                WHERE json_extract(data, '$.country') IS NOT NULL
                   OR json_extract(data, '$.countries') IS NOT NULL
                   OR json_extract(data, '$.origin_country') IS NOT NULL
            """)
            rows = cur.fetchall()
            country_batch = []
            for item_id, media_type, data_json in rows:
                if not data_json:
                    continue
                try:
                    d = json.loads(data_json)
                except Exception:
                    continue
                if not isinstance(d, dict):
                    continue
                clean_yr = extract_clean_year(d)
                mtype = media_type or d.get("type") or "movie"
                for c in _extract_metadata_countries(d):
                    country_batch.append((str(item_id), str(mtype), c, clean_yr))
            if country_batch:
                _cache_conn.executemany("""
                    INSERT INTO item_countries (item_id, media_type, country, year)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(item_id, country) DO UPDATE SET
                        year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_countries.year END,
                        media_type = excluded.media_type
                """, country_batch)
            _cache_conn.execute("INSERT OR REPLACE INTO cache_meta (key, val) VALUES ('backfill_countries_to_item_countries_v1', '1')")
            _cache_conn.commit()
    except Exception as e:
        print(f"Error in backfill_countries migration: {e}")

    _cache_conn.commit()
    _cache_db_initialized = True
    return _cache_conn

def close_cache_db():
    """Cleanly close persistent SQLite cache database connection."""
    global _cache_conn, _cache_db_initialized
    with _cache_db_lock:
        _close_main_reader()
        if _cache_conn is not None:
            try:
                _cache_conn.close()
            except Exception:
                pass
            _cache_conn = None
            _cache_db_initialized = False


def _close_main_reader():
    global _main_reader
    if _main_reader is not None:
        try:
            _main_reader[1].close()
        except Exception:
            pass
        _main_reader = None


def _main_thread_reader():
    """The main thread's read-only connection to the cache database, or
    None when it cannot have one (an in-memory database)."""
    global _main_reader
    shared = _get_cache_db()
    if _main_reader is not None and _main_reader[0] is shared:
        return _main_reader[1]
    # Opened without the lock: asking the shared connection for its path
    # would wait for the workers just like any other query.
    if _cache_conn_path is None or _cache_conn_path[0] is not shared:
        return None
    _close_main_reader()
    reader = sqlite3.connect(_cache_conn_path[1], timeout=5.0)
    reader.execute("PRAGMA query_only=ON")
    _main_reader = (shared, reader)
    return reader


@contextlib.contextmanager
def _private_cache_reader():
    """A read-only connection of its own, for long scans on a worker thread.

    Through the shared connection a scan holds _cache_db_lock from start to
    end, and every other thread, the UI's first query included, waits for
    it: a language scan at start-up held the window for seconds. The
    database is in WAL mode, so a separate reader runs beside the writers.
    Falls back to the shared connection for an in-memory database."""
    shared = _get_cache_db()
    path = _cache_conn_path[1] if _cache_conn_path is not None and _cache_conn_path[0] is shared else None
    if not path or path == ":memory:":
        with _cache_db_lock:
            yield shared
        return
    conn = sqlite3.connect(path, timeout=5.0)
    try:
        conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def _cache_reader():
    """A connection for read-only queries on the cache database.

    The main thread gets its own connection and takes no lock: the database
    is in WAL mode, so it reads while workers write. Through the shared
    connection it queued for _cache_db_lock, which is not fair: with a pool
    of workers looking titles up, the UI waited seconds per query (16 s on
    a content filter change). Other threads use the shared connection."""
    reader = None
    if threading.current_thread() is threading.main_thread():
        try:
            reader = _main_thread_reader()
        except Exception:
            reader = None
    if reader is not None:
        yield reader
    else:
        with _cache_db_lock:
            yield _get_cache_db()

atexit.register(close_cache_db)


