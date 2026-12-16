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
        "description": "Movie and series catalogs powered by TMDb.",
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
        # Hindi-language New on streaming rows. Off until the user turns it on.
        "id": "popcornbox.hindi",
        "name": "PopcornBox Hindi",
        "version": "1.0.0",
        "description": "Hindi movies and series, newest on streaming first. Powered by TMDb.",
        "manifest_url": "builtin://popcornbox-hindi",
        "enabled": False,
        "catalogs_enabled": True,
        "resources": ["catalog"],
        "types": ["movie", "series"],
        "catalogs": [
            {"type": "movie", "id": "hindi-new-on-streaming", "name": "Hindi New on streaming"},
            {"type": "series", "id": "hindi-new-on-streaming", "name": "Hindi New on streaming"},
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


# Remembered streams ("working_stream_<id>_<season>_<episode>") are written for
# every played episode under each of its ids and were never removed: after two
# weeks they were 85% of the settings and data.json kept growing, making every
# database write slower. Keep the most recently saved ones.
_WORKING_STREAM_PREFIX = "working_stream_"
WORKING_STREAM_LIMIT = 300


def _prune_working_streams(settings, keep=(), limit=None):
    """Drop the oldest remembered streams beyond the limit; returns how many."""
    limit = WORKING_STREAM_LIMIT if limit is None else limit
    keys = [k for k in settings if isinstance(k, str) and k.startswith(_WORKING_STREAM_PREFIX)]
    excess = len(keys) - limit
    if excess <= 0:
        return 0
    keep = set(keep)

    def saved_at(key):
        value = settings.get(key)
        try:
            return float(value.get("saved_at") or 0.0) if isinstance(value, dict) else 0.0
        except (TypeError, ValueError):
            return 0.0

    # The keys just written keep the stream's original saved_at (it drives
    # URL expiry checks), so they are exempt rather than ranked by it.
    candidates = sorted((k for k in keys if k not in keep), key=saved_at)
    for key in candidates[:excess]:
        settings.pop(key, None)
    return min(excess, len(candidates))


# Streams that played for a title ("stream_history_<id>_<season>_<episode>",
# newest first), so one that played days ago (another language, say) can be
# played again from Continue's dropdown.
_STREAM_HISTORY_PREFIX = "stream_history_"
STREAM_HISTORY_PER_ITEM = 8
STREAM_HISTORY_LIMIT = 300


def _stream_history_identity(stream):
    """What makes two saved streams the same file: a torrent's hash and file,
    else the URL without its query (signed links change it every time); a
    proxied link ("...?url=<file>") is the file it wraps."""
    if not isinstance(stream, dict):
        return None
    h = str(stream.get("hash") or stream.get("infoHash") or "").lower()
    if h:
        idx = stream.get("file_index") if stream.get("file_index") is not None else stream.get("fileIdx")
        return ("hash", h, idx)
    url = str(stream.get("url") or stream.get("magnet") or "").strip()
    if not url:
        return None
    import urllib.parse
    parsed = urllib.parse.urlsplit(url)
    inner = urllib.parse.parse_qs(parsed.query).get("url")
    if inner and inner[0].startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(inner[0])
    return ("url", f"{parsed.netloc.lower()}{parsed.path.rstrip('/')}")


def _record_stream_history(settings, item_id, s_key, e_key, norm):
    """Put a stream that is playing first in its title's history."""
    ident = _stream_history_identity(norm)
    if not item_id or not ident:
        return
    key = f"{_STREAM_HISTORY_PREFIX}{item_id}_{s_key}_{e_key}"
    now = time.time()
    old = settings.get(key)
    old = [e for e in old if isinstance(e, dict)] if isinstance(old, list) else []
    same = next((e for e in old if _stream_history_identity(e) == ident), None)
    # first_played_at: when the file first played (a fresh link keeps it).
    first = same.get("first_played_at", same.get("played_at", now)) if same else now
    entry = dict(norm, played_at=now, first_played_at=first)
    old = [e for e in old if e is not same]
    settings[key] = [entry] + old[:STREAM_HISTORY_PER_ITEM - 1]
    keys = [k for k in settings if isinstance(k, str) and k.startswith(_STREAM_HISTORY_PREFIX)]
    excess = len(keys) - STREAM_HISTORY_LIMIT
    if excess > 0:
        def newest(k):
            v = settings.get(k)
            try:
                return float(v[0].get("played_at") or 0.0) if isinstance(v, list) and v and isinstance(v[0], dict) else 0.0
            except (TypeError, ValueError):
                return 0.0
        for k in sorted((k for k in keys if k != key), key=newest)[:excess]:
            settings.pop(k, None)


# A stream that fails within this long of first playing never worked: it
# leaves the history. One that played before stays (an expired link or a
# slow night is no reason to forget it).
STREAM_HISTORY_PROVEN_SECONDS = 600


def _forget_stream_history(settings, item_ids, s_key, e_key, stream):
    """Drop a stream that failed as soon as it was first tried from the
    title's history."""
    ident = _stream_history_identity(stream)
    if not ident:
        return False
    now = time.time()

    def unproven(e):
        try:
            return now - float(e.get("first_played_at", e.get("played_at")) or 0.0) < STREAM_HISTORY_PROVEN_SECONDS
        except (TypeError, ValueError):
            return False

    changed = False
    for mid in item_ids:
        key = f"{_STREAM_HISTORY_PREFIX}{mid}_{s_key}_{e_key}"
        old = settings.get(key)
        if not isinstance(old, list):
            continue
        kept = [e for e in old if isinstance(e, dict)
                and not (_stream_history_identity(e) == ident and unproven(e))]
        if len(kept) != len(old):
            changed = True
            if kept:
                settings[key] = kept
            else:
                del settings[key]
    return changed


def get_stream_history(item_ids, season=None, episode=None):
    """Streams that played for a title (an episode), newest first, one per
    file: the history saved under each of its ids, merged."""
    ids = [str(x) for x in (item_ids if isinstance(item_ids, (list, tuple, set)) else [item_ids]) if x]
    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""
    settings = _read_db().get("settings", {})
    entries = []
    for mid in ids:
        value = settings.get(f"{_STREAM_HISTORY_PREFIX}{mid}_{s_key}_{e_key}")
        if isinstance(value, list):
            entries.extend(e for e in value if isinstance(e, dict))

    def played_at(e):
        try:
            return float(e.get("played_at") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    out, seen = [], set()
    for e in sorted(entries, key=played_at, reverse=True):
        ident = _stream_history_identity(e)
        if ident and ident not in seen:
            seen.add(ident)
            out.append(copy.deepcopy(e))
    return out[:STREAM_HISTORY_PER_ITEM]


def _extract_all_item_ids(item_or_id):
    """Extract all potential string identifiers (id, imdb_id, item_id, tmdb_id, aliases, base IDs)."""
    ids = set()
    if isinstance(item_or_id, dict):
        for k in ("id", "imdb_id", "item_id", "tmdb_id"):
            val = item_or_id.get(k)
            if val is not None and str(val).strip():
                ids.add(str(val).strip())
        aliases = item_or_id.get("alias_ids")
        if isinstance(aliases, (list, tuple, set)):
            ids.update(str(x).strip() for x in aliases if x is not None and str(x).strip())
    elif item_or_id is not None:
        s_val = str(item_or_id).strip()
        if s_val:
            ids.add(s_val)

    # Strip prefixes / episode parts (e.g. 'tt12345:1:2' -> 'tt12345',
    # 'cinemeta:tt12345' -> 'tt12345', 'tmdb:123' -> '123'). Never add a bare
    # prefix ('tmdb', 'https', 'kitsu') or a lone season/episode number: those
    # are shared by unrelated titles, so every TMDB title matched every other
    # one (history kept a single TMDB title, favourites/seen bled across).
    base_ids = set()
    for i in list(ids):
        if ":" in i:
            parts = i.split(":")
            for part in parts:
                if part.startswith("tt") and part[2:].isdigit():
                    base_ids.add(part)
            if parts[0].lower() == "tmdb" and len(parts) > 1 and parts[1].isdigit():
                base_ids.add(parts[1])
    ids.update(base_ids)
    return ids

def _compact_stream_queue(item):
    """Keep the current and next stream of a stored item's failover queue
    (normalized for storage); returns True when the item changed."""
    q = item.get("stream_queue")
    if not isinstance(q, (list, tuple)) or len(q) <= 2:
        return False
    q = list(q)
    try:
        idx = int(item.get("stream_queue_index") or 0)
    except (TypeError, ValueError):
        idx = 0
    idx = max(0, min(idx, len(q) - 1))
    item["stream_queue"] = [_normalize_stream_for_storage(s) or s for s in q[idx:idx + 2]]
    item["stream_queue_index"] = 0
    return True


# Nuvio plugin sources are most of the database (4.6 MB of 6.3 MB with 122
# plugins), and every save rewrote and fsynced all of them. On disk each
# scraper names a content-addressed file in plugin_code/ next to data.json
# ("code_file") instead; in memory "code" stays inline, so nothing that runs a
# plugin changes. A file is written once, when its code is new.
_PLUGIN_CODE_DIR = "plugin_code"
_plugin_code_names = {}  # code text -> file name (str hashes are cached, so lookups are cheap)
_plugin_code_files_known = set()  # paths known to exist on disk
_plugin_code_files_used = {}  # code dir -> files the last data.json written there named


def _plugin_code_name(code):
    name = _plugin_code_names.get(code)
    if name is None:
        name = hashlib.sha256(code.encode("utf-8")).hexdigest()[:40] + ".js"
        _plugin_code_names[code] = name
    return name


def _plugin_code_for_disk(payload):
    """``payload`` with plugin code replaced by file names, the
    ``(name, code)`` of every file it names, and the set of those names.
    Run under _db_lock; _write_plugin_code_files skips files already there."""
    scrapers = payload.get("plugin_scrapers") if isinstance(payload, dict) else None
    if not isinstance(scrapers, list):
        return payload, [], set()
    stored, pending, used = [], [], set()
    for scraper in scrapers:
        code = scraper.get("code") if isinstance(scraper, dict) else None
        if isinstance(code, str) and code:
            name = _plugin_code_name(code)
            if name not in used:
                pending.append((name, code))
            used.add(name)
            scraper = {k: v for k, v in scraper.items() if k != "code"}
            scraper["code_file"] = name
        stored.append(scraper)
    if not used:
        return payload, [], used
    disk = dict(payload)
    disk["plugin_scrapers"] = stored
    return disk, pending, used


def _write_plugin_code_files(target, pending):
    """Write new plugin code files (fsynced, before data.json names them)."""
    if not pending:
        return
    code_dir = target.parent / _PLUGIN_CODE_DIR
    code_dir.mkdir(parents=True, exist_ok=True)
    for name, code in pending:
        path = code_dir / name
        if str(path) in _plugin_code_files_known:
            continue
        if not path.exists():
            tmp = path.with_name(f"{name}.{os.getpid()}.{threading.get_ident()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(code)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(path)
        _plugin_code_files_known.add(str(path))


def _prune_plugin_code_files(target, used):
    """Delete code files the database no longer names (removed or updated plugins)."""
    code_dir = target.parent / _PLUGIN_CODE_DIR
    if _plugin_code_files_used.get(str(code_dir)) == used:
        return
    _plugin_code_files_used[str(code_dir)] = set(used)
    for code, name in list(_plugin_code_names.items()):
        if name not in used:
            _plugin_code_names.pop(code, None)
    try:
        for path in code_dir.iterdir():
            if path.suffix == ".js" and path.name not in used:
                path.unlink()
                _plugin_code_files_known.discard(str(path))
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.warning(f"Could not prune plugin code files: {e}")


def _inline_plugin_code(data, source):
    """Put each scraper's code back from its file after loading data.json."""
    scrapers = data.get("plugin_scrapers") if isinstance(data, dict) else None
    if not isinstance(scrapers, list):
        return
    code_dir = source.parent / _PLUGIN_CODE_DIR
    for scraper in scrapers:
        if not isinstance(scraper, dict) or not scraper.get("code_file"):
            continue
        name = str(scraper.pop("code_file"))
        if scraper.get("code"):
            continue
        try:
            code = (code_dir / name).read_text(encoding="utf-8")
        except OSError as e:
            logging.warning(f"Plugin code missing for {scraper.get('name')!r}: {e}")
            scraper["code"] = ""
            continue
        scraper["code"] = code
        _plugin_code_names[code] = name
        _plugin_code_files_known.add(str(code_dir / name))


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
            # CloudStream support was removed; drop its leftover keys.
            for stale_key in ("cloudstream_repositories", "cloudstream_plugins"):
                if stale_key in data:
                    data.pop(stale_key)
                    migrated = True
            if isinstance(data.get("settings"), dict):
                for stale_key in [k for k in data["settings"] if str(k).startswith("cloudstream_")]:
                    data["settings"].pop(stale_key)
                    migrated = True
            if "settings" not in data:
                data["settings"] = {}
            if "hide_adult_content" not in data["settings"]:
                data["settings"]["hide_adult_content"] = True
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

                # Migrate HdHub catalogs if missing or empty
                for a in data["addons"]:
                    if (a.get("id") == "com.stremio.HdHub" or "hdhub" in str(a.get("manifest_url", "")).lower()) and not a.get("catalogs"):
                        a["catalogs"] = [
                            {
                                "type": "HdHub",
                                "id": "hdhub-featured-movies",
                                "name": "Featured Movies",
                                "extra": [{"name": "search", "isRequired": False}],
                                "extraSupported": ["search"]
                            },
                            {
                                "type": "HdHub",
                                "id": "hdhub-featured-series",
                                "name": "Featured Series",
                                "extra": [{"name": "search", "isRequired": False}],
                                "extraSupported": ["search"]
                            },
                            {
                                "type": "HdHub",
                                "id": "hdhub-popular-movies",
                                "name": "Popular Movies",
                                "extra": [{"name": "search", "isRequired": False}],
                                "extraSupported": ["search"]
                            },
                            {
                                "type": "HdHub",
                                "id": "hdhub-popular-series",
                                "name": "Popular Series",
                                "extra": [{"name": "search", "isRequired": False}],
                                "extraSupported": ["search"]
                            }
                        ]
                        migrated = True

                # Ensure stream-only addons do not retain stale catalogs
                for a in data["addons"]:
                    if a.get("id") == "com.penguplay" and a.get("catalogs"):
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

def get_favorites():
    return _read_db().get("favorites", [])

def add_favorite(item, sync_to_remote=True):
    if not item or not isinstance(item, dict):
        return
    clean_item = {k: v for k, v in item.items() if not callable(v) and k != "_on_hydrated"}
    target_ids = _extract_all_item_ids(clean_item)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        favs = db.setdefault("favorites", [])
        if not any(_extract_all_item_ids(f).intersection(target_ids) for f in favs):
            favs.insert(0, clean_item)
            settings = db.setdefault("settings", {})
            removed_favs = set(settings.get("removed_favorite_ids", []))
            for tid in target_ids:
                removed_favs.discard(tid)
            settings["removed_favorite_ids"] = list(removed_favs)
            _write_db(db)
    if sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")

def remove_favorite(item_or_id, sync_to_remote=True):
    target_ids = _extract_all_item_ids(item_or_id)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        db["favorites"] = [
            f for f in db.get("favorites", [])
            if not _extract_all_item_ids(f).intersection(target_ids)
        ]
        settings = db.setdefault("settings", {})
        # Keep tombstones in removal order (oldest first) so trimming to the
        # cap evicts the oldest, not a random entry.
        removed_favs = [str(v) for v in settings.get("removed_favorite_ids", []) if v]
        for tid in target_ids:
            if tid in removed_favs:
                removed_favs.remove(tid)
            removed_favs.append(tid)
        settings["removed_favorite_ids"] = removed_favs[-200:]
        _write_db(db)
    if sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")

def is_favorite(item_or_id):
    target_ids = _extract_all_item_ids(item_or_id)
    if not target_ids:
        return False
    return bool(target_ids.intersection(_get_favorites_ids_set()))

def add_favorites_batch(items, sync_to_remote=True):
    """Add multiple items to favorites efficiently in a single database transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db_lock:
        db = _read_db()
        favs = list(db.setdefault("favorites", []))
        existing_ids = set()
        for f in favs:
            existing_ids.update(_extract_all_item_ids(f))

        settings = db.setdefault("settings", {})
        removed_favs = set(str(v) for v in settings.get("removed_favorite_ids", []) if v)

        new_favs = []
        for it in clean_items:
            t_ids = _extract_all_item_ids(it)
            if not t_ids:
                continue
            if not t_ids.intersection(existing_ids):
                new_favs.append(it)
                existing_ids.update(t_ids)
                for tid in t_ids:
                    removed_favs.discard(tid)
                added_count += 1

        if new_favs:
            db["favorites"] = new_favs + favs
            settings["removed_favorite_ids"] = list(removed_favs)
            _write_db(db)

    if sync_to_remote and not _is_testing() and added_count > 0:
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")
    return added_count

# --- Watched ---

def get_watched():
    return _read_db().get("watched", [])

def add_watched(item):
    if not item or not isinstance(item, dict):
        return
    clean_item = {k: v for k, v in item.items() if not callable(v) and k != "_on_hydrated"}
    target_ids = _extract_all_item_ids(clean_item)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        watched = db.setdefault("watched", [])
        watched = [w for w in watched if not _extract_all_item_ids(w).intersection(target_ids)]
        watched.insert(0, clean_item)
        db["watched"] = watched
        _write_db(db)

def remove_watched(item_or_id):
    target_ids = _extract_all_item_ids(item_or_id)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        db["watched"] = [
            w for w in db.get("watched", [])
            if not _extract_all_item_ids(w).intersection(target_ids)
        ]
        _write_db(db)

def is_watched(item_or_id):
    target_ids = _extract_all_item_ids(item_or_id)
    if not target_ids:
        return False
    return bool(target_ids.intersection(_get_watched_ids_set()))

def is_hidden_watched(item):
    """True when ``item`` is watched and the user hides watched titles
    (Preferences > Appearance > Hide Watched Titles) from catalogs."""
    if not isinstance(item, dict):
        return False
    try:
        from . import app_prefs
        if not app_prefs.get("home_hide_watched"):
            return False
    except Exception:
        return False
    return is_watched(item)

def add_watched_batch(items):
    """Add multiple items to watched efficiently in a single database transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db_lock:
        db = _read_db()
        watched = list(db.setdefault("watched", []))
        existing_ids = set()
        for w in watched:
            existing_ids.update(_extract_all_item_ids(w))

        new_watched = []
        for it in clean_items:
            t_ids = _extract_all_item_ids(it)
            if not t_ids:
                continue
            if not t_ids.intersection(existing_ids):
                new_watched.append(it)
                existing_ids.update(t_ids)
                added_count += 1

        if new_watched:
            db["watched"] = new_watched + watched
            _write_db(db)
    return added_count

# --- History ---

def get_history():
    return _read_db().get("history", [])

def _history_limit(db):
    """History cap from Preferences (app_prefs "history_limit"), default HISTORY_LIMIT."""
    try:
        value = int(db.get("settings", {}).get("history_limit", HISTORY_LIMIT))
    except (TypeError, ValueError):
        return HISTORY_LIMIT
    return max(10, min(value, 2000))

def add_history(item, sync_to_remote=True):
    """Add item to top of history, moving it if already present. Capped at HISTORY_LIMIT."""
    if not item or not isinstance(item, dict):
        return
    clean_item = {k: v for k, v in item.items() if not callable(v) and k != "_on_hydrated"}
    _compact_stream_queue(clean_item)
    target_ids = _extract_all_item_ids(clean_item)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        history = db.setdefault("history", [])
        if "last_watched" not in clean_item:
            import time as _t
            clean_item["last_watched"] = int(_t.time())
        # Remove existing entry if present (so it moves to the top)
        history = [h for h in history if not _extract_all_item_ids(h).intersection(target_ids)]
        history.insert(0, clean_item)
        settings = db.setdefault("settings", {})
        removed_hist = set(settings.get("removed_history_ids", []))
        for tid in target_ids:
            removed_hist.discard(tid)
        settings["removed_history_ids"] = list(removed_hist)
        # Enforce cap
        db["history"] = history[:_history_limit(db)]
        _write_db(db)
    if sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.scrobble_playback(clean_item)
        except Exception as e:
            logging.warning(f"Failed to scrobble playback: {e}")

def clear_history():
    with _db_lock:
        db = _read_db()
        db["history"] = []
        _write_db(db)

def add_history_batch(items, sync_to_remote=True):
    """Add multiple items to history efficiently in a single database transaction."""
    if not items:
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            _compact_stream_queue(c_it)
            clean_items.append(c_it)
    if not clean_items:
        return 0
    added_count = 0
    with _db_lock:
        db = _read_db()
        history = list(db.get("history", []))
        seen_ids = set()
        combined = []
        all_candidates = sorted(
            list(clean_items) + list(history),
            key=lambda x: int(x.get("last_watched", 0)),
            reverse=True
        )
        for cand in all_candidates:
            cand_ids = _extract_all_item_ids(cand)
            if not cand_ids:
                continue
            if not cand_ids.intersection(seen_ids):
                seen_ids.update(cand_ids)
                combined.append(cand)

        clean_all_ids = set()
        for it in clean_items:
            clean_all_ids.update(_extract_all_item_ids(it))

        for it in combined[:_history_limit(db)]:
            if _extract_all_item_ids(it).intersection(clean_all_ids):
                added_count += 1

        settings = db.setdefault("settings", {})
        removed_hist = set(str(v) for v in settings.get("removed_history_ids", []) if v)
        for tid in clean_all_ids:
            removed_hist.discard(tid)
        settings["removed_history_ids"] = list(removed_hist)

        db["history"] = combined[:_history_limit(db)]
        _write_db(db)
    return added_count

def remove_history(item_or_id, sync_to_remote=True):
    target_ids = _extract_all_item_ids(item_or_id)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        db["history"] = [
            h for h in db.get("history", [])
            if not _extract_all_item_ids(h).intersection(target_ids)
        ]
        settings = db.setdefault("settings", {})
        removed_hist = [str(v) for v in settings.get("removed_history_ids", []) if v]
        for tid in target_ids:
            if tid in removed_hist:
                removed_hist.remove(tid)
            removed_hist.append(tid)
        settings["removed_history_ids"] = removed_hist[-200:]
        _write_db(db)

# --- Continue Watching ---

def is_scraper_image_url(url):
    """Returns True if the image URL is from a temporary pirate/scraper host."""
    if not url or not isinstance(url, str):
        return False
    u = url.lower()
    return any(d in u for d in (
        "moviesmod.", "bollyflix.", "vegamovies.", "bflixcdn.", "cinedoze.",
        "dudefilms.", "zinkmovies.", "hdhub4u.", "1cinevood.", "cinevood.",
        "wp-content/uploads", "cdn.jsdelivr.net/gh/phisher", "movies4u."
    ))


def is_canonical_image_url(url):
    """Returns True if the image URL is from a trusted studio/metadata CDN."""
    if not url or not isinstance(url, str):
        return False
    u = url.lower()
    if is_scraper_image_url(u):
        return False
    return any(d in u for d in (
        "image.tmdb.org", "images.metahub.space", "live.metahub.space",
        "media-amazon.com", "m.media-amazon.com", "imdb.com"
    ))


def _continue_watching_item_ids(item):
    """Return the string IDs that identify a Continue Watching item."""
    if not isinstance(item, dict):
        return set()
    ids = {str(value) for value in (item.get("id"), item.get("imdb_id")) if value}
    aliases = item.get("alias_ids")
    if isinstance(aliases, (list, tuple, set)):
        ids.update(str(value) for value in aliases if value)
    return ids


def _user_dismissed_continue_watching_ids(db=None):
    """Read dismissals from canonical DB fields and older settings locations."""
    db = db if isinstance(db, dict) else _read_db()
    settings = db.get("settings", {})
    ids = set()
    root_values = db.get("user_dismissed_continue_watching", [])
    settings_values = settings.get("user_dismissed_continue_watching", [])
    for values in (root_values, settings_values):
        if not isinstance(values, (list, tuple, set)):
            continue
        for value in values:
            if value:
                ids.add(str(value))
    return ids


def _user_dismissed_continue_watching_list(db):
    """The dismissals oldest first (canonical field, then the legacy settings
    copy), without duplicates: trimming to the cap must drop the oldest, not
    whichever ones a set happens to put last."""
    settings = db.get("settings", {}) if isinstance(db.get("settings"), dict) else {}
    ordered = []
    for values in (db.get("user_dismissed_continue_watching", []), settings.get("user_dismissed_continue_watching", [])):
        if isinstance(values, (list, tuple)):
            for value in values:
                if value and str(value) not in ordered:
                    ordered.append(str(value))
        elif isinstance(values, set):
            ordered.extend(sorted(str(v) for v in values if v and str(v) not in ordered))
    return ordered


def get_continue_watching_dismissals():
    """Return IDs suppressed from Continue Watching, including legacy tombstones."""
    db = _read_db()
    ids = _user_dismissed_continue_watching_ids(db)
    ids.update(str(value) for value in db.get("removed_continue_watching", []) if value)
    ids.update(str(value) for value in db.get("settings", {}).get("removed_continue_watching", []) if value)
    return ids


def get_continue_watching():
    """Return list of in-progress and played items ordered by last_watched descending."""
    with _db_lock:
        db = _read_db()
        cw_items = list(db.get("continue_watching", []))
        user_dismissed = _user_dismissed_continue_watching_ids(db)
        history_items = list(db.get("history", []))
        settings_snapshot = dict(db.get("settings", {}))
    
    seen_ids = set()
    valid_cw = []
    for item in cw_items:
        item_ids = _continue_watching_item_ids(item)
        i_id = item.get("id") or item.get("imdb_id")
        if i_id and not item_ids.intersection(seen_ids) and not item_ids.intersection(user_dismissed):
            seen_ids.update(item_ids)
            valid_cw.append(item)

    # Auto-heal: If any series in history has saved in-progress episode progress
    # and is not in valid_cw, include it so it is never lost
    now = time.time()
    healed_items = []
    import re
    for idx, h in enumerate(history_items):
        h_id = h.get("id") or h.get("imdb_id")
        history_ids = _continue_watching_item_ids(h)
        if not h_id or history_ids.intersection(seen_ids) or history_ids.intersection(user_dismissed):
            continue
        if h.get("type") in ["series", "anime", "tv"]:
            s_val = settings_snapshot.get(f"last_s_{h_id}", 1) or 1
            e_val = settings_snapshot.get(f"last_ep_{h_id}_{s_val}", None)
            # Legacy last-season/episode settings were also written by merely
            # changing the details-page dropdown. Treat them as resume history
            # only when playback saved a working stream for that exact episode.
            has_playback_evidence = bool(
                e_val is not None
                and settings_snapshot.get(f"working_stream_{h_id}_{s_val}_{e_val}")
            )
            if has_playback_evidence:
                seen_ids.add(str(h_id))
                item_copy = dict(h)
                item_copy["season"] = s_val
                item_copy["episode"] = e_val
                item_copy.setdefault("progress", 0.0)
                item_copy.setdefault("position", 0.0)
                base_t = item_copy.get("title") or item_copy.get("name") or "Unknown"
                base_t = re.sub(r'\s*\(S\d+E\d+\)', '', base_t).strip()
                item_copy["title"] = base_t
                item_copy["stream_title"] = f"{base_t} (S{s_val:02d}E{e_val:02d})"
                lw = h.get("last_watched") or int(now - idx * 60)
                item_copy["last_watched"] = lw
                valid_cw.append(item_copy)
                healed_items.append(item_copy)

    if healed_items:
        with _db_lock:
            db_curr = _read_db()
            curr_cw = db_curr.setdefault("continue_watching", [])
            rem_list = db_curr.get("removed_continue_watching", [])
            # Re-validate dismissals against the fresh snapshot: the user may
            # have dismissed a healed series between the first read and now.
            curr_dismissed = _user_dismissed_continue_watching_ids(db_curr)
            rem_list_ids = set(str(v) for v in rem_list if v)
            for hi in healed_items:
                hi_id = str(hi.get("id") or hi.get("imdb_id"))
                hi_ids = _continue_watching_item_ids(hi)
                if hi_ids.intersection(curr_dismissed):
                    continue
                rem_list_ids.discard(hi_id)
                if not any(str(c.get("id") or c.get("imdb_id")) == hi_id for c in curr_cw):
                    curr_cw.insert(0, hi)
            db_curr["removed_continue_watching"] = [str(v) for v in rem_list if str(v) in rem_list_ids]
            db_curr["continue_watching"] = curr_cw[:100]
            _write_db(db_curr)

    for it in valid_cw:
        iid = str(it.get("imdb_id") or it.get("id") or "")
        p = it.get("medium_cover_image") or it.get("poster")
        if iid.startswith("tt") and is_scraper_image_url(p):
            clean_p = f"https://images.metahub.space/poster/medium/{iid}/img"
            it["medium_cover_image"] = clean_p
            it["poster"] = clean_p
        elif iid.startswith("tmdb:") and is_scraper_image_url(p):
            cached = get_cached_metadata(iid)
            cp = (cached or {}).get("medium_cover_image") or (cached or {}).get("poster")
            if cp and not is_scraper_image_url(cp):
                it["medium_cover_image"] = cp
                it["poster"] = cp
            else:
                it.pop("medium_cover_image", None)
                it.pop("poster", None)

    # Content filters are applied where the list is shown, so backups and
    # Stremio sync still see every saved item.
    return sorted(valid_cw, key=lambda x: x.get("last_watched", 0), reverse=True)

def get_continue_watching_item(item_id):
    """Get continue watching item for a given item_id/imdb_id if available."""
    if not item_id:
        return None
    db = _read_db()
    cw_items = list(db.get("continue_watching", []))
    user_dismissed = _user_dismissed_continue_watching_ids(db)
    ids_to_match = [str(x) for x in item_id if x] if isinstance(item_id, (list, set, tuple)) else [str(item_id)]
    ids_set = set(ids_to_match)
    if ids_set.intersection(user_dismissed):
        return None
            
    for item in cw_items:
        item_ids = _continue_watching_item_ids(item)
        if item_ids.intersection(user_dismissed):
            continue
        if item_ids.intersection(ids_set):
            return item
            
    # Check history auto-heal on demand
    for h in db.get("history", []):
        h_ids = _continue_watching_item_ids(h)
        if h_ids.intersection(user_dismissed):
            continue
        if h_ids.intersection(ids_set) and h.get("type") in ["series", "anime", "tv"]:
            s_val = None
            settings = db.get("settings", {})
            for mid in ids_to_match:
                s_val = settings.get(f"last_s_{mid}")
                if s_val:
                    break
            s_val = s_val or 1
            e_val = None
            for mid in ids_to_match:
                e_val = settings.get(f"last_ep_{mid}_{s_val}")
                if e_val is not None:
                    break
            has_playback_evidence = any(
                e_val is not None
                and settings.get(f"working_stream_{mid}_{s_val}_{e_val}")
                for mid in ids_to_match
            )
            if has_playback_evidence:
                item_copy = dict(h)
                item_copy["season"] = s_val
                item_copy["episode"] = e_val
                item_copy.setdefault("progress", 0.0)
                item_copy.setdefault("position", 0.0)
                import re
                base_t = item_copy.get("title") or item_copy.get("name") or "Unknown"
                base_t = re.sub(r'\s*\(S\d+E\d+\)', '', base_t).strip()
                item_copy["title"] = base_t
                item_copy["stream_title"] = f"{base_t} (S{s_val:02d}E{e_val:02d})"
                return item_copy

    return None

def save_continue_watching(item, sync_to_remote=True):
    """Save or update an in-progress item in continue_watching."""
    op_started = time.perf_counter()
    if not item or not isinstance(item, dict):
        return
    item_id = item.get("id") or item.get("imdb_id")
    if not item_id:
        return
    global _cw_write_gen
    with _cw_write_gen_lock:
        _cw_write_gen += 1
    updated_item = None
    with _db_lock:
        lock_wait = time.perf_counter() - op_started
        db = _read_db()
        cw = db.setdefault("continue_watching", [])
        
        ids_to_match = _continue_watching_item_ids(item)

        # A remote sync can overlap a local card dismissal. Do not let an
        # already-running pull recreate the dismissed item; a local playback
        # save (sync_to_remote=True) is the explicit way to resume it.
        if not sync_to_remote and set(ids_to_match).intersection(_user_dismissed_continue_watching_ids(db)):
            return

        # Remove any matching IDs from removed_continue_watching and user_dismissed_continue_watching
        removed_list = [str(value) for value in db.get("removed_continue_watching", []) if value]
        db["removed_continue_watching"] = [v for v in removed_list if v not in ids_to_match]
        db["user_dismissed_continue_watching"] = [
            v for v in _user_dismissed_continue_watching_list(db) if v not in ids_to_match]
        settings = db.get("settings", {})
        legacy_removed = settings.get("removed_continue_watching", [])
        if isinstance(legacy_removed, (list, tuple, set)):
            settings["removed_continue_watching"] = [str(value) for value in legacy_removed if str(value) not in ids_to_match]
        legacy_dismissed = settings.get("user_dismissed_continue_watching", [])
        if isinstance(legacy_dismissed, (list, tuple, set)):
            settings["user_dismissed_continue_watching"] = [str(value) for value in legacy_dismissed if str(value) not in ids_to_match]

        existing = None
        new_cw = []
        for entry in cw:
            e_id = entry.get("id") or entry.get("imdb_id")
            e_aliases = [str(e_id)] if e_id else []
            if isinstance(entry.get("alias_ids"), list):
                e_aliases.extend([str(x) for x in entry["alias_ids"] if x])
            if any(a in ids_to_match for a in e_aliases):
                existing = entry
            else:
                new_cw.append(entry)

        existing_pos = float(existing.get("position") or 0.0) if existing else 0.0
        existing_prog = float(existing.get("progress") or 0.0) if existing else 0.0
        existing_dur = float(existing.get("duration") or 0.0) if existing else 0.0

        updated_item = dict(existing or {})
        updated_item.update(item)

        # Check if this is the same episode or a new episode
        same_ep = True
        if existing and (item.get("season") is not None or item.get("episode") is not None or existing.get("season") is not None or existing.get("episode") is not None):
            same_ep = (
                str(existing.get("season")) == str(item.get("season")) and 
                str(existing.get("episode")) == str(item.get("episode"))
            )

        new_pos = float(item.get("position") or 0.0)
        new_prog = float(item.get("progress") or 0.0)
        if same_ep:
            # Prevent an unseeked player startup timestamp (< 5.0s) from wiping out
            # a previously established progress position (> 10.0s) unless explicit force_reset is requested
            if new_pos < 5.0 and existing_pos > 10.0 and not item.get("force_reset", False):
                updated_item["position"] = existing_pos
                updated_item["progress"] = existing_prog
                if existing_dur > 0:
                    updated_item["duration"] = existing_dur
            else:
                if new_pos <= 0.0 and existing_pos > 0.0:
                    updated_item["position"] = existing_pos
                if new_prog <= 0.01 and existing_prog > 0.01:
                    updated_item["progress"] = existing_prog
                # Do not let a truncated/partial stream or demuxer artifact shrink the known media duration
                new_dur = float(updated_item.get("duration") or 0.0)
                if existing_dur > 0:
                    if new_dur <= 0.0 or new_dur < existing_dur * 0.85:
                        updated_item["duration"] = existing_dur
                        cur_p = float(updated_item.get("position") or 0.0)
                        if cur_p > 0.0:
                            updated_item["progress"] = min(1.0, max(0.0, cur_p / existing_dur))
                elif not updated_item.get("duration") and existing_dur > 0:
                    updated_item["duration"] = existing_dur

            # Preserve track preferences from existing record if not explicitly in item
            if existing:
                for track_field in (
                    "audio_track_id", "audio_track_lang", "audio_track_title", "audio_disabled",
                    "sub_track_id", "sub_track_lang", "sub_track_title", "sub_visibility", "sub_disabled", "sub_is_external"
                ):
                    if track_field not in updated_item and track_field in existing:
                        updated_item[track_field] = existing[track_field]
        else:
            # Different episode: start fresh at the new episode's position and progress
            updated_item["position"] = new_pos
            updated_item["progress"] = new_prog
            if new_pos <= 0.0:
                updated_item.pop("duration", None)
            if existing and existing.get("episode") != item.get("episode"):
                if not item.get("stream_url"):
                    updated_item.pop("stream_url", None)
                if not item.get("stream_queue"):
                    updated_item.pop("stream_queue", None)
                if not item.get("selected_torrent"):
                    updated_item.pop("selected_torrent", None)

        if "provider" not in updated_item:
            st = updated_item.get("selected_torrent") or {}
            anames = st.get("addon_names") or ([st.get("addon_name")] if st.get("addon_name") else [])
            if anames and anames[0]:
                updated_item["provider"] = anames[0]

        if "last_watched" not in item:
            updated_item["last_watched"] = int(time.time())

        # Cap stream_queue to at most 2 streams and normalize stream dicts to keep data.json lightweight
        if "stream_queue" in updated_item and isinstance(updated_item["stream_queue"], (list, tuple)):
            q = list(updated_item["stream_queue"])
            q_idx = max(0, min(int(updated_item.get("stream_queue_index") or 0), len(q) - 1)) if q else 0
            trimmed = q[q_idx:q_idx + 2] if q_idx < len(q) else q[:2]
            updated_item["stream_queue"] = [
                _normalize_stream_for_storage(s) or s for s in trimmed
            ]
            updated_item["stream_queue_index"] = 0
        if "selected_torrent" in updated_item and isinstance(updated_item["selected_torrent"], dict):
            updated_item["selected_torrent"] = (
                _normalize_stream_for_storage(updated_item["selected_torrent"])
                or updated_item["selected_torrent"]
            )

        # Ensure a canonical IMDb or TMDB ID is not saved with a broken scraper poster
        i_id = str(updated_item.get("imdb_id") or updated_item.get("id") or "")
        curr_poster = updated_item.get("medium_cover_image") or updated_item.get("poster")
        if i_id.startswith("tt") and is_scraper_image_url(curr_poster):
            clean_poster = f"https://images.metahub.space/poster/medium/{i_id}/img"
            updated_item["medium_cover_image"] = clean_poster
            updated_item["poster"] = clean_poster
        elif i_id.startswith("tmdb:") and is_scraper_image_url(curr_poster):
            cached = get_cached_metadata(i_id)
            cp = (cached or {}).get("medium_cover_image") or (cached or {}).get("poster")
            if cp and not is_scraper_image_url(cp):
                updated_item["medium_cover_image"] = cp
                updated_item["poster"] = cp
            else:
                updated_item.pop("medium_cover_image", None)
                updated_item.pop("poster", None)

        new_cw.insert(0, updated_item)
        db["continue_watching"] = new_cw[:100]
        _write_db(db)
    _db_trace("save_continue_watching", op_started, f"lock_wait={lock_wait:.3f}s")

    if updated_item and sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            stremio_sync.scrobble_playback(updated_item)
        except Exception:
            pass

def save_continue_watching_async(item, sync_to_remote=True):
    """Save continue watching state immediately to memory cache and queue background disk write.

    Updating in-memory state is synchronous so UI navigation reads are immediately consistent,
    while json serialization and fsync are processed off-thread by _db_writer_queue.
    """
    if not item or not isinstance(item, dict):
        return
    save_continue_watching(item, sync_to_remote=sync_to_remote)

def remove_continue_watching(item_id, blacklist=True, user_action=False, sync_to_remote=True):
    """Remove an item from continue_watching."""
    global _cw_write_gen
    with _cw_write_gen_lock:
        _cw_write_gen += 1
    if not item_id:
        return
    target_ids = _extract_all_item_ids(item_id)
    if not target_ids:
        return
    with _db_lock:
        db = _read_db()
        cw = db.get("continue_watching", [])
        matching = [e for e in cw if target_ids.intersection(_continue_watching_item_ids(e))]
        db["continue_watching"] = [e for e in cw if not target_ids.intersection(_continue_watching_item_ids(e))]
        dismissed_ids = set(target_ids)
        for entry in matching:
            dismissed_ids.update(_continue_watching_item_ids(entry))
        if blacklist:
            removed_list = [str(value) for value in db.get("removed_continue_watching", []) if value]
            for mid in dismissed_ids:
                if mid not in removed_list:
                    removed_list.append(mid)
            db["removed_continue_watching"] = removed_list[-200:]
        if user_action:
            user_dismissed = _user_dismissed_continue_watching_list(db)
            for mid in dismissed_ids:
                if mid not in user_dismissed:
                    user_dismissed.append(mid)
            db["user_dismissed_continue_watching"] = user_dismissed[-200:]
        _write_db(db)
    if sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")

def add_continue_watching_batch(items, sync_to_remote=False):
    """Add or merge multiple continue watching items efficiently in a single transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict) and (it.get("id") or it.get("imdb_id")):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    global _cw_write_gen
    with _cw_write_gen_lock:
        _cw_write_gen += 1

    with _db_lock:
        db = _read_db()
        cw = list(db.get("continue_watching", []))
        user_dismissed = _user_dismissed_continue_watching_list(db)
        removed_list = [str(v) for v in db.get("removed_continue_watching", []) if v]

        for item in clean_items:
            ids_to_match = _continue_watching_item_ids(item)
            if not ids_to_match:
                continue

            removed_list = [v for v in removed_list if v not in ids_to_match]
            user_dismissed = [v for v in user_dismissed if v not in ids_to_match]

            existing_idx = None
            for idx, entry in enumerate(cw):
                entry_ids = _continue_watching_item_ids(entry)
                if entry_ids.intersection(ids_to_match):
                    existing_idx = idx
                    break

            if "stream_queue" in item and isinstance(item["stream_queue"], (list, tuple)):
                q = list(item["stream_queue"])
                q_idx = max(0, min(int(item.get("stream_queue_index") or 0), len(q) - 1)) if q else 0
                trimmed = q[q_idx:q_idx + 2] if q_idx < len(q) else q[:2]
                item["stream_queue"] = [
                    _normalize_stream_for_storage(s) or s for s in trimmed
                ]
                item["stream_queue_index"] = 0
            if "selected_torrent" in item and isinstance(item["selected_torrent"], dict):
                item["selected_torrent"] = (
                    _normalize_stream_for_storage(item["selected_torrent"])
                    or item["selected_torrent"]
                )

            i_id = str(item.get("imdb_id") or item.get("id") or "")
            curr_poster = item.get("medium_cover_image") or item.get("poster")
            if i_id.startswith("tt") and is_scraper_image_url(curr_poster):
                clean_poster = f"https://images.metahub.space/poster/medium/{i_id}/img"
                item["medium_cover_image"] = clean_poster
                item["poster"] = clean_poster
            elif i_id.startswith("tmdb:") and is_scraper_image_url(curr_poster):
                cached = get_cached_metadata(i_id)
                cp = (cached or {}).get("medium_cover_image") or (cached or {}).get("poster")
                if cp and not is_scraper_image_url(cp):
                    item["medium_cover_image"] = cp
                    item["poster"] = cp
                else:
                    item.pop("medium_cover_image", None)
                    item.pop("poster", None)

            if existing_idx is None:
                cw.append(item)
                added_count += 1
            else:
                existing = cw[existing_idx]
                e_lw = int(existing.get("last_watched", 0))
                i_lw = int(item.get("last_watched", 0))
                e_pos = float(existing.get("position", 0.0))
                if i_lw > e_lw or (e_pos <= 0.0 and float(item.get("position", 0.0)) > 0.0):
                    merged = dict(existing)
                    merged.update(item)
                    cw[existing_idx] = merged
                    added_count += 1

        db["removed_continue_watching"] = removed_list
        db["user_dismissed_continue_watching"] = user_dismissed
        cw_sorted = sorted(cw, key=lambda x: int(x.get("last_watched", 0)), reverse=True)
        db["continue_watching"] = cw_sorted[:100]
        _write_db(db)

    return added_count

def add_continue_watching_dismissals_batch(dismissal_ids):
    """Add multiple IDs to user_dismissed_continue_watching."""
    if not dismissal_ids:
        return
    with _db_lock:
        db = _read_db()
        user_dismissed = _user_dismissed_continue_watching_list(db)
        changed = False
        for mid in dismissal_ids:
            s_mid = str(mid)
            if s_mid and s_mid not in user_dismissed:
                user_dismissed.append(s_mid)
                changed = True
        if changed:
            db["user_dismissed_continue_watching"] = user_dismissed[-200:]
            _write_db(db)

# --- Downloads ---

def get_downloads():
    return _read_db().get("downloads", [])

def add_download(info_hash, name, magnet=None, file_index=None, item_id=None, media_type=None, season=None, episode=None, is_http=False, url=None, file_path=None, status=None, total_bytes=None, downloaded_bytes=None, headers=None, is_download_only=None):
    with _db_lock:
        db = _read_db()
        downloads = db.setdefault("downloads", [])
        
        for d in downloads:
            if d.get("info_hash") == info_hash:
                if file_index is not None:
                    d["file_index"] = file_index
                if name and name != "Fetching metadata...":
                    d["name"] = name
                if item_id is not None:
                    d["item_id"] = item_id
                if media_type is not None:
                    d["media_type"] = media_type
                if season is not None:
                    d["season"] = season
                if episode is not None:
                    d["episode"] = episode
                if is_http is not None:
                    d["is_http"] = bool(is_http)
                if url is not None:
                    d["url"] = url
                if file_path is not None:
                    d["file_path"] = file_path
                if status is not None:
                    d["status"] = status
                if total_bytes is not None:
                    d["total_bytes"] = total_bytes
                if downloaded_bytes is not None:
                    d["downloaded_bytes"] = downloaded_bytes
                if isinstance(headers, dict) and headers:
                    d["headers"] = dict(headers)
                if is_download_only is not None:
                    d["is_download_only"] = bool(is_download_only)
                
                # Move the updated download to the top of the list
                downloads.remove(d)
                downloads.insert(0, d)
                
                _write_db(db)
                return

        entry = {
            "info_hash": info_hash,
            "name": name,
            "magnet": magnet or "",
            "paused": False,
            "file_index": file_index,
            "item_id": item_id,
            "media_type": media_type,
            "season": season,
            "episode": episode,
            "is_http": bool(is_http),
            "url": url or "",
            "file_path": file_path or "",
            "status": status or ("downloading" if is_http else None),
            "total_bytes": total_bytes or 0,
            "downloaded_bytes": downloaded_bytes or 0,
            # When it was added: kept torrents expire by age (player.py).
            "added_at": time.time(),
        }
        if isinstance(headers, dict) and headers:
            entry["headers"] = dict(headers)
        if is_download_only is not None:
            entry["is_download_only"] = bool(is_download_only)
        downloads.insert(0, entry)
        _write_db(db)

def update_http_download_status(info_hash, status=None, file_path=None, downloaded_bytes=None, total_bytes=None):
    with _db_lock:
        db = _read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                if status is not None:
                    d["status"] = status
                    if status == "finished" and not d.get("finished_at"):
                        d["finished_at"] = time.time()
                if file_path is not None:
                    d["file_path"] = file_path
                if downloaded_bytes is not None:
                    d["downloaded_bytes"] = downloaded_bytes
                if total_bytes is not None:
                    d["total_bytes"] = total_bytes
                _write_db(db)
                return

def set_download_paused(info_hash, paused):
    with _db_lock:
        db = _read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                d["paused"] = paused
        _write_db(db)

def set_download_finished(info_hash, finished):
    """Mark a download finished (or not). The torrent monitor calls this every
    10 s once a torrent is complete, so the database is only written when the
    flag actually changes."""
    with _db_lock:
        db = _read_db()
        changed = False
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                if d.get("finished") != finished:
                    d["finished"] = finished
                    changed = True
                if finished and not d.get("finished_at"):
                    d["finished_at"] = time.time()
                    changed = True
        if changed:
            _write_db(db)


# Upload/download totals only feed the seeding ratio: a running torrent
# updates them every 30 s in memory (any other save carries them to disk),
# but writes the database for them at most this often, and on exit.
DOWNLOAD_STATS_WRITE_INTERVAL = 300.0
_download_stats_written_at = 0.0
_download_stats_unsaved = set()  # info hashes whose totals changed since the last write


def update_download_stats(info_hash, all_time_upload, all_time_download, force=False):
    """Keep cumulative upload/download bytes so the ratio survives app restarts.

    ``force`` writes now (app exit); otherwise the database is written at most
    every DOWNLOAD_STATS_WRITE_INTERVAL seconds for these totals."""
    global _download_stats_written_at
    with _db_lock:
        db = _read_db()
        for d in db.get("downloads", []):
            if d.get("info_hash") == info_hash:
                changed = False
                # Only update if the new values are strictly larger (never go backwards)
                if all_time_upload > d.get("all_time_upload", 0):
                    d["all_time_upload"] = int(all_time_upload)
                    changed = True
                if all_time_download > d.get("all_time_download", 0):
                    d["all_time_download"] = int(all_time_download)
                    changed = True
                if changed:
                    _download_stats_unsaved.add(info_hash)
                now = time.monotonic()
                if _download_stats_unsaved and (
                        force or now - _download_stats_written_at >= DOWNLOAD_STATS_WRITE_INTERVAL):
                    _download_stats_written_at = now
                    _download_stats_unsaved.clear()
                    _write_db(db)
                return

def remove_download(info_hash):
    with _db_lock:
        db = _read_db()
        downloads = db.get("downloads", [])
        db["downloads"] = [d for d in downloads if d.get("info_hash") != info_hash]
        _write_db(db)

def clear_downloads():
    with _db_lock:
        db = _read_db()
        db["downloads"] = []
        _write_db(db)


def retain_downloads(predicate):
    """Atomically keep only download records matching ``predicate``."""
    with _db_lock:
        db = _read_db()
        downloads = db.get("downloads", [])
        kept = [d for d in downloads if predicate(d)]
        if len(kept) != len(downloads):
            db["downloads"] = kept
            _write_db(db)

def add_downloads_batch(items):
    """Add multiple download records in a single database transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict) and (it.get("info_hash") or it.get("url")):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db_lock:
        db = _read_db()
        downloads = list(db.setdefault("downloads", []))
        existing_keys = set()
        for d in downloads:
            if d.get("info_hash"):
                existing_keys.add(d["info_hash"])
            if d.get("url"):
                existing_keys.add(d["url"])

        for it in clean_items:
            key = it.get("info_hash") or it.get("url")
            if key and key not in existing_keys:
                downloads.append(it)
                existing_keys.add(key)
                added_count += 1

        if added_count > 0:
            db["downloads"] = downloads
            _write_db(db)
    return added_count

# --- Settings ---

def get_setting(key, default=None):
    return _read_db().get("settings", {}).get(key, default)

def get_all_settings():
    """Return a copy of all settings stored in the database."""
    with _db_lock:
        return dict(_read_db().get("settings", {}))

def set_setting(key, value):
    op_started = time.perf_counter()
    with _db_lock:
        lock_wait = time.perf_counter() - op_started
        db = _read_db()
        settings = db.setdefault("settings", {})
        settings[key] = value
        _write_db(db)
    _db_trace(f"set_setting {key}", op_started, f"lock_wait={lock_wait:.3f}s")

def set_settings_batch(settings_dict):
    """Update multiple settings in a single atomic database write."""
    if not settings_dict or not isinstance(settings_dict, dict):
        return
    op_started = time.perf_counter()
    with _db_lock:
        lock_wait = time.perf_counter() - op_started
        db = _read_db()
        settings = db.setdefault("settings", {})
        settings.update(settings_dict)
        _write_db(db)
    _db_trace("set_settings_batch", op_started, f"lock_wait={lock_wait:.3f}s")

def is_kids_safe_mode():
    return bool(get_setting("kids_safe_mode", False))

def set_kids_safe_mode(enabled):
    set_setting("kids_safe_mode", bool(enabled))
    clear_all_cached_catalogs()
    clear_all_cached_streams_async()
    if enabled:
        set_adult_content_hidden(True)
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass

def is_restricted_content_hidden():
    """Hide R / 16+ and unrated titles as well as 18+. Kids Safe Mode is
    stricter still, so it includes this."""
    return bool(get_setting("hide_restricted_content", False)) or is_kids_safe_mode()

def is_18_only_mode():
    """"18+ Only": hide every title rated below 18, R-rated ones too."""
    return bool(get_setting("adults_only_18", False)) and not is_kids_safe_mode()

def is_adults_only_mode():
    """"R-Rated & 18+ Only" or "18+ Only": hide every title rated below R
    (or below 18). The content filters run for them as for Hide 18+, with
    the test turned around."""
    return ((bool(get_setting("adults_only_content", False)) or is_18_only_mode())
            and not is_kids_safe_mode())

def rating_mode():
    """The age-rating mode in use: "kids", "18", "r", or "" when none is.
    TMDb /discover results fetched under a mode were filtered by TMDb for it
    (tmdb_helper.rating_discover_params) and carry it as "rating_mode"."""
    if is_kids_safe_mode():
        return "kids"
    if is_18_only_mode():
        return "18"
    if is_adults_only_mode():
        return "r"
    return ""

def is_adult_content_hidden():
    """True when any content filter is on (Hide 18+, Hide R-rated, Kids
    Safe Mode or R-Rated & 18+ Only); the filters themselves decide what
    each one hides."""
    return (bool(get_setting("hide_adult_content", True))
            or is_restricted_content_hidden() or is_kids_safe_mode()
            or is_adults_only_mode())

def set_adult_content_hidden(enabled):
    set_setting("hide_adult_content", bool(enabled))
    if not enabled:
        if is_kids_safe_mode():
            set_setting("kids_safe_mode", False)
        if is_restricted_content_hidden():
            set_setting("hide_restricted_content", False)
    clear_all_cached_catalogs()
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass

def get_addon_health():
    """Return dictionary of {manifest_url: {'online': bool, 'last_checked': float, 'latency_ms': int, 'error': str}}"""
    return get_setting("addon_health", {}) or {}

def update_addon_health(url, online=True, latency_ms=0, error=None):
    """Update health status for a single addon."""
    if not url:
        return
    with _db_lock:
        db = _read_db()
        settings = db.setdefault("settings", {})
        health = settings.setdefault("addon_health", {})
        cutoff = time.time() - 7 * 86400
        expired = [k for k, v in list(health.items()) if isinstance(v, dict) and v.get("last_checked", 0) < cutoff]
        for k in expired:
            health.pop(k, None)
        while len(health) > 200:
            health.pop(next(iter(health)), None)
        health[str(url)] = {
            "online": bool(online),
            "last_checked": time.time(),
            "latency_ms": int(latency_ms),
            "error": str(error) if error else None
        }
        _write_db(db)

def set_all_addons_health(health_dict):
    """Batch persist health status for multiple addons."""
    if not isinstance(health_dict, dict) or not health_dict:
        return
    with _db_lock:
        db = _read_db()
        settings = db.setdefault("settings", {})
        health = settings.setdefault("addon_health", {})
        health.update(health_dict)
        cutoff = time.time() - 7 * 86400
        expired = [k for k, v in list(health.items()) if isinstance(v, dict) and v.get("last_checked", 0) < cutoff]
        for k in expired:
            health.pop(k, None)
        while len(health) > 200:
            health.pop(next(iter(health)), None)
        _write_db(db)

def _normalize_stream_for_storage(stream):
    if not stream or not isinstance(stream, dict):
        return None
    res = {}
    allowed_fields = [
        "url", "magnet", "hash", "infoHash", "sources", "file_index", "fileIdx",
        "quality", "q_val", "size", "size_gb", "seeders", "stream_title", "title",
        "filename", "is_http", "is_torrent", "stream_type", "is_external", "ytId",
        "externalUrl", "addon_names", "addon_name", "behaviorHints", "subtitles",
        "saved_at", "binge_group", "expires_at", "has_expiring_credentials",
        "is_nuvio_plugin", "plugin_scraper_id", "plugin_scraper_tmdb_id",
        "headers",
        "is_custom_plugin", "custom_plugin_id", "is_hls", "is_dash",
        "id_lookup", "id_source", "catalog_backed", "own_page", "user_picked",
        "audio_track_id", "audio_track_lang", "audio_track_title", "audio_disabled",
        "sub_track_id", "sub_track_lang", "sub_track_title", "sub_visibility", "sub_disabled", "sub_is_external"
    ]
    for k in allowed_fields:
        if k in stream and stream[k] is not None:
            res[k] = stream[k]
    if "addon_name" in stream and "addon_names" not in res:
        res["addon_names"] = [stream["addon_name"]]
    elif res.get("addon_names") and not res.get("addon_name"):
        res["addon_name"] = res["addon_names"][0]

    # Limit bulky nested collections to prevent data.json bloat
    if "subtitles" in res and isinstance(res["subtitles"], list):
        res["subtitles"] = res["subtitles"][:5]
    if "sources" in res and isinstance(res["sources"], list):
        res["sources"] = res["sources"][:3]
    if "headers" in res and isinstance(res["headers"], dict):
        res["headers"] = {str(hk): str(hv) for hk, hv in res["headers"].items() if len(str(hv)) < 1000}

    bh = res.get("behaviorHints")
    if not res.get("binge_group") and isinstance(bh, dict):
        bg = bh.get("bingeGroup")
        if bg and bg != "trailer":
            res["binge_group"] = bg

    from . import api
    url = res.get("url") or res.get("stream_url")
    if url and isinstance(url, str):
        if hasattr(api, "has_likely_expiring_playback_credentials") and api.has_likely_expiring_playback_credentials(url):
            res["has_expiring_credentials"] = True
            exp_ts = api.get_stream_url_expiry_timestamp(url, saved_at=res.get("saved_at"))
            if exp_ts:
                res["expires_at"] = exp_ts

    return res

def is_stream_stale(stream_or_item, max_age_seconds=14400):
    """Check if an HTTP stream link is stale/expired.
    
    Direct HTTP streams from addons/scrapers typically expire after a few hours
    (e.g., debrid links, tokens). Torrent/magnet links do not expire by time.
    """
    if not stream_or_item or not isinstance(stream_or_item, dict):
        return False
    
    url = stream_or_item.get("stream_url") or stream_or_item.get("url") or ""
    is_http = bool(
        stream_or_item.get("is_http")
        or (
            isinstance(url, str)
            and url.startswith(("http://", "https://"))
            and not url.split("?", 1)[0].lower().endswith(".torrent")
        )
    )
    if not is_http:
        return False
    
    saved_at = stream_or_item.get("saved_at")
    last_refreshed = stream_or_item.get("last_refreshed")
    last_watched = stream_or_item.get("last_watched")
    
    timestamp = last_refreshed or saved_at or last_watched

    from . import api
    # 1. Check explicit expires_at if recorded
    expires_at = stream_or_item.get("expires_at")
    if expires_at:
        try:
            import time as _time
            if (_time.time() + 180) >= float(expires_at):
                return True
        except (ValueError, TypeError):
            pass

    # 2. Check embedded expiration in URL query params
    if hasattr(api, "is_stream_url_expired") and api.is_stream_url_expired(url, buffer_seconds=180, saved_at=timestamp):
        return True

    if not timestamp:
        return True
    
    try:
        import time as _time
        age = _time.time() - float(timestamp)
        # If the stream is known to have expiring credentials without exact timestamp, reduce stale threshold to 1 hour
        if stream_or_item.get("has_expiring_credentials") or (hasattr(api, "has_likely_expiring_playback_credentials") and api.has_likely_expiring_playback_credentials(url)):
            if age > 3600:
                return True
        return age > max_age_seconds
    except (ValueError, TypeError):
        return True

def save_torrent_files(info_hash, files):
    """Cache the list of files inside a torrent so episode/file mapping is remembered."""
    if not info_hash or not files:
        return
    with _db_lock:
        db = _read_db()
        tf_cache = db.setdefault("torrent_files_cache", {})
        clean_files = [
            {
                "index": int(f.get("index", i)),
                "path": str(f.get("path") or f.get("name") or ""),
                "name": str(f.get("path") or f.get("name") or ""),
                "size": int(f.get("size", 0))
            }
            for i, f in enumerate(files)
        ]
        tf_cache.pop(str(info_hash).lower(), None)
        tf_cache[str(info_hash).lower()] = clean_files
        while len(tf_cache) > 200:
            tf_cache.pop(next(iter(tf_cache)), None)
        _write_db(db)

def get_torrent_files(info_hash):
    """Retrieve cached files for a torrent by info_hash."""
    if not info_hash:
        return []
    tf_cache = _read_db().get("torrent_files_cache", {})
    return tf_cache.get(str(info_hash).lower(), [])

def save_series_pack_torrent(item_id, stream_info, season=None):
    """Remember the active multi-episode / season pack torrent for a series or collection."""
    if not item_id or not stream_info:
        return
    norm = _normalize_stream_for_storage(stream_info)
    if not norm:
        return
    import time as _time
    if "saved_at" not in norm:
        norm["saved_at"] = _time.time()
    set_setting(f"series_pack_torrent_{item_id}", norm)
    if season is not None:
        set_setting(f"season_pack_torrent_{item_id}_{season}", norm)

def get_series_pack_torrent(item_id, season=None):
    """Get the remembered multi-episode / season pack torrent for a series or collection."""
    if not item_id:
        return None
    if season is not None:
        saved = get_setting(f"season_pack_torrent_{item_id}_{season}", None)
        if saved:
            return saved
    return get_setting(f"series_pack_torrent_{item_id}", None)

def save_working_stream(item_id, season=None, episode=None, stream_info=None):
    """Save the working stream/torrent for a movie or series episode."""
    if not item_id or not stream_info:
        return
    norm = _normalize_stream_for_storage(stream_info)
    if not norm:
        return
    import time as _time
    if "saved_at" not in norm:
        norm["saved_at"] = _time.time()
    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""
    ids_to_save = [str(x) for x in item_id if x] if isinstance(item_id, (list, tuple, set)) else [str(item_id)]
    for mid in list(ids_to_save):
        cached_meta = get_cached_metadata(mid)
        if cached_meta:
            for alt_k in ("imdb_id", "id"):
                alt_v = cached_meta.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_save:
                    ids_to_save.append(str(alt_v))
            for a in cached_meta.get("alias_ids") or []:
                if a and str(a) not in ids_to_save:
                    ids_to_save.append(str(a))
    cw_entry = get_continue_watching_item(ids_to_save)
    if cw_entry:
        for alt_k in ("imdb_id", "id"):
            alt_v = cw_entry.get(alt_k)
            if alt_v and str(alt_v) not in ids_to_save:
                ids_to_save.append(str(alt_v))
        for a in cw_entry.get("alias_ids") or []:
            if a and str(a) not in ids_to_save:
                ids_to_save.append(str(a))
    with _db_lock:
        db = _read_db()
        settings = db.setdefault("settings", {})
        written = [f"working_stream_{mid}_{s_key}_{e_key}" for mid in ids_to_save]
        for key in written:
            settings[key] = norm
        _prune_working_streams(settings, keep=written)
        _record_stream_history(settings, ids_to_save[0], s_key, e_key, norm)
        _write_db(db)

def save_playback_preferences(item_id, season=None, episode=None, stream_info=None, settings_values=None):
    """Persist playback choices in one database write."""
    settings_values = settings_values or {}
    normalized = _normalize_stream_for_storage(stream_info) if stream_info else None
    if normalized and "saved_at" not in normalized:
        import time as _time
        normalized["saved_at"] = _time.time()

    # Resolve every id of the title before taking _db_lock: the metadata
    # lookup reads the SQLite cache, and other threads' saves (often the main
    # thread's) wait on _db_lock for as long as it is held.
    ids_to_save = []
    if normalized and item_id:
        ids_to_save = [str(x) for x in item_id if x] if isinstance(item_id, (list, tuple, set)) else [str(item_id)]
        for mid in list(ids_to_save):
            cached_meta = get_cached_metadata(mid)
            if cached_meta:
                for alt_k in ("imdb_id", "id"):
                    alt_v = cached_meta.get(alt_k)
                    if alt_v and str(alt_v) not in ids_to_save:
                        ids_to_save.append(str(alt_v))
                for a in cached_meta.get("alias_ids") or []:
                    if a and str(a) not in ids_to_save:
                        ids_to_save.append(str(a))
        cw_entry = get_continue_watching_item(ids_to_save)
        if cw_entry:
            for alt_k in ("imdb_id", "id"):
                alt_v = cw_entry.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_save:
                    ids_to_save.append(str(alt_v))
            for a in cw_entry.get("alias_ids") or []:
                if a and str(a) not in ids_to_save:
                    ids_to_save.append(str(a))

    with _db_lock:
        db = _read_db()
        settings = db.setdefault("settings", {})
        if ids_to_save:
            s_key = f"{season}" if season is not None else ""
            e_key = f"{episode}" if episode is not None else ""
            written = [f"working_stream_{mid}_{s_key}_{e_key}" for mid in ids_to_save]
            for key in written:
                settings[key] = normalized
            _prune_working_streams(settings, keep=written)
            _record_stream_history(settings, ids_to_save[0], s_key, e_key, normalized)
        settings.update(settings_values)
        _write_db(db)


def clear_working_stream(item_id, season=None, episode=None, failed_stream=None):
    """Clear or invalidate a remembered working stream if it matches the failed stream (or unconditionally if failed_stream is None)."""
    if not item_id:
        return
    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""
    ids_to_check = [str(x) for x in item_id if x] if isinstance(item_id, (list, tuple, set)) else [str(item_id)]
    for mid in list(ids_to_check):
        cached_meta = get_cached_metadata(mid)
        if cached_meta:
            for alt_k in ("imdb_id", "id"):
                alt_v = cached_meta.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_check:
                    ids_to_check.append(str(alt_v))
            for a in cached_meta.get("alias_ids") or []:
                if a and str(a) not in ids_to_check:
                    ids_to_check.append(str(a))
    cw_entry = get_continue_watching_item(ids_to_check)
    if cw_entry:
        for alt_k in ("imdb_id", "id"):
            alt_v = cw_entry.get(alt_k)
            if alt_v and str(alt_v) not in ids_to_check:
                ids_to_check.append(str(alt_v))
        for a in cw_entry.get("alias_ids") or []:
            if a and str(a) not in ids_to_check:
                ids_to_check.append(str(a))

    failed_url = (failed_stream.get("url") or failed_stream.get("magnet")) if isinstance(failed_stream, dict) else None
    failed_hash = (failed_stream.get("hash") or failed_stream.get("infoHash")) if isinstance(failed_stream, dict) else None

    with _db_lock:
        db = _read_db()
        settings = db.setdefault("settings", {})
        changed = False
        for mid in ids_to_check:
            for key in (f"working_stream_{mid}_{s_key}_{e_key}", f"working_stream_{mid}__"):
                if key in settings:
                    if failed_stream is None:
                        del settings[key]
                        changed = True
                    else:
                        st = settings[key]
                        st_url = (st.get("url") or st.get("magnet")) if isinstance(st, dict) else None
                        st_hash = (st.get("hash") or st.get("infoHash")) if isinstance(st, dict) else None
                        if (failed_url and st_url == failed_url) or (failed_hash and st_hash == failed_hash):
                            del settings[key]
                            changed = True
        if isinstance(failed_stream, dict) and _forget_stream_history(settings, ids_to_check, s_key, e_key, failed_stream):
            changed = True
        if changed:
            _write_db(db)


def get_working_stream(item_id, season=None, episode=None):
    """Get the remembered working stream/torrent for a movie or series episode."""
    if not item_id:
        return None

    def _is_stream_valid_for_ep(st):
        if season is None or episode is None or not st:
            return True
        try:
            from . import api
            return api.match_stream_to_episode(st, season, episode) != api.MATCH_MISMATCH
        except Exception:
            return True

    ids_to_match = [str(x) for x in item_id if x] if isinstance(item_id, (list, set, tuple)) else [str(item_id)]
    for mid in list(ids_to_match):
        cached_meta = get_cached_metadata(mid)
        if cached_meta:
            for alt_k in ("imdb_id", "id"):
                alt_v = cached_meta.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_match:
                    ids_to_match.append(str(alt_v))
            for a in cached_meta.get("alias_ids") or []:
                if a and str(a) not in ids_to_match:
                    ids_to_match.append(str(a))
    cw_entry = get_continue_watching_item(ids_to_match)
    if cw_entry:
        for alt_k in ("imdb_id", "id"):
            alt_v = cw_entry.get(alt_k)
            if alt_v and str(alt_v) not in ids_to_match:
                ids_to_match.append(str(alt_v))
        for a in cw_entry.get("alias_ids") or []:
            if a and str(a) not in ids_to_match:
                ids_to_match.append(str(a))

    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""

    for mid in ids_to_match:
        key = f"working_stream_{mid}_{s_key}_{e_key}"
        saved = get_setting(key, None)
        if saved and _is_stream_valid_for_ep(saved):
            return saved
        if s_key or e_key:
            general_saved = get_setting(f"working_stream_{mid}__", None)
            if general_saved and _is_stream_valid_for_ep(general_saved):
                return general_saved

        # Check remembered season/series pack torrent
        pack_torrent = get_series_pack_torrent(mid, season=season)
        if pack_torrent and not pack_torrent.get("is_http"):
            info_hash = pack_torrent.get("hash")
            cached_files = get_torrent_files(info_hash) if info_hash else []
            if cached_files and season is not None and episode is not None:
                from . import api
                ep_idx = api.find_matching_file_index(cached_files, season=season, episode=episode, strict=True)
                if ep_idx is not None:
                    cand = dict(pack_torrent)
                    cand["file_index"] = ep_idx
                    cand["fileIdx"] = ep_idx
                    if ep_idx < len(cached_files):
                        cand["filename"] = cached_files[ep_idx]["path"]
                    return cand
            elif _is_stream_valid_for_ep(pack_torrent):
                cand = dict(pack_torrent)
                cand["file_index"] = None
                cand["fileIdx"] = None
                return cand

    cw = get_continue_watching_item(ids_to_match)
    if cw:
        cand = None
        if cw.get("selected_torrent"):
            cand = _normalize_stream_for_storage(cw["selected_torrent"])
        elif cw.get("magnet") or cw.get("stream_url") or cw.get("hash"):
            cand = {
                "url": cw.get("stream_url") or cw.get("magnet"),
                "magnet": cw.get("magnet"),
                "hash": cw.get("hash"),
                "file_index": cw.get("file_index"),
                "stream_title": cw.get("stream_title") or cw.get("title"),
                "is_http": bool(cw.get("stream_url") and not str(cw.get("stream_url")).startswith("magnet:")),
            }
        if cand and not cand.get("is_http"):
            info_hash = cand.get("hash")
            cached_files = get_torrent_files(info_hash) if info_hash else []
            if cached_files and season is not None and episode is not None:
                from . import api
                ep_idx = api.find_matching_file_index(cached_files, season=season, episode=episode, strict=True)
                if ep_idx is not None:
                    cand_copy = dict(cand)
                    cand_copy["file_index"] = ep_idx
                    cand_copy["fileIdx"] = ep_idx
                    if ep_idx < len(cached_files):
                        cand_copy["filename"] = cached_files[ep_idx]["path"]
                    return cand_copy
            elif _is_stream_valid_for_ep(cand):
                cand_copy = dict(cand)
                cand_copy["file_index"] = None
                cand_copy["fileIdx"] = None
                return cand_copy
        elif cand and _is_stream_valid_for_ep(cand):
            if season is not None and cw.get("season") is not None and str(cw.get("season")) != str(season):
                return None
            if episode is not None and cw.get("episode") is not None and str(cw.get("episode")) != str(episode):
                return None
            return cand
    return None


# --- Progress ---

_progress_buffer = {}
_progress_last_flush = 0
_PROGRESS_FLUSH_INTERVAL = 10  # seconds

def save_progress(key, position):
    """Buffer progress in memory, flush to disk at most every 10 seconds."""
    global _progress_last_flush
    should_flush = False
    with _db_lock:
        _progress_buffer[key] = position
        while len(_progress_buffer) > 1000:
            _progress_buffer.pop(next(iter(_progress_buffer)), None)
        now = time.time()
        if now - _progress_last_flush >= _PROGRESS_FLUSH_INTERVAL:
            _progress_last_flush = now
            should_flush = True
    if should_flush:
        flush_progress()

def flush_progress():
    """Write all buffered progress to disk immediately."""
    global _progress_last_flush
    with _db_lock:
        if not _progress_buffer:
            return
        db = _read_db()
        progress = db.setdefault("progress", {})
        progress.update(_progress_buffer)
        if _write_db(db):
            _progress_buffer.clear()
            _progress_last_flush = time.time()

def get_progress(key):
    # Check in-memory buffer first (most recent), then disk
    with _db_lock:
        if key in _progress_buffer:
            return _progress_buffer[key]
        return _read_db().get("progress", {}).get(key, 0)


# --- Addons ---

def get_addons():
    return _read_db().get("addons", [])

def add_addon(addon, sync_to_remote=True):
    # Ensure mandatory fields are initialized conforming to Stremio spec
    if not isinstance(addon.get("catalogs"), list):
        addon["catalogs"] = []
    if not isinstance(addon.get("resources"), list) or not addon["resources"]:
        addon["resources"] = ["catalog", "meta"] if addon["catalogs"] else ["stream"]
    raw_types = addon.get("types")
    if not isinstance(raw_types, list) or not raw_types:
        found_types = set()
        for cat in addon.get("catalogs", []):
            if isinstance(cat, dict) and cat.get("type"):
                found_types.add(str(cat["type"]))
        if found_types:
            addon["types"] = sorted(list(found_types))
        elif any((isinstance(r, str) and r == "stream") or (isinstance(r, dict) and r.get("name") == "stream") for r in addon.get("resources", [])):
            addon["types"] = ["movie", "series", "anime", "other"]
        else:
            addon["types"] = ["movie", "series"]

    with _db_lock:
        db = _read_db()
        addons = db.setdefault("addons", [])
        # Remove existing addon with same ID or manifest_url. A missing id or
        # URL matches nothing: None == None would drop every addon lacking one.
        new_id, new_url = addon.get("id"), addon.get("manifest_url")
        addons = [a for a in addons
                  if not ((new_id and a.get("id") == new_id) or (new_url and a.get("manifest_url") == new_url))]
        addons.append(addon)
        db["addons"] = addons
        # If this default addon was previously removed, unmark it
        settings = db.setdefault("settings", {})
        removed_defaults = settings.get("removed_default_addons", [])
        if addon.get("id") in removed_defaults:
            settings["removed_default_addons"] = [x for x in removed_defaults if x != addon.get("id")]
        # Also remove from user removed tracking
        user_removed_ids = set(settings.get("removed_addon_ids", []))
        user_removed_urls = set(settings.get("removed_addon_urls", []))
        if addon.get("id"):
            user_removed_ids.discard(addon.get("id"))
        if addon.get("manifest_url"):
            user_removed_urls.discard(addon.get("manifest_url"))
        settings["removed_addon_ids"] = list(user_removed_ids)
        settings["removed_addon_urls"] = list(user_removed_urls)
        _write_db(db)
    clear_all_cached_streams()
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass
    if sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_addon_sync_enabled():
                stremio_sync.sync_addons_in_background()
        except Exception:
            pass

def update_addon_catalogs(manifest_url, catalogs):
    """Update an addon's catalogs list if it was empty or missing."""
    if not manifest_url or not catalogs:
        return False
    with _db_lock:
        db = _read_db()
        updated = False
        for a in db.get("addons", []):
            if a.get("manifest_url") == manifest_url:
                if not a.get("catalogs"):
                    a["catalogs"] = list(catalogs)
                    updated = True
                break
        if updated:
            _write_db(db)
            return True
    return False

def remove_addon(addon_id=None, manifest_url=None, sync_to_remote=True):
    if not addon_id and not manifest_url:
        return
    with _db_lock:
        db = _read_db()
        addons = db.get("addons", [])
        to_remove = []
        for a in addons:
            match_id = addon_id and str(a.get("id")) == str(addon_id)
            match_url = manifest_url and a.get("manifest_url") == manifest_url
            if match_id or match_url:
                to_remove.append(a)
        
        removed_ids = {a.get("id") for a in to_remove if a.get("id")}
        removed_urls = {a.get("manifest_url") for a in to_remove if a.get("manifest_url")}
        if addon_id:
            removed_ids.add(addon_id)
        if manifest_url:
            removed_urls.add(manifest_url)
            
        db["addons"] = [a for a in addons if a.get("id") not in removed_ids and a.get("manifest_url") not in removed_urls]
        
        # Track removed default addons so they aren't resurrected on startup
        settings = db.setdefault("settings", {})
        removed_defaults = set(settings.get("removed_default_addons", []))
        for default_addon in DEFAULT_ADDONS:
            if default_addon.get("id") in removed_ids:
                removed_defaults.add(default_addon.get("id"))
        settings["removed_default_addons"] = list(removed_defaults)

        # Track user removed addons so remote sync doesn't resurrect them
        # (keep removal order so trimming evicts the oldest tombstone)
        user_removed_ids = [str(v) for v in settings.get("removed_addon_ids", []) if v]
        user_removed_urls = [str(v) for v in settings.get("removed_addon_urls", []) if v]
        for rid in removed_ids:
            rid = str(rid)
            if rid not in user_removed_ids:
                user_removed_ids.append(rid)
        for rurl in removed_urls:
            rurl = str(rurl)
            if rurl not in user_removed_urls:
                user_removed_urls.append(rurl)
        settings["removed_addon_ids"] = user_removed_ids[-200:]
        settings["removed_addon_urls"] = user_removed_urls[-200:]
        
        _write_db(db)
    
    for m_url in removed_urls:
        clear_cached_catalog_for_url(m_url)
    clear_all_cached_streams()
    
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass

    if sync_to_remote and not _is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_addon_sync_enabled():
                stremio_sync.sync_addons_in_background()
        except Exception:
            pass

def clear_cached_catalog_for_url(manifest_url):
    if not manifest_url:
        return
    try:
        with _MEM_CATALOG_LOCK:
            keys_to_del = [k for k in _MEM_CATALOG_CACHE if manifest_url in str(k)]
            for k in keys_to_del:
                _MEM_CATALOG_CACHE.pop(k, None)
    except Exception:
        pass
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            # '_' is common in URLs and is a LIKE wildcard: escape it so only
            # this addon's rows go.
            cursor.execute("DELETE FROM catalog_cache WHERE cache_key LIKE ? ESCAPE '\\'",
                           (f"%{_escape_like(manifest_url)}%",))
            conn.commit()
    except Exception as e:
        print(f"Error clearing catalog cache for {manifest_url}: {e}")

def clear_title_cached_streams(item_ids):
    """Drop the cached stream lists of a title, all its episodes
    ("<id>:movie...", "<id>:S1:E2..."). Reload uses it, so a stream a plugin
    has since relabelled (NetMirror's English "Gajab Raat" file listed as
    Hindi) does not come back from the cache. The remembered working stream
    and Continue Watching's stream are kept: the last one that played."""
    ids = [str(x) for x in (item_ids if isinstance(item_ids, (list, tuple, set)) else [item_ids]) if x]
    if not ids:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            for mid in ids:
                prefix = mid + ":"
                cursor.execute(
                    "DELETE FROM stream_cache WHERE substr(cache_key, 1, ?) = ?",
                    (len(prefix), prefix),
                )
            conn.commit()
    except Exception as e:
        print(f"Error clearing cached streams for {ids}: {e}")


def clear_all_cached_streams():
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM stream_cache")
            conn.commit()
    except Exception as e:
        print(f"Error clearing all cached streams: {e}")


def clear_all_cached_streams_async():
    """Clear stream rows without blocking the GTK thread on SQLite I/O."""
    global _stream_cache_clear_pending
    if _is_testing() or threading.current_thread() is not threading.main_thread():
        clear_all_cached_streams()
        return

    with _stream_cache_clear_pending_lock:
        _stream_cache_clear_pending += 1

    def _clear():
        global _stream_cache_clear_pending
        try:
            clear_all_cached_streams()
        finally:
            with _stream_cache_clear_pending_lock:
                _stream_cache_clear_pending = max(0, _stream_cache_clear_pending - 1)

    worker = threading.Thread(target=_clear, daemon=True, name="StreamCacheClear")
    try:
        worker.start()
    except Exception as e:
        with _stream_cache_clear_pending_lock:
            _stream_cache_clear_pending = max(0, _stream_cache_clear_pending - 1)
        logging.warning(f"Could not start stream cache cleanup worker: {e}")

clear_cached_streams = clear_all_cached_streams_async

def set_addon_enabled(addon_id, enabled, manifest_url=None):
    target_url = manifest_url
    with _db_lock:
        db = _read_db()
        for a in db.get("addons", []):
            if (addon_id and a.get("id") == addon_id) or (target_url and a.get("manifest_url") == target_url):
                a["enabled"] = bool(enabled)
                target_url = a.get("manifest_url") or target_url
                break
        _write_db(db)
    clear_all_cached_streams()
    if target_url:
        clear_cached_catalog_for_url(target_url)
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass

def set_addon_catalogs_enabled(addon_id, enabled, manifest_url=None):
    target_url = manifest_url
    with _db_lock:
        db = _read_db()
        for a in db.get("addons", []):
            if (addon_id and a.get("id") == addon_id) or (target_url and a.get("manifest_url") == target_url):
                a["catalogs_enabled"] = bool(enabled)
                target_url = a.get("manifest_url") or target_url
                break
        _write_db(db)
    if target_url:
        clear_cached_catalog_for_url(target_url)
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass

def set_addon_streams_enabled(addon_id, enabled, manifest_url=None):
    with _db_lock:
        db = _read_db()
        for a in db.get("addons", []):
            if (addon_id and a.get("id") == addon_id) or (manifest_url and a.get("manifest_url") == manifest_url):
                a["streams_enabled"] = bool(enabled)
                break
        _write_db(db)
    clear_all_cached_streams()

def is_addon_catalogs_enabled(addon):
    if not addon or not addon.get("enabled", True):
        return False
    return bool(addon.get("catalogs_enabled", True))

def is_addon_streams_enabled(addon):
    if not addon or not addon.get("enabled", True):
        return False
    return bool(addon.get("streams_enabled", True))

# --- Nuvio Plugins ---

def get_plugin_repositories():
    return list(_read_db().get("plugin_repositories", []))

def save_plugin_repository(repo):
    if not isinstance(repo, dict) or not repo.get("manifest_url"):
        return
    with _db_lock:
        db = _read_db()
        repos = db.setdefault("plugin_repositories", [])
        manifest_url = repo.get("manifest_url")
        repos = [r for r in repos if r.get("manifest_url") != manifest_url]
        repos.append(dict(repo))
        db["plugin_repositories"] = repos
        _write_db(db)

def remove_plugin_repository(manifest_url):
    if not manifest_url:
        return
    with _db_lock:
        db = _read_db()
        repos = db.setdefault("plugin_repositories", [])
        db["plugin_repositories"] = [r for r in repos if r.get("manifest_url") != manifest_url]
        scrapers = db.setdefault("plugin_scrapers", [])
        db["plugin_scrapers"] = [s for s in scrapers if s.get("repository_url") != manifest_url]
        _write_db(db)
    clear_all_cached_streams()

def get_plugin_scrapers():
    return list(_read_db().get("plugin_scrapers", []))

def save_plugin_scrapers(scrapers, replace_for_repo=None):
    if not isinstance(scrapers, list):
        return
    with _db_lock:
        db = _read_db()
        existing = db.setdefault("plugin_scrapers", [])
        if replace_for_repo:
            existing = [s for s in existing if s.get("repository_url") != replace_for_repo]
        existing_ids = {s.get("id") for s in scrapers if s.get("id")}
        existing = [s for s in existing if s.get("id") not in existing_ids]
        existing.extend(scrapers)
        db["plugin_scrapers"] = existing
        _write_db(db)
    clear_all_cached_streams()

def toggle_plugin_scraper(scraper_id, enabled):
    if not scraper_id:
        return
    with _db_lock:
        db = _read_db()
        for s in db.setdefault("plugin_scrapers", []):
            if s.get("id") == scraper_id:
                s["enabled"] = bool(enabled)
                break
        _write_db(db)
    clear_all_cached_streams_async()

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

    # Migration: Purge temporary scraper poster URLs from canonical IMDb metadata
    try:
        cur = _cache_conn.cursor()
        cur.execute("SELECT val FROM cache_meta WHERE key = 'clean_scraper_posters_v2'")
        if not cur.fetchone():
            cur.execute("SELECT id, data FROM metadata_cache WHERE (id LIKE 'tt%' OR id LIKE 'tmdb:%') AND (data LIKE '%moviesmod.%' OR data LIKE '%bollyflix.%' OR data LIKE '%bflixcdn.%' OR data LIKE '%1cinevood.%' OR data LIKE '%cinedoze.%' OR data LIKE '%dudefilms.%' OR data LIKE '%zinkmovies.%' OR data LIKE '%hdhub4u.%' OR data LIKE '%vegamovies.%' OR data LIKE '%movies4u.%' OR data LIKE '%wp-content/uploads%')")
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

_genre_listeners = []
_genre_listeners_lock = threading.Lock()

def register_genre_listener(callback):
    """Register a callback to be notified when new genres are added to the database."""
    with _genre_listeners_lock:
        if callback not in _genre_listeners:
            _genre_listeners.append(callback)

def unregister_genre_listener(callback):
    """Unregister a genre update callback."""
    with _genre_listeners_lock:
        if callback in _genre_listeners:
            _genre_listeners.remove(callback)

def _notify_genre_listeners():
    with _genre_listeners_lock:
        callbacks = list(_genre_listeners)
    for cb in callbacks:
        try:
            cb()
        except Exception as e:
            print(f"Error in genre listener callback: {e}")

def extract_clean_year(val_or_dict):
    """
    Extract a canonical 4-digit year string (e.g. '2019') from a string, integer,
    or item dictionary checking 'year', 'releaseInfo', and 'released'.
    """
    if not val_or_dict:
        return ""
    if isinstance(val_or_dict, dict):
        y = str(val_or_dict.get("year") or "").strip()
        if not y or not any(c.isdigit() for c in y):
            y = str(val_or_dict.get("releaseInfo") or "").strip()
        if not y or not any(c.isdigit() for c in y):
            y = str(val_or_dict.get("released") or "").strip()
    else:
        y = str(val_or_dict).strip()

    if not y:
        return ""
    import re
    m = re.search(r'\b(19\d\d|20\d\d)\b', y)
    if m:
        return m.group(1)
    if len(y) >= 4 and y[:4].isdigit():
        return y[:4]
    return ""

def record_tmdb_language_fix(kind, tmdb_id, wrong_code, right_code, item_ids=()):
    """Remember a title's real original language (TMDB listed it as
    wrong_code) and drop the wrong language tag from item_genres, so
    language filters stop listing it."""
    if not tmdb_id or not right_code:
        return
    key = f"{'tv' if kind == 'tv' else 'movie'}:{tmdb_id}"
    wrong_name = LANGUAGE_CODE_MAP.get(str(wrong_code or "").lower())
    ids = [f"tmdb:{tmdb_id}", *[str(i) for i in item_ids if i]]
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            row = conn.execute("SELECT language FROM tmdb_language_fix WHERE tmdb_key = ?", (key,)).fetchone()
            if row and row[0] == right_code:
                return
            conn.execute(
                "INSERT OR REPLACE INTO tmdb_language_fix (tmdb_key, language, updated_at) VALUES (?, ?, ?)",
                (key, str(right_code), time.time()))
            if wrong_name:
                conn.executemany(
                    "DELETE FROM item_genres WHERE item_id = ? AND lower(genre) = lower(?)",
                    [(i, wrong_name) for i in ids])
            conn.commit()
    except Exception as e:
        logging.debug(f"record_tmdb_language_fix failed: {e}")


def get_tmdb_language_fixes(keys):
    """{"tv:<id>": code} for those of keys with a recorded fix."""
    keys = [str(k) for k in keys or () if k]
    if not keys:
        return {}
    out = {}
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = "SELECT tmdb_key, language FROM tmdb_language_fix WHERE tmdb_key IN (%s)" % ",".join("?" * len(chunk))
                out.update({k: v for k, v in conn.execute(q, chunk).fetchall() if v})
    except Exception as e:
        logging.debug(f"get_tmdb_language_fixes failed: {e}")
    return out


def get_cached_metadata(item_id, media_type=None):
    if not item_id:
        return None
    if isinstance(item_id, (list, tuple, set)):
        for single_id in item_id:
            res = get_cached_metadata(single_id, media_type)
            if res:
                return res
        return None
    try:
        with _cache_reader() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT data FROM metadata_cache WHERE id = ?", (str(item_id),))
            row = cursor.fetchone()
            if row and row[0]:
                data = json.loads(row[0])
                if str(item_id).startswith("ctmdb."):
                    if not data.get("videos") or len(data.get("videos", [])) == 0 or str(data.get("title", "")).lower() == "media item":
                        return None
                # Sanitize legacy misclassified 'A' certification for kids/animation/family items
                if data.get("certification") == "A":
                    genres = data.get("genres") or data.get("genre") or []
                    if isinstance(genres, str):
                        glist = [g.strip().lower() for g in genres.split(",")]
                    else:
                        glist = [str(g).strip().lower() for g in genres]
                    if any(g in ("animation", "family", "kids", "children") for g in glist):
                        data["certification"] = ""
                return data
    except Exception as e:
        print(f"Error reading metadata cache: {e}")
    return None


def get_metadata_needing_hydration(limit=150, min_age_days=7):
    """Find cached IMDb records with missing core/provider fields due for retry."""
    now = time.time()
    cutoff = now - max(0, int(min_age_days)) * 24 * 3600
    pending = []
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            rows = conn.execute(
                "SELECT id, media_type, data FROM metadata_cache "
                "WHERE id LIKE 'tt%' AND data IS NOT NULL AND data != '' "
                "ORDER BY updated_at ASC"
            ).fetchall()
            catalog_rows = conn.execute(
                "SELECT data FROM catalog_cache WHERE data IS NOT NULL AND data != '' "
                "ORDER BY updated_at ASC"
            ).fetchall()
        for item_id, media_type, raw in rows:
            try:
                meta = json.loads(raw)
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            basics_missing = not (
                (meta.get("title") or meta.get("name"))
                and meta.get("genres")
                and meta.get("year")
                and (meta.get("description") or meta.get("overview"))
                and (meta.get("medium_cover_image") or meta.get("poster"))
                and meta.get("language")
            )
            needs_tv_network = str(media_type or "movie").lower() in ("series", "anime", "tv", "tvshow")
            providers_missing = needs_tv_network and not meta.get("networks")
            stale_basics = basics_missing and float(meta.get("metadata_checked_at") or 0) < cutoff
            stale_providers = providers_missing and float(meta.get("networks_checked_at") or 0) < cutoff
            if stale_basics or stale_providers:
                pending.append((str(item_id), str(media_type or "movie")))
                if len(pending) >= max(1, int(limit)):
                    break
        pending_ids = {item_id for item_id, _ in pending}
        for (raw,) in catalog_rows:
            try:
                items = json.loads(raw)
            except Exception:
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("imdb_id") or item.get("id") or "").strip()
                if not item_id.startswith("tt") or item_id in pending_ids:
                    continue
                basics_missing = not (
                    (item.get("title") or item.get("name"))
                    and item.get("genres")
                    and item.get("year")
                    and (item.get("description") or item.get("overview"))
                    and (item.get("medium_cover_image") or item.get("poster"))
                    and item.get("language")
                )
                needs_tv_network = str(item.get("type") or "movie").lower() in ("series", "anime", "tv", "tvshow")
                providers_missing = needs_tv_network and not item.get("networks")
                if basics_missing or providers_missing:
                    pending.append((item_id, str(item.get("type") or "movie")))
                    pending_ids.add(item_id)
                    if len(pending) >= max(1, int(limit)):
                        return pending
    except Exception as e:
        print(f"Error locating incomplete metadata: {e}")
    return pending

ITEM_RATING_CACHE_HOURS = 168


def get_cached_item_ratings(keys, max_age_hours=ITEM_RATING_CACHE_HOURS):
    """Age ratings saved by save_item_ratings, as {rating_key: dict}."""
    keys = [str(k) for k in (keys or []) if k]
    if not keys:
        return {}
    found = {}
    oldest = time.time() - max_age_hours * 3600
    try:
        with _cache_reader() as conn:
            cursor = conn.cursor()
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                cursor.execute(
                    f"SELECT rating_key, data, updated_at FROM item_ratings WHERE rating_key IN ({placeholders})",
                    chunk)
                for key, data, updated_at in cursor.fetchall():
                    if not data or (updated_at or 0) < oldest:
                        continue
                    try:
                        val = json.loads(data)
                    except Exception:
                        continue
                    if isinstance(val, dict):
                        found[key] = val
    except Exception:
        pass
    return found


def save_item_ratings(ratings):
    """Save {rating_key: dict} age ratings (see get_cached_item_ratings)."""
    if not ratings:
        return
    now = time.time()
    rows = [(str(k), json.dumps(v), now) for k, v in ratings.items() if k and isinstance(v, dict)]
    if not rows:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            conn.executemany(
                "INSERT OR REPLACE INTO item_ratings (rating_key, data, updated_at) VALUES (?, ?, ?)", rows)
            conn.commit()
    except Exception:
        pass


def hydrate_items_from_metadata(items, media_type=None):
    """
    Fast batch-hydrate catalog items in-place using SQLite metadata_cache and item_genres.
    Takes a list of item dicts and enriches any items missing genres/year/title/cover/desc/lang.
    Returns the number of items that were updated.
    """
    if not items or not isinstance(items, list):
        return 0

    to_hydrate = []
    id_to_items = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        iid = it.get("id") or it.get("imdb_id")
        if not iid:
            continue
        # Ensure clean year is extracted from releaseInfo / released
        clean_yr = extract_clean_year(it)
        if clean_yr and not it.get("year"):
            it["year"] = clean_yr

        has_genres = bool(it.get("genres"))
        has_year = bool(it.get("year"))
        has_desc = bool(it.get("description") or it.get("overview"))
        has_cover = bool(it.get("medium_cover_image") or it.get("poster"))
        has_title = bool(it.get("title") and it.get("title") != "Unknown")
        has_lang = bool(it.get("language"))
        has_cert = bool(it.get("certification") or it.get("contentRating") or it.get("rating"))

        if not (has_genres and has_year and has_desc and has_cover and has_title and has_lang and (not is_kids_safe_mode() or has_cert)):
            candidates = [str(iid)]
            if it.get("imdb_id") and str(it["imdb_id"]) not in candidates:
                candidates.append(str(it["imdb_id"]))
            for aid in (it.get("alias_ids") or []):
                if aid and str(aid) not in candidates:
                    candidates.append(str(aid))
            for cid in candidates:
                id_to_items.setdefault(cid, []).append(it)
            to_hydrate.append(it)

    if not id_to_items:
        return 0

    updated_items = set()

    try:
        with _cache_reader() as conn:
            cursor = conn.cursor()
            all_ids = list(id_to_items.keys())

            # 1. Batch query metadata_cache in chunks of 500
            for i in range(0, len(all_ids), 500):
                chunk = all_ids[i:i+500]
                placeholders = ",".join("?" for _ in chunk)
                cursor.execute(f"SELECT id, data FROM metadata_cache WHERE id IN ({placeholders})", chunk)
                for row_id, data_str in cursor.fetchall():
                    if not data_str:
                        continue
                    try:
                        meta = json.loads(data_str)
                    except Exception:
                        continue
                    if not isinstance(meta, dict):
                        continue

                    target_items = id_to_items.get(str(row_id), [])
                    for it in target_items:
                        it_updated = False
                        if (not it.get("title") or it.get("title") == "Unknown") and (meta.get("title") or meta.get("name")):
                            t = meta.get("title") or meta.get("name")
                            if t and t != "Unknown":
                                it["title"] = t
                                it_updated = True
                        if not it.get("medium_cover_image") and not it.get("poster"):
                            cov = meta.get("medium_cover_image") or meta.get("poster")
                            if cov:
                                if is_scraper_image_url(cov) and str(it.get("id", "")).startswith("tt"):
                                    cov = f"https://images.metahub.space/poster/medium/{it['id']}/img"
                                it["medium_cover_image"] = cov
                                it["poster"] = cov
                                it_updated = True
                        if not it.get("genres") and meta.get("genres"):
                            it["genres"] = list(meta["genres"])
                            it_updated = True
                        c_yr = extract_clean_year(meta) or meta.get("year")
                        if not it.get("year") and c_yr:
                            it["year"] = str(c_yr)
                            it_updated = True
                        desc = meta.get("description") or meta.get("overview")
                        if not it.get("description") and desc:
                            it["description"] = desc
                            it_updated = True
                        if not it.get("imdbRating") and meta.get("imdbRating"):
                            it["imdbRating"] = str(meta["imdbRating"])
                            it_updated = True
                        if not it.get("runtime") and meta.get("runtime"):
                            it["runtime"] = str(meta["runtime"])
                            it_updated = True
                        meta_lang = meta.get("language") or meta.get("original_language")
                        if meta_lang:
                            norm_lang = normalize_imdb_genre(str(meta_lang))
                            if norm_lang:
                                if not it.get("language"):
                                    it["language"] = norm_lang
                                    it_updated = True
                        if not it.get("country") and meta.get("country"):
                            it["country"] = meta["country"]
                            it_updated = True
                        if not it.get("background") and meta.get("background"):
                            it["background"] = meta["background"]
                            it_updated = True
                        if not it.get("cast") and meta.get("cast"):
                            it["cast"] = list(meta["cast"])
                        for field in ("networks", "production_companies"):
                            if not it.get(field) and meta.get(field):
                                it[field] = list(meta[field])
                                it_updated = True
                        if not it.get("videos") and meta.get("videos"):
                            it["videos"] = meta["videos"]
                            it_updated = True
                        cert = meta.get("certification") or meta.get("contentRating") or meta.get("rating") or meta.get("mpaa") or meta.get("ageRating")
                        if cert == "A":
                            genres = it.get("genres") or meta.get("genres") or it.get("genre") or meta.get("genre") or []
                            if isinstance(genres, str):
                                glist = [g.strip().lower() for g in genres.split(",")]
                            else:
                                glist = [str(g).strip().lower() for g in genres]
                            if any(g in ("animation", "family", "kids", "children") for g in glist):
                                cert = ""
                        if cert and not it.get("certification"):
                            it["certification"] = cert
                            it_updated = True
                        if meta.get("contentRating") and not it.get("contentRating"):
                            it["contentRating"] = meta["contentRating"]
                            it_updated = True
                        if meta.get("adult") or meta.get("isAdult"):
                            it["adult"] = True
                            it_updated = True
                        if it_updated:
                            updated_items.add(id(it))

            # 2. For items still missing genres, year, or language, check item_genres table
            still_need_genres = [it for it in to_hydrate if not it.get("genres") or not it.get("year") or not it.get("language")]
            if still_need_genres:
                need_ids = []
                need_map = {}
                for it in still_need_genres:
                    iid = str(it.get("id") or it.get("imdb_id") or "")
                    if iid:
                        need_ids.append(iid)
                        need_map.setdefault(iid, []).append(it)
                if need_ids:
                    for i in range(0, len(need_ids), 500):
                        chunk = need_ids[i:i+500]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor.execute(f"SELECT item_id, genre, year FROM item_genres WHERE item_id IN ({placeholders})", chunk)
                        for row_iid, genre_val, yr_val in cursor.fetchall():
                            for it in need_map.get(str(row_iid), []):
                                if genre_val and genre_val.strip():
                                    g_clean = genre_val.strip()
                                    if is_language_genre(g_clean):
                                        if not it.get("language"):
                                            it["language"] = g_clean
                                            updated_items.add(id(it))
                                    else:
                                        if "genres" not in it or not it["genres"]:
                                            it["genres"] = [g_clean]
                                            updated_items.add(id(it))
                                        elif g_clean not in it["genres"]:
                                            it["genres"].append(g_clean)
                                            updated_items.add(id(it))
                                if yr_val and yr_val.strip() and not it.get("year"):
                                    it["year"] = yr_val.strip()
                                    updated_items.add(id(it))

            # 3. For items still missing country, check item_countries table
            still_need_country = [it for it in to_hydrate if not it.get("country")]
            if still_need_country:
                c_need_ids = []
                c_need_map = {}
                for it in still_need_country:
                    iid = str(it.get("id") or it.get("imdb_id") or "")
                    if iid:
                        c_need_ids.append(iid)
                        c_need_map.setdefault(iid, []).append(it)
                if c_need_ids:
                    for i in range(0, len(c_need_ids), 500):
                        chunk = c_need_ids[i:i+500]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor.execute(f"SELECT item_id, country FROM item_countries WHERE item_id IN ({placeholders})", chunk)
                        for row_iid, c_val in cursor.fetchall():
                            for it in c_need_map.get(str(row_iid), []):
                                if c_val and not it.get("country"):
                                    it["country"] = c_val.strip()
                                    updated_items.add(id(it))

            # 4. Cross-inferences between India country and Hindi language
            for it in to_hydrate:
                if not it.get("language") and it.get("country") and "india" in str(it.get("country", "")).lower():
                    it["language"] = "Hindi"
                    updated_items.add(id(it))
                if not it.get("country") and it.get("language") == "Hindi":
                    it["country"] = "India"
                    updated_items.add(id(it))

    except Exception as e:
        print(f"Error in hydrate_items_from_metadata: {e}")

    return len(updated_items)

def save_cached_metadata(item_id, media_type, details=None):
    if not item_id:
        return
    if isinstance(media_type, dict) and details is None:
        details, media_type = media_type, media_type.get("type") or "movie"
    if not details:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            now = time.time()
            if isinstance(details, dict):
                # Keep richer existing fields for addon metadata, but treat
                # verified TMDB responses as authoritative to avoid carrying a
                # mismatched title/backdrop into the refreshed record.
                if str(details.get("metadata_source", "")).lower() != "tmdb":
                    try:
                        cursor.execute("SELECT data FROM metadata_cache WHERE id = ?", (str(item_id),))
                        row = cursor.fetchone()
                        if row and row[0]:
                            existing_meta = json.loads(row[0])
                            if isinstance(existing_meta, dict):
                                for k, v in existing_meta.items():
                                    if k not in details or not details[k]:
                                        details[k] = v
                    except Exception:
                        pass

                if details.get("name") and not details.get("title"):
                    details["title"] = details["name"]
                if details.get("title") and not details.get("name"):
                    details["name"] = details["title"]
                if details.get("poster") and not details.get("medium_cover_image"):
                    details["medium_cover_image"] = details["poster"]
                if details.get("medium_cover_image") and not details.get("poster"):
                    details["poster"] = details["medium_cover_image"]
                clean_yr = extract_clean_year(details)
                if clean_yr and not details.get("year"):
                    details["year"] = clean_yr
            data_json = json.dumps(details)
            cursor.execute(
                "INSERT OR REPLACE INTO metadata_cache (id, media_type, data, updated_at) VALUES (?, ?, ?, ?)",
                (str(item_id), str(media_type or "movie"), data_json, now)
            )
            imdb_id = details.get("imdb_id") if isinstance(details, dict) else None
            if imdb_id and str(imdb_id) != str(item_id):
                cursor.execute(
                    "INSERT OR REPLACE INTO metadata_cache (id, media_type, data, updated_at) VALUES (?, ?, ?, ?)",
                    (str(imdb_id), str(media_type or "movie"), data_json, now)
                )

            # Extract and store genres and year into item_genres table
            from .api import is_adult_item
            is_adult = is_adult_item(details) if details else False

            genres = _extract_metadata_genres(details, media_type)

            year_val = extract_clean_year(details)

            has_new = False
            if not is_adult:
                ids_to_index = [str(item_id)]
                if imdb_id and str(imdb_id) not in ids_to_index:
                    ids_to_index.append(str(imdb_id))
                for alias_id in details.get("alias_ids") or []:
                    if alias_id and str(alias_id) not in ids_to_index:
                        ids_to_index.append(str(alias_id))

                for iid in ids_to_index:
                    if genres:
                        for norm_g in genres:
                            cursor.execute(
                                """
                                INSERT INTO item_genres (item_id, media_type, genre, year)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(item_id, genre) DO UPDATE SET
                                    year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                                    media_type = excluded.media_type
                                """,
                                (iid, str(media_type or "movie"), norm_g, year_val)
                            )
                            if cursor.rowcount > 0:
                                has_new = True
                        # Remove empty genre placeholder if real genres now exist
                        cursor.execute("DELETE FROM item_genres WHERE item_id = ? AND genre = ''", (iid,))

                    item_lang = details.get("language")
                    if item_lang:
                        for l_sub in str(item_lang).split(","):
                            l_sub = l_sub.strip()
                            if l_sub and l_sub.lower() != "english":
                                norm_lang = normalize_imdb_genre(l_sub, media_type=media_type)
                                if norm_lang:
                                    cursor.execute(
                                        """
                                        INSERT INTO item_genres (item_id, media_type, genre, year)
                                        VALUES (?, ?, ?, ?)
                                        ON CONFLICT(item_id, genre) DO UPDATE SET
                                            year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                                            media_type = excluded.media_type
                                        """,
                                        (iid, str(media_type or "movie"), norm_lang, year_val)
                                    )
                                    if cursor.rowcount > 0:
                                        has_new = True

                    countries = _extract_metadata_countries(details)
                    if countries:
                        for norm_c in countries:
                            cursor.execute(
                                """
                                INSERT INTO item_countries (item_id, media_type, country, year)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(item_id, country) DO UPDATE SET
                                    year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_countries.year END,
                                    media_type = excluded.media_type
                                """,
                                (iid, str(media_type or "movie"), norm_c, year_val)
                            )
                            if cursor.rowcount > 0:
                                has_new = True

                    if not genres and year_val:
                        cursor.execute(
                            """
                            INSERT INTO item_genres (item_id, media_type, genre, year)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(item_id, genre) DO UPDATE SET
                                year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                                media_type = excluded.media_type
                            """,
                            (iid, str(media_type or "movie"), "", year_val)
                        )
                        if cursor.rowcount > 0:
                            has_new = True

            # Update matching items inside in-memory catalog cache (_MEM_CATALOG_CACHE)
            try:
                with _MEM_CATALOG_LOCK:
                    for _ckey, (c_items, _ctime) in _MEM_CATALOG_CACHE.items():
                        if isinstance(c_items, list):
                            for cit in c_items:
                                if isinstance(cit, dict):
                                    cit_id = cit.get("id") or cit.get("imdb_id")
                                    if cit_id and str(cit_id) == str(item_id):
                                        if genres and not cit.get("genres"):
                                            cit["genres"] = list(genres)
                                        if year_val and not cit.get("year"):
                                            cit["year"] = str(year_val)
                                        if details.get("title") and (not cit.get("title") or cit.get("title") == "Unknown"):
                                            cit["title"] = details["title"]
                                        if (details.get("medium_cover_image") or details.get("poster")) and not cit.get("medium_cover_image"):
                                            cov = details.get("medium_cover_image") or details.get("poster")
                                            cit["medium_cover_image"] = cov
                                            cit["poster"] = cov
                                        if (details.get("description") or details.get("overview")) and not cit.get("description"):
                                            cit["description"] = details.get("description") or details.get("overview")
                                        if details.get("language") and not cit.get("language"):
                                            cit["language"] = details["language"]
                                        if details.get("country") and not cit.get("country"):
                                            cit["country"] = details["country"]
            except Exception:
                pass


            conn.commit()
            if has_new:
                invalidate_dropdown_caches()
                _notify_genre_listeners()
    except Exception as e:
        print(f"Error saving metadata cache: {e}")

TMDB_MOVIE_GENRES = [
    "Action", "Adventure", "Animation", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Fantasy", "History",
    "Horror", "Music", "Mystery", "Romance", "Science Fiction",
    "TV Movie", "Thriller", "War", "Western"
]

TMDB_SERIES_GENRES = [
    "Action & Adventure", "Animation", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Kids", "Mystery",
    "News", "Reality", "Sci-Fi & Fantasy", "Soap", "Talk",
    "War & Politics", "Western"
]

DEFAULT_MOVIE_GENRES = TMDB_MOVIE_GENRES
DEFAULT_SERIES_GENRES = TMDB_SERIES_GENRES
IMDB_MOVIE_GENRES = TMDB_MOVIE_GENRES
IMDB_SERIES_GENRES = TMDB_SERIES_GENRES

DEFAULT_ANIME_GENRES = [
    "Action", "Adventure", "Cars", "Comedy", "Dementia", "Demons", "Drama",
    "Fantasy", "Game", "Harem", "Historical", "Horror", "Josei", "Kids",
    "Magic", "Martial Arts", "Mecha", "Military", "Music", "Mystery",
    "Parody", "Police", "Psychological", "Romance", "Samurai", "School",
    "Sci-Fi", "Seinen", "Shoujo", "Shounen", "Slice of Life", "Space",
    "Sports", "Super Power", "Supernatural", "Thriller", "Vampire"
]

IMDB_ALL_GENRES = sorted(
    list(set(TMDB_MOVIE_GENRES) | set(TMDB_SERIES_GENRES)),
    key=lambda s: s.lower()
)

GENRE_ALIASES = {
    "science fiction": "Science Fiction",
    "sci fi": "Science Fiction",
    "sci-fi": "Science Fiction",
    "scifi": "Science Fiction",
    "talk show": "Talk",
    "talk-show": "Talk",
    "talk": "Talk",
    "game show": "Game-Show",
    "game-show": "Game-Show",
    "reality tv": "Reality",
    "reality-tv": "Reality",
    "reality": "Reality",
    "film noir": "Film-Noir",
    "film-noir": "Film-Noir",
    "action and adventure": "Action & Adventure",
    "action & adventure": "Action & Adventure",
    "sci-fi and fantasy": "Sci-Fi & Fantasy",
    "sci-fi & fantasy": "Sci-Fi & Fantasy",
    "war and politics": "War & Politics",
    "war & politics": "War & Politics",
    "tv movie": "TV Movie",
    "tv-movie": "TV Movie",
    "musical": "Music",
}

POPULAR_LANGUAGE_GENRES = [
    "Hindi", "Tamil", "Telugu", "Malayalam", "Kannada", "Bengali", "Punjabi",
    "Marathi", "Gujarati", "Urdu",
    "Korean", "Japanese", "Chinese",
    "Spanish", "French", "German", "Italian", "Portuguese", "Russian",
    "Arabic", "Turkish", "Persian"
]

ALL_LANGUAGE_GENRES = [
    "Arabic", "Bengali", "Chinese", "Czech", "Danish", "Dutch", "English",
    "Finnish", "French", "German", "Greek", "Gujarati", "Hebrew", "Hindi",
    "Hungarian", "Indonesian", "Italian", "Japanese", "Kannada", "Korean",
    "Malayalam", "Marathi", "Norwegian", "Persian", "Polish", "Portuguese",
    "Punjabi", "Romanian", "Russian", "Spanish", "Swedish", "Tamil",
    "Telugu", "Thai", "Turkish", "Ukrainian", "Urdu", "Vietnamese"
]

LANGUAGE_CODE_MAP = {
    "hi": "Hindi", "hin": "Hindi",
    "ta": "Tamil", "tam": "Tamil",
    "te": "Telugu", "tel": "Telugu",
    "ml": "Malayalam", "mal": "Malayalam",
    "kn": "Kannada", "kan": "Kannada",
    "bn": "Bengali", "ben": "Bengali",
    "pa": "Punjabi", "pan": "Punjabi",
    "mr": "Marathi", "mar": "Marathi",
    "gu": "Gujarati", "guj": "Gujarati",
    "ur": "Urdu", "urd": "Urdu",
    "ko": "Korean", "kor": "Korean",
    "ja": "Japanese", "jpn": "Japanese",
    "zh": "Chinese", "zho": "Chinese", "chi": "Chinese",
    "es": "Spanish", "spa": "Spanish",
    "fr": "French", "fra": "French", "fre": "French",
    "de": "German", "deu": "German", "ger": "German",
    "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese",
    "ru": "Russian", "rus": "Russian",
    "ar": "Arabic", "ara": "Arabic",
    "tr": "Turkish", "tur": "Turkish",
    "fa": "Persian", "fas": "Persian", "per": "Persian",
    "th": "Thai", "tha": "Thai",
    "id": "Indonesian", "ind": "Indonesian",
    "vi": "Vietnamese", "vie": "Vietnamese",
    "pl": "Polish", "pol": "Polish",
    "nl": "Dutch", "nld": "Dutch", "dut": "Dutch",
    "sv": "Swedish", "swe": "Swedish",
    "da": "Danish", "dan": "Danish",
    "no": "Norwegian", "nor": "Norwegian",
    "fi": "Finnish", "fin": "Finnish",
    "el": "Greek", "ell": "Greek", "gre": "Greek",
    "he": "Hebrew", "heb": "Hebrew",
    "cs": "Czech", "ces": "Czech", "cze": "Czech",
    "hu": "Hungarian", "hun": "Hungarian",
    "ro": "Romanian", "ron": "Romanian", "rum": "Romanian",
    "uk": "Ukrainian", "ukr": "Ukrainian",
    "en": "English", "eng": "English"
}

LANGUAGE_NAME_TO_CODE = {
    v.lower(): k for k, v in LANGUAGE_CODE_MAP.items() if len(k) == 2
}

_LANGUAGE_GENRES_LOWER = frozenset(lg.lower() for lg in ALL_LANGUAGE_GENRES)


def is_language_genre(g):
    if not g or not isinstance(g, str):
        return False
    gl = g.strip().lower()
    return gl in LANGUAGE_CODE_MAP or gl in _LANGUAGE_GENRES_LOWER

def get_language_code(g):
    if not g or not isinstance(g, str):
        return None
    gl = g.strip().lower()
    if len(gl) == 2 and gl in LANGUAGE_CODE_MAP:
        return gl
    return LANGUAGE_NAME_TO_CODE.get(gl)

def normalize_imdb_genre(g, media_type=None):
    """
    Validate and normalize genre against canonical IMDb genres and canonical language genres.
    Returns canonical genre or language genre string, or None if invalid/non-canonical.
    """
    if not g or not isinstance(g, str):
        return None
    g = g.strip()
    if not g or len(g) > 30:
        return None
    gl = g.lower()

    from .api import ADULT_GENRES_TAGS, ADULT_KEYWORD_REGEX
    if gl in ADULT_GENRES_TAGS or ADULT_KEYWORD_REGEX.search(gl):
        return None

    if gl in GENRE_ALIASES:
        return GENRE_ALIASES[gl]

    # Check language codes / names (e.g. 'hi' -> 'Hindi', 'hindi' -> 'Hindi')
    if gl in LANGUAGE_CODE_MAP:
        return LANGUAGE_CODE_MAP[gl]
    for lg in ALL_LANGUAGE_GENRES:
        if lg.lower() == gl:
            return lg

    mt = (media_type or "").lower()
    if mt in ("series", "tvshow"):
        if gl in ("action", "adventure"):
            return "Action & Adventure"
        if gl in ("sci-fi", "science fiction", "fantasy", "scifi", "sci fi"):
            return "Sci-Fi & Fantasy"
        if gl in ("war", "politics"):
            return "War & Politics"
    elif mt == "movie":
        if gl in ("sci-fi", "scifi", "sci fi"):
            return "Science Fiction"
        if gl in ("musical",):
            return "Music"

    if mt == "anime":
        for ag in DEFAULT_ANIME_GENRES:
            if ag.lower() == gl:
                return ag
        for ig in IMDB_ALL_GENRES:
            if ig.lower() == gl:
                return ig
        return None

    target_list = IMDB_MOVIE_GENRES if mt == "movie" else (IMDB_SERIES_GENRES if mt in ("series", "tvshow") else IMDB_ALL_GENRES)
    for ig in target_list:
        if ig.lower() == gl:
            return ig

    for ig in IMDB_ALL_GENRES:
        if ig.lower() == gl:
            return ig

    return None

def _extract_metadata_genres(details, media_type=None):
    """Return canonical genre labels from common metadata and Stremio shapes."""
    if not isinstance(details, dict):
        return []
    from .tmdb_helper import TMDB_GENRES

    raw = details.get("genres") or details.get("genre") or details.get("genre_ids") or []
    values = raw if isinstance(raw, list) else [raw]
    genres = set()
    mt = (media_type or "").lower()
    for value in values:
        if isinstance(value, dict):
            value = value.get("name") or value.get("id")
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            gid = int(value)
            if gid == 10759:
                genres.add("Action & Adventure" if mt in ("series", "tvshow", "tv") else "Action")
            elif gid == 10765:
                genres.add("Sci-Fi & Fantasy" if mt in ("series", "tvshow", "tv") else "Science Fiction")
            elif gid == 10762:
                genres.add("Kids")
            elif gid == 10768:
                genres.add("War & Politics" if mt in ("series", "tvshow", "tv") else "War")
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            value = TMDB_GENRES.get(int(value))
        if not isinstance(value, str):
            continue
        for part in value.split(","):
            normalized = normalize_imdb_genre(part.strip(), media_type=media_type)
            if normalized:
                genres.add(normalized)

    # Extract language signals into canonical language genres
    lang_raw = []
    for k in ("language", "languages", "original_language", "spoken_languages"):
        v = details.get(k)
        if v:
            if isinstance(v, list):
                lang_raw.extend(v)
            else:
                lang_raw.append(v)
    for l_val in lang_raw:
        if isinstance(l_val, dict):
            l_val = l_val.get("english_name") or l_val.get("name") or l_val.get("iso_639_1")
        if not isinstance(l_val, str):
            continue
        for part in l_val.split(","):
            normalized = normalize_imdb_genre(part.strip(), media_type=media_type)
            if normalized and is_language_genre(normalized):
                genres.add(normalized)

    # Country signal fallback (e.g. India -> Hindi if no Indian language present)
    country_val = details.get("country")
    if country_val and isinstance(country_val, str) and "india" in country_val.lower():
        indian_langs = {"Hindi", "Tamil", "Telugu", "Malayalam", "Kannada", "Bengali", "Punjabi", "Marathi", "Gujarati", "Urdu"}
        if not (genres & indian_langs):
            genres.add("Hindi")

    return sorted(genres)

COUNTRY_ALIASES = {
    "usa": "United States",
    "united states of america": "United States",
    "us": "United States",
    "u.s.a.": "United States",
    "u.s.": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "great britain": "United Kingdom",
    "gb": "United Kingdom",
    "south korea": "South Korea",
    "korea": "South Korea",
    "republic of korea": "South Korea",
    "kr": "South Korea",
    "russia": "Russia",
    "russian federation": "Russia",
    "ru": "Russia",
    "taiwan": "Taiwan",
    "taiwan, province of china": "Taiwan",
    "tw": "Taiwan",
    "hong kong": "Hong Kong",
    "hk": "Hong Kong",
    "india": "India",
    "in": "India",
    "japan": "Japan",
    "jp": "Japan",
    "france": "France",
    "fr": "France",
    "germany": "Germany",
    "west germany": "Germany",
    "de": "Germany",
    "italy": "Italy",
    "it": "Italy",
    "spain": "Spain",
    "es": "Spain",
    "canada": "Canada",
    "ca": "Canada",
    "australia": "Australia",
    "au": "Australia",
    "brazil": "Brazil",
    "br": "Brazil",
    "mexico": "Mexico",
    "mx": "Mexico",
    "china": "China",
    "cn": "China",
    "sweden": "Sweden",
    "se": "Sweden",
    "norway": "Norway",
    "no": "Norway",
    "denmark": "Denmark",
    "dk": "Denmark",
    "finland": "Finland",
    "fi": "Finland",
    "netherlands": "Netherlands",
    "nl": "Netherlands",
    "belgium": "Belgium",
    "be": "Belgium",
    "ireland": "Ireland",
    "ie": "Ireland",
    "new zealand": "New Zealand",
    "nz": "New Zealand",
    "turkey": "Turkey",
    "tr": "Turkey",
    "poland": "Poland",
    "pl": "Poland",
    "philippines": "Philippines",
    "ph": "Philippines",
    "thailand": "Thailand",
    "th": "Thailand",
    "indonesia": "Indonesia",
    "id": "Indonesia",
    "argentina": "Argentina",
    "ar": "Argentina",
    "colombia": "Colombia",
    "co": "Colombia",
    "chile": "Chile",
    "cl": "Chile",
    "south africa": "South Africa",
    "za": "South Africa",
    "egypt": "Egypt",
    "eg": "Egypt",
    "nigeria": "Nigeria",
    "ng": "Nigeria",
    "pakistan": "Pakistan",
    "pk": "Pakistan",
}

# Canonical country name -> ISO 3166-1 alpha-2 code, used for TMDb's
# with_origin_country discover filter. Only countries listed here can produce
# a country-specific TMDb row.
COUNTRY_ISO_CODES = {
    "united states": "US", "united kingdom": "GB", "india": "IN", "japan": "JP",
    "south korea": "KR", "france": "FR", "germany": "DE", "canada": "CA",
    "australia": "AU", "spain": "ES", "italy": "IT", "china": "CN",
    "hong kong": "HK", "taiwan": "TW", "russia": "RU", "brazil": "BR",
    "mexico": "MX", "sweden": "SE", "denmark": "DK", "norway": "NO",
    "finland": "FI", "netherlands": "NL", "belgium": "BE", "ireland": "IE",
    "new zealand": "NZ", "turkey": "TR", "poland": "PL", "thailand": "TH",
    "indonesia": "ID", "philippines": "PH", "argentina": "AR", "colombia": "CO",
    "south africa": "ZA", "egypt": "EG", "nigeria": "NG", "pakistan": "PK",
    "chile": "CL", "peru": "PE", "venezuela": "VE", "austria": "AT",
    "switzerland": "CH", "portugal": "PT", "greece": "GR", "israel": "IL",
    "iran": "IR", "iraq": "IQ", "saudi arabia": "SA", "united arab emirates": "AE",
    "malaysia": "MY", "singapore": "SG", "vietnam": "VN", "ukraine": "UA",
    "romania": "RO", "hungary": "HU", "czech republic": "CZ", "czechia": "CZ",
    "bulgaria": "BG", "croatia": "HR", "serbia": "RS", "slovakia": "SK",
    "slovenia": "SI", "lithuania": "LT", "latvia": "LV", "estonia": "EE",
    "iceland": "IS", "luxembourg": "LU", "morocco": "MA", "algeria": "DZ",
    "tunisia": "TN", "kenya": "KE", "ghana": "GH", "ethiopia": "ET",
    "bangladesh": "BD", "sri lanka": "LK", "nepal": "NP", "afghanistan": "AF",
    "myanmar": "MM", "cambodia": "KH", "mongolia": "MN", "kazakhstan": "KZ",
    "lebanon": "LB", "jordan": "JO", "kuwait": "KW", "qatar": "QA",
    "cuba": "CU", "puerto rico": "PR", "uruguay": "UY", "ecuador": "EC",
    "bolivia": "BO", "paraguay": "PY", "costa rica": "CR", "guatemala": "GT",
    "dominican republic": "DO", "panama": "PA", "jamaica": "JM",
}

_ISO_CODE_BY_NAME = {name.lower(): code for name, code in COUNTRY_ISO_CODES.items()}
_ISO_NAME_BY_CODE = {code.lower(): name for name, code in reversed(list(COUNTRY_ISO_CODES.items()))}

def get_country_iso_code(name):
    """Return the ISO 3166-1 alpha-2 code for a country name or code, if known."""
    if not name:
        return None
    clean = str(name).strip()
    norm = normalize_country_name(clean)
    code = _ISO_CODE_BY_NAME.get(str(norm).strip().lower())
    if code:
        return code
    # Two-letter aliases such as "UK" resolve through the name table above
    # (TMDb wants GB); any other two letters are taken as an ISO code.
    if len(clean) == 2 and clean.isalpha():
        return clean.upper()
    return None


# Canonical country -> ISO 639-1 codes of the languages its films and series are
# actually made in. Providers label most non-US titles by language rather than
# by country, so a single-language lookup such as TMDb's with_origin_country=IN
# misses Tamil, Telugu or Malayalam releases that carry no origin country.
# Pan-continental languages (English) are never used to guess a country and are
# filtered out when the reverse index below is built; Spanish, Arabic, Chinese
# and Portuguese are simply not listed as primary keys for the same reason.
COUNTRY_LANGUAGES = {
    "india": ["hi", "ta", "te", "ml", "kn", "bn", "mr", "gu", "pa", "ur"],
    "pakistan": ["ur", "pa", "ps", "sd"],
    "bangladesh": ["bn"],
    "sri lanka": ["si", "ta"],
    "nepal": ["ne"],
    "nigeria": ["yo", "ha", "ig"],
    "canada": ["fr"],
    "belgium": ["nl", "fr"],
    "switzerland": ["de", "fr", "it"],
    "japan": ["ja"],
    "south korea": ["ko"],
    "hong kong": ["zh", "yue"],
    "thailand": ["th"],
    "vietnam": ["vi"],
    "indonesia": ["id"],
    "turkey": ["tr"],
    "iran": ["fa"],
    "israel": ["he"],
    "poland": ["pl"],
    "czech republic": ["cs"],
    "hungary": ["hu"],
    "romania": ["ro"],
    "greece": ["el"],
    "netherlands": ["nl"],
    "sweden": ["sv"],
    "denmark": ["da"],
    "norway": ["no"],
    "finland": ["fi"],
    "france": ["fr"],
    "germany": ["de"],
    "italy": ["it"],
    "brazil": ["pt"],
    "portugal": ["pt"],
    "russia": ["ru"],
    "ukraine": ["uk"],
}

# Languages produced all over the world; attributing an unlabelled title to a
# country through them would match almost anything.
AMBIGUOUS_COUNTRY_LANGUAGES = {"en", "es", "ar", "zh", "pt", "fr", "de", "it", "nl"}


def _build_language_to_countries():
    index = {}
    for country, codes in COUNTRY_LANGUAGES.items():
        for code in codes:
            if code in AMBIGUOUS_COUNTRY_LANGUAGES:
                continue
            index.setdefault(code, []).append(country)
    return index


LANGUAGE_TO_COUNTRIES = _build_language_to_countries()


def _country_key(name):
    if not name:
        return ""
    clean = str(name).strip()
    if len(clean) == 2 and clean.isalpha():
        return _ISO_NAME_BY_CODE.get(clean.lower(), "")
    return str(normalize_country_name(clean)).strip().lower()


def get_country_languages(country):
    """Return the ISO 639-1 codes of the languages titles from this country are made in."""
    return list(COUNTRY_LANGUAGES.get(_country_key(country), []))


def get_fetch_languages(country):
    """Codes worth extra TMDb discover calls because this country spans several cinemas.

    Single-language countries already come back complete through with_origin_country,
    so fan-out there would only add requests.
    """
    codes = [c for c in get_country_languages(country) if c not in AMBIGUOUS_COUNTRY_LANGUAGES]
    if len(codes) < 2:
        return []
    return codes


def get_countries_for_language(lang):
    """Countries an unlabelled title is assumed to come from, given its language."""
    if not lang:
        return []
    low = str(lang).strip().lower()
    code = get_language_code(low) or low
    if code in AMBIGUOUS_COUNTRY_LANGUAGES:
        return []
    return LANGUAGE_TO_COUNTRIES.get(code, [])


def normalize_country_name(name):
    """Normalize raw country strings/codes to canonical country name."""
    if not name:
        return ""
    clean = str(name).strip()
    low = clean.lower()
    if low in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[low]
    return clean.title() if len(clean) > 3 else clean.upper()

def _extract_metadata_countries(details):
    """Return canonical country names from common metadata and Stremio shapes."""
    if not isinstance(details, dict):
        return []
    countries = set()
    for key in ("country", "countries", "origin_country", "production_countries"):
        val = details.get(key)
        if not val:
            continue
        if isinstance(val, str):
            for part in val.split(","):
                norm = normalize_country_name(part)
                if norm:
                    countries.add(norm)
        elif isinstance(val, list):
            for elem in val:
                if isinstance(elem, str):
                    for part in elem.split(","):
                        norm = normalize_country_name(part)
                        if norm:
                            countries.add(norm)
                elif isinstance(elem, dict):
                    c_name = elem.get("name") or elem.get("iso_3166_1")
                    if c_name:
                        norm = normalize_country_name(c_name)
                        if norm:
                            countries.add(norm)
    return sorted(list(countries))

def is_clean_genre(g, media_type=None):
    """Validate that genre is a strict standard IMDb genre."""
    return normalize_imdb_genre(g, media_type=media_type) is not None

def get_stored_genres(media_type=None):
    """Return distinct clean IMDb genres stored in item_genres."""
    genres = set()
    try:
        with _cache_reader() as conn:
            cursor = conn.cursor()
            if media_type and media_type not in ("all", "discover"):
                cursor.execute(
                    "SELECT DISTINCT genre FROM item_genres WHERE media_type = ? AND genre != ''",
                    (str(media_type),)
                )
            else:
                cursor.execute("SELECT DISTINCT genre FROM item_genres WHERE genre != ''")
            for row in cursor.fetchall():
                if row and row[0]:
                    norm = normalize_imdb_genre(row[0].strip(), media_type=media_type)
                    if norm:
                        genres.add(norm)
    except Exception as e:
        print(f"Error reading stored genres: {e}")
    return sorted(list(genres), key=lambda s: s.lower())

def get_cached_items_by_country(country, media_type=None, genre=None, year=None, sort_mode=None, limit=60, offset=0, language=None):
    """Retrieve catalog item dicts from SQLite cache matching a specific country and optional media_type/genre/year/sort_mode/language."""
    if not country or country in ("All", "All Countries", "Country", "all"):
        if genre and genre not in ("All", "All Genres", "Genre", "all"):
            return get_cached_items_by_genre(genre, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset, language=language)
        if language and language not in ("All", "All Languages", "Language", "all"):
            return get_cached_items_by_genre(language, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset)
        if year:
            return get_cached_items_by_year(year, media_type=media_type, genre=genre, sort_mode=sort_mode, limit=limit, offset=offset, language=language)
        return []
    items = []
    seen_ids = set()
    norm_c = normalize_country_name(country)
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            query = """
                SELECT m.data
                FROM item_countries ic
                JOIN metadata_cache m ON ic.item_id = m.id
                WHERE ic.country = ? COLLATE NOCASE
            """
            params = [norm_c]
            if genre and genre not in ("All", "All Genres", "Genre", "all"):
                query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                params.append(genre.strip())
            if language and language not in ("All", "All Languages", "Language", "all"):
                query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                params.append(language.strip())
            if media_type and media_type not in ("all", "discover"):
                mt = str(media_type).lower()
                if mt == "movie":
                    query += " AND (ic.media_type IN ('movie', 'collections') OR ic.media_type IS NULL OR ic.media_type = '')"
                elif mt == "series":
                    query += " AND (ic.media_type IN ('series', 'tv', 'show') OR ic.media_type IS NULL OR ic.media_type = '')"
                elif mt == "anime":
                    query += " AND (ic.media_type = 'anime' OR ic.media_type IS NULL OR ic.media_type = '')"
                else:
                    query += " AND ic.media_type = ?"
                    params.append(mt)
            if year and str(year) not in ("All Years", "Year", "All", "all", "None"):
                yr_str = str(year).strip()
                query += " AND (ic.year LIKE ? OR json_extract(m.data, '$.year') LIKE ?)"
                params.extend([f"{yr_str}%", f"{yr_str}%"])

            query += """
                GROUP BY COALESCE(
                    NULLIF(json_extract(m.data, '$.id'), ''),
                    NULLIF(json_extract(m.data, '$.imdb_id'), ''),
                    m.id
                )
            """

            if sort_mode == "Recent":
                query += """
                    ORDER BY CASE WHEN ic.year GLOB '[1-2][0-9][0-9][0-9]' THEN ic.year ELSE '0000' END DESC,
                             COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            params.extend([limit, offset])
            cursor.execute(query, params)
            for row in cursor.fetchall():
                if not row or not row[0]:
                    continue
                try:
                    it = json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            seen_ids.add(iid)
                            items.append(it)
                except Exception:
                    pass
    except Exception as e:
        print(f"Error fetching cached items by country: {e}")
    if items:
        hydrate_items_from_metadata(items, media_type=media_type)
    return items

def get_cached_items_by_genre(genre, media_type=None, year=None, sort_mode=None, limit=60, offset=0, language=None, country=None):
    """Retrieve catalog item dicts from SQLite cache matching a specific genre and optional media_type/year/sort_mode/language/country."""
    if not genre or genre in ("All", "All Genres", "Genre", "all"):
        if country and country not in ("All", "All Countries", "Country", "all"):
            return get_cached_items_by_country(country, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset, language=language)
        if language and language not in ("All", "All Languages", "Language", "all"):
            return get_cached_items_by_genre(language, media_type=media_type, year=year, sort_mode=sort_mode, limit=limit, offset=offset, country=country)
        if year:
            return get_cached_items_by_year(year, media_type=media_type, sort_mode=sort_mode, limit=limit, offset=offset, country=country)
        return []
    items = []
    seen_ids = set()
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            query = """
                SELECT m.data
                FROM item_genres ig
                JOIN metadata_cache m ON ig.item_id = m.id
                WHERE ig.genre = ? COLLATE NOCASE
            """
            params = [genre.strip()]
            if language and language not in ("All", "All Languages", "Language", "all") and language.strip().lower() != genre.strip().lower():
                query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                params.append(language.strip())
            if country and country not in ("All", "All Countries", "Country", "all"):
                query += " AND m.id IN (SELECT item_id FROM item_countries WHERE country = ? COLLATE NOCASE)"
                params.append(normalize_country_name(country))
            if media_type and media_type not in ("all", "discover"):
                mt = str(media_type).lower()
                if mt == "movie":
                    query += " AND (ig.media_type IN ('movie', 'collections') OR ig.media_type IS NULL OR ig.media_type = '')"
                elif mt == "series":
                    query += " AND (ig.media_type IN ('series', 'tv', 'show') OR ig.media_type IS NULL OR ig.media_type = '')"
                elif mt == "anime":
                    query += " AND (ig.media_type = 'anime' OR ig.media_type IS NULL OR ig.media_type = '')"
                else:
                    query += " AND ig.media_type = ?"
                    params.append(mt)
            if year:
                yr_str = str(year).strip()
                query += " AND (ig.year LIKE ? OR json_extract(m.data, '$.year') LIKE ?)"
                params.extend([f"{yr_str}%", f"{yr_str}%"])
            else:
                from datetime import date
                query += " AND (ig.year IS NULL OR ig.year = '' OR CAST(ig.year AS INTEGER) <= ?)"
                params.append(date.today().year)

            # Deduplicate rows that point to the same underlying IMDb/TMDB
            # item. Keep this after all WHERE predicates; placing it in the
            # initial query string makes subsequent media/year filters invalid.
            query += """
                GROUP BY COALESCE(
                    NULLIF(json_extract(m.data, '$.id'), ''),
                    NULLIF(json_extract(m.data, '$.imdb_id'), ''),
                    m.id
                )
            """

            if sort_mode == "Recent":
                query += """
                    ORDER BY CASE WHEN ig.year GLOB '[1-2][0-9][0-9][0-9]' THEN ig.year ELSE '0000' END DESC,
                             COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            params.extend([limit, offset])
            cursor.execute(query, params)
            for row in cursor.fetchall():
                if not row or not row[0]:
                    continue
                try:
                    it = json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            seen_ids.add(iid)
                            items.append(it)
                except Exception:
                    pass
    except Exception as e:
        print(f"Error fetching cached items by genre: {e}")
    if items:
        hydrate_items_from_metadata(items, media_type=media_type)
    return items

def get_cached_items_by_year(year, media_type=None, genre=None, sort_mode=None, limit=80, offset=0, language=None, country=None):
    """Retrieve catalog item dicts from SQLite cache matching a specific release year and optional media_type/genre/language/country."""
    if not year or str(year) in ("All Years", "Year", "All", "all", "None"):
        return []
    yr_str = str(year).strip()
    if not (yr_str.isdigit() and len(yr_str) == 4):
        return []
    items = []
    seen_ids = set()
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()

            effective_genre = genre
            if (not effective_genre or effective_genre in ("All", "All Genres", "Genre", "all")) and language and language not in ("All", "All Languages", "Language", "all"):
                effective_genre = language

            if effective_genre and str(effective_genre) not in ("All", "All Genres", "Genre", "all"):
                query = """
                    SELECT m.data
                    FROM item_genres ig
                    JOIN metadata_cache m ON ig.item_id = m.id
                    WHERE lower(ig.genre) = lower(?)
                      AND (ig.year = ? OR json_extract(m.data, '$.year') = ? OR json_extract(m.data, '$.year') = ?)
                """
                params = [effective_genre.strip(), yr_str, yr_str, int(yr_str)]
                if language and language not in ("All", "All Languages", "Language", "all") and language.strip().lower() != effective_genre.strip().lower():
                    query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                    params.append(language.strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    query += " AND m.id IN (SELECT item_id FROM item_countries WHERE country = ? COLLATE NOCASE)"
                    params.append(normalize_country_name(country))
                if media_type and media_type not in ("all", "discover"):
                    mt = str(media_type).lower()
                    if mt == "movie":
                        query += " AND (ig.media_type IN ('movie', 'collections') OR ig.media_type IS NULL OR ig.media_type = '')"
                    elif mt == "series":
                        query += " AND (ig.media_type IN ('series', 'tv', 'show') OR ig.media_type IS NULL OR ig.media_type = '')"
                    elif mt == "anime":
                        query += " AND (ig.media_type = 'anime' OR ig.media_type IS NULL OR ig.media_type = '')"
                    else:
                        query += " AND ig.media_type = ?"
                        params.append(mt)
            else:
                query = """
                    SELECT m.data
                    FROM metadata_cache m
                    WHERE (json_extract(m.data, '$.year') = ? OR json_extract(m.data, '$.year') = ?
                           OR m.id IN (SELECT item_id FROM item_genres WHERE year = ?))
                """
                params = [yr_str, int(yr_str), yr_str]
                if language and language not in ("All", "All Languages", "Language", "all"):
                    query += " AND m.id IN (SELECT item_id FROM item_genres WHERE genre = ? COLLATE NOCASE)"
                    params.append(language.strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    query += " AND m.id IN (SELECT item_id FROM item_countries WHERE country = ? COLLATE NOCASE)"
                    params.append(normalize_country_name(country))
                if media_type and media_type not in ("all", "discover"):
                    mt = str(media_type).lower()
                    if mt == "movie":
                        query += " AND (m.media_type IN ('movie', 'collections') OR m.media_type IS NULL OR m.media_type = '')"
                    elif mt == "series":
                        query += " AND (m.media_type IN ('series', 'tv', 'show') OR m.media_type IS NULL OR m.media_type = '')"
                    elif mt == "anime":
                        query += " AND (m.media_type = 'anime' OR m.media_type IS NULL OR m.media_type = '')"
                    else:
                        query += " AND m.media_type = ?"
                        params.append(mt)

            if sort_mode == "Recent":
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.year'), 0) DESC,
                             COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                query += """
                    ORDER BY COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                             m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            params.extend([limit, offset])
            cursor.execute(query, params)
            for row in cursor.fetchall():
                if not row or not row[0]:
                    continue
                try:
                    it = json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            seen_ids.add(iid)
                            items.append(it)
                except Exception:
                    pass
    except Exception as e:
        print(f"Error fetching cached items by year: {e}")
    if items:
        hydrate_items_from_metadata(items, media_type=media_type)
    return items

def _normalized_search_text(value):
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _normalized_search_tokens(value):
    normalized = _normalized_search_text(value)
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


def _search_text_matches(query_tokens, text, require_phrase=False):
    text_tokens = _normalized_search_tokens(text)
    if not query_tokens:
        return False
    if require_phrase and len(query_tokens) > 1:
        phrase = re.compile(
            r"(?<!\w)" + r"\W+".join(re.escape(word) for word in query_tokens) + r"(?!\w)"
        )
        if phrase.search(" ".join(text_tokens)):
            return True
    elif all(word in text_tokens for word in query_tokens):
        return True
    compact_query = "".join(query_tokens)
    if len(compact_query) <= 1:
        return False
    for start in range(len(text_tokens)):
        joined = ""
        for token in text_tokens[start:]:
            joined += token
            if joined == compact_query:
                return True
            if len(joined) >= len(compact_query):
                break
    return False


def _escape_like(value):
    return str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# Virtual catalog URLs of plugin sources (custom/Nuvio plugins, legacy CloudStream).
PLUGIN_CATALOG_URL_PREFIXES = ("custom://", "nuvio://", "cloudstream://")


def get_cached_items_by_search(query, media_type=None, genre=None, year=None, sort_mode=None, limit=60, offset=0, title_only=False, language=None, country=None, exclude_plugins=False, allowed_manifest_url=None):
    """Retrieve catalog item dicts from SQLite cache matching a search keyword and optional media_type/genre/year/language/country.

    With exclude_plugins, items cached from plugin catalogs are left out, except
    those of allowed_manifest_url (the plugin catalog the user picked)."""
    if not query or not str(query).strip():
        return []
    q_str = _normalized_search_text(str(query).strip())
    q_clean_tokens = _normalized_search_tokens(q_str)
    sql_patterns = [f"%{_escape_like(q_str)}%"]
    compact_query = "".join(q_clean_tokens)
    if len(compact_query) >= 2:
        compact_pattern = f"%{_escape_like(compact_query)}%"
        if compact_pattern not in sql_patterns:
            sql_patterns.append(compact_pattern)
    if len(q_clean_tokens) >= 2:
        token_pattern = "%" + "%".join(_escape_like(token) for token in q_clean_tokens) + "%"
        if token_pattern not in sql_patterns:
            sql_patterns.append(token_pattern)
    items = []
    seen_ids = set()
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            conn.create_function("popcorn_search_normalize", 1, _normalized_search_text)
            cursor = conn.cursor()
            search_fields = ["$.title", "$.name"]
            if not title_only:
                search_fields.extend(["$.description", "$.overview", "$.genres"])
            search_clauses = []
            cond_params = []
            for field in search_fields:
                for pattern in sql_patterns:
                    search_clauses.append(
                        f"popcorn_search_normalize(json_extract(m.data, '{field}')) LIKE ? ESCAPE '\\'"
                    )
                    cond_params.append(pattern)
            search_condition = "(" + " OR ".join(search_clauses) + ")"

            effective_genre = genre
            if (not effective_genre or effective_genre in ("All", "All Genres", "Genre", "all")) and language and language not in ("All", "All Languages", "Language", "all"):
                effective_genre = language

            if effective_genre and str(effective_genre) not in ("All", "All Genres", "Genre", "all"):
                sql = f"""
                    SELECT m.data
                    FROM item_genres ig
                    JOIN metadata_cache m ON ig.item_id = m.id
                    WHERE lower(ig.genre) = lower(?)
                      AND {search_condition}
                """
                params = [effective_genre.strip()] + cond_params
                if language and language not in ("All", "All Languages", "Language", "all") and language.strip().lower() != effective_genre.strip().lower():
                    sql += " AND m.id IN (SELECT item_id FROM item_genres WHERE lower(genre) = lower(?))"
                    params.append(str(language).strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    sql += " AND m.id IN (SELECT item_id FROM item_countries WHERE lower(country) = lower(?))"
                    params.append(normalize_country_name(country))
            else:
                sql = f"""
                    SELECT m.data
                    FROM metadata_cache m
                    WHERE {search_condition}
                """
                params = list(cond_params)
                if language and language not in ("All", "All Languages", "Language", "all"):
                    sql += " AND m.id IN (SELECT item_id FROM item_genres WHERE lower(genre) = lower(?))"
                    params.append(str(language).strip())
                if country and country not in ("All", "All Countries", "Country", "all"):
                    sql += " AND m.id IN (SELECT item_id FROM item_countries WHERE lower(country) = lower(?))"
                    params.append(normalize_country_name(country))

            if media_type and media_type not in ("all", "discover"):
                mt = str(media_type).lower()
                if mt == "movie":
                    sql += " AND (m.media_type IN ('movie', 'collections') OR m.media_type IS NULL OR m.media_type = '')"
                elif mt == "series":
                    sql += " AND (m.media_type IN ('series', 'tv', 'show') OR m.media_type IS NULL OR m.media_type = '')"
                elif mt == "anime":
                    sql += " AND (m.media_type = 'anime' OR m.media_type IS NULL OR m.media_type = '')"
                elif mt in ("movie_series", "movies_series", "movie+series", "movies+series"):
                    # The Discover "Movies+Series" filter searches these media
                    # types (and anime when available); don't compare their rows
                    # against the synthetic filter label itself.
                    sql += " AND (m.media_type IN ('movie', 'series', 'tv', 'show', 'anime', 'collections') OR m.media_type IS NULL OR m.media_type = '')"
                else:
                    sql += " AND m.media_type = ?"
                    params.append(mt)

            if year and str(year) not in ("All Years", "Year", "All", "all", "None"):
                yr_str = str(year).strip()
                sql += " AND (json_extract(m.data, '$.year') LIKE ?)"
                params.append(f"{yr_str}%")

            if exclude_plugins:
                plugin_cond = " OR ".join(
                    ["COALESCE(json_extract(m.data, '$.is_custom_plugin'), 0) = 1"]
                    + ["COALESCE(json_extract(m.data, '$.manifest_url'), '') LIKE ?"] * len(PLUGIN_CATALOG_URL_PREFIXES)
                )
                plugin_params = [f"{prefix}%" for prefix in PLUGIN_CATALOG_URL_PREFIXES]
                if allowed_manifest_url:
                    sql += f" AND (NOT ({plugin_cond}) OR json_extract(m.data, '$.manifest_url') = ?)"
                    params.extend(plugin_params + [str(allowed_manifest_url)])
                else:
                    sql += f" AND NOT ({plugin_cond})"
                    params.extend(plugin_params)

            if sort_mode == "Recent":
                sql += """
                    ORDER BY 
                        CASE WHEN popcorn_search_normalize(json_extract(m.data, '$.title')) LIKE ? ESCAPE '\\' OR popcorn_search_normalize(json_extract(m.data, '$.name')) LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,
                        COALESCE(json_extract(m.data, '$.year'), 0) DESC,
                        COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                        m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            else:
                sql += """
                    ORDER BY 
                        CASE WHEN popcorn_search_normalize(json_extract(m.data, '$.title')) LIKE ? ESCAPE '\\' OR popcorn_search_normalize(json_extract(m.data, '$.name')) LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,
                        COALESCE(json_extract(m.data, '$.rating'), json_extract(m.data, '$.imdbRating'), 0) DESC,
                        m.updated_at DESC
                    LIMIT ? OFFSET ?
                """
            sql_limit = max(int(limit or 60) * 4, 250)
            params.extend([sql_patterns[0], sql_patterns[0], sql_limit, 0])
            cursor.execute(sql, params)

            def _whole_word_match(text_val, require_phrase_for_multi=False):
                if not q_clean_tokens:
                    return q_str in str(text_val or "").casefold()
                return _search_text_matches(
                    q_clean_tokens, text_val, require_phrase=require_phrase_for_multi
                )

            ranked_items = []
            # Titles that contain the query only inside a word ("ubhu" in
            # "Maatrubhumi"). Whole words come first ("man" finds Spider-Man,
            # not Romance), so these are used only when no title has the
            # query as a word.
            partial_items = []
            q_partial = compact_query if len(compact_query) >= 3 else ""

            def _partial_title_hit(text_val):
                return bool(q_partial) and q_partial in "".join(_normalized_search_tokens(text_val))

            rows = cursor.fetchall()
            row_errors = []
            for row in rows:
                if not row or not row[0]:
                    continue
                try:
                    it = json.loads(row[0])
                    if isinstance(it, dict):
                        iid = it.get("id") or it.get("imdb_id")
                        if iid and iid not in seen_ids:
                            raw_title = str(it.get("title") or it.get("name") or "")
                            title_hit = _whole_word_match(raw_title, require_phrase_for_multi=False)
                            if title_only:
                                if title_hit:
                                    seen_ids.add(iid)
                                    t_tokens = _normalized_search_tokens(raw_title)
                                    if t_tokens == q_clean_tokens:
                                        rank = 0
                                    elif len(q_clean_tokens) > 1 and _search_text_matches(q_clean_tokens, raw_title, require_phrase=True):
                                        rank = 1
                                    else:
                                        rank = 2
                                    ranked_items.append((rank, it))
                                elif _partial_title_hit(raw_title):
                                    seen_ids.add(iid)
                                    partial_items.append(it)
                            else:
                                desc = str(it.get("description") or it.get("overview") or "")
                                genres = str(it.get("genres") or "")
                                if title_hit:
                                    seen_ids.add(iid)
                                    t_tokens = _normalized_search_tokens(raw_title)
                                    rank = 0 if t_tokens == q_clean_tokens else (1 if (len(q_clean_tokens) > 1 and _search_text_matches(q_clean_tokens, raw_title, require_phrase=True)) else 2)
                                    ranked_items.append((rank, it))
                                elif _whole_word_match(desc, require_phrase_for_multi=True) or _whole_word_match(genres, require_phrase_for_multi=False):
                                    seen_ids.add(iid)
                                    ranked_items.append((3, it))
                                elif _partial_title_hit(raw_title):
                                    seen_ids.add(iid)
                                    partial_items.append(it)
                except Exception as row_exc:
                    row_errors.append(row_exc)
            word_count = len(ranked_items)
            ranked_items.sort(key=lambda pair: pair[0])
            if not any(rank <= 2 for rank, _it in ranked_items):
                ranked_items += [(4, it) for it in partial_items]
            items = [pair[1] for pair in ranked_items[offset:offset + limit]]
            from .utils import debug_log
            debug_log(
                f"local search '{query}'",
                f"{len(rows)} rows, {word_count} word matches, {len(partial_items)} part-of-word, "
                f"{len(row_errors)} row errors" + (f" (first: {row_errors[0]!r})" if row_errors else ""),
            )
    except Exception as e:
        from .utils import debug_log
        debug_log(f"local search '{query}' failed", repr(e))
    if items:
        hydrate_items_from_metadata(items, media_type=media_type)
    return items

def get_stored_networks(media_type=None):
    """Return TV network names present in permanent metadata, excluding studios."""
    names = set()
    try:
        with _cache_reader() as conn:
            query = "SELECT data FROM metadata_cache WHERE data IS NOT NULL AND data != ''"
            params = ()
            if media_type in ("movie", "series", "anime", "tv"):
                query += " AND media_type IN (?, ?)"
                params = ("movie", media_type) if media_type == "movie" else ("series", media_type)
            for (raw,) in conn.execute(query, params).fetchall():
                try:
                    meta = json.loads(raw)
                except Exception:
                    continue
                for entity in meta.get("networks", []) or []:
                    name = entity.get("name") if isinstance(entity, dict) else entity
                    if name and str(name).strip():
                        names.add(str(name).strip())
    except Exception as e:
        print(f"Error reading stored networks: {e}")
    return sorted(names, key=str.casefold)


def get_stored_years(media_type=None, _private=False):
    """Return distinct 4-digit release years stored in item_genres (not exceeding current year).
    ``_private`` reads through a connection of its own (background scans)."""
    years = set()
    try:
        import datetime
        current_year = datetime.datetime.now().year
        with (_private_cache_reader() if _private else _cache_reader()) as conn:
            cursor = conn.cursor()
            query = "SELECT DISTINCT year FROM item_genres WHERE year IS NOT NULL AND length(year) = 4 AND year GLOB '[1-2][0-9][0-9][0-9]' AND CAST(year AS INTEGER) <= ?"
            params = [current_year]
            if media_type and media_type not in ("all", "discover"):
                if str(media_type).lower() in ("movie_series", "movies_series", "movie+series", "movies+series"):
                    query += " AND media_type IN ('movie', 'series')"
                else:
                    query += " AND media_type = ?"
                    params.append(str(media_type))
            cursor.execute(query, tuple(params))
            for row in cursor.fetchall():
                if row and row[0]:
                    y = row[0].strip()
                    if y.isdigit() and len(y) == 4 and int(y) <= current_year:
                        years.add(y)
    except Exception as e:
        print(f"Error reading stored years: {e}")
    return sorted(list(years), reverse=True)

_DROPDOWN_CACHE_LOCK = threading.Lock()
_GENRES_CACHE = {}
_SORT_OPTIONS_CACHE = {}
_YEARS_CACHE = {}
_COUNTRIES_CACHE = {}
_LANGUAGES_CACHE = {}

def _clear_dropdown_caches():
    with _DROPDOWN_CACHE_LOCK:
        _GENRES_CACHE.clear()
        _SORT_OPTIONS_CACHE.clear()
        _YEARS_CACHE.clear()
        _COUNTRIES_CACHE.clear()
        _LANGUAGES_CACHE.clear()


def invalidate_dropdown_caches():
    _clear_dropdown_caches()
    with _DROPDOWN_CACHE_LOCK:
        for state in _DROPDOWN_SCANS.values():
            state["dirty"] = True


# Scans of the whole metadata cache behind the language and year dropdowns.
# They ran on the UI thread each time new metadata arrived, which at start-up
# is constantly: one language scan parses every cached item's JSON and froze
# the window for seconds. They now run on a worker; the dropdowns use the
# last answer (plus their fixed entries) and refresh when a new one differs.
_DROPDOWN_SCANS = {}
_DROPDOWN_RESCAN_SECONDS = 30.0


def _background_dropdown_scan(key, scan):
    """The last result of ``scan()`` for ``key``, None before the first one
    finishes. Starts a scan on a worker thread when none has run, or when new
    metadata arrived and the last scan is older than _DROPDOWN_RESCAN_SECONDS.
    A result that differs from the previous clears the dropdown caches and
    tells the genre listeners, which rebuild the dropdowns."""
    with _DROPDOWN_CACHE_LOCK:
        state = _DROPDOWN_SCANS.setdefault(key, {"value": None, "running": False, "at": 0.0, "dirty": True})
        value = state["value"]
        # Tests switch databases between cases: they always scan afresh.
        start = not state["running"] and (
            value is None or _is_testing()
            or (state["dirty"] and time.monotonic() - state["at"] >= _DROPDOWN_RESCAN_SECONDS))
        if start:
            state["running"] = True
            state["dirty"] = False

    def run():
        try:
            new = scan()
        except Exception as e:
            print(f"Error scanning dropdown values ({key}): {e}")
            new = None
        with _DROPDOWN_CACHE_LOCK:
            state["running"] = False
            state["at"] = time.monotonic()
            changed = new is not None and new != state["value"]
            if new is not None:
                state["value"] = new
        if changed:
            _clear_dropdown_caches()
            _notify_genre_listeners()
        return new

    if start:
        if _is_testing():
            # Tests read the dropdowns right after saving metadata.
            return run()
        threading.Thread(target=run, daemon=True, name=f"dropdown-scan-{key}").start()
    return value

DEFAULT_CANONICAL_COUNTRIES = [
    "United States", "United Kingdom", "India", "Japan", "South Korea",
    "France", "Germany", "Canada", "Australia", "Spain", "Italy",
    "China", "Hong Kong", "Taiwan", "Russia", "Brazil", "Mexico",
    "Sweden", "Denmark", "Norway", "Finland", "Netherlands", "Belgium",
    "Ireland", "New Zealand", "Turkey", "Poland", "Thailand",
    "Indonesia", "Philippines", "Argentina", "Colombia", "South Africa",
    "Egypt", "Nigeria", "Pakistan"
]

def get_available_countries(media_type=None):
    """Return distinct canonical countries present in item_countries or fallback list."""
    mt = (media_type or "all").lower()
    with _DROPDOWN_CACHE_LOCK:
        if mt in _COUNTRIES_CACHE:
            return list(_COUNTRIES_CACHE[mt])

    countries = set(DEFAULT_CANONICAL_COUNTRIES)
    try:
        with _cache_reader() as conn:
            cursor = conn.cursor()
            if mt not in ("all", "discover"):
                if mt in ("movie_series", "movies_series", "movie+series", "movies+series"):
                    cursor.execute("SELECT DISTINCT country FROM item_countries WHERE country != '' AND media_type IN ('movie', 'series')")
                else:
                    cursor.execute("SELECT DISTINCT country FROM item_countries WHERE country != '' AND media_type = ?", (mt,))
            else:
                cursor.execute("SELECT DISTINCT country FROM item_countries WHERE country != ''")
            for row in cursor.fetchall():
                if row and row[0]:
                    norm = normalize_country_name(row[0].strip())
                    if norm:
                        countries.add(norm)
    except Exception as e:
        print(f"Error reading available countries: {e}")

    priority = {
        "United States": 0, "United Kingdom": 1, "India": 2, "Japan": 3,
        "South Korea": 4, "France": 5, "Germany": 6, "Canada": 7, "Australia": 8
    }
    res = sorted(list(countries), key=lambda c: (priority.get(c, 99), c.lower()))
    with _DROPDOWN_CACHE_LOCK:
        _COUNTRIES_CACHE[mt] = list(res)
    return res

def get_available_years(media_type=None):
    """Return distinct release years (stored + recent years) in descending order, capped at current year."""
    mt = (media_type or "all").lower()
    with _DROPDOWN_CACHE_LOCK:
        if mt in _YEARS_CACHE:
            return list(_YEARS_CACHE[mt])
    import datetime
    current_year = datetime.datetime.now().year
    scan_type = None if mt in ("all", "discover") else mt
    stored_years = _background_dropdown_scan(
        f"years:{scan_type or 'all'}", lambda: frozenset(get_stored_years(media_type=scan_type, _private=True))) or ()
    stored_years = {y for y in stored_years if y.isdigit() and int(y) <= current_year}
    for y in range(current_year, 2014, -1):
        stored_years.add(str(y))
    res = sorted(list(stored_years), reverse=True)
    with _DROPDOWN_CACHE_LOCK:
        _YEARS_CACHE[mt] = list(res)
    return res

def get_available_sort_options(media_type=None):
    """Return options for the Sort/Year dropdown: Popular, Featured, Recent, followed by years."""
    mt = (media_type or "all").lower()
    with _DROPDOWN_CACHE_LOCK:
        if mt in _SORT_OPTIONS_CACHE:
            return list(_SORT_OPTIONS_CACHE[mt])
    opts = ["Popular", "Featured", "Recent"] + get_available_years(media_type)
    with _DROPDOWN_CACHE_LOCK:
        _SORT_OPTIONS_CACHE[mt] = list(opts)
    return opts

def get_available_languages():
    """Return canonical languages present in the local metadata DB.

    Falls back to the canonical language set so the language filter is always
    usable, even before any item metadata has been cached locally. The DB part
    comes from a background scan (_background_dropdown_scan).
    """
    with _DROPDOWN_CACHE_LOCK:
        if "all" in _LANGUAGES_CACHE:
            return list(_LANGUAGES_CACHE["all"])

    languages = set(ALL_LANGUAGE_GENRES)
    languages.update(_background_dropdown_scan("languages", _scan_stored_languages) or ())
    result = sorted(languages, key=lambda language: (language.lower() != "english", language.lower()))
    with _DROPDOWN_CACHE_LOCK:
        _LANGUAGES_CACHE["all"] = list(result)
    return result


def _scan_stored_languages():
    """Language genres found in item_genres and in cached items' language fields."""
    languages = set()
    seen = {}

    def add_language(value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("id")
        if isinstance(value, list):
            for part in value:
                add_language(part)
            return
        if not isinstance(value, str):
            return
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            if part in seen:
                continue
            normalized = normalize_imdb_genre(part)
            if normalized is None and "-" in part:
                normalized = normalize_imdb_genre(part.split("-", 1)[0])
            seen[part] = normalized
            if normalized and is_language_genre(normalized):
                languages.add(normalized)

    with _private_cache_reader() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT genre FROM item_genres WHERE genre != ''")
        for (genre,) in cursor.fetchall():
            add_language(genre)

        # English is intentionally not duplicated into item_genres by the
        # metadata writer, so also read language fields from cached items.
        cursor.execute("SELECT DISTINCT json_extract(data, '$.language') FROM metadata_cache WHERE json_valid(data)")
        for (language,) in cursor.fetchall():
            add_language(language)
    return frozenset(languages)

def get_available_genres(media_type=None, include_years=False):
    """
    Get strict canonical narrative IMDb genres for media_type ('movie', 'series', 'anime', or 'all').
    Languages are excluded and provided separately via get_available_languages().
    """
    mt = (media_type or "all").lower()
    if mt == "anime":
        genres = list(DEFAULT_ANIME_GENRES)
    elif mt in ("series", "tvshow"):
        genres = list(IMDB_SERIES_GENRES)
    elif mt == "movie":
        genres = list(IMDB_MOVIE_GENRES)
    else:  # all / discover
        genres = sorted(list(set(IMDB_MOVIE_GENRES + IMDB_SERIES_GENRES)))

    sorted_genres = sorted(list(set(genres)), key=lambda s: s.lower())

    if include_years:
        return sorted_genres, get_available_years(media_type)
    return sorted_genres

def get_cached_streams(cache_key, max_age_hours=24, return_age=False):
    if not cache_key:
        return (None, None) if return_age else None
    with _stream_cache_clear_pending_lock:
        if _stream_cache_clear_pending:
            return (None, None) if return_age else None
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT data, updated_at FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                updated_at = row[1]
                try:
                    age = max(0.0, time.time() - float(updated_at)) if updated_at is not None else float("inf")
                except (ValueError, TypeError):
                    age = float("inf")
                if age / 3600 < max_age_hours:
                    raw_streams = json.loads(row[0])
                    if isinstance(raw_streams, list):
                        clean = []
                        has_warning = False
                        for s in raw_streams:
                            if isinstance(s, dict) and updated_at is not None:
                                s.setdefault("saved_at", updated_at)
                            s_str = str(s).lower()
                            if "ratelimit" in s_str or "muitas requisi" in s_str or "aguarde 5 minutos" in s_str or "(banned)" in s_str:
                                has_warning = True
                                continue
                            clean.append(s)
                        if has_warning:
                            if clean:
                                cursor.execute("UPDATE stream_cache SET data = ? WHERE cache_key = ?", (json.dumps(clean), str(cache_key)))
                            else:
                                cursor.execute("DELETE FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                            conn.commit()
                            res = clean if clean else None
                            return (res, age) if return_age else res
                        return (clean, age) if return_age else clean
                    return (raw_streams, age) if return_age else raw_streams
    except Exception as e:
        print(f"Error reading stream cache: {e}")
    return (None, None) if return_age else None

def save_cached_streams(cache_key, streams, updated_at=None):
    if not cache_key or streams is None:
        return
    try:
        now = time.time()
        cache_updated_at = now if updated_at is None else float(updated_at)
        for s in streams:
            if isinstance(s, dict):
                s.setdefault("saved_at", now)
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), json.dumps(streams), cache_updated_at)
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving stream cache: {e}")


def _stream_gaps_key(cache_key):
    return f"{cache_key}:gaps"


def save_stream_cache_gaps(cache_key, provider_names, started_at):
    """Record which providers a stream lookup gave up on (timed out), or clear
    the record with an empty list. An older lookup that finishes late never
    replaces the record of a newer one."""
    if not cache_key:
        return
    try:
        names = sorted({str(n) for n in (provider_names or []) if n})
        started_at = float(started_at if started_at is not None else time.time())
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            key = _stream_gaps_key(cache_key)
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (key,))
            row = cursor.fetchone()
            if row and float(row[0] or 0) > started_at:
                return
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(names), started_at),
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving stream cache gaps: {e}")


def get_stream_cache_gaps(cache_key):
    """Providers the last saved lookup for this key gave up on ([] if none)."""
    if not cache_key:
        return []
    try:
        with _cache_db_lock:
            cursor = _get_cache_db().cursor()
            cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (_stream_gaps_key(cache_key),))
            row = cursor.fetchone()
        names = json.loads(row[0]) if row and row[0] else []
        return [str(n) for n in names] if isinstance(names, list) else []
    except Exception as e:
        print(f"Error reading stream cache gaps: {e}")
        return []


