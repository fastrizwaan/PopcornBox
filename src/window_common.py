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
from .media_languages import stream_language_score, preferred_audio_rank_sets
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

STREAM_LOADING_TIMEOUT_SECONDS = 20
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

def _streams_match(s1, s2):
    return api.streams_match(s1, s2)

def _stream_identity(stream):
    if not isinstance(stream, dict):
        return None
    link = stream.get("url") or stream.get("magnet")
    if link:
        import urllib.parse
        norm_link = urllib.parse.unquote(str(link)).strip().rstrip("/")
        return ("link", norm_link)
    hash_value = stream.get("hash") or stream.get("infoHash")
    if hash_value:
        file_index = stream.get("file_index")
        if file_index is None:
            file_index = stream.get("fileIdx")
        return ("hash", str(hash_value).lower(), str(file_index or ""))
    fallback_id = stream.get("ytId") or stream.get("externalUrl")
    if fallback_id:
        return ("id", str(fallback_id).strip().lower())
    return ("object", id(stream))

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

def _stream_matches_provider(stream, provider_name):
    return api.stream_matches_provider(stream, provider_name)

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


def is_torrent_stream(stream):
    """Determine if a stream dictionary represents a torrent stream."""
    if not isinstance(stream, dict):
        return False
    if stream.get("is_torrent") is True or stream.get("stream_type") == "torrent":
        return True
    if stream.get("infoHash") or stream.get("info_hash"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or stream.get("magnet") or "").strip()
    url_l = url.lower()
    if url_l.startswith("magnet:"):
        return True
    if url_l.split("?", 1)[0].endswith(".torrent"):
        return True
    if stream.get("is_http") is False and (int(stream.get("seeders") or 0) > 0 or int(stream.get("seeds") or 0) > 0):
        return True
    return False


def is_direct_stream(stream):
    """Determine if a stream dictionary represents a direct (HTTP/HLS/DASH/live) stream."""
    if not isinstance(stream, dict):
        return False
    if is_torrent_stream(stream):
        return False
    if stream.get("is_http") is True or stream.get("stream_type") in ("direct", "hls", "dash", "live"):
        return True
    url = str(stream.get("url") or stream.get("stream_url") or "").strip().lower()
    if url.startswith(("http://", "https://")):
        return True
    return False


def is_youtube_stream(stream):
    """Determine if a stream dictionary represents a YouTube video/stream."""
    return api.is_youtube_stream(stream)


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


def _normalize_stream_quality(stream):
    if not stream:
        return None
    if isinstance(stream, str):
        raw = stream.strip()
    elif isinstance(stream, dict):
        raw = (
            stream.get("quality")
            or stream.get("stream_quality")
            or stream.get("stream_title")
            or stream.get("title")
            or stream.get("name")
            or ""
        )
    else:
        return None

    raw_upper = str(raw).upper()
    if raw_upper == "ALL":
        return "All"
    elif "4K" in raw_upper or "2160" in raw_upper:
        return "4K"
    elif "1080" in raw_upper:
        return "1080p"
    elif "720" in raw_upper:
        return "720p"
    elif any(k in raw_upper for k in ["480", "360", "SD", "CAM", "DVD", "MORE"]):
        return "More"
    elif isinstance(stream, str) and stream in ["All", "4K", "1080p", "720p", "More"]:
        return stream
    # Non-standard labels ("1600p", "3840x1600", "1440p") from cropped widescreen
    # variants: map to the nearest standard tier instead of leaving them unknown.
    from . import api
    _label, q_val = api._extract_quality(raw)
    if _label:
        return {4: "4K", 3: "1080p", 2: "720p"}.get(q_val, "More")
    return None


