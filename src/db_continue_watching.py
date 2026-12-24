# db_continue_watching.py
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

"""Continue Watching: image checks, dismissals, reading items and dismissal batches."""

import time
import logging
import re

from .live_items import is_live


def is_scraper_image_url(url):
    """True for a poster a website serves from its own uploads (a blog's
    wp-content folder, a GitHub repository through a CDN): such links move
    or vanish, so a metadata CDN's poster is preferred."""
    if not url or not isinstance(url, str):
        return False
    u = url.lower()
    return any(d in u for d in ("wp-content/uploads", "cdn.jsdelivr.net/gh/"))


def is_canonical_image_url(url):
    """Returns True if the image URL is from a trusted studio/metadata CDN."""
    if not url or not isinstance(url, str):
        return False
    u = url.lower()
    if is_scraper_image_url(u):
        return False
    return any(d in u for d in (
        "image.tmdb.org", "images.metahub.space", "live.metahub.space",
        "media-amazon.com", "m.media-amazon.com", "imdb.com"
    ))


def _continue_watching_item_ids(item):
    """Return the string IDs that identify a Continue Watching item."""
    if not isinstance(item, dict):
        return set()
    ids = {str(value) for value in (item.get("id"), item.get("imdb_id")) if value}
    aliases = item.get("alias_ids")
    if isinstance(aliases, (list, tuple, set)):
        ids.update(str(value) for value in aliases if value)
    return ids


def _user_dismissed_continue_watching_ids(db=None):
    """Read dismissals from canonical DB fields and older settings locations."""
    db = db if isinstance(db, dict) else _db._read_db()
    settings = db.get("settings", {})
    ids = set()
    root_values = db.get("user_dismissed_continue_watching", [])
    settings_values = settings.get("user_dismissed_continue_watching", [])
    for values in (root_values, settings_values):
        if not isinstance(values, (list, tuple, set)):
            continue
        for value in values:
            if value:
                ids.add(str(value))
    return ids


def _user_dismissed_continue_watching_list(db):
    """The dismissals oldest first (canonical field, then the legacy settings
    copy), without duplicates: trimming to the cap must drop the oldest, not
    whichever ones a set happens to put last."""
    settings = db.get("settings", {}) if isinstance(db.get("settings"), dict) else {}
    ordered = []
    for values in (db.get("user_dismissed_continue_watching", []), settings.get("user_dismissed_continue_watching", [])):
        if isinstance(values, (list, tuple)):
            for value in values:
                if value and str(value) not in ordered:
                    ordered.append(str(value))
        elif isinstance(values, set):
            ordered.extend(sorted(str(v) for v in values if v and str(v) not in ordered))
    return ordered


def get_continue_watching_dismissals():
    """Return IDs suppressed from Continue Watching, including legacy tombstones."""
    db = _db._read_db()
    ids = _user_dismissed_continue_watching_ids(db)
    ids.update(str(value) for value in db.get("removed_continue_watching", []) if value)
    ids.update(str(value) for value in db.get("settings", {}).get("removed_continue_watching", []) if value)
    return ids