def _is_torrent_stream(stream):
    if not isinstance(stream, dict):
        return False
    if stream.get("is_torrent") is True or stream.get("stream_type") == "torrent":
        return True
    if stream.get("infoHash") or stream.get("info_hash"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or stream.get("magnet") or "").strip()
    url_l = url.lower()
    if url_l.startswith("magnet:"):
        return True
    if url_l.split("?", 1)[0].endswith(".torrent"):
        return True
    if stream.get("is_http") is False and (int(stream.get("seeders") or 0) > 0 or int(stream.get("seeds") or 0) > 0):
        return True
    return False


def _is_direct_stream(stream):
    if not isinstance(stream, dict):
        return False
    if _is_torrent_stream(stream):
        return False
    if stream.get("is_http") is True or stream.get("stream_type") in ("direct", "hls", "dash", "live"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or "").strip().lower()
    if url.startswith(("http://", "https://")):
        return True
    return False


def save_cached_streams_partial(cache_key, source_cache_key, streams, source_scope, started_at=None, abort_event=None, preserved_streams=None):
    """Atomically replace one source category while preserving the other cached category."""
    if not cache_key or not source_cache_key or streams is None or source_scope not in ("direct", "torrent"):
        return None
    try:
        now = time.time()
        started_at = float(started_at if started_at is not None else now)
        selected = [dict(s) for s in streams if isinstance(s, dict)]
        for stream in selected:
            stream.setdefault("saved_at", now)

        def matches_scope(stream):
            if source_scope == "direct":
                return _is_direct_stream(stream)
            elif source_scope == "torrent":
                return _is_torrent_stream(stream)
            return True

        with _cache_db_lock:
            if abort_event and abort_event.is_set():
                return None
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(source_cache_key),))
            source_row = cursor.fetchone()
            # A later-started refresh for this category has already committed.
            # Do not let an older, slower provider response replace it.
            if source_row and float(source_row[0] or 0) > started_at:
                cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                aggregate_row = cursor.fetchone()
                return json.loads(aggregate_row[0]) if aggregate_row and aggregate_row[0] else []
            cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            previous = json.loads(row[0]) if row and row[0] else []
            preserved = [s for s in previous if isinstance(s, dict) and not matches_scope(s)]
            # A provider-scoped cache may be new while matching cards only
            # exist in the global cache. Seed its hidden category from those
            # matching cards on the first scoped refresh.
            if not preserved and preserved_streams:
                preserved = [
                    dict(s) for s in preserved_streams
                    if isinstance(s, dict) and not matches_scope(s)
                ]
            merged = preserved + selected
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), json.dumps(merged), now - 7201),
            )
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(source_cache_key), json.dumps(selected), started_at),
            )
            conn.commit()
        return merged
    except Exception as e:
        print(f"Error saving partial stream cache: {e}")
        return None

