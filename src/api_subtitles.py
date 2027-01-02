# api_subtitles.py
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

"""Subtitles: preferred languages, picking a track, addon and online subtitle search, and downloading."""

import json
import urllib.request
import urllib.parse
import urllib.error
import os
import hashlib
import logging
import zlib
from . import database
from .tmdb_helper import resolve_to_imdb_id
import concurrent.futures
import re
from .net_utils import (
    _is_remote_http_url,
    _decompress_capped,
    _write_file_atomically,
)
from .media_languages import (
    _build_language_rank_sets,
    is_sdh_track,
    _filter_subtitles_by_language,
    get_language_name,
)


def get_user_preferred_languages():
    """Retrieve user preferred subtitle languages string from settings."""
    try:
        from .settings_store import settings
        pref_langs_str = settings.get_string("subtitle-languages")
    except Exception:
        pref_langs_str = ""

    return pref_langs_str or ""


def _parse_preferred_languages():
    """Return the user's subtitle language preferences, defaulting to English."""
    pref = _api.get_user_preferred_languages()
    raw_langs = [l.strip().lower() for l in pref.replace(";", ",").split(",") if l.strip()]
    return raw_langs or ["en", "eng", "english"]


def find_best_subtitle_track(tracks, preferred_langs=None, only_embedded=False):
    """
    Find the best subtitle track from tracks according to:
    1. Language preference order (from user settings or argument)
    2. Dialogue priority (standard dialogue preferred over SDH in the same language)
    3. Full dialogue over forced subtitles
    4. Default track flag
    5. Track ID order
    Returns the best track dict, or None if no acceptable track is found.
    """
    if not tracks:
        return None

    if preferred_langs is None:
        raw_langs = _parse_preferred_languages()
    elif isinstance(preferred_langs, str):
        raw_langs = [l.strip().lower() for l in preferred_langs.replace(";", ",").split(",") if l.strip()]
        raw_langs = raw_langs or ["en", "eng", "english"]
    else:
        raw_langs = [str(l).strip().lower() for l in preferred_langs if str(l).strip()]
        raw_langs = raw_langs or ["en", "eng", "english"]

    rank_sets = _build_language_rank_sets(raw_langs)

    candidates = []
    for track in tracks:
        if not isinstance(track, dict) or track.get("type") != "sub":
            continue
        if only_embedded and track.get("external"):
            continue

        raw_sub_lang = str(track.get("lang") or "").lower().strip()
        sub_lang_clean = raw_sub_lang.split("-")[0].split("_")[0]
        track_title = str(track.get("title") or "").lower()
        sdh = is_sdh_track(track)
        is_forced = bool(track.get("forced"))
        is_default = bool(track.get("default"))
        track_id = int(track.get("id", 0))

        matched_rank = 999
        for idx, rset in enumerate(rank_sets):
            if raw_sub_lang in rset or sub_lang_clean in rset:
                matched_rank = idx
                break
            for item in rset:
                if len(item) >= 3 and re.search(r"\b" + re.escape(item) + r"\b", track_title):
                    matched_rank = idx
                    break
                elif len(item) == 2 and re.search(r"[\(\[\{\s]" + re.escape(item) + r"[\)\]\}\s]", f" {track_title} "):
                    matched_rank = idx
                    break
            if matched_rank < 999:
                break

        # Fallback for undetermined / missing language tags
        if matched_rank == 999 and (not raw_sub_lang or raw_sub_lang in ["und", "unk", "unknown"]):
            if not sdh:
                matched_rank = 500
            elif is_default:
                matched_rank = 501
            else:
                matched_rank = 502

        if matched_rank < 999:
            score = (matched_rank, 1 if sdh else 0, 1 if is_forced else 0, 0 if is_default else 1, track_id)
            candidates.append((score, track))

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


# The bundled OpenSubtitles addon's older endpoints still answer with tracks
# v3 lacks. They are queried only while that addon is enabled.
_OPENSUBTITLES_LEGACY_BASES = ("https://subtitles.strem.io", "https://opensubtitles.strem.io")


def _is_opensubtitles_addon(addon):
    return (addon.get("id") == "org.stremio.opensubtitlesv3"
            or "opensubtitles-v3.strem.io" in str(addon.get("manifest_url", "")).lower())


