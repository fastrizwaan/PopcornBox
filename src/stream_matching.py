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

"""Matching stream titles, filenames, years and episode markers against the requested title."""

import urllib.request
import urllib.parse
import urllib.error
import os
import re
import html
import unicodedata
from .stream_types import is_torrent_stream
from .romanization import canon_words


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
_SEASON_TAIL_WORDS = {"season", "seasons", "s", "ep", "eps", "vol", "volume", "part", "chapter"}


def _release_tail_start(text, series=False):
    """Index where a trailing run of release words begins (see
    _RELEASE_TAIL_WORDS), or None. Season markers ("Season 01", "S04") only
    count for series: "Open Season 2" is a film's title. The run must hold
    at least one release word, so a bare number or year is never cut."""
    tokens = list(re.finditer(r"[^\W_]+", text))
    start = None
    strong = False
    for i in range(len(tokens) - 1, 0, -1):
        word = tokens[i].group(0).lower()
        if word in _RELEASE_TAIL_WORDS or re.fullmatch(r"\d{3,4}p|\d+(?:gb|mb)|ddp?\d*|h26[45]", word):
            strong = True
        elif re.fullmatch(r"(?:19|20)\d{2}", word):
            pass
        elif series and (word in _SEASON_TAIL_WORDS or re.fullmatch(r"s\d{1,2}(?:e\d{1,3})?|e\d{1,3}|\d{1,2}", word)):
            pass
        else:
            break
        start = tokens[i].start()
    if start is None or not strong:
        return None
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
    # tag, found nothing, and IMDb-only addons (PenguPlay) were never asked.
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
    year = extracted_year or tail_year
    if series and year:
        # Next to "Season 3" the year is that season's, not the show's
        # (The Family Man started in 2019): TMDb's year check would fail.
        seasons = [int(n) for n in re.findall(r"\b(?:season\s*|s)(\d{1,2})\b", str(raw_title), re.IGNORECASE)]
        if seasons and max(seasons) > 1:
            year = None
    return (clean_name or text), year


def find_matching_file_index(files, season=None, episode=None, title=None, strict=False):
    if not files:
        return None

    def _get_fname(f):
        for key in ("path", "name", "filename"):
            val = f.get(key)
            if val:
                return val[0].lower() if isinstance(val, list) else str(val).lower()
        return ""

    video_exts = ('.mkv', '.mp4', '.avi', '.m4v', '.webm', '.ts')

    # 1. If season and episode are specified, try standard SxxExx and episode patterns
    if season is not None and episode is not None:
        try:
            s_num = int(season)
            ep_num = int(episode)
            patterns_priority = [
                rf"s{s_num:02d}e{ep_num:02d}\b",
                rf"s{s_num}e{ep_num}\b",
                rf"{s_num}x{ep_num:02d}\b",
                rf"{s_num}x{ep_num}\b",
            ]
            patterns_fallback = [
                rf"ep(?:isode)?[\s._-]*{ep_num:02d}\b",
                rf"ep(?:isode)?[\s._-]*{ep_num}\b",
                rf"(?:^|[\s._\-\[/]){ep_num:02d}(?:[\s._\-\]\/]|$)",
            ]
            for idx, f in enumerate(files):
                fname = _get_fname(f)
                if not any(fname.endswith(ext) for ext in video_exts): continue
                for p in patterns_priority:
                    if re.search(p, fname): return idx

            for idx, f in enumerate(files):
                fname = _get_fname(f)
                if not any(fname.endswith(ext) for ext in video_exts): continue
                for p in patterns_fallback:
                    if re.search(p, fname): return idx
        except (ValueError, TypeError):
            pass

    # 2. If episode title is provided (or collection movie title), match significant words
    if title and isinstance(title, str):
        clean_title = re.sub(r'[\(\)\[\]{}._\-:,!]', ' ', title).lower().strip()
        stop_words = {"the", "a", "an", "and", "or", "of", "in", "on", "at", "to", "for", "with", "part", "episode", "movie", "collection"}
        tokens = [w for w in clean_title.split() if len(w) >= 3 and w not in stop_words]
        if tokens:
            best_idx = None
            best_matches = 0
            for idx, f in enumerate(files):
                fname = _get_fname(f)
                if not any(fname.endswith(ext) for ext in video_exts): continue
                clean_fname = re.sub(r'[\(\)\[\]{}._\-:,!]', ' ', fname).lower()
                matches = sum(1 for t in tokens if re.search(rf"\b{re.escape(t)}\b", clean_fname))
                if matches > best_matches and (matches >= len(tokens) or matches >= 2):
                    best_matches = matches
                    best_idx = idx
            if best_idx is not None:
                return best_idx

    # 3. If only episode (part) number is provided (e.g. anime or collection part)
    if episode is not None:
        try:
            ep_num = int(episode)
            ep_patterns = [
                rf"\bpart[\s._-]*{ep_num}\b",
                rf"\bep(?:isode)?[\s._-]*{ep_num:02d}\b",
                rf"\bep(?:isode)?[\s._-]*{ep_num}\b",
                rf"(?:^|[\s._\-\[/]){ep_num:02d}(?:[\s._\-\]\/]|$)",
            ]
            for idx, f in enumerate(files):
                fname = _get_fname(f)
                if not any(fname.endswith(ext) for ext in video_exts): continue
                for p in ep_patterns:
                    if re.search(p, fname): return idx
        except (ValueError, TypeError):
            pass

    if strict:
        return None

    # Fallback: largest video file
    video_files = []
    for idx, f in enumerate(files):
        fname = _get_fname(f)
        if any(fname.endswith(ext) for ext in video_exts):
            size_list = f.get("size")
            size = size_list[0] if isinstance(size_list, list) else (int(size_list) if size_list is not None else 0)
            video_files.append((idx, size))
    if video_files:
        return max(video_files, key=lambda x: x[1])[0]

    return None


