# metadata_utils.py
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

"""Validating and merging item metadata, trailer IDs and metadata-hydration listeners."""

from . import database
from . import main_thread
import threading
import re
from .content_filters import is_adult_item, is_content_filtered


def extract_trailer_id(m):
    """
    Extract YouTube trailer ID or URL from any metadata dict or catalog item.
    Handles 'trailer' (str/dict), 'trailerStreams' (list), 'trailers' (list),
    'ytId' / 'youtube_id', and trailer entries within 'videos'.
    """
    if not m or not isinstance(m, dict):
        return None

    # 1. Direct trailer field
    tr = m.get("trailer")
    if tr:
        if isinstance(tr, str) and tr.strip():
            clean = tr.strip()
            if clean.lower() not in ("none", "null", "false", ""):
                return clean
        elif isinstance(tr, dict):
            sub = tr.get("source") or tr.get("ytId") or tr.get("url")
            if sub and str(sub).strip():
                return str(sub).strip()

    # 2. trailerStreams list (standard Cinemeta format)
    trailer_streams = m.get("trailerStreams")
    if trailer_streams and isinstance(trailer_streams, list):
        for ts in trailer_streams:
            if isinstance(ts, dict):
                yt_id = ts.get("ytId") or ts.get("url")
                if yt_id and str(yt_id).strip():
                    return str(yt_id).strip()
            elif isinstance(ts, str) and ts.strip():
                return ts.strip()

    # 3. trailers list (Cinemeta / Stremio format)
    trailers = m.get("trailers")
    if trailers and isinstance(trailers, list):
        for t in trailers:
            if isinstance(t, dict):
                source = t.get("source") or t.get("ytId") or t.get("url")
                if source and str(source).strip():
                    return str(source).strip()
            elif isinstance(t, str) and t.strip():
                return t.strip()

    # 4. Direct ytId or youtube_id
    direct_yt = m.get("ytId") or m.get("youtube_id")
    if direct_yt and isinstance(direct_yt, str) and direct_yt.strip():
        return direct_yt.strip()

    # 5. Check videos list for a trailer entry
    videos = m.get("videos")
    if videos and isinstance(videos, list):
        for v in videos:
            if isinstance(v, dict):
                is_tr = (
                    v.get("trailer") is True
                    or str(v.get("type", "")).lower() == "trailer"
                    or "trailer" in str(v.get("title", "")).lower()
                )
                if is_tr:
                    vid_id = v.get("ytId") or v.get("source") or v.get("id") or v.get("url")
                    if vid_id and str(vid_id).strip():
                        s_vid = str(vid_id).strip()
                        if s_vid.startswith("yt_id:"):
                            return s_vid.split("yt_id:", 1)[1]
                        return s_vid

    return None


_HYDRATION_LISTENERS_LOCK = threading.Lock()


_HYDRATION_LISTENERS = {}


def register_hydration_listener(item_id, callback):
    """Register a UI callback to be notified when item_id metadata hydration completes."""
    if not database.METADATA_HYDRATION_ENABLED or not item_id or not callable(callback):
        return
    iid = str(item_id).strip()
    with _HYDRATION_LISTENERS_LOCK:
        _HYDRATION_LISTENERS.setdefault(iid, []).append(callback)


def unregister_hydration_listener(item_id, callback):
    """Unregister a previously registered UI callback."""
    if not item_id:
        return
    iid = str(item_id).strip()
    with _HYDRATION_LISTENERS_LOCK:
        listeners = _HYDRATION_LISTENERS.get(iid, [])
        if callback in listeners:
            try:
                listeners.remove(callback)
            except ValueError:
                pass
        if not listeners and iid in _HYDRATION_LISTENERS:
            del _HYDRATION_LISTENERS[iid]