def save_cached_streams_full(cache_key, direct_cache_key, torrent_cache_key, streams, started_at=None, abort_event=None):
    """Atomically save a complete result without overwriting newer source refreshes."""
    if not cache_key or not direct_cache_key or not torrent_cache_key or streams is None:
        return None
    try:
        now = time.time()
        started_at = float(started_at if started_at is not None else now)
        candidates = [dict(s) for s in streams if isinstance(s, dict)]
        for stream in candidates:
            stream.setdefault("saved_at", now)

        def is_direct(stream):
            return _is_direct_stream(stream)

        def is_torrent(stream):
            return _is_torrent_stream(stream)

        with _cache_db_lock:
            if abort_event and abort_event.is_set():
                return None
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            aggregate_row = cursor.fetchone()
            # A newer complete lookup has already won; an older lookup must not
            # replace its result just because slower providers finished later.
            if aggregate_row and float(aggregate_row[0] or 0) > started_at:
                cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                data_row = cursor.fetchone()
                return json.loads(data_row[0]) if data_row and data_row[0] else []

            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(direct_cache_key),))
            direct_row = cursor.fetchone()
            cursor.execute("SELECT updated_at FROM stream_cache WHERE cache_key = ?", (str(torrent_cache_key),))
            torrent_row = cursor.fetchone()
            newer_direct = bool(direct_row and float(direct_row[0] or 0) > started_at)
            newer_torrent = bool(torrent_row and float(torrent_row[0] or 0) > started_at)

            if newer_direct or newer_torrent:
                cursor.execute("SELECT data FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
                data_row = cursor.fetchone()
                previous = json.loads(data_row[0]) if data_row and data_row[0] else []
                if newer_direct:
                    candidates = [s for s in candidates if not is_direct(s)] + [s for s in previous if isinstance(s, dict) and is_direct(s)]
                if newer_torrent:
                    candidates = [s for s in candidates if is_direct(s)] + [s for s in previous if isinstance(s, dict) and not is_direct(s)]

            direct_streams = [s for s in candidates if is_direct(s)]
            torrent_streams = [s for s in candidates if is_torrent(s)]
            if not newer_direct:
                cursor.execute(
                    "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                    (str(direct_cache_key), json.dumps(direct_streams), started_at),
                )
            if not newer_torrent:
                cursor.execute(
                    "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                    (str(torrent_cache_key), json.dumps(torrent_streams), started_at),
                )
            cursor.execute(
                "INSERT OR REPLACE INTO stream_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), json.dumps(candidates), now),
            )
            conn.commit()
        return candidates
    except Exception as e:
        print(f"Error saving full stream cache: {e}")
        return None

def delete_cached_metadata(item_id):
    if not item_id:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM metadata_cache WHERE id = ?", (str(item_id),))
            conn.commit()
    except Exception as e:
        print(f"Error deleting cached metadata: {e}")

def delete_cached_streams(cache_key):
    if not cache_key:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM stream_cache WHERE cache_key = ?", (str(cache_key),))
            conn.commit()
    except Exception as e:
        print(f"Error deleting cached streams: {e}")

_TRAILER_CACHE_PREFIX = "v2:"


def _googlevideo_url_expired(url):
    if "googlevideo.com" not in str(url).lower():
        return False
    try:
        import urllib.parse
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        exp = qs.get("expire", [None])[0]
        return bool(exp) and float(exp) <= time.time()
    except Exception:
        return False


def get_cached_trailer_stream(youtube_id, max_age_hours=24):
    """Returns (video_url, audio_url, user_agent) tuple or None."""
    if not youtube_id:
        return None
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT stream_url, user_agent, updated_at FROM trailer_stream_cache WHERE youtube_id = ?", (str(youtube_id),))
            row = cursor.fetchone()
        if not row or not row[0]:
            return None
        stored, ua, updated_at = row[0], row[1] or "", row[2]
        # Entries without the version prefix are the old low-resolution
        # android muxed streams; re-resolve those.
        if not stored.startswith(_TRAILER_CACHE_PREFIX):
            return None
        data = json.loads(stored[len(_TRAILER_CACHE_PREFIX):])
        video_url = data.get("video") or ""
        audio_url = data.get("audio") or None
        if not video_url or not ua:
            return None
        if _googlevideo_url_expired(video_url) or (audio_url and _googlevideo_url_expired(audio_url)):
            return None
        if (time.time() - updated_at) / 3600 < max_age_hours:
            return (video_url, audio_url, ua)
    except Exception as e:
        print(f"Error reading trailer stream cache: {e}")
    return None

def save_cached_trailer_stream(youtube_id, stream_url, user_agent="", audio_url=None):
    if not youtube_id or not stream_url:
        return
    stored = _TRAILER_CACHE_PREFIX + json.dumps({"video": str(stream_url), "audio": str(audio_url) if audio_url else None})
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO trailer_stream_cache (youtube_id, stream_url, user_agent, updated_at) VALUES (?, ?, ?, ?)",
                (str(youtube_id), stored, str(user_agent or ""), time.time())
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving trailer stream cache: {e}")

def get_cached_subtitles(cache_key, max_age_hours=24):
    if not cache_key:
        return None
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT data, updated_at FROM subtitle_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                updated_at = row[1]
                if (time.time() - updated_at) / 3600 < max_age_hours:
                    return json.loads(row[0])
    except Exception as e:
        print(f"Error reading subtitle cache: {e}")
    return None

def save_cached_subtitles(cache_key, subtitles):
    if not cache_key or subtitles is None:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO subtitle_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                (str(cache_key), json.dumps(subtitles), time.time())
            )
            conn.commit()
    except Exception as e:
        print(f"Error saving subtitle cache: {e}")

