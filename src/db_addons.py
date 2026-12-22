# db_addons.py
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

"""Addons and plugin repositories: adding, removing and enabling addons, their catalogs, cached-stream clearing, and stored plugin scrapers."""

import threading
import logging


def get_addons():
    return _db._read_db().get("addons", [])


def add_addon(addon, sync_to_remote=True):
    # Ensure mandatory fields are initialized conforming to Stremio spec
    if not isinstance(addon.get("catalogs"), list):
        addon["catalogs"] = []
    if not isinstance(addon.get("resources"), list) or not addon["resources"]:
        addon["resources"] = ["catalog", "meta"] if addon["catalogs"] else ["stream"]
    raw_types = addon.get("types")
    if not isinstance(raw_types, list) or not raw_types:
        found_types = set()
        for cat in addon.get("catalogs", []):
            if isinstance(cat, dict) and cat.get("type"):
                found_types.add(str(cat["type"]))
        if found_types:
            addon["types"] = sorted(list(found_types))
        elif any((isinstance(r, str) and r == "stream") or (isinstance(r, dict) and r.get("name") == "stream") for r in addon.get("resources", [])):
            addon["types"] = ["movie", "series", "anime", "other"]
        else:
            addon["types"] = ["movie", "series"]

    with _db._db_lock:
        db = _db._read_db()
        addons = db.setdefault("addons", [])
        # Remove existing addon with same ID or manifest_url. A missing id or
        # URL matches nothing: None == None would drop every addon lacking one.
        new_id, new_url = addon.get("id"), addon.get("manifest_url")
        addons = [a for a in addons
                  if not ((new_id and a.get("id") == new_id) or (new_url and a.get("manifest_url") == new_url))]
        addons.append(addon)
        db["addons"] = addons
        # If this default addon was previously removed, unmark it
        settings = db.setdefault("settings", {})
        removed_defaults = settings.get("removed_default_addons", [])
        if addon.get("id") in removed_defaults:
            settings["removed_default_addons"] = [x for x in removed_defaults if x != addon.get("id")]
        # Also remove from user removed tracking
        user_removed_ids = set(settings.get("removed_addon_ids", []))
        user_removed_urls = set(settings.get("removed_addon_urls", []))
        if addon.get("id"):
            user_removed_ids.discard(addon.get("id"))
        if addon.get("manifest_url"):
            user_removed_urls.discard(addon.get("manifest_url"))
        settings["removed_addon_ids"] = list(user_removed_ids)
        settings["removed_addon_urls"] = list(user_removed_urls)
        _db._write_db(db)
    clear_all_cached_streams()
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass
    if sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_addon_sync_enabled():
                stremio_sync.sync_addons_in_background()
        except Exception:
            pass


def update_addon_catalogs(manifest_url, catalogs):
    """Update an addon's catalogs list if it was empty or missing."""
    if not manifest_url or not catalogs:
        return False
    with _db._db_lock:
        db = _db._read_db()
        updated = False
        for a in db.get("addons", []):
            if a.get("manifest_url") == manifest_url:
                if not a.get("catalogs"):
                    a["catalogs"] = list(catalogs)
                    updated = True
                break
        if updated:
            _db._write_db(db)
            return True
    return False


