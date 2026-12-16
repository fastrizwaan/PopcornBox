# window.py
#
# Copyright 2025 Diego Povliuk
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

import os
import time
import gi
import mpv
if not hasattr(mpv, "ShutdownError") or not (isinstance(getattr(mpv, "ShutdownError", None), type) and issubclass(mpv.ShutdownError, BaseException)):
    class _MockShutdownError(Exception): pass
    mpv.ShutdownError = _MockShutdownError
from typing import cast
from gettext import gettext as _

from .save_session import (
    restore_last_playlist,
    is_same_playlist,
)

from .utils import (
    logger,
    debug_log,
    playback_trace,
    get_mouse_bindings,
    parse_nonrepeat_bindings,
    is_local_path,
    get_gpu_vendor,
    idle_add_once,
    timeout_add_once,
    timeout_add_seconds_once,
    has_host_permission,
    MBTN_MAP,
    SCREENSHOT_DIR,
    CONFIG_DIR,
    INPUT_CONF,
    WATCH_HISTORY_JSONL,
)

from .history import HistoryDialog
from .options import OptionsMenuButton
from .playlist import Playlist, PlaylistItemObj
from .preferences import settings, sync_mpv_with_settings
from .shortcuts import INTERNAL_BINDINGS, populate_shortcuts_dialog_mpv
from .mpris import MPRIS
import threading
from . import seek_proxy
from . import sync_debug

gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib, Gtk, GObject, Pango

# Re-exported for callers and tests that import these from src.window.
from .window_common import (
    DISCOVER_ROW_CARD_LIMIT,  # noqa: F401
    MAX_ADDON_SEARCH_PAGES,  # noqa: F401
    STREAM_LOADING_TIMEOUT_SECONDS,  # noqa: F401
    TORRENT_LOADING_TIMEOUT_SECONDS,  # noqa: F401
    RESUME_MIN_POSITION_SECONDS,  # noqa: F401
    HOME_ALLOWED_MEDIA_TYPES,  # noqa: F401
    HOME_EXCLUDED_MEDIA_TYPES,  # noqa: F401
    sanitize_stream_url,  # noqa: F401
    _streams_match,  # noqa: F401
    _stream_identity,  # noqa: F401
    _is_torrent_stream,  # noqa: F401
    _is_event_set,  # noqa: F401
    _wrap_horizontal_carousel,  # noqa: F401
    _find_stream_index,  # noqa: F401
    _find_stream_index_exact,  # noqa: F401
    _stream_matches_provider,  # noqa: F401
    _merge_stream_lists,  # noqa: F401
    _discover_item_release_sort_key,  # noqa: F401
    _is_plugin_catalog_url,  # noqa: F401
    _selected_plugin_search_catalogs,  # noqa: F401
    _extract_active_discover_query,  # noqa: F401
    _find_best_matching_stream,  # noqa: F401
    _filter_items_from_available_addons,  # noqa: F401
    is_torrent_stream,  # noqa: F401
    is_direct_stream,  # noqa: F401
    is_youtube_stream,  # noqa: F401
    _fresh_stream_candidates,  # noqa: F401
    _merge_fresh_stream_queue,  # noqa: F401
    _stream_link_changed,  # noqa: F401
    _normalize_stream_quality,  # noqa: F401
    get_stream_priority_tier,  # noqa: F401
    stream_sort_key_all,  # noqa: F401
    libegl,  # noqa: F401
    egl_get_proc_address,  # noqa: F401
    GL_FRAMEBUFFER_BINDING,  # noqa: F401
    libgl,  # noqa: F401
    glGetIntegerv,  # noqa: F401
    gtk_setts,  # noqa: F401
    DEFAULT_WIDTH,  # noqa: F401
    DEFAULT_HEIGHT,  # noqa: F401
    LIBRARY_HEIGHT,
    LIBRARY_WIDTH,
)
from .details_page import MovieDetailsPage  # noqa: F401  (re-exported)
from .window_player_ui import PlayerUiMixin
from .window_tracks import TracksMixin
from .window_player_input import PlayerInputMixin
from .window_catalogs import CatalogLoadingMixin
from .window_discover_filters import DiscoverFiltersMixin
from .window_unique import UniqueViewMixin
from .window_content import ContentGridMixin
from .window_discover import DiscoverFeedMixin
from .window_menus import CategoryMenusMixin
from .window_playback import PlaybackMixin
from .window_subtitles import SubtitlesMixin
from .window_next_episode import NextEpisodeMixin
from .window_addons import AddonsMixin
from .window_plugins import PluginsMixin
from .window_navigation import NavigationMixin
from .window_search import SearchMixin


