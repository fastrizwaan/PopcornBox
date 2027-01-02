# media_languages.py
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

"""Subtitle and audio language matching and preferred-track selection."""

from . import database
import re


SUBTITLE_LANGUAGE_MAP = {
    "en": ["en", "eng", "english"], "eng": ["en", "eng", "english"], "english": ["en", "eng", "english"],
    "es": ["es", "spa", "esp", "spanish"], "spa": ["es", "spa", "esp", "spanish"], "spanish": ["es", "spa", "esp", "spanish"],
    "hi": ["hi", "hin", "hindi"], "hin": ["hi", "hin", "hindi"], "hindi": ["hi", "hin", "hindi"],
    "pt": ["pt", "por", "pob", "portuguese"], "por": ["pt", "por", "pob", "portuguese"], "portuguese": ["pt", "por", "pob", "portuguese"],
    "fr": ["fr", "fre", "fra", "french"], "fre": ["fr", "fre", "fra", "french"], "french": ["fr", "fre", "fra", "french"],
    "de": ["de", "ger", "deu", "german"], "ger": ["de", "ger", "deu", "german"], "german": ["de", "ger", "deu", "german"],
    "it": ["it", "ita", "italian"], "ita": ["it", "ita", "italian"], "italian": ["it", "ita", "italian"],
    "ru": ["ru", "rus", "russian"], "rus": ["ru", "rus", "russian"], "russian": ["ru", "rus", "russian"],
    "ar": ["ar", "ara", "arabic"], "ara": ["ar", "ara", "arabic"], "arabic": ["ar", "ara", "arabic"],
    "tr": ["tr", "tur", "turkish"], "tur": ["tr", "tur", "turkish"], "turkish": ["tr", "tur", "turkish"],
    "zh": ["zh", "chi", "zho", "chinese"], "chi": ["zh", "chi", "zho", "chinese"], "chinese": ["zh", "chi", "zho", "chinese"],
    "ja": ["ja", "jpn", "japanese"], "jpn": ["ja", "jpn", "japanese"], "japanese": ["ja", "jpn", "japanese"],
    "ko": ["ko", "kor", "korean"], "kor": ["ko", "kor", "korean"], "korean": ["ko", "kor", "korean"],
    "id": ["id", "ind", "indonesian"], "ind": ["id", "ind", "indonesian"], "indonesian": ["id", "ind", "indonesian"],
    "ml": ["ml", "mal", "malayalam"], "mal": ["ml", "mal", "malayalam"], "malayalam": ["ml", "mal", "malayalam"],
    "ta": ["ta", "tam", "tamil"], "tam": ["ta", "tam", "tamil"], "tamil": ["ta", "tam", "tamil"],
    "te": ["te", "tel", "telugu"], "tel": ["te", "tel", "telugu"], "telugu": ["te", "tel", "telugu"],
    "kn": ["kn", "kan", "kannada"], "kan": ["kn", "kan", "kannada"], "kannada": ["kn", "kan", "kannada"],
    "bn": ["bn", "ben", "bengali"], "ben": ["bn", "ben", "bengali"], "bengali": ["bn", "ben", "bengali"],
    "pa": ["pa", "pan", "punjabi"], "pan": ["pa", "pan", "punjabi"], "punjabi": ["pa", "pan", "punjabi"],
    "ur": ["ur", "urd", "urdu"], "urd": ["ur", "urd", "urdu"], "urdu": ["ur", "urd", "urdu"],
    "fa": ["fa", "per", "fas", "persian"], "per": ["fa", "per", "fas", "persian"], "persian": ["fa", "per", "fas", "persian"],
    "pl": ["pl", "pol", "polish"], "pol": ["pl", "pol", "polish"], "polish": ["pl", "pol", "polish"],
    "nl": ["nl", "dut", "nld", "dutch"], "dut": ["nl", "dut", "nld", "dutch"], "dutch": ["nl", "dut", "nld", "dutch"],
    "fil": ["fil", "tl", "tgl", "tagalog", "filipino"], "tl": ["fil", "tl", "tgl", "tagalog", "filipino"],
    "ms": ["ms", "msa", "may", "malay"], "msa": ["ms", "msa", "may", "malay"],
    "nb": ["nb", "nob", "nor", "no", "norwegian", "norwegian bokmål"], "nob": ["nb", "nob", "nor", "no", "norwegian", "norwegian bokmål"]
}