def find_episode_file_index(files, season, episode, strict=False):
    return find_matching_file_index(files, season=season, episode=episode, strict=strict)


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


MATCH_EXACT = 2


MATCH_SEASON_PACK = 1


MATCH_UNKNOWN = 0


MATCH_MISMATCH = -1


_RE_SXX_EXX = re.compile(
    r'\bS(\d{1,2})[\s._-]*E(\d{1,3})(?:[\s._-]*(?:E|[-~])(\d{1,3}))?\b',
    re.IGNORECASE
)


_RE_SEASON_EPISODE = re.compile(
    r'\bseason[\s._-]*(\d{1,2})[\s._-]*(?:episode|ep)[\s._-]*(\d{1,3})(?:[\s._-]*(?:-|to)[\s._-]*(\d{1,3}))?\b',
    re.IGNORECASE
)


_RE_NXMM = re.compile(
    r'(?<!\d)(\d{1,2})x(\d{1,3})(?:[\s._-]*[-~][\s._-]*(\d{1,3}))?(?!\d|p\b)',
    re.IGNORECASE
)


_RE_STANDALONE_EP = re.compile(
    r'\b(?:episode|ep)[\s._-]*(\d{1,3})(?:[\s._-]*(?:-|to)[\s._-]*(\d{1,3}))?\b',
    re.IGNORECASE
)


_RE_ANIME_EP = re.compile(
    r'(?:^|[\s_.-])-\s*(\d{1,3})(?:v\d)?(?:[\s_.-]*(?:-|~)\s*(\d{1,3}))?(?:[\s_.-]+(?:\[|\(|\d{3,4}p|web|bd|dvd|flac|aac|x264|x265|hevc|mkv|mp4)|\.mkv|\.mp4|$)',
    re.IGNORECASE
)


_RE_SEASON_PACK = re.compile(
    r'\b(?:season[\s._-]*(\d{1,2})|s(\d{1,2}))\b(?!\s*e\d)',
    re.IGNORECASE
)


def extract_stream_episode_info(text):
    """
    Extracts (season, episode_start, episode_end, is_season_pack) from text.
    Returns: (int or None, int or None, int or None, bool)
    """
    if not text:
        return None, None, None, False
    t = str(text)

    # 1. SxxExx
    m = _RE_SXX_EXX.search(t)
    if m:
        s = int(m.group(1))
        ep1 = int(m.group(2))
        ep2 = int(m.group(3)) if m.group(3) else None
        return s, ep1, ep2, False

    # 2. Season X Episode Y
    m = _RE_SEASON_EPISODE.search(t)
    if m:
        s = int(m.group(1))
        ep1 = int(m.group(2))
        ep2 = int(m.group(3)) if m.group(3) else None
        return s, ep1, ep2, False

    # 3. NxMM (e.g. 1x03)
    m = _RE_NXMM.search(t)
    if m:
        s = int(m.group(1))
        ep1 = int(m.group(2))
        ep2 = int(m.group(3)) if m.group(3) else None
        if s < 100 and ep1 < 1000:
            return s, ep1, ep2, False

    # 4. Standalone Ep/Episode
    m = _RE_STANDALONE_EP.search(t)
    if m:
        ep1 = int(m.group(1))
        ep2 = int(m.group(2)) if m.group(2) else None
        m_s = _RE_SEASON_PACK.search(t)
        s = int(m_s.group(1) or m_s.group(2)) if m_s else None
        return s, ep1, ep2, False

    # 5. Anime-style delimiter: " - 03 "
    m = _RE_ANIME_EP.search(t)
    if m:
        ep1 = int(m.group(1))
        ep2 = int(m.group(2)) if m.group(2) else None
        m_s = _RE_SEASON_PACK.search(t)
        s = int(m_s.group(1) or m_s.group(2)) if m_s else None
        return s, ep1, ep2, False

    # 6. Season Pack
    m = _RE_SEASON_PACK.search(t)
    if m:
        s = int(m.group(1) or m.group(2))
        return s, None, None, True

    return None, None, None, False


