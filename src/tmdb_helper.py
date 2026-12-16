import os
import time
import re
import urllib.parse
import json
import base64
import threading
import concurrent.futures
import logging
from . import database

def _get_cached_request(*args, **kwargs):
    from .api import _get_cached_request as req
    return req(*args, **kwargs)

# Every response in this module describes a card (TMDb ids, credits, genres,
# companies, collections, seasons) or a poster, so all of them are cached
# forever. Mirrors api.METADATA_CACHE_HOURS, restated here because importing
# api at module level would be circular.
METADATA_CACHE_HOURS = None

# Treat movies shorter than a feature length as shorts. TMDB movie discover
# supports this directly; title search resolves runtime from cached movie details.
MIN_TMDB_MOVIE_RUNTIME_MINUTES = 40


def _runtime_minutes(value):
    """Parse TMDB runtime values while leaving unknown formats unclassified."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    raw = str(value).strip().lower()
    if not raw:
        return None
    clock = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", raw)
    if clock:
        hours, minutes = int(clock.group(1)), int(clock.group(2))
        return float(hours * 60 + minutes) if hours or minutes else None
    hours = re.search(r"(\d+)\s*(?:h|hr|hrs|hour|hours)\b", raw)
    minutes = re.search(r"(\d+)\s*(?:m|min|mins|minute|minutes)\b", raw)
    if hours or minutes:
        total = (int(hours.group(1)) * 60 if hours else 0) + (int(minutes.group(1)) if minutes else 0)
        return float(total) if total > 0 else None
    numeric = re.search(r"\d+(?:\.\d+)?", raw)
    if numeric:
        parsed = float(numeric.group(0))
        return parsed if parsed > 0 else None
    return None


DEFAULT_TMDB_API_KEY = "68e094699525b18a70bab2f86b1fa706"

# Extra per-language discover pages fetched for multi-cinema countries (India,
# Pakistan, Nigeria). Kept small because every entry costs one request per media
# type; each result is cached forever, so the cost is paid once per filter.
_MAX_COUNTRY_LANG_PAGES = 3

# How deep one filter may browse. TMDb caps Discover at 500 pages; each page is
# one request per media type and api.py paces them through the polite catalog
# window, so this is an upper bound and never a preload target: the next page is
# only spent when the user scrolls to the end of the results already shown.
_MAX_DISCOVER_PAGES = 500
# TMDb caps paged endpoints at 500 pages, so network catalogs share the same
# ceiling as the filtered feeds and are still fetched only as the user scrolls.
_MAX_NETWORK_PAGES = 500
# TMDb's search endpoint allows up to 500 pages. Search pages are requested only
# as the user scrolls, so keep the provider's full searchable depth available.
_MAX_TITLE_SEARCH_PAGES = 500

_TMDB_API_KEY_CACHE = {"key": None, "expires": 0.0}
_TMDB_API_KEY_LOCK = threading.Lock()

_RESOLVER_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=6)
import atexit
atexit.register(_RESOLVER_EXECUTOR.shutdown, wait=False, cancel_futures=True)

def is_future_item(item, today_str=None, current_year=None):
    """Check if an item's release date or year is in the future."""
    if not isinstance(item, dict):
        return False
    from datetime import date
    if today_str is None:
        today_str = date.today().isoformat()
    if current_year is None:
        current_year = date.today().year

    # 1. Primary specific date fields (YYYY-MM-DD or ISO timestamp)
    for key in ("release_date", "first_air_date", "released"):
        val = item.get(key)
        if val and isinstance(val, str):
            val = val.strip()
            if len(val) >= 10 and val[:4].isdigit() and val[5:7].isdigit() and val[8:10].isdigit():
                return val[:10] > today_str
            elif len(val) >= 4 and val[:4].isdigit():
                return int(val[:4]) > current_year

    # 2. Fall back to year / releaseInfo
    for key in ("year", "releaseInfo", "release_info"):
        val = item.get(key)
        if val is not None:
            val = str(val).strip()
            if len(val) >= 4 and val[:4].isdigit():
                return int(val[:4]) > current_year

    return False

def hide_unreleased_enabled():
    """User preference "Hide Unreleased Content" (on by default)."""
    try:
        from . import app_prefs
        return bool(app_prefs.get("home_hide_unreleased"))
    except Exception:
        return True


def is_hidden_unreleased(item, today_str=None, current_year=None):
    """True when ``item`` is unreleased and the user hides unreleased titles."""
    return hide_unreleased_enabled() and is_future_item(item, today_str=today_str, current_year=current_year)


def tmdb_original_language(data):
    """TMDB's original_language, unless the title's spoken languages say
    otherwise: some entries carry a wrong original_language (a Univision
    telenovela listed as "en" with only Spanish spoken), so when it is not
    among spoken_languages / languages, the first spoken one wins."""
    if not isinstance(data, dict):
        return ""
    orig = str(data.get("original_language") or "").strip().lower()
    spoken = []
    for sl in data.get("spoken_languages") or []:
        code = sl.get("iso_639_1") if isinstance(sl, dict) else None
        if code and code.lower() not in spoken:
            spoken.append(code.lower())
    for code in data.get("languages") or []:
        if isinstance(code, str) and code.strip() and code.strip().lower() not in spoken:
            spoken.append(code.strip().lower())
    if spoken and orig not in spoken:
        _record_language_fix(data, orig, spoken[0])
        return spoken[0]
    return orig


