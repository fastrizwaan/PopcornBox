# window_common.py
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

"""Constants, stream-ranking helpers, the horizontal carousel wrapper and GL entry points shared by the main window modules."""

from gettext import gettext as _
import gi
import ctypes
import threading
from .utils import (
    logger,
)
from . import api
from .stream_rank import (  # noqa: F401
    _streams_match,
    _stream_identity,
    _stream_matches_provider,
    is_torrent_stream,
    is_direct_stream,
    is_youtube_stream,
    _normalize_stream_quality,
    get_stream_priority_tier,
    stream_quality_rank,
    is_first_choice_quality,
    is_user_picked_stream,
    stream_provider_rank,
    stream_type_rank,
    order_resume_queue,
    stream_sort_key_all,
    play_rank_allows,
    play_rank_key,
    SEARCH_TIER_ID,
    SEARCH_TIER_CATALOG,
    SEARCH_TIER_TITLE,
    ID_STREAM_GRACE_SECONDS,
    PREFERRED_TYPE_WAIT_SECONDS,
    stream_search_tier,
    play_should_wait_for_id_stream,
    play_should_wait_for_type,
    _stream_addon_rank,
)
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk


DISCOVER_ROW_CARD_LIMIT = 30
# Extra catalog pages a Home row may fetch when hidden titles (watched,
# unreleased, filtered) leave it short.
DISCOVER_ROW_FILL_PAGES = 3
MAX_ADDON_SEARCH_PAGES = 500

STREAM_LOADING_TIMEOUT_SECONDS = 30
# Torrents must find peers before any bytes arrive, so metadata discovery
# routinely outlasts the HTTP-oriented 20s window.
TORRENT_LOADING_TIMEOUT_SECONDS = 180

# Resuming only a few seconds in skips the intro, and since the position is
# saved every few seconds an aborted start makes the next attempt resume even
# later. Only a substantive position is worth resuming from.
RESUME_MIN_POSITION_SECONDS = 10


def stream_loading_timeout_seconds():
    from . import app_prefs
    return app_prefs.get("stream_loading_timeout_seconds")


def torrent_loading_timeout_seconds():
    from . import app_prefs
    return app_prefs.get("torrent_loading_timeout_seconds")


def resume_min_position_seconds():
    from . import app_prefs
    return app_prefs.get("resume_min_position_seconds")

HOME_ALLOWED_MEDIA_TYPES = {
    "movie", "movies", "film", "films",
    "series", "tvshow", "tv_series", "tvshows",
    "anime",
}

HOME_EXCLUDED_MEDIA_TYPES = {
    "tv", "channel", "channels", "tvchannel", "tvchannels",
    "live", "livetv", "iptv",
    "music", "radio", "radios", "podcast", "podcasts", "audio",
}

def sanitize_stream_url(url):
    """Sanitize HTTP/HTTPS stream URLs by percent-encoding spaces, brackets and control characters in path."""
    if not url or not isinstance(url, str):
        return url
    if not url.startswith(("http://", "https://")):
        return url
    try:
        import urllib.parse
        parts = urllib.parse.urlsplit(url)
        clean_path = urllib.parse.unquote(parts.path)
        quoted_path = urllib.parse.quote(clean_path, safe="/:@&=+$,;~*()!'")
        clean_query = parts.query.replace(" ", "%20") if parts.query else ""
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, quoted_path, clean_query, parts.fragment))
    except Exception:
        return url.replace(" ", "%20")

def _is_torrent_stream(stream):
    if not isinstance(stream, dict):
        return False
    url = stream.get("url") or stream.get("magnet")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return False
    return bool(url or stream.get("hash") or stream.get("infoHash"))

def _is_event_set(event):
    if event is None:
        return False
    fn = getattr(event, "is_set", None)
    if callable(fn):
        return fn() is True
    return False

