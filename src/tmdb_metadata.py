# tmdb_metadata.py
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

"""Full TMDb metadata for a title: language and genres, standalone metadata for the details page, and Cinemeta episode lists."""

import re
import urllib.parse
import concurrent.futures
from . import database


def fetch_title_language_and_genres(item_id, media_type="movie", title=None, force_refresh=False, year=None):
    """
    Fetch title language (e.g. 'Hindi') and canonical genres (e.g. ['Thriller', 'Crime', 'Drama'])
    from TMDB.
    Returns:
      {
        "language_code": str,
        "language_name": str,
        "genres": [str, ...]
      } or None
    """
    if not item_id and not title:
        return None

    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return None

    str_id = str(item_id or "").strip()
    c_type = "tv" if media_type in ["series", "anime", "tv", "tvshow"] else "movie"

    clean_tt = None
    if str_id.startswith("tt"):
        clean_tt = str_id.split(":")[0]
    else:
        tt_match = re.search(r'\b(tt\d{7,8})\b', str_id)
        if tt_match:
            clean_tt = tt_match.group(1)

    result_item = None
    if clean_tt:
        try:
            find_url = f"https://api.themoviedb.org/3/find/{clean_tt}?api_key={api_key}&external_source=imdb_id"
            data = _th._get_cached_request(find_url, max_age_hours=0 if force_refresh else 168)
            if data:
                if c_type == "tv" and data.get("tv_results"):
                    result_item = data["tv_results"][0]
                elif data.get("movie_results"):
                    result_item = data["movie_results"][0]
                    c_type = "movie"
                elif data.get("tv_results"):
                    result_item = data["tv_results"][0]
                    c_type = "tv"
        except Exception:
            pass

    if not result_item:
        tmdb_id = _th.resolve_to_tmdb_id(item_id, media_type, title, year=year)
        if tmdb_id:
            try:
                tm_type = "tv" if c_type == "tv" else "movie"
                url = f"https://api.themoviedb.org/3/{tm_type}/{tmdb_id}?api_key={api_key}"
                data = _th._get_cached_request(url, max_age_hours=0 if force_refresh else 168)
                if data:
                    result_item = data
            except Exception:
                pass

    if not result_item:
        return None

    orig_lang = _th.tmdb_original_language(result_item)
    lang_name = None
    if orig_lang:
        lang_name = database.LANGUAGE_CODE_MAP.get(orig_lang.lower())
        if not lang_name:
            for sl in result_item.get("spoken_languages", []):
                if sl.get("iso_639_1") == orig_lang:
                    lang_name = sl.get("english_name")
                    break

    tmdb_genres = []
    for gid in result_item.get("genre_ids", []):
        gname = _th.TMDB_GENRES.get(gid)
        if gname:
            norm = database.normalize_imdb_genre(gname, media_type=media_type)
            if norm and norm not in tmdb_genres:
                tmdb_genres.append(norm)

    for gdict in result_item.get("genres", []):
        if isinstance(gdict, dict) and gdict.get("name"):
            norm = database.normalize_imdb_genre(gdict["name"], media_type=media_type)
            if norm and norm not in tmdb_genres:
                tmdb_genres.append(norm)

    countries = []
    for oc in result_item.get("origin_country", []):
        norm_c = database.normalize_country_name(oc)
        if norm_c and norm_c not in countries:
            countries.append(norm_c)
    for pc in result_item.get("production_countries", []):
        if isinstance(pc, dict):
            c_name = pc.get("name") or pc.get("iso_3166_1")
            norm_c = database.normalize_country_name(c_name)
            if norm_c and norm_c not in countries:
                countries.append(norm_c)
    primary_country = countries[0] if countries else None

    # /find results contain genre IDs but omit the studio/network fields. Fetch
    # the canonical detail record so Discover can filter by the actual network
    # (for TV) or production company (for films).
    production_companies = []
    networks = []
    certification = ""
    details = None
    tmdb_id = result_item.get("id")
    if tmdb_id:
        try:
            details_url = f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}&append_to_response=content_ratings,release_dates"
            details = _th._get_cached_request(details_url, max_age_hours=0 if force_refresh else 168)
            if isinstance(details, dict) and "release_dates" not in details and "content_ratings" not in details:
                details = _th._get_cached_request(details_url, max_age_hours=0)
            if isinstance(details, dict):
                for company in details.get("production_companies", []):
                    if isinstance(company, dict) and company.get("name"):
                        production_companies.append({"id": company.get("id"), "name": company["name"]})
                for network in details.get("networks", []):
                    if isinstance(network, dict) and network.get("name"):
                        networks.append({"id": network.get("id"), "name": network["name"]})
                if details.get("production_countries"):
                    result_item["production_countries"] = details["production_countries"]
                if details.get("adult"):
                    result_item["adult"] = True
                certification = _th.extract_tmdb_certification(details, c_type)
        except Exception:
            pass

    res_dict = {
        "language_code": orig_lang,
        "language_name": lang_name,
        "genres": tmdb_genres,
        "country": primary_country,
        "countries": countries,
        "production_companies": production_companies,
        "networks": networks,
        "adult": bool(result_item.get("adult", False)),
        "certification": certification,
        "all_certifications": details.get("all_certifications", []) if isinstance(details, dict) else [],
        "certification_country": details.get("certification_country", "") if isinstance(details, dict) else "",
        "us_certification": details.get("us_certification", "") if isinstance(details, dict) else "",
        "tmdb_id": result_item.get("id")
    }

    if item_id:
        try:
            cached_meta = database.get_cached_metadata(str(item_id), media_type=media_type)
            if isinstance(cached_meta, dict):
                cached_meta["certification"] = certification
                cached_meta["adult"] = res_dict["adult"]
                if res_dict.get("all_certifications"):
                    cached_meta["all_certifications"] = res_dict["all_certifications"]
                cached_meta["certification_country"] = res_dict.get("certification_country") or ""
                cached_meta["us_certification"] = res_dict.get("us_certification") or ""
                if tmdb_genres and not cached_meta.get("genres"):
                    cached_meta["genres"] = list(tmdb_genres)
                database.save_cached_metadata(str(item_id), media_type or "movie", cached_meta)
        except Exception:
            pass

    return res_dict


