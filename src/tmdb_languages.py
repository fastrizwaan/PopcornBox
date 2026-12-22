# tmdb_languages.py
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

"""The languages TMDb can list titles in, and the two the built-in catalogs use: PopcornBox Catalog's (primary) and the second catalog's (secondary)."""

from . import database, i18n

SETTING_PRIMARY = "tmdb_primary_language"
SETTING_SECONDARY = "tmdb_secondary_language"

# Titles in every language.
ALL_LANGUAGES = "all"
ALL_LANGUAGES_NAME = "All Languages"

DEFAULT_SECONDARY = "hi"

SECONDARY_ADDON_ID = "popcornbox.hindi"
# Set once enable_secondary_for_primary() has had its one go.
_SETTING_SECONDARY_OFFERED = "tmdb_secondary_offered"

# TMDb's /configuration/languages without "No Language", by name.
TMDB_LANGUAGES = {
    "ab": "Abkhazian",
    "aa": "Afar",
    "af": "Afrikaans",
    "ak": "Akan",
    "sq": "Albanian",
    "am": "Amharic",
    "ar": "Arabic",
    "an": "Aragonese",
    "hy": "Armenian",
    "as": "Assamese",
    "av": "Avaric",
    "ae": "Avestan",
    "ay": "Aymara",
    "az": "Azerbaijani",
    "bm": "Bambara",
    "ba": "Bashkir",
    "eu": "Basque",
    "be": "Belarusian",
    "bn": "Bengali",
    "bi": "Bislama",
    "bs": "Bosnian",
    "br": "Breton",
    "bg": "Bulgarian",
    "my": "Burmese",
    "cn": "Cantonese",
    "ca": "Catalan",
    "ch": "Chamorro",
    "ce": "Chechen",
    "ny": "Chichewa",
    "zh": "Chinese",
    "cu": "Church Slavic",
    "cv": "Chuvash",
    "kw": "Cornish",
    "co": "Corsican",
    "cr": "Cree",
    "hr": "Croatian",
    "cs": "Czech",
    "da": "Danish",
    "dv": "Divehi",
    "nl": "Dutch",
    "dz": "Dzongkha",
    "en": "English",
    "eo": "Esperanto",
    "et": "Estonian",
    "ee": "Ewe",
    "fo": "Faroese",
    "fj": "Fijian",
    "fi": "Finnish",
    "fr": "French",
    "ff": "Fulah",
    "gl": "Galician",
    "lg": "Ganda",
    "ka": "Georgian",
    "de": "German",
    "el": "Greek",
    "gn": "Guarani",
    "gu": "Gujarati",
    "ht": "Haitian",
    "ha": "Hausa",
    "he": "Hebrew",
    "hz": "Herero",
    "hi": "Hindi",
    "ho": "Hiri Motu",
    "hu": "Hungarian",
    "is": "Icelandic",
    "io": "Ido",
    "ig": "Igbo",
    "id": "Indonesian",
    "ia": "Interlingua",
    "ie": "Interlingue",
    "iu": "Inuktitut",
    "ik": "Inupiaq",
    "ga": "Irish",
    "it": "Italian",
    "ja": "Japanese",
    "jv": "Javanese",
    "kl": "Kalaallisut",
    "kn": "Kannada",
    "kr": "Kanuri",
    "ks": "Kashmiri",
    "kk": "Kazakh",
    "km": "Khmer",
    "ki": "Kikuyu",
    "rw": "Kinyarwanda",
    "kv": "Komi",
    "kg": "Kongo",
    "ko": "Korean",
    "kj": "Kuanyama",
    "ku": "Kurdish",
    "ky": "Kyrgyz",
    "lo": "Lao",
    "la": "Latin",
    "lv": "Latvian",
    "li": "Limburgan",
    "ln": "Lingala",
    "lt": "Lithuanian",
    "lu": "Luba-Katanga",
    "lb": "Luxembourgish",
    "mk": "Macedonian",
    "mg": "Malagasy",
    "ms": "Malay",
    "ml": "Malayalam",
    "mt": "Maltese",
    "gv": "Manx",
    "mi": "Maori",
    "mr": "Marathi",
    "mh": "Marshallese",
    "mo": "Moldovan",
    "mn": "Mongolian",
    "na": "Nauru",
    "nv": "Navajo",
    "ng": "Ndonga",
    "ne": "Nepali",
    "nd": "North Ndebele",
    "se": "Northern Sami",
    "no": "Norwegian",
    "nb": "Norwegian Bokmål",
    "nn": "Norwegian Nynorsk",
    "oc": "Occitan",
    "oj": "Ojibwa",
    "or": "Oriya",
    "om": "Oromo",
    "os": "Ossetian",
    "pi": "Pali",
    "ps": "Pashto",
    "fa": "Persian",
    "pl": "Polish",
    "pt": "Portuguese",
    "pa": "Punjabi",
    "qu": "Quechua",
    "ro": "Romanian",
    "rm": "Romansh",
    "rn": "Rundi",
    "ru": "Russian",
    "sm": "Samoan",
    "sg": "Sango",
    "sa": "Sanskrit",
    "sc": "Sardinian",
    "gd": "Scottish Gaelic",
    "sr": "Serbian",
    "sh": "Serbo-Croatian",
    "sn": "Shona",
    "ii": "Sichuan Yi",
    "sd": "Sindhi",
    "si": "Sinhala",
    "sk": "Slovak",
    "sl": "Slovenian",
    "so": "Somali",
    "nr": "South Ndebele",
    "st": "Southern Sotho",
    "es": "Spanish",
    "su": "Sundanese",
    "sw": "Swahili",
    "ss": "Swati",
    "sv": "Swedish",
    "tl": "Tagalog",
    "ty": "Tahitian",
    "tg": "Tajik",
    "ta": "Tamil",
    "tt": "Tatar",
    "te": "Telugu",
    "th": "Thai",
    "bo": "Tibetan",
    "ti": "Tigrinya",
    "to": "Tonga",
    "ts": "Tsonga",
    "tn": "Tswana",
    "tr": "Turkish",
    "tk": "Turkmen",
    "tw": "Twi",
    "ug": "Uighur",
    "uk": "Ukrainian",
    "ur": "Urdu",
    "uz": "Uzbek",
    "ve": "Venda",
    "vi": "Vietnamese",
    "vo": "Volapük",
    "wa": "Walloon",
    "cy": "Welsh",
    "fy": "Western Frisian",
    "wo": "Wolof",
    "xh": "Xhosa",
    "yi": "Yiddish",
    "yo": "Yoruba",
    "za": "Zhuang",
    "zu": "Zulu",
}


