# stream_matching.py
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

"""Judging streams against the requested title: cleaning titles, quality from resolution, strict title matches, movie verdicts and filtering, trust order, adult markers and language mismatches."""

import functools
import re
import html
import unicodedata
from .stream_types import is_torrent_stream
from .romanization import canon_words
# Re-exported: the rest of this module, other modules and tests use them from here.
from .stream_release_names import (  # noqa: F401
    MATCH_EXACT,
    MATCH_UNKNOWN,
    MATCH_MISMATCH,
    get_stream_url_filename,
    drop_same_file_siblings,
    query_filename,
    is_opaque_identifier,
    MOVIE_STOP_WORDS,
    _RELEASE_DESCRIPTOR_WORDS,
    _PROVIDER_PREFIX_WORDS,
    _provider_prefix_words,
    _is_title_noise_token,
    match_stream_to_episode,
    check_movie_title_mismatch,
    match_stream_to_movie,
)


_NON_CUSTOM_ROUTE_PREFIXES = (
    "tt", "tmdb:", "ctmdb.", "http://", "https://", "tpb_ctl:",
    # Legacy IDs saved by the removed CloudStream support; never custom routes.
    "cloudstream:",
    "yt_id:", "kitsu:", "imdb:", "tvdb:", "local.",
    "mal:", "anilist:",
)


def is_custom_plugin_route_id(item_id):
    """Return True if item_id looks like a custom plugin route rather than a standard/built-in ID."""
    if not isinstance(item_id, str):
        return False
    s = item_id.strip()
    if not s or s.startswith(_NON_CUSTOM_ROUTE_PREFIXES):
        return False
    return ":" in s or s.startswith("custom.")


# Bracketed tags in front of a scraper title: "[18+] Title", "(Hindi) Title",
# "[HQ] [Uncut] Title", optionally followed by a separator.
_LEADING_TAGS_RE = re.compile(r"^\s*(?:[\[({【][^\]\)}】]{0,40}[\]\)}】][\s\-:|.~]*)+")


# A language or dub tag after a title: "Thiruchitrambalam [Hindi]",
# "Asuran (Hindi Dubbed)", "Title [Hindi + Tamil]".
_TRAILING_LANGUAGE_PAREN_RE = re.compile(
    r"\s*\((?:\s*(?:hindi|tamil|telugu|malayalam|kannada|bengali|marathi|punjabi|gujarati|"
    r"urdu|english|korean|japanese|chinese|org\.?|original|dubbed|dub|dual\s+audio|multi\s+audio|"
    r"audio|\+|&|,|-)\s*)+\)\s*$",
    re.IGNORECASE,
)
_TRAILING_SQUARE_TAG_RE = re.compile(r"\s*\[[^\[\]]{1,60}\]\s*$")


# "S1" / "S01" only: a bare "Season 2" can be the title ("Open Season 2").
_TRAILING_SEASON_RE = re.compile(r"\s+S\d{1,2}\s*$")
_TRAILING_SEASON_PAREN_RE = re.compile(r"\s*[\[(]\s*season\s*\d{1,2}\s*[\])]\s*$", re.IGNORECASE)


def _strip_trailing_tags(text):
    """Drop trailing [..] tags, (..) language/dub tags and season markers
    ("Hai Taubba [Hindi] S1"); a year in them is left for the year parsing
    that follows."""
    while True:
        m = _TRAILING_SEASON_RE.search(text) or _TRAILING_SEASON_PAREN_RE.search(text)
        if m and m.start() > 0:
            text = text[:m.start()].rstrip()
            continue
        m = _TRAILING_SQUARE_TAG_RE.search(text)
        if m and not re.search(r"(?:19|20)\d{2}", m.group(0)) and m.start() > 0:
            text = text[:m.start()].rstrip()
            continue
        m = _TRAILING_LANGUAGE_PAREN_RE.search(text)
        if m and m.start() > 0:
            text = text[:m.start()].rstrip()
            continue
        return text


# Words that only describe a release (language, source, quality, packaging).
# A run of them at the end of a catalog title is not part of the title:
# "Single Papa (Season 01) Hindi NF WEBSeries", "Panchayat S04 Complete AMZN".
_RELEASE_TAIL_WORDS = {
    "hindi", "tamil", "telugu", "malayalam", "kannada", "bengali", "marathi", "punjabi", "gujarati",
    "urdu", "english", "korean", "japanese", "chinese", "eng", "hin", "tam", "tel", "kor", "jap",
    "dual", "multi", "audio", "audios", "dub", "dubbed", "org", "original", "esub", "esubs", "msub",
    "msubs", "sub", "subs", "subbed", "nf", "netflix", "amzn", "amazon", "zee5", "hs", "dsnp",
    "hotstar", "jc", "jiocinema", "jiohotstar", "sonyliv", "mx", "altbalaji", "ullu", "voot",
    "web", "dl", "webdl", "webrip", "hdrip", "bluray", "brrip", "bdrip", "dvdrip", "hdtv", "hdts",
    "hdtc", "hdcam", "camrip", "cam", "predvd", "webseries", "series", "complete",
    "episodes", "episode", "added", "hq", "uncut", "unrated", "proper", "repack", "4k", "uhd",
    "2160p", "1080p", "720p", "480p", "360p", "x264", "x265", "h264", "h265", "hevc", "10bit",
    "aac", "ddp", "dd", "atmos", "download", "and", "with",
}
# Release words that can also end a real title.
_TITLE_LIKE_TAIL_WORDS = {
    "hindi", "tamil", "telugu", "malayalam", "kannada", "bengali", "marathi", "punjabi", "gujarati",
    "urdu", "english", "korean", "japanese", "chinese", "original", "series", "complete", "cam", "sub", "proper",
}
_SEASON_TAIL_WORDS = {"season", "seasons", "s", "ep", "eps", "vol", "volume", "part", "chapter"}


