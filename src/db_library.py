# db_library.py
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

"""The library: favorites, watched items and history."""

import logging


def get_favorites():
    return _db._read_db().get("favorites", [])


def add_favorite(item, sync_to_remote=True):
    if not item or not isinstance(item, dict):
        return
    clean_item = {k: v for k, v in item.items() if not callable(v) and k != "_on_hydrated"}
    target_ids = _db._extract_all_item_ids(clean_item)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        favs = db.setdefault("favorites", [])
        if not any(_db._extract_all_item_ids(f).intersection(target_ids) for f in favs):
            favs.insert(0, clean_item)
            settings = db.setdefault("settings", {})
            removed_favs = set(settings.get("removed_favorite_ids", []))
            for tid in target_ids:
                removed_favs.discard(tid)
            settings["removed_favorite_ids"] = list(removed_favs)
            _db._write_db(db)
    if sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")


def remove_favorite(item_or_id, sync_to_remote=True):
    target_ids = _db._extract_all_item_ids(item_or_id)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        db["favorites"] = [
            f for f in db.get("favorites", [])
            if not _db._extract_all_item_ids(f).intersection(target_ids)
        ]
        settings = db.setdefault("settings", {})
        # Keep tombstones in removal order (oldest first) so trimming to the
        # cap evicts the oldest, not a random entry.
        removed_favs = [str(v) for v in settings.get("removed_favorite_ids", []) if v]
        for tid in target_ids:
            if tid in removed_favs:
                removed_favs.remove(tid)
            removed_favs.append(tid)
        settings["removed_favorite_ids"] = removed_favs[-200:]
        _db._write_db(db)
    if sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")


def is_favorite(item_or_id):
    target_ids = _db._extract_all_item_ids(item_or_id)
    if not target_ids:
        return False
    return bool(target_ids.intersection(_db._get_favorites_ids_set()))


def add_favorites_batch(items, sync_to_remote=True):
    """Add multiple items to favorites efficiently in a single database transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db._db_lock:
        db = _db._read_db()
        favs = list(db.setdefault("favorites", []))
        existing_ids = set()
        for f in favs:
            existing_ids.update(_db._extract_all_item_ids(f))

        settings = db.setdefault("settings", {})
        removed_favs = set(str(v) for v in settings.get("removed_favorite_ids", []) if v)

        new_favs = []
        for it in clean_items:
            t_ids = _db._extract_all_item_ids(it)
            if not t_ids:
                continue
            if not t_ids.intersection(existing_ids):
                new_favs.append(it)
                existing_ids.update(t_ids)
                for tid in t_ids:
                    removed_favs.discard(tid)
                added_count += 1

        if new_favs:
            db["favorites"] = new_favs + favs
            settings["removed_favorite_ids"] = list(removed_favs)
            _db._write_db(db)

    if sync_to_remote and not _db._is_testing() and added_count > 0:
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")
    return added_count


def get_watched():
    return _db._read_db().get("watched", [])


def add_watched(item):
    if not item or not isinstance(item, dict):
        return
    clean_item = {k: v for k, v in item.items() if not callable(v) and k != "_on_hydrated"}
    target_ids = _db._extract_all_item_ids(clean_item)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        watched = db.setdefault("watched", [])
        watched = [w for w in watched if not _db._extract_all_item_ids(w).intersection(target_ids)]
        watched.insert(0, clean_item)
        db["watched"] = watched
        _db._write_db(db)


def remove_watched(item_or_id):
    target_ids = _db._extract_all_item_ids(item_or_id)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        db["watched"] = [
            w for w in db.get("watched", [])
            if not _db._extract_all_item_ids(w).intersection(target_ids)
        ]
        _db._write_db(db)


def is_watched(item_or_id):
    target_ids = _db._extract_all_item_ids(item_or_id)
    if not target_ids:
        return False
    return bool(target_ids.intersection(_db._get_watched_ids_set()))


def is_hidden_watched(item):
    """True when ``item`` is watched and the user hides watched titles
    (Preferences > Appearance > Hide Watched Titles) from catalogs."""
    if not isinstance(item, dict):
        return False
    try:
        from . import app_prefs
        if not app_prefs.get("home_hide_watched"):
            return False
    except Exception:
        return False
    return is_watched(item)


def add_watched_batch(items):
    """Add multiple items to watched efficiently in a single database transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db._db_lock:
        db = _db._read_db()
        watched = list(db.setdefault("watched", []))
        existing_ids = set()
        for w in watched:
            existing_ids.update(_db._extract_all_item_ids(w))

        new_watched = []
        for it in clean_items:
            t_ids = _db._extract_all_item_ids(it)
            if not t_ids:
                continue
            if not t_ids.intersection(existing_ids):
                new_watched.append(it)
                existing_ids.update(t_ids)
                added_count += 1

        if new_watched:
            db["watched"] = new_watched + watched
            _db._write_db(db)
    return added_count


