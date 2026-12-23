# db_genres_countries.py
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

"""Genres, languages and countries: the genre and language tables, country names, ISO codes and languages, and normalizing them."""



TMDB_MOVIE_GENRES = [
    "Action", "Adventure", "Animation", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Fantasy", "History",
    "Horror", "Music", "Mystery", "Romance", "Science Fiction",
    "TV Movie", "Thriller", "War", "Western"
]


TMDB_SERIES_GENRES = [
    "Action & Adventure", "Animation", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Kids", "Mystery",
    "News", "Reality", "Sci-Fi & Fantasy", "Soap", "Talk",
    "War & Politics", "Western"
]


DEFAULT_MOVIE_GENRES = TMDB_MOVIE_GENRES


DEFAULT_SERIES_GENRES = TMDB_SERIES_GENRES


IMDB_MOVIE_GENRES = TMDB_MOVIE_GENRES


IMDB_SERIES_GENRES = TMDB_SERIES_GENRES


DEFAULT_ANIME_GENRES = [
    "Action", "Adventure", "Cars", "Comedy", "Dementia", "Demons", "Drama",
    "Fantasy", "Game", "Harem", "Historical", "Horror", "Josei", "Kids",
    "Magic", "Martial Arts", "Mecha", "Military", "Music", "Mystery",
    "Parody", "Police", "Psychological", "Romance", "Samurai", "School",
    "Sci-Fi", "Seinen", "Shoujo", "Shounen", "Slice of Life", "Space",
    "Sports", "Super Power", "Supernatural", "Thriller", "Vampire"
]


IMDB_ALL_GENRES = sorted(
    list(set(TMDB_MOVIE_GENRES) | set(TMDB_SERIES_GENRES)),
    key=lambda s: s.lower()
)


GENRE_ALIASES = {
    "science fiction": "Science Fiction",
    "sci fi": "Science Fiction",
    "sci-fi": "Science Fiction",
    "scifi": "Science Fiction",
    "talk show": "Talk",
    "talk-show": "Talk",
    "talk": "Talk",
    "game show": "Game-Show",
    "game-show": "Game-Show",
    "reality tv": "Reality",
    "reality-tv": "Reality",
    "reality": "Reality",
    "film noir": "Film-Noir",
    "film-noir": "Film-Noir",
    "action and adventure": "Action & Adventure",
    "action & adventure": "Action & Adventure",
    "sci-fi and fantasy": "Sci-Fi & Fantasy",
    "sci-fi & fantasy": "Sci-Fi & Fantasy",
    "war and politics": "War & Politics",
    "war & politics": "War & Politics",
    "tv movie": "TV Movie",
    "tv-movie": "TV Movie",
    "musical": "Music",
}


POPULAR_LANGUAGE_GENRES = [
    "Hindi", "Tamil", "Telugu", "Malayalam", "Kannada", "Bengali", "Punjabi",
    "Marathi", "Gujarati", "Urdu",
    "Korean", "Japanese", "Chinese",
    "Spanish", "French", "German", "Italian", "Portuguese", "Russian",
    "Arabic", "Turkish", "Persian"
]


ALL_LANGUAGE_GENRES = [
    "Arabic", "Bengali", "Chinese", "Czech", "Danish", "Dutch", "English",
    "Finnish", "French", "German", "Greek", "Gujarati", "Hebrew", "Hindi",
    "Hungarian", "Indonesian", "Italian", "Japanese", "Kannada", "Korean",
    "Malayalam", "Marathi", "Norwegian", "Persian", "Polish", "Portuguese",
    "Punjabi", "Romanian", "Russian", "Spanish", "Swedish", "Tamil",
    "Telugu", "Thai", "Turkish", "Ukrainian", "Urdu", "Vietnamese"
]


