# tmdb_ids.py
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

"""Resolving ids between TMDb, IMDb and provider routes: provider item ids, title variants and similarity, IMDb/TMDb lookups and exact-title ranking."""

import re
import urllib.parse
import json
import base64
import concurrent.futures
from . import database
from .stream_matching import is_custom_plugin_route_id


_PROVIDER_B64_ID_RE = re.compile(r"^dsx:[a-z]+:([A-Za-z0-9+/_=-]+)")


_TMDB_META_ADDON = "https://94c8cb9f702d-tmdb-addon.baby-beamup.club"


def _decode_provider_item_id(item_id):
    """Decode provider-specific IDs that embed metadata as base64 JSON.

    Some providers' IDs look like ``dsx:c:<base64>`` (catalog) or ``dsx:e:<base64>:S:E``
    (episode). The payload holds the TMDB key (``#m<id>`` for movies, ``#t<id>``
    for series), a title and, for episodes, the season/episode pair. Without
    decoding, no IMDb/TMDB ID exists for the item, so addons that only accept
    ``tt``/``tmdb:`` (torrent addons and the like) are never queried.
    """
    if not item_id:
        return None
    match = _PROVIDER_B64_ID_RE.match(str(item_id))
    if not match:
        return None
    b64 = match.group(1)
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_").decode("utf-8", "ignore"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None

    info = {}
    key_match = re.match(r"^#([a-z])(\d+)$", str(payload.get("k") or ""))
    if key_match:
        info["tmdb_id"] = key_match.group(2)
        info["tmdb_type"] = "movie" if key_match.group(1) == "m" else "tv"

    title = payload.get("t") or payload.get("o")
    if isinstance(title, str) and title.strip():
        info["title"] = title.strip()

    seasons = payload.get("se")
    if isinstance(seasons, (list, tuple)) and len(seasons) >= 2:
        try:
            info["season"] = int(seasons[0])
            info["episode"] = int(seasons[1])
        except (TypeError, ValueError):
            pass

    kind = str(payload.get("s") or "").lower()
    if info.get("season") is not None or kind in ("web", "series", "tv"):
        info["media_type"] = "series"
    elif info.get("tmdb_type") == "movie":
        info["media_type"] = "movie"

    return info or None


def normalize_title_variants(title):
    """Generate title variants for resilient searching across IMDb and TMDB.
    Handles concatenated words/camelCase ('KeTop' -> 'Ke Top'),
    'percent' <-> '%', and digit/word boundaries.
    """
    if not title:
        return []
    title = str(title).strip()
    variants = [title]
    # Split camelCase and joined words like 'KeTop' -> 'Ke Top'
    spaced = re.sub(r'([a-z])([A-Z])', r'\1 \2', title)
    spaced = re.sub(r'([a-zA-Z])(\d)', r'\1 \2', spaced)
    spaced = re.sub(r'(\d)([a-zA-Z])', r'\1 \2', spaced)
    spaced = re.sub(r'\s+', ' ', spaced).strip()
    if spaced not in variants:
        variants.append(spaced)
    for base in [title, spaced]:
        percent_sub = re.sub(r'\bpercent\b', '%', base, flags=re.I).strip()
        if percent_sub not in variants:
            variants.append(percent_sub)
        word_percent = re.sub(r'%', 'percent', base).strip()
        if word_percent not in variants:
            variants.append(word_percent)
    return variants


def is_similar_title(t1, t2):
    """Check if two titles refer to the same media item, avoiding false positives."""
    if not t1 or not t2:
        return False
    w1 = set(re.findall(r'\w+', str(t1).lower()))
    w2 = set(re.findall(r'\w+', str(t2).lower()))
    if not w1 or not w2:
        return False
    # Stopwords in English / Hindi / common serial markers
    stop = {"the", "a", "an", "and", "of", "in", "to", "ke", "ka", "ki", "hai", "se", "ek", "percent"}
    w1_sig = w1 - stop
    w2_sig = w2 - stop
    if not w1_sig or not w2_sig:
        return bool(w1 & w2)
    overlap = len(w1_sig & w2_sig)
    return (overlap / max(len(w1_sig), len(w2_sig))) >= 0.75


