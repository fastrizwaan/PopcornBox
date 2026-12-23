# content_filters.py
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Media-type, kids-safe, mature/adult and genre/country filtering of catalog items."""

from . import database
from .tmdb_helper import TMDB_GENRES
from .stream_matching import is_custom_plugin_route_id
import re


def is_type_match(type1, type2):
    if not type1 or not type2:
        return False
    t1 = str(type1).lower().strip()
    t2 = str(type2).lower().strip()
    if t1 == t2:
        return True
    if t1 in ("movie_series", "movies_series", "movie+series", "movies+series"):
        return is_type_match(t2, "movie") or is_type_match(t2, "series")
    if t2 in ("movie_series", "movies_series", "movie+series", "movies+series"):
        return is_type_match(t1, "movie") or is_type_match(t1, "series")
    movie_group = {"movie", "movies", "film", "films"}
    if t1 in movie_group and t2 in movie_group:
        return True
    series_group = {"series", "tvshow", "tv_series", "tvshows"}
    if t1 in series_group and t2 in series_group:
        return True
    tv_group = {"tv", "channel", "tvchannel", "channels"}
    if t1 in tv_group and t2 in tv_group:
        return True
    music_group = {"music", "radio"}
    if t1 in music_group and t2 in music_group:
        return True
    return False


def is_catalog_type_match(cat, media_type, addon_name=""):
    """
    Check if a catalog object matches the requested media_type ('movie', 'series', 'anime', 'tv', etc.).
    Supports addons with custom catalog types (e.g. 'SiteName', 'BollywoodX') where the catalog name or id
    identifies the media category.
    """
    if not cat or not media_type or media_type in ("all", "all_types"):
        return True
    tgt = str(media_type).strip().lower()
    if tgt in ("movie_series", "movies_series", "movie+series", "movies+series"):
        return is_catalog_type_match(cat, "movie", addon_name) or is_catalog_type_match(cat, "series", addon_name)
    c_type = str(cat.get("type") or "").strip().lower()
    if is_type_match(c_type, tgt):
        return True

    c_id = str(cat.get("id") or "").strip().lower()
    c_name = str(cat.get("name") or c_id).strip().lower()
    a_name = str(addon_name or "").strip().lower()

    if tgt == "anime":
        return "anime" in c_type or "anime" in c_name or "anime" in c_id or "anime" in a_name
    elif tgt == "movie":
        if is_type_match(c_type, "series") or is_type_match(c_type, "tv"):
            return False
        return "movie" in c_type or "movie" in c_name or "movie" in c_id or "film" in c_name or "film" in c_id
    elif tgt == "series":
        if is_type_match(c_type, "movie"):
            return False
        # A catalog declared as `tv` is a live TV/channel catalog, not a TV
        # series. Only explicit series metadata or labels belong here.
        if is_type_match(c_type, "tv"):
            return False
        return "series" in c_type or "series" in c_name or "series" in c_id
    elif tgt in ("tv", "channel"):
        # Declared movies or series are not channels, whatever the name
        # ("Popular TV Shows").
        if is_type_match(c_type, "movie") or is_type_match(c_type, "series") or c_type == "anime":
            return False
        return is_type_match(c_type, "tv") or "tv" in c_name or "channel" in c_name or "iptv" in a_name

    return False


def is_item_type_compatible(item, expected_type, cached_meta=None):
    """
    Check if an item matches the expected media type ('movie', 'series', 'anime', etc.).
    Strictly ensures TV series do not leak into movies, and movies do not leak into series.
    """
    if not item or not expected_type or expected_type in ("all", "all_types"):
        return True

    expected = str(expected_type).strip().lower()
    if expected in ("movie_series", "movies_series", "movie+series", "movies+series"):
        itype = item.get("type") or item.get("media_type")
        if not itype and cached_meta:
            itype = cached_meta.get("type") or cached_meta.get("media_type")
        if not itype:
            if item.get("seriesInfo") or item.get("seasons") or item.get("episode"):
                itype = "series"
        if not itype:
            return True
        itype = str(itype).strip().lower()
        if itype in ("movie", "movies", "film", "films", "series", "tvshow", "tv_series", "tvshows"):
            return True
        if itype in ("tv", "channel", "tvchannel", "channels", "live", "music", "radio", "podcast"):
            return False
        return is_type_match(itype, "movie") or is_type_match(itype, "series")
    if expected in ("collections", "other", "catalog", "channels", "channel", "live", "tv", "music", "radio", "podcast"):
        return True

    itype = item.get("type") or item.get("media_type")
    if not itype and cached_meta:
        itype = cached_meta.get("type") or cached_meta.get("media_type")

    if not itype:
        from . import database
        item_id = item.get("id") or item.get("imdb_id")
        if item_id:
            cm = cached_meta or database.get_cached_metadata(item_id)
            if cm:
                itype = cm.get("type") or cm.get("media_type")
                if not itype:
                    if cm.get("seriesInfo") or cm.get("seasons"):
                        itype = "series"
                    elif cm.get("videos"):
                        vids = cm.get("videos")
                        if isinstance(vids, list) and any(isinstance(v, dict) and (v.get("season") or v.get("episode")) for v in vids):
                            itype = "series"

    if not itype:
        if item.get("seriesInfo") or item.get("seasons") or item.get("episode"):
            itype = "series"

    if not itype:
        return True

    itype = str(itype).strip().lower()

    if expected == "movie":
        if itype in ("series", "tvshow", "tv_series", "tvshows"):
            return False
        return True
    elif expected == "series":
        if itype in ("movie", "movies", "film", "films"):
            return False
        return True
    elif expected == "anime":
        return True
    elif expected not in ("movie", "series", "anime", "tv", "channel"):
        return True

    return is_type_match(itype, expected)


ADULT_GENRES_TAGS = {
    "adult", "erotica", "erotic", "ecchi", "hentai", "softcore", "pinku eiga",
    "pink film", "sex", "sexuality", "sexual", "porn", "porno", "pornography", "pornographic",
    "nudity", "explicit nudity", "nsfw", "sploitation", "bdsm", "sm", "r18", "r-18",
    "blowjob", "brazzers", "creampie", "cum in mouth", "deep throat",
    "doggystyle", "face sitting", "facial", "gangbang", "handjob",
    "masturbation", "milf", "dilf", "pov", "squirt", "threesome", "foursome", "big dick",
    "bubble butt", "cowgirl", "mofos", "missionary", "piss", "pussy licking",
    "pussy fingering", "pervert", "perverted", "sukebe", "jav", "uncensored",
    "sex comedy"
}


ADULT_RATINGS = {
    "18", "18+", "R18", "R-18", "R18+", "NC-17", "NC17", "NC 17", "XXX", "XX", "X",
    "RX", "AV", "ADULT", "PORN", "R21", "OVER 18", "AO", "FSK 18", "18A",
    "UNRATED (ADULT)", "NOT RATED (ADULT)", "RESTRICTED 18",
    "NR", "NOT RATED", "UNRATED",
    # Hong Kong Category III: persons aged 18 and over only
    "III", "CAT III", "CAT 3", "CATEGORY III",
    # US TV Parental: Mature Audience Only (17+), treated as 18+ by most
    # streaming services and regional mappings
    "TV-MA", "TVMA",
}


MATURE_RATINGS = {
    # US MPAA
    "R", "NC-17", "NC17", "AO", "X", "XX", "XXX", "RX", "AV", "ADULT", "PORN",
    # US TV Parental
    "TV-MA", "TVMA",
    # BBFC (UK)
    "15", "15+", "MA15+", "MA 15+", "15A", "BBFC 15",
    "16", "16+", "16A", "BBFC 16", "FSK 16", "FSK16", "C16", "K-16", "NC16", "-16",
    # 18+ ratings
    "18", "18+", "18A", "R18", "R-18", "R18+", "FSK 18", "FSK18", "C18", "K-18", "-18",
    "BBFC 18", "R21", "21", "21+", "OVER 18", "RESTRICTED 18", "CAT III", "CAT 3", "M18",
    # Hong Kong: IIB is not suitable for young persons and children, III is 18+
    "IIB", "III", "CATEGORY IIB", "CATEGORY III",
}


MATURE_GENRES = {
    "adult", "erotica", "erotic", "ecchi", "hentai", "softcore", "sexuality", "sexual",
    "sploitation", "pinku eiga", "pink film", "porn", "porno", "pornography", "pornographic",
    "sex comedy"
}


ADULT_KEYWORD_REGEX = re.compile(
    # "18+" ends in a non-word character, so it cannot share the closing \b.
    r'\b18\+(?!\d)|'
    r'\b('
    r'xxx+|hentai|ecchi|erotica?|erotism|softcore|pinku\s+eiga|pink\s+film|'
    r'sex\s+(?:video|tape|movie|film|scenes?|act|zanmai|comedy)|sexual|sexuality|sexed[- ]up|'
    r'eating\s+out|full\s+frontal|'
    r'jav|adult\s+(?:movie|film|video|content|only)|nude|nudity|naked|topless|bare\s+breast|uncensored|'
    r'hatsuj[ôo]|dirty\s+(?:couple|movie)|horny\s+couple|groper(?:\s+train)?|'
    r'futariecch?i|incha\s+couple|blowjob|brazzers|bangbros|creampie|cum|cumshot|'
    r'deepthroat|deep\s+throat|doggystyle|masturbat(?:ion|e)|milf|dilf|pov|squirt(?:ing)?|'
    r'threesome|foursome|pussy|cock|penis|vagina|anal\s+sex|tits|boobs|'
    r'pervert(?:ed|s|ion)?|porno?(?:graphy|graphic|s)?|sukebe|chikan|shishunki\s+sex|'
    r'swinger[s]?|playboy|penthouse|hustler|mofos|gangbang|orgy|striptease|stripper|'
    r'fetish|voyeur(?:ism)?|bdsm|trimmed\s+bush|hairy\s+bush|rape|'
    r'asses?|deep\s+inside|pure\s+evil|pure\s+pink|bikini\s+car\s+wash|sexploitation'
    r')\b',
    re.IGNORECASE
)


KIDS_SAFE_RATINGS = {
    # US MPAA
    "G", "PG", "PG-13", "PG13",
    # US TV Parental
    "TV-Y", "TV-Y7", "TV-Y7-FV", "TV-G", "TV-PG", "TV-14", "TV14",
    # UK / International
    "U", "PG", "12", "12A", "12+", "PG12", "FSK 0", "FSK 6", "FSK 12", "FSK0", "FSK6", "FSK12",
    "6", "6+", "0", "0+", "7", "7+", "10", "10+", "14", "14+", "14A", "ALL", "FAMILY",
    # India CBFC
    "U", "UA", "U/A", "U/A 7+", "U/A 13+", "UA 7+", "UA 13+",
    # Latin America / Europe (Apto / Tous publics / All ages)
    "ATP", "TP", "L", "SU", "TE", "APTO"
}


def is_kids_safe_certification(cert):
    """
    Returns True if certification/content rating is explicitly rated kids safe (<16 suitable).
    """
    if not cert:
        return False
    c = str(cert).strip().upper()
    if not c or is_mature_certification(c):
        return False
    if c in KIDS_SAFE_RATINGS:
        return True
    if any(k in c for k in ("PG-13", "TV-14", "TV-PG", "TV-G", "TV-Y", "PG", "FSK 12", "FSK 6", "FSK 0", "U/A", "UA")):
        return True
    return False


def is_mature_certification(cert):
    """
    Returns True if certification/content rating is intended for mature audiences (under 16 unsuitable).
    """
    if not cert:
        return False
    c = str(cert).strip().upper()
    if not c:
        return False
    # Explicit kids / general audience safe ratings are never mature.
    # Note: "A" in Spain, Mexico, Macau, Latin America stands for "Apto para todos los públicos" (All Ages).
    if c in ("A", "U", "UA", "U/A", "U/A 7+", "U/A 13+", "UA 7+", "UA 13+", "G", "PG", "PG-13", "PG13",
             "TV-Y", "TV-Y7", "TV-G", "TV-PG", "TV-14", "ATP", "TP", "L", "SU", "TE", "APTO"):
        return False
    if c in ("NR", "NOT RATED", "UNRATED"):
        return False
    if c in MATURE_RATINGS or c in ADULT_RATINGS:
        return True
    if any(k in c for k in ("TV-MA", "TVMA", "NC-17", "NC17", "FSK 16", "FSK 18", "MA 15+", "MA15+", "R18", "R-18", "R21", "CAT III", "CAT 3", "ADULT", "MATURE")):
        return True
    if re.search(r'\b(R|NC-17|TV-MA|AO|R18|R21)\b', c):
        if not re.search(r'\b(NR|PG|TV-PG|G|U)\b', c) or c == "R":
            return True
    # Check numeric age ratings >= 15/16 (e.g. 15, 16, 16+, 18, 18+, 21+, +16, M/16)
    if re.search(r'(?:^|[^\d])(1[5-9]|2\d)\+?(?:$|[^\d])', c):
        return True
    return False


# Countries where a bare "A" rating means all ages ("Apto").
_ALL_AGES_A_COUNTRIES = frozenset(("MO", "ES", "MX", "CO", "AR", "CL", "PT", "IT"))


def is_mature_item(item, check_cache=True):
    """
    Returns True if item is mature/erotic/adult and should be blocked under Kids Safe Mode (<16).
    """
    if not item or not isinstance(item, dict):
        return False

    # 1. Any adult item is mature
    if is_adult_item(item, check_cache=False, check_kids_mode=False):
        return True

    # 2. Check certification / content rating
    cert = item_age_certification(item)

    # A rating from a country in the Kids table is judged by that table, the
    # same one TMDb's Kids-mode list filter uses (so "A" is adults-only in
    # India but all ages in Spain).
    cert_country = str(item.get("certification_country") or "").strip().upper()
    if cert and cert_country:
        from . import tmdb_helper
        kind = "tv" if str(item.get("type") or "").lower() in ("series", "tv", "anime") else "movie"
        allowed = tmdb_helper.kids_allowed_certifications(cert_country, kind)
        if allowed is not None:
            if cert not in allowed:
                return True
            cert = ""  # an allowed rating; genres below still apply
        elif cert == "A" and cert_country in _ALL_AGES_A_COUNTRIES:
            cert = ""

    if is_mature_certification(cert):
        return True

    # If certification is "A" (CBFC A in India = 18+), only classify as mature if
    # origin is Indian and it is NOT an animated/family/kids title.
    if cert in ("A", "CBFC A", "CBFC: A") and not cert_country:
        genres = item.get("genres") or item.get("genre") or []
        if isinstance(genres, str):
            genre_list = [g.strip().lower() for g in genres.split(",")]
        elif isinstance(genres, list):
            genre_list = [str(g).strip().lower() for g in genres]
        else:
            genre_list = []
        is_family_or_kids = any(g in ("animation", "family", "kids", "children") for g in genre_list)
        if not is_family_or_kids:
            country = str(item.get("country") or "").lower()
            lang = str(item.get("language") or item.get("language_code") or "").lower()
            is_indian = "india" in country or lang in ("hindi", "hi", "tamil", "ta", "telugu", "te", "malayalam", "ml", "kannada", "kn", "bengali", "bn", "marathi", "mr")
            if is_indian:
                return True

    # Other countries' ratings only count when they mark adult content.
    from .tmdb_helper import EXPLICIT_ADULT_CERTIFICATIONS
    for ac in (item.get("all_certifications") or []):
        if str(ac).strip().upper() in EXPLICIT_ADULT_CERTIFICATIONS:
            return True

    # 3. Check mature genres
    genres = item.get("genres") or item.get("genre") or []
    if isinstance(genres, str):
        genre_list = [g.strip().lower() for g in genres.split(",")]
    elif isinstance(genres, list):
        genre_list = [str(g).strip().lower() for g in genres]
    else:
        genre_list = []
    if any(g in MATURE_GENRES for g in genre_list):
        return True
    if any(g in ("horror", "slasher", "gore") for g in genre_list):
        if not is_kids_safe_certification(cert):
            return True

    # 4. Check cache for resolved metadata
    if check_cache:
        item_id = item.get("id") or item.get("imdb_id")
        if item_id:
            try:
                cached = database.get_cached_metadata(item_id)
                if cached and isinstance(cached, dict):
                    return is_mature_item(cached, check_cache=False)
            except Exception:
                pass

    return False


def is_content_filtered(item, check_cache=True):
    """
    Returns True if content should be filtered based on current user preferences:
    - If Kids Safe Mode is active: filters mature and adult content.
    - If Hide Adult Content is active: filters adult/18+ content.
    """
    if not item or not isinstance(item, dict):
        return False
    if database.is_kids_safe_mode():
        return is_mature_item(item, check_cache=check_cache)
    if database.is_adults_only_mode():
        return is_below_r_rated_item(item, check_cache=check_cache)
    if database.is_adult_content_hidden():
        return is_adult_item(item, check_cache=check_cache)
    return False


def item_age_certification(item):
    """The item's age rating (e.g. 'PG-13', 'TV-MA', '16'), or '' when it has
    none. A bare number in "rating" is a vote score, not an age rating."""
    if not isinstance(item, dict):
        return ""
    for key in ("certification", "contentRating", "mpaa", "ageRating", "certification_badge"):
        val = str(item.get(key) or "").strip()
        # "7.0" is a vote score that landed in a rating field; "16" is an age.
        if val and not re.fullmatch(r"\d+\.\d+", val):
            return val.upper()
    val = str(item.get("rating") or "").strip()
    try:
        float(val)
        return ""
    except ValueError:
        return val.upper()


def _on_ui_thread():
    import threading
    return threading.current_thread() is threading.main_thread()


# Live channels, music and the like carry no age rating to look up.
_UNRATED_KINDS = frozenset((
    "tv", "channel", "channels", "tvchannel", "live", "events", "event",
    "music", "radio", "podcast", "podcasts",
))

# Item fields a rating lookup fills in (and the rating cache keeps).
_RATING_FIELDS = ("certification", "certification_country", "us_certification", "all_certifications", "adult",
                  "genres", "adult_plot")

# Item fields that hold an age rating or say where it is from.
_CERTIFICATION_FIELDS = ("certification", "contentRating", "mpaa", "ageRating", "certification_badge",
                         "certification_country", "us_certification", "all_certifications")


def _is_unrated_kind(item):
    return str(item.get("type") or item.get("media_type") or "").strip().lower() in _UNRATED_KINDS


def _rating_key(item, media_type):
    iid = str(item.get("id") or item.get("imdb_id") or "").strip()
    if not iid:
        return ""
    kind = str(item.get("type") or media_type or "movie").strip().lower()
    kind = "tv" if kind in ("series", "tv", "tvshow", "tvshows", "tv_series", "anime", "show") else "movie"
    if is_custom_plugin_route_id(iid):
        # Kept apart from ratings saved when the first title of that name was taken.
        kind += "-by-name"
    return f"{kind}:{iid}"


def _without_guessed_rating(it):
    """A copy of a plugin or addon card without the rating found for its name,
    which can be another film's: only its details page (or a new lookup,
    title_ratings) says which film it is. Other items are returned as they are."""
    iid = str(it.get("id") or "")
    if (not is_custom_plugin_route_id(iid) or _is_unrated_kind(it)
            ):
        return it
    from .title_identity import is_sure
    clean = {k: v for k, v in it.items() if k not in _CERTIFICATION_FIELDS}
    cached = database.get_cached_metadata(iid)
    if not is_sure(cached):
        clean.pop("imdb_id", None)  # may be from a match by name
    else:
        # Opened before, and matched by its own page or by the user.
        clean.update({k: cached[k] for k in _CERTIFICATION_FIELDS if cached.get(k)})
        if str(cached.get("imdb_id") or "").startswith("tt"):
            clean["imdb_id"] = cached["imdb_id"]
    return clean


def _apply_rating(item, rating):
    if rating.get("certification"):
        item["certification"] = rating["certification"]
    for key in ("all_certifications",):
        if rating.get(key):
            item[key] = list(rating[key])
    for key in ("certification_country", "us_certification"):
        if rating.get(key):
            item[key] = rating[key]
    for key in ("adult", "adult_plot"):
        if rating.get(key):
            item[key] = True
    if rating.get("genres") and not item.get("genres"):
        item["genres"] = list(rating["genres"])


_BATCH_SIZE = 6


def prefilter_kids_safe_items(items, media_type="movie", max_resolve=None, drop_unverified=False,
                              on_progress=None, on_batch=None, is_cancelled=None):
    """
    Ensures that when Kids Safe Mode (<16) or Hide Adult Content is enabled,
    no mature or unverified mature items pass through into catalog rows or grids.
    Pre-resolves missing certifications using local SQLite cache and fast TMDb batch lookups.

    Under "R-Rated & 18+ Only" it keeps only titles rated R, 16+ or 18+
    (or carrying adult signals), dropping those whose rating stays unknown.

    TMDb's own lists come already filtered for the rating mode (they carry it
    as "rating_mode"). Titles from any other catalog (Stremio, custom and
    Nuvio addons) are judged the same way here: under Kids Safe Mode and
    R-Rated / 18+ Only each one's rating is looked up, and one whose rating
    cannot be found is dropped. Under Hide 18+ alone the first ``max_resolve``
    (default 30) are looked up and the rest kept.

    ``on_progress(done, total)`` is called from worker threads as the age
    rating lookups finish (Home's loading screen counts them).

    ``on_batch(items)`` is called from this thread with kept titles, in
    list order, as soon as each run of them is decided (every ``_BATCH_SIZE``
    titles), so a grid can show cards while later lookups still run. The
    return value is still every kept title, those batches included.

    ``is_cancelled()`` returning True (the view was left or rebuilt) stops
    the lookups not yet started, so a superseded view does not hold TMDb's
    request slots the current one needs; the titles not yet decided are
    then left out.

    ``drop_unverified`` is kept for callers (search); every mode that drops
    unconfirmed titles now does so everywhere.
    """
    if not items or not isinstance(items, list):
        return items

    if not database.is_adult_content_hidden() and not database.is_kids_safe_mode():
        return items

    kids = database.is_kids_safe_mode()
    adults_only = database.is_adults_only_mode()
    mode = database.rating_mode()
    strict = bool(mode)
    if max_resolve is None:
        # A rating mode looks up every title: TMDb's lists need none, and
        # answers are cached for a week.
        max_resolve = 200 if strict else 30

    # 1. Immediate local SQLite cache pass (0ms)
    try:
        database.hydrate_items_from_metadata(items, media_type=media_type)
    except Exception:
        pass

    if kids:
        items[:] = [_without_guessed_rating(it) if isinstance(it, dict) else it for it in items]

    def _trusted(it):
        return bool(mode) and it.get("rating_mode") == mode

    # Ratings looked up earlier (by this filter, on any thread).
    rating_keys = {}
    for it in items:
        if (isinstance(it, dict) and not item_age_certification(it)
                and not _trusted(it) and not _is_unrated_kind(it)):
            key = _rating_key(it, media_type)
            if key:
                rating_keys[id(it)] = key
    if rating_keys:
        saved = database.get_cached_item_ratings(set(rating_keys.values()))
        if saved:
            for it in items:
                key = rating_keys.get(id(it))
                if key and key in saved:
                    _apply_rating(it, saved[key])

    # 2. Fast filter out any items already confirmed to be adult or mature
    initial_clean = [it for it in items if isinstance(it, dict) and not (is_adult_item(it) or is_content_filtered(it))]

    # 3. Look up items that carry no age rating, in rows and search alike:
    # a title TMDb lists no rating for is unrated (NR), which Hide 18+
    # hides unless it is a documentary, concert or the like. A numeric
    # "rating" is a vote score (TMDb's vote_average), not an age rating, so
    # it does not count. Answers are cached for a week.
    unresolved = [it for it in initial_clean
                  if not item_age_certification(it) and not _trusted(it) and not _is_unrated_kind(it)]
    unverified = set()
    # Live channels and music have no rating to find: R-Rated & 18+ Only
    # hides them, Kids Safe Mode judges them by their titles alone.
    if adults_only:
        unverified.update(id(it) for it in initial_clean if _is_unrated_kind(it))
    # Never wait on the network on the UI thread (cached rows are read
    # there); the worker that loads the row does the lookups.
    if unresolved and _on_ui_thread():
        unverified.update(id(it) for it in unresolved)
        unresolved = []

    def _keeps(it):
        """The final verdict on an item whose lookup (if any) is done.
        Kids Safe Mode, "R-Rated & 18+ Only" and "18+ Only" show only
        titles whose rating is known (as TMDb's own lists do), so they drop
        every unverified one."""
        if id(it) in unverified and strict:
            return False
        if is_adult_item(it) or is_content_filtered(it):
            return False
        if not kids:
            return True
        g_list = _genre_list(it)
        if any(g in MATURE_GENRES for g in g_list):
            return False
        if any(g in ("horror", "slasher", "gore") for g in g_list):
            if not is_kids_safe_certification(item_age_certification(it)):
                return False
        return True

    # Titles are handed to ``on_batch`` in list order as soon as every title
    # before them is decided, so a grid fills while later lookups run.
    pending = set()
    emitted = [0]       # items of initial_clean decided and passed on
    batch = []

    def _advance(final=False):
        while emitted[0] < len(initial_clean) and id(initial_clean[emitted[0]]) not in pending:
            it = initial_clean[emitted[0]]
            emitted[0] += 1
            if _keeps(it):
                batch.append(it)
        if on_batch and batch and (final or len(batch) >= _BATCH_SIZE):
            try:
                on_batch(list(batch))
            except Exception:
                pass
            batch.clear()

    if unresolved:
        def _cancelled():
            try:
                return bool(is_cancelled and is_cancelled())
            except Exception:
                return False

        def _resolve_worker(it):
            # A refused request (the host's polite window was busy) is not a
            # verdict, so it is asked once more.
            if _cancelled():
                return False
            return _resolve_once(it) or (not _cancelled() and _resolve_once(it))

        def _resolve_once(it):
            try:
                from . import tmdb_helper
                iid = str(it.get("id") or it.get("imdb_id") or "")
                if not iid:
                    return False
                mtype = it.get("type") or media_type
                tmdb_id = it.get("raw_id") if iid.startswith("tmdb:") else None
                if iid.startswith("tmdb:"):
                    tmdb_id = tmdb_id or iid.split(":")[1]
                imdb = iid if re.match(r"tt\d+", iid) else str(it.get("imdb_id") or "")
                if tmdb_id and str(tmdb_id).isdigit():
                    res = tmdb_helper.fetch_tmdb_certification(tmdb_id, media_type=mtype)
                elif re.match(r"tt\d+", imdb):
                    # One request for a movie, two for a series.
                    res = tmdb_helper.fetch_tmdb_rating_by_imdb(imdb, media_type=mtype)
                else:
                    year = None
                    try:
                        year = database.extract_clean_year(it) or None
                    except Exception:
                        pass
                    name = it.get("title") or it.get("name")
                    res = {}
                    if not adults_only and is_custom_plugin_route_id(iid):
                        from .title_ratings import fetch_named_title_rating
                        res = fetch_named_title_rating(
                            iid, name, year, mtype,
                            lambda rating: is_adult_item({"type": mtype, **rating}, check_cache=False))
                    if res == {}:
                        res = tmdb_helper.fetch_title_language_and_genres(
                            iid, media_type=mtype, title=name, year=year)
                if not isinstance(res, dict):
                    return False
                _apply_rating(it, res)
                # Found, but TMDb's rating data did not come: under a rating
                # mode that is no verdict ("NR" is one).
                if strict and not it.get("certification") and not it.get("adult"):
                    return False
                return True
            except Exception:
                return False

        # Lookups run in their own threads: keep the caller's priority, so
        # a Home row's lookups still give way to a search.
        from .api import carry_request_priority
        _resolve_worker = carry_request_priority(_resolve_worker)
        to_resolve = unresolved[:max_resolve]
        unverified.update(id(it) for it in unresolved[max_resolve:])
        pending.update(id(it) for it in to_resolve)
        _advance()
        from .api import catalog_window_permits, _TMDB_API_HOST
        results = {}
        if len(to_resolve) == 1:
            results[id(to_resolve[0])] = _resolve_worker(to_resolve[0])
            if on_progress:
                on_progress(1, 1)
        else:
            import concurrent.futures
            # No more lookups at once than TMDb's request window admits.
            # The lookups all go to TMDb's API.
            workers = min(len(to_resolve), catalog_window_permits(_TMDB_API_HOST))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
                futures = {executor.submit(_resolve_worker, it): it for it in to_resolve}
                for n, fut in enumerate(concurrent.futures.as_completed(futures), 1):
                    if _cancelled():
                        executor.shutdown(wait=False, cancel_futures=True)
                        unverified.update(id(it) for it in to_resolve if id(it) not in results)
                        items[:] = [it for it in initial_clean[:emitted[0]] if _keeps(it)]
                        return items
                    it = futures[fut]
                    try:
                        results[id(it)] = bool(fut.result())
                    except Exception:
                        results[id(it)] = False
                    if not results[id(it)]:
                        unverified.add(id(it))
                    pending.discard(id(it))
                    if on_progress:
                        on_progress(n, len(to_resolve))
                    _advance()
        unverified.update(id(it) for it in to_resolve if not results.get(id(it)))
        pending.clear()

        # Keep the answers, so the next read (on any thread) needs no lookup.
        found = {}
        for it in to_resolve:
            if not results.get(id(it)):
                continue
            key = _rating_key(it, media_type)
            if key:
                rating = {k: it.get(k) for k in _RATING_FIELDS if it.get(k)}
                if not isinstance(rating.get("genres", []), list):
                    del rating["genres"]
                # "" means TMDb answered and lists no rating.
                rating.setdefault("certification", it.get("certification") or "")
                found[key] = rating
        if found:
            database.save_item_ratings(found)

    # 4. Final pass: whatever on_batch was not given yet is judged here; the
    # return value is every kept title, batches included.
    final_items = [it for it in initial_clean if _keeps(it)]
    items[:] = final_items
    return items


# Ratings that only mean 18+ in some countries; elsewhere the same letters
# mean something milder ("A" is all ages in Spain, Mexico and Macau).
_ADULT_RATINGS_BY_COUNTRY = {
    "IN": frozenset(("A",)),  # CBFC: Adults Only
}

_EIGHTEEN_PLUS_RE = re.compile(r'(?:^|[^\d])(1[89]|[2-9]\d)\+?(?:$|[^\d])')


def is_18_plus_certification(cert, country=None):
    """True for a rating that admits adults only, however it is written:
    TV-MA in any form (TV MA, TVMA, TV-MA-L), NC-17/NC17/NC 17, and any
    rating naming an age of 18 or more (18, FSK18, BBFC 18, R 18, M18, C18,
    K-18, -18, R21). ``country`` adds that country's own adults-only ratings,
    such as India's "A"."""
    c = str(cert or "").strip().upper()
    if not c or c in ("NR", "NOT RATED", "UNRATED"):
        return False
    iso = str(country or "").strip().upper()
    if c in _ADULT_RATINGS_BY_COUNTRY.get(iso, ()):
        return True
    compact = re.sub(r"[\s\-_.]", "", c)
    if compact.startswith("TVMA") or compact.startswith("NC17"):
        return True
    return bool(_EIGHTEEN_PLUS_RE.search(c))


_SIXTEEN_PLUS_RE = re.compile(r'(?:^|[^\d])(1[6-9]|[2-9]\d)\+?(?:$|[^\d])')

# The US "R" however it is written. "R-13" (Philippines) carries its own
# age and is judged by it instead.
_US_R_RATINGS = frozenset(("R", "RATEDR", "MPAAR", "USR", "RRATED"))


# Title words Hide R-rated hides on, whatever the rating says ("Sex with
# P3" is a 15-rated documentary). Only titles are checked: plot summaries
# of ordinary films mention sex too often. Whole words, so "Essex" and
# "Sussex" pass.
RESTRICTED_TITLE_REGEX = re.compile(
    r'\b18\+(?!\d)|'
    r'\b('
    r'sex|sexy|sexo|sexe|sexify|sexting|sexual(?:ity|ly)?|porn\w*|erotic\w*|erotica|'
    r'nude|nudes|nudist\w*|nudity|lust\w*|kink\w*|seduc\w*|sensual\w*|'
    r'orgasm\w*|orgy|orgies|fetish\w*|strip(?:per|pers|tease|club)s?|'
    r'brothel\w*|hooker\w*|prostitut\w*|escorts?|call\s+girls?|'
    r'swing(?:er|ers|ing)\s*(?:club|couples?|wives)?|lingerie|steamy|naughty|horny|'
    r'xxx+|nsfw|playboy|penthouse'
    r')\b',
    re.IGNORECASE,
)


def has_restricted_title(item):
    """True when the item's title names sex, porn, nudity and the like."""
    if not isinstance(item, dict):
        return False
    for key in ("title", "name", "catalog_title", "original_title", "originalTitle"):
        text = item.get(key)
        if text and RESTRICTED_TITLE_REGEX.search(str(text)):
            return True
    return False


def is_restricted_certification(cert, country=None):
    """True for a rating Hide R-rated hides: every 18+ rating, the US "R",
    and any rating naming an age of 16 or more ("16", "FSK 16", "R-16",
    "17+", "M17")."""
    if is_18_plus_certification(cert, country):
        return True
    c = str(cert or "").strip().upper()
    if not c or c in ("NR", "NOT RATED", "UNRATED"):
        return False
    if re.sub(r"[\s\-_.:]", "", c) in _US_R_RATINGS:
        return True
    return bool(_SIXTEEN_PLUS_RE.search(c))


def is_adult_item(item, check_cache=True, check_kids_mode=True):
    if not item or not isinstance(item, dict):
        return False

    if check_kids_mode and database.is_kids_safe_mode():
        return is_mature_item(item, check_cache=check_cache)
    if check_kids_mode and database.is_adults_only_mode():
        return is_below_r_rated_item(item, check_cache=check_cache)

    if item.get("adult") is True or item.get("isAdult") is True:
        return True

    item_type = str(item.get("type") or "").strip().lower()
    if item_type in ("adult", "nsfw", "18+"):
        return True

    # An explicit rating in any country marks adult content, even when the
    # chosen rating country gives a milder one.
    from .tmdb_helper import EXPLICIT_ADULT_CERTIFICATIONS
    for ac in (item.get("all_certifications") or []):
        if str(ac).strip().upper() in EXPLICIT_ADULT_CERTIFICATIONS:
            return True

    rating = str(item.get("certification") or item.get("contentRating") or item.get("rating") or item.get("mpaa") or "").strip().upper()
    if is_18_plus_certification(rating, item.get("certification_country")):
        return True
    if database.is_restricted_content_hidden():
        if is_restricted_certification(rating, item.get("certification_country")):
            return True
        if has_restricted_title(item):
            return True
        # Hide R-rated hides every unrated title, documentaries included.
        if rating in ("NR", "NOT RATED", "UNRATED"):
            return True
    if rating in ADULT_RATINGS or any(r in rating for r in ["R18", "NC-17", "NC17", "NC 17", "XXX", "18+", "ADULT", "PORN"]):
        if rating in ("NR", "NOT RATED", "UNRATED"):
            # When rating is NR / UNRATED, it indicates the absence of an MPAA rating.
            # Erotic films and sex comedies (e.g. Eating Out: Drama Camp) released unrated
            # must be filtered as adult, while non-adult unrated genres (documentaries, musicals,
            # concerts, family, kids, animation, biography, history, news) remain safe.
            genres = item.get("genres") or item.get("genre") or []
            if isinstance(genres, str):
                genre_list = [g.strip().lower() for g in genres.split(",")]
            elif isinstance(genres, list):
                genre_list = [str(g).strip().lower() for g in genres]
            else:
                genre_list = []

            safe_unrated_genres = {
                "documentary", "music", "musical", "family", "kids", "children",
                "animation", "biography", "history", "news"
            }
            title = str(item.get("name") or item.get("title") or "")
            desc = str(item.get("description") or item.get("overview") or "")
            catalog_title = str(item.get("catalog_title") or "")
            genres_str = " ".join(genre_list)

            has_adult_signal = bool(
                ADULT_KEYWORD_REGEX.search(title)
                or ADULT_KEYWORD_REGEX.search(catalog_title)
                or ADULT_KEYWORD_REGEX.search(desc)
                or ADULT_KEYWORD_REGEX.search(genres_str)
                or any(g in ADULT_GENRES_TAGS for g in genre_list)
                or any(g in MATURE_GENRES for g in genre_list)
            )

            if has_adult_signal:
                return True

            if any(g in safe_unrated_genres for g in genre_list):
                return False
        return True

    genres = item.get("genres") or item.get("genre") or []
    if isinstance(genres, str):
        genre_list = [g.strip().lower() for g in genres.split(",")]
    elif isinstance(genres, list):
        genre_list = [str(g).strip().lower() for g in genres]
    else:
        genre_list = []

    for g in genre_list:
        if g in ADULT_GENRES_TAGS:
            return True

    if item.get("adult_plot"):
        return True

    title = str(item.get("name") or item.get("title") or "")
    desc = str(item.get("description") or item.get("overview") or "")

    # Scraper tags such as "[18+]" are removed from the display title but
    # stay in the raw catalog title.
    catalog_title = str(item.get("catalog_title") or "")

    if (ADULT_KEYWORD_REGEX.search(title) or ADULT_KEYWORD_REGEX.search(desc)
            or ADULT_KEYWORD_REGEX.search(catalog_title)):
        return True

    genres_str = " ".join(genre_list)
    if ADULT_KEYWORD_REGEX.search(genres_str):
        return True

    # Fast check of local SQLite metadata cache for already resolved adult flags/metadata
    if check_cache:
        item_id = item.get("id") or item.get("imdb_id")
        if item_id:
            try:
                cached = database.get_cached_metadata(item_id)
                if cached and isinstance(cached, dict):
                    return is_adult_item(cached, check_cache=False)
            except Exception:
                pass

    return False


_UNRATED = frozenset(("NR", "NOT RATED", "UNRATED"))
_FAMILY_GENRES = frozenset(("family", "kids", "children"))


def _genre_list(item):
    genres = item.get("genres") or item.get("genre") or []
    if isinstance(genres, str):
        return [g.strip().lower() for g in genres.split(",")]
    if isinstance(genres, list):
        return [str(g).strip().lower() for g in genres]
    return []


def _has_adult_signal(item, check_plot=False):
    """Adult genres, or adult words in the title or catalog title (and the
    plot, when asked: its word list is too eager for rated titles)."""
    genre_list = _genre_list(item)
    if any(g in ADULT_GENRES_TAGS or g in MATURE_GENRES for g in genre_list):
        return True
    texts = [item.get("name"), item.get("title"), item.get("catalog_title"), " ".join(genre_list)]
    if check_plot:
        texts += [item.get("description"), item.get("overview")]
    return any(t and ADULT_KEYWORD_REGEX.search(str(t)) for t in texts)


def is_r_rated_or_adult_item(item, eighteen_only=False):
    """True for what "R-Rated & 18+ Only" shows: adult titles, every 18+
    rating, the US "R", TV-MA and any rating naming an age of 16 or more.
    With ``eighteen_only`` ("18+ Only") R and 16+ ratings do not count, nor
    do the milder title words Hide R-rated hides on. An unrated title counts
    only when it carries adult signals."""
    if not isinstance(item, dict):
        return False
    if item.get("adult") is True or item.get("isAdult") is True:
        return True
    if str(item.get("type") or "").strip().lower() in ("adult", "nsfw", "18+"):
        return True
    from .tmdb_helper import EXPLICIT_ADULT_CERTIFICATIONS
    if any(str(ac).strip().upper() in EXPLICIT_ADULT_CERTIFICATIONS
           for ac in (item.get("all_certifications") or [])):
        return True
    cert = item_age_certification(item)
    if eighteen_only:
        # A US rating below 18 (R, PG-13) settles it: other countries' 18
        # ratings are given to R films too.
        us_cert = str(item.get("us_certification") or "").strip().upper()
        if us_cert and us_cert not in _UNRATED:
            if is_18_plus_certification(us_cert, "US"):
                return True
            cert = us_cert
    rated_enough = is_18_plus_certification if eighteen_only else is_restricted_certification
    if cert and cert not in _UNRATED and rated_enough(cert, item.get("certification_country")):
        return True
    if _has_adult_signal(item) or (not eighteen_only and has_restricted_title(item)):
        return True
    # An unrated (or not yet looked up) title's plot may say what it is.
    return (not cert or cert in _UNRATED) and _has_adult_signal(item, check_plot=True)


def is_below_r_rated_item(item, check_cache=True, eighteen_only=None):
    """True when "R-Rated & 18+ Only" hides the item: it is rated below R
    (PG-13, TV-14, 12A, ...), unrated without adult signals, or a family or
    kids title. Under "18+ Only" a rating below 18 (R, 16) is hidden too. A
    title whose rating is not known yet is kept; catalog rows and search
    look ratings up first (prefilter_kids_safe_items)."""
    if not isinstance(item, dict):
        return False
    if eighteen_only is None:
        eighteen_only = database.is_18_only_mode()
    if is_r_rated_or_adult_item(item, eighteen_only=eighteen_only):
        return False
    if item_age_certification(item):
        return True  # rated, and below R; NR without adult signals too
    if any(g in _FAMILY_GENRES for g in _genre_list(item)):
        return True
    if check_cache:
        item_id = item.get("id") or item.get("imdb_id")
        if item_id:
            try:
                cached = database.get_cached_metadata(item_id)
                if cached and isinstance(cached, dict):
                    return is_below_r_rated_item(cached, check_cache=False,
                                                 eighteen_only=eighteen_only)
            except Exception:
                pass
    return False


def does_genre_match_filter(candidate_genre, target_genre):
    """
    Checks if a candidate genre (e.g. from catalog options or item genres)
    matches the target filter genre, supporting aliases, numeric IDs, and compound genres like 'Action & Adventure'.
    """
    if not candidate_genre or not target_genre:
        return False

    cand_str = str(candidate_genre).strip().lower()
    tgt = str(target_genre).strip().lower()

    # Translate numeric TMDB genre IDs if candidate is numeric
    if cand_str.isdigit():
        gid = int(cand_str)
        if gid in TMDB_GENRES:
            cand_str = TMDB_GENRES[gid].lower()
            if gid == 10759 and tgt in ("action", "adventure"):
                return True
            elif gid == 10765 and tgt in ("sci-fi", "science fiction", "fantasy"):
                return True
            elif gid == 10762 and tgt in ("kids", "family"):
                return True
            elif gid == 10768 and tgt in ("war", "politics"):
                return True

    if cand_str == tgt:
        return True

    # Language code and name mapping
    from . import database
    if database.is_language_genre(tgt):
        tgt_code = database.get_language_code(tgt)
        cand_code = database.get_language_code(cand_str)
        if tgt_code and cand_code and tgt_code == cand_code:
            return True
        if tgt_code and cand_str == tgt_code:
            return True
        if cand_code and tgt == cand_code:
            return True

    # Compound and alias mappings
    if tgt in ("action & adventure", "action and adventure"):
        return "action" in cand_str or "adventure" in cand_str
    if tgt in ("sci-fi & fantasy", "sci-fi and fantasy", "science fiction & fantasy"):
        return "sci-fi" in cand_str or "science fiction" in cand_str or "fantasy" in cand_str
    if tgt in ("war & politics", "war and politics"):
        return "war" in cand_str or "politics" in cand_str
    if cand_str in ("action & adventure", "action and adventure"):
        return "action" in tgt or "adventure" in tgt
    if cand_str in ("sci-fi & fantasy", "sci-fi and fantasy", "science fiction & fantasy"):
        return "sci-fi" in tgt or "science fiction" in tgt or "fantasy" in tgt
    if cand_str in ("war & politics", "war and politics"):
        return "war" in tgt or "politics" in tgt
    if tgt == "action":
        return "action" in cand_str
    if tgt == "adventure":
        return "adventure" in cand_str
    if tgt in ("animation", "anime"):
        return "animation" in cand_str or "anime" in cand_str or "animated" in cand_str
    if tgt in ("sci-fi", "science fiction"):
        return "sci-fi" in cand_str or "science fiction" in cand_str
    if tgt in ("reality", "reality-tv"):
        return "reality" in cand_str
    if tgt in ("talk", "talk-show"):
        return "talk" in cand_str
    if tgt in ("tv movie", "tv-movie"):
        return "tv movie" in cand_str or "tv-movie" in cand_str
    if tgt in ("game-show", "game show"):
        return "game-show" in cand_str or "game show" in cand_str
    if tgt in ("film-noir", "film noir", "noir"):
        return "film-noir" in cand_str or "film noir" in cand_str or "noir" in cand_str
    if tgt in ("family", "kids", "children"):
        return "family" in cand_str or "kids" in cand_str or "children" in cand_str
    if tgt in ("romance", "romantic"):
        return "romance" in cand_str or "romantic" in cand_str
    if tgt in ("music", "musical"):
        return "music" in cand_str or "musical" in cand_str
    if tgt in ("history", "historical"):
        return "history" in cand_str or "historical" in cand_str
    if tgt in ("biography", "biographical"):
        return "biography" in cand_str or "biographical" in cand_str
    if tgt == "comedy":
        return "comedy" in cand_str
    if tgt == "drama":
        return "drama" in cand_str
    if tgt == "horror":
        return "horror" in cand_str
    if tgt == "thriller":
        return "thriller" in cand_str or "suspense" in cand_str
    if tgt == "mystery":
        return "mystery" in cand_str
    if tgt == "crime":
        return "crime" in cand_str
    if tgt == "documentary":
        return "documentary" in cand_str or "docuseries" in cand_str
    if tgt == "fantasy":
        return "fantasy" in cand_str
    if tgt == "war":
        return "war" in cand_str
    if tgt == "western":
        return "western" in cand_str

    # Word boundary match as fallback
    if re.search(r'\b' + re.escape(tgt) + r'\b', cand_str):
        return True
    return False


def filter_items_by_genre(items, genre, media_type=None):
    """
    Strictly filter items by the specified IMDb genre or language genre and media type.
    Items with known genres or language (from response or cache) that do NOT match are excluded.
    Items incompatible with media_type are excluded.
    """
    if not items:
        return []

    from . import database

    # If no genre filtering requested, still enforce media_type compatibility if provided
    if not genre or genre in ("All", "All Genres", "Genre", "all"):
        if media_type and media_type != "all":
            return [it for it in items if is_item_type_compatible(it, media_type)]
        return items or []

    g_norm = str(genre).strip().lower()

    # If the filter is a 4-digit year, filter by release year, NOT narrative genre
    if g_norm.isdigit() and len(g_norm) == 4:
        filtered = []
        for item in items:
            if media_type and media_type not in ("all", "discover"):
                if not is_item_type_compatible(item, media_type):
                    continue
            y = database.extract_clean_year(item)
            if not y:
                item_id = item.get("id") or item.get("imdb_id")
                if item_id:
                    c_meta = database.get_cached_metadata(item_id, media_type or item.get("type"))
                    if c_meta:
                        y = database.extract_clean_year(c_meta)
            if not y or y == g_norm:
                filtered.append(item)
        return filtered

    filtered = []
    is_lang_filter = database.is_language_genre(g_norm)

    for item in items:
        # Prefer the catalog response first. SQLite metadata is a fallback for
        # items whose response does not include genre/language information.
        has_item_genres = bool(item.get("genres") or item.get("genre") or item.get("genre_ids"))
        has_item_lang = bool(item.get("language"))
        cached_meta = None
        item_id = item.get("id") or item.get("imdb_id")
        metadata_checked = False

        # Extract and normalize all genre signals
        item_genres = set()

        def _add_genre_entry(v):
            if not v:
                return
            if isinstance(v, (int, float)):
                gid = int(v)
                if gid in TMDB_GENRES:
                    item_genres.add(TMDB_GENRES[gid].lower())
                    if gid == 10759:
                        item_genres.add("action")
                        item_genres.add("adventure")
                    elif gid == 10765:
                        item_genres.add("sci-fi")
                        item_genres.add("fantasy")
                    elif gid == 10762:
                        item_genres.add("kids")
                        item_genres.add("family")
                    elif gid == 10768:
                        item_genres.add("war")
                        item_genres.add("politics")
                return
            if isinstance(v, dict):
                if v.get("name"):
                    _add_genre_entry(v["name"])
                if v.get("id"):
                    _add_genre_entry(v["id"])
                return
            s = str(v).strip().lower()
            if not s:
                return
            if s.isdigit():
                gid = int(s)
                if gid in TMDB_GENRES:
                    item_genres.add(TMDB_GENRES[gid].lower())
                    if gid == 10759:
                        item_genres.add("action")
                        item_genres.add("adventure")
                    elif gid == 10765:
                        item_genres.add("sci-fi")
                        item_genres.add("fantasy")
                    elif gid == 10762:
                        item_genres.add("kids")
                        item_genres.add("family")
                    elif gid == 10768:
                        item_genres.add("war")
                        item_genres.add("politics")
                return
            for sub in re.split(r'[,/|]+', s):
                sub_clean = sub.strip()
                if sub_clean:
                    # Normalize language names/codes separately so values
                    # such as "en-US" compare as the canonical English label.
                    lang_value = sub_clean.split("-", 1)[0] if "-" in sub_clean else sub_clean
                    normalized_lang = database.normalize_imdb_genre(lang_value)
                    if normalized_lang and database.is_language_genre(normalized_lang):
                        item_genres.add(normalized_lang.lower())
                    else:
                        item_genres.add(sub_clean)

        for src in (item,):
            if not src or not isinstance(src, dict):
                continue
            for k in ("genres", "genre", "genre_ids"):
                raw = src.get(k)
                if isinstance(raw, list):
                    for elem in raw:
                        _add_genre_entry(elem)
                elif raw is not None:
                    _add_genre_entry(raw)
            for k in ("language", "languages", "original_language", "spoken_languages"):
                raw = src.get(k)
                if isinstance(raw, list):
                    for elem in raw:
                        _add_genre_entry(elem)
                elif raw is not None:
                    _add_genre_entry(raw)
            if src.get("country"):
                c_str = str(src.get("country")).lower()
                if "india" in c_str:
                    _add_genre_entry("Hindi")
                elif "japan" in c_str:
                    _add_genre_entry("Japanese")
                elif "korea" in c_str:
                    _add_genre_entry("Korean")

        # Consult cached metadata only when the item response cannot answer
        # the genre/language question. This avoids one SQLite lookup for every
        # fully described item while preserving the DB fallback.
        if (not item_genres or (is_lang_filter and not has_item_lang)) and item_id:
            metadata_checked = True
            metadata_ids = [item_id]
            seen_metadata_ids = {str(item_id)}
            for candidate_id in [item.get("imdb_id")] + list(item.get("alias_ids") or []):
                if candidate_id and str(candidate_id) not in seen_metadata_ids:
                    seen_metadata_ids.add(str(candidate_id))
                    metadata_ids.append(candidate_id)
            cached_meta = database.get_cached_metadata(metadata_ids, media_type or item.get("type"))
            if cached_meta and isinstance(cached_meta, dict):
                for key in ("genres", "genre", "genre_ids", "language", "original_language", "spoken_languages"):
                    raw = cached_meta.get(key)
                    if isinstance(raw, list):
                        for elem in raw:
                            _add_genre_entry(elem)
                    elif raw is not None:
                        _add_genre_entry(raw)
                if cached_meta.get("country"):
                    c_str = str(cached_meta.get("country")).lower()
                    if "india" in c_str:
                        _add_genre_entry("Hindi")
                    elif "japan" in c_str:
                        _add_genre_entry("Japanese")
                    elif "korea" in c_str:
                        _add_genre_entry("Korean")
        # Check media type after the optional metadata fallback so an item
        # without a type does not trigger a second metadata lookup internally.
        if media_type and media_type != "all" and not (metadata_checked and not cached_meta and not (item.get("type") or item.get("media_type"))):
            if not is_item_type_compatible(item, media_type, cached_meta=cached_meta):
                continue

        # Check if type is anime
        itype = str(item.get("type") or (cached_meta.get("type") if cached_meta else "")).strip().lower()
        if itype == "anime":
            item_genres.add("anime")
            item_genres.add("animation")
            item_genres.add("japanese")

        if is_lang_filter:
            known_languages = set()
            for value in item_genres:
                normalized = database.normalize_imdb_genre(value)
                if normalized and database.is_language_genre(normalized):
                    known_languages.add(normalized.lower())
            if not known_languages:
                title = (item.get("title") or item.get("name") or "")
                if re.search(r'[\u0900-\u097F]', title):
                    known_languages.add("hindi")
                elif re.search(r'[\u0B80-\u0BFF]', title):
                    known_languages.add("tamil")
                elif re.search(r'[\u0C00-\u0C7F]', title):
                    known_languages.add("telugu")
                elif re.search(r'[\u0C80-\u0CFF]', title):
                    known_languages.add("kannada")
                elif re.search(r'[\u0D00-\u0D7F]', title):
                    known_languages.add("malayalam")
                elif re.search(r'[\u3040-\u30FF\u31F0-\u31FF]', title):
                    known_languages.add("japanese")
                elif re.search(r'[\uAC00-\uD7AF]', title):
                    known_languages.add("korean")
                # Latin-script titles do not prove that a title is English:
                # many Hindi and other-language titles are transliterated. Keep
                # unknown-language items instead of guessing that they are English.
            if not known_languages or any(does_genre_match_filter(language, g_norm) for language in known_languages):
                filtered.append(item)
            continue

        if item_genres:
            if any(does_genre_match_filter(ig, g_norm) for ig in item_genres):
                filtered.append(item)
            # If item has known genres and did NOT match, discard it!
        else:
            # If genres are not yet known, keep the item (its media type is already verified)
            filtered.append(item)

    return filtered


def filter_items_by_country(items, country, media_type=None):
    """
    Strictly filter items by the specified country and media type.
    Items with known country from response or cache that do NOT match are excluded.
    Items incompatible with media_type are excluded.
    """
    if not items:
        return []

    from . import database

    if not country or country in ("All", "All Countries", "Country", "all"):
        if media_type and media_type != "all":
            return [it for it in items if is_item_type_compatible(it, media_type)]
        return items or []

    c_norm = database.normalize_country_name(country).lower()
    filtered = []

    # Providers label most non-US titles by language only, so an item's language
    # stands in for its country when no country field exists. A country such as
    # India spans ten cinemas, hence the per-country language lists in database.
    def _add_language_guess(val):
        if not val:
            return
        for guessed in database.get_countries_for_language(val):
            item_countries.add(guessed)

    for item in items:
        if not isinstance(item, dict):
            continue
        if media_type and media_type not in ("all", "discover"):
            if not is_item_type_compatible(item, media_type):
                continue

        item_countries = set()

        def _add_country_val(val):
            if not val:
                return
            if isinstance(val, str):
                for part in val.split(","):
                    norm = database.normalize_country_name(part).lower()
                    if norm:
                        item_countries.add(norm)
            elif isinstance(val, list):
                for elem in val:
                    if isinstance(elem, str):
                        for part in elem.split(","):
                            norm = database.normalize_country_name(part).lower()
                            if norm:
                                item_countries.add(norm)
                    elif isinstance(elem, dict):
                        c_name = elem.get("name") or elem.get("iso_3166_1")
                        if c_name:
                            norm = database.normalize_country_name(c_name).lower()
                            if norm:
                                item_countries.add(norm)

        for k in ("country", "countries", "origin_country", "production_countries"):
            _add_country_val(item.get(k))

        if not item_countries:
            _add_language_guess(item.get("language") or item.get("original_language"))

        item_id = item.get("id") or item.get("imdb_id")
        if not item_countries and item_id:
            c_meta = database.get_cached_metadata(item_id, media_type or item.get("type"))
            if c_meta and isinstance(c_meta, dict):
                for k in ("country", "countries", "origin_country", "production_countries"):
                    _add_country_val(c_meta.get(k))
                if not item_countries:
                    _add_language_guess(c_meta.get("language") or c_meta.get("original_language"))

        if not item_countries and item_id:
            try:
                with database._cache_db_lock:
                    conn = database._get_cache_db()
                    cursor = conn.cursor()
                    cursor.execute("SELECT country FROM item_countries WHERE item_id = ?", (str(item_id),))
                    for row in cursor.fetchall():
                        if row and row[0]:
                            norm = database.normalize_country_name(row[0]).lower()
                            if norm:
                                item_countries.add(norm)
            except Exception:
                pass

        if c_norm in item_countries or any(c_norm in x or x in c_norm for x in item_countries):
            filtered.append(item)

    return filtered
