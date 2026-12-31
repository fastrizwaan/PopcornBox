# api_requests.py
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

"""HTTP requests to addons and catalogs: the disk and memory response caches, offline hosts, per-host request slots and cooldowns, foreground/background priority, and the cached JSON/text request functions."""

import json
import urllib.request
import urllib.parse
import urllib.error
import os
import time
import hashlib
import logging
import socket
import threading
import contextlib
from . import provider_failures
from .net_utils import (
    _remember_bounded_host_state,
    _retry_after_seconds,
    _CancelCheckAsEvent,
    _get_provider_host,
)
from .stream_processing import (
    check_stream_rate_limit_warning,
    _get_stream_provider_options,
)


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


_DISK_CACHE_PRUNE_LOCK = threading.Lock()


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


# A 429 asking for a short pause is pacing, not an outage: an addon may answer
# "Retry-After: 5" to a second stream request within ~2 s. The host's requests
# then wait out the pause (_PROVIDER_NOT_BEFORE) and the request is retried; a
# cooldown would turn every lookup in the next 30 s into "no streams".
_SHORT_429_PAUSE_MAX = 15


# Details and catalog rows of the same addon can use up its next free moment,
# so a stream or details request may be told to wait more than once.
_SHORT_429_STREAM_RETRIES = 3


_PROVIDER_NOT_BEFORE = {}             # host -> earliest start for the next request


_STREAM_URL_CACHE = {}                # url -> (data, expiry_timestamp, write_generation)


_STREAM_URL_CACHE_LOCK = threading.Lock()


_STREAM_URL_CACHE_TTL = 900           # 15 minutes cache for identical stream URLs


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


def _back_off_429(url, headers, refused=0):
    """React to a 429 on a catalog, details or text request. A short pause
    only holds the host's next requests until then: a cooldown made the
    stream search of the title just opened return nothing. True when the
    request is worth repeating after that pause. A request already ``refused``
    before waits longer each time: some hosts name less time than they need."""
    host = _get_provider_host(url)
    pause = _short_429_pause(headers)
    if pause is not None:
        pause = min(15, pause * (1 + refused))
        _pause_provider_host(host, pause)
        logging.info(f"[Provider Protection] {host} asked for a pause of {pause}s")
        return True
    # Capped, so one header cannot stall the host for longer than half an hour.
    cooldown_secs = _retry_after_seconds(headers, default=_CATALOG_429_COOLDOWN, floor=30)
    set_provider_cooldown(url, duration_seconds=cooldown_secs, reason="HTTP 429 Too Many Requests")
    logging.warning(f"[Provider Protection] {host} returned HTTP 429. Backing off {cooldown_secs}s.")
    return False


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
        _api._prune_provider_state_locked(time.time())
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
        _api._prune_provider_state_locked(now)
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
        if _api.is_provider_in_cooldown(host):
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
        if _api.is_provider_in_cooldown(host):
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