def delete_cached_subtitles(cache_key):
    if not cache_key:
        return
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM subtitle_cache WHERE cache_key = ?", (str(cache_key),))
            conn.commit()
    except Exception as e:
        print(f"Error deleting cached subtitles: {e}")

_MEM_CATALOG_CACHE = {}
_MEM_CATALOG_LOCK = threading.Lock()

# Catalog rows are the cards themselves -- title, year, poster URL, genres,
# countries -- so they are kept forever, matching api.METADATA_CACHE_HOURS.
# Re-reading a stored row is free; re-asking an addon or TMDb for the same page
# costs the provider a request and the user a wait. Streams, subtitles and
# trailer resolvers keep their explicit TTLs because those do change.
CATALOG_CACHE_HOURS = None

def _cache_row_is_fresh(age_hours, max_age_hours):
    """False only when the row has a declared TTL and has aged past it."""
    return max_age_hours is None or age_hours < max_age_hours

def get_cached_catalog(cache_key, max_age_hours=CATALOG_CACHE_HOURS, allow_stale=True):
    if not cache_key:
        return None
    now = time.time()
    # 1. Fast in-memory check
    found_data = None
    with _MEM_CATALOG_LOCK:
        if cache_key in _MEM_CATALOG_CACHE:
            data, ts = _MEM_CATALOG_CACHE[cache_key]
            if allow_stale or _cache_row_is_fresh((now - ts) / 3600, max_age_hours):
                found_data = data
            elif not allow_stale:
                del _MEM_CATALOG_CACHE[cache_key]

    if found_data is not None:
        if is_adult_content_hidden():
            from . import api
            # A copy: the filter trims the list it is given, and this one
            # is the cache's own.
            found_data = api.prefilter_kids_safe_items(list(found_data))
        from .api import is_hidden_unreleased
        return [it for it in found_data if not is_hidden_unreleased(it)]

    # 2. SQLite cache check
    try:
        raw_json = None
        updated_at = None
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT data, updated_at FROM catalog_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                updated_at = row[1]
                if allow_stale or _cache_row_is_fresh((now - updated_at) / 3600, max_age_hours):
                    raw_json = row[0]
                elif not allow_stale:
                    try:
                        cursor.execute("DELETE FROM catalog_cache WHERE cache_key = ?", (str(cache_key),))
                        conn.commit()
                    except Exception:
                        pass

        if raw_json:
            data = json.loads(raw_json)
            if not data:
                return None
            try:
                hydrate_items_from_metadata(data)
            except Exception:
                pass
            with _MEM_CATALOG_LOCK:
                while len(_MEM_CATALOG_CACHE) >= 500:
                    _MEM_CATALOG_CACHE.pop(next(iter(_MEM_CATALOG_CACHE)), None)
                _MEM_CATALOG_CACHE[cache_key] = (data, updated_at)
            if is_adult_content_hidden():
                from . import api
                data = api.prefilter_kids_safe_items(list(data))
            from .api import is_hidden_unreleased
            return [it for it in data if not is_hidden_unreleased(it)]
    except Exception as e:
        print(f"Error reading catalog cache: {e}")
    return None

