# net_utils.py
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

"""Low-level HTTP helpers: TLS context, chunked decoding, Retry-After parsing, URL scheme checks, capped decompression and atomic file writes."""

import urllib.request
import urllib.parse
import urllib.error
import os
import time
import ssl
import zlib
import threading


def _create_ssl_context():
    try:
        # Keep the platform CA store and hostname verification enabled. Add-on
        # URLs are user supplied, so accepting arbitrary certificates would
        # allow a network attacker to replace metadata and stream responses.
        return ssl.create_default_context()
    except Exception:
        return None


def _decode_chunked(data):
    """Decode an HTTP chunked transfer-encoded body. Returns None on error."""
    result = []
    pos = 0
    while pos < len(data):
        # Find the chunk size line.
        nl = data.find(b"\r\n", pos)
        if nl < 0:
            break
        size_str = data[pos:nl].decode("ascii", errors="replace").strip()
        if not size_str:
            pos = nl + 2
            continue
        try:
            chunk_size = int(size_str.split(";", 1)[0], 16)
        except ValueError:
            return None
        if chunk_size == 0:
            break
        start = nl + 2
        end = start + chunk_size
        if end > len(data):
            result.append(data[start:])
            break
        result.append(data[start:end])
        pos = end + 2  # skip trailing \r\n
    return b"".join(result) if result else None


def _remember_bounded_host_state(mapping, host, value, limit=512):
    """Update an insertion-ordered host map while bounding retained entries."""
    mapping.pop(host, None)
    mapping[host] = value
    while len(mapping) > limit:
        mapping.pop(next(iter(mapping)))


def _retry_after_seconds(headers, default=300, floor=30, cap=1800):
    """Back-off seconds for an HTTP 429, from a delta-seconds or HTTP-date header."""
    raw = None
    try:
        raw = headers.get("Retry-After") if headers is not None else None
    except Exception:
        raw = None
    if not raw:
        return default
    secs = None
    try:
        secs = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        try:
            import email.utils
            parsed = email.utils.parsedate_to_datetime(str(raw).strip())
            secs = int(parsed.timestamp() - time.time())
        except Exception:
            secs = None
    if secs is None:
        return default
    return max(floor, min(secs, cap))


class _CancelCheckAsEvent:
    """Adapts an `is_cancelled` callable to the abort_event API the host slots take."""
    def __init__(self, fn):
        self._fn = fn

    def is_set(self):
        try:
            return bool(self._fn())
        except Exception:
            return False


def _get_provider_host(url_or_manifest):
    if not url_or_manifest:
        return ""
    try:
        parsed = urllib.parse.urlparse(str(url_or_manifest))
        host = parsed.netloc.lower()
        return host if host else str(url_or_manifest).lower()
    except Exception:
        return str(url_or_manifest).lower()


def _is_remote_http_url(url):
    """True for an http(s) URL with a host. Addon-supplied URLs are untrusted:
    urllib would otherwise also open file://, ftp:// and data: URLs."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def _decompress_capped(data, wbits, limit):
    """Decompress *data* but never produce more than *limit* bytes."""
    decoder = zlib.decompressobj(wbits)
    out = decoder.decompress(data, limit)
    if decoder.unconsumed_tail or len(out) > limit:
        raise ValueError("decompressed response exceeds size limit")
    return out


def _write_file_atomically(file_path, data):
    # Write via temp file + rename so a crash never leaves a partial
    # .srt that a later playback would load as a valid subtitle.
    temp_path = f"{file_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(temp_path, 'wb') as f:
            f.write(data)
        os.replace(temp_path, file_path)
    except Exception:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass
        raise
