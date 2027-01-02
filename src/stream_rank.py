# stream_rank.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""How streams are ordered: the user's audio languages, resolutions, stream
type and providers, and which streams Play may pick or should wait for."""

from . import api
from .media_languages import stream_language_score, preferred_audio_rank_sets


def _streams_match(s1, s2):
    return api.streams_match(s1, s2)


def _stream_identity(stream):
    if not isinstance(stream, dict):
        return None
    link = stream.get("url") or stream.get("magnet")
    if link:
        import urllib.parse
        norm_link = urllib.parse.unquote(str(link)).strip().rstrip("/")
        return ("link", norm_link)
    hash_value = stream.get("hash") or stream.get("infoHash")
    if hash_value:
        file_index = stream.get("file_index")
        if file_index is None:
            file_index = stream.get("fileIdx")
        return ("hash", str(hash_value).lower(), str(file_index or ""))
    fallback_id = stream.get("ytId") or stream.get("externalUrl")
    if fallback_id:
        return ("id", str(fallback_id).strip().lower())
    return ("object", id(stream))


def _stream_matches_provider(stream, provider_name):
    return api.stream_matches_provider(stream, provider_name)


def is_torrent_stream(stream):
    """Determine if a stream dictionary represents a torrent stream."""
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


def is_direct_stream(stream):
    """Determine if a stream dictionary represents a direct (HTTP/HLS/DASH/live) stream."""
    if not isinstance(stream, dict):
        return False
    if is_torrent_stream(stream):
        return False
    if stream.get("is_http") is True or stream.get("stream_type") in ("direct", "hls", "dash", "live"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or "").strip().lower()
    if url.startswith(("http://", "https://")):
        return True
    return False


def is_youtube_stream(stream):
    """Determine if a stream dictionary represents a YouTube video/stream."""
    return api.is_youtube_stream(stream)


def _normalize_stream_quality(stream):
    if not stream:
        return None
    if isinstance(stream, str):
        raw = stream.strip()
    elif isinstance(stream, dict):
        raw = (
            stream.get("quality")
            or stream.get("stream_quality")
            or stream.get("stream_title")
            or stream.get("title")
            or stream.get("name")
            or ""
        )
    else:
        return None

    raw_upper = str(raw).upper()
    if raw_upper == "ALL":
        return "All"
    elif "4K" in raw_upper or "2160" in raw_upper:
        return "4K"
    elif "1080" in raw_upper:
        return "1080p"
    elif "720" in raw_upper:
        return "720p"
    elif any(k in raw_upper for k in ["480", "360", "SD", "CAM", "DVD", "MORE"]):
        return "More"
    elif isinstance(stream, str) and stream in ["All", "4K", "1080p", "720p", "More"]:
        return stream
    # Non-standard labels ("1600p", "3840x1600", "1440p") from cropped widescreen
    # variants: map to the nearest standard tier instead of leaving them unknown.
    from . import api
    _label, q_val = api._extract_quality(raw)
    if _label:
        return {4: "4K", 3: "1080p", 2: "720p"}.get(q_val, "More")
    return None


def get_stream_priority_tier(stream):
    """Calculate stream priority tier for 'All Providers' / 'All Resolution'.

    Tiers follow the user's quality order (Preferences, default
    1080p > 720p > More > 4K). For the quality at rank ``r`` (0 = preferred):
      direct links                     120 - 20r
      torrents above the seed threshold 110 - 20r   (default threshold: 50)
      torrents with some seeds          40, 30, 20, 15
      YouTube                           14, 13, 12, 11
      dead / zero-seed torrents         10, 9, 8, 5
    With "Prefer Direct Links" off, direct links share the healthy-torrent tier.
    The defaults reproduce the historic fixed table exactly.
    """
    if not isinstance(stream, dict):
        return 0

    from . import app_prefs
    q = _normalize_stream_quality(stream)
    tier_name = q if q in ("1080p", "720p", "4K") else "More"
    try:
        rank = app_prefs.quality_order().index(tier_name)
    except ValueError:
        rank = 3

    if is_youtube_stream(stream):
        return (14, 13, 12, 11)[rank]

    is_direct = is_direct_stream(stream)
    seeds = int(stream.get("seeders") or stream.get("seeds") or 0)

    if is_direct:
        return (120 if app_prefs.get("stream_prefer_direct") else 110) - 20 * rank
    if seeds > app_prefs.get("stream_healthy_seed_threshold"):
        return 110 - 20 * rank
    if seeds > 0:
        return (40, 30, 20, 15)[rank]
    return (10, 9, 8, 5)[rank]


def stream_quality_rank(stream):
    """Position of the stream's resolution in the user's quality order
    (Preferences), 0 being the first choice."""
    from . import app_prefs
    q = _normalize_stream_quality(stream)
    tier_name = q if q in ("1080p", "720p", "4K") else "More"
    order = app_prefs.quality_order()
    return order.index(tier_name) if tier_name in order else len(order)


def is_first_choice_quality(stream):
    """True when the stream is in the user's first-choice resolution."""
    return isinstance(stream, dict) and stream_quality_rank(stream) == 0