def _subtitle_sources(media_type, item_id, sub_path):
    """(source name, url) for each enabled addon serving subtitles for this item.
    Nothing is built in: with every subtitles addon off, nothing is queried."""
    sources = []
    seen = set()

    def _add(name, url):
        if url not in seen:
            seen.add(url)
            sources.append((name, url))

    try:
        addons = database.get_addons()
    except Exception:
        return sources
    for addon in addons:
        try:
            if not _api.has_subtitles_resource(addon, media_type=media_type, item_id=item_id):
                continue
        except Exception:
            continue
        base_url = addon.get("url", "") or addon.get("manifest_url", "")
        base_url = base_url.rsplit("/manifest.json", 1)[0]
        if not base_url:
            continue
        name = addon.get("name") or "Addon"
        _add(name, f"{base_url}/subtitles/{sub_path}")
        if _is_opensubtitles_addon(addon):
            for legacy in _OPENSUBTITLES_LEGACY_BASES:
                _add("OpenSubtitles", f"{legacy}/subtitles/{sub_path}")
    return sources


def has_subtitle_addons():
    """True when at least one enabled addon serves subtitles, online or not:
    an addon that is merely unreachable is still switched on."""
    def _serves_subtitles(addon):
        if not isinstance(addon, dict) or not addon.get("enabled", True):
            return False
        return any((r if isinstance(r, str) else (r or {}).get("name", "")) == "subtitles"
                   for r in addon.get("resources") or [])
    try:
        return any(_serves_subtitles(a) for a in database.get_addons())
    except Exception:
        return False


def get_subtitles(imdb_id, media_type="movie", season=None, episode=None, stream_subtitles=None, title=None):
    all_subs = []
    if stream_subtitles and isinstance(stream_subtitles, list):
        for s in stream_subtitles:
            if isinstance(s, dict) and s.get("url"):
                all_subs.append(s)

    resolved_imdb = _api.resolve_to_imdb_id(imdb_id, media_type, title=title) if (imdb_id or title) else None
    
    actual_media = "series" if media_type in ["series", "tv", "anime"] else media_type
    if season is not None and episode is not None:
        actual_media = "series"

    pref_langs = _parse_preferred_languages()
    rank_sets = _build_language_rank_sets(pref_langs)
    # Subtitles are filtered by language below, so the preference must be part
    # of the key. Otherwise a list fetched for one language is replayed
    # unfiltered after the preference changes.
    lang_key = re.sub(r"[^a-z0-9._-]+", "_", "-".join(pref_langs)) or "default"

    urls_to_try = []
    if resolved_imdb and str(resolved_imdb).startswith("tt"):
        clean_imdb = str(resolved_imdb).split(":")[0]
        if actual_media == "series" and season is not None and episode is not None:
            sub_path = f"series/{clean_imdb}:{int(season)}:{int(episode)}.json"
        else:
            sub_path = f"movie/{clean_imdb}.json"
        urls_to_try = [u for _, u in _subtitle_sources(actual_media, resolved_imdb, sub_path)]

    # The enabled sources are part of the key too, so turning a subtitles
    # addon off does not keep replaying its tracks from the cache.
    sources_key = hashlib.sha1("\n".join(sorted(urls_to_try)).encode("utf-8")).hexdigest()[:10]
    cache_key = f"subs_{resolved_imdb or imdb_id}_{actual_media}_{season}_{episode}_{lang_key}_{sources_key}"
    if not stream_subtitles:
        cached = database.get_cached_subtitles(cache_key, max_age_hours=24)
        if cached is not None:
            # Re-filter even cached rows: older builds cached unfiltered lists.
            cached = _filter_subtitles_by_language(cached, rank_sets)
            if cached:
                return cached

    if urls_to_try:
        def _fetch_sub_url(sub_url):
            try:
                req = urllib.request.Request(
                    sub_url,
                    headers={
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                        'Accept-Encoding': 'gzip, deflate'
                    }
                )
                with urllib.request.urlopen(req, timeout=3.5, context=_api._SSL_CONTEXT) as response:
                    raw_data = response.read(_api._SUBTITLE_MAX_DOWNLOAD_BYTES + 1)
                    if len(raw_data) > _api._SUBTITLE_MAX_DOWNLOAD_BYTES:
                        return []
                    encoding = response.headers.get("Content-Encoding", "").lower()
                    if encoding == "gzip" or raw_data.startswith(b"\x1f\x8b"):
                        try:
                            raw_data = _decompress_capped(raw_data, 16 + zlib.MAX_WBITS, _api._SUBTITLE_MAX_DECODED_BYTES)
                        except zlib.error:
                            pass
                    data = json.loads(raw_data.decode('utf-8'))
                    return data.get("subtitles", [])
            except urllib.error.HTTPError as e:
                try:
                    e.close()
                except Exception:
                    pass
                logging.debug(f"HTTP error {e.code} fetching subtitles from {sub_url}")
                return []
            except Exception as e:
                logging.debug(f"Error fetching subtitles from {sub_url}: {e}")
                return []

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(urls_to_try), 6)) as executor:
                fut_to_url = {executor.submit(_fetch_sub_url, u): u for u in urls_to_try}
                try:
                    for fut in concurrent.futures.as_completed(fut_to_url, timeout=4.0):
                        try:
                            items = fut.result()
                            if items:
                                all_subs.extend(items)
                        except Exception:
                            pass
                except concurrent.futures.TimeoutError:
                    pass
        except RuntimeError as e:
            if "shutdown" not in str(e).lower() and "interpreter" not in str(e).lower():
                raise

    # Deduplicate subtitles by URL to prevent loading identical tracks multiple times
    seen_urls = set()
    unique_subs = []
    for s in all_subs:
        url = s.get("url")
        if url:
            if url not in seen_urls:
                seen_urls.add(url)
                unique_subs.append(s)
        else:
            unique_subs.append(s)
    all_subs = unique_subs

    # Never surface a language the user did not ask for. Returning every
    # subtitle when nothing matched made the app select (and cache) arbitrary
    # tracks, e.g. Bengali for a user who prefers English.
    res_list = _filter_subtitles_by_language(all_subs, rank_sets)
    if res_list:
        database.save_cached_subtitles(cache_key, res_list)
    return res_list