@Gtk.Template(resource_path='/io/github/fastrizwaan/PopcornBox/window.ui')
class PopcornBoxWindow(PlayerUiMixin, TracksMixin, PlayerInputMixin, CatalogLoadingMixin, DiscoverFiltersMixin, UniqueViewMixin, ContentGridMixin, DiscoverFeedMixin, CategoryMenusMixin, PlaybackMixin, SubtitlesMixin, NextEpisodeMixin, AddonsMixin, PluginsMixin, NavigationMixin, SearchMixin, Adw.ApplicationWindow):
    __gtype_name__ = "PopcornBoxWindow"

    window_handle: Gtk.WindowHandle = Gtk.Template.Child()
    toast_overlay: Adw.ToastOverlay = Gtk.Template.Child()
    main_stack: Adw.ViewStack = Gtk.Template.Child()
    details_box: Gtk.Box = Gtk.Template.Child()
    person_box: Gtk.Box = Gtk.Template.Child()
    library_stack: Adw.ViewStack = Gtk.Template.Child()
    header_stack: Gtk.Stack = Gtk.Template.Child()
    category_btn_stack: Gtk.Stack = Gtk.Template.Child()
    home_active_btn: Gtk.MenuButton = Gtk.Template.Child()
    discover_active_btn: Gtk.Button = Gtk.Template.Child()
    movies_active_btn: Gtk.MenuButton = Gtk.Template.Child()
    series_active_btn: Gtk.MenuButton = Gtk.Template.Child()
    anime_active_btn: Gtk.MenuButton = Gtk.Template.Child()
    home_inactive_btn_discover: Gtk.Button = Gtk.Template.Child()
    home_inactive_btn_movies: Gtk.Button = Gtk.Template.Child()
    home_inactive_btn_series: Gtk.Button = Gtk.Template.Child()
    home_inactive_btn_anime: Gtk.Button = Gtk.Template.Child()
    discover_inactive_btn_home: Gtk.Button = Gtk.Template.Child()
    movies_inactive_btn_home: Gtk.Button = Gtk.Template.Child()
    series_inactive_btn_home: Gtk.Button = Gtk.Template.Child()
    anime_inactive_btn_home: Gtk.Button = Gtk.Template.Child()
    discover_inactive_btn_movies: Gtk.Button = Gtk.Template.Child()
    discover_inactive_btn_series: Gtk.Button = Gtk.Template.Child()
    discover_inactive_btn_anime: Gtk.Button = Gtk.Template.Child()
    movies_inactive_btn: Gtk.Button = Gtk.Template.Child()
    series_inactive_btn: Gtk.Button = Gtk.Template.Child()
    movies_inactive_btn_anime: Gtk.Button = Gtk.Template.Child()
    series_inactive_btn_anime: Gtk.Button = Gtk.Template.Child()
    anime_inactive_btn_movies: Gtk.Button = Gtk.Template.Child()
    anime_inactive_btn_series: Gtk.Button = Gtk.Template.Child()
    discover_filter_toggle_btn: Gtk.ToggleButton = Gtk.Template.Child()
    library_window_title: Adw.WindowTitle = Gtk.Template.Child()
    discover_options_revealer: Gtk.Revealer = Gtk.Template.Child()
    discover_toolbar_scroll: Gtk.ScrolledWindow = Gtk.Template.Child()
    discover_toolbar: Gtk.Box = Gtk.Template.Child()
    header_local_nav_box: Gtk.Box = Gtk.Template.Child()
    discover_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child()
    discover_box: Gtk.Box = Gtk.Template.Child()
    discover_back_box: Gtk.Box = Gtk.Template.Child()
    back_to_discover_btn: Gtk.Button = Gtk.Template.Child()
    discover_grid_title: Gtk.Label = Gtk.Template.Child()
    library_header: Adw.HeaderBar = Gtk.Template.Child()
    search_header: Adw.HeaderBar = Gtk.Template.Child()
    search_btn: Gtk.ToggleButton = Gtk.Template.Child()
    search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    search_catalog_dropdown: Gtk.DropDown = Gtk.Template.Child()
    discover_search_btn: Gtk.ToggleButton = Gtk.Template.Child()
    advanced_search_revealer: Gtk.Revealer = Gtk.Template.Child()
    advanced_search_box: Gtk.Box = Gtk.Template.Child()
    discover_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    discover_search_clamp: Adw.Clamp = Gtk.Template.Child()
    discover_search_column: Gtk.Box = Gtk.Template.Child()
    discover_quick_filter_entry: Gtk.Entry = Gtk.Template.Child()
    type_dropdown: Gtk.DropDown = Gtk.Template.Child()
    catalog_dropdown: Gtk.DropDown = Gtk.Template.Child()
    section_dropdown: Gtk.DropDown = Gtk.Template.Child()
    genre_dropdown: Gtk.DropDown = Gtk.Template.Child()
    year_dropdown: Gtk.DropDown = Gtk.Template.Child()
    language_dropdown: Gtk.DropDown = Gtk.Template.Child()
    country_dropdown: Gtk.DropDown = Gtk.Template.Child()
    network_dropdown: Gtk.DropDown = Gtk.Template.Child()
    discover_reset_btn: Gtk.Button = Gtk.Template.Child()
    unique_check: Gtk.ToggleButton = Gtk.Template.Child()
    discover_spinner: Gtk.Spinner = Gtk.Template.Child()
    search_spinner: Gtk.Spinner = Gtk.Template.Child()
    filter_toggle_btn: Gtk.ToggleButton = Gtk.Template.Child()
    unique_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child()
    unique_flowbox: Gtk.FlowBox = Gtk.Template.Child()
    content_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child()
    content_flowbox: Gtk.FlowBox = Gtk.Template.Child()
    search_movies_section: Gtk.Box = Gtk.Template.Child()
    search_series_section: Gtk.Box = Gtk.Template.Child()
    search_anime_section: Gtk.Box = Gtk.Template.Child()
    search_tv_section: Gtk.Box = Gtk.Template.Child()
    search_movies_flowbox: Gtk.FlowBox = Gtk.Template.Child()
    search_series_flowbox: Gtk.FlowBox = Gtk.Template.Child()
    search_anime_flowbox: Gtk.FlowBox = Gtk.Template.Child()
    search_tv_flowbox: Gtk.FlowBox = Gtk.Template.Child()
    favorites_box: Gtk.Box = Gtk.Template.Child()
    history_box: Gtk.Box = Gtk.Template.Child()
    watched_box: Gtk.Box = Gtk.Template.Child()
    continue_watching_box: Gtk.Box = Gtk.Template.Child()
    downloads_listbox: Gtk.ListBox = Gtk.Template.Child()
    
    fav_all_btn: Gtk.ToggleButton = Gtk.Template.Child()
    fav_movies_btn: Gtk.ToggleButton = Gtk.Template.Child()
    fav_series_btn: Gtk.ToggleButton = Gtk.Template.Child()
    fav_anime_btn: Gtk.ToggleButton = Gtk.Template.Child()
    fav_tv_btn: Gtk.ToggleButton = Gtk.Template.Child()
    hist_all_btn: Gtk.ToggleButton = Gtk.Template.Child()
    hist_movies_btn: Gtk.ToggleButton = Gtk.Template.Child()
    hist_series_btn: Gtk.ToggleButton = Gtk.Template.Child()
    hist_anime_btn: Gtk.ToggleButton = Gtk.Template.Child()
    hist_tv_btn: Gtk.ToggleButton = Gtk.Template.Child()
    watch_all_btn: Gtk.ToggleButton = Gtk.Template.Child()
    watch_movies_btn: Gtk.ToggleButton = Gtk.Template.Child()
    watch_series_btn: Gtk.ToggleButton = Gtk.Template.Child()
    watch_anime_btn: Gtk.ToggleButton = Gtk.Template.Child()
    watch_tv_btn: Gtk.ToggleButton = Gtk.Template.Child()
    cw_all_btn: Gtk.ToggleButton = Gtk.Template.Child()
    cw_movies_btn: Gtk.ToggleButton = Gtk.Template.Child()
    cw_series_btn: Gtk.ToggleButton = Gtk.Template.Child()
    cw_anime_btn: Gtk.ToggleButton = Gtk.Template.Child()
    cw_tv_btn: Gtk.ToggleButton = Gtk.Template.Child()
    
    fav_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    hist_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    watch_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    cw_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    
    cw_active_btn: Gtk.ToggleButton = Gtk.Template.Child()
    fav_active_btn: Gtk.ToggleButton = Gtk.Template.Child()
    hist_active_btn: Gtk.ToggleButton = Gtk.Template.Child()

    addon_catalog_dropdown: Gtk.DropDown = Gtk.Template.Child()
    addon_type_dropdown: Gtk.DropDown = Gtk.Template.Child()
    addon_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    addon_catalog_spinner: Gtk.Spinner = Gtk.Template.Child()
    addon_catalog_status_label: Gtk.Label = Gtk.Template.Child()
    addon_url_entry: Gtk.Entry = Gtk.Template.Child()
    addons_listbox: Gtk.ListBox = Gtk.Template.Child()

    plugin_badge_repos: Gtk.Label = Gtk.Template.Child()
    plugin_badge_providers: Gtk.Label = Gtk.Template.Child()
    plugin_badge_status: Gtk.Label = Gtk.Template.Child()
    plugin_enable_globally_row: Adw.SwitchRow = Gtk.Template.Child()
    plugin_group_by_repo_row: Adw.SwitchRow = Gtk.Template.Child()
    plugin_repo_url_entry: Gtk.Entry = Gtk.Template.Child()
    plugin_install_repo_btn: Gtk.Button = Gtk.Template.Child()
    plugin_install_status_label: Gtk.Label = Gtk.Template.Child()
    plugin_refresh_all_btn: Gtk.Button = Gtk.Template.Child()
    plugin_repos_listbox: Gtk.ListBox = Gtk.Template.Child()
    plugin_provider_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    plugin_providers_listbox: Gtk.ListBox = Gtk.Template.Child()


    plugins_sub_stack: Adw.ViewStack = Gtk.Template.Child()
    plugins_switcher_title: Adw.ViewSwitcher = Gtk.Template.Child()

    custom_plugin_badge_installed: Gtk.Label = Gtk.Template.Child()
    custom_plugin_badge_active: Gtk.Label = Gtk.Template.Child()
    custom_plugin_badge_status: Gtk.Label = Gtk.Template.Child()
    custom_plugin_enable_globally_row: Adw.SwitchRow = Gtk.Template.Child()
    custom_plugin_open_folder_row: Adw.ActionRow = Gtk.Template.Child()
    custom_plugin_import_row: Adw.ActionRow = Gtk.Template.Child()
    custom_plugin_url_row: Adw.EntryRow = Gtk.Template.Child()
    custom_plugin_refresh_btn: Gtk.Button = Gtk.Template.Child()
    custom_plugin_listbox: Gtk.ListBox = Gtk.Template.Child()
    custom_plugin_search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    video_overlay: Gtk.Overlay = Gtk.Template.Child()
    start_page: Adw.StatusPage = Gtk.Template.Child()
    revealer_icon_indicator: Gtk.Revealer = Gtk.Template.Child()
    icon_indicator: Gtk.Image = Gtk.Template.Child()
    title_widget: Adw.WindowTitle = Gtk.Template.Child()
    headerbar: Adw.HeaderBar = Gtk.Template.Child()
    controls_box: Gtk.Box = Gtk.Template.Child()
    controls_wrap_box: Adw.WrapBox = Gtk.Template.Child()
    controls_separator: Gtk.Separator = Gtk.Template.Child()
    audio_only_icon: Gtk.Image = Gtk.Template.Child()
    revealer_ui: Gtk.Revealer = Gtk.Template.Child()
    revealer_drop_indicator: Gtk.Revealer = Gtk.Template.Child()
    drop_label: Gtk.Label = Gtk.Template.Child()
    drop_icon: Gtk.Image = Gtk.Template.Child()
    player_loading_box: Gtk.Box = Gtk.Template.Child()
    player_buffering_label: Gtk.Label = Gtk.Template.Child()
    spinner: Adw.Spinner = Gtk.Template.Child()
    next_episode_revealer: Gtk.Revealer = Gtk.Template.Child()
    next_ep_label: Gtk.Label = Gtk.Template.Child()
    next_ep_play_btn: Gtk.Button = Gtk.Template.Child()
    next_ep_dismiss_btn: Gtk.Button = Gtk.Template.Child()
    skip_segment_revealer: Gtk.Revealer = Gtk.Template.Child()
    skip_segment_btn: Gtk.Button = Gtk.Template.Child()
    skip_segment_label: Gtk.Label = Gtk.Template.Child()
    context_popover_menu: Gtk.PopoverMenu = Gtk.Template.Child()
    primary_menu_btn: Gtk.MenuButton = Gtk.Template.Child()
    previous_btn: Gtk.Button = Gtk.Template.Child()
    play_pause_btn: Gtk.Button = Gtk.Template.Child()
    next_btn: Gtk.Button = Gtk.Template.Child()
    volume_menu_btn: Gtk.MenuButton = Gtk.Template.Child()
    mute_toggle_btn: Gtk.ToggleButton = Gtk.Template.Child()
    volume_box: Gtk.Box = Gtk.Template.Child()
    volume_scale: Gtk.Scale = Gtk.Template.Child()
    volume_scale_adj: Gtk.Adjustment = Gtk.Template.Child()
    subtitles_menu_btn: Gtk.MenuButton = Gtk.Template.Child()
    subtitles_menu: Gio.Menu = Gtk.Template.Child()
    audio_tracks_menu_btn: Gtk.MenuButton = Gtk.Template.Child()
    audio_tracks_menu: Gio.Menu = Gtk.Template.Child()
    video_tracks_menu_btn: Gtk.MenuButton = Gtk.Template.Child()
    video_tracks_menu: Gio.Menu = Gtk.Template.Child()
    chapters_menu_btn: Gtk.MenuButton = Gtk.Template.Child()
    chapters_menu: Gio.Menu = Gtk.Template.Child()
    options_menu_btn: OptionsMenuButton = Gtk.Template.Child()
    shuffle_toggle_btn: Gtk.ToggleButton = Gtk.Template.Child()
    loop_playlist_btn: Gtk.ToggleButton = Gtk.Template.Child()
    playlist_btn: Gtk.Button = Gtk.Template.Child()
    fullscreen_btn: Gtk.Button = Gtk.Template.Child()
    time_elapsed_label: Gtk.Label = Gtk.Template.Child()
    progress_box: Gtk.Box = Gtk.Template.Child()
    vid_progress_scale_box: Gtk.Box = Gtk.Template.Child()
    video_progress_scale: Gtk.Scale = Gtk.Template.Child()
    video_progress_adj: Gtk.Adjustment = Gtk.Template.Child()
    time_total_label: Gtk.Label = Gtk.Template.Child()

    APP_ICON_NAME = "io.github.fastrizwaan.PopcornBox"

    @staticmethod
    def _app_icon_data_dirs():
        dirs = []
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        dirs.append(data_home)
        xdg_dirs = os.environ.get("XDG_DATA_DIRS", "")
        dirs.extend(d for d in xdg_dirs.split(":") if d)
        for d in ("/app/share", "/usr/local/share", "/usr/share"):
            if d not in dirs:
                dirs.append(d)
        return dirs

    def _new_app_icon_image(self):
        """Build the header bar app icon: icon theme first, then a file fallback (like WineCharm)."""
        icon_name = self.APP_ICON_NAME
        display = Gdk.Display.get_default()
        icon_theme = Gtk.IconTheme.get_for_display(display) if display else None
        data_dirs = self._app_icon_data_dirs()

        if icon_theme is not None and not icon_theme.has_icon(icon_name):
            for data_dir in data_dirs:
                icons_root = os.path.join(data_dir, "icons")
                if os.path.isdir(icons_root) and icons_root not in icon_theme.get_search_path():
                    icon_theme.add_search_path(icons_root)

        if icon_theme is not None and icon_theme.has_icon(icon_name):
            image = Gtk.Image.new_from_icon_name(icon_name)
        else:
            candidates = [
                f"icons/hicolor/scalable/apps/{icon_name}.svg",
                f"icons/hicolor/128x128/apps/{icon_name}.png",
                f"icons/hicolor/64x64/apps/{icon_name}.png",
                f"icons/hicolor/48x48/apps/{icon_name}.png",
                f"icons/hicolor/32x32/apps/{icon_name}.png",
            ]
            icon_path = next(
                (os.path.join(d, rel) for d in data_dirs for rel in candidates
                 if os.path.exists(os.path.join(d, rel))),
                None,
            )
            image = Gtk.Image.new_from_file(icon_path) if icon_path else Gtk.Image()

        image.set_pixel_size(16)
        image.set_valign(Gtk.Align.CENTER)
        return image

    def _disable_section_dropdowns(self):
        """The current section's header button is a plain button, not a menu.

        It used to open a dropdown (Home: Home / Unique View; Movies/Series/
        Anime: catalogs per addon). The catalogs are in the filter toolbar's
        Catalog dropdown (Unique View has its header toggle), so clicking
        the current section now just returns to that section's main view,
        like the other section buttons. The buttons stay (their visibility
        follows the "show … button" settings); only the arrow and the popup go.
        """
        sections = (
            ("home_active_btn", "win.switch-to-home"),
            ("movies_active_btn", "win.switch-to-movies"),
            ("series_active_btn", "win.switch-to-series"),
            ("anime_active_btn", "win.switch-to-anime"),
            ("discover_active_btn", "win.switch-to-discover"),
        )
        for attr, action in sections:
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            # Highlighted as the current section (style.css); Discover's is a
            # plain Button, the others MenuButtons, so tag them all.
            btn.add_css_class("section-current")
            if not isinstance(btn, Gtk.MenuButton):
                continue
            btn.set_always_show_arrow(False)
            # Claim the click before the MenuButton's own toggle sees it, so
            # the popup never opens; run the section's action instead.
            click = Gtk.GestureClick()
            click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

            def on_pressed(gesture, _n, _x, _y, action=action):
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                self.activate_action(action, None)

            click.connect("pressed", on_pressed)
            btn.add_controller(click)

        # The main menu starts with Home.
        model = self.primary_menu_btn.get_menu_model() if getattr(self, "primary_menu_btn", None) else None
        if isinstance(model, Gio.Menu) and not getattr(model, "_has_home_item", False):
            section = Gio.Menu()
            section.append(_("Home"), "win.switch-to-home")
            model.insert_section(0, None, section)
            model._has_home_item = True

    @staticmethod
    def _spinner_slot(gtk_spinner, parent=None, size=16):
        """An Adw.Spinner shown only while gtk_spinner spins (and is visible).

        The Gtk.Spinner keeps the state the rest of the code drives (start,
        stop, visible) but is taken out of the layout: inside the app window
        it renders nothing. The Adw.Spinner is hidden while idle, so it frees
        its space. With ``parent`` it takes the Gtk.Spinner's place in that box.
        """
        slot = Adw.Spinner(halign=gtk_spinner.get_halign(), valign=Gtk.Align.CENTER,
                           margin_top=gtk_spinner.get_margin_top(),
                           margin_bottom=gtk_spinner.get_margin_bottom())
        slot.set_size_request(size, size)
        slot.set_tooltip_text(gtk_spinner.get_tooltip_text())
        if parent is not None:
            parent.insert_child_after(slot, gtk_spinner)
            parent.remove(gtk_spinner)

        def sync(*_args):
            slot.set_visible(gtk_spinner.get_visible() and gtk_spinner.get_spinning())
        gtk_spinner.connect("notify::spinning", sync)
        gtk_spinner.connect("notify::visible", sync)
        sync()
        gtk_spinner._slot = slot
        return slot

    def _install_header_filters(self):
        """Move the Discover filter widgets into a row that sends the ones
        that do not fit the header bar into a "More Filters" menu."""
        toolbar = getattr(self, "discover_toolbar", None)
        if toolbar is None or getattr(self, "discover_filter_row", None) is not None:
            return
        from .filter_overflow import FilterOverflowBox
        row = FilterOverflowBox(spacing=6)
        row.set_hexpand(True)

        def take(name):
            widget = getattr(self, name, None)
            if widget is not None and widget.get_parent() is toolbar:
                toolbar.remove(widget)
                return widget
            return None

        reset = take("discover_reset_btn")
        spinner = take("discover_spinner")
        if spinner is not None:
            # Loading shows before Reset, never in its place: the button
            # stays usable while a search or catalog is loading.
            row.add_leading(self._spinner_slot(spinner))
        if reset is not None:
            row.add_leading(reset)
        for name in ("type_dropdown", "catalog_dropdown", "section_dropdown", "genre_dropdown",
                     "year_dropdown", "language_dropdown", "country_dropdown", "network_dropdown"):
            widget = take(name)
            if widget is not None:
                row.add_item(widget)
        for name in ("unique_check",):
            widget = take(name)
            if widget is not None:
                row.add_trailing(widget)
        toolbar.append(row)
        self.discover_filter_row = row

        # Discover gives Continue Watching / Favorites / History's room to the filters.
        stack = getattr(self, "category_btn_stack", None)
        nav = getattr(self, "header_local_nav_box", None)
        if stack is not None and nav is not None:
            def sync_nav(*_args):
                nav.set_visible(stack.get_visible_child_name() != "discover")
            stack.connect("notify::visible-child-name", sync_nav)
            sync_nav()

    def _add_headerbar_app_icons(self):
        """Prefix every "PopcornBox" header bar title with the app icon."""
        app_title = _("PopcornBox")
        player_title = getattr(self, "title_widget", None)

        def walk(widget):
            child = widget.get_first_child()
            while child is not None:
                yield child
                yield from walk(child)
                child = child.get_next_sibling()

        titles = [
            w for w in walk(self)
            if isinstance(w, Adw.WindowTitle)
            and w is not player_title
            and w.get_title() == app_title
        ]
        for title in titles:
            # Use a plain bold label (like WineCharm): AdwWindowTitle carries its own
            # side margins, which leaves a wide gap after the icon.
            label = Gtk.Label()
            label.set_markup(f"<b>{GLib.markup_escape_text(app_title)}</b>")
            label.set_ellipsize(Pango.EllipsizeMode.END)

            parent = title.get_parent()
            header = title.get_ancestor(Adw.HeaderBar)
            if header is None:
                continue
            if isinstance(parent, Gtk.Box) and header.get_title_widget() is parent:
                # Title already sits in a custom box (library header): put icon + label first.
                title.set_visible(False)
                icon = self._new_app_icon_image()
                parent.insert_child_after(icon, None)
                parent.insert_child_after(label, icon)
                if title is getattr(self, "library_window_title", None):
                    # Swapped for the Discover filters while they show.
                    self._library_app_title = (icon, label)
                    sync = getattr(self, "_sync_header_filters", None)
                    if callable(sync):
                        sync()
                continue
            if header.get_title_widget() is not title:
                continue
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            box.set_halign(Gtk.Align.CENTER)
            box.append(self._new_app_icon_image())
            box.append(label)
            header.set_title_widget(box)

    def __init__(self, is_activate=False, **kwargs):
        debug_log("PopcornBoxWindow.__init__ BEGIN")
        super().__init__(**kwargs)
        debug_log("PopcornBoxWindow.__init__ super().__init__ DONE (GTK template bound)")
        self.library_sort_dropdown = None
        self.library_genre_dropdown = None
        self.library_unique_check = None
        self.app: Adw.Application = cast(Adw.Application, kwargs.get("application"))
        self.app_mpris: MPRIS = self.app.mpris  # type: ignore

        Gtk.WindowGroup().add_window(self)

        if hasattr(self, "main_stack") and self.main_stack:
            self.main_stack.set_hhomogeneous(False)
            self.main_stack.set_vhomogeneous(False)
        if hasattr(self, "library_stack") and self.library_stack:
            self.library_stack.set_hhomogeneous(False)
            self.library_stack.set_vhomogeneous(False)

        for name in ['content_flowbox', 'unique_flowbox', 'search_movies_flowbox', 'search_series_flowbox', 'search_anime_flowbox', 'search_tv_flowbox']:
            if hasattr(self, name):
                fb = getattr(self, name)
                fb.set_valign(Gtk.Align.START)
                fb.set_row_spacing(12)
                fb.set_column_spacing(10)
                fb.set_min_children_per_line(1)
                fb.set_max_children_per_line(40)

        self._add_headerbar_app_icons()
        self._install_header_filters()
        search_spinner = getattr(self, "search_spinner", None)
        if search_spinner is not None and search_spinner.get_parent() is not None:
            self._spinner_slot(search_spinner, search_spinner.get_parent())
        addon_spinner = getattr(self, "addon_catalog_spinner", None)
        if addon_spinner is not None and addon_spinner.get_parent() is not None:
            self._spinner_slot(addon_spinner, addon_spinner.get_parent(), size=32)
        # Section buttons (Home/Movies/Series/Anime/Discover) are styled as one
        # segmented control: see .category-switcher in style.css.
        self.category_btn_stack.add_css_class("category-switcher")
        self._disable_section_dropdowns()
        # The header bar and search toolbar float over the library views.
        from . import hero_header
        hero_header.install(self)
        # So do the local pages' header bars (Favorites, History, ...).
        from . import floating_header
        floating_header.install(self)
        # Blurred, dimmed artwork behind pages without their own.
        from . import window_backdrop
        window_backdrop.install(self)
        # Clean rounded corners (style.css) are drawn offscreen, which the
        # video must not be: tag the window while the player shows.
        def sync_showing_player(*_a):
            if self.main_stack.get_visible_child_name() == "player":
                self.add_css_class("showing-player")
            else:
                self.remove_css_class("showing-player")
        self.main_stack.connect("notify::visible-child-name", sync_showing_player)
        sync_showing_player()

        self.gl_area: Gtk.GLArea = Gtk.GLArea()
        self.offload: Gtk.GraphicsOffload = Gtk.GraphicsOffload(child=self.gl_area)
        self.offload.set_black_background(True)

        # The GPU check makes a GL context of its own (~0.4 s of the UI
        # thread), which launch should not wait for: it runs when the video
        # area first appears, before it draws anything.
        self._gpu_offload_handler = self.offload.connect("realize", self._check_gpu_offload)

        self.video_overlay.set_child(self.offload)

        self.visible_dialog: Adw.Dialog | None = None
        self.nav_stack: list = []
        if not hasattr(self, "person_box") or not self.person_box:
            self.person_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
            if hasattr(self, "main_stack") and self.main_stack:
                self.main_stack.add_named(self.person_box, "person")

        mouse_back_gesture = Gtk.GestureClick(button=8)
        mouse_back_gesture.connect("pressed", lambda *a: self._on_mouse_back_clicked())
        self.add_controller(mouse_back_gesture)
        self.playlist_ls: Gio.ListStore = Gio.ListStore.new(PlaylistItemObj)
        self.playlist_debounce_id: int = 0
        self.playlist_prev_pos: int = 0
        self.prev_shuffle: bool = False
        self.playlist_changed: bool = False
        self.has_some_doc_path: bool = False
        self.can_go_prev: bool = False
        
        self.local_media_type_filter = "all"
        self._syncing_local_btns = False

        def on_local_btn_toggled(btn, m_type):
            if self._syncing_local_btns or not btn.get_active():
                return
                
            self._syncing_local_btns = True
            self.local_media_type_filter = m_type
            
            if m_type == "all":
                self.fav_all_btn.set_active(True)
                self.hist_all_btn.set_active(True)
                self.watch_all_btn.set_active(True)
                self.cw_all_btn.set_active(True)
            elif m_type == "movie":
                self.fav_movies_btn.set_active(True)
                self.hist_movies_btn.set_active(True)
                self.watch_movies_btn.set_active(True)
                self.cw_movies_btn.set_active(True)
            elif m_type == "series":
                self.fav_series_btn.set_active(True)
                self.hist_series_btn.set_active(True)
                self.watch_series_btn.set_active(True)
                self.cw_series_btn.set_active(True)
            elif m_type == "anime":
                self.fav_anime_btn.set_active(True)
                self.hist_anime_btn.set_active(True)
                self.watch_anime_btn.set_active(True)
                self.cw_anime_btn.set_active(True)
            elif m_type == "tv":
                self.fav_tv_btn.set_active(True)
                self.hist_tv_btn.set_active(True)
                self.watch_tv_btn.set_active(True)
                self.cw_tv_btn.set_active(True)
                
            self._syncing_local_btns = False
            
            page = self.main_stack.get_visible_child_name()
            if page in ["favorites", "history", "watched", "continue_watching"]:
                self._populate_local_db_page(page)

        self.fav_all_btn.connect("toggled", on_local_btn_toggled, "all")
        self.fav_movies_btn.connect("toggled", on_local_btn_toggled, "movie")
        self.fav_series_btn.connect("toggled", on_local_btn_toggled, "series")
        self.fav_anime_btn.connect("toggled", on_local_btn_toggled, "anime")
        self.fav_tv_btn.connect("toggled", on_local_btn_toggled, "tv")
        self.hist_all_btn.connect("toggled", on_local_btn_toggled, "all")
        self.hist_movies_btn.connect("toggled", on_local_btn_toggled, "movie")
        self.hist_series_btn.connect("toggled", on_local_btn_toggled, "series")
        self.hist_anime_btn.connect("toggled", on_local_btn_toggled, "anime")
        self.hist_tv_btn.connect("toggled", on_local_btn_toggled, "tv")
        self.watch_all_btn.connect("toggled", on_local_btn_toggled, "all")
        self.watch_movies_btn.connect("toggled", on_local_btn_toggled, "movie")
        self.watch_series_btn.connect("toggled", on_local_btn_toggled, "series")
        self.watch_anime_btn.connect("toggled", on_local_btn_toggled, "anime")
        self.watch_tv_btn.connect("toggled", on_local_btn_toggled, "tv")
        self.cw_all_btn.connect("toggled", on_local_btn_toggled, "all")
        self.cw_movies_btn.connect("toggled", on_local_btn_toggled, "movie")
        self.cw_series_btn.connect("toggled", on_local_btn_toggled, "series")
        self.cw_anime_btn.connect("toggled", on_local_btn_toggled, "anime")
        self.cw_tv_btn.connect("toggled", on_local_btn_toggled, "tv")
        
        def on_local_search_changed(entry):
            page = self.main_stack.get_visible_child_name()
            if page in ["favorites", "history", "watched", "continue_watching"]:
                self._populate_local_db_page(page)
                
        for se in [self.fav_search_entry, self.hist_search_entry, self.watch_search_entry, self.cw_search_entry]:
            if se:
                se.connect("search-changed", on_local_search_changed)
                se.connect("changed", on_local_search_changed)
        
        def on_active_btn_toggled(btn):
            if not btn.get_active():
                if getattr(self, "_syncing_active_btns", False):
                    return
                self._syncing_active_btns = True
                btn.set_active(True)
                self._syncing_active_btns = False
                self._back_to_library()
                
        self.cw_active_btn.connect("toggled", on_active_btn_toggled)
        self.fav_active_btn.connect("toggled", on_active_btn_toggled)
        self.hist_active_btn.connect("toggled", on_active_btn_toggled)

        self.can_go_next: bool = False
        self.chapters: list = []
        self.curr_chapter_time = None
        self.actions: dict[str, Gio.SimpleAction] = {}
        self.prev_motion_xy: tuple = (0, 0)
        self.hover_time: float = 0.0
        self.show_remaining: bool = settings.get_boolean("show-remaining")
        self.prev_prog_time: float = -1.0
        self.prev_prog_motion_xy: tuple = (0, 0)
        self.inhibit_cookie: int = 0
        self.loaded_path: str = ""
        self.startup: bool = True
        self.space_hold_id: int = 0
        self.space_holding: bool = False
        self.space_pressed: bool = False
        self.click_delay_id: int = 0
        ck_time: int = gtk_setts.props.gtk_double_click_time if gtk_setts else 400
        self.click_time: int = max(200, min(ck_time, 425))
        self.click_holding: bool = False
        self.prev_speed: float = 1.0
        self.wheel_accum_x: float = 0.0
        self.wheel_accum_y: float = 0.0
        self.hide_icon_indicator: bool = True
        self.preferred_direct_provider = None
        self.user_selected_quality = None
        self.preview_player: mpv.MPV | None = None
        self.late_preview_id: int = 0
        self.is_local_path: bool = True
        self.last_preview_update: float = 0
        self.last_preview_seek: int = 0
        self.error_count: int = 0
        self.pressed_combos: set[str] = set()
        self.key_state: Gdk.ModifierType = Gdk.ModifierType.NO_MODIFIER_MASK
        self.hide_timeout_id: int = 0
        self.is_fs: bool = False
        self.is_inactive: bool = False
        self.next_ep_dismissed: bool = False
        self.next_ep_auto_triggered: bool = False
        # Skip Intro / Recap / Outro state (see _update_skip_segment_button).
        self._skip_api_segments: list = []
        self._skip_lookup_token = 0
        self._skip_dismissed: set = set()
        self._skip_closed: set = set()
        self._skip_active = None
        self._skip_chapter_cache = (None, [])
        self._next_episode_transition_in_progress: bool = False
        self._pending_seek_position = None
        self._request_seek_position = None
        self._stream_media_started = False
        self._next_ep_prefetch_lock = threading.Lock()
        self.stream_queue = []
        self.stream_queue_index = 0
        self.stream_queue_details_page = None
        self.stream_queue_item_key = None
        self.stream_request_id = 0
        self._failed_stream_identities = set()
        self._waiting_for_more_streams = False
        self._stream_loading_watchdog_id = None
        self._trailer_loading_watchdog_id = None
        self._stream_waiting_watchdog_id = None
        self._seek_debounce_id = None
        self._is_hls_proxy_active = False
        self._hls_session_id = None
        self._hls_time_offset = 0.0
        self._hls_total_duration = None
        self._hls_prep_url = None
        self._pending_subtitle_request = None
        self._pending_local_subtitle = None
        self._tracks_restored_for_file = False
        self._subtitles_configured_for_file = False
        self._audio_configured_for_file = False
        self._user_selected_subtitle = False
        self._user_selected_audio = False
        # Set per file by the on_preloaded hook for non-seekable multi-audio streams.
        self._audio_graph = None
        self._seek_proxy_candidate = None
        self._youtube_safe_mode_active: bool = False
        self._youtube_safe_mode_url: str | None = None
        self._youtube_safe_mode_video_url: str | None = None
        self.mpv_ctx: mpv.MpvRenderContext

        debug_log("libmpv core initialization START")
        self.mpv = mpv.MPV(
            # terminal=True,
            # log_handler=print,
            loglevel="info",
            audio_client_name=_("PopcornBox"),
            screenshot_directory=SCREENSHOT_DIR,
            screenshot_template="popcornbox_%n",
            config=True,
            config_dir=CONFIG_DIR,
            input_default_bindings=False,
            input_vo_keyboard=True,
            load_scripts=True,
            network_timeout=30.0,
            audio_display="embedded-first",
            audio_file_auto="fuzzy",
            sub_auto="fuzzy",
            sub_file_paths="sub:subs:subtitles:Sub:Subs:Subtitles:srt:srts:Srt:Srts",
            demuxer_mkv_subtitle_preroll="yes",
            demuxer_mkv_subtitle_preroll_secs=15.0,
            sub_clear_on_seek=False,
            sub_border_size=2,
            sub_shadow_offset=0.6,
            sub_border_color="#B6000000",
            sub_shadow_color="#97000000",
            sub_color="#ebebeb",
            sub_use_margins=False,
            sub_font="Adwaita Sans SemiBold",
            osd_font="Adwaita Sans",
            osd_bold=True,
            osd_bar=False,
            osd_blur=1,
            osd_border_size=1.5,
            osd_border_color="#BE000000",
            osd_shadow_color="#1B000000",
            osd_margin_x=66,
            osd_margin_y=66,
            volume_max=150,
            keep_open=True,
            ytdl=True,
            ytdl_format="bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            ytdl_raw_options="no-playlist=",
            cursor_autohide_fs_only=True,
            directory_filter_types="video,audio",
            autocreate_playlist="filter",
            save_watch_history=True,
            watch_history_path=WATCH_HISTORY_JSONL,
        )
        debug_log("libmpv core initialization DONE")

        try:
            from . import doh
            if doh.is_global_doh_enabled():
                doh_proxy = doh.get_doh_proxy_url()
                if doh_proxy:
                    self.mpv["http-proxy"] = doh_proxy
        except Exception:
            pass

        if self.mpv["window-maximized"] or settings.get_boolean("is-maximized"):
            self.maximize()

        self.conf_hwdec = list(
            filter(lambda x: x != "no", cast(list, self.mpv["hwdec"]))
        )
        self.mpv["vo"] = "libmpv"
        self.mpv["osc"] = "no"
        self.mpv["load-console"] = "no"
        self.mpv.command("change-list", "watch-later-options", "remove", "vid")
        self.mpv.command("change-list", "watch-later-options", "remove", "aid")
        self.mpv.command("change-list", "watch-later-options", "remove", "volume")
        self.mpv.command("change-list", "watch-later-options", "remove", "sub-scale")
        self.mpv.command("change-list", "watch-later-options", "remove", "sub-delay")
        self.mpv.command("change-list", "watch-later-options", "remove", "sub-speed")

        debug_log("window action setup START")
        self._setup_actions()
        debug_log("window action setup DONE")
        debug_log("window widget setup START")
        self._setup_widgets()
        debug_log("window widget setup DONE")
        debug_log("window observer setup START")
        self._setup_observers()
        self._install_audio_switch_hook()
        debug_log("window observer setup DONE")

        try:
            self.mpv.command("load-input-conf", f"memory://{INTERNAL_BINDINGS}")
            self.mpv.command("load-input-conf", INPUT_CONF)
        except Exception as e:
            logger.error(f"load-input-conf error: {e}", exc_info=True)

        self.bindings = cast(dict, self.mpv._get_property("input-bindings"))
        self.mouse_bindings: dict = get_mouse_bindings(self.bindings)
        self.nonrepeat_keys = parse_nonrepeat_bindings(self.bindings)

        sync_mpv_with_settings(self)
        # Apply later settings changes live, for as long as this window lives.
        from . import settings_sync
        settings_sync.connect_window(self)

        if settings.get_boolean("save-session") and is_activate:
            restore_last_playlist(self, self.app, self.mpv)

    def _setup_actions(self):
        self._create_action("clear-and-add", self._on_clear_and_add)
        self._create_action_stateful("select-subtitle", self._on_subtitle_selected, "i")
        self._create_action_stateful("select-audio", self._on_audio_selected, "i")
        self._create_action_stateful("select-video", self._on_video_selected, "i")
        self._create_action_stateful("select-chapter", self._on_chapter_selected, "i")
        self._create_action("add-sub-tracks", self._on_add_sub_dialog)
        self._create_action("search-subtitles", self._on_search_subtitles_dialog)
        self._create_action("add-audio-tracks", self._on_add_audio_dialog)
        self._create_action("add-playlist-files", self._on_add_playlist_dialog)
        self._create_action("open-folder", self._on_open_folder_dialog)
        self._create_action("open-url", self._on_open_url)
        self._create_action("close-player", lambda *a: self._close_player(*a, remove_torrent=True))
        self._create_action("add-addon", self._add_addon)
        self._create_action("add-url", self._on_add_url)
        self._create_action("open-history", lambda *a: self._open_local_page("history"))
        self._create_action("open-watch-history", self._present_history)
        self._create_action("add-playlist-folder", self._on_open_folder_dialog)
        self._create_action("open-playlist-dialog", self._on_open_playlist)
        self._create_action("open-sub-menu", self._on_open_sub_menu)
        self._create_action("open-audio-menu", self._on_open_audio_menu)
        self._create_action("open-chapters-menu", self._on_open_chapters_menu)
        self._create_action("save-session", self._on_save_session)
        self._create_action("open-addons", self._open_addons)
        self._create_action("open-plugins", self._open_plugins)
        self._create_action("install-plugin-repo", self._on_install_plugin_repo_clicked)
        self._create_action("refresh-all-plugin-repos", self._on_refresh_all_plugin_repos_clicked)
        self._create_action("back-to-library", self._back_to_library)
        self._create_action("go-back", self._go_back)
        self._create_action("import-addons", self._import_addons)
        self._create_action("export-addons", self._export_addons)
        self._create_action("backup-config", self._on_backup_config)
        self._create_action("restore-config", self._on_restore_config)
        self._create_action(
            "save-session-close", lambda *a: self._on_save_session(close=True)
        )
        self._create_action("clear-session", self._on_clear_session)
        self._create_action("search-addons", self._on_search_addons)
        self._create_action("open-search", self._open_search)
        self._create_action("close-search", self._close_search)
        self._create_action("open-continue-watching", lambda *a: self._open_local_page("continue_watching"))
        self._create_action("open-favorites", lambda *a: self._open_local_page("favorites"))
        self._create_action("open-downloads", lambda *a: self._open_local_page("downloads"))
        self._create_action("open-watched", lambda *a: self._open_local_page("watched"))
        def _open_player_action(*a):
            self._cancel_all_background_fetching()
            curr_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
            if curr_page and curr_page != "player":
                if hasattr(self, "_capture_pre_playback_window_size"):
                    self._capture_pre_playback_window_size()
                self.previous_page_before_player = curr_page
                self._push_current_nav_state()
            self.main_stack.set_visible_child_name("player")
        self._create_action("open-player", _open_player_action)

        self.app.set_accels_for_action("win.open-folder", ["<primary>i"])
        self.app.set_accels_for_action("win.open-url", ["<primary>u"])
        self.app.set_accels_for_action("win.add-url", ["<shift><primary>u"])
        self.app.set_accels_for_action("win.open-watch-history", ["<primary>h"])
        self.app.set_accels_for_action("win.add-playlist-folder", ["<shift><primary>i"])
        self.app.set_accels_for_action("win.open-playlist-dialog", ["<primary>p"])
        self.app.set_accels_for_action("win.clear-and-add", ["<primary>o"])
        self.app.set_accels_for_action("win.add-playlist-files", ["<shift><primary>o"])
        self.app.set_accels_for_action("win.open-sub-menu", ["<primary>s"])
        self.app.set_accels_for_action("win.open-audio-menu", ["<primary>a"])
        self.app.set_accels_for_action("win.open-chapters-menu", ["<primary>c"])
        self.app.set_accels_for_action("win.save-session", ["<shift><primary>s"])
        self.app.set_accels_for_action("win.save-session-close", ["<shift>q"])

        self._create_action("quit", lambda *a: self.close())
        self.app.set_accels_for_action("win.quit", ["q", "<primary>w"])

        self._create_action("custom-shortcuts", self._present_shortcuts)
        self.app.set_accels_for_action("win.custom-shortcuts", ["<primary>question"])
        self.app.set_accels_for_action("app.shortcuts", [])
        self.app.set_accels_for_action("win.go-back", ["<Alt>Left", "Back"])

        # Ctrl+F: search. Ctrl+L: Kids mode, 18+ Only, everything shown, in
        # turn. In the player both keep their mpv meaning.
        self._create_action("find", self._on_find_shortcut)
        self._create_action("toggle-kids-adult", self._on_toggle_kids_adult_shortcut)
        self.app.set_accels_for_action("win.find", ["<primary>f"])
        self.app.set_accels_for_action("win.toggle-kids-adult", ["<primary>l"])

        self._create_action("play-pause", self._on_play_pause_clicked)
        self._create_action("previous", self._on_previous_clicked)
        self._create_action("next", self._on_next_clicked)

    def _on_player_page(self):
        stack = getattr(self, "main_stack", None)
        return stack is not None and stack.get_visible_child_name() == "player"

    def _on_find_shortcut(self, *args):
        """Ctrl+F: open search, or focus its entry when it is already open."""
        if self._on_player_page():
            return
        button = getattr(self, "search_btn", None)
        entry = getattr(self, "discover_search_entry", None)
        if button is not None and button.get_active() and entry is not None:
            entry.grab_focus()
            entry.select_region(0, -1)
            return
        self._open_search()

    def _on_toggle_kids_adult_shortcut(self, *args):
        """Ctrl+L steps through Kids mode, 18+ Only and everything shown,
        then back to Kids mode. The player keeps Ctrl+L for its A-B loop.
        Each switch turns the ones it contradicts off (settings_sync)."""
        if self._on_player_page():
            try:
                self.mpv.command_async("keypress", "Ctrl+l")
            except Exception:
                pass
            return
        if settings.get_boolean("kids-safe-mode"):
            settings.set_boolean("adults-only-18", True)
            self._show_toast(_("18+ only"), timeout=3, force_dismiss=True)
        elif settings.get_boolean("adults-only-18"):
            settings.set_boolean("adults-only-18", False)
            settings.set_boolean("hide-adult-content", False)
            self._show_toast(_("All content shown, including 18+"), timeout=3, force_dismiss=True)
        else:
            settings.set_boolean("hide-restricted-content", True)
            settings.set_boolean("kids-safe-mode", True)
            self._show_toast(_("Kids mode on"), timeout=3, force_dismiss=True)

    def _present_shortcuts(self, *args):
        builder = Gtk.Builder.new_from_resource(
            "/io/github/fastrizwaan/PopcornBox/shortcuts-dialog.ui"
        )
        self.shortcuts_dialog = cast(
            Adw.ShortcutsDialog,  # pyright: ignore[reportAttributeAccessIssue]
            builder.get_object("shortcuts_dialog"),
        )
        populate_shortcuts_dialog_mpv(self.shortcuts_dialog, self.bindings)
        self.shortcuts_dialog.present(self)

    def _present_history(self, *args):
        history_dialog = HistoryDialog(self)
        history_dialog.present(self)

    def _check_gpu_offload(self, offload):
        """Graphics offload is turned off on NVIDIA GPUs (decided before the
        player first draws)."""
        handler = getattr(self, "_gpu_offload_handler", None)
        if handler is not None:
            offload.disconnect(handler)
            self._gpu_offload_handler = None
        debug_log("GPU vendor probe START")
        vendor: str | None = get_gpu_vendor(libgl)
        debug_log("GPU vendor probe DONE", vendor or "unavailable")
        if vendor and "nvidia" in vendor:
            offload.set_enabled(Gtk.GraphicsOffloadEnabled.DISABLED)

    def _setup_widgets(self):
        self.set_default_size(LIBRARY_WIDTH, LIBRARY_HEIGHT)
        from . import appearance
        appearance.set_viewport_width(LIBRARY_WIDTH)
        self._setup_auto_card_resize()

        for widget in [
            self.controls_wrap_box,
            self.volume_box,
            self.volume_scale,
            self.progress_box,
            self.vid_progress_scale_box,
            self.video_progress_scale,
            self.time_elapsed_label,
        ]:
            widget.set_direction(Gtk.TextDirection.LTR)

        self._setup_addons_page()
        self._setup_plugins_page()

        self.library_stack.connect("notify::visible-child-name", self._on_library_stack_changed)
        self._on_library_stack_changed()

        max_vol = cast(int, self.mpv.volume_max)
        self.volume_scale_adj.set_upper(max_vol)

        self.mute_handler_id = self.mute_toggle_btn.connect(
            "toggled", lambda btn: setattr(self.mpv, "mute", btn.get_active())
        )

        vol_mid_click = Gtk.GestureClick(button=2)
        vol_mid_click.connect(
            "pressed",
            lambda *a: setattr(self.mpv, "mute", not self.mpv.mute),
        )
        self.volume_menu_btn.add_controller(vol_mid_click)

        self.fullscreen_btn.connect(
            "clicked",
            lambda *a: setattr(self.mpv, "fullscreen", not self.is_fs),
        )

        self.volume_handler_id = self.volume_scale.connect(
            "value-changed",
            lambda *a: setattr(self.mpv, "volume", self.volume_scale_adj.props.value),
        )

        if max_vol > 100:
            self.volume_scale.add_mark(100.0, Gtk.PositionType.BOTTOM, None)

        self.video_progress_adj.connect("value-changed", self._on_progress_adjusted)

        self.time_popover = Gtk.Popover(css_name="time-popover")
        self.time_popover.remove_css_class("background")
        self.time_popover.set_position(Gtk.PositionType.TOP)
        # video_progress_scale can be different heights because of marks, use a box instead
        self.time_popover.set_parent(self.vid_progress_scale_box)
        self.time_popover.set_autohide(False)
        self.time_popover.set_has_arrow(False)

        self.popover_content_box = Gtk.Box()
        self.popover_content_box.props.orientation = Gtk.Orientation.VERTICAL

        self.thumb_preview = Gtk.Picture()
        self.thumb_preview.set_valign(Gtk.Align.START)
        self.thumb_preview.set_content_fit(Gtk.ContentFit.SCALE_DOWN)
        self.thumb_preview.set_halign(Gtk.Align.CENTER)
        self.popover_content_box.append(self.thumb_preview)

        self.time_popover_rect = Gdk.Rectangle()
        self.time_popover_label = Gtk.Label()
        self.time_popover_label.set_use_markup(True)
        self.time_popover_label.set_justify(Gtk.Justification.CENTER)
        self.time_popover_label.set_xalign(0.5)
        self.time_popover_label.add_css_class("numeric")
        self.time_popover_label.set_halign(Gtk.Align.CENTER)

        self.popover_content_box.append(self.time_popover_label)
        self.time_popover.set_child(self.popover_content_box)

        self._set_time_margin()

        self.gl_area.connect("realize", self._on_realize_area)
        self.gl_area.connect("render", self._on_render_area)

        key_controller = Gtk.EventControllerKey()
        key_controller.connect("key-pressed", self._on_key_event, "keypress")
        key_controller.connect("key-released", self._on_key_event, "keyup")
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.add_controller(key_controller)

        # Buffered range: drawn as the scale's fill level. GTK otherwise only
        # lets the slider move inside the filled part, which would block
        # seeking past what is buffered.
        self.video_progress_scale.set_restrict_to_fill_level(False)
        self.video_progress_scale.set_show_fill_level(False)

        progress_hover = Gtk.EventControllerMotion()
        progress_hover.connect("motion", self._on_progress_motion)
        progress_hover.connect("leave", lambda *a: self.time_popover.popdown())
        self.video_progress_scale.add_controller(progress_hover)

        prog_mid_click = Gtk.GestureClick(button=2)
        prog_mid_click.connect("pressed", self._go_to_chapter_start)
        self.video_progress_scale.add_controller(prog_mid_click)

        ecs_flags = Gtk.EventControllerScrollFlags

        progress_ecs = Gtk.EventControllerScroll.new(ecs_flags.VERTICAL)
        progress_ecs.connect("scroll", self._on_progress_scroll)
        self.video_progress_scale.add_controller(progress_ecs)

        overlay_ecs = Gtk.EventControllerScroll.new(ecs_flags.BOTH_AXES)
        volume_ecs = Gtk.EventControllerScroll.new(ecs_flags.VERTICAL)
        self.video_overlay.add_controller(overlay_ecs)
        overlay_ecs.connect("scroll", self._on_mouse_scroll)
        self.volume_scale.add_controller(volume_ecs)
        volume_ecs.connect("scroll", self._on_mouse_scroll_volume)

        for btn_num in MBTN_MAP.keys():
            click_gesture = Gtk.GestureClick(button=btn_num)
            click_gesture.connect("pressed", self._on_click_pressed)
            click_gesture.connect("released", self._on_click_released)
            self.video_overlay.add_controller(click_gesture)

        long_press = Gtk.GestureLongPress.new()
        long_press.connect("pressed", self._on_click_hold)
        long_press.connect("end", self._cancel_click_hold)
        long_press.connect("cancelled", self._cancel_click_hold)
        self.window_handle.add_controller(long_press)

        @self._connect("notify::visible-dialog")
        def on_vis_dialog_change(*args):
            if dialog := self.get_visible_dialog():
                self.visible_dialog = dialog
                self.set_cursor_from_name(None)
                self._cancel_click_hold()
                self.space_holding = False
                self._set_space_holding(False)
            else:
                self.visible_dialog = None
            self._hide_ui_timeout()

        @self._connect("notify::is-active")
        def on_is_active_change(*args):
            if self.props.is_active:
                timeout_add_once(200, setattr, self, "is_inactive", False)
            else:
                self._cancel_click_hold()
                self.space_holding = False
                self._set_space_holding(False)
                self.is_inactive = True

        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.set_gtypes([Gdk.FileList, GObject.TYPE_STRING])
        drop_target.connect("enter", self._on_drop_enter)
        drop_target.connect("leave", self._on_drop_leave)
        drop_target.connect("drop", self._on_drop)
        self.video_overlay.add_controller(drop_target)

        self.motion_header_controls = Gtk.EventControllerMotion()
        self.motion_header_controls.connect("motion", self._on_mouse_motion)
        self.revealer_ui.add_controller(self.motion_header_controls)

        self.motion_header = Gtk.EventControllerMotion()
        self.motion_controls = Gtk.EventControllerMotion()
        self.headerbar.add_controller(self.motion_header)
        self.controls_box.add_controller(self.motion_controls)

        self.motion_controls_separator = Gtk.EventControllerMotion()
        self.controls_separator.add_controller(self.motion_controls_separator)

        @self._connect("notify::maximized")
        def on_maximized_change(*args):
            settings.set_boolean("is-maximized", self.is_maximized())

        self.connect("notify::fullscreened", self._set_fs_state)

        buttons = [
            self.primary_menu_btn,
            self.options_menu_btn,
            self.volume_menu_btn,
            self.subtitles_menu_btn,
            self.audio_tracks_menu_btn,
            self.video_tracks_menu_btn,
            self.chapters_menu_btn,
        ]
        for btn in buttons:
            popover = btn.props.popover
            popover.connect("closed", self._hide_ui_timeout)

            if btn == self.primary_menu_btn:

                def on_popv_closed(*args):
                    if is_same_playlist(self.mpv.playlist):
                        self.mpv.write_watch_later_config()

                popover.connect("closed", on_popv_closed)

        # TODO: remove for gnome 51
        # Somehow because the options menu contains other menus popovers inside,
        # when closing it, contains_pointer from header/controls still returns True,
        # even if not hovering; setting Gtk.PropagationLimit.NONE seems to be the only way to fix it
        # also sets Gtk.PropagationLimit.SAME_NATIVE back for the other buttons
        groups = {
            Gtk.PropagationLimit.SAME_NATIVE: [
                self.primary_menu_btn,
                self.volume_menu_btn,
                self.subtitles_menu_btn,
                self.audio_tracks_menu_btn,
                self.video_tracks_menu_btn,
                self.chapters_menu_btn,
            ],
            Gtk.PropagationLimit.NONE: [
                self.options_menu_btn,
            ],
        }
        for limit, buttons in groups.items():
            for btn in buttons:
                btn.connect(
                    "notify::active",
                    lambda *a, lim=limit: (
                        self.motion_header.set_propagation_limit(lim),
                        self.motion_controls.set_propagation_limit(lim),
                    ),
                )

        self._load_catalogs()
        self.connect("notify::maximized", self._on_home_window_maximized_changed)

    def _create_action(self, name, callback):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", callback)
        self.add_action(action)
        self.actions[name] = action

    def _create_action_stateful(self, name, callback, target_type):
        if target_type != "i":
            raise TypeError("_create_action_stateful int only")
        action = Gio.SimpleAction.new_stateful(
            name,
            GLib.VariantType.new(target_type),
            GLib.Variant("i", 0),
        )
        action.connect("activate", callback)
        self.add_action(action)
        self.actions[name] = action

    @Gtk.Template.Callback()
    def _toggle_elapsed_remaining(self, _btn):
        self.show_remaining = not self.show_remaining
        settings.set_boolean("show-remaining", self.show_remaining)
        try:
            pos = float(getattr(self.mpv, "time_pos", 0) or 0)
        except (mpv.ShutdownError, AttributeError, Exception):
            pos = 0.0
        self._update_progress(pos, update_bar=False)
        self._set_time_margin()

    @Gtk.Template.Callback()
    def _on_previous_clicked(self, *args):
        self._navigate_media(-1)

    @Gtk.Template.Callback()
    def _on_next_clicked(self, *args):
        self._navigate_media(+1)

    @Gtk.Template.Callback()
    def _sync_chapter_menu_selected(self, *args):
        if action := self.lookup_action("select-chapter"):
            action.set_state(  # pyright: ignore[reportAttributeAccessIssue]
                GLib.Variant("i", self.mpv.chapter)
            )

    @Gtk.Template.Callback()
    def _on_play_pause_clicked(self, *args):
        self.mpv.pause = not self.mpv.pause

    @Gtk.Template.Callback()
    def _on_shuffle_toggled(self, button):
        active = button.props.active

        cmd = "playlist-shuffle" if active else "playlist-unshuffle"
        self.mpv.command(cmd)

        self.app_mpris._update_shuffle(active)
        self.prev_shuffle = not active

        if isinstance(self.visible_dialog, Playlist):
            idle_add_once(self._splice_playlist)

    @Gtk.Template.Callback()
    def _on_loop_playlist_toggled(self, button):
        self._set_loop_state("playlist", button.props.active)

    def do_close_request(self) -> bool:
        if getattr(self, "_close_cleanup_done", False):
            return False
        if getattr(self, "_close_sync", False):
            # App shutdown (Ctrl+Q): the main loop will not run again, so the
            # cleanup has to happen now.
            self._run_close_cleanup()
            return False
        if not getattr(self, "_close_scheduled", False):
            # Hide first so closing feels instant; the cleanup below waits on
            # mpv, Stremio sync and torrent engines for a few seconds.
            self._close_scheduled = True
            self._destroyed = True
            self.set_visible(False)

            def finish():
                try:
                    self._run_close_cleanup()
                finally:
                    self.close()
                return False

            GLib.timeout_add(30, finish)
        return True

    def _free_render_context(self):
        """Free mpv's render context before the core quits. While it is
        alive mpv cannot shut its video output down, so quitting waited out
        its whole timeout."""
        ctx = getattr(self, "mpv_ctx", None)
        area = getattr(self, "gl_area", None)
        if ctx is None or area is None or not area.get_realized():
            return
        try:
            area.make_current()
            ctx.free()
        except Exception as e:
            logger.debug(f"Freeing the mpv render context failed: {e}")
        self.mpv_ctx = None

    def _run_close_cleanup(self):
        if getattr(self, "_close_cleanup_done", False):
            return
        self._close_cleanup_done = True
        self._destroyed = True
        try:
            from . import settings_sync
            settings_sync.disconnect_window(self)
        except Exception:
            pass

        # Signal all abort events to stop background threads immediately
        for ev_name in (
            "_search_abort_event",
            "_unique_abort_event",
            "_discover_abort_event",
            "_content_abort_event",
            "page_abort_event",
            "stream_abort_event",
            "_live_check_abort_event",
        ):
            ev = getattr(self, ev_name, None)
            if ev:
                ev.set()

        # Shut down active background thread pools cleanly
        for pool_name in ("_search_pool", "_unique_active_pool", "_discover_active_pool"):
            pool = getattr(self, pool_name, None)
            if pool:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                setattr(self, pool_name, None)

        try:
            from .movie_widget import cancel_pending_image_downloads
            cancel_pending_image_downloads()
        except Exception:
            pass

        # 1. Persist in-progress video position to database before closing
        try:
            if getattr(self, "_current_playing_item", None) and hasattr(self, "mpv"):
                curr_pos = float(self.mpv.time_pos or 0.0)
                curr_dur = float(self.mpv.duration or 0.0)
                if curr_pos <= 0:
                    curr_pos = float(self._current_playing_item.get("position") or 0.0)
                if curr_dur <= 0:
                    curr_dur = float(self._current_playing_item.get("duration") or 0.0)
                if curr_pos > 0:
                    prog = min(1.0, max(0.0, curr_pos / curr_dur)) if curr_dur > 0 else float(self._current_playing_item.get("progress") or 0.01)
                    self._current_playing_item["position"] = curr_pos
                    self._current_playing_item["duration"] = curr_dur
                    self._current_playing_item["progress"] = prog
                    import time
                    self._current_playing_item["last_watched"] = int(time.time())
                self._capture_current_track_preferences(self._current_playing_item)
                from . import database
                if curr_pos > 0 and prog < 0.92:
                    database.save_continue_watching(self._current_playing_item)
        except Exception as e:
            logger.debug(f"Error persisting playing item on close: {e}")

        # 2. Sync to Stremio on app closing (with short timeout so closing is fast)
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled() or stremio_sync.is_addon_sync_enabled():
                import threading
                sync_thread = threading.Thread(target=lambda: stremio_sync.sync_library(force=True), daemon=True)
                sync_thread.start()
                sync_thread.join(timeout=2.5)
        except Exception as e:
            logger.debug(f"Stremio sync on close error: {e}")

        try:
            seek_proxy.close_all()
        except Exception:
            pass

        try:
            if getattr(self, "preview_player", None):
                self.preview_player.terminate()
                self.preview_player = None
            self._free_render_context()
            if hasattr(self, "mpv") and self.mpv:
                same_playlist = is_same_playlist(self.mpv.playlist)
                save_pos = settings.get_boolean("save-video-position")
                if same_playlist or save_pos:
                    self.mpv.quit_watch_later()
                else:
                    self.mpv.quit()
                self.mpv.wait_for_shutdown(timeout=3)
        except (mpv.ShutdownError, Exception):
            pass

        if getattr(self, "inhibit_cookie", 0):
            try:
                self.app.uninhibit(self.inhibit_cookie)
            except Exception:
                pass
            self.inhibit_cookie = 0

        try:
            from . import player
            player.cleanup_torrents_and_cache_on_exit()
        except Exception:
            pass

    def _splice_playlist(self):
        self.playlist_debounce_id = 0
        self.has_some_doc_path = False
        new_items = []
        for idx, item in enumerate(cast(list, self.mpv.playlist)):
            new_items.append(PlaylistItemObj(item, idx))

            if (
                self.has_some_doc_path
                or f"/run/user/{os.getuid()}/doc/" not in (item.get("filename") or "")
                or has_host_permission
            ):
                continue
            self.has_some_doc_path = True

        if isinstance(self.visible_dialog, Playlist):
            self.visible_dialog._set_save_btn_playlist()
            self.visible_dialog._set_item_count()

        self.playlist_ls.splice(0, self.playlist_ls.get_n_items(), new_items)
        self.prev_shuffle = self.shuffle_toggle_btn.props.active
        self.playlist_changed = False

    def _show_toast(self, label, timeout=5, force_dismiss=False):
        try:
            duration = max(1, int(timeout or 5))
            toast = Adw.Toast.new(label)
            if hasattr(self, "toast_overlay"):
                self.toast_overlay.dismiss_all()
                toast.set_timeout(duration)
                self.toast_overlay.add_toast(toast)

                # Keep an explicit expiry as well as Adw.Toast's own timeout.
                # This also covers toasts that remain visible while a view or
                # playback transition is in progress.
                def _expire_toast():
                    try:
                        toast.dismiss()
                    except Exception:
                        pass
                    return GLib.SOURCE_REMOVE

                GLib.timeout_add_seconds(duration, _expire_toast)
        except Exception as e:
            logger.error(f"Error showing toast: {e}")

    def _setup_observers(self):
        @self.mpv.event_callback("start-file")
        def on_start_file(_event):
            playback_trace("mpv start-file")
            sync_debug.log(f"mpv start-file path={str(self.mpv.path)[:120]}")
            idle_add_once(self.spinner.set_visible, True)
            self.loaded_path = str(self.mpv.path)
            self._mpv_file_loaded = False
            self._hls_clock_checked = False
            self._file_load_seq = int(getattr(self, "_file_load_seq", 0) or 0) + 1
            self._subtitles_configured_for_file = False
            self._stream_media_started = True
            # First time-pos of this file: a resume reports the start offset
            # before any frame is decoded (see on_time_change).
            self._time_pos_baseline = None
            idle_add_once(self._reset_stall_monitor)

        @self.mpv.event_callback("playback-restart")
        def on_playback_restart(_event):
            playback_trace("mpv playback-restart")
            sync_debug.milestone("video frame (playback-restart)", f"time-pos={self.mpv.time_pos}")
            def update():
                self.hide_player_loading()
                self.spinner.set_visible(False)
                if hasattr(self, "gl_area"):
                    self.gl_area.queue_render()
            idle_add_once(update)

        @self.mpv.event_callback("video-reconfig")
        def on_video_reconfig(_event):
            playback_trace("mpv video-reconfig")
            sync_debug.run_async(sync_debug.describe_video, self.mpv, "video-reconfig")
            idle_add_once(self._fit_window_to_video)

        @self.mpv.event_callback("file-loaded")
        def on_files_loaded(_event):
            playback_trace("mpv file-loaded")
            sync_debug.log("mpv file-loaded")
            load_seq = int(getattr(self, "_file_load_seq", 0) or 0)
            def update():
                try:
                    if int(getattr(self, "_file_load_seq", 0) or 0) != load_seq:
                        return
                    self._mpv_file_loaded = True
                    self._hls_loading_target = None
                    self._next_episode_transition_in_progress = False
                    self._update_playlist_nav_sensitivity()
                    if getattr(self, "is_loading_stream", False) and getattr(self, "stream_queue", None):
                        # The file opened, but a slow host can take a minute
                        # to deliver the first frame (more at a resume
                        # offset). Keep the loading screen and give the first
                        # frame its own timeout, so a stream that cannot keep
                        # up fails over instead of sitting on a frozen frame.
                        # playback-restart hides it once a frame is shown.
                        self.update_player_loading(_("Buffering..."))
                        self._start_stream_loading_watchdog(getattr(self, "stream_request_id", 0))
                    else:
                        self.hide_player_loading()
                    self._start_skip_segment_lookup()
                    self.spinner.set_visible(False)
                    self._fit_window_to_video()
                    if hasattr(self, "gl_area"):
                        self.gl_area.queue_render()
                    if hasattr(self, 'details_box') and self.details_box.get_first_child():
                        page = self.details_box.get_first_child()
                        if hasattr(page, 'reset_trailer_btn_ui'):
                            page.reset_trailer_btn_ui()
                    self.is_local_path = is_local_path(self.mpv.path)
                    self.start_page.set_sensitive(True)
                    self._hide_ui_timeout()

                    if getattr(self, "_seek_after_loaded", None):
                        try:
                            target_seek = float(self._seek_after_loaded)
                            cur_pos = float(self.mpv.time_pos or 0.0)
                            if abs(cur_pos - target_seek) > 3.0:
                                self.mpv.seek(target_seek, reference="absolute+keyframes")
                        except Exception as e:
                            logger.debug(f"Seek on file-loaded failed: {e}")
                        self._seek_after_loaded = None
                    
                    if hasattr(self, "_apply_pending_local_subtitle"):
                        self._apply_pending_local_subtitle()

                    if hasattr(self, "_check_and_configure_subtitles"):
                        self._check_and_configure_subtitles()

                    if hasattr(self, "_restore_audio_and_subtitle_preferences"):
                        self._restore_audio_and_subtitle_preferences()


                    if hasattr(self, "_try_add_pending_subtitles"):
                        self._try_add_pending_subtitles()

                    self._restore_carried_subtitles()

                    if hasattr(self, "_sync_mpv_sub_delay"):
                        self._sync_mpv_sub_delay()

                    sync_debug.run_async(sync_debug.describe_video, self.mpv, "file-loaded")
                    sync_debug.run_async(sync_debug.describe_subtitle_tracks, self.mpv,
                                         getattr(self, "_subtitle_meta", None), "file-loaded")
                    sync_debug.start_sampler(self.mpv, "after file-loaded", 40)
                    # A stream named right can still hold another film.
                    if hasattr(self, "_check_wrong_file"):
                        self._check_wrong_file()

                    if settings.get_boolean("thumbnail-preview"):
                        self.thumb_preview.props.visible = True
                        self.setup_preview_player()
                    else:
                        self.thumb_preview.props.visible = False
                        if self.preview_player:
                            self.preview_player.terminate()
                            self.preview_player = None

                    self.app_mpris._update_metadata()
                except mpv.ShutdownError:
                    pass

            idle_add_once(update)
            timeout_add_seconds_once(5, setattr, self, "error_count", 0)

        @self.mpv.event_callback("end-file")
        def on_end_file(event):
            playback_trace("mpv end-file")
            try:
                info = event.as_dict()
                reason = info.get("reason")
                raw_error = info.get("file_error", b"")
                error = raw_error.decode("utf-8", errors="ignore") if isinstance(raw_error, bytes) else str(raw_error or "")

                # A previous stream can emit an end-file event as the next one
                # starts loading. Ignore replacement events that occur before
                # the new media has started, but process real open/read errors
                # so dead/expired streams can trigger failover.
                if getattr(self, "is_loading_stream", False):
                    if reason != b"error":
                        return
                    if not getattr(self, "_stream_media_started", False):
                        if "no audio or video data played" in error.lower() or "aborted" in error.lower():
                            logger.debug(f"Ignoring previous stream displacement: {error}")
                            return

                curr_pos = self.mpv.playlist_pos

                if reason == b"error":
                    is_yt = bool(
                        (self.loaded_path and isinstance(self.loaded_path, str) and ("youtube.com" in self.loaded_path.lower() or "youtu.be" in self.loaded_path.lower() or "googlevideo.com" in self.loaded_path.lower()))
                        or (isinstance(getattr(self, "_current_playing_item", None), dict) and any(
                            k in str(self._current_playing_item.get("stream_url", "")).lower() for k in ["youtube.com", "youtu.be", "googlevideo.com"]
                        ))
                    )
                    # A YouTube plugin's full movie/episode is not a trailer:
                    # on failure it moves on to the next stream in the queue.
                    is_trailer = (is_yt and self._is_playing_trailer()) or bool(getattr(self, "_current_playing_item", {}).get("is_trailer"))

                    # Whether the direct URL ever loaded: _stream_media_started
                    # is already True here (start-file sets it). mpv opens an
                    # HLS master served as text/plain (vaplayer /plp/ links) as
                    # a plain playlist and fails each host-less entry; those
                    # errors must wait for the proxy, not skip queue streams.
                    if (
                        not is_trailer
                        and getattr(self, "_hls_prep_url", None)
                        and not getattr(self, "_mpv_file_loaded", False)
                    ):
                        logger.warning(f"[HLS] Direct fast-start failed while proxy probe is active ({error}); awaiting HLS proxy")
                        self._last_stream_error = str(error)
                        self._hls_fast_start_error = True
                        return

                    idle_add_once(self.spinner.set_visible, False)
                    idle_add_once(self.start_page.set_sensitive, True)

                    has_stream_queue = bool(getattr(self, "stream_queue", None))

                    # Avoid stopping playback on last file/folder error. Not
                    # for a stream queue: its one-item playlist would reload
                    # the same dead URL, fail again within a millisecond, and
                    # spin forever (and the failover below moves on anyway).
                    playlist_count = cast(int, self.mpv.playlist_count)
                    if not has_stream_queue and curr_pos == playlist_count - 1:
                        self.mpv.playlist_pos = 0

                    # One failover per loaded file: repeated end-file events
                    # for the same load must not skip several streams at once.
                    load_seq = int(getattr(self, "_file_load_seq", 0) or 0)
                    if has_stream_queue and getattr(self, "_failover_load_seq", None) == load_seq:
                        return
                    if has_stream_queue:
                        self._failover_load_seq = load_seq

                    self.error_count += 1
                    self._last_stream_error = str(error)

                    if is_yt and not getattr(self, "_youtube_safe_mode_active", False):
                        logger.warning(f"[YouTube] Direct MPV playback failed ({error}), falling back to safe mode")
                        def _trigger_safe_mode():
                            if not self._try_youtube_safe_mode():
                                self._handle_youtube_failure(is_trailer)
                        idle_add_once(_trigger_safe_mode)
                        return

                    if is_trailer:
                        idle_add_once(self._handle_youtube_failure, True)
                    elif getattr(self, "stream_queue", None) and len(self.stream_queue) > 0:
                        idle_add_once(self._try_next_stream_in_queue)
                    else:
                        idle_add_once(self._show_toast, _("File Error") + f": {error}")
                        if self.error_count == 20:
                            self.mpv.stop()
                            self.shuffle_toggle_btn.set_active(False)
                            self.error_count = 0
                elif reason == b"eof":
                    idle_add_once(self.spinner.set_visible, False)
                    idle_add_once(self.start_page.set_sensitive, True)
                    if not self.mpv.keep_open and self.mpv.idle_active and not self.startup:
                        idle_add_once(self._handle_eof)
                else:
                    idle_add_once(self.spinner.set_visible, False)
                    idle_add_once(self.start_page.set_sensitive, True)
            except mpv.ShutdownError:
                pass

        @self.mpv.property_observer("path")
        def on_path_change(_name, has_file):
            if has_file:
                idle_add_once(self.play_pause_btn.set_sensitive, has_file)

        @self.mpv.property_observer("playlist-count")
        def on_playlist_count_change(_name, _count):
            self.playlist_changed = True
            if isinstance(self.visible_dialog, Playlist):
                if self.playlist_debounce_id > 0:
                    GLib.source_remove(self.playlist_debounce_id)
                    self.playlist_debounce_id = 0
                self.playlist_debounce_id = timeout_add_once(75, self._splice_playlist)
            idle_add_once(self._update_playlist_nav_sensitivity)

        @self.mpv.property_observer("playlist-pos")
        def on_playlist_pos_changed(_name, pos):
            def update_playing_item():
                try:
                    prev_p = self.playlist_prev_pos
                    # pos is -1 while idle: get_item(-1) yields None, and an
                    # exception there used to skip marking the new item as
                    # playing for the whole first track.
                    if prev_p != pos:
                        prev_obj = cast(PlaylistItemObj, self.playlist_ls.get_item(prev_p))
                        if prev_obj is not None:
                            prev_obj.playing = False
                    curr_obj = cast(PlaylistItemObj, self.playlist_ls.get_item(pos))
                    if curr_obj is not None:
                        curr_obj.playing = True
                except (AttributeError, OverflowError):
                    pass
                finally:
                    self.playlist_prev_pos = pos

            idle_add_once(update_playing_item)

        @self.mpv.property_observer("loop-playlist")
        def on_loop_playlist_change(_name, value):
            def update():
                self.loop_playlist_btn.set_active(value == "inf")
                self._update_playlist_nav_sensitivity()
                self.app_mpris._update_loop()

            idle_add_once(update)

        @self.mpv.property_observer("loop-file")
        def on_loop_file_change(_name, value):
            def update():
                self.app_mpris._update_loop()

            idle_add_once(update)

        @self.mpv.property_observer("fullscreen")
        def on_fs_change(_name, value):
            def update():
                icon = (
                    "popcornbox-view-restore-symbolic"
                    if value
                    else "popcornbox-view-fullscreen-symbolic"
                )
                text = _("Exit Fullscreen") if value else _("Fullscreen")
                self.fullscreen_btn.set_tooltip_text(text)
                self.fullscreen_btn.set_icon_name(icon)
                self._sync_fullscreen(value)

            idle_add_once(update)
            self._hide_ui_timeout()

        @self.mpv.property_observer("time-pos")
        def on_time_change(_name, value):
            if value is not None and getattr(self, "_mpv_file_loaded", False) and not getattr(self, "_hls_clock_checked", False):
                self._hls_clock_checked = True
                if getattr(self, "_is_hls_proxy_active", False):
                    offset = float(getattr(self, "_hls_time_offset", 0.0) or 0.0)
                    if offset > 10.0 and float(value) >= offset - 4.0:
                        idle_add_once(self._reconcile_non_rebased_hls_clock, float(value))
            if value and float(value) > 0.05:
                if getattr(self, "is_loading_stream", False):
                    # A resume reports its start offset before any frame is
                    # decoded; only movement away from it means playback.
                    baseline = getattr(self, "_time_pos_baseline", None)
                    if baseline is None:
                        self._time_pos_baseline = float(value)
                    elif abs(float(value) - baseline) > 0.05:
                        idle_add_once(self.hide_player_loading)
            idle_add_once(self._update_progress, float(value or 0))

        @self.mpv.property_observer("demuxer-cache-time")
        def on_cache_time_change(_name, value):
            idle_add_once(self._update_buffered, value)

        @self.mpv.property_observer("seeking")
        def on_seeking_change(_name, _is_seeking):
            if _is_seeking:
                # A refill right after a seek is expected; the stall monitor
                # does not count it against the stream (window_playback).
                self._last_seek_at = time.monotonic()
            idle_add_once(self.app_mpris._emit_seeked)

        @self.mpv.property_observer("duration")
        def on_duration_change(_name, value):
            idle_add_once(self._update_duration, float(value or 0))

        @self.mpv.property_observer("paused-for-cache")
        def on_paused_for_cache(_name, paused):
            idle_add_once(self._on_cache_stall_change, bool(paused))
            def update():
                if paused:
                    if hasattr(self, "player_loading_box"):
                        self.player_loading_box.set_visible(True)
                    if hasattr(self, "spinner"):
                        self.spinner.set_visible(True)
                    if hasattr(self, "player_buffering_label"):
                        self.player_buffering_label.set_text(_("Buffering..."))
                else:
                    if not getattr(self, "is_loading_stream", False):
                        self.hide_player_loading()
            idle_add_once(update)

        @self.mpv.property_observer("mute")
        def on_mute_change(_name, muted):
            def update_mute():
                self.mute_toggle_btn.handler_block(self.mute_handler_id)
                self.mute_toggle_btn.set_active(muted)
                self.mute_toggle_btn.handler_unblock(self.mute_handler_id)
                self._update_volume_icon()
                show_icon = None

                try:
                    show_icon = self.mpv._get_property("user-data/show-icon")
                except AttributeError:
                    pass

                if show_icon == "yes":
                    self.icon_indicator.props.icon_name = (
                        self.volume_menu_btn.props.icon_name
                    )
                    self._show_icon_indicator()
                    self.mpv._set_property("user-data/show-icon", None)

            idle_add_once(update_mute)

        @self.mpv.property_observer("volume")
        def on_volume_change(_name, value):
            def update_icon_and_vol_adj():
                vol = int(value)
                # block the signal to not trigger value-changed
                self.volume_scale.handler_block(self.volume_handler_id)
                self.volume_scale_adj.set_value(vol)
                self.volume_scale.handler_unblock(self.volume_handler_id)

                if vol > 0 and self.mpv.mute:
                    self.mpv.mute = False

                if self.volume_menu_btn.props.active:
                    self.mpv.show_text(_("Volume") + f": {vol}%")

                self._update_volume_icon()
                settings.set_int("volume", vol)
                self.app_mpris._update_volume(vol)

            idle_add_once(update_icon_and_vol_adj)

        track_map = {
            "sid": "select-subtitle",
            "aid": "select-audio",
            "vid": "select-video",
        }

        def on_track_change(name, value):
            def set_track():
                action_name = track_map.get(name) or ""
                if isinstance(value, bool):
                    val = 0
                elif isinstance(value, int):
                    val = value
                else:
                    track_type = {"sid": "sub", "aid": "audio", "vid": "video"}.get(name)
                    tracks = getattr(self.mpv, "track_list", []) or []
                    sel = next((t for t in tracks if t.get("type") == track_type and t.get("selected")), None)
                    val = int(sel.get("id", 0)) if sel else 0
                if name == "aid" and getattr(self, "_audio_graph", None):
                    # With the audio graph active mpv reports aid=no; the
                    # graph holds the real selection.
                    val = self._current_audio_track_id()
                if action := self.lookup_action(action_name):
                    action.set_state(  # pyright: ignore[reportAttributeAccessIssue]
                        GLib.Variant("i", val)
                    )
                if name == "sid":
                    tracks_dbg = getattr(self.mpv, "track_list", []) or []
                    sel_dbg = next((t for t in tracks_dbg if t.get("type") == "sub" and int(t.get("id", 0)) == val), None)
                    kind = "off" if not sel_dbg else ("EXTERNAL" if sel_dbg.get("external") else "INBUILT")
                    sync_debug.log(f"subtitle selection -> sid={val} {kind} lang={(sel_dbg or {}).get('lang')} "
                                   f"title={(sel_dbg or {}).get('title')!r} by_user={getattr(self, '_user_selected_subtitle', False)}")
                    if val > 0 and getattr(self, "_mpv_file_loaded", False):
                        sync_debug.start_sampler(self.mpv, f"subtitle switched to sid={val}", 20)
                if name == "sid" and val > 0:
                    tracks = getattr(self.mpv, "track_list", []) or []
                    selected = next((track for track in tracks if track.get("type") == "sub" and int(track.get("id", 0)) == val), None)
                    if selected:
                        external_path = selected.get("external-filename") or selected.get("external_filename")
                        if (selected.get("external") or external_path) and getattr(self, "_user_selected_subtitle", False) is True:
                            self._remember_external_subtitle(
                                external_path,
                                lang=selected.get("lang"),
                                title=selected.get("title"),
                                copy_to_managed=True,
                            )

            idle_add_once(set_track)

        for prop in track_map.keys():
            self.mpv.property_observer(prop)(on_track_change)

        @self.mpv.property_observer("sub-delay")
        def on_sub_delay_change(_name, value):
            sync_debug.log(f"sub-delay -> {value}")

        @self.mpv.property_observer("track-list")
        def on_track_list_change(_name, track_list):
            sub_sig = tuple((t.get("id"), t.get("external-filename")) for t in (track_list or []) if t.get("type") == "sub")
            if sub_sig != getattr(self, "_sync_debug_sub_sig", None):
                self._sync_debug_sub_sig = sub_sig
                if track_list:
                    sync_debug.run_async(sync_debug.describe_subtitle_tracks, self.mpv,
                                         getattr(self, "_subtitle_meta", None), "subtitle tracks changed")
            idle_add_once(self._update_track_menus, track_list)
            if getattr(self, "_subtitles_configured_for_file", False) is not True and getattr(self, "_user_selected_subtitle", False) is not True:
                idle_add_once(self._on_track_list_for_subtitles, track_list)
            if getattr(self, "_tracks_restored_for_file", False) is not True and getattr(self, "_user_selected_audio", False) is not True:
                idle_add_once(self._restore_audio_and_subtitle_preferences, track_list)

        @self.mpv.property_observer("playlist-pos")
        def on_pl_pos_change(_name, _value):
            idle_add_once(self._update_playlist_nav_sensitivity)

        @self.mpv.property_observer("chapter-list")
        def on_chapter_list_change(_name, chapters):
            self.chapters = sorted(chapters, key=lambda c: c.get("time", 0))
            idle_add_once(self._update_chapter_marks_and_menu, self.chapters)

        @self.mpv.property_observer("chapter")
        def on_chapter_change(_name, chapter_idx):
            if chapter_idx is not None and self.chapters_menu_btn.get_active():
                idle_add_once(self._sync_chapter_menu_selected)

        @self.mpv.property_observer("pause")
        def on_pause_change(_name, paused):
            if self.mpv.eof_reached:  # allow to replay at eof, requires keep-open
                self.mpv.seek(0, reference="absolute")

            idle_add_once(self._sync_inhibit)
            idle_add_once(self._update_play_pause_icon, paused)
            idle_add_once(self._on_user_pause_change, bool(paused))

        @self.mpv.property_observer("idle-active")
        def on_idle_change(_name, is_idle):
            def update_state():
                self.actions["open-sub-menu"].set_enabled(not is_idle)
                self.actions["open-audio-menu"].set_enabled(not is_idle)

                self.title_widget.set_visible(not is_idle)
                self.start_page.set_visible(is_idle and not getattr(self, "is_loading_stream", False))
                self.controls_box.set_visible(not is_idle)
                self.gl_area.set_visible(not is_idle or getattr(self, "is_loading_stream", False))

                if is_idle:
                    self.error_count = 0
                    self.revealer_ui.set_reveal_child(True)
                    self.set_title(_("PopcornBox"))
                    self.hide_icon_indicator = True
                    if isinstance(self.visible_dialog, Playlist):
                        self.visible_dialog.close()

                self._sync_inhibit()

            self.startup = False

            idle_add_once(update_state)

        @self.mpv.property_observer("media-title")
        def on_title_change(_name, title):
            def set():
                try:
                    if title == self.mpv.filename:
                        title_no_ext = os.path.splitext(title)[0]
                        self.set_title(title_no_ext)
                        self.title_widget.set_title(title_no_ext)
                    else:
                        self.set_title(title)
                        self.title_widget.set_title(title)
                        pos = abs(cast(int, self.mpv.playlist_pos))
                        if obj := cast(PlaylistItemObj, self.playlist_ls.get_item(pos)):
                            obj.notify("playing")

                    self.hide_icon_indicator = False
                    self.app_mpris._update_props()
                except mpv.ShutdownError:
                    pass

            if title:
                idle_add_once(set)

        @self.mpv.property_observer("sub-scale")
        def on_sub_scale_change(_name, value):
            if self.visible_dialog is None:
                idle_add_once(settings.set_double, "subtitle-scale", value)

        @self.mpv.property_observer("sub-visibility")
        @self.mpv.property_observer("sid")
        def on_sub_vis_change(name, value):
            def set_icon():
                try:
                    sub_on_icon = "popcornbox-subtitles-symbolic"
                    sub_off_icon = "popcornbox-subtitles-off-symbolic"

                    sub_on = (value == "auto" or value) and self.mpv.sid
                    self.subtitles_menu_btn.props.icon_name = (
                        sub_on_icon if sub_on else sub_off_icon
                    )

                    if name != "sub-visibility":
                        return

                    show_icon = None

                    try:
                        show_icon = self.mpv._get_property("user-data/show-icon")
                    except AttributeError:
                        pass

                    if show_icon == "yes":
                        icon = sub_on_icon if sub_on else sub_off_icon
                        self.icon_indicator.props.icon_name = icon
                        self._show_icon_indicator()
                        self.mpv._set_property("user-data/show-icon", None)
                except mpv.ShutdownError:
                    pass

            idle_add_once(set_icon)

        @self.mpv.property_observer("aid")
        def on_aid_change(_name, value):
            def set_icon():
                graph = getattr(self, "_audio_graph", None)
                audio_on = (not graph.get("muted")) if graph else (value == "auto" or value)
                self.audio_tracks_menu_btn.props.icon_name = (
                    "popcornbox-audio-symbolic" if audio_on else "popcornbox-audio-off-symbolic"
                )

            idle_add_once(set_icon)

        @self.mpv.message_handler("popcornbox-sub-delay")
        def on_sub_delay_step(delta="0"):
            idle_add_once(self._on_sub_delay_step, delta)

        @self.mpv.message_handler("popcornbox-sub-step")
        def on_sub_step(step="0"):
            idle_add_once(self._on_sub_step, step)

        @self.mpv.property_observer("vid")
        def on_vid_change(_name, value):
            idle_add_once(self.audio_only_icon.set_visible, not bool(value))
            if not value:
                # clear the last frame, which sometimes can still be present
                idle_add_once(self.gl_area.queue_render)

        @self.mpv.property_observer("video-zoom")
        def on_zoom_change(_name, value):
            if round(value, 2) == 0.00:
                self.mpv["video-align-x"] = 0
                self.mpv["video-align-y"] = 0

        @self.mpv.property_observer("vo")
        def on_vo_change(_name, vo_list):
            try:
                if vo_list[0].get("name") != "libmpv":
                    self.mpv["vo"] = "libmpv"
            except mpv.ShutdownError:
                pass

        @self.mpv.event_callback("shutdown")
        def on_quit(_event):
            idle_add_once(self.close)

    def _connect(self, signal_name):
        return lambda func: self.connect(signal_name, func)

    @Gtk.Template.Callback()
    def _on_next_ep_play_clicked(self, *args):
        self.next_ep_dismissed = True
        self._set_next_episode_banner_visible(False)
        self._try_play_next_episode(force=True)

    @Gtk.Template.Callback()
    def _on_next_ep_dismiss_clicked(self, *args):
        self.next_ep_dismissed = True
        self._set_next_episode_banner_visible(False)

    @Gtk.Template.Callback()
    def _on_skip_segment_close_clicked(self, *args):
        """Hide the skip button for this segment without skipping it."""
        seg = getattr(self, "_skip_active", None)
        if seg:
            from . import skip_segments
            self._skip_closed.add((skip_segments.segment_category(seg["type"]), seg["start"]))
        self._skip_active = None
        self._set_skip_segment_visible(False)

    @Gtk.Template.Callback()
    def _on_skip_segment_clicked(self, *args):
        seg = getattr(self, "_skip_active", None)
        if not seg:
            return
        from . import skip_segments
        category = skip_segments.segment_category(seg["type"])
        self._skip_dismissed.add((category, seg["start"]))
        self._skip_active = None
        self._set_skip_segment_visible(False)

        if category == "ending" and self._has_next_episode():
            self._on_next_ep_play_clicked()
            return

        duration = float(getattr(self.mpv, "duration", 0) or 0)
        if getattr(self, "_is_hls_proxy_active", False):
            duration = float(getattr(self, "_hls_total_duration", None) or duration)
        target = seg["end"] if seg["end"] is not None else duration
        if duration > 0:
            # Land just short of the end so mpv's keep-open does not stall on EOF.
            target = min(target, max(0.0, duration - 1.0))
        logger.info(f"[Skip] Skipping {seg['type']} to {target:.1f}s ({seg['provider']})")
        if getattr(self, "_is_hls_proxy_active", False):
            self._seek_hls_proxy(target)
        else:
            try:
                self.mpv.command_async("seek", target, "absolute")
            except Exception as e:
                logger.debug(f"[Skip] Seek failed: {e}")

    # How long before the end of an episode the next episode's streams are
    # refreshed, and the minimum delay between two pre-fetches of the same
    # episode so provider hits stay bounded while a long episode plays.
    _NEXT_EPISODE_PREFETCH_LEAD_SECONDS = 120.0
    _NEXT_EPISODE_PREFETCH_MIN_INTERVAL = 240.0


CineWindow = PopcornBoxWindow