def foreground_priority_active():
    return time.time() < _api._FOREGROUND_UNTIL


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
    with _api._acquire_provider_slot(
        host,
        min_interval=_TMDB_MIN_INTERVAL if is_tmdb else _CATALOG_MIN_INTERVAL,
        max_wait=_api._CATALOG_SLOT_WAIT if may_wait else 0.0,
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
    with _api._acquire_provider_slot(
        host,
        min_interval=_IMAGE_MIN_INTERVAL,
        max_wait=_api._IMAGE_SLOT_WAIT if may_wait else 0.0,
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
    provider_failures.note(None)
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
        cached_streams = _api._get_cached_stream_url(url)
        if cached_streams is not None:
            print(f"[STREAM DEBUG] request URL cache hit addon={addon_name!r} cards={len(cached_streams)}")
            return cached_streams

    if _api.is_provider_in_cooldown(host):
        rem = get_provider_cooldown_remaining(host)
        print(f"[STREAM DEBUG] request skipped addon={addon_name!r} host={host!r}: cooldown {rem}s")
        logging.info(f"[Provider Protection] Addon '{addon.get('name')}' ({host}) is in cooldown for {rem}s. Skipping request.")
        provider_failures.note(provider_failures.PAUSED)
        return []

    # 3. Acquire host slot (concurrency limit + polite delay of 600ms). Wait up
    # to the request timeout, not the default 4 s: a superseded lookup's HTTP
    # call (a series card first fetched as a film, then for S1E1) keeps the
    # slot until it answers, and giving up left the page with no streams.
    # That call ends within `timeout`; an abort still ends the wait at once.
    with _api._acquire_provider_slot(host, min_interval=0.6, timeout=timeout, abort_event=abort_event,
                                max_wait=timeout) as acquired:
        if not acquired:
            print(f"[STREAM DEBUG] request skipped addon={addon_name!r} host={host!r}: host slot unavailable or cancelled")
            return []

        # Re-check the cache once inside the slot: another thread may have
        # completed the identical request while this one waited for the slot.
        if not bypass_url_cache:
            cached_streams = _api._get_cached_stream_url(url)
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
            with urllib.request.urlopen(req, timeout=timeout, context=_api._SSL_CONTEXT) as response:
                print(f"[STREAM DEBUG] HTTP response addon={addon_name!r} status={getattr(response, 'status', 'unknown')}")
                data_str = response.read().decode('utf-8')
            if not data_str or not data_str.strip():
                print(f"[STREAM DEBUG] empty response body addon={addon_name!r}")
                _api._save_cached_stream_url(url, [], 600)
                return []
            data = json.loads(data_str)
            _api._record_addon_success(manifest_url)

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

            # An addon that also sent streams is not refusing: the notice is a
            # card of its own ("Hitting a limit? Open the settings").
            if warning_msg and not any(
                    isinstance(s, dict) and (s.get("url") or s.get("infoHash") or s.get("ytId")) for s in clean_streams):
                set_provider_cooldown(host, duration_seconds=300, reason=warning_msg)
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' returned rate-limit notice: '{warning_msg}'. Cooldown set for 300s.")

            # Negative caching: cache empty responses too so we don't spam addons that index 0 streams for this item
            _api._save_cached_stream_url(url, clean_streams, 900 if clean_streams else 600)

            return clean_streams

        except urllib.error.HTTPError as e:
            code = e.code
            provider_failures.note(provider_failures.from_http_status(code))
            pause = _short_429_pause(getattr(e, "headers", None)) if code == 429 else None
            if pause is not None and _attempt < _SHORT_429_STREAM_RETRIES and not (abort_event and abort_event.is_set()):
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
                    _api._record_addon_failure(manifest_url)
                retry_requested = False
            elif code == 402:
                # 402 Payment Required / Deployment Disabled (e.g. Vercel quota limit exceeded)
                set_provider_cooldown(host, duration_seconds=900, reason="HTTP 402 Payment Required (Quota Exceeded)")
                print(f"[STREAM DEBUG] HTTP 402 addon={addon_name!r} quota exceeded, cooldown 900s")
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' ({host}) returned HTTP 402. Cooldown set for 900s.")
                if not (abort_event and abort_event.is_set()):
                    _api._record_addon_failure(manifest_url)
                retry_requested = False
            elif code == 403:
                # 403 Forbidden / Cloudflare challenge / IP blocked
                set_provider_cooldown(host, duration_seconds=600, reason="HTTP 403 Forbidden (Blocked)")
                print(f"[STREAM DEBUG] HTTP 403 addon={addon_name!r} blocked, cooldown 600s")
                logging.warning(f"[Provider Protection] Provider '{addon.get('name')}' ({host}) returned HTTP 403. Cooldown set for 600s.")
                if not (abort_event and abort_event.is_set()):
                    _api._record_addon_failure(manifest_url)
                retry_requested = False
            elif code in (502, 503, 504):
                print(f"[STREAM DEBUG] HTTP {code} addon={addon_name!r}")
                if _attempt < retries and _api._wait_before_provider_retry(_attempt, abort_event):
                    retry_requested = True
                else:
                    set_provider_cooldown(host, duration_seconds=180, reason=f"HTTP {code} Server Overload")
                    if not (abort_event and abort_event.is_set()):
                        _api._record_addon_failure(manifest_url)
            elif code >= 500:
                print(f"[STREAM DEBUG] HTTP {code} addon={addon_name!r}")
                if _attempt < retries and _api._wait_before_provider_retry(_attempt, abort_event):
                    retry_requested = True
                elif not (abort_event and abort_event.is_set()):
                    _api._record_addon_failure(manifest_url)
            else:
                print(f"[STREAM DEBUG] HTTP {code} addon={addon_name!r}")
                if not (abort_event and abort_event.is_set()):
                    _api._record_addon_failure(manifest_url)
            try:
                e.close()
            except Exception:
                pass
        except urllib.error.URLError as e:
            # Retry over DoH after a wrong DNS answer (SSL handshake torn
            # down by the other IP) or a DNS failure / NXDOMAIN.
            reason_str = str(getattr(e, "reason", "")).lower()
            is_ssl = "unexpected_eof" in reason_str or "ssl" in reason_str
            is_dns = isinstance(getattr(e, "reason", None), socket.gaierror) or any(k in reason_str for k in ("getaddrinfo", "name or service", "nodename"))
            if host and (is_ssl or is_dns):
                try:
                    parsed_host = urllib.parse.urlparse(url).hostname
                    if parsed_host and _api._is_dns_poisoned(parsed_host):
                        doh_body = _api._doh_fetch(url, timeout=timeout)
                        if doh_body:
                            data_str = doh_body.decode("utf-8")
                            if data_str and data_str.strip():
                                data = json.loads(data_str)
                                _api._record_addon_success(manifest_url)
                                raw_streams = data.get("streams", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                                clean_streams = [s for s in raw_streams if isinstance(s, dict) and not check_stream_rate_limit_warning(s)]
                                _api._save_cached_stream_url(url, clean_streams, 900 if clean_streams else 600)
                                print(f"[STREAM DEBUG] DoH retry success addon={addon_name!r} streams={len(clean_streams)}")
                                return clean_streams
                except Exception:
                    pass
            provider_failures.note(provider_failures.from_exception(e))
            print(f"[STREAM DEBUG] URL error addon={addon_name!r}: {e.reason}")
            logging.debug(f"Error fetching from addon {addon.get('name')}: {e.reason}")
            if _attempt < retries and _api._wait_before_provider_retry(_attempt, abort_event):
                retry_requested = True
            elif not (abort_event and abort_event.is_set()):
                _api._record_addon_failure(manifest_url)
        except TimeoutError:
            provider_failures.note(provider_failures.TIMEOUT)
            print(f"[STREAM DEBUG] timeout addon={addon_name!r} timeout={timeout}s")
            logging.debug(f"Timeout fetching from addon {addon.get('name')}")
            # Do NOT immediately retry after a long timeout - server is already unresponsive
            if not (abort_event and abort_event.is_set()):
                set_provider_cooldown(host, duration_seconds=60, reason="Request Timeout (Unresponsive)")
                _api._record_addon_failure(manifest_url)
        except Exception as e:
            provider_failures.note(provider_failures.from_exception(e))
            print(f"[STREAM DEBUG] request error addon={addon_name!r}: {type(e).__name__}: {e}")
            err_str = str(e).lower()
            logging.debug(f"Error fetching from addon {addon.get('name')}: {e}")
            transient_error = any(kw in err_str for kw in ["timed out", "timeout", "connection refused", "connection reset", "no route", "name or service"])
            if transient_error and _attempt < retries and _api._wait_before_provider_retry(_attempt, abort_event):
                retry_requested = True
            elif not (abort_event and abort_event.is_set()) and transient_error:
                if any(kw in err_str for kw in ["timed out", "timeout"]):
                    set_provider_cooldown(host, duration_seconds=60, reason="Request Timeout (Unresponsive)")
                _api._record_addon_failure(manifest_url)

    # Retry after releasing the host slot: the slot lock is not reentrant, so a
    # recursive call made from inside the `with` block would wait for itself
    # until timeout and silently drop the retry.
    if retry_requested:
        print(f"[STREAM DEBUG] retrying addon={addon_name!r} (attempt {_attempt + 1})")
        return _api._request_addon_streams(addon, url, timeout, abort_event, retries, _attempt + 1, bypass_url_cache)
    return []


def _is_host_marked_offline(host, now=None):
    """True while a host's circuit breaker is tripped from recent failures."""
    if not host:
        return False
    with _OFFLINE_HOSTS_LOCK:
        last_fail = _OFFLINE_HOSTS.get(host)
    return last_fail is not None and (now or time.time()) - last_fail < _OFFLINE_HOST_COOLDOWN


def wait_until_host_is_asked_again(url, is_cancelled=None):
    """Wait out the short rest a host gets after repeated failures
    (_OFFLINE_HOST_COOLDOWN), for a request the page has nothing without.
    Not a rate limit's long cooldown. Worker threads only."""
    host = _get_provider_host(url)
    deadline = time.time() + _OFFLINE_HOST_COOLDOWN + 1
    while _is_host_marked_offline(host) and time.time() < deadline:
        if is_cancelled and is_cancelled():
            return
        time.sleep(0.1)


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
    if _api.is_provider_in_cooldown(host):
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
            with urllib.request.urlopen(req, timeout=timeout, context=_api._SSL_CONTEXT) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                _back_off_429(url, getattr(e, "headers", None))
            try:
                e.close()
            except Exception:
                pass
            raise


def _get_cached_request_uncollapsed(url, max_age_hours=2, headers=None, cache_only=False, timeout=3.0, is_cancelled=None, _refused=0):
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
    cache_file = os.path.join(_api.CACHE_DIR, url_hash)
    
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
    retry_after_pause = False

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
            with urllib.request.urlopen(req, timeout=timeout, context=_api._SSL_CONTEXT) as response:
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
                _api._prune_disk_cache_if_needed(now)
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
                # The host set the back-off; honour it on this path too, not
                # just for streams.
                retry_after_pause = _back_off_429(url, getattr(e, "headers", None), _refused)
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
            # check whether the system DNS is wrong for this host and retry via DoH.
            reason_str = str(getattr(e, "reason", "")).lower()
            is_ssl = "unexpected_eof" in reason_str or "ssl" in reason_str
            is_dns = isinstance(getattr(e, "reason", None), socket.gaierror) or any(k in reason_str for k in ("getaddrinfo", "name or service", "nodename"))
            if parsed_host and (is_ssl or is_dns):
                try:
                    if _api._is_dns_poisoned(parsed_host):
                        doh_body = _api._doh_fetch(url, timeout=timeout)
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
                                        _api._prune_disk_cache_if_needed(now)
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

    # Once more, outside the window so the slot is free; the window holds the
    # request until the pause the host asked for is over.
    if retry_after_pause and _refused < _SHORT_429_STREAM_RETRIES and not on_main_thread and not (is_cancelled and is_cancelled()):
        return _get_cached_request_uncollapsed(url, max_age_hours, headers, cache_only, timeout, is_cancelled,
                                               _refused=_refused + 1)

    # Return stale cache if network fails. Do not put it into _MEM_CACHE:
    # the data may be arbitrarily old, and stamping it with `now` would make
    # every later caller treat it as fresh for a full max_age_hours window.
    return _read_cached_response_json(cache_file)


def _get_cached_request(url, max_age_hours=2, headers=None, cache_only=False, timeout=3.0, is_cancelled=None):
    """Fetch a URL once when concurrent callers miss the same cache entry."""
    if not url or cache_only:
        return _api._get_cached_request_uncollapsed(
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
            wait += _api._CATALOG_SLOT_WAIT + max(0.1, timeout)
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
                    os.path.join(_api.CACHE_DIR, hashlib.md5(url.encode()).hexdigest()))
            pending["event"].wait(timeout=min(0.2, remaining))
        if pending["result"] is None and pending.get("owner_cancelled"):
            # The owner's caller gave up (its own is_cancelled), not the host:
            # its None says nothing about this caller's request, so fetch it.
            if is_cancelled and is_cancelled():
                return None
            return _api._get_cached_request_uncollapsed(
                url, max_age_hours=max_age_hours, headers=headers,
                cache_only=False, timeout=timeout, is_cancelled=is_cancelled,
            )
        return pending["result"]

    result = None
    try:
        if is_cancelled and is_cancelled():
            pending["owner_cancelled"] = True
            return None
        result = _api._get_cached_request_uncollapsed(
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


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