def get_continue_watching():
    """Return list of in-progress and played items ordered by last_watched descending."""
    with _db._db_lock:
        db = _db._read_db()
        # Older versions kept live channels here too.
        cw_items = [i for i in db.get("continue_watching", []) if not is_live(i)]
        user_dismissed = _user_dismissed_continue_watching_ids(db)
        history_items = list(db.get("history", []))
        settings_snapshot = dict(db.get("settings", {}))
    
    seen_ids = set()
    valid_cw = []
    for item in cw_items:
        item_ids = _continue_watching_item_ids(item)
        i_id = item.get("id") or item.get("imdb_id")
        if i_id and not item_ids.intersection(seen_ids) and not item_ids.intersection(user_dismissed):
            seen_ids.update(item_ids)
            valid_cw.append(item)

    # Auto-heal: If any series in history has saved in-progress episode progress
    # and is not in valid_cw, include it so it is never lost
    now = time.time()
    healed_items = []
    import re
    for idx, h in enumerate(history_items):
        h_id = h.get("id") or h.get("imdb_id")
        history_ids = _continue_watching_item_ids(h)
        if not h_id or history_ids.intersection(seen_ids) or history_ids.intersection(user_dismissed):
            continue
        if h.get("type") in ["series", "anime", "tv"]:
            s_val = settings_snapshot.get(f"last_s_{h_id}", 1) or 1
            e_val = settings_snapshot.get(f"last_ep_{h_id}_{s_val}", None)
            # Legacy last-season/episode settings were also written by merely
            # changing the details-page dropdown. Treat them as resume history
            # only when playback saved a working stream for that exact episode.
            has_playback_evidence = bool(
                e_val is not None
                and settings_snapshot.get(f"working_stream_{h_id}_{s_val}_{e_val}")
            )
            if has_playback_evidence:
                seen_ids.add(str(h_id))
                item_copy = dict(h)
                item_copy["season"] = s_val
                item_copy["episode"] = e_val
                item_copy.setdefault("progress", 0.0)
                item_copy.setdefault("position", 0.0)
                base_t = item_copy.get("title") or item_copy.get("name") or "Unknown"
                base_t = re.sub(r'\s*\(S\d+E\d+\)', '', base_t).strip()
                item_copy["title"] = base_t
                item_copy["stream_title"] = f"{base_t} (S{s_val:02d}E{e_val:02d})"
                lw = h.get("last_watched") or int(now - idx * 60)
                item_copy["last_watched"] = lw
                valid_cw.append(item_copy)
                healed_items.append(item_copy)

    if healed_items:
        with _db._db_lock:
            db_curr = _db._read_db()
            curr_cw = db_curr.setdefault("continue_watching", [])
            rem_list = db_curr.get("removed_continue_watching", [])
            # Re-validate dismissals against the fresh snapshot: the user may
            # have dismissed a healed series between the first read and now.
            curr_dismissed = _user_dismissed_continue_watching_ids(db_curr)
            rem_list_ids = set(str(v) for v in rem_list if v)
            for hi in healed_items:
                hi_id = str(hi.get("id") or hi.get("imdb_id"))
                hi_ids = _continue_watching_item_ids(hi)
                if hi_ids.intersection(curr_dismissed):
                    continue
                rem_list_ids.discard(hi_id)
                if not any(str(c.get("id") or c.get("imdb_id")) == hi_id for c in curr_cw):
                    curr_cw.insert(0, hi)
            db_curr["removed_continue_watching"] = [str(v) for v in rem_list if str(v) in rem_list_ids]
            db_curr["continue_watching"] = curr_cw[:100]
            _db._write_db(db_curr)

    for it in valid_cw:
        iid = str(it.get("imdb_id") or it.get("id") or "")
        p = it.get("medium_cover_image") or it.get("poster")
        if iid.startswith("tt") and is_scraper_image_url(p):
            clean_p = f"https://images.metahub.space/poster/medium/{iid}/img"
            it["medium_cover_image"] = clean_p
            it["poster"] = clean_p
        elif iid.startswith("tmdb:") and is_scraper_image_url(p):
            cached = _db.get_cached_metadata(iid)
            cp = (cached or {}).get("medium_cover_image") or (cached or {}).get("poster")
            if cp and not is_scraper_image_url(cp):
                it["medium_cover_image"] = cp
                it["poster"] = cp
            else:
                it.pop("medium_cover_image", None)
                it.pop("poster", None)

    # Content filters are applied where the list is shown, so backups and
    # Stremio sync still see every saved item.
    return sorted(valid_cw, key=lambda x: x.get("last_watched", 0), reverse=True)


