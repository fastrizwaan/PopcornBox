# i18n.py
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

"""The user's locale, and the translated form of names the app keeps in English.

Filter options, genres, languages, countries and catalog names double as
identifiers: they are compared, stored and sent to addons and TMDb. They stay
English there, and only what is drawn on screen goes through display()."""

import functools
import os
import re
from gettext import dgettext, gettext as _


def N_(text):
    """Mark a string for translation without translating it here."""
    return text


# TMDb's code where the locale's differs. TMDb files Norwegian titles under
# "no" and Cantonese ones under "cn".
_LOCALE_TO_TMDB = {
    "nb": "no", "nn": "no", "yue": "cn", "fil": "tl", "iw": "he", "in": "id", "ji": "yi",
}


def _message_locale():
    """The locale messages are shown in (LANGUAGE, LC_ALL, LC_MESSAGES, LANG),
    e.g. "pt_BR", or "" for C/POSIX."""
    try:
        from gi.repository import GLib
        names = GLib.get_language_names()
    except ImportError:  # no GTK (the headless engine)
        names = [n for key in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")
                 for n in os.environ.get(key, "").split(":") if n]
    name = re.split(r"[.@]", names[0])[0] if names else ""
    return "" if name in ("C", "POSIX") else name


def locale_language():
    """The locale's language as a TMDb language code, "" if it has none."""
    language, _sep, region = _message_locale().partition("_")
    language = language.lower()
    if language == "zh" and region.upper() in ("HK", "MO"):
        return "cn"
    language = _LOCALE_TO_TMDB.get(language, language)
    from .tmdb_languages import TMDB_LANGUAGES
    return language if language in TMDB_LANGUAGES else ""


def locale_iso_language():
    """The locale's ISO 639 language code ("ru" for ru_RU.UTF-8), "" for
    C/POSIX."""
    language = _message_locale().partition("_")[0].lower()
    return language if re.fullmatch(r"[a-z]{2,3}", language) else ""


def locale_region():
    """The locale's two-letter country code, "" if it names none."""
    region = _message_locale().partition("_")[2].upper()
    return region if re.fullmatch(r"[A-Z]{2}", region) else ""


# English names display() translates from the app's own catalog.
_VOCABULARY = (
    # Filters
    N_("Type"), N_("Catalog"), N_("Catalogs"), N_("Section"), N_("Sort by"), N_("Genre"), N_("Year"),
    N_("Language"), N_("Country"), N_("Network"), N_("All"), N_("All Types"),
    N_("All Genres"), N_("All Years"), N_("All Languages"), N_("All Countries"),
    N_("All Networks"), N_("All Catalogs"), N_("All Providers"), N_("No Catalogs Found"),
    # Kinds
    N_("Movie"), N_("Movies"), N_("Series"), N_("Anime"), N_("Movies+Series"),
    N_("TV Channels"), N_("Radio / Music"), N_("Live Streams"),
    # Sections
    N_("Popular"), N_("Trending"), N_("New on streaming"), N_("Top Rated"),
    N_("Featured"), N_("Recent"), N_("New"), N_("Cached"), N_("Cached Results"),
    N_("Popular Movies"), N_("Popular Series"), N_("Popular Anime"), N_("Popular Content"),
    N_("Featured Movies"), N_("Featured Series"), N_("Featured Anime"),
    N_("Recent Movies"), N_("Recent Series"), N_("New Anime"),
    N_("Trending Movies"), N_("Trending Series"), N_("Trending Anime"),
    # Built-in addons
    N_("Movie and series catalogs powered by TMDB."),
    N_("Movie and series catalogs in your second language, powered by TMDB."),
    N_("Subtitles for movies and series from OpenSubtitles."),
    N_("Provides movies and series catalogs from IMDb."),
    N_("Official Addons"), N_("Installed"),
    # Stand-ins in place of missing details
    N_("No synopsis available."), N_("Synopsis temporarily unavailable."),
    # iso-codes only has "Modern Greek"
    N_("Greek"),
    # Resolutions
    N_("More"),
    # Stream status (player.py, libtorrent_stream.py)
    N_("Fetching metadata..."), N_("Preparing selected file..."), N_("Downloading"),
    N_("Downloading Metadata"), N_("Checking Files"), N_("Checking Resume Data"),
    N_("Finished"), N_("Seeding"), N_("Torrent stopped"),
    N_("Initializing torrent engine..."), N_("Launching media player..."),
    N_("Engine died. Retrying..."), N_("Playing!"), N_("Verifying / Buffering..."),
    N_("Buffering..."), N_("Connecting..."),
    N_("Resuming stream..."), N_("Loading trailer in player..."), N_("Trailer unavailable"),
    # Genres
    N_("Action"), N_("Action & Adventure"), N_("Adventure"), N_("Animation"),
    N_("Biography"), N_("Cars"), N_("Comedy"), N_("Crime"), N_("Dementia"), N_("Demons"),
    N_("Documentary"), N_("Drama"), N_("Family"), N_("Fantasy"), N_("Game"),
    N_("Game-Show"), N_("Harem"), N_("Historical"), N_("History"), N_("Horror"), N_("Kids"),
    N_("Magic"), N_("Martial Arts"), N_("Mecha"), N_("Military"), N_("Music"),
    N_("Mystery"), N_("News"), N_("Parody"), N_("Police"), N_("Psychological"),
    N_("Reality"), N_("Reality-TV"), N_("Romance"), N_("Samurai"), N_("School"), N_("Sci-Fi"),
    N_("Sci-Fi & Fantasy"), N_("Science Fiction"), N_("Slice of Life"), N_("Soap"),
    N_("Space"), N_("Sport"), N_("Sports"), N_("Super Power"), N_("Supernatural"), N_("Talk"),
    N_("Talk-Show"), N_("Thriller"), N_("TV Movie"), N_("Vampire"), N_("War"),
    N_("War & Politics"), N_("Western"),
)
_VOCABULARY_BY_FOLDED = {text.casefold(): text for text in _VOCABULARY}