def remove_addon(addon_id=None, manifest_url=None, sync_to_remote=True):
    if not addon_id and not manifest_url:
        return
    with _db._db_lock:
        db = _db._read_db()
        addons = db.get("addons", [])
        to_remove = []
        for a in addons:
            match_id = addon_id and str(a.get("id")) == str(addon_id)
            match_url = manifest_url and a.get("manifest_url") == manifest_url
            if match_id or match_url:
                to_remove.append(a)
        
        removed_ids = {a.get("id") for a in to_remove if a.get("id")}
        removed_urls = {a.get("manifest_url") for a in to_remove if a.get("manifest_url")}
        if addon_id:
            removed_ids.add(addon_id)
        if manifest_url:
            removed_urls.add(manifest_url)
            
        db["addons"] = [a for a in addons if a.get("id") not in removed_ids and a.get("manifest_url") not in removed_urls]
        
        # Track removed default addons so they aren't resurrected on startup
        settings = db.setdefault("settings", {})
        removed_defaults = set(settings.get("removed_default_addons", []))
        for default_addon in _db.DEFAULT_ADDONS:
            if default_addon.get("id") in removed_ids:
                removed_defaults.add(default_addon.get("id"))
        settings["removed_default_addons"] = list(removed_defaults)

        # Track user removed addons so remote sync doesn't resurrect them
        # (keep removal order so trimming evicts the oldest tombstone)
        user_removed_ids = [str(v) for v in settings.get("removed_addon_ids", []) if v]
        user_removed_urls = [str(v) for v in settings.get("removed_addon_urls", []) if v]
        for rid in removed_ids:
            rid = str(rid)
            if rid not in user_removed_ids:
                user_removed_ids.append(rid)
        for rurl in removed_urls:
            rurl = str(rurl)
            if rurl not in user_removed_urls:
                user_removed_urls.append(rurl)
        settings["removed_addon_ids"] = user_removed_ids[-200:]
        settings["removed_addon_urls"] = user_removed_urls[-200:]
        
        _db._write_db(db)
    
    for m_url in removed_urls:
        clear_cached_catalog_for_url(m_url)
    clear_all_cached_streams()
    
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass

    if sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_addon_sync_enabled():
                stremio_sync.sync_addons_in_background()
        except Exception:
            pass


def clear_cached_catalog_for_url(manifest_url):
    if not manifest_url:
        return
    try:
        with _db._MEM_CATALOG_LOCK:
            keys_to_del = [k for k in _db._MEM_CATALOG_CACHE if manifest_url in str(k)]
            for k in keys_to_del:
                _db._MEM_CATALOG_CACHE.pop(k, None)
    except Exception:
        pass
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            # '_' is common in URLs and is a LIKE wildcard: escape it so only
            # this addon's rows go.
            cursor.execute("DELETE FROM catalog_cache WHERE cache_key LIKE ? ESCAPE '\\'",
                           (f"%{_db._escape_like(manifest_url)}%",))
            conn.commit()
    except Exception as e:
        print(f"Error clearing catalog cache for {manifest_url}: {e}")


def clear_title_cached_streams(item_ids):
    """Drop the cached stream lists of a title, all its episodes
    ("<id>:movie...", "<id>:S1:E2..."). Reload uses it, so a stream a plugin
    has since relabelled (one provider's English "Gajab Raat" file listed as
    Hindi) does not come back from the cache. The remembered working stream
    and Continue Watching's stream are kept: the last one that played."""
    ids = [str(x) for x in (item_ids if isinstance(item_ids, (list, tuple, set)) else [item_ids]) if x]
    if not ids:
        return
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            for mid in ids:
                prefix = mid + ":"
                cursor.execute(
                    "DELETE FROM stream_cache WHERE substr(cache_key, 1, ?) = ?",
                    (len(prefix), prefix),
                )
            conn.commit()
    except Exception as e:
        print(f"Error clearing cached streams for {ids}: {e}")


def clear_all_cached_streams():
    try:
        with _db._cache_db_lock:
            conn = _db._get_cache_db()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM stream_cache")
            conn.commit()
    except Exception as e:
        print(f"Error clearing all cached streams: {e}")


def clear_all_cached_streams_async():
    """Clear stream rows without blocking the GTK thread on SQLite I/O."""
    if _db._is_testing() or threading.current_thread() is not threading.main_thread():
        clear_all_cached_streams()
        return

    with _db._stream_cache_clear_pending_lock:
        _db._stream_cache_clear_pending += 1

    def _clear():
        try:
            clear_all_cached_streams()
        finally:
            with _db._stream_cache_clear_pending_lock:
                _db._stream_cache_clear_pending = max(0, _db._stream_cache_clear_pending - 1)

    worker = threading.Thread(target=_clear, daemon=True, name="StreamCacheClear")
    try:
        worker.start()
    except Exception as e:
        with _db._stream_cache_clear_pending_lock:
            _db._stream_cache_clear_pending = max(0, _db._stream_cache_clear_pending - 1)
        logging.warning(f"Could not start stream cache cleanup worker: {e}")