def get_stream_search_text(stream):
    """Collect all searchable text lines/filenames for a stream."""
    if not isinstance(stream, dict):
        return str(stream or "")
    parts = []
    for k in ("filename", "stream_title", "title", "name"):
        v = stream.get(k)
        if v and isinstance(v, str):
            parts.append(v)
    bh = stream.get("behaviorHints")
    if isinstance(bh, dict):
        for k in ("filename", "videoFilename"):
            v = bh.get(k)
            if v and isinstance(v, str):
                parts.append(v)
    raw_url = stream.get("url") or stream.get("externalUrl")
    if raw_url and isinstance(raw_url, str):
        try:
            unquoted = urllib.parse.unquote(raw_url.split("?")[0].split("#")[0])
            last_segment = unquoted.rstrip("/").rsplit("/", 1)[-1]
            if any(last_segment.lower().endswith(ext) for ext in [".mkv", ".mp4", ".avi", ".webm", ".m4v"]):
                parts.append(last_segment)
        except Exception:
            pass
    return " \n ".join(parts)


_RE_EXPLICIT_MOVIE_STREAM = re.compile(
    r"\b(?:full[\s._-]*movie|hindi[\s._-]*movie|malayalam[\s._-]*movie|tamil[\s._-]*movie|"
    r"telugu[\s._-]*movie|kannada[\s._-]*movie|hdcam|camrip|hdtc)\b",
    re.IGNORECASE,
)


def match_stream_to_episode(stream, target_season, target_episode, ep_title=None, series_title=None):
    """
    Evaluates whether a stream corresponds to the requested season and episode.
    Returns:
        MATCH_EXACT (2): Explicit match for target season and episode.
        MATCH_SEASON_PACK (1): Valid season pack containing target season (torrents only).
        MATCH_UNKNOWN (0): Ambiguous stream with no season or episode indicator.
        MATCH_MISMATCH (-1): Explicit indicator of a different episode or different season.
    """
    if target_season is None and target_episode is None:
        return MATCH_UNKNOWN

    try:
        t_season = int(target_season) if target_season is not None else 1
    except (ValueError, TypeError):
        t_season = 1

    try:
        t_episode = int(target_episode) if target_episode is not None else None
    except (ValueError, TypeError):
        t_episode = None

    if t_episode is None:
        return MATCH_UNKNOWN

    if series_title:
        ep_words = _tokenize_clean_words(ep_title) if ep_title else None
        if match_stream_to_movie(stream, target_title=series_title, extra_ignored_words=ep_words) == MATCH_MISMATCH:
            return MATCH_MISMATCH

    text = get_stream_search_text(stream)
    if not text.strip():
        return MATCH_UNKNOWN

    s, ep_start, ep_end, is_pack = extract_stream_episode_info(text)

    if s is None and ep_start is None and not is_pack and _RE_EXPLICIT_MOVIE_STREAM.search(text):
        return MATCH_MISMATCH

    # 1. Season mismatch check
    if s is not None and s != t_season:
        return MATCH_MISMATCH

    # 2. Season pack match
    if is_pack:
        is_http = stream.get("is_http") if isinstance(stream, dict) else False
        if is_http:
            return MATCH_UNKNOWN
        return MATCH_SEASON_PACK

    # 3. Explicit episode number matched
    if ep_start is not None:
        if ep_end is not None:
            if ep_start <= t_episode <= ep_end:
                return MATCH_EXACT
            else:
                return MATCH_MISMATCH
        else:
            if ep_start == t_episode:
                return MATCH_EXACT
            else:
                return MATCH_MISMATCH

    # 4. Episode title match (fallback when filename has no SxxExx but has episode title)
    if ep_title and isinstance(ep_title, str):
        clean_ep_title = ep_title.strip()
        if len(clean_ep_title) >= 4 and not re.match(r'^(?:episode|ep|part)\s*\d+$', clean_ep_title, re.IGNORECASE):
            norm_title = re.sub(r'[^a-zA-Z0-9]+', ' ', clean_ep_title).lower().strip()
            norm_text = re.sub(r'[^a-zA-Z0-9]+', ' ', text).lower()
            if norm_title and norm_title in norm_text:
                return MATCH_EXACT

    return MATCH_UNKNOWN


def get_stream_url_filename(url):
    """Extract file name from URL last path segment or magnet dn parameter."""
    if not url or not isinstance(url, str):
        return ""
    if url.startswith("magnet:"):
        try:
            parsed = urllib.parse.parse_qs(url.split("?", 1)[-1])
            dn = parsed.get("dn", [None])[0]
            if dn:
                return dn
        except Exception:
            pass
        return ""
    exts = (".mkv", ".mp4", ".avi", ".webm", ".m4v", ".ts", ".iso", ".mov", ".flv", ".wmv")
    try:
        # Only the path: a host such as "pixel.hubcloud.mov" is not a file
        # name, though it ends in ".mov" (it used to be read as one, and
        # every link on that host counted as naming another film).
        path = urllib.parse.urlsplit(url).path
        unquoted = urllib.parse.unquote(path)
        if "%" in unquoted:
            unquoted = urllib.parse.unquote(unquoted)
        last_seg = unquoted.rstrip("/").rsplit("/", 1)[-1]
        if last_seg and any(last_seg.lower().endswith(ext) for ext in exts):
            return last_seg
    except Exception:
        pass
    # Signed CDN links (S3/R2 and the like) often have an opaque path but name
    # the real file in a download parameter:
    # ...?response-content-disposition=attachment; filename="Movie (2022) 720p.mkv"
    try:
        return query_filename(url, exts)
    except Exception:
        return ""