def get_continue_watching_item(item_id):
    """Get continue watching item for a given item_id/imdb_id if available."""
    if not item_id:
        return None
    db = _db._read_db()
    cw_items = [i for i in db.get("continue_watching", []) if not is_live(i)]
    user_dismissed = _user_dismissed_continue_watching_ids(db)
    ids_to_match = [str(x) for x in item_id if x] if isinstance(item_id, (list, set, tuple)) else [str(item_id)]
    ids_set = set(ids_to_match)
    if ids_set.intersection(user_dismissed):
        return None
            
    for item in cw_items:
        item_ids = _continue_watching_item_ids(item)
        if item_ids.intersection(user_dismissed):
            continue
        if item_ids.intersection(ids_set):
            return item
            
    # Check history auto-heal on demand
    for h in db.get("history", []):
        h_ids = _continue_watching_item_ids(h)
        if h_ids.intersection(user_dismissed):
            continue
        if h_ids.intersection(ids_set) and h.get("type") in ["series", "anime", "tv"]:
            s_val = None
            settings = db.get("settings", {})
            for mid in ids_to_match:
                s_val = settings.get(f"last_s_{mid}")
                if s_val:
                    break
            s_val = s_val or 1
            e_val = None
            for mid in ids_to_match:
                e_val = settings.get(f"last_ep_{mid}_{s_val}")
                if e_val is not None:
                    break
            has_playback_evidence = any(
                e_val is not None
                and settings.get(f"working_stream_{mid}_{s_val}_{e_val}")
                for mid in ids_to_match
            )
            if has_playback_evidence:
                item_copy = dict(h)
                item_copy["season"] = s_val
                item_copy["episode"] = e_val
                item_copy.setdefault("progress", 0.0)
                item_copy.setdefault("position", 0.0)
                import re
                base_t = item_copy.get("title") or item_copy.get("name") or "Unknown"
                base_t = re.sub(r'\s*\(S\d+E\d+\)', '', base_t).strip()
                item_copy["title"] = base_t
                item_copy["stream_title"] = f"{base_t} (S{s_val:02d}E{e_val:02d})"
                return item_copy

    return None


