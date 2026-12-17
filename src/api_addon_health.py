# api_addon_health.py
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

"""Addon health: online/offline status per session, failure counting, and checking addon manifests."""

import json
import urllib.request
import urllib.parse
import urllib.error
import time
import logging
from . import database
import threading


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
            entry = _api._IN_MEMORY_ADDON_HEALTH.get(manifest_url)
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
    _api.invalidate_catalogs_cache()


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
        _api.invalidate_catalogs_cache()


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
        entry = _api._IN_MEMORY_ADDON_HEALTH.get(manifest_url)
        if entry is not None and not entry.get("online", True):
            entry["online"] = True
            entry["last_checked"] = time.time()
            entry["error"] = None
            refreshed_offline = True
    if cleared_override or refreshed_offline:
        _api.invalidate_catalogs_cache()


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
    _api.invalidate_catalogs_cache()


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
        current = _api._IN_MEMORY_ADDON_HEALTH.get(url)
        if current is None:
            _api._IN_MEMORY_ADDON_HEALTH[url] = entry
            continue
        try:
            current_ts = float(current.get("last_checked", 0) or 0)
            incoming_ts = float(entry.get("last_checked", 0) or 0)
        except (TypeError, ValueError):
            continue
        if incoming_ts >= current_ts:
            _api._IN_MEMORY_ADDON_HEALTH[url] = entry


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
        entry = _api._IN_MEMORY_ADDON_HEALTH.get(manifest_url)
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
            entry = _api._IN_MEMORY_ADDON_HEALTH.get(manifest_url)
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
        data = _api._get_cached_request(manifest_url, max_age_hours=24, timeout=timeout)
        return isinstance(data, dict) and bool(data.get("id"))
    except Exception:
        return False


def _cached_addon_manifest(manifest_url):
    """Return a fresh cached manifest without touching the network."""
    try:
        data = _api._get_cached_request(manifest_url, max_age_hours=24, cache_only=True, timeout=1.0)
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
        with urllib.request.urlopen(request, timeout=timeout, context=_api._SSL_CONTEXT) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data if isinstance(data, dict) and data.get("id") else None
    except Exception as exc:
        logging.debug(f"[Addon] Live manifest probe failed for {manifest_url}: {exc}")
        return None


def get_session_blocked_addons():
    """Return set of manifest URLs blocked for this session (for UI display)."""
    with _ADDON_ONLINE_LOCK:
        return set(_ADDON_SESSION_BLOCKED)


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
