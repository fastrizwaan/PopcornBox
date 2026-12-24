# db_working_streams.py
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

"""Working streams and torrent files: storing a stream that played, staleness, playback preferences, series packs and the stored file lists."""



def _normalize_stream_for_storage(stream):
    if not stream or not isinstance(stream, dict):
        return None
    res = {}
    allowed_fields = [
        "url", "magnet", "hash", "infoHash", "sources", "file_index", "fileIdx",
        "quality", "q_val", "size", "size_gb", "seeders", "stream_title", "title",
        "filename", "filename_from_label", "is_http", "is_torrent", "stream_type", "is_external", "ytId",
        "externalUrl", "addon_names", "addon_name", "behaviorHints", "subtitles",
        "saved_at", "binge_group", "expires_at", "has_expiring_credentials",
        "is_nuvio_plugin", "plugin_scraper_id", "plugin_scraper_tmdb_id",
        "headers",
        "is_custom_plugin", "custom_plugin_id", "is_hls", "is_dash",
        "id_lookup", "id_source", "catalog_backed", "own_page", "user_picked", "site_audio_language",
        "audio_track_id", "audio_track_lang", "audio_track_title", "audio_disabled",
        "sub_track_id", "sub_track_lang", "sub_track_title", "sub_visibility", "sub_disabled", "sub_is_external"
    ]
    for k in allowed_fields:
        if k in stream and stream[k] is not None:
            res[k] = stream[k]
    if "addon_name" in stream and "addon_names" not in res:
        res["addon_names"] = [stream["addon_name"]]
    elif res.get("addon_names") and not res.get("addon_name"):
        res["addon_name"] = res["addon_names"][0]

    # Limit bulky nested collections to prevent data.json bloat
    if "subtitles" in res and isinstance(res["subtitles"], list):
        res["subtitles"] = res["subtitles"][:5]
    if "sources" in res and isinstance(res["sources"], list):
        res["sources"] = res["sources"][:3]
    if "headers" in res and isinstance(res["headers"], dict):
        res["headers"] = {str(hk): str(hv) for hk, hv in res["headers"].items() if len(str(hv)) < 1000}

    bh = res.get("behaviorHints")
    if not res.get("binge_group") and isinstance(bh, dict):
        bg = bh.get("bingeGroup")
        if bg and bg != "trailer":
            res["binge_group"] = bg

    from . import api
    url = res.get("url") or res.get("stream_url")
    if url and isinstance(url, str):
        if hasattr(api, "has_likely_expiring_playback_credentials") and api.has_likely_expiring_playback_credentials(url):
            res["has_expiring_credentials"] = True
            exp_ts = api.get_stream_url_expiry_timestamp(url, saved_at=res.get("saved_at"))
            if exp_ts:
                res["expires_at"] = exp_ts

    return res


def is_stream_stale(stream_or_item, max_age_seconds=14400):
    """Check if an HTTP stream link is stale/expired.
    
    Direct HTTP streams from addons/scrapers typically expire after a few hours
    (e.g., debrid links, tokens). Torrent/magnet links do not expire by time.
    """
    if not stream_or_item or not isinstance(stream_or_item, dict):
        return False
    
    url = stream_or_item.get("stream_url") or stream_or_item.get("url") or ""
    is_http = bool(
        stream_or_item.get("is_http")
        or (
            isinstance(url, str)
            and url.startswith(("http://", "https://"))
            and not url.split("?", 1)[0].lower().endswith(".torrent")
        )
    )
    if not is_http:
        return False
    
    saved_at = stream_or_item.get("saved_at")
    last_refreshed = stream_or_item.get("last_refreshed")
    last_watched = stream_or_item.get("last_watched")
    
    timestamp = last_refreshed or saved_at or last_watched

    from . import api
    # 1. Check explicit expires_at if recorded
    expires_at = stream_or_item.get("expires_at")
    if expires_at:
        try:
            import time as _time
            if (_time.time() + 180) >= float(expires_at):
                return True
        except (ValueError, TypeError):
            pass

    # 2. Check embedded expiration in URL query params
    if hasattr(api, "is_stream_url_expired") and api.is_stream_url_expired(url, buffer_seconds=180, saved_at=timestamp):
        return True

    if not timestamp:
        return True
    
    try:
        import time as _time
        age = _time.time() - float(timestamp)
        # If the stream is known to have expiring credentials without exact timestamp, reduce stale threshold to 1 hour
        if stream_or_item.get("has_expiring_credentials") or (hasattr(api, "has_likely_expiring_playback_credentials") and api.has_likely_expiring_playback_credentials(url)):
            if age > 3600:
                return True
        return age > max_age_seconds
    except (ValueError, TypeError):
        return True