def save_continue_watching(item, sync_to_remote=True):
    """Save or update an in-progress item in continue_watching."""
    op_started = time.perf_counter()
    if not item or not isinstance(item, dict):
        return
    item_id = item.get("id") or item.get("imdb_id")
    if not item_id or is_live(item):
        return
    with _db._cw_write_gen_lock:
        _db._cw_write_gen += 1
    updated_item = None
    with _db._db_lock:
        lock_wait = time.perf_counter() - op_started
        db = _db._read_db()
        cw = db.setdefault("continue_watching", [])
        
        ids_to_match = _continue_watching_item_ids(item)

        # A remote sync can overlap a local card dismissal. Do not let an
        # already-running pull recreate the dismissed item; a local playback
        # save (sync_to_remote=True) is the explicit way to resume it.
        if not sync_to_remote and set(ids_to_match).intersection(_user_dismissed_continue_watching_ids(db)):
            return

        # Remove any matching IDs from removed_continue_watching and user_dismissed_continue_watching
        removed_list = [str(value) for value in db.get("removed_continue_watching", []) if value]
        db["removed_continue_watching"] = [v for v in removed_list if v not in ids_to_match]
        db["user_dismissed_continue_watching"] = [
            v for v in _user_dismissed_continue_watching_list(db) if v not in ids_to_match]
        settings = db.get("settings", {})
        legacy_removed = settings.get("removed_continue_watching", [])
        if isinstance(legacy_removed, (list, tuple, set)):
            settings["removed_continue_watching"] = [str(value) for value in legacy_removed if str(value) not in ids_to_match]
        legacy_dismissed = settings.get("user_dismissed_continue_watching", [])
        if isinstance(legacy_dismissed, (list, tuple, set)):
            settings["user_dismissed_continue_watching"] = [str(value) for value in legacy_dismissed if str(value) not in ids_to_match]

        existing = None
        new_cw = []
        for entry in cw:
            e_id = entry.get("id") or entry.get("imdb_id")
            e_aliases = [str(e_id)] if e_id else []
            if isinstance(entry.get("alias_ids"), list):
                e_aliases.extend([str(x) for x in entry["alias_ids"] if x])
            if any(a in ids_to_match for a in e_aliases):
                existing = entry
            else:
                new_cw.append(entry)

        existing_pos = float(existing.get("position") or 0.0) if existing else 0.0
        existing_prog = float(existing.get("progress") or 0.0) if existing else 0.0
        existing_dur = float(existing.get("duration") or 0.0) if existing else 0.0

        updated_item = dict(existing or {})
        updated_item.update(item)

        # Check if this is the same episode or a new episode
        same_ep = True
        if existing and (item.get("season") is not None or item.get("episode") is not None or existing.get("season") is not None or existing.get("episode") is not None):
            same_ep = (
                str(existing.get("season")) == str(item.get("season")) and 
                str(existing.get("episode")) == str(item.get("episode"))
            )

        new_pos = float(item.get("position") or 0.0)
        new_prog = float(item.get("progress") or 0.0)
        if same_ep:
            # Prevent an unseeked player startup timestamp (< 5.0s) from wiping out
            # a previously established progress position (> 10.0s) unless explicit force_reset is requested
            if new_pos < 5.0 and existing_pos > 10.0 and not item.get("force_reset", False):
                updated_item["position"] = existing_pos
                updated_item["progress"] = existing_prog
                if existing_dur > 0:
                    updated_item["duration"] = existing_dur
            else:
                if new_pos <= 0.0 and existing_pos > 0.0:
                    updated_item["position"] = existing_pos
                if new_prog <= 0.01 and existing_prog > 0.01:
                    updated_item["progress"] = existing_prog
                # Do not let a truncated/partial stream or demuxer artifact shrink the known media duration
                new_dur = float(updated_item.get("duration") or 0.0)
                if existing_dur > 0:
                    if new_dur <= 0.0 or new_dur < existing_dur * 0.85:
                        updated_item["duration"] = existing_dur
                        cur_p = float(updated_item.get("position") or 0.0)
                        if cur_p > 0.0:
                            updated_item["progress"] = min(1.0, max(0.0, cur_p / existing_dur))
                elif not updated_item.get("duration") and existing_dur > 0:
                    updated_item["duration"] = existing_dur

            # Preserve track preferences from existing record if not explicitly in item
            if existing:
                for track_field in (
                    "audio_track_id", "audio_track_lang", "audio_track_title", "audio_disabled",
                    "sub_track_id", "sub_track_lang", "sub_track_title", "sub_visibility", "sub_disabled", "sub_is_external"
                ):
                    if track_field not in updated_item and track_field in existing:
                        updated_item[track_field] = existing[track_field]
        else:
            # Different episode: start fresh at the new episode's position and progress
            updated_item["position"] = new_pos
            updated_item["progress"] = new_prog
            if new_pos <= 0.0:
                updated_item.pop("duration", None)
            if existing and existing.get("episode") != item.get("episode"):
                if not item.get("stream_url"):
                    updated_item.pop("stream_url", None)
                if not item.get("stream_queue"):
                    updated_item.pop("stream_queue", None)
                if not item.get("selected_torrent"):
                    updated_item.pop("selected_torrent", None)

        if "provider" not in updated_item:
            st = updated_item.get("selected_torrent") or {}
            anames = st.get("addon_names") or ([st.get("addon_name")] if st.get("addon_name") else [])
            if anames and anames[0]:
                updated_item["provider"] = anames[0]

        if "last_watched" not in item:
            updated_item["last_watched"] = int(time.time())

        # Cap stream_queue to at most 2 streams and normalize stream dicts to keep data.json lightweight
        if "stream_queue" in updated_item and isinstance(updated_item["stream_queue"], (list, tuple)):
            q = list(updated_item["stream_queue"])
            q_idx = max(0, min(int(updated_item.get("stream_queue_index") or 0), len(q) - 1)) if q else 0
            trimmed = q[q_idx:q_idx + 2] if q_idx < len(q) else q[:2]
            updated_item["stream_queue"] = [
                _db._normalize_stream_for_storage(s) or s for s in trimmed
            ]
            updated_item["stream_queue_index"] = 0
        if "selected_torrent" in updated_item and isinstance(updated_item["selected_torrent"], dict):
            updated_item["selected_torrent"] = (
                _db._normalize_stream_for_storage(updated_item["selected_torrent"])
                or updated_item["selected_torrent"]
            )

        # Ensure a canonical IMDb or TMDB ID is not saved with a broken scraper poster
        i_id = str(updated_item.get("imdb_id") or updated_item.get("id") or "")
        curr_poster = updated_item.get("medium_cover_image") or updated_item.get("poster")
        if i_id.startswith("tt") and is_scraper_image_url(curr_poster):
            clean_poster = f"https://images.metahub.space/poster/medium/{i_id}/img"
            updated_item["medium_cover_image"] = clean_poster
            updated_item["poster"] = clean_poster
        elif i_id.startswith("tmdb:") and is_scraper_image_url(curr_poster):
            cached = _db.get_cached_metadata(i_id)
            cp = (cached or {}).get("medium_cover_image") or (cached or {}).get("poster")
            if cp and not is_scraper_image_url(cp):
                updated_item["medium_cover_image"] = cp
                updated_item["poster"] = cp
            else:
                updated_item.pop("medium_cover_image", None)
                updated_item.pop("poster", None)

        new_cw.insert(0, updated_item)
        db["continue_watching"] = new_cw[:100]
        _db._write_db(db)
    _db._db_trace("save_continue_watching", op_started, f"lock_wait={lock_wait:.3f}s")

    if updated_item and sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            stremio_sync.scrobble_playback(updated_item)
        except Exception:
            pass