def original_language_for(item_id, media_type="movie", tmdb_id=None):
    """The title's original language code ("ta") from TMDB, or "".
    Blocking; cached requests."""
    api_key = get_tmdb_api_key()
    if not api_key:
        return ""
    kind = tmdb_kind(media_type)
    tmdb_id = str(tmdb_id or "").strip()
    if tmdb_id.startswith("tmdb:"):
        tmdb_id = tmdb_id[5:].split(":", 1)[0]
    if not tmdb_id.isdigit():
        tmdb_id, kind = resolve_tmdb_ref(item_id, media_type)
        if not tmdb_id:
            return ""
    try:
        data = _get_cached_request(f"https://api.themoviedb.org/3/{kind}/{tmdb_id}?api_key={api_key}",
                                   max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
    except Exception:
        return ""
    return tmdb_original_language(data) if isinstance(data, dict) else ""


def title_info_for(item_id, media_type="movie", tmdb_id=None, title=None, year=None):
    """What tells this title apart from same-named ones, for stream plugins
    that search by name (a Pakistani and an Indian drama both called "Sirf
    Tum"): original language, origin countries, networks, lead cast and the
    first release year. {} when TMDB doesn't know the title. Blocking;
    cached requests."""
    api_key = get_tmdb_api_key()
    if not api_key:
        return {}
    kind = tmdb_kind(media_type)
    tmdb_id = str(tmdb_id or "").strip()
    if tmdb_id.startswith("tmdb:"):
        tmdb_id = tmdb_id[5:].split(":", 1)[0]
    if not tmdb_id.isdigit():
        tmdb_id, kind = resolve_tmdb_ref(item_id, media_type, title, year=year)
        if not tmdb_id:
            return {}
    try:
        data = _get_cached_request(
            f"https://api.themoviedb.org/3/{kind}/{tmdb_id}?api_key={api_key}&append_to_response=credits",
            max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
    except Exception:
        return {}
    if not isinstance(data, dict) or not data.get("id"):
        return {}
    countries = []
    for code in data.get("origin_country") or []:
        if isinstance(code, str) and code.strip() and code.strip().upper() not in countries:
            countries.append(code.strip().upper())
    for pc in data.get("production_countries") or []:
        code = pc.get("iso_3166_1") if isinstance(pc, dict) else None
        if code and code.upper() not in countries:
            countries.append(code.upper())
    cast = [
        c["name"] for c in ((data.get("credits") or {}).get("cast") or [])[:8]
        if isinstance(c, dict) and c.get("name")
    ]
    date = str(data.get("first_air_date") or data.get("release_date") or "")
    return {
        "original_language": tmdb_original_language(data),
        "origin_country": countries,
        "networks": [n["name"] for n in data.get("networks") or [] if isinstance(n, dict) and n.get("name")],
        "cast": cast,
        "year": date[:4] if re.fullmatch(r"\d{4}", date[:4]) else "",
    }


def _record_language_fix(data, wrong, right):
    """Store a corrected original language so catalog pages (which only see
    TMDB's list data) can use it too."""
    tmdb_id = data.get("id")
    if not tmdb_id:
        return
    kind = "tv" if ("first_air_date" in data or "number_of_seasons" in data or "name" in data and "title" not in data) else "movie"
    imdb = (data.get("external_ids") or {}).get("imdb_id") or data.get("imdb_id")
    try:
        database.record_tmdb_language_fix(kind, tmdb_id, wrong, right, [imdb] if imdb else [])
    except Exception:
        pass


def _apply_language_fixes(items, lang_code=None):
    """Give catalog items their corrected original language, and drop those
    that a language filter (lang_code) no longer matches."""
    keys = {}
    for it in items:
        iid = str(it.get("id") or "")
        if iid.startswith("tmdb:"):
            kind = "tv" if it.get("type") == "series" else "movie"
            keys[f"{kind}:{iid[5:]}"] = it
    fixes = database.get_tmdb_language_fixes(list(keys)) if keys else {}
    if not fixes:
        return items
    dropped = set()
    for key, code in fixes.items():
        it = keys[key]
        if lang_code and code != str(lang_code).lower():
            dropped.add(id(it))
            continue
        it["original_language"] = code
        it["language"] = database.LANGUAGE_CODE_MAP.get(code) or it.get("language") or ""
    return [it for it in items if id(it) not in dropped]


def get_tmdb_api_key():
    import os
    import time as _time
    env_key = os.environ.get("TMDB_API_KEY")
    if env_key:
        return env_key
    # Called by nearly every fetch helper; the addon list only changes when
    # the user edits addons, so a short TTL cache avoids a DB scan + regex
    # on every metadata request.
    now = _time.time()
    with _TMDB_API_KEY_LOCK:
        if _TMDB_API_KEY_CACHE["key"] and now < _TMDB_API_KEY_CACHE["expires"]:
            return _TMDB_API_KEY_CACHE["key"]
        try:
            for addon in database.get_addons():
                m_url = addon.get("manifest_url", "")
                if "tmdb" in m_url.lower():
                    match = re.search(r'/([a-fA-F0-9]{32})/', m_url)
                    if match:
                        _TMDB_API_KEY_CACHE["key"] = match.group(1)
                        _TMDB_API_KEY_CACHE["expires"] = now + 60
                        return match.group(1)
        except Exception:
            pass
        return DEFAULT_TMDB_API_KEY

_PROVIDER_B64_ID_RE = re.compile(r"^dsx:[a-z]+:([A-Za-z0-9+/_=-]+)")
_TMDB_META_ADDON = "https://94c8cb9f702d-tmdb-addon.baby-beamup.club"

def _decode_provider_item_id(item_id):
    """Decode provider-specific IDs that embed metadata as base64 JSON.

    DesiFlix IDs look like ``dsx:c:<base64>`` (catalog) or ``dsx:e:<base64>:S:E``
    (episode). The payload holds the TMDB key (``#m<id>`` for movies, ``#t<id>``
    for series), a title and, for episodes, the season/episode pair. Without
    decoding, no IMDb/TMDB ID exists for the item, so addons that only accept
    ``tt``/``tmdb:`` (Torrentio, TorrentsDB, Pipe, ...) are never queried.
    """
    if not item_id:
        return None
    match = _PROVIDER_B64_ID_RE.match(str(item_id))
    if not match:
        return None
    b64 = match.group(1)
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_").decode("utf-8", "ignore"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None

    info = {}
    key_match = re.match(r"^#([a-z])(\d+)$", str(payload.get("k") or ""))
    if key_match:
        info["tmdb_id"] = key_match.group(2)
        info["tmdb_type"] = "movie" if key_match.group(1) == "m" else "tv"

    title = payload.get("t") or payload.get("o")
    if isinstance(title, str) and title.strip():
        info["title"] = title.strip()

    seasons = payload.get("se")
    if isinstance(seasons, (list, tuple)) and len(seasons) >= 2:
        try:
            info["season"] = int(seasons[0])
            info["episode"] = int(seasons[1])
        except (TypeError, ValueError):
            pass

    kind = str(payload.get("s") or "").lower()
    if info.get("season") is not None or kind in ("web", "series", "tv"):
        info["media_type"] = "series"
    elif info.get("tmdb_type") == "movie":
        info["media_type"] = "movie"

    return info or None

def normalize_title_variants(title):
    """Generate title variants for resilient searching across IMDb and TMDB.
    Handles concatenated words/camelCase ('KeTop' -> 'Ke Top'),
    'percent' <-> '%', and digit/word boundaries.
    """
    if not title:
        return []
    title = str(title).strip()
    variants = [title]
    # Split camelCase and joined words like 'KeTop' -> 'Ke Top'
    spaced = re.sub(r'([a-z])([A-Z])', r'\1 \2', title)
    spaced = re.sub(r'([a-zA-Z])(\d)', r'\1 \2', spaced)
    spaced = re.sub(r'(\d)([a-zA-Z])', r'\1 \2', spaced)
    spaced = re.sub(r'\s+', ' ', spaced).strip()
    if spaced not in variants:
        variants.append(spaced)
    for base in [title, spaced]:
        percent_sub = re.sub(r'\bpercent\b', '%', base, flags=re.I).strip()
        if percent_sub not in variants:
            variants.append(percent_sub)
        word_percent = re.sub(r'%', 'percent', base).strip()
        if word_percent not in variants:
            variants.append(word_percent)
    return variants

def is_similar_title(t1, t2):
    """Check if two titles refer to the same media item, avoiding false positives."""
    if not t1 or not t2:
        return False
    w1 = set(re.findall(r'\w+', str(t1).lower()))
    w2 = set(re.findall(r'\w+', str(t2).lower()))
    if not w1 or not w2:
        return False
    # Stopwords in English / Hindi / common serial markers
    stop = {"the", "a", "an", "and", "of", "in", "to", "ke", "ka", "ki", "hai", "se", "ek", "percent"}
    w1_sig = w1 - stop
    w2_sig = w2 - stop
    if not w1_sig or not w2_sig:
        return bool(w1 & w2)
    overlap = len(w1_sig & w2_sig)
    return (overlap / max(len(w1_sig), len(w2_sig))) >= 0.75

def _tmdb_id_to_imdb(tmdb_id, tmdb_type="movie"):
    """Map a TMDB numeric ID to an IMDb ``tt`` ID."""
    if not tmdb_id:
        return None
    tmdb_type = "tv" if tmdb_type == "tv" else "movie"
    api_key = get_tmdb_api_key()
    if api_key:
        try:
            find_url = f"https://api.themoviedb.org/3/{tmdb_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids"
            data = _get_cached_request(find_url, max_age_hours=METADATA_CACHE_HOURS, timeout=3.0)
            imdb = (data or {}).get("imdb_id") or ((data or {}).get("external_ids") or {}).get("imdb_id")
            if imdb and str(imdb).startswith("tt"):
                return str(imdb)
        except Exception:
            pass
    try:
        c_type = "series" if tmdb_type == "tv" else "movie"
        addon_url = f"{_TMDB_META_ADDON}/meta/{c_type}/tmdb:{tmdb_id}.json"
        data = _get_cached_request(addon_url, max_age_hours=METADATA_CACHE_HOURS, timeout=3.0)
        imdb = ((data or {}).get("meta") or {}).get("imdb_id")
        if imdb and str(imdb).startswith("tt"):
            return str(imdb)
    except Exception:
        pass
    return None

def resolve_to_imdb_id(imdb_id, media_type, title=None):
    """
    Resolves a TMDB ID or raw ID to an IMDB ID using multiple fallback strategies.
    If the ID is already an IMDB ID, returns it clean (tt...).
    """
    if isinstance(imdb_id, list):
        return [resolve_to_imdb_id(i, media_type, title) for i in imdb_id]
        
    if not imdb_id and not title:
        return None

    orig_id = str(imdb_id).strip() if imdb_id else None

    if imdb_id:
        str_id = str(imdb_id).strip()
        if str_id.startswith("ctmdb."):
            return str_id
        if str_id.startswith("tt"):
            return str_id.split(":")[0]
        if str_id.startswith("tpb_ctl:"):
            try:
                raw_b64 = str_id.split("tpb_ctl:", 1)[1]
                payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
                p_url = payload.get("poster", "")
                tt_match = re.search(r'\b(tt\d{7,8})\b', p_url)
                if tt_match:
                    return tt_match.group(1)
            except Exception:
                pass
        tt_match = re.search(r'\b(tt\d{7,8})\b', str_id)
        if tt_match:
            return tt_match.group(1)

    custom_info = _decode_provider_item_id(imdb_id)
    if custom_info:
        media_type = custom_info.get("media_type") or media_type
        if custom_info.get("tmdb_id"):
            resolved = _tmdb_id_to_imdb(custom_info["tmdb_id"], custom_info.get("tmdb_type"))
            if resolved:
                return resolved
        title = title or custom_info.get("title")

    is_tmdb = False
    if imdb_id and not custom_info:
        str_id = str(imdb_id).strip()
        if str_id.startswith("bolly:") or str_id.startswith("hub:"):
            is_tmdb = True
            if ":s:" in str_id:
                media_type = "series"
            elif ":m:" in str_id:
                media_type = "movie"
        else:
            is_tmdb = str_id.startswith("tmdb:") or str_id.isdigit()
        if not is_tmdb:
            return str_id
        
    resolved_id = None
    c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
    
    # 1. Try official TMDB API (only for genuine TMDB IDs)
    if is_tmdb and imdb_id:
        try:
            tmdb_api_key = get_tmdb_api_key()
            if tmdb_api_key:
                tmdb_id = str(imdb_id).split(":")[-1] if ":" in str(imdb_id) else str(imdb_id).split(".")[-1]
                tmdb_type = "tv" if c_type == "series" else "movie"
                tmdb_url = f"https://api.themoviedb.org/3/{tmdb_type}/{tmdb_id}?api_key={tmdb_api_key}&append_to_response=external_ids"
                
                tmdb_data = _get_cached_request(tmdb_url, max_age_hours=METADATA_CACHE_HOURS)
                if tmdb_data and "external_ids" in tmdb_data:
                    resolved_id = tmdb_data["external_ids"].get("imdb_id")
        except Exception:
            pass
            
        # 2. Try the public Stremio TMDB addon
        if not resolved_id:
            try:
                tmdb_id = str(imdb_id).split(":")[-1] if ":" in str(imdb_id) else str(imdb_id).split(".")[-1]
                addon_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{c_type}/tmdb:{tmdb_id}.json"
                addon_data = _get_cached_request(addon_url, max_age_hours=METADATA_CACHE_HOURS)
                if addon_data and "meta" in addon_data:
                    resolved_id = addon_data["meta"].get("imdb_id")
            except Exception:
                pass

    # 3. Fallback: Search by title across Cinemeta, IMDb suggestions, and TMDB
    if not resolved_id and title and title != "Loading...":
        variants = normalize_title_variants(title)

        # 3a. Cinemeta search
        for v in variants:
            try:
                search_url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={urllib.parse.quote(v)}.json"
                search_data = _get_cached_request(search_url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.0)
                if search_data and "metas" in search_data:
                    for m in search_data["metas"]:
                        m_id = m.get("imdb_id") or m.get("id", "")
                        m_name = m.get("name", "")
                        if str(m_id).startswith("tt") and is_similar_title(v, m_name):
                            resolved_id = m_id
                            break
                if resolved_id:
                    break
            except Exception:
                pass

        # 3b. IMDb suggestion API
        if not resolved_id:
            for v in variants:
                try:
                    clean = re.sub(r'[^a-zA-Z0-9]', '_', v).lower()
                    clean = re.sub(r'_+', '_', clean).strip('_')
                    if not clean:
                        continue
                    first_char = clean[0]
                    imdb_url = f"https://v3.sg.media-imdb.com/suggestion/{first_char}/{urllib.parse.quote(clean)}.json"
                    req = urllib.request.Request(imdb_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'})
                    with urllib.request.urlopen(req, timeout=2.5) as response:
                        s_data = json.loads(response.read().decode('utf-8', errors='ignore'))
                        if s_data and "d" in s_data:
                            for item in s_data["d"]:
                                m_id = item.get("id", "")
                                m_name = item.get("l", "")
                                if str(m_id).startswith("tt") and is_similar_title(v, m_name):
                                    resolved_id = m_id
                                    break
                    if resolved_id:
                        break
                except Exception:
                    pass

        # 3c. TMDB search
        if not resolved_id:
            api_key = get_tmdb_api_key()
            if api_key:
                tmdb_media_type = "tv" if c_type == "series" else "movie"
                for v in variants:
                    try:
                        tmdb_search_url = f"https://api.themoviedb.org/3/search/{tmdb_media_type}?api_key={api_key}&query={urllib.parse.quote(v)}"
                        t_data = _get_cached_request(tmdb_search_url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.5)
                        if t_data and t_data.get("results"):
                            for res0 in t_data["results"]:
                                r_name = res0.get("name") or res0.get("title") or ""
                                if is_similar_title(v, r_name):
                                    t_id = res0.get("id")
                                    if t_id:
                                        resolved_id = _tmdb_id_to_imdb(str(t_id), tmdb_media_type) or f"tmdb:{t_id}"
                                        break
                        if resolved_id:
                            break
                    except Exception:
                        pass
            
    return resolved_id or orig_id

def resolve_all_provider_ids(item_id, media_type="movie", title=None):
    """
    Returns a list of all distinct provider IDs (IMDB tt..., TMDB, DesiFlix dsx:...)
    for the given media item so all stream addons (Torrentio, Castle, DesiFlix, etc.) can be queried.
    Optimized to only perform network lookups if at least one installed stream addon requires that ID prefix.
    """
    ids = set()
    if isinstance(item_id, list):
        for i in item_id:
            if i: ids.add(str(i))
    elif item_id:
        ids.add(str(item_id))

    # Add TMDB format if item starts with bolly: or hub:
    for single_id in list(ids):
        str_s = str(single_id)
        if str_s.startswith("bolly:") or str_s.startswith("hub:"):
            tmdb_num = str_s.split(":")[-1]
            if tmdb_num.isdigit():
                ids.add(f"tmdb:{tmdb_num}")
                if ":s:" in str_s:
                    media_type = "series"
                elif ":m:" in str_s:
                    media_type = "movie"

    # Decode provider-encoded IDs (e.g. DesiFlix dsx:c:<base64 JSON>) so the
    # embedded TMDB id can be offered to addons that do not understand dsx:.
    for single_id in list(ids):
        info = _decode_provider_item_id(single_id)
        if not info:
            continue
        if info.get("tmdb_id"):
            ids.add(f"tmdb:{info['tmdb_id']}")
        if info.get("media_type"):
            media_type = info["media_type"]
        if not title and info.get("title"):
            title = info["title"]

    # Determine what prefixes are actually needed by installed stream addons
    installed_addons = [a for a in database.get_addons() if a.get("enabled", True) and not a.get("manifest_url", "").startswith("builtin://")]
    needed_prefixes = set()
    for a in installed_addons:
        prefixes = a.get("idPrefixes")
        if prefixes:
            for p in prefixes:
                needed_prefixes.add(str(p).lower())
        else:
            # Addon with no idPrefixes might support any prefix or default tt
            needed_prefixes.add("tt")

    has_enabled_plugins = False
    try:
        from . import plugins
        if plugins.is_plugins_enabled() and len(plugins.get_enabled_scrapers_for_type(media_type or "movie")) > 0:
            has_enabled_plugins = True
    except Exception:
        has_enabled_plugins = False

    needs_tmdb = has_enabled_plugins or any(p.startswith("tmdb") for p in needed_prefixes)
    has_tt = any(str(i).startswith("tt") for i in ids)

    # If we already have tt... and don't need tmdb, return immediately!
    if has_tt and not needs_tmdb:
        return list(ids)

    def task_imdb():
        res = resolve_to_imdb_id(item_id, media_type, title)
        if isinstance(res, list): return res
        return [res] if res else []

    def _title_match(metas, t_lower):
        # A contained match such as "Escape" -> "Escape Room" can select a
        # different film. Stream ID resolution only accepts an exact title.
        for m in metas:
            m_id = m.get("imdb_id") or m.get("id", "")
            if not str(m_id).startswith("tt"):
                continue
            m_name = str(m.get("name", "")).strip().lower()
            if not m_name:
                continue
            if m_name == t_lower:
                return str(m_id)
        return None

    def task_tt():
        has_tt_curr = any(str(i).startswith("tt") for i in ids)
        if not has_tt_curr and title and title != "Loading...":
            try:
                c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
                search_url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={urllib.parse.quote(title)}.json"
                data = _get_cached_request(search_url, max_age_hours=METADATA_CACHE_HOURS, timeout=3.0)
                if data and "metas" in data:
                    matched = _title_match(data["metas"], str(title).strip().lower())
                    if matched:
                        return [matched]
            except Exception:
                pass
        return []

    def task_tmdb(current_ids):
        if not needs_tmdb:
            return []
        res = []
        has_tmdb = any(str(i).startswith("tmdb:") for i in current_ids)
        if not has_tmdb:
            tt_id = next((i for i in current_ids if str(i).startswith("tt")), None)
            root_tt_id = str(tt_id).split(":")[0] if tt_id else None
            if root_tt_id:
                try:
                    found_id, found_kind = resolve_tmdb_ref(root_tt_id, media_type, title)
                    if found_id:
                        # Addons look tmdb:<n> up as the requested kind; the
                        # other kind's number would be another title.
                        if found_kind == tmdb_kind(media_type):
                            res.append(f"tmdb:{found_id}")
                        return res
                except Exception:
                    pass
                try:
                    c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
                    meta_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{c_type}/{root_tt_id}.json"
                    meta_data = _get_cached_request(meta_url, max_age_hours=METADATA_CACHE_HOURS, timeout=3.0)
                    if meta_data and "meta" in meta_data:
                        t_id = meta_data["meta"].get("id")
                        if t_id and str(t_id).startswith("tmdb:"):
                            res.append(str(t_id))
                except Exception:
                    pass
            # Title searches only without an IMDb id: with one, a same-name
            # title found by search is not proven to be this one.
            if not res and not root_tt_id and title and title != "Loading...":
                try:
                    direct_tmdb = resolve_to_tmdb_id(None, media_type, title)
                    if direct_tmdb:
                        res.append(f"tmdb:{direct_tmdb}")
                        return res
                except Exception:
                    pass
                try:
                    c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
                    search_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/catalog/{c_type}/tmdb.top/search={urllib.parse.quote(title)}.json"
                    search_data = _get_cached_request(search_url, max_age_hours=METADATA_CACHE_HOURS, timeout=3.0)
                    if search_data and "metas" in search_data:
                        metas = search_data["metas"]
                        target_name = str(title).strip().casefold()
                        exact = next((m for m in metas if str(m.get("name") or m.get("title") or "").strip().casefold() == target_name), None)
                        if exact:
                            m_id = exact.get("id")
                            if m_id and str(m_id).startswith("tmdb:"):
                                res.append(str(m_id))
                        if not exact:
                            for m in metas:
                                m_id = m.get("id")
                                m_name = m.get("name") or m.get("title") or ""
                                if m_id and str(m_id).startswith("tmdb:") and is_similar_title(title, m_name):
                                    res.append(str(m_id))
                                    break
                except Exception:
                    pass
        return res

    try:
        futures = [_RESOLVER_EXECUTOR.submit(task_imdb), _RESOLVER_EXECUTOR.submit(task_tt)]
        if needs_tmdb and not any(str(i).startswith("tmdb:") for i in ids):
            futures.append(_RESOLVER_EXECUTOR.submit(task_tmdb, list(ids)))
        # One bounded wait instead of a short per-future timeout: the HTTP
        # requests themselves allow up to 3s, so a 1.5s result() timeout used
        # to silently discard slow but successful lookups.
        done, _pending = concurrent.futures.wait(futures, timeout=5.0)
        # Apply the exact resolver first: the Cinemeta title search is only a
        # fallback and must not add a different tt id ("Escape" -> "Escape
        # Room") when the item's own id already resolved cleanly.
        for f in futures:
            if f not in done and not f.done():
                continue
            try:
                results = f.result()
            except Exception:
                continue
            for r in results or []:
                if not r:
                    continue
                if f is futures[1] and any(str(i).startswith("tt") for i in ids):
                    continue
                ids.add(str(r))
    except RuntimeError:
        pass

    result_list = []
    if isinstance(item_id, list):
        for i in item_id:
            if str(i) in ids and str(i) not in result_list:
                result_list.append(str(i))
    elif item_id and str(item_id) in ids:
        result_list.append(str(item_id))

    for i in ids:
        if i not in result_list:
            result_list.append(i)

    return result_list


def _title_language_hints(title):
    """ISO 639-1 codes of the languages a release name lists, e.g.
    'Cult (2026) Dual Audio [Hindi + Kannada]' -> {'hi', 'kn'}. Full names
    only: two-letter words in a title are not taken as codes."""
    codes = set()
    for word in re.findall(r"[A-Za-z]{3,}", str(title or "")):
        code = database.LANGUAGE_NAME_TO_CODE.get(word.casefold())
        if code:
            codes.add(code)
    if "zh" in codes:
        codes.add("cn")  # TMDb tags Cantonese films "cn"
    return codes


def _rank_exact_title_results(results, wanted_title, language_hints):
    """Order equal-looking TMDb matches for one title.

    `title_key` drops punctuation, so '#Cult' (Telugu) and 'Cult' (Kannada)
    both match 'Cult' and TMDb's order (popularity) picked the wrong film. A
    language the release name lists comes first (a Hindi dub of '#Cult' would
    say Telugu), then the literal spelling, then TMDb's order.
    """
    wanted = str(wanted_title or "").strip().casefold()

    def key(item):
        index, result = item
        lang_ok = bool(language_hints) and result.get("original_language") in language_hints
        literal = any(
            str(result.get(k) or "").strip().casefold() == wanted
            for k in ("title", "name", "original_title", "original_name")
        )
        return (not lang_ok, not literal, index)

    return [r for _i, r in sorted(enumerate(results), key=key)]


def _clean_imdb_id(item_id):
    """The IMDb ``tt`` id an item id names (``tt123:1:2``, or embedded), else None."""
    str_id = str(item_id or "").strip()
    if str_id.startswith("tt"):
        return str_id.split(":")[0]
    tt_match = re.search(r'\b(tt\d{7,8})\b', str_id)
    return tt_match.group(1) if tt_match else None


def tmdb_kind(media_type):
    """'tv' for series-like app types, else 'movie'."""
    return "tv" if str(media_type or "").lower() in ("series", "anime", "tv", "tvshow") else "movie"


# TMDb returns only videos in the request's language (English) unless asked
# for more, so Indian, East Asian and European titles, whose trailers are
# tagged with their own language, came back with none.
TMDB_VIDEO_LANGUAGES = (
    "en,null,hi,ta,te,ml,kn,bn,mr,pa,gu,ur,ja,ko,zh,"
    "es,fr,de,it,pt,ru,tr,th,id,ar,fa,pl,nl,sv"
)
TMDB_VIDEO_LANGUAGE_PARAM = f"&include_video_language={TMDB_VIDEO_LANGUAGES}"


def pick_tmdb_trailer_key(videos, original_language=None):
    """YouTube key of the best TMDb trailer: a Trailer before a Teaser, and
    within each English first, then the title's own language, then any."""
    orig = str(original_language or "").strip().lower()

    def rank(v):
        lang = str(v.get("iso_639_1") or "").lower()
        lang_rank = 0 if lang == "en" else (1 if orig and lang == orig else 2)
        return (0 if v.get("type") == "Trailer" else 1, lang_rank, 0 if v.get("official") else 1)

    candidates = [
        v for v in (videos or [])
        if isinstance(v, dict) and v.get("site") == "YouTube"
        and v.get("type") in ("Trailer", "Teaser") and v.get("key")
    ]
    if not candidates:
        return None
    return min(candidates, key=rank)["key"]


def fetch_tmdb_trailer_key(tmdb_id, media_type="movie"):
    """YouTube key of a title's trailer from TMDb's videos endpoint, or None."""
    api_key = get_tmdb_api_key()
    if not tmdb_id or not api_key:
        return None
    kind = tmdb_kind(media_type)
    try:
        url = (f"https://api.themoviedb.org/3/{kind}/{tmdb_id}/videos"
               f"?api_key={api_key}{TMDB_VIDEO_LANGUAGE_PARAM}")
        data = _get_cached_request(url, max_age_hours=24, timeout=5.0)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return pick_tmdb_trailer_key(data.get("results") or [])


def find_tmdb_by_imdb(imdb_id, media_type="movie", max_age_hours=168):
    """(tmdb id, 'movie'|'tv') for an IMDb id via TMDB /find, else (None, None).

    /find is authoritative: an IMDb id names exactly one TMDB title, so a
    result of the other kind (the caller thought "series", TMDB says movie)
    is still the right one and is returned with its real kind.
    """
    clean_tt = _clean_imdb_id(imdb_id)
    api_key = get_tmdb_api_key()
    if not clean_tt or not api_key:
        return None, None
    try:
        find_url = f"https://api.themoviedb.org/3/find/{clean_tt}?api_key={api_key}&external_source=imdb_id"
        data = _get_cached_request(find_url, max_age_hours=max_age_hours)
    except Exception:
        data = None
    if not isinstance(data, dict):
        return None, None
    wanted = tmdb_kind(media_type)
    order = [wanted, "movie" if wanted == "tv" else "tv"]
    for kind in order:
        results = data.get(f"{kind}_results") or []
        if results and results[0].get("id"):
            return str(results[0]["id"]), kind
    return None, None


def resolve_tmdb_ref(item_id, media_type="movie", title=None, year=None):
    """(tmdb id, 'movie'|'tv') for an item id (IMDb tt..., raw digits,
    tmdb:..., ctmdb...., provider ids) or title; (None, kind) if unknown.

    An IMDb id is resolved through TMDB /find across both movie and TV. If
    that finds nothing, a title search may stand in, but only a candidate
    whose own IMDb id matches is accepted: a same-name title of the other
    kind (say the Thai series "Oh My Ghost" for the 2022 Tamil film) must
    never be taken for it.
    """
    c_type = tmdb_kind(media_type)
    if not item_id and not title:
        return None, c_type

    str_id = str(item_id or "").strip()
    if str_id.startswith("tmdb:"):
        num = str_id.split("tmdb:")[-1].split(":")[0]
        if num.isdigit():
            return num, c_type
    if str_id.startswith("ctmdb."):
        num = str_id.split(".")[-1]
        if num.isdigit():
            return num, c_type
    if (str_id.startswith("bolly:") or str_id.startswith("hub:")) and ":" in str_id:
        num = str_id.split(":")[-1]
        if num.isdigit():
            if ":s:" in str_id:
                c_type = "tv"
            elif ":m:" in str_id:
                c_type = "movie"
            return num, c_type
    if str_id.isdigit():
        return str_id, c_type

    custom_info = _decode_provider_item_id(item_id)
    if custom_info:
        if custom_info.get("media_type"):
            media_type = custom_info["media_type"]
            c_type = tmdb_kind(media_type)
        if custom_info.get("tmdb_id"):
            kind = custom_info.get("tmdb_type")
            return str(custom_info["tmdb_id"]), (kind if kind in ("movie", "tv") else c_type)
        if not title and custom_info.get("title"):
            title = custom_info["title"]

    api_key = get_tmdb_api_key()
    clean_tt = _clean_imdb_id(str_id)
    if clean_tt:
        found_id, found_kind = find_tmdb_by_imdb(clean_tt, media_type)
        if found_id:
            return found_id, found_kind

    year_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(year or ""))
    expected_year = year_match.group(1) if year_match else None

    def result_year(result):
        release_date = result.get("release_date") or result.get("first_air_date") or ""
        return str(release_date)[:4] if len(str(release_date)) >= 4 else ""

    def title_key(value):
        return " ".join(re.findall(r"\w+", str(value or "").casefold()))

    def candidates(kind, v):
        """Search results for ``v`` in TMDB order of preference: exact title
        (and year) first, then similar titles of a compatible year."""
        search_url = f"https://api.themoviedb.org/3/search/{kind}?api_key={api_key}&query={urllib.parse.quote(v)}"
        data = _get_cached_request(search_url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.5)
        results = (data or {}).get("results") or []
        exact_results = [
            result for result in results
            if title_key(result.get("name") or result.get("title")) == title_key(v)
            and (not expected_year or not result_year(result) or result_year(result) == expected_year)
        ]
        out = [r for r in _rank_exact_title_results(exact_results, v, _title_language_hints(v)) if r.get("id")]
        for res0 in results:
            if not res0.get("id") or res0 in out:
                continue
            if expected_year and result_year(res0) and result_year(res0) != expected_year:
                continue
            if is_similar_title(v, res0.get("name") or res0.get("title") or ""):
                out.append(res0)
        return out

    # Search by title as fallback with title variants. Prefer exact title/year
    # results and reject known year mismatches before considering fuzzy matches.
    if title and title != "Loading..." and api_key:
        variants = normalize_title_variants(title)
        if clean_tt:
            # The IMDb id is known: either kind may hold it, and a candidate
            # counts only when TMDB links it back to that same IMDb id.
            kinds = [c_type, "movie" if c_type == "tv" else "tv"]
            checked = set()
            for kind in kinds:
                for v in variants:
                    try:
                        for res0 in candidates(kind, v)[:5]:
                            key = (kind, str(res0["id"]))
                            if key in checked:
                                continue
                            checked.add(key)
                            if _tmdb_id_to_imdb(str(res0["id"]), kind) == clean_tt:
                                return str(res0["id"]), kind
                    except Exception:
                        pass
            return None, c_type
        for v in variants:
            try:
                found = candidates(c_type, v)
                if found:
                    return str(found[0]["id"]), c_type
            except Exception:
                pass

    return None, c_type


def resolve_tmdb_id_for_kind(item_id, media_type="movie", title=None, year=None):
    """The TMDB id for a lookup that will be made as ``media_type`` (stream
    providers take a bare TMDB number plus movie / tv), or None when TMDB
    files the title under the other kind: tv/<a movie's id> is another title."""
    tmdb_id, kind = resolve_tmdb_ref(item_id, media_type, title, year=year)
    if tmdb_id and kind != tmdb_kind(media_type):
        print(f"[TMDB] {item_id!r} is TMDB {kind}/{tmdb_id}, not a {tmdb_kind(media_type)}: "
              "no TMDB id for this lookup")
        return None
    return tmdb_id


def resolve_to_tmdb_id(item_id, media_type="movie", title=None, year=None):
    """
    Resolves an item_id (IMDB tt..., raw digits, tmdb:..., ctmdb....) or title to a numeric TMDB ID.
    Returns string of digits (e.g. '550') or None. The id may be of the
    other kind than ``media_type`` says (an IMDb id TMDB files as a movie);
    use resolve_tmdb_ref() when building /movie or /tv URLs.
    """
    return resolve_tmdb_ref(item_id, media_type, title, year=year)[0]


def _tmdb_page_extras(data, c_type, tmdb_id):
    """Title logo, TMDB rating and recommendations from a details response
    fetched with append_to_response=images,recommendations."""
    extras = {"logo": None, "tmdb_rating": None, "tmdb_id": tmdb_id, "tmdb_type": c_type,
              "tmdb_type": c_type, "recommendations": []}
    logos = (data.get("images") or {}).get("logos") or []
    if logos:
        def logo_rank(lg):
            lang = lg.get("iso_639_1")
            # English first, then language-neutral, then anything; best voted.
            return (0 if lang == "en" else 1 if not lang else 2, -(lg.get("vote_average") or 0))
        best = sorted(logos, key=logo_rank)[0]
        if best.get("file_path"):
            extras["logo"] = f"https://image.tmdb.org/t/p/w500{best['file_path']}"
    try:
        vote = float(data.get("vote_average") or 0)
        if vote > 0 and int(data.get("vote_count") or 0) > 0:
            extras["tmdb_rating"] = f"{vote:.1f}"
    except (TypeError, ValueError):
        pass
    app_type = "series" if c_type == "tv" else "movie"
    for entry in ((data.get("recommendations") or {}).get("results") or [])[:20]:
        rid = entry.get("id")
        poster_path = entry.get("poster_path")
        if not rid or not poster_path:
            continue
        title = (entry.get("title") or entry.get("name") or "").strip()
        date = entry.get("release_date") or entry.get("first_air_date") or ""
        backdrop = entry.get("backdrop_path")
        try:
            rating = round(float(entry.get("vote_average") or 0), 1) or None
        except (TypeError, ValueError):
            rating = None
        poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
        extras["recommendations"].append({
            "id": f"tmdb:{rid}",
            "raw_id": rid,
            "title": title,
            "name": title,
            "type": app_type,
            "media_type": app_type,
            "poster": poster,
            "medium_cover_image": poster,
            "background": f"https://image.tmdb.org/t/p/w780{backdrop}" if backdrop else "",
            "year": date[:4] if len(date) >= 4 else "",
            "rating": rating,
            "overview": (entry.get("overview") or "").strip(),
            "description": (entry.get("overview") or "").strip(),
            "adult": bool(entry.get("adult")),
            "original_language": entry.get("original_language") or "",
            "genre_ids": entry.get("genre_ids") or [],
        })
    return extras


def fetch_credits_and_companies(item_id, media_type="movie", title=None):
    """
    Fetches cast members, crew (directors, creators, writers), production companies,
    and networks for the given media item from TMDB.
    Returns:
      {
        "cast": [{"id": int, "name": str, "character": str, "photo": str}, ...],
        "crew": [{"id": int, "name": str, "job": str, "photo": str}, ...],
        "production_companies": [{"id": int, "name": str, "logo": str}, ...],
        "networks": [{"id": int, "name": str, "logo": str}, ...]
      }
    """
    empty_result = {
        "cast": [],
        "crew": [],
        "production_companies": [],
        "networks": [],
        "logo": None,
        "tmdb_rating": None,
        "recommendations": [],
    }

    # The kind comes from TMDB itself: an IMDb id the caller opened as a
    # series may be a movie on TMDB (and vice versa).
    tmdb_id, c_type = resolve_tmdb_ref(item_id, media_type, title)
    if not tmdb_id:
        return empty_result

    api_key = get_tmdb_api_key()
    if not api_key:
        return empty_result

    try:
        if c_type == "tv":
            url = (f"https://api.themoviedb.org/3/tv/{tmdb_id}?api_key={api_key}"
                   "&append_to_response=aggregate_credits,credits,images,recommendations"
                   "&include_image_language=en,null")
            # Credits + every image + recommendations: a big response that a
            # 3 s timeout cuts off for popular titles. This runs off the UI thread.
            data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS, timeout=10.0)
            if not data:
                return empty_result

            # 1. Crew (Creators, Directors, Writers, EPs)
            crew = []
            seen_crew = set()
            # TV creators
            for creator in data.get("created_by", []):
                cid = creator.get("id")
                cname = creator.get("name", "").strip()
                if cid and cname and cid not in seen_crew:
                    seen_crew.add(cid)
                    prof = creator.get("profile_path")
                    crew.append({
                        "id": cid,
                        "name": cname,
                        "job": "Creator",
                        "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                    })

            # Additional TV crew from aggregate or standard credits
            raw_crew = data.get("aggregate_credits", {}).get("crew", []) or data.get("credits", {}).get("crew", [])

            def get_tv_crew_info(m):
                jobs = m.get("jobs", [])
                if jobs and isinstance(jobs, list):
                    for target_job in ["Director", "Writer", "Executive Producer"]:
                        for j in jobs:
                            if j.get("job") == target_job:
                                return target_job, j.get("episode_count", 0)
                    return jobs[0].get("job", "Crew"), jobs[0].get("episode_count", 0)
                return m.get("job", "Crew"), m.get("total_episode_count", 0) or 1

            other_crew = []
            for m in raw_crew:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                if not cid or not cname or cid in seen_crew:
                    continue
                job_name, ep_count = get_tv_crew_info(m)
                if job_name in ["Director", "Writer", "Executive Producer"]:
                    other_crew.append((cid, cname, job_name, ep_count, m.get("profile_path")))

            # Sort Directors by episode count descending, then Writers, then Executive Producers
            rank_map = {"Director": 0, "Writer": 1, "Executive Producer": 2}
            other_crew.sort(key=lambda x: (rank_map.get(x[2], 99), -x[3]))

            for cid, cname, job_name, ep_count, prof in other_crew[:25]:
                if cid not in seen_crew:
                    seen_crew.add(cid)
                    crew.append({
                        "id": cid,
                        "name": cname,
                        "job": job_name,
                        "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                    })

            # 2. Cast
            cast = []
            seen_cast = set()
            raw_cast = data.get("aggregate_credits", {}).get("cast", []) or data.get("credits", {}).get("cast", [])
            for m in raw_cast:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                if not cid or not cname or cid in seen_cast:
                    continue
                seen_cast.add(cid)
                char = ""
                if "roles" in m and isinstance(m["roles"], list) and m["roles"]:
                    char = m["roles"][0].get("character", "").strip()
                elif "character" in m:
                    char = (m.get("character") or "").strip()
                prof = m.get("profile_path")
                cast.append({
                    "id": cid,
                    "name": cname,
                    "character": char,
                    "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                })
                if len(cast) >= 50:
                    break

            # 3. Production Companies
            production_companies = []
            for c in data.get("production_companies", []):
                cname = c.get("name", "").strip()
                if not cname: continue
                logo = c.get("logo_path")
                production_companies.append({
                    "id": c.get("id"),
                    "name": cname,
                    "logo": f"https://image.tmdb.org/t/p/w300{logo}" if logo else None,
                    "type": "company"
                })

            # 4. Networks
            networks = []
            for n in data.get("networks", []):
                nname = n.get("name", "").strip()
                if not nname: continue
                logo = n.get("logo_path")
                networks.append({
                    "id": n.get("id"),
                    "name": nname,
                    "logo": f"https://image.tmdb.org/t/p/w300{logo}" if logo else None,
                    "type": "network"
                })

            return {
                "cast": cast,
                "crew": crew,
                "production_companies": production_companies,
                "networks": networks,
                **_tmdb_page_extras(data, "tv", tmdb_id),
            }

        else:
            # Movie credits
            url = (f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={api_key}"
                   "&append_to_response=credits,images,recommendations"
                   "&include_image_language=en,null")
            # Credits + every image + recommendations: a big response that a
            # 3 s timeout cuts off for popular titles. This runs off the UI thread.
            data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS, timeout=10.0)
            if not data:
                return empty_result

            # 1. Crew (Directors, Writers, Producers)
            crew = []
            seen_crew = set()
            raw_crew = data.get("credits", {}).get("crew", [])

            movie_rank = {"Director": 0, "Writer": 1, "Screenplay": 2, "Producer": 3, "Executive Producer": 4}
            sorted_movie_crew = [m for m in raw_crew if m.get("job") in movie_rank]
            sorted_movie_crew.sort(key=lambda m: (movie_rank.get(m.get("job"), 99), -m.get("popularity", 0)))

            for m in sorted_movie_crew[:25]:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                job = m.get("job") or ""
                if cid and cname and cid not in seen_crew:
                    seen_crew.add(cid)
                    prof = m.get("profile_path")
                    crew.append({
                        "id": cid,
                        "name": cname,
                        "job": job,
                        "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                    })

            # 2. Cast
            cast = []
            seen_cast = set()
            raw_cast = data.get("credits", {}).get("cast", [])
            for m in raw_cast:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                if not cid or not cname or cid in seen_cast:
                    continue
                seen_cast.add(cid)
                char = (m.get("character") or "").strip()
                prof = m.get("profile_path")
                cast.append({
                    "id": cid,
                    "name": cname,
                    "character": char,
                    "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                })
                if len(cast) >= 40:
                    break

            # 3. Production Companies
            production_companies = []
            for c in data.get("production_companies", []):
                cname = c.get("name", "").strip()
                if not cname: continue
                logo = c.get("logo_path")
                production_companies.append({
                    "id": c.get("id"),
                    "name": cname,
                    "logo": f"https://image.tmdb.org/t/p/w300{logo}" if logo else None,
                    "type": "company"
                })

            return {
                "cast": cast,
                "crew": crew,
                "production_companies": production_companies,
                "networks": [],
                **_tmdb_page_extras(data, "movie", tmdb_id),
            }

    except Exception as e:
        print(f"[TMDB] Failed to fetch credits/companies for {item_id}: {e}")
        return empty_result


def fetch_person_details(person_id):
    """
    Fetches person details (bio, photo, birthday, place of birth, known for)
    and full filmography (movies and TV shows) from TMDB.
    Returns dictionary with person info and sorted filmography list.
    """
    if not person_id:
        return None

    api_key = get_tmdb_api_key()
    if not api_key:
        return None

    try:
        url = f"https://api.themoviedb.org/3/person/{person_id}?api_key={api_key}&append_to_response=combined_credits"
        data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS)
        if not data:
            return None

        # Build combined credits list
        combined = data.get("combined_credits", {})
        raw_cast = combined.get("cast", [])
        raw_crew = combined.get("crew", [])

        filmography = []
        seen_media = set()

        # Add cast items
        for item in raw_cast:
            mid = item.get("id")
            mtype = item.get("media_type") or "movie"
            unique_key = f"{mtype}:{mid}"
            if not mid or unique_key in seen_media:
                continue
            seen_media.add(unique_key)
            title = item.get("title") or item.get("name") or "Unknown"
            rel_date = item.get("release_date") or item.get("first_air_date") or ""
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{item['poster_path']}" if item.get("poster_path") else ""
            filmography.append({
                "id": f"tmdb:{mid}",
                "raw_id": mid,
                "title": title,
                "name": title,
                "type": "series" if mtype == "tv" else "movie",
                "media_type": "series" if mtype == "tv" else "movie",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "character": (item.get("character") or "").strip(),
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "episode_count": item.get("episode_count"),
                "genre_ids": list(item.get("genre_ids") or []),
            })

        # Add crew items (e.g. Director, Creator, Writer) if not already present
        for item in raw_crew:
            mid = item.get("id")
            mtype = item.get("media_type") or "movie"
            unique_key = f"{mtype}:{mid}"
            job = item.get("job") or ""
            if job not in ["Director", "Creator", "Writer", "Screenplay"]:
                continue
            if not mid or unique_key in seen_media:
                continue
            seen_media.add(unique_key)
            title = item.get("title") or item.get("name") or "Unknown"
            rel_date = item.get("release_date") or item.get("first_air_date") or ""
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{item['poster_path']}" if item.get("poster_path") else ""
            filmography.append({
                "id": f"tmdb:{mid}",
                "raw_id": mid,
                "title": title,
                "name": title,
                "type": "series" if mtype == "tv" else "movie",
                "media_type": "series" if mtype == "tv" else "movie",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "character": job,
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "genre_ids": list(item.get("genre_ids") or []),
            })

        # Sort filmography: primarily by popularity/vote_count and release_date
        filmography.sort(key=lambda x: (x.get("vote_count", 0) > 10, x.get("popularity", 0.0)), reverse=True)

        prof = data.get("profile_path")
        return {
            "id": data.get("id"),
            "name": data.get("name", ""),
            "biography": (data.get("biography") or "").strip(),
            "birthday": data.get("birthday"),
            "deathday": data.get("deathday"),
            "place_of_birth": data.get("place_of_birth"),
            "known_for": data.get("known_for_department") or "Acting",
            "photo": f"https://image.tmdb.org/t/p/w300{prof}" if prof else None,
            "filmography": filmography
        }
    except Exception as e:
        print(f"[TMDB] Failed to fetch person details for {person_id}: {e}")
        return None


def fetch_company_details(entity_id, entity_type="company"):
    """
    Fetches details for a production company or TV network from TMDB,
    along with a curated catalog of movies and series produced or broadcast by that entity.
    """
    if not entity_id:
        return None
    api_key = get_tmdb_api_key()
    if not api_key:
        return None

    try:
        is_network = str(entity_type).lower() in ["network", "networks", "tv_network"]

        info_data = None
        if is_network:
            info_url = f"https://api.themoviedb.org/3/network/{entity_id}?api_key={api_key}"
            info_data = _get_cached_request(info_url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
            if not info_data:
                info_data = _get_cached_request(f"https://api.themoviedb.org/3/company/{entity_id}?api_key={api_key}", max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
                if info_data:
                    is_network = False
        else:
            info_url = f"https://api.themoviedb.org/3/company/{entity_id}?api_key={api_key}"
            info_data = _get_cached_request(info_url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
            if not info_data:
                info_data = _get_cached_request(f"https://api.themoviedb.org/3/network/{entity_id}?api_key={api_key}", max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
                if info_data:
                    is_network = True

        from datetime import date
        today = date.today().isoformat()

        movie_rating = rating_discover_params("movie")
        tv_rating = rating_discover_params("tv")
        kids_movie_param = ("&" + urllib.parse.urlencode(movie_rating)) if movie_rating else ""
        kids_tv_param = ("&" + urllib.parse.urlencode(tv_rating)) if tv_rating else ""
        movie_url = f"https://api.themoviedb.org/3/discover/movie?api_key={api_key}&with_companies={entity_id}&with_runtime.gte={MIN_TMDB_MOVIE_RUNTIME_MINUTES}&sort_by=popularity.desc&primary_release_date.lte={today}&include_adult=false{kids_movie_param}&page=1"
        if is_network:
            tv_url = f"https://api.themoviedb.org/3/discover/tv?api_key={api_key}&with_networks={entity_id}&sort_by=popularity.desc&first_air_date.lte={today}&include_adult=false{kids_tv_param}&page=1"
        else:
            tv_url = f"https://api.themoviedb.org/3/discover/tv?api_key={api_key}&with_companies={entity_id}&sort_by=popularity.desc&first_air_date.lte={today}&include_adult=false{kids_tv_param}&page=1"

        raw_movies = {}
        raw_tv = {}
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                fut_movies = executor.submit(
                    _get_cached_request, movie_url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
                fut_tv = executor.submit(
                    _get_cached_request, tv_url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
                raw_movies = fut_movies.result() or {}
                raw_tv = fut_tv.result() or {}
        except RuntimeError:
            pass

        movies = []
        for item in raw_movies.get("results", []):
            mid = item.get("id")
            poster_path = item.get("poster_path")
            if not mid or not poster_path:
                continue
            if is_hidden_unreleased(item, today_str=today):
                continue
            if database.is_adult_content_hidden():
                from . import api
                if api.is_content_filtered(item):
                    continue
            title = item.get("title") or item.get("original_title") or "Unknown"
            rel_date = item.get("release_date") or ""
            if rel_date and rel_date > today:
                continue
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            movies.append({
                "id": f"tmdb:{mid}",
                "raw_id": mid,
                # TMDb filtered this list for the rating mode in use.
                "rating_mode": database.rating_mode(),
                "title": title,
                "name": title,
                "type": "movie",
                "media_type": "movie",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "overview": (item.get("overview") or "").strip()
            })

        series = []
        for item in raw_tv.get("results", []):
            sid = item.get("id")
            poster_path = item.get("poster_path")
            if not sid or not poster_path:
                continue
            if is_hidden_unreleased(item, today_str=today):
                continue
            if database.is_adult_content_hidden():
                from . import api
                if api.is_content_filtered(item):
                    continue
            title = item.get("name") or item.get("original_name") or "Unknown"
            rel_date = item.get("first_air_date") or ""
            if rel_date and rel_date > today:
                continue
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            series.append({
                "id": f"tmdb:{sid}",
                "raw_id": sid,
                # TMDb filtered this list for the rating mode in use.
                "rating_mode": database.rating_mode(),
                "title": title,
                "name": title,
                "type": "series",
                "media_type": "series",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "overview": (item.get("overview") or "").strip()
            })

        all_titles = movies + series
        all_titles.sort(key=lambda x: (x.get("vote_count", 0) > 10, x.get("popularity", 0.0)), reverse=True)

        logo_path = info_data.get("logo_path") if info_data else None
        return {
            "id": entity_id,
            "type": "network" if is_network else "company",
            "name": (info_data.get("name") if info_data else "") or "",
            "description": (info_data.get("description") if info_data else "") or "",
            "headquarters": (info_data.get("headquarters") if info_data else "") or "",
            "origin_country": (info_data.get("origin_country") if info_data else "") or "",
            "homepage": (info_data.get("homepage") if info_data else "") or "",
            "logo": f"https://image.tmdb.org/t/p/w300{logo_path}" if logo_path else None,
            "movies": movies,
            "series": series,
            "all_titles": all_titles
        }
    except Exception as e:
        print(f"[TMDB] Failed to fetch company details for {entity_id} ({entity_type}): {e}")
        return None


_NETWORK_COMPANY_SEARCH_NAMES = {
    "amazon prime": ("Amazon Studios", "Amazon MGM Studios"),
    "amazon prime video": ("Amazon Studios", "Amazon MGM Studios"),
    "apple tv+": ("Apple Studios", "Apple Original Films"),
    "disney+": ("Walt Disney Pictures", "Disney"),
    "hbo": ("HBO Films", "HBO"),
    "bbc": ("BBC Films", "BBC Studios"),
    "amazon mx player": ("Amazon MX Player", "Amazon MiniTV"),
    "mx player": ("MX Player",),
    "eros now": ("Eros Now", "Eros International"),
    "chaupal": ("Chaupal", "Bosna Digital Entertainment"),
}

# TMDb network IDs avoid ambiguous text matching for the Network dropdown.
_NETWORK_TMDB_IDS = {
    "netflix": 213,
    "amazon prime": 1024,
    "amazon prime video": 1024,
    "hbo": 49,
    "apple tv+": 2552,
    "disney+": 2739,
    "hulu": 453,
    "paramount+": 4330,
    "peacock": 3353,
    "bbc": 4,
    "showtime": 67,
    "starz": 318,
    "amazon mx player": 7774,
    "mx player": 2964,
    "eros now": 2716,
}

_NETWORK_COMPANY_IDS = {
    "netflix": 178464,
    "amazon prime": 20580,
    "amazon prime video": 20580,
    "hbo": 7429,
    "apple tv+": 194232,
    "disney+": 2,
}

# Indian OTT catalogs are availability catalogs, not production-network catalogs.
# Resolve these names against TMDb's regional watch-provider lists so provider IDs
# can change without confusing an OTT service with a TV network or studio.
_INDIA_WATCH_PROVIDER_ALIASES = {
    "jiohotstar": ("JioHotstar", "Jio Hotstar", "Disney+ Hotstar", "Hotstar"),
    "zee5": ("ZEE5", "Zee5"),
    "sonyliv": ("SonyLIV", "Sony Liv", "SonyLIV Amazon Channel"),
    "sun nxt": ("Sun Nxt", "Sun NXT"),
    "aha": ("aha", "aha Video"),
    "hoichoi": ("hoichoi", "Hoichoi"),
    "lionsgate play": ("Lionsgate Play",),
    "manoramamax": ("ManoramaMAX", "Manorama Max"),
    "chaupal": ("Chaupal",),
    "hungama play": ("Hungama Play", "Hungama"),
}


def _tmdb_india_watch_provider_id(network_name, media_type):
    """Resolve an Indian OTT provider by current TMDb name for movie or TV."""
    aliases = _INDIA_WATCH_PROVIDER_ALIASES.get(str(network_name or "").casefold().strip())
    if not aliases:
        return None
    api_key = get_tmdb_api_key()
    if not api_key:
        return None
    kind = "tv" if str(media_type or "").lower() in ("tv", "series", "anime", "tvshow") else "movie"
    params = urllib.parse.urlencode({"api_key": api_key, "watch_region": "IN", "language": "en-US"})
    payload = _get_cached_request(
        f"https://api.themoviedb.org/3/watch/providers/{kind}?{params}",
        max_age_hours=24,
        timeout=5.0,
    ) or {}
    wanted = {str(alias).casefold().strip() for alias in aliases}
    for provider in payload.get("results") or []:
        name = str(provider.get("provider_name") or "").casefold().strip()
        if name in wanted and provider.get("provider_id"):
            return int(provider["provider_id"])
    return None


def is_india_watch_provider(network_name):
    """Whether a dropdown option is resolved as an India OTT availability provider."""
    return str(network_name or "").casefold().strip() in _INDIA_WATCH_PROVIDER_ALIASES


def _search_tmdb_entity_id(kind, query):
    api_key = get_tmdb_api_key()
    if not api_key or not query:
        return None
    params = urllib.parse.urlencode({"api_key": api_key, "query": query})
    payload = _get_cached_request(
        f"https://api.themoviedb.org/3/search/{kind}?{params}",
        max_age_hours=METADATA_CACHE_HOURS,
        timeout=5.0,
    ) or {}
    results = payload.get("results") or []
    query_folded = query.casefold().strip()
    for result in results:
        name = str(result.get("name") or "").casefold().strip()
        if name == query_folded and result.get("id"):
            return int(result["id"])
    return int(results[0]["id"]) if results and results[0].get("id") else None


def fetch_network_catalog_page(network_name, media_type="all", page=1, limit=36,
                              genre=None, year=None, language=None, country=None,
                              sort_mode=None):
    """Fetch one network or Indian OTT provider's TMDb catalog page.

    Broadcast networks use TV-network IDs and movie-company IDs. Indian OTT
    services use availability providers for region IN. Returns ``(items, pages)``.
    """
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _MAX_NETWORK_PAGES:
        return [], 0

    api_key = get_tmdb_api_key()
    if not api_key or not network_name:
        return [], 0

    name = str(network_name).strip()
    folded = name.casefold()
    aliases = _NETWORK_COMPANY_SEARCH_NAMES.get(folded, (name,))
    network_id = _NETWORK_TMDB_IDS.get(folded)
    company_id = _NETWORK_COMPANY_IDS.get(folded)
    use_watch_provider = is_india_watch_provider(name)
    if not company_id and (not use_watch_provider or folded in _NETWORK_COMPANY_SEARCH_NAMES):
        for company_name in aliases:
            company_id = _search_tmdb_entity_id("company", company_name)
            if company_id:
                break

    mt = str(media_type or "all").strip().lower()
    if mt in ("all", "movie_series", "movie+series", "movies_series"):
        kinds = ("movie", "tv")
    elif mt in ("movie", "movies", "film", "films"):
        kinds = ("movie",)
    elif mt in ("series", "show", "shows", "tv", "tvshow", "tvshows", "anime"):
        kinds = ("tv",)
    else:
        return [], 0

    from datetime import date
    today = date.today().isoformat()
    # Popular unless newest is asked for, matching Discover's default sort.
    recent_first = str(sort_mode or "").strip().lower() in ("recent", "new", "latest")
    items = []
    total_pages = 0
    for kind in kinds:
        watch_provider_id = (
            _tmdb_india_watch_provider_id(name, kind)
            if use_watch_provider else None
        )
        use_provider_for_kind = bool(use_watch_provider and watch_provider_id)
        # TV titles can be linked either to an actual network or to a company.
        # Movies only have production-company credits in Discover.
        company_filter = company_id
        tv_network_filter = network_id if kind == "tv" else None
        if not use_provider_for_kind and kind == "tv" and not tv_network_filter and not company_filter:
            continue
        if not use_provider_for_kind and kind == "movie" and not company_filter:
            continue
        params = {
            "api_key": api_key,
            "sort_by": ("first_air_date.desc" if kind == "tv" else "primary_release_date.desc") if recent_first else "popularity.desc",
            "include_adult": "false",
            "page": page,
        }
        if hide_unreleased_enabled():
            params["primary_release_date.lte" if kind == "movie" else "first_air_date.lte"] = today
        if kind == "movie":
            params["with_runtime.gte"] = MIN_TMDB_MOVIE_RUNTIME_MINUTES
        if use_provider_for_kind:
            params.update({
                "with_watch_providers": watch_provider_id,
                "watch_region": "IN",
            })
        else:
            if kind == "tv" and tv_network_filter:
                params["with_networks"] = tv_network_filter
            else:
                params["with_companies"] = company_filter
        genre_id = _tmdb_genre_id(genre, kind) if genre else None
        if genre_id:
            params["with_genres"] = genre_id
        elif genre:
            target_kw = str(genre).strip().lower()
            kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
            if target_kw in kw_table:
                params["with_keywords"] = kw_table[target_kw]
        if year:
            params["first_air_date_year" if kind == "tv" else "primary_release_year"] = year
        if language:
            lang_code = database.get_language_code(language)
            if lang_code:
                params["with_original_language"] = lang_code
        if country:
            country_code = database.get_country_iso_code(country)
            if country_code:
                params["with_origin_country"] = country_code
        params.update(rating_discover_params(kind))
        payload = _get_cached_request(
            f"https://api.themoviedb.org/3/discover/{kind}?{urllib.parse.urlencode(params)}",
            max_age_hours=24,
            timeout=5.0,
        ) or {}
        total_pages = max(total_pages, int(payload.get("total_pages") or 0))
        for entry in payload.get("results") or []:
            tmdb_id = entry.get("id")
            poster_path = entry.get("poster_path")
            if not tmdb_id or not poster_path:
                continue
            if is_hidden_unreleased(entry, today_str=today):
                continue
            if database.is_adult_content_hidden():
                from . import api
                if api.is_content_filtered(entry):
                    continue
            title = entry.get("title") or entry.get("name") or entry.get("original_title") or entry.get("original_name") or "Unknown"
            released = entry.get("release_date") or entry.get("first_air_date") or ""
            if released and released > today:
                continue
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            items.append({
                "id": f"tmdb:{tmdb_id}",
                "raw_id": tmdb_id,
                # TMDb filtered this list for the rating mode in use.
                "rating_mode": database.rating_mode(),
                "title": title,
                "name": title,
                "type": "movie" if kind == "movie" else "series",
                "media_type": "movie" if kind == "movie" else "series",
                "poster": poster,
                "medium_cover_image": poster,
                "background": f"https://image.tmdb.org/t/p/w780{entry['backdrop_path']}" if entry.get("backdrop_path") else "",
                "year": released[:4] if len(released) >= 4 else "",
                "rating": round(float(entry.get("vote_average") or 0), 1),
                "vote_count": entry.get("vote_count", 0),
                "popularity": entry.get("popularity", 0.0),
                "release_date": released,
                "overview": (entry.get("overview") or "").strip(),
                "networks": ([{"id": network_id, "name": name}] if kind == "tv" and network_id and not use_provider_for_kind else []),
                "watch_providers": ([{"provider_id": watch_provider_id, "provider_name": name, "region": "IN"}] if use_provider_for_kind else []),
            })
    if recent_first:
        items.sort(key=lambda item: str(item.get("release_date") or ""), reverse=True)
    else:
        items.sort(key=lambda item: item.get("popularity", 0), reverse=True)
    items = _apply_language_fixes(items, database.get_language_code(language) if language else None)
    return items[:max(1, int(limit or 36))], min(total_pages, _MAX_NETWORK_PAGES)

_TMDB_MOVIE_GENRES = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
    99: "Documentary", 18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History",
    27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance",
    878: "Science Fiction", 10770: "TV Movie", 53: "Thriller", 10752: "War",
    37: "Western",
}

_TMDB_TV_GENRES = {
    10759: "Action & Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
    18: "Drama", 10751: "Family", 9648: "Mystery", 10765: "Sci-Fi & Fantasy",
    10766: "Soap", 10767: "Talk", 10768: "War & Politics", 10762: "Kids",
    10763: "News", 10764: "Reality", 37: "Western",
}


_TMDB_TV_KEYWORDS = {
    "musical": "4344",
    "music": "6027",
    "sport": "6075",
    "sports": "6075",
    "biography": "5565",
}

_TMDB_EXTRA_KEYWORDS = {
    "biography": "5565",
    "sport": "6075",
    "sports": "6075",
}


def _tmdb_genre_id(genre_name, kind):
    if not genre_name:
        return None
    target = str(genre_name).strip().lower()
    table = _TMDB_MOVIE_GENRES if kind == "movie" else _TMDB_TV_GENRES
    for gid, name in table.items():
        if name.lower() == target:
            return gid
    if target in ("sci-fi", "scifi", "sci fi", "science fiction"):
        return 878 if kind == "movie" else 10765
    if target in ("music", "musical") and kind == "movie":
        return 10402
    if kind == "tv":
        if target in ("action", "adventure", "action & adventure"):
            return 10759
        if target in ("fantasy", "sci-fi & fantasy"):
            return 10765
        if target in ("reality", "reality-tv", "reality tv"):
            return 10764
        if target in ("talk", "talk-show", "talk show"):
            return 10767
        if target in ("war", "politics", "war & politics"):
            return 10768
    return None


def tmdb_can_filter_genre(genre, media_type):
    """True when a TMDb discover request for ``media_type`` can filter by
    ``genre`` (a genre id or a keyword stands for it). TV has no History,
    Horror, Romance, Thriller... genre: a movie genre on a series catalog
    would come back unfiltered."""
    kind = "tv" if str(media_type or "").strip().lower() in ("series", "tv", "show", "shows", "tvshow") else "movie"
    if _tmdb_genre_id(genre, kind):
        return True
    kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
    return str(genre or "").strip().lower() in kw_table


def fetch_country_catalog(country, media_type="all", genre=None, year=None,
                          sort_mode=None, language=None, limit=36, page=1):
    """Fetch country-specific titles from TMDb's discover endpoint.

    Country filtering in the catalog UI is metadata-based, and most Stremio
    addons cannot filter by country at all. TMDb can, via
    ``with_origin_country``. Returns item dicts shaped like the ones produced
    by ``fetch_company_details``, or ``[]`` when the country has no known ISO
    code or the requests fail.
    """
    items, _total_pages = fetch_country_catalog_page(
        country=country, media_type=media_type, genre=genre, year=year,
        sort_mode=sort_mode, language=language, limit=limit, page=page,
    )
    return items


def fetch_country_catalog_page(country=None, media_type="all", genre=None, year=None,
                               sort_mode=None, language=None, limit=50, page=1,
                               exclude_ids=None):
    """One TMDb discover page for a country and/or an original language.

    Returns ``(items, total_pages)``. The deeper pages are what turn a country or
    language selection into a real browse instead of a single page of results,
    and each one costs a request per media type, so the caller only asks for the
    next page when the user reaches the bottom.
    """
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _MAX_DISCOVER_PAGES:
        return [], 0

    iso = database.get_country_iso_code(country) if country else None
    api_key = get_tmdb_api_key()
    if not api_key:
        return [], 0

    mt = str(media_type or "all").strip().lower()
    if mt in ("all", "discover", "none", "", "movie_series", "movies_series", "movie+series", "movies+series"):
        kinds = ["movie", "tv"]
    elif mt in ("movie", "movies", "film", "films"):
        kinds = ["movie"]
    elif mt in ("series", "show", "shows", "tvshow", "tvshows"):
        kinds = ["tv"]
    else:
        return [], 0

    lang_code = database.get_language_code(language) if language else None
    if genre and not lang_code and database.is_language_genre(genre):
        lang_code = database.get_language_code(genre)
        genre = None
    if not iso and not lang_code:
        return [], 0

    country_name = (database.normalize_country_name(country) or str(country).strip()) if country else None
    language_name = language or (database.LANGUAGE_CODE_MAP.get(lang_code) if lang_code else None)
    skip_ids = set(exclude_ids or ())

    from datetime import date
    today = date.today().isoformat()
    # Popular unless newest is asked for, matching Discover's default sort.
    recent_first = str(sort_mode or "").strip().lower() in ("recent", "new", "latest")

    def _sort_by(kind):
        if recent_first:
            return "primary_release_date.desc" if kind == "movie" else "first_air_date.desc"
        if sort_mode == "Featured":
            return "vote_average.desc"
        return "popularity.desc"

    def _url(kind, origin_lang=None):
        params = {
            "api_key": api_key,
            "sort_by": _sort_by(kind),
            "include_adult": "false",
            "page": page,
        }
        if hide_unreleased_enabled():
            params["primary_release_date.lte" if kind == "movie" else "first_air_date.lte"] = today
        if kind == "movie":
            params["with_runtime.gte"] = MIN_TMDB_MOVIE_RUNTIME_MINUTES
        if iso and not origin_lang:
            params["with_origin_country"] = iso
            if lang_code:
                params["with_original_language"] = lang_code
        else:
            # Language-only request: with_origin_country AND with_original_language
            # would drop the titles that omit the country field entirely, which is
            # exactly the gap this fan-out exists to fill.
            params["with_original_language"] = origin_lang or lang_code
        gid = _tmdb_genre_id(genre, kind)
        if gid:
            params["with_genres"] = gid
        elif genre:
            target_kw = str(genre).strip().lower()
            kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
            if target_kw in kw_table:
                params["with_keywords"] = kw_table[target_kw]
        if year and str(year).strip().isdigit():
            params["primary_release_year" if kind == "movie" else "first_air_date_year"] = str(year).strip()
        if sort_mode == "Featured":
            params["vote_count.gte"] = 100
        params.update(rating_discover_params(kind))
        return f"https://api.themoviedb.org/3/discover/{kind}?" + urllib.parse.urlencode(params)

    # Countries whose cinema spans several languages (India, Pakistan, Nigeria)
    # label titles per language instead of per origin country, so a handful of
    # extra language-wide pages is what actually fills the grid. Cached forever
    # upstream, and each filter combination only pays for it once. Deeper pages
    # stay on the primary query so scrolling never multiplies the requests.
    fanout_langs = [] if (lang_code or page > 1 or not iso) else database.get_fetch_languages(country)[:_MAX_COUNTRY_LANG_PAGES]
    requests = [(kind, _url(kind)) for kind in kinds]
    requests += [(kind, _url(kind, lang)) for lang in fanout_langs for kind in kinds]

    # Cached pages answer first and cost nothing. Read every URL through the
    # cache before asking for anything, then fetch only the pages this filter does
    # not already have: a filter the user has browsed fills the row from disk
    # without opening a single request. The final item order follows the selected
    # sort mode (newest release date by default); reading cache first only avoids
    # a request and does not change the ordering.
    cached_pages = []
    missing = []
    for kind, url in requests:
        try:
            page_data = _get_cached_request(
                url, max_age_hours=METADATA_CACHE_HOURS, cache_only=True, timeout=5.0)
        except Exception:
            page_data = None
        if page_data:
            cached_pages.append((kind, page_data))
        else:
            missing.append((kind, url))

    fetched_pages = []
    if missing:
        try:
            # TMDb answers one filter with up to eight discover URLs. api.py lets a
            # host keep three requests in flight and paces their starts, so the pool
            # is sized to that window: enough to finish the fan-out inside the
            # discover batch deadline, never more than the window allows, and the
            # two primary URLs are submitted first so they take the first slots.
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(missing))) as executor:
                futures = [
                    (kind, executor.submit(
                        _get_cached_request, url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0))
                    for kind, url in missing]
                for kind, future in futures:
                    try:
                        fetched_pages.append((kind, future.result() or {}))
                    except Exception:
                        fetched_pages.append((kind, {}))
        except RuntimeError:
            pass

    raw = {}
    for kind, page_data in cached_pages + fetched_pages:
        raw.setdefault(kind, []).append(page_data)

    total_pages = 0
    for pages in raw.values():
        for page_data in pages:
            try:
                total_pages = max(total_pages, int((page_data or {}).get("total_pages") or 0))
            except (TypeError, ValueError):
                continue
    total_pages = min(total_pages, _MAX_DISCOVER_PAGES)

    items = []
    seen_ids = set()
    for kind in kinds:
        app_type = "movie" if kind == "movie" else "series"
        for page_data in (raw.get(kind) or []):
            for entry in (page_data or {}).get("results", []) or []:
                mid = entry.get("id")
                poster_path = entry.get("poster_path")
                if not mid or not poster_path or mid in seen_ids:
                    continue
                if skip_ids and f"tmdb:{mid}" in skip_ids:
                    continue
                if is_hidden_unreleased(entry, today_str=today):
                    continue
                if database.is_adult_content_hidden():
                    from . import api
                    if api.is_content_filtered(entry):
                        continue
                rel_date = entry.get("release_date") or entry.get("first_air_date") or ""
                if rel_date and rel_date > today:
                    continue
                seen_ids.add(mid)
                title = (
                    entry.get("title") or entry.get("name")
                    or entry.get("original_title") or entry.get("original_name")
                    or "Unknown"
                )
                year_str = rel_date[:4] if len(rel_date) >= 4 else ""
                poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
                backdrop_path = entry.get("backdrop_path")
                genre_ids = [g for g in (entry.get("genre_ids") or []) if g in TMDB_GENRES]
                vote_average = entry.get("vote_average")
                item_genres = [TMDB_GENRES[g] for g in genre_ids]
                if genre and str(genre).strip():
                    target_kw = str(genre).strip().lower()
                    kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
                    if target_kw in kw_table and not _tmdb_genre_id(genre, kind):
                        norm_g = database.normalize_imdb_genre(genre, media_type=app_type)
                        if norm_g and norm_g not in item_genres:
                            item_genres.append(norm_g)
                items.append({
                    "id": f"tmdb:{mid}",
                    "raw_id": mid,
                    # TMDb filtered this list for the rating mode in use.
                    "rating_mode": database.rating_mode(),
                    "title": title,
                    "name": title,
                    "type": app_type,
                    "media_type": app_type,
                    "poster": poster,
                    "medium_cover_image": poster,
                    "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
                    "year": year_str,
                    "rating": round(float(vote_average), 1) if vote_average else None,
                    "vote_count": entry.get("vote_count", 0),
                    "popularity": entry.get("popularity", 0.0),
                    "release_date": rel_date,
                    "overview": (entry.get("overview") or "").strip(),
                    "country": country_name or "",
                    "countries": [country_name] if country_name else [],
                    "language": database.LANGUAGE_CODE_MAP.get(str(entry.get("original_language") or "").lower()) or language_name or "",
                    "genres": item_genres,
                    "genre_ids": genre_ids,
                    "original_language": entry.get("original_language") or "",
                })

    if recent_first:
        items.sort(key=lambda it: str(it.get("release_date") or ""), reverse=True)
    else:
        items.sort(key=lambda it: (it.get("popularity", 0.0), it.get("vote_count", 0)), reverse=True)
    items = _apply_language_fixes(items, lang_code)
    return items[:limit], total_pages


TMDB_BUILTIN_ADDON_ID = "popcornbox.catalog"
TMDB_BUILTIN_MANIFEST_URL = "builtin://popcornbox-catalog"

# PopcornBox Hindi: a separate built-in addon (off by default) whose only
# catalog is New on streaming, pinned to Hindi-language titles.
TMDB_HINDI_ADDON_ID = "popcornbox.hindi"
TMDB_HINDI_MANIFEST_URL = "builtin://popcornbox-hindi"
TMDB_HINDI_ADDON_NAME = "PopcornBox Hindi"
TMDB_HINDI_CATALOG_ID = "hindi-new-on-streaming"
TMDB_HINDI_LANGUAGE = "Hindi"


def _catalog_kinds(media_type):
    mt = str(media_type or "all").strip().lower()
    if mt in ("movie", "movies", "film", "films"):
        return (("movie", "Movies"),)
    if mt in ("series", "show", "shows", "tv", "tvshow", "tvshows"):
        return (("series", "Series"),)
    if mt in ("all", "movie_series", "movies_series", "movie+series", "movies+series", "discover", ""):
        return (("movie", "Movies"), ("series", "Series"))
    return ()


def _tmdb_catalog_entry(addon_id, addon_name, manifest_url, kind, catalog_id,
                        catalog_name, display_name, tmdb_sort):
    return {
        "_source": "tmdb_catalog",
        "addon_id": addon_id,
        "addon_name": addon_name,
        "media_type": kind,
        "catalog_id": catalog_id,
        "catalog_name": catalog_name,
        "display_name": display_name,
        "title": display_name,
        "manifest_url": manifest_url,
        "extraSupported": ["genre", "year", "language", "country", "network", "skip"],
        "tmdb_sort": tmdb_sort,
        "supports_pagination": True,
    }


def get_default_tmdb_catalogs(media_type="all"):
    """Return the built-in TMDb movie and series catalogs in display order."""
    catalogs = []
    for kind, label in _catalog_kinds(media_type):
        for catalog_id, catalog_name, tmdb_sort in (
            ("popular", "Popular", "popular"),
            ("trending", "Trending", "trending"),
            ("new-on-streaming", "New on streaming", "date"),
            ("top-rated", "Top Rated", "rating"),
        ):
            catalogs.append(_tmdb_catalog_entry(
                TMDB_BUILTIN_ADDON_ID, "PopcornBox Catalog", TMDB_BUILTIN_MANIFEST_URL,
                kind, catalog_id, catalog_name, f"{catalog_name} - {label}", tmdb_sort,
            ))
    return catalogs


def get_hindi_tmdb_catalogs(media_type="all"):
    """Return the PopcornBox Hindi catalogs: Hindi New on streaming, movies then series."""
    return [
        _tmdb_catalog_entry(
            TMDB_HINDI_ADDON_ID, TMDB_HINDI_ADDON_NAME, TMDB_HINDI_MANIFEST_URL,
            # Not "New on streaming": Home's banner picks its source rows by
            # that name and would take these Hindi rows for the main ones.
            kind, TMDB_HINDI_CATALOG_ID, "Hindi New on streaming",
            f"{TMDB_HINDI_ADDON_NAME} - {label}", "date",
        )
        for kind, label in _catalog_kinds(media_type)
    ]


def get_builtin_tmdb_catalogs(manifest_url, media_type="all"):
    """The catalogs of the built-in TMDb addon at manifest_url, if it is one."""
    if manifest_url == TMDB_BUILTIN_MANIFEST_URL:
        return get_default_tmdb_catalogs(media_type)
    if manifest_url == TMDB_HINDI_MANIFEST_URL:
        return get_hindi_tmdb_catalogs(media_type)
    return []


def builtin_catalogs_enabled(addons, addon_id, manifest_url):
    """Whether the built-in addon is installed with itself and its catalogs on."""
    addon = next((a for a in addons or []
                  if a.get("id") == addon_id or a.get("manifest_url") == manifest_url), None)
    return bool(addon and addon.get("enabled", True) and addon.get("catalogs_enabled", True))


def builtin_catalog_turned_off(addons):
    """Whether PopcornBox Catalog (TMDb) is installed but switched off.

    Missing counts as not turned off, so profiles and tests without the
    built-in addon keep the TMDb defaults.
    """
    addon = next((a for a in addons or []
                  if a.get("id") == TMDB_BUILTIN_ADDON_ID
                  or a.get("manifest_url") == TMDB_BUILTIN_MANIFEST_URL), None)
    return bool(addon) and not builtin_catalogs_enabled([addon], TMDB_BUILTIN_ADDON_ID, TMDB_BUILTIN_MANIFEST_URL)


def fetch_default_tmdb_catalog_page(
    catalog_id,
    media_type="movie",
    page=1,
    limit=50,
    region=None,
    genre=None,
    year=None,
    language=None,
    country=None,
    network=None,
    sort_by=None,
):
    """Fetch one page from the built-in TMDb Popular, Trending, Top Rated or New on streaming catalog.

    Supports filtering by genre, year, language, country, network, and sorting by sort_by.
    """
    catalog_key = str(catalog_id or "").strip().lower().replace("_", "-")
    if catalog_key == TMDB_HINDI_CATALOG_ID:
        # Hindi-only by definition: the user's language filter cannot widen it.
        sort_mode = "streaming"
        language = TMDB_HINDI_LANGUAGE
    elif catalog_key in ("new", "new-on-streaming", "new-on-streaming-movies", "new-on-streaming-series"):
        sort_mode = "streaming"
    elif catalog_key in ("top-rated", "top_rated", "toprated", "featured"):
        sort_mode = "rating"
    elif catalog_key in ("trending", "trending-movies", "trending-series"):
        sort_mode = "trending"
    elif catalog_key in ("popular", "popular-movies", "popular-series"):
        sort_mode = "popular"
    else:
        sort_mode = "popular"

    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _MAX_DISCOVER_PAGES:
        return [], 0

    mt = str(media_type or "movie").strip().lower()
    if mt in ("movie", "movies", "film", "films"):
        kind, app_type = "movie", "movie"
    elif mt in ("series", "show", "shows", "tv", "tvshow", "tvshows"):
        kind, app_type = "tv", "series"
    else:
        return [], 0

    api_key = get_tmdb_api_key()
    if not api_key:
        return [], 0

    from datetime import date
    today = date.today().isoformat()
    watch_region = str(region or database.get_setting("tmdb_watch_region", "IN") or "IN").strip().upper()

    has_extra_filters = bool(genre or year or language or country or network or sort_by)

    # Pure trending query with no extra filters can use the dedicated /trending
    # endpoint. It takes no rating filter, so Kids mode and R-Rated & 18+
    # Only ask /discover instead.
    if sort_mode == "trending" and not has_extra_filters and not rating_discover_params(kind):
        url = f"https://api.themoviedb.org/3/trending/{kind}/week?api_key={api_key}&page={page}"
    else:
        sort_by_param = "popularity.desc"
        if sort_by:
            s_clean = str(sort_by).strip().lower()
            if s_clean in ("popularity", "popular"):
                sort_by_param = "popularity.desc"
            elif s_clean in ("release date", "release_date", "recent", "date", "year"):
                sort_by_param = "primary_release_date.desc" if kind == "movie" else "first_air_date.desc"
            elif s_clean in ("rating", "top rated", "top_rated", "featured"):
                sort_by_param = "vote_average.desc"
            elif s_clean in ("title", "name"):
                sort_by_param = "title.asc" if kind == "movie" else "name.asc"
        elif sort_mode == "streaming":
            sort_by_param = "primary_release_date.desc" if kind == "movie" else "first_air_date.desc"
        elif sort_mode == "rating":
            sort_by_param = "vote_average.desc"

        params = {
            "api_key": api_key,
            "include_adult": "false",
            "page": page,
            "sort_by": sort_by_param,
        }
        if hide_unreleased_enabled():
            params["primary_release_date.lte" if kind == "movie" else "first_air_date.lte"] = today
        if kind == "movie":
            params["with_runtime.gte"] = MIN_TMDB_MOVIE_RUNTIME_MINUTES
        if sort_mode == "streaming" and not sort_by:
            params["watch_region"] = watch_region
            params["with_watch_monetization_types"] = "flatrate|free|ads"
            if kind == "movie":
                params["region"] = watch_region
                params["with_release_type"] = "4"
        elif sort_mode == "rating" or (sort_by and str(sort_by).strip().lower() in ("rating", "top rated", "top_rated", "featured")):
            params["vote_count.gte"] = 300 if kind == "movie" else 100

        if genre:
            gid = _tmdb_genre_id(genre, kind)
            if gid:
                params["with_genres"] = gid
            else:
                target_kw = str(genre).strip().lower()
                kw_table = _TMDB_TV_KEYWORDS if kind == "tv" else _TMDB_EXTRA_KEYWORDS
                if target_kw in kw_table:
                    params["with_keywords"] = kw_table[target_kw]

        if year:
            y_str = str(year).strip()
            if y_str.isdigit() and len(y_str) == 4:
                params["primary_release_year" if kind == "movie" else "first_air_date_year"] = y_str

        if language:
            lang_code = database.get_language_code(language)
            if lang_code:
                params["with_original_language"] = lang_code

        if country:
            country_code = database.get_country_iso_code(country)
            if country_code:
                params["with_origin_country"] = country_code

        if network:
            folded = str(network).strip().lower()
            net_id = _NETWORK_TMDB_IDS.get(folded)
            watch_provider_id = _tmdb_india_watch_provider_id(network, kind)
            if watch_provider_id:
                params["with_watch_providers"] = watch_provider_id
                params["watch_region"] = "IN"
            elif kind == "tv" and net_id:
                params["with_networks"] = net_id
            else:
                company_id = _NETWORK_COMPANY_IDS.get(folded)
                if not company_id:
                    company_names = _NETWORK_COMPANY_SEARCH_NAMES.get(folded, (str(network).strip(),))
                    for company_name in company_names:
                        company_id = _search_tmdb_entity_id("company", company_name)
                        if company_id:
                            break
                if company_id:
                    params["with_companies"] = company_id
                else:
                    return [], 0

        params.update(rating_discover_params(kind))
        if database.is_kids_safe_mode() and kind == "movie":
            params["without_genres"] = "27"

        url = f"https://api.themoviedb.org/3/discover/{kind}?" + urllib.parse.urlencode(params)

    page_data = {}
    # No answer at all is usually the request window refusing the slot while
    # the row's own age-rating lookups hold it, not TMDb: ask once more rather
    # than leave the row empty, unless the host has been marked offline.
    from .api import _is_host_marked_offline, _TMDB_API_HOST
    for _attempt in range(2):
        try:
            page_data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0) or {}
        except Exception:
            page_data = {}
        if page_data or _is_host_marked_offline(_TMDB_API_HOST):
            break

    try:
        total_pages = min(int(page_data.get("total_pages") or 0), _MAX_DISCOVER_PAGES)
    except (TypeError, ValueError):
        total_pages = 0

    # A country filter went to TMDb as with_origin_country, so every result is
    # from that country. Record it on the items: discover results carry no
    # country field, and the local country filter drops items it cannot place.
    country_tag = (
        database.normalize_country_name(country)
        if country and database.get_country_iso_code(country) else ""
    )

    items = []
    seen_ids = set()
    for entry in page_data.get("results", []) or []:
        tmdb_id = entry.get("id")
        poster_path = entry.get("poster_path")
        if not tmdb_id or not poster_path or tmdb_id in seen_ids or is_hidden_unreleased(entry, today_str=today):
            continue
        if database.is_adult_content_hidden():
            from . import api
            if api.is_content_filtered(entry):
                continue
        release_date = str(entry.get("release_date") or entry.get("first_air_date") or "")
        if release_date and release_date > today:
            continue
        seen_ids.add(tmdb_id)
        title = (
            entry.get("title") or entry.get("name")
            or entry.get("original_title") or entry.get("original_name") or "Unknown"
        )
        genre_ids = [gid for gid in (entry.get("genre_ids") or []) if gid in TMDB_GENRES]
        vote_average = entry.get("vote_average")
        try:
            rating = round(float(vote_average), 1) if vote_average else None
        except (TypeError, ValueError):
            rating = None
        backdrop_path = entry.get("backdrop_path")
        poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
        items.append({
            "id": f"tmdb:{tmdb_id}",
            "raw_id": tmdb_id,
            # TMDb filtered this list for the rating mode in use.
            "rating_mode": database.rating_mode(),
            "title": title,
            "name": title,
            "type": app_type,
            "media_type": app_type,
            "poster": poster,
            "medium_cover_image": poster,
            "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
            "year": release_date[:4] if len(release_date) >= 4 else "",
            "rating": rating,
            "vote_count": entry.get("vote_count", 0),
            "popularity": entry.get("popularity", 0.0),
            "release_date": release_date,
            "overview": (entry.get("overview") or "").strip(),
            "description": (entry.get("overview") or "").strip(),
            "country": country_tag,
            "countries": [country_tag] if country_tag else [],
            "language": database.LANGUAGE_CODE_MAP.get(str(entry.get("original_language") or "").lower()) or "",
            "genres": [TMDB_GENRES[gid] for gid in genre_ids],
            "genre_ids": genre_ids,
            "original_language": entry.get("original_language") or "",
        })

    if sort_by:
        s_clean = str(sort_by).strip().lower()
        if s_clean in ("release date", "release_date", "recent", "date", "year"):
            items.sort(key=lambda item: str(item.get("release_date") or ""), reverse=True)
        elif s_clean in ("rating", "top rated", "top_rated", "featured"):
            items.sort(key=lambda item: (item.get("rating") or 0.0, item.get("vote_count", 0)), reverse=True)
        elif s_clean in ("title", "name"):
            items.sort(key=lambda item: str(item.get("title") or "").casefold())
        else:
            items.sort(key=lambda item: (item.get("popularity", 0.0), item.get("vote_count", 0)), reverse=True)
    elif sort_mode == "streaming":
        items.sort(key=lambda item: str(item.get("release_date") or ""), reverse=True)
    elif sort_mode == "rating":
        items.sort(key=lambda item: (item.get("rating") or 0.0, item.get("vote_count", 0)), reverse=True)
    else:
        items.sort(key=lambda item: (item.get("popularity", 0.0), item.get("vote_count", 0)), reverse=True)
    items = _apply_language_fixes(items, database.get_language_code(language) if language else None)
    return items[:limit], total_pages


def fetch_title_search_page(query, media_type="all", page=1, limit=50, resolve_runtimes=True):
    """Fetch one cache-first TMDb title-search page for movies and/or series.

    Search results are converted to the app's regular card shape. The caller
    controls paging so network requests happen only as the user scrolls.

    Movie runtimes (used to drop shorts) cost one paced detail request per
    movie. With ``resolve_runtimes=False`` only cached runtimes are used, so the
    page returns as soon as the search itself answers; movies left without a
    "runtime" can then be checked with ``resolve_movie_runtimes``.
    """
    query = str(query or "").strip()
    if not query:
        return [], 0
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    if page > _MAX_TITLE_SEARCH_PAGES:
        return [], 0

    mt = str(media_type or "all").strip().lower()
    if mt in ("all", "discover", "none", "", "movie_series", "movies_series", "movie+series", "movies+series"):
        kinds = [("movie", "movie"), ("tv", "series")]
    elif mt in ("movie", "movies", "film", "films"):
        kinds = [("movie", "movie")]
    elif mt in ("series", "show", "shows", "tvshow", "tvshows"):
        kinds = [("tv", "series")]
    else:
        return [], 0

    api_key = get_tmdb_api_key()
    if not api_key:
        return [], 0
    urls = []
    for kind, app_type in kinds:
        params = {"api_key": api_key, "query": query, "page": page, "include_adult": "false"}
        urls.append((kind, app_type, "https://api.themoviedb.org/3/search/"
                     f"{kind}?{urllib.parse.urlencode(params)}"))

    # Search the response cache first, then request only missing URLs.
    cached, missing = [], []
    for kind, app_type, url in urls:
        try:
            data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS,
                                       cache_only=True, timeout=5.0)
        except Exception:
            data = None
        if data:
            cached.append((kind, app_type, data))
        else:
            missing.append((kind, app_type, url))

    fetched = []
    if missing:
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(missing)) as executor:
                futures = [(kind, app_type, executor.submit(
                    _get_cached_request, url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0))
                    for kind, app_type, url in missing]
                for kind, app_type, future in futures:
                    try:
                        fetched.append((kind, app_type, future.result() or {}))
                    except Exception:
                        fetched.append((kind, app_type, {}))
        except RuntimeError:
            pass

    # TMDb's website uses a unified title search. Its multi-search can return
    # fuzzy matches that the separate movie/TV endpoints miss (for example,
    # "trublood" finding "True Blood"). Keep the focused endpoints as the
    # primary path, then try the same unified search only when they yield no
    # usable movie or TV cards.
    has_usable_title = any(
        entry.get("id") and entry.get("poster_path")
        for _kind, _app_type, data in cached + fetched
        for entry in (data or {}).get("results", []) or []
        if _kind != "multi" or entry.get("media_type") in ("movie", "tv")
    )
    if not has_usable_title and mt in ("all", "discover", "none", "", "movie_series", "movies_series", "movie+series", "movies+series"):
        params = {"api_key": api_key, "query": query, "page": page, "include_adult": "false"}
        multi_url = "https://api.themoviedb.org/3/search/multi?" + urllib.parse.urlencode(params)
        try:
            multi_data = _get_cached_request(
                multi_url, max_age_hours=METADATA_CACHE_HOURS,
                cache_only=True, timeout=5.0,
            )
            if not multi_data:
                multi_data = _get_cached_request(
                    multi_url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0,
                )
        except Exception:
            multi_data = None
        if multi_data:
            fetched.append(("multi", "", multi_data))

    # TMDB's text-search payload omits runtime, so resolve movie durations in
    # parallel. Results are cached by URL; failures stay visible because their
    # duration is unknown. TV entries deliberately skip this lookup.
    movie_ids = {
        str(entry.get("id"))
        for _kind, _app_type, data in cached + fetched
        for entry in ((data or {}).get("results", []) or [])
        if entry.get("id") and (
            (_kind == "movie" and _app_type == "movie")
            or (_kind == "multi" and entry.get("media_type") == "movie")
        )
    }
    movie_runtime_by_id = {}
    if api_key and movie_ids:
        def _fetch_movie_runtime(tmdb_id):
            url = f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={api_key}"
            try:
                detail = _get_cached_request(
                    url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0,
                    cache_only=not resolve_runtimes,
                ) or {}
                return tmdb_id, _runtime_minutes(detail.get("runtime"))
            except Exception:
                return tmdb_id, None

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(movie_ids))) as executor:
                for tmdb_id, runtime in executor.map(_fetch_movie_runtime, movie_ids):
                    if runtime is not None:
                        movie_runtime_by_id[tmdb_id] = runtime
        except RuntimeError:
            pass

    total_pages = 0
    items, seen_ids = [], set()
    for _kind, app_type, data in cached + fetched:
        try:
            total_pages = max(total_pages, int((data or {}).get("total_pages") or 0))
        except (TypeError, ValueError):
            pass
        for entry in (data or {}).get("results", []) or []:
            if _kind == "multi":
                media_kind = entry.get("media_type")
                if media_kind not in ("movie", "tv"):
                    continue
                app_type = "movie" if media_kind == "movie" else "series"
            tmdb_id = entry.get("id")
            poster_path = entry.get("poster_path")
            if not tmdb_id or not poster_path:
                continue
            runtime = movie_runtime_by_id.get(str(tmdb_id)) if app_type == "movie" else None
            if runtime is not None and runtime < MIN_TMDB_MOVIE_RUNTIME_MINUTES:
                continue
            item_id = f"tmdb:{tmdb_id}"
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            title = (entry.get("title") or entry.get("name") or
                     entry.get("original_title") or entry.get("original_name") or "Unknown")
            release_date = entry.get("release_date") or entry.get("first_air_date") or ""
            backdrop_path = entry.get("backdrop_path")
            genre_ids = [gid for gid in (entry.get("genre_ids") or []) if gid in TMDB_GENRES]
            rating = entry.get("vote_average")
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            items.append({
                "id": item_id, "raw_id": tmdb_id, "title": title, "name": title,
                "type": app_type, "media_type": app_type,
                "poster": poster, "medium_cover_image": poster,
                "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
                "year": release_date[:4] if len(release_date) >= 4 else "",
                "rating": round(float(rating), 1) if rating else None,
                "vote_count": entry.get("vote_count", 0), "popularity": entry.get("popularity", 0.0),
                "release_date": release_date, "overview": (entry.get("overview") or "").strip(),
                "genres": [TMDB_GENRES[gid] for gid in genre_ids], "genre_ids": genre_ids,
                "original_language": entry.get("original_language") or "",
                "language": database.LANGUAGE_CODE_MAP.get(str(entry.get("original_language") or "").lower(), ""),
                **({"runtime": f"{int(runtime)} min"} if runtime is not None else {}),
            })

    q_clean = re.sub(r"[\'’]", "", query.lower()).strip()
    q_words = re.findall(r"\w+", q_clean)
    q_phrase_re = (
        re.compile(r"(?<!\w)" + r"\W+".join(re.escape(w) for w in q_words) + r"(?!\w)")
        if len(q_words) >= 2
        else None
    )

    def _tmdb_search_rank(item):
        t_clean = re.sub(r"[\'’]", "", str(item.get("title") or "").lower()).strip()
        t_words = re.findall(r"\w+", t_clean)
        if t_words == q_words:
            tier = 0
        elif q_phrase_re and q_phrase_re.search(t_clean):
            tier = 1
        elif q_words and all(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", t_clean) for w in q_words):
            tier = 2
        else:
            tier = 3
        return (tier, -float(item.get("popularity") or 0.0))

    items.sort(key=_tmdb_search_rank)
    return items[:limit], min(total_pages, _MAX_TITLE_SEARCH_PAGES)

_IMDB_ID_RE = re.compile(r"(?:^|imdb\.com/(?:[a-z]{2}/)?title/)(tt\d{5,10})\b", re.I)
_TMDB_URL_RE = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)", re.I)
_TMDB_ID_RE = re.compile(r"^tmdb[:\s]+(?:(movie|tv|series)[:\s]+)?(\d+)$", re.I)


def parse_direct_id_query(query):
    """A search for one title by id, like Stremio's: an IMDb id or IMDb URL,
    a TMDb URL, or "tmdb:<id>" / "tmdb:movie:<id>" / "tmdb:tv:<id>".

    Returns ("imdb", "tt…", None), ("tmdb", "<id>", "movie"|"tv"|None), or
    None for an ordinary text search. A bare number is not an id: "1917"
    and "300" are titles.
    """
    q = str(query or "").strip()
    if not q:
        return None
    m = _TMDB_URL_RE.search(q)
    if m:
        return ("tmdb", m.group(2), m.group(1).lower())
    m = _TMDB_ID_RE.match(q)
    if m:
        kind = (m.group(1) or "").lower() or None
        return ("tmdb", m.group(2), "tv" if kind == "series" else kind)
    m = _IMDB_ID_RE.search(q)
    if m and (q.lower().startswith("tt") or "imdb.com" in q.lower()):
        return ("imdb", m.group(1).lower(), None)
    return None


def _tmdb_card_from_details(data, kind):
    """App card for a TMDb movie or TV details response."""
    if not isinstance(data, dict) or not data.get("id"):
        return None
    app_type = "series" if kind == "tv" else "movie"
    title = (data.get("title") or data.get("name") or data.get("original_title")
             or data.get("original_name") or "Unknown")
    release_date = data.get("release_date") or data.get("first_air_date") or ""
    poster_path = data.get("poster_path")
    backdrop_path = data.get("backdrop_path")
    poster = f"https://image.tmdb.org/t/p/w300{poster_path}" if poster_path else ""
    genres = [g.get("name") for g in (data.get("genres") or []) if isinstance(g, dict) and g.get("name")]
    rating = data.get("vote_average")
    imdb_id = data.get("imdb_id") or (data.get("external_ids") or {}).get("imdb_id")
    card = {
        "id": f"tmdb:{data['id']}", "raw_id": data["id"], "title": title, "name": title,
        "type": app_type, "media_type": app_type,
        "poster": poster, "medium_cover_image": poster,
        "background": f"https://image.tmdb.org/t/p/w780{backdrop_path}" if backdrop_path else "",
        "year": release_date[:4] if len(release_date) >= 4 else "",
        "rating": round(float(rating), 1) if rating else None,
        "vote_count": data.get("vote_count", 0), "popularity": data.get("popularity", 0.0),
        "release_date": release_date, "overview": (data.get("overview") or "").strip(),
        "genres": genres,
        "original_language": data.get("original_language") or "",
        "language": database.LANGUAGE_CODE_MAP.get(str(data.get("original_language") or "").lower(), ""),
    }
    if imdb_id:
        card["imdb_id"] = imdb_id
    return card


def fetch_direct_id_items(query):
    """Cards for a search that names one title by IMDb or TMDb id or URL
    (see parse_direct_id_query); [] when the id is unknown or not an id."""
    parsed = parse_direct_id_query(query)
    api_key = get_tmdb_api_key()
    if not parsed or not api_key:
        return []
    source, ident, kind = parsed
    if source == "imdb":
        tmdb_id, found_kind = find_tmdb_by_imdb(ident, "movie")
        if not tmdb_id:
            return []
        targets = [(tmdb_id, found_kind)]
    else:
        # A bare TMDb id names a movie and a show alike: offer both.
        targets = [(ident, kind)] if kind else [(ident, "movie"), (ident, "tv")]
    items = []
    for tmdb_id, t_kind in targets:
        try:
            url = (f"https://api.themoviedb.org/3/{t_kind}/{tmdb_id}"
                   f"?api_key={api_key}&append_to_response=external_ids")
            data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
        except Exception:
            data = None
        card = _tmdb_card_from_details(data, t_kind)
        if card:
            if source == "imdb" and not card.get("imdb_id"):
                card["imdb_id"] = ident
            items.append(card)
    return items


def _person_word_matches(q_word, n_words, allow_prefix=False):
    """A typed word names a word of the person's name: equal, one slip away
    ("reaves" for Reeves), or, for the word still being typed after a first
    one, the start of it ("keanu reev")."""
    import difflib
    for n in n_words:
        if q_word == n:
            return True
        if allow_prefix and len(q_word) >= 3 and n.startswith(q_word):
            return True
        if len(q_word) >= 4 and difflib.SequenceMatcher(None, q_word, n).ratio() >= 0.8:
            return True
    return False


def _person_name_matches(query, name):
    """True when every word of the query names a word of the person's name."""
    q_words = re.findall(r"\w+", str(query or "").casefold())
    n_words = re.findall(r"\w+", str(name or "").casefold())
    if not q_words or not n_words:
        return False
    last = len(q_words) - 1
    return all(
        _person_word_matches(w, n_words, allow_prefix=(last > 0 and i == last))
        for i, w in enumerate(q_words)
    )


# TMDb lists hundreds of near-unknown people for a common name; below this
# popularity a match is noise ("Batman", an extra called "Dark").
_MIN_PERSON_POPULARITY = 0.4
_MAX_PERSON_CARDS = 8


def _person_card(person):
    prof = person.get("profile_path")
    photo = f"https://image.tmdb.org/t/p/w300{prof}" if prof else ""
    known = [str(w.get("title") or w.get("name") or "").strip()
             for w in (person.get("known_for") or []) if isinstance(w, dict)]
    return {
        "id": f"person:{person['id']}", "person_id": person["id"],
        "title": person.get("name") or "", "name": person.get("name") or "",
        "type": "person", "media_type": "person",
        "poster": photo, "medium_cover_image": photo,
        "overview": ", ".join(k for k in known if k),
        "known_for_department": person.get("known_for_department") or "",
        "popularity": person.get("popularity", 0.0),
    }


def fetch_person_cards(query):
    """Cards (type "person") for the people a search names, best known first.

    Every word of the query must name a word of the person's name; the last
    word of a longer query may be half typed, and a word one slip away still
    counts ("keanu reaves"), retried by its first word when TMDb finds no one.
    Clicking a card opens the person's page with their whole filmography.
    """
    query = str(query or "").strip()
    api_key = get_tmdb_api_key()
    if not query or not api_key or parse_direct_id_query(query):
        return []

    def _search(text):
        params = urllib.parse.urlencode({"api_key": api_key, "query": text, "include_adult": "false"})
        try:
            data = _get_cached_request(f"https://api.themoviedb.org/3/search/person?{params}",
                                       max_age_hours=24, timeout=5.0)
        except Exception:
            data = None
        return [p for p in ((data or {}).get("results") or []) if isinstance(p, dict) and p.get("id")]

    q_words = re.findall(r"\w+", query.casefold())
    results = _search(query)
    if not results and len(q_words) >= 2:
        results = _search(q_words[0])
    people = [
        p for p in results
        if _person_name_matches(query, p.get("name"))
        and float(p.get("popularity") or 0.0) >= _MIN_PERSON_POPULARITY
        and p.get("profile_path")
    ]
    people.sort(key=lambda p: float(p.get("popularity") or 0.0), reverse=True)
    return [_person_card(p) for p in people[:_MAX_PERSON_CARDS]]


def resolve_movie_runtimes(tmdb_ids, is_cancelled=None):
    """Fetch movie runtimes (minutes) by TMDb id through the polite window.

    Meant for a background thread: requests stay paced per host, and the
    remaining ones are skipped once ``is_cancelled()`` turns true. Returns
    ``(runtimes, complete)``, where ``runtimes`` maps each id string to its
    runtime or None when TMDb has none, and ``complete`` says every id was tried.
    """
    ids = [str(i) for i in dict.fromkeys(tmdb_ids or []) if i]
    api_key = get_tmdb_api_key()
    if not ids or not api_key:
        return {}, not ids

    def _cancelled():
        return bool(is_cancelled and is_cancelled())

    def _one(tmdb_id):
        if _cancelled():
            return tmdb_id, None, False
        url = f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={api_key}"
        try:
            detail = _get_cached_request(
                url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0,
                is_cancelled=is_cancelled,
            ) or {}
        except Exception:
            return tmdb_id, None, True
        return tmdb_id, _runtime_minutes(detail.get("runtime")), True

    runtimes, complete = {}, True
    try:
        # The catalog window admits three requests per host at a time, so more
        # workers would only queue inside it.
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(ids))) as executor:
            from .api import carry_request_priority
            for tmdb_id, runtime, tried in executor.map(carry_request_priority(_one), ids):
                if tried:
                    runtimes[tmdb_id] = runtime
                else:
                    complete = False
    except RuntimeError:
        complete = False
    return runtimes, complete and not _cancelled()


TMDB_GENRES = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
    99: "Documentary", 18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History",
    27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance", 878: "Science Fiction",
    10770: "TV Movie", 53: "Thriller", 10752: "War", 37: "Western",
    10759: "Action & Adventure", 10762: "Kids", 10763: "News", 10764: "Reality",
    10765: "Sci-Fi & Fantasy", 10766: "Soap", 10767: "Talk", 10768: "War & Politics"
}

def fetch_collection_details(cid, title=None, poster=None):
    """
    Fetches full movie collection details (parts, overview, posters, ratings)
    directly from the TMDB API when collection addon metadata is missing or empty.
    """
    clean_id = str(cid).replace("ctmdb.", "").strip()
    api_key = get_tmdb_api_key()
    if not api_key:
        return None
    url = f"https://api.themoviedb.org/3/collection/{clean_id}?api_key={api_key}"
    data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS)
    if not data or not isinstance(data, dict) or not data.get("name"):
        return None

    parts = list(data.get("parts", []))
    parts.sort(key=lambda p: p.get("release_date") or "9999-99-99")

    def resolve_part(p_tuple):
        idx, p = p_tuple
        pid = p.get("id")
        t = p.get("title") or f"Part {idx+1}"
        imdb_id = resolve_to_imdb_id(f"tmdb:{pid}", "movie", t) or f"tmdb:{pid}"
        return idx, imdb_id

    resolved_ids = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(parts), 5) or 1) as executor:
        try:
            for idx, i_id in executor.map(resolve_part, enumerate(parts), timeout=10.0):
                resolved_ids[idx] = i_id
        except Exception as e:
            logging.debug(f"Timeout or error resolving parts: {e}")

    videos = []
    genre_names = set()
    total_vote = 0.0
    vote_count = 0

    for idx, p in enumerate(parts):
        t = p.get("title") or f"Part {idx+1}"
        rel = p.get("release_date") or ""
        overview = p.get("overview") or ""
        vote = p.get("vote_average", 0.0)
        if vote > 0:
            total_vote += vote
            vote_count += 1
        for gid in p.get("genre_ids", []):
            if gid in TMDB_GENRES:
                genre_names.add(TMDB_GENRES[gid])

        b_path = p.get("backdrop_path") or p.get("poster_path")
        thumb = f"https://image.tmdb.org/t/p/w500{b_path}" if b_path else ""
        part_id = p.get("id")

        videos.append({
            "id": resolved_ids.get(idx, f"tmdb:{part_id}"),
            "season": 1,
            "episode": idx + 1,
            "title": t,
            "overview": f"[IMDB: {vote:.1f}⭐] {overview}" if vote > 0 else overview,
            "released": rel,
            "thumbnail": thumb
        })

    avg_rating = f"{total_vote / vote_count:.1f}" if vote_count > 0 else ""
    p_path = data.get("poster_path")
    cov = f"https://image.tmdb.org/t/p/w500{p_path}" if p_path else (poster or "")
    bg_path = data.get("backdrop_path")
    backdrop = f"https://image.tmdb.org/t/p/original{bg_path}" if bg_path else ""
    year = parts[0].get("release_date", "")[:4] if parts and parts[0].get("release_date") else ""

    return {
        "id": f"ctmdb.{clean_id}",
        "title": data.get("name") or title or "Collection",
        "year": year,
        "medium_cover_image": cov,
        "background": backdrop,
        "description": data.get("overview") or "No synopsis available.",
        "runtime": "",
        "genre": ", ".join(sorted(genre_names)) if genre_names else "Collection",
        "imdbRating": avg_rating,
        "trailer": None,
        "videos": videos,
        "cast": [],
        "genres": sorted(list(genre_names)),
        "type": "collections",
        "is_collection": True
    }


_USER_COUNTRY_CODE = None

def get_user_country_code():
    """
    Detect user's 2-letter ISO 3166-1 country code from system timezone, locale, or settings.
    Defaults to 'US' if undetected.
    """
    global _USER_COUNTRY_CODE
    if _USER_COUNTRY_CODE:
        return _USER_COUNTRY_CODE

    code = None
    # 1. Check system timezone target (most accurate for geographic location)
    try:
        real_path = os.path.realpath('/etc/localtime')
        if 'zoneinfo/' in real_path:
            tz_name = real_path.split('zoneinfo/')[-1]
            for tab_path in ['/usr/share/zoneinfo/zone1970.tab', '/usr/share/zoneinfo/zone.tab']:
                if os.path.exists(tab_path):
                    with open(tab_path, 'r', encoding='utf-8', errors='ignore') as f:
                        for line in f:
                            line = line.strip()
                            if not line or line.startswith('#'):
                                continue
                            parts = line.split('\t')
                            if len(parts) >= 3 and parts[2] == tz_name:
                                tz_country = parts[0].split(',')[0].strip().upper()
                                if len(tz_country) == 2:
                                    code = tz_country
                                    break
                if code:
                    break
    except Exception:
        pass

    # 2. Check time.tzname / timezone abbreviations
    if not code:
        try:
            tz_str = " ".join(time.tzname).upper()
            if "IST" in tz_str:
                code = "IN"
            elif "BST" in tz_str or "GMT" in tz_str:
                code = "GB"
            elif "JST" in tz_str:
                code = "JP"
            elif "KST" in tz_str:
                code = "KR"
            elif "AEST" in tz_str or "ACST" in tz_str or "AWST" in tz_str:
                code = "AU"
        except Exception:
            pass

    # 3. Check environment locale (LC_ALL, LC_MESSAGES, LANG)
    if not code:
        for loc_var in [os.environ.get('LC_ALL'), os.environ.get('LC_MESSAGES'), os.environ.get('LANG')]:
            if loc_var:
                m = re.search(r'^[a-z]{2,3}_([A-Z]{2})\b', loc_var)
                if m:
                    code = m.group(1).upper()
                    break

    # Fallback to US
    if not code or len(code) != 2:
        code = "US"

    _USER_COUNTRY_CODE = code
    return _USER_COUNTRY_CODE


def extract_tmdb_certification(details_dict, c_type="movie", preferred_country=None):
    """
    Extract age rating / certification from a TMDB details response
    (content_ratings for TV, release_dates for movies).
    Scans worldwide ratings: if any country rates the title mature (R, NC-17, TV-MA, 15, 16, 18, etc.),
    returns that mature rating so it can be filtered under Kids Safe Mode.
    Otherwise returns the user's local country rating (e.g. 'U/A 7+', 'U/A', 'U' in India),
    or primary US/international rating.
    """
    if not isinstance(details_dict, dict):
        return ""
    from . import api

    all_certs = []
    certs_by_country = {}

    if c_type in ("tv", "series", "anime"):
        cr_results = details_dict.get("content_ratings", {}).get("results", [])
        if isinstance(cr_results, list):
            for r in cr_results:
                if isinstance(r, dict) and r.get("rating"):
                    iso = str(r.get("iso_3166_1") or "").strip().upper()
                    val = str(r["rating"]).strip().upper()
                    if val:
                        all_certs.append(val)
                        if iso:
                            certs_by_country.setdefault(iso, []).append(val)
    else:
        rd_results = details_dict.get("release_dates", {}).get("results", [])
        if isinstance(rd_results, list):
            for entry in rd_results:
                if isinstance(entry, dict):
                    iso = str(entry.get("iso_3166_1") or "").strip().upper()
                    for rd in entry.get("release_dates", []):
                        if isinstance(rd, dict) and rd.get("certification"):
                            val = str(rd["certification"]).strip().upper()
                            if val:
                                all_certs.append(val)
                                if iso:
                                    certs_by_country.setdefault(iso, []).append(val)

    # Save list of all worldwide certifications onto details_dict for downstream filtering
    if not details_dict.get("all_certifications"):
        details_dict["all_certifications"] = list(all_certs)
    # The US rating on its own: "18+ Only" tells R from NC-17 by it, where
    # India gives both an "A".
    details_dict["us_certification"] = (certs_by_country.get("US") or [""])[0]

    kind = "tv" if c_type in ("tv", "series", "anime") else "movie"

    def _pick(iso):
        details_dict["certification_country"] = iso
        return certs_by_country[iso][0]

    # 1. An explicit adult rating anywhere (R18, X, AO, ...) wins, so Hide 18+
    # still catches titles only one country rated as adult.
    for iso, clist in certs_by_country.items():
        for c in clist:
            if c in EXPLICIT_ADULT_CERTIFICATIONS:
                details_dict["certification_country"] = iso
                return c

    # 2. The country Kids Safe Mode judges this kind of title by (the user's
    # region where supported, else the US), so the per-title check agrees
    # with the rating filter TMDb applies to Kids-mode lists. Then the
    # user's region for display, then the US and other English regions.
    # A caller that names a country gets that country's rating first.
    order = ([str(preferred_country).strip().upper()] if preferred_country else []) + [
        kids_rating_country(kind),
        str(get_user_country_code() or "US").strip().upper(),
        "US", "GB", "CA", "AU", "NZ", "IE"]
    for iso in order:
        if certs_by_country.get(iso):
            return _pick(iso)

    # 3. Remaining certifications, preferring non-'A' over bare 'A' from
    # Macau/Spain/Latin America, where 'A' means all ages.
    for iso, clist in certs_by_country.items():
        if clist and clist[0] != "A":
            return _pick(iso)
    for iso, clist in certs_by_country.items():
        if clist:
            return _pick(iso)
    details_dict["certification_country"] = ""
    if all_certs:
        return all_certs[0]
    # TMDb sent its ratings and none has a rating: the title is unrated,
    # which Hide 18+ treats differently from a rating not yet looked up.
    block = "content_ratings" if kind == "tv" else "release_dates"
    if isinstance(details_dict.get(block), dict):
        return "NR"
    return ""


# Ratings that mark a title as adult content wherever they are given. R18
# is left out: New Zealand and the Philippines give it to ordinary R films.
EXPLICIT_ADULT_CERTIFICATIONS = frozenset((
    "X", "XX", "XXX", "AO", "NC-17", "NC17",
))

# Kids Safe Mode (<16): the ratings allowed in each rating country. TMDb's
# /discover filter and the per-title check both read this table.
KIDS_ALLOWED_CERTIFICATIONS = {
    ("US", "movie"): ("G", "PG", "PG-13"),
    ("US", "tv"): ("TV-Y", "TV-Y7", "TV-G", "TV-PG", "TV-14"),
    ("IN", "movie"): ("U", "UA", "U/A 7+", "U/A 13+"),
    ("GB", "movie"): ("U", "PG", "12A", "12"),
}


def kids_rating_country(kind="movie"):
    """Country whose ratings Kids Safe Mode uses for movies or TV: the user's
    region when its ratings are in the table, else the US. TV always uses US
    ratings, which TMDb has for far more shows than any other country."""
    kind = "tv" if kind in ("tv", "series", "anime") else "movie"
    if kind == "tv":
        return "US"
    iso = str(get_user_country_code() or "US").strip().upper()
    return iso if (iso, "movie") in KIDS_ALLOWED_CERTIFICATIONS else "US"


def kids_allowed_certifications(iso, kind="movie"):
    kind = "tv" if kind in ("tv", "series", "anime") else "movie"
    return KIDS_ALLOWED_CERTIFICATIONS.get((str(iso or "").upper(), kind))


def kids_discover_params(kind="movie"):
    """TMDb /discover parameters that keep only Kids-safe ratings."""
    iso = kids_rating_country(kind)
    allowed = kids_allowed_certifications(iso, kind) or ()
    return {"certification_country": iso, "certification": "|".join(allowed)}


# "R-Rated & 18+ Only": the ratings TMDb's /discover keeps, per rating
# country (the one Kids Safe Mode uses, so both judge titles alike).
ADULTS_ONLY_CERTIFICATIONS = {
    ("US", "movie"): ("R", "NC-17"),
    ("US", "tv"): ("TV-MA",),
    ("IN", "movie"): ("U/A 16+", "A"),
    ("GB", "movie"): ("18", "R18"),
}

# "18+ Only": US ratings only. Other countries' adults-only ratings take
# in R films too (India rates Fight Club and Deadpool "A").
EIGHTEEN_ONLY_CERTIFICATIONS = {
    ("US", "movie"): ("NC-17",),
    ("US", "tv"): ("TV-MA",),
}


def adults_only_discover_params(kind="movie", eighteen_only=False):
    """TMDb /discover parameters that keep only R, TV-MA and 18+ ratings,
    or with ``eighteen_only`` only 18+ ones."""
    kind = "tv" if kind in ("tv", "series", "anime") else "movie"
    table = EIGHTEEN_ONLY_CERTIFICATIONS if eighteen_only else ADULTS_ONLY_CERTIFICATIONS
    iso = kids_rating_country(kind)
    if (iso, kind) not in table:
        iso = "US"
    return {"certification_country": iso, "certification": "|".join(table[(iso, kind)])}


def rating_discover_params(kind="movie"):
    """The /discover rating filter for the content mode in use (Kids Safe
    Mode, R-Rated & 18+ Only or 18+ Only), or {} when none is on."""
    if database.is_kids_safe_mode():
        return kids_discover_params(kind)
    if database.is_adults_only_mode():
        return adults_only_discover_params(kind, eighteen_only=database.is_18_only_mode())
    return {}


def fetch_tmdb_certification(tmdb_id, media_type="movie", timeout=6.0):
    """Age rating of a title whose TMDb id is known, in one request.

    Returns {"certification", "all_certifications", "adult"}, or None when
    TMDb could not be asked (no key, network failure). An empty certification
    means TMDb answered but lists no rating for the title."""
    api_key = get_tmdb_api_key()
    c_type = "tv" if media_type in ("series", "anime", "tv", "tvshow") else "movie"
    tid = str(tmdb_id or "").strip()
    # TMDb's movie endpoint also takes an IMDb id; its TV one does not.
    if not api_key or not (tid.isdigit() or (c_type == "movie" and re.fullmatch(r"tt\d+", tid))):
        return None
    extra = "content_ratings" if c_type == "tv" else "release_dates"
    url = (f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}"
           f"&append_to_response={extra}")
    try:
        details = _get_cached_request(url, max_age_hours=168, timeout=timeout)
    except Exception:
        details = None
    if not isinstance(details, dict) or extra not in details:
        return None
    certification = extract_tmdb_certification(details, c_type)
    return {
        "certification": certification,
        "certification_country": details.get("certification_country") or "",
        "us_certification": details.get("us_certification") or "",
        "all_certifications": list(details.get("all_certifications") or []),
        "adult": bool(details.get("adult")),
    }


