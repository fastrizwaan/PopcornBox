# growing_file.py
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


"""Playing a download that is still running.

mpv takes the end of a file as the end of the film. Read through this local
server the end of an unfinished file is a wait instead: playback buffers for
a moment and goes on as more arrives, until the download is over."""

import logging
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .local_server import register_port, reject_foreign_host

logger = logging.getLogger("PopcornBox.GrowingFile")

_CHUNK = 256 * 1024
_POLL_SECONDS = 0.25
_FAR_AWAY = 1 << 50
# mpv gives up on a connection silent for this long (window_playback).
NETWORK_TIMEOUT = 180

_lock = threading.Lock()
_port = None
_files = {}  # token -> (path, still_growing)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_HEAD(self):
        self._answer(False)

    def do_GET(self):
        self._answer(True)

    def _answer(self, send_body):
        if reject_foreign_host(self):
            return
        self.close_connection = True
        entry = _files.get(self.path.strip("/").rsplit("/", 1)[-1])
        try:
            source = open(existing(entry[0]), "rb") if entry else None
        except OSError:
            source = None
        if source is None:
            self.send_error(404)
            return
        with source:
            asked = re.match(r"bytes=(\d+)-", self.headers.get("Range") or "")
            start = int(asked[1]) if asked else 0
            if start > os.fstat(source.fileno()).st_size:
                # The index at the end of a finished file, say: not there yet.
                self.send_response(416)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            # The length is not known. Chunks mark the end, or mpv would take
            # it for a lost connection and try again for ten seconds.
            self.send_response(206 if start else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Connection", "close")
            self.send_header("Transfer-Encoding", "chunked")
            if start:
                # An end is required, but it is not known either: far away.
                self.send_header("Content-Range", f"bytes {start}-{_FAR_AWAY}")
            self.end_headers()
            if send_body:
                source.seek(start)
                self._send(source, entry[1])

    def _send(self, source, still_growing):
        try:
            while True:
                more = still_growing()  # asked first, so the last bytes count
                data = source.read(_CHUNK)
                if data:
                    self.wfile.write(b"%x\r\n%b\r\n" % (len(data), data))
                elif more:
                    time.sleep(_POLL_SECONDS)
                else:
                    self.wfile.write(b"0\r\n\r\n")
                    return
        except OSError:
            pass  # mpv closed it: a seek, or the end of playback

    def log_message(self, *args):
        pass


def existing(path):
    """``path`` or, once the download is over, its final name."""
    if not os.path.exists(path) and path.endswith(".part"):
        return path[:-5]
    return path


def _ensure_server():
    global _port
    with _lock:
        if _port is None:
            server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            server.daemon_threads = True
            _port = server.server_address[1]
            register_port(_port)
            threading.Thread(target=server.serve_forever, daemon=True, name="GrowingFileServer").start()
        return _port


def url_for(path, still_growing):
    """A link that plays ``path`` for as long as ``still_growing()`` is true."""
    port = _ensure_server()
    token = secrets.token_hex(8)
    _files.clear()  # one player: the file before is not needed any more
    _files[token] = (path, still_growing)
    return f"http://127.0.0.1:{port}/growing/{token}"


def is_growing(url):
    """Whether the file a url_for() link plays is still being downloaded."""
    entry = _files.get(str(url).rsplit("/", 1)[-1]) if path_of(url) else None
    return bool(entry and entry[1]())


def path_of(url):
    """The file a url_for() link plays, or None."""
    if not isinstance(url, str) or not url.startswith("http://127.0.0.1:") or "/growing/" not in url:
        return None
    entry = _files.get(url.rsplit("/", 1)[-1])
    return entry[0] if entry else None