def same_file_signature(stream):
    """(provider, exact size) identifying one file a provider offers through
    several hosts, or None when the size is unknown. Mirrors of one upload
    share it: when one mirror names a different movie, the others hold the
    same file."""
    if not isinstance(stream, dict) or stream.get("is_torrent") or str(stream.get("url") or "").startswith("magnet:"):
        return None
    names = stream.get("addon_names") or [stream.get("addon_name")]
    provider = str((names[0] if names else "") or "").strip().lower()
    size = str(stream.get("size") or "").strip().lower()
    if not size:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(gb|mb|gib|mib)\b", str(stream.get("stream_title") or ""), re.I)
        size = f"{m.group(1)} {m.group(2).lower()}" if m else ""
    if not provider or not size:
        return None
    return provider, size


def drop_same_file_siblings(accepted, rejected):
    """``accepted`` without streams that share a same_file_signature with a
    ``rejected`` (different-movie) stream."""
    bad = {sig for sig in (same_file_signature(s) for s in rejected or []) if sig}
    if not bad:
        return list(accepted)
    return [s for s in accepted if same_file_signature(s) not in bad]


_FILENAME_IN_DISPOSITION_RE = re.compile(r"""filename\*?=(?:UTF-8'')?["']?([^"';]+)""", re.I)


def query_filename(url, exts=(".mkv", ".mp4", ".avi", ".webm", ".m4v", ".ts", ".mov")):
    """A video file name carried in a URL's query (content-disposition or a
    filename/name parameter), or ""."""
    query = urllib.parse.urlsplit(url).query
    if not query:
        return ""
    params = urllib.parse.parse_qs(query)
    candidates = []
    for key, values in params.items():
        lk = key.lower()
        for value in values:
            if "disposition" in lk:
                m = _FILENAME_IN_DISPOSITION_RE.search(urllib.parse.unquote(value))
                if m:
                    candidates.append(m.group(1))
            elif lk in ("filename", "file", "name", "title", "fn"):
                candidates.append(value)
    for cand in candidates:
        cand = urllib.parse.unquote(cand).strip().strip('"').rsplit("/", 1)[-1]
        if any(cand.lower().endswith(ext) for ext in exts):
            return cand
    return ""


GENERIC_STREAM_FILENAMES = {
    "master.m3u8", "index.m3u8", "playlist.m3u8", "manifest.mpd", "manifest.m3u8",
    "video.mp4", "stream.mp4", "stream.mkv", "play.m3u8", "tracks-v1a1.m3u8", "video.mkv"
}


def is_opaque_identifier(s):
    """Return True if string looks like an opaque hash, UUID, or pure numeric ID rather than a named release."""
    if not s or not isinstance(s, str):
        return True
    s_lower = s.lower().strip()
    if s_lower in GENERIC_STREAM_FILENAMES:
        return True
    if any(s_lower.startswith(p) for p in ("master.", "index.", "playlist.", "manifest.")):
        return True
    s_clean = s.rsplit(".", 1)[0]
    # Short random ids ("D4fr3.mp4", "x7Kq2") and short CDN asset codes
    # ("D0449.mp4", "V1234.mp4"): a few characters with no word separators name
    # no film. Without this they counted as another title.
    if len(s_clean) < 8 and not re.search(r"[\s._\-()\[\]]", s_clean) and (
        (re.search(r"[a-z]", s_clean) and re.search(r"[A-Z0-9]", s_clean))
        or re.fullmatch(r"[A-Z]{1,2}\d{3,}", s_clean)
    ):
        return True
    # Random host file codes ("1nn94nq0ikqgp9l.mp4", "4ddvmdn4bmv4pw.mp4" on
    # MixDrop): one run of letters and digits, digits scattered through it.
    # A real name keeps its digits together ("Sukumari2026", "M3GAN").
    if (
        re.fullmatch(r"[A-Za-z0-9]{8,64}", s_clean)
        and len(re.findall(r"\d+", s_clean)) >= 2
        and re.search(r"[A-Za-z]\d+[A-Za-z]", s_clean)
    ):
        return True
    # Hex hashes (MD5, SHA1, SHA256)
    if re.fullmatch(r"[0-9a-fA-F]{16,64}", s_clean):
        return True
    # UUIDs
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", s_clean):
        return True
    # Numeric IDs
    if re.fullmatch(r"\d+", s_clean):
        return True
    return False


MOVIE_STOP_WORDS = {'the', 'a', 'an', 'and', 'or', 'of', 'in', 'on', 'at', 'to', 'for', 'with', 'by', 'from'}