def _release_tail_start(text, series=False):
    """Index where a trailing run of release words begins (see
    _RELEASE_TAIL_WORDS), or None. Season markers ("Season 01", "S04") only
    count for series: "Open Season 2" is a film's title. The run must hold
    at least one release word, so a bare number or year is never cut."""
    tokens = list(re.finditer(r"[^\W_]+", text))
    start = first = None
    strong = False
    for i in range(len(tokens) - 1, 0, -1):
        word = tokens[i].group(0).lower()
        if word == "series" and tokens[i - 1].group(0).lower() == "the":
            break  # "Name: The Series (Season 1) Hindi 720p"
        if word in _RELEASE_TAIL_WORDS or re.fullmatch(r"\d{3,4}p|\d+(?:gb|mb)|ddp?\d*|h26[45]", word):
            strong = True
        elif re.fullmatch(r"(?:19|20)\d{2}", word):
            pass
        elif strong and re.fullmatch(r"(?:s\d{1,2})?e\d{1,3}", word):
            pass  # "[E19 Added]", also on a show listed as a movie
        elif strong and word in ("show", "shows") and tokens[i - 1].group(0).lower() == "tv":
            pass  # "Hindi TV-Show 1080p"; a lone "Show" can be the title's
        elif strong and word == "tv" and i + 1 < len(tokens) and tokens[i + 1].group(0).lower() in ("show", "shows"):
            pass
        elif series and (word in _SEASON_TAIL_WORDS or re.fullmatch(r"s\d{1,2}(?:e\d{1,3})?|e\d{1,3}|\d{1,2}", word)):
            pass
        else:
            break
        start, first = tokens[i].start(), i
    if start is None or not strong:
        return None
    # One such word right before the year is the title's: "Johnny English
    # (2003) Hindi 720p". The release words are those after the year.
    if (first + 1 < len(tokens) and tokens[first].group(0).lower() in _TITLE_LIKE_TAIL_WORDS
            and re.fullmatch(r"(?:19|20)\d{2}", tokens[first + 1].group(0))):
        if first + 2 >= len(tokens):
            return None  # "Johnny English (2003)": no release words at all
        start = tokens[first + 1].start()
    # Take an opening bracket or separator that led into the run with it.
    while start > 0 and text[start - 1] in " ([{-–—|:._,+":
        start -= 1
    return start if start > 0 else None