def _notify_hydration_listeners(item_id, item_dict):
    """Notify all listeners that hydration has completed, popping any legacy _on_hydrated function."""
    if not item_id:
        return
    iid = str(item_id).strip()
    with _HYDRATION_LISTENERS_LOCK:
        listeners = list(_HYDRATION_LISTENERS.pop(iid, []))

    if isinstance(item_dict, dict):
        legacy_cb = item_dict.pop("_on_hydrated", None)
        if callable(legacy_cb) and legacy_cb not in listeners:
            listeners.append(legacy_cb)

    if listeners and isinstance(item_dict, dict):
        title = item_dict.get("title")
        year = item_dict.get("year")
        poster = item_dict.get("medium_cover_image") or item_dict.get("poster")
        is_adult = bool(database.is_adult_content_hidden() and (is_adult_item(item_dict) or is_content_filtered(item_dict)))
        rating = item_dict.get("imdbRating") or item_dict.get("rating") or item_dict.get("vote_average")
        for cb in listeners:
            if callable(cb):
                try:
                    main_thread.post(cb, title, year, poster, is_adult, rating)
                except Exception:
                    pass


_IMDB_ID_RE = re.compile(r"^tt\d{6,10}$")


def is_imdb_id(value):
    """True only for well-formed IMDb IDs (tt + digits).

    Loose ``startswith("tt")`` checks used to send catalogue pseudo-IDs such as
    ``tt_movie_1`` or ``tt_<slug>`` to Cinemeta, wasting provider requests on
    IDs that can never resolve.
    """
    if not value:
        return False
    return bool(_IMDB_ID_RE.match(str(value).strip()))


def is_valid_meta(res):
    if not res or not isinstance(res, dict):
        return False
    title = str(res.get("title") or res.get("name") or "").strip()
    if not title:
        return False
    lower_title = title.lower()
    if "error getting meta" in lower_title or lower_title.startswith("error ") or lower_title == "failed to load details":
        return False
    if lower_title == "media item" and not res.get("description"):
        return False
    if "synopsis temporarily unavailable" in str(res.get("description", "")).lower() and not res.get("videos"):
        return False
    if str(res.get("id", "")).startswith("ctmdb.") and not res.get("videos"):
        return False

    # Check if title is literally just the raw item ID (e.g. "tt43439241" or "bpx-headline")
    lower_id = str(res.get("id", "")).lower()
    if lower_title == lower_id or re.match(r'^(tt\d{7,10}|bpx-[\w-]+)$', lower_title):
        has_real_desc = bool(res.get("description")) and res.get("description") not in (
            "No synopsis available.", "Synopsis temporarily unavailable.", "HD"
        )
        has_videos = bool(res.get("videos"))
        if not (has_real_desc or has_videos):
            return False

    # Reject junk descriptions that are just dummy radio/placeholder streams
    desc = str(res.get("description", ""))
    if desc.startswith("Stream tt") and "live - Indian FM Radio" in desc:
        return False

    # Incomplete stubs lacking substantive details (no real synopsis/overview, no runtime, no genres, no cast, and no videos) are invalid
    desc_val = str(res.get("description") or res.get("overview") or "").strip()
    has_real_desc = bool(desc_val) and desc_val not in (
        "No synopsis available.", "Synopsis temporarily unavailable.", "HD"
    )
    has_runtime = bool(res.get("runtime"))
    has_genres = bool(res.get("genre") or res.get("genres"))
    has_cast = bool(res.get("cast"))
    has_videos = bool(res.get("videos"))
    if not (has_real_desc or has_runtime or has_genres or has_cast or has_videos):
        return False

    return True


