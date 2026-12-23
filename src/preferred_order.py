# preferred_order.py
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

"""The user's languages and countries, which the filter lists show first."""

from . import database, i18n

# Where a language spoken in many countries has most of its films and series;
# database.LANGUAGE_TO_COUNTRIES has the others.
_COUNTRIES_OF = {
    "en": ("US", "GB"), "zh": ("CN", "TW", "HK"), "cn": ("HK",), "es": ("ES", "MX"), "pt": ("BR", "PT"),
    "fr": ("FR",), "de": ("DE",), "it": ("IT",), "nl": ("NL",), "ar": ("EG", "SA", "AE"), "ur": ("PK",),
}

# A network, country or language list says the same language in two codes.
_ALSO = {"zh": ("cn",), "nb": ("no",), "no": ("nb",)}


def _code(language):
    """The two-letter code of "hi", "hin", "hi-IN" or "Hindi", or ""."""
    from .media_languages import SUBTITLE_LANGUAGE_MAP
    text = str(language or "").strip().lower()
    base = text.replace("_", "-").split("-")[0]
    for name in (text, base):
        code = next((c for c in SUBTITLE_LANGUAGE_MAP.get(name, ()) if len(c) == 2), None) or database.get_language_code(name)
        if code:
            return code
    return base if len(base) == 2 else ""


def languages():
    """Codes of Preferences > Audio languages in the user's order; without
    any, the system's language, then English."""
    from .media_languages import default_audio_languages, get_user_preferred_audio_languages
    codes = []
    for part in (get_user_preferred_audio_languages() or default_audio_languages()).replace(";", ",").split(","):
        code = _code(part)
        for c in (code, *_ALSO.get(code, ())):
            if c and c not in codes:
                codes.append(c)
    return tuple(codes)


def countries():
    """ISO codes: those of the preferred languages in the user's order, then
    the user's region and the system locale's country."""
    from . import tmdb_helper
    from .db_genres_countries import LANGUAGE_TO_COUNTRIES
    found = []
    for code in languages():
        found += _COUNTRIES_OF.get(code) or [database.get_country_iso_code(name) for name in LANGUAGE_TO_COUNTRIES.get(code, ())]
    found += [tmdb_helper.get_user_country_code(), i18n.locale_region()]
    return tuple(dict.fromkeys(c.upper() for c in found if c))


def _first(names, wanted, code_of):
    """``names`` with those of the ``wanted`` codes first, in that order; the
    rest, and a leading "All ...", stay as they were."""
    names = list(names)
    head = names[:1] if names and names[0].casefold().startswith(("all", "any")) else []
    rank = {code: i for i, code in enumerate(wanted)}
    return head + sorted(names[len(head):], key=lambda name: rank.get(code_of(name), len(rank)))


def languages_first(names):
    return _first(names, languages(), _code)


def countries_first(names):
    return _first(names, countries(), database.get_country_iso_code)