def get_stream_priority_tier(stream):
    """Calculate stream priority tier for 'All Providers' / 'All Resolution'.

    Tiers follow the user's quality order (Preferences, default
    1080p > 720p > More > 4K). For the quality at rank ``r`` (0 = preferred):
      direct links                     120 - 20r
      torrents above the seed threshold 110 - 20r   (default threshold: 50)
      torrents with some seeds          40, 30, 20, 15
      YouTube                           14, 13, 12, 11
      dead / zero-seed torrents         10, 9, 8, 5
    With "Prefer Direct Links" off, direct links share the healthy-torrent tier.
    The defaults reproduce the historic fixed table exactly.
    """
    if not isinstance(stream, dict):
        return 0

    from . import app_prefs
    q = _normalize_stream_quality(stream)
    tier_name = q if q in ("1080p", "720p", "4K") else "More"
    try:
        rank = app_prefs.quality_order().index(tier_name)
    except ValueError:
        rank = 3

    if is_youtube_stream(stream):
        return (14, 13, 12, 11)[rank]

    is_direct = is_direct_stream(stream)
    seeds = int(stream.get("seeders") or stream.get("seeds") or 0)

    if is_direct:
        return (120 if app_prefs.get("stream_prefer_direct") else 110) - 20 * rank
    if seeds > app_prefs.get("stream_healthy_seed_threshold"):
        return 110 - 20 * rank
    if seeds > 0:
        return (40, 30, 20, 15)[rank]
    return (10, 9, 8, 5)[rank]


def stream_quality_rank(stream):
    """Position of the stream's resolution in the user's quality order
    (Preferences), 0 being the first choice."""
    from . import app_prefs
    q = _normalize_stream_quality(stream)
    tier_name = q if q in ("1080p", "720p", "4K") else "More"
    order = app_prefs.quality_order()
    return order.index(tier_name) if tier_name in order else len(order)


def is_first_choice_quality(stream):
    """True when the stream is in the user's first-choice resolution."""
    return isinstance(stream, dict) and stream_quality_rank(stream) == 0


def is_user_picked_stream(stream):
    """True for a remembered stream the user chose by hand in the stream list
    (saved with ``user_picked``): Continue plays it again whatever its
    resolution, while an automatic pick still yields to the preferences."""
    return isinstance(stream, dict) and bool(stream.get("user_picked"))


def stream_provider_rank(stream):
    """Score from Preferences > Provider Priority: higher is better, 0 when
    the stream's provider is not known. Without a hand-made order, ID-based
    providers rank above title-searching ones."""
    from . import app_prefs
    order = app_prefs.effective_provider_priority()
    for i, name in enumerate(order):
        if _stream_matches_provider(stream, name):
            return len(order) - i
    return 0


def stream_type_rank(stream):
    """0 when the stream is of the user's default stream type (the Direct /
    Torrents chip on the details page; under All, direct links when Prefer
    Direct Links is on), 1 otherwise."""
    from . import database
    try:
        source_idx = int(database.get_setting("default_source_idx", 0) or 0)
    except (TypeError, ValueError):
        source_idx = 0
    if source_idx == 1:
        return 0 if is_direct_stream(stream) or stream.get("is_http") else 1
    if source_idx == 2:
        return 0 if is_torrent_stream(stream) else 1
    # All: direct links before torrents when Preferences > Prefer Direct
    # Links is on, as Play ranks them (play_rank_key).
    from . import app_prefs
    if app_prefs.get("stream_prefer_direct"):
        return 0 if is_direct_stream(stream) or stream.get("is_http") else 1
    return 0


def order_resume_queue(streams, remembered=None):
    """Order streams for resuming playback: a stream the user picked by hand
    first, whatever its resolution or language. Otherwise the user's stream
    type, audio language, Provider Priority, then resolution, and only then
    the stream played before: an automatically picked 720p link must not
    beat a saved 1080p one from the same provider."""
    items = [s for s in streams or [] if isinstance(s, dict)]
    user_picked = is_user_picked_stream(remembered)

    def key(s):
        is_rem = 1 if (remembered and _streams_match(s, remembered)) else 0
        picked = 0 if (user_picked and is_rem) else 1
        return (picked, stream_type_rank(s), -stream_language_score(s, lang_sets),
                -stream_provider_rank(s), stream_quality_rank(s), -is_rem)

    lang_sets = preferred_audio_rank_sets()

    return sorted(items, key=key)