def save_torrent_files(info_hash, files):
    """Cache the list of files inside a torrent so episode/file mapping is remembered."""
    if not info_hash or not files:
        return
    with _db._db_lock:
        db = _db._read_db()
        tf_cache = db.setdefault("torrent_files_cache", {})
        clean_files = [
            {
                "index": int(f.get("index", i)),
                "path": str(f.get("path") or f.get("name") or ""),
                "name": str(f.get("path") or f.get("name") or ""),
                "size": int(f.get("size", 0))
            }
            for i, f in enumerate(files)
        ]
        tf_cache.pop(str(info_hash).lower(), None)
        tf_cache[str(info_hash).lower()] = clean_files
        while len(tf_cache) > 200:
            tf_cache.pop(next(iter(tf_cache)), None)
        _db._write_db(db)


def get_torrent_files(info_hash):
    """Retrieve cached files for a torrent by info_hash."""
    if not info_hash:
        return []
    tf_cache = _db._read_db().get("torrent_files_cache", {})
    return tf_cache.get(str(info_hash).lower(), [])


def save_series_pack_torrent(item_id, stream_info, season=None):
    """Remember the active multi-episode / season pack torrent for a series or collection."""
    if not item_id or not stream_info:
        return
    norm = _normalize_stream_for_storage(stream_info)
    if not norm:
        return
    import time as _time
    if "saved_at" not in norm:
        norm["saved_at"] = _time.time()
    _db.set_setting(f"series_pack_torrent_{item_id}", norm)
    if season is not None:
        _db.set_setting(f"season_pack_torrent_{item_id}_{season}", norm)


def get_series_pack_torrent(item_id, season=None):
    """Get the remembered multi-episode / season pack torrent for a series or collection."""
    if not item_id:
        return None
    if season is not None:
        saved = _db.get_setting(f"season_pack_torrent_{item_id}_{season}", None)
        if saved:
            return saved
    return _db.get_setting(f"series_pack_torrent_{item_id}", None)


def save_working_stream(item_id, season=None, episode=None, stream_info=None):
    """Save the working stream/torrent for a movie or series episode."""
    if not item_id or not stream_info:
        return
    norm = _normalize_stream_for_storage(stream_info)
    if not norm:
        return
    import time as _time
    if "saved_at" not in norm:
        norm["saved_at"] = _time.time()
    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""
    ids_to_save = [str(x) for x in item_id if x] if isinstance(item_id, (list, tuple, set)) else [str(item_id)]
    for mid in list(ids_to_save):
        cached_meta = _db.get_cached_metadata(mid)
        if cached_meta:
            for alt_k in ("imdb_id", "id"):
                alt_v = cached_meta.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_save:
                    ids_to_save.append(str(alt_v))
            for a in cached_meta.get("alias_ids") or []:
                if a and str(a) not in ids_to_save:
                    ids_to_save.append(str(a))
    cw_entry = _db.get_continue_watching_item(ids_to_save)
    if cw_entry:
        for alt_k in ("imdb_id", "id"):
            alt_v = cw_entry.get(alt_k)
            if alt_v and str(alt_v) not in ids_to_save:
                ids_to_save.append(str(alt_v))
        for a in cw_entry.get("alias_ids") or []:
            if a and str(a) not in ids_to_save:
                ids_to_save.append(str(a))
    with _db._db_lock:
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        written = [f"working_stream_{mid}_{s_key}_{e_key}" for mid in ids_to_save]
        for key in written:
            settings[key] = norm
        _db._prune_working_streams(settings, keep=written)
        _db._record_stream_history(settings, ids_to_save[0], s_key, e_key, norm)
        _db._write_db(db)


