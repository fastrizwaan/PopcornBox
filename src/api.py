import urllib.request
import urllib.parse
import urllib.error
import os
import time
import logging
from . import database
from . import tmdb_helper
from . import plugins
from .tmdb_helper import resolve_to_imdb_id, resolve_all_provider_ids, TMDB_GENRES, fetch_tmdb_standalone_metadata, is_future_item, is_hidden_unreleased
import concurrent.futures
import threading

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
    item_age_certification,  # noqa: F401
    needs_rating_lookup,  # noqa: F401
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


# Moved out of this module. Re-exported because code here, other modules,
# tests, or the new modules themselves (as _api.<name>) reach them here.
from .api_dns import (  # noqa: F401
    _doh_resolve,
    _DOH_NOT_POISONED,
    _is_dns_poisoned,
    ascii_url,
    _doh_fetch,
)
from .api_requests import (  # noqa: F401
    METADATA_CACHE_HOURS,
    _DISK_CACHE_PRUNE_LOCK,
    _MEM_CACHE,
    _MEM_CACHE_LOCK,
    _MEM_CACHE_MAX_ITEMS,
    _OFFLINE_HOSTS,
    _OFFLINE_HOST_FAIL_COUNT,
    _OFFLINE_HOSTS_LOCK,
    _PROVIDER_HOST_LOCKS,
    _PROVIDER_LAST_REQUEST_TIME,
    _PROVIDER_COOLDOWNS,
    _PROVIDER_COOLDOWN_REASONS,
    _PROVIDER_NOT_BEFORE,
    _STREAM_URL_CACHE,
    _STREAM_URL_CACHE_LOCK,
    _STREAM_URL_CACHE_TTL,
    _REFRESH_RESULT_CACHE,
    _REFRESH_RESULT_CACHE_LOCK,
    _REFRESH_RESULT_TTL,
    _REFRESH_EMPTY_TTL,
    _REQUEST_INFLIGHT,
    _REQUEST_INFLIGHT_LOCK,
    _CATALOG_MIN_INTERVAL,
    _CATALOG_SLOT_WAIT,
    _CATALOG_HOST_PERMITS,
    _CATALOG_429_COOLDOWN,
    _TMDB_API_HOST,
    _TMDB_HOST_PERMITS,
    catalog_window_permits,
    _IMAGE_MIN_INTERVAL,
    _IMAGE_SLOT_WAIT,
    _IMAGE_HOST_PERMITS,
    is_provider_in_cooldown,
    get_provider_cooldown_remaining,
    get_provider_cooldown_reason,
    set_provider_cooldown,
    clear_provider_cooldown,
    _get_cached_stream_url,
    _acquire_provider_slot,
    _FOREGROUND_MAX_HOLD,
    background_requests,
    in_background_requests,
    run_in_background_requests,
    carry_request_priority,
    foreground_priority_active,
    _acquire_catalog_window,
    _acquire_image_window,
    _wait_before_provider_retry,
    _request_addon_streams,
    _is_host_marked_offline,
    wait_until_host_is_asked_again,
    _record_offline_host_failure,
    _get_cached_request_uncollapsed,
    _get_cached_request,
)
from .api_catalog_pages import (  # noqa: F401
    _OVERSIZED_CATALOGS,
    _is_oversized_response,
    _mark_oversized_catalog,
    _is_oversized_catalog,
    _MetaStreamParser,
    _store_cached_response,
    _stream_catalog_first_metas,
)
from .api_addon_health import (  # noqa: F401
    _ADDON_SESSION_FAILURES,
    _ADDON_SESSION_BLOCKED,
    _ADDON_ONLINE_LOCK,
    _ADDON_ONLINE_STATUS,
    _ADDON_HEALTH_MAX_ATTEMPTS,
    _ADDON_HEALTH_RETRY_DELAYS,
    _ADDON_HEALTH_CHECK_LOCK,
    _ADDON_HEALTH_SESSION_START,
    set_addon_online_status,
    _record_addon_failure,
    _record_addon_success,
    reset_addon_session_status,
    _merge_addon_health_locked,
    is_addon_online,
    check_addon_manifest_online,
    _cached_addon_manifest,
    _fetch_addon_manifest_live,
)
from .api_addon_resources import (  # noqa: F401
    get_addon_catalogs,
    fetch_addon_directory_catalog,
    has_meta_resource,
    has_stream_resource,
    is_stream_provider,
    is_catalog_provider,
    is_search_provider,
    get_search_addons,
    get_stream_addons,
    has_stream_addons,
    probe_addon_manifest_online,
    has_catalog_resource,
    has_subtitles_resource,
    is_catalog_browsable,
    filter_items_by_network,
    invalidate_catalogs_cache,
    get_available_catalogs,
)
from .api_items import (  # noqa: F401
    _normalized_search_tokens,
    _get_search_catalogs_for_addon,
    get_available_search_catalogs,
    fetch_items,
)
from .api_hydration import (  # noqa: F401
    _HYDRATION_QUEUE,
    _HYDRATION_BACKFILL_QUEUE,
    _HYDRATION_SEEN,
    _HYDRATION_LOCK,
    _promote_metadata_backfill,
    _run_metadata_hydration_worker,
    hydrate_missing_catalog_items,
    _save_and_return_meta,
)
from .api_routes import (  # noqa: F401
    addon_owns_item_id,
    answers_for_own_id,
    card_route_id,
    route_owner_own_id,
    _has_numbered_episodes,
    tmdb_alternative_titles,
    find_addon_title_ids,
    _route_owner_addon_meta,
    is_stand_in_title,
    _video_season,
    _SIBLING_SEASONS_CACHE,
    _route_owner_series_meta,
    set_as_posted,
    _verified_route_imdb,
)
from .api_details import (  # noqa: F401
    fetch_movie_details,
    fetch_trailer_link_fast,
)
from .api_stream_checks import (  # noqa: F401
    refresh_stream,
    get_torrents,
    _has_ffprobe,
    _ping_stream_url,
    _probe_url_returns_html,
    filter_non_media_html_streams,
    _DIRECT_FILE_SIZES,
    _declared_stream_bytes,
    drop_tiny_movie_files,
)
from .api_stream_search import (  # noqa: F401
    catalog_stream_plugin,
    CATALOG_PLUGIN_TIMEOUT,
    torrents_disabled,
    drop_torrent_streams,
    get_torrents_streamed,
    _get_torrents_streamed_all,
)
from .api_subtitles import (  # noqa: F401
    get_user_preferred_languages,
    _parse_preferred_languages,
    find_best_subtitle_track,
    has_subtitle_addons,
    get_subtitles,
    search_subtitles_online,
    download_subtitle,
    download_subtitle_to_path,
)