LANGUAGE_CODE_MAP = {
    "hi": "Hindi", "hin": "Hindi",
    "ta": "Tamil", "tam": "Tamil",
    "te": "Telugu", "tel": "Telugu",
    "ml": "Malayalam", "mal": "Malayalam",
    "kn": "Kannada", "kan": "Kannada",
    "bn": "Bengali", "ben": "Bengali",
    "pa": "Punjabi", "pan": "Punjabi",
    "mr": "Marathi", "mar": "Marathi",
    "gu": "Gujarati", "guj": "Gujarati",
    "ur": "Urdu", "urd": "Urdu",
    "ko": "Korean", "kor": "Korean",
    "ja": "Japanese", "jpn": "Japanese",
    "zh": "Chinese", "zho": "Chinese", "chi": "Chinese",
    "es": "Spanish", "spa": "Spanish",
    "fr": "French", "fra": "French", "fre": "French",
    "de": "German", "deu": "German", "ger": "German",
    "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese",
    "ru": "Russian", "rus": "Russian",
    "ar": "Arabic", "ara": "Arabic",
    "tr": "Turkish", "tur": "Turkish",
    "fa": "Persian", "fas": "Persian", "per": "Persian",
    "th": "Thai", "tha": "Thai",
    "id": "Indonesian", "ind": "Indonesian",
    "vi": "Vietnamese", "vie": "Vietnamese",
    "pl": "Polish", "pol": "Polish",
    "nl": "Dutch", "nld": "Dutch", "dut": "Dutch",
    "sv": "Swedish", "swe": "Swedish",
    "da": "Danish", "dan": "Danish",
    "no": "Norwegian", "nor": "Norwegian",
    "fi": "Finnish", "fin": "Finnish",
    "el": "Greek", "ell": "Greek", "gre": "Greek",
    "he": "Hebrew", "heb": "Hebrew",
    "cs": "Czech", "ces": "Czech", "cze": "Czech",
    "hu": "Hungarian", "hun": "Hungarian",
    "ro": "Romanian", "ron": "Romanian", "rum": "Romanian",
    "uk": "Ukrainian", "ukr": "Ukrainian",
    "en": "English", "eng": "English"
}


LANGUAGE_NAME_TO_CODE = {
    v.lower(): k for k, v in LANGUAGE_CODE_MAP.items() if len(k) == 2
}


_LANGUAGE_GENRES_LOWER = frozenset(lg.lower() for lg in ALL_LANGUAGE_GENRES)


def is_language_genre(g):
    if not g or not isinstance(g, str):
        return False
    gl = g.strip().lower()
    return gl in LANGUAGE_CODE_MAP or gl in _LANGUAGE_GENRES_LOWER


def get_language_code(g):
    if not g or not isinstance(g, str):
        return None
    gl = g.strip().lower()
    if len(gl) == 2 and gl in LANGUAGE_CODE_MAP:
        return gl
    return LANGUAGE_NAME_TO_CODE.get(gl)


def normalize_imdb_genre(g, media_type=None):
    """
    Validate and normalize genre against canonical IMDb genres and canonical language genres.
    Returns canonical genre or language genre string, or None if invalid/non-canonical.
    """
    if not g or not isinstance(g, str):
        return None
    g = g.strip()
    if not g or len(g) > 30:
        return None
    gl = g.lower()

    from .api import ADULT_GENRES_TAGS, ADULT_KEYWORD_REGEX
    if gl in ADULT_GENRES_TAGS or ADULT_KEYWORD_REGEX.search(gl):
        return None

    if gl in GENRE_ALIASES:
        return GENRE_ALIASES[gl]

    # Check language codes / names (e.g. 'hi' -> 'Hindi', 'hindi' -> 'Hindi')
    if gl in LANGUAGE_CODE_MAP:
        return LANGUAGE_CODE_MAP[gl]
    for lg in ALL_LANGUAGE_GENRES:
        if lg.lower() == gl:
            return lg

    mt = (media_type or "").lower()
    if mt in ("series", "tvshow"):
        if gl in ("action", "adventure"):
            return "Action & Adventure"
        if gl in ("sci-fi", "science fiction", "fantasy", "scifi", "sci fi"):
            return "Sci-Fi & Fantasy"
        if gl in ("war", "politics"):
            return "War & Politics"
    elif mt == "movie":
        if gl in ("sci-fi", "scifi", "sci fi"):
            return "Science Fiction"
        if gl in ("musical",):
            return "Music"

    if mt == "anime":
        for ag in DEFAULT_ANIME_GENRES:
            if ag.lower() == gl:
                return ag
        for ig in IMDB_ALL_GENRES:
            if ig.lower() == gl:
                return ig
        return None

    target_list = IMDB_MOVIE_GENRES if mt == "movie" else (IMDB_SERIES_GENRES if mt in ("series", "tvshow") else IMDB_ALL_GENRES)
    for ig in target_list:
        if ig.lower() == gl:
            return ig

    for ig in IMDB_ALL_GENRES:
        if ig.lower() == gl:
            return ig

    return None