def fetch_tmdb_rating_by_imdb(imdb_id, media_type="movie", timeout=6.0):
    """Age rating of a title known by its IMDb id, in as few requests as
    TMDb allows: one for a movie (its details take the IMDb id), two for a
    series (/find, then the ratings alone).

    Returns fetch_tmdb_certification's dict; {"certification": "",
    "not_found": True} when TMDb has no such title; None when TMDb could
    not be asked."""
    tt = str(imdb_id or "").strip().split(":")[0]
    if not re.fullmatch(r"tt\d+", tt):
        return None
    api_key = get_tmdb_api_key()
    if not api_key:
        return None
    kind = "tv" if media_type in ("series", "anime", "tv", "tvshow") else "movie"
    if kind == "movie":
        res = fetch_tmdb_certification(tt, media_type="movie", timeout=timeout)
        if res is not None:
            return res
    find_url = f"https://api.themoviedb.org/3/find/{tt}?api_key={api_key}&external_source=imdb_id"
    try:
        found = _get_cached_request(find_url, max_age_hours=168, timeout=timeout)
    except Exception:
        found = None
    if not isinstance(found, dict):
        return None
    order = (("tv_results", "tv"), ("movie_results", "movie"))
    if kind == "movie":
        order = order[::-1]
    for key, k in order:
        results = found.get(key) or []
        if results and isinstance(results[0], dict) and results[0].get("id"):
            return fetch_tmdb_certification(results[0]["id"], media_type=k, timeout=timeout)
    return {"certification": "", "not_found": True}


