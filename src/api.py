import json
import urllib.request
import urllib.parse
import urllib.error
import os
import time
import hashlib
import logging
import socket
import ssl
import gzip
import zlib
import base64
from . import database
from . import tmdb_helper
from . import plugins
from .tmdb_helper import resolve_to_imdb_id, resolve_all_provider_ids, TMDB_GENRES, fetch_tmdb_standalone_metadata, is_future_item, is_hidden_unreleased
import concurrent.futures
import threading
import queue
import contextlib
import re
import html
import unicodedata

# Implementation lives in these modules; names are re-exported here so
# `api.<name>` stays the single entry point for callers and tests.
from .net_utils import (
    _create_ssl_context,  # noqa: F401
    _decode_chunked,  # noqa: F401
    _remember_bounded_host_state,  # noqa: F401
    _retry_after_seconds,  # noqa: F401
    _CancelCheckAsEvent,  # noqa: F401
    _get_provider_host,  # noqa: F401
    _is_remote_http_url,  # noqa: F401
    _decompress_capped,  # noqa: F401
    _write_file_atomically,  # noqa: F401
)
from .content_filters import (
    is_type_match,  # noqa: F401
    is_catalog_type_match,  # noqa: F401
    is_item_type_compatible,  # noqa: F401
    ADULT_GENRES_TAGS,  # noqa: F401
    ADULT_RATINGS,  # noqa: F401
    MATURE_RATINGS,  # noqa: F401
    MATURE_GENRES,  # noqa: F401
    ADULT_KEYWORD_REGEX,  # noqa: F401
    KIDS_SAFE_RATINGS,  # noqa: F401
    is_kids_safe_certification,  # noqa: F401
    is_mature_certification,  # noqa: F401
    is_mature_item,  # noqa: F401
    is_content_filtered,  # noqa: F401
    prefilter_kids_safe_items,  # noqa: F401
    is_adult_item,  # noqa: F401
    does_genre_match_filter,  # noqa: F401
    filter_items_by_genre,  # noqa: F401
    filter_items_by_country,  # noqa: F401
)
from .catalog_capabilities import (
    get_addon_directory_catalogs,  # noqa: F401
    addon_declares_resource,  # noqa: F401
    catalog_supports_pagination,  # noqa: F401
    catalog_supports_extra,  # noqa: F401
    catalog_supports_genre,  # noqa: F401
    catalog_is_dedicated_to_language,  # noqa: F401
    catalog_supports_filter,  # noqa: F401
    country_language_names,  # noqa: F401
    catalog_language_for_country,  # noqa: F401
    _catalog_requires_search,  # noqa: F401
    addon_has_id_backed_catalog,  # noqa: F401
)
from .stream_types import (
    is_torrent_stream,  # noqa: F401
    is_direct_stream,  # noqa: F401
    is_youtube_stream,  # noqa: F401
    _known_torrent_addons,  # noqa: F401
    mark_addon_as_torrent,  # noqa: F401
    is_torrent_addon,  # noqa: F401
)
from .stream_matching import (
    _NON_CUSTOM_ROUTE_PREFIXES,  # noqa: F401
    is_custom_plugin_route_id,  # noqa: F401
    clean_media_title,  # noqa: F401
    _extract_quality,  # noqa: F401
    _RE_RESOLUTION_WXH,  # noqa: F401
    _RE_ODD_HEIGHT_P,  # noqa: F401
    _STANDARD_HEIGHTS,  # noqa: F401
    quality_from_resolution,  # noqa: F401
    _tokenize_strict_title_words,  # noqa: F401
    strict_stream_title_matches,  # noqa: F401
    movie_stream_verdict,  # noqa: F401
    filter_movie_streams,  # noqa: F401
    _CANONICAL_ID_PATTERNS,  # noqa: F401
    canonical_id_kind,  # noqa: F401
    stream_full_title_match,  # noqa: F401
    stream_trust_key,  # noqa: F401
    strict_stream_title_mismatch,  # noqa: F401
    _STREAM_ADULT_MARKERS_RE,  # noqa: F401
    stream_has_adult_markers,  # noqa: F401
)
from .stream_release_names import (
    find_matching_file_index,  # noqa: F401
    find_episode_file_index,  # noqa: F401
    MATCH_EXACT,  # noqa: F401
    MATCH_SEASON_PACK,  # noqa: F401
    MATCH_UNKNOWN,  # noqa: F401
    MATCH_MISMATCH,  # noqa: F401
    _RE_SXX_EXX,  # noqa: F401
    _RE_SEASON_EPISODE,  # noqa: F401
    _RE_NXMM,  # noqa: F401
    _RE_STANDALONE_EP,  # noqa: F401
    _RE_ANIME_EP,  # noqa: F401
    _RE_SEASON_PACK,  # noqa: F401
    extract_stream_episode_info,  # noqa: F401
    get_stream_search_text,  # noqa: F401
    _RE_EXPLICIT_MOVIE_STREAM,  # noqa: F401
    match_stream_to_episode,  # noqa: F401
    get_stream_url_filename,  # noqa: F401
    GENERIC_STREAM_FILENAMES,  # noqa: F401
    is_opaque_identifier,  # noqa: F401
    MOVIE_STOP_WORDS,  # noqa: F401
    _RELEASE_DESCRIPTOR_WORDS,  # noqa: F401
    _PROVIDER_PREFIX_WORDS,  # noqa: F401
    _RE_NOISE_UNIT_TOKEN,  # noqa: F401
    _RE_SCENE_BOUNDARY,  # noqa: F401
    _VIDEO_FILE_EXTS,  # noqa: F401
    _tokenize_clean_words,  # noqa: F401
    _is_title_noise_token,  # noqa: F401
    _strip_leading_provider_prefix,  # noqa: F401
    check_movie_title_mismatch,  # noqa: F401
    _RE_RELEASE_YEAR,  # noqa: F401
    _release_name_year,  # noqa: F401
    stream_year_mismatch,  # noqa: F401
    match_stream_to_movie,  # noqa: F401
)
from .stream_processing import (
    DEFAULT_TRACKERS,  # noqa: F401
    EXPIRING_CREDENTIAL_QUERY_KEYS,  # noqa: F401
    EXPIRING_CREDENTIAL_FRAGMENTS,  # noqa: F401
    has_likely_expiring_playback_credentials,  # noqa: F401
    get_stream_url_expiry_timestamp,  # noqa: F401
    is_stream_url_expired,  # noqa: F401
    stream_matches_binge_group,  # noqa: F401
    check_stream_rate_limit_warning,  # noqa: F401
    _get_stream_provider_options,  # noqa: F401
    get_custom_plugin_timeout,
    get_stream_cache_key,  # noqa: F401
    _RE_SIZE,  # noqa: F401
    _RE_BITRATE,  # noqa: F401
    _RE_SEED,  # noqa: F401
    process_raw_streams,  # noqa: F401
    stream_matches_provider,  # noqa: F401
    streams_match,  # noqa: F401
    find_best_matching_stream,  # noqa: F401
    DEFAULT_BROWSER_USER_AGENT,  # noqa: F401
    extract_stream_headers,  # noqa: F401
    _SAFE_MEDIA_PATH_HINTS,  # noqa: F401
    _SHORTENER_HOST_KEYWORDS,  # noqa: F401
    _SHORTENER_QUERY_KEYS,  # noqa: F401
    _stream_url_probe_signature,  # noqa: F401
    _is_cached_torrent_stream,  # noqa: F401
    _stream_has_exact_provider,  # noqa: F401
    _stream_matches_source_scope,  # noqa: F401
    _merge_parsed_streams,  # noqa: F401
    _mark_opened_catalog,  # noqa: F401
    build_magnet,  # noqa: F401
    add_trackers_to_magnet,  # noqa: F401
    is_stremio_server_running,  # noqa: F401
    build_stremio_stream_url,  # noqa: F401
)
from .media_languages import (
    SUBTITLE_LANGUAGE_MAP,  # noqa: F401
    SUBTITLE_LANGUAGE_NAMES,  # noqa: F401
    _build_language_rank_sets,  # noqa: F401
    is_sdh_track,  # noqa: F401
    _match_subtitle_language,  # noqa: F401
    _filter_subtitles_by_language,  # noqa: F401
    has_embedded_subtitles,  # noqa: F401
    get_language_name,  # noqa: F401
    expand_language_codes_for_mpv,  # noqa: F401
    languages_match,  # noqa: F401
    get_user_preferred_audio_languages,  # noqa: F401
    _parse_preferred_audio_languages,  # noqa: F401
    find_best_audio_track,  # noqa: F401
)
from .metadata_utils import (
    extract_trailer_id,  # noqa: F401
    _HYDRATION_LISTENERS_LOCK,  # noqa: F401
    _HYDRATION_LISTENERS,  # noqa: F401
    register_hydration_listener,  # noqa: F401
    unregister_hydration_listener,  # noqa: F401
    _notify_hydration_listeners,  # noqa: F401
    _IMDB_ID_RE,  # noqa: F401
    is_imdb_id,  # noqa: F401
    is_valid_meta,  # noqa: F401
    merge_metadata,  # noqa: F401
    enrich_metadata_with_language_and_genres,  # noqa: F401
)


logger = logging.getLogger(__name__)


_SSL_CONTEXT = _create_ssl_context()

# Upper bounds for remote bodies that are decompressed in memory, so a small
# compressed response cannot expand into gigabytes (a "gzip bomb").
_SUBTITLE_MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
_SUBTITLE_MAX_DECODED_BYTES = 32 * 1024 * 1024
_MAX_DECODED_RESPONSE_BYTES = 64 * 1024 * 1024


# ---------------------------------------------------------------------------
# DNS-over-HTTPS (DoH) bypass for ISP-poisoned domains
# ---------------------------------------------------------------------------
# Some ISPs (notably in India) poison DNS responses so that blocked domains
# resolve to an interception IP.  That IP either returns an HTTP block page
# or, for HTTPS, immediately tears down the TLS handshake, producing an
# ``SSL: UNEXPECTED_EOF_WHILE_READING`` error.  The actual server (often
# behind Cloudflare) is perfectly reachable when we connect to the real IP
# with the correct SNI.
#
# The helpers below resolve hostnames via Google's DoH JSON endpoint and,
# when the result differs from what the system resolver returns, fetch the
# resource by connecting directly to the DoH-resolved IP.
# ---------------------------------------------------------------------------

import http.client as _http_client
from . import doh

# Initialize global DoH if enabled by user
doh.init_doh()

_doh_resolve = doh.doh_resolve

# Hosts where DoH resolution already returned the same IP as the system
# resolver, i.e. DNS is not poisoned for that host.  No point retrying DoH
# for these -- they fail for a genuine server reason.
_DOH_NOT_POISONED = set()
_DOH_NOT_POISONED_LOCK = threading.Lock()


def _is_dns_poisoned(hostname):
    """Return True if the system resolver likely gives a poisoned IP or blocks the host.

    CDNs like Cloudflare, BunnyCDN and Akamai serve different IPs based on
    location, so a simple "DoH IP ≠ system IP" check would false-positive on
    almost every CDN host.  Instead, we check whether the system-resolved IP
    actually has a working TLS stack for this hostname.  A poisoned IP will
    fail the TLS handshake because the interception server does not have a
    valid certificate for the hostname — or, more commonly, it simply drops
    the connection during the handshake (the ``UNEXPECTED_EOF`` error).

    If the system resolver fails with gaierror / NXDOMAIN, but DoH can
    resolve the host, the domain is being censored/blocked by system DNS.

    A passing TLS handshake proves DNS is fine (regardless of whether the IP
    matches DoH); a failing one combined with a *different* DoH answer is a
    strong signal of poisoning.

    Caches negative results so the DoH path is never attempted for hosts
    whose DNS is clean.
    """
    with _DOH_NOT_POISONED_LOCK:
        if hostname in _DOH_NOT_POISONED:
            return False

    # Quick TLS probe to the system-resolved IP.  Use a short timeout:
    # a poisoned IP either closes the connection immediately or hangs, and
    # a healthy server completes the handshake in well under a second.
    try:
        system_ip = socket.gethostbyname(hostname)
    except Exception:
        system_ip = None

    if system_ip is None:
        # System DNS failed to resolve at all (NXDOMAIN / ISP DNS block).
        # If DoH resolves it, the domain is being censored/blocked by system DNS.
        doh_ips = _doh_resolve(hostname)
        return bool(doh_ips)

    tls_ok = False
    try:
        raw = socket.create_connection((system_ip, 443), timeout=3)
        try:
            ctx = _SSL_CONTEXT or ssl.create_default_context()
            ssock = ctx.wrap_socket(raw, server_hostname=hostname)
            ssock.close()
            tls_ok = True
        except Exception:
            raw.close()
    except Exception:
        pass

    if tls_ok:
        with _DOH_NOT_POISONED_LOCK:
            if len(_DOH_NOT_POISONED) < 2048:
                _DOH_NOT_POISONED.add(hostname)
        return False

    # TLS handshake failed.  See whether DoH gives a different IP.
    doh_ips = _doh_resolve(hostname)
    if not doh_ips:
        return False
    return system_ip not in doh_ips


def ascii_url(url):
    """``url`` with non-ASCII characters percent-encoded (and an IDN host
    in punycode), as an HTTP request line needs. Scraper addons hand out
    poster URLs such as ".../Andor-Season-1-–-2.jpg", which urllib
    refuses with an 'ascii' codec error. Existing %XX escapes are kept."""
    text = str(url or "")
    if text.isascii():
        return text
    try:
        parts = urllib.parse.urlsplit(text)
        netloc = parts.netloc
        host = parts.hostname or ""
        if host and not host.isascii():
            netloc = netloc.replace(host, host.encode("idna").decode("ascii"))
        keep = "/%:@!$&'()*+,;=~-._?#[]"
        return urllib.parse.urlunsplit((
            parts.scheme, netloc,
            urllib.parse.quote(parts.path, safe=keep),
            urllib.parse.quote(parts.query, safe=keep),
            urllib.parse.quote(parts.fragment, safe=keep),
        ))
    except Exception:
        return text


def _doh_fetch(url, headers=None, timeout=5.0, max_redirects=5, method="GET", data=None):
    """Fetch *url* by connecting directly to a DoH-resolved IP.

    Returns the response body bytes, or *None* on failure.  Only useful when
    ``_is_dns_poisoned()`` has confirmed the system DNS is lying.
    Follows HTTP redirects (e.g. 301/302).

    Unlike the regular urllib path, this function never falls back to the
    system (potentially poisoned) DNS resolver when DoH returns no results —
    it simply fails so the caller can try another strategy rather than
    silently connecting to a spoofed / censored IP.
    """
    current_url = ascii_url(url)
    for _ in range(max_redirects):
        parsed = urllib.parse.urlparse(current_url)
        hostname = parsed.hostname
        if not hostname:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        doh_ips = _doh_resolve(hostname)
        if not doh_ips:
            # Do NOT fall back to system DNS here: if the caller is using
            # _doh_fetch it is because the system DNS is suspected to be
            # poisoned.  Using the system resolver would return the blocked IP
            # and produce the same SSL/connection error we are trying to bypass.
            return None

        redirect_url = None
        for ip in doh_ips[:3]:
            try:
                raw = socket.create_connection((ip, port), timeout=timeout)
                try:
                    ctx = _SSL_CONTEXT or ssl.create_default_context()
                    ssock = ctx.wrap_socket(raw, server_hostname=hostname) if parsed.scheme == "https" else raw
                except Exception:
                    raw.close()
                    continue
                try:
                    req_headers = {
                        "Host": hostname,
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                        "Accept": "*/*",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    }
                    if headers:
                        req_headers.update(headers)
                    body_bytes = None
                    req_method = method.upper() if method else "GET"
                    if data is not None:
                        body_bytes = data.encode("utf-8") if isinstance(data, str) else data
                        req_headers["Content-Length"] = str(len(body_bytes))
                        if req_method == "GET":
                            req_method = "POST"
                    req_lines = [f"{req_method} {path} HTTP/1.1"]
                    for k, v in req_headers.items():
                        req_lines.append(f"{k}: {v}")
                    req_lines.append("\r\n")
                    ssock.sendall("\r\n".join(req_lines).encode("utf-8"))
                    if body_bytes:
                        ssock.sendall(body_bytes)

                    chunks = []
                    while True:
                        chunk = ssock.recv(16384)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    resp_data = b"".join(chunks)
                finally:
                    ssock.close()

                # Separate headers from body.
                sep = resp_data.find(b"\r\n\r\n")
                if sep < 0:
                    continue
                header_block = resp_data[:sep].decode("utf-8", errors="replace")
                body = resp_data[sep + 4:]

                status_line = header_block.split("\r\n", 1)[0]
                parts = status_line.split(None, 2)
                if len(parts) < 2:
                    continue
                try:
                    status_code = int(parts[1])
                except ValueError:
                    continue

                if status_code in (301, 302, 303, 307, 308):
                    for line in header_block.split("\r\n"):
                        if line.lower().startswith("location:"):
                            loc = line.split(":", 1)[1].strip()
                            redirect_url = urllib.parse.urljoin(current_url, loc)
                            break
                    if redirect_url:
                        break

                if not (200 <= status_code < 300):
                    continue

                # Handle chunked transfer encoding.
                if "transfer-encoding: chunked" in header_block.lower():
                    body = _decode_chunked(body)
                    if body is None:
                        continue

                # Handle compression if server ignored Accept-Encoding: identity
                lower_headers = header_block.lower()
                if "content-encoding: gzip" in lower_headers:
                    try:
                        body = _decompress_capped(body, 16 + zlib.MAX_WBITS, _MAX_DECODED_RESPONSE_BYTES)
                    except zlib.error:
                        pass
                elif "content-encoding: deflate" in lower_headers:
                    try:
                        body = _decompress_capped(body, zlib.MAX_WBITS, _MAX_DECODED_RESPONSE_BYTES)
                    except zlib.error:
                        pass

                return body
            except Exception:
                continue

        if redirect_url:
            current_url = redirect_url
        else:
            break
    return None


if os.environ.get("FLATPAK_ID"):
    BASE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "popcorn-box")
else:
    BASE_DIR = os.path.expanduser("~/.var/app/io.github.fastrizwaan.PopcornBox/cache/popcorn-box")
CACHE_DIR = os.path.join(BASE_DIR, 'api')
os.makedirs(CACHE_DIR, exist_ok=True)

# Card metadata -- the catalog pages, meta responses and poster lookups that
# fill the grids -- is cached forever. A title's year, genres, countries and
# picture change rarely enough that asking TMDb or an addon for the same JSON
# twice is pure cost for the provider and pure latency for the user, so these
# readers pass no expiry at all. `METADATA_CACHE_HOURS` is the name the call
# sites use for that promise; `None` means "never expires" on every read path
# (memory cache, disk cache and the SQLite caches).
# Everything that genuinely changes keeps an explicit TTL of 24 h or less:
# streams, subtitles, trailers, searches, IPTV playlists and addon manifests.
METADATA_CACHE_HOURS = None

# Disk cache eviction: cache files are kept until the directory actually runs
# out of its size budget. Freshness is decided by each reader's max_age_hours at
# read time, so nothing here needs to delete a file merely because it is old --
# and deleting metadata files would send the app back to the servers for the
# same cards and posters. When the ceiling is reached, the least recently *read*
# entries go first (atime with relatime moves once a day, which is far finer
# grain than an eviction that rare), so the tiles the user keeps browsing
# outlive one-off requests. Prune at most once per hour.
_DISK_CACHE_MAX_BYTES = 1024 * 1024 * 1024


def apply_disk_cache_limit(megabytes=None):
    """Set the disk cache budget from Preferences ("disk_cache_max_mb")."""
    global _DISK_CACHE_MAX_BYTES, _DISK_CACHE_LAST_PRUNE
    from . import app_prefs
    if megabytes is None:
        megabytes = app_prefs.get("disk_cache_max_mb")
    _DISK_CACHE_MAX_BYTES = max(1, int(megabytes)) * 1024 * 1024
    _DISK_CACHE_LAST_PRUNE = 0.0  # let the next write enforce a lowered limit
_DISK_CACHE_PRUNE_LOCK = threading.Lock()
_DISK_CACHE_LAST_PRUNE = 0.0

def _prune_disk_cache_if_needed(now=None):
    global _DISK_CACHE_LAST_PRUNE
    now = time.time() if now is None else now
    if not _DISK_CACHE_PRUNE_LOCK.acquire(blocking=False):
        return
    try:
        if now - _DISK_CACHE_LAST_PRUNE < 3600:
            return
        _DISK_CACHE_LAST_PRUNE = now
        try:
            entries = []
            total = 0
            for name in os.listdir(CACHE_DIR):
                path = os.path.join(CACHE_DIR, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if not os.path.isfile(path):
                    continue
                total += st.st_size
                entries.append((max(st.st_atime, st.st_mtime), st.st_size, path))
            if total > _DISK_CACHE_MAX_BYTES:
                entries.sort()
                for mtime, size, path in entries:
                    if total <= _DISK_CACHE_MAX_BYTES:
                        break
                    try:
                        os.remove(path)
                        total -= size
                    except OSError:
                        break
        except Exception as e:
            logging.debug(f"Disk cache prune failed: {e}")
    finally:
        _DISK_CACHE_PRUNE_LOCK.release()

_MEM_CACHE = {}
_MEM_CACHE_LOCK = threading.Lock()
_MEM_CACHE_MAX_ITEMS = 1000

_OFFLINE_HOSTS = {}
_OFFLINE_HOST_FAIL_COUNT = {}
_OFFLINE_HOSTS_LOCK = threading.Lock()
_OFFLINE_HOST_COOLDOWN = 15 # Short circuit breaker for offline hosts
_OFFLINE_HOST_MAX_FAILS = 2 # Trip breaker only after consecutive failures


# ---------------------------------------------------------------------------
# Provider Protection System (Rate Limiting, Cooldowns, & Concurrency Control)
# ---------------------------------------------------------------------------
_PROVIDER_PROTECTION_LOCK = threading.RLock()
# One lock per provider host. Fixed stripe sets collided often enough that a
# slow request to one addon could block an unrelated host for seconds and get
# it skipped entirely ("host slot unavailable"), so keys are the hosts directly.
_PROVIDER_HOST_LOCKS = {}             # host -> threading.Semaphore (window size per host)
_PROVIDER_LAST_REQUEST_TIME = {}      # host -> float (timestamp)
_PROVIDER_COOLDOWNS = {}              # host -> float (cooldown expiry timestamp)
_PROVIDER_COOLDOWN_REASONS = {}       # host -> str
# A 429 asking for a short pause is pacing, not an outage: CNCVerse answers
# "Retry-After: 5" to a second stream request within ~2 s. The host's requests
# then wait out the pause (_PROVIDER_NOT_BEFORE) and the request is retried; a
# cooldown would turn every lookup in the next 30 s into "no streams".
_SHORT_429_PAUSE_MAX = 15
_PROVIDER_NOT_BEFORE = {}             # host -> earliest start for the next request
_PROVIDER_STATE_LAST_PRUNE = 0.0
_STREAM_URL_CACHE = {}                # url -> (data, expiry_timestamp, write_generation)
_STREAM_URL_CACHE_LOCK = threading.Lock()
_STREAM_URL_CACHE_TTL = 900           # 15 minutes cache for identical stream URLs
_STREAM_URL_CACHE_GENERATION = 0
_REFRESH_RESULT_CACHE = {}            # (id, type, season, episode, provider) -> (data, expiry)
_REFRESH_RESULT_CACHE_LOCK = threading.Lock()
_REFRESH_RESULT_TTL = 60              # successful refresh results
_REFRESH_EMPTY_TTL = 30               # provider returned nothing; avoid retry storms
_REQUEST_INFLIGHT = {}
_REQUEST_INFLIGHT_LOCK = threading.Lock()

# Catalog and metadata URLs are the bursty ones: one discover page can ask a
# dozen different URLs of the same addon, and a TMDb country filter fans out to
# eight. They get a politeness window of their own: at most
# _CATALOG_HOST_PERMITS requests in flight per host, never closer together than
# _CATALOG_MIN_INTERVAL, and closed entirely while the host is cooling down or
# has just been marked offline. That is a fraction of the rate a browser would
# generate, while a fully serial window would be worse: an addon that takes a
# second per response would serve a six-row batch past the deadline the
# discover loader gives it, and the row would be missing rather than late.
# Streams keep the stricter one-at-a-time window, and both classes pace
# themselves on the same per-host clock, so one host never sees the two rates
# added together.
_CATALOG_MIN_INTERVAL = 0.25
_CATALOG_SLOT_WAIT = 4.0
_CATALOG_HOST_PERMITS = 3
_CATALOG_429_COOLDOWN = 120

# TMDb is a metadata API, not a volunteer-run addon: it documents a limit of
# roughly 40-50 requests a second per IP and answers 429 past it (which puts
# the host in the cooldown above). Hide 18+ needs one age-rating lookup per
# card, so a fresh install's Home asks it about 250 times; through the addon
# window (3 at once, 4 a second) that took over a minute before Home filled.
_TMDB_API_HOST = "api.themoviedb.org"
_TMDB_MIN_INTERVAL = 0.05
_TMDB_HOST_PERMITS = 8


def catalog_window_permits(host):
    """How many catalog requests ``host`` may have in flight at once."""
    return _TMDB_HOST_PERMITS if host == _TMDB_API_HOST else _CATALOG_HOST_PERMITS

# Posters and backdrops are the widest fan the app opens: one flowbox page can
# ask ten image workers for pictures that mostly live on two or three CDN hosts.
# A host serves two images at a time, never closer together than
# _IMAGE_MIN_INTERVAL, and queued waiters get a generous budget because a narrow
# window makes the wait for the last tile of a page proportional to the whole
# page's latency rather than to a burst. Two rather than one is the point where
# a page of posters finishes in reasonable time without the CDN seeing a
# burst -- waiting still happens on the image pool's own threads, never on the
# GTK one.
_IMAGE_MIN_INTERVAL = 0.06
_IMAGE_SLOT_WAIT = 15.0
_IMAGE_HOST_PERMITS = 2


def _prune_provider_state_locked(now):
    """Discard expired per-host timestamps and cooldowns periodically."""
    global _PROVIDER_STATE_LAST_PRUNE
    if now - _PROVIDER_STATE_LAST_PRUNE < 60:
        return
    _PROVIDER_STATE_LAST_PRUNE = now
    if len(_PROVIDER_LAST_REQUEST_TIME) > 256:
        stale_hosts = [host for host, ts in _PROVIDER_LAST_REQUEST_TIME.items() if now - ts > 3600]
        for host in stale_hosts:
            _PROVIDER_LAST_REQUEST_TIME.pop(host, None)
    expired_hosts = [host for host, expiry in _PROVIDER_COOLDOWNS.items() if expiry <= now]
    for host in expired_hosts:
        _PROVIDER_COOLDOWNS.pop(host, None)
        _PROVIDER_COOLDOWN_REASONS.pop(host, None)
    for host in [h for h, ts in _PROVIDER_NOT_BEFORE.items() if ts <= now]:
        _PROVIDER_NOT_BEFORE.pop(host, None)


def _short_429_pause(headers):
    """Seconds a 429 asks to wait when that is a short pause, else None."""
    secs = _retry_after_seconds(headers, default=None, floor=0, cap=10 ** 6)
    if secs is None or secs > _SHORT_429_PAUSE_MAX:
        return None
    return max(1, secs)


def _pause_provider_host(host, seconds):
    """Hold every request to `host` until `seconds` from now."""
    if not host:
        return
    with _PROVIDER_PROTECTION_LOCK:
        _PROVIDER_NOT_BEFORE[host] = max(_PROVIDER_NOT_BEFORE.get(host, 0), time.time() + seconds)


def is_provider_in_cooldown(url_or_manifest):
    host = _get_provider_host(url_or_manifest)
    if not host:
        return False
    with _PROVIDER_PROTECTION_LOCK:
        exp = _PROVIDER_COOLDOWNS.get(host, 0)
        now = time.time()
        if exp > now:
            return True
        elif host in _PROVIDER_COOLDOWNS:
            del _PROVIDER_COOLDOWNS[host]
            _PROVIDER_COOLDOWN_REASONS.pop(host, None)
    return False

def get_provider_cooldown_remaining(url_or_manifest):
    host = _get_provider_host(url_or_manifest)
    if not host:
        return 0
    with _PROVIDER_PROTECTION_LOCK:
        exp = _PROVIDER_COOLDOWNS.get(host, 0)
        return max(0, int(exp - time.time()))

def get_provider_cooldown_reason(url_or_manifest):
    host = _get_provider_host(url_or_manifest)
    if not host:
        return ""
    with _PROVIDER_PROTECTION_LOCK:
        return _PROVIDER_COOLDOWN_REASONS.get(host, "")

def set_provider_cooldown(url_or_manifest, duration_seconds=300, reason="Rate limit"):
    host = _get_provider_host(url_or_manifest)
    if not host:
        return
    with _PROVIDER_PROTECTION_LOCK:
        _prune_provider_state_locked(time.time())
        duration = max(10, int(duration_seconds))
        _PROVIDER_COOLDOWNS[host] = time.time() + duration
        _PROVIDER_COOLDOWN_REASONS[host] = str(reason)
    logging.warning(f"[Provider Protection] Backing off from provider '{host}' for {duration}s. Reason: {reason}")

def clear_provider_cooldown(url_or_manifest=None):
    with _PROVIDER_PROTECTION_LOCK:
        if url_or_manifest:
            host = _get_provider_host(url_or_manifest)
            _PROVIDER_COOLDOWNS.pop(host, None)
            _PROVIDER_COOLDOWN_REASONS.pop(host, None)
        else:
            _PROVIDER_COOLDOWNS.clear()
            _PROVIDER_COOLDOWN_REASONS.clear()


def _get_cached_stream_url(url):
    if not url:
        return None
    with _STREAM_URL_CACHE_LOCK:
        entry = _STREAM_URL_CACHE.get(url)
        if entry:
            data, exp = entry[:2]
            if time.time() < exp:
                return data
            del _STREAM_URL_CACHE[url]
    return None

def _save_cached_stream_url(url, streams, ttl=_STREAM_URL_CACHE_TTL):
    global _STREAM_URL_CACHE_GENERATION
    if not url or streams is None:
        return
    # Never let an endpoint response cache outlive the media credentials it
    # contains. Signed URLs can expire much sooner than our normal cache TTL.
    now = time.time()
    effective_ttl = max(0.0, float(ttl))
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        stream.setdefault("saved_at", now)
        stream_url = stream.get("url") or stream.get("externalUrl") or ""
        expiry = stream.get("expires_at")
        try:
            expiry = float(expiry) if expiry is not None else None
        except (TypeError, ValueError):
            expiry = None
        if expiry is None:
            expiry = get_stream_url_expiry_timestamp(stream_url, saved_at=stream.get("saved_at") or now)
        if expiry is not None:
            effective_ttl = min(effective_ttl, expiry - now - 180)
        elif stream.get("has_expiring_credentials") or has_likely_expiring_playback_credentials(stream_url):
            effective_ttl = min(effective_ttl, 3600)
    if effective_ttl <= 0:
        return
    with _STREAM_URL_CACHE_LOCK:
        if len(_STREAM_URL_CACHE) > 500:
            now = time.time()
            expired = [k for k, v in list(_STREAM_URL_CACHE.items()) if v[1] <= now]
            for k in expired:
                del _STREAM_URL_CACHE[k]
            while len(_STREAM_URL_CACHE) > 400:
                evicted = next(iter(_STREAM_URL_CACHE))
                _STREAM_URL_CACHE.pop(evicted, None)
        _STREAM_URL_CACHE_GENERATION += 1
        _STREAM_URL_CACHE[url] = (streams, now + effective_ttl, _STREAM_URL_CACHE_GENERATION)

def clear_stream_url_cache():
    """Drop cached stream endpoint responses, including negative (empty) entries."""
    global _STREAM_URL_CACHE_GENERATION
    with _STREAM_URL_CACHE_LOCK:
        _STREAM_URL_CACHE.clear()
        _STREAM_URL_CACHE_GENERATION += 1

@contextlib.contextmanager
def _acquire_provider_slot(host, min_interval=0.4, timeout=4.0, abort_event=None,
                           max_wait=None, may_wait=True, permits=1, slot_key=None):
    """
    Acquires a concurrency slot for a provider host:
    - Never more than `permits` in-flight requests per host (1 by default).
    - At least min_interval (400ms) spacing between successive requests.
    - Aborts cleanly on cooldown or abort_event.

    `max_wait` overrides how long a caller queues for the host. `may_wait=False`
    is for callers that must not block at all (the GTK main thread): the host
    window gets a single non-blocking attempt and unmet spacing denies the slot
    instead of sleeping, so pacing never turns into a frozen UI.

    `slot_key` puts this caller in a different concurrency window while still
    pacing on the host's single clock; catalog and stream traffic use separate
    windows so a page of slow catalog rows cannot starve a stream request, and
    neither one doubles the request rate the other is already making.
    """
    if not host:
        yield True
        return

    window_key = slot_key or host
    with _PROVIDER_PROTECTION_LOCK:
        now = time.time()
        _prune_provider_state_locked(now)
        lock = _PROVIDER_HOST_LOCKS.get(window_key)
        if lock is None:
            # A 1-permit semaphore behaves exactly like a lock, so the strict
            # stream window and the wider catalog window share one mechanism.
            lock = threading.Semaphore(max(1, int(permits)))
            _PROVIDER_HOST_LOCKS[window_key] = lock

    start_wait = time.time()
    acquired = False
    if max_wait is None:
        max_wait = min(float(timeout), 4.0) if timeout else 4.0
    max_wait = float(max_wait) if may_wait else 0.0
    background = may_wait and in_background_requests()
    while True:
        if abort_event and abort_event.is_set():
            yield False
            return
        if is_provider_in_cooldown(host):
            yield False
            return
        if background and foreground_priority_active():
            # A search is loading: leave the free slots to it. Time spent
            # giving way is not counted against this caller's own wait.
            time.sleep(0.1)
            start_wait = time.time()
            continue
        if lock.acquire(timeout=0.08 if max_wait > 0 else 0.0):
            acquired = True
            break
        if time.time() - start_wait >= max_wait:
            break

    if not acquired:
        yield False
        return

    did_request = False
    try:
        if abort_event and abort_event.is_set():
            yield False
            return
        if is_provider_in_cooldown(host):
            yield False
            return

        # Claim the next slot for this host while holding the state lock, and
        # claim the *earliest legal start time* rather than "now": two siblings
        # that merely read the last-request timestamp would both see an idle
        # host and start in the same instant, which is exactly the burst this
        # window exists to prevent. A queue of polite requests therefore starts
        # min_interval apart instead of piling up on one free slot.
        with _PROVIDER_PROTECTION_LOCK:
            now = time.time()
            next_allowed = max(
                now,
                _PROVIDER_LAST_REQUEST_TIME.get(host, 0) + min_interval,
                _PROVIDER_NOT_BEFORE.get(host, 0),
            )
            if may_wait:
                _PROVIDER_LAST_REQUEST_TIME[host] = next_allowed
            wait_for = next_allowed - now

        if wait_for > 0:
            if not may_wait:
                # A caller that cannot pace the host has to let someone else who
                # can fetch it; skipping the spacing would defeat the window.
                yield False
                return
            while time.time() < next_allowed:
                if abort_event and abort_event.is_set():
                    yield False
                    return
                time.sleep(min(0.04, max(0.001, next_allowed - time.time())))

        did_request = True
        yield True
    finally:
        # Only stamp the spacing timestamp when a request was actually made;
        # aborted/cooldown paths must not delay the next real request.
        if did_request:
            with _PROVIDER_PROTECTION_LOCK:
                _PROVIDER_LAST_REQUEST_TIME[host] = max(
                    _PROVIDER_LAST_REQUEST_TIME.get(host, 0), time.time())
        lock.release()

# Search goes first. While someone is waiting on a search (or another
# foreground fetch), background work -- Home rows loading off screen, their
# age-rating lookups, runtime checks -- holds back from the catalog window
# instead of taking the few slots the search needs. Without this a search
# typed while Home was still filling queued behind hundreds of lookups and
# its own requests were refused after the slot wait, so it showed nothing.
_REQUEST_PRIORITY = threading.local()
_FOREGROUND_UNTIL = 0.0
_FOREGROUND_MAX_HOLD = 20.0


@contextlib.contextmanager
def background_requests():
    """Requests made in this thread are background work (see above)."""
    prev = getattr(_REQUEST_PRIORITY, "background", False)
    _REQUEST_PRIORITY.background = True
    try:
        yield
    finally:
        _REQUEST_PRIORITY.background = prev


def in_background_requests():
    return bool(getattr(_REQUEST_PRIORITY, "background", False))


def run_in_background_requests(fn, *args, **kwargs):
    """Call ``fn`` as background work; for thread and executor targets."""
    with background_requests():
        return fn(*args, **kwargs)


def carry_request_priority(fn):
    """``fn`` wrapped to run with the calling thread's priority, for work it
    hands to a worker pool."""
    if not in_background_requests():
        return fn

    def _run(*args, **kwargs):
        with background_requests():
            return fn(*args, **kwargs)
    return _run


def set_foreground_priority(active, hold=_FOREGROUND_MAX_HOLD):
    """Hold background work back while a search is loading (for at most
    ``hold`` seconds, so a search that never reports back cannot stall it)."""
    global _FOREGROUND_UNTIL
    _FOREGROUND_UNTIL = (time.time() + max(0.0, float(hold))) if active else 0.0


def foreground_priority_active():
    return time.time() < _FOREGROUND_UNTIL


@contextlib.contextmanager
def _acquire_catalog_window(host, abort_event=None, may_wait=True):
    """The polite window catalog, metadata and manifest traffic fetches through.

    Separate from the stream window on purpose: a discover batch of six rows must
    not have to finish one HTTP round trip at a time (it would miss the loader's
    deadline and show no row at all), but it is still bounded to
    `_CATALOG_HOST_PERMITS` concurrent requests per host (TMDb's API gets a wider
    window, see `_TMDB_HOST_PERMITS`), paced on the same clock the streams path
    paces on.
    """
    is_tmdb = host == _TMDB_API_HOST
    with _acquire_provider_slot(
        host,
        min_interval=_TMDB_MIN_INTERVAL if is_tmdb else _CATALOG_MIN_INTERVAL,
        max_wait=_CATALOG_SLOT_WAIT if may_wait else 0.0,
        may_wait=may_wait,
        abort_event=abort_event,
        permits=catalog_window_permits(host),
        slot_key=f"{host}#catalog",
    ) as open_window:
        yield open_window

@contextlib.contextmanager
def _acquire_image_window(host, is_cancelled=None, may_wait=True, priority=False):
    """The polite window poster and backdrop bytes fetch through.

    Bounded like the catalog window and paced on the same per-host clock, with a
    shorter spacing because image hosts are CDNs and a blank tile is visible.
    A caller that is denied serves whatever it already cached and moves on; it
    must not retry in a loop, which is what turns one scroll into a burst.

    ``priority`` images (Home's banner, a details page backdrop: the picture
    the user is looking at) get one slot of their own instead of queueing
    behind a page of posters; they still pace on the host's single clock.
    """
    abort_event = _CancelCheckAsEvent(is_cancelled) if is_cancelled else None
    with _acquire_provider_slot(
        host,
        min_interval=_IMAGE_MIN_INTERVAL,
        max_wait=_IMAGE_SLOT_WAIT if may_wait else 0.0,
        may_wait=may_wait,
        abort_event=abort_event,
        permits=1 if priority else _IMAGE_HOST_PERMITS,
        slot_key=f"{host}#image-priority" if priority else f"{host}#image",
    ) as open_window:
        yield open_window


def _wait_before_provider_retry(attempt, abort_event=None):
    delay = min(1.5 * (2 ** attempt), 4.0)
    print(f"[STREAM DEBUG] retry backoff attempt={attempt + 1} delay={delay:.1f}s")
    if abort_event:
        return not abort_event.wait(delay)
    time.sleep(delay)
    return True


def _request_addon_streams(addon, url, timeout=None, abort_event=None, retries=None, _attempt=0, bypass_url_cache=False):
    """
    Politely requests stream data from an addon URL with:
    - Host-level concurrency limit (max 1 concurrent in-flight request per host)
    - Minimum inter-request delay (600ms spacing per host)
    - Active cooldown check (e.g. from 402, 403, 429 or provider ban/wait warnings)
    - HTTP 429 Retry-After handling
    - Detection and filtering of provider rate-limit/ban messages
    - Short-term stream URL in-memory caching (including negative caching for empty responses)
    """
    default_timeout, default_retries = _get_stream_provider_options()
    timeout = default_timeout if timeout is None else max(1, min(int(timeout), 30))
    retries = default_retries if retries is None else max(0, min(int(retries), 2))
    if not url or (abort_event and abort_event.is_set()):
        return []

    manifest_url = addon.get("manifest_url", "")
    host = _get_provider_host(manifest_url) or _get_provider_host(url)
    addon_name = addon.get("name", "Unknown")
    with _STREAM_URL_CACHE_LOCK:
        entry = _STREAM_URL_CACHE.get(url)
        url_cache_start_version = entry[2] if entry and len(entry) > 2 else 0

    # Check the exact endpoint cache before provider cooldown. A still-valid
    # response is safe to reuse and avoids touching a cooling provider.
    # Explicit refreshes skip it and request revalidation from the add-on.
    if not bypass_url_cache:
        cached_streams = _get_cached_stream_url(url)
        if cached_streams is not None:
            print(f"[STREAM DEBUG] request URL cache hit addon={addon_name!r} cards={len(cached_streams)}")
            return cached_streams

    if is_provider_in_cooldown(host):
        rem = get_provider_cooldown_remaining(host)
        print(f"[STREAM DEBUG] request skipped addon={addon_name!r} host={host!r}: cooldown {rem}s")
        logging.info(f"[Provider Protection] Addon '{addon.get('name')}' ({host}) is in cooldown for {rem}s. Skipping request.")
        return []

    # 3. Acquire host slot (concurrency limit + polite delay of 600ms). Wait up
    # to the request timeout, not the default 4 s: a superseded lookup's HTTP
    # call (a series card first fetched as a film, then for S1E1) keeps the
    # slot until it answers, and giving up left the page with no streams.
    # That call ends within `timeout`; an abort still ends the wait at once.
    with _acquire_provider_slot(host, min_interval=0.6, timeout=timeout, abort_event=abort_event,
                                max_wait=timeout) as acquired:
        if not acquired:
            print(f"[STREAM DEBUG] request skipped addon={addon_name!r} host={host!r}: host slot unavailable or cancelled")
            return []

        # Re-check the cache once inside the slot: another thread may have
        # completed the identical request while this one waited for the slot.
        if not bypass_url_cache:
            cached_streams = _get_cached_stream_url(url)
            if cached_streams is not None:
                print(f"[STREAM DEBUG] request URL cache hit after slot addon={addon_name!r} cards={len(cached_streams)}")
                return cached_streams
        else:
            # A forced refresh must bypass an old response, but concurrent
            # forced refreshes for the same endpoint should share the response
            # fetched by the request that reached the host slot first.
            with _STREAM_URL_CACHE_LOCK:
                entry = _STREAM_URL_CACHE.get(url)
                current_version = entry[2] if entry and len(entry) > 2 else 0
                if entry and current_version > url_cache_start_version and time.time() < entry[1]:
                    print(f"[STREAM DEBUG] concurrent forced refresh coalesced addon={addon_name!r}")
                    return entry[0]

        retry_requested = False
        try:
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            }
            if bypass_url_cache:
                headers['Cache-Control'] = 'no-cache'
                headers['Pragma'] = 'no-cache'
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as response:
                print(f"[STREAM DEBUG] HTTP response addon={addon_name!r} status={getattr(response, 'status', 'unknown')}")
                data_str = response.read().decode('utf-8')
            if not data_str or not data_str.strip():
                print(f"[STREAM DEBUG] empty response body addon={addon_name!r}")
                _save_cached_stream_url(url, [], 600)
                return []
            data = json.loads(data_str)
            _record_addon_success(manifest_url)

            raw_streams = data.get("streams", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            print(f"[STREAM DEBUG] decoded response addon={addon_name!r} raw_cards={len(raw_streams)}")
            clean_streams = []
            warning_msg = None

            for s in raw_streams:
                if isinstance(s, dict):
                    warn = check_stream_rate_limit_warning(s)
                    if warn:
                        warning_msg = warn
                        continue
                    clean_streams.append(s)
                else:
                    clean_streams.append(s)

            if warning_msg:
                set_provider_cooldown(host, duration_seconds=300, reason=warning_msg)
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' returned rate-limit notice: '{warning_msg}'. Cooldown set for 300s.")

            # Negative caching: cache empty responses too so we don't spam addons that index 0 streams for this item
            _save_cached_stream_url(url, clean_streams, 900 if clean_streams else 600)

            return clean_streams

        except urllib.error.HTTPError as e:
            code = e.code
            pause = _short_429_pause(getattr(e, "headers", None)) if code == 429 else None
            if pause is not None and _attempt < max(retries, 1) and not (abort_event and abort_event.is_set()):
                # Not counted as a failure: the addon answered, it only wants
                # the requests spaced out.
                _pause_provider_host(host, pause)
                print(f"[STREAM DEBUG] HTTP 429 addon={addon_name!r} retry after {pause}s")
                retry_requested = True
            elif code == 429:
                cooldown_secs = _retry_after_seconds(getattr(e, "headers", None))
                set_provider_cooldown(host, duration_seconds=cooldown_secs, reason="HTTP 429 Too Many Requests")
                print(f"[STREAM DEBUG] HTTP 429 addon={addon_name!r} cooldown_seconds={cooldown_secs}")
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' ({host}) returned HTTP 429. Cooldown set for {cooldown_secs}s.")
                if not (abort_event and abort_event.is_set()):
                    _record_addon_failure(manifest_url)
                retry_requested = False
            elif code == 402:
                # 402 Payment Required / Deployment Disabled (e.g. Vercel quota limit exceeded)
                set_provider_cooldown(host, duration_seconds=900, reason="HTTP 402 Payment Required (Quota Exceeded)")
                print(f"[STREAM DEBUG] HTTP 402 addon={addon_name!r} quota exceeded, cooldown 900s")
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' ({host}) returned HTTP 402. Cooldown set for 900s.")
                if not (abort_event and abort_event.is_set()):
                    _record_addon_failure(manifest_url)
                retry_requested = False
            elif code == 403:
                # 403 Forbidden / Cloudflare challenge / IP blocked
                set_provider_cooldown(host, duration_seconds=600, reason="HTTP 403 Forbidden (Blocked)")
                print(f"[STREAM DEBUG] HTTP 403 addon={addon_name!r} blocked, cooldown 600s")
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' ({host}) returned HTTP 403. Cooldown set for 600s.")
                if not (abort_event and abort_event.is_set()):
                    _record_addon_failure(manifest_url)
                retry_requested = False
            elif code in (502, 503, 504):
                print(f"[STREAM DEBUG] HTTP {code} addon={addon_name!r}")
                if _attempt < retries and _wait_before_provider_retry(_attempt, abort_event):
                    retry_requested = True
                else:
                    set_provider_cooldown(host, duration_seconds=180, reason=f"HTTP {code} Server Overload")
                    if not (abort_event and abort_event.is_set()):
                        _record_addon_failure(manifest_url)
            elif code >= 500:
                print(f"[STREAM DEBUG] HTTP {code} addon={addon_name!r}")
                if _attempt < retries and _wait_before_provider_retry(_attempt, abort_event):
                    retry_requested = True
                elif not (abort_event and abort_event.is_set()):
                    _record_addon_failure(manifest_url)
            else:
                print(f"[STREAM DEBUG] HTTP {code} addon={addon_name!r}")
                if not (abort_event and abort_event.is_set()):
                    _record_addon_failure(manifest_url)
            try:
                e.close()
            except Exception:
                pass
        except urllib.error.URLError as e:
            # DoH bypass for ISP-poisoned DNS (SSL handshake torn down by
            # the interception IP or DNS failure / NXDOMAIN).
            reason_str = str(getattr(e, "reason", "")).lower()
            is_ssl = "unexpected_eof" in reason_str or "ssl" in reason_str
            is_dns = isinstance(getattr(e, "reason", None), socket.gaierror) or any(k in reason_str for k in ("getaddrinfo", "name or service", "nodename"))
            if host and (is_ssl or is_dns):
                try:
                    parsed_host = urllib.parse.urlparse(url).hostname
                    if parsed_host and _is_dns_poisoned(parsed_host):
                        doh_body = _doh_fetch(url, timeout=timeout)
                        if doh_body:
                            data_str = doh_body.decode("utf-8")
                            if data_str and data_str.strip():
                                data = json.loads(data_str)
                                _record_addon_success(manifest_url)
                                raw_streams = data.get("streams", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                                clean_streams = [s for s in raw_streams if isinstance(s, dict) and not check_stream_rate_limit_warning(s)]
                                _save_cached_stream_url(url, clean_streams, 900 if clean_streams else 600)
                                print(f"[STREAM DEBUG] DoH bypass success addon={addon_name!r} streams={len(clean_streams)}")
                                return clean_streams
                except Exception:
                    pass
            print(f"[STREAM DEBUG] URL error addon={addon_name!r}: {e.reason}")
            logging.debug(f"Error fetching from addon {addon.get('name')}: {e.reason}")
            if _attempt < retries and _wait_before_provider_retry(_attempt, abort_event):
                retry_requested = True
            elif not (abort_event and abort_event.is_set()):
                _record_addon_failure(manifest_url)
        except TimeoutError:
            print(f"[STREAM DEBUG] timeout addon={addon_name!r} timeout={timeout}s")
            logging.debug(f"Timeout fetching from addon {addon.get('name')}")
            # Do NOT immediately retry after a long timeout - server is already unresponsive
            if not (abort_event and abort_event.is_set()):
                set_provider_cooldown(host, duration_seconds=60, reason="Request Timeout (Unresponsive)")
                _record_addon_failure(manifest_url)
        except Exception as e:
            print(f"[STREAM DEBUG] request error addon={addon_name!r}: {type(e).__name__}: {e}")
            err_str = str(e).lower()
            logging.debug(f"Error fetching from addon {addon.get('name')}: {e}")
            transient_error = any(kw in err_str for kw in ["timed out", "timeout", "connection refused", "connection reset", "no route", "name or service"])
            if transient_error and _attempt < retries and _wait_before_provider_retry(_attempt, abort_event):
                retry_requested = True
            elif not (abort_event and abort_event.is_set()) and transient_error:
                if any(kw in err_str for kw in ["timed out", "timeout"]):
                    set_provider_cooldown(host, duration_seconds=60, reason="Request Timeout (Unresponsive)")
                _record_addon_failure(manifest_url)

    # Retry after releasing the host slot: the slot lock is not reentrant, so a
    # recursive call made from inside the `with` block would wait for itself
    # until timeout and silently drop the retry.
    if retry_requested:
        print(f"[STREAM DEBUG] retrying addon={addon_name!r} (attempt {_attempt + 1})")
        return _request_addon_streams(addon, url, timeout, abort_event, retries, _attempt + 1, bypass_url_cache)
    return []


def _is_host_marked_offline(host, now=None):
    """True while a host's circuit breaker is tripped from recent failures."""
    if not host:
        return False
    with _OFFLINE_HOSTS_LOCK:
        last_fail = _OFFLINE_HOSTS.get(host)
    return last_fail is not None and (now or time.time()) - last_fail < _OFFLINE_HOST_COOLDOWN


def _record_offline_host_failure(host):
    """Increment consecutive failure count and trip the host breaker once threshold is reached."""
    if not host:
        return
    with _OFFLINE_HOSTS_LOCK:
        cnt = _OFFLINE_HOST_FAIL_COUNT.get(host, 0) + 1
        _remember_bounded_host_state(_OFFLINE_HOST_FAIL_COUNT, host, cnt)
        if cnt >= _OFFLINE_HOST_MAX_FAILS:
            _remember_bounded_host_state(_OFFLINE_HOSTS, host, time.time())


def _read_cached_response_json(cache_file):
    """Return a stored response of any age, or None when there is nothing to serve."""
    if not cache_file or not os.path.exists(cache_file):
        return None
    try:
        with open(cache_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        logging.debug(f"Failed to read cached response {cache_file}: {e}")
        return None


def _get_text_request(url, timeout=10.0, headers=None, is_cancelled=None):
    """Fetch a plain-text resource through the polite catalog host window.

    Plugin manifests and scraper code are text rather than JSON, so they cannot
    use ``_get_cached_request``. They still must pace their host and must never
    issue a bare ``urlopen`` from a feature module. Returns ``None`` when the
    host window is closed or the host is cooling down; network errors propagate
    so the caller can report why an install failed.
    """
    if not url:
        return None

    host = _get_provider_host(url)
    if is_provider_in_cooldown(host):
        logging.info(f"[Provider Protection] Skipping text request to cooling host {host!r}")
        return None

    on_main_thread = threading.current_thread() is threading.main_thread()

    def _window_closed():
        return bool(is_cancelled and is_cancelled())

    with _acquire_catalog_window(
        host,
        abort_event=_CancelCheckAsEvent(_window_closed),
        may_wait=not on_main_thread,
    ) as host_slot_open:
        if not host_slot_open:
            if on_main_thread:
                logging.debug(f"Polite fetch window closed for {host or url}; text request skipped")
                return None
            logging.debug(f"Polite fetch window busy for {host or url}; fetching directly")

        if headers is None:
            headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                cooldown_secs = _retry_after_seconds(
                    getattr(e, "headers", None),
                    default=_CATALOG_429_COOLDOWN,
                    floor=30,
                )
                set_provider_cooldown(
                    host,
                    duration_seconds=cooldown_secs,
                    reason="HTTP 429 Too Many Requests",
                )
                logging.warning(
                    f"[Provider Protection] {host} returned HTTP 429 for a text request. "
                    f"Backing off {cooldown_secs}s."
                )
            try:
                e.close()
            except Exception:
                pass
            raise


def _get_cached_request_uncollapsed(url, max_age_hours=2, headers=None, cache_only=False, timeout=3.0, is_cancelled=None):
    if not url:
        return None
    now = time.time()
    # 1. Fast in-memory cache check
    with _MEM_CACHE_LOCK:
        if url in _MEM_CACHE:
            cached_data, cached_time = _MEM_CACHE[url]
            if max_age_hours is None or (now - cached_time) < (max_age_hours * 3600):
                return cached_data
            else:
                del _MEM_CACHE[url]

    url_hash = hashlib.md5(url.encode()).hexdigest()
    cache_file = os.path.join(CACHE_DIR, url_hash)
    
    if headers is None:
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
    
    # 2. Check if disk cache exists and is fresh
    if os.path.exists(cache_file):
        age_hours = (now - os.path.getmtime(cache_file)) / 3600
        if max_age_hours is None or age_hours < max_age_hours:
            try:
                with open(cache_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict) and data.get("meta") == []:
                        try:
                            os.remove(cache_file)
                        except Exception:
                            pass
                        data = None
                    if data is not None:
                        with _MEM_CACHE_LOCK:
                            while len(_MEM_CACHE) >= _MEM_CACHE_MAX_ITEMS:
                                _MEM_CACHE.pop(next(iter(_MEM_CACHE)), None)
                            _MEM_CACHE[url] = (data, now)
                        return data
            except Exception as e:
                logging.debug(f"Cache corrupted, falling back to fetch: {e}")
                
    if cache_only:
        return None

    # Circuit breaker: fast-fail if host is known to be offline/down. Hosts are
    # keyed the way the provider-protection state keys them (lower-cased netloc)
    # so the breaker, the cooldowns and the polite fetch window all agree on
    # which host a URL belongs to.
    parsed_host = _get_provider_host(url)

    if parsed_host:
        last_fail = None
        with _OFFLINE_HOSTS_LOCK:
            if len(_OFFLINE_HOSTS) > 128:
                expired_hosts = [h for h, failed_at in _OFFLINE_HOSTS.items()
                                 if now - failed_at >= _OFFLINE_HOST_COOLDOWN]
                for expired_host in expired_hosts:
                    _OFFLINE_HOSTS.pop(expired_host, None)
                    _OFFLINE_HOST_FAIL_COUNT.pop(expired_host, None)
            last_fail = _OFFLINE_HOSTS.get(parsed_host)
        in_cooldown = last_fail is not None and (now - last_fail < _OFFLINE_HOST_COOLDOWN)
        if in_cooldown:
            # Read the cache outside the lock: file I/O must not stall every
            # other host's request behind this one.
            return _read_cached_response_json(cache_file)

    # 3. Fetch from network, but only through the per-host politeness window:
    # bounded concurrency per host, paced starts, and closed outright while the
    # host is cooling down or has just been marked offline. A refused window is
    # answered from disk -- stale rows are a delay, another burst at a host that
    # already said "slow down" is how a client gets banned for all its users.
    on_main_thread = threading.current_thread() is threading.main_thread()

    def _window_closed():
        # A cancelled batch must not queue behind requests it no longer needs,
        # and neither must a host whose breaker tripped while we waited.
        if is_cancelled and is_cancelled():
            return True
        return _is_host_marked_offline(parsed_host)

    with _acquire_catalog_window(
        parsed_host,
        abort_event=_CancelCheckAsEvent(_window_closed),
        may_wait=not on_main_thread,
    ) as host_slot_open:
        if not host_slot_open:
            logging.debug(f"Polite fetch window closed for {parsed_host or url}; serving the cached response")
            return _read_cached_response_json(cache_file)

        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as response:
                data_str = response.read().decode('utf-8')
            if not data_str or not data_str.strip():
                return None
            data = json.loads(data_str)
            if isinstance(data, dict) and data.get("meta") == []:
                return None

            # Host is healthy: remove from offline list
            if parsed_host:
                with _OFFLINE_HOSTS_LOCK:
                    _OFFLINE_HOSTS.pop(parsed_host, None)
                    _OFFLINE_HOST_FAIL_COUNT.pop(parsed_host, None)

            # Save to memory cache
            with _MEM_CACHE_LOCK:
                while len(_MEM_CACHE) >= _MEM_CACHE_MAX_ITEMS:
                    _MEM_CACHE.pop(next(iter(_MEM_CACHE)), None)
                _MEM_CACHE[url] = (data, now)

            # Save to disk cache atomically (temp file + rename)
            temp_file = None
            try:
                _prune_disk_cache_if_needed(now)
                temp_file = f"{cache_file}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(temp_file, 'w', encoding='utf-8') as f:
                    f.write(data_str)
                os.replace(temp_file, cache_file)
            except Exception:
                try:
                    if temp_file and os.path.exists(temp_file):
                        os.remove(temp_file)
                except Exception:
                    pass
            return data
        except urllib.error.HTTPError as e:
            if e.code == 429:
                # The host set the back-off; honour it on this path too, not just
                # for streams, and cap it so one header cannot stall the catalog
                # for longer than half an hour.
                cooldown_secs = _retry_after_seconds(getattr(e, "headers", None),
                                                     default=_CATALOG_429_COOLDOWN, floor=30)
                set_provider_cooldown(url, duration_seconds=cooldown_secs,
                                      reason="HTTP 429 Too Many Requests")
                logging.warning(f"[Provider Protection] {parsed_host} returned HTTP 429 for a catalog request. Backing off {cooldown_secs}s.")
            elif parsed_host and e.code in [500, 502, 503, 504]:
                _record_offline_host_failure(parsed_host)
            logging.debug(f"HTTP Error {e.code} fetching from {url}")
            try:
                if hasattr(e, "close"):
                    e.close()
                if hasattr(e, "fp") and e.fp:
                    e.fp.close()
            except Exception:
                pass
        except urllib.error.URLError as e:
            # If the error is an SSL handshake failure or DNS resolution failure,
            # check whether the ISP is poisoning/blocking DNS for this host and retry via DoH.
            reason_str = str(getattr(e, "reason", "")).lower()
            is_ssl = "unexpected_eof" in reason_str or "ssl" in reason_str
            is_dns = isinstance(getattr(e, "reason", None), socket.gaierror) or any(k in reason_str for k in ("getaddrinfo", "name or service", "nodename"))
            if parsed_host and (is_ssl or is_dns):
                try:
                    if _is_dns_poisoned(parsed_host):
                        doh_body = _doh_fetch(url, timeout=timeout)
                        if doh_body:
                            data_str = doh_body.decode("utf-8")
                            if data_str and data_str.strip():
                                data = json.loads(data_str)
                                if not (isinstance(data, dict) and data.get("meta") == []):
                                    with _OFFLINE_HOSTS_LOCK:
                                        _OFFLINE_HOSTS.pop(parsed_host, None)
                                        _OFFLINE_HOST_FAIL_COUNT.pop(parsed_host, None)
                                    with _MEM_CACHE_LOCK:
                                        while len(_MEM_CACHE) >= _MEM_CACHE_MAX_ITEMS:
                                            _MEM_CACHE.pop(next(iter(_MEM_CACHE)), None)
                                        _MEM_CACHE[url] = (data, now)
                                    temp_file = None
                                    try:
                                        _prune_disk_cache_if_needed(now)
                                        temp_file = f"{cache_file}.{os.getpid()}.{threading.get_ident()}.tmp"
                                        with open(temp_file, 'w', encoding='utf-8') as f:
                                            f.write(data_str)
                                        os.replace(temp_file, cache_file)
                                    except Exception:
                                        try:
                                            if temp_file and os.path.exists(temp_file):
                                                os.remove(temp_file)
                                        except Exception:
                                            pass
                                    return data
                except Exception:
                    pass
            _record_offline_host_failure(parsed_host)
            logging.debug(f"URL/SSL Error fetching from {url}: {e.reason}")
        except json.JSONDecodeError as e:
            logging.debug(f"JSON decode error from {url}: {e}")
        except Exception as e:
            _record_offline_host_failure(parsed_host)
            logging.debug(f"Error fetching items from {url}: {e}")
        
    # Return stale cache if network fails. Do not put it into _MEM_CACHE:
    # the data may be arbitrarily old, and stamping it with `now` would make
    # every later caller treat it as fresh for a full max_age_hours window.
    return _read_cached_response_json(cache_file)


def _get_cached_request(url, max_age_hours=2, headers=None, cache_only=False, timeout=3.0, is_cancelled=None):
    """Fetch a URL once when concurrent callers miss the same cache entry."""
    if not url or cache_only:
        return _get_cached_request_uncollapsed(
            url, max_age_hours=max_age_hours, headers=headers,
            cache_only=cache_only, timeout=timeout, is_cancelled=is_cancelled,
        )

    now = time.time()
    with _MEM_CACHE_LOCK:
        cached = _MEM_CACHE.get(url)
        if cached and (max_age_hours is None or now - cached[1] < max_age_hours * 3600):
            return cached[0]

    with _REQUEST_INFLIGHT_LOCK:
        pending = _REQUEST_INFLIGHT.get(url)
        is_owner = pending is None
        if is_owner:
            pending = {"event": threading.Event(), "result": None, "owner_cancelled": False}
            _REQUEST_INFLIGHT[url] = pending

    if not is_owner:
        # Off the main thread, wait as long as the owner can take: a queue for
        # the host window, the request itself and a DoH retry. The main thread
        # keeps the short wait so the UI never stalls behind a slow host.
        wait = max(0.1, timeout) + 1.0
        if threading.current_thread() is not threading.main_thread():
            wait += _CATALOG_SLOT_WAIT + max(0.1, timeout)
        wait_deadline = time.time() + wait
        while not pending["event"].is_set():
            if is_cancelled and is_cancelled():
                return None
            remaining = wait_deadline - time.time()
            if remaining <= 0:
                with _MEM_CACHE_LOCK:
                    cached = _MEM_CACHE.get(url)
                if cached and (max_age_hours is None or time.time() - cached[1] < max_age_hours * 3600):
                    return cached[0]
                # Same answer a direct fetch gives when the network fails:
                # the stored response, of any age.
                return _read_cached_response_json(
                    os.path.join(CACHE_DIR, hashlib.md5(url.encode()).hexdigest()))
            pending["event"].wait(timeout=min(0.2, remaining))
        if pending["result"] is None and pending.get("owner_cancelled"):
            # The owner's caller gave up (its own is_cancelled), not the host:
            # its None says nothing about this caller's request, so fetch it.
            if is_cancelled and is_cancelled():
                return None
            return _get_cached_request_uncollapsed(
                url, max_age_hours=max_age_hours, headers=headers,
                cache_only=False, timeout=timeout, is_cancelled=is_cancelled,
            )
        return pending["result"]

    result = None
    try:
        if is_cancelled and is_cancelled():
            pending["owner_cancelled"] = True
            return None
        result = _get_cached_request_uncollapsed(
            url, max_age_hours=max_age_hours, headers=headers,
            cache_only=False, timeout=timeout, is_cancelled=is_cancelled,
        )
        if result is None and is_cancelled and is_cancelled():
            pending["owner_cancelled"] = True
        return result
    finally:
        with _REQUEST_INFLIGHT_LOCK:
            pending["result"] = result
            if _REQUEST_INFLIGHT.get(url) is pending:
                del _REQUEST_INFLIGHT[url]
            pending["event"].set()

# --- Streaming catalog pages --------------------------------------------------
# Some addons ignore the page size and send their whole list on every request
# (CNCVerse's Clown IPTV: 1,700 channels, 1.3 MB, from any skip onwards). Waiting
# for all of it before showing anything took ~7 s on page 1, and every later
# page downloaded the rest of the list again only to keep 50 of it.
#
# Page 1 of such a catalog is now read as it arrives: the first page of metas is
# handed back as soon as it is parsed, and the download carries on in the
# background into the normal response cache, registered as the in-flight
# request for its URL so a later page waits for it instead of asking again.
# Catalogs seen to over-deliver are then paged locally from that one response.

_OVERSIZED_PAGE_MIN = 300          # a response this long, and 4x the page size,
_OVERSIZED_CATALOGS = {}           # catalog URL without skip -> True
_OVERSIZED_LOCK = threading.Lock()
_STREAM_CHUNK_BYTES = 32 * 1024
_METAS_ARRAY_RE = re.compile(r'"metas"\s*:\s*\[')


def _is_oversized_response(count, page_limit):
    return count >= _OVERSIZED_PAGE_MIN and count > 4 * max(1, page_limit or 0)


def _mark_oversized_catalog(url_noskip):
    with _OVERSIZED_LOCK:
        if len(_OVERSIZED_CATALOGS) > 512:
            _OVERSIZED_CATALOGS.clear()
        _OVERSIZED_CATALOGS[url_noskip] = True


def _is_oversized_catalog(url_noskip):
    with _OVERSIZED_LOCK:
        return url_noskip in _OVERSIZED_CATALOGS


class _MetaStreamParser:
    """Pulls the objects of a response's top-level "metas" array out of text
    as it arrives; the text it was fed is kept whole for the cache."""

    def __init__(self):
        self.text = ""
        self.pos = 0
        self.state = "seek"
        self.metas = []
        self._decoder = json.JSONDecoder()

    def feed(self, chunk):
        self.text += chunk
        if self.state == "seek":
            match = _METAS_ARRAY_RE.search(self.text)
            if not match:
                return
            self.pos = match.end()
            self.state = "items"
        text = self.text
        while self.state == "items":
            pos = self.pos
            while pos < len(text) and text[pos] in " \t\r\n,":
                pos += 1
            self.pos = pos
            if pos >= len(text):
                return
            if text[pos] == "]":
                self.state = "done"
                return
            try:
                obj, end = self._decoder.raw_decode(text, pos)
            except ValueError:
                return  # the object is not complete yet
            self.metas.append(obj)
            self.pos = end


def _store_cached_response(url, data, data_str):
    """Put a fetched response in the memory and disk caches _get_cached_request reads."""
    now = time.time()
    with _MEM_CACHE_LOCK:
        while len(_MEM_CACHE) >= _MEM_CACHE_MAX_ITEMS:
            _MEM_CACHE.pop(next(iter(_MEM_CACHE)), None)
        _MEM_CACHE[url] = (data, now)
    cache_file = os.path.join(CACHE_DIR, hashlib.md5(url.encode()).hexdigest())
    temp_file = f"{cache_file}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        _prune_disk_cache_if_needed(now)
        with open(temp_file, "w", encoding="utf-8") as f:
            f.write(data_str)
        os.replace(temp_file, cache_file)
    except Exception:
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass


def _stream_catalog_first_metas(url, need, timeout=15.0, is_cancelled=None):
    """The first ``need`` metas of a catalog response as soon as they arrive.

    Returns ``(metas, has_more)``, or None when the caller should use the
    ordinary request (fresh cache, host cooling down, another request already
    in flight, or the stream failed before a page was read).
    """
    if not url or _get_cached_request_uncollapsed(url, cache_only=True) is not None:
        return None
    host = _get_provider_host(url)
    if is_provider_in_cooldown(url) or _is_host_marked_offline(host):
        return None

    with _REQUEST_INFLIGHT_LOCK:
        if url in _REQUEST_INFLIGHT:
            return None
        pending = {"event": threading.Event(), "result": None, "owner_cancelled": False}
        _REQUEST_INFLIGHT[url] = pending

    first = {"metas": None, "more": False}
    first_ready = threading.Event()

    def hand_over(metas, more):
        if not first_ready.is_set():
            first["metas"] = metas
            first["more"] = more
            first_ready.set()

    def download():
        import codecs
        result = None
        try:
            with _acquire_catalog_window(host, may_wait=True) as slot_open:
                if not slot_open:
                    return
                headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
                request = urllib.request.Request(url, headers=headers)
                parser = _MetaStreamParser()
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                with urllib.request.urlopen(request, timeout=timeout, context=_SSL_CONTEXT) as response:
                    while True:
                        chunk = response.read(_STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        parser.feed(decoder.decode(chunk))
                        if len(parser.metas) > need:
                            hand_over(parser.metas[:need], True)
                    parser.feed(decoder.decode(b"", final=True))
            if not parser.text.strip():
                return
            data = json.loads(parser.text)
            if not isinstance(data, dict) or data.get("meta") == []:
                return
            metas = data.get("metas") if isinstance(data.get("metas"), list) else []
            with _OFFLINE_HOSTS_LOCK:
                _OFFLINE_HOSTS.pop(host, None)
                _OFFLINE_HOST_FAIL_COUNT.pop(host, None)
            _store_cached_response(url, data, parser.text)
            result = data
            hand_over(metas[:need], len(metas) > need)
        except urllib.error.HTTPError as error:
            if error.code == 429:
                cooldown_secs = _retry_after_seconds(getattr(error, "headers", None),
                                                     default=_CATALOG_429_COOLDOWN, floor=30)
                set_provider_cooldown(url, duration_seconds=cooldown_secs, reason="HTTP 429 Too Many Requests")
            elif error.code in (500, 502, 503, 504):
                _record_offline_host_failure(host)
            logging.debug(f"Streaming catalog fetch got HTTP {error.code} for {url}")
        except Exception as error:
            logging.debug(f"Streaming catalog fetch failed for {url}: {error}")
            if not first_ready.is_set():
                _record_offline_host_failure(host)
        finally:
            with _REQUEST_INFLIGHT_LOCK:
                pending["result"] = result
                if _REQUEST_INFLIGHT.get(url) is pending:
                    del _REQUEST_INFLIGHT[url]
                pending["event"].set()
            hand_over(None, False)

    threading.Thread(target=download, daemon=True, name="CatalogStream").start()

    deadline = time.time() + timeout + _CATALOG_SLOT_WAIT
    while not first_ready.wait(0.1):
        if (is_cancelled and is_cancelled()) or time.time() > deadline:
            # The download keeps going and still lands in the cache.
            return None
    if first["metas"] is None:
        return None
    return first["metas"], first["more"]


def fetch_genre_counts(media_type="movie"):
    return {}


# Session-level addon circuit breaker.
# Tracks consecutive timeout/error failures per manifest URL for this app session.
# An addon is skipped once it has failed _ADDON_FAIL_THRESHOLD times in a row.
# Status is NOT persisted to disk and resets on app restart.
_ADDON_SESSION_FAILURES = {}   # manifest_url -> consecutive_fail_count
_ADDON_SESSION_BLOCKED = set() # manifest_urls blocked for this session
_ADDON_ONLINE_LOCK = threading.Lock()
# Also keep the legacy dict for the addon manager UI compatibility
_ADDON_ONLINE_STATUS = {}

_ADDON_FAIL_THRESHOLD = 5  # Block after this many consecutive timeout/connection errors

# Health probing policy: a single failed probe is often just a Wi-Fi hiccup
# while the app is starting, so addons get three attempts before being
# recorded offline, and the whole list is re-verified once an hour.
_ADDON_HEALTH_MAX_ATTEMPTS = 3
_ADDON_HEALTH_RETRY_DELAYS = (5.0, 15.0)
_ADDON_HEALTH_CHECK_LOCK = threading.Lock()
_ADDON_HEALTH_CHECK_RUNNING = False
# Verdicts recorded before this process started describe a network state that
# no longer exists (shutdown mid-request, Wi-Fi off at launch). They must not
# keep a healthy addon hidden until this session re-verifies it.
_ADDON_HEALTH_SESSION_START = time.time()

def _addon_health_offline_is_current(entry):
    """True only for an offline verdict observed during this app session."""
    if not isinstance(entry, dict) or entry.get("online", True):
        return False
    try:
        last_checked = float(entry.get("last_checked", 0) or 0)
    except (TypeError, ValueError):
        last_checked = 0.0
    if last_checked < _ADDON_HEALTH_SESSION_START:
        return False
    return time.time() - last_checked < 7200

def set_addon_online_status(manifest_url, is_online):
    """Called by addon manager UI to override session status."""
    if not manifest_url:
        return
    with _ADDON_ONLINE_LOCK:
        _ADDON_ONLINE_STATUS[manifest_url] = is_online
        if is_online:
            # UI explicitly says online — clear session block
            _ADDON_SESSION_BLOCKED.discard(manifest_url)
            _ADDON_SESSION_FAILURES.pop(manifest_url, None)
            # The health cache outranks this override, so a stale offline
            # verdict would keep a re-enabled addon hidden for up to 2h.
            entry = _IN_MEMORY_ADDON_HEALTH.get(manifest_url)
            if entry is not None and not entry.get("online", True):
                entry["online"] = True
                entry["last_checked"] = time.time()
                entry["error"] = None
        else:
            _ADDON_SESSION_BLOCKED.add(manifest_url)
    if is_online:
        try:
            from . import database
            database.update_addon_health(manifest_url, online=True, latency_ms=0, error=None)
        except Exception:
            pass
    invalidate_catalogs_cache()

def _record_addon_failure(manifest_url):
    """Record a network failure for an addon. Blocks it after threshold failures."""
    if not manifest_url or manifest_url.startswith("builtin:"):
        return
    newly_blocked = False
    with _ADDON_ONLINE_LOCK:
        count = _ADDON_SESSION_FAILURES.get(manifest_url, 0) + 1
        _ADDON_SESSION_FAILURES[manifest_url] = count
        if count >= _ADDON_FAIL_THRESHOLD:
            newly_blocked = manifest_url not in _ADDON_SESSION_BLOCKED
            _ADDON_SESSION_BLOCKED.add(manifest_url)
            if newly_blocked:
                logging.info(f"[Addon] Blocked for this session after {count} failures: {manifest_url}")
    if newly_blocked:
        invalidate_catalogs_cache()

def _record_addon_success(manifest_url):
    """Clear failure count on a successful addon response."""
    if not manifest_url or manifest_url.startswith("builtin:"):
        return
    cleared_override = False
    refreshed_offline = False
    with _ADDON_ONLINE_LOCK:
        _ADDON_SESSION_FAILURES.pop(manifest_url, None)
        _ADDON_SESSION_BLOCKED.discard(manifest_url)
        # A probe that failed while the network was down leaves a hard offline
        # override behind; a later success must lift it or the addon stays
        # hidden until it is manually re-checked.
        if _ADDON_ONLINE_STATUS.get(manifest_url) is False:
            _ADDON_ONLINE_STATUS.pop(manifest_url, None)
            cleared_override = True
        # Serving a real request proves the addon is reachable again; an old
        # offline health verdict would otherwise keep hiding it for two hours.
        # The next health-check pass persists this; writing the whole DB here
        # would run once per catalog/stream success.
        entry = _IN_MEMORY_ADDON_HEALTH.get(manifest_url)
        if entry is not None and not entry.get("online", True):
            entry["online"] = True
            entry["last_checked"] = time.time()
            entry["error"] = None
            refreshed_offline = True
    if cleared_override or refreshed_offline:
        invalidate_catalogs_cache()

def reset_addon_session_status(manifest_url=None):
    """Reset session block for a specific addon (or all addons) — called on manual reload."""
    with _ADDON_ONLINE_LOCK:
        if manifest_url:
            _ADDON_SESSION_BLOCKED.discard(manifest_url)
            _ADDON_SESSION_FAILURES.pop(manifest_url, None)
            if _ADDON_ONLINE_STATUS.get(manifest_url) is False:
                _ADDON_ONLINE_STATUS.pop(manifest_url, None)
        else:
            _ADDON_SESSION_BLOCKED.clear()
            _ADDON_SESSION_FAILURES.clear()
            _ADDON_ONLINE_STATUS.clear()
    invalidate_catalogs_cache()

_IN_MEMORY_ADDON_HEALTH = {}
_IN_MEMORY_HEALTH_INIT = False

def reset_addon_health_cache():
    """Reset in-memory addon health and status cache."""
    global _IN_MEMORY_HEALTH_INIT
    with _ADDON_ONLINE_LOCK:
        _IN_MEMORY_ADDON_HEALTH.clear()
        _IN_MEMORY_HEALTH_INIT = False
        _ADDON_ONLINE_STATUS.clear()
        _ADDON_SESSION_BLOCKED.clear()
        _ADDON_SESSION_FAILURES.clear()
    invalidate_catalogs_cache()


def _merge_addon_health_locked(health):
    """Merge persisted health rows, keeping whichever verdict is newer.

    A blanket update() let a persisted row overwrite an in-memory recovery
    observed moments earlier (e.g. a catalog request succeeded), which flipped
    a working addon back to offline until the next batch check.
    """
    if not isinstance(health, dict):
        return
    for url, entry in health.items():
        if not isinstance(entry, dict):
            continue
        current = _IN_MEMORY_ADDON_HEALTH.get(url)
        if current is None:
            _IN_MEMORY_ADDON_HEALTH[url] = entry
            continue
        try:
            current_ts = float(current.get("last_checked", 0) or 0)
            incoming_ts = float(entry.get("last_checked", 0) or 0)
        except (TypeError, ValueError):
            continue
        if incoming_ts >= current_ts:
            _IN_MEMORY_ADDON_HEALTH[url] = entry


def _init_in_memory_addon_health():
    global _IN_MEMORY_ADDON_HEALTH, _IN_MEMORY_HEALTH_INIT
    try:
        from . import database
        health = database.get_addon_health()
        if isinstance(health, dict):
            with _ADDON_ONLINE_LOCK:
                _merge_addon_health_locked(health)
                _IN_MEMORY_HEALTH_INIT = True
    except Exception:
        pass

def is_addon_online(manifest_url):
    if not manifest_url or manifest_url.startswith("builtin:"):
        return True
    with _ADDON_ONLINE_LOCK:
        # Check explicit UI override first
        if manifest_url in _ADDON_ONLINE_STATUS and not _ADDON_ONLINE_STATUS[manifest_url]:
            return False
        # Check session circuit breaker
        if manifest_url in _ADDON_SESSION_BLOCKED:
            return False
        # Check in-memory health cache
        entry = _IN_MEMORY_ADDON_HEALTH.get(manifest_url)
        if entry is not None:
            if _addon_health_offline_is_current(entry):
                return False
            return True

    # If not in cache yet, load from database once and update in-memory cache
    try:
        from . import database
        health = database.get_addon_health() or {}
        with _ADDON_ONLINE_LOCK:
            _merge_addon_health_locked(health)
            entry = _IN_MEMORY_ADDON_HEALTH.get(manifest_url)
            if _addon_health_offline_is_current(entry):
                return False
    except Exception:
        pass

    return True

def check_addon_manifest_online(manifest_url, timeout=3.0):
    """Return True if the addon manifest is reachable, reusing the URL cache.

    Opening the addons page used to issue a fresh request per addon every
    time; a cached manifest is just as good for the status indicator.
    """
    if not manifest_url or manifest_url.startswith("builtin:"):
        return True
    try:
        data = _get_cached_request(manifest_url, max_age_hours=24, timeout=timeout)
        return isinstance(data, dict) and bool(data.get("id"))
    except Exception:
        return False

def _cached_addon_manifest(manifest_url):
    """Return a fresh cached manifest without touching the network."""
    try:
        data = _get_cached_request(manifest_url, max_age_hours=24, cache_only=True, timeout=1.0)
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("id") else None

def _fetch_addon_manifest_live(manifest_url, timeout=4.0):
    """Fetch a manifest bypassing the response cache; None when unreachable."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    try:
        request = urllib.request.Request(manifest_url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout, context=_SSL_CONTEXT) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data if isinstance(data, dict) and data.get("id") else None
    except Exception as exc:
        logging.debug(f"[Addon] Live manifest probe failed for {manifest_url}: {exc}")
        return None

def check_addons_health_background(callback=None, live=False):
    """
    Check connectivity of all enabled remote addons in a background daemon thread.

    Each addon gets up to three attempts: the first pass answers from the
    manifest cache when it is fresh (no network burst at launch) and failed
    addons are retried live with a short back-off, so a hiccup while the
    network is still coming up does not record an addon offline for two hours.
    `live=True` (the hourly re-check) hits the network on every attempt.
    Updates addon health cache and session blocked sets.
    Calls callback(results) upon completion on GLib main thread.
    """
    global _ADDON_HEALTH_CHECK_RUNNING
    with _ADDON_HEALTH_CHECK_LOCK:
        if _ADDON_HEALTH_CHECK_RUNNING:
            return None
        _ADDON_HEALTH_CHECK_RUNNING = True

    def _finish(results):
        global _ADDON_HEALTH_CHECK_RUNNING
        with _ADDON_HEALTH_CHECK_LOCK:
            _ADDON_HEALTH_CHECK_RUNNING = False
        if callback:
            try:
                import gi
                gi.require_version("GLib", "2.0")
                from gi.repository import GLib
                GLib.idle_add(callback, results)
            except Exception:
                callback(results)

    def _worker():
        try:
            from . import database
            addons = [a for a in database.get_addons() if a.get("enabled", True)]
            remote_addons = [a for a in addons if a.get("manifest_url") and not a.get("manifest_url", "").startswith("builtin:")]
            if not remote_addons:
                _finish({})
                return

            import concurrent.futures
            results = {}

            def _ping_addon(addon):
                url = addon.get("manifest_url", "")
                if is_provider_in_cooldown(url):
                    # The host asked us to back off; a probe now would be rude
                    # and the last known status is still the useful one.
                    return None
                t_start = time.time()
                manifest_data = None if live else _cached_addon_manifest(url)
                if manifest_data is None:
                    manifest_data = _fetch_addon_manifest_live(url)
                elapsed_ms = int((time.time() - t_start) * 1000)
                if manifest_data:
                    # Success: verify if manifest has catalogs or resources to sync
                    if manifest_data.get("catalogs") and not addon.get("catalogs"):
                        addon["catalogs"] = manifest_data["catalogs"]
                        try: database.update_addon_catalogs(url, manifest_data["catalogs"])
                        except Exception: pass
                    if manifest_data.get("resources") and not addon.get("resources"):
                        addon["resources"] = manifest_data["resources"]
                        try: database.add_addon(addon, sync_to_remote=False)
                        except Exception: pass
                    return (addon, True, elapsed_ms, None)
                return (addon, False, elapsed_ms, "Manifest unreachable")

            pending = list(remote_addons)
            for attempt in range(_ADDON_HEALTH_MAX_ATTEMPTS):
                if not pending:
                    break
                if attempt:
                    delay = _ADDON_HEALTH_RETRY_DELAYS[min(attempt - 1, len(_ADDON_HEALTH_RETRY_DELAYS) - 1)]
                    time.sleep(delay)
                retry_pending = []
                # Keep the burst small: addons often share a host, and many
                # parallel manifest fetches can trip their rate limits.
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(2, len(pending))) as pool:
                    futures = []
                    for a in pending:
                        futures.append(pool.submit(_ping_addon, a))
                        time.sleep(0.08)
                    for f in concurrent.futures.as_completed(futures):
                        try:
                            outcome = f.result()
                        except Exception:
                            outcome = None
                        if outcome is None:
                            continue
                        addon, ok, latency, err = outcome
                        url = addon.get("manifest_url", "")
                        results[url] = {
                            "online": ok,
                            "last_checked": time.time(),
                            "latency_ms": latency,
                            "error": err,
                        }
                        if not ok:
                            retry_pending.append(addon)
                pending = retry_pending

            # If nothing answered, the machine is probably offline; marking
            # every addon offline would outlive the outage by two hours.
            if results and len(results) > 1 and not any(r["online"] for r in results.values()):
                logging.info("[Addon] Every health probe failed; keeping previous addon statuses")
                _finish({})
                return

            with _ADDON_ONLINE_LOCK:
                _IN_MEMORY_ADDON_HEALTH.update(results)
            invalidate_catalogs_cache()

            # Persist health results in database
            try:
                database.set_all_addons_health(results)
            except Exception as e:
                logging.debug(f"Failed to persist addon health: {e}")

            for url, entry in results.items():
                if entry["online"]:
                    _record_addon_success(url)
                else:
                    _record_addon_failure(url)

            _finish(results)
        except Exception:
            logging.exception("Addon health check failed")
            _finish({})

    thread = threading.Thread(target=_worker, daemon=True, name="AddonHealthChecker")
    thread.start()
    return thread

def get_session_blocked_addons():
    """Return set of manifest URLs blocked for this session (for UI display)."""
    with _ADDON_ONLINE_LOCK:
        return set(_ADDON_SESSION_BLOCKED)

def get_addon_catalogs(addon, cache_only=False):
    """Return the catalogs for an addon. If catalogs is empty, attempts to fetch
    from cached/remote manifest and persists to database."""
    if not addon or not isinstance(addon, dict):
        return []
    if not addon.get("catalogs_enabled", True):
        return []
    catalogs = addon.get("catalogs")
    if catalogs:
        return catalogs
        
    m_url = addon.get("manifest_url", "")
    if not m_url or m_url.startswith("builtin:"):
        return []
        
    try:
        manifest_data = _get_cached_request(m_url, max_age_hours=168, cache_only=cache_only, timeout=3.5)
        if manifest_data and isinstance(manifest_data.get("catalogs"), list) and manifest_data["catalogs"]:
            found_cats = manifest_data["catalogs"]
            addon["catalogs"] = found_cats
            try:
                from . import database
                database.update_addon_catalogs(m_url, found_cats)
            except Exception:
                pass
            return found_cats
    except Exception:
        pass
        
    return []


def fetch_addon_directory_catalog(catalog_url, cache_only=False):
    """Fetch and parse an addon directory catalog (returns list of normalized addon item dicts)."""
    if not catalog_url:
        return []
    try:
        data = _get_cached_request(catalog_url, max_age_hours=12, cache_only=cache_only, timeout=8.0)
        if not data and not cache_only:
            try:
                import urllib.request, json
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                    'Accept': 'application/json'
                }
                req = urllib.request.Request(catalog_url, headers=headers)
                with urllib.request.urlopen(req, timeout=8.0, context=_SSL_CONTEXT) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
            except Exception:
                pass
        if not data or not isinstance(data, dict):
            return []
        addons = data.get("addons", [])
        results = []
        for item in addons:
            if not isinstance(item, dict):
                continue
            manifest = item.get("manifest") if isinstance(item.get("manifest"), dict) else item
            transport_url = item.get("transportUrl") or manifest.get("manifest_url") or item.get("manifest_url")
            if not transport_url:
                continue
            addon_id = manifest.get("id") or item.get("id")
            name = manifest.get("name") or addon_id or "Addon"
            version = manifest.get("version", "1.0.0")
            description = manifest.get("description", "")
            types = manifest.get("types") or []
            logo = manifest.get("logo") or manifest.get("icon")
            bh = manifest.get("behaviorHints") or {}
            configurable = bh.get("configurable", False) or "/configure" in transport_url
            configuration_required = bh.get("configurationRequired", False)

            results.append({
                "id": addon_id,
                "name": name,
                "version": version,
                "description": description,
                "types": types,
                "logo": logo,
                "transport_url": transport_url,
                "configurable": configurable,
                "configuration_required": configuration_required,
                "manifest": manifest
            })
        return results
    except Exception as e:
        logging.error(f"Error fetching addon directory catalog {catalog_url}: {e}")
        return []


def addon_has_resource(addon, resource_name, media_type=None, item_id=None):
    """
    Check if an addon supports a given resource ('catalog', 'meta', 'stream', 'subtitles'),
    optionally checking for compatibility with media_type ('movie', 'series', 'anime', 'tv', etc.)
    and item_id (e.g. 'tt...', 'kitsu:...', 'tmdb:...', 'dsf:...', 'iptv:...').
    """
    if not isinstance(addon, dict):
        return False
    if not addon.get("enabled", True):
        return False
    if media_type and str(media_type).strip().lower() in ("movie_series", "movies_series", "movie+series", "movies+series"):
        return addon_has_resource(addon, resource_name, media_type="movie", item_id=item_id) or addon_has_resource(addon, resource_name, media_type="series", item_id=item_id)
        
    manifest_url = addon.get("manifest_url", "")
    if manifest_url and not is_addon_online(manifest_url):
        return False
        
    addon_id = str(addon.get("id", "")).lower()
    
    # Specific known built-in / default addon behavior overrides
    if addon_id == "cinemeta" or "cinemeta" in manifest_url.lower():
        if resource_name in ["catalog", "meta"]:
            if media_type and not is_type_match(media_type, "movie") and not is_type_match(media_type, "series"):
                return False
            if item_id and not str(item_id).startswith("tt"):
                return False
            return True
        return False  # Cinemeta does NOT provide streams or subtitles
        
    if addon_id == "anime-kitsu" or "anime-kitsu" in manifest_url.lower():
        if resource_name in ["catalog", "meta"]:
            if media_type and not (is_type_match(media_type, "anime") or is_type_match(media_type, "series") or is_type_match(media_type, "movie")):
                return False
            if item_id and resource_name == "meta" and not str(item_id).startswith("kitsu:"):
                return False
            return True
        return False  # Anime Kitsu does NOT provide streams or subtitles

    if addon_id == "local.iptv-org" or "iptv-org" in manifest_url.lower():
        if media_type and not is_type_match(media_type, "tv"):
            return False
        return True

    # Check resources field in manifest
    resources = addon.get("resources")

    # Addons that only declare "addon_catalog" are addon-directory providers (e.g. stremio-addons.net).
    # They must NEVER be treated as having catalog/meta/stream resources.
    if resources is not None:
        resource_names = set(
            (r if isinstance(r, str) else r.get("name", "")).lower()
            for r in resources
        )
        if resource_names and resource_names <= {"addon_catalog"}:
            return False

    # If resources is missing or None, infer based on catalogs or defaults
    if resources is None:
        if resource_name == "catalog" and get_addon_catalogs(addon, cache_only=True):
            resources = ["catalog"]
        elif resource_name == "stream":
            resources = ["stream"]
        else:
            resources = ["stream", "meta", "catalog"]

    has_res = False
    for r in resources:
        if isinstance(r, str):
            if r.lower() == resource_name.lower():
                has_res = True
                break
        elif isinstance(r, dict):
            if str(r.get("name", "")).lower() == resource_name.lower():
                # Check resource-level types
                r_types = r.get("types")
                if r_types is not None and media_type:
                    type_ok = any(is_type_match(t, media_type) for t in r_types)
                    if not type_ok and media_type == "anime":
                        type_ok = any("anime" in str(t).lower() for t in r_types)
                    if not type_ok:
                        continue  # This resource entry does not match media_type
                        
                # Check resource-level idPrefixes
                r_prefixes = r.get("idPrefixes")
                if r_prefixes is not None and item_id:
                    if not any(str(item_id).startswith(p) for p in r_prefixes):
                        continue  # This resource entry does not match item_id prefix
                        
                has_res = True
                break

    if not has_res:
        return False

    # Check top-level addon types
    addon_types = addon.get("types")
    if addon_types is not None and media_type:
        type_match = any(is_type_match(t, media_type) for t in addon_types)
        if not type_match and media_type == "anime":
            type_match = any("anime" in str(t).lower() for t in addon_types) or any("anime" in str(c.get("type", "")).lower() for c in get_addon_catalogs(addon, cache_only=True))
        if not type_match:
            # Fallback check catalogs if catalog resource
            if resource_name == "catalog":
                type_match = any(is_type_match(c.get("type"), media_type) for c in get_addon_catalogs(addon, cache_only=True))
            if not type_match:
                return False

    # Check top-level addon idPrefixes
    addon_prefixes = addon.get("idPrefixes")
    if addon_prefixes is not None and item_id:
        if not any(str(item_id).startswith(p) for p in addon_prefixes):
            return False

    return True

def has_meta_resource(addon, media_type=None, item_id=None):
    """Return True if the addon supports metadata ('meta') resource for this item."""
    return addon_has_resource(addon, "meta", media_type=media_type, item_id=item_id)

def has_stream_resource(addon, media_type=None, item_id=None):
    """Return True if the addon supports stream ('stream') resource for this item."""
    if not addon.get("streams_enabled", True):
        return False
    return addon_has_resource(addon, "stream", media_type=media_type, item_id=item_id)

def is_stream_provider(addon, media_type=None, item_id=None):
    """
    Return True if the addon provides media playback streams (direct http or torrent).
    Excludes catalog-only addons (Cinemeta, TMDB Catalogs, CyberFlix, etc.) and non-stream addons.
    """
    if not isinstance(addon, dict) or not addon.get("enabled", True) or not addon.get("streams_enabled", True):
        return False
    manifest_url = addon.get("manifest_url", "")
    if manifest_url.startswith("builtin:"):
        return False
    addon_id = str(addon.get("id", "")).lower()
    # Explicit exclusions for known catalog-only addons
    if addon_id in ["cinemeta", "anime-kitsu", "tmdb-addon", "com.linvo.cinemeta"] or "cinemeta" in manifest_url.lower():
        return False
    if "tmdb" in addon_id and "catalog" in addon_id:
        return False
    return has_stream_resource(addon, media_type=media_type, item_id=item_id)

def is_catalog_provider(addon, media_type=None):
    """
    Return True if the addon provides catalogs for browsing.
    Must have 'catalog' resource and at least one browsable catalog.
    Media providers (stream-only addons without catalogs) return False.
    """
    if not isinstance(addon, dict) or not addon.get("enabled", True) or not addon.get("catalogs_enabled", True):
        return False
    if not has_catalog_resource(addon, media_type=media_type):
        return False
    catalogs = get_addon_catalogs(addon, cache_only=True)
    if not catalogs:
        return False
    if media_type:
        addon_name = addon.get("name", "")
        if any(is_catalog_type_match(c, media_type, addon_name) for c in catalogs):
            return True
        addon_types = addon.get("types") or []
        if any(is_type_match(t, media_type) for t in addon_types):
            return True
        return False
    return True

def is_search_provider(addon, media_type=None):
    """
    Return True if the addon provides catalogs that support keyword search.
    Pure media providers (torrent/direct stream without search catalog) return False.
    """
    if not isinstance(addon, dict) or not addon.get("enabled", True) or not addon.get("catalogs_enabled", True):
        return False
    if not has_catalog_resource(addon, media_type=media_type):
        return False
    c_type = "series" if media_type == "series" else (media_type or "movie")
    search_cats = _get_search_catalogs_for_addon(addon, c_type, cache_only=True)
    return len(search_cats) > 0

def get_catalog_addons(media_type=None, only_working=True):
    """Return enabled addons that provide browsable catalogs."""
    from . import database
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    return [
        a for a in addons 
        if is_catalog_provider(a, media_type=media_type)
        and (not only_working or is_addon_online(a.get("manifest_url", "")))
    ]

def get_search_addons(media_type=None, only_working=True):
    """Return enabled addons that provide search catalogs."""
    from . import database
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    return [
        a for a in addons 
        if is_search_provider(a, media_type=media_type)
        and (not only_working or is_addon_online(a.get("manifest_url", "")))
    ]

def get_stream_addons(media_type=None, item_id=None, only_working=True):
    """Return enabled media providers that provide streams/torrents for this item."""
    from . import database
    addons = [a for a in database.get_addons() if a.get("enabled", True) and a.get("streams_enabled", True)]
    return [
        a for a in addons 
        if not a.get("manifest_url", "").startswith("builtin://") 
        and is_stream_provider(a, media_type=media_type, item_id=item_id)
        and (not only_working or is_addon_online(a.get("manifest_url", "")))
    ]

def has_stream_addons(media_type=None, item_id=None, only_working=True):
    """Return True if there is at least one enabled stream/torrent addon or Nuvio/custom plugin for this media type and item."""
    if len(get_stream_addons(media_type=media_type, item_id=item_id, only_working=only_working)) > 0:
        return True
    try:
        from . import plugins
        if plugins.is_plugins_enabled() and len(plugins.get_enabled_scrapers_for_type(media_type or "movie")) > 0:
            return True
    except Exception:
        pass
    try:
        from . import custom_plugins
        if custom_plugins.scrapers_enabled() and len(custom_plugins.get_enabled_scrapers_for_type(media_type or "movie")) > 0:
            return True
    except Exception:
        pass
    return False


def probe_addon_manifest_online(manifest_url, timeout=4.0):
    """Live manifest probe used by the addon manager's explicit status check.

    Unlike check_addon_manifest_online(), this never answers from the manifest
    cache: a stale entry made dead providers look healthy and cleared their
    session block.
    """
    if not manifest_url or manifest_url.startswith("builtin:"):
        return True
    return _fetch_addon_manifest_live(manifest_url, timeout=timeout) is not None

def has_catalog_resource(addon, media_type=None):
    """Return True if the addon supports catalog ('catalog') resource for this media type."""
    if not addon.get("catalogs_enabled", True):
        return False
    return addon_has_resource(addon, "catalog", media_type=media_type)

def has_subtitles_resource(addon, media_type=None, item_id=None):
    """Return True if the addon supports subtitles ('subtitles') resource for this item."""
    return addon_has_resource(addon, "subtitles", media_type=media_type, item_id=item_id)

def is_catalog_browsable(cat):
    """
    Return True if the catalog can be browsed directly without search or other required parameters.
    Catalogs with isRequired=True for 'search' (or in extraRequired) are search-only catalogs.
    """
    if not isinstance(cat, dict):
        return False
    extra_req = cat.get("extraRequired") or []
    if "search" in extra_req:
        return False
    extra = cat.get("extra") or []
    for ex in extra:
        if isinstance(ex, dict):
            name = ex.get("name", "")
            is_req = ex.get("isRequired", False)
            if is_req:
                if name == "search":
                    return False
                if name != "genre" and not ex.get("options"):
                    return False
    return True


def hydrate_network_metadata(items, media_type=None, timeout=20.0):
    """Wait briefly for provider metadata on this visible batch before filtering it."""
    if not database.METADATA_HYDRATION_ENABLED or not items:
        return
    pending = {}
    by_id = {}
    by_type = {}
    for item in items:
        if not isinstance(item, dict) or item.get("networks"):
            continue
        if str(item.get("type") or media_type or "").lower() not in ("series", "anime", "tv", "tvshow"):
            continue
        candidates = [item.get("imdb_id"), item.get("id")]
        item_id = next((str(value).strip() for value in candidates if is_imdb_id(value)), None)
        if item_id:
            by_id.setdefault(item_id, []).append(item)
            item_type = str(item.get("type") or media_type or "movie").lower()
            by_type.setdefault(item_type, []).append(item)
    if not by_id:
        return

    for item_id, matched_items in by_id.items():
        done = threading.Event()

        def _on_ready(_title=None, _year=None, _poster=None, event=done, targets=matched_items, hydration_id=item_id):
            cached = database.get_cached_metadata(hydration_id)
            if cached:
                for target in targets:
                    for field in ("networks", "production_companies"):
                        if not target.get(field) and cached.get(field):
                            target[field] = list(cached[field])
            event.set()

        pending[item_id] = (done, _on_ready)
        register_hydration_listener(item_id, _on_ready)

    try:
        for item_type, typed_items in by_type.items():
            hydrate_missing_catalog_items(typed_items, media_type=item_type)
        for item_id, (event, _callback) in pending.items():
            cached = database.get_cached_metadata(item_id)
            if cached and (cached.get("networks") or cached.get("production_companies")):
                for target in by_id[item_id]:
                    for field in ("networks", "production_companies"):
                        if not target.get(field) and cached.get(field):
                            target[field] = list(cached[field])
                event.set()

        deadline = time.monotonic() + max(0.0, float(timeout))
        for event, _callback in pending.values():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            event.wait(remaining)
    finally:
        for item_id, (_event, callback) in pending.items():
            unregister_hydration_listener(item_id, callback)


def filter_items_by_network(items, network, media_type=None, metadata_timeout=20.0):
    """Filter catalog items by TMDB TV network; production studios are not networks."""
    if not network or str(network).casefold() in ("all", "all networks"):
        return items
    hydrate_network_metadata(items, media_type=media_type, timeout=metadata_timeout)
    target = str(network).strip().casefold()
    aliases = {
        "amazon prime": {"amazon prime", "amazon prime video"},
        "amazon prime video": {"amazon prime", "amazon prime video"},
        "prime video": {"amazon prime video", "prime video"},
        "hbo": {"hbo", "home box office"},
        "max": {"hbo max", "max"},
        "apple": {"apple tv+", "apple tv plus"},
        "apple tv+": {"apple tv+", "apple tv plus"},
        "netflix": {"netflix", "netflix originals"},
        "disney+": {"disney", "walt disney"},
        "paramount+": {"paramount"},
        "hulu": {"hulu"},
        "peacock": {"peacock", "nbcuniversal"},
    }
    accepted = aliases.get(target, {target})
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        names = set()
        for entry in item.get("networks", []) or []:
            name = entry.get("name") if isinstance(entry, dict) else entry
            if name:
                names.add(str(name).strip().casefold())
        if names & accepted or any(any(alias in name for alias in accepted) for name in names):
            result.append(item)
    return result


_AVAILABLE_CATALOGS_CACHE = {}
_AVAILABLE_CATALOGS_LOCK = threading.Lock()

def invalidate_catalogs_cache():
    with _AVAILABLE_CATALOGS_LOCK:
        _AVAILABLE_CATALOGS_CACHE.clear()


def get_available_catalogs(c_type="movie", cache_only=True):
    with _AVAILABLE_CATALOGS_LOCK:
        if c_type in _AVAILABLE_CATALOGS_CACHE:
            return list(_AVAILABLE_CATALOGS_CACHE[c_type])

    from . import database
    catalogs = []
    addons = [a for a in database.get_addons() if has_catalog_resource(a, media_type=c_type)]
    
    for addon in addons:
        addon_name = addon.get("name", "Unknown Addon")
        manifest_url = addon.get("manifest_url", "")
        if manifest_url == "builtin://popcornbox-catalog" or addon.get("id") == "popcornbox.catalog":
            from . import tmdb_helper
            catalogs.extend(tmdb_helper.get_default_tmdb_catalogs(c_type))
            continue
        if manifest_url == "builtin://popcornbox-hindi" or addon.get("id") == "popcornbox.hindi":
            from . import tmdb_helper
            catalogs.extend(tmdb_helper.get_hindi_tmdb_catalogs(c_type))
            continue
        if not manifest_url or manifest_url.startswith("builtin:"):
            continue
            
        base_url = manifest_url.rsplit("manifest.json", 1)[0]
        if not base_url.endswith("/"): base_url += "/"
            
        addon_catalogs = get_addon_catalogs(addon, cache_only=cache_only)
        for cat in addon_catalogs:
            if not is_catalog_browsable(cat):
                continue

            cat_type = cat.get("type")
            cat_name = cat.get("name") or ""
            cat_id = cat.get("id", "")

            matched = is_catalog_type_match(cat, c_type, addon_name)

            if matched:
                genres = list(cat.get("genres") or [])
                extra = cat.get("extra") or []
                for ex in extra:
                    if isinstance(ex, dict) and ex.get("name") == "genre":
                        opts = ex.get("options", [])
                        if opts:
                            genres = list(opts)
                        break
                        
                if not cat_name or cat_name.lower() == "catalog":
                    if str(cat_id).lower() in ["tpbctlg-movies", "tpbctlg-series"]:
                        display_name = f"{addon_name} - Popular"
                    else:
                        display_name = f"{addon_name} - {cat_id}"
                else:
                    display_name = f"{addon_name} - {cat_name}" if addon_name.lower() not in cat_name.lower() else cat_name
                
                catalogs.append({
                    "addon_name": addon_name,
                    "manifest_url": manifest_url,
                    "base_url": base_url,
                    "catalog_id": cat.get("id"),
                    "catalog_name": cat_name,
                    "display_name": display_name,
                    "genres": genres,
                    "extra": extra,
                    "extraSupported": cat.get("extraSupported", []),
                    "type": cat_type or c_type
                })
    if c_type == "anime":
        def get_anime_priority(cat):
            n = (str(cat.get("addon_name")) + " " + str(cat.get("display_name"))).lower()
            if "animestream" in n: return 0
            if "anime kitsu" in n or "kitsu" in n: return 1
            if "onlyanimes" in n: return 2
            if "anime" in n: return 3
            return 4
        catalogs.sort(key=get_anime_priority)

    with _AVAILABLE_CATALOGS_LOCK:
        _AVAILABLE_CATALOGS_CACHE[c_type] = list(catalogs)

    return catalogs


def _normalized_search_tokens(value):
    """Return case-folded, accent-insensitive alphanumeric search tokens."""
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


def _search_text_matches_tokens(words, value, require_phrase=False):
    """Match words across punctuation and common joined/split title variants."""
    if not words:
        return False
    value_tokens = _normalized_search_tokens(value)
    if require_phrase and len(words) > 1:
        phrase = re.compile(
            r"(?<!\w)" + r"\W+".join(re.escape(word) for word in words) + r"(?!\w)"
        )
        if phrase.search(" ".join(value_tokens)):
            return True
    elif all(word in value_tokens for word in words):
        return True
    compact_query = "".join(words)
    if len(compact_query) <= 1:
        return False
    for start in range(len(value_tokens)):
        joined = ""
        for token in value_tokens[start:]:
            joined += token
            if joined == compact_query:
                return True
            if len(joined) >= len(compact_query):
                break
    return False


def _get_search_catalogs_for_addon(addon, c_type, cache_only=False):
    if not has_catalog_resource(addon, media_type=c_type):
        return []
        
    catalogs = get_addon_catalogs(addon, cache_only=cache_only)
    if not catalogs:
        return []

    search_cats = []
    for cat in catalogs:
        cat_type = cat.get("type")
        if cat_type and not is_type_match(cat_type, c_type):
            if not (c_type == "anime" and "anime" in str(cat_type).lower()):
                continue
            
        cat_id = cat.get("id", "")
        cat_name = cat.get("name", "")
        extra = cat.get("extra") or []
        extra_sup = cat.get("extraSupported") or []
        extra_req = cat.get("extraRequired") or []
        if not isinstance(extra, (list, tuple)):
            extra = []
        if not isinstance(extra_sup, (list, tuple, set)):
            extra_sup = []
        if not isinstance(extra_req, (list, tuple, set)):
            extra_req = []
        
        is_search = False
        if addon.get("id") == "cinemeta" and cat_id == "top":
            is_search = True
        elif "search" in str(cat_id).lower() or "search" in str(cat_name).lower():
            is_search = True
        elif any(str(item or "").strip().casefold() == "search" for item in (*extra_sup, *extra_req)):
            is_search = True
        else:
            for ex in extra:
                if isinstance(ex, str) and ex.strip().casefold() == "search":
                    is_search = True
                    break
                elif isinstance(ex, dict) and str(ex.get("name") or "").strip().casefold() == "search":
                    is_search = True
                    break
                    
        if is_search and cat_id not in search_cats:
            search_cats.append(cat_id)
            
    if not search_cats and addon.get("id") in ["org.stremio.tmdb", "org.cinetorrent", "com.stremio.indianStreamCatalog"]:
        for cat in catalogs:
            if cat.get("type") == c_type or is_type_match(cat.get("type"), c_type):
                search_cats.append(cat.get("id"))
                
    return search_cats


def get_available_search_catalogs(c_type="movie", only_working=True):
    """Return list of catalogs that actually support keyword search."""
    from . import database
    catalogs = []
    addons = get_search_addons(media_type=c_type, only_working=only_working)
    if not addons and only_working:
        addons = get_search_addons(media_type=c_type, only_working=False)

    seen = set()
    for addon in addons:
        addon_name = addon.get("name", "Unknown Addon")
        manifest_url = addon.get("manifest_url", "")
        if not manifest_url or manifest_url.startswith("builtin:"):
            continue
        search_cat_ids = set(_get_search_catalogs_for_addon(addon, c_type, cache_only=True))
        addon_catalogs = get_addon_catalogs(addon, cache_only=True)
        for cat in addon_catalogs:
            cat_id = cat.get("id", "")
            if cat_id in search_cat_ids:
                key = (manifest_url, cat_id, c_type)
                if key in seen:
                    continue
                seen.add(key)
                cat_name = cat.get("name") or cat_id
                catalogs.append({
                    "addon_name": addon_name,
                    "manifest_url": manifest_url,
                    "catalog_id": cat_id,
                    "catalog_name": cat_name,
                    "display_name": f"{addon_name} - {cat_name}",
                    "media_type": c_type,
                    "supports_pagination": catalog_supports_pagination(cat),
                })

    # Nuvio plugins use virtual catalog URLs and execute search handlers in the
    # plugin runner. They do not appear in database.get_addons().
    try:
        for cat in plugins.get_search_catalogs(c_type):
            manifest_url = cat.get("manifest_url", "")
            cat_id = cat.get("catalog_id", "")
            key = (manifest_url, cat_id, c_type)
            if not manifest_url or not cat_id or key in seen:
                continue
            seen.add(key)
            cat_name = cat.get("catalog_name") or cat_id
            addon_name = cat.get("addon_name") or "Nuvio Plugin"
            catalogs.append({
                "addon_name": addon_name,
                "manifest_url": manifest_url,
                "catalog_id": cat_id,
                "catalog_name": cat_name,
                "display_name": cat.get("display_name") or f"{addon_name} - {cat_name}",
                "media_type": cat.get("type") or c_type,
                "supports_pagination": bool(cat.get("supports_pagination", True)),
                "_source": "nuvio_plugin",
            })
    except Exception as e:
        logger.debug("Unable to load Nuvio plugin search catalogs: %s", e)

    return catalogs


def fetch_items(media_type="movie", query="", genre="", catalog_id="top", catalog_url=None, limit=50, page=1, cache_only=False, on_item_found=None, target_manifest_url=None, target_catalog_id=None, is_cancelled=None, timeout=3.5, title_only=False, extra_filters=None, stream_first_page=False):
    from . import database
    c_type = "series" if media_type == "series" else media_type
    page_limit = limit if (limit and limit > 0) else 50
    skip = (page - 1) * page_limit

    if not target_manifest_url and catalog_url:
        target_manifest_url = catalog_url
    if not target_catalog_id and catalog_id and catalog_id != "top":
        target_catalog_id = catalog_id

    nuvio_catalog_url = catalog_url
    if not (isinstance(nuvio_catalog_url, str) and nuvio_catalog_url.startswith("nuvio://catalog/")):
        nuvio_catalog_url = target_manifest_url
    if isinstance(nuvio_catalog_url, str) and nuvio_catalog_url.startswith("nuvio://catalog/"):
        if cache_only:
            return []
        from . import plugins
        scraper_id = plugins.scraper_id_from_catalog_url(nuvio_catalog_url)
        if not scraper_id:
            return []
        year_filter = None
        if isinstance(extra_filters, dict):
            year_filter = extra_filters.get("year")
        items = plugins.fetch_catalog_items(
            scraper_id,
            target_catalog_id or catalog_id,
            media_type=c_type,
            genre=genre,
            page=page,
            limit=page_limit,
            query=query,
            is_cancelled=is_cancelled,
            year=year_filter,
            extra_filters=extra_filters,
        )
        for item in items or []:
            item.setdefault("addon_name", item.get("nuvio_provider_name") or "Nuvio")
            item.setdefault("manifest_url", nuvio_catalog_url)
            item.setdefault("catalog_id", target_catalog_id or catalog_id)
            item.setdefault("catalog_name", "Search" if query else str(target_catalog_id or catalog_id))
        if items and on_item_found and not (is_cancelled and is_cancelled()):
            on_item_found(items)
        return items

    if isinstance(catalog_url, str) and catalog_url.startswith("custom://catalog/"):
        if cache_only:
            return []
        from . import custom_plugins
        plugin_id = custom_plugins.plugin_id_from_catalog_url(catalog_url)
        if not plugin_id:
            return []
        year_filter = None
        if isinstance(extra_filters, dict):
            year_filter = extra_filters.get("year")
        items = custom_plugins.fetch_catalog_items(
            plugin_id,
            target_catalog_id or catalog_id,
            genre=genre,
            page=page,
            limit=page_limit,
            query=query,
            is_cancelled=is_cancelled,
            year=year_filter,
            extra_filters=extra_filters,
        )
        if items and on_item_found and not (is_cancelled and is_cancelled()):
            on_item_found(items)
        return items

    if query:
        import concurrent.futures
        items = []
        seen_ids = set()
        seen_titles = {}

        def fetch_addon_search(addon):
            if is_cancelled and is_cancelled():
                return []
            if not addon.get("enabled", True): return []
            m_url = addon.get("manifest_url", "")
            if not m_url or m_url.startswith("builtin:"): return []
            
            if target_manifest_url and m_url != target_manifest_url:
                return []
                
            if not target_manifest_url and not is_search_provider(addon, media_type=c_type):
                return []
            if not target_manifest_url and not is_addon_online(m_url):
                return []
            
            base_url = m_url.rsplit("manifest.json", 1)[0]
            if not base_url.endswith("/"): base_url += "/"
            
            if target_catalog_id:
                search_catalogs = [target_catalog_id]
            else:
                search_catalogs = _get_search_catalogs_for_addon(addon, c_type, cache_only=cache_only)
                if not search_catalogs and target_manifest_url:
                    search_catalogs = [catalog_id or "top"]
                
            if not search_catalogs:
                return []
                
            addon_items = []
            for cat_id in search_catalogs:
                if is_cancelled and is_cancelled():
                    break
                if page > 1:
                    skip_val = (page - 1) * page_limit
                    search_url = f"{base_url}catalog/{c_type}/{urllib.parse.quote(str(cat_id), safe=':')}/search={urllib.parse.quote(str(query), safe='')}/skip={skip_val}.json"
                else:
                    search_url = f"{base_url}catalog/{c_type}/{urllib.parse.quote(str(cat_id), safe=':')}/search={urllib.parse.quote(str(query), safe='')}.json"
                fetch_kw = {"is_cancelled": is_cancelled} if is_cancelled is not None else {}
                data = _get_cached_request(search_url, max_age_hours=2, cache_only=cache_only, timeout=3.5, **fetch_kw)
                if not data and page > 1:
                    alt_url = f"{base_url}catalog/{c_type}/{urllib.parse.quote(str(cat_id), safe=':')}/search={urllib.parse.quote(str(query), safe='')}.json?skip={skip_val}"
                    data = _get_cached_request(alt_url, max_age_hours=2, cache_only=cache_only, timeout=3.5, **fetch_kw)
                if data and isinstance(data.get("metas"), list):
                    addon_items.extend(data["metas"])
                    if addon_items: 
                        break # Break early if we found results for this addon
            return addon_items

        if target_manifest_url:
            addons_to_search = [
                a for a in database.get_addons() 
                if a.get("manifest_url") == target_manifest_url 
                and is_addon_online(a.get("manifest_url", ""))
            ]
            if not addons_to_search:
                addons_to_search = [
                    a for a in database.get_addons()
                    if a.get("manifest_url") == target_manifest_url and a.get("enabled", True)
                ]
            if not addons_to_search:
                addons_to_search = [{
                    "manifest_url": target_manifest_url,
                    "name": "Addon",
                    "enabled": True,
                    "catalogs": [{"type": c_type, "id": target_catalog_id or "top", "extra": ["search"]}]
                }]
        else:
            addons_to_search = get_search_addons(media_type=c_type, only_working=True)
            if not addons_to_search:
                addons_to_search = get_search_addons(media_type=c_type, only_working=False)
        if not addons_to_search:
            return []

        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(len(addons_to_search), 8))
            future_to_addon = {executor.submit(fetch_addon_search, addon): addon for addon in addons_to_search}
        except RuntimeError:
            return []
        try:
            # Allow room for the primary search URL and the alternate skip URL
            # used by providers that encode pagination differently.
            for future in concurrent.futures.as_completed(future_to_addon, timeout=max(7.0, timeout * 3)):
                if is_cancelled and is_cancelled():
                    break
                try:
                    addon_items = future.result()
                    new_batch = []
                    q_lower = query.casefold().strip()
                    all_q_words = _normalized_search_tokens(q_lower)
                    q_words = [w for w in all_q_words if w not in MOVIE_STOP_WORDS and len(w) >= 2]
                    if not q_words:
                        q_words = all_q_words
                    q_phrase_re = (
                        re.compile(
                            r"(?<!\w)" + r"\W+".join(re.escape(w) for w in q_words) + r"(?!\w)"
                        )
                        if len(q_words) >= 2
                        else None
                    )
                    cur_addon = future_to_addon.get(future) or {}
                    cur_addon_name = cur_addon.get("name", "")
                    cur_manifest_url = cur_addon.get("manifest_url", "")
                    for m in addon_items:
                        if database.is_adult_content_hidden() and is_adult_item(m):
                            continue
                        title = m.get("name") or m.get("title") or ""
                        desc = m.get("description") or m.get("overview") or ""
                        title_clean = re.sub(r"[\'’]", "", str(title).casefold())
                        desc_clean = re.sub(r"[\'’]", "", str(desc).casefold())

                        if q_words:
                            title_matches_all = _search_text_matches_tokens(q_words, title)
                        else:
                            title_matches_all = q_lower in title_clean

                        if title_only:
                            if not title_matches_all:
                                continue
                        else:
                            if not title_matches_all:
                                if q_phrase_re is not None:
                                    desc_matches_all = _search_text_matches_tokens(
                                        q_words, desc, require_phrase=True
                                    )
                                elif q_words:
                                    desc_matches_all = _search_text_matches_tokens(q_words, desc)
                                else:
                                    desc_matches_all = q_lower in desc_clean
                                if not desc_matches_all:
                                    continue

                        # Rank exact & whole-phrase title matches ahead of loose matches
                        norm_title_tokens = _normalized_search_tokens(title)
                        norm_title_str = " ".join(norm_title_tokens)
                        norm_q_tokens = _normalized_search_tokens(q_lower)
                        norm_q_str = " ".join(norm_q_tokens)
                        if norm_title_str == norm_q_str:
                            search_rank = 0
                        elif title_matches_all and q_phrase_re and q_phrase_re.search(norm_title_str):
                            search_rank = 1
                        elif title_matches_all and q_words and norm_title_tokens[:len(q_words)] == q_words:
                            search_rank = 2
                        elif title_matches_all:
                            search_rank = 3
                        else:
                            search_rank = 4

                        imdb_id = m.get("imdb_id") or m.get("id")
                        if not imdb_id or imdb_id in seen_ids:
                            continue

                        title_lower = title.lower().strip()
                        year = str(m.get("releaseInfo", "")).split("-")[0] if m.get("releaseInfo") else ""

                        matched_item = None
                        if title_lower in seen_titles:
                            for existing in seen_titles[title_lower]:
                                if existing["year"] == year or not existing["year"] or not year:
                                    matched_item = existing
                                    break

                        if matched_item:
                            if imdb_id not in matched_item.get("alias_ids", []):
                                if str(imdb_id).startswith("tt") and not str(matched_item["id"]).startswith("tt"):
                                    matched_item.setdefault("alias_ids", []).insert(0, imdb_id)
                                    matched_item["id"] = imdb_id
                                    if m.get("type"):
                                        matched_item["type"] = m.get("type")
                                else:
                                    matched_item.setdefault("alias_ids", []).append(imdb_id)
                                seen_ids.add(imdb_id)
                            if not matched_item["year"] and year:
                                matched_item["year"] = year
                            continue

                        seen_ids.add(imdb_id)
                        poster_url = m.get("poster") or m.get("medium_cover_image") or m.get("logo") or m.get("banner") or m.get("background") or m.get("icon") or m.get("thumbnail") or ""
                        if poster_url and poster_url.startswith("//"):
                            poster_url = "https:" + poster_url
                        item_desc = m.get("description") or m.get("overview") or ""
                        item_rating = str(m.get("imdbRating") or m.get("rating") or m.get("vote_average") or "")
                        item_runtime = str(m.get("runtime") or "")
                        item_bg = m.get("background") or m.get("backdrop") or ""
                        item_cast = list(m.get("cast") or [])
                        item_videos = m.get("videos") or []
                        item_trailer = extract_trailer_id(m)

                        item_obj = {
                            "id": imdb_id,
                            "alias_ids": [imdb_id],
                            "title": title,
                            "year": year,
                            "medium_cover_image": poster_url,
                            "poster": poster_url,
                            "type": m.get("type") or media_type,
                            "genres": m.get("genres") or [],
                            "addon_name": cur_addon_name,
                            "catalog_name": "Search",
                            "catalog_id": target_catalog_id or "search",
                            "manifest_url": cur_manifest_url
                        }
                        if item_desc:
                            item_obj["description"] = item_desc
                            item_obj["overview"] = item_desc
                        if item_rating:
                            item_obj["imdbRating"] = item_rating
                        if item_runtime:
                            item_obj["runtime"] = item_runtime
                        if item_bg:
                            item_obj["background"] = item_bg
                        if item_cast:
                            item_obj["cast"] = item_cast
                        if item_videos:
                            item_obj["videos"] = item_videos
                        if item_trailer:
                            item_obj["trailer"] = item_trailer

                        if item_desc and imdb_id:
                            database.save_cached_metadata(imdb_id, item_obj["type"], item_obj)
                        item_obj["_search_rank"] = search_rank
                        seen_titles.setdefault(title_lower, []).append(item_obj)
                        items.append(item_obj)
                        new_batch.append(item_obj)
                    if new_batch:
                        new_batch.sort(key=lambda x: x.get("_search_rank", 9))
                        database.hydrate_items_from_metadata(new_batch, media_type=c_type)
                        hydrate_missing_catalog_items(new_batch, media_type=c_type)
                    if new_batch and on_item_found:
                        if not (is_cancelled and is_cancelled()):
                            on_item_found(new_batch)
                except Exception:
                    pass
        except concurrent.futures.TimeoutError:
            for future in future_to_addon:
                future.cancel()
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
                    
        if items:
            items.sort(key=lambda x: x.pop("_search_rank", 9))
            database.hydrate_items_from_metadata(items, media_type=c_type)
            hydrate_missing_catalog_items(items, media_type=c_type)
        return items

    if catalog_url:
        is_iptv_org = False
        for a in database.get_addons():
            if a.get("manifest_url") == catalog_url and a.get("id") == "local.iptv-org":
                is_iptv_org = True
                break
                
        if is_iptv_org:
            channels_data = _get_cached_request("https://iptv-org.github.io/api/channels.json", max_age_hours=24)
            if not channels_data:
                return []
            
            country_code = catalog_id.upper()
            movies = []
            for ch in channels_data:
                if country_code == "ALL" or ch.get("country") == country_code:
                    movies.append({
                        "id": ch.get("id"),
                        "title": ch.get("name"),
                        "year": ch.get("country", ""),
                        "medium_cover_image": ch.get("logo", ""),
                        "type": "tv"
                    })
            if genre and genre != "All":
                movies = [m for m in movies if genre.lower() in str(m.get("categories", [])).lower()]
            return movies[skip:skip+100]

        base_url = catalog_url
        if "manifest.json" in base_url:
            base_url = base_url.rsplit("manifest.json", 1)[0]
        if not base_url.endswith("/"):
            base_url += "/"
            
        actual_cat_type = c_type
        cat_obj = None
        for a in database.get_addons():
            m_url = a.get("manifest_url", "")
            if m_url and (m_url == catalog_url or catalog_url.startswith(m_url.rsplit("manifest.json", 1)[0])):
                addon_cats = get_addon_catalogs(a, cache_only=False)
                candidates = [cat for cat in addon_cats if str(cat.get("id")) == str(catalog_id)]
                if len(candidates) == 1:
                    cat_obj = candidates[0]
                    actual_cat_type = candidates[0].get("type") or c_type
                elif len(candidates) > 1:
                    exact = next((cat for cat in candidates if str(cat.get("type") or "").lower() == c_type.lower()), None)
                    if exact:
                        cat_obj = exact
                        actual_cat_type = exact.get("type") or c_type
                    else:
                        compat = next((cat for cat in candidates if is_type_match(cat.get("type"), c_type)), None)
                        cat_obj = compat or candidates[0]
                        actual_cat_type = cat_obj.get("type") or c_type
                elif not candidates and addon_cats:
                    for cat in addon_cats:
                        ct = cat.get("type")
                        if ct and ct.lower() == c_type.lower():
                            cat_obj = cat
                            actual_cat_type = ct
                            break
                break

        server_genre = None
        server_supports_skip = False
        target_extra = None
        g_str = str(genre).strip() if genre else ""
        is_yr = bool(g_str.isdigit() and len(g_str) == 4)
        is_lang = database.is_language_genre(g_str.lower())

        if cat_obj:
            extra = cat_obj.get("extra") or []
            year_extra = None
            genre_extra = None
            lang_extra = None
            extra_supported = {
                str(name or "").strip().casefold()
                for name in (cat_obj.get("extraSupported") or [])
                if name
            }
            for ex in extra:
                ex_dict = ex if isinstance(ex, dict) else {"name": ex}
                ex_name = str(ex_dict.get("name") or "").strip().casefold()
                if ex_name == "skip":
                    server_supports_skip = True
                elif ex_name == "year":
                    year_extra = ex_dict
                elif ex_name == "genre":
                    genre_extra = ex_dict
                elif ex_name in ("language", "lang", "languages"):
                    lang_extra = ex_dict
            if catalog_supports_pagination(cat_obj):
                server_supports_skip = True

            if is_yr:
                target_extra = year_extra or (genre_extra if "year" not in extra_supported else None)
            elif is_lang:
                target_extra = lang_extra or (genre_extra if "language" not in extra_supported else None)
            else:
                target_extra = genre_extra

            if genre and genre != "All":
                cat_genres = cat_obj.get("genres") or []
                matched_opt = next((cg for cg in cat_genres if does_genre_match_filter(cg, genre)), None)
                if matched_opt:
                    server_genre = matched_opt
                elif target_extra is not None:
                    opts = target_extra.get("options") or []
                    if opts:
                        server_genre = next((opt for opt in opts if does_genre_match_filter(opt, genre)), None)
                    else:
                        server_genre = g_str
                elif (
                    (is_yr and ("year" in extra_supported or "genre" in extra_supported))
                    or (is_lang and (extra_supported.intersection({"language", "lang", "languages", "genre"})))
                    or (not is_yr and not is_lang and "genre" in extra_supported)
                ):
                    server_genre = g_str
        else:
            server_supports_skip = True
            if genre and genre != "All":
                server_genre = g_str

        # If catalog does not support pagination and a subsequent page was requested, return empty
        if skip > 0 and cat_obj and not server_supports_skip:
            return []

        if is_cancelled and is_cancelled():
            return []

        url = f"{base_url}catalog/{actual_cat_type}/{catalog_id}"
        
        extras = []
        if genre and genre != "All" and server_genre:
            if target_extra:
                extra_param_name = target_extra.get("name")
            elif is_yr and cat_obj and "year" in extra_supported:
                extra_param_name = "year"
            elif is_lang and cat_obj and extra_supported.intersection({"language", "lang", "languages"}):
                extra_param_name = next(name for name in ("language", "lang", "languages") if name in extra_supported)
            else:
                extra_param_name = "year" if is_yr and not cat_obj else "genre"
            extras.append(f"{extra_param_name}={urllib.parse.quote(server_genre, safe='')}")

        if cat_obj and isinstance(extra_filters, dict):
            extra_aliases = {
                "year": ("year",),
                "language": ("language", "lang", "languages"),
                "country": ("country", "origin_country", "countries"),
                "network": ("network", "networks", "provider", "providers"),
            }
            declared_extras = {}
            for ex in cat_obj.get("extra") or []:
                ex_dict = ex if isinstance(ex, dict) else {"name": ex}
                ex_name = str(ex_dict.get("name") or "").strip().casefold()
                if ex_name:
                    declared_extras[ex_name] = ex_dict
            extra_supported = {
                str(name or "").strip().casefold()
                for name in (cat_obj.get("extraSupported") or [])
                if name
            }
            extra_param_names = {part.split("=", 1)[0].casefold() for part in extras}
            for filter_name, value in extra_filters.items():
                if value is None or not str(value).strip():
                    continue
                normalized_filter = str(filter_name).strip().casefold()
                aliases = extra_aliases.get(normalized_filter, {normalized_filter})
                declared_name = next((name for name in aliases if name in declared_extras), None)
                if declared_name is None:
                    declared_name = next((name for name in aliases if name in extra_supported), None)
                if declared_name is None or declared_name in extra_param_names:
                    continue
                extra_def = declared_extras.get(declared_name) or {}
                options = extra_def.get("options") or []
                if options and str(value).casefold() not in {str(option).casefold() for option in options}:
                    continue
                extras.append(f"{declared_name}={urllib.parse.quote(str(value), safe='')}")
                extra_param_names.add(declared_name)
        url_noskip = url + ("/" + "&".join(extras) + ".json" if extras else ".json")
        # A catalog that sends its whole list from any skip is paged here, out of
        # the one response already cached, instead of downloading it again.
        page_locally = server_supports_skip and _is_oversized_catalog(url_noskip)
        if skip > 0 and server_supports_skip and not page_locally:
            extras.append(f"skip={skip}")

        if extras:
            url += "/" + "&".join(extras) + ".json"
        else:
            url += ".json"

        if is_cancelled and is_cancelled():
            return []

        fetch_kw = {"is_cancelled": is_cancelled} if is_cancelled is not None else {}
        data = None
        streamed_more = False
        if stream_first_page and skip == 0 and not cache_only and on_item_found is None:
            streamed = _stream_catalog_first_metas(url, page_limit, timeout=max(timeout, 3.5), is_cancelled=is_cancelled)
            if streamed is not None:
                data = {"metas": streamed[0]}
                streamed_more = streamed[1]
        if data is None:
            data = _get_cached_request(url, max_age_hours=2, cache_only=cache_only, timeout=timeout, **fetch_kw)
        if data is None or (is_cancelled and is_cancelled()):
            if data is None and catalog_url and not (is_cancelled and is_cancelled()):
                _record_addon_failure(catalog_url)
            return None if data is None else []

        if catalog_url:
            _record_addon_success(catalog_url)
            
        found_addon_name = ""
        found_catalog_name = str(catalog_id).title()
        for a in database.get_addons():
            m_url = a.get("manifest_url", "")
            if m_url and (m_url == catalog_url or catalog_url.startswith(m_url.rsplit("manifest.json", 1)[0])):
                found_addon_name = a.get("name", "")
                addon_cats = get_addon_catalogs(a, cache_only=True)
                for cat in (addon_cats or []):
                    if str(cat.get("id")) == str(catalog_id) and cat.get("name"):
                        found_catalog_name = cat.get("name")
                        break
                break

        if isinstance(data.get("metas"), list):
            from .movie_card_parts import extract_image_url
            movies = []
            raw_metas = data["metas"]
            if server_supports_skip and page_limit and page_limit > 0:
                if streamed_more or _is_oversized_response(len(raw_metas), page_limit):
                    _mark_oversized_catalog(url_noskip)
                    page_locally = True
                if page_locally:
                    # Only this page's metas are turned into cards (and saved).
                    offset = skip if url == url_noskip else 0
                    raw_metas = raw_metas[offset:offset + page_limit]
            for m in raw_metas:
                if database.is_adult_content_hidden() and is_adult_item(m):
                    continue
                imdb_id = m.get("imdb_id") or m.get("id")
                if not imdb_id or str(imdb_id).startswith("hub:upsell") or imdb_id == "upsell" or str(m.get("name", "")).lower() == "unlock every stream":
                    continue
                poster = extract_image_url(m)
                title = m.get("name") or m.get("title", "")
                year = str(m.get("releaseInfo", "")).split("-")[0] if m.get("releaseInfo") else (str(m.get("year", "")).strip() if m.get("year") else "")
                item_type = m.get("type") or media_type
                if (not title or title == "Unknown" or not poster) and imdb_id:
                    cached_m = database.get_cached_metadata(imdb_id, item_type)
                    if cached_m:
                        if not title or title == "Unknown":
                            title = cached_m.get("title") or cached_m.get("name", "")
                        if not poster:
                            poster = cached_m.get("medium_cover_image") or cached_m.get("poster", "")
                        if not year:
                            year = str(cached_m.get("year", ""))
                if str(imdb_id).startswith("bolly:m:") or str(imdb_id).startswith("hub:m:"):
                    item_type = "movie"
                elif str(imdb_id).startswith("bolly:s:") or str(imdb_id).startswith("hub:s:"):
                    item_type = "series"

                alias_ids = [imdb_id] if imdb_id else []

                if str(imdb_id).startswith("bolly:") or str(imdb_id).startswith("hub:"):
                    tmdb_num = str(imdb_id).split(":")[-1]
                    if tmdb_num.isdigit():
                        alias_ids.append(f"tmdb:{tmdb_num}")

                if str(imdb_id).startswith("tpb_ctl:"):
                    try:
                        import base64, json
                        raw_b64 = str(imdb_id).split("tpb_ctl:", 1)[1]
                        payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
                        if payload.get("extra", {}).get("type"):
                            item_type = payload["extra"]["type"]
                        p_val = payload.get("poster")
                        if p_val:
                            if not poster: poster = p_val
                            tt_m = re.search(r'\b(tt\d{7,8})\b', p_val)
                            if tt_m and tt_m.group(1) not in alias_ids:
                                alias_ids.append(tt_m.group(1))
                    except Exception:
                        pass
                elif poster:
                    tt_m = re.search(r'\b(tt\d{7,8})\b', poster)
                    if tt_m and tt_m.group(1) not in alias_ids:
                        alias_ids.append(tt_m.group(1))

                item_genres = m.get("genres") or m.get("genre_ids") or (m.get("genre") if isinstance(m.get("genre"), list) else ([m.get("genre")] if m.get("genre") else []))
                item_cat_name = m.get("catalog_name") or found_catalog_name
                item_addon_name = m.get("addon_name") or found_addon_name

                item_desc = m.get("description") or m.get("overview") or ""
                item_rating = str(m.get("imdbRating") or m.get("rating") or m.get("vote_average") or "")
                item_runtime = str(m.get("runtime") or "")
                item_bg = m.get("background") or m.get("backdrop") or ""
                item_cast = list(m.get("cast") or [])
                item_videos = m.get("videos") or []
                item_trailer = extract_trailer_id(m)

                item_dict = {
                    "id": imdb_id,
                    "alias_ids": alias_ids,
                    "title": title,
                    "year": year,
                    "medium_cover_image": poster,
                    "poster": poster,
                    "type": item_type,
                    "genres": item_genres,
                    "addon_name": item_addon_name,
                    "catalog_name": item_cat_name,
                    "catalog_id": catalog_id,
                    "manifest_url": catalog_url
                }
                if item_desc:
                    item_dict["description"] = item_desc
                    item_dict["overview"] = item_desc
                if item_rating:
                    item_dict["imdbRating"] = item_rating
                if item_runtime:
                    item_dict["runtime"] = item_runtime
                if item_bg:
                    item_dict["background"] = item_bg
                if item_cast:
                    item_dict["cast"] = item_cast
                if item_videos:
                    item_dict["videos"] = item_videos
                if item_trailer:
                    item_dict["trailer"] = item_trailer
                if imdb_id:
                    database.save_cached_metadata(imdb_id, item_type, item_dict)

                movies.append(item_dict)
            hydrate_missing_catalog_items(movies, media_type=media_type)
            if genre and genre != "All" and str(catalog_id) not in ("year", "years", "acc85513", "tmdb.year"):
                movies = filter_items_by_genre(movies, genre, media_type=media_type)
            if database.is_adult_content_hidden():
                movies = [m for m in movies if not is_adult_item(m)]
            if movies and page_limit and page_limit > 0:
                if not server_supports_skip:
                    movies = movies[skip : skip + page_limit]
                elif len(movies) > page_limit:
                    movies = movies[:page_limit]
            return movies
        return []

    return []

# --- Polite Background Metadata Hydration Queue ---
_HYDRATION_QUEUE = queue.Queue(maxsize=10000)
_HYDRATION_BACKFILL_QUEUE = queue.Queue(maxsize=10000)
_HYDRATION_SEEN = set()
_HYDRATION_LOCK = threading.Lock()
_HYDRATION_THREAD = None
_HYDRATION_BOOTSTRAP_DONE = False


def _promote_metadata_backfill(key):
    """Move a queued catch-up lookup ahead of background work when a view needs it."""
    with _HYDRATION_BACKFILL_QUEUE.mutex:
        for index, job in enumerate(_HYDRATION_BACKFILL_QUEUE.queue):
            if (str(job[0]), str(job[1])) != key:
                continue
            del _HYDRATION_BACKFILL_QUEUE.queue[index]
            _HYDRATION_BACKFILL_QUEUE.unfinished_tasks -= 1
            if _HYDRATION_BACKFILL_QUEUE.unfinished_tasks == 0:
                _HYDRATION_BACKFILL_QUEUE.all_tasks_done.notify_all()
            promoted_job = (*job[:4], _HYDRATION_QUEUE)
            try:
                _HYDRATION_QUEUE.put_nowait(promoted_job)
            except queue.Full:
                _HYDRATION_BACKFILL_QUEUE.queue.append(job)
                _HYDRATION_BACKFILL_QUEUE.unfinished_tasks += 1
                _HYDRATION_BACKFILL_QUEUE.not_empty.notify()
                return False
            return True
    return False

def queue_metadata_hydration(item_id, media_type="movie", item_dict=None, force_refresh=False):
    """Queue an item for polite, rate-limited background metadata hydration from Cinemeta."""
    if not database.METADATA_HYDRATION_ENABLED or not is_imdb_id(item_id):
        return False
    global _HYDRATION_THREAD, _HYDRATION_BOOTSTRAP_DONE
    with _HYDRATION_LOCK:
        bootstrap = not _HYDRATION_BOOTSTRAP_DONE
        _HYDRATION_BOOTSTRAP_DONE = True
    if bootstrap and database.METADATA_HYDRATION_ENABLED:
        try:
            for stale_id, stale_type in database.get_metadata_needing_hydration(limit=10000, min_age_days=0):
                live_item = item_dict if str(stale_id) == str(item_id) else None
                queue_metadata_hydration(stale_id, stale_type, item_dict=live_item, force_refresh=True)
        except Exception:
            logging.debug("Could not enqueue startup metadata catch-up", exc_info=True)
    iid = str(item_id).strip()
    m_type = str(media_type or "movie").strip().lower()
    key = (iid, m_type)
    backfill = bool(force_refresh and item_dict is None)
    target_queue = _HYDRATION_BACKFILL_QUEUE if backfill else _HYDRATION_QUEUE
    with _HYDRATION_LOCK:
        if key in _HYDRATION_SEEN:
            if not backfill:
                _promote_metadata_backfill(key)
            return False
        _HYDRATION_SEEN.add(key)
        if target_queue.full():
            try:
                dropped = target_queue.get_nowait()
                dropped_id, dropped_type = dropped[0], dropped[1]
                _HYDRATION_SEEN.discard((str(dropped_id), str(dropped_type)))
                target_queue.task_done()
            except Exception:
                pass
        target_queue.put((iid, m_type, item_dict, bool(force_refresh), target_queue))
        if _HYDRATION_THREAD is None or not _HYDRATION_THREAD.is_alive():
            _HYDRATION_THREAD = threading.Thread(target=_run_metadata_hydration_worker, daemon=True, name="MetadataHydrator")
            _HYDRATION_THREAD.start()
    return True

def _run_metadata_hydration_worker():
    """Background daemon worker that hydrates metadata politely at <=2.5 req/sec."""
    while True:
        try:
            try:
                hydration_job = _HYDRATION_QUEUE.get_nowait()
                job_queue = _HYDRATION_QUEUE
            except queue.Empty:
                job_queue = _HYDRATION_BACKFILL_QUEUE
                hydration_job = job_queue.get(timeout=30)
            if len(hydration_job) == 3:
                item_id, m_type, item_dict = hydration_job
                force_refresh = False
            else:
                item_id, m_type, item_dict, force_refresh = hydration_job[:4]
                job_queue = hydration_job[4] if len(hydration_job) > 4 else job_queue
        except (queue.Empty, Exception):
            break

        try:
            # 1. Fast check if already cached in SQLite (another thread or previous view populated it)
            cached = database.get_cached_metadata(item_id, m_type)
            networks_checked = float(cached.get("networks_checked_at") or 0) if cached else 0
            needs_network_retry = (
                bool(cached)
                and m_type in ("series", "anime", "tv", "tvshow")
                and not cached.get("networks")
                and time.time() - networks_checked > 7 * 24 * 3600
            )
            cached_cover = (cached.get("medium_cover_image") or cached.get("poster")) if cached else None
            cached_title = (cached.get("title") or cached.get("name")) if cached else None
            cached_complete = bool(cached and cached_title and cached.get("genres") and cached.get("year") and (cached.get("description") or cached.get("overview")) and cached_cover and cached.get("language"))
            metadata_checked = float(cached.get("metadata_checked_at") or 0) if cached else 0
            needs_metadata_retry = bool(cached) and not cached_complete and time.time() - metadata_checked > 7 * 24 * 3600
            if cached and not force_refresh and (cached_complete or not needs_metadata_retry) and not needs_network_retry:
                if item_dict is not None and isinstance(item_dict, dict):
                    if not item_dict.get("genres") and cached.get("genres"):
                        item_dict["genres"] = list(cached["genres"])
                    if not item_dict.get("year") and cached.get("year"):
                        item_dict["year"] = str(cached["year"])
                    desc = cached.get("description") or cached.get("overview")
                    if desc and not item_dict.get("description"):
                        item_dict["description"] = desc
                    if not item_dict.get("imdbRating") and cached.get("imdbRating"):
                        item_dict["imdbRating"] = str(cached["imdbRating"])
                    if not item_dict.get("runtime") and cached.get("runtime"):
                        item_dict["runtime"] = str(cached["runtime"])
                    if not item_dict.get("background") and cached.get("background"):
                        item_dict["background"] = cached["background"]
                    if not item_dict.get("cast") and cached.get("cast"):
                        item_dict["cast"] = list(cached["cast"])
                    for field in ("networks", "production_companies"):
                        if not item_dict.get(field) and cached.get(field):
                            item_dict[field] = list(cached[field])
                    if not item_dict.get("videos") and cached.get("videos"):
                        item_dict["videos"] = cached["videos"]
                    if not item_dict.get("certification") and cached.get("certification"):
                        item_dict["certification"] = cached["certification"]
                    if not item_dict.get("contentRating") and cached.get("contentRating"):
                        item_dict["contentRating"] = cached["contentRating"]
                    if cached.get("adult") or cached.get("isAdult"):
                        item_dict["adult"] = True
                    # Covers belong here too: this branch is what lets a card that
                    # arrived with no poster URL pick one up from a metadata row some
                    # other view already fetched, without a request.
                    cov = cached.get("medium_cover_image") or cached.get("poster")
                    if cov and not (item_dict.get("medium_cover_image") or item_dict.get("poster")):
                        item_dict["medium_cover_image"] = cov
                        item_dict["poster"] = cov
                    _notify_hydration_listeners(item_id, item_dict)
                continue

            # 2. Check provider cooldown to avoid hitting a rate-limited host
            if is_provider_in_cooldown("v3-cinemeta.strem.io") or is_provider_in_cooldown("cinemeta.strem.io"):
                time.sleep(5)
                continue

            # 3. Polite rate-limiting: 350ms delay between calls = ~2.8 requests/second max
            time.sleep(0.35)

            # 4. Fetch metadata from Cinemeta (keep forever)
            c_url = f"https://v3-cinemeta.strem.io/meta/{m_type}/{item_id}.json"
            refresh_age = 0 if force_refresh else 168
            meta_res = _get_cached_request(c_url, max_age_hours=refresh_age, timeout=3.0)
            if not meta_res or not isinstance(meta_res.get("meta"), dict):
                alt_url = f"https://cinemeta-live.strem.io/meta/{m_type}/{item_id}.json"
                meta_res = _get_cached_request(alt_url, max_age_hours=refresh_age, timeout=3.0)

            if meta_res and isinstance(meta_res.get("meta"), dict):
                meta_dict = meta_res["meta"]
                meta_dict["metadata_checked_at"] = time.time()
                title_str = meta_dict.get("name") or meta_dict.get("title") or item_id
                clean_year_val = database.extract_clean_year(meta_dict)
                if clean_year_val and not meta_dict.get("year"):
                    meta_dict["year"] = clean_year_val
                genres_list = meta_dict.get("genres") or []

                # Fallback to TMDB if Cinemeta has no genres or no language or no country
                if (
                    not genres_list
                    or not meta_dict.get("language")
                    or not meta_dict.get("country")
                    or not (meta_dict.get("networks") or meta_dict.get("production_companies"))
                    or (database.is_kids_safe_mode() and not meta_dict.get("certification"))
                    or needs_network_retry
                ):
                    try:
                        from . import tmdb_helper
                        tmdb_data = tmdb_helper.fetch_title_language_and_genres(item_id, media_type=m_type, title=title_str, force_refresh=force_refresh)
                        if tmdb_data:
                            if not genres_list and tmdb_data.get("genres"):
                                meta_dict["genres"] = tmdb_data["genres"]
                                genres_list = tmdb_data["genres"]
                            if tmdb_data.get("certification") and not meta_dict.get("certification"):
                                meta_dict["certification"] = tmdb_data["certification"]
                            if tmdb_data.get("adult"):
                                meta_dict["adult"] = True
                            if tmdb_data.get("language_name"):
                                lang_name = tmdb_data["language_name"]
                                if not meta_dict.get("language"):
                                    meta_dict["language"] = lang_name
                            if tmdb_data.get("country"):
                                if not meta_dict.get("country"):
                                    meta_dict["country"] = tmdb_data["country"]
                            if tmdb_data.get("countries"):
                                meta_dict["countries"] = tmdb_data["countries"]
                            if tmdb_data.get("production_companies"):
                                meta_dict["production_companies"] = tmdb_data["production_companies"]
                            if tmdb_data.get("networks"):
                                meta_dict["networks"] = tmdb_data["networks"]
                            if tmdb_data is not None:
                                meta_dict["networks_checked_at"] = time.time()
                            if not clean_year_val and tmdb_data.get("release_date"):
                                clean_year_val = database.extract_clean_year(tmdb_data["release_date"])
                                if clean_year_val:
                                    meta_dict["year"] = clean_year_val
                    except Exception:
                        pass

                clean_tr = extract_trailer_id(meta_dict)
                if clean_tr:
                    meta_dict["trailer"] = clean_tr

                # Save into SQLite metadata_cache and item_genres
                database.save_cached_metadata(item_id, m_type, meta_dict)
                orig_id = item_dict.get("id") if item_dict else None
                if orig_id and str(orig_id) != str(item_id):
                    database.save_cached_metadata(orig_id, m_type, meta_dict)

                # In-memory hydration of live card
                if item_dict is not None and isinstance(item_dict, dict):
                    if genres_list:
                        if not item_dict.get("genres"):
                            item_dict["genres"] = list(genres_list)
                        else:
                            for g in genres_list:
                                if g not in item_dict["genres"]:
                                    item_dict["genres"].append(g)
                    if meta_dict.get("language"):
                        item_dict["language"] = meta_dict["language"]
                    if meta_dict.get("country") and not item_dict.get("country"):
                        item_dict["country"] = meta_dict["country"]
                    if meta_dict.get("certification"):
                        item_dict["certification"] = meta_dict["certification"]
                    if meta_dict.get("adult"):
                        item_dict["adult"] = True
                    clean_yr = clean_year_val or meta_dict.get("year")
                    if clean_yr and not item_dict.get("year"):
                        item_dict["year"] = str(clean_yr)
                    if meta_dict.get("name") and (not item_dict.get("title") or item_dict.get("title") == "Unknown"):
                        item_dict["title"] = meta_dict["name"]
                    if meta_dict.get("poster") and not item_dict.get("medium_cover_image"):
                        item_dict["medium_cover_image"] = meta_dict["poster"]
                        item_dict["poster"] = meta_dict["poster"]
                    desc = meta_dict.get("description") or meta_dict.get("overview")
                    if desc and not item_dict.get("description"):
                        item_dict["description"] = desc
                    if not item_dict.get("imdbRating") and meta_dict.get("imdbRating"):
                        item_dict["imdbRating"] = str(meta_dict["imdbRating"])
                    if not item_dict.get("runtime") and meta_dict.get("runtime"):
                        item_dict["runtime"] = str(meta_dict["runtime"])
                    if not item_dict.get("background") and meta_dict.get("background"):
                        item_dict["background"] = meta_dict["background"]
                    if not item_dict.get("cast") and meta_dict.get("cast"):
                        item_dict["cast"] = list(meta_dict["cast"])
                    for field in ("networks", "production_companies"):
                        if not item_dict.get(field) and meta_dict.get(field):
                            item_dict[field] = list(meta_dict[field])
                    if not item_dict.get("videos") and meta_dict.get("videos"):
                        item_dict["videos"] = meta_dict["videos"]
                    if clean_tr and not item_dict.get("trailer"):
                        item_dict["trailer"] = clean_tr
                    elif not item_dict.get("trailer") and meta_dict.get("trailer"):
                        item_dict["trailer"] = meta_dict["trailer"]

                    _notify_hydration_listeners(item_id, item_dict)
        except Exception as e:
            logging.debug(f"Metadata hydration error for {item_id}: {e}")
        finally:
            # Do not permanently suppress an item after a transient failure or
            # a provider response that was still incomplete. A later catalog
            # visit can retry it; successful results short-circuit from SQLite.
            with _HYDRATION_LOCK:
                _HYDRATION_SEEN.discard((str(item_id), str(m_type)))
            _notify_hydration_listeners(item_id, item_dict if isinstance(item_dict, dict) else {})
            try:
                job_queue.task_done()
            except Exception:
                pass

def hydrate_missing_catalog_items(items, media_type="movie"):
    """Batch-hydrates catalog items from local metadata_cache only; background Cinemeta crawling has been removed."""
    if not items or not isinstance(items, list):
        return False

    updated = False
    try:
        fast_count = database.hydrate_items_from_metadata(items, media_type=media_type)
        if fast_count > 0:
            updated = True
    except Exception:
        pass

    for m in items:
        if not isinstance(m, dict):
            continue
        m_id = m.get("id") or m.get("imdb_id")
        if not m_id:
            continue
        m_type = m.get("type") or media_type

        clean_yr = database.extract_clean_year(m)
        if clean_yr and not m.get("year"):
            m["year"] = clean_yr
        if not m.get("title") and m.get("name"):
            m["title"] = m["name"]

        candidates = [str(m_id)]
        if m.get("imdb_id") and str(m["imdb_id"]) not in candidates:
            candidates.append(str(m["imdb_id"]))
        for aid in (m.get("alias_ids") or []):
            if str(aid) not in candidates:
                candidates.append(str(aid))

        c_meta = None
        for cid in candidates:
            c_meta = database.get_cached_metadata(cid, m_type)
            if c_meta and isinstance(c_meta, dict):
                break

        if c_meta and isinstance(c_meta, dict):
            if (not m.get("title") or m.get("title") == "Unknown") and (c_meta.get("title") or c_meta.get("name")):
                m["title"] = c_meta.get("title") or c_meta.get("name")
                updated = True
            if not m.get("medium_cover_image") and not m.get("poster"):
                cov = c_meta.get("medium_cover_image") or c_meta.get("poster")
                if cov:
                    m["medium_cover_image"] = cov
                    m["poster"] = cov
                    updated = True
            if not m.get("genres") and c_meta.get("genres"):
                m["genres"] = list(c_meta["genres"])
                updated = True
            if not m.get("year"):
                c_yr = database.extract_clean_year(c_meta)
                if c_yr:
                    m["year"] = str(c_yr)
                    updated = True
            if not m.get("description") and (c_meta.get("description") or c_meta.get("overview")):
                m["description"] = c_meta.get("description") or c_meta.get("overview")
                updated = True
            if not m.get("certification") and c_meta.get("certification"):
                m["certification"] = c_meta["certification"]
                updated = True
            if not m.get("country") and c_meta.get("country"):
                m["country"] = c_meta["country"]
                updated = True
            if c_meta.get("adult") or c_meta.get("isAdult"):
                m["adult"] = True
                updated = True

    if database.is_adult_content_hidden():
        items[:] = [m for m in items if not (is_adult_item(m) or is_content_filtered(m))]

    return updated


def _save_and_return_meta(res, imdb_id, media_type="movie", title=None, poster=None, expected_year=None):
    if not res or not isinstance(res, dict):
        return res

    is_tmdb_metadata = str(res.get("metadata_source", "")).lower() == "tmdb"

    # Preserve existing valid poster from parameter or database cache before replacing with addon poster
    existing = database.get_cached_metadata(imdb_id)
    res_poster = res.get("medium_cover_image") or res.get("poster")
    if res_poster and database.is_canonical_image_url(res_poster):
        existing_poster = res_poster
    elif poster and not database.is_scraper_image_url(poster):
        existing_poster = poster
    elif res_poster and not database.is_scraper_image_url(res_poster):
        existing_poster = res_poster
    elif existing and not is_tmdb_metadata and existing.get("medium_cover_image") and not database.is_scraper_image_url(existing.get("medium_cover_image")):
        existing_poster = existing.get("medium_cover_image")
    elif poster:
        existing_poster = poster
    else:
        existing_poster = res_poster

    if existing_poster:
        res["medium_cover_image"] = existing_poster
        res["poster"] = existing_poster
    else:
        current_poster = res.get("medium_cover_image", "")
        if not current_poster and not is_tmdb_metadata and not (str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://")):
            effective_title = title or res.get("title") or res.get("name")
            # Run fallback poster fetchers in parallel with short timeout
            def _fetch_tmdb_poster():
                try:
                    from .tmdb_helper import resolve_tmdb_ref, get_tmdb_api_key
                    t_id, c_type = resolve_tmdb_ref(imdb_id, media_type=media_type, title=effective_title,
                                                    year=expected_year or res.get("year") or None)
                    if t_id:
                        api_key = get_tmdb_api_key()
                        if api_key:
                            url = f"https://api.themoviedb.org/3/{c_type}/{t_id}?api_key={api_key}"
                            t_data = _get_cached_request(url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.5)
                            if t_data and t_data.get("poster_path"):
                                p_url = f"https://image.tmdb.org/t/p/w500{t_data['poster_path']}"
                                b_url = f"https://image.tmdb.org/t/p/w1280{t_data['backdrop_path']}" if t_data.get("backdrop_path") else None
                                return p_url, b_url
                        tmdb_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{c_type}/tmdb:{t_id}.json"
                        tmdb_data = _get_cached_request(tmdb_url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.5)
                        if tmdb_data and "meta" in tmdb_data and tmdb_data["meta"].get("poster"):
                            return tmdb_data["meta"]["poster"], tmdb_data["meta"].get("background")
                except Exception:
                    pass
                return None, None

            def _fetch_imdb_poster():
                if not effective_title:
                    return None, None
                try:
                    from .tmdb_helper import normalize_title_variants, is_similar_title
                    variants = normalize_title_variants(effective_title)
                    for v in variants:
                        clean_title = re.sub(r'[^a-zA-Z0-9]', '_', v).lower()
                        clean_title = re.sub(r'_+', '_', clean_title).strip('_')
                        if not clean_title:
                            continue
                        first_char = clean_title[0]
                        imdb_url = f"https://v3.sg.media-imdb.com/suggestion/{first_char}/{urllib.parse.quote(clean_title)}.json"
                        req = urllib.request.Request(imdb_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'})
                        with urllib.request.urlopen(req, timeout=2.5, context=_SSL_CONTEXT) as response:
                            data = json.loads(response.read().decode('utf-8', errors='ignore'))
                            if data and "d" in data:
                                for item in data["d"]:
                                    if "i" in item and "imageUrl" in item["i"]:
                                        m_name = item.get("l", "")
                                        if is_similar_title(v, m_name):
                                            p_url = item["i"]["imageUrl"]
                                            p_url = re.sub(r'\._V1_.*?\.(jpg|png)', r'._V1_UX400_.jpg', p_url)
                                            return p_url, p_url
                except urllib.error.HTTPError as e:
                    try:
                        e.close()
                    except Exception:
                        pass
                except Exception:
                    pass
                return None, None

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                f_tmdb = executor.submit(_fetch_tmdb_poster)
                f_imdb = executor.submit(_fetch_imdb_poster)
                for f in [f_tmdb, f_imdb]:
                    try:
                        p, b = f.result(timeout=2.5)
                        if p and not res.get("medium_cover_image"):
                            res["medium_cover_image"] = p
                            if b and not res.get("background"):
                                res["background"] = b
                            break
                    except Exception:
                        pass

    if not res.get("trailer"):
        res_tr = extract_trailer_id(res) or (extract_trailer_id(existing) if existing and not is_tmdb_metadata else None)
        if res_tr:
            res["trailer"] = res_tr

    if not res.get("trailer") and not is_tmdb_metadata and not (str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://")):
        try:
            c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
            cm_url = f"https://v3-cinemeta.strem.io/meta/{c_type}/{urllib.parse.quote(str(imdb_id), safe=':')}.json"
            cm_data = _get_cached_request(cm_url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.5)
            if cm_data and isinstance(cm_data.get("meta"), dict):
                tr_id = extract_trailer_id(cm_data["meta"])
                if tr_id:
                    res["trailer"] = tr_id
        except Exception:
            pass

    if existing and existing.get("background") and not res.get("background") and not is_tmdb_metadata:
        res["background"] = existing["background"]

    # For series/anime/tv: if no videos were returned by any source, synthesize a fallback S1:E1
    if res.get("type") in ["series", "anime", "tv"] and not res.get("videos"):
        ep_title = res.get("title") or title or "Episode 1"
        res["videos"] = [{
            "id": f"{imdb_id}:1:1",
            "season": 1,
            "episode": 1,
            "number": 1,
            "title": ep_title,
            "name": ep_title,
            "overview": res.get("description") if res.get("description") not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD") else "",
            "thumbnail": res.get("medium_cover_image") or ""
        }]

    desc = str(res.get("description", "")).strip()
    if not is_tmdb_metadata and (not desc or desc in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD") or not res.get("background") or not res.get("runtime")):
        try:
            tmdb_extra = fetch_tmdb_standalone_metadata(imdb_id, media_type=media_type, title=title, poster=poster, year=expected_year)
            if tmdb_extra:
                res = merge_metadata(res, tmdb_extra)
        except Exception:
            pass

    if not is_tmdb_metadata and not (str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://")):
        res = enrich_metadata_with_language_and_genres(res, imdb_id, media_type, title)

    if is_valid_meta(res):
        database.save_cached_metadata(imdb_id, media_type, res)
        if res.get("id") and res.get("id") != imdb_id:
            target_id = str(res.get("id"))
            clean_res = dict(res)
            curr_p = clean_res.get("medium_cover_image") or clean_res.get("poster")
            if target_id.startswith("tt") and database.is_scraper_image_url(curr_p):
                clean_p = f"https://images.metahub.space/poster/medium/{target_id}/img"
                clean_res["medium_cover_image"] = clean_p
                clean_res["poster"] = clean_p
            elif target_id.startswith("tmdb:") and database.is_scraper_image_url(curr_p):
                clean_res.pop("medium_cover_image", None)
                clean_res.pop("poster", None)
            database.save_cached_metadata(target_id, media_type, clean_res)

    if database.is_adult_content_hidden() and is_adult_item(res):
        print(f"[SAFE SEARCH] Filtered content blocked: {res.get('title')}")
        return None

    return res


# Id schemes many addons share: an addon listing one of these does not own
# the title behind it.
_SHARED_ID_PREFIXES = ("tt", "imdb", "tmdb", "tvdb", "kitsu", "mal", "anilist", "anidb", "tvmaze", "trakt")


def addon_owns_item_id(addon, item_id):
    """True when `item_id` uses an id prefix only this addon issues (e.g.
    CNCVerse's "cnc:"). Its streams for that id are the opened card's own,
    whatever the host calls the files."""
    if not isinstance(addon, dict) or not isinstance(item_id, str):
        return False
    for prefix in addon.get("idPrefixes") or []:
        if not isinstance(prefix, str) or len(prefix) < 3:
            continue
        if prefix.rstrip(":").casefold() in _SHARED_ID_PREFIXES:
            continue
        if item_id.startswith(prefix):
            return True
    return False


def route_owner_own_id(route_id, season=None, episode=None):
    """The id to ask the addon that owns `route_id` with: the card id itself,
    or for an episode the matching id from the addon's own episode list
    (CNCVerse: "cnc:<base64 of '...|1|1'>"). None when there is none."""
    if not isinstance(route_id, str) or not route_id:
        return None
    if season is None or episode is None:
        return route_id
    meta = _route_owner_series_meta(route_id, "series") or {}
    for video in meta.get("videos") or []:
        try:
            if int(video.get("season")) == int(season) and int(video.get("episode") or video.get("number")) == int(episode):
                return video.get("id") or None
        except (TypeError, ValueError):
            continue
    return None


def _has_numbered_episodes(meta):
    """True when an addon meta lists episodes with season and episode numbers."""
    for video in (meta or {}).get("videos") or []:
        if not isinstance(video, dict):
            continue
        try:
            int(video.get("season"))
            int(video.get("episode") or video.get("number"))
        except (TypeError, ValueError):
            continue
        return True
    return False


def _title_match_key(name, media_type="movie"):
    """Comparable form of a catalog name: cleaned ("Roktofolok [Hindi]" ->
    "Roktofolok"), case and punctuation dropped."""
    cleaned = clean_media_title(str(name or ""), media_type)[0] or str(name or "")
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", cleaned).casefold())


def tmdb_alternative_titles(tmdb_id, media_type="movie", limit=3):
    """Other names TMDb lists for a title ("Roktofolok": "Bloodlines", "Shraap")."""
    tmdb_id = str(tmdb_id or "").replace("tmdb:", "").split(":", 1)[0]
    if not tmdb_id.isdigit():
        return []
    kind = "tv" if media_type in ("series", "anime", "tv") else "movie"
    try:
        data = tmdb_helper._get_cached_request(
            f"https://api.themoviedb.org/3/{kind}/{tmdb_id}/alternative_titles"
            f"?api_key={tmdb_helper.get_tmdb_api_key()}") or {}
    except Exception:
        return []
    names = []
    for entry in data.get("results") or data.get("titles") or []:
        name = str((entry or {}).get("title") or "").strip()
        if name and name not in names:
            names.append(name)
    return names[:limit]


def find_addon_title_ids(addon, title, media_type="movie", year=None, season=None, episode=None,
                         limit=2, is_cancelled=None, alt_titles=None):
    """Ids `addon` lists `title` under, found by searching its own catalogs.

    Addons such as CNCVerse answer only for their own ids ("cnc:..."): asked
    for the TMDb id of "Roktofolok" they return nothing, though their
    MovieBoxIN catalog has "Roktofolok [Hindi]" with streams. Entries must
    match the cleaned title exactly; a year in the entry's meta must be within
    one of `year`. For an episode, the entry's own episode id is used; an
    entry that lists no episodes serves its first one (CNCVerse's MovieBoxIN
    "Roktofolok" plays S1E1 and has nothing for a built S1E2 id), so it is
    used for S1E1 only.

    `alt_titles` (TMDb's other names: Netflix lists "Roktofolok" as
    "Bloodlines") are searched too, but a match on one is kept only when the
    entry's meta states a year matching `year`: those names are often shared.
    """
    m_url = str(addon.get("manifest_url") or "")
    want = _title_match_key(title, "series")
    if not want or not m_url or m_url.startswith("builtin:"):
        return []
    cancelled = is_cancelled or (lambda: False)
    is_episode = season is not None and episode is not None
    req_type = "series" if is_episode or media_type in ("series", "anime") else "movie"
    query = clean_media_title(str(title), req_type)[0] or str(title)
    # name key -> search query; the title itself first.
    wanted = {want: query}
    for alt in alt_titles or []:
        key = _title_match_key(alt, "series")
        if key and key not in wanted:
            wanted[key] = clean_media_title(str(alt), req_type)[0] or str(alt)

    catalogs = []
    for c_type in dict.fromkeys((req_type, "other")):
        for cat_id in _get_search_catalogs_for_addon(addon, c_type, cache_only=False):
            catalogs.append((c_type, cat_id))
    if not catalogs:
        return []
    searches = [(c_type, cat_id, q) for q in wanted.values() for c_type, cat_id in catalogs]

    def _search(entry):
        c_type, cat_id, q = entry
        if cancelled():
            return []
        try:
            return fetch_items(media_type=c_type, query=q, catalog_id=cat_id,
                               target_manifest_url=m_url, target_catalog_id=cat_id,
                               page=1, limit=25, title_only=True, timeout=6,
                               is_cancelled=cancelled) or []
        except Exception as e:
            print(f"[STREAM DEBUG] title search failed addon={addon.get('name')!r} catalog={cat_id!r}: {e}")
            return []

    candidates = []
    seen = set()
    # Catalog requests go through the catalog window (3 per host), so a
    # matching pool keeps this from queueing them one by one.
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for items in pool.map(_search, searches):
            for item in items:
                item_id = str(item.get("id") or "")
                if not item_id or item_id in seen:
                    continue
                name = item.get("name") or item.get("title")
                keys = {_title_match_key(name, req_type), _title_match_key(name, "series")}
                if want in keys:
                    seen.add(item_id)
                    candidates.append((item_id, False))
                elif keys & set(wanted):
                    seen.add(item_id)
                    candidates.append((item_id, True))
    # Entries named exactly like the title before those found by another name.
    candidates.sort(key=lambda c: c[1])

    want_year = str(year or "")[:4]
    found = []
    for item_id, by_alt_title in candidates:
        if cancelled() or len(found) >= limit:
            break
        meta = _route_owner_addon_meta(item_id, req_type) or {}
        meta_year = re.search(r"(?:18|19|20)\d{2}", str(meta.get("year") or meta.get("releaseInfo") or ""))
        if by_alt_title and not (want_year.isdigit() and meta_year):
            print(f"[STREAM DEBUG] title search skipped id={item_id[:60]!r}: other name without a year to confirm")
            continue
        if want_year.isdigit() and meta_year and abs(int(meta_year.group(0)) - int(want_year)) > 1:
            print(f"[STREAM DEBUG] title search skipped id={item_id[:60]!r}: year {meta_year.group(0)} != {want_year}")
            continue
        if not is_episode:
            found.append(item_id)
            continue
        own = route_owner_own_id(item_id, season, episode)
        if own:
            found.append(own)
        elif not meta.get("videos") and str(season) == "1" and str(episode) == "1":
            found.append(item_id)
    print(f"[STREAM DEBUG] title search addon={addon.get('name')!r} title={query!r} "
          f"catalogs={len(searches)} matches={len(candidates)} ids={[i[:48] for i in found]}")
    return found


def _route_owner_addon_meta(route_id, media_type="movie"):
    """Metadata for `route_id` from the installed addon that declares its id
    prefix (e.g. CNCVerse's "cnc:"), or None.

    Ids with a colon are handled as scraper-plugin routes, which only know the
    catalog card's name. A Stremio addon behind such an id has its own meta
    with the year, so same-named films ("My Lucky Star": 2003, 2007, 2023,
    2024) are not all matched to whichever one TMDb lists first.
    """
    from . import database
    rid = str(route_id or "")
    if rid.startswith("cloudstream."):
        # A CloudStream provider's own card: its page gives name, year,
        # plot and the episode list.
        from . import cloudstream
        return cloudstream.route_meta(rid)
    for addon in database.get_addons():
        if not addon.get("enabled", True):
            continue
        if not addon_owns_item_id(addon, rid):
            continue
        if not has_meta_resource(addon, item_id=rid):
            continue
        m_url = addon.get("manifest_url", "")
        if not m_url or m_url.startswith("builtin:"):
            continue
        base_url = m_url.rsplit("manifest.json", 1)[0] if "manifest.json" in m_url else m_url
        if not base_url.endswith("/"):
            base_url += "/"
        types = [media_type] + [t for t in (addon.get("types") or []) if t != media_type]
        for m_type in types[:4]:
            meta_url = f"{base_url}meta/{m_type}/{urllib.parse.quote(rid, safe=':')}.json"
            try:
                data = _get_cached_request(meta_url, max_age_hours=METADATA_CACHE_HOURS, timeout=4.0)
            except Exception:
                data = None
            meta = (data or {}).get("meta") if isinstance(data, dict) else None
            if isinstance(meta, dict) and meta.get("name"):
                return meta
    return None


def _video_season(video):
    try:
        return int((video or {}).get("season"))
    except (TypeError, ValueError, AttributeError):
        return None


_SIBLING_SEASONS_CACHE = {}
_SIBLING_SEASONS_LOCK = threading.Lock()


def _route_owner_series_meta(route_id, media_type="series", catalog_id=None):
    """The owning addon's meta for `route_id`, with seasons it lacks filled
    in from the addon's other entries for the same title.

    Sites post a show in parts and the addon lists each post as an entry:
    VegaMovies has "Maxton Hall (Season 2 - 3)" and a separate "Season 1"
    post, so the first entry's episode list starts at S2. Entries whose own
    meta has the same name are searched for in the addon's catalogs (the
    card's catalog only, when known) and their episodes added for the missing
    seasons; each keeps its own id, so its streams come from that entry.
    """
    meta = _route_owner_addon_meta(route_id, media_type)
    if not _has_numbered_episodes(meta):
        return meta
    seasons = {s for s in (_video_season(v) for v in meta.get("videos") or []) if s is not None and s > 0}
    if not seasons or not set(range(1, max(seasons) + 1)) - seasons:
        return meta
    rid = str(route_id)
    with _SIBLING_SEASONS_LOCK:
        cached = _SIBLING_SEASONS_CACHE.get(rid)
    if cached is not None and time.time() - cached[0] < 3600:
        return cached[1]

    from . import database
    addon = next((a for a in database.get_addons()
                  if a.get("enabled", True) and addon_owns_item_id(a, rid)), None)
    m_url = str((addon or {}).get("manifest_url") or "")
    name = str(meta.get("name") or "")
    want = _title_match_key(name, "series")
    merged = meta
    failed = []
    if addon and want and m_url and not m_url.startswith("builtin:"):
        query = clean_media_title(name, "series")[0] or name
        # The part before a subtitle ("Maxton Hall" of "Maxton Hall: The
        # World Between Us"): entries are often named by it alone.
        short = re.split(r"\s*[:–—]\s*|\s+-\s+", query, maxsplit=1)[0].strip()
        short_key = _title_match_key(short, "series") or want
        queries = list(dict.fromkeys(q for q in (query, short) if q))
        catalogs = []
        for c_type in dict.fromkeys(("series", "other")):
            for cat_id in _get_search_catalogs_for_addon(addon, c_type, cache_only=False):
                if not catalog_id or cat_id == catalog_id:
                    catalogs.append((c_type, cat_id))
        if not catalog_id:
            queries = queries[:1]  # every catalog: one search each is enough
        searches = [(c_type, cat_id, q) for q in queries for c_type, cat_id in catalogs]

        def _search(entry):
            c_type, cat_id, q = entry
            try:
                return fetch_items(media_type=c_type, query=q, catalog_id=cat_id,
                                   target_manifest_url=m_url, target_catalog_id=cat_id,
                                   page=1, limit=25, title_only=True, timeout=6) or []
            except Exception as e:
                print(f"[METADATA] sibling search failed catalog={cat_id!r}: {e}")
                failed.append(cat_id)
                return []

        candidates = []
        if searches:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                for items in pool.map(_search, searches):
                    for item in items:
                        item_id = str(item.get("id") or "")
                        label = re.sub(r"[\W_]+", "", unicodedata.normalize(
                            "NFKC", str(item.get("name") or item.get("title") or "")).casefold())
                        if item_id and item_id != rid and item_id not in candidates \
                                and addon_owns_item_id(addon, item_id) and short_key in label:
                            candidates.append(item_id)
        have = set(seasons)
        extra = []
        for item_id in candidates[:6]:
            other = _route_owner_addon_meta(item_id, media_type)
            if other is None:
                failed.append(item_id)
                continue
            if _title_match_key(other.get("name"), "series") != want:
                continue
            added = [v for v in other.get("videos") or []
                     if isinstance(v, dict) and v.get("id") and _video_season(v) is not None
                     and _video_season(v) not in have]
            if added:
                extra.extend(added)
                have |= {_video_season(v) for v in added}
                print(f"[METADATA] seasons {sorted({_video_season(v) for v in added})} "
                      f"from sibling entry {item_id[:48]!r}")
        if extra:
            merged = dict(meta)
            merged["videos"] = sorted(
                [*(meta.get("videos") or []), *extra],
                key=lambda v: (_video_season(v) or 0, int(v.get("episode") or v.get("number") or 0)
                               if str(v.get("episode") or v.get("number") or "0").isdigit() else 0))
    if merged is not meta or not failed:
        # A failed request (rate limit) is not "no other entries": retried.
        with _SIBLING_SEASONS_LOCK:
            _SIBLING_SEASONS_CACHE[rid] = (time.time(), merged)
    return merged


def _verified_route_imdb(route_id, title=None, media_type="movie"):
    """The IMDb id a custom plugin card's post page links to, when TMDB's
    title for it agrees with the card's: a reused post (the saved link now
    holds another title) must not relabel the card. None otherwise."""
    from . import custom_plugins
    try:
        tt = custom_plugins.route_page_imdb_id(route_id)
    except Exception:
        tt = None
    if not tt:
        return None
    want = clean_media_title(title or "", media_type)[0] if title else ""
    if not want:
        return tt
    try:
        tmdb_id, kind = tmdb_helper.resolve_tmdb_ref(tt, media_type)
        api_key = tmdb_helper.get_tmdb_api_key()
        data = _get_cached_request(f"https://api.themoviedb.org/3/{kind}/{tmdb_id}?api_key={api_key}",
                                   max_age_hours=METADATA_CACHE_HOURS, timeout=5.0) if tmdb_id and api_key else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        return tt  # TMDB does not know it yet: the page's own link stands
    names = [data.get(k) for k in ("title", "name", "original_title", "original_name") if data.get(k)]

    def key(value):
        return " ".join(re.findall(r"[^\W_]+", str(value or "").casefold()))

    if any(key(n) == key(want) or tmdb_helper.is_similar_title(want, n) for n in names):
        return tt
    print(f"[METADATA] route page links {tt} ({names[:1]}), not {want!r}: ignored")
    return None


def fetch_movie_details(imdb_id, media_type="movie", title=None, use_cache=True, poster=None, prefer_tmdb=False, expected_year=None):
    if isinstance(imdb_id, list):
        if not imdb_id: return {}
        col_id = next((i for i in imdb_id if str(i).startswith('ctmdb.')), None)
        if col_id:
            primary_id = col_id
        elif prefer_tmdb:
            primary_id = next((i for i in imdb_id if str(i).startswith("tmdb:")), None)
            if not primary_id:
                primary_id = next((i for i in imdb_id if str(i).startswith('tt')), imdb_id[0])
        else:
            primary_id = next((i for i in imdb_id if str(i).startswith('tt')), imdb_id[0])
        return fetch_movie_details(primary_id, media_type, title, use_cache, poster, prefer_tmdb, expected_year)


    # Custom plugin route IDs (e.g. "vegamovies:https://...", "moviesdrive:https://...", "custom.scraper:...")
    str_custom_id = str(imdb_id or "").strip()
    is_custom_plugin_item = is_custom_plugin_route_id(str_custom_id)
    if is_custom_plugin_item:
        route_id = str_custom_id
        raw_catalog_title = str(title or "").strip()
        if not raw_catalog_title and ":" in route_id:
            slug = route_id.split(":", 1)[1].rstrip("/").split("/")[-1]
            raw_catalog_title = slug.replace("-", " ").replace("_", " ").title()

        if media_type not in ("series", "anime", "tv") and re.search(
            r"\b(season\s*\d+|series|s\d{1,2}(?:e\d{1,2})?|episodes?|ep\s*\d+)\b",
            f"{raw_catalog_title} {route_id}",
            re.IGNORECASE,
        ):
            media_type = "series"

        clean_name, extracted_year = clean_media_title(raw_catalog_title, media_type)
        # The addon that issued this id (CNCVerse "cnc:") knows the title's
        # year and episodes. Its year beats one in the release name, which is
        # often the dub's ("Lovely Runner (2025) ... Hindi" is the 2024 show):
        # with 2025 TMDb had no match and the series fell back to one episode.
        owner_meta = _route_owner_addon_meta(route_id, media_type)
        if media_type not in ("series", "anime", "tv") and _has_numbered_episodes(owner_meta):
            # CNCVerse types its series "other": its episode list says what
            # the title is. Typed as a film, the page showed no episodes.
            media_type = "series"
            clean_name, extracted_year = clean_media_title(raw_catalog_title, media_type)
        if media_type in ("series", "anime", "tv") and _has_numbered_episodes(owner_meta):
            # A post covering later seasons only: the addon's entries for the
            # earlier ones fill them in.
            card_catalog = (database.get_cached_metadata(route_id) or {}).get("catalog_id")
            owner_meta = _route_owner_series_meta(route_id, media_type, card_catalog) or owner_meta
        owner_year = (owner_meta or {}).get("year") or (owner_meta or {}).get("releaseInfo")
        year_text_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(expected_year or owner_year or extracted_year or ""))
        year_text = year_text_match.group(1) if year_text_match else None
        release_title = clean_name or raw_catalog_title

        cached_route_meta = database.get_cached_metadata(route_id, media_type) if use_cache else None
        if (
            cached_route_meta
            and raw_catalog_title
            and cached_route_meta.get("description") == raw_catalog_title
            and clean_name
            and cached_route_meta.get("title") != clean_name
        ):
            # A fallback entry (no TMDB match) saved under an older, badly
            # cleaned title; rebuild it so TMDB is retried with the clean one.
            cached_route_meta = None
        if (
            cached_route_meta
            and not _has_numbered_episodes(cached_route_meta)
            and _has_numbered_episodes(owner_meta)
        ):
            # Saved as a film before its addon's episode list was read.
            cached_route_meta = None
        if cached_route_meta and _has_numbered_episodes(owner_meta) and (
            {_video_season(v) for v in owner_meta.get("videos") or []}
            - {_video_season(v) for v in cached_route_meta.get("videos") or []}
        ):
            # Saved before the seasons from the addon's other entries were added.
            cached_route_meta = None
        page_imdb = None
        if not (cached_route_meta and str(cached_route_meta.get("imdb_id") or "").startswith("tt")):
            # The post page names the title's IMDb id: metadata by that id
            # beats a title search (and fixes a cached title-only guess).
            page_imdb = _verified_route_imdb(route_id, clean_name or raw_catalog_title, media_type)
            if page_imdb:
                cached_route_meta = None
        if cached_route_meta and is_valid_meta(cached_route_meta):
            if poster and not database.is_scraper_image_url(poster):
                cached_route_meta["medium_cover_image"] = poster
                cached_route_meta["poster"] = poster
            if raw_catalog_title:
                cached_route_meta.setdefault("catalog_title", raw_catalog_title)
                cached_route_meta.setdefault("original_title", raw_catalog_title)
            return cached_route_meta

        title_candidates = [release_title]
        if raw_catalog_title and raw_catalog_title not in title_candidates:
            title_candidates.append(raw_catalog_title)
        # Other names its source knows (an anime's English title from AniList for a romaji page name).
        for alias in (owner_meta or {}).get("aliases") or []:
            if isinstance(alias, str) and alias.strip() and alias not in title_candidates:
                title_candidates.append(alias.strip())

        clean_poster = None if database.is_scraper_image_url(poster) else poster
        if page_imdb:
            try:
                imdb_meta = tmdb_helper.fetch_tmdb_standalone_metadata(
                    page_imdb, media_type=media_type, title=release_title, poster=clean_poster)
            except Exception as e:
                print(f"[TMDB] Custom plugin IMDb resolution failed for {page_imdb!r}: {e}")
                imdb_meta = None
            if imdb_meta and is_valid_meta(imdb_meta):
                # TMDB's own movie / tv kind: the card's may be a guess.
                imdb_meta["type"] = imdb_meta.get("type") or media_type
                imdb_meta["imdb_id"] = page_imdb
                imdb_meta["id"] = route_id
                imdb_meta["custom_plugin_route_id"] = route_id
                imdb_meta["is_custom_plugin"] = True
                imdb_meta["alias_ids"] = list(dict.fromkeys([*(imdb_meta.get("alias_ids") or []), page_imdb]))
                if raw_catalog_title:
                    imdb_meta["catalog_title"] = raw_catalog_title
                    imdb_meta["original_title"] = raw_catalog_title
                return _save_and_return_meta(imdb_meta, route_id, imdb_meta["type"], title=release_title,
                                             poster=poster, expected_year=imdb_meta.get("year") or year_text)
        for search_title in title_candidates:
            if not search_title:
                continue
            try:
                tmdb_meta = tmdb_helper.fetch_tmdb_standalone_metadata(
                    None,
                    media_type=media_type,
                    title=search_title,
                    poster=clean_poster,
                    year=year_text,
                )
            except Exception as e:
                print(f"[TMDB] Custom plugin search resolution failed for {search_title!r}: {e}")
                tmdb_meta = None

            if tmdb_meta and is_valid_meta(tmdb_meta):
                tmdb_meta["type"] = media_type
                tmdb_meta["id"] = route_id
                tmdb_meta["custom_plugin_route_id"] = route_id
                tmdb_meta["is_custom_plugin"] = True
                if raw_catalog_title:
                    tmdb_meta["catalog_title"] = raw_catalog_title
                    tmdb_meta["original_title"] = raw_catalog_title
                return _save_and_return_meta(
                    tmdb_meta,
                    route_id,
                    media_type,
                    title=search_title,
                    poster=poster,
                    expected_year=year_text,
                )

        # Standalone fallback metadata so movie details page always renders cleanly
        fallback_title = clean_name or raw_catalog_title or "Media Item"
        if owner_meta:
            # No TMDb match for this title and year: show the addon's own
            # details rather than another film's.
            owner_poster = owner_meta.get("poster") or poster or ""
            owner_genres = [g for g in (owner_meta.get("genres") or owner_meta.get("genre") or []) if isinstance(g, str)]
            owner_res = {
                "id": route_id,
                "title": clean_media_title(owner_meta.get("name") or "", media_type)[0] or fallback_title,
                "year": str(year_text or ""),
                "medium_cover_image": owner_poster,
                "poster": owner_poster,
                "background": owner_meta.get("background") or owner_poster,
                "description": (owner_meta.get("description") or "").strip() or raw_catalog_title or "No synopsis available.",
                "runtime": owner_meta.get("runtime") or "",
                "genre": ", ".join(owner_genres),
                "genres": owner_genres,
                "imdbRating": owner_meta.get("imdbRating") or "",
                "cast": owner_meta.get("cast") or [],
                "trailer": owner_meta.get("trailer") or None,
                **({"logo": owner_meta["logo"]} if owner_meta.get("logo") else {}),
                "type": media_type,
                "is_custom_plugin": True,
                "catalog_title": raw_catalog_title,
                "original_title": raw_catalog_title,
                "videos": owner_meta.get("videos") if media_type in ("series", "anime", "tv") and owner_meta.get("videos") else [],
            }
            if is_valid_meta(owner_res):
                return _save_and_return_meta(
                    owner_res, route_id, media_type, title=owner_res["title"],
                    poster=owner_poster, expected_year=year_text,
                )
        fallback_meta = {
            "id": route_id,
            "title": fallback_title,
            "name": fallback_title,
            "year": str(year_text or ""),
            "medium_cover_image": poster or "",
            "poster": poster or "",
            "background": poster or "",
            "description": raw_catalog_title if raw_catalog_title else "No synopsis available.",
            "runtime": "",
            "genre": "",
            "genres": [],
            "imdbRating": "",
            "trailer": None,
            "type": media_type,
            "is_custom_plugin": True,
            "catalog_title": raw_catalog_title,
            "original_title": raw_catalog_title,
            "videos": [],
        }
        if media_type in ("series", "anime", "tv"):
            fallback_meta["videos"] = [{
                "id": f"{route_id}:1:1",
                "season": 1,
                "episode": 1,
                "number": 1,
                "title": fallback_title,
                "name": fallback_title,
                "overview": fallback_meta["description"],
                "thumbnail": poster or "",
            }]
        return _save_and_return_meta(
            fallback_meta,
            route_id,
            media_type,
            title=fallback_title,
            poster=poster,
            expected_year=year_text,
        )

    if str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://"):
        parts = str(imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else (title or "Radio Stream")
        item_genre = parts[2] if len(parts) > 2 else ""
        item_poster = parts[3] if len(parts) > 3 and parts[3] else (poster or "")
        
        res = {
            "id": imdb_id,
            "title": item_title,
            "year": "",
            "medium_cover_image": item_poster,
            "background": "",
            "description": f"Live Radio / Stream ({item_genre})" if item_genre else "Live Radio / Stream",
            "runtime": "Live",
            "genre": item_genre,
            "imdbRating": "",
            "trailer": None,
            "videos": []
        }
        database.save_cached_metadata(imdb_id, media_type, res)
        return res

    if str(imdb_id).startswith("tpb_ctl:"):
        try:
            import base64, json
            raw_b64 = str(imdb_id).split("tpb_ctl:", 1)[1]
            payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
            if payload.get("extra", {}).get("type"):
                media_type = payload["extra"]["type"]
            p_val = payload.get("poster")
            if p_val:
                if not poster: poster = p_val
                tt_m = re.search(r'\b(tt\d{7,8})\b', p_val)
                if tt_m:
                    imdb_id = tt_m.group(1)
            if not title and payload.get("parsedName"):
                title = payload.get("parsedName")
        except Exception:
            pass

    if poster and not (str(imdb_id).startswith("tt") or str(imdb_id).startswith("tmdb:") or str(imdb_id).startswith("ctmdb.")):
        tt_m = re.search(r'\b(tt\d{7,8})\b', str(poster))
        if tt_m:
            imdb_id = tt_m.group(1)

    # Normalize media_type and c_type to standard formats
    str_imdb = str(imdb_id or "")
    if str_imdb.startswith("bolly:s:") or str_imdb.startswith("hub:s:") or ":s:" in str_imdb:
        media_type = "series"
    elif str_imdb.startswith("bolly:m:") or str_imdb.startswith("hub:m:") or ":m:" in str_imdb:
        media_type = "movie"
    elif str_imdb.startswith("ctmdb.") or media_type == "collections":
        media_type = "collections"
    elif media_type in ["series", "tvshow", "tv_series"]:
        media_type = "series"
    elif media_type in ["tv", "channel", "tvchannel"]:
        media_type = "tv"
    elif media_type in ["music", "radio"]:
        media_type = "music"
    elif media_type not in ["movie", "series", "anime", "tv", "channel", "tvchannel", "music", "radio", "collections"]:
        media_type = "movie"

    orig_item_id = str(imdb_id or "").strip()
    is_custom_provider = any(orig_item_id.startswith(p) for p in ["dsx:", "bpx-", "bolly:", "hub:", "tpb_ctl:"])
    c_type = "series" if media_type in ["series", "anime"] else ("tv" if media_type in ["tv", "channel", "tvchannel"] else ("music" if media_type in ["music", "radio"] else "movie"))
    canonical_id = None

    def fetch_addon_meta(addon_orig, req_type=None, use_cache=True, query_id=None):
        addon = dict(addon_orig)  # Shallow copy to avoid mutating shared dict in concurrent threads
        target_m_type = req_type or c_type
        if not addon.get("enabled", True): return None
        m_url = addon.get("manifest_url", "")
        if not m_url or m_url.startswith("builtin:"): return None
        if addon.get("id") == "local.iptv-org": return None
        
        resources = addon.get("resources")
        addon_types = addon.get("types")
        addon_prefixes = addon.get("idPrefixes")
        
        if resources is None or addon_types is None or ("idPrefixes" not in addon):
            try:
                manifest_data = _get_cached_request(m_url, max_age_hours=168)
                if manifest_data:
                    resources = manifest_data.get("resources", [])
                    addon["resources"] = resources
                    addon_types = manifest_data.get("types", [])
                    addon["types"] = addon_types
                    addon_prefixes = manifest_data.get("idPrefixes")
                    addon["idPrefixes"] = addon_prefixes
            except Exception:
                pass
                
        matched_type = target_m_type
        target_id = query_id or imdb_id
        if str(target_id).startswith("ctmdb."):
            matched_type = "movie"
        elif addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, target_m_type)), None)
            if type_match:
                matched_type = type_match
            else:
                has_cat_match = any(is_type_match(cat.get("type"), target_m_type) for cat in addon.get("catalogs", []))
                has_prefix_match = addon_prefixes and any(str(target_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    return None
            
        if addon_prefixes is not None and not query_id:
            if not any(str(target_id).startswith(p) for p in addon_prefixes):
                if canonical_id and any(str(canonical_id).startswith(p) for p in addon_prefixes):
                    target_id = canonical_id
                else:
                    return None
        elif addon_prefixes is not None and query_id:
            if not any(str(target_id).startswith(p) for p in addon_prefixes):
                return None
                
        if resources is not None:
            has_meta = False
            for r in resources:
                if isinstance(r, str) and r == "meta":
                    has_meta = True
                elif isinstance(r, dict) and r.get("name") == "meta":
                    has_meta = True
            if not has_meta:
                return None
        
        base_url = m_url.rsplit("manifest.json", 1)[0] if "manifest.json" in m_url else m_url
        if not base_url.endswith("/"): base_url += "/"
        
        meta_url = f"{base_url}meta/{matched_type}/{urllib.parse.quote(str(target_id), safe=':')}.json"
        meta_hours = METADATA_CACHE_HOURS if use_cache else 0
        data = _get_cached_request(meta_url, max_age_hours=meta_hours)
        if not data and "v3-cinemeta.strem.io" in meta_url:
            alt_url = meta_url.replace("v3-cinemeta.strem.io", "cinemeta-live.strem.io")
            data = _get_cached_request(alt_url, max_age_hours=meta_hours)
        
        if data and data.get("meta"):
            cm = data["meta"]
            t_val = cm.get("name", "") or title or ""
            if not t_val and cm.get("videos"):
                t_val = str(target_id)
            if not t_val or "error getting meta" in t_val.lower() or t_val.lower().startswith("error"):
                return None

            is_channel_meta = (
                matched_type in ["channel", "channels"]
                or str(target_id).startswith("yt_id:")
                or not any(v.get("episode") is not None or v.get("number") is not None for v in cm.get("videos", []))
            )
            videos = []
            for idx, v in enumerate(cm.get("videos", [])):
                if is_channel_meta:
                    ep_num = v.get("episode") or v.get("number") or (idx + 1)
                    ep_title = v.get("title") or v.get("name") or f"Video {idx + 1}"
                else:
                    ep_num = v.get("episode") or v.get("number") or (idx + 1)
                    ep_title = v.get("title") or v.get("name") or f"Episode {ep_num}"
                videos.append({
                    "id": v.get("id", ""),
                    "season": v.get("season", 1),
                    "episode": ep_num,
                    "number": ep_num,
                    "title": ep_title,
                    "name": ep_title,
                    "overview": v.get("overview", ""),
                    "released": v.get("released") or v.get("publishedAt") or v.get("firstAired", ""),
                    "thumbnail": v.get("thumbnail") or v.get("thumbnailHigh") or v.get("thumbnailMax", "")
                })
            
            true_id = cm.get("imdb_id") or target_id
            if str(true_id).startswith("tmdb:") and not str(true_id).startswith("ctmdb.") and not cm.get("videos"):
                m_title = cm.get("name")
                if m_title:
                    try:
                        search_url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={urllib.parse.quote(str(m_title), safe='')}.json"
                        search_data = _get_cached_request(search_url, max_age_hours=METADATA_CACHE_HOURS)
                        if search_data and "metas" in search_data:
                            for m in search_data["metas"]:
                                m_id = m.get("imdb_id") or m.get("id", "")
                                if str(m_id).startswith("tt") and str(m.get("name", "")).lower() == str(m_title).lower():
                                    if str(m.get("releaseInfo", "")).split("-")[0] == str(cm.get("releaseInfo", "")).split("-")[0]:
                                        true_id = m_id
                                        break
                                    elif not cm.get("releaseInfo"):
                                        true_id = m_id
                                        break
                    except Exception:
                        pass
                        
            extracted_trailer = extract_trailer_id(cm)
            cert = cm.get("certification") or cm.get("contentRating") or cm.get("rating") or cm.get("mpaa") or cm.get("ageRating") or cm.get("certification_badge") or ""
            if isinstance(cert, list): cert = ", ".join(cert)

            res_dict = {
                "id": true_id,
                "title": cm.get("name") or title or (t_val if cm.get("videos") else ""),
                "year": str(cm.get("releaseInfo", "")).split("-")[0] if cm.get("releaseInfo") else "",
                "medium_cover_image": cm.get("poster") or cm.get("thumbnail", ""),
                "background": cm.get("background", ""),
                "description": cm.get("description", "No synopsis available."),
                "runtime": cm.get("runtime", ""),
                "genre": ", ".join(cm.get("genres", [])) if isinstance(cm.get("genres"), list) else str(cm.get("genres", "")),
                "certification": str(cert).strip(),
                "imdbRating": str(cm.get("imdbRating", "")),
                "trailer": extracted_trailer,
                "videos": videos,
                "cast": cm.get("cast", []),
                "genres": cm.get("genres", []),
                "type": "collections" if str(target_id).startswith("ctmdb.") else (cm.get("type") or matched_type),
                "adult": cm.get("adult") or cm.get("isAdult") or False
            }
            if database.is_adult_content_hidden() and is_adult_item(res_dict):
                print(f"[SAFE SEARCH] Adult content blocked: {res_dict.get('title')}")
                return None
            return res_dict
            
        return None

    # Card detail pages can request TMDB as the primary metadata source. This
    # path deliberately bypasses IMDb/Cinemeta title resolution; a stable IMDb
    # ID is mapped to TMDB with /find, while title search is only a fallback.
    if prefer_tmdb and media_type in ["movie", "series", "anime"]:
        cached_tmdb = database.get_cached_metadata(orig_item_id, media_type) if orig_item_id else None
        expected_year_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(expected_year or ""))
        expected_year_value = expected_year_match.group(1) if expected_year_match else None
        if use_cache and cached_tmdb and is_valid_meta(cached_tmdb) and str(cached_tmdb.get("metadata_source", "")).lower() == "tmdb":
            cached_year = str(cached_tmdb.get("year") or "")[:4]
            if not expected_year_value or not cached_year or cached_year == expected_year_value:
                if poster:
                    cached_tmdb["medium_cover_image"] = poster
                return cached_tmdb

        try:
            tmdb_res = fetch_tmdb_standalone_metadata(
                orig_item_id, media_type=media_type, title=title, poster=poster, year=expected_year_value
            )
        except Exception as e:
            print(f"[TMDB] Primary detail lookup failed for {orig_item_id!r}: {e}")
            tmdb_res = None

        if tmdb_res and is_valid_meta(tmdb_res):
            requested_id = orig_item_id
            resolved_imdb_id = tmdb_res.get("imdb_id") or (
                tmdb_res.get("id") if str(tmdb_res.get("id", "")).startswith("tt") else None
            )
            # If a stale tt/TMDB ID was corrected by the card's year, cache
            # under the resolved identity instead of poisoning the stale ID.
            cache_id = requested_id
            resolved_tmdb_id = str(tmdb_res.get("tmdb_id") or "")
            if requested_id.startswith("tt") and resolved_imdb_id and resolved_imdb_id != requested_id:
                cache_id = str(resolved_imdb_id)
            elif requested_id.startswith("tt") and tmdb_res.get("tmdb_id") and not resolved_imdb_id:
                cache_id = f"tmdb:{tmdb_res['tmdb_id']}"
            elif requested_id.startswith("tmdb:"):
                requested_tmdb_id = requested_id.split(":", 1)[1].split(":", 1)[0]
                if resolved_tmdb_id and resolved_tmdb_id != requested_tmdb_id:
                    cache_id = f"tmdb:{resolved_tmdb_id}"
            tmdb_res["id"] = cache_id or tmdb_res.get("id")
            tmdb_res["metadata_source"] = "tmdb"
            saved = _save_and_return_meta(
                tmdb_res, cache_id or tmdb_res.get("id"), media_type, title, poster=poster,
                expected_year=expected_year_value,
            )
            return saved

        if orig_item_id.startswith("tt"):
            # TMDb lookup had no match or failed: fall back to Cinemeta by exact IMDb ID
            cinemeta_addon = next((a for a in database.get_addons() if a.get("id") == "cinemeta" or "cinemeta" in a.get("manifest_url", "").lower()), None)
            if cinemeta_addon:
                cm_fallback = dict(cinemeta_addon)
                cm_fallback["enabled"] = True
                cinemeta_res = fetch_addon_meta(cm_fallback, media_type, use_cache=use_cache, query_id=orig_item_id)
                if not cinemeta_res or not is_valid_meta(cinemeta_res):
                    alt_type = "movie" if c_type in ["series", "anime", "tv"] else "series"
                    alt_res = fetch_addon_meta(cm_fallback, alt_type, use_cache=use_cache, query_id=orig_item_id)
                    if alt_res and is_valid_meta(alt_res):
                        cinemeta_res = alt_res
                        media_type = alt_type
                if cinemeta_res and is_valid_meta(cinemeta_res):
                    return _save_and_return_meta(cinemeta_res, orig_item_id, media_type, title, poster=poster)

        # Keep the catalog card's own title/description visible when TMDB has no
        # safe match; do not fall through to an IMDb text search and replace it.
        return None

    # Resolve TMDB ids to IMDB format if needed
    resolved_imdb = resolve_to_imdb_id(imdb_id, media_type, title)
    if is_custom_provider:
        canonical_id = str(resolved_imdb) if resolved_imdb and (str(resolved_imdb).startswith("tt") or str(resolved_imdb).startswith("tmdb:")) and str(resolved_imdb) != orig_item_id else None
        imdb_id = orig_item_id
    else:
        imdb_id = resolved_imdb
        canonical_id = None

    cached = database.get_cached_metadata(imdb_id) if imdb_id else None
    if not cached and canonical_id:
        cached = database.get_cached_metadata(canonical_id)
    if use_cache and cached and is_valid_meta(cached):
        desc = cached.get("description") or cached.get("overview")
        has_real_desc = bool(desc) and desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")
        has_videos = bool(cached.get("videos")) if media_type in ["series", "anime", "tv"] else True
        if has_real_desc and has_videos:
            if not cached.get("trailer"):
                cached_tr = extract_trailer_id(cached)
                if cached_tr:
                    cached["trailer"] = cached_tr
                    database.save_cached_metadata(imdb_id, media_type, cached)
            if not cached.get("language") and not (str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://")):
                cached = enrich_metadata_with_language_and_genres(cached, imdb_id, media_type, title)
                database.save_cached_metadata(imdb_id, media_type, cached)
            if poster and not cached.get("medium_cover_image"):
                cached["medium_cover_image"] = poster
                database.save_cached_metadata(imdb_id, media_type, cached)
            elif poster and cached.get("medium_cover_image"):
                cached["medium_cover_image"] = poster
            return cached

    if media_type in ["tv", "channel", "tvchannel"]:
        for addon in database.get_addons():
            if addon.get("id") == "local.iptv-org":
                channels_data = _get_cached_request("https://iptv-org.github.io/api/channels.json", max_age_hours=24)
                ch = next((c for c in channels_data if isinstance(c, dict) and c.get("id") == imdb_id), None) if isinstance(channels_data, list) else None
                if ch:
                    res = {
                        "id": ch.get("id"),
                        "title": ch.get("name"),
                        "year": "",
                        "medium_cover_image": ch.get("logo", ""),
                        "background": "",
                        "description": f"Live TV Channel from {ch.get('country')}. Categories: {', '.join(ch.get('categories', []))}",
                        "runtime": "Live",
                        "genre": ", ".join(ch.get("categories", [])),
                        "imdbRating": "",
                        "trailer": None,
                        "videos": []
                    }
                    database.save_cached_metadata(imdb_id, media_type, res)
                    return res

    addons = database.get_addons()
    cinemeta_addon = next((a for a in addons if a.get("id") == "cinemeta" or "cinemeta" in a.get("manifest_url", "").lower()), None)
    
    cinemeta_res = None
    cinemeta_query_id = canonical_id or (imdb_id if str(imdb_id).startswith("tt") else None)
    if cinemeta_addon and cinemeta_query_id:
        cinemeta_res = fetch_addon_meta(cinemeta_addon, c_type, use_cache=use_cache, query_id=cinemeta_query_id)
        if (not cinemeta_res or not is_valid_meta(cinemeta_res)) and str(cinemeta_query_id).startswith("tt"):
            alt_type = "movie" if c_type in ["series", "anime", "tv"] else "series"
            alt_res = fetch_addon_meta(cinemeta_addon, alt_type, use_cache=use_cache, query_id=cinemeta_query_id)
            if alt_res and is_valid_meta(alt_res):
                cinemeta_res = alt_res
                media_type = alt_type

    # Determine if cinemeta_res has complete metadata
    is_cinemeta_complete = False
    if cinemeta_res and is_valid_meta(cinemeta_res) and not is_custom_provider:
        has_desc = bool(cinemeta_res.get("description")) and cinemeta_res.get("description") not in (
            "No synopsis available.", "Synopsis temporarily unavailable.", "HD"
        )
        has_videos = bool(cinemeta_res.get("videos")) if c_type in ["series", "anime", "tv"] else True
        has_poster = bool(cinemeta_res.get("medium_cover_image") or poster)
        has_genres = bool(cinemeta_res.get("genre") or cinemeta_res.get("genres"))
        if has_desc and has_videos and has_poster and has_genres:
            is_cinemeta_complete = True

    if is_cinemeta_complete:
        return _save_and_return_meta(cinemeta_res, imdb_id, media_type, title, poster=poster)

    # If Cinemeta failed or was incomplete, fallback to / enrich from other metadata-supporting addons
    if is_custom_provider:
        other_addons = [a for a in addons if a != cinemeta_addon and has_meta_resource(a, media_type=c_type, item_id=orig_item_id)]
    else:
        other_addons = [a for a in addons if a != cinemeta_addon and has_meta_resource(a, media_type=c_type, item_id=imdb_id)]
    if other_addons:
        def _addon_meta_priority(a):
            score = 0
            prefixes = a.get("idPrefixes") or []
            m_url = a.get("manifest_url", "").lower()
            a_id = a.get("id", "").lower()
            if any(str(imdb_id).startswith(p) for p in prefixes):
                score += 30
            elif canonical_id and any(str(canonical_id).startswith(p) for p in prefixes):
                score += 20
            if "bpx-" in str(imdb_id) and "banglaplex" in m_url:
                score += 50
            elif "banglaplex" in m_url:
                score += 25
            elif "tmdb" in a_id or "tmdb" in m_url:
                score += 15
            if "javpie" in m_url or "mediafusion" in m_url:
                score -= 30
            return -score

        other_addons.sort(key=_addon_meta_priority)

        import concurrent.futures
        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(len(other_addons), 8))
            future_to_addon = {executor.submit(fetch_addon_meta, addon, use_cache=use_cache): addon for addon in other_addons}
        except RuntimeError:
            return cinemeta_res or {}
        best_addon_res = None
        try:
            for future in concurrent.futures.as_completed(future_to_addon, timeout=4.0):
                res = future.result()
                if res and is_valid_meta(res):
                    if not best_addon_res:
                        best_addon_res = res
                    else:
                        best_addon_res = merge_metadata(best_addon_res, res)

                    has_desc = bool(best_addon_res.get("description")) and best_addon_res.get("description") not in (
                        "No synopsis available.", "Synopsis temporarily unavailable.", "HD"
                    )
                    has_vids = bool(best_addon_res.get("videos")) if c_type in ["series", "anime", "tv"] else True
                    if cinemeta_res:
                        merged_check = merge_metadata(best_addon_res, cinemeta_res)
                        if has_desc and (merged_check.get("videos") or c_type not in ["series", "anime", "tv"]):
                            break
                    elif has_desc and has_vids:
                        break
        except concurrent.futures.TimeoutError:
            for future in future_to_addon:
                future.cancel()
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return cinemeta_res or {}
            raise
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

        if best_addon_res:
            final_res = merge_metadata(best_addon_res, cinemeta_res) if cinemeta_res else best_addon_res
            final_res["id"] = orig_item_id
            if canonical_id and not final_res.get("imdb_id"):
                final_res["imdb_id"] = canonical_id
            return _save_and_return_meta(final_res, imdb_id, media_type, title, poster=poster)

    if cinemeta_res:
        cinemeta_res["id"] = orig_item_id
        if canonical_id and not cinemeta_res.get("imdb_id"):
            cinemeta_res["imdb_id"] = canonical_id
        return _save_and_return_meta(cinemeta_res, imdb_id, media_type, title, poster=poster)

    if str(imdb_id).startswith("ctmdb.") or media_type == "collections":
        try:
            from .tmdb_helper import fetch_collection_details
            col_res = fetch_collection_details(imdb_id, title=title, poster=poster)
            if col_res and is_valid_meta(col_res):
                return _save_and_return_meta(col_res, imdb_id, "collections", title, poster=poster)
        except Exception as e:
            print(f"[COLLECTIONS] Failed to fetch TMDB collection details for {imdb_id}: {e}")

    # Robust TMDB fallback before returning generic unavailable placeholder
    try:
        tmdb_res = fetch_tmdb_standalone_metadata(canonical_id or imdb_id, media_type=c_type, title=title, poster=poster)
        if tmdb_res and is_valid_meta(tmdb_res):
            tmdb_res["id"] = orig_item_id
            if canonical_id and not tmdb_res.get("imdb_id"):
                tmdb_res["imdb_id"] = canonical_id
            return _save_and_return_meta(tmdb_res, imdb_id, media_type, title, poster=poster)
    except Exception:
        pass

    if cached:
        return cached

    return {
        "id": imdb_id,
        "title": title or "Media Item",
        "year": "",
        "medium_cover_image": poster or "",
        "background": "",
        "description": "Synopsis temporarily unavailable.",
        "runtime": "",
        "genre": "",
        "imdbRating": "",
        "trailer": None,
        "videos": [],
        "type": media_type
    }

def fetch_trailer_link_fast(imdb_id, media_type="movie", abort_event=None):
    """
    Quickly query trailer-capable addons (Streailer, TMDB) for a trailer ytId.
    Returns a ytId string on success, or None if nothing found within ~3 seconds.
    Designed to be called in a background thread right after page open.
    """
    if not imdb_id:
        return None

    primary_id = imdb_id[0] if isinstance(imdb_id, list) else imdb_id

    def _aborted():
        return abort_event is not None and abort_event.is_set()

    # 1. Check cached metadata first — trailer may already be known
    try:
        cached = database.get_cached_metadata(primary_id)
        if cached:
            tr = extract_trailer_id(cached)
            if tr:
                return tr
    except Exception:
        pass

    if _aborted():
        return None

    c_type = "series" if media_type in ["series", "anime"] else "movie"

    # 2. Query Cinemeta metadata (authoritative & fast, usually <300ms)
    try:
        cm_url = f"https://v3-cinemeta.strem.io/meta/{c_type}/{urllib.parse.quote(str(primary_id), safe=':')}.json"
        cm_data = _get_cached_request(cm_url, max_age_hours=METADATA_CACHE_HOURS, timeout=2.5)
        if cm_data and isinstance(cm_data.get("meta"), dict):
            tr_id = extract_trailer_id(cm_data["meta"])
            if tr_id:
                try:
                    cached = database.get_cached_metadata(primary_id)
                    if cached and not cached.get("trailer"):
                        cached["trailer"] = tr_id
                        database.save_cached_metadata(primary_id, media_type, cached)
                except Exception:
                    pass
                return tr_id
    except Exception:
        pass

    if _aborted():
        return None

    # 3. TMDb videos in every common language. Metadata cached before
    # TMDb was asked for non-English videos says there is no trailer.
    try:
        tmdb_id = None
        p_str = str(primary_id)
        if p_str.startswith("tmdb:"):
            tmdb_id = p_str.split(":", 2)[1]
        else:
            cached = database.get_cached_metadata(primary_id)
            if cached and cached.get("tmdb_id"):
                tmdb_id = str(cached["tmdb_id"])
            elif p_str.startswith("tt"):
                tmdb_id, found_kind = tmdb_helper.find_tmdb_by_imdb(p_str, c_type)
                if found_kind:
                    c_type = "series" if found_kind == "tv" else "movie"
        if tmdb_id and not _aborted():
            tr_key = tmdb_helper.fetch_tmdb_trailer_key(tmdb_id, c_type)
            if tr_key:
                tr_url = f"https://www.youtube.com/watch?v={tr_key}"
                try:
                    cached = database.get_cached_metadata(primary_id)
                    if cached and not cached.get("trailer"):
                        cached["trailer"] = tr_url
                        database.save_cached_metadata(primary_id, media_type, cached)
                except Exception:
                    pass
                return tr_url
    except Exception:
        pass

    if _aborted():
        return None

    # 4. Query Streailer and other trailer-capable stream addons
    try:
        all_addons = database.get_addons()
        trailer_addons = [
            a for a in all_addons
            if a.get("enabled", True)
            and not a.get("manifest_url", "").startswith("builtin:")
            and any(kw in a.get("manifest_url", "").lower() or kw in a.get("name", "").lower()
                    for kw in ["streailer", "trailer"])
        ]

        def _fetch_addon_streams(addon):
            if _aborted():
                return None
            try:
                m_url = addon.get("manifest_url", "")
                base_url = m_url.rsplit("manifest.json", 1)[0]
                if not base_url.endswith("/"):
                    base_url += "/"
                stream_url = f"{base_url}stream/{c_type}/{urllib.parse.quote(str(primary_id), safe=':')}.json"
                data = _get_cached_request(stream_url, max_age_hours=2, timeout=3.0)
                if data and isinstance(data.get("streams"), list):
                    for s in data["streams"]:
                        if isinstance(s, dict):
                            yt = s.get("ytId")
                            if yt:
                                return yt
                            bh = s.get("behaviorHints", {})
                            if isinstance(bh, dict) and bh.get("bingeGroup") == "trailer":
                                url = s.get("url", "")
                                if "youtube.com" in url or "youtu.be" in url:
                                    return url
            except Exception:
                pass
            return None

        if trailer_addons:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(trailer_addons), 4)) as executor:
                futures = {executor.submit(_fetch_addon_streams, a): a for a in trailer_addons}
                try:
                    for future in concurrent.futures.as_completed(futures, timeout=3.5):
                        if _aborted():
                            break
                        result = future.result()
                        if result:
                            return result
                except concurrent.futures.TimeoutError:
                    pass
    except Exception:
        pass

    return None


def refresh_stream(imdb_id, media_type="movie", season=None, episode=None, old_stream=None, provider=None):
    """Refresh a stale stream by fetching fresh links from addons and matching the original stream.
    
    Returns:
        (refreshed_stream, candidate_streams)
    """
    if not imdb_id:
        return old_stream, []
    
    target_provider = provider
    if not target_provider and old_stream and isinstance(old_stream, dict):
        anames = old_stream.get("addon_names", [])
        target_provider = anames[0] if anames else old_stream.get("addon_name")
    
    # 1. Fetch fresh streams. Bypass both the SQLite stream cache and the
    # short-lived URL cache: the whole point of auto-heal is to get a freshly
    # signed debrid URL, and the URL cache would otherwise hand back the
    # exact same expired link.
    #
    # A queue can contain many links that all expired together, so reuse the
    # last refresh result briefly instead of re-querying the provider once
    # per failed link.
    cache_key = (
        str(imdb_id),
        media_type,
        season,
        episode,
        (target_provider or "").lower(),
    )
    now = time.time()
    fresh_streams = None
    with _REFRESH_RESULT_CACHE_LOCK:
        cached = _REFRESH_RESULT_CACHE.get(cache_key)
        if cached and cached[1] > now:
            fresh_streams = cached[0]
        elif cached:
            _REFRESH_RESULT_CACHE.pop(cache_key, None)

    if fresh_streams is None:
        from . import plugins
        if plugins.is_plugins_enabled() and target_provider:
            for s in plugins.get_all_scrapers():
                if plugins.get_scraper_provider_name(s).strip().casefold() == str(target_provider).strip().casefold():
                    try:
                        from . import tmdb_helper
                        tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(imdb_id, media_type, None)
                        strms = plugins.execute_scraper(s, tmdb_id=tmdb_id, media_type=media_type, season=season, episode=episode)
                        if strms:
                            fresh_streams = process_raw_streams(strms, season=season, episode=episode)
                            break
                    except Exception as e:
                        logger.error(f"[AUTO-HEAL] Failed to refresh plugin scraper {target_provider}: {e}")

    if fresh_streams is None:
        fresh_streams = get_torrents(
            imdb_id,
            media_type=media_type,
            season=season,
            episode=episode,
            use_cache=False,
            provider=target_provider,
            bypass_url_cache=True
        )
        # Nothing from the failed provider: no search of every provider at
        # once here. Failover goes on with its queue, then the details
        # page's next provider sets (stream_tiers), like the search did.
        if fresh_streams:
            ttl = _REFRESH_RESULT_TTL
        else:
            ttl = _REFRESH_EMPTY_TTL
        with _REFRESH_RESULT_CACHE_LOCK:
            _REFRESH_RESULT_CACHE[cache_key] = (fresh_streams or [], now + ttl)
            if len(_REFRESH_RESULT_CACHE) > 50:
                for key in [k for k, v in _REFRESH_RESULT_CACHE.items() if v[1] <= now]:
                    _REFRESH_RESULT_CACHE.pop(key, None)
                while len(_REFRESH_RESULT_CACHE) > 40:
                    _REFRESH_RESULT_CACHE.pop(next(iter(_REFRESH_RESULT_CACHE)))
    
    target_is_direct = is_direct_stream(old_stream) if old_stream else False
    target_is_torrent = is_torrent_stream(old_stream) if old_stream else False

    if fresh_streams:
        if target_is_direct:
            fresh_streams = [s for s in fresh_streams if is_direct_stream(s)]
        elif target_is_torrent:
            fresh_streams = [s for s in fresh_streams if is_torrent_stream(s)]

    if not fresh_streams:
        return old_stream, []
    
    pref_q = (old_stream.get("quality") or old_stream.get("stream_quality")) if isinstance(old_stream, dict) else None
    matched = find_best_matching_stream(old_stream, fresh_streams, preferred_provider=target_provider, preferred_quality=pref_q)
    
    if matched:
        if isinstance(old_stream, dict) and old_stream.get("behaviorHints") and not matched.get("behaviorHints"):
            matched["behaviorHints"] = old_stream["behaviorHints"]
        if isinstance(old_stream, dict) and old_stream.get("binge_group") and not matched.get("binge_group"):
            matched["binge_group"] = old_stream["binge_group"]
        matched["_refreshed"] = True
        return matched, fresh_streams
    
    return old_stream, fresh_streams


def get_torrents(imdb_id, media_type="movie", season=None, episode=None, use_cache=True, provider=None, bypass_url_cache=False):
    if not imdb_id:
        return []

    if str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://"):
        parts = str(imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else "Live Stream"
        return [{
            "url": stream_url,
            "name": "Live Stream",
            "title": item_title,
            "behaviorHints": {"filename": "stream.mp3"}
        }]

        
    cache_key = get_stream_cache_key(imdb_id, media_type, season, episode)
    if use_cache:
        cached = database.get_cached_streams(cache_key, max_age_hours=24)
        if cached:
            cached = [s for s in cached if not check_stream_rate_limit_warning(s)]
            if cached:
                return cached

    actual_media = media_type
    
    stremio_addons = get_stream_addons(media_type=actual_media, item_id=imdb_id, only_working=True)
    if not stremio_addons:
        stremio_addons = get_stream_addons(media_type=actual_media, item_id=imdb_id, only_working=False)
    if not stremio_addons:
        return []
    if provider:
        p_lower = str(provider).strip().lower()
        stremio_addons.sort(key=lambda a: 0 if (p_lower in a.get("name", "").lower() or a.get("name", "").lower() in p_lower) else 1)
    refresh_started_at = time.time()
    
    def fetch_from_addon(addon_orig):
        addon = dict(addon_orig)  # Shallow copy to avoid mutating shared dict in concurrent threads
        resources = addon.get("resources")
        manifest_url = addon.get("manifest_url", "")
        addon_types = addon.get("types")
        addon_prefixes = addon.get("idPrefixes")
        
        if addon.get("id") == "local.iptv-org":
            streams_data = _get_cached_request("https://iptv-org.github.io/api/streams.json", max_age_hours=24)
            strms = [s for s in streams_data if s.get("channel") == imdb_id] if streams_data else []
            valid_strms = []
            for s in strms:
                height = s.get("height", "")
                res_str = f"{height}p" if height else "Live"
                valid_strms.append({
                    "url": s.get("url"),
                    "name": "IPTV-Org",
                    "title": f"Resolution: {res_str}",
                    "behaviorHints": {"filename": "live.m3u8"}
                })
            return addon.get("name", "Unknown"), valid_strms

        if (resources is None or addon_types is None or "idPrefixes" not in addon) and manifest_url:
            try:
                manifest_data = _get_cached_request(manifest_url, max_age_hours=168)
                if manifest_data:
                    resources = manifest_data.get("resources", [])
                    addon["resources"] = resources
                    addon_types = manifest_data.get("types", [])
                    addon["types"] = addon_types
                    addon_prefixes = manifest_data.get("idPrefixes")
                    addon["idPrefixes"] = addon_prefixes
            except Exception:
                pass

        if addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, actual_media)), None)
            if not type_match:
                has_cat_match = any(is_type_match(cat.get("type"), actual_media) for cat in addon.get("catalogs", []))
                has_prefix_match = addon_prefixes and any(str(imdb_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    return addon.get("name", "Unknown"), []

        if addon_prefixes is not None:
            if not any(str(imdb_id).startswith(p) for p in addon_prefixes):
                return addon.get("name", "Unknown"), []
                
        if not is_stream_provider(addon, media_type=actual_media, item_id=imdb_id):
            return addon.get("name", "Unknown"), []
        if not is_addon_online(manifest_url):
            return addon.get("name", "Unknown"), []
                
        if "manifest.json" in manifest_url:
            base_url = manifest_url.rsplit('manifest.json', 1)[0]
        else:
            base_url = manifest_url
        if not base_url.endswith('/'):
            base_url += '/'
            
        if actual_media == "series" and season is not None and episode is not None:
            clean_id = str(imdb_id)
            if clean_id.startswith(("tt", "tmdb:")):
                if ":" in clean_id:
                    parts = clean_id.split(":")
                    if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
                        clean_id = ":".join(parts[:-2])
                    elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
                        clean_id = parts[0]
                url = f"{base_url}stream/series/{urllib.parse.quote(clean_id, safe=':')}:{season}:{episode}.json"
            elif clean_id.startswith("kitsu:"):
                parts = clean_id.split(":")
                kitsu_base = ":".join(parts[:2]) if len(parts) >= 2 else clean_id
                url = f"{base_url}stream/series/{urllib.parse.quote(kitsu_base, safe=':')}:{episode}.json"
            else:
                url = f"{base_url}stream/series/{urllib.parse.quote(str(imdb_id), safe=':')}.json"
        else:
            url = f"{base_url}stream/{actual_media}/{urllib.parse.quote(str(imdb_id), safe=':')}.json"
            
        streams = _request_addon_streams(addon, url, timeout=12, bypass_url_cache=bypass_url_cache)
        return addon.get("name", "Unknown"), streams
            
    all_streams = []
    # Keep the legacy force-refresh path aligned with the main discovery path;
    # spawning one worker per installed provider amplified canceled/overlapping
    # refreshes even though requests are paced later at the host boundary.
    num_workers = min(len(stremio_addons), 4)
    if num_workers > 0:
        # Explicit executor: a `with` block would call shutdown(wait=True) on
        # exit and block until every slow addon finishes, defeating the
        # as_completed timeout below.
        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers)
            future_to_addon = {executor.submit(fetch_from_addon, addon): addon for addon in stremio_addons}
        except RuntimeError:
            return []

        try:
            try:
                for future in concurrent.futures.as_completed(future_to_addon, timeout=15):
                    try:
                        addon_name, streams = future.result()
                        if streams:
                            for s in streams:
                                s = dict(s) if isinstance(s, dict) else s
                                s["addon_name"] = addon_name
                                all_streams.append(s)
                    except Exception as e:
                        print(f"Error in addon future: {e}")
            except concurrent.futures.TimeoutError:
                print("Timeout fetching streams from some addons")
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            
    valid_streams = process_raw_streams(all_streams, season=season, episode=episode)
    if valid_streams:
        database.save_cached_streams_full(
            cache_key, cache_key + ":source:direct", cache_key + ":source:torrent",
            valid_streams, started_at=refresh_started_at,
        )
    return valid_streams

# Pre-cache ffprobe availability once at module level
import shutil as _shutil
import subprocess as _subprocess
_has_ffprobe = bool(_shutil.which('ffprobe'))

def _ping_stream_url(stream):
    url = stream.get("url")
    if not url or not isinstance(url, str) or not (url.startswith("http://") or url.startswith("https://")):
        return stream
    if " " in url:
        url = url.replace(" ", "%20")
        stream["url"] = url
    headers = extract_stream_headers(stream, url)

    for attempt in range(2):
        if _has_ffprobe:
            try:
                cmd = ['ffprobe', '-v', 'error', '-threads', '1', '-analyzeduration', '1000000', '-probesize', '1000000']
                headers_str = "".join([f"{k}: {v}\r\n" for k, v in headers.items()])
                if headers_str:
                    cmd.extend(['-headers', headers_str])
                cmd.extend(['-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', url])

                run_env = dict(os.environ)
                try:
                    from . import doh
                    run_env.update(doh.get_doh_env())
                except Exception:
                    pass
                res = _subprocess.run(cmd, capture_output=True, timeout=3.5, env=run_env)
                if res.returncode == 0:
                    stream["is_working"] = True
                    return stream
            except Exception:
                pass

        # Fallback to urllib if ffprobe fails (or isn't available)
        try:
            req_headers = dict(headers)
            has_presigned_sig = any(k in url for k in ("X-Amz-Signature", "X-Amz-Algorithm", "token=", "sig="))
            if has_presigned_sig:
                req_headers["Range"] = "bytes=0-1024"
                req = urllib.request.Request(url, headers=req_headers, method='GET')
            else:
                req = urllib.request.Request(url, headers=req_headers, method='HEAD')
            with urllib.request.urlopen(req, timeout=3.0, context=_SSL_CONTEXT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if resp.status < 400 and "text/html" not in ctype and "application/xhtml" not in ctype:
                    stream["is_working"] = True
                    return stream
                stream["is_working"] = False
                return stream
        except urllib.error.HTTPError as e:
            is_hakuna = isinstance(url, str) and "hakunaymatata.com" in url.lower()
            if is_hakuna and e.code == 429:
                # That CDN wants MovieBox streams' own Referer, but answers
                # 429 to one it does not accept (IMDbPlay's vidbolt.xyz):
                # asked again without the Referer only.
                headers = {k: v for k, v in headers.items() if k.lower() != 'referer'}
            elif is_hakuna:
                # It rejects requests without the stream's own User-Agent
                # (403); retrying without it cannot help.
                pass
            elif e.code in (428, 429):
                headers = {k: v for k, v in headers.items() if k.lower() not in ('user-agent', 'referer')}
            elif e.code in (401, 403) and not any(k.lower() == 'user-agent' for k in headers):
                headers = dict(headers)
                headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
            try:
                e.close()
            except Exception:
                pass
        except Exception:
            pass

        try:
            req = urllib.request.Request(url, headers=dict(headers, Range='bytes=0-100'))
            with urllib.request.urlopen(req, timeout=3.0, context=_SSL_CONTEXT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if resp.status < 400 and "text/html" not in ctype and "application/xhtml" not in ctype:
                    stream["is_working"] = True
                    return stream
                stream["is_working"] = False
                return stream
        except urllib.error.HTTPError as e:
            is_hakuna = isinstance(url, str) and "hakunaymatata.com" in url.lower()
            if is_hakuna:
                # That CDN rejects requests without the stream's own Referer
                # and User-Agent (429/403); retrying without them cannot help.
                pass
            elif e.code in (428, 429):
                headers = {k: v for k, v in headers.items() if k.lower() not in ('user-agent', 'referer')}
            elif e.code in (401, 403) and not any(k.lower() == 'user-agent' for k in headers):
                headers = dict(headers)
                headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
            try:
                e.close()
            except Exception:
                pass
        except Exception:
            pass

        if attempt < 1:
            time.sleep(0.3)

    stream["is_working"] = False
    return stream

_NON_MEDIA_HTML_SIGNATURES_LOCK = threading.Lock()
_NON_MEDIA_HTML_HOST_PATHS = set()  # (netloc, path) confirmed to serve text/html webpages


def _is_known_non_media_html_url(url: str) -> bool:
    """Fast synchronous check against known/confirmed non-media HTML redirector signatures."""
    netloc, path, is_suspicious = _stream_url_probe_signature(url)
    if not is_suspicious:
        if netloc:
            with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                return (netloc, path) in _NON_MEDIA_HTML_HOST_PATHS or (netloc, "*") in _NON_MEDIA_HTML_HOST_PATHS
        return False
    if any(k in (netloc or "") for k in _SHORTENER_HOST_KEYWORDS):
        return True
    with _NON_MEDIA_HTML_SIGNATURES_LOCK:
        return (netloc, path) in _NON_MEDIA_HTML_HOST_PATHS or (netloc, "*") in _NON_MEDIA_HTML_HOST_PATHS


def _probe_url_returns_html(url: str, headers: dict = None, timeout: float = 2.5) -> bool:
    """Return True if probing an ambiguous URL reveals text/html or an anti-bot challenge page."""
    req_headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-255"})):
        try:
            h = dict(req_headers, **extra)
            req = urllib.request.Request(url, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/xhtml" in ctype:
                    return True
                if method == "GET":
                    sample = resp.read(256).lstrip().lower()
                    if sample.startswith((b"<!doctype html", b"<html")):
                        return True
                return False
        except urllib.error.HTTPError as he:
            hdrs_lower = {k.lower(): str(v).lower() for k, v in (he.headers.items() if he.headers else [])}
            if hdrs_lower.get("cf-mitigated") == "challenge":
                return True
            if method == "HEAD" and he.code in (405, 501):
                continue
            return False
        except Exception:
            return False
    return False


def filter_non_media_html_streams(streams: list, allow_network_probe: bool = True) -> list:
    """Drop direct HTTP stream entries that point to HTML shorteners or challenge-gated webpages."""
    if not streams:
        return []
    candidates_to_probe = {}
    for s in streams:
        if not isinstance(s, dict) or is_torrent_stream(s):
            continue
        url = s.get("url")
        netloc, path, is_suspicious = _stream_url_probe_signature(url)
        if is_suspicious and netloc:
            sig = (netloc, path)
            with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                already_known = sig in _NON_MEDIA_HTML_HOST_PATHS
            if not already_known and allow_network_probe and sig not in candidates_to_probe:
                candidates_to_probe[sig] = (url, extract_stream_headers(s, url))

    def _run_probe(probe_map):
        newly_blocked_hosts = set()
        def _check(item):
            sig, (u, hdrs) = item
            return sig, _probe_url_returns_html(u, headers=hdrs, timeout=2.5)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(probe_map))) as ex:
                for sig, is_html in ex.map(_check, probe_map.items()):
                    if is_html:
                        with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                            _NON_MEDIA_HTML_HOST_PATHS.add(sig)
                        newly_blocked_hosts.add(sig[0])
                        print(f"[STREAM DEBUG] detected non-media text/html redirector host={sig[0]!r} path={sig[1]!r}")
        except RuntimeError:
            pass
        return newly_blocked_hosts

    if candidates_to_probe and allow_network_probe:
        blocked_hosts = _run_probe(candidates_to_probe)
        # If a host on a base domain returned a challenge/HTML gate (e.g. p.111477.xyz),
        # probe one representative URL for sibling subdomains in the same batch (e.g. a.111477.xyz)
        # that redirect back to the gated host.
        if blocked_hosts:
            blocked_bases = {".".join(h.split(".")[-2:]) for h in blocked_hosts if "." in h}
            sibling_probes = {}
            for s in streams:
                if not isinstance(s, dict) or is_torrent_stream(s):
                    continue
                url = s.get("url")
                if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    continue
                netloc = (urllib.parse.urlsplit(url).netloc or "").lower()
                if netloc and netloc not in blocked_hosts and any(netloc == b or netloc.endswith("." + b) for b in blocked_bases):
                    sig = (netloc, "*")
                    with _NON_MEDIA_HTML_SIGNATURES_LOCK:
                        already_known = sig in _NON_MEDIA_HTML_HOST_PATHS
                    if not already_known and sig not in sibling_probes:
                        sibling_probes[sig] = (url, extract_stream_headers(s, url))
            if sibling_probes:
                _run_probe(sibling_probes)

    kept = []
    for s in streams:
        if not isinstance(s, dict) or is_torrent_stream(s):
            kept.append(s)
            continue
        url = s.get("url")
        if _is_known_non_media_html_url(url):
            continue
        kept.append(s)
    return kept


# A film is never this small. MovieBox-style CDNs answer some lookups with a
# ~1 MB "please upgrade the app" clip (macdn.aoneroom.com/other/...) under the
# film's name, so only its size gives it away.
MIN_MOVIE_FILE_BYTES = 20 * 1024 * 1024
_PROGRESSIVE_FILE_RE = re.compile(r"\.(?:mp4|mkv|webm|m4v|mov|avi)$", re.IGNORECASE)
_DIRECT_FILE_SIZES = {}  # url -> bytes (0 = unknown), so a URL is measured once per run
_DIRECT_FILE_SIZES_LOCK = threading.Lock()
_DIRECT_FILE_PROBE_LIMIT = 8


def _is_progressive_file_url(url):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    return bool(_PROGRESSIVE_FILE_RE.search(urllib.parse.urlsplit(url).path or ""))


def _declared_stream_bytes(stream):
    hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    for value in (hints.get("videoSize"), stream.get("videoSize")):
        try:
            if value and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            pass
    return 0


def _probe_direct_file_bytes(url, headers, abort_event=None):
    """Total size of a direct video file from a 2-byte range request; 0 when unknown."""
    with _DIRECT_FILE_SIZES_LOCK:
        if url in _DIRECT_FILE_SIZES:
            return _DIRECT_FILE_SIZES[url]
    host = urllib.parse.urlsplit(url).netloc.lower()
    size = 0
    # Paced on the host's clock in its own window, so a probe never takes the
    # slot a stream request is waiting for.
    with _acquire_provider_slot(host, timeout=3.0, abort_event=abort_event, slot_key=f"{host}#size-probe") as ok:
        if ok:
            req_headers = dict(headers or {})
            if not any(k.lower() == "user-agent" for k in req_headers):
                req_headers["User-Agent"] = (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                )
            req_headers["Range"] = "bytes=0-1"
            try:
                req = urllib.request.Request(url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=3.0, context=_SSL_CONTEXT) as resp:
                    total = (resp.headers.get("Content-Range") or "").rsplit("/", 1)[-1].strip()
                    length = str(resp.headers.get("Content-Length") or "").strip()
                    if total.isdigit():
                        size = int(total)
                    elif resp.status == 200 and length.isdigit():
                        size = int(length)
            except Exception:
                size = 0
    with _DIRECT_FILE_SIZES_LOCK:
        _DIRECT_FILE_SIZES[url] = size
    return size


def drop_tiny_movie_files(streams, allow_network_probe=True, abort_event=None):
    """Drop direct video files too small to be a film (promo/notice clips).

    Only progressive files (.mp4, .mkv, ...) are checked: HLS playlists and
    torrents are left alone. A size the provider declared is used when there is
    one; otherwise up to a few files per call are measured with a 2-byte range
    request. Unknown sizes keep the stream. Call this from a provider worker
    thread, never from the GTK main thread."""
    if not streams:
        return list(streams or [])
    probes = 0
    kept = []
    for stream in streams:
        if not isinstance(stream, dict) or is_torrent_stream(stream):
            kept.append(stream)
            continue
        url = stream.get("url")
        if not _is_progressive_file_url(url):
            kept.append(stream)
            continue
        size = _declared_stream_bytes(stream)
        if not size:
            with _DIRECT_FILE_SIZES_LOCK:
                size = _DIRECT_FILE_SIZES.get(url, 0)
        if not size and allow_network_probe and probes < _DIRECT_FILE_PROBE_LIMIT:
            probes += 1
            size = _probe_direct_file_bytes(url, extract_stream_headers(stream, url), abort_event=abort_event)
        if size and size < MIN_MOVIE_FILE_BYTES:
            print(f"[STREAM DEBUG] discarded {size}-byte clip, too small for a film url={url[:100]}")
            continue
        if size and not _declared_stream_bytes(stream):
            # Keep the measurement with the stream (and so in the stream cache).
            hints = dict(stream.get("behaviorHints") or {}) if isinstance(stream.get("behaviorHints"), dict) else {}
            hints["videoSize"] = size
            stream = dict(stream, behaviorHints=hints)
        kept.append(stream)
    return kept


def ping_and_filter_streams(streams):
    if not streams:
        return []
    http_streams = [s for s in streams if s.get("url") and (s["url"].startswith("http://") or s["url"].startswith("https://"))]
    if not http_streams:
        return streams
        
    num_workers = min(len(http_streams), 12)
    with concurrent.futures.ThreadPoolExecutor(max_workers=num_workers) as executor:
        results = list(executor.map(_ping_stream_url, http_streams))
        
    working_urls = {s["url"] for s in results if s.get("is_working") is True}
        
    filtered = []
    for s in streams:
        url = s.get("url")
        if not url or not (url.startswith("http://") or url.startswith("https://")):
            filtered.append(s)
        elif url in working_urls:
            filtered.append(s)
    return filtered


def catalog_stream_plugin(media_type, route_id=None, catalog_plugin_id=None):
    """The enabled stream plugin of the catalog a card was opened from.

    Returns (scraper or None, provider name or None). A custom route such as
    "9kmovies:https://..." names its plugin by prefix; a catalog card with a
    plain IMDb ID carries catalog_plugin_id. Addon IDs ("cnc:...") and
    catalog-only plugins give no scraper, but a route still gives its name.
    """
    from . import custom_plugins
    route_id = route_id if is_custom_plugin_route_id(route_id) else None
    scrapers = (
        custom_plugins.get_enabled_scrapers_for_type(media_type)
        if custom_plugins.scrapers_enabled()
        else []
    )
    if route_id:
        if route_id.lstrip().startswith("{") and "movieid" in route_id.lower():
            prefix = "castletv"
        else:
            prefix = route_id.split(":", 1)[0].lower().replace("custom.", "")
        # An exact id first: "cloudstream.hdhub4u" must not go to a Python
        # plugin named "HDHub4u" that the looser match below would accept.
        for scraper in scrapers:
            if (getattr(scraper, "id", None) or "").lower().replace("custom.", "") == prefix:
                return scraper, getattr(scraper, "name", None) or prefix
        for scraper in scrapers:
            scraper_name = (getattr(scraper, "name", None) or "").lower().replace(" ", "")
            scraper_id = (getattr(scraper, "id", None) or "").lower().replace("custom.", "")
            if (
                prefix in (scraper_name, scraper_id)
                or scraper_name in prefix
                or scraper_id in prefix
            ):
                return scraper, getattr(scraper, "name", None) or prefix
        # Every source is asked anyway: the name still ranks its streams first.
        return None, prefix
    if catalog_plugin_id:
        wanted = str(catalog_plugin_id).strip().casefold()
        for scraper in scrapers:
            if str(getattr(scraper, "id", "")).strip().casefold() == wanted:
                return scraper, getattr(scraper, "name", None) or catalog_plugin_id
    return None, None


# Runs the opened catalog's own plugin ahead of the main provider pool.
_CATALOG_FIRST_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="catalog-first")
# How long other sources wait for the opened catalog's plugin before starting.
CATALOG_FIRST_HEAD_START = 4.0
# How long the opened catalog's plugin may take. Site scrapers that unlock
# link lockers (9KMovies: ~12-21 s) were killed at 12 s and lost every stream.
CATALOG_PLUGIN_TIMEOUT = 30.0
# How long a catalog plugin's own result (even an empty one) is reused.
CATALOG_RESULT_MAX_AGE = 1800


def _cached_stream_to_raw(c):
    """Turn a cached (parsed) stream card back into a raw provider stream."""
    return {
        "infoHash": c.get("infoHash") or (c.get("hash") if _is_cached_torrent_stream(c) else None),
        "url": c.get("url"),
        "externalUrl": c.get("externalUrl"),
        "sources": c.get("sources") or [],
        "seeders": c.get("seeders"),
        "is_external": c.get("is_external"),
        "ytId": c.get("ytId"),
        "is_trailer": c.get("is_trailer"),
        "name": c.get("title") or "",
        "title": c.get("stream_title") or "",
        "fileIdx": c.get("file_index"),
        "saved_at": c.get("saved_at"),
        "expires_at": c.get("expires_at"),
        "has_expiring_credentials": c.get("has_expiring_credentials"),
        "binge_group": c.get("binge_group"),
        "addon_names": c.get("addon_names") or [],
        "behaviorHints": c.get("behaviorHints") or ({"filename": c.get("filename")} if c.get("filename") else {}),
        "addon_name": c.get("addon_name") or (c.get("addon_names")[0] if c.get("addon_names") else "Cache"),
        "is_nuvio_plugin": bool(c.get("is_nuvio_plugin")),
        "plugin_scraper_id": c.get("plugin_scraper_id"),
        "plugin_scraper_tmdb_id": c.get("plugin_scraper_tmdb_id"),
        "is_custom_plugin": bool(c.get("is_custom_plugin")),
        "custom_plugin_id": c.get("custom_plugin_id"),
        "id_lookup": bool(c.get("id_lookup")),
        "id_source": c.get("id_source") or "",
        "catalog_backed": bool(c.get("catalog_backed")),
        "own_page": bool(c.get("own_page")),
        "is_youtube": bool(c.get("is_youtube") or is_youtube_stream(c)),
    }


def torrents_disabled():
    """Preferences > Disable Torrents: no torrent/magnet stream is searched,
    listed or played."""
    try:
        from . import app_prefs
        return bool(app_prefs.get("streams_disable_torrents"))
    except Exception:
        return False


def drop_torrent_streams(streams):
    """The streams without torrents/magnets while torrents are disabled."""
    if not torrents_disabled() or not isinstance(streams, list):
        return streams
    return [s for s in streams if not (isinstance(s, dict) and is_torrent_stream(s))]


def get_torrents_streamed(imdb_id, media_type="movie", season=None, episode=None, callback=None, title=None, abort_event=None, ep_title=None, force_refresh=False, provider_scope=None, source_scope=None, known_tmdb_id=None, expected_year=None, catalog_title=None, custom_plugin_route_id=None, catalog_plugin_id=None, catalog_only=False, live_channel=False, catalog_addon=None, tiering=None):
    """Collect streams for one title (see _get_torrents_streamed_all).

    With Preferences > Disable Torrents on, the search runs in its direct-only
    mode, so torrent addons and torrent scrapers are never asked, and any
    torrent/magnet card a direct source returns is dropped."""
    if torrents_disabled():
        if source_scope == "torrent":
            if callback:
                callback([], is_cached=False, is_complete=True)
            return []
        source_scope = "direct"
        if callback:
            deliver = callback

            def callback(streams, *args, **kwargs):
                return deliver(drop_torrent_streams(streams), *args, **kwargs)

    def _search(cb):
        return _get_torrents_streamed_all(
            imdb_id, media_type, season, episode, callback=cb, title=title,
            abort_event=abort_event, ep_title=ep_title, force_refresh=force_refresh,
            provider_scope=provider_scope, source_scope=source_scope,
            known_tmdb_id=known_tmdb_id, expected_year=expected_year,
            catalog_title=catalog_title, custom_plugin_route_id=custom_plugin_route_id,
            catalog_plugin_id=catalog_plugin_id, catalog_only=catalog_only,
            live_channel=live_channel, catalog_addon=catalog_addon, tiering=tiering)

    if tiering is None:
        return drop_torrent_streams(_search(callback))
    return drop_torrent_streams(_search_by_tiers(_search, callback, tiering, abort_event))


def _search_by_tiers(search, callback, tiering, abort_event):
    """Run ``search`` over provider tiers (see stream_tiers).

    ``tiering`` is shared with the details page: ``plan`` (tiers of provider
    names, built by the first search), ``search`` ((start, stop) tiers that
    may be asked, stop None for all), ``auto`` (start them one after another,
    stopping once a stream in the preferred resolution and audio is found;
    else ask them all at once), ``title_language``. It is updated with
    ``searched_to``, the first tier not asked yet."""
    result = search(callback)
    if abort_event and abort_event.is_set():
        return []
    plan = tiering.get("plan") or []
    start, stop = tiering.get("search") or (0, None)
    stop = len(plan) if stop is None else stop
    reached = tiering.get("opened_to", stop)
    tiering["searched_to"] = max(int(tiering.get("searched_to") or 0), min(int(reached), len(plan)))
    if tiering.get("include_unplanned"):
        tiering["all_searched"] = True
    return result


def _get_torrents_streamed_all(imdb_id, media_type="movie", season=None, episode=None, callback=None, title=None, abort_event=None, ep_title=None, force_refresh=False, provider_scope=None, source_scope=None, known_tmdb_id=None, expected_year=None, catalog_title=None, custom_plugin_route_id=None, catalog_plugin_id=None, catalog_only=False, live_channel=False, catalog_addon=None, tiering=None):
    """Collect streams for one title from every enabled source.

    catalog_plugin_id names the custom plugin whose catalog card was opened
    (cards may carry plain IMDb IDs, e.g. a Cinemeta-backed catalog). That
    plugin, or the plugin owning a custom route ID, is asked first and its
    streams are shown and ranked before every other source.

    catalog_only asks that plugin alone: when it has streams they are the
    whole result, each marked "catalog_scoped" (the page offers "More" to
    search every source). When it has none, every source is searched as usual.
    Its own result is cached, so that later search does not ask it again.

    catalog_addon names the Stremio addon whose catalog card was opened when
    that addon also has the card's streams (it issued the card's ID, e.g.
    CNCVerse "cnc:..."). With catalog_only, it alone is asked first, the same
    way as a catalog plugin.

    live_channel (a live TV / IPTV channel) skips the Nuvio plugin scrapers:
    they look up films and episodes by TMDB ID and never have a channel's
    streams, but each was still asked and slowed the search by seconds.
    """
    search_t0 = time.monotonic()
    search_label = f"{imdb_id}" + (f" S{season}E{episode}" if season is not None else "")

    def _slog(message):
        from .utils import stream_search_log
        stream_search_log(f"[{search_label}] +{time.monotonic() - search_t0:5.1f}s {message}")

    if database.is_adult_content_hidden():
        check_item = {"id": imdb_id, "title": title}
        if is_adult_item(check_item):
            print(f"[SAFE SEARCH] get_torrents_streamed blocked for filtered content: {imdb_id} - {title}")
            return []

    original_id = imdb_id
    # Callers may pass the full alias list used by metadata lookup. Addon
    # stream URLs and prefix checks require a single concrete provider ID.
    if isinstance(imdb_id, (list, tuple)):
        imdb_id = next((candidate for candidate in imdb_id if candidate), None)

    # Details pages already resolve the selected item to TMDB. Reuse that
    # verified ID for Nuvio scrapers instead of doing a second title/IMDb
    # lookup here. Accept either a numeric ID or the common tmdb:<id> form.
    known_tmdb_id = str(known_tmdb_id or "").strip()
    if known_tmdb_id.startswith("tmdb:"):
        known_tmdb_id = known_tmdb_id.split(":", 1)[1].split(":", 1)[0]
    if not known_tmdb_id.isdigit():
        known_tmdb_id = None

    expected_year = str(expected_year or "").strip()[:4]
    if len(expected_year) != 4 or not expected_year.isdigit():
        expected_year = ""
    requested_media_type = str(media_type or "movie").strip().lower()
    is_non_anime_media_request = requested_media_type in (
        "movie", "series", "show", "tvshow", "tv_show", "tv"
    )
    # Size guard for direct files: a film, not an episode (episodes and shorts can be small).
    is_movie_request = requested_media_type == "movie" and season is None and episode is None

    if not title and imdb_id:
        try:
            meta = tmdb_helper.get_tmdb_metadata(imdb_id, media_type or "movie")
            if meta and meta.get("title"):
                title = meta.get("title")
                if not expected_year and meta.get("year"):
                    expected_year = str(meta.get("year"))[:4]
        except Exception:
            pass

    film_language = {}

    def _drop_other_language_films(streams):
        """Drop movie releases tagged with a language the film was not made
        in (stream_matching.stream_language_mismatch): "Oh.My.Ghost.2022.KOREAN"
        for the Tamil "Oh My Ghost" (2022)."""
        from .stream_matching import stream_language_mismatch
        if not any(isinstance(s, dict) and stream_language_mismatch(s, "xx") for s in streams):
            return streams  # no release names a language: no TMDB lookup needed
        if "code" not in film_language:
            try:
                film_language["code"] = tmdb_helper.original_language_for(imdb_id, media_type, known_tmdb_id)
            except Exception:
                film_language["code"] = ""
        code = film_language["code"]
        if not code:
            return streams
        kept = []
        for stream in streams:
            lang = stream_language_mismatch(stream, code) if isinstance(stream, dict) else ""
            if lang:
                print(f"[STREAM DEBUG] discarded {lang!r} release of another film (film language {code!r}) "
                      f"title={title!r} url={(stream.get('url') or '')[:80]}")
                continue
            kept.append(stream)
        return kept

    def _filter_mismatched_movie_streams(streams, allow_html_probe=False):
        """Drop streams belonging to a different title, wrong format, or HTML redirect pages."""
        filtered_list = filter_non_media_html_streams(streams, allow_network_probe=allow_html_probe)
        if not title:
            return filtered_list
        if season is None or episode is None:
            # Movies: one verdict per stream (stream_matching.filter_movie_streams).
            from .stream_matching import filter_movie_streams
            accepted, rejected = filter_movie_streams(filtered_list, title, expected_year, strict=True)
            for stream in rejected:
                print(f"[STREAM DEBUG] discarded stream of another title title={title!r} url={(stream.get('url') or '')[:80]}")
            return _drop_other_language_films(accepted)
        # Episodes: the series title, then the season/episode.
        accepted = []
        for stream in filtered_list:
            if not isinstance(stream, dict):
                accepted.append(stream)
                continue
            if stream.get("own_page"):
                # Asked for by the owning addon's own episode id: this episode.
                accepted.append(stream)
                continue
            if (
                not is_torrent_stream(stream)
                and strict_stream_title_mismatch(stream, title) == MATCH_MISMATCH
            ):
                print(f"[STREAM DEBUG] discarded direct stream without exact title sequence title={title!r} url={(stream.get('url') or '')[:80]}")
                continue
            if match_stream_to_episode(stream, season, episode, ep_title=ep_title, series_title=title) == MATCH_MISMATCH:
                print(f"[STREAM DEBUG] discarded episode/movie-mismatched stream title={title!r} url={(stream.get('url') or '')[:80]}")
                continue
            accepted.append(stream)
        return accepted

    print(
        f"[STREAM DEBUG] API start original_id={original_id!r} normalized_id={imdb_id!r} "
        f"media={media_type!r} season={season!r} episode={episode!r} force={force_refresh} "
        f"title={title!r} known_tmdb_id={known_tmdb_id!r} expected_year={expected_year!r}"
    )

    if not imdb_id:
        if callback: callback([], is_cached=False, is_complete=True)
        return []

    if abort_event and abort_event.is_set():
        if callback: callback([], is_cached=False, is_complete=True)
        return []

    if season is not None and episode is not None and isinstance(imdb_id, str) and ":" in imdb_id:
        parts = imdb_id.split(":")
        if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
            clean_base = ":".join(parts[:-2])
            if clean_base.startswith(("tt", "tmdb:")):
                imdb_id = clean_base
        elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
            imdb_id = parts[0]

    target_custom_route = None
    for cand in (custom_plugin_route_id, original_id):
        if is_custom_plugin_route_id(cand):
            target_custom_route = cand
            break

    # A custom catalog item already has a provider-authored title and route.
    # Prefer that title over a possibly ambiguous TMDB title for stream
    # matching, especially for short films and catalog-only releases.
    route_title_is_adult = False
    if target_custom_route:
        route_catalog_title = str(catalog_title or "").strip()
        route_owned_by_addon = any(
            addon_owns_item_id(a, target_custom_route) for a in database.get_addons() if a.get("enabled", True)
        )
        if not route_catalog_title and not route_owned_by_addon:
            # Plugin routes carry a URL slug ("vegamovies:https://.../title-2022/");
            # an addon's own id ("cnc:<base64>") has no title in it.
            route_data = target_custom_route.split(":", 1)[1] if ":" in target_custom_route else ""
            route_path = urllib.parse.urlsplit(route_data).path
            route_slug = route_path.rstrip("/").split("/")[-1]
            route_catalog_title = route_slug.replace("-", " ").replace("_", " ").strip()
        if route_catalog_title:
            # Cleaning drops tags such as "[18+]"; remember them for the
            # adult-stream check in process_raw_streams.
            route_title_is_adult = bool(
                _STREAM_ADULT_MARKERS_RE.search(route_catalog_title)
                or ADULT_KEYWORD_REGEX.search(route_catalog_title)
            )
            clean_route_title, route_year = clean_media_title(route_catalog_title, media_type)
            if clean_route_title:
                title = clean_route_title
                if route_year:
                    expected_year = str(route_year)
                print(
                    f"[STREAM DEBUG] custom route catalog title selected "
                    f"title={title!r} year={expected_year!r} route={target_custom_route[:120]!r}"
                )

    from . import custom_plugins
    matching_custom_route_scraper, route_provider_name = catalog_stream_plugin(
        media_type, target_custom_route, catalog_plugin_id)

    # Ask the opened catalog's own plugin first, in the background, before the
    # ID resolution and cache work below. Its streams are shown as soon as
    # they arrive and other sources get a short head start budget after it.
    catalog_scraper = matching_custom_route_scraper
    catalog_future = None
    catalog_started_at = time.monotonic()
    clean_source_scope_pre = str(source_scope).strip().lower() if source_scope else None
    catalog_cache_key = None
    catalog_cached = None  # parsed cards of a fresh earlier lookup ([] = had none)
    if catalog_scraper is not None and clean_source_scope_pre != "torrent":
        catalog_cache_key = (
            get_stream_cache_key(target_custom_route or imdb_id, media_type, season, episode)
            + ":catalog:" + urllib.parse.quote(str(getattr(catalog_scraper, "id", "") or "").casefold(), safe="")
        )
        if not force_refresh:
            c_res = database.get_cached_streams(catalog_cache_key, max_age_hours=24, return_age=True)
            c_cards, c_age = c_res if isinstance(c_res, tuple) and len(c_res) == 2 else (c_res, None)
            if (
                isinstance(c_cards, list)
                and c_age is not None and c_age < CATALOG_RESULT_MAX_AGE
                and not any(
                    not _is_cached_torrent_stream(c)
                    and database.is_stream_stale(c, max_age_seconds=CATALOG_RESULT_MAX_AGE)
                    for c in c_cards if isinstance(c, dict)
                )
            ):
                catalog_cached = [c for c in c_cards if isinstance(c, dict)]
                print(f"[STREAM DEBUG] catalog plugin result reused cards={len(catalog_cached)} age_seconds={c_age:.0f}")

    def _parse_catalog_streams(raw_streams):
        return process_raw_streams(
            list(raw_streams or []), season=season, episode=episode, ep_title=ep_title, title=title,
            expected_year=expected_year, preferred_provider=route_provider_name,
            title_is_adult=route_title_is_adult,
        )

    def _save_catalog_result(raw_streams):
        # Saved even when this lookup was dropped ("More" pressed while it
        # ran): it is this title's own result, so a later search reuses it.
        if catalog_cache_key:
            database.save_cached_streams(catalog_cache_key, _parse_catalog_streams(raw_streams))

    if catalog_cached is not None:
        # Asked a moment ago: hand its streams to the search as an answer
        # already in, so the plugin is not asked again.
        catalog_future = concurrent.futures.Future()
        catalog_future.set_result([_cached_stream_to_raw(c) for c in catalog_cached])
    elif (
        catalog_scraper is not None
        and clean_source_scope_pre != "torrent"
        and not (abort_event and abort_event.is_set())
    ):
        catalog_lookup_id = target_custom_route or imdb_id
        catalog_by_own_route = bool(target_custom_route)
        catalog_title_for_lookup = title
        catalog_year_for_lookup = expected_year
        catalog_tmdb_for_lookup = known_tmdb_id

        def _run_catalog_plugin():
            print(f"[STREAM DEBUG] catalog plugin first lookup starting plugin={getattr(catalog_scraper, 'name', '')!r} id={str(catalog_lookup_id)[:120]!r} s={season} e={episode}")
            c_streams = custom_plugins.execute_custom_scraper(
                catalog_scraper,
                imdb_id=catalog_lookup_id,
                media_type=media_type,
                season=season,
                episode=episode,
                title=catalog_title_for_lookup,
                year=catalog_year_for_lookup,
                tmdb_id=catalog_tmdb_for_lookup,
                timeout=CATALOG_PLUGIN_TIMEOUT,
                fresh=force_refresh,
            ) or []
            # The card is this plugin's own, but still drop streams that name
            # a different title outright.
            raw_count = len(c_streams)
            c_streams = [
                stream for stream in c_streams
                if strict_stream_title_mismatch(stream, catalog_title_for_lookup) != MATCH_MISMATCH
            ]
            if catalog_by_own_route and raw_count and not c_streams and catalog_title_for_lookup:
                # Every file on the saved post is another title: the site
                # reused the post. Find where this title lives now and ask again.
                try:
                    moved_route = custom_plugins.find_route_by_title(
                        str(getattr(catalog_scraper, "id", "")), catalog_title_for_lookup, media_type,
                        year=catalog_year_for_lookup, exclude_id=catalog_lookup_id,
                    )
                except Exception as e:
                    print(f"[STREAM DEBUG] catalog plugin title re-lookup failed: {e}")
                    moved_route = None
                if moved_route:
                    print(f"[STREAM DEBUG] saved post {str(catalog_lookup_id)[:100]!r} now holds another title; "
                          f"retrying {catalog_title_for_lookup!r} at {moved_route[:100]!r}")
                    c_streams = [
                        stream for stream in (custom_plugins.execute_custom_scraper(
                            catalog_scraper, imdb_id=moved_route, media_type=media_type, season=season,
                            episode=episode, title=catalog_title_for_lookup, year=catalog_year_for_lookup,
                            tmdb_id=catalog_tmdb_for_lookup, timeout=CATALOG_PLUGIN_TIMEOUT, fresh=force_refresh,
                        ) or [])
                        if strict_stream_title_mismatch(stream, catalog_title_for_lookup) != MATCH_MISMATCH
                    ]
            if catalog_by_own_route:
                # Found on the plugin's own page for this card, not by a title
                # search, so the title checks keep links that do not name the
                # film (a host label such as "StreamTape 720p").
                c_streams = [
                    dict(stream, own_page=True) if isinstance(stream, dict) else stream
                    for stream in c_streams
                ]
            print(f"[STREAM DEBUG] catalog plugin first lookup returned {len(c_streams)} stream(s)")
            _save_catalog_result(c_streams)
            return c_streams

        catalog_future = _CATALOG_FIRST_EXECUTOR.submit(_run_catalog_plugin)

    if catalog_only and catalog_future is not None and not provider_scope:
        # Ask the opened catalog's plugin alone; everything else waits for the
        # page's "More" button, or for this plugin to come back empty.
        try:
            c_raw = catalog_future.result(timeout=CATALOG_PLUGIN_TIMEOUT + 5.0)
        except Exception as e:
            print(f"[STREAM DEBUG] catalog-only lookup failed: {type(e).__name__}: {e}")
            c_raw = []
        if abort_event and abort_event.is_set():
            return []
        c_cards = _parse_catalog_streams(_filter_mismatched_movie_streams(list(c_raw or [])))
        if is_movie_request:
            c_cards = drop_tiny_movie_files(c_cards, allow_network_probe=False)
        if c_cards:
            c_cards = [dict(c, catalog_scoped=True) for c in c_cards]
            print(f"[STREAM DEBUG] catalog-only result cards={len(c_cards)}; other sources not asked")
            if callback:
                callback(c_cards, is_cached=catalog_cached is not None, is_complete=True)
            return c_cards
        print("[STREAM DEBUG] catalog-only lookup found nothing; searching every source")

    if catalog_only and catalog_future is None and catalog_addon and not provider_scope:
        # A Stremio addon's catalog card: ask that addon alone first, as for
        # a catalog plugin. "More" (or an empty result) searches every
        # source: ID-based ones, then other catalogs, then title searches.
        try:
            a_cards = _get_torrents_streamed_all(
                original_id, media_type, season, episode, callback=None, title=title,
                abort_event=abort_event, ep_title=ep_title, force_refresh=force_refresh,
                provider_scope=catalog_addon, source_scope=source_scope,
                known_tmdb_id=known_tmdb_id, expected_year=expected_year,
                catalog_title=catalog_title, custom_plugin_route_id=custom_plugin_route_id,
                catalog_plugin_id=catalog_plugin_id, catalog_only=False,
                live_channel=live_channel) or []
        except Exception as e:
            print(f"[STREAM DEBUG] catalog addon-only lookup failed: {type(e).__name__}: {e}")
            a_cards = []
        if abort_event and abort_event.is_set():
            return []
        if a_cards:
            a_cards = [dict(c, catalog_scoped=True, from_opened_catalog=True)
                       for c in a_cards if isinstance(c, dict)]
            print(f"[STREAM DEBUG] catalog addon-only result addon={catalog_addon!r} "
                  f"cards={len(a_cards)}; other sources not asked")
            if callback:
                callback(a_cards, is_cached=False, is_complete=True)
            return a_cards
        print(f"[STREAM DEBUG] catalog addon {catalog_addon!r} found nothing; searching every source")

    if target_custom_route:
        if not (isinstance(imdb_id, str) and imdb_id.startswith("tt")):
            route_tmdb_id = known_tmdb_id
            resolved_route_imdb = None
            try:
                # The post page's own IMDb link beats a TMDB title search.
                resolved_route_imdb = _verified_route_imdb(target_custom_route, title, media_type)
                if resolved_route_imdb and not route_tmdb_id:
                    route_tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(resolved_route_imdb, media_type)
            except Exception as e:
                print(f"[STREAM DEBUG] custom route page IMDb lookup failed: {e}")
            try:
                if not resolved_route_imdb and not route_tmdb_id and title:
                    route_tmdb_id = tmdb_helper.resolve_to_tmdb_id(None, media_type, title, year=expected_year)
                if route_tmdb_id and not resolved_route_imdb:
                    is_tv_route = str(media_type or "").lower() in ("series", "tv", "show", "anime")
                    for _attempt in range(2):  # the TMDB lookup has a short timeout; retry once
                        resolved_route_imdb = tmdb_helper._tmdb_id_to_imdb(route_tmdb_id, "tv" if is_tv_route else "movie")
                        if resolved_route_imdb:
                            break
                    if not resolved_route_imdb:
                        print(f"[STREAM DEBUG] custom route has TMDB {route_tmdb_id!r} but no IMDb ID; providers get tmdb:{route_tmdb_id}")
            except Exception as e:
                print(f"[STREAM DEBUG] custom route IMDb resolution failed route={target_custom_route[:80]!r}: {e}")
            if route_tmdb_id and not known_tmdb_id:
                known_tmdb_id = str(route_tmdb_id)
            if resolved_route_imdb:
                print(
                    f"[STREAM DEBUG] custom route resolved for all providers "
                    f"route={target_custom_route[:80]!r} imdb={resolved_route_imdb!r} tmdb={known_tmdb_id!r}"
                )
                imdb_id = resolved_route_imdb
                if str(media_type or "").strip().lower() not in ("movie", "series", "tv", "show", "anime"):
                    # Addon catalogs label films "other" (CNCVerse); resolved to
                    # an IMDb film, it is a movie, so movie-only addons such as
                    # PenguPlay are asked too, as Stremio does.
                    media_type = "movie"

    initial_custom_streams = []
    catalog_first_done = False

    def _collect_catalog_first(wait_budget):
        """Wait up to wait_budget seconds for the catalog plugin's streams."""
        nonlocal initial_custom_streams, catalog_first_done
        if catalog_future is None or catalog_first_done:
            return initial_custom_streams
        try:
            c_streams = catalog_future.result(timeout=max(0.0, wait_budget))
        except concurrent.futures.TimeoutError:
            return initial_custom_streams
        except Exception as e:
            print(f"[STREAM DEBUG] catalog plugin first lookup failed: {e}")
            c_streams = []
        catalog_first_done = True
        initial_custom_streams = list(c_streams or [])
        return initial_custom_streams

    if is_custom_plugin_route_id(str(imdb_id)):
        canonical_id = f"tmdb:{known_tmdb_id}" if known_tmdb_id else None
        if not canonical_id and title:
            try:
                resolved_tmdb_id = tmdb_helper.resolve_to_tmdb_id(
                    None, media_type, title, year=expected_year
                )
                if resolved_tmdb_id:
                    canonical_id = f"tmdb:{resolved_tmdb_id}"
            except Exception as e:
                print(f"[STREAM DEBUG] Custom plugin route title resolution failed: {e}")
        if canonical_id:
            print(f"[STREAM DEBUG] Custom plugin route fallback to canonical {canonical_id!r}")
            imdb_id = canonical_id

    if str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://"):
        parts = str(imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else (title or "Live Stream")
        stream_obj = [{
            "url": stream_url,
            "name": "Live Stream",
            "title": item_title,
            "behaviorHints": {"filename": "stream.mp3"}
        }]
        if callback: callback(stream_obj, is_cached=False, is_complete=True)
        return stream_obj

    if str(imdb_id).startswith("yt_id:"):
        from .youtube_resolve import extract_youtube_id
        yt_vid = extract_youtube_id(imdb_id)
        if not yt_vid:
            parts = str(imdb_id).split(":")
            yt_vid = parts[-1]
        watch_url = f"https://www.youtube.com/watch?v={yt_vid}"
        stream_title = ep_title or title or "YouTube Stream"
        stream_obj = [{
            "ytId": yt_vid,
            "url": watch_url,
            "name": "YouTube",
            "title": stream_title,
            "addon_name": "YouTube",
            "addon_names": ["YouTube"],
            "is_http": True,
            "is_youtube": True,
            "quality": "1080p",
            "behaviorHints": {"filename": f"{stream_title}.mp4"}
        }]
        if callback: callback(stream_obj, is_cached=False, is_complete=True)
        return stream_obj

    # A provider-filtered refresh has its own cache namespace. It can reuse
    # matching entries from the global cache for an immediate display, but it
    # must not make the all-provider cache appear freshly refreshed.
    base_cache_key = get_stream_cache_key(imdb_id, media_type, season, episode)
    provider_scope = str(provider_scope).strip() if provider_scope else None
    source_scope = str(source_scope).strip().lower() if source_scope else None
    if source_scope not in ("direct", "torrent"):
        source_scope = None
    provider_cache_suffix = (
        ":provider:" + urllib.parse.quote(provider_scope.casefold(), safe="")
        if provider_scope else ""
    )
    aggregate_cache_key = base_cache_key + provider_cache_suffix
    cache_key = aggregate_cache_key
    direct_source_cache_key = aggregate_cache_key + ":source:direct"
    torrent_source_cache_key = aggregate_cache_key + ":source:torrent"
    cache_res = database.get_cached_streams(aggregate_cache_key, max_age_hours=24, return_age=True)
    if isinstance(cache_res, tuple) and len(cache_res) == 2:
        cached, cache_age = cache_res
    else:
        cached, cache_age = cache_res, 0.0
    cached = list(cached) if isinstance(cached, (list, tuple)) else []

    if provider_scope:
        if cached:
            cached = [s for s in cached if _stream_has_exact_provider(s, provider_scope)]
        global_res = database.get_cached_streams(base_cache_key, max_age_hours=24, return_age=True)
        if isinstance(global_res, tuple) and len(global_res) == 2:
            global_cached, global_age = global_res
        else:
            global_cached, global_age = global_res, 0.0
        global_matches = [
            s for s in (global_cached or [])
            if _stream_has_exact_provider(s, provider_scope)
        ]
        if global_matches and (
            not cached
            or (global_age is not None and (cache_age is None or global_age < cache_age))
        ):
            cached = global_matches
            cache_age = global_age

    if not cached and not provider_scope and not source_scope:
        d_res = database.get_cached_streams(direct_source_cache_key, max_age_hours=24, return_age=True)
        t_res = database.get_cached_streams(torrent_source_cache_key, max_age_hours=24, return_age=True)
        d_cached = d_res[0] if isinstance(d_res, tuple) else d_res
        t_cached = t_res[0] if isinstance(t_res, tuple) else t_res
        if d_cached or t_cached:
            cached = _merge_parsed_streams(d_cached or [], t_cached or [])
            d_age = d_res[1] if isinstance(d_res, tuple) and d_res[1] is not None else 999999
            t_age = t_res[1] if isinstance(t_res, tuple) and t_res[1] is not None else 999999
            cache_age = min(d_age, t_age)
            if cache_age == 999999:
                cache_age = 0.0

    if cached:
        cached = [s for s in cached if not check_stream_rate_limit_warning(s)]
    aggregate_cached = list(cached or [])
    aggregate_cache_age = cache_age

    source_cache_key = None
    cache_candidates = aggregate_cached
    if source_scope:
        source_cache_key = aggregate_cache_key + ":source:" + source_scope
        source_res = database.get_cached_streams(source_cache_key, max_age_hours=24, return_age=True)
        if isinstance(source_res, tuple) and len(source_res) == 2:
            source_cached, source_cache_age = source_res
        else:
            source_cached, source_cache_age = source_res, 0.0
        source_cached = [
            s for s in (source_cached or [])
            if _stream_matches_source_scope(s, source_scope)
            and (not provider_scope or _stream_has_exact_provider(s, provider_scope))
            and not check_stream_rate_limit_warning(s)
        ]
        aggregate_candidates = [
            s for s in aggregate_cached
            if _stream_matches_source_scope(s, source_scope)
        ]
        if source_cached and (
            not aggregate_candidates
            or (source_cache_age is not None and (aggregate_cache_age is None or source_cache_age < aggregate_cache_age))
        ):
            cache_candidates = source_cached
            cache_age = source_cache_age
        else:
            cache_candidates = aggregate_candidates
            cache_age = aggregate_cache_age
        cached = [
            s for s in aggregate_cached
            if not _stream_matches_source_scope(s, source_scope)
        ] + list(cache_candidates)

    # Disabling plugin providers must also hide plugin cards that were cached
    # before the toggle (or by an earlier app session). Provider labels alone
    # cannot identify them reliably once grouping changes, so stream parsing
    # carries the explicit marker.
    if not plugins.is_plugins_enabled():
        cached = [s for s in cached if not s.get("is_nuvio_plugin")]
        cache_candidates = [s for s in cache_candidates if not s.get("is_nuvio_plugin")]

    # Drop cached Nuvio plugin streams that were fetched for a different TMDB
    # item.  This can happen when two movies share an IMDb ID in the cache (a
    # stale entry) or when the details page corrects the item ID after a first
    # lookup stored results under the old TMDB ID.  Stremio addon streams are
    # keyed by provider URL (which embeds the item ID) so they are not affected.
    if known_tmdb_id:
        def _has_wrong_tmdb(stream):
            if not isinstance(stream, dict):
                return False
            stored_tmdb = stream.get("plugin_scraper_tmdb_id")
            if not stored_tmdb:
                return False
            return str(stored_tmdb).strip() != str(known_tmdb_id).strip()

        wrong_before = sum(1 for s in cached if _has_wrong_tmdb(s))
        if wrong_before:
            print(
                f"[STREAM DEBUG] dropping {wrong_before} cached plugin stream(s) "
                f"with wrong TMDB ID (expected {known_tmdb_id!r})"
            )
        cached = [s for s in cached if not _has_wrong_tmdb(s)]
        cache_candidates = [s for s in cache_candidates if not _has_wrong_tmdb(s)]

    if is_non_anime_media_request and source_scope != "torrent":
        cached_type_scrapers = [
            scraper for scraper in plugins.get_all_scrapers()
            if plugins.scraper_is_anime_only(scraper)
        ]
        anime_only_ids = {str(scraper.get("id") or "") for scraper in cached_type_scrapers}
        anime_only_provider_names = {
            str(name).strip().casefold()
            for scraper in cached_type_scrapers
            for name in (scraper.get("name"), scraper.get("raw_id"))
            if name
        }
        if anime_only_ids:
            def _keep_non_anime_cache_stream(stream):
                if not isinstance(stream, dict) or is_torrent_stream(stream):
                    return True
                scraper_id = str(stream.get("plugin_scraper_id") or "")
                if stream.get("is_nuvio_plugin") and scraper_id in anime_only_ids:
                    return False
                cached_names = stream.get("addon_names") or []
                if isinstance(cached_names, str):
                    cached_names = [cached_names]
                else:
                    cached_names = list(cached_names)
                if stream.get("addon_name"):
                    cached_names.append(stream.get("addon_name"))
                return not any(
                    str(name).strip().casefold() in anime_only_provider_names
                    for name in cached_names
                    if name
                )

            before_cache_type_filter = len(cached)
            cached = [s for s in cached if _keep_non_anime_cache_stream(s)]
            cache_candidates = [s for s in cache_candidates if _keep_non_anime_cache_stream(s)]
            if len(cached) != before_cache_type_filter:
                print(
                    f"[STREAM DEBUG] removed cached anime-only Nuvio direct streams "
                    f"count={before_cache_type_filter - len(cached)}"
                )

    cached = _filter_mismatched_movie_streams(cached)
    cache_candidates = _filter_mismatched_movie_streams(cache_candidates)
    if is_movie_request:
        # Cached cards are shown at once, so only sizes already known count here.
        cached = drop_tiny_movie_files(cached, allow_network_probe=False)
        cache_candidates = drop_tiny_movie_files(cache_candidates, allow_network_probe=False)

    print(
        f"[STREAM DEBUG] cache key={cache_key!r} cards={len(cached or [])} "
        f"age_seconds={cache_age!r} force={force_refresh} "
        f"provider_scope={provider_scope!r} source_scope={source_scope!r}"
    )

    # Torrent entries can remain useful longer, but direct HTTP links still
    # need their own expiry and age checks even in a mixed result set.
    has_torrents = bool(
        any(_is_cached_torrent_stream(s) for s in cache_candidates)
        if source_scope else any(_is_cached_torrent_stream(s) for s in (cached or []))
    )
    max_fresh_age = 1800 if source_scope == "direct" or (not source_scope and not has_torrents) else 7200
    usable_cached = [
        s for s in (cached or [])
        if _is_cached_torrent_stream(s) or not database.is_stream_stale(s, max_age_seconds=1800)
    ]
    usable_cache_candidates = [
        s for s in (cache_candidates or [])
        if _is_cached_torrent_stream(s) or not database.is_stream_stale(s, max_age_seconds=1800)
    ]
    actual_media = media_type
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    print(f"[STREAM DEBUG] enabled addons={len(addons)} media={actual_media!r}")

    all_stream_addons = [
        a for a in addons
        if not a.get("manifest_url", "").startswith("builtin://")
        and has_stream_resource(a, media_type=actual_media)
        and (
            not provider_scope
            or str(a.get("name") or "").strip().casefold() == provider_scope.casefold()
        )
    ]

    direct_stream_addons = [a for a in all_stream_addons if not is_torrent_addon(a)]
    torrent_stream_addons = [a for a in all_stream_addons if is_torrent_addon(a)]

    if source_scope == "direct":
        all_stream_addons = direct_stream_addons
        torrent_stream_addons = []
    elif source_scope == "torrent":
        all_stream_addons = torrent_stream_addons
        direct_stream_addons = []

    plugin_scrapers = (
        plugins.get_enabled_scrapers_for_type(actual_media)
        if plugins.is_plugins_enabled()
        else []
    )
    if source_scope == "torrent":
        plugin_scrapers = [s for s in plugin_scrapers if plugins.is_torrent_capable_scraper(s)]
    elif source_scope == "direct":
        plugin_scrapers = [s for s in plugin_scrapers if not plugins.is_torrent_capable_scraper(s)]
    if is_non_anime_media_request and source_scope != "torrent":
        anime_only_scrapers = [s for s in plugin_scrapers if plugins.scraper_is_anime_only(s)]
        if source_scope == "direct":
            plugin_scrapers = [s for s in plugin_scrapers if not plugins.scraper_is_anime_only(s)]
        else:
            # A mixed search still preserves explicitly torrent-capable anime
            # scrapers, but they cannot contribute direct streams to a regular
            # TV-series request.
            plugin_scrapers = [
                s for s in plugin_scrapers
                if not plugins.scraper_is_anime_only(s) or plugins.is_torrent_capable_scraper(s)
            ]
        if anime_only_scrapers:
            print(
                f"[STREAM DEBUG] filtered anime-only Nuvio scrapers for non-anime request "
                f"request count={len(anime_only_scrapers)} source_scope={source_scope!r}"
            )
    if provider_scope:
        plugin_scrapers = [
            s for s in plugin_scrapers
            if plugins.get_scraper_provider_name(s).strip().casefold() == provider_scope.casefold()
            or str(s.get("name") or "").strip().casefold() == provider_scope.casefold()
        ]
    plugin_scrapers = [
        s for s in plugin_scrapers
        if not plugins.is_scraper_in_cooldown(s.get("id"))
    ]
    if live_channel and plugin_scrapers:
        print(f"[STREAM DEBUG] live channel: skipping {len(plugin_scrapers)} Nuvio plugin scrapers")
        plugin_scrapers = []
    plugin_scrapers_before_dedup = len(plugin_scrapers)
    plugin_scrapers = plugins.sort_scrapers_by_health(plugins.deduplicate_scrapers(plugin_scrapers))

    from . import custom_plugins
    enabled_custom_scrapers = (
        custom_plugins.get_enabled_scrapers_for_type(actual_media)
        if custom_plugins.scrapers_enabled()
        else []
    )

    def _custom_is_torrent(s):
        return plugins.is_torrent_capable_scraper({
            "raw_id": getattr(s, "id", ""),
            "name": getattr(s, "name", ""),
            "description": getattr(s, "description", ""),
            "formats": getattr(s, "formats", None) or [],
        })

    if source_scope == "torrent":
        # Torrent-only search: custom torrent plugins (e.g. Torrentio, YTS)
        # may be the only torrent sources installed.
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if _custom_is_torrent(s)]
    elif torrents_disabled():
        # Preferences > Disable Torrents: do not ask torrent plugins; magnets
        # from any other plugin are dropped in get_torrents_streamed. A
        # Direct-only search still asks them all: some (CineStream) return
        # both kinds, and only their direct links are kept.
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if not _custom_is_torrent(s)]
    if provider_scope:
        enabled_custom_scrapers = [
            s for s in enabled_custom_scrapers
            if getattr(s, "name", "").strip().casefold() == provider_scope.casefold()
            or getattr(s, "id", "").strip().casefold() == provider_scope.casefold()
        ]

    # Tiered search (stream_tiers): only the providers of the tiers in
    # tiering["search"]; a TierGate starts those tiers one after another.
    tier_names = None
    tier_fresh_names = None
    tier_of = {}
    tier_count = 0
    tier_auto = False
    tier_not_asked = []
    if tiering is not None and not provider_scope and not catalog_only and not live_channel:
        from . import stream_tiers, app_prefs

        def _tier_kind(name, fallback):
            return app_prefs.provider_kind(name) or fallback

        tier_eligible = [
            # Torrent addons are asked after every direct provider: the ID
            # sets are for direct streams.
            (a.get("name"), stream_tiers.TORRENT_KIND if is_torrent_addon(a)
             else _tier_kind(a.get("name"), app_prefs._addon_stream_kind(a)))
            for a in all_stream_addons
        ]
        # So are torrent Nuvio plugins and custom plugins (Torrentio, YTS):
        # they look titles up by ID too.
        tier_eligible += [
            (s.get("name"), stream_tiers.TORRENT_KIND if plugins.is_torrent_capable_scraper(s)
             else _tier_kind(s.get("name"), app_prefs.PROVIDER_ID))
            for s in plugin_scrapers
        ]
        tier_eligible += [
            (getattr(s, "name", ""), stream_tiers.TORRENT_KIND if is_torrent_addon({
                "name": getattr(s, "name", ""), "id": getattr(s, "id", ""),
                "description": getattr(s, "description", ""),
            }) else _tier_kind(
                getattr(s, "name", ""),
                app_prefs.PROVIDER_ID if str(getattr(s, "lookup", "") or "").lower() == "id"
                else app_prefs.PROVIDER_TITLE,
            ))
            for s in enabled_custom_scrapers
        ]
        if not tiering.get("plan"):
            tiering["plan"] = stream_tiers.build_plan(
                tier_eligible, tiering.get("size") or stream_tiers.tier_size(), tiering.get("pinned") or (),
                title_key=tiering.get("title_key"))
        tier_plan = tiering["plan"]
        tier_start, tier_stop = tiering.get("search") or (0, None)
        tier_stop = len(tier_plan) if tier_stop is None else min(tier_stop, len(tier_plan))
        tier_auto = bool(tiering.get("auto", True))
        for rel, tier in enumerate(tier_plan[tier_start:tier_stop]):
            for n in tier:
                tier_of.setdefault(str(n).strip().casefold(), rel)
        if tiering.get("include_unplanned"):
            planned = {str(n).strip().casefold() for tier in tier_plan for n in tier}
            for n, _k in tier_eligible:
                if str(n).strip().casefold() not in planned:
                    tier_of.setdefault(str(n).strip().casefold(), 0)
        tier_count = max(1, tier_stop - tier_start)
        tier_names = set(tier_of)
        # A cached result is fresh when the first tier to ask already answered.
        tier_fresh_names = {n for n, rel in tier_of.items() if rel == 0} if tier_auto else set(tier_names)
        tier_not_asked = [n for n, _k in tier_eligible if str(n).strip().casefold() not in tier_names]
        tiering["opened_to"] = tier_start + (1 if tier_auto else tier_count)

        def _in_tier(name):
            return str(name or "").strip().casefold() in tier_names

        all_stream_addons = [a for a in all_stream_addons if _in_tier(a.get("name"))]
        direct_stream_addons = [a for a in direct_stream_addons if _in_tier(a.get("name"))]
        torrent_stream_addons = [a for a in torrent_stream_addons if _in_tier(a.get("name"))]
        plugin_scrapers = [s for s in plugin_scrapers if _in_tier(s.get("name"))]
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if _in_tier(getattr(s, "name", ""))]
        print(
            f"[STREAM DEBUG] tier search tiers={tier_start}-{tier_stop - 1} of {len(tier_plan)} "
            f"auto={tier_auto} first={sorted(tier_fresh_names)!r} later={len(tier_not_asked)}"
        )
        _slog(
            f"search {title!r} (audio {tiering.get('title_language') or '?'}): "
            f"tiers {tier_start + 1}-{tier_stop} of {len(tier_plan)} "
            f"({'one after another' if tier_auto else 'all at once'}); first: "
            + ", ".join(n for n in (tier_plan[tier_start] if tier_start < len(tier_plan) else []))
        )

    has_cached_plugins = any(s.get("is_nuvio_plugin") for s in (cache_candidates or []))
    has_cached_addons = any(
        not s.get("is_nuvio_plugin") and not s.get("is_custom_plugin")
        for s in (cache_candidates or [])
    )
    has_cached_custom = any(s.get("is_custom_plugin") for s in (cache_candidates or []))
    missing_plugin_streams = bool(
        plugins.is_plugins_enabled()
        and plugin_scrapers
        and not has_cached_plugins
        and not provider_scope
    )
    has_non_youtube_custom = any(
        getattr(s, "id", "") != "custom.youtube" for s in enabled_custom_scrapers
    )
    missing_custom_streams = bool(
        bool(enabled_custom_scrapers)
        and has_non_youtube_custom
        and not has_cached_custom
        and not provider_scope
    )
    missing_addon_streams = bool(
        all_stream_addons
        and not has_cached_addons
        and not provider_scope
    )
    # A lookup that ran out of time before every provider answered was saved
    # without those providers; ask them again rather than serving it as fresh.
    all_cache_gaps = database.get_stream_cache_gaps(cache_key) if not provider_scope else []
    cache_gaps = all_cache_gaps
    if tier_names is not None:
        # Providers of later tiers are gaps too, but not this round's to fill.
        cache_gaps = [g for g in all_cache_gaps if str(g).strip().casefold() in tier_fresh_names]
    if cache_gaps:
        print(f"[STREAM DEBUG] cached result is missing timed-out providers={cache_gaps!r}; refreshing")
    is_fresh = bool(
        cache_candidates and len(usable_cache_candidates) == len(cache_candidates)
        and not force_refresh
        and not cache_gaps
        and not missing_plugin_streams
        and not missing_custom_streams
        and not missing_addon_streams
        and cache_age is not None
        and cache_age < max_fresh_age
    )

    usable_cached = _mark_opened_catalog(usable_cached, route_provider_name)
    if is_fresh:
        print(f"[STREAM DEBUG] cache hit: returning {len(cached or [])} fresh cards without provider requests")
        _slog(f"cache hit: {len(usable_cached)} card(s), no provider asked")
        if callback: callback(usable_cached, is_cached=True, is_complete=True)
        return usable_cached

    if usable_cached and callback:
        print(f"[STREAM DEBUG] delivering {len(usable_cached)} usable cached cards while provider refresh runs")
        callback(usable_cached, is_cached=True, is_complete=False)

    # Give the opened catalog's plugin a head start: show its streams on top
    # before the other providers are asked, so they are never buried or late.
    if catalog_future is not None:
        head_start_left = CATALOG_FIRST_HEAD_START - (time.monotonic() - catalog_started_at)
        first_streams = _collect_catalog_first(head_start_left)
        if abort_event and abort_event.is_set():
            return []
        if first_streams and callback:
            parsed_first = process_raw_streams(list(first_streams), season=season, episode=episode, ep_title=ep_title, title=title, expected_year=expected_year, preferred_provider=route_provider_name, title_is_adult=route_title_is_adult)
            first_keys = {(s.get("hash"), s.get("file_index")) for s in parsed_first}
            merged_first = parsed_first + [
                s for s in usable_cached
                if isinstance(s, dict) and (s.get("hash"), s.get("file_index")) not in first_keys
            ]
            print(f"[STREAM DEBUG] delivering {len(parsed_first)} catalog plugin card(s) before other providers")
            callback(merged_first, is_cached=False, is_complete=False)

    print(
        f"[STREAM DEBUG] stream-capable addons={len(all_stream_addons)} "
        f"plugins={len(plugin_scrapers)} unique/{plugin_scrapers_before_dedup} enabled "
        f"custom_plugins={len(enabled_custom_scrapers)} "
        f"provider_scope={provider_scope!r} "
        f"names={[a.get('name', 'Unknown') for a in all_stream_addons]}"
    )
    if not all_stream_addons and not plugin_scrapers and not enabled_custom_scrapers:
        print(f"[STREAM DEBUG] no stream-capable addons, plugins or custom scrapers; returning cached cards={len(cached or [])}")
        if callback: callback(usable_cached, is_cached=False, is_complete=True)
        return usable_cached

    refresh_started_at = time.time()
    timed_out_providers = []

    provider_timeout, provider_retries = _get_stream_provider_options()
    custom_plugin_timeout = get_custom_plugin_timeout()
    retry_backoff_budget = sum(min(1.5 * (2 ** attempt), 4.0) for attempt in range(provider_retries))
    # Each retry reacquires a host slot (bounded to 4s) before making the HTTP
    # request. Use one total deadline for collection, including all attempts.
    provider_collection_timeout = (4.0 + provider_timeout) * (provider_retries + 1) + retry_backoff_budget + 1.0
    print(
        f"[STREAM DEBUG] provider policy timeout={provider_timeout}s retries={provider_retries} "
        f"collection_budget={provider_collection_timeout:.1f}s"
    )

    def fetch_from_addon(addon_orig, cur_id):
        if abort_event and abort_event.is_set():
            print(f"[STREAM DEBUG] addon request cancelled before start addon={addon_orig.get('name', 'Unknown')!r}")
            return addon_orig.get("name", "Unknown"), []
        addon = dict(addon_orig)  # Shallow copy to avoid mutating shared dict in concurrent threads
        resources = addon.get("resources")
        manifest_url = addon.get("manifest_url", "")
        addon_types = addon.get("types")
        addon_prefixes = addon.get("idPrefixes")
        
        if addon.get("id") == "local.iptv-org":
            streams_data = _get_cached_request("https://iptv-org.github.io/api/streams.json", max_age_hours=24)
            strms = [s for s in streams_data if s.get("channel") == cur_id] if streams_data else []
            valid_strms = []
            for s in strms:
                height = s.get("height", "")
                res_str = f"{height}p" if height else "Live"
                valid_strms.append({
                    "url": s.get("url"),
                    "name": "IPTV-Org",
                    "title": f"Resolution: {res_str}",
                    "behaviorHints": {"filename": "live.m3u8"}
                })
            return addon.get("name", "Unknown"), valid_strms

        if (resources is None or addon_types is None or "idPrefixes" not in addon) and manifest_url:
            try:
                manifest_data = _get_cached_request(manifest_url, max_age_hours=168)
                if manifest_data:
                    resources = manifest_data.get("resources", [])
                    addon["resources"] = resources
                    addon_types = manifest_data.get("types", [])
                    addon["types"] = addon_types
                    addon_prefixes = manifest_data.get("idPrefixes")
                    addon["idPrefixes"] = addon_prefixes
            except Exception:
                pass
                
        matched_media_type = actual_media
        if addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, actual_media)), None)
            if type_match:
                matched_media_type = type_match
            else:
                has_cat_match = any(is_type_match(cat.get("type"), actual_media) for cat in (addon.get("catalogs") or []))
                has_prefix_match = addon_prefixes and any(str(cur_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: media type mismatch")
                    return addon.get("name", "Unknown"), []
            
        if addon_prefixes is not None:
            if not any(str(cur_id).startswith(p) for p in addon_prefixes):
                print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: ID prefix mismatch prefixes={addon_prefixes!r}")
                return addon.get("name", "Unknown"), []
                
        if not has_stream_resource(addon, media_type=actual_media, item_id=cur_id):
            print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: stream resource mismatch")
            return addon.get("name", "Unknown"), []
                
        if "manifest.json" in manifest_url:
            base_url = manifest_url.rsplit('manifest.json', 1)[0]
        else:
            base_url = manifest_url
        if not base_url.endswith('/'):
            base_url += '/'
            
        clean_cur_id = str(cur_id)
        if ":" in clean_cur_id:
            parts = clean_cur_id.split(":")
            if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
                clean_cur_id = ":".join(parts[:-2])
            elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
                clean_cur_id = parts[0]

        resource_type = matched_media_type if matched_media_type in ["series", "tv", "anime", "tvshow"] else "series"
        if (matched_media_type in ["series", "tv", "anime", "tvshow"] or actual_media in ["series", "anime", "tv"]) and season is not None and episode is not None:
            if clean_cur_id.startswith(("tt", "tmdb:")):
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(clean_cur_id, safe=':')}:{season}:{episode}.json"
            elif clean_cur_id.startswith("kitsu:"):
                parts = clean_cur_id.split(":")
                kitsu_base = ":".join(parts[:2]) if len(parts) >= 2 else clean_cur_id
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(kitsu_base, safe=':')}:{episode}.json"
            else:
                # Custom episode ID (e.g. hse-..., hmm-..., htv-..., yt_id:..., etc.)
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(str(cur_id), safe=':')}.json"
        else:
            url = f"{base_url}stream/{matched_media_type}/{urllib.parse.quote(str(cur_id), safe=':')}.json"
            
        print(f"[STREAM DEBUG] addon request start addon={addon.get('name')!r} id={cur_id!r} type={matched_media_type!r}")
        # Providers can take longer than a short UI interaction to return a
        # stream list. The old 5s limit caused the first details-page search to
        # fail while an immediate manual retry often succeeded.
        # Omit retries: _request_addon_streams already defaults to the
        # configured stream-provider retry policy.
        streams = _request_addon_streams(
            addon, url, timeout=provider_timeout, abort_event=abort_event,
            bypass_url_cache=force_refresh,
        )
        print(f"[STREAM DEBUG] addon request done addon={addon.get('name')!r} id={cur_id!r} raw_cards={len(streams or [])}")
        # Streams requested by a database ID (tt..., tmdb:...) are tied to that
        # title; mark them so they rank above title-searched sources. Copy the
        # dicts: _request_addon_streams may hand back cached objects.
        id_kind = canonical_id_kind(clean_cur_id)
        if id_kind and streams:
            if "catalogs" not in addon and manifest_url:
                try:
                    manifest_data = _get_cached_request(manifest_url, max_age_hours=168) or {}
                    addon["catalogs"] = manifest_data.get("catalogs") or []
                    if addon.get("idPrefixes") is None:
                        addon["idPrefixes"] = manifest_data.get("idPrefixes")
                except Exception:
                    pass
            catalog_backed = id_kind in ("imdb", "tmdb") and addon_has_id_backed_catalog(addon)
            streams = [
                dict(s, id_source=id_kind, catalog_backed=catalog_backed) if isinstance(s, dict) else s
                for s in streams
            ]
        if streams and is_movie_request:
            streams = drop_tiny_movie_files(streams, abort_event=abort_event)
        return addon.get("name", "Unknown"), streams

    def fetch_from_plugin(scraper_obj, target_tmdb_id):
        if abort_event and abort_event.is_set():
            return scraper_obj.get("name", "Plugin"), []
        from . import plugins
        provider_name = plugins.get_scraper_provider_name(scraper_obj)
        streams = plugins.execute_scraper(
            scraper_obj,
            target_tmdb_id,
            actual_media,
            season=season,
            episode=episode,
            timeout=provider_timeout,
            expected_title=title,
        )
        print(f"[STREAM DEBUG] plugin scraper done scraper={scraper_obj.get('name')!r} raw_cards={len(streams or [])}")
        if streams and is_movie_request:
            streams = drop_tiny_movie_files(streams, abort_event=abort_event)
        return provider_name, streams

    def fetch_from_custom_plugin(scraper_obj):
        if abort_event and abort_event.is_set():
            return getattr(scraper_obj, "name", "Custom Plugin"), []
        from . import custom_plugins
        scraper_name = getattr(scraper_obj, "name", "Custom Plugin")
        scraper_id = getattr(scraper_obj, "id", "")

        # The opened catalog's plugin was already asked first: reuse its result.
        if catalog_future is not None and str(getattr(scraper_obj, "id", "")) == str(getattr(catalog_scraper, "id", "")):
            if catalog_seeded:
                return scraper_name, []  # already in all_raw_streams
            remaining = CATALOG_PLUGIN_TIMEOUT + 5.0 - (time.monotonic() - catalog_started_at)
            return scraper_name, list(_collect_catalog_first(remaining))
        plugin_imdb_id = imdb_id
        if target_custom_route:
            if target_custom_route.lstrip().startswith("{") and "movieid" in target_custom_route.lower():
                prefix = "castletv"
            else:
                prefix = target_custom_route.split(":", 1)[0].lower().replace("custom.", "")
            s_name_clean = scraper_name.lower().replace(" ", "")
            s_id_clean = scraper_id.lower().replace("custom.", "")
            if prefix in (s_name_clean, s_id_clean) or s_name_clean in prefix or s_id_clean in prefix:
                if initial_custom_streams:
                    return scraper_name, initial_custom_streams
                plugin_imdb_id = target_custom_route

        try:
            # Plugins scrape slow sites: they get their own preference
            # (Custom Plugin Timeout, 15-120 s), or the provider one if longer.
            custom_timeout = max(custom_plugin_timeout, float(provider_timeout or 15.0))
            streams = custom_plugins.execute_custom_scraper(
                scraper_obj,
                imdb_id=plugin_imdb_id,
                media_type=actual_media,
                season=season,
                episode=episode,
                title=title,
                year=expected_year,
                tmdb_id=initial_tmdb_id,
                timeout=custom_timeout,
                fresh=force_refresh,
            )
            print(f"[STREAM DEBUG] custom scraper done scraper={scraper_name!r} raw_cards={len(streams or [])}")
            if (not streams and plugin_imdb_id == imdb_id and search_title
                    # CloudStream providers already searched by title and
                    # accepted only a page with the same IMDb/TMDb id.
                    and not getattr(scraper_obj, "is_cloudstream", False)
                    and custom_plugins._scraper_serves(scraper_obj, custom_plugins.CAPABILITY_CATALOG)
                    and not (abort_event and abort_event.is_set())):
                # Catalog plugins (DudeFilms, BollyFlix, 9KMovies...) answer
                # only for their own catalog's entries, never an IMDb/TMDB id:
                # look the title up in that catalog (exact title, and year
                # when both are known) and ask for that entry's streams.
                route = custom_plugins.find_route_by_title(
                    scraper_id, search_title, actual_media, expected_year, timeout=8.0)
                if route:
                    streams = custom_plugins.execute_custom_scraper(
                        scraper_obj, imdb_id=route, media_type=actual_media, season=season,
                        episode=episode, title=title, year=expected_year, tmdb_id=initial_tmdb_id,
                        timeout=custom_timeout, fresh=force_refresh)
                    streams = [dict(st, own_page=True) for st in streams or [] if isinstance(st, dict)]
                    print(f"[STREAM DEBUG] custom catalog title match scraper={scraper_name!r} "
                          f"route={route[:70]!r} raw_cards={len(streams)}")
            if streams and is_movie_request:
                streams = drop_tiny_movie_files(streams, abort_event=abort_event)
            return scraper_name, streams
        except Exception as e:
            print(f"[STREAM DEBUG] custom scraper failed scraper={scraper_name!r}: {e}")
            return scraper_name, []

    all_raw_streams = list(initial_custom_streams)
    catalog_seeded = catalog_first_done
    if cached and not force_refresh:
        cache_seed_streams = usable_cache_candidates if source_scope else usable_cached
        for c in cache_seed_streams:
            raw = _cached_stream_to_raw(c)
            all_raw_streams.append(raw)

    final_streams = None
    # When a provider-encoded ID (e.g. dsx:...) resolves to a canonical tt id,
    # the details page may fetch the same item again under that tt id. Mirror
    # the results into its cache key so the second pass does not re-hit every
    # provider.
    alias_cache_ids = []

    title_search_addons = []
    search_title = str(title or catalog_title or "").strip()
    try:
        from . import app_prefs
        title_search_on = bool(app_prefs.get("streams_search_addon_catalogs"))
    except Exception:
        title_search_on = False
    if title_search_on and search_title:
        for addon in direct_stream_addons:
            # The addon that issued the requested id already answers for it.
            if addon_owns_item_id(addon, str(imdb_id or "")) and not str(imdb_id or "").startswith(("tt", "tmdb:")):
                continue
            if target_custom_route and addon_owns_item_id(addon, target_custom_route):
                continue
            if _get_search_catalogs_for_addon(addon, "other", cache_only=True) or \
                    _get_search_catalogs_for_addon(addon, "series" if season is not None else "movie", cache_only=True):
                title_search_addons.append(addon)
        if title_search_addons:
            print(f"[STREAM DEBUG] title search addons={[a.get('name') for a in title_search_addons]} title={search_title!r}")

    alt_titles_box = []
    alt_titles_lock = threading.Lock()

    def title_search_alt_titles():
        """TMDb's other names for the title, fetched once per lookup."""
        with alt_titles_lock:
            if not alt_titles_box:
                tmdb_ref = known_tmdb_id or (imdb_id if str(imdb_id or "").startswith("tmdb:") else None)
                alt_media = "series" if season is not None or actual_media in ("series", "anime") else "movie"
                alt_titles_box.append(tmdb_alternative_titles(tmdb_ref, alt_media) if tmdb_ref else [])
            return alt_titles_box[0]

    def fetch_by_title_search(addon, direct_future=None):
        """Streams `addon` has for entries of its own catalogs named like the title."""
        name = addon.get("name", "Unknown")
        is_cancelled = (lambda: bool(abort_event and abort_event.is_set()))
        try:
            found = find_addon_title_ids(addon, search_title, actual_media, expected_year,
                                         season, episode, is_cancelled=is_cancelled,
                                         alt_titles=title_search_alt_titles())
        except Exception as e:
            print(f"[STREAM DEBUG] title search error addon={name!r}: {type(e).__name__}: {e}")
            return name, []
        found = [i for i in found if i != imdb_id]
        if not found or is_cancelled():
            return name, []
        # The same addon already answered for the requested id: asking again
        # spends its rate limit (CNCVerse allows a stream request every ~2 s).
        if direct_future is not None:
            try:
                _n, direct_streams = direct_future.result(timeout=provider_timeout + 10)
            except Exception:
                direct_streams = []
            if direct_streams:
                print(f"[STREAM DEBUG] title search skipped addon={name!r}: direct lookup has {len(direct_streams)} streams")
                return name, []
        collected = []
        for item_id in found:
            if is_cancelled():
                break
            _n, streams = fetch_from_addon(addon, item_id)
            # Matched by exact title (and episode): this title's own streams,
            # as for a card opened from the addon's catalog. The title check
            # would drop "Roktofolok [Hindi]" files named "Roktofolok.720p".
            collected.extend(dict(s, own_page=True) for s in streams or [] if isinstance(s, dict))
        print(f"[STREAM DEBUG] title search done addon={name!r} ids={len(found)} streams={len(collected)}")
        return name, collected

    total_providers = len(all_stream_addons) + len(plugin_scrapers) + len(enabled_custom_scrapers) + len(title_search_addons)
    max_workers_limit = 24
    num_workers = min(max(total_providers, 4), max_workers_limit) if total_providers > 0 else 1
    tier_gate = None
    provider_answers = {}
    if tier_names is not None and total_providers > 0:
        from . import stream_tiers
        tier_gate = stream_tiers.TierGate(tier_of, tier_count, auto=tier_auto, abort_event=abort_event,
                                          slots=max_workers_limit)
        tiering["gate"] = tier_gate  # the details page lists tier_gate.asking()
        if (tiering.get("goal") != "new"
                and tier_gate.note_preferred(usable_cached, tiering.get("title_language") or "")):
            # The cache already has enough preferred streams: refresh the
            # first tier only. Fewer still count towards the search's goal.
            tier_gate.mark_satisfied()
        # Every request is submitted now; a later tier's waits for its turn
        # without a worker slot (the gate allows max_workers_limit at once).
        num_workers = min(total_providers + 4, 256)

    def _job(name, fn, use_slot=True):
        """``fn`` as submitted: held back until its tier starts (tiered search)."""
        return tier_gate.wrap(name, fn, use_slot) if tier_gate is not None else fn
    if num_workers > 0 and total_providers > 0:
        if abort_event and abort_event.is_set():
            return []
        try:
            # Explicit executor: the `with` form waits for every worker on exit,
            # which nullifies the wait() timeout handled inside the loop.
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers)
        except RuntimeError:
            return []
        future_to_addon = {}
        provider_answers = {}  # name -> (stream count, seconds, timed out), see stream_tiers
        direct_futures_by_url = {}
        futures = set()
        plugin_futures = set()
        queried_addon_urls = set()
        queried_plugin_ids = set()
        effective_collection_timeout = provider_collection_timeout
        if enabled_custom_scrapers:
            # Custom plugins may use their whole time limit.
            effective_collection_timeout = max(effective_collection_timeout, custom_plugin_timeout + 6.0)
        if catalog_future is not None and not catalog_future.done():
            # The opened catalog's plugin may need its whole time limit.
            effective_collection_timeout = max(
                effective_collection_timeout,
                CATALOG_PLUGIN_TIMEOUT + 6.0 - (time.monotonic() - catalog_started_at),
            )
        collection_deadline = time.monotonic() + effective_collection_timeout
        print(f"[STREAM DEBUG] effective provider collection budget={effective_collection_timeout:.1f}s")

        try:
            # Fire off ID resolution in the background immediately so it is not
            # queued behind dozens of plugin scrapers.
            def resolve_and_submit():
                if live_channel:
                    # A channel has no film/episode IDs to look up (TMDB by
                    # its name): asking only made the search end seconds later.
                    return []
                from .tmdb_helper import resolve_all_provider_ids
                resolver_ids = [imdb_id]
                if known_tmdb_id:
                    resolver_ids.append(f"tmdb:{known_tmdb_id}")
                ids_to_fetch = resolve_all_provider_ids(resolver_ids, media_type, title)
                print(f"[STREAM DEBUG] ID resolver id={imdb_id!r} returned {len(ids_to_fetch or [])} IDs: {ids_to_fetch!r}")
                requested_ids = {str(i) for i in resolver_ids if i}
                return [i for i in (ids_to_fetch or []) if str(i) not in requested_ids]

            scoped_provider_cooling = bool(
                provider_scope
                and all_stream_addons
                and all(
                    is_provider_in_cooldown(_get_provider_host(a.get("manifest_url", "")))
                    for a in all_stream_addons
                )
            )
            if scoped_provider_cooling:
                print(f"[STREAM DEBUG] skipping ID resolution: scoped provider {provider_scope!r} is cooling down")

            if not (abort_event and abort_event.is_set()) and not scoped_provider_cooling:
                resolve_future = executor.submit(resolve_and_submit)
            else:
                resolve_future = None

            # Direct stream providers:
            # 1. Plugin scrapers (Nuvio) & Custom drop-in plugins
            initial_tmdb_id = known_tmdb_id
            if not initial_tmdb_id and (plugin_scrapers or enabled_custom_scrapers):
                initial_tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(imdb_id, actual_media, title, year=expected_year)
                if initial_tmdb_id:
                    print(
                        f"[STREAM DEBUG] TMDB ID resolved from title for plugins: "
                        f"id={imdb_id!r} title={title!r} → tmdb_id={initial_tmdb_id!r} "
                        f"(known_tmdb_id was not supplied by the details page)"
                    )
                else:
                    print(
                        f"[STREAM DEBUG] No TMDB ID available for plugins: "
                        f"id={imdb_id!r} title={title!r} — plugin scrapers will wait for ID resolver"
                    )
            # Custom plugins and Stremio addons go into the pool before the
            # Nuvio scrapers: there can be dozens of those, each a Deno
            # process, and a source queued behind them waits a whole wave of
            # the pool even when it answers in a second or two.
            # 1b. Custom drop-in Python scrapers, in search order: plugins
            # that look the title up by IMDb/TMDB ID now, the ones with their
            # own catalog and the title-searching ones after the Stremio
            # addons (Preferences > Provider Priority's default order).
            def _custom_search_tier(c_scraper):
                if str(getattr(c_scraper, "lookup", "") or "").lower() == "id":
                    return 0
                try:
                    c_id = str(getattr(c_scraper, "id", ""))
                    if (custom_plugins.CAPABILITY_CATALOG in custom_plugins.get_scraper_capabilities(c_scraper)
                            and custom_plugins.is_capability_enabled(c_id, custom_plugins.CAPABILITY_CATALOG)):
                        return 1
                except Exception:
                    pass
                return 2

            def _submit_custom(c_scraper):
                c_name = getattr(c_scraper, "name", "Custom Plugin")
                print(f"[STREAM DEBUG] submitting custom scraper={c_name!r} id={imdb_id!r}")
                c_fut = executor.submit(_job(c_name, fetch_from_custom_plugin), c_scraper)
                future_to_addon[c_fut] = ({"name": c_name, "is_custom_plugin": True}, imdb_id)
                futures.add(c_fut)
                # Custom plugins often scrape several backends and answer
                # well after the first stream (Peachify takes ~15-20 s), so,
                # like Nuvio plugins, they keep the full collection budget
                # instead of the 15 s grace that follows the first stream.
                plugin_futures.add(c_fut)

            later_custom_scrapers = []
            for c_scraper in sorted(enabled_custom_scrapers or [], key=_custom_search_tier):
                if abort_event and abort_event.is_set():
                    return []
                if _custom_search_tier(c_scraper) == 0:
                    _submit_custom(c_scraper)
                else:
                    later_custom_scrapers.append(c_scraper)

            # 2. Direct Stremio addons (if any)
            for addon in direct_stream_addons:
                if abort_event and abort_event.is_set():
                    return []
                m_url = addon.get("manifest_url", "")
                if has_stream_resource(addon, media_type=actual_media, item_id=imdb_id):
                    print(f"[STREAM DEBUG] direct ID accepted direct addon={addon.get('name')!r} id={imdb_id!r}")
                    d_fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, imdb_id)
                    future_to_addon[d_fut] = (addon, imdb_id)
                    futures.add(d_fut)
                    queried_addon_urls.add(m_url)
                    direct_futures_by_url[m_url] = d_fut
                else:
                    print(f"[STREAM DEBUG] direct ID not supported direct addon={addon.get('name')!r} id={imdb_id!r}")
                # A card resolved to IMDb is asked by its IMDb id; the addon
                # that owns the card also has streams under its own id
                # (CNCVerse's MovieBox episodes are only there), so ask it
                # with that id as well.
                if target_custom_route and addon_owns_item_id(addon, target_custom_route) \
                        and not addon_owns_item_id(addon, str(imdb_id)):
                    own_id = route_owner_own_id(target_custom_route, season, episode)
                    if own_id and own_id != imdb_id:
                        print(f"[STREAM DEBUG] owner own ID accepted direct addon={addon.get('name')!r} id={own_id[:60]!r}")
                        o_fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, own_id)
                        future_to_addon[o_fut] = (addon, own_id)
                        futures.add(o_fut)

            # 2b. Optional: find the title by name in each addon's own catalogs
            # and ask for those entries (CNCVerse lists "Roktofolok [Hindi]"
            # under its own id and has nothing for the TMDb id).
            for addon in title_search_addons:
                if abort_event and abort_event.is_set():
                    return []
                # It mostly waits for the addon's direct lookup: no worker slot.
                t_fut = executor.submit(
                    _job(addon.get("name"), fetch_by_title_search, use_slot=False),
                    addon, direct_futures_by_url.get(addon.get("manifest_url", "")))
                future_to_addon[t_fut] = (addon, None)
                futures.add(t_fut)

            # 2c. Custom plugins with their own catalog, then title-searching ones.
            for c_scraper in later_custom_scrapers:
                if abort_event and abort_event.is_set():
                    return []
                _submit_custom(c_scraper)

            # 3. Nuvio plugin scrapers
            if initial_tmdb_id and plugin_scrapers:
                for scraper in plugin_scrapers:
                    if abort_event and abort_event.is_set():
                        return []
                    print(f"[STREAM DEBUG] direct TMDB ID accepted plugin={scraper.get('name')!r} tmdb_id={initial_tmdb_id!r}")
                    p_fut = executor.submit(_job(scraper.get("name"), fetch_from_plugin), scraper, initial_tmdb_id)
                    future_to_addon[p_fut] = (scraper, initial_tmdb_id)
                    futures.add(p_fut)
                    plugin_futures.add(p_fut)
                    queried_plugin_ids.add(scraper.get("id"))

            # 4. Torrent addons staging:
            torrent_addons_submitted = False
            latest_resolved_ids = []

            def _submit_torrent_addons():
                nonlocal torrent_addons_submitted
                if torrent_addons_submitted or not torrent_stream_addons:
                    return
                torrent_addons_submitted = True
                print(f"[STREAM DEBUG] submitting {len(torrent_stream_addons)} torrent addon(s)")
                for addon in torrent_stream_addons:
                    if abort_event and abort_event.is_set():
                        return
                    m_url = addon.get("manifest_url", "")
                    if m_url in queried_addon_urls:
                        continue
                    if has_stream_resource(addon, media_type=actual_media, item_id=imdb_id):
                        print(f"[STREAM DEBUG] direct ID accepted torrent addon={addon.get('name')!r} id={imdb_id!r}")
                        fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, imdb_id)
                        future_to_addon[fut] = (addon, imdb_id)
                        queried_addon_urls.add(m_url)
                        futures.add(fut)
                    elif latest_resolved_ids:
                        for cur_id in latest_resolved_ids:
                            if has_stream_resource(addon, media_type=actual_media, item_id=cur_id):
                                print(f"[STREAM DEBUG] resolved ID accepted torrent addon={addon.get('name')!r} id={cur_id!r}")
                                fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, cur_id)
                                future_to_addon[fut] = (addon, cur_id)
                                queried_addon_urls.add(m_url)
                                futures.add(fut)
                                break

            has_direct_providers = bool(
                source_scope != "torrent"
                and (plugin_scrapers or direct_stream_addons or enabled_custom_scrapers)
            )
            if not has_direct_providers:
                _submit_torrent_addons()

            direct_priority_deadline = time.monotonic() + 1.5 if (has_direct_providers and torrent_stream_addons and not torrent_addons_submitted) else 0.0

            if resolve_future:
                futures.add(resolve_future)

            first_stream_at = None
            last_incremental_cb_at = 0.0
            timed_out_providers = []

            def _note_answer(provider, count):
                name = str((provider or {}).get("name") or "").strip()
                if not name:
                    return
                elapsed = time.time() - refresh_started_at
                if tier_gate is not None and name.casefold() in tier_gate.started:
                    # From when its tier started, not from the search's start.
                    elapsed = time.monotonic() - tier_gate.started[name.casefold()]
                prev = provider_answers.get(name)
                if prev:
                    count, elapsed = prev[0] + count, min(prev[1], elapsed)
                provider_answers[name] = (count, elapsed, False)
                _slog(f"  {name}: {count} stream(s) in {elapsed:.1f}s")

            def _opened_tiers_answered():
                for f in futures:
                    if f is resolve_future:
                        return False
                    provider = future_to_addon.get(f, (None, None))[0] or {}
                    if tier_gate.is_open(provider.get("name")):
                        return False
                return True

            while futures:
                if abort_event and abort_event.is_set():
                    return []

                if tier_gate is not None and tier_gate.step(bool(all_raw_streams), _opened_tiers_answered()):
                    print(f"[STREAM DEBUG] tier search: starting tier {tier_gate.opened + 1} of {tier_gate.count}")
                    _slog(f"tier {tier_start + tier_gate.opened + 1} started: " + ", ".join(
                        sorted(n for n, rel in tier_of.items() if rel == tier_gate.opened)))

                if not torrent_addons_submitted and torrent_stream_addons:
                    has_direct_streams = any(is_direct_stream(s) for s in all_raw_streams)
                    deadline_passed = (time.monotonic() >= direct_priority_deadline)
                    all_direct_done = all(f.done() for f in future_to_addon.keys() if f != resolve_future)
                    if has_direct_streams or deadline_passed or all_direct_done:
                        _submit_torrent_addons()

                if all_raw_streams and first_stream_at is None:
                    first_stream_at = time.monotonic()

                active_deadline = collection_deadline
                resolve_pending = bool(resolve_future and resolve_future in futures)
                plugin_pending = bool(plugin_futures & futures)
                if (
                    first_stream_at is not None
                    and not resolve_pending
                    and not plugin_pending
                    and (torrent_addons_submitted or not torrent_stream_addons)
                ):
                    # After the first stream, the rest get the user's provider
                    # timeout (Preferences → Provider Request Timeout), not a
                    # fixed grace that could cut off slower providers.
                    active_deadline = min(collection_deadline, first_stream_at + float(provider_timeout))

                if not torrent_addons_submitted and torrent_stream_addons:
                    wait_timeout = max(0.0, min(direct_priority_deadline - time.monotonic(), active_deadline - time.monotonic()))
                else:
                    wait_timeout = max(0.0, active_deadline - time.monotonic())
                next_tier_at = tier_gate.next_open_at() if tier_gate is not None else None
                if next_tier_at is not None:
                    wait_timeout = min(wait_timeout, max(0.0, next_tier_at - time.monotonic()))

                done, futures = concurrent.futures.wait(futures, return_when=concurrent.futures.FIRST_COMPLETED, timeout=wait_timeout)
                if abort_event and abort_event.is_set():
                    return []
                if not done:
                    if not torrent_addons_submitted and torrent_stream_addons:
                        _submit_torrent_addons()
                        continue
                    if next_tier_at is not None and time.monotonic() < active_deadline:
                        continue  # time to start the next tier (top of the loop)
                    if tier_gate is not None:
                        tier_gate.cancel()
                    timed_out_providers = sorted({
                        str((future_to_addon[f][0] or {}).get("name") or "Unknown")
                        for f in futures if f in future_to_addon
                        and (tier_gate is None or tier_gate.is_open((future_to_addon[f][0] or {}).get("name")))
                    })
                    for name in timed_out_providers:
                        if name not in provider_answers:
                            provider_answers[name] = (0, time.time() - refresh_started_at, True)
                    print(f"[STREAM DEBUG] provider collection timed out pending={len(futures)} providers={timed_out_providers!r}")
                    _slog("timed out waiting for: " + ", ".join(timed_out_providers))
                    break

                batch_new_streams = False
                batch_last_addon = None
                for future in done:
                    if future == resolve_future:
                        try:
                            resolved_ids = future.result() or []
                            latest_resolved_ids = resolved_ids
                            if resolved_ids:
                                from .tmdb_helper import _decode_provider_item_id
                                is_encoded_id = bool(_decode_provider_item_id(imdb_id))
                                target_addons = all_stream_addons if torrent_addons_submitted else direct_stream_addons
                                for addon in target_addons:
                                    if abort_event and abort_event.is_set():
                                        return []
                                    m_url = addon.get("manifest_url", "")
                                    # Never query an addon twice for the same media item!
                                    if m_url in queried_addon_urls:
                                        continue
                                    for cur_id in resolved_ids:
                                        if has_stream_resource(addon, media_type=actual_media, item_id=cur_id):
                                            print(f"[STREAM DEBUG] resolved ID accepted addon={addon.get('name')!r} id={cur_id!r}")
                                            new_fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, cur_id)
                                            future_to_addon[new_fut] = (addon, cur_id)
                                            queried_addon_urls.add(m_url)
                                            futures.add(new_fut)
                                            break
                                if is_encoded_id:
                                    canonical_id = next(
                                        (str(i) for i in resolved_ids if str(i).startswith("tt")),
                                        None,
                                    )
                                    if canonical_id and canonical_id != imdb_id and canonical_id not in alias_cache_ids:
                                        alias_cache_ids.append(canonical_id)

                            if plugin_scrapers and len(queried_plugin_ids) < len(plugin_scrapers):
                                resolved_tmdb = None
                                for cand in (resolved_ids or []):
                                    s_cand = str(cand)
                                    if s_cand.startswith("tmdb:"):
                                        resolved_tmdb = s_cand.split("tmdb:", 1)[1].split(":", 1)[0]
                                        if resolved_tmdb.isdigit():
                                            break
                                        resolved_tmdb = None
                                    elif s_cand.isdigit():
                                        resolved_tmdb = s_cand
                                        break
                                if not resolved_tmdb:
                                    resolved_tmdb = known_tmdb_id or tmdb_helper.resolve_tmdb_id_for_kind(
                                        imdb_id, actual_media, title, year=expected_year
                                    )
                                plugin_target_id = resolved_tmdb or (
                                    imdb_id if isinstance(imdb_id, str) and imdb_id.startswith("tt") else None
                                )
                                if plugin_target_id:
                                    for scraper in plugin_scrapers:
                                        if scraper.get("id") not in queried_plugin_ids:
                                            if abort_event and abort_event.is_set():
                                                return []
                                            print(f"[STREAM DEBUG] resolved ID accepted plugin={scraper.get('name')!r} target_id={plugin_target_id!r}")
                                            new_fut = executor.submit(_job(scraper.get("name"), fetch_from_plugin), scraper, plugin_target_id)
                                            future_to_addon[new_fut] = (scraper, plugin_target_id)
                                            queried_plugin_ids.add(scraper.get("id"))
                                            futures.add(new_fut)
                                            plugin_futures.add(new_fut)
                        except Exception as e:
                            print(f"Error resolving IDs: {e}")
                    else:
                        addon_obj = None
                        try:
                            addon_orig_info = future_to_addon.get(future, (None, None))
                            addon_obj = addon_orig_info[0] if addon_orig_info else None
                            addon_name, streams = future.result()
                            if tier_gate is not None and streams is stream_tiers.NOT_ASKED:
                                continue  # its tier never started
                            if (
                                isinstance(addon_obj, dict)
                                and is_non_anime_media_request
                                and plugins.scraper_is_anime_only(addon_obj)
                            ):
                                before_type_filter = len(streams or [])
                                streams = [s for s in (streams or []) if is_torrent_stream(s)]
                                if len(streams) != before_type_filter:
                                    print(
                                        f"[STREAM DEBUG] removed direct output from anime-only Nuvio scraper "
                                        f"provider={addon_name!r} count={before_type_filter - len(streams)}"
                                    )
                            requested_id = addon_orig_info[1] if addon_orig_info else None
                            if streams and addon_owns_item_id(addon_obj, requested_id):
                                # Asked for its own id (CNCVerse "cnc:..."): these
                                # are this card's streams. The title check would
                                # drop them for a card named "Title [Hindi]" when
                                # the files read "Title.1080p.Hindi".
                                streams = [
                                    dict(s, own_page=True) if isinstance(s, dict) else s
                                    for s in streams
                                ]
                            if streams and addon_obj and addon_obj.get("id"):
                                streams = _filter_mismatched_movie_streams(streams, allow_html_probe=True)
                            else:
                                streams = _filter_mismatched_movie_streams(streams, allow_html_probe=False)
                            _note_answer(addon_obj, len(streams or []))
                            if (streams and tier_gate is not None and not tier_gate.satisfied
                                    and (stream_tiers.has_media(streams) if tiering.get("goal") == "new"
                                         else tier_gate.note_preferred(streams, tiering.get("title_language") or ""))):
                                tier_gate.mark_satisfied()
                                print(f"[STREAM DEBUG] tier search: enough preferred streams with {addon_name!r}; "
                                      f"tiers after {tier_gate.opened + 1} of {tier_gate.count} not asked")
                                _slog(f"{'new' if tiering.get('goal') == 'new' else 'preferred'} stream from {addon_name}: tiers after "
                                      f"{tier_start + tier_gate.opened + 1} not asked")
                            if streams:
                                # Successful response — clear any previous failure count for Stremio addons
                                if addon_obj and addon_obj.get("manifest_url") and not addon_obj.get("raw_id"):
                                    _record_addon_success(addon_obj.get("manifest_url", ""))
                                added_any = False
                                for s in streams:
                                    if check_stream_rate_limit_warning(s):
                                        continue
                                    s = dict(s) if isinstance(s, dict) else s
                                    if not s.get("addon_name"):
                                        s["addon_name"] = addon_name
                                    all_raw_streams.append(s)
                                    added_any = True
                                if added_any:
                                    batch_new_streams = True
                                    batch_last_addon = addon_name
                                if not torrent_addons_submitted and torrent_stream_addons and any(is_direct_stream(s) for s in streams):
                                    _submit_torrent_addons()
                        except Exception as e:
                            _note_answer(addon_obj, 0)
                            print(f"[STREAM DEBUG] addon future failed addon={addon_obj.get('name') if addon_obj else 'Unknown'!r}: {type(e).__name__}: {e}")

                if batch_new_streams and futures and callback and not (abort_event and abort_event.is_set()):
                    now_mono = time.monotonic()
                    if last_incremental_cb_at == 0.0 or (now_mono - last_incremental_cb_at) >= 0.35:
                        last_incremental_cb_at = now_mono
                        current_parsed = process_raw_streams(list(all_raw_streams), season=season, episode=episode, ep_title=ep_title, title=title, expected_year=expected_year, preferred_provider=route_provider_name, title_is_adult=route_title_is_adult)
                        print(f"[STREAM DEBUG] incremental results addon={batch_last_addon!r} raw_total={len(all_raw_streams)} parsed_cards={len(current_parsed)}")
                        if source_scope:
                            current_scope = [s for s in current_parsed if _stream_matches_source_scope(s, source_scope)]
                            preserved_scope = [s for s in usable_cached if not _stream_matches_source_scope(s, source_scope)]
                            callback(preserved_scope + current_scope, is_cached=False, is_complete=False)
                        else:
                            callback(current_parsed, is_cached=False, is_complete=False)
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            if tier_gate is not None:
                tier_gate.cancel()  # requests of tiers never started return at once
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        if tier_gate is not None:
            asked = {n for n, rel in tier_of.items() if rel <= tier_gate.opened}
            tier_names = asked
            tier_not_asked = [n for n, _k in tier_eligible if str(n).strip().casefold() not in asked]
            tiering["opened_to"] = tier_start + tier_gate.opened + 1
        if provider_answers and not (abort_event and abort_event.is_set()):
            try:
                from . import stream_tiers
                stream_tiers.record_search(provider_answers)
            except Exception as e:
                print(f"[STREAM DEBUG] provider stats not recorded: {e}")

    # Cancellation invalidates persistence as well as UI callbacks. The HTTP
    # workers may finish in the background, but an obsolete request must not
    # mutate the cache after a newer item/source has been selected.
    if abort_event and abort_event.is_set():
        print(f"[STREAM DEBUG] cache write skipped: request cancelled id={imdb_id!r}")
        return []

    parsed_streams = process_raw_streams(all_raw_streams, season=season, episode=episode, ep_title=ep_title, title=title, expected_year=expected_year, preferred_provider=route_provider_name, title_is_adult=route_title_is_adult)
    selected_scope_streams = None
    other_scope_streams = []
    if source_scope:
        selected_scope_streams = [s for s in parsed_streams if _stream_matches_source_scope(s, source_scope)]
        # A scoped refresh still asks every provider, so the other source
        # category is refreshed too. Keep it instead of throwing it away:
        # otherwise switching Direct/Torrents afterwards shows an empty list
        # (and provider dropdown) until the user reloads the page.
        other_scope_streams = [s for s in parsed_streams if not _stream_matches_source_scope(s, source_scope)]
        preserved_scope = [s for s in usable_cached if not _stream_matches_source_scope(s, source_scope)]
        merged_other = _merge_parsed_streams(other_scope_streams, preserved_scope)
        final_streams = merged_other + selected_scope_streams if (merged_other or selected_scope_streams) else []
    else:
        final_streams = parsed_streams
    print(f"[STREAM DEBUG] collection finished raw_cards={len(all_raw_streams)} parsed_cards={len(final_streams or [])} cached_fallback={bool(not final_streams and cached)}")

    if final_streams:
        if source_scope:
            if selected_scope_streams:
                if other_scope_streams and not provider_scope:
                    # Both categories came back from this all-provider pass, so
                    # persist a complete result and let the page keep the other
                    # category ready for an instant source switch.
                    merged_streams = database.save_cached_streams_full(
                        cache_key, direct_source_cache_key, torrent_source_cache_key,
                        final_streams, started_at=refresh_started_at, abort_event=abort_event,
                    )
                else:
                    merged_streams = database.save_cached_streams_partial(
                        cache_key, source_cache_key, selected_scope_streams, source_scope,
                        started_at=refresh_started_at, abort_event=abort_event,
                        preserved_streams=usable_cached,
                    )
                if abort_event and abort_event.is_set():
                    return []
                if merged_streams is not None:
                    final_streams = merged_streams
        else:
            merged_streams = database.save_cached_streams_full(
                cache_key, direct_source_cache_key, torrent_source_cache_key,
                final_streams, started_at=refresh_started_at, abort_event=abort_event,
            )
            if abort_event and abort_event.is_set():
                return []
            if merged_streams is not None:
                final_streams = merged_streams
        for alias_id in alias_cache_ids[:1]:
            alias_key = get_stream_cache_key(alias_id, media_type, season, episode) + provider_cache_suffix
            if alias_key != cache_key:
                if source_scope:
                    if selected_scope_streams:
                        if other_scope_streams and not provider_scope:
                            database.save_cached_streams_full(
                                alias_key, alias_key + ":source:direct", alias_key + ":source:torrent",
                                final_streams, started_at=refresh_started_at, abort_event=abort_event,
                            )
                        else:
                            database.save_cached_streams_partial(
                                alias_key, alias_key + ":source:" + source_scope,
                                selected_scope_streams, source_scope,
                                started_at=refresh_started_at, abort_event=abort_event,
                                preserved_streams=usable_cached,
                            )
                else:
                    database.save_cached_streams_full(
                        alias_key, alias_key + ":source:direct", alias_key + ":source:torrent",
                        final_streams, started_at=refresh_started_at, abort_event=abort_event,
                    )
        final_streams = [
            stream for stream in final_streams
            if _is_cached_torrent_stream(stream)
            or not database.is_stream_stale(stream, max_age_seconds=1800)
        ]
        if not provider_scope and not (abort_event and abort_event.is_set()):
            gaps = timed_out_providers
            if tier_names is not None:
                # Providers of tiers not asked yet stay gaps, so "Search all"
                # asks them; this round's answered providers are filled.
                gaps = sorted(
                    {g for g in all_cache_gaps if str(g).strip().casefold() not in tier_names}
                    | set(tier_not_asked) | set(timed_out_providers)
                )
            database.save_stream_cache_gaps(cache_key, gaps, refresh_started_at)
        print(f"[STREAM DEBUG] saved {len(final_streams)} cards to cache key={cache_key!r} aliases={alias_cache_ids[:1]!r}")

    result_to_deliver = final_streams if final_streams else usable_cached
    _slog(
        f"done: {len(result_to_deliver or [])} card(s), {len(provider_answers)} provider(s) answered"
        + (f", {len(tier_not_asked)} not asked" if tier_names is not None else "")
    )
    if callback:
        print(f"[STREAM DEBUG] final callback cards={len(result_to_deliver or [])} cached={bool(not final_streams and cached)} complete=True")
        callback(result_to_deliver, is_cached=bool(not final_streams and cached), is_complete=True)

    return result_to_deliver


def get_user_preferred_languages():
    """Retrieve user preferred subtitle languages string from settings."""
    try:
        from .app_settings import settings
        pref_langs_str = settings.get_string("subtitle-languages")
    except Exception:
        pref_langs_str = ""

    return pref_langs_str or ""

def _parse_preferred_languages():
    """Return the user's subtitle language preferences, defaulting to English."""
    pref = get_user_preferred_languages()
    raw_langs = [l.strip().lower() for l in pref.replace(";", ",").split(",") if l.strip()]
    return raw_langs or ["en", "eng", "english"]


def find_best_subtitle_track(tracks, preferred_langs=None, only_embedded=False):
    """
    Find the best subtitle track from tracks according to:
    1. Language preference order (from user settings or argument)
    2. Dialogue priority (standard dialogue preferred over SDH in the same language)
    3. Full dialogue over forced subtitles
    4. Default track flag
    5. Track ID order
    Returns the best track dict, or None if no acceptable track is found.
    """
    if not tracks:
        return None

    if preferred_langs is None:
        raw_langs = _parse_preferred_languages()
    elif isinstance(preferred_langs, str):
        raw_langs = [l.strip().lower() for l in preferred_langs.replace(";", ",").split(",") if l.strip()]
        raw_langs = raw_langs or ["en", "eng", "english"]
    else:
        raw_langs = [str(l).strip().lower() for l in preferred_langs if str(l).strip()]
        raw_langs = raw_langs or ["en", "eng", "english"]

    rank_sets = _build_language_rank_sets(raw_langs)

    candidates = []
    for track in tracks:
        if not isinstance(track, dict) or track.get("type") != "sub":
            continue
        if only_embedded and track.get("external"):
            continue

        raw_sub_lang = str(track.get("lang") or "").lower().strip()
        sub_lang_clean = raw_sub_lang.split("-")[0].split("_")[0]
        track_title = str(track.get("title") or "").lower()
        sdh = is_sdh_track(track)
        is_forced = bool(track.get("forced"))
        is_default = bool(track.get("default"))
        track_id = int(track.get("id", 0))

        matched_rank = 999
        for idx, rset in enumerate(rank_sets):
            if raw_sub_lang in rset or sub_lang_clean in rset:
                matched_rank = idx
                break
            for item in rset:
                if len(item) >= 3 and re.search(r"\b" + re.escape(item) + r"\b", track_title):
                    matched_rank = idx
                    break
                elif len(item) == 2 and re.search(r"[\(\[\{\s]" + re.escape(item) + r"[\)\]\}\s]", f" {track_title} "):
                    matched_rank = idx
                    break
            if matched_rank < 999:
                break

        # Fallback for undetermined / missing language tags
        if matched_rank == 999 and (not raw_sub_lang or raw_sub_lang in ["und", "unk", "unknown"]):
            if not sdh:
                matched_rank = 500
            elif is_default:
                matched_rank = 501
            else:
                matched_rank = 502

        if matched_rank < 999:
            score = (matched_rank, 1 if sdh else 0, 1 if is_forced else 0, 0 if is_default else 1, track_id)
            candidates.append((score, track))

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]

# The bundled OpenSubtitles addon's older endpoints still answer with tracks
# v3 lacks. They are queried only while that addon is enabled.
_OPENSUBTITLES_LEGACY_BASES = ("https://subtitles.strem.io", "https://opensubtitles.strem.io")


def _is_opensubtitles_addon(addon):
    return (addon.get("id") == "org.stremio.opensubtitlesv3"
            or "opensubtitles-v3.strem.io" in str(addon.get("manifest_url", "")).lower())


def _subtitle_sources(media_type, item_id, sub_path):
    """(source name, url) for each enabled addon serving subtitles for this item.
    Nothing is built in: with every subtitles addon off, nothing is queried."""
    sources = []
    seen = set()

    def _add(name, url):
        if url not in seen:
            seen.add(url)
            sources.append((name, url))

    try:
        addons = database.get_addons()
    except Exception:
        return sources
    for addon in addons:
        try:
            if not has_subtitles_resource(addon, media_type=media_type, item_id=item_id):
                continue
        except Exception:
            continue
        base_url = addon.get("url", "") or addon.get("manifest_url", "")
        base_url = base_url.rsplit("/manifest.json", 1)[0]
        if not base_url:
            continue
        name = addon.get("name") or "Addon"
        _add(name, f"{base_url}/subtitles/{sub_path}")
        if _is_opensubtitles_addon(addon):
            for legacy in _OPENSUBTITLES_LEGACY_BASES:
                _add("OpenSubtitles", f"{legacy}/subtitles/{sub_path}")
    return sources


def has_subtitle_addons():
    """True when at least one enabled addon serves subtitles, online or not:
    an addon that is merely unreachable is still switched on."""
    def _serves_subtitles(addon):
        if not isinstance(addon, dict) or not addon.get("enabled", True):
            return False
        return any((r if isinstance(r, str) else (r or {}).get("name", "")) == "subtitles"
                   for r in addon.get("resources") or [])
    try:
        return any(_serves_subtitles(a) for a in database.get_addons())
    except Exception:
        return False


def get_subtitles(imdb_id, media_type="movie", season=None, episode=None, stream_subtitles=None, title=None):
    all_subs = []
    if stream_subtitles and isinstance(stream_subtitles, list):
        for s in stream_subtitles:
            if isinstance(s, dict) and s.get("url"):
                all_subs.append(s)

    resolved_imdb = resolve_to_imdb_id(imdb_id, media_type, title=title) if (imdb_id or title) else None
    
    actual_media = "series" if media_type in ["series", "tv", "anime"] else media_type
    if season is not None and episode is not None:
        actual_media = "series"

    pref_langs = _parse_preferred_languages()
    rank_sets = _build_language_rank_sets(pref_langs)
    # Subtitles are filtered by language below, so the preference must be part
    # of the key. Otherwise a list fetched for one language is replayed
    # unfiltered after the preference changes.
    lang_key = re.sub(r"[^a-z0-9._-]+", "_", "-".join(pref_langs)) or "default"

    urls_to_try = []
    if resolved_imdb and str(resolved_imdb).startswith("tt"):
        clean_imdb = str(resolved_imdb).split(":")[0]
        if actual_media == "series" and season is not None and episode is not None:
            sub_path = f"series/{clean_imdb}:{int(season)}:{int(episode)}.json"
        else:
            sub_path = f"movie/{clean_imdb}.json"
        urls_to_try = [u for _, u in _subtitle_sources(actual_media, resolved_imdb, sub_path)]

    # The enabled sources are part of the key too, so turning a subtitles
    # addon off does not keep replaying its tracks from the cache.
    sources_key = hashlib.sha1("\n".join(sorted(urls_to_try)).encode("utf-8")).hexdigest()[:10]
    cache_key = f"subs_{resolved_imdb or imdb_id}_{actual_media}_{season}_{episode}_{lang_key}_{sources_key}"
    if not stream_subtitles:
        cached = database.get_cached_subtitles(cache_key, max_age_hours=24)
        if cached is not None:
            # Re-filter even cached rows: older builds cached unfiltered lists.
            cached = _filter_subtitles_by_language(cached, rank_sets)
            if cached:
                return cached

    if urls_to_try:
        def _fetch_sub_url(sub_url):
            try:
                req = urllib.request.Request(
                    sub_url,
                    headers={
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                        'Accept-Encoding': 'gzip, deflate'
                    }
                )
                with urllib.request.urlopen(req, timeout=3.5, context=_SSL_CONTEXT) as response:
                    raw_data = response.read(_SUBTITLE_MAX_DOWNLOAD_BYTES + 1)
                    if len(raw_data) > _SUBTITLE_MAX_DOWNLOAD_BYTES:
                        return []
                    encoding = response.headers.get("Content-Encoding", "").lower()
                    if encoding == "gzip" or raw_data.startswith(b"\x1f\x8b"):
                        try:
                            raw_data = _decompress_capped(raw_data, 16 + zlib.MAX_WBITS, _SUBTITLE_MAX_DECODED_BYTES)
                        except zlib.error:
                            pass
                    data = json.loads(raw_data.decode('utf-8'))
                    return data.get("subtitles", [])
            except urllib.error.HTTPError as e:
                try:
                    e.close()
                except Exception:
                    pass
                logging.debug(f"HTTP error {e.code} fetching subtitles from {sub_url}")
                return []
            except Exception as e:
                logging.debug(f"Error fetching subtitles from {sub_url}: {e}")
                return []

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(urls_to_try), 6)) as executor:
                fut_to_url = {executor.submit(_fetch_sub_url, u): u for u in urls_to_try}
                try:
                    for fut in concurrent.futures.as_completed(fut_to_url, timeout=4.0):
                        try:
                            items = fut.result()
                            if items:
                                all_subs.extend(items)
                        except Exception:
                            pass
                except concurrent.futures.TimeoutError:
                    pass
        except RuntimeError as e:
            if "shutdown" not in str(e).lower() and "interpreter" not in str(e).lower():
                raise

    # Deduplicate subtitles by URL to prevent loading identical tracks multiple times
    seen_urls = set()
    unique_subs = []
    for s in all_subs:
        url = s.get("url")
        if url:
            if url not in seen_urls:
                seen_urls.add(url)
                unique_subs.append(s)
        else:
            unique_subs.append(s)
    all_subs = unique_subs

    # Never surface a language the user did not ask for. Returning every
    # subtitle when nothing matched made the app select (and cache) arbitrary
    # tracks, e.g. Bengali for a user who prefers English.
    res_list = _filter_subtitles_by_language(all_subs, rank_sets)
    if res_list:
        database.save_cached_subtitles(cache_key, res_list)
    return res_list


def search_subtitles_online(query="", imdb_id=None, media_type="movie", season=None, episode=None):
    """
    Search the enabled subtitle addons (OpenSubtitles is one, on by default)
    for subtitles without language filtering.
    Returns a list of subtitle dicts with metadata:
    {
        'id': ...,
        'url': ...,
        'lang': ...,
        'lang_name': ...,
        'file_name': ...,
        'release_name': ...,
        'fps': ...,
        'format': ...,
        'source': ...,
    }
    """
    clean_imdb = None
    if imdb_id and str(imdb_id).startswith("tt"):
        clean_imdb = str(imdb_id).split(":")[0]
    elif imdb_id:
        clean_imdb = resolve_to_imdb_id(imdb_id, media_type, title=query)

    actual_media = "series" if media_type in ["series", "tv", "anime"] else (media_type or "movie")
    if season is not None and episode is not None:
        actual_media = "series"

    # If we still do not have a valid IMDb ID (tt...), search Cinemeta by query
    if (not clean_imdb or not str(clean_imdb).startswith("tt")) and query:
        clean_query = re.sub(r'[\(\[\{].*?[\)\]\}]', '', str(query))
        clean_query = re.sub(r'\b(19\d\d|20\d\d)\b.*', '', clean_query)
        clean_query = re.sub(r'[sS]\d+[eE]\d+.*', '', clean_query)
        clean_query = re.sub(r'\b(480p|720p|1080p|2160p|4k|bluray|web-dl|webrip|x264|x265|hevc)\b.*', '', clean_query, flags=re.IGNORECASE)
        clean_query = clean_query.replace(".", " ").replace("_", " ").strip()
        if not clean_query:
            clean_query = str(query).strip()

        search_types = [actual_media, "series" if actual_media == "movie" else "movie"]
        for stype in search_types:
            try:
                c_url = f"https://v3-cinemeta.strem.io/catalog/{stype}/top/search={urllib.parse.quote(clean_query, safe='')}.json"
                data = _get_cached_request(c_url, max_age_hours=2, timeout=4.0)
                metas = data.get("metas", []) if isinstance(data, dict) else []
                if metas and metas[0].get("id", "").startswith("tt"):
                    clean_imdb = metas[0]["id"]
                    if stype == "series":
                        actual_media = "series"
                    break
            except Exception as e:
                logging.debug(f"Cinemeta subtitle search error: {e}")

    if not clean_imdb or not str(clean_imdb).startswith("tt"):
        logging.warning(f"Could not resolve valid IMDb ID for subtitles query='{query}', imdb_id='{imdb_id}'")
        return []

    clean_imdb = str(clean_imdb).split(":")[0]
    if actual_media == "series" and season is not None and episode is not None:
        sub_path = f"series/{clean_imdb}:{int(season)}:{int(episode)}.json"
    else:
        sub_path = f"movie/{clean_imdb}.json"

    urls_to_try = _subtitle_sources(actual_media, clean_imdb, sub_path)
    if not urls_to_try:
        logging.info("No subtitles addon is enabled; skipping the online subtitle search")
        return []

    def _fetch_sub_url(source_name, sub_url):
        try:
            data = _get_cached_request(sub_url, max_age_hours=24, timeout=4.5)
            items = data.get("subtitles", []) if isinstance(data, dict) else []
            for it in items:
                if isinstance(it, dict):
                    it["_source"] = source_name
            return items
        except Exception as e:
            logging.debug(f"Error fetching subtitles from {sub_url}: {e}")
            return []

    raw_subs = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(urls_to_try), 6)) as executor:
            fut_to_info = {executor.submit(_fetch_sub_url, s_name, u): (s_name, u) for s_name, u in urls_to_try}
            try:
                for fut in concurrent.futures.as_completed(fut_to_info, timeout=5.0):
                    try:
                        items = fut.result()
                        if items:
                            raw_subs.extend(items)
                    except Exception:
                        pass
            except concurrent.futures.TimeoutError:
                pass
    except RuntimeError as e:
        if "shutdown" not in str(e).lower() and "interpreter" not in str(e).lower():
            raise

    seen_urls = set()
    results = []
    for s in raw_subs:
        url = s.get("url")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        lang_code = s.get("lang") or "und"
        file_name = s.get("subtitleFileName") or ""
        release_name = s.get("movieReleaseName") or s.get("name") or file_name or "Subtitle"
        fps = s.get("fpsMilli")
        fps_str = f"{fps / 1000:.3f}".rstrip('0').rstrip('.') + " fps" if fps else ""
        source = s.get("_source", "Addon")

        results.append({
            "id": s.get("id", str(len(results) + 1)),
            "url": url,
            "lang": lang_code,
            "lang_name": get_language_name(lang_code),
            "file_name": file_name,
            "release_name": release_name,
            "fps": fps_str,
            "format": s.get("format", "SRT"),
            "source": source,
        })

    return results


def _fetch_subtitle_bytes(sub_url):
    """Download a subtitle body with scheme and size limits. Raises on error."""
    if not _is_remote_http_url(sub_url):
        raise ValueError("subtitle URL must be http(s)")
    req = urllib.request.Request(
        sub_url,
        headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept-Encoding': 'gzip, deflate'
        }
    )
    with urllib.request.urlopen(req, timeout=10, context=_SSL_CONTEXT) as response:
        data = response.read(_SUBTITLE_MAX_DOWNLOAD_BYTES + 1)
        if len(data) > _SUBTITLE_MAX_DOWNLOAD_BYTES:
            raise ValueError("subtitle download exceeds size limit")
        encoding = response.headers.get("Content-Encoding", "").lower()
    if encoding == "gzip" or data.startswith(b"\x1f\x8b"):
        try:
            data = _decompress_capped(data, 16 + zlib.MAX_WBITS, _SUBTITLE_MAX_DECODED_BYTES)
        except zlib.error as ge:
            logging.debug(f"Gzip decompression error: {ge}")
    elif encoding == "deflate":
        try:
            data = _decompress_capped(data, zlib.MAX_WBITS, _SUBTITLE_MAX_DECODED_BYTES)
        except zlib.error:
            try:
                data = _decompress_capped(data, -zlib.MAX_WBITS, _SUBTITLE_MAX_DECODED_BYTES)
            except zlib.error:
                pass
    return data


def download_subtitle(sub_url, filename):
    sub_dir = os.path.join(database.CONFIG_DIR, "subtitles")
    os.makedirs(sub_dir, exist_ok=True)

    if not filename.endswith('.srt') and not filename.endswith('.vtt'):
        filename += '.srt'

    filename = "".join([c for c in filename if c.isalpha() or c.isdigit() or c in (' ', '-', '_', '.')]).rstrip()
    file_path = os.path.join(sub_dir, filename)

    try:
        _write_file_atomically(file_path, _fetch_subtitle_bytes(sub_url))
        return file_path
    except urllib.error.HTTPError as e:
        logging.debug(f"HTTP Error {e.code} downloading subtitle")
        try:
            e.close()
        except Exception:
            pass
        return None
    except Exception as e:
        logging.debug(f"Error downloading subtitle: {e}")
        return None

def download_subtitle_to_path(sub_url, file_path):
    dir_name = os.path.dirname(file_path)
    base_name = os.path.basename(file_path)
    base_name = "".join([c for c in base_name if c.isalpha() or c.isdigit() or c in (' ', '-', '_', '.', '(', ')', '[', ']')]).rstrip()

    file_path = os.path.join(dir_name, base_name)
    os.makedirs(dir_name, exist_ok=True)

    try:
        _write_file_atomically(file_path, _fetch_subtitle_bytes(sub_url))
        return file_path
    except urllib.error.HTTPError as e:
        logging.debug(f"HTTP Error {e.code} downloading subtitle")
        try:
            e.close()
        except Exception:
            pass
        return None
    except Exception as e:
        logging.debug(f"Error downloading subtitle: {e}")
        return None