def is_user_picked_stream(stream):
    """True for a remembered stream the user chose by hand in the stream list
    (saved with ``user_picked``): Continue plays it again whatever its
    resolution, while an automatic pick still yields to the preferences."""
    return isinstance(stream, dict) and bool(stream.get("user_picked"))


def stream_provider_rank(stream):
    """Score from Preferences > Provider Priority: higher is better, 0 when
    the stream's provider is not known. Without a hand-made order, ID-based
    providers rank above title-searching ones."""
    from . import app_prefs
    order = app_prefs.effective_provider_priority()
    for i, name in enumerate(order):
        if _stream_matches_provider(stream, name):
            return len(order) - i
    return 0


def stream_type_rank(stream):
    """0 when the stream is of the user's default stream type (the Direct /
    Torrents chip on the details page; under All, direct links when Prefer
    Direct Links is on), 1 otherwise."""
    from . import database
    try:
        source_idx = int(database.get_setting("default_source_idx", 0) or 0)
    except (TypeError, ValueError):
        source_idx = 0
    if source_idx == 1:
        return 0 if is_direct_stream(stream) or stream.get("is_http") else 1
    if source_idx == 2:
        return 0 if is_torrent_stream(stream) else 1
    # All: direct links before torrents when Preferences > Prefer Direct
    # Links is on, as Play ranks them (play_rank_key).
    from . import app_prefs
    if app_prefs.get("stream_prefer_direct"):
        return 0 if is_direct_stream(stream) or stream.get("is_http") else 1
    return 0


def order_resume_queue(streams, remembered=None):
    """Order streams for resuming playback: a stream the user picked by hand
    first, whatever its resolution or language. Otherwise the user's stream
    type, audio language, Provider Priority, then resolution, and only then
    the stream played before: an automatically picked 720p link must not
    beat a saved 1080p one from the same provider."""
    items = [s for s in streams or [] if isinstance(s, dict)]
    user_picked = is_user_picked_stream(remembered)

    def key(s):
        is_rem = 1 if (remembered and _streams_match(s, remembered)) else 0
        picked = 0 if (user_picked and is_rem) else 1
        return (picked, stream_type_rank(s), -stream_language_score(s, lang_sets),
                -stream_provider_rank(s), stream_quality_rank(s), -is_rem)

    lang_sets = preferred_audio_rank_sets()

    return sorted(items, key=key)