def fetch_title_language_and_genres(item_id, media_type="movie", title=None, force_refresh=False, year=None):
    """
    Fetch title language (e.g. 'Hindi') and canonical genres (e.g. ['Thriller', 'Crime', 'Drama'])
    from TMDB.
    Returns:
      {
        "language_code": str,
        "language_name": str,
        "genres": [str, ...]
      } or None
    """
    if not item_id and not title:
        return None

    api_key = get_tmdb_api_key()
    if not api_key:
        return None

    str_id = str(item_id or "").strip()
    c_type = "tv" if media_type in ["series", "anime", "tv", "tvshow"] else "movie"

    clean_tt = None
    if str_id.startswith("tt"):
        clean_tt = str_id.split(":")[0]
    else:
        tt_match = re.search(r'\b(tt\d{7,8})\b', str_id)
        if tt_match:
            clean_tt = tt_match.group(1)

    result_item = None
    if clean_tt:
        try:
            find_url = f"https://api.themoviedb.org/3/find/{clean_tt}?api_key={api_key}&external_source=imdb_id"
            data = _get_cached_request(find_url, max_age_hours=0 if force_refresh else 168)
            if data:
                if c_type == "tv" and data.get("tv_results"):
                    result_item = data["tv_results"][0]
                elif data.get("movie_results"):
                    result_item = data["movie_results"][0]
                    c_type = "movie"
                elif data.get("tv_results"):
                    result_item = data["tv_results"][0]
                    c_type = "tv"
        except Exception:
            pass

    if not result_item:
        tmdb_id = resolve_to_tmdb_id(item_id, media_type, title, year=year)
        if tmdb_id:
            try:
                tm_type = "tv" if c_type == "tv" else "movie"
                url = f"https://api.themoviedb.org/3/{tm_type}/{tmdb_id}?api_key={api_key}"
                data = _get_cached_request(url, max_age_hours=0 if force_refresh else 168)
                if data:
                    result_item = data
            except Exception:
                pass

    if not result_item:
        return None

    orig_lang = tmdb_original_language(result_item)
    lang_name = None
    if orig_lang:
        lang_name = database.LANGUAGE_CODE_MAP.get(orig_lang.lower())
        if not lang_name:
            for sl in result_item.get("spoken_languages", []):
                if sl.get("iso_639_1") == orig_lang:
                    lang_name = sl.get("english_name")
                    break

    tmdb_genres = []
    for gid in result_item.get("genre_ids", []):
        gname = TMDB_GENRES.get(gid)
        if gname:
            norm = database.normalize_imdb_genre(gname, media_type=media_type)
            if norm and norm not in tmdb_genres:
                tmdb_genres.append(norm)

    for gdict in result_item.get("genres", []):
        if isinstance(gdict, dict) and gdict.get("name"):
            norm = database.normalize_imdb_genre(gdict["name"], media_type=media_type)
            if norm and norm not in tmdb_genres:
                tmdb_genres.append(norm)

    countries = []
    for oc in result_item.get("origin_country", []):
        norm_c = database.normalize_country_name(oc)
        if norm_c and norm_c not in countries:
            countries.append(norm_c)
    for pc in result_item.get("production_countries", []):
        if isinstance(pc, dict):
            c_name = pc.get("name") or pc.get("iso_3166_1")
            norm_c = database.normalize_country_name(c_name)
            if norm_c and norm_c not in countries:
                countries.append(norm_c)
    primary_country = countries[0] if countries else None

    # /find results contain genre IDs but omit the studio/network fields. Fetch
    # the canonical detail record so Discover can filter by the actual network
    # (for TV) or production company (for films).
    production_companies = []
    networks = []
    certification = ""
    details = None
    tmdb_id = result_item.get("id")
    if tmdb_id:
        try:
            details_url = f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}&append_to_response=content_ratings,release_dates"
            details = _get_cached_request(details_url, max_age_hours=0 if force_refresh else 168)
            if isinstance(details, dict) and "release_dates" not in details and "content_ratings" not in details:
                details = _get_cached_request(details_url, max_age_hours=0)
            if isinstance(details, dict):
                for company in details.get("production_companies", []):
                    if isinstance(company, dict) and company.get("name"):
                        production_companies.append({"id": company.get("id"), "name": company["name"]})
                for network in details.get("networks", []):
                    if isinstance(network, dict) and network.get("name"):
                        networks.append({"id": network.get("id"), "name": network["name"]})
                if details.get("production_countries"):
                    result_item["production_countries"] = details["production_countries"]
                if details.get("adult"):
                    result_item["adult"] = True
                certification = extract_tmdb_certification(details, c_type)
        except Exception:
            pass

    res_dict = {
        "language_code": orig_lang,
        "language_name": lang_name,
        "genres": tmdb_genres,
        "country": primary_country,
        "countries": countries,
        "production_companies": production_companies,
        "networks": networks,
        "adult": bool(result_item.get("adult", False)),
        "certification": certification,
        "all_certifications": details.get("all_certifications", []) if isinstance(details, dict) else [],
        "certification_country": details.get("certification_country", "") if isinstance(details, dict) else "",
        "us_certification": details.get("us_certification", "") if isinstance(details, dict) else "",
        "tmdb_id": result_item.get("id")
    }

    if item_id:
        try:
            cached_meta = database.get_cached_metadata(str(item_id), media_type=media_type)
            if isinstance(cached_meta, dict):
                cached_meta["certification"] = certification
                cached_meta["adult"] = res_dict["adult"]
                if res_dict.get("all_certifications"):
                    cached_meta["all_certifications"] = res_dict["all_certifications"]
                cached_meta["certification_country"] = res_dict.get("certification_country") or ""
                cached_meta["us_certification"] = res_dict.get("us_certification") or ""
                if tmdb_genres and not cached_meta.get("genres"):
                    cached_meta["genres"] = list(tmdb_genres)
                database.save_cached_metadata(str(item_id), media_type or "movie", cached_meta)
        except Exception:
            pass

    return res_dict


