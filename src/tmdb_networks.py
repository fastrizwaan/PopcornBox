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

tmdb_networks.tsv lists every TMDb TV network that has at least one show:
name, country code and network ids ("1|2" where TMDb lists one twice). TMDb
has no request for that list; it is made from its daily id export."""

import collections
import functools
import os
import re

# Shown first. Several are more than a network (tmdb_discover knows their
# companies and Indian streaming catalogs).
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

Network = collections.namedtuple("Network", "label name country ids")


@functools.lru_cache(maxsize=1)
def _networks():
    """{folded label: Network} of the listed networks POPULAR does not have."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmdb_networks.tsv")
    try:
        with open(path, encoding="utf-8") as f:
            rows = [line.rstrip("\n").split("\t") for line in f if line.count("\t") == 2]
    except OSError as e:
        print(f"Error reading the TMDb network list: {e}")
        return {}
    popular = {name.casefold() for name in POPULAR}
    shared = collections.Counter(name.casefold() for name, _iso, _ids in rows)
    # Networks named like a popular one ("HBO" of Canada) are listed with their
    # country; the popular one itself, known by its id, is not listed again.
    taken = _popular_ids()
    found = {}
    for name, iso, ids in rows:
        folded = name.casefold()
        if folded in _SAME_AS_POPULAR or (folded in popular and (shared[folded] == 1 or taken & set(ids.split("|")))):
            continue
        label = name
        if shared[folded] > 1 or folded in popular or folded in _RESERVED:
            label = f"{name} ({_country(iso)})"
        found.setdefault(label.casefold(), Network(label, name, iso, ids))
    return found


def _country(iso):
    from . import database
    return _COUNTRIES.get(iso) or database.normalize_country_name(iso) or "International"


def _popular_ids():
    from .tmdb_discover import _NETWORK_TMDB_IDS
    return {str(i) for i in _NETWORK_TMDB_IDS.values()}


def find(label):
    """The listed Network called ``label``, or None (popular ones included)."""
    return _networks().get(str(label or "").strip().casefold())


@functools.lru_cache(maxsize=4)
def _options(everything, clean_only):
    names = list(POPULAR)
    if everything:
        rest = (n.label for n in _networks().values())
        if clean_only:
            from .content_filters import ADULT_KEYWORD_REGEX, RESTRICTED_TITLE_REGEX
            rest = (n for n in rest if not (ADULT_KEYWORD_REGEX.search(n) or RESTRICTED_TITLE_REGEX.search(n)))
        # Names that open with a letter or digit first.
        names += sorted(rest, key=lambda n: (not re.match(r"\w", n), n.casefold()))
    return ["Network"] + names


def dropdown_options(media_type="all"):
    """The Network filter's entries: the popular services, then every other
    network by name. The same list object each time, for the same answer.
    Films have no network on TMDb, so the film filter has the popular ones."""
    from . import database
    clean_only = database.is_adult_content_hidden() and not database.is_adults_only_mode()
    return _options(media_type != "movie", clean_only)


def is_own_list(options):
    """Whether ``options`` came from dropdown_options, not from an addon."""
    return bool(options) and tuple(options[1:len(POPULAR) + 1]) == POPULAR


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