def stream_sort_key_all(t, sel_s=None, sel_e=None, ep_t=None, pref_prov=None, rem_st=None, title_lang=""):
    from . import api
    is_yt = 1 if is_youtube_stream(t) else 0
    not_yt = 1 - is_yt
    is_http = 1 if is_direct_stream(t) or t.get('is_http') else 0
    seeds = int(t.get('seeders') or t.get('seeds') or 0)
    has_seeds = 1 if (is_http or seeds > 0) else 0
    ep_m = api.match_stream_to_episode(t, sel_s, sel_e, ep_t) if (sel_s is not None and sel_e is not None) else 0
    is_remembered = 1 if (rem_st and _streams_match(t, rem_st)) else 0
    # The stream played before only jumps the queue while it is in the
    # first-choice resolution, or when the user picked it by hand; otherwise
    # it just wins ties within its tier.
    pinned = 1 if (is_remembered and (is_first_choice_quality(t) or is_user_picked_stream(rem_st))) else 0
    tier = get_stream_priority_tier(t)
    ping_ok = 1 if t.get('ping_status') is True else 0
    is_pref = 1 if (pref_prov and is_http and _stream_matches_provider(t, pref_prov)) else 0
    size = float(t.get('size_gb') or 0.0)
    from . import app_prefs
    max_gb = app_prefs.get("stream_preferred_max_size_gb")
    is_under_max = 1 if (max_gb <= 0 or (0 < size < max_gb) or (size == 0.0)) else 0
    addon_rank = _stream_addon_rank(t) if app_prefs.get("stream_sort_by_addon_priority") else 0
    # Trust order (see api.stream_trust_key): the opened catalog's provider,
    # ID-based custom plugins, ID-backed catalogs, ID lookups, full-title matches,
    # so a mismatched result from a title search sinks to the bottom. Addon
    # priority only reorders within the same trust/episode match.
    # Preferences > Provider Priority comes right after the audio language
    # (and the opened catalog's own provider), before the trust order and
    # resolution. Its default lists ID-based providers before title-searching
    # ones, matching the trust order.
    provider_rank = stream_provider_rank(t)
    # Preferences > Audio Languages outranks resolution and the trust order:
    # streams in the first-choice language list on top (a 720p Hindi release
    # beats a 1080p one in a language the user didn't ask for). Trailers and
    # dead torrents don't get that lift. Without a language preference every
    # stream scores 0 and the order is unchanged.
    lang_score = stream_language_score(t, title_language=title_lang)
    lifted = not_yt and has_seeds and ep_m >= 0
    lang_first = lang_score if lifted else 0
    # Within the user's languages, resolution comes before their order: with
    # "hi, en" and 1080p first, Hindi 1080p, English 1080p, then Hindi 720p.
    from .media_languages import stream_language_band
    band = stream_language_band(lang_first)
    res_first = -stream_quality_rank(t) if band == 2 else 0
    # Prefer Direct Links: every direct stream ranks above every torrent,
    # whatever their trust or language labels. ID-based torrent addons
    # otherwise outranked title-searched direct providers, so a torrent
    # played (and asked for the P2P notice) while direct links were listed.
    # Among direct streams the order below (trust, language, resolution)
    # still applies; torrents are only reached once direct links run out.
    direct_first = 1 if (is_http and not is_yt and app_prefs.get("stream_prefer_direct")) else 0
    trust = api.stream_trust_key(t)
    # Dead torrents, trailers and wrong episodes don't get the provider lift.
    prov_first = provider_rank if (not_yt and has_seeds and ep_m >= 0) else 0
    return (direct_first, pinned, band, res_first, lang_first, trust[0], prov_first, *trust[1:], not_yt, has_seeds, ep_m, lang_score, tier, provider_rank, addon_rank, is_remembered, ping_ok, is_pref, is_under_max, seeds, size)


def play_rank_allows(stream, source_idx):
    """Whether Play may use the stream under the selected stream-type chip:
    Direct (1) plays direct streams only; All (0) and Torrents (2) play any.
    With Preferences > Disable Torrents on, no torrent is ever played."""
    from . import api
    if api.torrents_disabled() and is_torrent_stream(stream):
        return False
    return source_idx != 1 or is_direct_stream(stream)