def set_addon_enabled(addon_id, enabled, manifest_url=None):
    target_url = manifest_url
    with _db._db_lock:
        db = _db._read_db()
        for a in db.get("addons", []):
            if (addon_id and a.get("id") == addon_id) or (target_url and a.get("manifest_url") == target_url):
                a["enabled"] = bool(enabled)
                target_url = a.get("manifest_url") or target_url
                break
        _db._write_db(db)
    clear_all_cached_streams()
    if target_url:
        clear_cached_catalog_for_url(target_url)
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass


def set_addon_catalogs_enabled(addon_id, enabled, manifest_url=None):
    target_url = manifest_url
    with _db._db_lock:
        db = _db._read_db()
        for a in db.get("addons", []):
            if (addon_id and a.get("id") == addon_id) or (target_url and a.get("manifest_url") == target_url):
                a["catalogs_enabled"] = bool(enabled)
                target_url = a.get("manifest_url") or target_url
                break
        _db._write_db(db)
    if target_url:
        clear_cached_catalog_for_url(target_url)
    try:
        from . import api
        api.invalidate_catalogs_cache()
    except Exception:
        pass


def set_addon_streams_enabled(addon_id, enabled, manifest_url=None):
    with _db._db_lock:
        db = _db._read_db()
        for a in db.get("addons", []):
            if (addon_id and a.get("id") == addon_id) or (manifest_url and a.get("manifest_url") == manifest_url):
                a["streams_enabled"] = bool(enabled)
                break
        _db._write_db(db)
    clear_all_cached_streams()


def is_addon_catalogs_enabled(addon):
    if not addon or not addon.get("enabled", True):
        return False
    return bool(addon.get("catalogs_enabled", True))


def is_addon_streams_enabled(addon):
    if not addon or not addon.get("enabled", True):
        return False
    return bool(addon.get("streams_enabled", True))


def get_plugin_repositories():
    return list(_db._read_db().get("plugin_repositories", []))


def save_plugin_repository(repo):
    if not isinstance(repo, dict) or not repo.get("manifest_url"):
        return
    with _db._db_lock:
        db = _db._read_db()
        repos = db.setdefault("plugin_repositories", [])
        manifest_url = repo.get("manifest_url")
        repos = [r for r in repos if r.get("manifest_url") != manifest_url]
        repos.append(dict(repo))
        db["plugin_repositories"] = repos
        _db._write_db(db)


def remove_plugin_repository(manifest_url):
    if not manifest_url:
        return
    with _db._db_lock:
        db = _db._read_db()
        repos = db.setdefault("plugin_repositories", [])
        db["plugin_repositories"] = [r for r in repos if r.get("manifest_url") != manifest_url]
        scrapers = db.setdefault("plugin_scrapers", [])
        db["plugin_scrapers"] = [s for s in scrapers if s.get("repository_url") != manifest_url]
        _db._write_db(db)
    clear_all_cached_streams()


def get_plugin_scrapers():
    return list(_db._read_db().get("plugin_scrapers", []))


def save_plugin_scrapers(scrapers, replace_for_repo=None):
    if not isinstance(scrapers, list):
        return
    with _db._db_lock:
        db = _db._read_db()
        existing = db.setdefault("plugin_scrapers", [])
        if replace_for_repo:
            existing = [s for s in existing if s.get("repository_url") != replace_for_repo]
        existing_ids = {s.get("id") for s in scrapers if s.get("id")}
        existing = [s for s in existing if s.get("id") not in existing_ids]
        existing.extend(scrapers)
        db["plugin_scrapers"] = existing
        _db._write_db(db)
    clear_all_cached_streams()


def toggle_plugin_scraper(scraper_id, enabled):
    if not scraper_id:
        return
    with _db._db_lock:
        db = _db._read_db()
        for s in db.setdefault("plugin_scrapers", []):
            if s.get("id") == scraper_id:
                s["enabled"] = bool(enabled)
                break
        _db._write_db(db)
    _db.clear_all_cached_streams_async()


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