_RELEASE_DESCRIPTOR_WORDS = {
    'malayalam', 'hindi', 'tamil', 'telugu', 'kannada', 'bengali', 'marathi', 'punjabi',
    'gujarati', 'english', 'eng', 'hin', 'tam', 'tel', 'mal', 'kan', 'ben', 'mar',
    'fre', 'french', 'spa', 'spanish', 'ger', 'german', 'ita', 'italian', 'jpn', 'japanese',
    'kor', 'korean', 'chi', 'chinese', 'rus', 'russian', 'ara', 'arabic', 'tur', 'turkish',
    'por', 'portuguese', 'dual', 'multi', 'audio', 'sub', 'subs', 'esub', 'esubs', 'dub',
    'dubbed', 'subbed', 'org', 'original', 'movie', 'full', 'series', 'show', 'season',
    'episode', 'ep', 'pilot', 'part', 'pt', 'vol', 'volume', 'complete', 'collection',
    'extended', 'uncut', 'unrated', 'remastered', 'directors', 'director', 'cut',
    'theatrical', 'special', 'edition', 'proper', 'repack', 'imax', '3d', 'hdr', 'hdr10',
    'hdr10plus', 'dv', 'dovi', 'dolby', 'vision', 'atmos', '10bit', '8bit', 'x264', 'x265',
    'h264', 'h265', 'hevc', 'avc', 'av1', 'vp9', 'xvid', 'divx', 'aac', 'dts', 'ac3', 'eac3',
    'ddp', 'flac', 'mp3', 'web', 'webdl', 'webrip', 'bluray', 'bdrip', 'brrip', 'dvdrip',
    'hdrip', 'hdtv', 'pdtv', 'hdtc', 'hdcam', 'cam', 'camrip', 'remux', 'mkv', 'mp4', 'avi',
    'webm', 'm4v', 'ts', 'm3u8', '4k', 'uhd', 'fhd', 'hd', 'sd', 'hdp', '2160p', '1080p',
    '720p', '480p', '360p', 'quality', 'standard', 'vf', 'vfq', 'vff', 'vostfr', 'truefrench',
    'gb', 'mb', 'kb', 'tb', 'gbps', 'mbps', 'kbps', 'fps',
    'download', 'watch', 'online', 'free',
}


_PROVIDER_PREFIX_WORDS = {
    '1shows', 'vidrock', 'vidsrc', 'vidfast', 'vidlink', 'vidlove', 'movix', 'castle',
    'dahmermovies', 'cinestream', 'torrentio', 'yts', 'yify', 'eztv', 'nyaa', 'rarbg', '1337x',
    'topcartoons', 'uhdmovies', 'hdhub4u', '4khdhub', 'hdhub', 'movies4u', 'bollyflix',
    'moviesmod', 'vegamovies', 'moviesdrive', '9kmovies', 'moviebox', 'purstream', 'streamflix',
    'fibwatch', 'desiflix', 'einthustan', 'hindmoviez', 'cinefreak', 'cinemacity',
    'moonflix', 'allmovieland', 'reanime', 'hianime', 'allanime', 'animekai', 'animepahe',
    'fast', 'server', 'premium', 'shared', 'hubcloud', 'hubdrive', 'hubcdn', 'cloud', 'google', 'cdn', 'driveseed',
    'gdflix', 'gdtot', 'filepress', 'vcloud', 'fsl', 'gofile', 'frdl', 'lplaygo',
    'streamtape', 'savefiles', 'megaup', 'vinovo', 'voe', 'linksddr', 'uptobhai',
    'vikingfile', 'buzzheavier', 'mixdrop', 'doodstream', 'dood', 'streamwish', 'vidhide',
    'filemoon', 'fastream', 'multiup', 'lulustream', 'luluvdo', 'streamhls',
    'dropgalaxy', 'pixeldrain', 'unknown', 'direct', 'stream', 'popcorn', 'nebula', 'nova',
    'torbox', 'realdebrid', 'alldebrid', 'debrid', 'mediafusion', 'comet',
    'knightcrawler', 'annatar', 'stremthru', 'jackettio', 'nuvio', 'showbox', 'addon',
}


_RE_NOISE_UNIT_TOKEN = re.compile(
    r'^\d+(?:gbps|mbps|kbps|gb|mb|kb|tb|fps|hz|bit|k|p)$',
    re.IGNORECASE,
)


_RE_SCENE_BOUNDARY = re.compile(
    r'[\.\s\-_\(\[](?:(?:18|19|20)\d{2}|S\d{1,2}(?:E\d{1,2})?|\d{1,2}x\d{1,2}|'
    r'Season[\s._-]?\d+|Ep(?:isode)?[\s._-]?\d+|2160p|1080p|720p|480p|360p|4k|uhd|'
    r'WEB[\s._-]?DL|WEBRip|BluRay|BDRip|BRRip|HDRip|HDTV|HDTC|HDCAM|DVDRip|x264|x265|HEVC|'
    r'Malayalam|Hindi|Tamil|Telugu|Kannada|Dual[\s._-]?Audio|Multi[\s._-]?Audio|Full[\s._-]?Movie)\b',
    re.IGNORECASE,
)


_VIDEO_FILE_EXTS = ('.mkv', '.mp4', '.avi', '.webm', '.m4v', '.ts')


def _tokenize_clean_words(text: str) -> list[str]:
    """Unescape HTML, normalize Unicode/apostrophes, and extract lowercase whole-word tokens."""
    if not text:
        return []
    unescaped = html.unescape(str(text))
    nfkc = unicodedata.normalize("NFKC", unescaped).lower()
    normalized = re.sub(r"[\'\u2018\u2019\u02bc\u2032`]", "", nfkc)
    return canon_words(re.findall(r"[a-z0-9]+", normalized))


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
    ignored_words = _PROVIDER_PREFIX_WORDS | _RELEASE_DESCRIPTOR_WORDS | MOVIE_STOP_WORDS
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