SUBTITLE_LANGUAGE_NAMES = {
    "eng": "English", "en": "English", "english": "English",
    "spa": "Spanish", "es": "Spanish", "esp": "Spanish", "spanish": "Spanish",
    "fre": "French", "fra": "French", "fr": "French", "french": "French",
    "ger": "German", "deu": "German", "de": "German", "german": "German",
    "ita": "Italian", "it": "Italian", "italian": "Italian",
    "por": "Portuguese", "pt": "Portuguese", "portuguese": "Portuguese",
    "pob": "Portuguese (BR)", "pt-br": "Portuguese (BR)",
    "rus": "Russian", "ru": "Russian", "russian": "Russian",
    "ara": "Arabic", "ar": "Arabic", "arabic": "Arabic",
    "hin": "Hindi", "hi": "Hindi", "hindi": "Hindi",
    "chi": "Chinese", "zho": "Chinese", "zh": "Chinese", "chinese": "Chinese",
    "jpn": "Japanese", "ja": "Japanese", "japanese": "Japanese",
    "kor": "Korean", "ko": "Korean", "korean": "Korean",
    "tur": "Turkish", "tr": "Turkish", "turkish": "Turkish",
    "pol": "Polish", "pl": "Polish", "polish": "Polish",
    "dut": "Dutch", "nld": "Dutch", "nl": "Dutch", "dutch": "Dutch",
    "cze": "Czech", "ces": "Czech", "cs": "Czech", "czech": "Czech",
    "ell": "Greek", "gre": "Greek", "el": "Greek", "greek": "Greek",
    "swe": "Swedish", "sv": "Swedish", "swedish": "Swedish",
    "ind": "Indonesian", "id": "Indonesian", "indonesian": "Indonesian",
    "mal": "Malayalam", "ml": "Malayalam", "malayalam": "Malayalam",
    "tam": "Tamil", "ta": "Tamil", "tamil": "Tamil",
    "tel": "Telugu", "te": "Telugu", "telugu": "Telugu",
    "kan": "Kannada", "kn": "Kannada", "kannada": "Kannada",
    "ben": "Bengali", "bn": "Bengali", "bengali": "Bengali",
    "pan": "Punjabi", "pa": "Punjabi", "punjabi": "Punjabi",
    "urd": "Urdu", "ur": "Urdu", "urdu": "Urdu",
    "per": "Persian", "fas": "Persian", "fa": "Persian", "persian": "Persian",
    "rum": "Romanian", "ron": "Romanian", "ro": "Romanian", "romanian": "Romanian",
    "hun": "Hungarian", "hu": "Hungarian", "hungarian": "Hungarian",
    "ukr": "Ukrainian", "uk": "Ukrainian", "ukrainian": "Ukrainian",
    "heb": "Hebrew", "he": "Hebrew", "hebrew": "Hebrew",
    "tha": "Thai", "th": "Thai", "thai": "Thai",
    "vie": "Vietnamese", "vi": "Vietnamese", "vietnamese": "Vietnamese",
    "dan": "Danish", "da": "Danish", "danish": "Danish",
    "fin": "Finnish", "fi": "Finnish", "finnish": "Finnish",
    "nor": "Norwegian", "no": "Norwegian", "norwegian": "Norwegian",
    "nob": "Norwegian Bokmål", "nb": "Norwegian Bokmål",
    "fil": "Filipino", "tl": "Tagalog", "tgl": "Tagalog",
    "msa": "Malay", "may": "Malay", "ms": "Malay",
    "hrv": "Croatian", "hr": "Croatian", "croatian": "Croatian",
    "srp": "Serbian", "sr": "Serbian", "serbian": "Serbian",
    "bul": "Bulgarian", "bg": "Bulgarian", "bulgarian": "Bulgarian",
    "slv": "Slovenian", "sl": "Slovenian", "slovenian": "Slovenian",
    "slk": "Slovak", "sk": "Slovak", "slovak": "Slovak",
    "est": "Estonian", "et": "Estonian", "estonian": "Estonian",
    "lav": "Latvian", "lv": "Latvian", "latvian": "Latvian",
    "lit": "Lithuanian", "lt": "Lithuanian", "lithuanian": "Lithuanian",
}


