# subtitle_index.py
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


"""When the lines of a video's own subtitles start, from the file's index.

Matroska lists every subtitle line in its Cues, and MP4 in the sample tables
of its moov box, so a few small reads give the timing of the whole film
without reading the film itself."""

import os
import struct
import time
import urllib.request

PROBE = 256 * 1024
MAX_ELEMENT = 24 * 1024 * 1024
MAX_TOTAL = 40 * 1024 * 1024
MAX_READS = 40
# A track with fewer lines is signs and songs, or not listed in the index.
MIN_LINES = 20


class NoIndex(Exception):
    """The file cannot be read in parts, or lists no subtitles."""


class NotYet(NoIndex):
    """The part with the index is still being downloaded."""


class Source:
    """Parts of a file on this computer or on the web, or of a download that
    is still running: (its size, a function that returns bytes or None)."""

    def __init__(self, url, headers=None, seconds=25.0, cancelled=lambda: False, download=None):
        self.url, self.cancelled = str(url), cancelled
        self.download = download
        self.headers = {k: v for k, v in (headers or {}).items() if v and k.lower() != "range"}
        self.remote = self.url.startswith(("http://", "https://"))
        self.size = download[0] if download else None if self.remote else os.path.getsize(self.url)
        self.end = time.monotonic() + seconds
        self.reads = self.bytes = 0
        self._start, self._kept = 0, b""

    def read(self, at, length):
        """Up to ``length`` bytes from ``at``: fewer at the end of the file."""
        if self.size is not None:
            length = min(length, self.size - at)
        if at < 0 or length <= 0:
            return b""
        inside = at - self._start
        if 0 <= inside and inside + length <= len(self._kept):
            return self._kept[inside:inside + length]
        self.reads += 1
        self.bytes += length
        if self.reads > MAX_READS or self.bytes > MAX_TOTAL:
            raise NoIndex("too much to read")
        if self.cancelled() or time.monotonic() > self.end:
            raise NoIndex("stopped")
        if self.download:
            data = self.download[1](at, length)
            if data is None:
                raise NotYet("not downloaded yet")
        else:
            data = self._fetch(at, length) if self.remote else self._from_disk(at, length)
        self._start, self._kept = at, data
        return data

    def _from_disk(self, at, length):
        with open(self.url, "rb") as f:
            f.seek(at)
            return f.read(length)

    def _fetch(self, at, length):
        from .hls_inspect import _remote_request
        request = _remote_request(self.url, headers={**self.headers, "Range": f"bytes={at}-{at + length - 1}"})
        with urllib.request.urlopen(request, timeout=10) as response:
            content_range = response.headers.get("Content-Range") or ""
            if response.status != 206 or not content_range.startswith(f"bytes {at}-"):
                raise NoIndex("the host does not serve parts of the file")
            total = content_range.rpartition("/")[2]
            if total.isdigit():
                self.size = int(total)
            data = bytearray()
            while len(data) < length:
                if self.cancelled() or time.monotonic() > self.end:
                    raise NoIndex("stopped")
                chunk = response.read(min(256 * 1024, length - len(data)))
                if not chunk:
                    break
                data += chunk
            return bytes(data)


def subtitle_tracks(source):
    """[{"lang", "forced", "codec", "starts": [seconds]}], most lines first."""
    head = source.read(0, PROBE)
    if head[:4] == b"\x1a\x45\xdf\xa3":
        tracks = _matroska(source)
    elif head[4:8] in (b"ftyp", b"moov", b"free", b"skip", b"wide", b"mdat"):
        tracks = _mp4(source)
    else:
        raise NoIndex("neither Matroska nor MP4")
    tracks = [{**t, "starts": sorted(set(t["starts"]))} for t in tracks]
    for t in tracks:
        if t["codec"] == "S_HDMV/PGS":
            t["starts"] = _shown(t["starts"])
    tracks = [t for t in tracks if len(t["starts"]) >= MIN_LINES]
    return sorted(tracks, key=lambda t: (bool(t["forced"]), -len(t["starts"])))


def _shown(times, pause=10.0):
    """Without the times a picture subtitle is taken off the screen again,
    which are listed just like those it is shown. After a long pause the next
    is always one that is shown; between pauses they take turns."""
    kept, run = [], []
    for t in [*times, float("inf")]:
        if run and t - run[-1] > pause:
            kept += run if len(run) % 2 else run[::2]
            run = []
        run.append(t)
    return kept