def _is_title_noise_token(token: str, ignored_words: set[str]) -> bool:
    """Return True if token is a pure provider/descriptor/numeric-unit metadata tag."""
    if not token:
        return True
    t = token.lower()
    return t in ignored_words or t.isdigit() or bool(_RE_NOISE_UNIT_TOKEN.match(t))


def _strip_leading_provider_prefix(text: str, extra_ignored_words=None, protected_words=None) -> str:
    """Strip emojis, bracket tags, domain tags, and leading 'Provider | badge - ' prefixes."""
    s = re.sub(r'^\ufeff|\u200b', '', str(text or '')).strip()
    s = re.sub(r'\[[^\]]*\]', ' ', s)
    s = re.sub(r'www\.[^\s\.]+\.[a-z]{2,4}', ' ', s, flags=re.I)
    s = re.sub(r'^[^\w\(\[]+', '', s).strip()
    ignored = _PROVIDER_PREFIX_WORDS | _RELEASE_DESCRIPTOR_WORDS | MOVIE_STOP_WORDS
    if extra_ignored_words:
        ignored = ignored | {str(w).lower() for w in extra_ignored_words if w}
    if protected_words:
        ignored = ignored - {str(w).lower() for w in protected_words if w}
    # Strip multi-part leading provider/badge/quality prefixes (e.g.
    # "Torrentio | 👤 372 | 2160P - ..." or "4KHDHub - HubCloud 10Gbps 2160p - ...")
    for _ in range(6):
        sep_match = re.match(r'^([^|\-\u2022]+?)\s*(?:\-|•|\|)\s*(.+)$', s)
        if not sep_match:
            break
        left_tokens = _tokenize_clean_words(sep_match.group(1))
        if not left_tokens or all(_is_title_noise_token(w, ignored) for w in left_tokens):
            s = sep_match.group(2).strip()
            s = re.sub(r'^[^\w\(\[]+', '', s).strip()
        else:
            break
    return s


