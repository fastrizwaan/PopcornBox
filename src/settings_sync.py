# settings_sync.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply GSettings changes to the running app the moment they happen.

These handlers used to belong to the Preferences dialog, so they were
disconnected once it closed: a change made anywhere else (a backup restore,
another window's Preferences, ``gsettings set``) never reached the player or
the content filters, and only the window that opened Preferences was updated.
They now live as long as each window does.

Content filters (18+ / Kids) are app-wide: their database mirror is written
once, then every open window refreshes its views.
"""

from gi.repository import GLib

from . import database
from .preferences import settings
from .utils import logger

LOUDNORM_FILTER = "@popcornbox_loudnorm:lavfi=[loudnorm=I=-20]"

_content_filter_ids = []


def _has_key(key):
    schema = settings.props.settings_schema
    return schema is None or schema.has_key(key)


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
    mpv = _mpv(win)
    if mpv is None:
        return
    try:
        if settings.get_boolean("normalize-volume"):
            mpv.command("af", "add", LOUDNORM_FILTER)
        else:
            mpv.command("af", "remove", "@popcornbox_loudnorm")
    except Exception as e:
        logger.debug(f"Applying volume normalization failed: {e}")


def _apply_languages(win, key, prop):
    from . import api
    _set_mpv(win, prop, api.expand_language_codes_for_mpv(settings.get_string(key)))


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
        "audio-languages": lambda: _apply_languages(win, "audio-languages", "alang"),
        "save-video-position": lambda: _set_mpv(
            win, "save-position-on-quit", settings.get_boolean("save-video-position")),
        "hwdec": lambda: _apply_hwdec(win),
        "normalize-volume": lambda: _apply_normalize(win),
        "thumbnail-preview": lambda: _apply_thumb_preview(win),
        "show-movies-button": lambda: win.update_category_buttons_visibility(),
        "show-series-button": lambda: win.update_category_buttons_visibility(),
        "show-anime-button": lambda: win.update_category_buttons_visibility(),
    }


def connect_window(win):
    """Keep ``win`` in step with GSettings until it closes."""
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
        # Drops every cached view and catalog list, refreshes the visible
        # library page (Home, Discover, Unique, a catalog or search results)
        # and marks the rest dirty for the next visit.
        if hasattr(win, "_on_addons_changed"):
            win._on_addons_changed()
        if hasattr(win, "_update_continue_watching_section"):
            win._update_continue_watching_section()
        if hasattr(win, "_reload_details_page_for_content_filter"):
            win._reload_details_page_for_content_filter()
        return False

    GLib.idle_add(run)


def _refresh_all_windows_for_content_filter():
    for win in _app_windows():
        try:
            refresh_window_for_content_filter(win)
        except Exception as e:
            logger.warning(f"Content filter refresh failed: {e}")


def _on_hide_adult_changed(_settings, key):
    hidden = settings.get_boolean(key)
    if bool(database.get_setting("hide_adult_content", True)) != hidden or (
            not hidden and database.is_kids_safe_mode()):
        database.set_adult_content_hidden(hidden)
    if not hidden and _has_key("kids-safe-mode") and settings.get_boolean("kids-safe-mode"):
        settings.set_boolean("kids-safe-mode", False)  # 18+ shown: Kids mode is off
    _refresh_all_windows_for_content_filter()


def _on_kids_mode_changed(_settings, key):
    kids = settings.get_boolean(key)
    if database.is_kids_safe_mode() != kids:
        database.set_kids_safe_mode(kids)
    if kids and _has_key("hide-adult-content") and not settings.get_boolean("hide-adult-content"):
        settings.set_boolean("hide-adult-content", True)  # Kids mode hides 18+
    _refresh_all_windows_for_content_filter()


def sync_content_filters_to_database():
    """Make the database mirror (what the filters read) match the switches."""
    try:
        if _has_key("kids-safe-mode"):
            kids = settings.get_boolean("kids-safe-mode")
            if database.is_kids_safe_mode() != kids:
                database.set_kids_safe_mode(kids)
        if _has_key("hide-adult-content"):
            hidden = settings.get_boolean("hide-adult-content")
            if bool(database.get_setting("hide_adult_content", True)) != hidden:
                database.set_adult_content_hidden(hidden)
    except Exception as e:
        logger.warning(f"Syncing content filters failed: {e}")


def sync_content_filters_from_database():
    """After the database changed underneath (a backup restore), show its
    content filters in the switches; the handlers then refresh the views."""
    try:
        kids = database.is_kids_safe_mode()
        hidden = bool(database.get_setting("hide_adult_content", True)) or kids
        if _has_key("hide-adult-content") and settings.get_boolean("hide-adult-content") != hidden:
            settings.set_boolean("hide-adult-content", hidden)
        if _has_key("kids-safe-mode") and settings.get_boolean("kids-safe-mode") != kids:
            settings.set_boolean("kids-safe-mode", kids)
    except Exception as e:
        logger.warning(f"Syncing content filters from the database failed: {e}")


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


def ensure_content_filter_sync():
    """Connect the app-wide content filter handlers once."""
    if _content_filter_ids:
        return
    for key, handler in (("hide-adult-content", _on_hide_adult_changed),
                         ("kids-safe-mode", _on_kids_mode_changed)):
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
    for step in (sync_content_filters_from_database, notify_app_prefs_changed,
                 _apply_doh_from_database, stream_sources_changed):
        try:
            step()
        except Exception as e:
            logger.warning(f"Applying restored settings failed at {step.__name__}: {e}")
