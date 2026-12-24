# api_items.py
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

"""Search catalogs and fetching catalog items (fetch_items)."""

import html
import json
import urllib.request
import urllib.parse
import urllib.error
import base64
from . import database
from . import plugins
import concurrent.futures
import re
import unicodedata
from .content_filters import (
    is_type_match,
    is_adult_item,
    does_genre_match_filter,
    filter_items_by_genre,
)
from .catalog_capabilities import catalog_supports_pagination
from .stream_release_names import MOVIE_STOP_WORDS
from .metadata_utils import extract_trailer_id


def _normalized_search_tokens(value):
    """Return case-folded, accent-insensitive alphanumeric search tokens."""
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


def _search_text_matches_tokens(words, value, require_phrase=False):
    """Match words across punctuation and common joined/split title variants."""
    if not words:
        return False
    value_tokens = _normalized_search_tokens(value)
    if require_phrase and len(words) > 1:
        phrase = re.compile(
            r"(?<!\w)" + r"\W+".join(re.escape(word) for word in words) + r"(?!\w)"
        )
        if phrase.search(" ".join(value_tokens)):
            return True
    elif all(word in value_tokens for word in words):
        return True
    compact_query = "".join(words)
    if len(compact_query) <= 1:
        return False
    for start in range(len(value_tokens)):
        joined = ""
        for token in value_tokens[start:]:
            joined += token
            if joined == compact_query:
                return True
            if len(joined) >= len(compact_query):
                break
    return False


def _get_search_catalogs_for_addon(addon, c_type, cache_only=False):
    if not _api.has_catalog_resource(addon, media_type=c_type):
        return []
        
    catalogs = _api.get_addon_catalogs(addon, cache_only=cache_only)
    if not catalogs:
        return []

    search_cats = []
    for cat in catalogs:
        cat_type = cat.get("type")
        if cat_type and not is_type_match(cat_type, c_type):
            if not (c_type == "anime" and "anime" in str(cat_type).lower()):
                continue
            
        cat_id = cat.get("id", "")
        cat_name = cat.get("name", "")
        extra = cat.get("extra") or []
        extra_sup = cat.get("extraSupported") or []
        extra_req = cat.get("extraRequired") or []
        if not isinstance(extra, (list, tuple)):
            extra = []
        if not isinstance(extra_sup, (list, tuple, set)):
            extra_sup = []
        if not isinstance(extra_req, (list, tuple, set)):
            extra_req = []
        
        is_search = False
        if addon.get("id") == "cinemeta" and cat_id == "top":
            is_search = True
        elif "search" in str(cat_id).lower() or "search" in str(cat_name).lower():
            is_search = True
        elif any(str(item or "").strip().casefold() == "search" for item in (*extra_sup, *extra_req)):
            is_search = True
        else:
            for ex in extra:
                if isinstance(ex, str) and ex.strip().casefold() == "search":
                    is_search = True
                    break
                elif isinstance(ex, dict) and str(ex.get("name") or "").strip().casefold() == "search":
                    is_search = True
                    break
                    
        if is_search and cat_id not in search_cats:
            search_cats.append(cat_id)
            
    if not search_cats and addon.get("id") in ["org.stremio.tmdb", "org.cinetorrent", "com.stremio.indianStreamCatalog"]:
        for cat in catalogs:
            if cat.get("type") == c_type or is_type_match(cat.get("type"), c_type):
                search_cats.append(cat.get("id"))
                
    return search_cats


