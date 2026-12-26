# api_details.py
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

"""Title details (fetch_movie_details) and fast trailer links."""

import json
import urllib.request
import urllib.parse
import urllib.error
import base64
from . import database
from . import custom_plugins, title_identity
from . import tmdb_helper
from .tmdb_ids import _is_literal_title
from .tmdb_helper import resolve_to_imdb_id, fetch_tmdb_standalone_metadata
import concurrent.futures
import re
from .content_filters import is_type_match, is_adult_item
from .stream_matching import is_custom_plugin_route_id, clean_media_title
from .metadata_utils import (
    extract_trailer_id,
    is_valid_meta,
    merge_metadata,
    enrich_metadata_with_language_and_genres,
)


def _forget_other_title(route_id, old, new):
    """Drop what was saved of a card now found to be another title."""
    if old and str(old.get("tmdb_id") or old.get("imdb_id")) != str(new.get("tmdb_id") or new.get("imdb_id")):
        database.forget_title(route_id)


def _episode_numbers(meta):
    numbers = set()
    for video in (meta or {}).get("videos") or []:
        try:
            numbers.add((int(video.get("season")), int(video.get("episode") or video.get("number"))))
        except (AttributeError, TypeError, ValueError):
            continue
    return numbers


def fetch_movie_details(imdb_id, media_type="movie", title=None, use_cache=True, poster=None, prefer_tmdb=False, expected_year=None):
    if isinstance(imdb_id, list):
        if not imdb_id: return {}
        col_id = next((i for i in imdb_id if str(i).startswith('ctmdb.')), None)
        if col_id:
            primary_id = col_id
        elif prefer_tmdb:
            primary_id = next((i for i in imdb_id if str(i).startswith("tmdb:")), None)
            if not primary_id:
                primary_id = next((i for i in imdb_id if str(i).startswith('tt')), imdb_id[0])
        else:
            primary_id = next((i for i in imdb_id if str(i).startswith('tt')), imdb_id[0])
        return _api.fetch_movie_details(primary_id, media_type, title, use_cache, poster, prefer_tmdb, expected_year)


    # Custom plugin route IDs (e.g. "sitename:https://...", "custom.scraper:...")
    str_custom_id = str(imdb_id or "").strip()
    is_custom_plugin_item = is_custom_plugin_route_id(str_custom_id)
    if is_custom_plugin_item:
        route_id = str_custom_id
        raw_catalog_title = str(title or "").strip()
        if route_id.startswith("cloudstream."):
            page = _api._route_owner_addon_meta(route_id, media_type) or {}
            if not raw_catalog_title or raw_catalog_title == "Unknown":
                # The site listed a poster without a name: its page has it. The id is no
                # substitute (it may be JSON), and a guess from it would be kept in the cache.
                raw_catalog_title = str(page.get("name") or "").strip()
                if not raw_catalog_title:
                    return (database.get_cached_metadata(route_id, media_type) if use_cache else None) or None
            if page.get("type") == "movie" and media_type in ("series", "anime"):
                # The card's type was a guess; the page has no episodes.
                media_type = "movie"
        if not raw_catalog_title and ":" in route_id:
            slug = route_id.split(":", 1)[1].rstrip("/").split("/")[-1]
            raw_catalog_title = slug.replace("-", " ").replace("_", " ").title()

        if media_type not in ("series", "anime", "tv") and re.search(
            r"\b(season\s*\d+|series|s\d{1,2}(?:e\d{1,2})?|episodes?|ep\s*\d+)\b",
            f"{raw_catalog_title} {route_id}",
            re.IGNORECASE,
        ):
            media_type = "series"

        clean_name, extracted_year = clean_media_title(raw_catalog_title, media_type)
        # The addon that issued this id (its own prefix, "abc:") knows the title's
        # year and episodes. Its year beats one in the release name, which is
        # often the dub's ("Lovely Runner (2025) ... Hindi" is the 2024 show):
        # with 2025 TMDb had no match and the series fell back to one episode.
        owner_meta = _api._route_owner_addon_meta(route_id, media_type)
        if media_type not in ("series", "anime", "tv") and _api._has_numbered_episodes(owner_meta):
            # Some addons type their series "other": the episode list says what
            # the title is. Typed as a film, the page showed no episodes.
            media_type = "series"
            clean_name, extracted_year = clean_media_title(raw_catalog_title, media_type)
        if media_type in ("series", "anime", "tv") and _api._has_numbered_episodes(owner_meta):
            # A post covering later seasons only: the addon's entries for the
            # earlier ones fill them in.
            card_catalog = (database.get_cached_metadata(route_id) or {}).get("catalog_id")
            owner_meta = _api._route_owner_series_meta(route_id, media_type, card_catalog) or owner_meta
        owner_year = (owner_meta or {}).get("year") or (owner_meta or {}).get("releaseInfo")
        year_text_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(expected_year or owner_year or extracted_year or ""))
        year_text = year_text_match.group(1) if year_text_match else None
        release_title = clean_name or raw_catalog_title

        cached_route_meta = database.get_cached_metadata(route_id, media_type) if use_cache else None
        if (
            cached_route_meta
            and raw_catalog_title
            and cached_route_meta.get("description") == raw_catalog_title
            and clean_name
            and cached_route_meta.get("title") != clean_name
        ):
            # A fallback entry (no TMDB match) saved under an older, badly
            # cleaned title; rebuild it so TMDB is retried with the clean one.
            cached_route_meta = None
        if cached_route_meta and _api.is_stand_in_title(cached_route_meta.get("title")) and not _api.is_stand_in_title(clean_name):
            # Saved when the addon's stand-in name was taken for the title.
            cached_route_meta = None
        if (
            cached_route_meta
            and not _api._has_numbered_episodes(cached_route_meta)
            and _api._has_numbered_episodes(owner_meta)
        ):
            # Saved as a film before its addon's episode list was read.
            cached_route_meta = None
        if cached_route_meta and _api._has_numbered_episodes(owner_meta) and (
            {_api._video_season(v) for v in owner_meta.get("videos") or []}
            - {_api._video_season(v) for v in cached_route_meta.get("videos") or []}
        ):
            # Saved before the seasons from the addon's other entries were added.
            cached_route_meta = None
        if cached_route_meta and cached_route_meta.get("metadata_source") != "tmdb" and (
            _episode_numbers(owner_meta) - _episode_numbers(cached_route_meta)
        ):
            # Its source has episodes the saved list lacks: new ones, or all but
            # the single made-up one of a title saved without a list.
            cached_route_meta = None
        anime = bool((owner_meta or {}).get("anime"))
        if not anime and route_id.startswith("cloudstream."):
            from . import cloudstream
            anime = cloudstream.is_anime_route(route_id)
        picked = title_identity.chosen(route_id)
        # Shown as the site has it: by the user's choice, or an anime page of one later season.
        own_details = picked == title_identity.OWN or (not picked and bool((owner_meta or {}).get("own_episodes")))
        other_title = None
        if (cached_route_meta and cached_route_meta.get("metadata_source") == "tmdb"
                and (own_details or not cached_route_meta.get("match_source"))):
            # Saved by a version that took the first title of that name: looked
            # up again, and kept only if nothing better is found.
            other_title, cached_route_meta = cached_route_meta, None
        page_imdb = None
        by_id = f"tmdb:{picked[0]}" if picked and not own_details else None
        if by_id:
            if not (cached_route_meta and cached_route_meta.get("match_source") == title_identity.CHOSEN):
                cached_route_meta = None
        elif not own_details and not (
                cached_route_meta and str(cached_route_meta.get("imdb_id") or "").startswith("tt")
                and cached_route_meta.get("match_source")
                and (cached_route_meta.get("match_source") != title_identity.SEARCH or cached_route_meta.get("page_read"))):
            # The post page names the title's IMDb id: metadata by that id
            # beats a title search (and fixes a cached title-only guess).
            page_imdb = _api._verified_route_imdb(route_id, clean_name or raw_catalog_title, media_type)
            by_id = page_imdb
            if not by_id:
                page_tmdb = custom_plugins.route_page_tmdb_id(route_id)
                by_id = f"tmdb:{page_tmdb[0]}" if page_tmdb else None
            if by_id:
                cached_route_meta = None
        if cached_route_meta and is_valid_meta(cached_route_meta):
            if cached_route_meta.get("type") == "movie" and media_type in ("series", "anime") \
                    and _api._has_numbered_episodes(owner_meta):
                cached_route_meta["type"] = media_type  # saved with a catalog's guess
            if poster and not database.is_scraper_image_url(poster):
                cached_route_meta["medium_cover_image"] = poster
                cached_route_meta["poster"] = poster
            if raw_catalog_title:
                cached_route_meta.setdefault("catalog_title", raw_catalog_title)
                cached_route_meta.setdefault("original_title", raw_catalog_title)
            return cached_route_meta

        title_candidates = [release_title]
        if raw_catalog_title and raw_catalog_title not in title_candidates:
            title_candidates.append(raw_catalog_title)
        # Other names its source knows (an anime's English title from AniList for a romaji page name).
        for alias in (owner_meta or {}).get("aliases") or []:
            if isinstance(alias, str) and alias.strip() and alias not in title_candidates:
                title_candidates.append(alias.strip())

        clean_poster = None if database.is_scraper_image_url(poster) else poster
        if by_id:
            id_type = media_type
            if picked:
                id_type = "series" if picked[1] == "tv" else "movie"
            try:
                imdb_meta = tmdb_helper.fetch_tmdb_standalone_metadata(
                    by_id, media_type=id_type, title=release_title, poster=clean_poster)
            except Exception as e:
                print(f"[TMDB] Custom plugin IMDb resolution failed for {by_id!r}: {e}")
                imdb_meta = None
            if imdb_meta and is_valid_meta(imdb_meta):
                # TMDB's own movie / tv kind: the card's may be a guess.
                imdb_meta["type"] = imdb_meta.get("type") or media_type
                imdb_meta["match_source"] = title_identity.CHOSEN if picked else title_identity.PAGE
                if page_imdb:
                    imdb_meta["imdb_id"] = page_imdb
                elif not str(imdb_meta.get("imdb_id") or "").startswith("tt"):
                    imdb_meta["imdb_id"] = ""
                _forget_other_title(route_id, other_title, imdb_meta)
                imdb_meta["id"] = route_id
                imdb_meta["custom_plugin_route_id"] = route_id
                imdb_meta["is_custom_plugin"] = True
                imdb_meta["alias_ids"] = list(dict.fromkeys([i for i in (*(imdb_meta.get("alias_ids") or []), page_imdb) if i]))
                if raw_catalog_title:
                    imdb_meta["catalog_title"] = raw_catalog_title
                    imdb_meta["original_title"] = raw_catalog_title
                return _api._save_and_return_meta(imdb_meta, route_id, imdb_meta["type"], title=release_title,
                                             poster=poster, expected_year=imdb_meta.get("year") or year_text)
        unclear = False
        # An id is known but TMDb gave nothing for it: a namesake would be wrong.
        for search_title in title_candidates if not (own_details or by_id) else ():
            if not search_title:
                continue
            same_name = title_identity.same_name_titles(search_title, media_type, year_text) or []
            won = None
            if len(same_name) > 1:
                won = title_identity.clear_winner(
                    same_name, lambda r: _is_literal_title(r, search_title),
                    tmdb_helper._title_language_hints(raw_catalog_title), anime)
                if won is None:
                    print(f"[MATCH] {len(same_name)} titles fit {search_title!r} ({year_text}): none taken")
                    unclear = True
                    break
            try:
                tmdb_meta = tmdb_helper.fetch_tmdb_standalone_metadata(
                    f"tmdb:{won['id']}" if won else None,
                    media_type=media_type,
                    title=search_title,
                    poster=clean_poster,
                    year=year_text,
                    **({"anime": True} if anime else {}),
                )
            except Exception as e:
                print(f"[TMDB] Custom plugin search resolution failed for {search_title!r}: {e}")
                tmdb_meta = None

            if tmdb_meta and is_valid_meta(tmdb_meta):
                tmdb_meta["type"] = media_type
                tmdb_meta["id"] = route_id
                tmdb_meta["match_source"] = title_identity.SEARCH
                # A page that could not be reached is asked again next time.
                tmdb_meta["page_read"] = custom_plugins.route_page_answered(route_id)
                _forget_other_title(route_id, other_title, tmdb_meta)
                tmdb_meta["custom_plugin_route_id"] = route_id
                tmdb_meta["is_custom_plugin"] = True
                if raw_catalog_title:
                    tmdb_meta["catalog_title"] = raw_catalog_title
                    tmdb_meta["original_title"] = raw_catalog_title
                return _api._save_and_return_meta(
                    tmdb_meta,
                    route_id,
                    media_type,
                    title=search_title,
                    poster=poster,
                    expected_year=year_text,
                )

        if other_title and is_valid_meta(other_title) and not (own_details or unclear):
            return other_title  # TMDb could not be asked
        if other_title:
            database.forget_title(route_id)
        match_source = title_identity.UNCLEAR if unclear else ""
        # Standalone fallback metadata so movie details page always renders cleanly
        fallback_title = clean_name or raw_catalog_title or "Media Item"
        if owner_meta:
            # No TMDb match for this title and year: show the addon's own
            # details rather than another film's.
            owner_poster = owner_meta.get("poster") or poster or ""
            owner_genres = [g for g in (owner_meta.get("genres") or owner_meta.get("genre") or []) if isinstance(g, str)]
            owner_res = {
                "id": route_id,
                "match_source": match_source,
                **({"imdb_id": page_imdb} if page_imdb else {}),
                "title": (owner_meta.get("name") if own_details else "")
                         or clean_media_title(owner_meta.get("name") or "", media_type)[0] or fallback_title,
                "year": str(year_text or ""),
                "medium_cover_image": owner_poster,
                "poster": owner_poster,
                "background": owner_meta.get("background") or owner_poster,
                "description": (owner_meta.get("description") or "").strip() or raw_catalog_title or "No synopsis available.",
                "runtime": owner_meta.get("runtime") or "",
                "genre": ", ".join(owner_genres),
                "genres": owner_genres,
                "imdbRating": owner_meta.get("imdbRating") or "",
                "cast": owner_meta.get("cast") or [],
                "trailer": owner_meta.get("trailer") or None,
                **({"logo": owner_meta["logo"]} if owner_meta.get("logo") else {}),
                "type": media_type,
                "is_custom_plugin": True,
                "catalog_title": raw_catalog_title,
                "original_title": raw_catalog_title,
                "videos": owner_meta.get("videos") if media_type in ("series", "anime", "tv") and owner_meta.get("videos") else [],
            }
            if is_valid_meta(owner_res):
                return _api._save_and_return_meta(
                    owner_res, route_id, media_type, title=owner_res["title"],
                    poster=owner_poster, expected_year=year_text,
                )
        fallback_meta = {
            "id": route_id,
            "match_source": match_source,
            **({"imdb_id": page_imdb} if page_imdb else {}),
            "title": fallback_title,
            "name": fallback_title,
            "year": str(year_text or ""),
            "medium_cover_image": poster or "",
            "poster": poster or "",
            "background": poster or "",
            "description": raw_catalog_title if raw_catalog_title else "No synopsis available.",
            "runtime": "",
            "genre": "",
            "genres": [],
            "imdbRating": "",
            "trailer": None,
            "type": media_type,
            "is_custom_plugin": True,
            "catalog_title": raw_catalog_title,
            "original_title": raw_catalog_title,
            "videos": [],
        }
        if media_type in ("series", "anime", "tv"):
            fallback_meta["videos"] = [{
                "id": f"{route_id}:1:1",
                "season": 1,
                "episode": 1,
                "number": 1,
                "title": fallback_title,
                "name": fallback_title,
                "overview": fallback_meta["description"],
                "thumbnail": poster or "",
            }]
        return _api._save_and_return_meta(
            fallback_meta,
            route_id,
            media_type,
            title=fallback_title,
            poster=poster,
            expected_year=year_text,
        )

    if str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://"):
        parts = str(imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else (title or "Radio Stream")
        item_genre = parts[2] if len(parts) > 2 else ""
        item_poster = parts[3] if len(parts) > 3 and parts[3] else (poster or "")
        
        res = {
            "id": imdb_id,
            "title": item_title,
            "year": "",
            "medium_cover_image": item_poster,
            "background": "",
            "description": f"Live Radio / Stream ({item_genre})" if item_genre else "Live Radio / Stream",
            "runtime": "Live",
            "genre": item_genre,
            "imdbRating": "",
            "trailer": None,
            "videos": []
        }
        database.save_cached_metadata(imdb_id, media_type, res)
        return res

    if str(imdb_id).startswith("tpb_ctl:"):
        try:
            import base64, json
            raw_b64 = str(imdb_id).split("tpb_ctl:", 1)[1]
            payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
            if payload.get("extra", {}).get("type"):
                media_type = payload["extra"]["type"]
            p_val = payload.get("poster")
            if p_val:
                if not poster: poster = p_val
                tt_m = re.search(r'\b(tt\d{7,8})\b', p_val)
                if tt_m:
                    imdb_id = tt_m.group(1)
            if not title and payload.get("parsedName"):
                title = payload.get("parsedName")
        except Exception:
            pass

    if poster and not (str(imdb_id).startswith("tt") or str(imdb_id).startswith("tmdb:") or str(imdb_id).startswith("ctmdb.")):
        tt_m = re.search(r'\b(tt\d{7,8})\b', str(poster))
        if tt_m:
            imdb_id = tt_m.group(1)

    # Normalize media_type and c_type to standard formats
    str_imdb = str(imdb_id or "")
    if str_imdb.startswith("bolly:s:") or str_imdb.startswith("hub:s:") or ":s:" in str_imdb:
        media_type = "series"
    elif str_imdb.startswith("bolly:m:") or str_imdb.startswith("hub:m:") or ":m:" in str_imdb:
        media_type = "movie"
    elif str_imdb.startswith("ctmdb.") or media_type == "collections":
        media_type = "collections"
    elif media_type in ["series", "tvshow", "tv_series"]:
        media_type = "series"
    elif media_type in ["tv", "channel", "tvchannel"]:
        media_type = "tv"
    elif media_type in ["music", "radio"]:
        media_type = "music"
    elif media_type not in ["movie", "series", "anime", "tv", "channel", "tvchannel", "music", "radio", "collections"]:
        media_type = "movie"

    orig_item_id = str(imdb_id or "").strip()
    is_custom_provider = any(orig_item_id.startswith(p) for p in ["dsx:", "bpx-", "bolly:", "hub:", "tpb_ctl:"])
    c_type = "series" if media_type in ["series", "anime"] else ("tv" if media_type in ["tv", "channel", "tvchannel"] else ("music" if media_type in ["music", "radio"] else "movie"))
    canonical_id = None

    def fetch_addon_meta(addon_orig, req_type=None, use_cache=True, query_id=None):
        addon = dict(addon_orig)  # Shallow copy to avoid mutating shared dict in concurrent threads
        target_m_type = req_type or c_type
        if not addon.get("enabled", True): return None
        m_url = addon.get("manifest_url", "")
        if not m_url or m_url.startswith("builtin:"): return None
        if addon.get("id") == "local.iptv-org": return None
        
        resources = addon.get("resources")
        addon_types = addon.get("types")
        addon_prefixes = addon.get("idPrefixes")
        
        if resources is None or addon_types is None or ("idPrefixes" not in addon):
            try:
                manifest_data = _api._get_cached_request(m_url, max_age_hours=168)
                if manifest_data:
                    resources = manifest_data.get("resources", [])
                    addon["resources"] = resources
                    addon_types = manifest_data.get("types", [])
                    addon["types"] = addon_types
                    addon_prefixes = manifest_data.get("idPrefixes")
                    addon["idPrefixes"] = addon_prefixes
            except Exception:
                pass
                
        matched_type = target_m_type
        target_id = query_id or imdb_id
        if str(target_id).startswith("ctmdb."):
            matched_type = "movie"
        elif addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, target_m_type)), None)
            if type_match:
                matched_type = type_match
            else:
                has_cat_match = any(is_type_match(cat.get("type"), target_m_type) for cat in addon.get("catalogs", []))
                has_prefix_match = addon_prefixes and any(str(target_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    return None
            
        if addon_prefixes is not None and not query_id:
            if not any(str(target_id).startswith(p) for p in addon_prefixes):
                if canonical_id and any(str(canonical_id).startswith(p) for p in addon_prefixes):
                    target_id = canonical_id
                else:
                    return None
        elif addon_prefixes is not None and query_id:
            if not any(str(target_id).startswith(p) for p in addon_prefixes):
                return None
                
        if resources is not None:
            has_meta = False
            for r in resources:
                if isinstance(r, str) and r == "meta":
                    has_meta = True
                elif isinstance(r, dict) and r.get("name") == "meta":
                    has_meta = True
            if not has_meta:
                return None
        
        base_url = m_url.rsplit("manifest.json", 1)[0] if "manifest.json" in m_url else m_url
        if not base_url.endswith("/"): base_url += "/"
        
        meta_url = f"{base_url}meta/{urllib.parse.quote(str(matched_type), safe='')}/{urllib.parse.quote(str(target_id), safe=':')}.json"
        meta_hours = _api.METADATA_CACHE_HOURS if use_cache else 0
        data = _api._get_cached_request(meta_url, max_age_hours=meta_hours)
        if not data and "v3-cinemeta.strem.io" in meta_url:
            alt_url = meta_url.replace("v3-cinemeta.strem.io", "cinemeta-live.strem.io")
            data = _api._get_cached_request(alt_url, max_age_hours=meta_hours)
        
        if data and data.get("meta"):
            cm = data["meta"]
            t_val = cm.get("name", "") or title or ""
            if not t_val and cm.get("videos"):
                t_val = str(target_id)
            if not t_val or "error getting meta" in t_val.lower() or t_val.lower().startswith("error"):
                return None

            is_channel_meta = (
                matched_type in ["channel", "channels"]
                or str(target_id).startswith("yt_id:")
                or not any(v.get("episode") is not None or v.get("number") is not None for v in cm.get("videos", []))
            )
            videos = []
            for idx, v in enumerate(cm.get("videos", [])):
                if is_channel_meta:
                    ep_num = v.get("episode") or v.get("number") or (idx + 1)
                    ep_title = v.get("title") or v.get("name") or f"Video {idx + 1}"
                else:
                    ep_num = v.get("episode") or v.get("number") or (idx + 1)
                    ep_title = v.get("title") or v.get("name") or f"Episode {ep_num}"
                videos.append({
                    "id": v.get("id", ""),
                    "season": v.get("season", 1),
                    "episode": ep_num,
                    "number": ep_num,
                    "title": ep_title,
                    "name": ep_title,
                    "overview": v.get("overview", ""),
                    "released": v.get("released") or v.get("publishedAt") or v.get("firstAired", ""),
                    "thumbnail": v.get("thumbnail") or v.get("thumbnailHigh") or v.get("thumbnailMax", "")
                })
            
            true_id = cm.get("imdb_id") or target_id
            if str(true_id).startswith("tmdb:") and not str(true_id).startswith("ctmdb.") and not cm.get("videos"):
                m_title = cm.get("name")
                if m_title:
                    try:
                        search_url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={urllib.parse.quote(str(m_title), safe='')}.json"
                        search_data = _api._get_cached_request(search_url, max_age_hours=_api.METADATA_CACHE_HOURS)
                        if search_data and "metas" in search_data:
                            for m in search_data["metas"]:
                                m_id = m.get("imdb_id") or m.get("id", "")
                                if str(m_id).startswith("tt") and str(m.get("name", "")).lower() == str(m_title).lower():
                                    if str(m.get("releaseInfo", "")).split("-")[0] == str(cm.get("releaseInfo", "")).split("-")[0]:
                                        true_id = m_id
                                        break
                                    elif not cm.get("releaseInfo"):
                                        true_id = m_id
                                        break
                    except Exception:
                        pass
                        
            extracted_trailer = extract_trailer_id(cm)
            cert = cm.get("certification") or cm.get("contentRating") or cm.get("rating") or cm.get("mpaa") or cm.get("ageRating") or cm.get("certification_badge") or ""
            if isinstance(cert, list): cert = ", ".join(cert)

            res_dict = {
                "id": true_id,
                "title": cm.get("name") or title or (t_val if cm.get("videos") else ""),
                "year": str(cm.get("releaseInfo", "")).split("-")[0] if cm.get("releaseInfo") else "",
                "medium_cover_image": cm.get("poster") or cm.get("thumbnail", ""),
                "background": cm.get("background", ""),
                "description": cm.get("description", "No synopsis available."),
                "runtime": cm.get("runtime", ""),
                "genre": ", ".join(cm.get("genres", [])) if isinstance(cm.get("genres"), list) else str(cm.get("genres", "")),
                "certification": str(cert).strip(),
                "imdbRating": str(cm.get("imdbRating", "")),
                "trailer": extracted_trailer,
                "videos": videos,
                "cast": cm.get("cast", []),
                "genres": cm.get("genres", []),
                "type": "collections" if str(target_id).startswith("ctmdb.") else (cm.get("type") or matched_type),
                "adult": cm.get("adult") or cm.get("isAdult") or False
            }
            if database.is_adult_content_hidden() and _api.is_adult_item(res_dict):
                print(f"[SAFE SEARCH] Adult content blocked: {res_dict.get('title')}")
                return None
            return res_dict
            
        return None

    # Card detail pages can request TMDB as the primary metadata source. This
    # path deliberately bypasses IMDb/Cinemeta title resolution; a stable IMDb
    # ID is mapped to TMDB with /find, while title search is only a fallback.
    def fetch_owner_meta():
        """Details from the addon that issued this id ("one_show"), or None
        for an id of a shared scheme."""
        for addon in database.get_addons():
            if _api.answers_for_own_id(addon, orig_item_id) and _api.has_meta_resource(addon, item_id=orig_item_id):
                res = fetch_addon_meta(addon, media_type, use_cache=use_cache, query_id=orig_item_id)
                if res and is_valid_meta(res):
                    res["id"] = orig_item_id
                    return res
        return None

    if prefer_tmdb and media_type in ["movie", "series", "anime"]:
        owner_res = fetch_owner_meta() if media_type != "movie" else None
        if owner_res and owner_res.get("videos"):
            # Its streams are known by its own episode ids only: TMDB's list
            # of the same show would leave every episode without any.
            return _api._save_and_return_meta(owner_res, orig_item_id, media_type, title, poster=poster)
        cached_tmdb = database.get_cached_metadata(orig_item_id, media_type) if orig_item_id else None
        expected_year_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(expected_year or ""))
        expected_year_value = expected_year_match.group(1) if expected_year_match else None
        if use_cache and cached_tmdb and is_valid_meta(cached_tmdb) and str(cached_tmdb.get("metadata_source", "")).lower() == "tmdb":
            cached_year = str(cached_tmdb.get("year") or "")[:4]
            if not expected_year_value or not cached_year or cached_year == expected_year_value:
                if poster:
                    cached_tmdb["medium_cover_image"] = poster
                return cached_tmdb

        try:
            tmdb_res = _api.fetch_tmdb_standalone_metadata(
                orig_item_id, media_type=media_type, title=title, poster=poster, year=expected_year_value
            )
        except Exception as e:
            print(f"[TMDB] Primary detail lookup failed for {orig_item_id!r}: {e}")
            tmdb_res = None

        if tmdb_res and is_valid_meta(tmdb_res):
            requested_id = orig_item_id
            resolved_imdb_id = tmdb_res.get("imdb_id") or (
                tmdb_res.get("id") if str(tmdb_res.get("id", "")).startswith("tt") else None
            )
            # If a stale tt/TMDB ID was corrected by the card's year, cache
            # under the resolved identity instead of poisoning the stale ID.
            cache_id = requested_id
            resolved_tmdb_id = str(tmdb_res.get("tmdb_id") or "")
            if requested_id.startswith("tt") and resolved_imdb_id and resolved_imdb_id != requested_id:
                cache_id = str(resolved_imdb_id)
            elif requested_id.startswith("tt") and tmdb_res.get("tmdb_id") and not resolved_imdb_id:
                cache_id = f"tmdb:{tmdb_res['tmdb_id']}"
            elif requested_id.startswith("tmdb:"):
                requested_tmdb_id = requested_id.split(":", 1)[1].split(":", 1)[0]
                if resolved_tmdb_id and resolved_tmdb_id != requested_tmdb_id:
                    cache_id = f"tmdb:{resolved_tmdb_id}"
            tmdb_res["id"] = cache_id or tmdb_res.get("id")
            tmdb_res["metadata_source"] = "tmdb"
            saved = _api._save_and_return_meta(
                tmdb_res, cache_id or tmdb_res.get("id"), media_type, title, poster=poster,
                expected_year=expected_year_value,
            )
            return saved

        if orig_item_id.startswith("tt"):
            # TMDb lookup had no match or failed: fall back to Cinemeta by exact IMDb ID
            cinemeta_addon = next((a for a in database.get_addons() if a.get("id") == "cinemeta" or "cinemeta" in a.get("manifest_url", "").lower()), None)
            if cinemeta_addon:
                cm_fallback = dict(cinemeta_addon)
                cm_fallback["enabled"] = True
                cinemeta_res = fetch_addon_meta(cm_fallback, media_type, use_cache=use_cache, query_id=orig_item_id)
                if not cinemeta_res or not is_valid_meta(cinemeta_res):
                    alt_type = "movie" if c_type in ["series", "anime", "tv"] else "series"
                    alt_res = fetch_addon_meta(cm_fallback, alt_type, use_cache=use_cache, query_id=orig_item_id)
                    if alt_res and is_valid_meta(alt_res):
                        cinemeta_res = alt_res
                        media_type = alt_type
                if cinemeta_res and is_valid_meta(cinemeta_res):
                    return _api._save_and_return_meta(cinemeta_res, orig_item_id, media_type, title, poster=poster)

        owner_res = owner_res or fetch_owner_meta()
        if owner_res:
            return _api._save_and_return_meta(owner_res, orig_item_id, media_type, title, poster=poster)

        # Keep the catalog card's own title/description visible when TMDB has no
        # safe match; do not fall through to an IMDb text search and replace it.
        return None

    # Resolve TMDB ids to IMDB format if needed
    resolved_imdb = _api.resolve_to_imdb_id(imdb_id, media_type, title)
    if is_custom_provider:
        canonical_id = str(resolved_imdb) if resolved_imdb and (str(resolved_imdb).startswith("tt") or str(resolved_imdb).startswith("tmdb:")) and str(resolved_imdb) != orig_item_id else None
        imdb_id = orig_item_id
    else:
        imdb_id = resolved_imdb
        canonical_id = None

    cached = database.get_cached_metadata(imdb_id) if imdb_id else None
    if not cached and canonical_id:
        cached = database.get_cached_metadata(canonical_id)
    if use_cache and cached and is_valid_meta(cached):
        desc = cached.get("description") or cached.get("overview")
        has_real_desc = bool(desc) and desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")
        has_videos = bool(cached.get("videos")) if media_type in ["series", "anime", "tv"] else True
        if has_real_desc and has_videos:
            if not cached.get("trailer"):
                cached_tr = extract_trailer_id(cached)
                if cached_tr:
                    cached["trailer"] = cached_tr
                    database.save_cached_metadata(imdb_id, media_type, cached)
            if not cached.get("language") and not (str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://")):
                cached = enrich_metadata_with_language_and_genres(cached, imdb_id, media_type, title)
                database.save_cached_metadata(imdb_id, media_type, cached)
            if poster and not cached.get("medium_cover_image"):
                cached["medium_cover_image"] = poster
                database.save_cached_metadata(imdb_id, media_type, cached)
            elif poster and cached.get("medium_cover_image"):
                cached["medium_cover_image"] = poster
            return cached

    if media_type in ["tv", "channel", "tvchannel"]:
        for addon in database.get_addons():
            if addon.get("id") == "local.iptv-org":
                channels_data = _api._get_cached_request("https://iptv-org.github.io/api/channels.json", max_age_hours=24)
                ch = next((c for c in channels_data if isinstance(c, dict) and c.get("id") == imdb_id), None) if isinstance(channels_data, list) else None
                if ch:
                    res = {
                        "id": ch.get("id"),
                        "title": ch.get("name"),
                        "year": "",
                        "medium_cover_image": ch.get("logo", ""),
                        "background": "",
                        "description": f"Live TV Channel from {ch.get('country')}. Categories: {', '.join(ch.get('categories', []))}",
                        "runtime": "Live",
                        "genre": ", ".join(ch.get("categories", [])),
                        "imdbRating": "",
                        "trailer": None,
                        "videos": []
                    }
                    database.save_cached_metadata(imdb_id, media_type, res)
                    return res

    addons = database.get_addons()
    cinemeta_addon = next((a for a in addons if a.get("id") == "cinemeta" or "cinemeta" in a.get("manifest_url", "").lower()), None)
    
    cinemeta_res = None
    cinemeta_query_id = canonical_id or (imdb_id if str(imdb_id).startswith("tt") else None)
    if cinemeta_addon and cinemeta_query_id:
        cinemeta_res = fetch_addon_meta(cinemeta_addon, c_type, use_cache=use_cache, query_id=cinemeta_query_id)
        if (not cinemeta_res or not is_valid_meta(cinemeta_res)) and str(cinemeta_query_id).startswith("tt"):
            alt_type = "movie" if c_type in ["series", "anime", "tv"] else "series"
            alt_res = fetch_addon_meta(cinemeta_addon, alt_type, use_cache=use_cache, query_id=cinemeta_query_id)
            if alt_res and is_valid_meta(alt_res):
                cinemeta_res = alt_res
                media_type = alt_type

    # Determine if cinemeta_res has complete metadata
    is_cinemeta_complete = False
    if cinemeta_res and is_valid_meta(cinemeta_res) and not is_custom_provider:
        has_desc = bool(cinemeta_res.get("description")) and cinemeta_res.get("description") not in (
            "No synopsis available.", "Synopsis temporarily unavailable.", "HD"
        )
        has_videos = bool(cinemeta_res.get("videos")) if c_type in ["series", "anime", "tv"] else True
        has_poster = bool(cinemeta_res.get("medium_cover_image") or poster)
        has_genres = bool(cinemeta_res.get("genre") or cinemeta_res.get("genres"))
        if has_desc and has_videos and has_poster and has_genres:
            is_cinemeta_complete = True

    if is_cinemeta_complete:
        return _api._save_and_return_meta(cinemeta_res, imdb_id, media_type, title, poster=poster)

    # If Cinemeta failed or was incomplete, fallback to / enrich from other metadata-supporting addons
    if is_custom_provider:
        other_addons = [a for a in addons if a != cinemeta_addon and _api.has_meta_resource(a, media_type=c_type, item_id=orig_item_id)]
    else:
        other_addons = [a for a in addons if a != cinemeta_addon and _api.has_meta_resource(a, media_type=c_type, item_id=imdb_id)]
    if other_addons:
        def _addon_meta_priority(a):
            score = 0
            prefixes = a.get("idPrefixes") or []
            m_url = a.get("manifest_url", "").lower()
            a_id = a.get("id", "").lower()
            if any(str(imdb_id).startswith(p) for p in prefixes):
                score += 30
            elif canonical_id and any(str(canonical_id).startswith(p) for p in prefixes):
                score += 20
            if "tmdb" in a_id or "tmdb" in m_url:
                score += 15
            return -score

        other_addons.sort(key=_addon_meta_priority)

        import concurrent.futures
        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(len(other_addons), 8))
            future_to_addon = {executor.submit(fetch_addon_meta, addon, use_cache=use_cache): addon for addon in other_addons}
        except RuntimeError:
            return cinemeta_res or {}
        best_addon_res = None
        try:
            for future in concurrent.futures.as_completed(future_to_addon, timeout=4.0):
                res = future.result()
                if res and is_valid_meta(res):
                    if not best_addon_res:
                        best_addon_res = res
                    else:
                        best_addon_res = merge_metadata(best_addon_res, res)

                    has_desc = bool(best_addon_res.get("description")) and best_addon_res.get("description") not in (
                        "No synopsis available.", "Synopsis temporarily unavailable.", "HD"
                    )
                    has_vids = bool(best_addon_res.get("videos")) if c_type in ["series", "anime", "tv"] else True
                    if cinemeta_res:
                        merged_check = merge_metadata(best_addon_res, cinemeta_res)
                        if has_desc and (merged_check.get("videos") or c_type not in ["series", "anime", "tv"]):
                            break
                    elif has_desc and has_vids:
                        break
        except concurrent.futures.TimeoutError:
            for future in future_to_addon:
                future.cancel()
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return cinemeta_res or {}
            raise
        finally:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

        if best_addon_res:
            final_res = merge_metadata(best_addon_res, cinemeta_res) if cinemeta_res else best_addon_res
            final_res["id"] = orig_item_id
            if canonical_id and not final_res.get("imdb_id"):
                final_res["imdb_id"] = canonical_id
            return _api._save_and_return_meta(final_res, imdb_id, media_type, title, poster=poster)

    if cinemeta_res:
        cinemeta_res["id"] = orig_item_id
        if canonical_id and not cinemeta_res.get("imdb_id"):
            cinemeta_res["imdb_id"] = canonical_id
        return _api._save_and_return_meta(cinemeta_res, imdb_id, media_type, title, poster=poster)

    if str(imdb_id).startswith("ctmdb.") or media_type == "collections":
        try:
            from .tmdb_helper import fetch_collection_details
            col_res = fetch_collection_details(imdb_id, title=title, poster=poster)
            if col_res and is_valid_meta(col_res):
                return _api._save_and_return_meta(col_res, imdb_id, "collections", title, poster=poster)
        except Exception as e:
            print(f"[COLLECTIONS] Failed to fetch TMDB collection details for {imdb_id}: {e}")

    # Robust TMDB fallback before returning generic unavailable placeholder
    try:
        tmdb_res = _api.fetch_tmdb_standalone_metadata(canonical_id or imdb_id, media_type=c_type, title=title, poster=poster)
        if tmdb_res and is_valid_meta(tmdb_res):
            tmdb_res["id"] = orig_item_id
            if canonical_id and not tmdb_res.get("imdb_id"):
                tmdb_res["imdb_id"] = canonical_id
            return _api._save_and_return_meta(tmdb_res, imdb_id, media_type, title, poster=poster)
    except Exception:
        pass

    if cached:
        return cached

    return {
        "id": imdb_id,
        "title": title or "Media Item",
        "year": "",
        "medium_cover_image": poster or "",
        "background": "",
        "description": "Synopsis temporarily unavailable.",
        "runtime": "",
        "genre": "",
        "imdbRating": "",
        "trailer": None,
        "videos": [],
        "type": media_type
    }


def fetch_trailer_link_fast(imdb_id, media_type="movie", abort_event=None):
    """
    Quickly query trailer-capable addons (Streailer, TMDB) for a trailer ytId.
    Returns a ytId string on success, or None if nothing found within ~3 seconds.
    Designed to be called in a background thread right after page open.
    """
    if not imdb_id:
        return None

    primary_id = imdb_id[0] if isinstance(imdb_id, list) else imdb_id

    def _aborted():
        return abort_event is not None and abort_event.is_set()

    # 1. Check cached metadata first — trailer may already be known
    try:
        cached = database.get_cached_metadata(primary_id)
        if cached:
            tr = extract_trailer_id(cached)
            if tr:
                return tr
    except Exception:
        pass

    if _aborted():
        return None

    c_type = "series" if media_type in ["series", "anime"] else "movie"

    # 2. Query Cinemeta metadata (authoritative & fast, usually <300ms)
    try:
        cm_url = f"https://v3-cinemeta.strem.io/meta/{c_type}/{urllib.parse.quote(str(primary_id), safe=':')}.json"
        cm_data = _api._get_cached_request(cm_url, max_age_hours=_api.METADATA_CACHE_HOURS, timeout=2.5)
        if cm_data and isinstance(cm_data.get("meta"), dict):
            tr_id = extract_trailer_id(cm_data["meta"])
            if tr_id:
                try:
                    cached = database.get_cached_metadata(primary_id)
                    if cached and not cached.get("trailer"):
                        cached["trailer"] = tr_id
                        database.save_cached_metadata(primary_id, media_type, cached)
                except Exception:
                    pass
                return tr_id
    except Exception:
        pass

    if _aborted():
        return None

    # 3. TMDb videos in every common language. Metadata cached before
    # TMDb was asked for non-English videos says there is no trailer.
    try:
        tmdb_id = None
        p_str = str(primary_id)
        if p_str.startswith("tmdb:"):
            tmdb_id = p_str.split(":", 2)[1]
        else:
            cached = database.get_cached_metadata(primary_id)
            if cached and cached.get("tmdb_id"):
                tmdb_id = str(cached["tmdb_id"])
            elif p_str.startswith("tt"):
                tmdb_id, found_kind = tmdb_helper.find_tmdb_by_imdb(p_str, c_type)
                if found_kind:
                    c_type = "series" if found_kind == "tv" else "movie"
        if tmdb_id and not _aborted():
            tr_key = tmdb_helper.fetch_tmdb_trailer_key(tmdb_id, c_type)
            if tr_key:
                tr_url = f"https://www.youtube.com/watch?v={tr_key}"
                try:
                    cached = database.get_cached_metadata(primary_id)
                    if cached and not cached.get("trailer"):
                        cached["trailer"] = tr_url
                        database.save_cached_metadata(primary_id, media_type, cached)
                except Exception:
                    pass
                return tr_url
    except Exception:
        pass

    if _aborted():
        return None

    # 4. Query Streailer and other trailer-capable stream addons
    try:
        all_addons = database.get_addons()
        trailer_addons = [
            a for a in all_addons
            if a.get("enabled", True)
            and not a.get("manifest_url", "").startswith("builtin:")
            and any(kw in a.get("manifest_url", "").lower() or kw in a.get("name", "").lower()
                    for kw in ["streailer", "trailer"])
        ]

        def _fetch_addon_streams(addon):
            if _aborted():
                return None
            try:
                m_url = addon.get("manifest_url", "")
                base_url = m_url.rsplit("manifest.json", 1)[0]
                if not base_url.endswith("/"):
                    base_url += "/"
                stream_url = f"{base_url}stream/{urllib.parse.quote(str(c_type), safe='')}/{urllib.parse.quote(str(primary_id), safe=':')}.json"
                data = _api._get_cached_request(stream_url, max_age_hours=2, timeout=3.0)
                if data and isinstance(data.get("streams"), list):
                    for s in data["streams"]:
                        if isinstance(s, dict):
                            yt = s.get("ytId")
                            if yt:
                                return yt
                            bh = s.get("behaviorHints") or {}
                            if isinstance(bh, dict) and bh.get("bingeGroup") == "trailer":
                                url = s.get("url", "")
                                if "youtube.com" in url or "youtu.be" in url:
                                    return url
            except Exception:
                pass
            return None

        if trailer_addons:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(trailer_addons), 4)) as executor:
                futures = {executor.submit(_fetch_addon_streams, a): a for a in trailer_addons}
                try:
                    for future in concurrent.futures.as_completed(futures, timeout=3.5):
                        if _aborted():
                            break
                        result = future.result()
                        if result:
                            return result
                except concurrent.futures.TimeoutError:
                    pass
    except Exception:
        pass

    return None


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
