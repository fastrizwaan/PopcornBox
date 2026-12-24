# title_match.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Does a release name name the requested film? One simple rule.

A release name ("Blade.Runner.2049.2017.2160p.UHD.BluRay.x265-GROUP.mkv",
"Начало / Inception (2010) BDRip", "Rizwan - <Host> - Instant [1080p]")
is cut into parts at " / " and "|" separators and after a leading provider
label. In each part, the release title is the words before the first
release tag: a year (not part of the film's title), a resolution, a source
(BluRay, WEB-DL...), a season/episode tag or a language list. A file name
with no tag uses its whole stem.

The release title is compared with the film's title, both normalised
(accents stripped, case folded, "&" read as "and", apostrophes dropped,
romanized Hindi/Urdu spellings unified ("Main"/"Mein"); a
leading "the" optional; joined spellings like "M3GAN" or "Dune.Part.Two"
allowed):

- equal                  -> MATCH: the name names this film;
- other words            -> OTHER: it names another film (or a collection);
- no release title found -> UNKNOWN: provider labels, opaque ids.

A stated year more than one away from the film's year is OTHER as well.

judge_stream() looks at the stream's file names first (URL path, download
parameter, behaviorHints, filename): when one is conclusive it decides,
since it is the actual file. Display labels count only otherwise; a label
saying "Rizwan" does not outvote a file named after another film.
"""

import html
import re
import unicodedata

from .romanization import canon_words

MATCH, UNKNOWN, OTHER = 1, 0, -1

# Words that are never part of a release title: providers, hosts, release and
# language tags. A release title starts after them and ends at the first tag.
_TAG_WORDS = {
    # resolutions / sources / codecs / audio
    "2160p", "1080p", "720p", "576p", "480p", "360p", "240p", "4k", "8k", "uhd", "fhd", "hd", "sd", "hq",
    "bluray", "blu", "ray", "bdrip", "brrip", "bdremux", "remux", "web", "webdl", "webrip", "dl", "hdrip",
    "dvdrip", "dvdscr", "dvd", "hdtv", "pdtv", "hdtc", "hdcam", "camrip", "cam", "ts", "tc", "telesync",
    "x264", "x265", "h264", "h265", "hevc", "avc", "av1", "xvid", "divx", "10bit", "8bit", "hdr", "hdr10",
    "hdr10p", "hdr10plus", "dv", "dovi", "sdr", "imax", "3d", "aac", "ac3", "eac3", "dd", "ddp", "dts",
    "truehd", "atmos", "flac", "opus", "mp3", "amzn", "nf", "dsnp", "hmax", "atvp", "zee5", "jc",
    "proper", "repack", "extended", "uncut", "unrated", "remastered", "theatrical", "directors", "cut",
    "edition", "open", "matte", "hybrid", "complete", "multi", "dual", "audio", "esub", "esubs", "subs",
    "sub", "subbed", "dubbed", "dub", "org", "line", "mkv", "mp4", "avi", "m4v", "webm",
    "dvdr", "dvd5", "dvd9", "iso", "retail", "oficial", "regraded", "sample", "cz", "pl", "nl", "fr", "es",
    "de", "vostfr", "vff", "vfq", "truefrench", "dublado", "legendado", "lektor", "napisy", "dubbing",
    "360", "480", "540", "576", "720", "1080", "1440", "2160", "4320",
    "gb", "mb", "kb", "tb", "gib", "mib", "ch", "fps", "kbps", "mbps",
    "dubbed", "plsubbed", "korsub", "vob", "limited", "screener", "swesub", "subita", "ntsc", "pal",
    # languages
    "hindi", "english", "eng", "tamil", "telugu", "malayalam", "kannada", "bengali", "marathi", "punjabi",
    "gujarati", "urdu", "korean", "japanese", "chinese", "french", "spanish", "german", "italian", "ita",
    "russian", "rus", "portuguese", "arabic", "turkish", "latino", "castellano", "hin", "tam", "tel",
}
# Labels in front of a release title ("<Provider> | ...", "<Provider> - <Host>
# 10Gbps 2160p - The Matrix ..."). Only dropped from the start of a part. The
# names of providers and hosts come with each stream (judge_stream).
_LEAD_WORDS = _TAG_WORDS | {
    "server", "instant", "fast", "premium", "shared", "direct", "stream", "download", "watch",
    "online", "free", "full", "movie", "google", "cloud", "cdn", "mirror", "gbps", "mbps",
    "youtube", "official", "trailer",
}
_STOP = {"the", "a", "an", "and"}
# Material about the film rather than the film: never a MATCH.
_NOT_THE_FILM = {"extras", "bonus", "featurette", "featurettes", "trailer", "trailers", "teaser", "sample",
                 "rifftrax", "bts", "behind", "making", "interview", "interviews", "recap", "review",
                 "reaction", "soundtrack", "ost", "fanedit", "parody"}
# Tokens that are release tags whatever is glued to them ("FullBluRay",
# "HD1080p", "4KAV1HDR", "WEBDLRip").
_TAG_INSIDE_RE = re.compile(r"(bluray|bdrip|brrip|webrip|webdl|dvdrip|hdrip|remux|2160p|1080p|720p|480p|"
                            r"x26[45]|h26[45]|hevc|uhd|^4k[a-z0-9]+$)")
_VERSION_RE = re.compile(r"^v\d{1,2}$")
_YEAR_RE = re.compile(r"^(?:18[89]\d|19\d\d|20\d\d)$")
_SIZE_RE = re.compile(r"^\d+(?:\.\d+)?(?:gb|mb|kb|gbps|mbps|kbps|fps|bit|p|k)$")
_EPISODE_RE = re.compile(r"^(?:s\d{1,3}(?:e\d{1,4})?|e\d{1,4}|ep\d{1,4}|\d{1,2}x\d{1,3}|season|episode|ep)$")
_VIDEO_EXT_RE = re.compile(r"\.(?:mkv|mp4|avi|webm|m4v|ts|mov|iso|flv|wmv)$", re.I)


def words(text):
    """Normalised words: accents stripped, case folded, '&' -> 'and',
    apostrophes dropped, any other punctuation splits words."""
    text = unicodedata.normalize("NFKC", html.unescape(str(text or "")))
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    text = text.casefold().replace("&", " and ")
    text = re.sub(r"['‘’ʼ`]", "", text)
    # Romanized Hindi/Urdu spellings ("Main"/"Mein") read as one word.
    return canon_words(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


def _is_tag(word, title_words):
    if word in title_words:
        return False
    return (word in _TAG_WORDS or bool(_YEAR_RE.match(word)) or bool(_SIZE_RE.match(word))
            or bool(_EPISODE_RE.match(word)) or bool(_VERSION_RE.match(word))
            or bool(_TAG_INSIDE_RE.search(word)))


def _parts(name):
    """The name cut at ' / ', '|', '•' and line breaks (bilingual names,
    UI separators)."""
    pieces = re.split(r"\s+/\s+|\s*[|•\n]\s*", str(name or ""))
    return [p.strip() for p in pieces if p and p.strip()]


# Inside a part, alternative names and notes: "Dune - Part Two - Dune - Parte
# due", "RRR (Rise Roar Revolt)", "Incepcja - Inception", "RRR.A.K.A.Rise...",
# "[DVD-Rip ITA] Iron Man".
_PIECE_SPLIT_RE = re.compile(r"\s+[-\u2013\u2014~]\s+|[()\[\]{}*]|(?<![a-z])a\.?k\.?a\.?(?![a-z])", re.I)


def _pieces(part):
    return [p for p in _PIECE_SPLIT_RE.split(part) if p and p.strip()]


def release_title(part, title_words, is_file=False, labels=frozenset()):
    """The words naming a film in one part of a release name, or [].

    Leading labels are skipped; the title ends at the first tag. A part
    with no tag at all is not a release name (a provider label, a
    channel...) unless it comes from a video file name.
    """
    ws = words(part)
    i = 0
    lead = _LEAD_WORDS | labels
    while i < len(ws) and ws[i] not in title_words and (ws[i] in lead or _is_tag(ws[i], title_words)
                                                          or ws[i].isdigit()):
        i += 1
    ws = ws[i:]
    for j, w in enumerate(ws):
        # A tag, or a provider label after the title
        # ("Rizwan - <Host> - Instant [1080p]"), ends it.
        if _is_tag(w, title_words) or (w in lead and w not in title_words):
            return ws[:j]
    return ws if is_file else []


def _same(release, title):
    """Release-title words equal to the film's title words ('the', 'a',
    'an', 'and' optional, joined spellings allowed, a trailing '1' read as
    the first film: "Iron Man 1")."""
    def core(ws):
        return [w for w in ws if w not in _STOP] or ws
    if release and release[-1] == "1" and title[-1:] != ["1"]:
        release = release[:-1]
    r, t = core(release), core(title)
    return bool(r) and (r == t or "".join(r) == "".join(t) or "".join(release) == "".join(title))


def _stated_year(part, title_words):
    for w in words(part):
        if _YEAR_RE.match(w) and w not in title_words:
            return int(w)
    return None


def judge_name(name, title, year=None, labels=frozenset()):
    """MATCH / OTHER / UNKNOWN for one release name (see module docstring).
    ``labels``: extra provider words (the stream's own addon names)."""
    title_words = words(title)
    if not title_words or not name:
        return UNKNOWN
    verdict = UNKNOWN
    tw = set(title_words)
    # Only a release name says which film it is: it has a release tag (year,
    # resolution, source...) somewhere, or is a video file name. Then every
    # part counts ("RRR. ... / RRR / Rise Roar Revolt (2022) BDRip").
    if not _VIDEO_EXT_RE.search(str(name)) and not any(_is_tag(w, tw) for w in words(name)):
        return UNKNOWN
    for part in _parts(name):
        stem = _VIDEO_EXT_RE.sub("", part)
        whole = release_title(stem, tw, True, labels)
        # Alternative names and notes in pieces ("Dune - Part Two - Dune -
        # Parte due", "Incepcja - Inception *2010*", "[DVD-Rip] Iron Man").
        pieces = [release_title(p, tw, True, labels) for p in _pieces(stem)]
        candidates = [whole] + pieces + [
            [w for r in pieces[i:j] for w in r]
            for i in range(len(pieces)) for j in range(i + 2, len(pieces) + 1)]
        if any(_same(c, title_words) for c in candidates if c):
            if any(w in _NOT_THE_FILM and w not in tw for w in words(part)):
                verdict = OTHER if verdict != MATCH else verdict
                continue
            stated = _stated_year(part, tw)
            if year and stated and abs(stated - int(year)) > 1:
                if verdict != MATCH:
                    verdict = OTHER
                continue
            return MATCH
        if whole or any(pieces):
            verdict = OTHER
    return verdict


def states_other_year(names, title, year):
    """Whether one of these names states a year that cannot be the film's."""
    title_words = set(words(title))
    try:
        year = int(str(year or "")[:4])
    except ValueError:
        return False
    stated = [_stated_year(n, title_words) for n in names if n]
    return any(y and abs(y - year) > 1 for y in stated)


def judge_stream(file_names, labels, title, year=None, providers=()):
    """(verdict, from_file): file names decide when one is conclusive;
    otherwise the display labels. ``providers``: the stream's addon/provider
    names, read as labels rather than film names."""
    title_set = set(words(title))
    provider_words = frozenset(w for p in providers for w in words(p) if w not in title_set)
    try:
        year = int(str(year or "")[:4]) if year else None
    except ValueError:
        year = None
    title_word_set = set(words(title))
    for group, from_file in ((file_names, True), (labels, False)):
        named = [n for n in group if n]
        verdicts = [judge_name(n, title, year, provider_words) for n in named]
        if MATCH in verdicts:
            # File names that disagree: a provider can label the file with
            # the searched title ("Up.1976...mkv") while the real file is
            # another film from another year ("Denise.Calls.Up.1995...mkv").
            # A translated title with the same year still counts as a match.
            if from_file and year and any(
                    v == OTHER and (_stated_year(n, title_word_set) or year) - year not in (-1, 0, 1)
                    for n, v in zip(named, verdicts)):
                return OTHER, from_file
            return MATCH, from_file
        if OTHER in verdicts:
            return OTHER, from_file
    return UNKNOWN, False
