# tmdb_ratings.py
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

"""Content ratings: TMDb certifications, kids-safe and adults-only rules, discover filters, and IMDb ratings."""

import re
from . import database


def extract_tmdb_certification(details_dict, c_type="movie", preferred_country=None):
    """
    Extract age rating / certification from a TMDB details response
    (content_ratings for TV, release_dates for movies).
    Scans worldwide ratings: if any country rates the title mature (R, NC-17, TV-MA, 15, 16, 18, etc.),
    returns that mature rating so it can be filtered under Kids Safe Mode.
    Otherwise returns the user's local country rating (e.g. 'U/A 7+', 'U/A', 'U' in India),
    or primary US/international rating.
    """
    if not isinstance(details_dict, dict):
        return ""
    from . import api

    all_certs = []
    certs_by_country = {}

    if c_type in ("tv", "series", "anime"):
        cr_results = details_dict.get("content_ratings", {}).get("results", [])
        if isinstance(cr_results, list):
            for r in cr_results:
                if isinstance(r, dict) and r.get("rating"):
                    iso = str(r.get("iso_3166_1") or "").strip().upper()
                    val = str(r["rating"]).strip().upper()
                    if val:
                        all_certs.append(val)
                        if iso:
                            certs_by_country.setdefault(iso, []).append(val)
    else:
        rd_results = details_dict.get("release_dates", {}).get("results", [])
        if isinstance(rd_results, list):
            for entry in rd_results:
                if isinstance(entry, dict):
                    iso = str(entry.get("iso_3166_1") or "").strip().upper()
                    for rd in entry.get("release_dates", []):
                        if isinstance(rd, dict) and rd.get("certification"):
                            val = str(rd["certification"]).strip().upper()
                            if val:
                                all_certs.append(val)
                                if iso:
                                    certs_by_country.setdefault(iso, []).append(val)

    # Save list of all worldwide certifications onto details_dict for downstream filtering
    if not details_dict.get("all_certifications"):
        details_dict["all_certifications"] = list(all_certs)
    kind = "tv" if c_type in ("tv", "series", "anime") else "movie"
    # The US rating on its own: the "Only" modes go by it alone. "NR" when
    # TMDb sent its ratings and the US gives none; "" when it sent none.
    answered = isinstance(details_dict.get("content_ratings" if kind == "tv" else "release_dates"), dict)
    details_dict["us_certification"] = strictest_us_rating(certs_by_country.get("US")) or ("NR" if answered else "")

    def _pick(iso):
        details_dict["certification_country"] = iso
        return certs_by_country[iso][0]

    # 1. An explicit adult rating anywhere (R18, X, AO, ...) wins, so Hide 18+
    # still catches titles only one country rated as adult.
    for iso, clist in certs_by_country.items():
        for c in clist:
            if c in EXPLICIT_ADULT_CERTIFICATIONS:
                details_dict["certification_country"] = iso
                return c

    # 2. The country Kids Safe Mode judges this kind of title by (the user's
    # region where supported, else the US), so the per-title check agrees
    # with the rating filter TMDb applies to Kids-mode lists. Then the
    # user's region for display, then the US and other English regions.
    # A caller that names a country gets that country's rating first.
    order = ([str(preferred_country).strip().upper()] if preferred_country else []) + [
        kids_rating_country(kind),
        str(_th.get_user_country_code() or "US").strip().upper(),
        "US", "GB", "CA", "AU", "NZ", "IE"]
    for iso in order:
        if certs_by_country.get(iso):
            return _pick(iso)

    # 3. Remaining certifications, preferring non-'A' over bare 'A' from
    # Macau/Spain/Latin America, where 'A' means all ages.
    for iso, clist in certs_by_country.items():
        if clist and clist[0] != "A":
            return _pick(iso)
    for iso, clist in certs_by_country.items():
        if clist:
            return _pick(iso)
    details_dict["certification_country"] = ""
    if all_certs:
        return all_certs[0]
    # TMDb sent its ratings and none has a rating: the title is unrated,
    # which Hide 18+ treats differently from a rating not yet looked up.
    block = "content_ratings" if kind == "tv" else "release_dates"
    if isinstance(details_dict.get(block), dict):
        return "NR"
    return ""