def search_subtitles_online(query="", imdb_id=None, media_type="movie", season=None, episode=None):
    """
    Search the enabled subtitle addons (OpenSubtitles is one, on by default)
    for subtitles without language filtering.
    Returns a list of subtitle dicts with metadata:
    {
        'id': ...,
        'url': ...,
        'lang': ...,
        'lang_name': ...,
        'file_name': ...,
        'release_name': ...,
        'fps': ...,
        'format': ...,
        'source': ...,
    }
    """
    clean_imdb = None
    if imdb_id and str(imdb_id).startswith("tt"):
        clean_imdb = str(imdb_id).split(":")[0]
    elif imdb_id:
        clean_imdb = _api.resolve_to_imdb_id(imdb_id, media_type, title=query)

    actual_media = "series" if media_type in ["series", "tv", "anime"] else (media_type or "movie")
    if season is not None and episode is not None:
        actual_media = "series"

    # If we still do not have a valid IMDb ID (tt...), search Cinemeta by query
    if (not clean_imdb or not str(clean_imdb).startswith("tt")) and query:
        clean_query = re.sub(r'[\(\[\{].*?[\)\]\}]', '', str(query))
        clean_query = re.sub(r'\b(19\d\d|20\d\d)\b.*', '', clean_query)
        clean_query = re.sub(r'[sS]\d+[eE]\d+.*', '', clean_query)
        clean_query = re.sub(r'\b(480p|720p|1080p|2160p|4k|bluray|web-dl|webrip|x264|x265|hevc)\b.*', '', clean_query, flags=re.IGNORECASE)
        clean_query = clean_query.replace(".", " ").replace("_", " ").strip()
        if not clean_query:
            clean_query = str(query).strip()

        search_types = [actual_media, "series" if actual_media == "movie" else "movie"]
        for stype in search_types:
            try:
                c_url = f"https://v3-cinemeta.strem.io/catalog/{stype}/top/search={urllib.parse.quote(clean_query, safe='')}.json"
                data = _api._get_cached_request(c_url, max_age_hours=2, timeout=4.0)
                metas = data.get("metas", []) if isinstance(data, dict) else []
                if metas and metas[0].get("id", "").startswith("tt"):
                    clean_imdb = metas[0]["id"]
                    if stype == "series":
                        actual_media = "series"
                    break
            except Exception as e:
                logging.debug(f"Cinemeta subtitle search error: {e}")

    if not clean_imdb or not str(clean_imdb).startswith("tt"):
        logging.warning(f"Could not resolve valid IMDb ID for subtitles query='{query}', imdb_id='{imdb_id}'")
        return []

    clean_imdb = str(clean_imdb).split(":")[0]
    if actual_media == "series" and season is not None and episode is not None:
        sub_path = f"series/{clean_imdb}:{int(season)}:{int(episode)}.json"
    else:
        sub_path = f"movie/{clean_imdb}.json"

    urls_to_try = _subtitle_sources(actual_media, clean_imdb, sub_path)
    if not urls_to_try:
        logging.info("No subtitles addon is enabled; skipping the online subtitle search")
        return []

    def _fetch_sub_url(source_name, sub_url):
        try:
            data = _api._get_cached_request(sub_url, max_age_hours=24, timeout=4.5)
            items = data.get("subtitles", []) if isinstance(data, dict) else []
            for it in items:
                if isinstance(it, dict):
                    it["_source"] = source_name
            return items
        except Exception as e:
            logging.debug(f"Error fetching subtitles from {sub_url}: {e}")
            return []

    raw_subs = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(urls_to_try), 6)) as executor:
            fut_to_info = {executor.submit(_fetch_sub_url, s_name, u): (s_name, u) for s_name, u in urls_to_try}
            try:
                for fut in concurrent.futures.as_completed(fut_to_info, timeout=5.0):
                    try:
                        items = fut.result()
                        if items:
                            raw_subs.extend(items)
                    except Exception:
                        pass
            except concurrent.futures.TimeoutError:
                pass
    except RuntimeError as e:
        if "shutdown" not in str(e).lower() and "interpreter" not in str(e).lower():
            raise

    seen_urls = set()
    results = []
    for s in raw_subs:
        url = s.get("url")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        lang_code = s.get("lang") or "und"
        file_name = s.get("subtitleFileName") or ""
        release_name = s.get("movieReleaseName") or s.get("name") or file_name or "Subtitle"
        fps = s.get("fpsMilli")
        fps_str = f"{fps / 1000:.3f}".rstrip('0').rstrip('.') + " fps" if fps else ""
        source = s.get("_source", "Addon")

        results.append({
            "id": s.get("id", str(len(results) + 1)),
            "url": url,
            "lang": lang_code,
            "lang_name": get_language_name(lang_code),
            "file_name": file_name,
            "release_name": release_name,
            "fps": fps_str,
            "format": s.get("format", "SRT"),
            "source": source,
        })

    return results