def get_history():
    return _db._read_db().get("history", [])


def _history_limit(db):
    """History cap from Preferences (app_prefs "history_limit"), default HISTORY_LIMIT."""
    try:
        value = int(db.get("settings", {}).get("history_limit", _db.HISTORY_LIMIT))
    except (TypeError, ValueError):
        return _db.HISTORY_LIMIT
    return max(10, min(value, 2000))


def add_history(item, sync_to_remote=True):
    """Add item to top of history, moving it if already present. Capped at HISTORY_LIMIT."""
    if not item or not isinstance(item, dict):
        return
    clean_item = {k: v for k, v in item.items() if not callable(v) and k != "_on_hydrated"}
    _db._compact_stream_queue(clean_item)
    target_ids = _db._extract_all_item_ids(clean_item)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        history = db.setdefault("history", [])
        if "last_watched" not in clean_item:
            import time as _t
            clean_item["last_watched"] = int(_t.time())
        # Remove existing entry if present (so it moves to the top)
        history = [h for h in history if not _db._extract_all_item_ids(h).intersection(target_ids)]
        history.insert(0, clean_item)
        settings = db.setdefault("settings", {})
        removed_hist = set(settings.get("removed_history_ids", []))
        for tid in target_ids:
            removed_hist.discard(tid)
        settings["removed_history_ids"] = list(removed_hist)
        # Enforce cap
        db["history"] = history[:_history_limit(db)]
        _db._write_db(db)
    if sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.scrobble_playback(clean_item)
        except Exception as e:
            logging.warning(f"Failed to scrobble playback: {e}")


def clear_history():
    with _db._db_lock:
        db = _db._read_db()
        db["history"] = []
        _db._write_db(db)


def add_history_batch(items, sync_to_remote=True):
    """Add multiple items to history efficiently in a single database transaction."""
    if not items:
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            _db._compact_stream_queue(c_it)
            clean_items.append(c_it)
    if not clean_items:
        return 0
    added_count = 0
    with _db._db_lock:
        db = _db._read_db()
        history = list(db.get("history", []))
        seen_ids = set()
        combined = []
        all_candidates = sorted(
            list(clean_items) + list(history),
            key=lambda x: int(x.get("last_watched", 0)),
            reverse=True
        )
        for cand in all_candidates:
            cand_ids = _db._extract_all_item_ids(cand)
            if not cand_ids:
                continue
            if not cand_ids.intersection(seen_ids):
                seen_ids.update(cand_ids)
                combined.append(cand)

        clean_all_ids = set()
        for it in clean_items:
            clean_all_ids.update(_db._extract_all_item_ids(it))

        for it in combined[:_history_limit(db)]:
            if _db._extract_all_item_ids(it).intersection(clean_all_ids):
                added_count += 1

        settings = db.setdefault("settings", {})
        removed_hist = set(str(v) for v in settings.get("removed_history_ids", []) if v)
        for tid in clean_all_ids:
            removed_hist.discard(tid)
        settings["removed_history_ids"] = list(removed_hist)

        db["history"] = combined[:_history_limit(db)]
        _db._write_db(db)
    return added_count


def remove_history(item_or_id, sync_to_remote=True):
    target_ids = _db._extract_all_item_ids(item_or_id)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        db["history"] = [
            h for h in db.get("history", [])
            if not _db._extract_all_item_ids(h).intersection(target_ids)
        ]
        settings = db.setdefault("settings", {})
        removed_hist = [str(v) for v in settings.get("removed_history_ids", []) if v]
        for tid in target_ids:
            if tid in removed_hist:
                removed_hist.remove(tid)
            removed_hist.append(tid)
        settings["removed_history_ids"] = removed_hist[-200:]
        _db._write_db(db)


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