def _tmdb_id_to_imdb(tmdb_id, tmdb_type="movie"):
    """Map a TMDB numeric ID to an IMDb ``tt`` ID."""
    if not tmdb_id:
        return None
    tmdb_type = "tv" if tmdb_type == "tv" else "movie"
    api_key = _th.get_tmdb_api_key()
    if api_key:
        try:
            find_url = f"https://api.themoviedb.org/3/{tmdb_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids"
            data = _th._get_cached_request(find_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=3.0)
            imdb = (data or {}).get("imdb_id") or ((data or {}).get("external_ids") or {}).get("imdb_id")
            if imdb and str(imdb).startswith("tt"):
                return str(imdb)
        except Exception:
            pass
    try:
        c_type = "series" if tmdb_type == "tv" else "movie"
        addon_url = f"{_TMDB_META_ADDON}/meta/{c_type}/tmdb:{tmdb_id}.json"
        data = _th._get_cached_request(addon_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=3.0)
        imdb = ((data or {}).get("meta") or {}).get("imdb_id")
        if imdb and str(imdb).startswith("tt"):
            return str(imdb)
    except Exception:
        pass
    return None


def resolve_to_imdb_id(imdb_id, media_type, title=None):
    """
    Resolves a TMDB ID or raw ID to an IMDB ID using multiple fallback strategies.
    If the ID is already an IMDB ID, returns it clean (tt...).
    """
    if isinstance(imdb_id, list):
        return [_th.resolve_to_imdb_id(i, media_type, title) for i in imdb_id]
        
    if not imdb_id and not title:
        return None

    orig_id = str(imdb_id).strip() if imdb_id else None

    if imdb_id:
        str_id = str(imdb_id).strip()
        if str_id.startswith("ctmdb."):
            return str_id
        if str_id.startswith("tt"):
            return str_id.split(":")[0]
        if str_id.startswith("tpb_ctl:"):
            try:
                raw_b64 = str_id.split("tpb_ctl:", 1)[1]
                payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
                p_url = payload.get("poster", "")
                tt_match = re.search(r'\b(tt\d{7,8})\b', p_url)
                if tt_match:
                    return tt_match.group(1)
            except Exception:
                pass
        tt_match = re.search(r'\b(tt\d{7,8})\b', str_id)
        if tt_match:
            return tt_match.group(1)

    custom_info = _decode_provider_item_id(imdb_id)
    if custom_info:
        media_type = custom_info.get("media_type") or media_type
        if custom_info.get("tmdb_id"):
            resolved = _th._tmdb_id_to_imdb(custom_info["tmdb_id"], custom_info.get("tmdb_type"))
            if resolved:
                return resolved
        title = title or custom_info.get("title")

    is_tmdb = False
    if imdb_id and not custom_info:
        str_id = str(imdb_id).strip()
        if str_id.startswith("bolly:") or str_id.startswith("hub:"):
            is_tmdb = True
            if ":s:" in str_id:
                media_type = "series"
            elif ":m:" in str_id:
                media_type = "movie"
        else:
            is_tmdb = str_id.startswith("tmdb:") or str_id.isdigit()
        if not is_tmdb:
            return str_id
        
    resolved_id = None
    c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
    
    # 1. Try official TMDB API (only for genuine TMDB IDs)
    if is_tmdb and imdb_id:
        try:
            tmdb_api_key = _th.get_tmdb_api_key()
            if tmdb_api_key:
                tmdb_id = str(imdb_id).split(":")[-1] if ":" in str(imdb_id) else str(imdb_id).split(".")[-1]
                tmdb_type = "tv" if c_type == "series" else "movie"
                tmdb_url = f"https://api.themoviedb.org/3/{tmdb_type}/{tmdb_id}?api_key={tmdb_api_key}&append_to_response=external_ids"
                
                tmdb_data = _th._get_cached_request(tmdb_url, max_age_hours=_th.METADATA_CACHE_HOURS)
                if tmdb_data and "external_ids" in tmdb_data:
                    resolved_id = tmdb_data["external_ids"].get("imdb_id")
        except Exception:
            pass
            
        # 2. Try the public Stremio TMDB addon
        if not resolved_id:
            try:
                tmdb_id = str(imdb_id).split(":")[-1] if ":" in str(imdb_id) else str(imdb_id).split(".")[-1]
                addon_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{c_type}/tmdb:{tmdb_id}.json"
                addon_data = _th._get_cached_request(addon_url, max_age_hours=_th.METADATA_CACHE_HOURS)
                if addon_data and "meta" in addon_data:
                    resolved_id = addon_data["meta"].get("imdb_id")
            except Exception:
                pass

    # 3. Fallback: Search by title across Cinemeta, IMDb suggestions, and TMDB
    if not resolved_id and title and title != "Loading...":
        variants = normalize_title_variants(title)

        # 3a. Cinemeta search
        for v in variants:
            try:
                search_url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={urllib.parse.quote(v)}.json"
                search_data = _th._get_cached_request(search_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=2.0)
                if search_data and "metas" in search_data:
                    for m in search_data["metas"]:
                        m_id = m.get("imdb_id") or m.get("id", "")
                        m_name = m.get("name", "")
                        if str(m_id).startswith("tt") and is_similar_title(v, m_name):
                            resolved_id = m_id
                            break
                if resolved_id:
                    break
            except Exception:
                pass

        # 3b. IMDb suggestion API
        if not resolved_id:
            for v in variants:
                try:
                    clean = re.sub(r'[^a-zA-Z0-9]', '_', v).lower()
                    clean = re.sub(r'_+', '_', clean).strip('_')
                    if not clean:
                        continue
                    first_char = clean[0]
                    imdb_url = f"https://v3.sg.media-imdb.com/suggestion/{first_char}/{urllib.parse.quote(clean)}.json"
                    req = urllib.request.Request(imdb_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'})
                    with urllib.request.urlopen(req, timeout=2.5) as response:
                        s_data = json.loads(response.read().decode('utf-8', errors='ignore'))
                        if s_data and "d" in s_data:
                            for item in s_data["d"]:
                                m_id = item.get("id", "")
                                m_name = item.get("l", "")
                                if str(m_id).startswith("tt") and is_similar_title(v, m_name):
                                    resolved_id = m_id
                                    break
                    if resolved_id:
                        break
                except Exception:
                    pass

        # 3c. TMDB search
        if not resolved_id:
            api_key = _th.get_tmdb_api_key()
            if api_key:
                tmdb_media_type = "tv" if c_type == "series" else "movie"
                for v in variants:
                    try:
                        tmdb_search_url = f"https://api.themoviedb.org/3/search/{tmdb_media_type}?api_key={api_key}&query={urllib.parse.quote(v)}"
                        t_data = _th._get_cached_request(tmdb_search_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=2.5)
                        if t_data and t_data.get("results"):
                            for res0 in t_data["results"]:
                                r_name = res0.get("name") or res0.get("title") or ""
                                if is_similar_title(v, r_name):
                                    t_id = res0.get("id")
                                    if t_id:
                                        resolved_id = _th._tmdb_id_to_imdb(str(t_id), tmdb_media_type) or f"tmdb:{t_id}"
                                        break
                        if resolved_id:
                            break
                    except Exception:
                        pass
            
    return resolved_id or orig_id


def resolve_all_provider_ids(item_id, media_type="movie", title=None):
    """
    Returns a list of all distinct provider IDs (IMDB tt..., TMDB, provider-encoded dsx:...)
    for the given media item so all stream addons (by IMDb, TMDB or their own IDs) can be queried.
    Optimized to only perform network lookups if at least one installed stream addon requires that ID prefix.
    """
    ids = set()
    if isinstance(item_id, list):
        for i in item_id:
            if i: ids.add(str(i))
    elif item_id:
        ids.add(str(item_id))

    # Add TMDB format if item starts with bolly: or hub:
    for single_id in list(ids):
        str_s = str(single_id)
        if str_s.startswith("bolly:") or str_s.startswith("hub:"):
            tmdb_num = str_s.split(":")[-1]
            if tmdb_num.isdigit():
                ids.add(f"tmdb:{tmdb_num}")
                if ":s:" in str_s:
                    media_type = "series"
                elif ":m:" in str_s:
                    media_type = "movie"

    # Decode provider-encoded IDs (e.g. dsx:c:<base64 JSON>) so the
    # embedded TMDB id can be offered to addons that do not understand dsx:.
    for single_id in list(ids):
        info = _decode_provider_item_id(single_id)
        if not info:
            continue
        if info.get("tmdb_id"):
            ids.add(f"tmdb:{info['tmdb_id']}")
        if info.get("media_type"):
            media_type = info["media_type"]
        if not title and info.get("title"):
            title = info["title"]

    # Determine what prefixes are actually needed by installed stream addons
    installed_addons = [a for a in database.get_addons() if a.get("enabled", True) and not a.get("manifest_url", "").startswith("builtin://")]
    needed_prefixes = set()
    for a in installed_addons:
        prefixes = a.get("idPrefixes")
        if prefixes:
            for p in prefixes:
                needed_prefixes.add(str(p).lower())
        else:
            # Addon with no idPrefixes might support any prefix or default tt
            needed_prefixes.add("tt")

    has_enabled_plugins = False
    try:
        from . import plugins
        if plugins.is_plugins_enabled() and len(plugins.get_enabled_scrapers_for_type(media_type or "movie")) > 0:
            has_enabled_plugins = True
    except Exception:
        has_enabled_plugins = False

    needs_tmdb = has_enabled_plugins or any(p.startswith("tmdb") for p in needed_prefixes)
    has_tt = any(str(i).startswith("tt") for i in ids)

    # If we already have tt... and don't need tmdb, return immediately!
    if has_tt and not needs_tmdb:
        return list(ids)

    def task_imdb():
        res = _th.resolve_to_imdb_id(item_id, media_type, title)
        if isinstance(res, list): return res
        return [res] if res else []

    def _title_match(metas, t_lower):
        # A contained match such as "Escape" -> "Escape Room" can select a
        # different film. Stream ID resolution only accepts an exact title.
        for m in metas:
            m_id = m.get("imdb_id") or m.get("id", "")
            if not str(m_id).startswith("tt"):
                continue
            m_name = str(m.get("name", "")).strip().lower()
            if not m_name:
                continue
            if m_name == t_lower:
                return str(m_id)
        return None

    def task_tt():
        has_tt_curr = any(str(i).startswith("tt") for i in ids)
        if not has_tt_curr and title and title != "Loading...":
            try:
                c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
                search_url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={urllib.parse.quote(title)}.json"
                data = _th._get_cached_request(search_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=3.0)
                if data and "metas" in data:
                    matched = _title_match(data["metas"], str(title).strip().lower())
                    if matched:
                        return [matched]
            except Exception:
                pass
        return []

    def task_tmdb(current_ids):
        if not needs_tmdb:
            return []
        res = []
        has_tmdb = any(str(i).startswith("tmdb:") for i in current_ids)
        if not has_tmdb:
            tt_id = next((i for i in current_ids if str(i).startswith("tt")), None)
            root_tt_id = str(tt_id).split(":")[0] if tt_id else None
            if root_tt_id:
                try:
                    found_id, found_kind = _th.resolve_tmdb_ref(root_tt_id, media_type, title)
                    if found_id:
                        # Addons look tmdb:<n> up as the requested kind; the
                        # other kind's number would be another title.
                        if found_kind == tmdb_kind(media_type):
                            res.append(f"tmdb:{found_id}")
                        return res
                except Exception:
                    pass
                try:
                    c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
                    meta_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{c_type}/{root_tt_id}.json"
                    meta_data = _th._get_cached_request(meta_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=3.0)
                    if meta_data and "meta" in meta_data:
                        t_id = meta_data["meta"].get("id")
                        if t_id and str(t_id).startswith("tmdb:"):
                            res.append(str(t_id))
                except Exception:
                    pass
            # Title searches only without an IMDb id: with one, a same-name
            # title found by search is not proven to be this one.
            if not res and not root_tt_id and title and title != "Loading...":
                try:
                    direct_tmdb = _th.resolve_to_tmdb_id(None, media_type, title)
                    if direct_tmdb:
                        res.append(f"tmdb:{direct_tmdb}")
                        return res
                except Exception:
                    pass
                try:
                    c_type = "series" if media_type in ["series", "anime", "tv"] else "movie"
                    search_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/catalog/{c_type}/tmdb.top/search={urllib.parse.quote(title)}.json"
                    search_data = _th._get_cached_request(search_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=3.0)
                    if search_data and "metas" in search_data:
                        metas = search_data["metas"]
                        target_name = str(title).strip().casefold()
                        exact = next((m for m in metas if str(m.get("name") or m.get("title") or "").strip().casefold() == target_name), None)
                        if exact:
                            m_id = exact.get("id")
                            if m_id and str(m_id).startswith("tmdb:"):
                                res.append(str(m_id))
                        if not exact:
                            for m in metas:
                                m_id = m.get("id")
                                m_name = m.get("name") or m.get("title") or ""
                                if m_id and str(m_id).startswith("tmdb:") and is_similar_title(title, m_name):
                                    res.append(str(m_id))
                                    break
                except Exception:
                    pass
        return res

    try:
        futures = [_th._RESOLVER_EXECUTOR.submit(task_imdb), _th._RESOLVER_EXECUTOR.submit(task_tt)]
        if needs_tmdb and not any(str(i).startswith("tmdb:") for i in ids):
            futures.append(_th._RESOLVER_EXECUTOR.submit(task_tmdb, list(ids)))
        # One bounded wait instead of a short per-future timeout: the HTTP
        # requests themselves allow up to 3s, so a 1.5s result() timeout used
        # to silently discard slow but successful lookups.
        done, _pending = concurrent.futures.wait(futures, timeout=5.0)
        # Apply the exact resolver first: the Cinemeta title search is only a
        # fallback and must not add a different tt id ("Escape" -> "Escape
        # Room") when the item's own id already resolved cleanly.
        for f in futures:
            if f not in done and not f.done():
                continue
            try:
                results = f.result()
            except Exception:
                continue
            for r in results or []:
                if not r:
                    continue
                if f is futures[1] and any(str(i).startswith("tt") for i in ids):
                    continue
                ids.add(str(r))
    except RuntimeError:
        pass

    result_list = []
    if isinstance(item_id, list):
        for i in item_id:
            if str(i) in ids and str(i) not in result_list:
                result_list.append(str(i))
    elif item_id and str(item_id) in ids:
        result_list.append(str(item_id))

    for i in ids:
        if i not in result_list:
            result_list.append(i)

    return result_list


def _title_language_hints(title):
    """ISO 639-1 codes of the languages a release name lists, e.g.
    'Cult (2026) Dual Audio [Hindi + Kannada]' -> {'hi', 'kn'}. Full names
    only: two-letter words in a title are not taken as codes."""
    codes = set()
    for word in re.findall(r"[A-Za-z]{3,}", str(title or "")):
        code = database.LANGUAGE_NAME_TO_CODE.get(word.casefold())
        if code:
            codes.add(code)
    if "zh" in codes:
        codes.add("cn")  # TMDb tags Cantonese films "cn"
    return codes


class _Unclear(Exception):
    """Several titles fit a card equally well."""


def _is_literal_title(result, wanted_title):
    wanted = str(wanted_title or "").strip().casefold()
    return any(str(result.get(k) or "").strip().casefold() == wanted
               for k in ("title", "name", "original_title", "original_name"))


def _rank_exact_title_results(results, wanted_title, language_hints, anime=False):
    """Order equal-looking TMDb matches for one title.

    `title_key` drops punctuation, so '#Cult' (Telugu) and 'Cult' (Kannada)
    both match 'Cult' and TMDb's order (popularity) picked the wrong film. A
    language the release name lists comes first (a Hindi dub of '#Cult' would
    say Telugu), then the literal spelling, then TMDb's order. An anime's
    animated title comes before all: TMDb lists "One Piece" of 1999 and the
    live-action one of 2023 now in one order, now in the other.
    """
    def key(item):
        index, result = item
        lang_ok = bool(language_hints) and result.get("original_language") in language_hints
        literal = _is_literal_title(result, wanted_title)
        animated = 16 in (result.get("genre_ids") or [])  # TMDb's Animation
        return (anime and not animated, not lang_ok, not literal, index)

    return [r for _i, r in sorted(enumerate(results), key=key)]


def _clean_imdb_id(item_id):
    """The IMDb ``tt`` id an item id names (``tt123:1:2``, or embedded), else None."""
    str_id = str(item_id or "").strip()
    if str_id.startswith("tt"):
        return str_id.split(":")[0]
    tt_match = re.search(r'\b(tt\d{7,8})\b', str_id)
    return tt_match.group(1) if tt_match else None


def tmdb_kind(media_type):
    """'tv' for series-like app types, else 'movie'."""
    return "tv" if str(media_type or "").lower() in ("series", "anime", "tv", "tvshow") else "movie"


def find_tmdb_by_imdb(imdb_id, media_type="movie", max_age_hours=168):
    """(tmdb id, 'movie'|'tv') for an IMDb id via TMDB /find, else (None, None).

    /find is authoritative: an IMDb id names exactly one TMDB title, so a
    result of the other kind (the caller thought "series", TMDB says movie)
    is still the right one and is returned with its real kind.
    """
    clean_tt = _clean_imdb_id(imdb_id)
    api_key = _th.get_tmdb_api_key()
    if not clean_tt or not api_key:
        return None, None
    try:
        find_url = f"https://api.themoviedb.org/3/find/{clean_tt}?api_key={api_key}&external_source=imdb_id"
        data = _th._get_cached_request(find_url, max_age_hours=max_age_hours)
    except Exception:
        data = None
    if not isinstance(data, dict):
        return None, None
    wanted = tmdb_kind(media_type)
    order = [wanted, "movie" if wanted == "tv" else "tv"]
    for kind in order:
        results = data.get(f"{kind}_results") or []
        if results and results[0].get("id"):
            return str(results[0]["id"]), kind
    return None, None


def resolve_tmdb_ref(item_id, media_type="movie", title=None, year=None, anime=False):
    """(tmdb id, 'movie'|'tv') for an item id (IMDb tt..., raw digits,
    tmdb:..., ctmdb...., provider ids) or title; (None, kind) if unknown.

    An IMDb id is resolved through TMDB /find across both movie and TV. If
    that finds nothing, a title search may stand in, but only a candidate
    whose own IMDb id matches is accepted: a same-name title of the other
    kind (say the Thai series "Oh My Ghost" for the 2022 Tamil film) must
    never be taken for it. With ``anime`` (or an id of an anime-only
    provider) a title search prefers the animated one of a name.
    """
    c_type = tmdb_kind(media_type)
    if not item_id and not title:
        return None, c_type

    str_id = str(item_id or "").strip()
    is_card = is_custom_plugin_route_id(str_id)
    if is_card:
        from . import title_identity
        found = title_identity.known(str_id)
        if found:
            return (None, c_type) if found == title_identity.OWN else found
    if not anime and str_id.startswith("cloudstream."):
        from . import cloudstream
        anime = cloudstream.is_anime_route(str_id)
    if str_id.startswith("tmdb:"):
        num = str_id.split("tmdb:")[-1].split(":")[0]
        if num.isdigit():
            return num, c_type
    if str_id.startswith("ctmdb."):
        num = str_id.split(".")[-1]
        if num.isdigit():
            return num, c_type
    if (str_id.startswith("bolly:") or str_id.startswith("hub:")) and ":" in str_id:
        num = str_id.split(":")[-1]
        if num.isdigit():
            if ":s:" in str_id:
                c_type = "tv"
            elif ":m:" in str_id:
                c_type = "movie"
            return num, c_type
    if str_id.isdigit():
        return str_id, c_type

    custom_info = _decode_provider_item_id(item_id)
    if custom_info:
        if custom_info.get("media_type"):
            media_type = custom_info["media_type"]
            c_type = tmdb_kind(media_type)
        if custom_info.get("tmdb_id"):
            kind = custom_info.get("tmdb_type")
            return str(custom_info["tmdb_id"]), (kind if kind in ("movie", "tv") else c_type)
        if not title and custom_info.get("title"):
            title = custom_info["title"]

    api_key = _th.get_tmdb_api_key()
    clean_tt = _clean_imdb_id(str_id)
    if clean_tt:
        found_id, found_kind = find_tmdb_by_imdb(clean_tt, media_type)
        if found_id:
            return found_id, found_kind

    year_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(year or ""))
    expected_year = year_match.group(1) if year_match else None

    def result_year(result):
        release_date = result.get("release_date") or result.get("first_air_date") or ""
        return str(release_date)[:4] if len(str(release_date)) >= 4 else ""

    def title_key(value):
        return " ".join(re.findall(r"\w+", str(value or "").casefold()))

    def candidates(kind, v):
        """Search results for ``v`` in TMDB order of preference: exact title
        (and year) first, then similar titles of a compatible year."""
        search_url = f"https://api.themoviedb.org/3/search/{kind}?api_key={api_key}&query={urllib.parse.quote(v)}"
        data = _th._get_cached_request(search_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=2.5)
        results = (data or {}).get("results") or []
        exact_results = [
            result for result in results
            if title_key(result.get("name") or result.get("title")) == title_key(v)
            and (not expected_year or not result_year(result) or result_year(result) == expected_year)
        ]
        if is_card and len([r for r in exact_results if r.get("id")]) > 1:
            # A plugin's card: none is better than a namesake's details.
            hints = _title_language_hints(v)
            won = title_identity.clear_winner([r for r in exact_results if r.get("id")],
                                           lambda r: _is_literal_title(r, v), hints, anime)
            if won is None:
                raise _Unclear
            return [won]
        out = [r for r in _rank_exact_title_results(
            exact_results, v, _title_language_hints(v), anime) if r.get("id")]
        for res0 in results:
            if not res0.get("id") or res0 in out:
                continue
            if expected_year and result_year(res0) and result_year(res0) != expected_year:
                continue
            if is_similar_title(v, res0.get("name") or res0.get("title") or ""):
                out.append(res0)
        return out

    # Search by title as fallback with title variants. Prefer exact title/year
    # results and reject known year mismatches before considering fuzzy matches.
    if title and title != "Loading..." and api_key:
        variants = normalize_title_variants(title)
        if clean_tt:
            # The IMDb id is known: either kind may hold it, and a candidate
            # counts only when TMDB links it back to that same IMDb id.
            kinds = [c_type, "movie" if c_type == "tv" else "tv"]
            checked = set()
            for kind in kinds:
                for v in variants:
                    try:
                        for res0 in candidates(kind, v)[:5]:
                            key = (kind, str(res0["id"]))
                            if key in checked:
                                continue
                            checked.add(key)
                            if _th._tmdb_id_to_imdb(str(res0["id"]), kind) == clean_tt:
                                return str(res0["id"]), kind
                    except Exception:
                        pass
            return None, c_type
        for v in variants:
            try:
                found = candidates(c_type, v)
                if found:
                    return str(found[0]["id"]), c_type
            except _Unclear:
                break
            except Exception:
                pass

    return None, c_type


def resolve_tmdb_id_for_kind(item_id, media_type="movie", title=None, year=None):
    """The TMDB id for a lookup that will be made as ``media_type`` (stream
    providers take a bare TMDB number plus movie / tv), or None when TMDB
    files the title under the other kind: tv/<a movie's id> is another title."""
    tmdb_id, kind = _th.resolve_tmdb_ref(item_id, media_type, title, year=year)
    if tmdb_id and kind != tmdb_kind(media_type):
        print(f"[TMDB] {item_id!r} is TMDB {kind}/{tmdb_id}, not a {tmdb_kind(media_type)}: "
              "no TMDB id for this lookup")
        return None
    return tmdb_id


def resolve_to_tmdb_id(item_id, media_type="movie", title=None, year=None):
    """
    Resolves an item_id (IMDB tt..., raw digits, tmdb:..., ctmdb....) or title to a numeric TMDB ID.
    Returns string of digits (e.g. '550') or None. The id may be of the
    other kind than ``media_type`` says (an IMDb id TMDB files as a movie);
    use resolve_tmdb_ref() when building /movie or /tv URLs.
    """
    return _th.resolve_tmdb_ref(item_id, media_type, title, year=year)[0]


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