logger = logging.getLogger(__name__)


_SSL_CONTEXT = _create_ssl_context()

# Upper bounds for remote bodies that are decompressed in memory, so a small
# compressed response cannot expand into gigabytes (a "gzip bomb").
_SUBTITLE_MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
_SUBTITLE_MAX_DECODED_BYTES = 32 * 1024 * 1024
_MAX_DECODED_RESPONSE_BYTES = 64 * 1024 * 1024


# ---------------------------------------------------------------------------
# DNS-over-HTTPS (DoH) lookups where the network's DNS gives wrong addresses
# ---------------------------------------------------------------------------
# Some networks' DNS servers answer with another address than the host's
# own.  That IP either returns an HTTP block page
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


if os.environ.get("FLATPAK_ID"):
    BASE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "popcorn-box")
else:
    BASE_DIR = os.path.expanduser("~/.var/app/io.github.fastrizwaan.PopcornBox/cache/popcorn-box")
CACHE_DIR = os.path.join(BASE_DIR, 'api')
os.makedirs(CACHE_DIR, exist_ok=True)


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


_PROVIDER_STATE_LAST_PRUNE = 0.0
_STREAM_URL_CACHE_GENERATION = 0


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


_FOREGROUND_UNTIL = 0.0


def set_foreground_priority(active, hold=_FOREGROUND_MAX_HOLD):
    """Hold background work back while a search is loading (for at most
    ``hold`` seconds, so a search that never reports back cannot stall it)."""
    global _FOREGROUND_UNTIL
    _FOREGROUND_UNTIL = (time.time() + max(0.0, float(hold))) if active else 0.0


# --- Streaming catalog pages --------------------------------------------------
# Some addons ignore the page size and send their whole list on every request
# (one channel list: 1,700 channels, 1.3 MB, from any skip onwards). Waiting
# for all of it before showing anything took ~7 s on page 1, and every later
# page downloaded the rest of the list again only to keep 50 of it.
#
# Page 1 of such a catalog is now read as it arrives: the first page of metas is
# handed back as soon as it is parsed, and the download carries on in the
# background into the normal response cache, registered as the in-flight
# request for its URL so a later page waits for it instead of asking again.
# Catalogs seen to over-deliver are then paged locally from that one response.


_ADDON_HEALTH_CHECK_RUNNING = False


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


_HYDRATION_THREAD = None
_HYDRATION_BOOTSTRAP_DONE = False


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


# Pre-cache ffprobe availability once at module level
import shutil as _shutil
import subprocess as _subprocess