def save_playback_preferences(item_id, season=None, episode=None, stream_info=None, settings_values=None):
    """Persist playback choices in one database write."""
    settings_values = settings_values or {}
    normalized = _normalize_stream_for_storage(stream_info) if stream_info else None
    if normalized and "saved_at" not in normalized:
        import time as _time
        normalized["saved_at"] = _time.time()

    # Resolve every id of the title before taking _db_lock: the metadata
    # lookup reads the SQLite cache, and other threads' saves (often the main
    # thread's) wait on _db_lock for as long as it is held.
    ids_to_save = []
    if normalized and item_id:
        ids_to_save = [str(x) for x in item_id if x] if isinstance(item_id, (list, tuple, set)) else [str(item_id)]
        for mid in list(ids_to_save):
            cached_meta = _db.get_cached_metadata(mid)
            if cached_meta:
                for alt_k in ("imdb_id", "id"):
                    alt_v = cached_meta.get(alt_k)
                    if alt_v and str(alt_v) not in ids_to_save:
                        ids_to_save.append(str(alt_v))
                for a in cached_meta.get("alias_ids") or []:
                    if a and str(a) not in ids_to_save:
                        ids_to_save.append(str(a))
        cw_entry = _db.get_continue_watching_item(ids_to_save)
        if cw_entry:
            for alt_k in ("imdb_id", "id"):
                alt_v = cw_entry.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_save:
                    ids_to_save.append(str(alt_v))
            for a in cw_entry.get("alias_ids") or []:
                if a and str(a) not in ids_to_save:
                    ids_to_save.append(str(a))

    with _db._db_lock:
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        if ids_to_save:
            s_key = f"{season}" if season is not None else ""
            e_key = f"{episode}" if episode is not None else ""
            written = [f"working_stream_{mid}_{s_key}_{e_key}" for mid in ids_to_save]
            for key in written:
                settings[key] = normalized
            _db._prune_working_streams(settings, keep=written)
            _db._record_stream_history(settings, ids_to_save[0], s_key, e_key, normalized)
        settings.update(settings_values)
        _db._write_db(db)


def clear_working_stream(item_id, season=None, episode=None, failed_stream=None):
    """Clear or invalidate a remembered working stream if it matches the failed stream (or unconditionally if failed_stream is None)."""
    if not item_id:
        return
    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""
    ids_to_check = [str(x) for x in item_id if x] if isinstance(item_id, (list, tuple, set)) else [str(item_id)]
    for mid in list(ids_to_check):
        cached_meta = _db.get_cached_metadata(mid)
        if cached_meta:
            for alt_k in ("imdb_id", "id"):
                alt_v = cached_meta.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_check:
                    ids_to_check.append(str(alt_v))
            for a in cached_meta.get("alias_ids") or []:
                if a and str(a) not in ids_to_check:
                    ids_to_check.append(str(a))
    cw_entry = _db.get_continue_watching_item(ids_to_check)
    if cw_entry:
        for alt_k in ("imdb_id", "id"):
            alt_v = cw_entry.get(alt_k)
            if alt_v and str(alt_v) not in ids_to_check:
                ids_to_check.append(str(alt_v))
        for a in cw_entry.get("alias_ids") or []:
            if a and str(a) not in ids_to_check:
                ids_to_check.append(str(a))

    failed_url = (failed_stream.get("url") or failed_stream.get("magnet")) if isinstance(failed_stream, dict) else None
    failed_hash = (failed_stream.get("hash") or failed_stream.get("infoHash")) if isinstance(failed_stream, dict) else None

    with _db._db_lock:
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        changed = False
        for mid in ids_to_check:
            for key in (f"working_stream_{mid}_{s_key}_{e_key}", f"working_stream_{mid}__"):
                if key in settings:
                    if failed_stream is None:
                        del settings[key]
                        changed = True
                    else:
                        st = settings[key]
                        st_url = (st.get("url") or st.get("magnet")) if isinstance(st, dict) else None
                        st_hash = (st.get("hash") or st.get("infoHash")) if isinstance(st, dict) else None
                        if (failed_url and st_url == failed_url) or (failed_hash and st_hash == failed_hash):
                            del settings[key]
                            changed = True
        if isinstance(failed_stream, dict) and _db._forget_stream_history(settings, ids_to_check, s_key, e_key, failed_stream):
            changed = True
        if changed:
            _db._write_db(db)