def get_available_search_catalogs(c_type="movie", only_working=True):
    """Return list of catalogs that actually support keyword search."""
    from . import database
    catalogs = []
    addons = _api.get_search_addons(media_type=c_type, only_working=only_working)
    if not addons and only_working:
        addons = _api.get_search_addons(media_type=c_type, only_working=False)

    seen = set()
    for addon in addons:
        addon_name = addon.get("name", "Unknown Addon")
        manifest_url = addon.get("manifest_url", "")
        if not manifest_url or manifest_url.startswith("builtin:"):
            continue
        search_cat_ids = set(_api._get_search_catalogs_for_addon(addon, c_type, cache_only=True))
        addon_catalogs = _api.get_addon_catalogs(addon, cache_only=True)
        for cat in addon_catalogs:
            cat_id = cat.get("id", "")
            if cat_id in search_cat_ids:
                key = (manifest_url, cat_id, c_type)
                if key in seen:
                    continue
                seen.add(key)
                cat_name = cat.get("name") or cat_id
                catalogs.append({
                    "addon_name": addon_name,
                    "manifest_url": manifest_url,
                    "catalog_id": cat_id,
                    "catalog_name": cat_name,
                    "display_name": f"{addon_name} - {cat_name}",
                    "media_type": c_type,
                    "supports_pagination": catalog_supports_pagination(cat),
                })

    # Nuvio plugins use virtual catalog URLs and execute search handlers in the
    # plugin runner. They do not appear in database.get_addons().
    try:
        for cat in plugins.get_search_catalogs(c_type):
            manifest_url = cat.get("manifest_url", "")
            cat_id = cat.get("catalog_id", "")
            key = (manifest_url, cat_id, c_type)
            if not manifest_url or not cat_id or key in seen:
                continue
            seen.add(key)
            cat_name = cat.get("catalog_name") or cat_id
            addon_name = cat.get("addon_name") or "Nuvio Plugin"
            catalogs.append({
                "addon_name": addon_name,
                "manifest_url": manifest_url,
                "catalog_id": cat_id,
                "catalog_name": cat_name,
                "display_name": cat.get("display_name") or f"{addon_name} - {cat_name}",
                "media_type": cat.get("type") or c_type,
                "supports_pagination": bool(cat.get("supports_pagination", True)),
                "_source": "nuvio_plugin",
            })
    except Exception as e:
        _api.logger.debug("Unable to load Nuvio plugin search catalogs: %s", e)

    return catalogs


