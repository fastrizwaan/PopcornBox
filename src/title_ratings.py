# title_ratings.py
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

"""Age rating of a catalog title known only by its name and year.

A plugin or addon card carries no IMDb id, and several films can share a name
and year: of the 2026 films called "Samsara" one is PG and one NC-17. Taking
TMDb's first match gave the NC-17 film's card the other one's PG."""

import re
import urllib.parse

from .stream_matching import clean_media_title

# More films of one name and year than this are not told apart.
_MAX_SAME_NAME = 6


def _title_key(value):
    return " ".join(re.findall(r"\w+", str(value or "").casefold()))


def _same_name_ids(name, year, kind):
    """TMDb ids of every title called exactly ``name`` from ``year`` (any year
    when unknown), most popular first; None when TMDb could not be asked."""
    from . import tmdb_helper
    api_key = tmdb_helper.get_tmdb_api_key()
    if not api_key:
        return None
    url = (f"https://api.themoviedb.org/3/search/{kind}?api_key={api_key}"
           f"&query={urllib.parse.quote(name)}&include_adult=true")
    if year:
        # Without it a common name's film can be past the first page.
        url += f"&{'first_air_date_year' if kind == 'tv' else 'year'}={year}"
    data = tmdb_helper._get_cached_request(url, max_age_hours=168, timeout=5.0)
    if not isinstance(data, dict):
        return None
    ids = []
    for res in data.get("results") or []:
        names = (res.get(k) for k in ("title", "name", "original_title", "original_name"))
        date = str(res.get("release_date") or res.get("first_air_date") or "")
        if (res.get("id") and _title_key(name) in {_title_key(n) for n in names if n}
                and (not year or not date or date[:4] == year)):
            ids.append(res["id"])
    return ids[:_MAX_SAME_NAME]


def fetch_named_title_rating(route_id, title, year, media_type, is_hidden):
    """The rating (fetch_tmdb_certification's dict) to judge a card by.

    When titles of the same name and year differ in ``is_hidden(rating)``, the
    IMDb id on the card's own page tells which one it is, as on its details
    page; without one the hidden title's rating counts, to be safe.

    Returns {} when TMDb has no title of exactly this name and year, None when
    it could not be asked."""
    from . import api, tmdb_helper
    kind = "tv" if media_type in ("series", "anime", "tv", "tvshow") else "movie"
    name, title_year = clean_media_title(str(title or ""), media_type)
    name = name or str(title or "")
    found = re.search(r"\b(?:18|19|20)\d{2}\b", str(year or title_year or ""))
    if not name.strip():
        return {}
    ids = _same_name_ids(name, found.group(0) if found else "", kind)
    if not ids:
        return ids if ids is None else {}
    ratings = []
    for tmdb_id in ids:
        rating = tmdb_helper.fetch_tmdb_certification(tmdb_id, media_type=kind)
        if rating is None:
            return None
        ratings.append(rating)
    hidden = [r for r in ratings if is_hidden(r)]
    if not hidden or len(hidden) == len(ratings):
        return ratings[0]
    page_imdb = api._verified_route_imdb(route_id, name, media_type)
    if page_imdb:
        rating = tmdb_helper.fetch_tmdb_rating_by_imdb(page_imdb, media_type=kind)
        if rating and not rating.get("not_found"):
            return rating
    return hidden[0]