# Cinemeta's meta for a series lists every episode in one request (0.1-1 s);
# TMDb needs one request per season after two others, so a series' episode
# list took seconds to show. When Cinemeta's seasons and episode counts are
# exactly TMDb's, its episodes are used and the season requests are skipped.
_CINEMETA_EPISODES_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="cinemeta-episodes")


_CINEMETA_EPISODES_WAIT = 6.0


def _start_cinemeta_episodes(imdb_id):
    """A future with Cinemeta's meta for the series ``imdb_id``, or None."""
    if not imdb_id or not str(imdb_id).startswith("tt"):
        return None
    url = f"https://v3-cinemeta.strem.io/meta/series/{imdb_id}.json"
    try:
        return _CINEMETA_EPISODES_POOL.submit(
            _th._get_cached_request, url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
    except RuntimeError:
        return None


def _cinemeta_episodes_matching(future, tmdb_seasons, item_reference_id):
    """{season: episodes} from Cinemeta, in the shape the TMDb season
    requests give, for each season whose episode count equals TMDb's
    (seasons that differ are left to TMDb); {} when Cinemeta has none."""
    if future is None:
        return {}
    try:
        meta = (future.result(timeout=_CINEMETA_EPISODES_WAIT) or {}).get("meta") or {}
    except Exception:
        return {}
    expected = {}
    for season in tmdb_seasons or []:
        num = season.get("season_number") if isinstance(season, dict) else None
        count = season.get("episode_count") if isinstance(season, dict) else None
        if isinstance(num, int) and num >= 1 and isinstance(count, int) and count > 0:
            expected[num] = count
    by_key = {}
    for video in meta.get("videos") or []:
        if not isinstance(video, dict):
            continue
        try:
            s_num, ep_num = int(video.get("season")), int(video.get("episode"))
        except (TypeError, ValueError):
            continue
        if s_num >= 1:
            by_key.setdefault((s_num, ep_num), video)
    counts = {}
    for s_num, _ep in by_key:
        counts[s_num] = counts.get(s_num, 0) + 1
    by_season = {}
    for (s_num, ep_num), video in sorted(by_key.items()):
        if counts.get(s_num) != expected.get(s_num):
            continue
        name = video.get("name") or video.get("title") or f"Episode {ep_num}"
        by_season.setdefault(s_num, []).append({
            "id": f"{item_reference_id}:{s_num}:{ep_num}",
            "title": name,
            "name": name,
            "season": s_num,
            "episode": ep_num,
            "overview": video.get("overview") or video.get("description") or "",
            "released": str(video.get("released") or video.get("firstAired") or "")[:10],
            "thumbnail": video.get("thumbnail") or "",
        })
    return by_season


def fetch_tmdb_standalone_metadata(item_id, media_type="movie", title=None, poster=None, year=None, anime=False):
    """
    Fetch comprehensive metadata directly from TMDB when Cinemeta or other addons fail or return incomplete metadata.
    Returns metadata dict compatible with PopcornBox UI (MovieDetailsPage, database cache).
    """
    if not item_id and not title:
        return None

    api_key = _th.get_tmdb_api_key()
    c_type = "tv" if media_type in ["series", "anime", "tv", "tvshow"] else "movie"

    # If item_id is an IMDb ID, determine media type directly from TMDB /find results
    str_item_id = str(item_id or "").strip()
    clean_tt = str_item_id.split(":")[0] if str_item_id.startswith("tt") else None
    # Asked now, so it runs beside TMDb's lookups (see _cinemeta_episodes_matching).
    cinemeta_episodes = _start_cinemeta_episodes(clean_tt) if c_type == "tv" else None
    if clean_tt and api_key:
        try:
            find_url = f"https://api.themoviedb.org/3/find/{clean_tt}?api_key={api_key}&external_source=imdb_id"
            find_data = _th._get_cached_request(find_url, max_age_hours=168)
            if isinstance(find_data, dict):
                if not find_data.get("movie_results") and find_data.get("tv_results"):
                    c_type = "tv"
                    media_type = "series"
                elif not find_data.get("tv_results") and find_data.get("movie_results"):
                    c_type = "movie"
                    media_type = "movie"
        except Exception:
            pass

    if anime:
        tmdb_id = _th.resolve_tmdb_ref(item_id, media_type, title, year=year, anime=True)[0]
    else:
        tmdb_id = _th.resolve_to_tmdb_id(item_id, media_type, title, year=year)
    expected_year_match = re.search(r"\b((?:18|19|20)\d{2})\b", str(year or ""))
    expected_year = expected_year_match.group(1) if expected_year_match else None

    # If TMDB ID could not be resolved, try public Stremio TMDB addon with item_id
    if not tmdb_id:
        try:
            addon_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{media_type}/{urllib.parse.quote(str(item_id), safe=':')}.json"
            addon_data = _th._get_cached_request(addon_url, max_age_hours=_th.METADATA_CACHE_HOURS)
            if addon_data and "meta" in addon_data:
                meta = addon_data["meta"]
                meta_year = str(meta.get("year") or "")[:4]
                if expected_year and meta_year and meta_year != expected_year:
                    return None
                meta_id = str(meta.get("id") or "")
                addon_tmdb_id = meta_id.split(":", 1)[1].split(":", 1)[0] if meta_id.startswith("tmdb:") else None
                cert = meta.get("certification") or meta.get("contentRating") or meta.get("rating") or ""
                return {
                    "id": meta.get("id") or item_id,
                    "type": media_type,
                    "tmdb_id": str(tmdb_id) if tmdb_id else addon_tmdb_id,
                    "imdb_id": meta.get("imdb_id"),
                    "metadata_source": "tmdb",
                    "rating_source": "IMDb" if meta.get("imdbRating") else "TMDB",
                    "title": meta.get("name") or title or "Media Item",
                    "year": str(meta.get("year", "")),
                    "medium_cover_image": meta.get("poster") or poster or "",
                    "background": meta.get("background") or "",
                    "description": meta.get("description") or "No synopsis available.",
                    "runtime": str(meta.get("runtime", "")),
                    "genre": ", ".join(meta.get("genres", [])) if isinstance(meta.get("genres"), list) else (meta.get("genre") or ""),
                    "genres": meta.get("genres", []),
                    "certification": str(cert).strip().upper() if cert else "",
                    "adult": bool(meta.get("adult", False)),
                    "imdbRating": str(meta.get("imdbRating", "")),
                    "trailer": meta.get("trailer"),
                    "videos": meta.get("videos", [])
                }
        except Exception:
            pass
        return None

    # Fetch full TMDB object
    data = None
    if api_key:
        try:
            url = f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids,credits,videos,content_ratings,release_dates{_th.TMDB_VIDEO_LANGUAGE_PARAM}"
            data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS)
        except Exception:
            pass

    def tmdb_data_year(tmdb_data):
        release_date = tmdb_data.get("release_date") or tmdb_data.get("first_air_date") or ""
        return str(release_date)[:4] if len(str(release_date)) >= 4 else ""

    # If an IMDb ID resolves to a TMDB entry from a different year or missing data,
    # try the alternative media type (movie vs tv) if this is an IMDb ID.
    if (not data or (expected_year and tmdb_data_year(data) and tmdb_data_year(data) != expected_year)) and clean_tt and api_key:
        try:
            alt_c_type = "tv" if c_type == "movie" else "movie"
            alt_url = f"https://api.themoviedb.org/3/{alt_c_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids,credits,videos,content_ratings,release_dates{_th.TMDB_VIDEO_LANGUAGE_PARAM}"
            alt_data = _th._get_cached_request(alt_url, max_age_hours=_th.METADATA_CACHE_HOURS)
            if alt_data and (not expected_year or not tmdb_data_year(alt_data) or tmdb_data_year(alt_data) == expected_year):
                data = alt_data
                c_type = alt_c_type
                media_type = "series" if c_type == "tv" else "movie"
        except Exception:
            pass

    # If an IMDb ID resolves to a TMDB entry from a different year than the
    # selected card, retry by exact TMDB title/year search before using it.
    year_conflict = bool(data and expected_year and tmdb_data_year(data) and tmdb_data_year(data) != expected_year)
    if year_conflict and title:
        alternate_id = _th.resolve_to_tmdb_id(None, media_type, title, year=expected_year)
        if alternate_id and str(alternate_id) != str(tmdb_id):
            tmdb_id = str(alternate_id)
            try:
                url = f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}&append_to_response=external_ids,credits,videos,content_ratings,release_dates{_th.TMDB_VIDEO_LANGUAGE_PARAM}"
                alternate_data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS)
                if alternate_data and (not tmdb_data_year(alternate_data) or tmdb_data_year(alternate_data) == expected_year):
                    data = alternate_data
                else:
                    data = None
            except Exception:
                data = None
        else:
            data = None
    elif year_conflict:
        data = None

    if year_conflict and not data:
        # Do not let the public addon repeat the same stale-ID lookup after the
        # official TMDB record failed the card's year check.
        return None

    if not data:
        # Fallback to public Stremio TMDB addon
        try:
            addon_url = f"https://94c8cb9f702d-tmdb-addon.baby-beamup.club/meta/{media_type}/tmdb:{tmdb_id}.json"
            addon_data = _th._get_cached_request(addon_url, max_age_hours=_th.METADATA_CACHE_HOURS)
            if addon_data and "meta" in addon_data:
                meta = addon_data["meta"]
                meta_year = str(meta.get("year") or "")[:4]
                if expected_year and meta_year and meta_year != expected_year:
                    return None
                cert = meta.get("certification") or meta.get("contentRating") or meta.get("rating") or ""
                return {
                    "id": meta.get("id") or (f"tmdb:{tmdb_id}" if not str(item_id).startswith("tt") else item_id),
                    "tmdb_id": str(tmdb_id),
                    "tmdb_type": c_type,
                    "imdb_id": meta.get("imdb_id"),
                    "metadata_source": "tmdb",
                    "rating_source": "IMDb" if meta.get("imdbRating") else "TMDB",
                    "title": meta.get("name") or title or "Media Item",
                    "year": str(meta.get("year", "")),
                    "medium_cover_image": meta.get("poster") or poster or "",
                    "background": meta.get("background") or "",
                    "description": meta.get("description") or "No synopsis available.",
                    "runtime": str(meta.get("runtime", "")),
                    "genre": ", ".join(meta.get("genres", [])) if isinstance(meta.get("genres"), list) else (meta.get("genre") or ""),
                    "genres": meta.get("genres", []),
                    "certification": str(cert).strip().upper() if cert else "",
                    "adult": bool(meta.get("adult", False)),
                    "imdbRating": str(meta.get("imdbRating", "")),
                    "trailer": meta.get("trailer"),
                    "videos": meta.get("videos", [])
                }
        except Exception:
            pass
        return None

    # Parse TMDB API response
    imdb_id = data.get("external_ids", {}).get("imdb_id")
    item_reference_id = imdb_id or f"tmdb:{tmdb_id}"
    clean_title = data.get("title") or data.get("name") or title or "Media Item"
    overview = data.get("overview") or "No synopsis available."
    rel_date = data.get("release_date") or data.get("first_air_date") or ""
    year = rel_date.split("-")[0] if rel_date else ""
    poster_path = data.get("poster_path")
    backdrop_path = data.get("backdrop_path")
    poster_url = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else (poster or "")
    backdrop_url = f"https://image.tmdb.org/t/p/w1280{backdrop_path}" if backdrop_path else ""

    vote_avg = data.get("vote_average")
    rating_str = f"{vote_avg:.1f}" if vote_avg else ""

    runtime_min = data.get("runtime")
    if not runtime_min and data.get("episode_run_time"):
        r_list = data.get("episode_run_time")
        if r_list: runtime_min = r_list[0]
    runtime_str = f"{runtime_min} min" if runtime_min else ""

    genre_names = []
    for g in data.get("genres", []):
        if isinstance(g, dict) and g.get("name"):
            norm = database.normalize_imdb_genre(g["name"], media_type=media_type)
            if norm and norm not in genre_names:
                genre_names.append(norm)
            elif g["name"] not in genre_names:
                genre_names.append(g["name"])

    # Cast & Director
    credits = data.get("credits", {})
    cast_list = [c.get("name") for c in credits.get("cast", [])[:10] if c.get("name")]
    director_name = ""
    for cr in credits.get("crew", []):
        if cr.get("job") == "Director":
            director_name = cr.get("name", "")
            break

    # Trailer
    trailer_key = _th.pick_tmdb_trailer_key(
        (data.get("videos") or {}).get("results") or [],
        _th.tmdb_original_language(data),
    )
    trailer_url = f"https://www.youtube.com/watch?v={trailer_key}" if trailer_key else None

    # Videos / Episodes for Series
    episodes = []
    if c_type == "tv" and data.get("seasons"):
        season_numbers = [s.get("season_number") for s in data.get("seasons", [])
                          if s.get("season_number") is not None and s.get("season_number") >= 1]
        def _fetch_season_episodes(s_num):
            try:
                s_url = f"https://api.themoviedb.org/3/tv/{tmdb_id}/season/{s_num}?api_key={api_key}"
                s_data = _th._get_cached_request(s_url, max_age_hours=_th.METADATA_CACHE_HOURS)
                out = []
                if s_data and s_data.get("episodes"):
                    for ep in s_data["episodes"]:
                        ep_num = ep.get("episode_number")
                        out.append({
                            "id": f"{item_reference_id}:{s_num}:{ep_num}",
                            "title": ep.get("name") or f"Episode {ep_num}",
                            "name": ep.get("name") or f"Episode {ep_num}",
                            "season": s_num,
                            "episode": ep_num,
                            "overview": ep.get("overview") or "",
                            "released": ep.get("air_date") or "",
                            "thumbnail": f"https://image.tmdb.org/t/p/w500{ep.get('still_path')}" if ep.get("still_path") else ""
                        })
                return s_num, out
            except Exception:
                return s_num, []

        from_cinemeta = {}
        if imdb_id and item_reference_id == imdb_id:
            if cinemeta_episodes is None or clean_tt != imdb_id:
                cinemeta_episodes = _start_cinemeta_episodes(imdb_id)
            from_cinemeta = _cinemeta_episodes_matching(cinemeta_episodes, data.get("seasons"), item_reference_id)
        tmdb_seasons_needed = [n for n in season_numbers if n not in from_cinemeta]
        tmdb_results = {}
        if tmdb_seasons_needed:
            # Seasons are independent requests; fetch them concurrently instead
            # of one TMDB round-trip per season on the UI thread, as many at
            # once as the TMDb window lets through (api._TMDB_HOST_PERMITS):
            # with six, a show of seven or more seasons took a second wave
            # (about 1.3 s more) before its episode list could show. One
            # request appending every season is slower still (~3 s, 1 MB).
            from .api import _TMDB_HOST_PERMITS
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=max(1, min(len(tmdb_seasons_needed), _TMDB_HOST_PERMITS))) as ex:
                tmdb_results = dict(ex.map(_fetch_season_episodes, tmdb_seasons_needed))
        for s_num in season_numbers:
            episodes.extend(from_cinemeta.get(s_num) or tmdb_results.get(s_num) or [])

    countries = []
    for oc in data.get("origin_country", []):
        norm_c = database.normalize_country_name(oc)
        if norm_c and norm_c not in countries:
            countries.append(norm_c)
    for pc in data.get("production_countries", []):
        if isinstance(pc, dict):
            c_name = pc.get("name") or pc.get("iso_3166_1")
            norm_c = database.normalize_country_name(c_name)
            if norm_c and norm_c not in countries:
                countries.append(norm_c)
    primary_country = countries[0] if countries else None
    orig_lang = _th.tmdb_original_language(data)
    lang_name = database.LANGUAGE_CODE_MAP.get(orig_lang.lower()) if orig_lang else None

    certification = _th.extract_tmdb_certification(data, c_type)

    return {
        "id": item_reference_id,
        "type": media_type,
        "imdb_id": imdb_id if str(imdb_id).startswith("tt") else None,
        "tmdb_id": str(tmdb_id),
        "tmdb_type": c_type,
        "metadata_source": "tmdb",
        "rating_source": "TMDB",
        "title": clean_title,
        "year": year,
        "medium_cover_image": poster_url,
        "background": backdrop_url,
        "description": overview,
        "runtime": runtime_str,
        "genre": ", ".join(genre_names),
        "genres": genre_names,
        "country": primary_country,
        "countries": countries,
        "language": lang_name,
        "imdbRating": rating_str,
        "certification": certification,
        "all_certifications": data.get("all_certifications", []) if isinstance(data, dict) else [],
        "certification_country": data.get("certification_country", "") if isinstance(data, dict) else "",
        "us_certification": data.get("us_certification", "") if isinstance(data, dict) else "",
        "adult": bool(data.get("adult", False)),
        "cast": cast_list,
        "director": director_name,
        "trailer": trailer_url,
        "videos": episodes
    }


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