def _extract_metadata_genres(details, media_type=None):
    """Return canonical genre labels from common metadata and Stremio shapes."""
    if not isinstance(details, dict):
        return []
    from .tmdb_helper import TMDB_GENRES

    raw = details.get("genres") or details.get("genre") or details.get("genre_ids") or []
    values = raw if isinstance(raw, list) else [raw]
    genres = set()
    mt = (media_type or "").lower()
    for value in values:
        if isinstance(value, dict):
            value = value.get("name") or value.get("id")
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            gid = int(value)
            if gid == 10759:
                genres.add("Action & Adventure" if mt in ("series", "tvshow", "tv") else "Action")
            elif gid == 10765:
                genres.add("Sci-Fi & Fantasy" if mt in ("series", "tvshow", "tv") else "Science Fiction")
            elif gid == 10762:
                genres.add("Kids")
            elif gid == 10768:
                genres.add("War & Politics" if mt in ("series", "tvshow", "tv") else "War")
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            value = TMDB_GENRES.get(int(value))
        if not isinstance(value, str):
            continue
        for part in value.split(","):
            normalized = normalize_imdb_genre(part.strip(), media_type=media_type)
            if normalized:
                genres.add(normalized)

    # Extract language signals into canonical language genres
    lang_raw = []
    for k in ("language", "languages", "original_language", "spoken_languages"):
        v = details.get(k)
        if v:
            if isinstance(v, list):
                lang_raw.extend(v)
            else:
                lang_raw.append(v)
    for l_val in lang_raw:
        if isinstance(l_val, dict):
            l_val = l_val.get("english_name") or l_val.get("name") or l_val.get("iso_639_1")
        if not isinstance(l_val, str):
            continue
        for part in l_val.split(","):
            normalized = normalize_imdb_genre(part.strip(), media_type=media_type)
            if normalized and is_language_genre(normalized):
                genres.add(normalized)

    # Country signal fallback (e.g. India -> Hindi if no Indian language present)
    country_val = details.get("country")
    if country_val and isinstance(country_val, str) and "india" in country_val.lower():
        indian_langs = {"Hindi", "Tamil", "Telugu", "Malayalam", "Kannada", "Bengali", "Punjabi", "Marathi", "Gujarati", "Urdu"}
        if not (genres & indian_langs):
            genres.add("Hindi")

    return sorted(genres)