def _wrap_horizontal_carousel(scrolled_window):
    """Hide horizontal scrollbar and wrap a ScrolledWindow with < and > nav buttons."""
    scrolled_window.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
    h_sb = scrolled_window.get_hscrollbar()
    if h_sb:
        h_sb.set_visible(False)

    overlay = Gtk.Overlay()
    overlay.set_hexpand(True)
    overlay.set_vexpand(False)
    overlay.set_child(scrolled_window)

    left_btn = Gtk.Button(icon_name="go-previous-symbolic")
    left_btn.add_css_class("circular")
    left_btn.add_css_class("carousel-nav-btn")
    left_btn.set_halign(Gtk.Align.START)
    left_btn.set_valign(Gtk.Align.CENTER)
    left_btn.set_margin_start(6)
    left_btn.set_tooltip_text(_("Scroll Left"))
    left_btn.set_visible(False)

    right_btn = Gtk.Button(icon_name="go-next-symbolic")
    right_btn.add_css_class("circular")
    right_btn.add_css_class("carousel-nav-btn")
    right_btn.set_halign(Gtk.Align.END)
    right_btn.set_valign(Gtk.Align.CENTER)
    # Clears the page's vertical overlay scrollbar, which floats over the
    # rows' right edge (about 14 px wide while hovered).
    right_btn.set_margin_end(18)
    right_btn.set_tooltip_text(_("Scroll Right"))
    right_btn.set_visible(False)

    overlay.add_overlay(left_btn)
    overlay.add_overlay(right_btn)

    hadj = scrolled_window.get_hadjustment()

    def _update_nav_buttons(*_args):
        val = hadj.get_value()
        page_size = hadj.get_page_size()
        upper = hadj.get_upper()
        left_btn.set_visible(val > 2.0)
        right_btn.set_visible(
            page_size > 0
            and upper > page_size + 2.0
            and (val + page_size) < (upper - 2.0)
        )

    def _scroll_carousel(direction):
        anim_id = getattr(overlay, "_carousel_anim_id", 0)
        if anim_id:
            try:
                GLib.source_remove(anim_id)
            except Exception:
                pass
            overlay._carousel_anim_id = 0

        start_val = hadj.get_value()
        page_size = hadj.get_page_size()
        max_val = max(0.0, hadj.get_upper() - page_size)
        step = max(180.0, page_size * 0.75)
        target_val = max(0.0, min(max_val, start_val + direction * step))
        if abs(target_val - start_val) < 1.0:
            _update_nav_buttons()
            return

        duration_ms = 220.0
        start_us = GLib.get_monotonic_time()

        def _tick():
            elapsed_ms = (GLib.get_monotonic_time() - start_us) / 1000.0
            t = min(1.0, elapsed_ms / duration_ms)
            eased = 1.0 - ((1.0 - t) ** 3)
            hadj.set_value(start_val + (target_val - start_val) * eased)
            if t >= 1.0:
                hadj.set_value(target_val)
                overlay._carousel_anim_id = 0
                return False
            return True

        overlay._carousel_anim_id = GLib.timeout_add(16, _tick)

    hadj.connect("value-changed", _update_nav_buttons)
    hadj.connect("changed", _update_nav_buttons)
    left_btn.connect("clicked", lambda _b: _scroll_carousel(-1))
    right_btn.connect("clicked", lambda _b: _scroll_carousel(1))
    overlay._carousel_left_btn = left_btn
    overlay._carousel_right_btn = right_btn
    overlay._carousel_scroll = scrolled_window
    overlay._update_carousel_nav = _update_nav_buttons
    return overlay


def _find_stream_index(stream, stream_list):
    if not stream or not stream_list: return 0
    idx = _find_stream_index_exact(stream, stream_list)
    return max(0, idx)

def _find_stream_index_exact(stream, stream_list):
    if not stream or not stream_list: return -1
    target_ident = _stream_identity(stream)
    if target_ident and target_ident[0] != "object":
        for idx, item in enumerate(stream_list):
            if _stream_identity(item) == target_ident:
                return idx
    for idx, item in enumerate(stream_list):
        if _streams_match(stream, item):
            return idx
    return -1

