# tmdb_networks.py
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
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The names in Discover's Network filter, and what each stands for on TMDb.

tmdb_networks.tsv lists every TMDb TV network with a show that makes a card
(released, with a poster): name, country code, network ids ("1|2" where TMDb
lists one twice) and how many such shows it has in all, under Hide 18+ (which
hides unrated ones), in Kids mode and rated TV-MA. The POPULAR ones come first,
without ids, and with their films as well: in all, under Hide 18+, in Kids mode
by US, Indian and British ratings, then for R-Rated Only, R-Rated & 18+ Only and
18+ Only. TMDb has no request for that list; it is made from its daily id
export, a /discover request per network and mode, and the ratings of the shows
on each one's first page. The last column has the languages of a quarter or
more of the titles there."""

import collections
import functools
import os

# Shown first when they have enough to show. Several are more than a network
# (tmdb_discover knows their companies and Indian streaming catalogs).
POPULAR = tuple(sorted((
    "Netflix", "Amazon Prime", "Amazon Prime Video", "Amazon MX Player", "MX Player",
    "HBO", "Apple TV+", "Disney+", "JioHotstar", "ZEE5", "SonyLIV",
    "Sun NXT", "aha", "hoichoi", "Lionsgate Play", "Eros Now",
    "ManoramaMAX", "Chaupal", "Hungama Play", "Hulu", "Paramount+",
    "Peacock", "BBC", "Showtime", "Starz",
), key=str.casefold))

# TMDb's names for networks that POPULAR lists under another one.
_SAME_AS_POPULAR = frozenset(("prime video", "apple tv"))

# Names Discover reads as "no network chosen".
_RESERVED = frozenset(("network", "all", "all networks"))

# Countries the app's own country list has no name for.
_COUNTRIES = {
    "AE": "UAE", "AF": "Afghanistan", "AL": "Albania", "AM": "Armenia", "AO": "Angola", "AT": "Austria",
    "AZ": "Azerbaijan", "BA": "Bosnia", "BD": "Bangladesh", "BG": "Bulgaria", "BH": "Bahrain", "BO": "Bolivia",
    "BY": "Belarus", "CR": "Costa Rica", "CU": "Cuba", "CY": "Cyprus", "CZ": "Czechia", "DO": "Dominican Republic",
    "DZ": "Algeria", "EC": "Ecuador", "EE": "Estonia", "GE": "Georgia", "GH": "Ghana", "GR": "Greece",
    "GT": "Guatemala", "HR": "Croatia", "HU": "Hungary", "IL": "Israel", "IQ": "Iraq", "IR": "Iran",
    "IS": "Iceland", "JM": "Jamaica", "JO": "Jordan", "KE": "Kenya", "KH": "Cambodia", "KW": "Kuwait",
    "KZ": "Kazakhstan", "LA": "Laos", "LB": "Lebanon", "LK": "Sri Lanka", "LT": "Lithuania", "LU": "Luxembourg",
    "LV": "Latvia", "LY": "Libya", "MA": "Morocco", "MD": "Moldova", "ME": "Montenegro", "MK": "North Macedonia",
    "MM": "Myanmar", "MN": "Mongolia", "MO": "Macau", "MT": "Malta", "MV": "Maldives", "MY": "Malaysia",
    "NA": "Namibia", "NG": "Nigeria", "NP": "Nepal", "OM": "Oman", "PA": "Panama", "PE": "Peru", "PR": "Puerto Rico",
    "PS": "Palestine", "PT": "Portugal", "PY": "Paraguay", "QA": "Qatar", "RO": "Romania", "RS": "Serbia",
    "SA": "Saudi Arabia", "SI": "Slovenia", "SK": "Slovakia", "SU": "Soviet Union", "SV": "El Salvador",
    "SY": "Syria", "TN": "Tunisia", "UA": "Ukraine", "UG": "Uganda", "UY": "Uruguay", "UZ": "Uzbekistan", "VE": "Venezuela",
    "VN": "Vietnam", "XK": "Kosovo", "YE": "Yemen",
}

# A popular service with fewer titles than this is not put first.
_ENOUGH = 10

Network = collections.namedtuple("Network", "label name country ids shows films languages")


@functools.lru_cache(maxsize=1)
def _networks():
    """{folded label: Network} of the popular ones and all others."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmdb_networks.tsv")
    try:
        with open(path, encoding="utf-8") as f:
            rows = [line.rstrip("\n").split("\t") for line in f if line.count("\t") == 5]
    except OSError as e:
        print(f"Error reading the TMDb network list: {e}")
        return {}
    popular = {name.casefold() for name in POPULAR}
    shared = collections.Counter(row[0].casefold() for row in rows if row[2])
    # Networks named like a popular one ("HBO" of Canada) are listed with their
    # country; the popular one itself, known by its id, is not listed again.
    taken = _popular_ids()
    found = {}
    for name, iso, ids, shows, films, languages in rows:
        folded = name.casefold()
        shows, films = (tuple(map(int, column.split())) for column in (shows, films))
        if not ids:
            found[folded] = Network(name, name, iso, ids, shows, films, languages.split())
            continue
        if folded in _SAME_AS_POPULAR or (folded in popular and (shared[folded] == 1 or taken & set(ids.split("|")))):
            continue
        label = name
        if shared[folded] > 1 or folded in popular or folded in _RESERVED:
            label = f"{name} ({_country(iso)})"
        found.setdefault(label.casefold(), Network(label, name, iso, ids, shows, films, languages.split()))
    return found