def clean_media_title(raw_title, media_type=None):
    """Extract a clean display title and optional 4-digit release year from a catalog title."""
    text = str(raw_title or "").strip()
    if not text:
        return "", None
    text = re.sub(r"^\s*download\s+", "", text, flags=re.IGNORECASE) or text
    # "| Full Movie", "Full Series": release phrases, not title words.
    text = re.sub(r"[\s|:–—-]*\bfull\s+(?:movie|series|web\s*series)\b", " ", text,
                  flags=re.IGNORECASE).strip() or text
    series = str(media_type or "").lower() in ("series", "tv", "anime", "show")
    tail_year = None
    cut = _release_tail_start(text, series)
    if cut:
        # A year in the cut run is still the release year.
        tail_years = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text[cut:])
        tail_year = tail_years[0] if tail_years else None
        text = text[:cut].rstrip(" ([{-–—|:._,+")
    # Drop leading tags first; a tag left in place would be cut in half by the
    # edge stripping below ("[18+] Title (2023) …" became "18+] Title").
    untagged = _LEADING_TAGS_RE.sub("", text).strip()
    if untagged:
        text = untagged
    # And trailing ones: "Thiruchitrambalam [Hindi]" searched TMDb with the
    # tag, found nothing, and IMDb-only addons were never asked.
    text = _strip_trailing_tags(text) or text
    year_match = re.search(r"[\s(\[-]*((?:19|20)\d{2})[\s)\]-]*$", text)
    if not year_match:
        # Scraper slugs often put the year before release labels rather than at
        # the very end (e.g. "Title 2026 English Short Film 720p HDRip").
        # Use the last embedded year so the release tail cannot become part of
        # the title sent to metadata and stream matching.
        release_tail_marker = re.compile(
            r"\b(?:short\s+film|web\s+series|english|hindi|dual\s+audio|"
            r"dubbed|subbed|hdrip|web-?dl|webrip|bluray|blu-ray|2160p|1080p|"
            r"720p|480p|4k|x264|x265|h\.?265|h\.?264|aac|hevc)\b",
            re.IGNORECASE,
        )
        embedded_years = [
            match for match in re.finditer(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text)
            if (
                match.start(1) > 0
                and release_tail_marker.search(text[match.end(1):])
            )
        ]
        if embedded_years:
            year_match = embedded_years[-1]
    extracted_year = year_match.group(1) if year_match else None
    clean_name = text
    if year_match:
        clean_name = text[:year_match.start(1)].rstrip(" .-_([").lstrip(" .-_")
    clean_name = re.sub(
        r"\s*(?:\b(?:4k|2160p|1080p|720p|480p|hdrip|web-?dl|webrip|bluray|dual audio|hindi dubbed)\b.*)$",
        "",
        clean_name,
        flags=re.IGNORECASE,
    ).rstrip(" .-_([").lstrip(" .-_")
    if series:
        # "Stranger Things – Season 5", "The Family Man Season 3", "Gullak
        # (Season 1 – 4)", "Panchayat S01-S03": the seasons are the show's,
        # not its title.
        clean_name = re.sub(
            r"\s*(?:[-–—:|]\s*)?[(\[]?\s*(?<![\w'’])(?:seasons?\s*|s)\d{1,2}"
            r"(?:\s*(?:[-–—&,+]|\bto\b|\band\b)\s*(?:seasons?\s*|s)?\d{1,2})*\s*[)\]]?\s*$",
            "", clean_name, flags=re.IGNORECASE).strip() or clean_name
        clean_name = clean_name.rstrip(" •") or clean_name  # "Show • S1"
    year = extracted_year or tail_year
    if series and year:
        # Next to "Season 3" the year is that season's, not the show's
        # (The Family Man started in 2019): TMDb's year check would fail.
        seasons = [int(n) for n in re.findall(r"\b(?:season\s*|s)(\d{1,2})\b", str(raw_title), re.IGNORECASE)]
        if seasons and max(seasons) > 1:
            year = None
    return (clean_name or text), year


def _extract_quality(text):
    """Extract video quality label and numeric rank from text. Hoisted to avoid re-creation per stream."""
    t = str(text).lower()
    if "2160p" in t or re.search(r'\b4k\b', t): return "4K", 4
    if "1080p" in t or re.search(r'\b1080\b', t): return "1080p", 3
    if "720p" in t or re.search(r'\b720\b', t): return "720p", 2
    if "480p" in t or re.search(r'\b480\b', t): return "480p", 1
    if "360p" in t or re.search(r'\b360\b', t): return "360p", 0
    # Non-standard labels: an explicit "WIDTHxHEIGHT", or a cropped height such
    # as "1600p"/"800p"/"534p" from widescreen (2.4:1) HLS variants.
    m = _RE_RESOLUTION_WXH.search(t)
    if m:
        return quality_from_resolution(int(m.group(1)), int(m.group(2)))
    m = _RE_ODD_HEIGHT_P.search(t)
    if m:
        return quality_from_resolution(0, int(m.group(1)))
    return None, 0


_RE_RESOLUTION_WXH = re.compile(r'(?<!\d)([1-9]\d{2,3})\s*[x×]\s*([1-9]\d{2,3})(?!\d)')


_RE_ODD_HEIGHT_P = re.compile(r'(?<![\d.])([1-9]\d{2,3})p\b')


_STANDARD_HEIGHTS = {2160: ("4K", 4), 1440: ("1440p", 3), 1080: ("1080p", 3), 720: ("720p", 2),
                     576: ("480p", 1), 480: ("480p", 1), 360: ("360p", 0), 240: ("360p", 0)}


def quality_from_resolution(width, height):
    """Map a video size to a standard quality tier.

    Widescreen films are cropped vertically (3840x1600, 1920x800, 1280x534),
    so the width decides the tier. With only a non-standard height, assume a
    2.4:1 frame to recover the width.
    """
    width, height = int(width or 0), int(height or 0)
    if not width and height in _STANDARD_HEIGHTS:
        return _STANDARD_HEIGHTS[height]
    if not width:
        width = int(round(height * 2.4))
    if width >= 3200 or height >= 1800:
        return "4K", 4
    if width >= 1700 or height >= 1000:
        return "1080p", 3
    if width >= 1100 or height >= 650:
        return "720p", 2
    if width >= 700 or height >= 420:
        return "480p", 1
    if width > 0 or height > 0:
        return "360p", 0
    return None, 0


def _tokenize_strict_title_words(text: str) -> list[str]:
    """Tokenize a direct-stream title with case folding and Unicode letters."""
    if not text:
        return []
    unescaped = html.unescape(str(text))
    nfkc = unicodedata.normalize("NFKC", unescaped).casefold()
    decomposed = unicodedata.normalize("NFKD", nfkc)
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    normalized = re.sub(r"[\'\u2018\u2019\u02bc\u2032`]", "", without_marks)
    normalized = normalized.replace("&", " and ").replace("+", " plus ").replace("#", " sharp ")
    return canon_words(re.findall(r"[^\W_]+", normalized, flags=re.UNICODE))


