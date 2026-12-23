# api_hydration.py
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

"""Background metadata hydration for catalog items and saving resolved metadata."""

import json
import urllib.request
import urllib.parse
import urllib.error
import time
import logging
from . import database
from . import tmdb_helper
from .tmdb_helper import fetch_tmdb_standalone_metadata
import concurrent.futures
import threading
import queue
import re
from .content_filters import is_content_filtered, is_adult_item
from .metadata_utils import (
    extract_trailer_id,
    _notify_hydration_listeners,
    is_valid_meta,
    merge_metadata,
    enrich_metadata_with_language_and_genres,
)


# --- Polite Background Metadata Hydration Queue ---
_HYDRATION_QUEUE = queue.Queue(maxsize=10000)


_HYDRATION_BACKFILL_QUEUE = queue.Queue(maxsize=10000)


_HYDRATION_SEEN = set()


_HYDRATION_LOCK = threading.Lock()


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


def _run_metadata_hydration_worker():
    """Background daemon worker that hydrates metadata politely at <=2.5 req/sec."""
    last_job_at = time.monotonic()
    while True:
        try:
            try:
                hydration_job = _HYDRATION_QUEUE.get_nowait()
                job_queue = _HYDRATION_QUEUE
            except queue.Empty:
                # Short waits: a card queued meanwhile must not wait for the
                # backfill queue. The worker ends after 30 s without work.
                job_queue = _HYDRATION_BACKFILL_QUEUE
                try:
                    hydration_job = job_queue.get(timeout=0.25)
                except queue.Empty:
                    if time.monotonic() - last_job_at < 30:
                        continue
                    break
            last_job_at = time.monotonic()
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
            if _api.is_provider_in_cooldown("v3-cinemeta.strem.io") or _api.is_provider_in_cooldown("cinemeta.strem.io"):
                time.sleep(5)
                continue

            # 3. Polite rate-limiting: 350ms delay between calls = ~2.8 requests/second max
            time.sleep(0.35)

            # 4. Fetch metadata from Cinemeta (keep forever)
            c_url = f"https://v3-cinemeta.strem.io/meta/{m_type}/{item_id}.json"
            refresh_age = 0 if force_refresh else 168
            meta_res = _api._get_cached_request(c_url, max_age_hours=refresh_age, timeout=3.0)
            if not meta_res or not isinstance(meta_res.get("meta"), dict):
                alt_url = f"https://cinemeta-live.strem.io/meta/{m_type}/{item_id}.json"
                meta_res = _api._get_cached_request(alt_url, max_age_hours=refresh_age, timeout=3.0)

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
                        tmdb_data = tmdb_helper.fetch_title_language_and_genres(item_id, media_type=m_type, title=title_str, force_refresh=force_refresh,
                                                                              year=meta_dict.get("year") or clean_year_val or None)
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
        items[:] = [m for m in items if not (_api.is_adult_item(m) or _api.is_content_filtered(m))]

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
                            t_data = _api._get_cached_request(url, max_age_hours=_api.METADATA_CACHE_HOURS, timeout=2.5)
                            if t_data and t_data.get("poster_path"):
                                p_url = f"https://image.tmdb.org/t/p/w500{t_data['poster_path']}"
                                b_url = f"https://image.tmdb.org/t/p/w1280{t_data['backdrop_path']}" if t_data.get("backdrop_path") else None
                                return p_url, b_url
                        tmdb_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{c_type}/tmdb:{t_id}.json"
                        tmdb_data = _api._get_cached_request(tmdb_url, max_age_hours=_api.METADATA_CACHE_HOURS, timeout=2.5)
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
                        with urllib.request.urlopen(req, timeout=2.5, context=_api._SSL_CONTEXT) as response:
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
            cm_data = _api._get_cached_request(cm_url, max_age_hours=_api.METADATA_CACHE_HOURS, timeout=2.5)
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
            tmdb_extra = _api.fetch_tmdb_standalone_metadata(imdb_id, media_type=media_type, title=title, poster=poster, year=expected_year)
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

    if database.is_adult_content_hidden() and _api.is_adult_item(res):
        print(f"[SAFE SEARCH] Filtered content blocked: {res.get('title')}")
        return None

    return res


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
