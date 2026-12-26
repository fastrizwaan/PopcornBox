# stream_release_names.py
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

"""Reading a stream's release name: its file name, season and episode tags, the movie title and year it names, and matching them to the wanted episode or movie."""

import urllib.request
import urllib.parse
import urllib.error
import os
import re
import html
import unicodedata
from .romanization import canon_words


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
        named_other = _movie_mismatch_source(stream, series_title, extra_ignored_words=ep_words)
        if named_other == "label" and (stream.get("id_source") or stream.get("id_lookup")):
            from .stream_types import is_torrent_stream
            # A link asked for by the show's ID: "Episode 1 · Server A" need
            # not name the show. A file name still tells.
            if not is_torrent_stream(stream):
                named_other = None
        if named_other == "file" and (stream.get("id_source") or stream.get("id_lookup")):
            hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
            file_name = str(hints.get("filename") or stream.get("filename") or "")
            if re.match(r"\W*s\d{1,2}[\W_]?e\d{1,3}\b", file_name, re.IGNORECASE):
                named_other = None  # "S01E01 - Pilot.mkv" says no show
        if named_other:
            return MATCH_MISMATCH

    text = get_stream_search_text(stream)
    if not text.strip():
        return MATCH_UNKNOWN

    s, ep_start, ep_end, is_pack = extract_stream_episode_info(text)

    if s is None and ep_start is None and not is_pack and _RE_EXPLICIT_MOVIE_STREAM.search(text):
        return MATCH_MISMATCH

    # 1. Season mismatch check
    if s is not None and s != t_season:
        # The opened card's own page gave this link for the picked episode, but
        # a page may count seasons unlike its files ("S02E01" under season 1):
        # the same episode number is enough. Another number is another episode.
        if (isinstance(stream, dict) and stream.get("own_page") and ep_start is not None
                and ep_start <= t_episode <= (ep_end or ep_start)):
            return MATCH_UNKNOWN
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
        # Only the path: a host such as "pixel.filehost.mov" is not a file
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
    # file hosts): one run of letters and digits, digits scattered through it.
    # A real name keeps its digits together ("Sukumari2026", "M3GAN").
    if (
        re.fullmatch(r"[A-Za-z0-9]{8,64}", s_clean)
        and len(re.findall(r"\d+", s_clean)) >= 2
        and re.search(r"[A-Za-z]\d+[A-Za-z]", s_clean)
    ):
        return True
    # A token in the link's path ("Ab3dEf7gHi2jKl9mNo-pQ..."): letters change
    # from small to capital every few places, with digits all through it.
    if (re.fullmatch(r"[A-Za-z0-9_-]{40,}", s_clean)
            and len(re.findall(r"[a-z][A-Z]", s_clean)) >= len(s_clean) / 14
            and len(re.findall(r"\d+", s_clean)) >= max(3, len(s_clean) / 25)):
        return True
    # "Video.2026.1080p.mkv": a stand-in where the film's name would be.
    if re.match(r"video[._ -]+(?:19|20)\d{2}[._ -]", s_lower):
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


# Generic source words; the names of the user's own addons, plugins and
# stream hosts are added at match time (provider_words).
_PROVIDER_PREFIX_WORDS = {
    'fast', 'server', 'premium', 'shared', 'cloud', 'google', 'cdn', 'mirror', 'unknown',
    'direct', 'stream', 'popcorn', 'nebula', 'nova', 'debrid', 'nuvio', 'addon',
}


def _provider_prefix_words(stream=None):
    """The generic source words plus installed provider names (and, given a
    stream, its link hosts)."""
    from .provider_words import installed_provider_words, stream_provider_words
    learned = stream_provider_words(stream) if stream is not None else installed_provider_words()
    return _PROVIDER_PREFIX_WORDS | learned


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
    ignored = _provider_prefix_words() | _RELEASE_DESCRIPTOR_WORDS | MOVIE_STOP_WORDS
    if extra_ignored_words:
        ignored = ignored | {str(w).lower() for w in extra_ignored_words if w}
    if protected_words:
        ignored = ignored - {str(w).lower() for w in protected_words if w}
    # Strip multi-part leading provider/badge/quality prefixes (e.g.
    # "<Addon> | 👤 372 | 2160P - ..." or "<Provider> - <Host> 10Gbps 2160p - ...")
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

    ignored_words = _provider_prefix_words() | _RELEASE_DESCRIPTOR_WORDS | MOVIE_STOP_WORDS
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
    from .provider_words import host_words
    for link in (stream.get("url"), stream.get("externalUrl")):
        provider_words |= host_words(link)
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
    s_fn = None if stream.get("filename_from_label") else stream.get("filename")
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
