# db_settings.py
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

"""Settings, kids-safe and adult-content modes, and stored addon health."""

import time


def get_setting(key, default=None):
    return _db._read_db().get("settings", {}).get(key, default)


def get_all_settings():
    """Return a copy of all settings stored in the database."""
    with _db._db_lock:
        return dict(_db._read_db().get("settings", {}))


def set_setting(key, value):
    op_started = time.perf_counter()
    with _db._db_lock:
        lock_wait = time.perf_counter() - op_started
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        settings[key] = value
        _db._write_db(db)
    _db._db_trace(f"set_setting {key}", op_started, f"lock_wait={lock_wait:.3f}s")


def set_settings_batch(settings_dict):
    """Update multiple settings in a single atomic database write."""
    if not settings_dict or not isinstance(settings_dict, dict):
        return
    op_started = time.perf_counter()
    with _db._db_lock:
        lock_wait = time.perf_counter() - op_started
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        settings.update(settings_dict)
        _db._write_db(db)
    _db._db_trace("set_settings_batch", op_started, f"lock_wait={lock_wait:.3f}s")


def is_kids_safe_mode():
    return bool(_db.get_setting("kids_safe_mode", False))


def set_kids_safe_mode(enabled):
    _db.set_setting("kids_safe_mode", bool(enabled))
    _db.clear_all_cached_catalogs()
    _db.clear_all_cached_streams_async()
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
    return bool(_db.get_setting("hide_restricted_content", False)) or _db.is_kids_safe_mode()


def is_18_only_mode():
    """"18+ Only": hide every title rated below 18, R-rated ones too."""
    return bool(_db.get_setting("adults_only_18", False)) and not _db.is_kids_safe_mode()


def is_r_only_mode():
    """"R-Rated Only": R in the US; 18+ titles are hidden as well."""
    return bool(_db.get_setting("adults_only_r", False)) and not _db.is_kids_safe_mode()


def is_adults_only_mode():
    """"R-Rated Only", "R-Rated & 18+ Only" or "18+ Only": show only titles
    with the US ratings the mode names. The content filters run for them as
    for Hide 18+, with the test turned around."""
    return ((bool(_db.get_setting("adults_only_content", False)) or _db.is_18_only_mode()
             or _db.is_r_only_mode())
            and not _db.is_kids_safe_mode())


def rating_mode():
    """The age-rating mode in use: "kids", "us-r", "us-r18", "us-18", or "".
    TMDb /discover results fetched under a mode were filtered by TMDb for it
    (tmdb_helper.rating_discover_params) and carry it as "rating_mode"."""
    if _db.is_kids_safe_mode():
        return "kids"
    if _db.is_18_only_mode():
        return "us-18"
    if _db.is_r_only_mode():
        return "us-r"
    if _db.is_adults_only_mode():
        return "us-r18"
    return ""


def is_adult_content_hidden():
    """True when any content filter is on (Hide 18+, Hide R-rated, Kids
    Safe Mode or an "Only" mode); the filters themselves decide what
    each one hides."""
    return (bool(_db.get_setting("hide_adult_content", False))
            or _db.is_restricted_content_hidden() or _db.is_kids_safe_mode()
            or _db.is_adults_only_mode())


def set_adult_content_hidden(enabled):
    _db.set_setting("hide_adult_content", bool(enabled))
    if not enabled:
        if _db.is_kids_safe_mode():
            _db.set_setting("kids_safe_mode", False)
        if _db.is_restricted_content_hidden():
            _db.set_setting("hide_restricted_content", False)
    _db.clear_all_cached_catalogs()
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass


def get_addon_health():
    """Return dictionary of {manifest_url: {'online': bool, 'last_checked': float, 'latency_ms': int, 'error': str}}"""
    return _db.get_setting("addon_health", {}) or {}


def update_addon_health(url, online=True, latency_ms=0, error=None):
    """Update health status for a single addon."""
    if not url:
        return
    with _db._db_lock:
        db = _db._read_db()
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
        _db._write_db(db)


def set_all_addons_health(health_dict):
    """Batch persist health status for multiple addons."""
    if not isinstance(health_dict, dict) or not health_dict:
        return
    with _db._db_lock:
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        health = settings.setdefault("addon_health", {})
        health.update(health_dict)
        cutoff = time.time() - 7 * 86400
        expired = [k for k, v in list(health.items()) if isinstance(v, dict) and v.get("last_checked", 0) < cutoff]
        for k in expired:
            health.pop(k, None)
        while len(health) > 200:
            health.pop(next(iter(health)), None)
        _db._write_db(db)


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
