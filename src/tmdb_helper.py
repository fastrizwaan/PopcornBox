import os
import time
import re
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
# Moved out of this module. Re-exported because code here, other modules,
# tests, or the new modules themselves (as _th.<name>) reach them here.
from .tmdb_ids import (  # noqa: F401
    _decode_provider_item_id,
    normalize_title_variants,
    is_similar_title,
    _tmdb_id_to_imdb,
    resolve_to_imdb_id,
    resolve_all_provider_ids,
    _title_language_hints,
    _rank_exact_title_results,
    tmdb_kind,
    find_tmdb_by_imdb,
    resolve_tmdb_ref,
    resolve_tmdb_id_for_kind,
    resolve_to_tmdb_id,
)
from .tmdb_people import (  # noqa: F401
    fetch_credits_and_companies,
    fetch_person_details,
    fetch_company_details,
)
from .tmdb_discover import (  # noqa: F401
    _NETWORK_COMPANY_SEARCH_NAMES,
    _NETWORK_TMDB_IDS,
    _NETWORK_COMPANY_IDS,
    _tmdb_india_watch_provider_id,
    is_india_watch_provider,
    _search_tmdb_entity_id,
    fetch_network_catalog_page, network_filter_ids,
    _TMDB_TV_KEYWORDS,
    _TMDB_EXTRA_KEYWORDS,
    _tmdb_genre_id,
    tmdb_can_filter_genre,
    fetch_country_catalog,
    fetch_country_catalog_page,
)
from .tmdb_catalogs import (  # noqa: F401
    TMDB_BUILTIN_ADDON_ID,
    TMDB_BUILTIN_MANIFEST_URL,
    TMDB_HINDI_ADDON_ID,
    TMDB_HINDI_MANIFEST_URL,
    catalog_language_code,
    cinemeta_can_stand_in,
    TMDB_SECONDARY_PREFIX,
    is_secondary_catalog,
    get_default_tmdb_catalogs,
    get_hindi_tmdb_catalogs,
    builtin_catalogs_enabled,
    builtin_catalog_turned_off,
    fetch_default_tmdb_catalog_page,
)
from .tmdb_search import (  # noqa: F401
    fetch_title_search_page,
    _IMDB_ID_RE,
    parse_direct_id_query,
    fetch_direct_id_items,
    fetch_person_cards,
    resolve_movie_runtimes,
)
from .tmdb_ratings import (  # noqa: F401
    extract_tmdb_certification,
    EXPLICIT_ADULT_CERTIFICATIONS,
    KIDS_ALLOWED_CERTIFICATIONS,
    kids_allowed_certifications,
    kids_discover_params,
    ONLY_MODE_US_RATINGS, only_mode_discover_params, normalize_us_rating,
    rating_discover_params,
    fetch_tmdb_certification,
    fetch_tmdb_rating_by_imdb,
)
from .tmdb_metadata import (  # noqa: F401
    fetch_title_language_and_genres,
    _cinemeta_episodes_matching,
    fetch_tmdb_standalone_metadata,
)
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
    return tmdb_original_language(tmdb_data_for(item_id, media_type, tmdb_id))


def tmdb_data_for(item_id, media_type="movie", tmdb_id=None):
    """TMDB's own record of a title, or {}. Blocking; cached requests."""
    api_key = get_tmdb_api_key()
    if not api_key:
        return {}
    kind = tmdb_kind(media_type)
    tmdb_id = str(tmdb_id or "").strip()
    if tmdb_id.startswith("tmdb:"):
        tmdb_id = tmdb_id[5:].split(":", 1)[0]
    if not tmdb_id.isdigit():
        tmdb_id, kind = resolve_tmdb_ref(item_id, media_type)
        if not tmdb_id:
            return {}
    try:
        data = _get_cached_request(f"https://api.themoviedb.org/3/{kind}/{tmdb_id}?api_key={api_key}",
                                   max_age_hours=METADATA_CACHE_HOURS, timeout=5.0)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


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


