# title_logos.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Title artwork ("logo") for a catalog item, shown in place of its name.

Sources, in order: the item's own ``logo``, Stremio's artwork service for IMDb
ids (no API call), then TMDB's image list (one cached request per title).
``load_title_logo`` walks that chain into a ``Gtk.Picture`` and calls
``on_missing`` when no source has artwork.
"""

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from .movie_widget import BASE_DIR, load_image_into_picture

_TT_RE = re.compile(r"^(tt\d{7,9})")

# TMDB lookups resolved this session: (kind, id) -> url or "" (none).
_TMDB_LOGOS = {}
_TMDB_LOCK = threading.Lock()
_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="title-logo")

# Which artwork URL worked for a title (or "" for none), kept across runs so a
# card loads its logo straight from the image cache instead of walking the
# source chain again. "No artwork" is re-checked after NEGATIVE_TTL.
_STORE_PATH = os.path.join(BASE_DIR, "title_logos.json")
NEGATIVE_TTL = 7 * 24 * 3600
STORE_LIMIT = 20000
_store = None
_store_lock = threading.Lock()
_save_pending = False


def item_key(item):
    if not isinstance(item, dict):
        return ""
    item_id = _imdb_id(item) or str(item.get("id") or item.get("imdb_id") or "")
    return f"{_kind(item)}:{item_id}" if item_id else ""


def _load_store():
    global _store
    if _store is None:
        try:
            with open(_STORE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            _store = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _store = {}
    return _store


def cached_logo(key):
    """The remembered URL for ``key``: a URL, "" (known to have none), or
    ``None`` when unknown or the "none" answer has expired."""
    if not key:
        return None
    with _store_lock:
        entry = _load_store().get(key)
    if not isinstance(entry, list) or len(entry) != 2:
        return None
    url, stamp = entry
    if url:
        return url
    return "" if time.time() - float(stamp or 0) < NEGATIVE_TTL else None


def remember_logo(key, url):
    global _save_pending
    if not key:
        return
    with _store_lock:
        store = _load_store()
        if store.get(key, [None])[0] == url:
            return
        store[key] = [url, int(time.time())]
        if len(store) > STORE_LIMIT:
            # Oldest entries go first (insertion order is age order here).
            for old in list(store)[: len(store) - STORE_LIMIT]:
                store.pop(old, None)
        if _save_pending:
            return
        _save_pending = True
    GLib.timeout_add_seconds(3, _save_store)


def _save_store():
    global _save_pending
    with _store_lock:
        _save_pending = False
        snapshot = dict(_load_store())

    def write():
        try:
            os.makedirs(os.path.dirname(_STORE_PATH), exist_ok=True)
            tmp = _STORE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, separators=(",", ":"))
            os.replace(tmp, _STORE_PATH)
        except OSError as e:
            print(f"[title_logos] could not save logo cache: {e}")

    threading.Thread(target=write, daemon=True).start()
    return False


def _http(url):
    if isinstance(url, str):
        url = url.strip()
        if url.startswith("//"):
            url = "https:" + url
        if url.startswith(("http://", "https://")):
            return url
    return ""


def _imdb_id(item):
    for value in (item.get("imdb_id"), item.get("id"), *(item.get("alias_ids") or [])):
        m = _TT_RE.match(str(value or ""))
        if m:
            return m.group(1)
    return ""


def _kind(item):
    kind = str(item.get("type") or item.get("media_type") or "movie").lower()
    return "series" if kind in ("series", "tv", "anime") else "movie"


def direct_logo_urls(item):
    """Logo URLs that need no lookup: the item's own, then Stremio's for IMDb ids."""
    if not isinstance(item, dict):
        return []
    urls = []
    own = _http(item.get("logo"))
    if own:
        urls.append(own)
    tt = _imdb_id(item)
    if tt:
        urls.append(f"https://images.metahub.space/logo/medium/{tt}/img")
    return urls


_TMDB_LOGO_SIZE_RE = re.compile(r"(image\.tmdb\.org/t/p/)w\d+/")
# Widest TMDB logo size below "original".
_TMDB_LOGO_MAX_W = 500


def sized_logo_url(url, decode_w):
    """``url``, switched to TMDB's original artwork when the picture is
    decoded wider than TMDB's largest fixed size (so it is never enlarged)."""
    if url and decode_w > _TMDB_LOGO_MAX_W:
        return _TMDB_LOGO_SIZE_RE.sub(r"\1original/", url)
    return url


def _pick_tmdb_logo(logos):
    def rank(lg):
        lang = lg.get("iso_639_1")
        # English first, then language-neutral, then anything; best voted.
        return (0 if lang == "en" else 1 if not lang else 2, -(lg.get("vote_average") or 0))
    logos = [lg for lg in logos or [] if lg.get("file_path")]
    if not logos:
        return ""
    return f"https://image.tmdb.org/t/p/w500{sorted(logos, key=rank)[0]['file_path']}"