def _build_language_rank_sets(raw_langs):
    """Build sets of codes and names for each preferred language, in priority order."""
    rank_sets = []
    for pl in raw_langs:
        clean_pl = pl.split("-")[0].split("_")[0]
        codes = list(SUBTITLE_LANGUAGE_MAP.get(clean_pl, SUBTITLE_LANGUAGE_MAP.get(pl, [clean_pl, pl])))
        names = [SUBTITLE_LANGUAGE_NAMES.get(c, "").lower() for c in codes]
        rank_sets.append(set(codes) | set(n for n in names if n))
    return rank_sets


def is_sdh_track(track):
    """Determine if a subtitle track or subtitle item is SDH / CC / Hearing Impaired."""
    if not isinstance(track, dict):
        return False
    if track.get("hearing-impaired") or track.get("hearing_impaired") or track.get("hearingImpaired") or track.get("hi") is True or track.get("sdh") is True:
        return True
    title = str(track.get("title") or "")
    lang = str(track.get("lang") or "")
    filename = str(track.get("subtitleFileName") or track.get("file_name") or track.get("release_name") or track.get("movieReleaseName") or track.get("filename") or "")
    combined = f"{title} {filename}".lower()
    
    if re.search(r"\b(sdh|cc|hoh)\b", combined):
        return True
    if re.search(r"\[\s*(sdh|cc|hi|hoh)\s*\]", combined):
        return True
    if re.search(r"\(\s*(sdh|cc|hi|hoh)\s*\)", combined):
        return True
    if any(k in combined for k in ["hearing impaired", "hearing-impaired", "hard of hearing", "closed caption", "closed captions"]):
        return True
    if "sdh" in lang.lower() or "cc" in lang.lower():
        return True
    return False


def _match_subtitle_language(sub, rank_sets):
    """Return the preference rank of an external subtitle item, or -1 if not preferred."""
    if not isinstance(sub, dict):
        return -1
    raw_lang = str(sub.get("lang") or sub.get("language") or "").strip().lower()
    clean_lang = raw_lang.split("-")[0].split("_")[0]
    if raw_lang:
        for idx, rset in enumerate(rank_sets):
            if raw_lang in rset or clean_lang in rset:
                return idx
    # Some addons leave the language empty or tag the release as multi-language
    # and only name the language in the file/track title.
    if raw_lang not in ("", "mul", "multi", "und", "unk", "unknown"):
        return -1
    text = " ".join(
        str(sub.get(key) or "")
        for key in ("title", "subtitleFileName", "file_name", "release_name", "movieReleaseName", "filename")
    ).lower()
    if not text.strip():
        return -1
    for idx, rset in enumerate(rank_sets):
        for token in rset:
            if len(token) >= 3:
                if re.search(r"\b" + re.escape(token) + r"\b", text):
                    return idx
            elif re.search(r"(^|[\s._\-\(\[])" + re.escape(token) + r"($|[\s._\-\)\]])", text):
                return idx
    return -1


def _filter_subtitles_by_language(subtitles, rank_sets):
    """Keep only preferred-language subtitles, best language first and regular dialogue before SDH."""
    matched = []
    for sub in subtitles or []:
        rank = _match_subtitle_language(sub, rank_sets)
        if rank >= 0:
            matched.append((rank, 1 if is_sdh_track(sub) else 0, sub))
    matched.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in matched]


def has_embedded_subtitles(tracks):
    """Check if any embedded (non-external) subtitle track exists in the given tracks list."""
    if not tracks:
        return False
    return any(
        isinstance(t, dict) and t.get("type") == "sub" and not t.get("external")
        for t in tracks
    )


def get_language_name(code):
    if not code:
        return ""
    code_str = str(code).strip()
    if not code_str:
        return ""
    c_full = code_str.lower()
    c = c_full.split("-")[0].split("_")[0]
    return SUBTITLE_LANGUAGE_NAMES.get(c_full, SUBTITLE_LANGUAGE_NAMES.get(c, code_str.upper()))