def _merge_stream_lists(*stream_lists):
    """Merge parsed stream lists, keeping the first entry for duplicates."""
    merged = []
    seen = set()
    for stream_list in stream_lists:
        for stream in stream_list or []:
            if not isinstance(stream, dict):
                continue
            key = (
                str(stream.get("hash") or stream.get("infoHash") or stream.get("url") or ""),
                str(stream.get("stream_title") or stream.get("title") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(stream)
    return merged

def _discover_item_release_sort_key(item):
    """Return the most precise release value available for newest-first Discover ordering."""
    if not isinstance(item, dict):
        return ""
    from . import api
    if api.is_hidden_unreleased(item):
        return ""
    for key in ("release_date", "first_air_date", "released", "releaseInfo", "release_info", "year"):
        value = item.get(key)
        if value is not None:
            value = str(value).strip()
            if value and value.lower() not in ("unknown", "n/a", "none"):
                return value
    return ""

def _is_plugin_catalog_url(url) -> bool:
    """Nuvio and custom plugin catalogs use virtual URLs instead of manifests."""
    return str(url or "").startswith(("custom://", "nuvio://"))


def _selected_plugin_search_catalogs(filter_addon, section_scope, media_type):
    """Search targets of the plugin picked in Discover's catalog dropdown.

    Plugin catalogs are slow, so global search skips them; they are searched
    only once the user narrows Discover to that plugin (or one of its sections),
    or, for custom plugins, when Preferences opt in to searching them all.
    Custom plugins are not part of api.get_available_search_catalogs, so their
    searchable sections are listed here directly.
    """
    # Opt-in (Preferences > Content): a search with no catalog picked also
    # asks every custom plugin that can search.
    all_custom = False
    if not filter_addon:
        from . import app_prefs
        all_custom = bool(app_prefs.get("discover_custom_plugin_catalogs"))
    if not (all_custom or _is_plugin_catalog_url(filter_addon)):
        return []
    entries = []
    try:
        if all_custom or str(filter_addon).startswith("custom://"):
            from . import custom_plugins
            for cat in custom_plugins.get_catalogs(media_type, include_search_only=True):
                if not all_custom and cat.get("manifest_url") != filter_addon:
                    continue
                if "search" not in (cat.get("extraSupported") or []):
                    continue
                cat_type = str(cat.get("type") or "").lower()
                if media_type in ("movie", "series", "anime") and cat_type not in ("", "all", media_type):
                    continue
                if all_custom and media_type not in ("movie", "series", "anime") and cat_type != media_type:
                    continue  # the extra "other" pass would ask each plugin twice
                entries.append(cat)
    except Exception as e:
        logger.debug(f"Unable to list custom plugin search catalogs: {e}")
    if isinstance(section_scope, dict) and section_scope.get("catalog_id"):
        scoped_id = str(section_scope.get("catalog_id"))
        # A CloudStream row cannot search by itself: its provider's search sections do.
        entries = ([c for c in entries if str(c.get("catalog_id")) == scoped_id]
                   or [c for c in entries if str(c.get("catalog_id") or "").startswith("__search__")])
    return entries


def _extract_active_discover_query(win) -> str:
    q_fn = getattr(win, "_discover_result_search_query", None)
    if callable(q_fn):
        try:
            res = q_fn()
            if isinstance(res, str) and res.strip():
                return res.strip()
        except Exception:
            pass
    cur_q = getattr(win, "current_discover_search_query", None)
    if isinstance(cur_q, str) and cur_q.strip():
        return cur_q.strip()
    return ""

def _find_best_matching_stream(target_stream, candidate_streams, preferred_provider=None, preferred_quality=None):
    return api.find_best_matching_stream(target_stream, candidate_streams, preferred_provider=preferred_provider, preferred_quality=preferred_quality)

def _filter_items_from_available_addons(items):
    """Saved items to show: drops those whose source addon was removed or
    disabled, and those the content filters hide (Hide 18+, Hide R-rated,
    Kids Safe Mode).

    History/favorites/continue-watching rows store the whole item dict,
    including the manifest URL of the catalog that supplied it, so they
    otherwise keep showing content from addons the user just turned off.
    Items without an addon origin (local files, builtin catalogs) are kept.
    The items stay saved; turning a filter off shows them again.
    """
    if not items:
        return []
    from . import database
    addon_state = {}
    for addon in database.get_addons():
        url = str(addon.get("manifest_url") or "").strip()
        if url:
            addon_state[url] = bool(addon.get("enabled", True))
    kept = []
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        url = str(item.get("manifest_url") or "").strip()
        if not url or url.startswith("builtin:") or addon_state.get(url, False):
            kept.append(item)
    return filter_hidden_library_items(kept)


def filter_hidden_library_items(items):
    """Drop saved items the content filters hide."""
    from . import database
    if not items or not database.is_adult_content_hidden():
        return items
    if database.is_adults_only_mode():
        return _saved_items_with_shown_rating(items)
    from .content_filters import is_adult_item, is_content_filtered
    return [it for it in items
            if not (isinstance(it, dict) and (is_adult_item(it) or is_content_filtered(it)))]


# Saved titles whose US rating is being looked up.
_saved_ratings_asked = set()


def _saved_items_with_shown_rating(items):
    """The saved items an "Only" mode shows, by the US ratings known so far.
    The rest are looked up on a worker, and the lists filled again with what
    it finds."""
    from .content_filters import needs_rating_lookup, prefilter_kids_safe_items
    copies = [dict(it) for it in items if isinstance(it, dict)]
    shown = prefilter_kids_safe_items(list(copies))  # on the UI thread: no requests
    unknown = [it for it in copies if needs_rating_lookup(it) and it.get("id") not in _saved_ratings_asked]
    if unknown and threading.current_thread() is threading.main_thread():
        _saved_ratings_asked.update(it.get("id") for it in unknown)

        def look_up():
            found = []
            try:
                found = prefilter_kids_safe_items(list(unknown))
            finally:
                _saved_ratings_asked.difference_update(it.get("id") for it in unknown)
            if found:
                from .settings_sync import refresh_saved_lists
                GLib.idle_add(refresh_saved_lists)

        threading.Thread(target=look_up, name="saved-title-ratings", daemon=True).start()
    return shown


def _fresh_stream_candidates(refreshed, fresh_queue, previous, failed_identities=None):
    """Return newly fetched playable links, excluding known dead links."""
    previous_identity = _stream_identity(previous)
    failed_set = set(failed_identities or ())
    if previous_identity:
        failed_set.add(previous_identity)
    is_direct = is_direct_stream(previous) if previous else False
    is_torrent = is_torrent_stream(previous) if previous else False
    candidates = []
    seen = set()
    ordered = []
    if _stream_link_changed(refreshed, previous):
        ordered.append(refreshed)
    if isinstance(fresh_queue, (list, tuple)):
        ordered.extend(fresh_queue)
    for stream in ordered:
        if not isinstance(stream, dict):
            continue
        if is_direct and not is_direct_stream(stream):
            continue
        if is_torrent and not is_torrent_stream(stream):
            continue
        identity = _stream_identity(stream)
        if identity is None or identity in failed_set or identity in seen:
            continue
        seen.add(identity)
        stream["_refreshed"] = True
        candidates.append(stream)
    return candidates


def _merge_fresh_stream_queue(primary, fallback=(), exclude_streams=(), failed_identities=None):
    excluded = {_stream_identity(stream) for stream in (exclude_streams or ())}
    if failed_identities:
        excluded.update(failed_identities)
    target_stream = None
    for s in list(primary or ()) + list(fallback or ()):
        if isinstance(s, dict):
            target_stream = s
            break
    is_direct = is_direct_stream(target_stream) if target_stream else False
    is_torrent = is_torrent_stream(target_stream) if target_stream else False

    merged = []
    seen = set()
    for stream in list(primary or ()) + list(fallback or ()):
        if not isinstance(stream, dict):
            continue
        if is_direct and not is_direct_stream(stream):
            continue
        if is_torrent and not is_torrent_stream(stream):
            continue
        identity = _stream_identity(stream)
        if identity is not None and (identity in excluded or identity in seen):
            continue
        if identity is not None:
            seen.add(identity)
        merged.append(stream)
    return merged

def _stream_link_changed(refreshed, previous):
    """True when a refresh actually produced a different playable link."""
    if not isinstance(refreshed, dict) or not refreshed:
        return False
    old = previous if isinstance(previous, dict) else {}
    import urllib.parse
    r_link = urllib.parse.unquote(str(refreshed.get("url") or refreshed.get("magnet") or "")).strip().rstrip("/")
    o_link = urllib.parse.unquote(str(old.get("url") or old.get("magnet") or "")).strip().rstrip("/")
    return bool(r_link and r_link != o_link)


libegl = ctypes.CDLL("libEGL.so.1")
egl_get_proc_address = libegl.eglGetProcAddress
egl_get_proc_address.restype = ctypes.c_void_p
egl_get_proc_address.argtypes = [ctypes.c_char_p]

GL_FRAMEBUFFER_BINDING = 0x8CA6
libgl = ctypes.CDLL("libGL.so.1")
glGetIntegerv = libgl.glGetIntegerv
glGetIntegerv.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]

gtk_setts: Gtk.Settings | None = Gtk.Settings.get_default()

DEFAULT_WIDTH, DEFAULT_HEIGHT = 1120, 630

# The library window opens at 16:10, wide enough for seven Large (150 px)
# cards in a row and in the grids: 7 x 150 + 6 x 10 gaps + 2 x 12 margins
# = 1134 px. (DEFAULT_* above stay the player's base size.)
LIBRARY_WIDTH, LIBRARY_HEIGHT = 1136, 710