def save_continue_watching_async(item, sync_to_remote=True):
    """Save continue watching state immediately to memory cache and queue background disk write.

    Updating in-memory state is synchronous so UI navigation reads are immediately consistent,
    while json serialization and fsync are processed off-thread by _db_writer_queue.
    """
    if not item or not isinstance(item, dict):
        return
    _db.save_continue_watching(item, sync_to_remote=sync_to_remote)


def remove_continue_watching(item_id, blacklist=True, user_action=False, sync_to_remote=True):
    """Remove an item from continue_watching."""
    with _db._cw_write_gen_lock:
        _db._cw_write_gen += 1
    if not item_id:
        return
    target_ids = _db._extract_all_item_ids(item_id)
    if not target_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        cw = db.get("continue_watching", [])
        matching = [e for e in cw if target_ids.intersection(_continue_watching_item_ids(e))]
        db["continue_watching"] = [e for e in cw if not target_ids.intersection(_continue_watching_item_ids(e))]
        dismissed_ids = set(target_ids)
        for entry in matching:
            dismissed_ids.update(_continue_watching_item_ids(entry))
        if blacklist:
            removed_list = [str(value) for value in db.get("removed_continue_watching", []) if value]
            for mid in dismissed_ids:
                if mid not in removed_list:
                    removed_list.append(mid)
            db["removed_continue_watching"] = removed_list[-200:]
        if user_action:
            user_dismissed = _user_dismissed_continue_watching_list(db)
            for mid in dismissed_ids:
                if mid not in user_dismissed:
                    user_dismissed.append(mid)
            db["user_dismissed_continue_watching"] = user_dismissed[-200:]
        _db._write_db(db)
    if sync_to_remote and not _db._is_testing():
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled():
                stremio_sync.sync_in_background()
        except Exception as e:
            logging.warning(f"Failed to trigger remote sync: {e}")