# Matroska

_SEGMENT, _SEEK_HEAD, _INFO, _TRACKS, _CUES, _CLUSTER = (
    0x18538067, 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1C53BB6B, 0x1F43B675)
_UNKNOWN = -1


def _element(data, at):
    """(id, start of its content, length) of the element at ``at``, or None."""
    if at >= len(data) or not data[at]:
        return None
    id_len = 9 - data[at].bit_length()
    if id_len > 4 or at + id_len >= len(data):
        return None
    number = int.from_bytes(data[at:at + id_len], "big")
    at += id_len
    first = data[at]
    if not first:
        return None
    size_len = 9 - first.bit_length()
    if at + size_len > len(data):
        return None
    size = int.from_bytes(data[at:at + size_len], "big") & ((1 << 7 * size_len) - 1)
    if size == (1 << 7 * size_len) - 1:
        size = _UNKNOWN
    return number, at + size_len, size


def _children(data, at=0, end=None):
    end = len(data) if end is None else min(end, len(data))
    while at < end:
        found = _element(data, at)
        if found is None or found[2] == _UNKNOWN:
            return
        number, start, size = found
        yield number, start, min(start + size, end)
        at = start + size


def _uint(data, start, end):
    return int.from_bytes(data[start:end], "big")


def _whole(source, at, wanted):
    """The content of the element ``wanted`` at ``at``, or None."""
    found = _element(source.read(at, 16), 0)
    if found is None or found[0] != wanted or not 0 <= found[2] <= MAX_ELEMENT:
        return None
    data = source.read(at + found[1], found[2])
    return data if len(data) == found[2] else None


def _matroska(source):
    head = source.read(0, PROBE)
    ebml = _element(head, 0)
    segment = _element(head, ebml[1] + ebml[2]) if ebml else None
    if segment is None or segment[0] != _SEGMENT:
        raise NoIndex("no segment")
    base = segment[1]
    places = {}
    at = base
    # The parts before the film, and where the ones after it are.
    for _hop in range(32):
        found = _element(source.read(at, 16), 0)
        if found is None or found[0] == _CLUSTER or found[2] == _UNKNOWN:
            break
        places.setdefault(found[0], at)
        if found[0] == _SEEK_HEAD:
            _read_seek_head(source, at, base, places)
        if all(k in places for k in (_INFO, _TRACKS, _CUES)):
            break
        at += found[1] + found[2]
    if _TRACKS not in places or _CUES not in places:
        raise NoIndex("no index")
    scale = 1_000_000
    info = _whole(source, places[_INFO], _INFO) if _INFO in places else None
    for number, start, end in _children(info or b""):
        if number == 0x2AD7B1:
            scale = _uint(info, start, end) or scale
    tracks = _subtitle_entries(_whole(source, places[_TRACKS], _TRACKS) or b"")
    if not tracks:
        raise NoIndex("no subtitles in the video")
    cues = _whole(source, places[_CUES], _CUES)
    if cues is None:
        raise NoIndex("no index")
    for number, start, end in _children(cues):
        if number != 0xBB:
            continue
        when, of = None, []
        for child, a, b in _children(cues, start, end):
            if child == 0xB3:
                when = _uint(cues, a, b)
            elif child == 0xB7:
                of += [_uint(cues, c, d) for n, c, d in _children(cues, a, b) if n == 0xF7]
        for track in of:
            if track in tracks and when is not None:
                tracks[track]["starts"].append(when * scale / 1e9)
    return list(tracks.values())


def _read_seek_head(source, at, base, places):
    data = _whole(source, at, _SEEK_HEAD) or b""
    for number, start, end in _children(data):
        if number != 0x4DBB:
            continue
        wanted = position = None
        for child, a, b in _children(data, start, end):
            if child == 0x53AB:
                wanted = _uint(data, a, b)
            elif child == 0x53AC:
                position = _uint(data, a, b)
        if wanted is None or position is None:
            continue
        new = wanted not in places
        places.setdefault(wanted, base + position)
        if new and wanted == _SEEK_HEAD:
            _read_seek_head(source, base + position, base, places)