# US ratings, mildest first.
_US_RATING_ORDER = ("NR", "TV-Y", "TV-Y7", "TV-Y7-FV", "TV-G", "G", "TV-PG", "PG", "TV-14", "PG-13",
                    "R", "TV-MA", "NC-17")


def normalize_us_rating(cert):
    """A US rating as TMDb writes it ("TVMA" -> "TV-MA", "Not Rated" -> "NR"),
    or "" when ``cert`` is not one."""
    c = re.sub(r"[\s\-_.:]", "", str(cert or "").upper())
    if c in ("NR", "NOTRATED", "UNRATED"):
        return "NR"
    if c in ("RATEDR", "MPAAR", "USR", "RRATED"):
        return "R"
    if c.startswith("TVMA"):
        return "TV-MA"
    return next((r for r in _US_RATING_ORDER if r.replace("-", "") == c), "")


def strictest_us_rating(certs):
    """The rating that counts when the US lists several (a festival's "NR"
    beside "R", TV-14 and TV-MA seasons), or ""."""
    known = [r for r in map(normalize_us_rating, certs or []) if r]
    return max(known, key=_US_RATING_ORDER.index, default="")


# Ratings that mark a title as adult content wherever they are given. R18
# is left out: New Zealand and the Philippines give it to ordinary R films.
EXPLICIT_ADULT_CERTIFICATIONS = frozenset((
    "X", "XX", "XXX", "AO", "NC-17", "NC17",
))


# Kids Safe Mode (<16): the ratings allowed in each rating country. TMDb's
# /discover filter and the per-title check both read this table.
KIDS_ALLOWED_CERTIFICATIONS = {
    ("US", "movie"): ("G", "PG", "PG-13"),
    ("US", "tv"): ("TV-Y", "TV-Y7", "TV-G", "TV-PG", "TV-14"),
    ("IN", "movie"): ("U", "UA", "U/A 7+", "U/A 13+"),
    ("GB", "movie"): ("U", "PG", "12A", "12"),
}


def kids_rating_country(kind="movie"):
    """Country whose ratings Kids Safe Mode uses for movies or TV: the user's
    region when its ratings are in the table, else the US. TV always uses US
    ratings, which TMDb has for far more shows than any other country."""
    kind = "tv" if kind in ("tv", "series", "anime") else "movie"
    if kind == "tv":
        return "US"
    iso = str(_th.get_user_country_code() or "US").strip().upper()
    return iso if (iso, "movie") in KIDS_ALLOWED_CERTIFICATIONS else "US"


def kids_allowed_certifications(iso, kind="movie"):
    kind = "tv" if kind in ("tv", "series", "anime") else "movie"
    return KIDS_ALLOWED_CERTIFICATIONS.get((str(iso or "").upper(), kind))


def kids_discover_params(kind="movie"):
    """TMDb /discover parameters that keep only Kids-safe ratings."""
    iso = kids_rating_country(kind)
    allowed = kids_allowed_certifications(iso, kind) or ()
    return {"certification_country": iso, "certification": "|".join(allowed)}


# The "Only" modes (database.rating_mode): the US ratings each one shows. No
# other country's count: India's "A" and Britain's "18" are given to R films
# too. TV-MA is 18+ here, so R-Rated Only has no series.
ONLY_MODE_US_RATINGS = {
    "us-r": ("R",),
    "us-r18": ("R", "NC-17", "TV-MA"),
    "us-18": ("NC-17", "TV-MA"),
}


def only_mode_discover_params(kind="movie", mode="us-r18"):
    """TMDb /discover parameters that keep only the US ratings ``mode`` shows."""
    tv = kind in ("tv", "series", "anime")
    ratings = [r for r in ONLY_MODE_US_RATINGS[mode] if r.startswith("TV-") == tv]
    # No series is rated R, so asking for it lists none; no filter lists all.
    return {"certification_country": "US", "certification": "|".join(ratings or ["R"])}