def play_rank_key(stream, source_idx=0, **kwargs):
    """Sort key (higher is better) for the stream Play picks and the order it
    fails over in. The selected chip comes first: Torrents (2) prefers
    torrents and falls back to direct links. Then the Preferences order of
    stream_sort_key_all: direct before torrents (Prefer Direct Links), any of
    the audio languages, then within those Quality Priority before their
    order, then Provider Priority. The quality chip and the list's
    sort are views only; they do not change what Play picks."""
    prefers_type = 1 if (source_idx == 2 and is_torrent_stream(stream)) else 0
    return (prefers_type, *stream_sort_key_all(stream, **kwargs))


SEARCH_TIER_ID = 0
SEARCH_TIER_CATALOG = 1
SEARCH_TIER_TITLE = 2

# How long Play holds catalog-found or title-searched streams while the
# search runs, waiting for one an ID-based provider found.
ID_STREAM_GRACE_SECONDS = 10

# How long Play waits, while the search runs, for a stream of the type the
# chip prefers (a direct link under All with Prefer Direct Links) before it
# plays the best of the others found (a torrent). Most searches end sooner;
# this keeps Play from waiting on one that stalls.
PREFERRED_TYPE_WAIT_SECONDS = 30


def stream_search_tier(stream):
    """How the stream was found, best first: SEARCH_TIER_ID (looked up by
    IMDb/TMDB ID, or the opened card's own provider), SEARCH_TIER_CATALOG
    (found in a provider's own catalog), SEARCH_TIER_TITLE (title search)."""
    if not isinstance(stream, dict):
        return SEARCH_TIER_TITLE
    if is_torrent_stream(stream) and not stream.get("from_opened_catalog"):
        # Torrent addons look titles up by IMDb ID too, but an ID-found
        # stream means a direct one: Play still waits for that.
        return SEARCH_TIER_TITLE
    if (stream.get("from_opened_catalog") or stream.get("id_lookup") or stream.get("id_source")
            or stream.get("is_nuvio_plugin")):
        return SEARCH_TIER_ID
    if stream.get("own_page") or stream.get("catalog_backed"):
        return SEARCH_TIER_CATALOG
    from . import app_prefs
    names = stream.get("addon_names") or []
    if isinstance(names, str):
        names = [names]
    tier = SEARCH_TIER_TITLE
    for name in (stream.get("addon_name"), *names):
        kind = app_prefs.provider_kind(name) if name else None
        if kind == app_prefs.PROVIDER_ID:
            # A Stremio addon asked by IMDb ID; a custom plugin by name only
            # counts when it declares lookup = "id" (it sets id_lookup).
            if not stream.get("is_custom_plugin"):
                return SEARCH_TIER_ID
        elif kind == app_prefs.PROVIDER_CATALOG:
            tier = SEARCH_TIER_CATALOG
    return tier


def play_should_wait_for_id_stream(streams):
    """True while the streams found so far were all found in a catalog or by
    title search: Play waits a little for an ID-based provider's stream
    before playing one of those."""
    streams = [s for s in streams or [] if isinstance(s, dict) and not is_youtube_stream(s)]
    return bool(streams) and not any(stream_search_tier(s) == SEARCH_TIER_ID for s in streams)


def play_should_wait_for_type(streams, source_idx):
    """True while the streams found so far hold none of the type the chip
    prefers, so Play keeps waiting for the search instead of settling for a
    fallback: a direct link under Direct, or All with Prefer Direct Links on;
    a torrent under Torrents."""
    from . import api, app_prefs
    streams = [s for s in streams or [] if isinstance(s, dict) and not is_youtube_stream(s)]
    if source_idx == 2 and not api.torrents_disabled():
        return not any(is_torrent_stream(s) for s in streams)
    if source_idx == 1 or app_prefs.get("stream_prefer_direct"):
        return not any(is_direct_stream(s) for s in streams)
    return not streams


def _stream_addon_rank(stream):
    """Score of the stream's best-ranked source addon (higher is better, 0 unranked)."""
    from . import app_prefs, database
    ranks = app_prefs.addon_rank_map()
    if not ranks:
        return 0
    names = stream.get("addon_names") or []
    if isinstance(names, str):
        names = [names]
    names = {str(n).strip().lower() for n in (*names, stream.get("addon_name")) if n}
    if not names:
        return 0
    best = 0
    for addon in database.get_addons():
        if str(addon.get("name") or "").strip().lower() in names:
            best = max(best, ranks.get(addon.get("manifest_url") or "", 0))
    return best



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
