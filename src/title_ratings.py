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

from .stream_matching import clean_media_title
from .title_identity import same_name_titles

# More films of one name and year than this are not told apart.
_MAX_SAME_NAME = 6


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
    same_name = same_name_titles(name, media_type, found.group(0) if found else "")
    if not same_name:
        return same_name if same_name is None else {}
    ids = [res["id"] for res in same_name[:_MAX_SAME_NAME]]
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
