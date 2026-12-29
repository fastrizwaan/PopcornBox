# subtitle_files.py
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


"""A stream's subtitle files, downloaded before mpv gets them.

mpv opens a subtitle URL itself, but not safely: ``sub-add`` waits for the
download, and when the stream is replaced just as one ends, the file can stay
marked as cancelled in the new stream. mpv 0.41's core then loops forever in
sub_preload(), and with it everything that asks mpv for anything."""

import hashlib
import os
import tempfile
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .hls_inspect import _remote_request

MAX_BYTES = 20 * 1024 * 1024
_EXTENSIONS = (".vtt", ".webvtt", ".srt", ".ass", ".ssa", ".sub", ".ttml")
_folder = None
_lock = threading.Lock()
# A few at a time: some hosts stall on many at once.
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="SubtitleFile")


def is_remote(path):
    return str(path or "").lower().startswith(("http://", "https://"))


def is_from_stream(path):
    """True for a stream's own subtitle: its web address, or our copy of it."""
    return is_remote(path) or bool(_folder and str(path or "").startswith(_folder.name + os.sep))


# {a copy timed for the video that plays: (the file it was made from, its title)}
_synced = {}


def note_synced_copy(copy, path, title):
    _synced[str(copy)] = (path, title)


def is_synced_copy(path):
    return str(path or "") in _synced


def unsynced(path, title=None):
    """(path, title) of the file a synced copy was made from; any other
    subtitle's as they are. Only the file is remembered or used again."""
    return _synced.get(str(path or ""), (path, title))


def is_playlist(url):
    """A subtitle in several parts: mpv reads those as they come, on a thread."""
    return ".m3u8" in str(url).lower()


def _file_for(url):
    global _folder
    with _lock:
        if _folder is None:
            _folder = tempfile.TemporaryDirectory(prefix="popcornbox-subtitles-")
    ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
    return os.path.join(_folder.name, hashlib.sha256(url.encode()).hexdigest()[:24]
                        + (ext if ext in _EXTENSIONS else ".vtt"))


def local_copy(url, headers=None, timeout=15):
    """Path of ``url``'s subtitle file on this computer, downloaded once."""
    path = _file_for(url)
    if os.path.exists(path):
        return path
    request = _remote_request(url, headers={k: v for k, v in (headers or {}).items() if v})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(MAX_BYTES + 1)
    if not data.strip() or len(data) > MAX_BYTES:
        raise OSError(f"not a subtitle file ({len(data)} bytes)")
    part = f"{path}.{threading.get_ident()}.part"
    with open(part, "wb") as f:
        f.write(data)
    os.replace(part, path)
    return path


def fetch(url, headers=None):
    """A Future of the path to give mpv for ``url``."""
    return _pool.submit(lambda: url if is_playlist(url) else local_copy(url, headers))