def _fetch_subtitle_bytes(sub_url):
    """Download a subtitle body with scheme and size limits. Raises on error."""
    if not _is_remote_http_url(sub_url):
        raise ValueError("subtitle URL must be http(s)")
    req = urllib.request.Request(
        sub_url,
        headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept-Encoding': 'gzip, deflate'
        }
    )
    with urllib.request.urlopen(req, timeout=10, context=_api._SSL_CONTEXT) as response:
        data = response.read(_api._SUBTITLE_MAX_DOWNLOAD_BYTES + 1)
        if len(data) > _api._SUBTITLE_MAX_DOWNLOAD_BYTES:
            raise ValueError("subtitle download exceeds size limit")
        encoding = response.headers.get("Content-Encoding", "").lower()
    if encoding == "gzip" or data.startswith(b"\x1f\x8b"):
        try:
            data = _decompress_capped(data, 16 + zlib.MAX_WBITS, _api._SUBTITLE_MAX_DECODED_BYTES)
        except zlib.error as ge:
            logging.debug(f"Gzip decompression error: {ge}")
    elif encoding == "deflate":
        try:
            data = _decompress_capped(data, zlib.MAX_WBITS, _api._SUBTITLE_MAX_DECODED_BYTES)
        except zlib.error:
            try:
                data = _decompress_capped(data, -zlib.MAX_WBITS, _api._SUBTITLE_MAX_DECODED_BYTES)
            except zlib.error:
                pass
    return data


def download_subtitle(sub_url, filename):
    sub_dir = os.path.join(database.CONFIG_DIR, "subtitles")
    os.makedirs(sub_dir, exist_ok=True)

    if not filename.endswith('.srt') and not filename.endswith('.vtt'):
        filename += '.srt'

    filename = "".join([c for c in filename if c.isalpha() or c.isdigit() or c in (' ', '-', '_', '.')]).rstrip()
    file_path = os.path.join(sub_dir, filename)

    try:
        _write_file_atomically(file_path, _fetch_subtitle_bytes(sub_url))
        return file_path
    except urllib.error.HTTPError as e:
        logging.debug(f"HTTP Error {e.code} downloading subtitle")
        try:
            e.close()
        except Exception:
            pass
        return None
    except Exception as e:
        logging.debug(f"Error downloading subtitle: {e}")
        return None


def download_subtitle_to_path(sub_url, file_path):
    dir_name = os.path.dirname(file_path)
    base_name = os.path.basename(file_path)
    base_name = "".join([c for c in base_name if c.isalpha() or c.isdigit() or c in (' ', '-', '_', '.', '(', ')', '[', ']')]).rstrip()

    file_path = os.path.join(dir_name, base_name)
    os.makedirs(dir_name, exist_ok=True)

    try:
        _write_file_atomically(file_path, _fetch_subtitle_bytes(sub_url))
        return file_path
    except urllib.error.HTTPError as e:
        logging.debug(f"HTTP Error {e.code} downloading subtitle")
        try:
            e.close()
        except Exception:
            pass
        return None
    except Exception as e:
        logging.debug(f"Error downloading subtitle: {e}")
        return None


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