COUNTRY_ALIASES = {
    "usa": "United States",
    "united states of america": "United States",
    "us": "United States",
    "u.s.a.": "United States",
    "u.s.": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "great britain": "United Kingdom",
    "gb": "United Kingdom",
    "south korea": "South Korea",
    "korea": "South Korea",
    "republic of korea": "South Korea",
    "kr": "South Korea",
    "russia": "Russia",
    "russian federation": "Russia",
    "ru": "Russia",
    "taiwan": "Taiwan",
    "taiwan, province of china": "Taiwan",
    "tw": "Taiwan",
    "hong kong": "Hong Kong",
    "hk": "Hong Kong",
    "india": "India",
    "in": "India",
    "japan": "Japan",
    "jp": "Japan",
    "france": "France",
    "fr": "France",
    "germany": "Germany",
    "west germany": "Germany",
    "de": "Germany",
    "italy": "Italy",
    "it": "Italy",
    "spain": "Spain",
    "es": "Spain",
    "canada": "Canada",
    "ca": "Canada",
    "australia": "Australia",
    "au": "Australia",
    "brazil": "Brazil",
    "br": "Brazil",
    "mexico": "Mexico",
    "mx": "Mexico",
    "china": "China",
    "cn": "China",
    "sweden": "Sweden",
    "se": "Sweden",
    "norway": "Norway",
    "no": "Norway",
    "denmark": "Denmark",
    "dk": "Denmark",
    "finland": "Finland",
    "fi": "Finland",
    "netherlands": "Netherlands",
    "nl": "Netherlands",
    "belgium": "Belgium",
    "be": "Belgium",
    "ireland": "Ireland",
    "ie": "Ireland",
    "new zealand": "New Zealand",
    "nz": "New Zealand",
    "turkey": "Turkey",
    "tr": "Turkey",
    "poland": "Poland",
    "pl": "Poland",
    "philippines": "Philippines",
    "ph": "Philippines",
    "thailand": "Thailand",
    "th": "Thailand",
    "indonesia": "Indonesia",
    "id": "Indonesia",
    "argentina": "Argentina",
    "ar": "Argentina",
    "colombia": "Colombia",
    "co": "Colombia",
    "chile": "Chile",
    "cl": "Chile",
    "south africa": "South Africa",
    "za": "South Africa",
    "egypt": "Egypt",
    "eg": "Egypt",
    "nigeria": "Nigeria",
    "ng": "Nigeria",
    "pakistan": "Pakistan",
    "pk": "Pakistan",
    "uae": "United Arab Emirates",
    "czechia": "Czech Republic",
    "hong kong sar china": "Hong Kong",
    "macao": "Macau",
    "macau sar china": "Macau",
    "macao sar china": "Macau",
    "türkiye": "Turkey",
    "turkiye": "Turkey",
    "viet nam": "Vietnam",
    "myanmar (burma)": "Myanmar",
    "bosnia and herzegovina": "Bosnia & Herzegovina",
    "macedonia": "North Macedonia",
    "palestinian territories": "Palestine",
    "palestinian territory": "Palestine",
    "saint kitts and nevis": "St. Kitts & Nevis",
    "trinidad and tobago": "Trinidad & Tobago",
    "iran, islamic republic of": "Iran",
    "syrian arab republic": "Syria",
    "libyan arab jamahiriya": "Libya",
    "lao people's democratic republic": "Laos",
    "côte d’ivoire": "Ivory Coast",
    "côte d'ivoire": "Ivory Coast",
    "cote d'ivoire": "Ivory Coast",
    "swaziland": "Eswatini",
    "cabo verde": "Cape Verde",
}


# Canonical country name -> ISO 3166-1 alpha-2 code, used for TMDb's
# with_origin_country discover filter. Only countries listed here can produce
# a country-specific TMDb row.
COUNTRY_ISO_CODES = {
    "united states": "US", "united kingdom": "GB", "india": "IN", "japan": "JP",
    "south korea": "KR", "france": "FR", "germany": "DE", "canada": "CA",
    "australia": "AU", "spain": "ES", "italy": "IT", "china": "CN",
    "hong kong": "HK", "taiwan": "TW", "russia": "RU", "brazil": "BR",
    "mexico": "MX", "sweden": "SE", "denmark": "DK", "norway": "NO",
    "finland": "FI", "netherlands": "NL", "belgium": "BE", "ireland": "IE",
    "new zealand": "NZ", "turkey": "TR", "poland": "PL", "thailand": "TH",
    "indonesia": "ID", "philippines": "PH", "argentina": "AR", "colombia": "CO",
    "south africa": "ZA", "egypt": "EG", "nigeria": "NG", "pakistan": "PK",
    "chile": "CL", "peru": "PE", "venezuela": "VE", "austria": "AT",
    "switzerland": "CH", "portugal": "PT", "greece": "GR", "israel": "IL",
    "iran": "IR", "iraq": "IQ", "saudi arabia": "SA", "united arab emirates": "AE",
    "malaysia": "MY", "singapore": "SG", "vietnam": "VN", "ukraine": "UA",
    "romania": "RO", "hungary": "HU", "czech republic": "CZ", "czechia": "CZ",
    "bulgaria": "BG", "croatia": "HR", "serbia": "RS", "slovakia": "SK",
    "slovenia": "SI", "lithuania": "LT", "latvia": "LV", "estonia": "EE",
    "iceland": "IS", "luxembourg": "LU", "morocco": "MA", "algeria": "DZ",
    "tunisia": "TN", "kenya": "KE", "ghana": "GH", "ethiopia": "ET",
    "bangladesh": "BD", "sri lanka": "LK", "nepal": "NP", "afghanistan": "AF",
    "myanmar": "MM", "cambodia": "KH", "mongolia": "MN", "kazakhstan": "KZ",
    "lebanon": "LB", "jordan": "JO", "kuwait": "KW", "qatar": "QA",
    "cuba": "CU", "puerto rico": "PR", "uruguay": "UY", "ecuador": "EC",
    "bolivia": "BO", "paraguay": "PY", "costa rica": "CR", "guatemala": "GT",
    "dominican republic": "DO", "panama": "PA", "jamaica": "JM",
}