def stream_sort_key_all(t, sel_s=None, sel_e=None, ep_t=None, pref_prov=None, rem_st=None, title_lang=""):
    from . import api
    is_yt = 1 if is_youtube_stream(t) else 0
    not_yt = 1 - is_yt
    is_http = 1 if is_direct_stream(t) or t.get('is_http') else 0
    seeds = int(t.get('seeders') or t.get('seeds') or 0)
    has_seeds = 1 if (is_http or seeds > 0) else 0
    ep_m = api.match_stream_to_episode(t, sel_s, sel_e, ep_t) if (sel_s is not None and sel_e is not None) else 0
    is_remembered = 1 if (rem_st and _streams_match(t, rem_st)) else 0
    # The stream played before only jumps the queue while it is in the
    # first-choice resolution, or when the user picked it by hand; otherwise
    # it just wins ties within its tier.
    pinned = 1 if (is_remembered and (is_first_choice_quality(t) or is_user_picked_stream(rem_st))) else 0
    tier = get_stream_priority_tier(t)
    ping_ok = 1 if t.get('ping_status') is True else 0
    is_pref = 1 if (pref_prov and is_http and _stream_matches_provider(t, pref_prov)) else 0
    size = float(t.get('size_gb') or 0.0)
    from . import app_prefs
    max_gb = app_prefs.get("stream_preferred_max_size_gb")
    is_under_max = 1 if (max_gb <= 0 or (0 < size < max_gb) or (size == 0.0)) else 0
    addon_rank = _stream_addon_rank(t) if app_prefs.get("stream_sort_by_addon_priority") else 0
    # Trust order (see api.stream_trust_key): the opened catalog's provider,
    # ID-based custom plugins, ID-backed catalogs, ID lookups, full-title matches,
    # so a mismatched result from a title search sinks to the bottom. Addon
    # priority only reorders within the same trust/episode match.
    # Preferences > Provider Priority comes right after the audio language
    # (and the opened catalog's own provider), before the trust order and
    # resolution. Its default lists ID-based providers before title-searching
    # ones, matching the trust order.
    provider_rank = stream_provider_rank(t)
    # Preferences > Audio Languages outranks resolution and the trust order:
    # streams in the first-choice language list on top (a 720p Hindi release
    # beats a 1080p one in a language the user didn't ask for). Trailers and
    # dead torrents don't get that lift. Without a language preference every
    # stream scores 0 and the order is unchanged.
    lang_score = stream_language_score(t, title_language=title_lang)
    lifted = not_yt and has_seeds and ep_m >= 0
    lang_first = lang_score if lifted else 0
    # Within the user's languages, resolution comes before their order: with
    # "hi, en" and 1080p first, Hindi 1080p, English 1080p, then Hindi 720p.
    from .media_languages import stream_language_band
    band = stream_language_band(lang_first)
    res_first = -stream_quality_rank(t) if band == 2 else 0
    # Prefer Direct Links: every direct stream ranks above every torrent,
    # whatever their trust or language labels. ID-based torrent addons
    # otherwise outranked title-searched direct providers, so a torrent
    # played (and asked for the P2P notice) while direct links were listed.
    # Among direct streams the order below (trust, language, resolution)
    # still applies; torrents are only reached once direct links run out.
    direct_first = 1 if (is_http and not is_yt and app_prefs.get("stream_prefer_direct")) else 0
    trust = api.stream_trust_key(t)
    # Dead torrents, trailers and wrong episodes don't get the provider lift.
    prov_first = provider_rank if (not_yt and has_seeds and ep_m >= 0) else 0
    return (direct_first, pinned, band, res_first, lang_first, trust[0], prov_first, *trust[1:], not_yt, has_seeds, ep_m, lang_score, tier, provider_rank, addon_rank, is_remembered, ping_ok, is_pref, is_under_max, seeds, size)


def play_rank_allows(stream, source_idx):
    """Whether Play may use the stream under the selected stream-type chip:
    Direct (1) plays direct streams only; All (0) and Torrents (2) play any.
    With Preferences > Disable Torrents on, no torrent is ever played."""
    from . import api
    if api.torrents_disabled() and is_torrent_stream(stream):
        return False
    return source_idx != 1 or is_direct_stream(stream)


def play_rank_key(stream, source_idx=0, **kwargs):
    """Sort key (higher is better) for the stream Play picks and the order it
    fails over in. The selected chip comes first: Torrents (2) prefers
    torrents and falls back to direct links. Then the Preferences order of
    stream_sort_key_all: direct before torrents (Prefer Direct Links), any of
    the audio languages, then within those Quality Priority before their
    order, then Provider Priority. The quality chip and the list's
    sort are views only; they do not change what Play picks."""
    prefers_type = 1 if (source_idx == 2 and is_torrent_stream(stream)) else 0
    return (prefers_type, *stream_sort_key_all(stream, **kwargs))