def expand_language_codes_for_mpv(raw_langs_str):
    """
    Expand a comma-separated list of language codes into a clean comma-separated list
    including 2-letter and 3-letter codes for MPV (no whitespace).
    e.g. 'en, hi' -> 'en,eng,hi,hin'
    """
    if not raw_langs_str:
        return ""
    expanded = []
    tokens = [l.strip().lower() for l in raw_langs_str.replace(";", ",").split(",") if l.strip()]
    for token in tokens:
        clean = token.split("-")[0].split("_")[0]
        mapped = list(SUBTITLE_LANGUAGE_MAP.get(clean, SUBTITLE_LANGUAGE_MAP.get(token, [clean, token])))
        for m in mapped:
            if len(m) in (2, 3) and m not in expanded:
                expanded.append(m)
        if token not in expanded:
            expanded.append(token)
    return ",".join(expanded)


def languages_match(lang1, lang2):
    """
    Return True if two language codes or names represent the same language.
    Handles ISO 639-1, ISO 639-2, full names, and country suffixes (e.g. 'en' and 'eng', 'hi' and 'hin').
    """
    if not lang1 or not lang2:
        return False
    s1 = str(lang1).lower().strip()
    s2 = str(lang2).lower().strip()
    if s1 == s2:
        return True
    c1 = s1.split("-")[0].split("_")[0]
    c2 = s2.split("-")[0].split("_")[0]
    if c1 == c2:
        return True
    set1 = set(SUBTITLE_LANGUAGE_MAP.get(c1, SUBTITLE_LANGUAGE_MAP.get(s1, [c1, s1])))
    set2 = set(SUBTITLE_LANGUAGE_MAP.get(c2, SUBTITLE_LANGUAGE_MAP.get(s2, [c2, s2])))
    name1 = SUBTITLE_LANGUAGE_NAMES.get(s1, SUBTITLE_LANGUAGE_NAMES.get(c1, "")).lower()
    name2 = SUBTITLE_LANGUAGE_NAMES.get(s2, SUBTITLE_LANGUAGE_NAMES.get(c2, "")).lower()
    if name1 and name2 and name1 == name2:
        return True
    return bool(set1 & set2)


def get_user_preferred_audio_languages():
    """Retrieve user preferred audio languages string from settings."""
    try:
        from .settings_store import settings
        pref_langs_str = settings.get_string("audio-languages")
    except Exception:
        pref_langs_str = ""

    return pref_langs_str or ""


def default_audio_languages():
    """The locale's language, then English: "ru, en" on a Russian system,
    "en" on an English one."""
    from . import i18n
    language = i18n.locale_iso_language()
    return f"{language}, en" if language and language != "en" else "en"


def seed_audio_languages():
    """At startup: audio languages never set get the locale's default, once;
    a list the user changed or cleared stays as it is."""
    from .settings_store import db_key, settings
    if database.get_setting(db_key("audio-languages"), None) is not None:
        return False
    settings.set_string("audio-languages", default_audio_languages())
    return True


def _parse_preferred_audio_languages():
    """Return the user's audio language preferences as a priority list, defaulting to English."""
    pref = get_user_preferred_audio_languages()
    raw_langs = [l.strip().lower() for l in pref.replace(";", ",").split(",") if l.strip()]
    return raw_langs or ["en", "eng", "english"]