def strict_stream_title_matches(target_title, candidate_title, extra_ignored_words=None):
    """Return True when a stream title starts with every requested title token in order.

    Punctuation is normalized consistently, so ``Kill Me, Heal Me`` matches
    the same words separated by dots or hyphens. Meaningful ``+``, ``#``, and
    ``&`` marks are retained as words to avoid collisions such as C++ and C#.
    Provider labels and release metadata may precede the title; arbitrary title
    words may not.
    """
    target_words = _tokenize_strict_title_words(target_title)
    if not target_words or not candidate_title:
        return False

    protected_words = set(target_words)
    ignored_words = _provider_prefix_words() | _RELEASE_DESCRIPTOR_WORDS | MOVIE_STOP_WORDS
    if extra_ignored_words:
        if isinstance(extra_ignored_words, str):
            extra_ignored_words = [extra_ignored_words]
        for word in extra_ignored_words:
            ignored_words.update(_tokenize_strict_title_words(word))
    ignored_words -= protected_words

    def _is_prefix_noise(text):
        tokens = _tokenize_strict_title_words(text)
        return bool(tokens) and all(
            _is_title_noise_token(token, ignored_words)
            or re.fullmatch(r"(?:s|e)\d{1,3}|\d{1,2}x\d{1,3}", token)
            for token in tokens
        )

    raw = unicodedata.normalize("NFKC", html.unescape(str(candidate_title))).strip()
    # Providers sometimes put the release name in one side of a UI separator.
    # Check each segment independently, but only strip recognized provider or
    # metadata prefixes from a segment.
    segments = [raw]
    pipe_parts = [part.strip() for part in re.split(r"[|•]", raw) if part.strip()]
    prefix_is_metadata = True
    for index, part in enumerate(pipe_parts):
        if index == 0:
            continue
        prefix_is_metadata = prefix_is_metadata and _is_prefix_noise(pipe_parts[index - 1])
        if prefix_is_metadata:
            segments.append(part)

    for segment in segments:
        text = segment
        # Remove only bracketed tags that are known provider/quality metadata;
        # a title itself may legitimately be enclosed in brackets.
        while True:
            tag_match = re.match(r"^\[([^\]]+)\]\s*(.*)$", text)
            if not tag_match or not _is_prefix_noise(tag_match.group(1)):
                break
            text = tag_match.group(2).strip()

        text = re.sub(r"^[^\w\[(]+", "", text, flags=re.UNICODE).strip()
        for _ in range(5):
            prefix_match = re.match(r"^([^:|•\-–—]+?)\s*(?:[:|•\-–—])\s*(.+)$", text)
            if not prefix_match or not _is_prefix_noise(prefix_match.group(1)):
                break
            text = prefix_match.group(2).strip()

        words = _tokenize_strict_title_words(text)
        while words and words[0] not in protected_words and (
            _is_title_noise_token(words[0], ignored_words)
            or re.fullmatch(r"(?:s|e)\d{1,3}|\d{1,2}x\d{1,3}", words[0])
        ):
            words.pop(0)
        joined_target = "".join(target_words)
        joined_prefix = False
        for token_count in range(1, len(words) + 1):
            if "".join(words[:token_count]) == joined_target:
                joined_prefix = True
                break
        if (
            words[:len(target_words)] == target_words
            or joined_prefix
            or (words and re.fullmatch(re.escape(joined_target) + r"\d+", words[0]))
        ):
            return True

    return False


# --- One verdict per stream ---------------------------------------------------
#
# Every place that asks "is this stream the requested movie?" goes through
# movie_stream_verdict(): the stream is judged once (classify_movie_stream) and
# the verdict is kept on the stream dict, keyed by the title and year it was
# judged for. Filters, the details page and playback read it instead of each
# re-running their own variant of the checks.

TITLE_VERDICT_KEY = "_title_verdict"


def _verdict_key(target_title, expected_year, strict):
    words = _tokenize_strict_title_words(target_title or "")
    return f"{' '.join(words)}|{str(expected_year or '')[:4]}|{'strict' if strict else 'evidence'}"


def stream_names(stream):
    """(file names, display labels) of a stream for title matching. File
    names are the actual file: the URL path or its download parameter, the
    behaviorHints file name, the stream's filename. Opaque ids are left out."""
    files, labels = [], []
    hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    url = stream.get("url") or stream.get("externalUrl") or stream.get("magnet")
    # YouTube results carry a made-up file name ("<searched title> (year).mp4");
    # only the video's own title says what it is.
    youtube = bool(stream.get("is_youtube") or stream.get("ytId")
                   or re.search(r"(?:youtube\.com|youtu\.be|googlevideo\.com)", str(url or ""), re.I))
    for value in (get_stream_url_filename(url), hints.get("filename"), hints.get("videoFilename"),
                  None if youtube or stream.get("filename_from_label") else stream.get("filename")):
        if isinstance(value, str) and value.strip() and not is_opaque_identifier(value) and value not in files:
            files.append(value)
    for key in ("stream_title", "title", "description", "name"):
        value = stream.get(key)
        if isinstance(value, str) and value.strip() and value not in labels:
            labels.append(value)
    return files, labels