# The kinds catalog titles carry in parentheses or after a dash.
_KIND_SUFFIX = re.compile(r"^(.+) \((Movies?|Series|Anime)\)$")
_YEAR_SUFFIX = re.compile(r"^(.+)( \(\d{4}\))$")
_SEPARATOR = re.compile(r"( - | · | — )")
_IN_PLACE = re.compile(r"^(Popular|Recent|Top Rated) in (.+)$")
_LANGUAGE_SECTION = re.compile(r"^(.+) (Popular|Trending|New on streaming|Top Rated)$")

# iso-codes' names where they differ from the app's (None: it has no entry).
_ISO_LANGUAGE_NAMES = {
    "Cantonese": "Yue Chinese", "Kyrgyz": "Kirghiz",
    "Interlingua": "Interlingua (International Auxiliary Language Association)",
    "Malay": "Malay (macrolanguage)", "Nepali": "Nepali (macrolanguage)",
    "Occitan": "Occitan (post 1500)", "Oriya": "Oriya (macrolanguage)",
    "Pashto": "Pushto", "Punjabi": "Panjabi", "Swahili": "Swahili (macrolanguage)",
    "Tonga": "Tonga (Tonga Islands)",
}
_ISO_COUNTRY_NAMES = {
    "Russia": "Russian Federation", "Turkey": "Türkiye", "Czech Republic": "Czechia",
}


def _iso_name(domain, iso_name, english):
    """iso-codes' translation, or the app's English name if it has none."""
    translated = dgettext(domain, iso_name)
    if not translated or translated == iso_name:
        return english
    # "中文; 汉语; 华语", "Okzitanisch (nach 1500)", "allemand": as a menu entry.
    translated = re.split(r"[;；]", translated)[0].strip()
    translated = re.sub(r"\s*[(（][^)）]*[)）]\s*$", "", translated) or translated
    return translated[0].upper() + translated[1:]


def language_name(english):
    """The translated name of a language the app knows by its English name."""
    if english in _VOCABULARY:
        return _(english)
    return _iso_name("iso_639-3", _ISO_LANGUAGE_NAMES.get(english, english), english)


def country_name(english):
    return _iso_name("iso_3166-1", _ISO_COUNTRY_NAMES.get(english, english), english)