def find_best_audio_track(tracks, preferred_langs=None):
    """
    Find the best audio track from tracks according to:
    1. Language preference order (e.g. en first, then hi)
    2. Non-commentary / non-audio-description
    3. Multi-channel audio (higher channels preferred, e.g. 6 (5.1) over 2 (stereo))
    4. Default track flag
    5. Track ID order
    Returns the best track dict, or None if no acceptable track is found.
    """
    if not tracks:
        return None

    if preferred_langs is None:
        raw_langs = _parse_preferred_audio_languages()
    elif isinstance(preferred_langs, str):
        raw_langs = [l.strip().lower() for l in preferred_langs.replace(";", ",").split(",") if l.strip()]
        raw_langs = raw_langs or ["en", "eng", "english"]
    else:
        raw_langs = [str(l).strip().lower() for l in preferred_langs if str(l).strip()]
        raw_langs = raw_langs or ["en", "eng", "english"]

    rank_sets = _build_language_rank_sets(raw_langs)

    candidates = []
    for track in tracks:
        if not isinstance(track, dict) or track.get("type") != "audio":
            continue

        raw_lang = str(track.get("lang") or "").lower().strip()
        lang_clean = raw_lang.split("-")[0].split("_")[0]
        track_title = str(track.get("title") or "").lower()
        is_default = bool(track.get("default"))
        track_id = int(track.get("id", 0))
        channels = int(track.get("audio-channels") or track.get("demux-channel-count") or 2)
        
        is_commentary = bool("commentary" in track_title or "comment" in track_title)
        is_vis_impaired = bool(track.get("visual-impaired") or "description" in track_title or " ad " in f" {track_title} ")

        matched_rank = 999
        for idx, rset in enumerate(rank_sets):
            if raw_lang in rset or lang_clean in rset:
                matched_rank = idx
                break
            for item in rset:
                if len(item) >= 3 and re.search(r"\b" + re.escape(item) + r"\b", track_title):
                    matched_rank = idx
                    break
                elif len(item) == 2 and re.search(r"[\(\[\{\s]" + re.escape(item) + r"[\)\]\}\s]", f" {track_title} "):
                    matched_rank = idx
                    break
            if matched_rank < 999:
                break

        if matched_rank < 999:
            score = (
                matched_rank,
                1 if is_commentary else 0,
                1 if is_vis_impaired else 0,
                -channels,
                0 if is_default else 1,
                track_id
            )
            candidates.append((score, track))

    if not candidates:
        audio_only = [t for t in tracks if isinstance(t, dict) and t.get("type") == "audio"]
        if not audio_only:
            return None
        fallback_scored = []
        for track in audio_only:
            track_title = str(track.get("title") or "").lower()
            is_default = bool(track.get("default"))
            track_id = int(track.get("id", 0))
            channels = int(track.get("audio-channels") or track.get("demux-channel-count") or 2)
            is_commentary = bool("commentary" in track_title or "comment" in track_title)
            is_vis_impaired = bool(track.get("visual-impaired") or "description" in track_title or " ad " in f" {track_title} ")
            fallback_score = (
                1 if is_commentary else 0,
                1 if is_vis_impaired else 0,
                -channels,
                0 if is_default else 1,
                track_id
            )
            fallback_scored.append((fallback_score, track))
        fallback_scored.sort(key=lambda x: x[0])
        return fallback_scored[0][1]

    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


