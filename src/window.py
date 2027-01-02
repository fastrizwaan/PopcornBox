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
import gi
import mpv
if not hasattr(mpv, "ShutdownError") or not (isinstance(getattr(mpv, "ShutdownError", None), type) and issubclass(mpv.ShutdownError, BaseException)):
    class _MockShutdownError(Exception): pass
    mpv.ShutdownError = _MockShutdownError
from typing import cast
from gettext import gettext as _

from .utils import (
    logger,
    debug_log,
    get_mouse_bindings,
    parse_nonrepeat_bindings,
    audio_outputs_without_pipewire,
    idle_add_once,
    timeout_add_once,
    has_host_permission,
    MBTN_MAP,
    SCREENSHOT_DIR,
    CONFIG_DIR,
    INPUT_CONF,
    WATCH_HISTORY_JSONL,
)

from . import drag_move, grid_shapes, queued_media
from .history import HistoryDialog
from .options import OptionsMenuButton
from .playlist import Playlist, PlaylistItemObj
from .preferences import settings, sync_mpv_with_settings
from .shortcuts import INTERNAL_BINDINGS, populate_shortcuts_dialog_mpv
from .mpris import MPRIS
import threading

gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib, Gtk, GObject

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
from .window_player_dialogs import PlayerDialogsMixin
from .window_seek_preview import SeekPreviewMixin
from .window_clip import ClipMixin
from .window_track_save import TrackSaveMixin
from .window_record import RecordMixin
from .window_tracks import TracksMixin
from .window_player_input import PlayerInputMixin
from .window_catalogs import CatalogLoadingMixin
from .window_discover_filters import DiscoverFiltersMixin
from .window_library_filters import LibraryFiltersMixin
from .window_discover_search import DiscoverResultsSearchMixin
from .window_discover_dropdowns import DiscoverDropdownsMixin
from .window_unique import UniqueViewMixin
from .window_unique_batches import UniqueBatchesMixin
from .window_grid_resume import GridResumeMixin
from .window_content import ContentGridMixin
from .window_discover import DiscoverFeedMixin
from .window_card_layout import CardLayoutMixin
from .window_discover_batches import DiscoverBatchesMixin
from .window_discover_rows import DiscoverRowFillMixin
from .window_discover_catalogs import DiscoverCatalogListMixin
from .window_continue_watching import ContinueWatchingMixin
from .window_discover_loading import DiscoverLoadingMixin
from .window_home_hero import HomeHeroMixin
from .home_source import HomeSourceMixin
from .window_menus import CategoryMenusMixin
from .window_playback import PlaybackMixin
from .window_play_queue import PlayQueueMixin
from .window_player_close import PlayerCloseMixin
from .window_player_loading import PlayerLoadingMixin
from .window_failover import StreamFailoverMixin
from .window_subtitles import SubtitlesMixin
from .window_subtitle_sync import SubtitleSyncMixin
from .window_next_episode import NextEpisodeMixin
from .window_addons import AddonsMixin
from .window_plugins import PluginsMixin
from .window_cloudstream import CloudStreamMixin
from .window_navigation import NavigationMixin
from .window_search import SearchMixin
from .window_header import HeaderMixin
from .window_close import CloseCleanupMixin
from .window_observers import MpvObserversMixin
from .youtube_resolve import YTDL_FORMAT