def _country(iso):
    from . import database
    return _COUNTRIES.get(iso) or database.normalize_country_name(iso) or "International"


def _popular_ids():
    from .tmdb_discover import _NETWORK_TMDB_IDS
    return {str(i) for i in _NETWORK_TMDB_IDS.values()}


def find(label):
    """The listed Network called ``label``, or None (for popular ones too:
    tmdb_discover knows what they stand for)."""
    network = _networks().get(str(label or "").strip().casefold())
    return network if network and network.ids else None


class _Names(list):
    """The entries made here, told from an addon's own list by their type."""


# The columns of a network's shows and films (see above) for each filter in
# use; no series is rated R. Kids mode's films go by the country's ratings.
_SHOWS_COLUMN = {"": 0, "hide-18": 1, "kids": 2, "us-r18": 3, "us-18": 3}
_FILMS_COLUMN = {"": 0, "hide-18": 1, "kids": 2, "kids-IN": 3, "kids-GB": 4, "us-r": 5, "us-r18": 6, "us-18": 7}


def _cards(network, media_type, mode, kids_country=""):
    """About how many cards the filter shows for ``network`` with the content
    filter ``mode``. Films are counted for the popular ones only."""
    count = 0
    if media_type != "movie" and mode in _SHOWS_COLUMN:
        count += network.shows[_SHOWS_COLUMN[mode]]
    if media_type in ("all", "movie") and network.films:
        count += network.films[_FILMS_COLUMN.get(f"{mode}-{kids_country}", _FILMS_COLUMN[mode])]
    return count


@functools.lru_cache(maxsize=16)
def _options(media_type, mode, kids_country, languages):
    clean_only = mode in ("hide-18", "kids")
    entries = []
    for network in _networks().values():
        cards = _cards(network, media_type, mode, kids_country)
        if not cards:
            continue
        is_popular = network.name in POPULAR and not network.ids
        if clean_only and not is_popular:
            from .content_filters import ADULT_KEYWORD_REGEX, RESTRICTED_TITLE_REGEX
            if ADULT_KEYWORD_REGEX.search(network.label) or RESTRICTED_TITLE_REGEX.search(network.label):
                continue
        # By the first of the user's languages it has, in the user's order.
        rank = next((i for i, code in enumerate(languages) if code in network.languages), len(languages))
        # A popular one with next to nothing waits its turn like the others.
        pinned = is_popular and cards >= _ENOUGH
        entries.append((rank == len(languages), not pinned, rank, -cards, network.label.casefold(), network.label))
    return _Names(["Network"] + [entry[-1] for entry in sorted(entries)])


def dropdown_options(media_type="all"):
    """The Network filter's entries for the content filter in use: those with
    titles in the user's languages, then the rest. In each part the popular
    services come first; the user's first language goes before the second and
    so on, and then more titles before fewer. Ones without a card
    to show are left out. The same list object each time, for the same answer.
    Films have no network on TMDb, so the film filter has the popular ones."""
    from . import database, preferred_order, tmdb_ratings
    kind = str(media_type or "all").lower()
    if kind != "movie":
        kind = "all" if kind in ("all", "discover", "movie_series") else "series"
    mode = database.rating_mode() or ("hide-18" if database.is_adult_content_hidden() else "")
    return _options(kind, mode,
                    tmdb_ratings.kids_rating_country("movie") if mode == "kids" else "",
                    preferred_order.languages())


def is_own_list(options):
    """Whether ``options`` came from dropdown_options, not from an addon."""
    return isinstance(options, _Names)


def matches(network, entries):
    """Whether a title's saved ``entries`` ({"id", "name"} or names) include ``network``."""
    ids = set(network.ids.split("|"))
    for entry in entries or []:
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        name = entry.get("name") if isinstance(entry, dict) else entry
        if entry_id:
            if ids & set(str(entry_id).split("|")):
                return True
        elif str(name or "").strip().casefold() == network.name.casefold():
            return True
    return False