# Audio language of a stream, read from its release name / addon text.
# Full language names are matched as words; three-letter codes only in
# capitals (ENG, HIN) or in a pair like "Hin-Eng", so ordinary words and
# release groups don't count as languages.
_STREAM_LANG_ALIASES = {
    "vostfr": "french", "truefrench": "french", "vff": "french", "vf": "french",
    "latino": "spanish", "castellano": "spanish",
}
_STREAM_LANG_CODES = {
    "ENG": "english", "HIN": "hindi", "TAM": "tamil", "TEL": "telugu",
    "MAL": "malayalam", "KAN": "kannada", "BEN": "bengali", "ITA": "italian",
    "FRE": "french", "FRA": "french", "GER": "german", "DEU": "german",
    "SPA": "spanish", "ESP": "spanish", "RUS": "russian", "JPN": "japanese",
    "KOR": "korean", "CHI": "chinese", "POR": "portuguese", "ARA": "arabic",
    "TUR": "turkish", "PUN": "punjabi", "URD": "urdu", "MAR": "marathi",
}
_STREAM_LANG_FLAGS = {
    "🇬🇧": "english", "🇺🇸": "english", "🇮🇳": "hindi", "🇪🇸": "spanish",
    "🇲🇽": "spanish", "🇫🇷": "french", "🇩🇪": "german", "🇮🇹": "italian",
    "🇯🇵": "japanese", "🇰🇷": "korean", "🇨🇳": "chinese", "🇷🇺": "russian",
    "🇵🇹": "portuguese", "🇧🇷": "portuguese", "🇹🇷": "turkish", "🇸🇦": "arabic",
    "🇵🇱": "polish", "🇳🇱": "dutch", "🇺🇦": "ukrainian", "🇹🇭": "thai",
}
# A language's name in its own script ("हिन्दी, తెలుగు" in one provider's audio
# line). Non-Latin scripts have no case or word boundaries to speak of, so
# these are found as plain substrings of the lower-cased text.
_STREAM_LANG_ENDONYMS = {
    "हिन्दी": "hindi", "हिंदी": "hindi", "తెలుగు": "telugu", "தமிழ்": "tamil",
    "മലയാളം": "malayalam", "ಕನ್ನಡ": "kannada", "বাংলা": "bengali",
    "मराठी": "marathi", "ਪੰਜਾਬੀ": "punjabi", "ગુજરાતી": "gujarati",
    "اردو": "urdu", "العربية": "arabic", "فارسی": "persian", "עברית": "hebrew",
    "русский": "russian", "українська": "ukrainian", "ελληνικά": "greek",
    "日本語": "japanese", "한국어": "korean", "中文": "chinese", "普通话": "chinese",
    "國語": "chinese", "粵語": "chinese", "ไทย": "thai",
}
_STREAM_LANG_ALIASES.update({
    "español": "spanish", "espanol": "spanish",
    "français": "french", "francais": "french", "deutsch": "german",
    "italiano": "italian", "português": "portuguese", "portugues": "portuguese",
    "nederlands": "dutch", "polski": "polish", "türkçe": "turkish",
})
_STREAM_LANG_NAMES = sorted(
    {n.lower() for n in SUBTITLE_LANGUAGE_NAMES.values() if " " not in n and "(" not in n}
    | {"marathi"}
)
_STREAM_LANG_NAME_RE = re.compile(
    r"(?<![a-z])(" + "|".join(map(re.escape, _STREAM_LANG_NAMES + list(_STREAM_LANG_ALIASES))) + r")(?![a-z])"
)
_STREAM_LANG_CODE_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(_STREAM_LANG_CODES) + r")(?![A-Za-z])"
)
_STREAM_LANG_PAIR_RE = re.compile(
    r"(?<![a-z])(" + "|".join(c.lower() for c in _STREAM_LANG_CODES) + r")"
    r"\s*[-/+&|]\s*(" + "|".join(c.lower() for c in _STREAM_LANG_CODES) + r")(?![a-z])"
)


# "📝 Subtitles: English" names subtitle languages, not the audio.
_SUBTITLE_SEGMENT_RE = re.compile(r"(?:📝|💬)?\s*\b(?:subtitles?|subs?)\s*:\s*[^•|\n]*", re.I)


def _stream_text(stream):
    hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    parts = [stream.get(k) for k in ("stream_title", "title", "name", "description", "filename")]
    parts.append(hints.get("filename"))
    return _SUBTITLE_SEGMENT_RE.sub(" ", "\n".join(str(p) for p in parts if p))


# Sites in these languages dub what they offer, and do not say so on each
# link. Elsewhere (Hindi, Indonesian, Vietnamese sites...) an unlabelled link
# is as often the original audio.
_DUBBING_SITE_LANGUAGES = {
    "es": "spanish", "es-es": "spanish", "es-mx": "spanish", "es-419": "spanish", "mx": "spanish",
    "de": "german", "fr": "french", "it": "italian", "pt-br": "portuguese",
}
# Original audio with subtitles, as such sites mark it.
_ORIGINAL_WITH_SUBS_RE = re.compile(
    r"(?<![a-z])(?:vose|vost|vos|subtitulad[oa]s?|legendad[oa]s?|omu|omdu|sub[ .-]?ita)(?![a-z])", re.I)


def dubbing_site_language(code):
    """The audio language of a site's unlabelled links ("spanish"), or ""."""
    return _DUBBING_SITE_LANGUAGES.get(str(code or "").strip().lower().replace("_", "-"), "")


def stream_audio_languages(stream):
    """Languages a stream's text names (lower-case English names, in the
    order they first appear), else that of its site when it dubs what it
    offers; empty when neither tells, as for most English releases."""
    if not isinstance(stream, dict):
        return []
    text = _stream_text(stream)
    found = _languages_named_in(text) if text else []
    site = stream.get("site_audio_language")
    if not found and site and not _ORIGINAL_WITH_SUBS_RE.search(text):
        return [site]
    return found