def classify_movie_stream(stream, target_title, expected_year=None, strict=False):
    """(verdict, proof) for one movie stream, by the rule in title_match:

    a release name names this film when its release title (the words before
    the first year/quality/source tag, or one of its alternative names: "Начало
    / Inception (2010)", "Incepcja - Inception") equals the film's title. File
    names decide when one is conclusive; display labels only otherwise.

    verdict is MATCH_MISMATCH or MATCH_UNKNOWN. proof is True when a file
    name shows the other film (mirrors of that file are dropped too).
    strict (raw addon/plugin results, as they arrive): direct links not found
    by IMDb/TMDB ID must name the film somewhere, so title-search guesses
    that do not say which film they are stay out.
    """
    if not isinstance(stream, dict) or not target_title:
        return MATCH_UNKNOWN, False
    if stream.get("own_page"):
        # From the opened catalog card's own page on its plugin: that page is
        # this title, whatever the host calls the file.
        return MATCH_UNKNOWN, False
    from . import title_match
    files, labels = stream_names(stream)
    addon_names = stream.get("addon_names") or []
    if isinstance(addon_names, str):
        addon_names = [addon_names]
    providers = [p for p in (stream.get("addon_name"), *addon_names) if isinstance(p, str)]
    if isinstance(stream.get("name"), str):
        # Stremio streams use `name` for "Provider quality" ("<Addon> 1080p").
        providers.append(stream["name"])
    from .provider_words import stream_provider_words
    providers.extend(stream_provider_words(stream))
    verdict, from_file = title_match.judge_stream(files, labels, target_title, expected_year, providers)
    if verdict == title_match.OTHER and stream.get("filename_from_label") and title_match.judge_stream(
            [*files, stream.get("filename") or ""], labels, target_title, expected_year, providers)[0] == title_match.MATCH:
        # A label in the file name's place proves no other film, but it does
        # confirm this one against a link that ends in "a.mp4".
        return MATCH_UNKNOWN, False
    if verdict == title_match.OTHER:
        if not from_file and (stream.get("id_source") or stream.get("id_lookup")) and _asked_by_id(stream) \
                and not title_match.states_other_year(labels, target_title, expected_year):
            # The ID says which film it is; the label's words are a server's
            # name ("Server A"), its languages or the film's name elsewhere.
            return MATCH_UNKNOWN, False
        return MATCH_MISMATCH, from_file
    # Asked for by ID: a label that omits the film's title (verdict ==
    # UNKNOWN) without naming another film is kept.
    if (strict and verdict != title_match.MATCH and not is_torrent_stream(stream)
            and not _asked_by_id(stream)):
        return MATCH_MISMATCH, False
    return MATCH_UNKNOWN, False


@functools.lru_cache(maxsize=256)
def split_post_title(title, media_type=None):
    """(title, year) of a catalog post named after its release ("Film (2011)
    Dual Audio 480p [400MB] | 720p"). A title with no such tail is returned as
    it is, with no year: "Blade Runner 2049" keeps its number."""
    text = str(title or "").strip()
    series = str(media_type or "").lower() in ("series", "tv", "anime", "show")
    if _release_tail_start(text, series) is None:
        return text, None
    clean, year = clean_media_title(text, media_type)
    return (clean, year) if clean else (text, None)


# What only a release name has. A language or "Series" alone can end a real
# title: "Johnny English", "2gether: The Series".
_RELEASE_EVIDENCE_RE = re.compile(
    r"\b(?:\d{3,4}p|4k|uhd|web-?dl|web-?rip|hd-?rip|blu-?ray|br-?rip|bd-?rip|dvd-?rip|hdtv|hdts|hdtc|hdcam|"
    r"camrip|x26[45]|h\.?26[45]|hevc|10bit|esubs?|dubbed|(?:dual|multi)[ -]audio|web[ -]?series|"
    r"s\d{1,2}(?:e\d{1,3})?|\d+(?:\.\d+)?\s?[gm]b)\b"
    r"|[\[(]\s*seasons?\s*\d|[\[{(][^\])}]*\b(?:hindi|tamil|telugu|malayalam|kannada|bengali|marathi|punjabi|"
    r"gujarati|urdu|english|korean|japanese|chinese)\b[^\])}]*[\])}]", re.IGNORECASE)


def display_title(item):
    """A catalog item's title as shown on cards and the Home banner: a post
    name without its release words ("Show (Season 2) Hindi 1080p | 720p" is
    "Show"). Live channels keep theirs: "Sports 1 Hindi" is the channel's name."""
    title = str(item.get("title") or item.get("name") or "")
    kind = str(item.get("type") or item.get("media_type") or "").lower()
    if not _RELEASE_EVIDENCE_RE.search(title):
        return title
    if kind in ("tv", "channel", "channels", "live", "radio", "iptv"):
        # Some catalogs type series "tv"; those carry a title's id.
        if not str(item.get("id") or item.get("imdb_id") or "").startswith(("tt", "tmdb:", "imdb:", "tvdb:")):
            return title
    return split_post_title(title, kind)[0]