def fetch_tmdb_logo(item):
    """TMDB logo URL for ``item`` or ``""``. Blocking; call off the main thread."""
    from . import tmdb_helper
    kind = _kind(item)
    item_id = str(item.get("id") or item.get("imdb_id") or "")
    key = (kind, item_id)
    with _TMDB_LOCK:
        if key in _TMDB_LOGOS:
            return _TMDB_LOGOS[key]
    url = ""
    try:
        tmdb_id, path = tmdb_helper.resolve_tmdb_ref(
            item_id, media_type=kind, title=item.get("title") or item.get("name"),
            year=item.get("year"))
        api_key = tmdb_helper.get_tmdb_api_key() if tmdb_id else None
        if tmdb_id and api_key:
            data = tmdb_helper._get_cached_request(
                f"https://api.themoviedb.org/3/{path}/{tmdb_id}/images"
                f"?api_key={api_key}&include_image_language=en,null",
                max_age_hours=tmdb_helper.METADATA_CACHE_HOURS, timeout=5.0)
            url = _pick_tmdb_logo((data or {}).get("logos"))
    except Exception as e:
        print(f"[title_logos] TMDB logo lookup failed for {item_id!r}: {e}")
    with _TMDB_LOCK:
        _TMDB_LOGOS[key] = url
    return url


class LogoPicture(Gtk.Picture):
    """Picture whose size is the artwork scaled to fit ``max_w`` x ``max_h``.

    A plain Gtk.Picture asks for the image's pixel size (decoded at 2x for
    sharpness), and a size request only sets a minimum, so logos came out
    twice as large as intended and pushed the Home banner taller.
    """

    def __init__(self, max_w, max_h):
        super().__init__()
        self._max = (max(1, int(max_w)), max(1, int(max_h)))
        self.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.set_can_shrink(True)

    def set_max(self, max_w, max_h):
        """Change the box the artwork is fitted into (the Home banner grows
        its title with the window)."""
        new = (max(1, int(max_w)), max(1, int(max_h)))
        if new != self._max:
            self._max = new
            self.queue_resize()

    def fitted_size(self):
        paintable = self.get_paintable()
        if paintable is None:
            return 0, 0
        w, h = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        if w <= 0 or h <= 0:
            return 0, 0
        max_w, max_h = self._max
        scale = min(max_w / w, max_h / h)
        return max(1, int(w * scale)), max(1, int(h * scale))

    def do_measure(self, orientation, for_size):
        w, h = self.fitted_size()
        size = w if orientation == Gtk.Orientation.HORIZONTAL else h
        return size, size, -1, -1

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE


def make_logo_picture(max_w, max_h, halign=Gtk.Align.START):
    """A hidden picture that shows itself, sized to the artwork, once loaded."""
    picture = LogoPicture(max_w, max_h)
    picture.set_visible(False)
    picture.set_halign(halign)
    picture.add_css_class("title-logo")

    def on_paintable(pic, _pspec):
        if pic.get_paintable() is None:
            return
        pic.queue_resize()
        pic.set_visible(True)
        # Loaded: remember which source had the artwork.
        # Stored at the fixed size, so a small card never fetches the
        # original artwork a large banner asked for.
        url = getattr(pic, "_popcornbox_image_url", "") or ""
        url = url.replace("image.tmdb.org/t/p/original/", f"image.tmdb.org/t/p/w{_TMDB_LOGO_MAX_W}/")
        remember_logo(getattr(pic, "_title_logo_key", ""), url)

    picture.connect("notify::paintable", on_paintable)
    return picture


def load_title_logo(item, picture, max_w, max_h, on_missing=None):
    """Load ``item``'s title artwork into ``picture`` (from ``make_logo_picture``)."""
    if not isinstance(item, dict):
        if on_missing:
            on_missing()
        return
    # Decode at 2x for HiDPI; the picture is sized from the artwork itself.
    w, h = int(max_w * 2), int(max_h * 2)
    key = item_key(item)
    known = cached_logo(key)
    if not known:
        # A provider's card: by its own id nothing is found, and a search for
        # its post name may have been remembered as "none".
        from .hero_details import identified
        item = identified(item)
        key = item_key(item)
        known = cached_logo(key)
    picture._title_logo_key = key
    if known == "":
        if on_missing:
            on_missing()
        return
    tried = list(direct_logo_urls(item))
    if known:
        # Straight to the source that worked last time (usually an image
        # cache hit); the rest of the chain only if it stopped working.
        tried = [known] + [u for u in tried if u != known]

    def missing():
        remember_logo(key, "")
        if on_missing:
            on_missing()
        return False

    def try_tmdb():
        def work():
            url = fetch_tmdb_logo(item)
            GLib.idle_add(apply_tmdb, url)
        _POOL.submit(work)

    def apply_tmdb(url):
        if url and url not in tried:
            load_image_into_picture(sized_logo_url(url, w), picture, width=w, height=h, crop=False,
                                    upscale=False, on_error=missing, is_priority=True)
        else:
            missing()
        return False

    def step(index):
        if index < len(tried):
            load_image_into_picture(sized_logo_url(tried[index], w), picture, width=w, height=h,
                                    crop=False, upscale=False,
                                    on_error=lambda: step(index + 1), is_priority=True)
        else:
            try_tmdb()
        return False

    step(0)