# The other codes TMDb gives, former countries included.
_MORE_COUNTRIES = {
    "AD": "Andorra", "AG": "Antigua & Barbuda", "AI": "Anguilla", "AL": "Albania", "AM": "Armenia",
    "AN": "Netherlands Antilles", "AO": "Angola", "AQ": "Antarctica", "AS": "American Samoa", "AW": "Aruba",
    "AX": "Åland Islands", "AZ": "Azerbaijan", "BA": "Bosnia & Herzegovina", "BB": "Barbados", "BF": "Burkina Faso",
    "BH": "Bahrain", "BI": "Burundi", "BJ": "Benin", "BL": "St. Barthélemy", "BM": "Bermuda", "BN": "Brunei",
    "BS": "Bahamas", "BT": "Bhutan", "BW": "Botswana", "BY": "Belarus", "BZ": "Belize", "CD": "DR Congo",
    "CF": "Central African Republic", "CG": "Congo", "CI": "Ivory Coast", "CK": "Cook Islands", "CM": "Cameroon",
    "CV": "Cape Verde", "CW": "Curaçao", "CY": "Cyprus", "DJ": "Djibouti", "DM": "Dominica", "EH": "Western Sahara",
    "ER": "Eritrea", "FJ": "Fiji", "FK": "Falkland Islands", "FM": "Micronesia", "FO": "Faroe Islands", "GA": "Gabon",
    "GD": "Grenada", "GE": "Georgia", "GF": "French Guiana", "GG": "Guernsey", "GI": "Gibraltar", "GL": "Greenland",
    "GM": "Gambia", "GN": "Guinea", "GP": "Guadeloupe", "GQ": "Equatorial Guinea", "GU": "Guam", "GW": "Guinea-Bissau",
    "GY": "Guyana", "HN": "Honduras", "HT": "Haiti", "IM": "Isle of Man", "JE": "Jersey", "KG": "Kyrgyzstan",
    "KI": "Kiribati", "KM": "Comoros", "KN": "St. Kitts & Nevis", "KP": "North Korea", "KY": "Cayman Islands",
    "LA": "Laos", "LC": "St. Lucia", "LI": "Liechtenstein", "LR": "Liberia", "LS": "Lesotho", "LY": "Libya",
    "MC": "Monaco", "MD": "Moldova", "ME": "Montenegro", "MF": "St. Martin", "MG": "Madagascar",
    "MH": "Marshall Islands", "MK": "North Macedonia", "ML": "Mali", "MO": "Macau", "MP": "Northern Mariana Islands",
    "MQ": "Martinique", "MR": "Mauritania", "MS": "Montserrat", "MT": "Malta", "MU": "Mauritius", "MV": "Maldives",
    "MW": "Malawi", "MZ": "Mozambique", "NA": "Namibia", "NC": "New Caledonia", "NE": "Niger", "NI": "Nicaragua",
    "NR": "Nauru", "NU": "Niue", "OM": "Oman", "PF": "French Polynesia", "PG": "Papua New Guinea", "PS": "Palestine",
    "PW": "Palau", "RE": "Réunion", "RW": "Rwanda", "SB": "Solomon Islands", "SC": "Seychelles", "SD": "Sudan",
    "SM": "San Marino", "SL": "Sierra Leone", "SN": "Senegal", "SO": "Somalia", "SR": "Suriname", "SS": "South Sudan",
    "ST": "São Tomé & Príncipe", "SU": "Soviet Union", "SV": "El Salvador", "SX": "Sint Maarten", "SY": "Syria",
    "SZ": "Eswatini", "TC": "Turks & Caicos Islands", "TD": "Chad", "TG": "Togo", "TJ": "Tajikistan", "TL": "Timor-Leste",
    "TM": "Turkmenistan", "TO": "Tonga", "TT": "Trinidad & Tobago", "TV": "Tuvalu", "TZ": "Tanzania", "UG": "Uganda",
    "UZ": "Uzbekistan", "VA": "Vatican City", "VC": "St. Vincent & Grenadines", "VG": "British Virgin Islands",
    "VI": "U.S. Virgin Islands", "VU": "Vanuatu", "WS": "Samoa", "XC": "Czechoslovakia", "XG": "East Germany",
    "XK": "Kosovo", "YE": "Yemen", "YT": "Mayotte", "YU": "Yugoslavia", "ZM": "Zambia", "ZW": "Zimbabwe",
}
COUNTRY_ISO_CODES.update((name.lower(), code) for code, name in _MORE_COUNTRIES.items())


