# settings_sync.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply settings changes to the running app the moment they happen.

These handlers used to belong to the Preferences dialog, so they were
disconnected once it closed: a change made anywhere else (a backup restore,
another window's Preferences, ``gsettings set``) never reached the player or
the content filters, and only the window that opened Preferences was updated.
They now live as long as each window does.

Content filters (18+ / Kids) are app-wide: caches are cleared once, then
every open window refreshes its views.
"""

import threading

from gi.repository import GLib

from . import database
from .app_settings import settings
from .utils import logger

_content_filter_ids = []


def _has_key(key):
    return settings.has_key(key)


# --- per window: player and header -------------------------------------------


def _mpv(win):
    if getattr(win, "_destroyed", False):
        return None
    return getattr(win, "mpv", None)


def _set_mpv(win, prop, value):
    mpv = _mpv(win)
    if mpv is None:
        return
    try:
        mpv[prop] = value
    except Exception as e:
        logger.debug(f"Setting mpv {prop} failed: {e}")


def _apply_sub_bg(win):
    if settings.get_boolean("subtitle-bg"):
        color = settings.get_string("subtitle-bg-color")
        _set_mpv(win, "sub-shadow-offset", 8)
        _set_mpv(win, "sub-border-style", "background-box")
        _set_mpv(win, "sub-back-color", color)
        _set_mpv(win, "sub-border-color", color)
    else:
        _set_mpv(win, "sub-shadow-offset", 0.6)
        _set_mpv(win, "sub-border-style", "outline-and-shadow")
        _set_mpv(win, "sub-shadow-color", "#97000000")


def _apply_hwdec(win):
    mpv = _mpv(win)
    if mpv is None:
        return
    try:
        if settings.get_boolean("hwdec"):
            mpv.command_async("vf", "remove", "@hflip")
            mpv.command_async("vf", "remove", "@vflip")
            mpv["hwdec"] = list(getattr(win, "conf_hwdec", [])) + ["auto"]
        else:
            mpv["hwdec"] = "no"
    except Exception as e:
        logger.debug(f"Applying hwdec failed: {e}")


def _apply_normalize(win):
    from . import volume_normalization
    action = win.lookup_action("volume-normalization") if hasattr(win, "lookup_action") else None
    if action is not None:
        # The selected level in the player's audio menu.
        action.set_state(GLib.Variant("s", volume_normalization.get_level()))
    mpv = _mpv(win)
    if mpv is not None:
        volume_normalization.apply(mpv)


def _apply_stereo_effect(win):
    from . import stereo_effects
    action = win.lookup_action("stereo-effect") if hasattr(win, "lookup_action") else None
    if action is not None:
        action.set_state(GLib.Variant("s", stereo_effects.get_effect()))
    mpv = _mpv(win)
    if mpv is not None:
        stereo_effects.apply(mpv)


def _apply_languages(win, key, prop):
    from . import api
    _set_mpv(win, prop, api.expand_language_codes_for_mpv(settings.get_string(key)))


def _apply_audio_languages(win):
    _apply_languages(win, "audio-languages", "alang")
    if hasattr(win, "_refresh_preferred_order"):
        win._refresh_preferred_order()


def _apply_thumb_preview(win):
    mpv = _mpv(win)
    if mpv is None:
        return
    try:
        if not settings.get_boolean("thumbnail-preview"):
            if getattr(win, "preview_player", None):
                win.preview_player.terminate()
                win.preview_player = None
            if getattr(win, "thumb_preview", None) is not None:
                win.thumb_preview.props.visible = False
        elif not mpv.idle_active and hasattr(win, "setup_preview_player"):
            win.thumb_preview.props.visible = True
            win.setup_preview_player()
    except Exception as e:
        logger.debug(f"Applying thumbnail preview failed: {e}")


def _window_handlers(win):
    return {
        "subtitle-color": lambda: _set_mpv(win, "sub-color", settings.get_string("subtitle-color")),
        "subtitle-scale": lambda: _set_mpv(win, "sub-scale", settings.get_double("subtitle-scale")),
        "subtitle-font": lambda: _set_mpv(win, "sub-font", settings.get_string("subtitle-font")),
        "subtitle-bg": lambda: _apply_sub_bg(win),
        "subtitle-bg-color": lambda: settings.get_boolean("subtitle-bg") and _apply_sub_bg(win),
        "subtitle-languages": lambda: _apply_languages(win, "subtitle-languages", "slang"),
        "audio-languages": lambda: _apply_audio_languages(win),
        "save-video-position": lambda: _set_mpv(
            win, "save-position-on-quit", settings.get_boolean("save-video-position")),
        "hwdec": lambda: _apply_hwdec(win),
        "volume-normalization": lambda: _apply_normalize(win),
        "stereo-effect": lambda: _apply_stereo_effect(win),
        "thumbnail-preview": lambda: _apply_thumb_preview(win),
        "show-movies-button": lambda: win.update_category_buttons_visibility(),
        "show-series-button": lambda: win.update_category_buttons_visibility(),
        "show-anime-button": lambda: win.update_category_buttons_visibility(),
    }


def connect_window(win):
    """Keep ``win`` in step with the settings until it closes."""
    if getattr(win, "_settings_sync_ids", None):
        return
    ids = []
    for key, apply in _window_handlers(win).items():
        if not _has_key(key):
            continue

        def on_changed(_settings, _key, apply=apply):
            if getattr(win, "_destroyed", False):
                return
            try:
                apply()
            except Exception as e:
                logger.warning(f"Applying setting {_key} failed: {e}")

        try:
            ids.append(settings.connect(f"changed::{key}", on_changed))
        except Exception as e:
            logger.warning(f"Failed to connect changed::{key}: {e}")
    win._settings_sync_ids = ids
    ensure_app_sync()


def disconnect_window(win):
    for cid in getattr(win, "_settings_sync_ids", None) or []:
        try:
            settings.disconnect(cid)
        except Exception:
            pass
    win._settings_sync_ids = []


# --- app wide: content filters ------------------------------------------------


def _app_windows():
    try:
        from gi.repository import Gio
        app = Gio.Application.get_default()
        if app is not None and hasattr(app, "get_windows"):
            return [w for w in app.get_windows() if not getattr(w, "_destroyed", False)]
    except Exception:
        pass
    return []


LIBRARY_PAGES = ("favorites", "history", "watched", "continue_watching")


def refresh_window_for_content_filter(win):
    """Rebuild what ``win`` shows with the current 18+ / Kids filters.

    Kids mode and the 18+ switch flip each other, so this is coalesced into
    one refresh per window."""
    if getattr(win, "_content_filter_refresh_pending", False):
        return
    win._content_filter_refresh_pending = True

    def run():
        win._content_filter_refresh_pending = False
        if getattr(win, "_destroyed", False):
            return False
        cache = getattr(win, "_discover_catalog_list_cache", None)
        if isinstance(cache, dict):
            cache.clear()
        if hasattr(win, "_refresh_network_names"):
            win._refresh_network_names()
        # Drops every cached view and catalog list, refreshes the visible
        # library page (Home, Discover, Unique, a catalog or search results)
        # and marks the rest dirty for the next visit.
        if hasattr(win, "_on_addons_changed"):
            win._on_addons_changed()
        _refresh_saved_lists_of(win)
        main = getattr(win, "main_stack", None)
        page = main.get_visible_child_name() if main is not None else None
        # A cast page, open or behind a title: its cards were made with the old
        # filters, and closing a title that is now hidden goes back to it.
        person_box = getattr(win, "person_box", None)
        person = person_box.get_first_child() if person_box is not None else None
        if person is not None and not getattr(person, "_destroyed", False) and hasattr(person, "reload_details"):
            person.reload_details()
        if hasattr(win, "_reload_details_page_for_content_filter"):
            win._reload_details_page_for_content_filter()
        if main is not None and page not in REFRESHED_PAGES:
            # Filters are usually changed on the Preferences page, where Home's
            # Continue Watching row and the library pages are not showing and
            # so are skipped above. Refresh again when one of them is shown.
            _refresh_when_shown(win, main)
        return False

    GLib.idle_add(run)


def _refresh_saved_lists_of(win):
    if hasattr(win, "_update_continue_watching_section"):
        win._update_continue_watching_section()
    # An open Favorites / History / Watched / Continue Watching page.
    main = getattr(win, "main_stack", None)
    page = main.get_visible_child_name() if main is not None else None
    if page in LIBRARY_PAGES and hasattr(win, "_populate_local_db_page"):
        win._populate_local_db_page(page)


def refresh_saved_lists():
    """Fill Continue Watching and an open library page again, in every window."""
    for win in _app_windows():
        try:
            if not getattr(win, "_destroyed", False):
                _refresh_saved_lists_of(win)
        except Exception as e:
            logger.warning(f"Refreshing the saved lists failed: {e}")
    return False


REFRESHED_PAGES = ("library",) + LIBRARY_PAGES


def _refresh_when_shown(win, main):
    if getattr(win, "_content_filter_return_handler", None):
        return

    def on_page_changed(stack, _pspec):
        if stack.get_visible_child_name() not in REFRESHED_PAGES:
            return
        stack.disconnect(win._content_filter_return_handler)
        win._content_filter_return_handler = None
        refresh_window_for_content_filter(win)

    win._content_filter_return_handler = main.connect("notify::visible-child-name", on_page_changed)


def _refresh_all_windows_for_content_filter():
    for win in _app_windows():
        try:
            refresh_window_for_content_filter(win)
        except Exception as e:
            logger.warning(f"Content filter refresh failed: {e}")


def _clear_catalog_caches(streams=False):
    from . import api
    database.clear_all_cached_catalogs()
    if streams:
        database.clear_all_cached_streams_async()
    api.invalidate_catalogs_cache()


_filter_change = {"streams": False, "scheduled": False}
_content_filter_worker = None


def _refresh_windows_once():
    _refresh_all_windows_for_content_filter()
    return False


def _content_filter_changed(streams=False):
    """Clear the caches built with the old filters and refresh the windows,
    once per change however many switches it flipped (Ctrl+L and the "Only"
    switches flip up to four). The caches are cleared on a worker so the UI
    never waits on the cache database while rows are loading; the windows
    refresh when it is done."""
    _filter_change["streams"] = _filter_change["streams"] or streams
    if _filter_change["scheduled"]:
        return
    _filter_change["scheduled"] = True

    def start():
        global _content_filter_worker
        clear_streams = _filter_change["streams"]
        _filter_change.update(streams=False, scheduled=False)

        def work():
            try:
                _clear_catalog_caches(streams=clear_streams)
            except Exception as e:
                logger.warning(f"Clearing caches for the content filter failed: {e}")
            GLib.idle_add(_refresh_windows_once)

        _content_filter_worker = threading.Thread(
            target=work, name="content-filter-change", daemon=True)
        _content_filter_worker.start()
        return False

    GLib.idle_add(start)


def _on_hide_adult_changed(_settings, key):
    # The filters read this same stored value; only the caches built with
    # the old one and the views need updating.
    if settings.get_boolean(key):
        _turn_off_adults_only()  # 18+ hidden: showing only 18+ is off
    else:
        # 18+ shown: the stricter filters are off too
        if settings.get_boolean("kids-safe-mode"):
            settings.set_boolean("kids-safe-mode", False)
        if settings.get_boolean("hide-restricted-content"):
            settings.set_boolean("hide-restricted-content", False)
    _content_filter_changed()


def _on_hide_restricted_changed(_settings, key):
    if settings.get_boolean(key) and not settings.get_boolean("hide-adult-content"):
        settings.set_boolean("hide-adult-content", True)  # R hidden: 18+ hidden too
    _content_filter_changed()


def _on_kids_mode_changed(_settings, key):
    if settings.get_boolean(key) and not settings.get_boolean("hide-adult-content"):
        settings.set_boolean("hide-adult-content", True)  # Kids mode hides 18+
    _content_filter_changed(streams=True)


ADULTS_ONLY_KEYS = ("adults-only-r", "adults-only-content", "adults-only-18")


def _turn_off_adults_only():
    for key in ADULTS_ONLY_KEYS:
        if _has_key(key) and settings.get_boolean(key):
            settings.set_boolean(key, False)


def _on_adults_only_changed(_settings, key):
    # Showing only R / 18+ titles: the filters that hide them are off, and
    # so are the other "only" switches.
    if settings.get_boolean(key):
        others = [k for k in ADULTS_ONLY_KEYS if k != key]
        for other in ["kids-safe-mode", "hide-restricted-content", "hide-adult-content"] + others:
            if _has_key(other) and settings.get_boolean(other):
                settings.set_boolean(other, False)
    _content_filter_changed(streams=True)


# --- app wide: stream sources and ranking -------------------------------------

# Preferences that only reorder or filter the streams already fetched.
STREAM_RANKING_KEYS = (
    "stream_quality_order",
    "stream_provider_priority",
    "stream_prefer_direct",
    "stream_healthy_seed_threshold",
    "stream_preferred_max_size_gb",
    "stream_sort_by_addon_priority",
    "addon_priority_order",
)
# Preferences that change which sources are asked for streams at all.
STREAM_SOURCE_KEYS = ("streams_disable_torrents",)
# Preferences that add sources: lists fetched without them are incomplete.
STREAM_EXTRA_SOURCE_KEYS = ("streams_search_addon_catalogs", "streams_direct_for_torrent_catalogs")

_app_prefs_handles = []


def _open_details_page(win):
    box = getattr(win, "details_box", None)
    page = box.get_first_child() if box is not None else None
    if page is None or getattr(page, "_destroyed", False):
        return None
    if not hasattr(page, "update_quality_dropdown"):
        return None
    return page


def _refetch_details_streams(win):
    """Drop the open details page's streams and fetch them again: right away
    when it is showing, otherwise when navigation returns to it."""
    page = _open_details_page(win)
    if page is None:
        return
    if hasattr(page, "handle_addons_changed"):
        page.handle_addons_changed()
    main = getattr(win, "main_stack", None)
    if main is not None and main.get_visible_child_name() == "details":
        if not getattr(page, "_fetching_streams", False):
            page.fetch_torrents_async(force=False)


def _rerank_details_streams(win):
    from . import api
    page = _open_details_page(win)
    if page is None:
        return
    if api.torrents_disabled():
        page.torrents = api.drop_torrent_streams(list(getattr(page, "torrents", None) or []))
    page.update_quality_dropdown()


def _for_each_window_once(attr, func):
    """Run ``func(win)`` on idle for every window, coalescing repeats."""
    for win in _app_windows():
        if getattr(win, attr, False):
            continue
        setattr(win, attr, True)

        def run(win=win):
            setattr(win, attr, False)
            if getattr(win, "_destroyed", False):
                return False
            try:
                func(win)
            except Exception as e:
                logger.warning(f"Applying stream preferences failed: {e}")
            return False

        GLib.idle_add(run)


def stream_sources_changed():
    """Addons/plugins that provide streams changed: forget every stream list
    fetched from the old set, in memory and on disk, and refetch the open
    details page."""
    from . import api
    api.clear_stream_url_cache()
    api.clear_provider_cooldown()
    with api._REFRESH_RESULT_CACHE_LOCK:
        api._REFRESH_RESULT_CACHE.clear()
    database.clear_all_cached_streams_async()
    _for_each_window_once("_stream_refetch_pending", _refetch_details_streams)


def _on_stream_ranking_changed(_key, _value):
    _for_each_window_once("_stream_rerank_pending", _rerank_details_streams)


def _on_stream_source_pref_changed(_key, value):
    from . import api
    if value:
        # Torrents switched off: what is listed only needs filtering.
        _for_each_window_once("_stream_rerank_pending", _rerank_details_streams)
        # Cached lists still hold torrents for the next visit; drop them.
        database.clear_all_cached_streams_async()
        api.clear_stream_url_cache()
    else:
        # Torrents switched back on: lists fetched direct-only lack them.
        stream_sources_changed()


def notify_app_prefs_changed():
    """The settings database was replaced underneath (backup restore): tell
    every app_prefs listener, so appearance and stream lists follow it."""
    from . import app_prefs
    for key in app_prefs.PREFS:
        app_prefs._notify(key)


def ensure_app_sync():
    """Connect the app-wide handlers once."""
    ensure_content_filter_sync()
    if _app_prefs_handles:
        return
    from . import app_prefs
    for key in STREAM_RANKING_KEYS:
        _app_prefs_handles.append(app_prefs.connect(key, _on_stream_ranking_changed))
    for key in STREAM_SOURCE_KEYS:
        _app_prefs_handles.append(app_prefs.connect(key, _on_stream_source_pref_changed))
    for key in STREAM_EXTRA_SOURCE_KEYS:
        _app_prefs_handles.append(app_prefs.connect(
            key, lambda _key, value: stream_sources_changed() if value else None))


def ensure_content_filter_sync():
    """Connect the app-wide content filter handlers once."""
    if _content_filter_ids:
        return
    for key, handler in (("hide-adult-content", _on_hide_adult_changed),
                         ("hide-restricted-content", _on_hide_restricted_changed),
                         ("kids-safe-mode", _on_kids_mode_changed),
                         ("adults-only-r", _on_adults_only_changed),
                         ("adults-only-content", _on_adults_only_changed),
                         ("adults-only-18", _on_adults_only_changed)):
        if not _has_key(key):
            continue
        try:
            _content_filter_ids.append(settings.connect(f"changed::{key}", handler))
        except Exception as e:
            logger.warning(f"Failed to connect changed::{key}: {e}")


def _apply_doh_from_database():
    from . import doh
    active = bool(database.get_setting("doh_enabled", True))
    doh.enable_global_doh(active)
    proxy_url = (doh.get_doh_proxy_url() or "") if active else ""
    for win in _app_windows():
        _set_mpv(win, "http-proxy", proxy_url)


def after_restore():
    """A backup replaced settings in the database: apply them everywhere now
    rather than at the next start."""
    for step in (settings.reload, notify_app_prefs_changed,
                 _apply_doh_from_database, stream_sources_changed):
        try:
            step()
        except Exception as e:
            logger.warning(f"Applying restored settings failed at {step.__name__}: {e}")