def _languages_named_in(text):
    found = []

    def add(name):
        if name and name not in found:
            found.append(name)

    hits = []
    low = text.lower()
    for m in _STREAM_LANG_NAME_RE.finditer(low):
        word = m.group(1)
        hits.append((m.start(), _STREAM_LANG_ALIASES.get(word, word)))
    for m in _STREAM_LANG_CODE_RE.finditer(text):
        hits.append((m.start(), _STREAM_LANG_CODES[m.group(1)]))
    for m in _STREAM_LANG_PAIR_RE.finditer(low):
        hits.append((m.start(1), _STREAM_LANG_CODES[m.group(1).upper()]))
        hits.append((m.start(2), _STREAM_LANG_CODES[m.group(2).upper()]))
    for flag, name in _STREAM_LANG_FLAGS.items():
        pos = text.find(flag)
        if pos >= 0:
            hits.append((pos, name))
    for native, name in _STREAM_LANG_ENDONYMS.items():
        pos = low.find(native)
        if pos >= 0:
            hits.append((pos, name))
    for _pos, name in sorted(hits):
        add(name)
    return found


def stream_language_score(stream, rank_sets=None, title_language=""):
    """How well a stream's audio fits Preferences > Audio Languages, higher
    is better: a stream naming the first choice, then one naming no
    language (usually the original audio), then later choices in order, and
    last a stream naming only other languages. 0 for every stream when no
    preference is set.

    ``title_language`` is the title's original language: a stream naming
    no language carries that audio, so when it is one of the chosen
    languages the stream ranks as that choice. An unlabeled 1080p link of an
    English film otherwise sank below every "Hindi, English" release (even
    480p ones) for a user preferring English, whatever Provider Priority
    said."""
    if rank_sets is None:
        rank_sets = preferred_audio_rank_sets()
    if not rank_sets:
        return 0
    langs = stream_audio_languages(stream)
    if not langs:
        title_language = str(title_language or "").strip().lower()
        if title_language:
            for idx, rset in enumerate(rank_sets):
                if title_language in rset or any(languages_match(title_language, l) for l in rset):
                    return 100 if idx == 0 else 49 - idx
        return 50
    best = None
    for idx, rset in enumerate(rank_sets):
        if any(l in rset for l in langs):
            best = idx
            break
    if best is None:
        return 0
    return 100 if best == 0 else 49 - best


_pref_audio_cache = [0.0, None]


def preferred_audio_rank_sets():
    """Rank sets for the audio languages the user set, or [] when unset.
    Cached for a second: stream sorting asks once per stream."""
    import time
    now = time.monotonic()
    if _pref_audio_cache[1] is not None and now - _pref_audio_cache[0] < 1.0:
        return _pref_audio_cache[1]
    pref = get_user_preferred_audio_languages()
    raw = [l.strip().lower() for l in pref.replace(";", ",").split(",") if l.strip()]
    sets = _build_language_rank_sets(raw) if raw else []
    _pref_audio_cache[:] = [now, sets]
    return sets


# guess_single_audio_language's answer for an untagged track the stream
# names no language for: shown as "Original".
ORIGINAL_AUDIO = "original"


def stream_audio_filter_keys(stream, title_language=""):
    """The details page's audio filter entries a stream is listed under:
    the languages it names (lower-case English names) and ORIGINAL_AUDIO
    when it names none (it carries the title's own audio, which also
    counts as that language when ``title_language`` is known) or names the
    title's language."""
    langs = list(stream_audio_languages(stream))
    title_name = get_language_name(title_language).lower() if title_language else ""
    if not langs:
        return [ORIGINAL_AUDIO] + ([title_name] if title_name else [])
    if title_name and title_name in langs:
        langs.append(ORIGINAL_AUDIO)
    return langs


MY_LANGUAGES = "mine"


def stream_language_band(score):
    """``stream_language_score`` grouped: 2 for a stream in any of
    Preferences > Audio Languages, 1 for one naming no language we can place,
    0 for other languages (and every stream when none are set). Resolution
    ranks inside a band before the order of the chosen languages: with
    "hi, en" a 1080p English stream beats a 720p Hindi one."""
    if score == 50:
        return 1
    return 2 if score > 0 else 0


