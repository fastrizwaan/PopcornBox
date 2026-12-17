# api_catalog_pages.py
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

"""Oversized catalog pages: streaming the first metas out of a huge response, and remembering which catalogs are oversized."""

import json
import urllib.request
import urllib.parse
import urllib.error
import os
import time
import hashlib
import logging
import threading
import re
from .net_utils import _retry_after_seconds, _get_provider_host


_OVERSIZED_PAGE_MIN = 300          # a response this long, and 4x the page size,


_OVERSIZED_CATALOGS = {}           # catalog URL without skip -> True


_OVERSIZED_LOCK = threading.Lock()


_STREAM_CHUNK_BYTES = 32 * 1024


_METAS_ARRAY_RE = re.compile(r'"metas"\s*:\s*\[')


def _is_oversized_response(count, page_limit):
    return count >= _OVERSIZED_PAGE_MIN and count > 4 * max(1, page_limit or 0)


def _mark_oversized_catalog(url_noskip):
    with _OVERSIZED_LOCK:
        if len(_OVERSIZED_CATALOGS) > 512:
            _OVERSIZED_CATALOGS.clear()
        _OVERSIZED_CATALOGS[url_noskip] = True


def _is_oversized_catalog(url_noskip):
    with _OVERSIZED_LOCK:
        return url_noskip in _OVERSIZED_CATALOGS


class _MetaStreamParser:
    """Pulls the objects of a response's top-level "metas" array out of text
    as it arrives; the text it was fed is kept whole for the cache."""

    def __init__(self):
        self.text = ""
        self.pos = 0
        self.state = "seek"
        self.metas = []
        self._decoder = json.JSONDecoder()

    def feed(self, chunk):
        self.text += chunk
        if self.state == "seek":
            match = _METAS_ARRAY_RE.search(self.text)
            if not match:
                return
            self.pos = match.end()
            self.state = "items"
        text = self.text
        while self.state == "items":
            pos = self.pos
            while pos < len(text) and text[pos] in " \t\r\n,":
                pos += 1
            self.pos = pos
            if pos >= len(text):
                return
            if text[pos] == "]":
                self.state = "done"
                return
            try:
                obj, end = self._decoder.raw_decode(text, pos)
            except ValueError:
                return  # the object is not complete yet
            self.metas.append(obj)
            self.pos = end


def _store_cached_response(url, data, data_str):
    """Put a fetched response in the memory and disk caches _get_cached_request reads."""
    now = time.time()
    with _api._MEM_CACHE_LOCK:
        while len(_api._MEM_CACHE) >= _api._MEM_CACHE_MAX_ITEMS:
            _api._MEM_CACHE.pop(next(iter(_api._MEM_CACHE)), None)
        _api._MEM_CACHE[url] = (data, now)
    cache_file = os.path.join(_api.CACHE_DIR, hashlib.md5(url.encode()).hexdigest())
    temp_file = f"{cache_file}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        _api._prune_disk_cache_if_needed(now)
        with open(temp_file, "w", encoding="utf-8") as f:
            f.write(data_str)
        os.replace(temp_file, cache_file)
    except Exception:
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass


def _stream_catalog_first_metas(url, need, timeout=15.0, is_cancelled=None):
    """The first ``need`` metas of a catalog response as soon as they arrive.

    Returns ``(metas, has_more)``, or None when the caller should use the
    ordinary request (fresh cache, host cooling down, another request already
    in flight, or the stream failed before a page was read).
    """
    if not url or _api._get_cached_request_uncollapsed(url, cache_only=True) is not None:
        return None
    host = _get_provider_host(url)
    if _api.is_provider_in_cooldown(url) or _api._is_host_marked_offline(host):
        return None

    with _api._REQUEST_INFLIGHT_LOCK:
        if url in _api._REQUEST_INFLIGHT:
            return None
        pending = {"event": threading.Event(), "result": None, "owner_cancelled": False}
        _api._REQUEST_INFLIGHT[url] = pending

    first = {"metas": None, "more": False}
    first_ready = threading.Event()

    def hand_over(metas, more):
        if not first_ready.is_set():
            first["metas"] = metas
            first["more"] = more
            first_ready.set()

    def download():
        import codecs
        result = None
        try:
            with _api._acquire_catalog_window(host, may_wait=True) as slot_open:
                if not slot_open:
                    return
                headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
                request = urllib.request.Request(url, headers=headers)
                parser = _MetaStreamParser()
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                with urllib.request.urlopen(request, timeout=timeout, context=_api._SSL_CONTEXT) as response:
                    while True:
                        chunk = response.read(_STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        parser.feed(decoder.decode(chunk))
                        if len(parser.metas) > need:
                            hand_over(parser.metas[:need], True)
                    parser.feed(decoder.decode(b"", final=True))
            if not parser.text.strip():
                return
            data = json.loads(parser.text)
            if not isinstance(data, dict) or data.get("meta") == []:
                return
            metas = data.get("metas") if isinstance(data.get("metas"), list) else []
            with _api._OFFLINE_HOSTS_LOCK:
                _api._OFFLINE_HOSTS.pop(host, None)
                _api._OFFLINE_HOST_FAIL_COUNT.pop(host, None)
            _store_cached_response(url, data, parser.text)
            result = data
            hand_over(metas[:need], len(metas) > need)
        except urllib.error.HTTPError as error:
            if error.code == 429:
                cooldown_secs = _retry_after_seconds(getattr(error, "headers", None),
                                                     default=_api._CATALOG_429_COOLDOWN, floor=30)
                _api.set_provider_cooldown(url, duration_seconds=cooldown_secs, reason="HTTP 429 Too Many Requests")
            elif error.code in (500, 502, 503, 504):
                _api._record_offline_host_failure(host)
            logging.debug(f"Streaming catalog fetch got HTTP {error.code} for {url}")
        except Exception as error:
            logging.debug(f"Streaming catalog fetch failed for {url}: {error}")
            if not first_ready.is_set():
                _api._record_offline_host_failure(host)
        finally:
            with _api._REQUEST_INFLIGHT_LOCK:
                pending["result"] = result
                if _api._REQUEST_INFLIGHT.get(url) is pending:
                    del _api._REQUEST_INFLIGHT[url]
                pending["event"].set()
            hand_over(None, False)

    threading.Thread(target=download, daemon=True, name="CatalogStream").start()

    deadline = time.time() + timeout + _api._CATALOG_SLOT_WAIT
    while not first_ready.wait(0.1):
        if (is_cancelled and is_cancelled()) or time.time() > deadline:
            # The download keeps going and still lands in the cache.
            return None
    if first["metas"] is None:
        return None
    return first["metas"], first["more"]


def fetch_genre_counts(media_type="movie"):
    return {}


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