def movie_stream_verdict(stream, target_title, expected_year=None, strict=False):
    """The stream's verdict for this title and year, judged once and cached."""
    if not isinstance(stream, dict) or not target_title:
        return MATCH_UNKNOWN
    # Before its details are in, a card's title can be a whole post name,
    # whose release words no stream of the film has.
    target_title, post_year = split_post_title(str(target_title), "movie")
    expected_year = expected_year or post_year
    key = _verdict_key(target_title, expected_year, strict)
    cached = stream.get(TITLE_VERDICT_KEY)
    if isinstance(cached, dict) and cached.get("key") == key:
        return cached.get("verdict", MATCH_UNKNOWN)
    verdict, proof = classify_movie_stream(stream, target_title, expected_year, strict)
    stream[TITLE_VERDICT_KEY] = {"key": key, "verdict": verdict, "proof": proof}
    return verdict


def filter_movie_streams(streams, target_title, expected_year=None, strict=False):
    """(kept, rejected): streams judged to be another film are rejected, and so
    are other mirrors (same provider, same exact size) of a file proven to be
    another film."""
    if not target_title:
        return list(streams or []), []
    kept, rejected = [], []
    for stream in streams or []:
        if isinstance(stream, dict) and movie_stream_verdict(stream, target_title, expected_year, strict) == MATCH_MISMATCH:
            rejected.append(stream)
        else:
            kept.append(stream)
    proven = [s for s in rejected if (s.get(TITLE_VERDICT_KEY) or {}).get("proof")]
    if proven:
        survivors = drop_same_file_siblings(kept, proven)
        key = _verdict_key(target_title, expected_year, strict)
        for stream in kept:
            if stream not in survivors and isinstance(stream, dict):
                stream[TITLE_VERDICT_KEY] = {"key": key, "verdict": MATCH_MISMATCH, "proof": False,
                                            "mirror_of_wrong_file": True}
                rejected.append(stream)
        kept = survivors
    return kept, rejected


_CANONICAL_ID_PATTERNS = (
    ("imdb", re.compile(r"^(?:imdb:)?tt\d+", re.IGNORECASE)),
    ("tmdb", re.compile(r"^tmdb:\d+", re.IGNORECASE)),
    ("tvdb", re.compile(r"^tvdb:\d+", re.IGNORECASE)),
    ("kitsu", re.compile(r"^kitsu:\d+", re.IGNORECASE)),
    ("mal", re.compile(r"^mal:\d+", re.IGNORECASE)),
    ("anilist", re.compile(r"^anilist:\d+", re.IGNORECASE)),
    ("anidb", re.compile(r"^anidb:\d+", re.IGNORECASE)),
)


def canonical_id_kind(item_id):
    """Return the metadata database an ID belongs to ("imdb", "tmdb", ...), or "".

    Provider-encoded IDs (e.g. "bolly:m:...", "dsx:...") are not canonical: they
    name a page on one site, not a title in a shared database.
    """
    value = str(item_id or "").strip()
    for kind, pattern in _CANONICAL_ID_PATTERNS:
        if pattern.match(value):
            return kind
    return ""


def stream_full_title_match(stream, target_title):
    """True when the stream's release text names the full requested title."""
    if not isinstance(stream, dict) or not target_title:
        return False
    candidates = []
    url = stream.get("url") or stream.get("externalUrl") or stream.get("magnet")
    url_filename = get_stream_url_filename(url)
    if url_filename and not is_opaque_identifier(url_filename):
        candidates.append(url_filename)
    hints = stream.get("behaviorHints") or {}
    if isinstance(hints, dict):
        candidates.extend(hints.get(k) for k in ("filename", "videoFilename"))
    for field_name in ("filename", "stream_title", "title", "description", "name"):
        candidates.append(stream.get(field_name))
    provider_words = [n for n in (stream.get("addon_names") or []) if isinstance(n, str)]
    if isinstance(stream.get("addon_name"), str):
        provider_words.append(stream["addon_name"])
    from .provider_words import host_words
    provider_words.extend(host_words(stream.get("url")))
    seen = set()
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.strip() or candidate in seen:
            continue
        seen.add(candidate)
        for line in [ln.strip() for ln in candidate.splitlines() if ln.strip()] or [candidate]:
            for part in re.split(r"\s+[-–]\s+|\s*•\s*", line):
                if part and strict_stream_title_matches(target_title, part, extra_ignored_words=provider_words):
                    return True
    return False