def get_working_stream(item_id, season=None, episode=None):
    """Get the remembered working stream/torrent for a movie or series episode."""
    if not item_id:
        return None

    def _is_stream_valid_for_ep(st):
        if season is None or episode is None or not st:
            return True
        try:
            from . import api
            return api.match_stream_to_episode(st, season, episode) != api.MATCH_MISMATCH
        except Exception:
            return True

    ids_to_match = [str(x) for x in item_id if x] if isinstance(item_id, (list, set, tuple)) else [str(item_id)]
    for mid in list(ids_to_match):
        cached_meta = _db.get_cached_metadata(mid)
        if cached_meta:
            for alt_k in ("imdb_id", "id"):
                alt_v = cached_meta.get(alt_k)
                if alt_v and str(alt_v) not in ids_to_match:
                    ids_to_match.append(str(alt_v))
            for a in cached_meta.get("alias_ids") or []:
                if a and str(a) not in ids_to_match:
                    ids_to_match.append(str(a))
    cw_entry = _db.get_continue_watching_item(ids_to_match)
    if cw_entry:
        for alt_k in ("imdb_id", "id"):
            alt_v = cw_entry.get(alt_k)
            if alt_v and str(alt_v) not in ids_to_match:
                ids_to_match.append(str(alt_v))
        for a in cw_entry.get("alias_ids") or []:
            if a and str(a) not in ids_to_match:
                ids_to_match.append(str(a))

    s_key = f"{season}" if season is not None else ""
    e_key = f"{episode}" if episode is not None else ""

    for mid in ids_to_match:
        key = f"working_stream_{mid}_{s_key}_{e_key}"
        saved = _db.get_setting(key, None)
        if saved and _is_stream_valid_for_ep(saved):
            return saved
        if s_key or e_key:
            general_saved = _db.get_setting(f"working_stream_{mid}__", None)
            if general_saved and _is_stream_valid_for_ep(general_saved):
                return general_saved

        # Check remembered season/series pack torrent
        pack_torrent = get_series_pack_torrent(mid, season=season)
        if pack_torrent and not pack_torrent.get("is_http"):
            info_hash = pack_torrent.get("hash")
            cached_files = get_torrent_files(info_hash) if info_hash else []
            if cached_files and season is not None and episode is not None:
                from . import api
                ep_idx = api.find_matching_file_index(cached_files, season=season, episode=episode, strict=True)
                if ep_idx is not None:
                    cand = dict(pack_torrent)
                    cand["file_index"] = ep_idx
                    cand["fileIdx"] = ep_idx
                    if ep_idx < len(cached_files):
                        cand["filename"] = cached_files[ep_idx]["path"]
                    return cand
            elif _is_stream_valid_for_ep(pack_torrent):
                cand = dict(pack_torrent)
                cand["file_index"] = None
                cand["fileIdx"] = None
                return cand

    cw = _db.get_continue_watching_item(ids_to_match)
    if cw:
        cand = None
        if cw.get("selected_torrent"):
            cand = _normalize_stream_for_storage(cw["selected_torrent"])
        elif cw.get("magnet") or cw.get("stream_url") or cw.get("hash"):
            cand = {
                "url": cw.get("stream_url") or cw.get("magnet"),
                "magnet": cw.get("magnet"),
                "hash": cw.get("hash"),
                "file_index": cw.get("file_index"),
                "stream_title": cw.get("stream_title") or cw.get("title"),
                "is_http": bool(cw.get("stream_url") and not str(cw.get("stream_url")).startswith("magnet:")),
            }
        if cand and not cand.get("is_http"):
            info_hash = cand.get("hash")
            cached_files = get_torrent_files(info_hash) if info_hash else []
            if cached_files and season is not None and episode is not None:
                from . import api
                ep_idx = api.find_matching_file_index(cached_files, season=season, episode=episode, strict=True)
                if ep_idx is not None:
                    cand_copy = dict(cand)
                    cand_copy["file_index"] = ep_idx
                    cand_copy["fileIdx"] = ep_idx
                    if ep_idx < len(cached_files):
                        cand_copy["filename"] = cached_files[ep_idx]["path"]
                    return cand_copy
            elif _is_stream_valid_for_ep(cand):
                cand_copy = dict(cand)
                cand_copy["file_index"] = None
                cand_copy["fileIdx"] = None
                return cand_copy
        elif cand and _is_stream_valid_for_ep(cand):
            if season is not None and cw.get("season") is not None and str(cw.get("season")) != str(season):
                return None
            if episode is not None and cw.get("episode") is not None and str(cw.get("episode")) != str(episode):
                return None
            return cand
    return None


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
