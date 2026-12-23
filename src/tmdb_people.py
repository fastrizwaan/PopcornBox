# tmdb_people.py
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

"""TMDb credits, people and companies: a title's cast, crew and companies, and the person and company pages."""

import urllib.parse
import concurrent.futures
from . import database


def _tmdb_page_extras(data, c_type, tmdb_id):
    """Title logo, TMDB rating and recommendations from a details response
    fetched with append_to_response=images,recommendations."""
    extras = {"logo": None, "tmdb_rating": None, "tmdb_id": tmdb_id, "tmdb_type": c_type,
              "tmdb_type": c_type, "recommendations": []}
    logos = (data.get("images") or {}).get("logos") or []
    if logos:
        def logo_rank(lg):
            lang = lg.get("iso_639_1")
            # English first, then language-neutral, then anything; best voted.
            return (0 if lang == "en" else 1 if not lang else 2, -(lg.get("vote_average") or 0))
        best = sorted(logos, key=logo_rank)[0]
        if best.get("file_path"):
            extras["logo"] = f"https://image.tmdb.org/t/p/w500{best['file_path']}"
    try:
        vote = float(data.get("vote_average") or 0)
        if vote > 0 and int(data.get("vote_count") or 0) > 0:
            extras["tmdb_rating"] = f"{vote:.1f}"
    except (TypeError, ValueError):
        pass
    app_type = "series" if c_type == "tv" else "movie"
    for entry in ((data.get("recommendations") or {}).get("results") or [])[:20]:
        rid = entry.get("id")
        poster_path = entry.get("poster_path")
        if not rid or not poster_path:
            continue
        title = (entry.get("title") or entry.get("name") or "").strip()
        date = entry.get("release_date") or entry.get("first_air_date") or ""
        backdrop = entry.get("backdrop_path")
        try:
            rating = round(float(entry.get("vote_average") or 0), 1) or None
        except (TypeError, ValueError):
            rating = None
        poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
        extras["recommendations"].append({
            "id": f"tmdb:{rid}",
            "raw_id": rid,
            "title": title,
            "name": title,
            "type": app_type,
            "media_type": app_type,
            "poster": poster,
            "medium_cover_image": poster,
            "background": f"https://image.tmdb.org/t/p/w780{backdrop}" if backdrop else "",
            "year": date[:4] if len(date) >= 4 else "",
            "rating": rating,
            "overview": (entry.get("overview") or "").strip(),
            "description": (entry.get("overview") or "").strip(),
            "adult": bool(entry.get("adult")),
            "original_language": entry.get("original_language") or "",
            "genre_ids": entry.get("genre_ids") or [],
        })
    return extras