@Gtk.Template(resource_path='/io/github/fastrizwaan/PopcornBox/window.ui')
class PopcornBoxWindow(PlayerUiMixin, PlayerDialogsMixin, SeekPreviewMixin, ClipMixin, TrackSaveMixin, RecordMixin, TracksMixin, PlayerInputMixin, CatalogLoadingMixin, DiscoverFiltersMixin, LibraryFiltersMixin, DiscoverResultsSearchMixin, DiscoverDropdownsMixin, UniqueViewMixin, UniqueBatchesMixin, GridResumeMixin, ContentGridMixin, DiscoverFeedMixin, CardLayoutMixin, DiscoverBatchesMixin, DiscoverRowFillMixin, DiscoverCatalogListMixin, ContinueWatchingMixin, DiscoverLoadingMixin, HomeHeroMixin, HomeSourceMixin, CategoryMenusMixin, PlaybackMixin, PlayQueueMixin, PlayerCloseMixin, PlayerLoadingMixin, StreamFailoverMixin, SubtitlesMixin, SubtitleSyncMixin, NextEpisodeMixin, AddonsMixin, PluginsMixin, CloudStreamMixin, NavigationMixin, SearchMixin, HeaderMixin, CloseCleanupMixin, MpvObserversMixin, Adw.ApplicationWindow):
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
    library_unique_check: Gtk.ToggleButton = Gtk.Template.Child()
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




    plugins_sub_stack: Adw.ViewStack = Gtk.Template.Child()
    plugins_switcher_title: Adw.ViewSwitcher = Gtk.Template.Child()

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

    def __init__(self, **kwargs):
        debug_log("PopcornBoxWindow.__init__ BEGIN")
        super().__init__(**kwargs)
        debug_log("PopcornBoxWindow.__init__ super().__init__ DONE (GTK template bound)")
        self.library_sort_dropdown = None
        self.library_genre_dropdown = None
        self.app: Adw.Application = cast(Adw.Application, kwargs.get("application"))
        self.app_mpris: MPRIS = self.app.mpris  # type: ignore

        Gtk.WindowGroup().add_window(self)

        if hasattr(self, "main_stack") and self.main_stack:
            self.main_stack.set_hhomogeneous(False)
            self.main_stack.set_vhomogeneous(False)
        if hasattr(self, "library_stack") and self.library_stack:
            self.library_stack.set_hhomogeneous(False)
            self.library_stack.set_vhomogeneous(False)

        grid_shapes.set_shape(self.unique_flowbox)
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
        from . import stream_tiers
        stream_tiers.set_player_opening(self._is_opening_with_others_left)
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
            log_handler=self._on_mpv_log,
            loglevel="warn",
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
            ytdl_format=YTDL_FORMAT,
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
        if not self.mpv["ao"] and (outputs := audio_outputs_without_pipewire()):
            self.mpv["ao"] = outputs  # unless mpv.conf names one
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

    def _setup_actions(self):
        self._create_action("clear-and-add", self._on_clear_and_add)
        self._create_action_stateful("select-subtitle", self._on_subtitle_selected, "i")
        self._create_action_stateful("select-audio", self._on_audio_selected, "i")
        self._create_action_stateful("select-left-out-audio", self._on_left_out_audio_selected, "i")
        self._create_action_stateful("select-video", self._on_video_selected, "i")
        self._create_action_stateful("select-chapter", self._on_chapter_selected, "i")
        self._create_action("add-sub-tracks", self._on_add_sub_dialog)
        self._create_action("search-subtitles", self._on_search_subtitles_dialog)
        self._create_action("add-audio-tracks", self._on_add_audio_dialog)
        self._create_action("save-subtitle", self._on_save_subtitle)
        self._create_action("save-audio", self._on_save_audio)
        from . import stereo_effects, volume_normalization
        normalize = Gio.SimpleAction.new_stateful(
            "volume-normalization", GLib.VariantType.new("s"),
            GLib.Variant("s", volume_normalization.get_level()))
        # settings_sync applies the setting to mpv and the action's state.
        normalize.connect("activate", lambda _a, level: volume_normalization.set_level(level.get_string()))
        self.add_action(normalize)
        self.actions["volume-normalization"] = normalize
        effect = Gio.SimpleAction.new_stateful(
            "stereo-effect", GLib.VariantType.new("s"), GLib.Variant("s", stereo_effects.get_effect()))
        effect.connect("activate", lambda _a, name: stereo_effects.set_effect(name.get_string()))
        self.add_action(effect)
        self.actions["stereo-effect"] = effect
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
        self._create_action("search-addons", self._on_search_addons)
        self._create_action("open-search", self._open_search)
        self._create_action("close-search", self._close_search)
        self._create_action("open-continue-watching", lambda *a: self._open_local_page("continue_watching"))
        self._create_action("open-favorites", lambda *a: self._open_local_page("favorites"))
        self._create_action("open-downloads", lambda *a: self._open_local_page("downloads"))
        self._create_action("open-watched", lambda *a: self._open_local_page("watched"))
        self._create_action("open-player", self._show_player_page)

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

        self._create_action("quit", lambda *a: self.close())
        self.app.set_accels_for_action("win.quit", ["q", "<primary>w"])

        self._create_action("custom-shortcuts", self._present_shortcuts)
        self.app.set_accels_for_action("win.custom-shortcuts", ["<primary>question"])
        self.app.set_accels_for_action("app.shortcuts", [])
        self.app.set_accels_for_action("win.go-back", ["<Alt>Left", "Back"])

        # Ctrl+F: search. Ctrl+K: Kids mode on or off. Ctrl+L: each "Only"
        # mode, then everything. In the player they keep their mpv meaning.
        self._create_action("find", self._on_find_shortcut)
        self._create_action("toggle-kids-mode", self._on_toggle_kids_mode_shortcut)
        self._create_action("next-rating-filter", self._on_next_rating_filter_shortcut)
        self.app.set_accels_for_action("win.find", ["<primary>f"])
        self.app.set_accels_for_action("win.toggle-kids-mode", ["<primary>k"])
        self.app.set_accels_for_action("win.next-rating-filter", ["<primary>l"])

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
        if self.main_stack.get_visible_child_name() == "person":
            page = self.person_box.get_first_child()
            if page is not None and page.filmo_section.get_visible():
                page.search_entry.grab_focus()
                return
        button = getattr(self, "search_btn", None)
        entry = getattr(self, "discover_search_entry", None)
        if button is not None and button.get_active() and entry is not None:
            entry.grab_focus()
            entry.select_region(0, -1)
            return
        self._open_search()

    def _pass_key_to_player(self, key):
        """Give ``key`` to mpv while the player is shown. True when it is."""
        if not self._on_player_page():
            return False
        try:
            self.mpv.command_async("keypress", key)
        except Exception:
            pass
        return True

    def _on_toggle_kids_mode_shortcut(self, *args):
        """Ctrl+K: Kids mode on or off, like its switch in Preferences."""
        if self._pass_key_to_player("Ctrl+k"):
            return
        on = not settings.get_boolean("kids-safe-mode")
        settings.set_boolean("kids-safe-mode", on)
        self._show_toast(_("Kids mode on") if on else _("Kids mode off"), timeout=3, force_dismiss=True)

    def _on_next_rating_filter_shortcut(self, *args):
        """Ctrl+L steps through R-Rated Only, R-Rated & 18+ Only, 18+ Only and
        everything shown. Not in Kids mode: one key press must not show a
        child adult titles. Each switch turns the others off (settings_sync)."""
        if self._pass_key_to_player("Ctrl+l"):
            return
        if settings.get_boolean("kids-safe-mode"):
            self._show_toast(_("Kids mode is on"), timeout=3, force_dismiss=True)
            return
        steps = (("adults-only-r", _("R-rated only")), ("adults-only-content", _("R-rated and 18+ only")),
                 ("adults-only-18", _("18+ only")))
        current = next((n for n, (key, _text) in enumerate(steps) if settings.get_boolean(key)), -1)
        if current + 1 < len(steps):
            key, text = steps[current + 1]
            settings.set_boolean(key, True)
        else:
            settings.set_boolean(steps[current][0], False)
            settings.set_boolean("hide-adult-content", False)
            text = _("All content shown, including 18+")
        self._show_toast(text, timeout=3, force_dismiss=True)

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
        from .utils import gpu_is_nvidia
        if gpu_is_nvidia(libgl):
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
        self._setup_cloudstream_page()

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

        self._add_clip_btn()
        self._add_record_btn()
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
                drag_move.allow(dialog)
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

    def _show_player_page(self, *_args):
        """Switch to the player; closing it returns to the page left here."""
        self._cancel_all_background_fetching()
        curr_page = self.main_stack.get_visible_child_name()
        if curr_page and curr_page != "player":
            self._capture_pre_playback_window_size()
            self.previous_page_before_player = curr_page
            self._push_current_nav_state()
        self.main_stack.set_visible_child_name("player")

    def _prepare_opened_media(self, add=False):
        """Get ready for a file, folder or URL the user opens, before mpv loads
        it: end the catalog title being played, or the new media's position
        would be saved as that title's progress, and show the player.
        ``add`` only queues it, so whatever plays or loads is left alone."""
        busy = getattr(self, "is_loading_stream", False) or not self.mpv.idle_active
        if add and busy:
            queued_media.note_added(self)
        else:
            if (getattr(self, "_current_playing_item", None) or getattr(self, "is_loading_stream", False)
                    or queued_media.is_aside(self)):
                self._stop_playback()
            self._clear_stream_failover()
            self._show_player_page()
            self.start_page.set_visible(False)
        self._ensure_video_output_ready()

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