def merge_metadata(base, extra):
    """Merge metadata from multiple providers (e.g. Cinemeta episodes + Addon synopsis/poster/genres)."""
    if not base:
        return extra
    if not extra:
        return base
    merged = dict(base)

    b_title = str(base.get("title", "")).strip()
    e_title = str(extra.get("title", "")).strip()
    if (not b_title or b_title.lower() == str(base.get("id", "")).lower() or re.match(r'^(tt\d{7,10}|bpx-[\w-]+)$', b_title.lower())) and e_title:
        merged["title"] = e_title

    b_desc = str(base.get("description", "")).strip()
    e_desc = str(extra.get("description", "")).strip()
    if (not b_desc or b_desc in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")) and e_desc and e_desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
        merged["description"] = e_desc

    if not merged.get("videos") and extra.get("videos"):
        merged["videos"] = extra["videos"]

    if not merged.get("medium_cover_image") and extra.get("medium_cover_image"):
        merged["medium_cover_image"] = extra["medium_cover_image"]
    if not merged.get("background") and extra.get("background"):
        merged["background"] = extra["background"]

    if (not merged.get("genre") or not merged.get("genres")) and (extra.get("genre") or extra.get("genres")):
        if extra.get("genre"): merged["genre"] = extra["genre"]
        if extra.get("genres"): merged["genres"] = extra["genres"]

    if not merged.get("year") and extra.get("year"):
        merged["year"] = extra["year"]
    if not merged.get("imdbRating") and extra.get("imdbRating"):
        merged["imdbRating"] = extra["imdbRating"]
    if not merged.get("certification") and extra.get("certification"):
        merged["certification"] = extra["certification"]
    if not merged.get("adult") and (extra.get("adult") or extra.get("isAdult")):
        merged["adult"] = True
    if not merged.get("trailer") and extra.get("trailer"):
        merged["trailer"] = extra["trailer"]
    if not merged.get("director") and extra.get("director"):
        merged["director"] = extra["director"]
    if not merged.get("language") and extra.get("language"):
        merged["language"] = extra["language"]
    if not merged.get("language_code") and extra.get("language_code"):
        merged["language_code"] = extra["language_code"]

    return merged


def enrich_metadata_with_language_and_genres(res, imdb_id, media_type="movie", title=None):
    """
    Enriches metadata dictionary with title language and canonical genres from TMDB.
    For non-English titles, the canonical language name (e.g. 'Hindi') is prepended to genres
    matching IMDb title page badge conventions.
    """
    if not res or not isinstance(res, dict):
        return res

    item_id = res.get("id") or imdb_id
    item_title = res.get("title") or title
    try:
        from . import tmdb_helper
        # The year keeps same-named films apart ("My Lucky Star" is five films).
        lang_info = tmdb_helper.fetch_title_language_and_genres(
            item_id, media_type, item_title, year=res.get("year") or None)
        if lang_info:
            if lang_info.get("adult"):
                res["adult"] = True
            if lang_info.get("certification") and not res.get("certification"):
                res["certification"] = lang_info["certification"]
            lang_name = lang_info.get("language_name")
            lang_code = lang_info.get("language_code")
            if lang_name:
                res["language"] = lang_name
            if lang_code:
                res["language_code"] = lang_code

            # Combine existing genres with TMDB genres
            existing_genres = res.get("genres") or []
            if isinstance(existing_genres, str):
                existing_genres = [g.strip() for g in existing_genres.split(",") if g.strip()]
            elif not isinstance(existing_genres, list):
                existing_genres = []

            seen_lower = set(g.lower() for g in existing_genres)
            for tg in lang_info.get("genres", []):
                if tg and tg.lower() not in seen_lower:
                    existing_genres.append(tg)
                    seen_lower.add(tg.lower())

            # For non-English titles, prepend canonical language genre matching IMDb chips
            if lang_name and str(lang_name).strip().lower() != "english":
                clean_lang = str(lang_name).strip()
                if clean_lang.lower() not in seen_lower:
                    existing_genres.insert(0, clean_lang)
                    seen_lower.add(clean_lang.lower())
                elif existing_genres and existing_genres[0].lower() != clean_lang.lower():
                    existing_genres = [g for g in existing_genres if g.lower() != clean_lang.lower()]
                    existing_genres.insert(0, clean_lang)

            if existing_genres:
                res["genres"] = existing_genres
                res["genre"] = ", ".join(existing_genres)
    except Exception as e:
        print(f"[METADATA] Failed to enrich language and genres for {item_id}: {e}")

    return res


def extract_image_url(m):
    """The first usable artwork address of an item, its poster first; "" if none."""
    if not isinstance(m, dict):
        return ""
    candidates = [
        m.get("medium_cover_image"),
        m.get("poster"),
        m.get("logo"),
        m.get("icon"),
        m.get("thumbnail"),
        m.get("banner"),
        m.get("background"),
        m.get("image"),
        m.get("cover")
    ]
    for url in candidates:
        if isinstance(url, str):
            url = url.strip()
            if url.startswith("//"):
                return "https:" + url
            if url.startswith("http://") or url.startswith("https://"):
                return url
    return ""