def _translate_name(text):
    """One English name translated, or None when it is not one the app knows."""
    known = _VOCABULARY_BY_FOLDED.get(text.casefold())
    if known:
        translated = _(known)
        return text if translated == known else translated
    from .tmdb_languages import TMDB_LANGUAGES
    if text in TMDB_LANGUAGES.values():
        return language_name(text)
    from .db_genres_countries import COUNTRY_ISO_CODES
    if text.lower() in COUNTRY_ISO_CODES and len(text) > 2:
        return country_name(text)
    return None


def known_name(text):
    """``text`` translated if the whole of it is a name the app knows; for
    values that may as well be free text (a genre, a synopsis)."""
    if not text or not isinstance(text, str):
        return text
    translated = _translate_name(text)
    return text if translated is None else translated


def genre_names(genres):
    """Genres as shown, in the order given."""
    return [known_name(str(genre)) for genre in genres]


_NUMBERED_EPISODE = re.compile(r"^(Episode|Video) (\d+)$")


def episode_title(text):
    """An episode's title as shown: only TMDb's and addons' stand-in for a
    missing one ("Episode 5") is translated."""
    match = _NUMBERED_EPISODE.match(text) if isinstance(text, str) else None
    if not match:
        return text
    template = _("Episode {n}") if match[1] == "Episode" else _("Video {n}")
    return template.format(n=match[2])


_STATUS_ERROR = re.compile(r"^Error: (.+)$", re.S)
_STATUS_ATTEMPT = re.compile(r"^Initializing stream engine \(Attempt (\d+)\)\.\.\.$")
_STATUS_TIMEOUT = re.compile(r"^(Buffering|Metadata) timeout \((.+)s\)$")


def stream_status(text):
    """A stream engine's status line as shown. The engines and the code
    reading them ("Error", "checking") use the English one."""
    if not text or not isinstance(text, str):
        return text
    match = _STATUS_ERROR.match(text)
    if match:
        timeout = _STATUS_TIMEOUT.match(match[1])
        if timeout and timeout[1] == "Buffering":
            return _("Error: Buffering timeout ({seconds}s)").format(seconds=timeout[2])
        if timeout:
            return _("Error: Metadata timeout ({seconds}s)").format(seconds=timeout[2])
        return _("Error: {error}").format(error=match[1])
    match = _STATUS_ATTEMPT.match(text)
    if match:
        return _("Initializing stream engine (Attempt {n})...").format(n=match[1])
    return known_name(text)


@functools.lru_cache(maxsize=2048)
def display(text):
    """What to show for an English filter option or catalog title.

    Titles are put together from known names ("Popular - Movies", "Hindi
    Trending", "Recent in Japan"); each is translated and anything else, such
    as an addon's own catalog name, is left as it is."""
    if not text or not isinstance(text, str):
        return text
    known = _translate_name(text)
    if known is not None:
        return known
    parts = _SEPARATOR.split(text)
    if len(parts) > 1:
        return "".join(part if i % 2 else display(part) for i, part in enumerate(parts))
    match = _YEAR_SUFFIX.match(text)
    if match:
        return display(match[1]) + match[2]
    match = _KIND_SUFFIX.match(text)
    if match:
        return f"{display(match[1])} ({display(match[2])})"
    match = _IN_PLACE.match(text)
    if match:
        place = _translate_name(match[2])
        if place is not None:
            # Translators: a catalog title, e.g. "Popular in Japan" or "Recent in Korean"
            return _("{section} in {place}").format(section=display(match[1]), place=place)
    match = _LANGUAGE_SECTION.match(text)
    if match:
        if match[1] == "All Languages":
            # Translators: a catalog title, e.g. "Trending (All Languages)"
            return _("{section} (All Languages)").format(section=display(match[2]))
        from .tmdb_languages import TMDB_LANGUAGES
        if match[1] in TMDB_LANGUAGES.values():
            # Translators: a catalog title, e.g. "Hindi Trending"
            return _("{language} {section}").format(
                language=language_name(match[1]), section=display(match[2]))
    return text


def display_expression():
    """A dropdown expression over a Gtk.StringList of English names: shows the
    translated name and lets the dropdown's search find it."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    return Gtk.ClosureExpression.new(str, lambda item: display(item.get_string()) if item else "", None)