def _subtitle_entries(data):
    tracks = {}
    for number, start, end in _children(data):
        if number != 0xAE:
            continue
        entry = {child: (a, b) for child, a, b in _children(data, start, end)}
        if 0x83 not in entry or 0xD7 not in entry or _uint(data, *entry[0x83]) != 17:
            continue

        def text(key):
            return data[slice(*entry[key])].decode("utf-8", "replace").strip("\0") if key in entry else ""
        tracks[_uint(data, *entry[0xD7])] = {
            "lang": text(0x22B59D) or text(0x22B59C) or "eng", "codec": text(0x86),
            "forced": 0x55AA in entry and _uint(data, *entry[0x55AA]) == 1, "starts": []}
    return tracks


# MP4

def _boxes(data, at=0, end=None):
    end = len(data) if end is None else end
    while at + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, at)
        start = at + 8
        if size == 1 and at + 16 <= end:
            size, start = struct.unpack_from(">Q", data, at + 8)[0], at + 16
        elif size == 0:
            size = end - at
        if size < start - at:
            return
        yield kind, start, min(at + size, end)
        at += size


def _box(data, path, at=0, end=None):
    """(start, end) of the box at ``path`` ("mdia/minf"), or None."""
    for name in path.split("/"):
        found = next(((a, b) for kind, a, b in _boxes(data, at, end) if kind == name.encode()), None)
        if found is None:
            return None
        at, end = found
    return at, end


def _mp4(source):
    at = 0
    for _hop in range(64):
        head = source.read(at, 16)
        if len(head) < 8:
            break
        size, kind = struct.unpack_from(">I4s", head)
        start = 8
        if size == 1 and len(head) == 16:
            size, start = struct.unpack_from(">Q", head, 8)[0], 16
        if kind == b"moov":
            if not start <= size <= MAX_ELEMENT:
                break
            moov = source.read(at + start, size - start)
            tracks = [_mp4_track(moov, a, b) for k, a, b in _boxes(moov) if k == b"trak"]
            return [t for t in tracks if t]
        if size < start:
            break
        at += size
    raise NoIndex("no index")


def _mp4_track(moov, start, end):
    handler = _box(moov, "mdia/hdlr", start, end)
    media = _box(moov, "mdia/mdhd", start, end)
    table = _box(moov, "mdia/minf/stbl", start, end)
    if not handler or not media or not table:
        return None
    if moov[handler[0] + 8:handler[0] + 12] not in (b"sbtl", b"subt", b"text", b"subp"):
        return None
    wide = moov[media[0]] == 1
    scale = struct.unpack_from(">I", moov, media[0] + (20 if wide else 12))[0]
    letters = struct.unpack_from(">H", moov, media[0] + (32 if wide else 20))[0]
    times, sizes = _box(moov, "stts", *table), _box(moov, "stsz", *table)
    described = _box(moov, "stsd", *table)
    if not scale or not times or not sizes or not described:
        return None
    codec = moov[described[0] + 12:described[0] + 16].decode("latin-1")
    same, count = struct.unpack_from(">II", moov, sizes[0] + 4)
    shift = _edit_shift(moov, start, end, scale)
    starts, when, sample = [], 0, 0
    for i in range(struct.unpack_from(">I", moov, times[0] + 4)[0]):
        if times[0] + 16 + 8 * i > times[1]:
            break
        many, length = struct.unpack_from(">II", moov, times[0] + 8 + 8 * i)
        for _n in range(min(many, count - sample)):
            size = same
            if not same:
                if sizes[0] + 16 + 4 * sample > sizes[1]:
                    break
                size = struct.unpack_from(">I", moov, sizes[0] + 12 + 4 * sample)[0]
            # The gaps between lines are samples too, with no text in them.
            if size > (8 if codec == "wvtt" else 2):
                starts.append(when / scale + shift)
            when += length
            sample += 1
    return {"lang": "".join(chr(((letters >> s) & 31) + 96) for s in (10, 5, 0)), "codec": codec,
            "forced": False, "starts": starts}


def _edit_shift(moov, start, end, scale):
    """Seconds the track's edit list moves it by."""
    edits, header = _box(moov, "edts/elst", start, end), _box(moov, "mvhd")
    if not edits or not header:
        return 0.0
    film_scale = struct.unpack_from(">I", moov, header[0] + (20 if moov[header[0]] == 1 else 12))[0] or 1
    entry, step = (">Qq", 20) if moov[edits[0]] == 1 else (">Ii", 12)
    shift = 0.0
    for i in range(struct.unpack_from(">I", moov, edits[0] + 4)[0]):
        length, media_time = struct.unpack_from(entry, moov, edits[0] + 8 + step * i)
        if media_time >= 0:
            return shift - media_time / scale
        shift += length / film_scale
    return shift