def is_catalog_cache_fresh(cache_key, max_age_hours=CATALOG_CACHE_HOURS):
    """Return True if catalog exists in cache and was updated within max_age_hours.

    ``max_age_hours=None`` means catalog rows are kept forever, so any stored
    row counts as fresh; callers must not schedule a revalidation for it.
    """
    if not cache_key:
        return False
    now = time.time()
    with _MEM_CATALOG_LOCK:
        if cache_key in _MEM_CATALOG_CACHE:
            _, ts = _MEM_CATALOG_CACHE[cache_key]
            if ts and _cache_row_is_fresh((now - ts) / 3600, max_age_hours):
                return True
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("SELECT updated_at FROM catalog_cache WHERE cache_key = ?", (str(cache_key),))
            row = cursor.fetchone()
            if row and row[0]:
                return _cache_row_is_fresh((now - row[0]) / 3600, max_age_hours)
    except Exception:
        pass
    return False

def save_cached_catalog(cache_key, items):
    if not cache_key or not items:
        return
    if is_adult_content_hidden():
        from . import api
        items = [it for it in items if not api.is_adult_item(it)]
    from .api import is_hidden_unreleased
    items = [it for it in items if not is_hidden_unreleased(it)]
    if not items:
        return

    # Pre-enrich items with any existing metadata from metadata_cache
    try:
        hydrate_items_from_metadata(items)
    except Exception:
        pass

    now = time.time()
    with _MEM_CATALOG_LOCK:
        while len(_MEM_CATALOG_CACHE) >= 500:
            _MEM_CATALOG_CACHE.pop(next(iter(_MEM_CATALOG_CACHE)), None)
        _MEM_CATALOG_CACHE[cache_key] = (items, now)

    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            # Index items and genres into metadata_cache and item_genres for instant DB genre filtering
            try:
                meta_batch = []
                genre_batch = []
                enriched_count = 0
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    iid = it.get("id") or it.get("imdb_id")
                    if not iid:
                        continue
                    mtype = it.get("type") or "movie"
                    clean_yr = extract_clean_year(it)
                    if clean_yr and not it.get("year"):
                        it["year"] = clean_yr
                    genres = _extract_metadata_genres(it, mtype)

                    # If this catalog item lacks genres or year, check if metadata_cache already has rich data
                    if not genres or not clean_yr:
                        try:
                            candidates = [str(iid)]
                            if it.get("imdb_id") and str(it["imdb_id"]) not in candidates:
                                candidates.append(str(it["imdb_id"]))
                            for aid in (it.get("alias_ids") or []):
                                if str(aid) not in candidates:
                                    candidates.append(str(aid))

                            for cid in candidates:
                                cur = cursor.execute("SELECT data FROM metadata_cache WHERE id = ?", (cid,))
                                row = cur.fetchone()
                                if row and row[0]:
                                    d = json.loads(row[0])
                                    item_enriched = False
                                    if not genres:
                                        genres = _extract_metadata_genres(d, mtype)
                                    if genres:
                                        it["genres"] = genres
                                        item_enriched = True
                                    if not clean_yr:
                                        d_yr = extract_clean_year(d)
                                        if d_yr:
                                            clean_yr = d_yr
                                            it["year"] = clean_yr
                                            item_enriched = True
                                    desc = d.get("description") or d.get("overview")
                                    if desc and not it.get("description"):
                                        it["description"] = desc
                                        item_enriched = True
                                    if not it.get("imdbRating") and d.get("imdbRating"):
                                        it["imdbRating"] = str(d["imdbRating"])
                                    if not it.get("runtime") and d.get("runtime"):
                                        it["runtime"] = str(d["runtime"])
                                    if not it.get("background") and d.get("background"):
                                        it["background"] = d["background"]
                                    if not it.get("cast") and d.get("cast"):
                                        it["cast"] = list(d["cast"])
                                    if not it.get("videos") and d.get("videos"):
                                        it["videos"] = d["videos"]
                                    if item_enriched:
                                        enriched_count += 1
                                    break
                        except Exception:
                            pass

                    ids_to_batch = [str(iid)]
                    if it.get("imdb_id") and str(it["imdb_id"]) not in ids_to_batch:
                        ids_to_batch.append(str(it["imdb_id"]))
                    for alias_id in it.get("alias_ids") or []:
                        if alias_id and str(alias_id) not in ids_to_batch:
                            ids_to_batch.append(str(alias_id))

                    for bid in ids_to_batch:
                        meta_batch.append((bid, str(mtype), json.dumps(it), now))
                        for norm in genres:
                            genre_batch.append((bid, str(mtype), norm, clean_yr))
                        if not genres and clean_yr:
                            genre_batch.append((bid, str(mtype), "", clean_yr))

                if meta_batch:
                    cursor.executemany("INSERT OR REPLACE INTO metadata_cache VALUES (?, ?, ?, ?)", meta_batch)
                if genre_batch:
                    cursor.executemany("""
                        INSERT INTO item_genres (item_id, media_type, genre, year)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(item_id, genre) DO UPDATE SET
                            year = CASE WHEN excluded.year != '' THEN excluded.year ELSE item_genres.year END,
                            media_type = excluded.media_type
                    """, genre_batch)
                    invalidate_dropdown_caches()
                    _notify_genre_listeners()

                # Save fully enriched items JSON into catalog_cache
                cursor.execute(
                    "INSERT OR REPLACE INTO catalog_cache (cache_key, data, updated_at) VALUES (?, ?, ?)",
                    (str(cache_key), json.dumps(items), now)
                )
            except Exception:
                pass
            conn.commit()
    except Exception as e:
        print(f"Error saving catalog cache: {e}")

def clear_all_cached_catalogs():
    with _MEM_CATALOG_LOCK:
        _MEM_CATALOG_CACHE.clear()
    try:
        with _cache_db_lock:
            conn = _get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM catalog_cache")
            conn.commit()
    except Exception as e:
        print(f"Error clearing all cached catalogs: {e}")