def fetch_credits_and_companies(item_id, media_type="movie", title=None):
    """
    Fetches cast members, crew (directors, creators, writers), production companies,
    and networks for the given media item from TMDB.
    Returns:
      {
        "cast": [{"id": int, "name": str, "character": str, "photo": str}, ...],
        "crew": [{"id": int, "name": str, "job": str, "photo": str}, ...],
        "production_companies": [{"id": int, "name": str, "logo": str}, ...],
        "networks": [{"id": int, "name": str, "logo": str}, ...]
      }
    """
    empty_result = {
        "cast": [],
        "crew": [],
        "production_companies": [],
        "networks": [],
        "logo": None,
        "tmdb_rating": None,
        "recommendations": [],
    }

    # The kind comes from TMDB itself: an IMDb id the caller opened as a
    # series may be a movie on TMDB (and vice versa).
    tmdb_id, c_type = _th.resolve_tmdb_ref(item_id, media_type, title)
    if not tmdb_id:
        return empty_result

    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return empty_result

    try:
        if c_type == "tv":
            url = (f"https://api.themoviedb.org/3/tv/{tmdb_id}?api_key={api_key}"
                   "&append_to_response=aggregate_credits,credits,images,recommendations"
                   "&include_image_language=en,null")
            # Credits + every image + recommendations: a big response that a
            # 3 s timeout cuts off for popular titles. This runs off the UI thread.
            data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=10.0)
            if not data:
                return empty_result

            # 1. Crew (Creators, Directors, Writers, EPs)
            crew = []
            seen_crew = set()
            # TV creators
            for creator in data.get("created_by", []):
                cid = creator.get("id")
                cname = creator.get("name", "").strip()
                if cid and cname and cid not in seen_crew:
                    seen_crew.add(cid)
                    prof = creator.get("profile_path")
                    crew.append({
                        "id": cid,
                        "name": cname,
                        "job": "Creator",
                        "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                    })

            # Additional TV crew from aggregate or standard credits
            raw_crew = data.get("aggregate_credits", {}).get("crew", []) or data.get("credits", {}).get("crew", [])

            def get_tv_crew_info(m):
                jobs = m.get("jobs", [])
                if jobs and isinstance(jobs, list):
                    for target_job in ["Director", "Writer", "Executive Producer"]:
                        for j in jobs:
                            if j.get("job") == target_job:
                                return target_job, j.get("episode_count", 0)
                    return jobs[0].get("job", "Crew"), jobs[0].get("episode_count", 0)
                return m.get("job", "Crew"), m.get("total_episode_count", 0) or 1

            other_crew = []
            for m in raw_crew:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                if not cid or not cname or cid in seen_crew:
                    continue
                job_name, ep_count = get_tv_crew_info(m)
                if job_name in ["Director", "Writer", "Executive Producer"]:
                    other_crew.append((cid, cname, job_name, ep_count, m.get("profile_path")))

            # Sort Directors by episode count descending, then Writers, then Executive Producers
            rank_map = {"Director": 0, "Writer": 1, "Executive Producer": 2}
            other_crew.sort(key=lambda x: (rank_map.get(x[2], 99), -x[3]))

            for cid, cname, job_name, ep_count, prof in other_crew[:25]:
                if cid not in seen_crew:
                    seen_crew.add(cid)
                    crew.append({
                        "id": cid,
                        "name": cname,
                        "job": job_name,
                        "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                    })

            # 2. Cast
            cast = []
            seen_cast = set()
            raw_cast = data.get("aggregate_credits", {}).get("cast", []) or data.get("credits", {}).get("cast", [])
            for m in raw_cast:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                if not cid or not cname or cid in seen_cast:
                    continue
                seen_cast.add(cid)
                char = ""
                if "roles" in m and isinstance(m["roles"], list) and m["roles"]:
                    char = m["roles"][0].get("character", "").strip()
                elif "character" in m:
                    char = (m.get("character") or "").strip()
                prof = m.get("profile_path")
                cast.append({
                    "id": cid,
                    "name": cname,
                    "character": char,
                    "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                })
                if len(cast) >= 50:
                    break

            # 3. Production Companies
            production_companies = []
            for c in data.get("production_companies", []):
                cname = c.get("name", "").strip()
                if not cname: continue
                logo = c.get("logo_path")
                production_companies.append({
                    "id": c.get("id"),
                    "name": cname,
                    "logo": f"https://image.tmdb.org/t/p/w300{logo}" if logo else None,
                    "type": "company"
                })

            # 4. Networks
            networks = []
            for n in data.get("networks", []):
                nname = n.get("name", "").strip()
                if not nname: continue
                logo = n.get("logo_path")
                networks.append({
                    "id": n.get("id"),
                    "name": nname,
                    "logo": f"https://image.tmdb.org/t/p/w300{logo}" if logo else None,
                    "type": "network"
                })

            return {
                "cast": cast,
                "crew": crew,
                "production_companies": production_companies,
                "networks": networks,
                **_tmdb_page_extras(data, "tv", tmdb_id),
            }

        else:
            # Movie credits
            url = (f"https://api.themoviedb.org/3/movie/{tmdb_id}?api_key={api_key}"
                   "&append_to_response=credits,images,recommendations"
                   "&include_image_language=en,null")
            # Credits + every image + recommendations: a big response that a
            # 3 s timeout cuts off for popular titles. This runs off the UI thread.
            data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=10.0)
            if not data:
                return empty_result

            # 1. Crew (Directors, Writers, Producers)
            crew = []
            seen_crew = set()
            raw_crew = data.get("credits", {}).get("crew", [])

            movie_rank = {"Director": 0, "Writer": 1, "Screenplay": 2, "Producer": 3, "Executive Producer": 4}
            sorted_movie_crew = [m for m in raw_crew if m.get("job") in movie_rank]
            sorted_movie_crew.sort(key=lambda m: (movie_rank.get(m.get("job"), 99), -m.get("popularity", 0)))

            for m in sorted_movie_crew[:25]:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                job = m.get("job") or ""
                if cid and cname and cid not in seen_crew:
                    seen_crew.add(cid)
                    prof = m.get("profile_path")
                    crew.append({
                        "id": cid,
                        "name": cname,
                        "job": job,
                        "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                    })

            # 2. Cast
            cast = []
            seen_cast = set()
            raw_cast = data.get("credits", {}).get("cast", [])
            for m in raw_cast:
                cid = m.get("id")
                cname = m.get("name", "").strip()
                if not cid or not cname or cid in seen_cast:
                    continue
                seen_cast.add(cid)
                char = (m.get("character") or "").strip()
                prof = m.get("profile_path")
                cast.append({
                    "id": cid,
                    "name": cname,
                    "character": char,
                    "photo": f"https://image.tmdb.org/t/p/w185{prof}" if prof else None
                })
                if len(cast) >= 40:
                    break

            # 3. Production Companies
            production_companies = []
            for c in data.get("production_companies", []):
                cname = c.get("name", "").strip()
                if not cname: continue
                logo = c.get("logo_path")
                production_companies.append({
                    "id": c.get("id"),
                    "name": cname,
                    "logo": f"https://image.tmdb.org/t/p/w300{logo}" if logo else None,
                    "type": "company"
                })

            return {
                "cast": cast,
                "crew": crew,
                "production_companies": production_companies,
                "networks": [],
                **_tmdb_page_extras(data, "movie", tmdb_id),
            }

    except Exception as e:
        print(f"[TMDB] Failed to fetch credits/companies for {item_id}: {e}")
        return empty_result


def fetch_person_details(person_id):
    """
    Fetches person details (bio, photo, birthday, place of birth, known for)
    and full filmography (movies and TV shows) from TMDB.
    Returns dictionary with person info and sorted filmography list.
    """
    if not person_id:
        return None

    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return None

    try:
        url = f"https://api.themoviedb.org/3/person/{person_id}?api_key={api_key}&append_to_response=combined_credits"
        data = _th._get_cached_request(url, max_age_hours=_th.METADATA_CACHE_HOURS)
        if not data:
            return None

        # Build combined credits list
        combined = data.get("combined_credits", {})
        raw_cast = combined.get("cast", [])
        raw_crew = combined.get("crew", [])

        filmography = []
        seen_media = set()

        # Add cast items
        for item in raw_cast:
            mid = item.get("id")
            mtype = item.get("media_type") or "movie"
            unique_key = f"{mtype}:{mid}"
            if not mid or unique_key in seen_media:
                continue
            seen_media.add(unique_key)
            title = item.get("title") or item.get("name") or "Unknown"
            rel_date = item.get("release_date") or item.get("first_air_date") or ""
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{item['poster_path']}" if item.get("poster_path") else ""
            filmography.append({
                "id": f"tmdb:{mid}",
                "raw_id": mid,
                "title": title,
                "name": title,
                "original_title": item.get("original_title") or item.get("original_name") or "",
                "type": "series" if mtype == "tv" else "movie",
                "media_type": "series" if mtype == "tv" else "movie",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "character": (item.get("character") or "").strip(),
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "episode_count": item.get("episode_count"),
                "genre_ids": list(item.get("genre_ids") or []),
            })

        # Add crew items (e.g. Director, Creator, Writer) if not already present
        for item in raw_crew:
            mid = item.get("id")
            mtype = item.get("media_type") or "movie"
            unique_key = f"{mtype}:{mid}"
            job = item.get("job") or ""
            if job not in ["Director", "Creator", "Writer", "Screenplay"]:
                continue
            if not mid or unique_key in seen_media:
                continue
            seen_media.add(unique_key)
            title = item.get("title") or item.get("name") or "Unknown"
            rel_date = item.get("release_date") or item.get("first_air_date") or ""
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{item['poster_path']}" if item.get("poster_path") else ""
            filmography.append({
                "id": f"tmdb:{mid}",
                "raw_id": mid,
                "title": title,
                "name": title,
                "original_title": item.get("original_title") or item.get("original_name") or "",
                "type": "series" if mtype == "tv" else "movie",
                "media_type": "series" if mtype == "tv" else "movie",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "character": job,
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "genre_ids": list(item.get("genre_ids") or []),
            })

        # Sort filmography: primarily by popularity/vote_count and release_date
        filmography.sort(key=lambda x: (x.get("vote_count", 0) > 10, x.get("popularity", 0.0)), reverse=True)

        prof = data.get("profile_path")
        return {
            "id": data.get("id"),
            "name": data.get("name", ""),
            "biography": (data.get("biography") or "").strip(),
            "birthday": data.get("birthday"),
            "deathday": data.get("deathday"),
            "place_of_birth": data.get("place_of_birth"),
            "known_for": data.get("known_for_department") or "Acting",
            "photo": f"https://image.tmdb.org/t/p/w300{prof}" if prof else None,
            "filmography": filmography
        }
    except Exception as e:
        print(f"[TMDB] Failed to fetch person details for {person_id}: {e}")
        return None


def fetch_company_details(entity_id, entity_type="company"):
    """
    Fetches details for a production company or TV network from TMDB,
    along with a curated catalog of movies and series produced or broadcast by that entity.
    """
    if not entity_id:
        return None
    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return None

    try:
        is_network = str(entity_type).lower() in ["network", "networks", "tv_network"]

        info_data = None
        if is_network:
            info_url = f"https://api.themoviedb.org/3/network/{entity_id}?api_key={api_key}"
            info_data = _th._get_cached_request(info_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
            if not info_data:
                info_data = _th._get_cached_request(f"https://api.themoviedb.org/3/company/{entity_id}?api_key={api_key}", max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
                if info_data:
                    is_network = False
        else:
            info_url = f"https://api.themoviedb.org/3/company/{entity_id}?api_key={api_key}"
            info_data = _th._get_cached_request(info_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
            if not info_data:
                info_data = _th._get_cached_request(f"https://api.themoviedb.org/3/network/{entity_id}?api_key={api_key}", max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
                if info_data:
                    is_network = True

        from datetime import date
        today = date.today().isoformat()

        movie_rating = _th.rating_discover_params("movie")
        tv_rating = _th.rating_discover_params("tv")
        kids_movie_param = ("&" + urllib.parse.urlencode(movie_rating)) if movie_rating else ""
        kids_tv_param = ("&" + urllib.parse.urlencode(tv_rating)) if tv_rating else ""
        movie_url = f"https://api.themoviedb.org/3/discover/movie?api_key={api_key}&with_companies={entity_id}&with_runtime.gte={_th.MIN_TMDB_MOVIE_RUNTIME_MINUTES}&sort_by=popularity.desc&primary_release_date.lte={today}&include_adult=false{kids_movie_param}&page=1"
        if is_network:
            tv_url = f"https://api.themoviedb.org/3/discover/tv?api_key={api_key}&with_networks={entity_id}&sort_by=popularity.desc&first_air_date.lte={today}&include_adult=false{kids_tv_param}&page=1"
        else:
            tv_url = f"https://api.themoviedb.org/3/discover/tv?api_key={api_key}&with_companies={entity_id}&sort_by=popularity.desc&first_air_date.lte={today}&include_adult=false{kids_tv_param}&page=1"

        raw_movies = {}
        raw_tv = {}
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                fut_movies = executor.submit(
                    _th._get_cached_request, movie_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
                fut_tv = executor.submit(
                    _th._get_cached_request, tv_url, max_age_hours=_th.METADATA_CACHE_HOURS, timeout=5.0)
                raw_movies = fut_movies.result() or {}
                raw_tv = fut_tv.result() or {}
        except RuntimeError:
            pass

        movies = []
        for item in raw_movies.get("results", []):
            mid = item.get("id")
            poster_path = item.get("poster_path")
            if not mid or not poster_path:
                continue
            if _th.is_hidden_unreleased(item, today_str=today):
                continue
            if database.is_adult_content_hidden():
                from . import api
                if api.is_content_filtered(item):
                    continue
            title = item.get("title") or item.get("original_title") or "Unknown"
            rel_date = item.get("release_date") or ""
            if rel_date and rel_date > today:
                continue
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            movies.append({
                "id": f"tmdb:{mid}",
                "raw_id": mid,
                # TMDb filtered this list for the rating mode in use.
                "rating_mode": database.rating_mode(),
                "title": title,
                "name": title,
                "type": "movie",
                "media_type": "movie",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "overview": (item.get("overview") or "").strip()
            })

        series = []
        for item in raw_tv.get("results", []):
            sid = item.get("id")
            poster_path = item.get("poster_path")
            if not sid or not poster_path:
                continue
            if _th.is_hidden_unreleased(item, today_str=today):
                continue
            if database.is_adult_content_hidden():
                from . import api
                if api.is_content_filtered(item):
                    continue
            title = item.get("name") or item.get("original_name") or "Unknown"
            rel_date = item.get("first_air_date") or ""
            if rel_date and rel_date > today:
                continue
            year = rel_date[:4] if len(rel_date) >= 4 else ""
            poster = f"https://image.tmdb.org/t/p/w300{poster_path}"
            series.append({
                "id": f"tmdb:{sid}",
                "raw_id": sid,
                # TMDb filtered this list for the rating mode in use.
                "rating_mode": database.rating_mode(),
                "title": title,
                "name": title,
                "type": "series",
                "media_type": "series",
                "poster": poster,
                "medium_cover_image": poster,
                "year": year,
                "rating": round(float(item.get("vote_average", 0)), 1) if item.get("vote_average") else None,
                "vote_count": item.get("vote_count", 0),
                "popularity": item.get("popularity", 0.0),
                "release_date": rel_date,
                "overview": (item.get("overview") or "").strip()
            })

        all_titles = movies + series
        all_titles.sort(key=lambda x: (x.get("vote_count", 0) > 10, x.get("popularity", 0.0)), reverse=True)

        logo_path = info_data.get("logo_path") if info_data else None
        return {
            "id": entity_id,
            "type": "network" if is_network else "company",
            "name": (info_data.get("name") if info_data else "") or "",
            "description": (info_data.get("description") if info_data else "") or "",
            "headquarters": (info_data.get("headquarters") if info_data else "") or "",
            "origin_country": (info_data.get("origin_country") if info_data else "") or "",
            "homepage": (info_data.get("homepage") if info_data else "") or "",
            "logo": f"https://image.tmdb.org/t/p/w300{logo_path}" if logo_path else None,
            "movies": movies,
            "series": series,
            "all_titles": all_titles
        }
    except Exception as e:
        print(f"[TMDB] Failed to fetch company details for {entity_id} ({entity_type}): {e}")
        return None


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