SEARCH_TIER_ID = 0
SEARCH_TIER_CATALOG = 1
SEARCH_TIER_TITLE = 2


# How long Play holds catalog-found or title-searched streams while the
# search runs, waiting for one an ID-based provider found.
ID_STREAM_GRACE_SECONDS = 10


# How long Play waits, while the search runs, for a stream of the type the
# chip prefers (a direct link under All with Prefer Direct Links) before it
# plays the best of the others found (a torrent). Most searches end sooner;
# this keeps Play from waiting on one that stalls.
PREFERRED_TYPE_WAIT_SECONDS = 30


def stream_search_tier(stream):
    """How the stream was found, best first: SEARCH_TIER_ID (looked up by
    IMDb/TMDB ID, or the opened card's own provider), SEARCH_TIER_CATALOG
    (found in a provider's own catalog), SEARCH_TIER_TITLE (title search)."""
    if not isinstance(stream, dict):
        return SEARCH_TIER_TITLE
    if is_torrent_stream(stream) and not stream.get("from_opened_catalog"):
        # Torrent addons look titles up by IMDb ID too, but an ID-found
        # stream means a direct one: Play still waits for that.
        return SEARCH_TIER_TITLE
    if (stream.get("from_opened_catalog") or stream.get("id_lookup") or stream.get("id_source")
            or stream.get("is_nuvio_plugin")):
        return SEARCH_TIER_ID
    if stream.get("own_page") or stream.get("catalog_backed"):
        return SEARCH_TIER_CATALOG
    from . import app_prefs
    names = stream.get("addon_names") or []
    if isinstance(names, str):
        names = [names]
    tier = SEARCH_TIER_TITLE
    for name in (stream.get("addon_name"), *names):
        kind = app_prefs.provider_kind(name) if name else None
        if kind == app_prefs.PROVIDER_ID:
            # A Stremio addon asked by IMDb ID; a custom plugin by name only
            # counts when it declares lookup = "id" (it sets id_lookup).
            if not stream.get("is_custom_plugin"):
                return SEARCH_TIER_ID
        elif kind == app_prefs.PROVIDER_CATALOG:
            tier = SEARCH_TIER_CATALOG
    return tier


def play_should_wait_for_id_stream(streams):
    """True while the streams found so far were all found in a catalog or by
    title search: Play waits a little for an ID-based provider's stream
    before playing one of those."""
    streams = [s for s in streams or [] if isinstance(s, dict) and not is_youtube_stream(s)]
    return bool(streams) and not any(stream_search_tier(s) == SEARCH_TIER_ID for s in streams)


def play_should_wait_for_type(streams, source_idx):
    """True while the streams found so far hold none of the type the chip
    prefers, so Play keeps waiting for the search instead of settling for a
    fallback: a direct link under Direct, or All with Prefer Direct Links on;
    a torrent under Torrents."""
    from . import api, app_prefs
    streams = [s for s in streams or [] if isinstance(s, dict) and not is_youtube_stream(s)]
    if source_idx == 2 and not api.torrents_disabled():
        return not any(is_torrent_stream(s) for s in streams)
    if source_idx == 1 or app_prefs.get("stream_prefer_direct"):
        return not any(is_direct_stream(s) for s in streams)
    return not streams


def _stream_addon_rank(stream):
    """Score of the stream's best-ranked source addon (higher is better, 0 unranked)."""
    from . import app_prefs, database
    ranks = app_prefs.addon_rank_map()
    if not ranks:
        return 0
    names = stream.get("addon_names") or []
    if isinstance(names, str):
        names = [names]
    names = {str(n).strip().lower() for n in (*names, stream.get("addon_name")) if n}
    if not names:
        return 0
    best = 0
    for addon in database.get_addons():
        if str(addon.get("name") or "").strip().lower() in names:
            best = max(best, ranks.get(addon.get("manifest_url") or "", 0))
    return best