def fetch_items(media_type="movie", query="", genre="", catalog_id="top", catalog_url=None, limit=50, page=1, cache_only=False, on_item_found=None, target_manifest_url=None, target_catalog_id=None, is_cancelled=None, timeout=3.5, title_only=False, extra_filters=None, stream_first_page=False):
    from . import database
    c_type = "series" if media_type == "series" else media_type
    page_limit = limit if (limit and limit > 0) else 50
    skip = (page - 1) * page_limit

    if not target_manifest_url and catalog_url:
        target_manifest_url = catalog_url
    if not target_catalog_id and catalog_id and catalog_id != "top":
        target_catalog_id = catalog_id

    nuvio_catalog_url = catalog_url
    if not (isinstance(nuvio_catalog_url, str) and nuvio_catalog_url.startswith("nuvio://catalog/")):
        nuvio_catalog_url = target_manifest_url
    if isinstance(nuvio_catalog_url, str) and nuvio_catalog_url.startswith("nuvio://catalog/"):
        if cache_only:
            return []
        from . import plugins
        scraper_id = plugins.scraper_id_from_catalog_url(nuvio_catalog_url)
        if not scraper_id:
            return []
        year_filter = None
        if isinstance(extra_filters, dict):
            year_filter = extra_filters.get("year")
        items = plugins.fetch_catalog_items(
            scraper_id,
            target_catalog_id or catalog_id,
            media_type=c_type,
            genre=genre,
            page=page,
            limit=page_limit,
            query=query,
            is_cancelled=is_cancelled,
            year=year_filter,
            extra_filters=extra_filters,
        )
        for item in items or []:
            item.setdefault("addon_name", item.get("nuvio_provider_name") or "Nuvio")
            item.setdefault("manifest_url", nuvio_catalog_url)
            item.setdefault("catalog_id", target_catalog_id or catalog_id)
            item.setdefault("catalog_name", "Search" if query else str(target_catalog_id or catalog_id))
        if items and on_item_found and not (is_cancelled and is_cancelled()):
            on_item_found(items)
        return items

    if isinstance(catalog_url, str) and catalog_url.startswith("custom://catalog/"):
        if cache_only:
            return []
        from . import custom_plugins
        plugin_id = custom_plugins.plugin_id_from_catalog_url(catalog_url)
        if not plugin_id:
            return []
        year_filter = None
        if isinstance(extra_filters, dict):
            year_filter = extra_filters.get("year")
        items = custom_plugins.fetch_catalog_items(
            plugin_id,
            target_catalog_id or catalog_id,
            genre=genre,
            page=page,
            limit=page_limit,
            query=query,
            is_cancelled=is_cancelled,
            year=year_filter,
            extra_filters=extra_filters,
        )
        if items and on_item_found and not (is_cancelled and is_cancelled()):
            on_item_found(items)
        return items

    if query:
        import concurrent.futures
        items = []
        seen_ids = set()
        seen_titles = {}

        def fetch_addon_search(addon):
            if is_cancelled and is_cancelled():
                return []
            if not addon.get("enabled", True): return []
            m_url = addon.get("manifest_url", "")
            if not m_url or m_url.startswith("builtin:"): return []
            
            if target_manifest_url and m_url != target_manifest_url:
                return []
                
            if not target_manifest_url and not _api.is_search_provider(addon, media_type=c_type):
                return []
            if not target_manifest_url and not _api.is_addon_online(m_url):
                return []
            
            base_url = m_url.rsplit("manifest.json", 1)[0]
            if not base_url.endswith("/"): base_url += "/"
            
            if target_catalog_id:
                search_catalogs = [target_catalog_id]
            else:
                search_catalogs = _api._get_search_catalogs_for_addon(addon, c_type, cache_only=cache_only)
                if not search_catalogs and target_manifest_url:
                    search_catalogs = [catalog_id or "top"]
                
            if not search_catalogs:
                return []
                
            addon_items = []
            for cat_id in search_catalogs:
                if is_cancelled and is_cancelled():
                    break
                if page > 1:
                    skip_val = (page - 1) * page_limit
                    search_url = f"{base_url}catalog/{urllib.parse.quote(str(c_type), safe='')}/{urllib.parse.quote(str(cat_id), safe=':')}/search={urllib.parse.quote(str(query), safe='')}/skip={skip_val}.json"
                else:
                    search_url = f"{base_url}catalog/{urllib.parse.quote(str(c_type), safe='')}/{urllib.parse.quote(str(cat_id), safe=':')}/search={urllib.parse.quote(str(query), safe='')}.json"
                fetch_kw = {"is_cancelled": is_cancelled} if is_cancelled is not None else {}
                data = _api._get_cached_request(search_url, max_age_hours=2, cache_only=cache_only, timeout=3.5, **fetch_kw)
                if not data and page > 1:
                    alt_url = f"{base_url}catalog/{urllib.parse.quote(str(c_type), safe='')}/{urllib.parse.quote(str(cat_id), safe=':')}/search={urllib.parse.quote(str(query), safe='')}.json?skip={skip_val}"
                    data = _api._get_cached_request(alt_url, max_age_hours=2, cache_only=cache_only, timeout=3.5, **fetch_kw)
                if data and isinstance(data.get("metas"), list):
                    addon_items.extend(data["metas"])
                    if addon_items: 
                        break # Break early if we found results for this addon
            return addon_items

        if target_manifest_url:
            addons_to_search = [
                a for a in database.get_addons() 
                if a.get("manifest_url") == target_manifest_url 
                and _api.is_addon_online(a.get("manifest_url", ""))
            ]
            if not addons_to_search:
                addons_to_search = [
                    a for a in database.get_addons()
                    if a.get("manifest_url") == target_manifest_url and a.get("enabled", True)
                ]
            if not addons_to_search:
                addons_to_search = [{
                    "manifest_url": target_manifest_url,
                    "name": "Addon",
                    "enabled": True,
                    "catalogs": [{"type": c_type, "id": target_catalog_id or "top", "extra": ["search"]}]
                }]
        else:
            addons_to_search = _api.get_search_addons(media_type=c_type, only_working=True)
            if not addons_to_search:
                addons_to_search = _api.get_search_addons(media_type=c_type, only_working=False)
        if not addons_to_search:
            return []

        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(len(addons_to_search), 8))
            future_to_addon = {executor.submit(fetch_addon_search, addon): addon for addon in addons_to_search}
        except RuntimeError:
            return []
        try:
            # Allow room for the primary search URL and the alternate skip URL
            # used by providers that encode pagination differently.
            for future in concurrent.futures.as_completed(future_to_addon, timeout=max(7.0, timeout * 3)):
                if is_cancelled and is_cancelled():
                    break
                try:
                    addon_items = future.result()
                    new_batch = []
                    q_lower = query.casefold().strip()
                    all_q_words = _normalized_search_tokens(q_lower)
                    q_words = [w for w in all_q_words if w not in MOVIE_STOP_WORDS and len(w) >= 2]
                    if not q_words:
                        q_words = all_q_words
                    q_phrase_re = (
                        re.compile(
                            r"(?<!\w)" + r"\W+".join(re.escape(w) for w in q_words) + r"(?!\w)"
                        )
                        if len(q_words) >= 2
                        else None
                    )
                    cur_addon = future_to_addon.get(future) or {}
                    cur_addon_name = cur_addon.get("name", "")
                    cur_manifest_url = cur_addon.get("manifest_url", "")
                    for m in addon_items:
                        if database.is_adult_content_hidden() and _api.is_adult_item(m):
                            continue
                        title = m.get("name") or m.get("title") or ""
                        desc = m.get("description") or m.get("overview") or ""
                        title_clean = re.sub(r"[\'’]", "", str(title).casefold())
                        desc_clean = re.sub(r"[\'’]", "", str(desc).casefold())

                        if q_words:
                            title_matches_all = _search_text_matches_tokens(q_words, title)
                        else:
                            title_matches_all = q_lower in title_clean

                        if title_only:
                            if not title_matches_all:
                                continue
                        else:
                            if not title_matches_all:
                                if q_phrase_re is not None:
                                    desc_matches_all = _search_text_matches_tokens(
                                        q_words, desc, require_phrase=True
                                    )
                                elif q_words:
                                    desc_matches_all = _search_text_matches_tokens(q_words, desc)
                                else:
                                    desc_matches_all = q_lower in desc_clean
                                if not desc_matches_all:
                                    continue

                        # Rank exact & whole-phrase title matches ahead of loose matches
                        norm_title_tokens = _normalized_search_tokens(title)
                        norm_title_str = " ".join(norm_title_tokens)
                        norm_q_tokens = _normalized_search_tokens(q_lower)
                        norm_q_str = " ".join(norm_q_tokens)
                        if norm_title_str == norm_q_str:
                            search_rank = 0
                        elif title_matches_all and q_phrase_re and q_phrase_re.search(norm_title_str):
                            search_rank = 1
                        elif title_matches_all and q_words and norm_title_tokens[:len(q_words)] == q_words:
                            search_rank = 2
                        elif title_matches_all:
                            search_rank = 3
                        else:
                            search_rank = 4

                        imdb_id = m.get("imdb_id") or m.get("id")
                        if not imdb_id or imdb_id in seen_ids:
                            continue

                        title_lower = title.lower().strip()
                        year = str(m.get("releaseInfo", "")).split("-")[0] if m.get("releaseInfo") else ""

                        matched_item = None
                        if title_lower in seen_titles:
                            for existing in seen_titles[title_lower]:
                                if existing["year"] == year or not existing["year"] or not year:
                                    matched_item = existing
                                    break

                        if matched_item:
                            if imdb_id not in matched_item.get("alias_ids", []):
                                if str(imdb_id).startswith("tt") and not str(matched_item["id"]).startswith("tt"):
                                    matched_item.setdefault("alias_ids", []).insert(0, imdb_id)
                                    matched_item["id"] = imdb_id
                                    if m.get("type"):
                                        matched_item["type"] = m.get("type")
                                else:
                                    matched_item.setdefault("alias_ids", []).append(imdb_id)
                                seen_ids.add(imdb_id)
                            if not matched_item["year"] and year:
                                matched_item["year"] = year
                            continue

                        seen_ids.add(imdb_id)
                        poster_url = m.get("poster") or m.get("medium_cover_image") or m.get("logo") or m.get("banner") or m.get("background") or m.get("icon") or m.get("thumbnail") or ""
                        if poster_url and poster_url.startswith("//"):
                            poster_url = "https:" + poster_url
                        item_desc = m.get("description") or m.get("overview") or ""
                        item_rating = str(m.get("imdbRating") or m.get("rating") or m.get("vote_average") or "")
                        item_runtime = str(m.get("runtime") or "")
                        item_bg = m.get("background") or m.get("backdrop") or ""
                        item_cast = list(m.get("cast") or [])
                        item_videos = m.get("videos") or []
                        item_trailer = extract_trailer_id(m)

                        item_obj = {
                            "id": imdb_id,
                            "alias_ids": [imdb_id],
                            "title": title,
                            "year": year,
                            "medium_cover_image": poster_url,
                            "poster": poster_url,
                            "type": m.get("type") or media_type,
                            "genres": m.get("genres") or [],
                            "addon_name": cur_addon_name,
                            "catalog_name": "Search",
                            "catalog_id": target_catalog_id or "search",
                            "manifest_url": cur_manifest_url
                        }
                        if item_desc:
                            item_obj["description"] = item_desc
                            item_obj["overview"] = item_desc
                        if item_rating:
                            item_obj["imdbRating"] = item_rating
                        if item_runtime:
                            item_obj["runtime"] = item_runtime
                        if item_bg:
                            item_obj["background"] = item_bg
                        if item_cast:
                            item_obj["cast"] = item_cast
                        if item_videos:
                            item_obj["videos"] = item_videos
                        if item_trailer:
                            item_obj["trailer"] = item_trailer

                        if item_desc and imdb_id:
                            database.save_cached_metadata(imdb_id, item_obj["type"], item_obj)
                        item_obj["_search_rank"] = search_rank
                        seen_titles.setdefault(title_lower, []).append(item_obj)
                        items.append(item_obj)
                        new_batch.append(item_obj)
                    if new_batch:
                        new_batch.sort(key=lambda x: x.get("_search_rank", 9))
                        database.hydrate_items_from_metadata(new_batch, media_type=c_type)
                        _api.hydrate_missing_catalog_items(new_batch, media_type=c_type)
                    if new_batch and on_item_found:
                        if not (is_cancelled and is_cancelled()):
                            on_item_found(new_batch)
                except Exception:
                    pass
        except concurrent.futures.TimeoutError:
            for future in future_to_addon:
                future.cancel()
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
                    
        if items:
            items.sort(key=lambda x: x.pop("_search_rank", 9))
            database.hydrate_items_from_metadata(items, media_type=c_type)
            _api.hydrate_missing_catalog_items(items, media_type=c_type)
        return items

    if catalog_url:
        is_iptv_org = False
        for a in database.get_addons():
            if a.get("manifest_url") == catalog_url and a.get("id") == "local.iptv-org":
                is_iptv_org = True
                break
                
        if is_iptv_org:
            channels_data = _api._get_cached_request("https://iptv-org.github.io/api/channels.json", max_age_hours=24)
            if not channels_data:
                return []
            
            country_code = catalog_id.upper()
            movies = []
            for ch in channels_data:
                if country_code == "ALL" or ch.get("country") == country_code:
                    movies.append({
                        "id": ch.get("id"),
                        "title": ch.get("name"),
                        "year": ch.get("country", ""),
                        "medium_cover_image": ch.get("logo", ""),
                        "type": "tv"
                    })
            if genre and genre != "All":
                movies = [m for m in movies if genre.lower() in str(m.get("categories", [])).lower()]
            return movies[skip:skip+100]

        base_url = catalog_url
        if "manifest.json" in base_url:
            base_url = base_url.rsplit("manifest.json", 1)[0]
        if not base_url.endswith("/"):
            base_url += "/"
            
        actual_cat_type = c_type
        cat_obj = None
        for a in database.get_addons():
            m_url = a.get("manifest_url", "")
            if m_url and (m_url == catalog_url or catalog_url.startswith(m_url.rsplit("manifest.json", 1)[0])):
                addon_cats = _api.get_addon_catalogs(a, cache_only=False)
                candidates = [cat for cat in addon_cats if str(cat.get("id")) == str(catalog_id)]
                if len(candidates) == 1:
                    cat_obj = candidates[0]
                    actual_cat_type = candidates[0].get("type") or c_type
                elif len(candidates) > 1:
                    exact = next((cat for cat in candidates if str(cat.get("type") or "").lower() == c_type.lower()), None)
                    if exact:
                        cat_obj = exact
                        actual_cat_type = exact.get("type") or c_type
                    else:
                        compat = next((cat for cat in candidates if is_type_match(cat.get("type"), c_type)), None)
                        cat_obj = compat or candidates[0]
                        actual_cat_type = cat_obj.get("type") or c_type
                elif not candidates and addon_cats:
                    for cat in addon_cats:
                        ct = cat.get("type")
                        if ct and ct.lower() == c_type.lower():
                            cat_obj = cat
                            actual_cat_type = ct
                            break
                break

        server_genre = None
        server_supports_skip = False
        target_extra = None
        g_str = str(genre).strip() if genre else ""
        is_yr = bool(g_str.isdigit() and len(g_str) == 4)
        is_lang = database.is_language_genre(g_str.lower())

        if cat_obj:
            extra = cat_obj.get("extra") or []
            year_extra = None
            genre_extra = None
            lang_extra = None
            extra_supported = {
                str(name or "").strip().casefold()
                for name in (cat_obj.get("extraSupported") or [])
                if name
            }
            for ex in extra:
                ex_dict = ex if isinstance(ex, dict) else {"name": ex}
                ex_name = str(ex_dict.get("name") or "").strip().casefold()
                if ex_name == "skip":
                    server_supports_skip = True
                elif ex_name == "year":
                    year_extra = ex_dict
                elif ex_name == "genre":
                    genre_extra = ex_dict
                elif ex_name in ("language", "lang", "languages"):
                    lang_extra = ex_dict
            if catalog_supports_pagination(cat_obj):
                server_supports_skip = True

            if is_yr:
                target_extra = year_extra or (genre_extra if "year" not in extra_supported else None)
            elif is_lang:
                target_extra = lang_extra or (genre_extra if "language" not in extra_supported else None)
            else:
                target_extra = genre_extra

            if genre and genre != "All":
                cat_genres = cat_obj.get("genres") or []
                matched_opt = next((cg for cg in cat_genres if does_genre_match_filter(cg, genre)), None)
                if matched_opt:
                    server_genre = matched_opt
                elif target_extra is not None:
                    opts = target_extra.get("options") or []
                    if opts:
                        server_genre = next((opt for opt in opts if does_genre_match_filter(opt, genre)), None)
                    else:
                        server_genre = g_str
                elif (
                    (is_yr and ("year" in extra_supported or "genre" in extra_supported))
                    or (is_lang and (extra_supported.intersection({"language", "lang", "languages", "genre"})))
                    or (not is_yr and not is_lang and "genre" in extra_supported)
                ):
                    server_genre = g_str
        else:
            server_supports_skip = True
            if genre and genre != "All":
                server_genre = g_str

        # If catalog does not support pagination and a subsequent page was requested, return empty
        if skip > 0 and cat_obj and not server_supports_skip:
            return []

        if is_cancelled and is_cancelled():
            return []

        url = f"{base_url}catalog/{urllib.parse.quote(str(actual_cat_type), safe='')}/{urllib.parse.quote(str(catalog_id), safe=':')}"
        
        extras = []
        if genre and genre != "All" and server_genre:
            if target_extra:
                extra_param_name = target_extra.get("name")
            elif is_yr and cat_obj and "year" in extra_supported:
                extra_param_name = "year"
            elif is_lang and cat_obj and extra_supported.intersection({"language", "lang", "languages"}):
                extra_param_name = next(name for name in ("language", "lang", "languages") if name in extra_supported)
            else:
                extra_param_name = "year" if is_yr and not cat_obj else "genre"
            extras.append(f"{extra_param_name}={urllib.parse.quote(server_genre, safe='')}")

        if cat_obj and isinstance(extra_filters, dict):
            extra_aliases = {
                "year": ("year",),
                "language": ("language", "lang", "languages"),
                "country": ("country", "origin_country", "countries"),
                "network": ("network", "networks", "provider", "providers"),
            }
            declared_extras = {}
            for ex in cat_obj.get("extra") or []:
                ex_dict = ex if isinstance(ex, dict) else {"name": ex}
                ex_name = str(ex_dict.get("name") or "").strip().casefold()
                if ex_name:
                    declared_extras[ex_name] = ex_dict
            extra_supported = {
                str(name or "").strip().casefold()
                for name in (cat_obj.get("extraSupported") or [])
                if name
            }
            extra_param_names = {part.split("=", 1)[0].casefold() for part in extras}
            for filter_name, value in extra_filters.items():
                if value is None or not str(value).strip():
                    continue
                normalized_filter = str(filter_name).strip().casefold()
                aliases = extra_aliases.get(normalized_filter, {normalized_filter})
                declared_name = next((name for name in aliases if name in declared_extras), None)
                if declared_name is None:
                    declared_name = next((name for name in aliases if name in extra_supported), None)
                if declared_name is None or declared_name in extra_param_names:
                    continue
                extra_def = declared_extras.get(declared_name) or {}
                options = extra_def.get("options") or []
                if options and str(value).casefold() not in {str(option).casefold() for option in options}:
                    continue
                extras.append(f"{declared_name}={urllib.parse.quote(str(value), safe='')}")
                extra_param_names.add(declared_name)
        url_noskip = url + ("/" + "&".join(extras) + ".json" if extras else ".json")
        # A catalog that sends its whole list from any skip is paged here, out of
        # the one response already cached, instead of downloading it again.
        page_locally = server_supports_skip and _api._is_oversized_catalog(url_noskip)
        if skip > 0 and server_supports_skip and not page_locally:
            extras.append(f"skip={skip}")

        if extras:
            url += "/" + "&".join(extras) + ".json"
        else:
            url += ".json"

        if is_cancelled and is_cancelled():
            return []

        fetch_kw = {"is_cancelled": is_cancelled} if is_cancelled is not None else {}
        data = None
        streamed_more = False
        if stream_first_page and skip == 0 and not cache_only and on_item_found is None:
            streamed = _api._stream_catalog_first_metas(url, page_limit, timeout=max(timeout, 3.5), is_cancelled=is_cancelled)
            if streamed is not None:
                data = {"metas": streamed[0]}
                streamed_more = streamed[1]
        if data is None:
            data = _api._get_cached_request(url, max_age_hours=2, cache_only=cache_only, timeout=timeout, **fetch_kw)
        if data is None or (is_cancelled and is_cancelled()):
            if data is None and catalog_url and not (is_cancelled and is_cancelled()):
                _api._record_addon_failure(catalog_url)
            return None if data is None else []

        if catalog_url:
            _api._record_addon_success(catalog_url)
            
        found_addon_name = ""
        found_catalog_name = str(catalog_id).title()
        for a in database.get_addons():
            m_url = a.get("manifest_url", "")
            if m_url and (m_url == catalog_url or catalog_url.startswith(m_url.rsplit("manifest.json", 1)[0])):
                found_addon_name = a.get("name", "")
                addon_cats = _api.get_addon_catalogs(a, cache_only=True)
                for cat in (addon_cats or []):
                    if str(cat.get("id")) == str(catalog_id) and cat.get("name"):
                        found_catalog_name = cat.get("name")
                        break
                break

        if isinstance(data.get("metas"), list):
            from .movie_card_parts import extract_image_url
            movies = []
            raw_metas = data["metas"]
            if server_supports_skip and page_limit and page_limit > 0:
                if streamed_more or _api._is_oversized_response(len(raw_metas), page_limit):
                    _api._mark_oversized_catalog(url_noskip)
                    page_locally = True
                if page_locally:
                    # Only this page's metas are turned into cards (and saved).
                    offset = skip if url == url_noskip else 0
                    raw_metas = raw_metas[offset:offset + page_limit]
            for m in raw_metas:
                if database.is_adult_content_hidden() and _api.is_adult_item(m):
                    continue
                imdb_id = m.get("imdb_id") or m.get("id")
                if not imdb_id or str(imdb_id).startswith("hub:upsell") or imdb_id == "upsell" or str(m.get("name", "")).lower() == "unlock every stream":
                    continue
                poster = extract_image_url(m)
                title = html.unescape(str(m.get("name") or m.get("title") or ""))
                year = str(m.get("releaseInfo", "")).split("-")[0] if m.get("releaseInfo") else (str(m.get("year", "")).strip() if m.get("year") else "")
                item_type = m.get("type") or media_type
                if (not title or title == "Unknown" or not poster) and imdb_id:
                    cached_m = database.get_cached_metadata(imdb_id, item_type)
                    if cached_m:
                        if not title or title == "Unknown":
                            title = cached_m.get("title") or cached_m.get("name", "")
                        if not poster:
                            poster = cached_m.get("medium_cover_image") or cached_m.get("poster", "")
                        if not year:
                            year = str(cached_m.get("year", ""))
                if str(imdb_id).startswith("bolly:m:") or str(imdb_id).startswith("hub:m:"):
                    item_type = "movie"
                elif str(imdb_id).startswith("bolly:s:") or str(imdb_id).startswith("hub:s:"):
                    item_type = "series"

                alias_ids = [imdb_id] if imdb_id else []

                if str(imdb_id).startswith("bolly:") or str(imdb_id).startswith("hub:"):
                    tmdb_num = str(imdb_id).split(":")[-1]
                    if tmdb_num.isdigit():
                        alias_ids.append(f"tmdb:{tmdb_num}")

                if str(imdb_id).startswith("tpb_ctl:"):
                    try:
                        import base64, json
                        raw_b64 = str(imdb_id).split("tpb_ctl:", 1)[1]
                        payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
                        if payload.get("extra", {}).get("type"):
                            item_type = payload["extra"]["type"]
                        p_val = payload.get("poster")
                        if p_val:
                            if not poster: poster = p_val
                            tt_m = re.search(r'\b(tt\d{7,8})\b', p_val)
                            if tt_m and tt_m.group(1) not in alias_ids:
                                alias_ids.append(tt_m.group(1))
                    except Exception:
                        pass
                elif poster:
                    tt_m = re.search(r'\b(tt\d{7,8})\b', poster)
                    if tt_m and tt_m.group(1) not in alias_ids:
                        alias_ids.append(tt_m.group(1))

                item_genres = m.get("genres") or m.get("genre_ids") or (m.get("genre") if isinstance(m.get("genre"), list) else ([m.get("genre")] if m.get("genre") else []))
                item_cat_name = m.get("catalog_name") or found_catalog_name
                item_addon_name = m.get("addon_name") or found_addon_name

                item_desc = m.get("description") or m.get("overview") or ""
                item_rating = str(m.get("imdbRating") or m.get("rating") or m.get("vote_average") or "")
                item_runtime = str(m.get("runtime") or "")
                item_bg = m.get("background") or m.get("backdrop") or ""
                item_cast = list(m.get("cast") or [])
                item_videos = m.get("videos") or []
                item_trailer = extract_trailer_id(m)

                item_dict = {
                    "id": imdb_id,
                    "alias_ids": alias_ids,
                    "title": title,
                    "year": year,
                    "medium_cover_image": poster,
                    "poster": poster,
                    "type": item_type,
                    "genres": item_genres,
                    "addon_name": item_addon_name,
                    "catalog_name": item_cat_name,
                    "catalog_id": catalog_id,
                    "manifest_url": catalog_url
                }
                if item_desc:
                    item_dict["description"] = item_desc
                    item_dict["overview"] = item_desc
                if item_rating:
                    item_dict["imdbRating"] = item_rating
                if item_runtime:
                    item_dict["runtime"] = item_runtime
                if item_bg:
                    item_dict["background"] = item_bg
                if item_cast:
                    item_dict["cast"] = item_cast
                if item_videos:
                    item_dict["videos"] = item_videos
                if item_trailer:
                    item_dict["trailer"] = item_trailer
                if imdb_id:
                    database.save_cached_metadata(imdb_id, item_type, item_dict)

                movies.append(item_dict)
            _api.hydrate_missing_catalog_items(movies, media_type=media_type)
            if genre and genre != "All" and str(catalog_id) not in ("year", "years", "acc85513", "tmdb.year"):
                movies = filter_items_by_genre(movies, genre, media_type=media_type)
            if database.is_adult_content_hidden():
                movies = [m for m in movies if not _api.is_adult_item(m)]
            if movies and page_limit and page_limit > 0:
                if not server_supports_skip:
                    movies = movies[skip : skip + page_limit]
                elif len(movies) > page_limit:
                    movies = movies[:page_limit]
            return movies
        return []

    return []


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