def _is_preferred_key(key, rank_sets=None):
    if key in (ORIGINAL_AUDIO, MY_LANGUAGES):
        return False
    return any(key in rset for rset in (rank_sets if rank_sets is not None else preferred_audio_rank_sets()))


def stream_matches_audio_filter(stream, key, title_language=""):
    """Whether the stream is listed under the audio filter entry ``key``
    (None: every stream)."""
    if key is None:
        return True
    keys = stream_audio_filter_keys(stream, title_language)
    if key == MY_LANGUAGES:
        rank_sets = preferred_audio_rank_sets()
        return any(_is_preferred_key(k, rank_sets) for k in keys)
    return key in keys


def default_audio_filter(keys):
    """The entry a stream list opens on: all of the user's languages when
    the streams have more than one of them, else the one they have."""
    if MY_LANGUAGES in keys:
        return MY_LANGUAGES
    rank_sets = preferred_audio_rank_sets()
    return next((k for k in keys if _is_preferred_key(k, rank_sets)), None)


def audio_filter_options(streams, title_language=""):
    """Audio filter entries for these streams, in the order the dropdown
    lists them: all of Preferences > Audio Languages together (when the
    streams have two or more of them), each of those found in that order,
    then Original, then the other languages (most streams first)."""
    counts = {}
    for stream in streams or []:
        for key in stream_audio_filter_keys(stream, title_language):
            counts[key] = counts.get(key, 0) + 1
    ordered = []
    for rset in preferred_audio_rank_sets():
        for key in counts:
            if key != ORIGINAL_AUDIO and key not in ordered and key in rset:
                ordered.append(key)
    mine = [MY_LANGUAGES] if len(ordered) > 1 else []
    if ORIGINAL_AUDIO in counts:
        ordered.append(ORIGINAL_AUDIO)
    rest = sorted((k for k in counts if k not in ordered), key=lambda k: (-counts[k], k))
    return mine + ordered + rest


def audio_filter_label(key, title_language="", keys=()):
    """How the dropdown names an audio filter entry ("Original (Tamil)").
    MY_LANGUAGES names the user's languages among ``keys``: "Hindi, English"."""
    from gettext import gettext as _
    from .i18n import known_name
    if key == MY_LANGUAGES:
        rank_sets = preferred_audio_rank_sets()
        names = [audio_filter_label(k, title_language) for k in keys if _is_preferred_key(k, rank_sets)]
        # TRANSLATORS: joins language names in a list ("Hindi, English").
        return _(", ").join(names)
    if key == ORIGINAL_AUDIO:
        name = known_name(get_language_name(title_language)) if title_language else ""
        return _("Original ({language})").format(language=name) if name else _("Original")
    return known_name(str(key).title())


def guess_single_audio_language(audio_tracks, stream, video_tracks=None):
    """Language for a stream's only audio track when its tag is missing,
    else "": the one language the stream names, or ORIGINAL_AUDIO.

    MP4 / HLS files with a blank language field read as "eng" (QuickTime
    code 0 is English) on every track, the video too; such an "English"
    track on a direct stream counts as untagged. When the video reads
    otherwise ("und"), the muxer wrote the audio's "eng" on purpose and it
    is kept (one provider's English dub of "Gajab Raat": video "und", audio
    "eng"). The title's language (TMDB) is not used: a dub is not the
    title's language."""
    if not audio_tracks or len(audio_tracks) != 1:
        return ""
    named = stream_audio_languages(stream)
    from_stream = named[0] if len(named) == 1 else ""
    tag = str(audio_tracks[0].get("lang") or "").strip()
    if not tag or tag.lower() in ("und", "unk", "mis", "zxx"):
        return from_stream or ORIGINAL_AUDIO
    if not languages_match(tag, "en") or not isinstance(stream, dict):
        return ""
    video_langs = [
        str(t.get("lang") or "").strip()
        for t in (video_tracks or [])
        if isinstance(t, dict) and not t.get("albumart") and not t.get("image")
    ]
    if not video_langs or any(not lang or not languages_match(lang, "en") for lang in video_langs):
        return ""  # a real English tag
    if stream.get("is_torrent") or not (stream.get("is_http") or stream.get("stream_type") == "hls"):
        return ""
    if from_stream and languages_match(from_stream, "en"):
        return ""
    return from_stream or ORIGINAL_AUDIO