# Cinemeta's meta for a series lists every episode in one request (0.1-1 s);
# TMDb needs one request per season after two others, so a series' episode
# list took seconds to show. When Cinemeta's seasons and episode counts are
# exactly TMDb's, its episodes are used and the season requests are skipped.
_CINEMETA_EPISODES_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="cinemeta-episodes")
_CINEMETA_EPISODES_WAIT = 6.0


def _start_cinemeta_episodes(imdb_id):
    """A future with Cinemeta's meta for the series ``imdb_id``, or None."""
    if not imdb_id or not str(imdb_id).startswith("tt"):
        return None
    url = f"https://v3-cinemeta.strem.io/meta/series/{imdb_id}.json"
    try:
        return _CINEMETA_EPISODES_POOL.submit(
            _get_cached_request, url, max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
    except RuntimeError:
        return None


def _cinemeta_episodes_matching(future, tmdb_seasons, item_reference_id):
    """{season: episodes} from Cinemeta, in the shape the TMDb season
    requests give, for each season whose episode count equals TMDb's
    (seasons that differ are left to TMDb); {} when Cinemeta has none."""
    if future is None:
        return {}
    try:
        meta = (future.result(timeout=_CINEMETA_EPISODES_WAIT) or {}).get("meta") or {}
    except Exception:
        return {}
    expected = {}
    for season in tmdb_seasons or []:
        num = season.get("season_number") if isinstance(season, dict) else None
        count = season.get("episode_count") if isinstance(season, dict) else None
        if isinstance(num, int) and num >= 1 and isinstance(count, int) and count > 0:
            expected[num] = count
    by_key = {}
    for video in meta.get("videos") or []:
        if not isinstance(video, dict):
            continue
        try:
            s_num, ep_num = int(video.get("season")), int(video.get("episode"))
        except (TypeError, ValueError):
            continue
        if s_num >= 1:
            by_key.setdefault((s_num, ep_num), video)
    counts = {}
    for s_num, _ep in by_key:
        counts[s_num] = counts.get(s_num, 0) + 1
    by_season = {}
    for (s_num, ep_num), video in sorted(by_key.items()):
        if counts.get(s_num) != expected.get(s_num):
            continue
        name = video.get("name") or video.get("title") or f"Episode {ep_num}"
        by_season.setdefault(s_num, []).append({
            "id": f"{item_reference_id}:{s_num}:{ep_num}",
            "title": name,
            "name": name,
            "season": s_num,
            "episode": ep_num,
            "overview": video.get("overview") or video.get("description") or "",
            "released": str(video.get("released") or video.get("firstAired") or "")[:10],
            "thumbnail": video.get("thumbnail") or "",
        })
    return by_season


def fetch_tmdb_standalone_metadata(item_id, media_type="movie", title=None, poster=None, year=None):
    """
    Fetch comprehensive metadata directly from TMDB when Cinemeta or other addons fail or return incomplete metadata.
    Returns metadata dict compatible with PopcornBox UI (MovieDetailsPage, database cache).
    """
    if not item_id and not title:
        return None

    api_key = get_tmdb_api_key()
    c_type = "tv" if media_type in ["series", "anime", "tv", "tvshow"] else "movie"

    # If item_id is an IMDb ID, determine media type directly from TMDB /find results
    str_item_id = str(item_id or "").strip()
    clean_tt = str_item_id.split(":")[0] if str_item_id.startswith("tt") else None
    # Asked now, so it runs beside TMDb's lookups (see _cinemeta_episodes_matching).
    cinemeta_episodes = _start_cinemeta_episodes(clean_tt) if c_type == "tv" else None
    if clean_tt and api_key:
        try:
            find_url = f"https://api.themoviedb.org/3/find/{clean_tt}?api_key={api_key}&external_source=imdb_id"
            find_data = _get_cached_request(find_url, max_age_hours=168)
            if isinstance(find_data, dict):
                if not find_data.get("movie_results") and find_data.get("tv_results"):
                    c_type = "tv"
                    media_type = "series"
                elif not find_data.get("tv_results") and find_data.get("movie_results"):
                    c_type = "movie"
                    media_type = "movie"
        except Exception:
            pass

    tmdb_id = resolve_to_tmdb_id(item_id, media_type, title, year=year)
    expected_year_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(year or ""))
    expected_year = expected_year_match.group(1) if expected_year_match else None

    # If TMDB ID could not be resolved, try public Stremio TMDB addon with item_id
    if not tmdb_id:
        try:
            addon_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{media_type}/{urllib.parse.quote(str(item_id), safe=':')}.json"
            addon_data = _get_cached_request(addon_url, max_age_hours=METADATA_CACHE_HOURS)
            if addon_data and "meta" in addon_data:
                meta = addon_data["meta"]
                meta_year = str(meta.get("year") or "")[:4]
                if expected_year and meta_year and meta_year != expected_year:
                    return None
                meta_id = str(meta.get("id") or "")
                addon_tmdb_id = meta_id.split(":", 1)[1].split(":", 1)[0] if meta_id.startswith("tmdb:") else None
                cert = meta.get("certification") or meta.get("contentRating") or meta.get("rating") or ""
                return {
                    "id": meta.get("id") or item_id,
                    "type": media_type,
                    "tmdb_id": str(tmdb_id) if tmdb_id else addon_tmdb_id,
                    "imdb_id": meta.get("imdb_id"),
                    "metadata_source": "tmdb",
                    "rating_source": "IMDb" if meta.get("imdbRating") else "TMDB",
                    "title": meta.get("name") or title or "Media Item",
                    "year": str(meta.get("year", "")),
                    "medium_cover_image": meta.get("poster") or poster or "",
                    "background": meta.get("background") or "",
                    "description": meta.get("description") or "No synopsis available.",
                    "runtime": str(meta.get("runtime", "")),
                    "genre": ", ".join(meta.get("genres", [])) if isinstance(meta.get("genres"), list) else (meta.get("genre") or ""),
                    "genres": meta.get("genres", []),
                    "certification": str(cert).strip().upper() if cert else "",
                    "adult": bool(meta.get("adult", False)),
                    "imdbRating": str(meta.get("imdbRating", "")),
                    "trailer": meta.get("trailer"),
                    "videos": meta.get("videos", [])
                }
        except Exception:
            pass
        return None

    # Fetch full TMDB object
    data = None
    if api_key:
        try:
            url = f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids,credits,videos,content_ratings,release_dates{TMDB_VIDEO_LANGUAGE_PARAM}"
            data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS)
        except Exception:
            pass

    def tmdb_data_year(tmdb_data):
        release_date = tmdb_data.get("release_date") or tmdb_data.get("first_air_date") or ""
        return str(release_date)[:4] if len(str(release_date)) >= 4 else ""

    # If an IMDb ID resolves to a TMDB entry from a different year or missing data,
    # try the alternative media type (movie vs tv) if this is an IMDb ID.
    if (not data or (expected_year and tmdb_data_year(data) and tmdb_data_year(data) != expected_year)) and clean_tt and api_key:
        try:
            alt_c_type = "tv" if c_type == "movie" else "movie"
            alt_url = f"https://api.themoviedb.org/3/{alt_c_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids,credits,videos,content_ratings,release_dates{TMDB_VIDEO_LANGUAGE_PARAM}"
            alt_data = _get_cached_request(alt_url, max_age_hours=METADATA_CACHE_HOURS)
            if alt_data and (not expected_year or not tmdb_data_year(alt_data) or tmdb_data_year(alt_data) == expected_year):
                data = alt_data
                c_type = alt_c_type
                media_type = "series" if c_type == "tv" else "movie"
        except Exception:
            pass

    # If an IMDb ID resolves to a TMDB entry from a different year than the
    # selected card, retry by exact TMDB title/year search before using it.
    year_conflict = bool(data and expected_year and tmdb_data_year(data) and tmdb_data_year(data) != expected_year)
    if year_conflict and title:
        alternate_id = resolve_to_tmdb_id(None, media_type, title, year=expected_year)
        if alternate_id and str(alternate_id) != str(tmdb_id):
            tmdb_id = str(alternate_id)
            try:
                url = f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids,credits,videos,content_ratings,release_dates{TMDB_VIDEO_LANGUAGE_PARAM}"
                alternate_data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS)
                if alternate_data and (not tmdb_data_year(alternate_data) or tmdb_data_year(alternate_data) == expected_year):
                    data = alternate_data
                else:
                    data = None
            except Exception:
                data = None
        else:
            data = None
    elif year_conflict:
        data = None

    if year_conflict and not data:
        # Do not let the public addon repeat the same stale-ID lookup after the
        # official TMDB record failed the card's year check.
        return None

    if not data:
        # Fallback to public Stremio TMDB addon
        try:
            addon_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{media_type}/tmdb:{tmdb_id}.json"
            addon_data = _get_cached_request(addon_url, max_age_hours=METADATA_CACHE_HOURS)
            if addon_data and "meta" in addon_data:
                meta = addon_data["meta"]
                meta_year = str(meta.get("year") or "")[:4]
                if expected_year and meta_year and meta_year != expected_year:
                    return None
                cert = meta.get("certification") or meta.get("contentRating") or meta.get("rating") or ""
                return {
                    "id": meta.get("id") or (f"tmdb:{tmdb_id}" if not str(item_id).startswith("tt") else item_id),
                    "tmdb_id": str(tmdb_id),
                    "tmdb_type": c_type,
                    "imdb_id": meta.get("imdb_id"),
                    "metadata_source": "tmdb",
                    "rating_source": "IMDb" if meta.get("imdbRating") else "TMDB",
                    "title": meta.get("name") or title or "Media Item",
                    "year": str(meta.get("year", "")),
                    "medium_cover_image": meta.get("poster") or poster or "",
                    "background": meta.get("background") or "",
                    "description": meta.get("description") or "No synopsis available.",
                    "runtime": str(meta.get("runtime", "")),
                    "genre": ", ".join(meta.get("genres", [])) if isinstance(meta.get("genres"), list) else (meta.get("genre") or ""),
                    "genres": meta.get("genres", []),
                    "certification": str(cert).strip().upper() if cert else "",
                    "adult": bool(meta.get("adult", False)),
                    "imdbRating": str(meta.get("imdbRating", "")),
                    "trailer": meta.get("trailer"),
                    "videos": meta.get("videos", [])
                }
        except Exception:
            pass
        return None

    # Parse TMDB API response
    imdb_id = data.get("external_ids", {}).get("imdb_id")
    item_reference_id = imdb_id or f"tmdb:{tmdb_id}"
    clean_title = data.get("title") or data.get("name") or title or "Media Item"
    overview = data.get("overview") or "No synopsis available."
    rel_date = data.get("release_date") or data.get("first_air_date") or ""
    year = rel_date.split("-")[0] if rel_date else ""
    poster_path = data.get("poster_path")
    backdrop_path = data.get("backdrop_path")
    poster_url = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else (poster or "")
    backdrop_url = f"https://image.tmdb.org/t/p/w1280{backdrop_path}" if backdrop_path else ""

    vote_avg = data.get("vote_average")
    rating_str = f"{vote_avg:.1f}" if vote_avg else ""

    runtime_min = data.get("runtime")
    if not runtime_min and data.get("episode_run_time"):
        r_list = data.get("episode_run_time")
        if r_list: runtime_min = r_list[0]
    runtime_str = f"{runtime_min} min" if runtime_min else ""

    genre_names = []
    for g in data.get("genres", []):
        if isinstance(g, dict) and g.get("name"):
            norm = database.normalize_imdb_genre(g["name"], media_type=media_type)
            if norm and norm not in genre_names:
                genre_names.append(norm)
            elif g["name"] not in genre_names:
                genre_names.append(g["name"])

    # Cast & Director
    credits = data.get("credits", {})
    cast_list = [c.get("name") for c in credits.get("cast", [])[:10] if c.get("name")]
    director_name = ""
    for cr in credits.get("crew", []):
        if cr.get("job") == "Director":
            director_name = cr.get("name", "")
            break

    # Trailer
    trailer_key = pick_tmdb_trailer_key(
        (data.get("videos") or {}).get("results") or [],
        tmdb_original_language(data),
    )
    trailer_url = f"https://www.youtube.com/watch?v={trailer_key}" if trailer_key else None

    # Videos / Episodes for Series
    episodes = []
    if c_type == "tv" and data.get("seasons"):
        season_numbers = [s.get("season_number") for s in data.get("seasons", [])
                          if s.get("season_number") is not None and s.get("season_number") >= 1]
        def _fetch_season_episodes(s_num):
            try:
                s_url = f"https://api.themoviedb.org/3/tv/{tmdb_id}/season/{s_num}?api_key={api_key}"
                s_data = _get_cached_request(s_url, max_age_hours=METADATA_CACHE_HOURS)
                out = []
                if s_data and s_data.get("episodes"):
                    for ep in s_data["episodes"]:
                        ep_num = ep.get("episode_number")
                        out.append({
                            "id": f"{item_reference_id}:{s_num}:{ep_num}",
                            "title": ep.get("name") or f"Episode {ep_num}",
                            "name": ep.get("name") or f"Episode {ep_num}",
                            "season": s_num,
                            "episode": ep_num,
                            "overview": ep.get("overview") or "",
                            "released": ep.get("air_date") or "",
                            "thumbnail": f"https://image.tmdb.org/t/p/w500{ep.get('still_path')}" if ep.get("still_path") else ""
                        })
                return s_num, out
            except Exception:
                return s_num, []

        from_cinemeta = {}
        if imdb_id and item_reference_id == imdb_id:
            if cinemeta_episodes is None or clean_tt != imdb_id:
                cinemeta_episodes = _start_cinemeta_episodes(imdb_id)
            from_cinemeta = _cinemeta_episodes_matching(cinemeta_episodes, data.get("seasons"), item_reference_id)
        tmdb_seasons_needed = [n for n in season_numbers if n not in from_cinemeta]
        tmdb_results = {}
        if tmdb_seasons_needed:
            # Seasons are independent requests; fetch them concurrently instead
            # of one TMDB round-trip per season on the UI thread, as many at
            # once as the TMDb window lets through (api._TMDB_HOST_PERMITS):
            # with six, a show of seven or more seasons took a second wave
            # (about 1.3 s more) before its episode list could show. One
            # request appending every season is slower still (~3 s, 1 MB).
            from .api import _TMDB_HOST_PERMITS
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=max(1, min(len(tmdb_seasons_needed), _TMDB_HOST_PERMITS))) as ex:
                tmdb_results = dict(ex.map(_fetch_season_episodes, tmdb_seasons_needed))
        for s_num in season_numbers:
            episodes.extend(from_cinemeta.get(s_num) or tmdb_results.get(s_num) or [])

    countries = []
    for oc in data.get("origin_country", []):
        norm_c = database.normalize_country_name(oc)
        if norm_c and norm_c not in countries:
            countries.append(norm_c)
    for pc in data.get("production_countries", []):
        if isinstance(pc, dict):
            c_name = pc.get("name") or pc.get("iso_3166_1")
            norm_c = database.normalize_country_name(c_name)
            if norm_c and norm_c not in countries:
                countries.append(norm_c)
    primary_country = countries[0] if countries else None
    orig_lang = tmdb_original_language(data)
    lang_name = database.LANGUAGE_CODE_MAP.get(orig_lang.lower()) if orig_lang else None

    certification = extract_tmdb_certification(data, c_type)

    return {
        "id": item_reference_id,
        "type": media_type,
        "imdb_id": imdb_id if str(imdb_id).startswith("tt") else None,
        "tmdb_id": str(tmdb_id),
        "tmdb_type": c_type,
        "metadata_source": "tmdb",
        "rating_source": "TMDB",
        "title": clean_title,
        "year": year,
        "medium_cover_image": poster_url,
        "background": backdrop_url,
        "description": overview,
        "runtime": runtime_str,
        "genre": ", ".join(genre_names),
        "genres": genre_names,
        "country": primary_country,
        "countries": countries,
        "language": lang_name,
        "imdbRating": rating_str,
        "certification": certification,
        "all_certifications": data.get("all_certifications", []) if isinstance(data, dict) else [],
        "certification_country": data.get("certification_country", "") if isinstance(data, dict) else "",
        "us_certification": data.get("us_certification", "") if isinstance(data, dict) else "",
        "adult": bool(data.get("adult", False)),
        "cast": cast_list,
        "director": director_name,
        "trailer": trailer_url,
        "videos": episodes
    }