def rating_discover_params(kind="movie"):
    """The /discover rating filter for the content mode in use (Kids Safe
    Mode or one of the "Only" modes), or {} when none is on."""
    if database.is_kids_safe_mode():
        return kids_discover_params(kind)
    if database.is_adults_only_mode():
        return only_mode_discover_params(kind, database.rating_mode())
    return {}


def fetch_tmdb_certification(tmdb_id, media_type="movie", timeout=6.0):
    """Age rating of a title whose TMDb id is known, in one request.

    Returns {"certification", "all_certifications", "adult"}, or None when
    TMDb could not be asked (no key, network failure). An empty certification
    means TMDb answered but lists no rating for the title."""
    api_key = _th.get_tmdb_api_key()
    c_type = "tv" if media_type in ("series", "anime", "tv", "tvshow") else "movie"
    tid = str(tmdb_id or "").strip()
    # TMDb's movie endpoint also takes an IMDb id; its TV one does not.
    if not api_key or not (tid.isdigit() or (c_type == "movie" and re.fullmatch(r"tt\d+", tid))):
        return None
    extra = "content_ratings" if c_type == "tv" else "release_dates"
    url = (f"https://api.themoviedb.org/3/{c_type}/{tmdb_id}?api_key={api_key}"
           f"&append_to_response={extra}")
    try:
        details = _th._get_cached_request(url, max_age_hours=168, timeout=timeout)
    except Exception:
        details = None
    if not isinstance(details, dict) or extra not in details:
        return None
    from .content_filters import ADULT_KEYWORD_REGEX
    certification = extract_tmdb_certification(details, c_type)
    return {
        "certification": certification,
        "certification_country": details.get("certification_country") or "",
        "us_certification": details.get("us_certification") or "",
        "all_certifications": list(details.get("all_certifications") or []),
        "adult": bool(details.get("adult")),
        # The details page judges a title by these as well.
        "genres": [g["name"] for g in details.get("genres") or [] if isinstance(g, dict) and g.get("name")],
        "adult_plot": bool(ADULT_KEYWORD_REGEX.search(str(details.get("overview") or ""))),
    }


def fetch_tmdb_rating_by_imdb(imdb_id, media_type="movie", timeout=6.0):
    """Age rating of a title known by its IMDb id, in as few requests as
    TMDb allows: one for a movie (its details take the IMDb id), two for a
    series (/find, then the ratings alone).

    Returns fetch_tmdb_certification's dict; {"certification": "",
    "not_found": True} when TMDb has no such title; None when TMDb could
    not be asked."""
    tt = str(imdb_id or "").strip().split(":")[0]
    if not re.fullmatch(r"tt\d+", tt):
        return None
    api_key = _th.get_tmdb_api_key()
    if not api_key:
        return None
    kind = "tv" if media_type in ("series", "anime", "tv", "tvshow") else "movie"
    if kind == "movie":
        res = _th.fetch_tmdb_certification(tt, media_type="movie", timeout=timeout)
        if res is not None:
            return res
    find_url = f"https://api.themoviedb.org/3/find/{tt}?api_key={api_key}&external_source=imdb_id"
    try:
        found = _th._get_cached_request(find_url, max_age_hours=168, timeout=timeout)
    except Exception:
        found = None
    if not isinstance(found, dict):
        return None
    order = (("tv_results", "tv"), ("movie_results", "movie"))
    if kind == "movie":
        order = order[::-1]
    for key, k in order:
        results = found.get(key) or []
        if results and isinstance(results[0], dict) and results[0].get("id"):
            return _th.fetch_tmdb_certification(results[0]["id"], media_type=k, timeout=timeout)
    return {"certification": "", "not_found": True}


# Names that tests patch on tmdb_helper (or that tmdb_helper rebinds) are looked up
# there at call time. Imported last: tmdb_helper imports this module first.
from . import tmdb_helper as _th  # noqa: E402