def add_continue_watching_batch(items, sync_to_remote=False):
    """Add or merge multiple continue watching items efficiently in a single transaction."""
    if not items or not isinstance(items, (list, tuple)):
        return 0
    clean_items = []
    for it in items:
        if isinstance(it, dict) and (it.get("id") or it.get("imdb_id")):
            c_it = {k: v for k, v in it.items() if not callable(v) and k != "_on_hydrated"}
            clean_items.append(c_it)
    if not clean_items:
        return 0

    added_count = 0
    with _db._cw_write_gen_lock:
        _db._cw_write_gen += 1

    with _db._db_lock:
        db = _db._read_db()
        cw = list(db.get("continue_watching", []))
        user_dismissed = _user_dismissed_continue_watching_list(db)
        removed_list = [str(v) for v in db.get("removed_continue_watching", []) if v]

        for item in clean_items:
            ids_to_match = _continue_watching_item_ids(item)
            if not ids_to_match:
                continue

            removed_list = [v for v in removed_list if v not in ids_to_match]
            user_dismissed = [v for v in user_dismissed if v not in ids_to_match]

            existing_idx = None
            for idx, entry in enumerate(cw):
                entry_ids = _continue_watching_item_ids(entry)
                if entry_ids.intersection(ids_to_match):
                    existing_idx = idx
                    break

            if "stream_queue" in item and isinstance(item["stream_queue"], (list, tuple)):
                q = list(item["stream_queue"])
                q_idx = max(0, min(int(item.get("stream_queue_index") or 0), len(q) - 1)) if q else 0
                trimmed = q[q_idx:q_idx + 2] if q_idx < len(q) else q[:2]
                item["stream_queue"] = [
                    _db._normalize_stream_for_storage(s) or s for s in trimmed
                ]
                item["stream_queue_index"] = 0
            if "selected_torrent" in item and isinstance(item["selected_torrent"], dict):
                item["selected_torrent"] = (
                    _db._normalize_stream_for_storage(item["selected_torrent"])
                    or item["selected_torrent"]
                )

            i_id = str(item.get("imdb_id") or item.get("id") or "")
            curr_poster = item.get("medium_cover_image") or item.get("poster")
            if i_id.startswith("tt") and is_scraper_image_url(curr_poster):
                clean_poster = f"https://images.metahub.space/poster/medium/{i_id}/img"
                item["medium_cover_image"] = clean_poster
                item["poster"] = clean_poster
            elif i_id.startswith("tmdb:") and is_scraper_image_url(curr_poster):
                cached = _db.get_cached_metadata(i_id)
                cp = (cached or {}).get("medium_cover_image") or (cached or {}).get("poster")
                if cp and not is_scraper_image_url(cp):
                    item["medium_cover_image"] = cp
                    item["poster"] = cp
                else:
                    item.pop("medium_cover_image", None)
                    item.pop("poster", None)

            if existing_idx is None:
                cw.append(item)
                added_count += 1
            else:
                existing = cw[existing_idx]
                e_lw = int(existing.get("last_watched", 0))
                i_lw = int(item.get("last_watched", 0))
                e_pos = float(existing.get("position", 0.0))
                if i_lw > e_lw or (e_pos <= 0.0 and float(item.get("position", 0.0)) > 0.0):
                    merged = dict(existing)
                    merged.update(item)
                    cw[existing_idx] = merged
                    added_count += 1

        db["removed_continue_watching"] = removed_list
        db["user_dismissed_continue_watching"] = user_dismissed
        cw_sorted = sorted(cw, key=lambda x: int(x.get("last_watched", 0)), reverse=True)
        db["continue_watching"] = cw_sorted[:100]
        _db._write_db(db)

    return added_count


def add_continue_watching_dismissals_batch(dismissal_ids):
    """Add multiple IDs to user_dismissed_continue_watching."""
    if not dismissal_ids:
        return
    with _db._db_lock:
        db = _db._read_db()
        user_dismissed = _user_dismissed_continue_watching_list(db)
        changed = False
        for mid in dismissal_ids:
            s_mid = str(mid)
            if s_mid and s_mid not in user_dismissed:
                user_dismissed.append(s_mid)
                changed = True
        if changed:
            db["user_dismissed_continue_watching"] = user_dismissed[-200:]
            _db._write_db(db)


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