def check_movie_title_mismatch(target_title, filename, extra_ignored_words=None, require_scene_boundary=True):
    """
    Return True if filename explicitly represents a DIFFERENT title using
    bidirectional whole-word matching (e.g. 'Modern Family' vs 'Family',
    'Family' vs 'Modern Family', 'You Can See Everything' vs 'See', or false
    substrings like 'Musk' inside 'Muskurahatein').

    Returns False if filename is opaque, generic, pure metadata, or compatible.
    """
    if not target_title or not filename or is_opaque_identifier(filename):
        return False

    raw_title_nfkc = unicodedata.normalize("NFKC", html.unescape(str(target_title))).lower()
    possessive_stems = set(re.findall(r"([a-z0-9]+)[\'\u2018\u2019\u02bc\u2032`]s\b", raw_title_nfkc))
    clean_title = re.sub(r"[\'\u2018\u2019\u02bc\u2032`]", "", raw_title_nfkc)
    target_all_words = canon_words(re.findall(r"[a-z0-9]+", clean_title))
    title_words = [w for w in target_all_words if w not in MOVIE_STOP_WORDS and len(w) > 0]
    if not title_words:
        title_words = list(target_all_words)
    if not title_words:
        return False
    title_word_set = set(title_words) | possessive_stems

    ignored_words = _PROVIDER_PREFIX_WORDS | _RELEASE_DESCRIPTOR_WORDS | MOVIE_STOP_WORDS
    if extra_ignored_words:
        ignored_words = ignored_words | {str(w).lower() for w in extra_ignored_words if w}

    raw_str = str(filename).strip()
    fn = _strip_leading_provider_prefix(
        raw_str,
        extra_ignored_words=extra_ignored_words,
        protected_words=target_all_words,
    )
    if not fn:
        return False

    fn_words_list = _tokenize_clean_words(fn)
    fn_words = set(fn_words_list)
    if not fn_words:
        return False

    joined_all = "".join(target_all_words) if len(target_all_words) >= 2 else ""
    joined_sig = "".join(title_words) if len(title_words) >= 2 else ""

    def _matches_joined_target(tok: str) -> bool:
        for j in (joined_all, joined_sig):
            if j and (tok == j or (tok.startswith(j) and tok[len(j):].isdigit())):
                return True
        return False

    # Ignore pure provider/quality/descriptor badges with no release title content
    non_noise_fn = [
        w for w in fn_words_list
        if not _is_title_noise_token(w, ignored_words)
    ]
    if not non_noise_fn:
        return False

    matched = {w for w in title_words if w in fn_words}
    if any(_matches_joined_target(w) for w in fn_words):
        matched.update(title_words)

    # If candidate has pipe-separated UI segments (e.g. "S1 E1 - Pilot | Modern Family"),
    # accept immediately if any segment contains all target words as whole words without conflict.
    if "|" in raw_str:
        segments = [
            _strip_leading_provider_prefix(seg, extra_ignored_words=extra_ignored_words, protected_words=target_all_words)
            for seg in raw_str.split("|")
        ]
        for seg in segments:
            seg_tokens = _tokenize_clean_words(seg)
            seg_core = [w for w in seg_tokens if not _is_title_noise_token(w, ignored_words)]
            if seg_core and all(tw in seg_core for tw in title_words):
                seg_extra = [w for w in seg_core if w not in title_word_set]
                first_pos = min((i for i, w in enumerate(seg_core) if w in title_word_set), default=0)
                if first_pos == 0 and len(seg_extra) != 1:
                    return False

    # Check scene release / dated / episode-tagged / video filename title prefix
    lower_raw = raw_str.lower()
    has_video_ext = any(lower_raw.endswith(ext) for ext in _VIDEO_FILE_EXTS)
    # The first year/quality/language tag ends the release title, unless that
    # tag is itself part of the requested title ("Blade Runner 2049", "1917").
    scene_match = None
    for boundary in _RE_SCENE_BOUNDARY.finditer(fn):
        if re.sub(r"[^a-z0-9]", "", boundary.group(0).lower()) in title_word_set:
            continue
        scene_match = boundary
        break

    if scene_match or has_video_ext or not require_scene_boundary:
        prefix = (
            fn[:scene_match.start()]
            if scene_match
            else (os.path.splitext(fn)[0] if has_video_ext else fn)
        )
        prefix = prefix.strip(' .-_:|•')
        if prefix:
            prefix_tokens = _tokenize_clean_words(prefix)
            prefix_core = []
            for w in prefix_tokens:
                # Numbers count as noise ("2.0" audio, years), but not when they are
                # part of the requested title itself ("Iron Man 2", "M3GAN 2.0").
                if w in title_word_set:
                    prefix_core.append(w)
                    continue
                if _is_title_noise_token(w, ignored_words):
                    continue
                if _matches_joined_target(w):
                    prefix_core.extend(title_words)
                else:
                    prefix_core.append(w)
            if prefix_core:
                # 1. Forward check: every significant target word must be a whole word in release title
                # (catches 'Family (2023) Malayalam' for 'Modern Family', or 'See 1080p' for 'You Can See Everything')
                for tw in title_words:
                    if tw not in prefix_core:
                        if tw.endswith("s") and tw[:-1] in possessive_stems and tw[:-1] in prefix_core:
                            continue
                        return True

                # 2. Reverse check: release title must not be a different title containing target word
                # (catches 'Modern Family S01E01' or 'You Can See Everything' when target is 'See'/'Family')
                extra_core = [
                    w for w in prefix_core
                    if w not in title_word_set and not (w == "s" and possessive_stems)
                ]
                if extra_core:
                    first_target_pos = min(
                        (i for i, w in enumerate(prefix_core) if w in title_word_set),
                        default=0,
                    )
                    if first_target_pos > 0 or len(extra_core) == 1:
                        return True

    # 3. False positive substring match: target word present only inside longer unrelated word
    for tw in title_words:
        if tw not in matched and len(tw) >= 2:
            for fw in fn_words:
                if tw in fw and len(fw) >= len(tw) + 3:
                    if not fw.startswith(tw + 's') and not fw.startswith(tw + 'ed') and not fw.startswith(tw + 'ing'):
                        return True

    return False


_RE_RELEASE_YEAR = re.compile(r"(?<![0-9])((?:19|20)[0-9]{2})(?![0-9])")


def _release_name_year(text, title_words=()):
    """First year stated in a release name, ignoring numbers that belong to the title ("2049", "1917")."""
    for m in _RE_RELEASE_YEAR.finditer(str(text or "")):
        if m.group(1) in title_words:
            continue
        return int(m.group(1))
    return None


def stream_year_mismatch(stream, expected_year, target_title=None):
    """True when a stream's release name states a year that is clearly not the requested one.

    Only explicit evidence counts: names without a year are never rejected, and
    +-1 is allowed for release-date vs. listing differences. This catches same-name
    films from other years ("Love (2008)" for "Love" 2015) and longer titles from
    other years ("Love Aaj Kal (2009)" for "Love" 2015).
    """
    try:
        expected = int(str(expected_year or "")[:4])
    except ValueError:
        return False
    if not isinstance(stream, dict) or expected < 1880:
        return False
    title_words = set(_tokenize_clean_words(target_title or ""))
    candidates = []
    url = stream.get("url") or stream.get("externalUrl") or stream.get("magnet")
    url_fn = get_stream_url_filename(url)
    if url_fn and not is_opaque_identifier(url_fn):
        candidates.append(url_fn)
    bh = stream.get("behaviorHints") or {}
    if isinstance(bh, dict):
        candidates.extend(v for v in (bh.get("filename"), bh.get("videoFilename")) if isinstance(v, str))
    if isinstance(stream.get("filename"), str):
        candidates.append(stream["filename"])
    for field_name in ("stream_title", "title"):
        val = stream.get(field_name)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip().splitlines()[0])
    for text in candidates:
        if is_opaque_identifier(text):
            continue
        year = _release_name_year(text, title_words)
        if year is not None and abs(year - expected) > 1:
            return True
    return False