_ISO_CODE_BY_NAME = {name.lower(): code for name, code in COUNTRY_ISO_CODES.items()}


_ISO_NAME_BY_CODE = {code.lower(): name for name, code in reversed(list(COUNTRY_ISO_CODES.items()))}


def get_country_iso_code(name):
    """Return the ISO 3166-1 alpha-2 code for a country name or code, if known."""
    if not name:
        return None
    clean = str(name).strip()
    norm = normalize_country_name(clean)
    code = _ISO_CODE_BY_NAME.get(str(norm).strip().lower())
    if code:
        return code
    # Two-letter aliases such as "UK" resolve through the name table above
    # (TMDb wants GB); any other two letters are taken as an ISO code.
    if len(clean) == 2 and clean.isalpha():
        return clean.upper()
    return None


# Canonical country -> ISO 639-1 codes of the languages its films and series are
# actually made in. Providers label most non-US titles by language rather than
# by country, so a single-language lookup such as TMDb's with_origin_country=IN
# misses Tamil, Telugu or Malayalam releases that carry no origin country.
# Pan-continental languages (English) are never used to guess a country and are
# filtered out when the reverse index below is built; Spanish, Arabic, Chinese
# and Portuguese are simply not listed as primary keys for the same reason.
COUNTRY_LANGUAGES = {
    "india": ["hi", "ta", "te", "ml", "kn", "bn", "mr", "gu", "pa", "ur"],
    "pakistan": ["ur", "pa", "ps", "sd"],
    "bangladesh": ["bn"],
    "sri lanka": ["si", "ta"],
    "nepal": ["ne"],
    "nigeria": ["yo", "ha", "ig"],
    "canada": ["fr"],
    "belgium": ["nl", "fr"],
    "switzerland": ["de", "fr", "it"],
    "japan": ["ja"],
    "south korea": ["ko"],
    "hong kong": ["zh", "yue"],
    "thailand": ["th"],
    "vietnam": ["vi"],
    "indonesia": ["id"],
    "turkey": ["tr"],
    "iran": ["fa"],
    "israel": ["he"],
    "poland": ["pl"],
    "czech republic": ["cs"],
    "hungary": ["hu"],
    "romania": ["ro"],
    "greece": ["el"],
    "netherlands": ["nl"],
    "sweden": ["sv"],
    "denmark": ["da"],
    "norway": ["no"],
    "finland": ["fi"],
    "france": ["fr"],
    "germany": ["de"],
    "italy": ["it"],
    "brazil": ["pt"],
    "portugal": ["pt"],
    "russia": ["ru"],
    "ukraine": ["uk"],
}


# Languages produced all over the world; attributing an unlabelled title to a
# country through them would match almost anything.
AMBIGUOUS_COUNTRY_LANGUAGES = {"en", "es", "ar", "zh", "pt", "fr", "de", "it", "nl"}


def _build_language_to_countries():
    index = {}
    for country, codes in COUNTRY_LANGUAGES.items():
        for code in codes:
            if code in AMBIGUOUS_COUNTRY_LANGUAGES:
                continue
            index.setdefault(code, []).append(country)
    return index


LANGUAGE_TO_COUNTRIES = _build_language_to_countries()