def stream_trust_key(stream):
    """Rank how safely a stream is tied to the requested title, best first.

    1. The provider whose catalog card was opened (its own card, no guessing).
    2. Custom plugins that look titles up strictly by IMDb/TMDB ID.
    3. Providers whose catalog is keyed by IMDb/TMDB IDs, queried by that ID.
    4. Any other result looked up by IMDb/TMDB/other database ID.
    5. Results whose release text names the full title.
    6. Everything else (title-searched sources with no title evidence).
    Title-searching custom plugins are never raised above ID-based results:
    a name search can return a different film with the same name. They only
    lead within their own tier (5 or 6). Each later criterion only breaks
    ties of the earlier ones.
    """
    if not isinstance(stream, dict):
        return (0, 0, 0, 0, 0, 0)
    is_custom = bool(stream.get("is_custom_plugin"))
    id_based = bool(stream.get("id_lookup") or stream.get("id_source"))
    return (
        1 if stream.get("from_opened_catalog") else 0,
        1 if (is_custom and stream.get("id_lookup")) else 0,
        1 if (stream.get("catalog_backed") and id_based) else 0,
        1 if id_based else 0,
        1 if stream.get("title_match") else 0,
        1 if is_custom else 0,
    )


_ACCOUNT_NOTICE_RE = re.compile(
    r"\b(?:invalid|expired|missing)\b.{0,40}\b(?:api ?key|token|account|config)", re.IGNORECASE | re.DOTALL)


def _asked_by_id(stream):
    """Whether a stream answers a question by IMDb/TMDB ID, which proves the
    title when its label does not name it ("1080p · MP4"): from a plugin
    looking titles up by ID, or a Stremio addon asked with one (id_source).
    Not an addon's "Invalid API key" clip, which it sends for any ID."""
    if stream.get("id_lookup") or (stream.get("is_nuvio_plugin") and stream.get("plugin_scraper_tmdb_id")):
        return True
    return bool(stream.get("id_source")) and not _ACCOUNT_NOTICE_RE.search(
        " ".join(str(stream.get(key) or "") for key in ("name", "title", "description")))


def strict_stream_title_mismatch(stream, target_title, own_page=False):
    """Return MATCH_MISMATCH when a direct stream exposes a different title.

    Opaque URLs and provider/quality-only labels remain unknown. Torrent streams
    are deliberately excluded so their existing matching and retrieval path is
    unchanged. ``own_page``: the stream comes from the opened card's own page,
    where a label naming only the provider and file host is no other title.
    """
    if not isinstance(stream, dict) or not target_title or is_torrent_stream(stream):
        return MATCH_UNKNOWN
    if _asked_by_id(stream):
        # Found by IMDb/TMDB ID: the ID proves the film, so a label without the
        # title (e.g. "Auto | <Provider>") is not evidence of a different one.
        # match_stream_to_movie still rejects explicitly different titles/years.
        return MATCH_UNKNOWN

    provider_words = set()
    addon_names = stream.get("addon_names") or []
    if isinstance(addon_names, str):
        addon_names = [addon_names]
    for value in (stream.get("addon_name"), *addon_names):
        if isinstance(value, str) and value:
            provider_words.update(_tokenize_strict_title_words(value))
    if not provider_words and isinstance(stream.get("name"), str):
        # Some Stremio streams use `name` only for a provider/quality label.
        # Prefer explicit provider fields when present, since custom scrapers
        # also use `name` for the actual movie or episode title.
        provider_words.update(_tokenize_strict_title_words(stream["name"]))
    from .provider_words import name_label_words, own_page_label_words
    provider_words |= name_label_words(stream.get("name"))
    if own_page:
        provider_words |= own_page_label_words(
            stream.get("name"), [n for n in (stream.get("addon_name"), *addon_names) if isinstance(n, str)])
    target_words = set(_tokenize_strict_title_words(target_title))
    provider_words -= target_words

    candidates = []
    url = stream.get("url") or stream.get("externalUrl") or stream.get("magnet")
    url_filename = get_stream_url_filename(url)
    if url_filename and not is_opaque_identifier(url_filename):
        candidates.append((url_filename, True))

    hints = stream.get("behaviorHints") or {}
    if isinstance(hints, dict):
        for key in ("filename", "videoFilename"):
            value = hints.get(key)
            if isinstance(value, str) and value.strip():
                candidates.append((value, True))
    if isinstance(stream.get("filename"), str) and stream.get("filename").strip():
        candidates.append((stream.get("filename"), True))
    for field_name in ("stream_title", "title", "description", "name"):
        value = stream.get(field_name)
        if isinstance(value, str) and value.strip():
            candidates.append((value, False))

    ignored_words = (
        _provider_prefix_words(stream)
        | _RELEASE_DESCRIPTOR_WORDS
        | MOVIE_STOP_WORDS
        | provider_words
    ) - target_words
    has_title_evidence = False
    checked_candidates = set()
    matched_title = False
    for candidate, authoritative in candidates:
        if candidate in checked_candidates or is_opaque_identifier(candidate):
            continue
        checked_candidates.add(candidate)

        lines = [line.strip() for line in candidate.splitlines() if line.strip()]
        title_forms = lines[:]
        if len(lines) >= 2:
            title_forms.append(" ".join(lines[:2]))
        for form in title_forms:
            if strict_stream_title_matches(target_title, form, extra_ignored_words=provider_words):
                matched_title = True
                continue
            words = _tokenize_strict_title_words(form)
            core_words = [
                word for word in words
                if not _is_title_noise_token(word, ignored_words)
                and not re.fullmatch(r"(?:s|e)\d{1,3}|\d{1,2}x\d{1,3}", word)
            ]
            if core_words:
                has_title_evidence = True
                if authoritative:
                    return MATCH_MISMATCH

    if matched_title:
        return MATCH_UNKNOWN
    return MATCH_MISMATCH if has_title_evidence else MATCH_UNKNOWN