def _movie_mismatch_source(stream, target_title, expected_year=None, extra_ignored_words=None):
    """Which of the stream's names shows a different film, or None:

    "year"  - a release name states another year (+-1 allowed);
    "file"  - the file name (in the URL, its download parameters, the
              behaviorHints or the stream's filename) names another title;
    "label" - a release title line names another title.
    """
    if not isinstance(stream, dict) or not target_title:
        return None
    if expected_year and stream_year_mismatch(stream, expected_year, target_title):
        return "year"

    provider_words = set()
    for p_src in (stream.get("addon_name"), stream.get("name"), *(stream.get("addon_names") or [])):
        if p_src and isinstance(p_src, str):
            provider_words.update(_tokenize_clean_words(p_src))
    if extra_ignored_words:
        provider_words.update(str(w).lower() for w in extra_ignored_words if w)
    # Never ignore words that are part of the target title itself
    provider_words -= set(_tokenize_clean_words(target_title))

    def differs(text):
        return check_movie_title_mismatch(target_title, text, extra_ignored_words=provider_words)

    # 1. File names: the physical file on the server/CDN.
    url = stream.get("url") or stream.get("externalUrl") or stream.get("magnet")
    url_fn = get_stream_url_filename(url)
    if url_fn and not is_opaque_identifier(url_fn) and differs(url_fn):
        return "file"
    bh = stream.get("behaviorHints") or {}
    bh_fn = bh.get("filename") or bh.get("videoFilename") if isinstance(bh, dict) else ""
    if bh_fn and isinstance(bh_fn, str) and not is_opaque_identifier(bh_fn) and differs(bh_fn):
        return "file"
    s_fn = stream.get("filename")
    if s_fn and isinstance(s_fn, str) and s_fn != bh_fn and not is_opaque_identifier(s_fn) and differs(s_fn):
        return "file"

    # 2. Release / stream display titles across raw Nuvio (`title`) and parsed (`stream_title`) formats
    checked = set()
    for field_name in ("stream_title", "title", "description"):
        val = stream.get(field_name)
        if not val or not isinstance(val, str):
            continue
        lines = [ln.strip() for ln in val.splitlines() if ln.strip()]
        if not lines:
            continue
        forms = [lines[0]] + ([f"{lines[0]} {lines[1]}"] if len(lines) >= 2 else [])
        for form in forms:
            if form in checked:
                continue
            checked.add(form)
            if differs(form):
                return "label"
    return None


def match_stream_to_movie(stream, target_title=None, expected_year=None, extra_ignored_words=None):
    """
    Evaluates whether a stream corresponds to the requested movie title.
    With expected_year (from TMDB), a release name stating a different year (+-1 allowed) is a mismatch.
    Returns:
        MATCH_UNKNOWN (0): Stream appears compatible or is ambiguous.
        MATCH_MISMATCH (-1): Explicit indicator of a different title.
    """
    if _movie_mismatch_source(stream, target_title, expected_year, extra_ignored_words):
        return MATCH_MISMATCH
    return MATCH_UNKNOWN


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
                  None if youtube else stream.get("filename")):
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
        # Stremio streams use `name` for "Provider quality" ("Torrentio 1080p").
        providers.append(stream["name"])
    verdict, from_file = title_match.judge_stream(files, labels, target_title, expected_year, providers)
    if verdict == title_match.OTHER:
        return MATCH_MISMATCH, from_file
    # Nuvio plugins are invoked by TMDB ID; when a stream label omits the film
    # title (verdict == UNKNOWN) without naming another film, keep it.
    is_id_queried_nuvio = bool(stream.get("is_nuvio_plugin") and stream.get("plugin_scraper_tmdb_id"))
    if (strict and verdict != title_match.MATCH and not is_torrent_stream(stream)
            and not stream.get("id_lookup") and not is_id_queried_nuvio):
        return MATCH_MISMATCH, False
    return MATCH_UNKNOWN, False


def movie_stream_verdict(stream, target_title, expected_year=None, strict=False):
    """The stream's verdict for this title and year, judged once and cached."""
    if not isinstance(stream, dict) or not target_title:
        return MATCH_UNKNOWN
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


def strict_stream_title_mismatch(stream, target_title):
    """Return MATCH_MISMATCH when a direct stream exposes a different title.

    Opaque URLs and provider/quality-only labels remain unknown. Torrent streams
    are deliberately excluded so their existing matching and retrieval path is
    unchanged.
    """
    if not isinstance(stream, dict) or not target_title or is_torrent_stream(stream):
        return MATCH_UNKNOWN
    if stream.get("id_lookup") or (stream.get("is_nuvio_plugin") and stream.get("plugin_scraper_tmdb_id")):
        # Found by IMDb/TMDB ID: the ID proves the film, so a label without the
        # title (e.g. "Auto | Cinejoy") is not evidence of a different one.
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
        _PROVIDER_PREFIX_WORDS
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
    r"\b(?:dub|dubs|dubbed|dual|multi|audios?|sub|subs|subbed|esubs?|subtitles?|vostfr)\b", re.IGNORECASE)


def stream_language_mismatch(stream, original_language):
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
    for text in files + labels:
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
