# zip_proxy.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Plays a video that its host wraps in a ZIP archive.

Some hosts answer with a ZIP made on the fly around the one video. mpv opens
it as an archive, but then it can only read front to back: the seek index at
the end of the file, or a resume in the middle, means downloading everything
before it, and the stream times out.

Such archives do not really compress. The video is either stored as it is, or
in deflate "stored" blocks: a 5-byte header, then the same number of video
bytes, over and over. So the place of any video byte in the archive can be
calculated, and the video is served to mpv on 127.0.0.1 (by seek_proxy's
server) with Range support, without keeping anything on disk.
"""

import logging
import os
import re
import struct
import time
import urllib.parse

from . import seek_proxy
from .local_server import new_session_id

logger = logging.getLogger("PopcornBox.ZipProxy")

_TAIL = 66 * 1024  # the end record, its longest comment and a short directory
_HEADER = 5        # of a stored deflate block
_CHUNK = 128 * 1024
_MAX_RETRIES = 4
_VIDEO_TYPES = {
    ".mkv": "video/x-matroska", ".webm": "video/webm", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".mov": "video/quicktime", ".avi": "video/x-msvideo", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
}


class NotZip(Exception):
    """The link is not a ZIP archive."""


class Unsupported(Exception):
    """A ZIP whose video cannot be read from the middle."""


def _fetch(url, headers, start, length):
    """(bytes, size of the whole file) of one part of the file."""
    with seek_proxy._request(url, headers, start, timeout=10.0, end=start + length - 1) as resp:
        total = re.search(r"/(\d+)\s*$", resp.headers.get("Content-Range") or "")
        if resp.status != 206 or not total or seek_proxy._content_range_start(resp) != start:
            if start == 0 and resp.read(4) != b"PK\x03\x04":
                raise NotZip()
            raise Unsupported("the host does not serve parts of the file")
        return resp.read(length), int(total.group(1))


def _directory(tail, tail_start):
    """The archive's entries, from its last bytes."""
    end = tail.rfind(b"PK\x05\x06")
    if end < 0 or end + 22 > len(tail):
        raise Unsupported("no end record")
    count, size, offset = struct.unpack("<HII", tail[end + 10:end + 20])
    if 0xFFFF == count or 0xFFFFFFFF in (size, offset):
        end64 = tail.rfind(b"PK\x06\x06", 0, end)
        if end64 < 0 or end64 + 56 > len(tail):
            raise Unsupported("no ZIP64 end record")
        count, size, offset = struct.unpack("<QQQ", tail[end64 + 32:end64 + 56])
    pos = offset - tail_start
    if pos < 0:
        raise Unsupported("a long directory")
    entries = []
    for _i in range(count):
        if tail[pos:pos + 4] != b"PK\x01\x02":
            raise Unsupported("a damaged directory")
        flags, method = struct.unpack("<HH", tail[pos + 8:pos + 12])
        csize, usize, nlen, xlen, clen = struct.unpack("<IIHHH", tail[pos + 20:pos + 34])
        local = struct.unpack("<I", tail[pos + 42:pos + 46])[0]
        name = tail[pos + 46:pos + 46 + nlen].decode("utf-8", errors="replace")
        extra = tail[pos + 46 + nlen:pos + 46 + nlen + xlen]
        while len(extra) >= 4:
            tag, length = struct.unpack("<HH", extra[:4])
            if tag == 1:  # ZIP64: only the values that did not fit, in this order
                wide = list(struct.unpack(f"<{length // 8}Q", extra[4:4 + length // 8 * 8]))
                if usize == 0xFFFFFFFF and wide:
                    usize = wide.pop(0)
                if csize == 0xFFFFFFFF and wide:
                    csize = wide.pop(0)
                if local == 0xFFFFFFFF and wide:
                    local = wide.pop(0)
            extra = extra[4 + length:]
        entries.append({"name": name, "flags": flags, "method": method,
                        "csize": csize, "size": usize, "local": local})
        pos += 46 + nlen + xlen + clen
    return entries


def find_video(url, headers):
    """Where the archive's video is: name, size, ``data`` (its first byte in
    the archive) and ``block`` (video bytes between two block headers, 0 when
    it is stored as it is)."""
    head, total = _fetch(url, headers, 0, 1024)
    if head[:4] != b"PK\x03\x04":
        raise NotZip()
    tail_start = max(0, total - _TAIL)
    tail, _total = _fetch(url, headers, tail_start, total - tail_start)
    videos = [e for e in _directory(tail, tail_start)
              if os.path.splitext(e["name"])[1].lower() in _VIDEO_TYPES and e["size"] > 0]
    if not videos:
        raise Unsupported("no video in it")
    video = max(videos, key=lambda e: e["size"])
    if video["flags"] & 1 or video["method"] not in (0, 8):
        raise Unsupported("encrypted or compressed")

    local, _total = _fetch(url, headers, video["local"], 30)
    if local[:4] != b"PK\x03\x04":
        raise Unsupported("a damaged entry")
    data = video["local"] + 30 + sum(struct.unpack("<HH", local[26:30]))
    video.update(data=data, block=0)
    if video["method"] == 0:
        return video

    def block_length(number, step):
        raw, _t = _fetch(url, headers, data + number * step, _HEADER)
        kind, length, check = struct.unpack("<BHH", raw)
        if kind & 0b110 or length ^ check != 0xFFFF:
            raise Unsupported("compressed")
        return length

    block = block_length(0, 0)
    if not block:
        raise Unsupported("an empty first block")
    last = (video["size"] - 1) // block
    if video["csize"] - video["size"] - (last + 1) * _HEADER not in (0, 2, _HEADER):
        raise Unsupported("blocks of different lengths")
    # The same all the way: one in the middle and the last one are in place.
    if last and (block_length(last // 2, block + _HEADER) != block
                 or block_length(last, block + _HEADER) != video["size"] - last * block):
        raise Unsupported("blocks of different lengths")
    video["block"] = block
    return video


class ZipSession:
    """One video in an archive, for seek_proxy's request handler."""

    def __init__(self, url, headers, video):
        self.id = new_session_id()
        self.url = url
        self.headers = dict(headers or {})
        self.size = video["size"]
        self.data = video["data"]
        self.block = video["block"]
        self.content_type = _VIDEO_TYPES[os.path.splitext(video["name"])[1].lower()]
        self.closed = False

    def close(self):
        self.closed = True

    def place(self, pos):
        """Where in the archive the video's byte ``pos`` is."""
        if not self.block:
            return self.data + pos
        return self.data + pos + (pos // self.block + 1) * _HEADER

    def send(self, wfile, pos, end):
        """Write the video's bytes ``pos``..``end`` (inclusive)."""
        retries = 0
        while pos <= end and not self.closed:
            try:
                start = self.place(pos)
                with seek_proxy._request(self.url, self.headers, start, end=self.place(end)) as resp:
                    if resp.status != 206 or seek_proxy._content_range_start(resp) != start:
                        raise IOError(f"unexpected answer {resp.status}")
                    while pos <= end and not self.closed:
                        want = min(_CHUNK, end - pos + 1)
                        if self.block:
                            want = min(want, self.block - pos % self.block)
                        chunk = resp.read(want)
                        if not chunk:
                            raise IOError("the host closed early")
                        try:
                            wfile.write(chunk)
                        except OSError:
                            return  # mpv went elsewhere
                        pos += len(chunk)
                        retries = 0
                        if self.block and pos <= end and pos % self.block == 0:
                            header = resp.read(_HEADER)
                            if len(header) < _HEADER:
                                raise IOError("the host closed early")
                            kind, length, check = struct.unpack("<BHH", header)
                            if kind & 0b110 or length ^ check != 0xFFFF:
                                logger.warning(f"[ZipProxy] {self.id}: no block header at {pos}")
                                return
            except Exception as e:
                retries += 1
                if self.closed or retries > _MAX_RETRIES:
                    logger.warning(f"[ZipProxy] {self.id}: gave up at {pos}/{self.size}: {e}")
                    return
                time.sleep(min(2 ** (retries - 1), 5))


def prepare(url, headers=None, still_wanted=lambda: True):
    """The local link of the video in the ZIP archive at ``url``, or None when
    it is no such archive. Blocking; call it off the main thread."""
    try:
        video = find_video(url, headers or {})
    except NotZip:
        return None
    except Unsupported as e:
        logger.info(f"[ZipProxy] archive left to mpv: {e}")
        return None
    except Exception as e:
        logger.info(f"[ZipProxy] could not look into the link: {type(e).__name__}: {e}")
        return None
    if not still_wanted():
        return None  # and leave the next stream's session alone
    session = ZipSession(url, headers, video)
    name = urllib.parse.quote(os.path.basename(video["name"])[-80:], safe="._-")
    logger.info(f"[ZipProxy] {video['size']} byte video, blocks of {video['block']}, as session {session.id}")
    return f"http://127.0.0.1:{seek_proxy.add_session(session)}/zip/{session.id}/{name}"