_STREAM_ADULT_MARKERS_RE = re.compile(
    r"(?<![a-z0-9])(18\+|xxx+|porn\w*|erotic\w*|softcore|hentai|brazzers|bangbros|onlyfans|"
    r"ullu|hotshots?|primeshots|kooku|nuefliks|hotx|besharams|triflicks|neonx|voovi|"
    r"hot\s+web\s*series|uncut\s+(?:web\s*series|short\s*film)|adult\s+(?:movie|film|video|web\s*series))(?![a-z0-9])",
    re.I,
)


def stream_has_adult_markers(stream):
    """True when a stream's own name, release title, filename or link marks it as adult content."""
    if not isinstance(stream, dict):
        return False
    bh = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    texts = (
        stream.get("name"), stream.get("title"), stream.get("stream_title"), stream.get("description"),
        stream.get("filename"), bh.get("filename"), bh.get("videoFilename"),
        get_stream_url_filename(stream.get("url") or stream.get("externalUrl") or stream.get("magnet")),
    )
    return any(
        isinstance(t, str) and _STREAM_ADULT_MARKERS_RE.search(t.replace(".", " ").replace("_", " ").replace("-", " "))
        for t in texts
    )


# --- Release language vs. the film's original language ------------------------

# Full language words in release names, as ISO 639-1 codes. Three-letter
# abbreviations ("mal", "tam") are left out: they clash with title words.
_RELEASE_LANGUAGE_WORDS = {
    "korean": "ko", "japanese": "ja", "chinese": "zh", "mandarin": "zh", "cantonese": "zh",
    "thai": "th", "indonesian": "id", "vietnamese": "vi", "filipino": "tl", "tagalog": "tl",
    "tamil": "ta", "telugu": "te", "malayalam": "ml", "kannada": "kn", "bengali": "bn",
    "marathi": "mr", "punjabi": "pa", "gujarati": "gu", "hindi": "hi", "urdu": "ur",
    "english": "en", "french": "fr", "spanish": "es", "german": "de", "italian": "it",
    "portuguese": "pt", "russian": "ru", "turkish": "tr", "arabic": "ar", "persian": "fa",
    "polish": "pl", "dutch": "nl", "swedish": "sv", "danish": "da", "norwegian": "no",
    "finnish": "fi", "greek": "el", "hebrew": "he", "czech": "cs", "hungarian": "hu",
    "romanian": "ro", "ukrainian": "uk",
}
# Indian languages dub each other routinely, often without saying "dubbed".
_INDIAN_LANGUAGES = {"hi", "ta", "te", "ml", "kn", "bn", "mr", "pa", "gu", "ur"}
# Tags that are as often a dub as the original: never proof of another film.
_DUB_PRONE_LANGUAGES = {"en", "hi"}
_RE_DUB_OR_SUB_MARKER = re.compile(
    r"\b(?:dub|dubs|dubbed|dual|multi|audios?|sub|subs|subbed|esubs?|subtitles?|vostfr|"
    r"latino|castellano|doblad[oa]|dublad[oa]|legendad[oa])\b", re.IGNORECASE)


def stream_language_mismatch(stream, original_language, addon_name=""):
    """The language a movie stream's release name tags when it shows another
    film than the one asked for, else "".

    A release tagged with a language the film was not made in, and not a
    dub, is a same-name film from elsewhere: "Oh.My.Ghost.2022.KOREAN" is not
    the 2022 Tamil "Oh My Ghost". Kept: names that also tag the film's own
    language, dub / dual / multi-audio / subtitle releases, English and Hindi
    tags (often unmarked dubs), and one Indian language for another.
    """
    orig = str(original_language or "").strip().lower()[:2]
    if not isinstance(stream, dict) or not orig or stream.get("own_page"):
        return ""
    files, labels = stream_names(stream)
    addon_name = str(addon_name or stream.get("addon_name") or "")
    for text in files + labels:
        if addon_name:
            text = str(text).replace(addon_name, " ")  # "Spanish Films" names the addon, not the release
        name = re.sub(r"[._]+", " ", html.unescape(str(text)))
        if _RE_DUB_OR_SUB_MARKER.search(name):
            continue
        tagged = {_RELEASE_LANGUAGE_WORDS[w] for w in re.findall(r"[a-z]+", name.lower())
                  if w in _RELEASE_LANGUAGE_WORDS}
        if not tagged or orig in tagged:
            continue
        for lang in sorted(tagged):
            if lang in _DUB_PRONE_LANGUAGES:
                continue
            if lang in _INDIAN_LANGUAGES and orig in _INDIAN_LANGUAGES:
                continue
            return lang
    return ""
