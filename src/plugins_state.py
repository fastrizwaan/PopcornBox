# plugins_state.py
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

"""Scraper state: health and cooldown after failures (and the failure reasons), the plugins switch, grouping, per-scraper settings and enable toggles, installed repositories and scrapers."""

import time
import threading
import logging
from . import database


logger = logging.getLogger("PopcornBox.Plugins")


_SCRAPER_HEALTH = {}


_SCRAPER_PERF = {}


_SCRAPER_HEALTH_LOCK = threading.Lock()


_SCRAPER_FAILURE_THRESHOLD = 2


_SCRAPER_COOLDOWN_SECONDS = 120.0


def is_scraper_in_cooldown(scraper_id):
    """Return True if the scraper recently failed repeatedly and is cooling down."""
    if not scraper_id:
        return False
    with _SCRAPER_HEALTH_LOCK:
        entry = _SCRAPER_HEALTH.get(str(scraper_id))
        if not entry:
            return False
        if time.monotonic() < entry.get("cooldown_until", 0.0):
            return True
        if entry.get("cooldown_until", 0.0) > 0.0:
            entry["cooldown_until"] = 0.0
            entry["failures"] = 0
        return False


def clear_scraper_cooldown(scraper_id=None):
    """Clear cooldown state for a specific scraper or all scrapers."""
    with _SCRAPER_HEALTH_LOCK:
        if scraper_id is None:
            _SCRAPER_HEALTH.clear()
            _SCRAPER_PERF.clear()
        else:
            _SCRAPER_HEALTH.pop(str(scraper_id), None)
            _SCRAPER_PERF.pop(str(scraper_id), None)


def _record_scraper_success(scraper_id, elapsed=None, stream_count=0):
    if not scraper_id:
        return
    key = str(scraper_id)
    with _SCRAPER_HEALTH_LOCK:
        _SCRAPER_HEALTH.pop(key, None)
        perf = _SCRAPER_PERF.get(key) or {}
        if elapsed is not None:
            prev_avg = perf.get("avg_elapsed")
            perf["avg_elapsed"] = elapsed if prev_avg is None else (prev_avg * 0.6 + elapsed * 0.4)
        perf["last_streams"] = int(stream_count or 0)
        _SCRAPER_PERF[key] = perf


def _record_scraper_failure(scraper_id, reason):
    if not scraper_id or reason == SCRAPER_ERROR_EMPTY:
        return
    key = str(scraper_id)
    with _SCRAPER_HEALTH_LOCK:
        entry = _SCRAPER_HEALTH.setdefault(key, {"failures": 0, "cooldown_until": 0.0, "last_error": None})
        entry["failures"] = entry.get("failures", 0) + 1
        entry["last_error"] = reason
        if entry["failures"] >= _SCRAPER_FAILURE_THRESHOLD:
            entry["cooldown_until"] = time.monotonic() + _SCRAPER_COOLDOWN_SECONDS
            logger.info(
                "Scraper %r placed in %.0fs cooldown after %d failures (%s)",
                key, _SCRAPER_COOLDOWN_SECONDS, entry["failures"], reason,
            )


def sort_scrapers_by_health(scrapers):
    """Order scrapers so previously fast, stream-producing scrapers run before slow/failing ones."""
    items = list(scrapers or [])
    if len(items) <= 1:
        return items
    with _SCRAPER_HEALTH_LOCK:
        health_snap = {k: dict(v) for k, v in _SCRAPER_HEALTH.items()}
        perf_snap = {k: dict(v) for k, v in _SCRAPER_PERF.items()}

    def _priority(idx_and_scraper):
        idx, scraper = idx_and_scraper
        s_id = str((scraper or {}).get("id") or "")
        health = health_snap.get(s_id)
        if health and health.get("failures", 0) > 0:
            return (3, float(health.get("failures", 0)), idx)
        perf = perf_snap.get(s_id)
        if not perf:
            return (1, 0.0, idx)
        if perf.get("last_streams", 0) > 0:
            return (0, float(perf.get("avg_elapsed") or 0.0), idx)
        return (2, float(perf.get("avg_elapsed") or 0.0), idx)

    return [s for _, s in sorted(enumerate(items), key=_priority)]


def is_plugins_enabled():
    return bool(database.get_setting("plugins_enabled", True))


def set_plugins_enabled(enabled):
    database.set_setting("plugins_enabled", bool(enabled))
    clear_scraper_cooldown()
    # Cached stream rows embed the provider labels from the previous mode.
    # Drop them so disabling plugins cannot keep their cards alive and
    # re-enabling gets a clean, grouped fetch.
    database.clear_all_cached_streams_async()


def is_group_by_repository():
    return bool(database.get_setting("plugins_group_by_repository", False))


def set_group_by_repository(enabled):
    database.set_setting("plugins_group_by_repository", bool(enabled))
    database.clear_all_cached_streams_async()


def get_scraper_settings(scraper_id):
    settings_map = database.get_setting("plugins_scraper_settings", {}) or {}
    return settings_map.get(scraper_id, {})


def save_scraper_settings(scraper_id, settings):
    settings_map = dict(database.get_setting("plugins_scraper_settings", {}) or {})
    settings_map[scraper_id] = settings
    database.set_setting("plugins_scraper_settings", settings_map)


def get_installed_repositories():
    """Return all installed plugin repositories."""
    return database.get_plugin_repositories()


def get_all_scrapers():
    """Return all installed plugin scrapers."""
    return database.get_plugin_scrapers()


def toggle_scraper(scraper_id, enabled):
    """Enable or disable a specific scraper."""
    clear_scraper_cooldown(scraper_id)
    database.toggle_plugin_scraper(scraper_id, bool(enabled))


# Sentinel values for execute_scraper error classification.
SCRAPER_ERROR_NO_RUNTIME = "no_runtime"


SCRAPER_ERROR_NO_CODE = "no_code"


SCRAPER_ERROR_TIMEOUT = "timeout"


SCRAPER_ERROR_CRASH = "crash"


SCRAPER_ERROR_INVALID_JSON = "invalid_json"


SCRAPER_ERROR_EMPTY = "empty"