def primary_language():
    """The primary language's code, or "" for all languages.

    Until the user picks one it follows the locale: German titles for a German
    system, all languages for an English one."""
    code = database.get_setting(SETTING_PRIMARY)
    if code is None:
        code = i18n.locale_language()
        return "" if code == "en" else code
    return code if code in TMDB_LANGUAGES else ""


def secondary_language():
    """The secondary language's code, or "" for all languages."""
    code = database.get_setting(SETTING_SECONDARY, DEFAULT_SECONDARY)
    if code == ALL_LANGUAGES:
        return ""
    return code if code in TMDB_LANGUAGES else DEFAULT_SECONDARY


def secondary_language_name():
    return TMDB_LANGUAGES.get(secondary_language(), ALL_LANGUAGES_NAME)


def secondary_addon_name():
    """The secondary catalog's name to show: "PopcornBox Hindi", after the
    language the user picked. The saved addon keeps a name without one."""
    return f"PopcornBox {i18n.language_name(secondary_language_name())}"


def enable_secondary_for_primary():
    """Turn the secondary catalog on, in all languages, the first time the
    primary language is not English: Home then keeps a row of everything else.

    Only once, so a user who turns it off keeps it off. A language or an
    enabled secondary catalog the user already has is left alone. Returns
    whether the catalog was turned on."""
    if primary_language() in ("", "en") or database.get_setting(_SETTING_SECONDARY_OFFERED, False):
        return False
    addon = next((a for a in database.get_addons() if a.get("id") == SECONDARY_ADDON_ID), None)
    if addon is None:
        return False
    settings = {_SETTING_SECONDARY_OFFERED: True}
    enable = not addon.get("enabled", True)
    if enable and database.get_setting(SETTING_SECONDARY) is None:
        settings[SETTING_SECONDARY] = ALL_LANGUAGES
    database.set_settings_batch(settings)
    if enable:
        database.set_addon_enabled(SECONDARY_ADDON_ID, True, manifest_url=addon.get("manifest_url"))
    return enable


def disable_redundant_secondary():
    """Turn an all-languages secondary catalog off on an English system, where
    the primary one lists every language already: it was turned on while the
    app ran in another language.

    Next to an English-only primary it is no repeat, so there it goes only if
    enable_secondary_for_primary() turned it on. That gets its go again, for
    when the language changes back. Returns whether the catalog was turned off."""
    primary = primary_language()
    if i18n.locale_language() not in ("", "en") or primary not in ("", "en") or secondary_language():
        return False
    if primary == "en" and not database.get_setting(_SETTING_SECONDARY_OFFERED, False):
        return False
    addon = next((a for a in database.get_addons() if a.get("id") == SECONDARY_ADDON_ID), None)
    if addon is None or not addon.get("enabled", True):
        return False
    # Back to the default language, so turning it on by hand shows something new.
    database.set_settings_batch({_SETTING_SECONDARY_OFFERED: False, SETTING_SECONDARY: None})
    database.set_addon_enabled(SECONDARY_ADDON_ID, False, manifest_url=addon.get("manifest_url"))
    return True


def apply_locale_defaults():
    """At startup: a non-English locale's streaming region, and the secondary
    catalog next to its language; an English one needs no second list of
    everything."""
    region = i18n.locale_region()
    if region and i18n.locale_language() not in ("", "en") and database.get_setting("tmdb_watch_region") is None:
        database.set_setting("tmdb_watch_region", region)
    if not disable_redundant_secondary():
        enable_secondary_for_primary()