def _country_key(name):
    if not name:
        return ""
    clean = str(name).strip()
    if len(clean) == 2 and clean.isalpha():
        return _ISO_NAME_BY_CODE.get(clean.lower(), "")
    return str(normalize_country_name(clean)).strip().lower()


def get_country_languages(country):
    """Return the ISO 639-1 codes of the languages titles from this country are made in."""
    return list(COUNTRY_LANGUAGES.get(_country_key(country), []))


def get_fetch_languages(country):
    """Codes worth extra TMDb discover calls because this country spans several cinemas.

    Single-language countries already come back complete through with_origin_country,
    so fan-out there would only add requests.
    """
    codes = [c for c in get_country_languages(country) if c not in AMBIGUOUS_COUNTRY_LANGUAGES]
    if len(codes) < 2:
        return []
    return codes


def get_countries_for_language(lang):
    """Countries an unlabelled title is assumed to come from, given its language."""
    if not lang:
        return []
    low = str(lang).strip().lower()
    code = get_language_code(low) or low
    if code in AMBIGUOUS_COUNTRY_LANGUAGES:
        return []
    return LANGUAGE_TO_COUNTRIES.get(code, [])


def normalize_country_name(name):
    """Normalize raw country strings/codes to canonical country name."""
    if not name:
        return ""
    clean = str(name).strip()
    low = clean.lower()
    if low in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[low]
    code = low if low in _ISO_NAME_BY_CODE else _ISO_CODE_BY_NAME.get(low, "").lower()
    if code:
        return _MORE_COUNTRIES.get(code.upper()) or _ISO_NAME_BY_CODE[code].title()
    return clean.title() if len(clean) > 3 else clean.upper()


def name_country_codes(conn):
    """Give saved titles whose country was kept as a bare code ("AT") or under
    another name the name the Country filter lists and asks for."""
    try:
        for (saved,) in conn.execute("SELECT DISTINCT country FROM item_countries").fetchall():
            name = normalize_country_name(saved)
            if name and name != saved:
                conn.execute("UPDATE OR IGNORE item_countries SET country = ? WHERE country = ?", (name, saved))
                # Titles that had both already keep the name.
                conn.execute("DELETE FROM item_countries WHERE country = ?", (saved,))
        conn.commit()
    except Exception as e:
        print(f"Error naming saved countries: {e}")


def _extract_metadata_countries(details):
    """Return canonical country names from common metadata and Stremio shapes."""
    if not isinstance(details, dict):
        return []
    countries = set()
    for key in ("country", "countries", "origin_country", "production_countries"):
        val = details.get(key)
        if not val:
            continue
        if isinstance(val, str):
            for part in val.split(","):
                norm = normalize_country_name(part)
                if norm:
                    countries.add(norm)
        elif isinstance(val, list):
            for elem in val:
                if isinstance(elem, str):
                    for part in elem.split(","):
                        norm = normalize_country_name(part)
                        if norm:
                            countries.add(norm)
                elif isinstance(elem, dict):
                    c_name = elem.get("name") or elem.get("iso_3166_1")
                    if c_name:
                        norm = normalize_country_name(c_name)
                        if norm:
                            countries.add(norm)
    return sorted(list(countries))


def is_clean_genre(g, media_type=None):
    """Validate that genre is a strict standard IMDb genre."""
    return normalize_imdb_genre(g, media_type=media_type) is not None


def get_stored_genres(media_type=None):
    """Return distinct clean IMDb genres stored in item_genres."""
    genres = set()
    try:
        with _db._cache_reader() as conn:
            cursor = conn.cursor()
            if media_type and media_type not in ("all", "discover"):
                cursor.execute(
                    "SELECT DISTINCT genre FROM item_genres WHERE media_type = ? AND genre != ''",
                    (str(media_type),)
                )
            else:
                cursor.execute("SELECT DISTINCT genre FROM item_genres WHERE genre != ''")
            for row in cursor.fetchall():
                if row and row[0]:
                    norm = normalize_imdb_genre(row[0].strip(), media_type=media_type)
                    if norm:
                        genres.add(norm)
    except Exception as e:
        print(f"Error reading stored genres: {e}")
    return sorted(list(genres), key=lambda s: s.lower())


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
