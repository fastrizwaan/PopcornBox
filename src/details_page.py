# details_page.py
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

"""The movie/series details page (MovieDetailsPage)."""

import re
import gi
from gettext import gettext as _
from .utils import (
    playback_trace_step,
    open_uri,
)
import threading
from .movie_widget import (
    load_image_into_picture,
)
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib, Gtk, Pango
from .window_common import (
    _is_event_set,
    _wrap_horizontal_carousel,
    _stream_matches_provider,
    is_torrent_stream,
    is_direct_stream,
    _normalize_stream_quality,
)
from .details_streams import DetailsStreamsMixin


class MovieDetailsPage(DetailsStreamsMixin, Gtk.Overlay):
    def _pinned_stream(self):
        """The stream to keep on top of the list: a remembered working stream or
        one the user picked. An automatic pick made while streams were still
        arriving is not pinned, so it cannot stay above better-ranked streams
        (such as the opened catalog's own) that arrive later."""
        rem_st = getattr(self, 'remembered_working_stream', None)
        if not rem_st and getattr(self, '_user_explicitly_selected_stream', False):
            rem_st = getattr(self, 'selected_torrent', None)
        window = getattr(self, 'window', None)
        if not rem_st and window:
            rem_st = getattr(window, 'remembered_working_stream', None)
        return rem_st

    def __init__(self, movie, on_back, window=None):
        super().__init__()
        self.movie_stub = movie
        self.window = window
        self.media_type = movie.get("type", "movie")
        self.catalog_title = (
            movie.get("catalog_title")
            or movie.get("raw_title")
            or movie.get("original_title")
            or movie.get("title")
        )
        # Keep channel identity stable as metadata refreshes may add a `videos`
        # list to a live-TV item that was initially recognized from its card.
        self._live_channel_identity = False
        
        item_raw_id = str(self.movie_stub.get("id", ""))
        poster_raw = str(self.movie_stub.get("medium_cover_image") or self.movie_stub.get("poster") or "")
        
        if item_raw_id.startswith("yt_id:") or self.media_type in ["channel", "channels"]:
            self.media_type = "channel"
        elif item_raw_id.startswith("bolly:s:") or item_raw_id.startswith("hub:s:") or ":s:" in item_raw_id:
            self.media_type = "series"
        elif item_raw_id.startswith("bolly:m:") or item_raw_id.startswith("hub:m:") or ":m:" in item_raw_id:
            self.media_type = "movie"
        elif item_raw_id.startswith("ctmdb.") or self.media_type == "collections":
            self.media_type = "collections"
        elif self.media_type in ["series", "tvshow", "tv_series"]:
            self.media_type = "series"
        elif self.media_type in ["tv", "channel", "tvchannel"]:
            self.media_type = "tv"
        elif self.media_type in ["music", "radio"]:
            self.media_type = "music"
        elif self.media_type not in ["movie", "series", "anime", "tv", "channel", "tvchannel", "music", "radio", "collections"]:
            self.media_type = "movie"

        if item_raw_id.startswith("tpb_ctl:"):
            try:
                import base64, json
                raw_b64 = item_raw_id.split("tpb_ctl:", 1)[1]
                payload = json.loads(base64.b64decode(raw_b64).decode('utf-8', errors='ignore'))
                if payload.get("extra", {}).get("type"):
                    self.media_type = payload["extra"]["type"]
                if payload.get("poster") and not poster_raw:
                    poster_raw = payload["poster"]
            except Exception:
                pass
        if poster_raw and not item_raw_id.startswith("tt") and not item_raw_id.startswith("ctmdb."):
            tt_m = re.search(r'\b(tt\d{7,8})\b', poster_raw)
            if tt_m:
                alias_ids = self.movie_stub.get("alias_ids") or []
                if tt_m.group(1) not in alias_ids:
                    self.movie_stub.setdefault("alias_ids", []).append(tt_m.group(1))

        self.selected_season = self.movie_stub.get("season")
        self.selected_episode = self.movie_stub.get("episode")
        # Set once the user explicitly picks an episode/season, so later
        # background build_ui() refreshes never clobber the active selection
        # with a stale Continue Watching resume point.
        self._user_selected_episode = False
        self.torrents = []
        self._last_torrents_hash = None  # For change detection to skip redundant UI rebuilds
        self.videos = []
        self.seasons = []
        self.current_episodes = []
        self.selected_torrent = None
        self._user_explicitly_selected_stream = False
        self.quality_buttons = []
        self._restoring_state = False
        self._destroyed = False
        self._last_played_magnet = None
        self._last_played_file_index = None
        self._auto_play_next = False
        self._auto_play_on_streams_loaded = False
        self._details_fetch_id = 0
        self._fetch_gen = 0
        self._last_fetch_key = None
        # Trailer state
        self._trailer_signal_gen = 0       # Bumped on each safe trailer btn reconnect
        self._resolved_trailer_url = None  # Pre-resolved direct stream URL for instant playback
        self._trailer_fast_abort = None    # threading.Event to cancel fast-fetch on navigation
        self.page_abort_event = threading.Event()
        

        self.remembered_working_stream = None
        self.preferred_direct_provider = None
        self.user_selected_quality = None
        from . import database
        lookup_ids = []
        for k in ("id", "imdb_id"):
            v = self.movie_stub.get(k)
            if v and str(v) not in lookup_ids:
                lookup_ids.append(str(v))
        for a in self.movie_stub.get("alias_ids") or []:
            if a and str(a) not in lookup_ids:
                lookup_ids.append(str(a))
        primary_id = lookup_ids[0] if lookup_ids else None
        if lookup_ids:
            self.remembered_working_stream = database.get_working_stream(lookup_ids, self.selected_season, self.selected_episode)
            if self.remembered_working_stream:
                self.selected_torrent = self.remembered_working_stream
                if self.remembered_working_stream.get("quality"):
                    self.user_selected_quality = _normalize_stream_quality(self.remembered_working_stream)
            if primary_id:
                self.preferred_direct_provider = database.get_setting(f"preferred_direct_provider_{primary_id}", None)
                if not self.user_selected_quality:
                    self.user_selected_quality = database.get_setting(f"preferred_quality_{primary_id}", None)
        if not self.preferred_direct_provider and hasattr(self, "window") and self.window:
            self.preferred_direct_provider = getattr(self.window, "preferred_direct_provider", None)
        if not self.preferred_direct_provider:
            self.preferred_direct_provider = database.get_setting("last_direct_provider", None)
        if self.remembered_working_stream and is_direct_stream(self.remembered_working_stream):
            anames = self.remembered_working_stream.get("addon_names", [])
            if anames:
                self.preferred_direct_provider = anames[0]
        if not self.user_selected_quality and self.movie_stub.get("quality"):
            self.user_selected_quality = _normalize_stream_quality(self.movie_stub)
        if not self.user_selected_quality and hasattr(self, "window") and self.window:
            self.user_selected_quality = getattr(self.window, "user_selected_quality", None)
        if not self.user_selected_quality:
            self.user_selected_quality = database.get_setting("preferred_quality", None)
        if not self.user_selected_quality:
            self.user_selected_quality = "All"
        
        self.backdrop_pic = Gtk.Picture()
        self.backdrop_pic.set_can_shrink(True)
        self.backdrop_pic.set_opacity(0.3)
        self.backdrop_pic.set_content_fit(Gtk.ContentFit.COVER)
        self.backdrop_pic.set_hexpand(True)
        self.backdrop_pic.set_vexpand(True)
        self.set_child(self.backdrop_pic)
        
        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_overlay(self.main_box)
        
        self.header_bar = Adw.HeaderBar()
        self.header_bar.add_css_class("flat")
        self.header_bar.add_css_class("details-headerbar")
        self.header_bar.set_show_end_title_buttons(True)

        self.header_title = Adw.WindowTitle(title="PopcornBox")
        self.header_bar.set_title_widget(self.header_title)

        back_btn = Gtk.Button(icon_name="go-previous-symbolic")
        back_btn.set_tooltip_text("Back")
        back_btn.add_css_class("flat")
        def on_back_clicked(btn):
            on_back()
        back_btn.connect("clicked", on_back_clicked)
        self.header_bar.pack_start(back_btn)

        self.reload_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        self.reload_btn.set_tooltip_text("Reload Details & Streams")
        self.reload_btn.add_css_class("flat")
        def on_reload(btn):
            from . import database, api
            print(f"[STREAM DEBUG] reload clicked title={self.movie_stub.get('title')!r} media_type={self.media_type!r}")
            # An explicit reload must retry providers that failed earlier.
            # Session blocks, host cooldowns and cached (including negative)
            # endpoint responses would otherwise turn this into a no-op.
            api.reset_addon_session_status()
            api.clear_provider_cooldown()
            api.clear_stream_url_cache()
            # A page cancelled by playback, navigation or a previous reload
            # keeps tripped abort events, which silently discard this request.
            self._rearm_background_fetching(force=True)
            item_id = self.movie_stub.get("alias_ids") or self.movie_stub.get("imdb_id") or self.movie_stub.get("id")
            primary_id = item_id[0] if isinstance(item_id, list) else item_id
            existing = database.get_cached_metadata(primary_id)
            saved_poster = None
            saved_bg = None
            if existing:
                p = existing.get("medium_cover_image", "")
                b = existing.get("background", "")
                if p: saved_poster = p
                if b: saved_bg = b
            database.delete_cached_metadata(primary_id)
            if saved_poster or saved_bg:
                stub = existing.copy() if existing else {}
                if saved_poster: stub["medium_cover_image"] = saved_poster
                if saved_bg: stub["background"] = saved_bg
                stub["id"] = primary_id
                database.save_cached_metadata(primary_id, self.media_type, stub)
            # Keep the last known streams until the forced lookup succeeds. The
            # fetch path already falls back to this cache when providers fail.
            self._ui_built = False
            self.load_details_async(force_refresh=True)
            self.fetch_torrents_async(force=True)
        self.reload_btn.connect("clicked", on_reload)
        self.header_bar.pack_start(self.reload_btn)


        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_tooltip_text("Menu")
        menu_btn.add_css_class("flat")
        if self.window and hasattr(self.window, "primary_menu_btn") and self.window.primary_menu_btn:
            menu_model = self.window.primary_menu_btn.get_menu_model()
            if isinstance(menu_model, Gio.MenuModel):
                menu_btn.set_menu_model(menu_model)
        self.header_bar.pack_end(menu_btn)

        self.main_box.append(self.header_bar)

        # Split Layout Container (Left: Overview, Right: Fixed Sidebar)
        self.split_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.split_hbox.set_margin_start(16)
        self.split_hbox.set_margin_end(0)
        self.split_hbox.set_margin_top(8)
        self.split_hbox.set_margin_bottom(14)
        self.split_hbox.set_vexpand(True)
        self.split_hbox.set_hexpand(True)
        self.main_box.append(self.split_hbox)

        # Left Overview Column inside ScrolledWindow
        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_hexpand(True)
        left_scroll.set_vexpand(True)
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.info_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.info_vbox.set_margin_end(12)
        left_scroll.set_child(self.info_vbox)

        left_meta_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        
        self.poster = Gtk.Picture()
        self.poster.set_can_shrink(True)
        self.poster.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.poster.set_size_request(220, 330)
        self.poster.set_halign(Gtk.Align.START)
        self.poster.set_margin_top(12)

        meta_detail_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        meta_detail_vbox.set_hexpand(True)

        title_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_hbox.set_valign(Gtk.Align.START)
        
        title_str = self.movie_stub.get("title", "")
        self.title_label = Gtk.Label(label=title_str if title_str else "Loading...")
        self.title_label.add_css_class("title-1")
        self.title_label.set_halign(Gtk.Align.START)
        self.title_label.set_wrap(True)
        title_hbox.append(self.title_label)

        action_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        action_hbox.set_valign(Gtk.Align.CENTER)
        action_hbox.set_margin_top(4)
        action_hbox.set_margin_bottom(4)
        action_hbox.set_margin_start(4)
        action_hbox.set_margin_end(4)

        self.copy_btn = Gtk.Button(icon_name="edit-copy-symbolic")
        self.copy_btn.set_tooltip_text("Copy Title")
        self.copy_btn.add_css_class("flat")
        self.copy_btn.add_css_class("circular")
        action_hbox.append(self.copy_btn)

        self.detail_fav_btn = Gtk.Button(icon_name="non-starred-symbolic")
        self.detail_fav_btn.set_tooltip_text("Add to Favorites")
        self.detail_fav_btn.add_css_class("flat")
        self.detail_fav_btn.add_css_class("circular")
        action_hbox.append(self.detail_fav_btn)

        self.detail_seen_btn = Gtk.Button(icon_name="eye-closed-symbolic")
        self.detail_seen_btn.set_tooltip_text("Mark as Seen")
        self.detail_seen_btn.add_css_class("flat")
        self.detail_seen_btn.add_css_class("circular")
        action_hbox.append(self.detail_seen_btn)

        self.g_btn = Gtk.Button(icon_name="goa-account-google-symbolic")
        self.g_btn.set_tooltip_text("Search Online")
        self.g_btn.add_css_class("flat")
        self.g_btn.add_css_class("circular")
        action_hbox.append(self.g_btn)

        self.share_btn = Gtk.MenuButton(icon_name="folder-publicshare-symbolic")
        self.share_btn.set_tooltip_text(_("Share"))
        self.share_btn.add_css_class("flat")
        self.share_btn.add_css_class("circular")
        self._setup_share_actions()
        action_hbox.append(self.share_btn)

        self.continue_btn = Gtk.Button()
        self.continue_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.continue_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.continue_label = Gtk.Label(label="Continue")
        self.continue_box.append(self.continue_icon)
        self.continue_box.append(self.continue_label)
        self.continue_btn.set_child(self.continue_box)
        self.continue_btn.add_css_class("continue-details-btn")
        self.continue_btn.set_tooltip_text("Continue Watching")
        self.continue_btn.set_visible(False)
        action_hbox.append(self.continue_btn)
        self._continue_btn_hid = None

        self.trailer_btn = Gtk.Button()
        self.trailer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.trailer_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.trailer_spinner = Gtk.Spinner()
        self.trailer_spinner.set_visible(False)
        self.trailer_label = Gtk.Label(label="Trailer")
        self.trailer_box.append(self.trailer_icon)
        self.trailer_box.append(self.trailer_spinner)
        self.trailer_box.append(self.trailer_label)
        self.trailer_btn.set_child(self.trailer_box)
        self.trailer_btn.add_css_class("trailer-btn")
        self.trailer_btn.set_tooltip_text("Watch Trailer")
        action_hbox.append(self.trailer_btn)

        title_flowbox = Gtk.FlowBox()
        title_flowbox.set_selection_mode(Gtk.SelectionMode.NONE)
        title_flowbox.set_column_spacing(6)
        title_flowbox.set_row_spacing(8)
        title_flowbox.set_valign(Gtk.Align.START)
        title_flowbox.set_halign(Gtk.Align.START)
        
        # In a FlowBox, children wrap based on their natural sizes.
        # We append both the title and action boxes to it.
        title_flowbox.append(title_hbox)
        title_flowbox.append(action_hbox)
        
        meta_detail_vbox.append(title_flowbox)

        meta_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        meta_hbox.set_valign(Gtk.Align.CENTER)

        year_str = self.movie_stub.get("year", "")
        self.meta_label = Gtk.Label(label=str(year_str) if year_str else "")
        self.meta_label.set_halign(Gtk.Align.START)
        self.meta_label.set_wrap(True)
        self.meta_label.add_css_class("dim-label")
        meta_hbox.append(self.meta_label)

        self.meta_dot = Gtk.Label(label="•")
        self.meta_dot.add_css_class("dim-label")
        meta_hbox.append(self.meta_dot)

        self.imdb_btn = Gtk.Button(label="IMDb 0.0")
        self.imdb_btn.add_css_class("flat")
        meta_hbox.append(self.imdb_btn)

        meta_detail_vbox.append(meta_hbox)

        self.catalog_source_label = Gtk.Label(label="")
        self.catalog_source_label.set_halign(Gtk.Align.START)
        self.catalog_source_label.set_wrap(True)
        self.catalog_source_label.add_css_class("dim-label")
        self.catalog_source_label.set_margin_top(2)
        self.catalog_source_label.set_visible(False)
        meta_detail_vbox.append(self.catalog_source_label)

        self.desc_label = Gtk.Label(label="")
        self.desc_label.set_wrap(True)
        self.desc_label.set_halign(Gtk.Align.START)
        self.desc_label.set_max_width_chars(80)
        self.desc_label.set_margin_top(4)
        meta_detail_vbox.append(self.desc_label)

        self.cast_label = Gtk.Label(label="")
        self.cast_label.set_wrap(True)
        self.cast_label.set_halign(Gtk.Align.START)
        self.cast_label.set_max_width_chars(80)
        self.cast_label.add_css_class("dim-label")
        self.cast_label.set_visible(False)
        meta_detail_vbox.append(self.cast_label)

        action_row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_row2.set_margin_top(4)

        self.play_next_check = Gtk.CheckButton(label="Play Next Ep")
        self.play_next_check.set_valign(Gtk.Align.CENTER)
        from .preferences import settings
        settings.bind("auto-play-next", self.play_next_check, "active", Gio.SettingsBindFlags.DEFAULT)
        self.play_next_check.set_visible(self.media_type in ["series", "anime"])
        action_row2.append(self.play_next_check)

        meta_detail_vbox.append(action_row2)
        meta_detail_vbox.append(self.poster)

        left_meta_hbox.append(meta_detail_vbox)
        self.info_vbox.append(left_meta_hbox)

        # Cast Section Box (Horizontal Scroll)
        self.cast_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.cast_section_box.set_margin_top(16)
        self.cast_section_box.set_visible(False)

        self.cast_title_label = Gtk.Label(label="Cast")
        self.cast_title_label.set_halign(Gtk.Align.START)
        self.cast_title_label.add_css_class("details-section-title")
        self.cast_section_box.append(self.cast_title_label)

        self.cast_scrolled = Gtk.ScrolledWindow()
        self.cast_scrolled.set_vexpand(False)
        self.cast_scrolled.add_css_class("details-horizontal-scroll")

        self.cast_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.cast_hbox.set_margin_top(6)
        self.cast_hbox.set_margin_bottom(8)
        self.cast_hbox.set_margin_start(6)
        self.cast_hbox.set_margin_end(6)
        self.cast_scrolled.set_child(self.cast_hbox)
        self.cast_carousel = _wrap_horizontal_carousel(self.cast_scrolled)
        self.cast_section_box.append(self.cast_carousel)
        self.info_vbox.append(self.cast_section_box)

        # Crew Section Box (Horizontal Scroll)
        self.crew_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.crew_section_box.set_margin_top(14)
        self.crew_section_box.set_visible(False)

        self.crew_title_label = Gtk.Label(label="Crew")
        self.crew_title_label.set_halign(Gtk.Align.START)
        self.crew_title_label.add_css_class("details-section-title")
        self.crew_section_box.append(self.crew_title_label)

        self.crew_scrolled = Gtk.ScrolledWindow()
        self.crew_scrolled.set_vexpand(False)
        self.crew_scrolled.add_css_class("details-horizontal-scroll")

        self.crew_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.crew_hbox.set_margin_top(6)
        self.crew_hbox.set_margin_bottom(8)
        self.crew_hbox.set_margin_start(6)
        self.crew_hbox.set_margin_end(6)
        self.crew_scrolled.set_child(self.crew_hbox)
        self.crew_carousel = _wrap_horizontal_carousel(self.crew_scrolled)
        self.crew_section_box.append(self.crew_carousel)
        self.info_vbox.append(self.crew_section_box)

        # Production / Network Companies Section Box (Horizontal Scroll)
        self.prod_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.prod_section_box.set_margin_top(14)
        self.prod_section_box.set_margin_bottom(16)
        self.prod_section_box.set_visible(False)

        self.prod_title_label = Gtk.Label(label="Production")
        self.prod_title_label.set_halign(Gtk.Align.START)
        self.prod_title_label.add_css_class("details-section-title")
        self.prod_section_box.append(self.prod_title_label)

        self.prod_scrolled = Gtk.ScrolledWindow()
        self.prod_scrolled.set_vexpand(False)
        self.prod_scrolled.add_css_class("details-horizontal-scroll")

        self.prod_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.prod_hbox.set_margin_top(6)
        self.prod_hbox.set_margin_bottom(10)
        self.prod_hbox.set_margin_start(6)
        self.prod_hbox.set_margin_end(6)
        self.prod_scrolled.set_child(self.prod_hbox)
        self.prod_carousel = _wrap_horizontal_carousel(self.prod_scrolled)
        self.prod_section_box.append(self.prod_carousel)
        self.info_vbox.append(self.prod_section_box)

        self.split_hbox.append(left_scroll)

        # Right Column (Fixed Glassmorphism Sidebar)
        self.sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.sidebar_box.set_size_request(420, -1)
        self.sidebar_box.set_margin_end(14)
        self.sidebar_box.set_hexpand(False)
        self.sidebar_box.set_vexpand(True)
        self.sidebar_box.add_css_class("details-sidebar")
        self.split_hbox.append(self.sidebar_box)

        self.sidebar_stack = Gtk.Stack()
        self.sidebar_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.sidebar_stack.set_transition_duration(250)
        self.sidebar_box.append(self.sidebar_stack)

        # Page 1: Episodes Browser
        self.episodes_page_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sidebar_stack.add_named(self.episodes_page_vbox, "episodes")

        # Season Nav Box
        self.season_nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.season_nav_box.add_css_class("season-nav-box")

        self.prev_season_btn = Gtk.Button(icon_name="go-previous-symbolic")
        self.prev_season_btn.set_tooltip_text("Previous Season")
        self.prev_season_btn.add_css_class("circular")
        self.prev_season_btn.add_css_class("flat")
        self.prev_season_btn.connect("clicked", lambda b: self._change_season_delta(-1))
        self.season_nav_box.append(self.prev_season_btn)

        self.season_dropdown = Gtk.DropDown.new_from_strings([])
        self.season_dropdown.set_valign(Gtk.Align.CENTER)
        self.season_dropdown.set_hexpand(True)
        self.season_nav_box.append(self.season_dropdown)

        self.next_season_btn = Gtk.Button(icon_name="go-next-symbolic")
        self.next_season_btn.set_tooltip_text("Next Season")
        self.next_season_btn.add_css_class("circular")
        self.next_season_btn.add_css_class("flat")
        self.next_season_btn.connect("clicked", lambda b: self._change_season_delta(1))
        self.season_nav_box.append(self.next_season_btn)

        self.episodes_page_vbox.append(self.season_nav_box)

        # Search Entry for Episodes
        self.ep_search_entry = Gtk.SearchEntry()
        self.ep_search_entry.set_placeholder_text("Search videos / episodes...")
        self.ep_search_entry.add_css_class("ep-search-entry")
        self.ep_search_entry.connect("search-changed", lambda e: self.render_episodes_list())
        self.episodes_page_vbox.append(self.ep_search_entry)

        # Episodes List Scrolled Box
        episodes_scroll = Gtk.ScrolledWindow()
        episodes_scroll.set_vexpand(True)
        episodes_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.episodes_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.episodes_list_box.set_margin_top(4)
        self.episodes_list_box.set_margin_bottom(4)
        self.episodes_list_box.set_margin_start(4)
        self.episodes_list_box.set_margin_end(2)
        episodes_scroll.set_child(self.episodes_list_box)
        self.episodes_page_vbox.append(episodes_scroll)

        self.streams_page_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sidebar_stack.add_named(self.streams_page_vbox, "streams")

        # Set default visible stack child based on initial media_type
        if self.media_type in ["series", "anime"]:
            self.sidebar_stack.set_visible_child_name("episodes")
        else:
            self.sidebar_stack.set_visible_child_name("streams")

        # Streams Header
        self.stream_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.stream_header_box.set_valign(Gtk.Align.CENTER)

        self.stream_back_btn = Gtk.Button(icon_name="go-previous-symbolic")
        self.stream_back_btn.set_tooltip_text("Back to Episodes" if self.media_type in ["series", "anime"] else "Back to Movies")
        self.stream_back_btn.add_css_class("circular")
        self.stream_back_btn.add_css_class("flat")
        def on_stream_back_clicked(b):
            self._user_navigated_to_streams = False
            if hasattr(self, 'stream_ep_title_label'):
                self.stream_ep_title_label.set_visible(False)
            self.sidebar_stack.set_visible_child_name("episodes")
        self.stream_back_btn.connect("clicked", on_stream_back_clicked)
        self.stream_header_box.append(self.stream_back_btn)

        self.streams_page_vbox.append(self.stream_header_box)

        self.stream_ep_title_label = Gtk.Label(label="")
        self.stream_ep_title_label.add_css_class("stream-ep-title")
        self.stream_ep_title_label.set_halign(Gtk.Align.START)
        self.stream_ep_title_label.set_wrap(True)
        self.stream_ep_title_label.set_visible(False)
        self.streams_page_vbox.append(self.stream_ep_title_label)

        # Source Filter Toggle Box (All / Direct / Torrents)
        self.source_segmented_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.source_segmented_box.add_css_class("linked")
        self.source_segmented_box.set_hexpand(True)
        self.source_segmented_box.set_halign(Gtk.Align.START)

        self.source_all_btn = Gtk.ToggleButton(label="All")
        self.source_direct_btn = Gtk.ToggleButton(label="⚡ Direct")
        self.source_torrent_btn = Gtk.ToggleButton(label="🧲 Torrents")
        self.source_direct_btn.set_group(self.source_all_btn)
        self.source_torrent_btn.set_group(self.source_all_btn)

        self.source_segmented_box.append(self.source_all_btn)
        self.source_segmented_box.append(self.source_direct_btn)
        self.source_segmented_box.append(self.source_torrent_btn)

        from . import database
        saved_source = database.get_setting("default_source_idx", 0)
        try:
            self.source_idx = int(saved_source)
        except Exception:
            self.source_idx = 0

        self._ignore_source_toggle_signals = True
        if self.source_idx == 1:
            self.source_direct_btn.set_active(True)
        elif self.source_idx == 2:
            self.source_torrent_btn.set_active(True)
        else:
            self.source_all_btn.set_active(True)
        self._ignore_source_toggle_signals = False

        def on_source_toggled(btn):
            if getattr(self, '_ignore_source_toggle_signals', False):
                return
            if not btn.get_active():
                return
            if self.source_all_btn.get_active(): self.source_idx = 0
            elif self.source_direct_btn.get_active(): self.source_idx = 1
            elif self.source_torrent_btn.get_active(): self.source_idx = 2
            
            from . import database
            database.set_setting("default_source_idx", self.source_idx)
            
            if hasattr(self, 'check_live_btn'):
                self.check_live_btn.set_visible(self.source_idx == 1)

            # Reset provider filter to 'All Providers' when clicking All tab
            if self.source_idx == 0:
                if hasattr(self, 'provider_dropdown'):
                    self._ignore_provider_signals = True
                    try:
                        self.provider_dropdown.set_selected(0)
                    finally:
                        self._ignore_provider_signals = False
                if not getattr(self, 'user_selected_quality', None):
                    self.user_selected_quality = "All"
            else:
                if not getattr(self, 'user_selected_quality', None):
                    self.user_selected_quality = "All"

            self.update_quality_dropdown()

            scope = {1: "direct", 2: "torrent"}.get(self.source_idx)
            if scope:
                if (
                    not getattr(self, "_fetching_streams", False)
                    and not any(
                        (is_direct_stream(t) if scope == "direct" else is_torrent_stream(t))
                        for t in (getattr(self, "torrents", []) or [])
                    )
                ):
                    # Nothing loaded for this source yet: fetch it now instead of
                    # leaving the sidebar empty until the user reloads the page.
                    self.fetch_torrents_async(force=False, source_scope_override=scope)
            elif self.source_idx == 0:
                # All tab: ensure both direct and torrent streams are fetched
                has_http = any(is_direct_stream(t) for t in (getattr(self, "torrents", []) or []))
                has_torrent = any(is_torrent_stream(t) for t in (getattr(self, "torrents", []) or []))
                if (not has_http or not has_torrent) and not getattr(self, "_fetching_streams", False):
                    self.fetch_torrents_async(force=False, source_scope_override=None)

        self.source_all_btn.connect("toggled", on_source_toggled)
        self.source_direct_btn.connect("toggled", on_source_toggled)
        self.source_torrent_btn.connect("toggled", on_source_toggled)

        self.stream_header_box.append(self.source_segmented_box)

        # Provider Filter Dropdown
        self.provider_dropdown = Gtk.DropDown.new_from_strings(["All Providers"])
        self.provider_dropdown.set_valign(Gtk.Align.CENTER)

        def on_provider_changed(dd, pspec):
            if getattr(self, '_ignore_provider_signals', False):
                return

            model = self.provider_dropdown.get_model()
            sel_idx = self.provider_dropdown.get_selected()
            if model and sel_idx != Gtk.INVALID_LIST_POSITION and sel_idx < model.get_n_items():
                sel_prov = model.get_string(sel_idx)
                if sel_prov != "All Providers":
                    matching = [t for t in getattr(self, 'torrents', []) if _stream_matches_provider(t, sel_prov)]
                    if matching:
                        current_source = getattr(self, 'source_idx', 0)
                        matching_current = matching
                        if current_source == 1:
                            matching_current = [t for t in matching if is_direct_stream(t)]
                        elif current_source == 2:
                            matching_current = [t for t in matching if is_torrent_stream(t)]

                        # If current source filter excludes all streams from this provider, reset source to All
                        if not matching_current:
                            self._ignore_source_toggle_signals = True
                            try:
                                self.source_idx = 0
                                self.source_all_btn.set_active(True)
                                if hasattr(self, 'check_live_btn'):
                                    self.check_live_btn.set_visible(False)
                            finally:
                                self._ignore_source_toggle_signals = False

            GLib.idle_add(self.update_quality_dropdown)

        self.provider_dropdown.connect("notify::selected", on_provider_changed)
        self.stream_header_box.append(self.provider_dropdown)
        self.provider_spinner = Gtk.Spinner()
        self.provider_spinner.set_size_request(16, 16)
        self.provider_spinner.set_valign(Gtk.Align.CENTER)
        self.provider_spinner.set_visible(False)
        self.stream_header_box.append(self.provider_spinner)
        self.update_provider_dropdown_model()

        # Quality Row Box (Quality Pills & Check Live Button)
        self.quality_row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        self.quality_row_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.quality_row_hbox.set_valign(Gtk.Align.CENTER)

        self.quality_button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.quality_button_box.add_css_class("linked")
        self.quality_row_hbox.append(self.quality_button_box)

        self.check_live_btn = Gtk.Button(label="⚡ Check Direct")
        self.check_live_btn.add_css_class("pill")
        self.check_live_btn.set_valign(Gtk.Align.CENTER)
        self.check_live_btn.set_size_request(-1, 32)
        self.check_live_btn.set_visible(False)
        self.check_live_btn.set_tooltip_text("Verify live availability of direct HTTP stream links")
        self.check_live_btn.connect("clicked", lambda b: self.run_live_stream_check())
        self.quality_row_hbox.append(self.check_live_btn)

        self.quality_row_box.append(self.quality_row_hbox)

        self.streams_page_vbox.append(self.quality_row_box)

        # Dropdown compatibility placeholders
        self.file_dropdown = Gtk.DropDown.new_from_strings([])
        self.episode_dropdown = Gtk.DropDown.new_from_strings([])

        # Streams List Scrolled Box
        streams_scroll = Gtk.ScrolledWindow()
        streams_scroll.set_vexpand(True)
        streams_scroll.set_overlay_scrolling(True)
        streams_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.streams_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.streams_list_box.set_margin_top(4)
        self.streams_list_box.set_margin_bottom(4)
        self.streams_list_box.set_margin_start(4)
        # Keep the revealed overlay scrollbar clear of the play/download buttons.
        self.streams_list_box.set_margin_end(16)
        streams_scroll.set_child(self.streams_list_box)
        self.streams_page_vbox.append(streams_scroll)

        # Status / Buffering Label
        self.progress_label = Gtk.Label(label="")
        self.progress_label.set_halign(Gtk.Align.START)
        self.progress_label.add_css_class("dim-label")
        self.streams_page_vbox.append(self.progress_label)

        # Set default stack page based on media_type / collections
        is_multi_item = (
            self.media_type in ["series", "anime"]
            or str(self.movie_stub.get("id", "")).startswith("ctmdb.")
            or self.movie_stub.get("type") == "collections"
            or "collection" in (self.movie_stub.get("title") or self.movie_stub.get("name") or "").lower()
        )
        if is_multi_item:
            self.sidebar_stack.set_visible_child_name("episodes")
            self.stream_back_btn.set_visible(True)
        else:
            self.sidebar_stack.set_visible_child_name("streams")
            self.stream_back_btn.set_visible(False)

        # Initial Metadata Loading
        self.update_continue_btn()
        candidate_ids = []
        if self.movie_stub.get("imdb_id"):
            candidate_ids.append(self.movie_stub["imdb_id"])
        if self.movie_stub.get("id"):
            candidate_ids.append(self.movie_stub["id"])
        for aid in (self.movie_stub.get("alias_ids") or []):
            if aid not in candidate_ids:
                candidate_ids.append(aid)
        cached_details = database.get_cached_metadata(candidate_ids, self.media_type) if candidate_ids else None
        from . import api

        def is_complete_meta(d):
            if not d or not isinstance(d, dict):
                return False
            if not api.is_valid_meta(d):
                return False
            desc = d.get("description") or d.get("overview")
            has_real_desc = bool(desc) and desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")
            if not has_real_desc:
                return False
            if self.media_type in ["series", "anime", "tv"] and not self.is_channel and not d.get("videos"):
                return False
            return True

        is_complete = is_complete_meta(cached_details) or bool(self.movie_stub.get("videos"))

        # Merge initial metadata: start with movie_stub (preserves title, overview, rating, thumb from card or collection)
        # overlay any cached fields that contain real data
        initial_meta = dict(self.movie_stub or {})
        if cached_details and isinstance(cached_details, dict):
            for k, v in cached_details.items():
                if v and (k != "description" or v not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD")):
                    initial_meta[k] = v
        desc = initial_meta.get("description") or initial_meta.get("overview")
        if desc:
            initial_meta["description"] = desc
            initial_meta["overview"] = desc

        self.build_ui(initial_meta)
        self.load_details_async(force_refresh=not is_complete)

    @property
    def is_collection(self):
        mtype = getattr(self, "media_type", "")
        if mtype == "collections":
            return True
        stub = getattr(self, "movie_stub", {}) or {}
        item_id = str(stub.get("id", ""))
        if item_id.startswith("ctmdb.") or stub.get("type") == "collections" or stub.get("is_collection"):
            return True
        details = getattr(self, "movie_details", {}) or {}
        if isinstance(details, dict):
            det_id = str(details.get("id", ""))
            if det_id.startswith("ctmdb.") or details.get("type") == "collections" or details.get("is_collection"):
                return True
        return False

    @property
    def is_channel(self):
        mtype = str(getattr(self, "media_type", "")).lower()
        if getattr(self, "_live_channel_identity", False):
            return True
        if mtype in ("channel", "channels"):
            return True
        stub = getattr(self, "movie_stub", {}) or {}
        item_id = str(stub.get("id", ""))
        if item_id.startswith("yt_id:") or str(stub.get("type", "")).lower() in ("channel", "channels"):
            return True
        details = getattr(self, "movie_details", {}) or {}
        if isinstance(details, dict):
            det_id = str(details.get("id", ""))
            if det_id.startswith("yt_id:") or str(details.get("type", "")).lower() in ("channel", "channels"):
                return True

        # Some addon catalogs expose live events and channels as type="tv".
        # Treat explicit live markers as channels so they do not get episodic
        # S1:E1 labels and controls.
        if mtype == "tv":
            tv_items = (stub, details if isinstance(details, dict) else {})
            for item in tv_items:
                live_flag = item.get("is_live", item.get("live", item.get("isLive", False)))
                status = str(item.get("status") or item.get("live_status") or "").strip().lower()
                status = re.sub(r"^[^a-z]+", "", status)
                title = str(item.get("title") or item.get("name") or "").strip().lower()
                title = re.sub(r"^[^a-z0-9]+", "", title)
                if live_flag is True or str(live_flag).lower() in ("true", "yes", "1"):
                    return True
                if status.startswith("live") or status in ("ongoing", "in progress"):
                    return True
                if title.startswith(("live:", "live -", "live |")):
                    return True

                # IPTV catalog entries are sometimes represented as ordinary
                # `tv` metadata. Their card description/category is the stable
                # discriminator (metadata refresh can add videos and overwrite
                # the original catalog type).
                descriptive_fields = (
                    "description", "overview", "catalog", "catalog_name",
                    "catalog_title", "category", "genre", "source",
                    "source_name", "addon_name",
                )
                descriptor = " ".join(
                    str(item.get(field) or "").strip().lower()
                    for field in descriptive_fields
                )
                if re.search(r"\blive\s+(?:tv|channel|feed|stream)\b", descriptor):
                    self._live_channel_identity = True
                    return True
                if re.search(r"\b(?:iptv|live\s+channels?)\b", descriptor):
                    self._live_channel_identity = True
                    return True

            # Addon and IPTV channel catalogs commonly use `type="tv"` with
            # provider-specific IDs and no episode metadata. Keep recognized
            # series IDs and items with videos on the episodic path.
            has_videos = any(isinstance(item.get("videos"), list) and item.get("videos") for item in tv_items)
            if not has_videos and not item_id.startswith(("tt", "tmdb:", "imdb:", "tvdb:")):
                self._live_channel_identity = True
                return True
        return False

    def _change_season_delta(self, delta):
        if not hasattr(self, 'seasons') or not self.seasons: return
        curr_idx = self.season_dropdown.get_selected()
        if curr_idx == Gtk.INVALID_LIST_POSITION: curr_idx = 0
        new_idx = curr_idx + delta
        if 0 <= new_idx < len(self.seasons):
            self.season_dropdown.set_selected(new_idx)

    def render_episodes_list(self):
        while child := self.episodes_list_box.get_first_child():
            self.episodes_list_box.remove(child)

        if not hasattr(self, 'current_episodes') or not self.current_episodes:
            empty_lbl = Gtk.Label(label="No items available")
            empty_lbl.add_css_class("dim-label")
            empty_lbl.set_margin_top(16)
            self.episodes_list_box.append(empty_lbl)
            return

        query = self.ep_search_entry.get_text().strip().lower() if hasattr(self, 'ep_search_entry') else ""
        from .movie_widget import load_image_into_picture
        from . import database
        item_id = self.movie_stub.get("id")
        backdrop_cover = (self.movie_details.get("background") or self.movie_details.get("medium_cover_image")) if hasattr(self, 'movie_details') else None

        filtered_eps = []
        for ep in self.current_episodes:
            ep_num = ep.get("episode", 1)
            ep_title = ep.get("title") or ep.get("name") or (f"Video {ep_num}" if self.is_channel else (f"Episode {ep_num}" if self.media_type in ["series", "anime"] else f"Movie {ep_num}"))
            overview = ep.get("overview") or ""
            if query:
                match_q = (query in ep_title.lower() or query in str(ep_num) or query in overview.lower())
                if not match_q: continue
            filtered_eps.append(ep)

        if not filtered_eps:
            no_match_text = "No matching videos found" if self.is_channel else ("No matching episodes found" if self.media_type in ["series", "anime"] else "No matching movies found")
            empty_lbl = Gtk.Label(label=no_match_text)
            empty_lbl.add_css_class("dim-label")
            empty_lbl.set_margin_top(16)
            self.episodes_list_box.append(empty_lbl)
            return

        self._ep_render_gen = getattr(self, '_ep_render_gen', 0) + 1
        render_gen = self._ep_render_gen

        def build_ep_card(ep):
            ep_num = ep.get("episode", 1)
            ep_title = ep.get("title") or ep.get("name") or (f"Video {ep_num}" if self.is_channel else (f"Episode {ep_num}" if self.media_type in ["series", "anime"] else f"Movie {ep_num}"))
            overview = ep.get("overview") or ""
            released = ep.get("released") or ""

            btn = Gtk.Button()
            btn.add_css_class("ep-card-row")
            if self.is_channel and getattr(self, 'selected_video', None) and self.selected_video.get("id") == ep.get("id"):
                btn.add_css_class("selected")
            elif not self.is_channel and getattr(self, 'selected_episode', None) == ep_num:
                btn.add_css_class("selected")

            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            
            thumb_pic = Gtk.Picture()
            thumb_pic.set_can_shrink(True)
            thumb_pic.set_size_request(130, 75)
            thumb_pic.set_content_fit(Gtk.ContentFit.COVER)
            thumb_pic.add_css_class("ep-card-thumb")

            thumb_url = ep.get("thumbnail") or backdrop_cover
            if thumb_url:
                load_image_into_picture(thumb_url, thumb_pic, width=130, height=75)

            hbox.append(thumb_pic)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            vbox.set_hexpand(True)
            vbox.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            if self.is_channel:
                card_title_text = ep_title
            elif self.media_type in ["series", "anime"]:
                card_title_text = f"Ep {ep_num}. {ep_title}"
            else:
                card_title_text = f"{ep_num}. {ep_title}"
            ep_name_lbl = Gtk.Label(label=card_title_text)
            ep_name_lbl.add_css_class("ep-card-title")
            ep_name_lbl.set_halign(Gtk.Align.START)
            ep_name_lbl.set_wrap(True)
            ep_name_lbl.set_hexpand(True)
            title_row.append(ep_name_lbl)

            vid_id = ep.get("id") or f"{item_id}_S{getattr(self, 'selected_season', 1)}E{ep_num}"
            if database.is_watched(vid_id) or database.is_watched(f"{item_id}_S{getattr(self, 'selected_season', 1)}E{ep_num}"):
                w_badge = Gtk.Label(label="👁 Watched")
                w_badge.add_css_class("ep-watched-badge")
                title_row.append(w_badge)

            vbox.append(title_row)

            if released:
                date_lbl = Gtk.Label(label=str(released).split('T')[0])
                date_lbl.add_css_class("ep-card-date")
                date_lbl.set_halign(Gtk.Align.START)
                vbox.append(date_lbl)

            if overview:
                short_ov = overview[:120] + "..." if len(overview) > 120 else overview
                ov_lbl = Gtk.Label(label=short_ov)
                ov_lbl.add_css_class("ep-card-overview")
                ov_lbl.set_halign(Gtk.Align.START)
                ov_lbl.set_wrap(True)
                vbox.append(ov_lbl)

            hbox.append(vbox)
            if self.is_channel:
                play_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
                play_icon.add_css_class("dim-label")
                play_icon.set_valign(Gtk.Align.CENTER)
                play_icon.set_margin_end(8)
                hbox.append(play_icon)
            btn.set_child(hbox)

            def make_ep_cb(episode_item, episode_num):
                def cb(b):
                    playback_trace_step("episode clicked", f"episode={episode_num}", begin_source="episode clicked")
                    if self.is_collection:
                        self.selected_video = episode_item
                        self.selected_episode = episode_num
                        if self.window and hasattr(self.window, "_on_movie_clicked"):
                            year_val = ""
                            rel = episode_item.get("released") or episode_item.get("release_date")
                            if rel:
                                year_val = str(rel).split("-")[0].strip()

                            item_m_id = episode_item.get("id") or episode_item.get("imdb_id")
                            if item_m_id and str(item_m_id).isdigit():
                                item_m_id = f"tmdb:{item_m_id}"
                            item_imdb_id = episode_item.get("imdb_id") or (item_m_id if str(item_m_id).startswith("tt") else None)
                            item_title = episode_item.get("title") or episode_item.get("name") or f"Movie {episode_num}"
                            item_thumb = episode_item.get("thumbnail") or episode_item.get("poster") or episode_item.get("medium_cover_image") or ""
                            item_bg = episode_item.get("background") or episode_item.get("backdrop") or item_thumb

                            item_desc = episode_item.get("overview") or episode_item.get("description") or ""
                            rating_val = None
                            if item_desc.startswith("[IMDB:") and "] " in item_desc:
                                try:
                                    rating_val = item_desc.split("[IMDB: ")[1].split("⭐")[0].strip()
                                except Exception:
                                    pass
                                item_desc = item_desc.split("] ", 1)[1]

                            best_id = item_imdb_id if (item_imdb_id and str(item_imdb_id).startswith("tt")) else item_m_id
                            alias_ids = list(episode_item.get("alias_ids") or [])
                            if item_imdb_id and item_imdb_id not in alias_ids:
                                alias_ids.insert(0, item_imdb_id)
                            if item_m_id and item_m_id not in alias_ids:
                                alias_ids.append(item_m_id)

                            movie_data = {
                                "id": best_id,
                                "imdb_id": item_imdb_id or best_id,
                                "title": item_title,
                                "name": item_title,
                                "type": "movie",
                                "year": year_val,
                                "medium_cover_image": item_thumb,
                                "poster": item_thumb,
                                "background": item_bg,
                                "description": item_desc,
                                "overview": item_desc,
                            }
                            if rating_val:
                                movie_data["imdbRating"] = rating_val
                                movie_data["rating"] = rating_val
                            elif episode_item.get("imdbRating") or episode_item.get("rating") or episode_item.get("vote_average"):
                                r = str(episode_item.get("imdbRating") or episode_item.get("rating") or episode_item.get("vote_average"))
                                movie_data["imdbRating"] = r
                                movie_data["rating"] = r

                            if alias_ids:
                                movie_data["alias_ids"] = alias_ids

                            self.window._on_movie_clicked(movie_data)
                        return

                    self.selected_video = episode_item
                    self.selected_episode = episode_num
                    s_val = episode_item.get("season") or getattr(self, 'selected_season', 1) or 1
                    self.selected_season = s_val
                    self._preferred_series_season = s_val
                    self._preferred_series_episode = episode_num
                    # A metadata refresh must not restore a Continue Watching
                    # episode over the one the user just picked here.
                    self._user_selected_episode = True
                    self._user_explicitly_selected_stream = False
                    self.movie_stub["season"] = s_val
                    self.movie_stub["episode"] = episode_num
                    primary_id = (self.movie_stub.get("alias_ids") or [self.movie_stub.get("id") or self.movie_stub.get("imdb_id")])[0]
                    if primary_id:
                        self.remembered_working_stream = database.get_working_stream(primary_id, s_val, episode_num)
                        self.selected_torrent = self.remembered_working_stream if self.remembered_working_stream else None
                    else:
                        self.remembered_working_stream = None
                        self.selected_torrent = None
                    if hasattr(self, 'stream_ep_title_label'):
                        this_ep_title = episode_item.get("title") or episode_item.get("name") or (f"Video {episode_num}" if self.is_channel else f"Episode {episode_num}")
                        if self.is_channel:
                            self.stream_ep_title_label.set_text(f"▶ {this_ep_title}")
                        elif self.media_type in ["series", "anime", "tv"]:
                            self.stream_ep_title_label.set_text(f"▶ S{s_val}E{episode_num}: {this_ep_title}")
                        else:
                            self.stream_ep_title_label.set_text(f"▶ {this_ep_title}")
                        self.stream_ep_title_label.set_visible(True)
                    if hasattr(self, 'episode_dropdown') and hasattr(self, 'current_episodes') and self.current_episodes:
                        ep_nums = [e.get('episode') for e in self.current_episodes]
                        if episode_num in ep_nums:
                            ep_idx = ep_nums.index(episode_num)
                            self._ignore_dropdown_changes = True
                            self.episode_dropdown.set_selected(ep_idx)
                            self._ignore_dropdown_changes = False
                    self.update_continue_btn()
                    if self.is_channel:
                        self.render_episodes_list()
                        media_title = episode_item.get("title") or episode_item.get("name") or "Video"
                        if self.window:
                            self.window.show_player_loading("Loading video...", media_title)
                        self._auto_play_on_streams_loaded = True
                        self.fetch_torrents_async(force=True)
                    else:
                        self._user_navigated_to_streams = True
                        self.sidebar_stack.set_visible_child_name("streams")
                        self.render_episodes_list()
                        self.fetch_torrents_async(force=True)
                return cb

            btn.connect("clicked", make_ep_cb(ep, ep_num))
            return btn

        batch_size = 10
        def append_batch(start_idx):
            if render_gen != getattr(self, '_ep_render_gen', 0) or getattr(self, '_destroyed', False):
                return False
            end_idx = min(start_idx + batch_size, len(filtered_eps))
            for i in range(start_idx, end_idx):
                card = build_ep_card(filtered_eps[i])
                self.episodes_list_box.append(card)
            if end_idx < len(filtered_eps):
                GLib.idle_add(append_batch, end_idx)
            return False

        append_batch(0)

    def _is_current_details_page(self):
        if self._destroyed:
            return False
        if not self.window:
            return True
        try:
            current = self.window.details_box.get_first_child()
            return current is self
        except Exception:
            return False

    def _rearm_background_fetching(self, force=False):
        """Renew abort events tripped by navigation, playback or cancellation.

        A reused details page keeps the events that cancelled its previous
        requests, so later metadata/stream fetches are dropped before they can
        populate the page. `force` additionally discards bookkeeping left by a
        superseded request (manual reload).
        """
        if force or _is_event_set(getattr(self, "page_abort_event", None)):
            self.page_abort_event = threading.Event()
        if force or _is_event_set(getattr(self, "_trailer_fast_abort", None)):
            self._trailer_fast_abort = threading.Event()
        if force or _is_event_set(getattr(self, "_live_check_abort_event", None)):
            self._live_check_abort_event = threading.Event()
        if force or _is_event_set(getattr(self, "stream_abort_event", None)):
            abort_event = getattr(self, "stream_abort_event", None)
            if abort_event:
                abort_event.set()
            self.stream_abort_event = threading.Event()
            self._fetch_gen = getattr(self, "_fetch_gen", 0) + 1
            self._fetching_streams = False
            self._active_stream_force = False
            self._background_fetch = False
            self._pending_forced_stream_refresh = False
            self._last_fetch_key = None
            self._set_provider_spinner_active(False)

    def update_sidebar_visibility(self):
        """Update visibility of the right sidebar / stream providers widget.

        When there are really no stream addons or plugins installed (and no direct
        playable streams), do not show the stream providers widget on the right of
        movie details.
        """
        if not hasattr(self, "sidebar_box"):
            return

        # Multi-item content (series, anime, channel, collections) uses the sidebar
        # to display episodes/videos. Always keep the sidebar visible for them.
        is_multi_item = (
            self.media_type in ["series", "anime", "channel"]
            or self.is_channel
            or self.is_collection
            or str(self.movie_stub.get("id", "")).startswith("ctmdb.")
            or self.movie_stub.get("type") == "collections"
            or (getattr(self, "videos", None) and len(self.videos) > 1)
        )
        if is_multi_item:
            self.sidebar_box.set_visible(True)
            return

        from . import api, database
        lookup_ids = []
        for k in ("id", "imdb_id"):
            v = self.movie_stub.get(k)
            if v and str(v) not in lookup_ids:
                lookup_ids.append(str(v))
        for a in self.movie_stub.get("alias_ids") or []:
            if a and str(a) not in lookup_ids:
                lookup_ids.append(str(a))
        primary_id = lookup_ids[0] if lookup_ids else None

        working_stream = database.get_working_stream(lookup_ids, self.selected_season, self.selected_episode) if lookup_ids else None
        cw_item = database.get_continue_watching_item(lookup_ids) if lookup_ids else None
        details = getattr(self, "movie_details", None) or {}
        has_direct_playable = bool(
            working_stream
            or (cw_item and (cw_item.get("stream_url") or cw_item.get("magnet") or cw_item.get("stream_queue")))
            or getattr(self, "torrents", None)
            or (self.movie_stub.get("stream_url") or self.movie_stub.get("magnet"))
            or (details.get("stream_url") or details.get("magnet"))
        )

        has_stream_addons = has_direct_playable or (
            api.has_stream_addons(self.media_type, primary_id, only_working=False)
            or api.has_stream_addons(self.media_type, None, only_working=False)
        )

        should_show = bool(has_stream_addons or has_direct_playable)
        self.sidebar_box.set_visible(should_show)

    def handle_addons_changed(self):
        """Drop provider-dependent state after the addon list/caches change."""
        self._rearm_background_fetching(force=True)
        self.torrents = []
        self._last_torrents_hash = None
        self.current_t_list = []
        self.selected_torrent = None
        self._stream_item_key = None
        self._last_forced_stream_item_key = None
        self._last_forced_stream_refresh_at = 0
        self.update_provider_dropdown_model()
        self.update_quality_dropdown()
        self.update_sidebar_visibility()

    def load_details_async(self, force_refresh=False):
        candidate_ids = []
        if self.movie_stub.get("imdb_id"):
            candidate_ids.append(self.movie_stub["imdb_id"])
        if self.movie_stub.get("id"):
            candidate_ids.append(self.movie_stub["id"])
        for aid in (self.movie_stub.get("alias_ids") or []):
            if aid not in candidate_ids:
                candidate_ids.append(aid)
        item_id = candidate_ids if len(candidate_ids) > 1 else (candidate_ids[0] if candidate_ids else self.movie_stub.get("id"))
        existing_poster = self.movie_stub.get("medium_cover_image") or self.movie_stub.get("poster")
        self._details_fetch_id += 1
        fetch_id = self._details_fetch_id

        # Cancel any in-flight fast trailer fetch from a previous page
        if self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        self._trailer_fast_abort = threading.Event()
        fast_abort = self._trailer_fast_abort

        print(f"[CARD CLICK Step 6] load_details_async started (force_refresh={force_refresh}) for '{item_id}'")

        # Step 1: Fetch Image & Metadata FIRST
        def fetch():
            if self._destroyed or _is_event_set(getattr(self, 'page_abort_event', None)):
                return
            from . import api
            details = api.fetch_movie_details(
                item_id,
                self.media_type,
                title=getattr(self, "catalog_title", None) or self.movie_stub.get("title"),
                use_cache=not force_refresh,
                poster=existing_poster,
                prefer_tmdb=self.media_type in ("movie", "series", "anime"),
                expected_year=self.movie_stub.get("year"),
            )
            if self._destroyed or _is_event_set(getattr(self, 'page_abort_event', None)):
                return
            if details:
                if getattr(self, "catalog_title", None):
                    details.setdefault("catalog_title", self.catalog_title)
                # Retain any rich overview/rating from movie_stub if missing from fetched details
                if not details.get("description") or details.get("description") in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
                    stub_desc = self.movie_stub.get("description") or self.movie_stub.get("overview")
                    if stub_desc and stub_desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
                        details["description"] = stub_desc
                if not details.get("imdbRating") and (self.movie_stub.get("imdbRating") or self.movie_stub.get("rating")):
                    details["imdbRating"] = self.movie_stub.get("imdbRating") or self.movie_stub.get("rating")

                poster = details.get("medium_cover_image")
                print(f"[CARD CLICK Step 7] api.fetch_movie_details completed. Poster URL: {poster}")
                def apply_details():
                    if fetch_id == self._details_fetch_id and self._is_current_details_page() and not _is_event_set(getattr(self, 'page_abort_event', None)):
                        from . import database, api
                        if database.is_adult_content_hidden() and (api.is_adult_item(details) or api.is_adult_item(self.movie_stub) or api.is_content_filtered(details) or api.is_content_filtered(self.movie_stub)):
                            self._lockdown_filtered_content(badge=details.get("certification"))
                            return False
                        # Step 1 UI build (Metadata and Images displayed)
                        self.build_ui(details, is_refresh=True)
                        # Step 2: Now resolve trailer YouTube URL & direct stream
                        tr = api.extract_trailer_id(details) or (api.extract_trailer_id(self.movie_stub) if hasattr(self, "movie_stub") else None)
                        if tr:
                            self._apply_trailer_url(tr, fetch_id)
                        else:
                            trailer_lookup_id = item_id
                            if str(details.get("metadata_source", "")).lower() == "tmdb" and details.get("tmdb_id"):
                                trailer_lookup_id = f"tmdb:{details['tmdb_id']}"
                            self._start_fast_trailer_fetch(trailer_lookup_id, fetch_id, fast_abort)
                        # Step 3: Automatically fetch/revalidate streams for active movie or series episode
                        if self.media_type not in ["series", "anime", "tv"] or self.sidebar_stack.get_visible_child_name() == "streams" or getattr(self, '_user_navigated_to_streams', False):
                            print(
                                f"[STREAM DEBUG] details refresh triggers stream lookup media={self.media_type!r} "
                                f"sidebar={self.sidebar_stack.get_visible_child_name()!r} "
                                f"user_navigated={getattr(self, '_user_navigated_to_streams', False)}"
                            )
                            self.fetch_torrents_async(force=False)
                        else:
                            print(
                                f"[STREAM DEBUG] details refresh does not trigger stream lookup media={self.media_type!r} "
                                f"sidebar={self.sidebar_stack.get_visible_child_name()!r} "
                                f"user_navigated={getattr(self, '_user_navigated_to_streams', False)}"
                            )
                    return False
                GLib.idle_add(apply_details)

                # Fetch TMDB credits (Cast & Crew) and Production / Networks
                def fetch_credits():
                    if self._destroyed or _is_event_set(getattr(self, 'page_abort_event', None)):
                        return
                    try:
                        from .tmdb_helper import fetch_credits_and_companies
                        c_id = details.get("id") or item_id
                        if str(details.get("metadata_source", "")).lower() == "tmdb" and details.get("tmdb_id"):
                            c_id = f"tmdb:{details['tmdb_id']}"
                        c_title = details.get("title") or self.movie_stub.get("title")
                        cc = fetch_credits_and_companies(c_id, self.media_type, title=c_title)
                        if self._destroyed or _is_event_set(getattr(self, 'page_abort_event', None)):
                            return
                        if cc and (cc.get("cast") or cc.get("crew") or cc.get("production_companies") or cc.get("networks")):
                            details["credits_data"] = cc
                            def apply_credits():
                                if fetch_id == self._details_fetch_id and self._is_current_details_page() and not _is_event_set(getattr(self, 'page_abort_event', None)):
                                    self.render_cast_and_production(cc)
                                return False
                            GLib.idle_add(apply_credits)
                    except Exception as e:
                        print(f"[CREDITS] Failed to fetch credits: {e}")

                threading.Thread(target=fetch_credits, daemon=True).start()
            else:
                print(f"[CARD CLICK Step 7 WARNING] api.fetch_movie_details returned None for '{item_id}'")
                from . import database, api
                is_safe_blocked = database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_content_filtered({"id": item_id}))
                def try_fast_trailer():
                    if fetch_id == self._details_fetch_id and self._is_current_details_page():
                        if is_safe_blocked:
                            self._lockdown_filtered_content()
                        else:
                            self._start_fast_trailer_fetch(item_id, fetch_id, fast_abort)
                    return False
                GLib.idle_add(try_fast_trailer)

        threading.Thread(target=fetch, daemon=True).start()

    def _lockdown_filtered_content(self, badge=None):
        self._is_content_filtered = True
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()
        self._fetching_streams = False
        self.torrents = []
        self._last_torrents_hash = None
        self.current_t_list = []
        self.selected_torrent = None
        if hasattr(self, "continue_btn") and self.continue_btn:
            self.continue_btn.set_visible(False)
            self.continue_btn.set_sensitive(False)
        if hasattr(self, "trailer_btn") and self.trailer_btn:
            self.trailer_btn.set_visible(False)
            self.trailer_btn.set_sensitive(False)
        if hasattr(self, "play_next_check") and self.play_next_check:
            self.play_next_check.set_visible(False)
        if hasattr(self, "season_nav_box") and self.season_nav_box:
            self.season_nav_box.set_visible(False)
        if hasattr(self, "backdrop_pic") and self.backdrop_pic:
            self.backdrop_pic.set_visible(False)
        if hasattr(self, "title_label") and self.title_label:
            self.title_label.set_text(_("Content Filtered"))
        from . import database
        if database.is_kids_safe_mode():
            det = getattr(self, "movie_details", {}) or {}
            sub_badge = badge or det.get("certification") or self.movie_stub.get("certification") or ""
            cert_txt = f" (Rated {sub_badge})" if sub_badge else ""
            if hasattr(self, "desc_label") and self.desc_label:
                self.desc_label.set_text(_(f"This content{cert_txt} is filtered because 'Kids Safe Mode (Under 16)' is enabled in Preferences."))
            if hasattr(self, "meta_label") and self.meta_label:
                self.meta_label.set_text(_("Mature Content Filtered (Kids Safe Mode)"))
        else:
            if hasattr(self, "desc_label") and self.desc_label:
                self.desc_label.set_text(_("This content is filtered because 'Hide 18+ / Explicit Content' is enabled in Preferences."))
            if hasattr(self, "meta_label") and self.meta_label:
                self.meta_label.set_text(_("18+ / Explicit Content Blocked"))
        if hasattr(self, "streams_list_box") and self.streams_list_box:
            self.render_streams_list()

    def _start_fast_trailer_fetch(self, item_id, fetch_id, abort_event):
        """Query trailer-capable addons for a trailer ytId after metadata is loaded."""
        if getattr(self, "trailer_url", None):
            return

        def _fast_fetch():
            from . import api
            yt_id = api.fetch_trailer_link_fast(item_id, self.media_type, abort_event=abort_event)
            if yt_id and not _is_event_set(abort_event):
                GLib.idle_add(self._apply_trailer_url, yt_id, fetch_id)

        threading.Thread(target=_fast_fetch, daemon=True).start()

    def _apply_trailer_url(self, yt_id, fetch_id=None):
        """
        Safely apply a discovered trailer URL to the button and start background stream pre-resolution.
        Guards against stale results from old pages via fetch_id check.
        """
        if not yt_id:
            return False
        if fetch_id is not None and fetch_id != getattr(self, "_details_fetch_id", 0):
            return False  # Stale result from a previous page
        if not self._is_current_details_page():
            return False
        if getattr(self, "_destroyed", False):
            return False

        clean_yt = str(yt_id).strip()
        self.trailer_url = clean_yt

        if hasattr(self, "trailer_btn") and self.trailer_btn:
            self._trailer_signal_gen += 1
            cur_gen = self._trailer_signal_gen

            if hasattr(self, "_trailer_btn_hid") and self._trailer_btn_hid:
                try:
                    self.trailer_btn.disconnect(self._trailer_btn_hid)
                except Exception:
                    pass
                self._trailer_btn_hid = None

            self.reset_trailer_btn_ui()
            self.trailer_btn.set_sensitive(True)

            def _on_trailer_btn_clicked(btn):
                if self._trailer_signal_gen != cur_gen:
                    return
                self.on_trailer_clicked()

            self._trailer_btn_hid = self.trailer_btn.connect("clicked", _on_trailer_btn_clicked)

        return False

    def _setup_share_actions(self):
        """Register the share.* actions; they read self.movie_details when run."""
        group = Gio.SimpleActionGroup()

        def current():
            return getattr(self, "movie_details", None) or self.movie_stub or {}

        def on_open(_action, param):
            from . import share_links
            url = share_links.share_url(param.get_string(), current(), self.media_type)
            if url:
                open_uri(url, self.window)

        def copy_action(name, build, message):
            def on_copy(*_):
                value = build(current(), self.media_type)
                if not value:
                    return
                try:
                    Gdk.Display.get_default().get_clipboard().set(value)
                    if self.window and hasattr(self.window, "_show_toast"):
                        self.window._show_toast(message, timeout=2)
                except Exception as e:
                    print(f"Failed to copy to clipboard: {e}")
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", on_copy)
            group.add_action(act)

        open_act = Gio.SimpleAction.new("open", GLib.VariantType.new("s"))
        open_act.connect("activate", on_open)
        group.add_action(open_act)

        from . import share_links
        copy_action("copy-text", share_links.share_text, _("Message copied"))
        copy_action("copy-imdb", share_links.imdb_link, _("IMDb link copied"))
        copy_action("copy-tmdb", share_links.tmdb_link, _("TMDB link copied"))
        copy_action("copy-stremio", share_links.stremio_link, _("Stremio link copied"))
        copy_action("copy-stremio-app", share_links.stremio_app_link, _("Stremio app link copied"))
        copy_action("copy-nuvio", share_links.nuvio_link, _("Nuvio link copied"))
        self.insert_action_group("share", group)

    def _update_share_menu(self, details):
        """A "Share via" submenu and Copy Message, then one copy entry per link."""
        from . import share_links
        mt = self.media_type
        has_link = bool(share_links.item_link(details, mt))

        services = Gio.Menu()
        for target, label in share_links.SHARE_TARGETS:
            if target in ("facebook", "reddit") and not has_link:
                continue
            item = Gio.MenuItem.new(_(label), None)
            item.set_action_and_target_value("share.open", GLib.Variant.new_string(target))
            services.append_item(item)

        top = Gio.Menu()
        top.append_submenu(_("Share via"), services)
        top.append(_("Copy Message"), "share.copy-text")

        copies = Gio.Menu()
        if share_links.imdb_link(details, mt):
            copies.append(_("Copy IMDb"), "share.copy-imdb")
        if share_links.tmdb_link(details, mt):
            copies.append(_("Copy TMDB"), "share.copy-tmdb")
        if share_links.stremio_link(details, mt):
            stremio = Gio.Menu()
            stremio.append(_("Web Link"), "share.copy-stremio")
            stremio.append(_("App Link (stremio://)"), "share.copy-stremio-app")
            copies.append_submenu(_("Copy Stremio Link"), stremio)
        if share_links.nuvio_link(details, mt):
            copies.append(_("Copy Nuvio Link"), "share.copy-nuvio")

        menu = Gio.Menu()
        menu.append_section(None, top)
        if copies.get_n_items():
            menu.append_section(None, copies)
        self.share_btn.set_menu_model(menu)

    def toggle_favorite(self, details):
        from . import database
        if database.is_favorite(details):
            database.remove_favorite(details)
            self.detail_fav_btn.set_tooltip_text("Add to Favorites")
            self.detail_fav_btn.set_icon_name("non-starred-symbolic")
        else:
            item_id = details.get("id") or details.get("imdb_id")
            imdb_id = details.get("imdb_id") or (item_id if str(item_id).startswith("tt") else None)
            database.add_favorite({
                "id": item_id,
                "imdb_id": imdb_id or item_id,
                "title": details.get("title") or details.get("name"),
                "year": details.get("year"),
                "medium_cover_image": details.get("medium_cover_image") or details.get("poster"),
                "type": self.media_type
            })
            self.detail_fav_btn.set_tooltip_text("Remove from Favorites")
            self.detail_fav_btn.set_icon_name("starred-symbolic")

    def toggle_watched(self, details):
        from . import database
        if database.is_watched(details):
            database.remove_watched(details)
            self.detail_seen_btn.set_tooltip_text("Mark as Seen")
            self.detail_seen_btn.set_icon_name("eye-closed-symbolic")
        else:
            item_id = details.get("id") or details.get("imdb_id")
            imdb_id = details.get("imdb_id") or (item_id if str(item_id).startswith("tt") else None)
            database.add_watched({
                "id": item_id,
                "imdb_id": imdb_id or item_id,
                "title": details.get("title") or details.get("name"),
                "year": details.get("year"),
                "medium_cover_image": details.get("medium_cover_image") or details.get("poster"),
                "type": self.media_type
            })
            self.detail_seen_btn.set_tooltip_text("Marked as Seen")
            self.detail_seen_btn.set_icon_name("eye-open-negative-filled-symbolic")

    def update_continue_btn(self, details=None):
        from . import database, api
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(details or getattr(self, "movie_details", {})) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(details or getattr(self, "movie_details", {})))):
            if hasattr(self, "continue_btn") and self.continue_btn:
                self.continue_btn.set_visible(False)
                self.continue_btn.set_sensitive(False)
            return
        ids_to_check = []
        if self.movie_stub.get("alias_ids"):
            for a_id in self.movie_stub["alias_ids"]:
                if a_id and str(a_id) not in ids_to_check:
                    ids_to_check.append(str(a_id))
        for k in ["id", "imdb_id"]:
            val = self.movie_stub.get(k)
            if val and str(val) not in ids_to_check:
                ids_to_check.append(str(val))
        if details:
            for k in ["id", "imdb_id"]:
                val = details.get(k)
                if val and str(val) not in ids_to_check:
                    ids_to_check.append(str(val))

        primary_id = ids_to_check[0] if ids_to_check else None

        if (self.is_collection or str(primary_id).startswith("ctmdb.")) and hasattr(self, "videos") and self.videos:
            for v in self.videos:
                v_id = v.get("id")
                if v_id and str(v_id) not in ids_to_check:
                    ids_to_check.append(str(v_id))

        cw_item = database.get_continue_watching_item(ids_to_check)
        if not cw_item and (self.movie_stub.get("stream_queue") or self.movie_stub.get("stream_url") or float(self.movie_stub.get("position") or 0) > 0):
            cw_item = self.movie_stub

        # Auto-sync/restore to Continue Watching if user previously watched this series/movie
        if not cw_item and primary_id and self.media_type in ["series", "anime", "tv"]:
            saved_s = getattr(self, "selected_season", None) or database.get_setting(f"last_s_{primary_id}", 1) or 1
            saved_ep = getattr(self, "selected_episode", None) or database.get_setting(f"last_ep_{primary_id}_{saved_s}", None)
            # Older builds wrote last_s/last_ep when the user only changed a
            # dropdown. Do not turn that selection into a Continue Watching
            # record unless a stream was saved for the exact episode.
            playback_stream = database.get_working_stream(primary_id, saved_s, saved_ep) if saved_ep is not None else None
            if saved_ep is not None and playback_stream:
                ep_val = saved_ep if saved_ep is not None else 1
                det = details or getattr(self, "movie_details", {}) or {}
                cov = det.get("medium_cover_image") or self.movie_stub.get("medium_cover_image") or det.get("poster") or self.movie_stub.get("poster")
                m_title = det.get("title") or self.movie_stub.get("title") or self.movie_stub.get("name") or "Unknown"
                import re
                base_t = re.sub(r'\s*\(S\d+E\d+\)', '', m_title).strip()
                import time as _time
                cw_item = {
                    "id": primary_id,
                    "imdb_id": primary_id,
                    "title": base_t,
                    "type": self.media_type,
                    "medium_cover_image": cov,
                    "season": saved_s,
                    "episode": ep_val,
                    "position": 0.0,
                    "progress": 0.0,
                    "duration": 0.0,
                    "stream_title": f"{base_t} (S{saved_s:02d}E{ep_val:02d})",
                    "last_watched": int(_time.time()),
                }
                cw_item["selected_torrent"] = playback_stream
                database.save_continue_watching_async(cw_item)
                ms = getattr(self.window, "main_stack", None) if hasattr(self, "window") and self.window else None
                if ms and hasattr(ms, "get_visible_child_name") and ms.get_visible_child_name() == "library" and hasattr(self.window, "_update_continue_watching_section"):
                    GLib.idle_add(self.window._update_continue_watching_section)

        working_stream = getattr(self, "remembered_working_stream", None)
        if not working_stream and (primary_id or ids_to_check):
            lookup_ids = ids_to_check if ids_to_check else primary_id
            working_stream = database.get_working_stream(lookup_ids, getattr(self, "selected_season", None), getattr(self, "selected_episode", None))
            if working_stream:
                self.remembered_working_stream = working_stream
                if not getattr(self, "selected_torrent", None):
                    self.selected_torrent = working_stream

        # Disconnect existing click handler if any
        if hasattr(self, '_continue_btn_hid') and self._continue_btn_hid:
            try:
                self.continue_btn.disconnect(self._continue_btn_hid)
            except Exception:
                pass
            self._continue_btn_hid = None

        has_progress = False
        if cw_item:
            pos = float(cw_item.get("position") or 0.0)
            if pos > 0 or cw_item.get("stream_url") or cw_item.get("magnet") or cw_item.get("stream_queue") or cw_item.get("season") is not None or cw_item.get("episode") is not None:
                has_progress = True
            elif working_stream:
                has_progress = True
        elif working_stream:
            has_progress = True

        has_direct_playable = bool(
            working_stream
            or has_progress
            or (self.movie_stub.get("stream_url") or self.movie_stub.get("magnet"))
            or (details and (details.get("stream_url") or details.get("magnet")))
            or getattr(self, "torrents", None)
        )
        has_stream_provider = has_direct_playable or (
            api.has_stream_addons(self.media_type, primary_id, only_working=False)
            or api.has_stream_addons(self.media_type, None, only_working=False)
        )

        if not has_stream_provider and not has_direct_playable:
            self.continue_btn.set_visible(False)
            return

        sel_season = getattr(self, "selected_season", None)
        sel_episode = getattr(self, "selected_episode", None)

        if self.media_type in ["series", "anime", "tv"] and not self.is_channel:
            cw_s = (cw_item or {}).get("season")
            cw_e = (cw_item or {}).get("episode")
            cw_pos = float((cw_item or {}).get("position") or 0.0)
            cw_dur = float((cw_item or {}).get("duration") or 0.0)

            s_label = sel_season if sel_season is not None else (cw_s if cw_s is not None else 1)
            e_label = sel_episode if sel_episode is not None else (cw_e if cw_e is not None else 1)

            is_matching_cw = (cw_s is not None and cw_e is not None and cw_s == s_label and cw_e == e_label and cw_pos > 0)
            
            lbl_parts = []
            if is_matching_cw:
                lbl_parts.append("Continue")
                lbl_parts.append(f"S{s_label}:E{e_label}")
                if cw_dur > cw_pos and cw_pos > 0:
                    rem_mins = int((cw_dur - cw_pos) / 60)
                    if rem_mins > 0:
                        lbl_parts.append(f"({rem_mins}m left)")
                self.continue_btn.set_tooltip_text("Continue Watching")
            else:
                lbl_parts.append("Play")
                lbl_parts.append(f"S{s_label}:E{e_label}")
                self.continue_btn.set_tooltip_text(f"Play Season {s_label} Episode {e_label}")

            lbl_text = " ".join(lbl_parts)
            self.continue_label.set_text(lbl_text)
            self.continue_btn.set_visible(True)

            def on_continue_clicked(btn):
                self.on_watch_clicked(btn)

            self._continue_btn_hid = self.continue_btn.connect("clicked", on_continue_clicked)
        elif self.is_collection or self.is_channel:
            if cw_item and hasattr(self, 'videos') and self.videos:
                cw_id = str(cw_item.get("id") or cw_item.get("imdb_id") or "")
                matching_v = next((v for v in self.videos if str(v.get("id") or v.get("imdb_id") or "") == cw_id), None)
                if matching_v:
                    self.selected_video = matching_v
            if not getattr(self, 'selected_video', None) and hasattr(self, 'current_episodes') and self.current_episodes:
                self.selected_video = self.current_episodes[0]
            sel_v = getattr(self, 'selected_video', None)
            v_title = sel_v.get("title") if isinstance(sel_v, dict) else None
            pos = float((cw_item or {}).get("position") or 0.0)
            dur = float((cw_item or {}).get("duration") or 0.0)
            if pos > 0:
                lbl_parts = ["Continue"]
                if v_title:
                    lbl_parts.append(v_title)
                if dur > pos:
                    rem_mins = int((dur - pos) / 60)
                    if rem_mins > 0:
                        lbl_parts.append(f"({rem_mins}m left)")
                self.continue_label.set_text(" ".join(lbl_parts))
                self.continue_btn.set_tooltip_text("Continue Watching")
            elif self.is_channel:
                self.continue_label.set_text(_("Watch"))
                self.continue_btn.set_tooltip_text(_("Watch Live TV"))
            else:
                lbl_text = f"Play {v_title}" if v_title else "Play"
                self.continue_label.set_text(lbl_text)
                self.continue_btn.set_tooltip_text(lbl_text)
            self.continue_btn.set_visible(True)

            def on_play_clicked(btn):
                self.on_watch_clicked(btn)

            self._continue_btn_hid = self.continue_btn.connect("clicked", on_play_clicked)
        else:
            pos = float((cw_item or {}).get("position") or 0.0)
            dur = float((cw_item or {}).get("duration") or 0.0)
            if pos > 0:
                lbl_parts = ["Continue"]
                if dur > pos:
                    rem_mins = int((dur - pos) / 60)
                    if rem_mins > 0:
                        lbl_parts.append(f"({rem_mins}m left)")
                self.continue_label.set_text(" ".join(lbl_parts))
                self.continue_btn.set_tooltip_text("Continue Watching")
            else:
                self.continue_label.set_text("Play")
                self.continue_btn.set_tooltip_text("Play Movie")
            self.continue_btn.set_visible(True)

            def on_play_clicked(btn):
                self.on_watch_clicked(btn)

            self._continue_btn_hid = self.continue_btn.connect("clicked", on_play_clicked)

    def build_ui(self, details, is_refresh=False):
        if not details: return
        self.movie_details = details
        from . import database, api
        if database.is_adult_content_hidden() and (api.is_adult_item(details) or api.is_adult_item(self.movie_stub) or api.is_content_filtered(details) or api.is_content_filtered(self.movie_stub)):
            self._lockdown_filtered_content(badge=details.get("certification"))
            return
        if details.get("type"):
            self.media_type = details["type"]
        resolved_id = details.get("id") or details.get("imdb_id")
        if resolved_id and str(resolved_id).startswith("tt"):
            self.movie_stub["imdb_id"] = resolved_id
            alias_ids = self.movie_stub.get("alias_ids") or []
            if isinstance(alias_ids, list):
                if resolved_id not in alias_ids:
                    alias_ids.insert(0, resolved_id)
                self.movie_stub["alias_ids"] = alias_ids
        item_id = details.get("id") or self.movie_stub.get("id")
        print(f"[CARD CLICK Step 8] build_ui() running for '{item_id}'")
        if details.get("videos"):
            self.videos = details.get("videos")
        from . import database
        from .movie_widget import load_image_into_picture

        if details.get("background"):
            load_image_into_picture(details.get("background"), self.backdrop_pic, is_priority=True)
            
        cover = self.movie_stub.get("medium_cover_image") or self.movie_stub.get("poster")
        if not cover:
            from . import database
            cached = database.get_cached_metadata(self.movie_stub.get("id"))
            if cached and cached.get("medium_cover_image"):
                cover = cached["medium_cover_image"]
        if not cover:
            cover = details.get("medium_cover_image")
            
        print(f"[CARD CLICK Step 8a] Cover resolved to: '{cover}'")
            
        if cover:
            details["medium_cover_image"] = cover
            if cover != getattr(self, "_loaded_poster_url", None):
                self._loaded_poster_url = cover
                print(f"[CARD CLICK Step 8b] Calling load_image_into_picture for poster: {cover}")
                def on_poster_error():
                    print(f"[CARD CLICK Step 8c ERROR] Poster load failed for '{cover}'. Triggering fetch_fallback_poster.")
                    from .movie_widget import fetch_fallback_poster
                    fetch_fallback_poster(details.get("id") or self.movie_stub.get("id"), self.media_type, self.poster, details.get("title") or self.movie_stub.get("title"), width=360, height=540, is_priority=True)
                load_image_into_picture(cover, self.poster, width=360, height=540, on_error=on_poster_error, is_priority=True)
        else:
            print(f"[CARD CLICK Step 8c] Cover is empty. Triggering fetch_fallback_poster.")
            from .movie_widget import fetch_fallback_poster
            fetch_fallback_poster(details.get("id") or self.movie_stub.get("id"), self.media_type, self.poster, details.get("title") or self.movie_stub.get("title"), width=360, height=540, is_priority=True)
            
        d_title = details.get("title", "")
        self.title_label.set_text(d_title)

        # Disconnect any previously connected signal handlers before reconnecting
        # to avoid duplicate callbacks when build_ui() is called a second time.
        for attr in ('_copy_btn_hid', '_g_btn_hid', '_imdb_btn_hid',
                     '_fav_btn_hid', '_seen_btn_hid', '_trailer_btn_hid',
                     '_continue_btn_hid', '_ep_dropdown_hid', '_season_dropdown_hid'):
            hid = getattr(self, attr, None)
            if hid:
                try:
                    btn_map = {
                        '_copy_btn_hid': self.copy_btn,
                        '_g_btn_hid': self.g_btn,
                        '_imdb_btn_hid': self.imdb_btn,
                        '_fav_btn_hid': self.detail_fav_btn,
                        '_seen_btn_hid': self.detail_seen_btn,
                        '_trailer_btn_hid': self.trailer_btn,
                        '_continue_btn_hid': self.continue_btn,
                        '_ep_dropdown_hid': self.episode_dropdown,
                        '_season_dropdown_hid': self.season_dropdown,
                    }[attr]
                    btn_map.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, None)

        def on_copy_clicked(btn):
            try:
                clipboard = Gdk.Display.get_default().get_clipboard()
                clipboard.set(details.get("title", ""))
            except Exception as e:
                print(f"Failed to copy to clipboard: {e}")
        self._copy_btn_hid = self.copy_btn.connect("clicked", on_copy_clicked)
        
        def on_g_clicked(btn):
            import urllib.parse
            title = details.get("title", "")
            year = details.get("year", "")
            query = f'"{title}" {year} watch online stream' if year else f'"{title}" watch online stream'
            open_uri(f"https://www.google.com/search?q={urllib.parse.quote(query)}", self.window)
        self._g_btn_hid = self.g_btn.connect("clicked", on_g_clicked)
        self._update_share_menu(details)
        
        meta_parts = []
        if details.get("year"):
            meta_parts.append(str(details.get("year")))
        if details.get("certification"):
            meta_parts.append(f"[{details.get('certification')}]")
        if details.get("runtime"):
            meta_parts.append(str(details.get("runtime")))
        g_val = details.get("genre")
        if isinstance(g_val, (list, tuple, set)):
            g_val = ", ".join(str(g).strip() for g in g_val if g)
        elif g_val is not None:
            g_val = str(g_val).strip()
        if not g_val and details.get("genres"):
            genres_list = details.get("genres")
            if isinstance(genres_list, (list, tuple, set)):
                g_val = ", ".join(str(g).strip() for g in genres_list if g)
            else:
                g_val = str(genres_list).strip()
        lang = details.get("language")
        if lang and str(lang).strip().lower() != "english":
            lang_clean = str(lang).strip()
            if g_val:
                g_parts = [x.strip() for x in g_val.split(",") if x.strip()]
                if not any(x.lower() == lang_clean.lower() for x in g_parts):
                    g_val = f"{lang_clean}, {g_val}"
            else:
                g_val = lang_clean
        if g_val:
            meta_parts.append(str(g_val))
            
        meta_str = " • ".join(meta_parts) if meta_parts else f"{details.get('year', '')} • {details.get('runtime', '')} • {details.get('genre', '')}"
        self.meta_label.set_text(meta_str)
        
        imdb_id = details.get("imdb_id") or details.get("id")
        tmdb_id = details.get("tmdb_id")
        tmdb_metadata = str(details.get("metadata_source", "")).lower() == "tmdb" and bool(tmdb_id)
        rating_source = details.get("rating_source") or ("TMDB" if tmdb_metadata else "IMDb")
        rating_uses_tmdb = rating_source == "TMDB" and bool(tmdb_id)
        rating_page_id = tmdb_id if rating_uses_tmdb else imdb_id
        rating_page_url = None
        if rating_page_id:
            if rating_uses_tmdb:
                tmdb_kind = "tv" if self.media_type in ("series", "anime", "tv") else "movie"
                rating_page_url = f"https://www.themoviedb.org/{tmdb_kind}/{rating_page_id}"
            else:
                rating_page_url = f"https://www.imdb.com/title/{rating_page_id}/"
        imdb_rating = details.get("imdbRating") or details.get("rating") or details.get("vote_average") or ""
        if imdb_rating:
            try:
                if isinstance(imdb_rating, float) or (isinstance(imdb_rating, str) and "." in imdb_rating):
                    imdb_rating = f"{float(imdb_rating):.1f}"
            except Exception:
                pass
        if rating_page_url and imdb_rating:
            self.imdb_btn.set_label(f"{rating_source} {imdb_rating}")
            self.imdb_btn.set_visible(True)
            self.meta_dot.set_visible(True)
            def on_rating_clicked(btn):
                open_uri(rating_page_url, self.window)
            self._imdb_btn_hid = self.imdb_btn.connect("clicked", on_rating_clicked)
        elif rating_page_url:
            self.imdb_btn.set_label(rating_source)
            self.imdb_btn.set_visible(True)
            self.meta_dot.set_visible(True)
            def on_rating_clicked(btn):
                open_uri(rating_page_url, self.window)
            self._imdb_btn_hid = self.imdb_btn.connect("clicked", on_rating_clicked)
        else:
            self.imdb_btn.set_visible(False)
            self.meta_dot.set_visible(False)
            
        cat_name = details.get("catalog_name") or self.movie_stub.get("catalog_name")
        addon_name = details.get("addon_name") or self.movie_stub.get("addon_name")
        if not addon_name:
            m_url = details.get("manifest_url") or self.movie_stub.get("manifest_url")
            if m_url:
                for a in database.get_addons():
                    if a.get("manifest_url") == m_url:
                        addon_name = a.get("name")
                        break

        if hasattr(self, "catalog_source_label"):
            if addon_name and cat_name:
                self.catalog_source_label.set_text(f"📦 Catalog: {addon_name} · {cat_name}")
                self.catalog_source_label.set_visible(True)
            elif addon_name:
                self.catalog_source_label.set_text(f"📦 Addon: {addon_name}")
                self.catalog_source_label.set_visible(True)
            elif cat_name:
                self.catalog_source_label.set_text(f"📦 Catalog: {cat_name}")
                self.catalog_source_label.set_visible(True)
            else:
                self.catalog_source_label.set_visible(False)

        new_desc = str(details.get("description") or details.get("overview") or "").strip()
        current_desc = self.desc_label.get_text().strip() if hasattr(self, "desc_label") and self.desc_label else ""
        if not current_desc or current_desc in ("Loading...", "No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
            self.desc_label.set_text(new_desc)
        elif new_desc and (not current_desc or (len(current_desc) < 30 and len(new_desc) > len(current_desc))):
            self.desc_label.set_text(new_desc)
        
        cast_str = ", ".join(details.get("cast", []))
        if cast_str and not self.cast_section_box.get_visible():
            self.cast_label.set_text(f"Cast: {cast_str}")
            self.cast_label.set_visible(True)
        else:
            self.cast_label.set_visible(False)

        if details.get("credits_data"):
            self.render_cast_and_production(details["credits_data"])
            
        if database.is_favorite(details):
            self.detail_fav_btn.set_icon_name("starred-symbolic")
            self.detail_fav_btn.set_tooltip_text("Remove from Favorites")
        else:
            self.detail_fav_btn.set_icon_name("non-starred-symbolic")
            self.detail_fav_btn.set_tooltip_text("Add to Favorites")
        self._fav_btn_hid = self.detail_fav_btn.connect("clicked", lambda x: self.toggle_favorite(details))

        if database.is_watched(details):
            self.detail_seen_btn.set_icon_name("eye-open-negative-filled-symbolic")
            self.detail_seen_btn.set_tooltip_text("Marked as Seen")
        else:
            self.detail_seen_btn.set_icon_name("eye-closed-symbolic")
            self.detail_seen_btn.set_tooltip_text("Mark as Seen")
        self._seen_btn_hid = self.detail_seen_btn.connect("clicked", lambda x: self.toggle_watched(details))

        self.update_continue_btn(details)

        from . import api
        trailer_url = api.extract_trailer_id(details) or (api.extract_trailer_id(self.movie_stub) if hasattr(self, "movie_stub") else None)
        if trailer_url and not self.is_channel:
            self._apply_trailer_url(trailer_url, self._details_fetch_id)
        elif not getattr(self, "trailer_url", None) or self.is_channel:
            self.trailer_url = None
            self.reset_trailer_btn_ui()
            self.trailer_btn.set_sensitive(False)
        if hasattr(self, 'trailer_btn'):
            self.trailer_btn.set_visible(not self.is_channel)

        if hasattr(self, 'play_next_check'):
            has_multiple_eps = self.media_type in ["series", "anime", "channel"] or self.is_channel or (bool(details.get("videos")) and len(details.get("videos", [])) > 1)
            self.play_next_check.set_visible(has_multiple_eps)
            if self.is_channel:
                self.play_next_check.set_label("Play Next Video")
            elif self.media_type not in ["series", "anime"] and has_multiple_eps:
                self.play_next_check.set_label("Play Next Movie")
            else:
                self.play_next_check.set_label("Play Next Ep")
        
        if details.get("videos") and len(details.get("videos", [])) > 0:
            videos = details.get("videos")
            self.videos = videos
            has_multiple = len(videos) > 1 or self.media_type in ["series", "anime", "channel"] or self.is_channel or self.is_collection

            self.stream_back_btn.set_visible(has_multiple)
            if self.is_channel:
                self.stream_back_btn.set_tooltip_text("Back to Videos")
            elif self.media_type in ["series", "anime"]:
                self.stream_back_btn.set_tooltip_text("Back to Episodes")
            else:
                self.stream_back_btn.set_tooltip_text("Back to Movies")
            if has_multiple and not getattr(self, '_user_navigated_to_streams', False):
                self.sidebar_stack.set_visible_child_name("episodes")
            else:
                self.sidebar_stack.set_visible_child_name("streams")

            if hasattr(self, 'ep_search_entry'):
                if self.is_channel:
                    self.ep_search_entry.set_placeholder_text("Search videos...")
                elif self.media_type in ["series", "anime"]:
                    self.ep_search_entry.set_placeholder_text("Search videos / episodes...")
                else:
                    self.ep_search_entry.set_placeholder_text("Search movies in collection...")

            if hasattr(self, 'row2_box'):
                self.row2_box.set_visible(True)

            seasons = sorted(list(set([
                v.get("season") if v.get("season") is not None else 1
                for v in videos
            ])))
            if not seasons:
                seasons = [1]
            self.seasons = seasons

            show_seasons = not self.is_channel and (len(self.seasons) > 1 or self.media_type in ["series", "anime"])
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(show_seasons)
            self.season_dropdown.set_model(Gtk.StringList.new([("Specials" if s == 0 else f"Season {s}") for s in self.seasons]))
            self.season_dropdown.set_visible(show_seasons)
            
            self._ignore_dropdown_changes = False
            item_id = self.movie_stub.get("id")
            from . import database

            # Restore only a real playback position. `last_s_*` and
            # `last_ep_*` were historically updated by dropdown changes, so
            # those settings alone cannot distinguish playback from browsing.
            resume_ids = list(dict.fromkeys(
                str(value) for value in (
                    list(self.movie_stub.get("alias_ids") or [])
                    + [self.movie_stub.get("imdb_id"), item_id]
                ) if value
            ))
            explicit_s = self.movie_stub.get("season")
            explicit_ep = self.movie_stub.get("episode")
            if explicit_s is not None and explicit_ep is not None and not getattr(self, "_user_selected_episode", False):
                self.selected_season = explicit_s
                self.selected_episode = explicit_ep
                self._preferred_series_season = explicit_s
                self._preferred_series_episode = explicit_ep
                print(f"[SERIES DEBUG] restoring explicit season/episode S{explicit_s}E{explicit_ep} for {resume_ids[0] if resume_ids else item_id}")
            else:
                resume_item = (
                    None if getattr(self, "_user_selected_episode", False)
                    else database.get_continue_watching_item(resume_ids)
                )
                if resume_item:
                    resume_season = resume_item.get("season")
                    resume_episode = resume_item.get("episode")
                    resume_position = float(resume_item.get("position") or 0)
                    is_cw = any(
                        database._continue_watching_item_ids(cw).intersection(resume_ids)
                        for cw in database.get_continue_watching()
                    )
                    if resume_season is not None and resume_episode is not None and (
                        # Restore genuine playback position (> 5s) or explicit Continue Watching row (e.g. advanced next ep)
                        resume_position > 5.0 or is_cw
                    ):
                        self.selected_season = resume_season
                        self.selected_episode = resume_episode
                        self._preferred_series_season = resume_season
                        self._preferred_series_episode = resume_episode
                        print(f"[SERIES DEBUG] restoring playback position S{resume_season}E{resume_episode} for {resume_ids[0] if resume_ids else item_id}")
                    else:
                        print(f"[SERIES DEBUG] ignoring Continue Watching entry without playback evidence for {resume_ids[0] if resume_ids else item_id}")
            if not hasattr(self, "_preferred_series_season"):
                self._preferred_series_season = 1
                self._preferred_series_episode = None
            
            def on_episode_changed(dropdown, *args):
                if getattr(self, '_ignore_dropdown_changes', False): return
                idx = dropdown.get_selected()
                if idx == Gtk.INVALID_LIST_POSITION: return
                if hasattr(self, 'current_episodes') and idx < len(self.current_episodes):
                    self.selected_video = self.current_episodes[idx]
                    self.selected_episode = self.selected_video.get("episode")
                    self.movie_stub["episode"] = self.selected_episode
                    s_val = getattr(self, 'selected_season', 1)
                    self.movie_stub["season"] = s_val
                    if not getattr(self, "_building_series_dropdowns", False):
                        self._preferred_series_season = s_val
                        self._preferred_series_episode = self.selected_episode
                        self._user_selected_episode = True
                        self._user_explicitly_selected_stream = False
                    primary_id = (self.movie_stub.get("alias_ids") or [self.movie_stub.get("id") or self.movie_stub.get("imdb_id")])[0]
                    self.remembered_working_stream = database.get_working_stream(primary_id, getattr(self, 'selected_season', None), self.selected_episode)
                    if self.remembered_working_stream:
                        self.selected_torrent = self.remembered_working_stream
                    else:
                        self.selected_torrent = None
                    if hasattr(self, 'stream_ep_title_label'):
                        ep_title = self.selected_video.get("title") or self.selected_video.get("name") or (f"Video {self.selected_episode}" if self.is_channel else f"Episode {self.selected_episode}")
                        if self.is_channel:
                            self.stream_ep_title_label.set_text(f"▶ {ep_title}")
                        elif self.media_type in ["series", "anime", "tv"]:
                            self.stream_ep_title_label.set_text(f"▶ S{s_val}E{self.selected_episode}: {ep_title}")
                        else:
                            self.stream_ep_title_label.set_text(f"▶ {ep_title}")
                        self.stream_ep_title_label.set_visible(True)
                    self.update_continue_btn()
                    self.render_episodes_list()
                    if not getattr(self, "_suppress_stream_reload", False):
                        self.fetch_torrents_async(force=False)
                
            self._on_episode_dropdown_changed = on_episode_changed
            self._ep_dropdown_hid = self.episode_dropdown.connect("notify::selected", on_episode_changed)
            
            def on_season_changed(dropdown, *args):
                if getattr(self, '_ignore_dropdown_changes', False): return
                idx = dropdown.get_selected()
                if idx == Gtk.INVALID_LIST_POSITION: return
                if idx >= len(self.seasons): return
                s = self.seasons[idx]
                if not getattr(self, "_building_series_dropdowns", False):
                    self._preferred_series_season = s
                    self._preferred_series_episode = None
                    self._user_selected_episode = True
                self.selected_season = s
                self.movie_stub["season"] = s
                eps = [v for v in self.videos if (v.get("season") if v.get("season") is not None else 1) == s]
                if self.is_channel:
                    unique_eps = []
                    seen_ids = set()
                    for ep_idx_val, e in enumerate(eps):
                        eid = e.get("id") or str(ep_idx_val)
                        if eid not in seen_ids:
                            seen_ids.add(eid)
                            unique_eps.append(e)
                    if any(e.get("released") or e.get("publishedAt") for e in unique_eps):
                        unique_eps.sort(key=lambda x: str(x.get("released") or x.get("publishedAt") or ""), reverse=True)
                    else:
                        unique_eps.reverse()
                    self.current_episodes = unique_eps
                else:
                    unique_eps = []
                    seen_eps = set()
                    for e in eps:
                        ep_num = e.get("episode") if e.get("episode") is not None else 0
                        if ep_num not in seen_eps:
                            seen_eps.add(ep_num)
                            unique_eps.append(e)
                    unique_eps.sort(key=lambda x: (x.get("episode") if x.get("episode") is not None else 0))
                    self.current_episodes = unique_eps
                
                if self.is_channel:
                    ep_strings = [e.get('title') or e.get('name') or f"Video {idx+1}" for idx, e in enumerate(unique_eps)]
                elif self.media_type in ["series", "anime", "tv"]:
                    ep_strings = [f"Ep {e.get('episode') if e.get('episode') is not None else idx+1}: {e.get('title') or e.get('name', '')}" for idx, e in enumerate(unique_eps)]
                else:
                    ep_strings = [f"{e.get('episode', idx+1)}. {e.get('title') or e.get('name', '')}" for idx, e in enumerate(unique_eps)]
                
                self._ignore_dropdown_changes = True
                try:
                    self.episode_dropdown.set_model(Gtk.StringList.new(ep_strings))
                    ep_nums = [e.get('episode') if e.get('episode') is not None else (idx + 1) for idx, e in enumerate(unique_eps)]
                    
                    if self.is_channel:
                        default_ep_idx = 0
                    else:
                        preferred_ep = (
                            getattr(self, "_preferred_series_episode", None)
                            if getattr(self, "_preferred_series_season", None) == s
                            else None
                        )
                        curr_ep = preferred_ep if preferred_ep is not None else getattr(self, "selected_episode", None)
                        if curr_ep is not None and curr_ep in ep_nums:
                            saved_ep = curr_ep
                        else:
                            saved_ep = None

                        if saved_ep in ep_nums:
                            default_ep_idx = ep_nums.index(saved_ep)
                        else:
                            default_ep_idx = ep_nums.index(1) if 1 in ep_nums else 0

                    chosen_ep = ep_nums[default_ep_idx] if default_ep_idx < len(ep_nums) else None
                    print(
                        f"[SERIES DEBUG] episode selection season={s} available={ep_nums!r} "
                        f"resume_episode={self.selected_episode!r} chosen={chosen_ep!r}"
                    )
                        
                    if default_ep_idx < len(ep_strings):
                        self.episode_dropdown.set_selected(default_ep_idx)
                finally:
                    self._ignore_dropdown_changes = False

                target_ep = ep_nums[default_ep_idx] if default_ep_idx < len(ep_nums) else None
                curr_ep_num = getattr(self, "selected_episode", None)
                if curr_ep_num is None or curr_ep_num != target_ep or getattr(self, 'selected_video', None) is None:
                    on_episode_changed(self.episode_dropdown)
                else:
                    if default_ep_idx < len(unique_eps):
                        self.selected_video = unique_eps[default_ep_idx]
                    self.update_continue_btn()
                    self.render_episodes_list()
                    if not getattr(self, "_suppress_stream_reload", False):
                        self.fetch_torrents_async(force=False)
                
            self._season_dropdown_hid = self.season_dropdown.connect("notify::selected", on_season_changed)
            
            if self.seasons:
                curr_s = getattr(self, "_preferred_series_season", None)
                if curr_s is not None and curr_s in self.seasons:
                    saved_s = curr_s
                else:
                    saved_s = None
                if saved_s in self.seasons:
                    default_s_idx = self.seasons.index(saved_s)
                else:
                    default_s_idx = self.seasons.index(1) if 1 in self.seasons else 0
                print(
                    f"[SERIES DEBUG] season selection available={self.seasons!r} "
                    f"resume_season={curr_s!r} chosen={self.seasons[default_s_idx]!r}"
                )
                self._ignore_dropdown_changes = True
                self.season_dropdown.set_selected(default_s_idx)
                self._ignore_dropdown_changes = False
                self._building_series_dropdowns = True
                try:
                    on_season_changed(self.season_dropdown)
                finally:
                    self._building_series_dropdowns = False
        elif self.media_type in ["series", "anime", "tv"] and not self.is_channel:
            self.sidebar_stack.set_visible_child_name("episodes")
            self.stream_back_btn.set_visible(False)
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(False)
            if hasattr(self, 'row2_box'):
                self.row2_box.set_visible(False)
            while child := self.episodes_list_box.get_first_child():
                self.episodes_list_box.remove(child)
            loading_lbl = Gtk.Label(label="Loading episodes...")
            loading_lbl.add_css_class("dim-label")
            loading_lbl.set_margin_top(24)
            self.episodes_list_box.append(loading_lbl)
        else:
            self.sidebar_stack.set_visible_child_name("streams")
            self.stream_back_btn.set_visible(False)
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(False)
            if hasattr(self, 'row2_box'):
                self.row2_box.set_visible(False)
            self.update_sidebar_visibility()
            if self.sidebar_box.get_visible():
                self.fetch_torrents_async(force=False)

    def _build_person_card(self, member, role_text=""):
        from .movie_widget import load_image_into_picture
        card_btn = Gtk.Button()
        card_btn.add_css_class("cast-member-btn")
        name = member.get("name", "")
        role_tip = f" ({role_text})" if role_text else ""
        card_btn.set_tooltip_text(f"{name}{role_tip}")

        btn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        btn_box.set_size_request(104, -1)

        circle = Gtk.Box()
        circle.add_css_class("cast-avatar-circle")
        circle.set_halign(Gtk.Align.CENTER)
        circle.set_valign(Gtk.Align.CENTER)
        circle.set_overflow(Gtk.Overflow.HIDDEN)

        if member.get("photo"):
            pic = Gtk.Picture()
            pic.set_size_request(96, 96)
            pic.set_can_shrink(True)
            pic.set_content_fit(Gtk.ContentFit.COVER)
            pic.add_css_class("cast-avatar-pic")
            circle.append(pic)
            load_image_into_picture(member["photo"], pic, width=96, height=96)
        else:
            initial = (name[:1] if name else "?").upper()
            init_lbl = Gtk.Label(label=initial)
            init_lbl.add_css_class("cast-avatar-initials")
            circle.append(init_lbl)

        btn_box.append(circle)

        name_lbl = Gtk.Label(label=name)
        name_lbl.set_lines(2)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        name_lbl.set_wrap(True)
        name_lbl.set_halign(Gtk.Align.CENTER)
        name_lbl.set_justify(Gtk.Justification.CENTER)
        name_lbl.add_css_class("cast-member-name")
        btn_box.append(name_lbl)

        if role_text:
            role_lbl = Gtk.Label(label=role_text)
            role_lbl.set_lines(1)
            role_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            role_lbl.set_halign(Gtk.Align.CENTER)
            role_lbl.set_justify(Gtk.Justification.CENTER)
            role_lbl.add_css_class("cast-member-role")
            btn_box.append(role_lbl)

        card_btn.set_child(btn_box)
        mid = member.get("id")
        mname = name
        mph = member.get("photo")
        card_btn.connect("clicked", lambda b, mid=mid, mname=mname, mph=mph: self._on_cast_member_clicked(mid, mname, mph))
        return card_btn

    def render_cast_and_production(self, credits_data):
        if not credits_data or getattr(self, '_destroyed', False):
            return
        crew = credits_data.get("crew", [])
        cast = credits_data.get("cast", [])
        prod_companies = credits_data.get("production_companies", [])
        networks = credits_data.get("networks", [])

        is_tv = self.media_type in ["series", "anime", "tv"]

        # 1. Render Cast
        while child := self.cast_hbox.get_first_child():
            self.cast_hbox.remove(child)

        if cast:
            if hasattr(self, 'cast_label'):
                self.cast_label.set_visible(False)

            self.cast_title_label.set_text("Series Cast" if is_tv else "Cast")
            for member in cast[:35]:
                char = member.get("character") or member.get("role") or ""
                card_btn = self._build_person_card(member, role_text=char)
                self.cast_hbox.append(card_btn)

            self.cast_section_box.set_visible(True)
        else:
            self.cast_section_box.set_visible(False)

        # 2. Render Crew
        if hasattr(self, "crew_hbox") and hasattr(self, "crew_section_box"):
            while child := self.crew_hbox.get_first_child():
                self.crew_hbox.remove(child)

            if crew:
                has_creator = any(m.get("job") == "Creator" for m in crew)
                if is_tv and has_creator:
                    self.crew_title_label.set_text("Creators & Crew")
                elif not is_tv:
                    self.crew_title_label.set_text("Director & Crew")
                else:
                    self.crew_title_label.set_text("Crew")

                for member in crew[:25]:
                    job = member.get("job") or member.get("role") or "Crew"
                    card_btn = self._build_person_card(member, role_text=job)
                    self.crew_hbox.append(card_btn)

                self.crew_section_box.set_visible(True)
            else:
                self.crew_section_box.set_visible(False)

        # Render Companies / Networks
        companies = networks if (networks and self.media_type in ["series", "anime", "tv"]) else (prod_companies or networks)
        title = "Networks" if (networks and self.media_type in ["series", "anime", "tv"]) else "Production"
        self.prod_title_label.set_text(title)

        while child := self.prod_hbox.get_first_child():
            self.prod_hbox.remove(child)

        if companies:
            is_tv = self.media_type in ["series", "anime", "tv"]
            default_type = "network" if (networks and is_tv) else "company"
            for comp in companies[:15]:
                card_btn = Gtk.Button()
                card_btn.add_css_class("company-logo-card")
                card_btn.set_tooltip_text(comp["name"])
                card_btn.set_cursor_from_name("pointer")

                inner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                inner_box.set_halign(Gtk.Align.CENTER)
                inner_box.set_valign(Gtk.Align.CENTER)
                card_btn.set_child(inner_box)

                if comp.get("logo"):
                    logo_pic = Gtk.Picture()
                    logo_pic.set_size_request(100, 36)
                    logo_pic.set_can_shrink(True)
                    logo_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                    logo_pic.add_css_class("company-logo-pic")
                    inner_box.append(logo_pic)

                    def make_on_error(box=inner_box, pic=logo_pic, name=comp["name"]):
                        def _err():
                            try:
                                if pic.get_parent() == box:
                                    box.remove(pic)
                                fallback_lbl = Gtk.Label(label=name)
                                fallback_lbl.set_lines(1)
                                fallback_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                                fallback_lbl.set_halign(Gtk.Align.CENTER)
                                fallback_lbl.set_justify(Gtk.Justification.CENTER)
                                fallback_lbl.add_css_class("company-fallback-label")
                                box.append(fallback_lbl)
                            except Exception:
                                pass
                        return _err

                    load_image_into_picture(comp["logo"], logo_pic, width=130, height=36, on_error=make_on_error(), crop=False)
                else:
                    comp_lbl = Gtk.Label(label=comp["name"])
                    comp_lbl.set_lines(1)
                    comp_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    comp_lbl.set_halign(Gtk.Align.CENTER)
                    comp_lbl.set_justify(Gtk.Justification.CENTER)
                    comp_lbl.add_css_class("company-fallback-label")
                    inner_box.append(comp_lbl)

                cid = comp.get("id")
                cname = comp.get("name")
                clogo = comp.get("logo")
                ctype = comp.get("type") or default_type
                if cid:
                    card_btn.connect("clicked", lambda b, cid=cid, cname=cname, clogo=clogo, ctype=ctype: self._on_company_clicked(cid, cname, clogo, ctype))

                self.prod_hbox.append(card_btn)

            self.prod_section_box.set_visible(True)
        else:
            self.prod_section_box.set_visible(False)

    def _on_cast_member_clicked(self, member_id, member_name, photo_url=None):
        try:
            # Abort stream provider search and metadata in details page so cast page gets exclusive network
            if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
                self.stream_abort_event.set()
            if hasattr(self, 'page_abort_event') and self.page_abort_event:
                self.page_abort_event.set()
            if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
                self._live_check_abort_event.set()
            if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
                self._trailer_fast_abort.set()
            self._fetching_streams = False
            if hasattr(self, '_set_provider_spinner_active'):
                try: self._set_provider_spinner_active(False)
                except Exception: pass

            if hasattr(self.window, "open_person_details"):
                self.window.open_person_details(member_id, member_name, photo_url=photo_url)
            else:
                from .person_dialog import PersonDetailDialog
                dialog = PersonDetailDialog(self.window, member_id, member_name, photo_url=photo_url)
                dialog.present(self.window)
        except Exception as e:
            print(f"[CAST CLICK ERROR] Could not open person details: {e}")

    def _on_company_clicked(self, entity_id, entity_name, logo_url=None, entity_type="company"):
        try:
            from .company_dialog import CompanyDetailDialog
            dialog = CompanyDetailDialog(self.window, entity_id, entity_name, logo_url=logo_url, entity_type=entity_type)
            dialog.present(self.window)
        except Exception as e:
            print(f"[COMPANY CLICK ERROR] Could not open company details dialog: {e}")

    def destroy_page(self):
        self._destroyed = True
        self._set_provider_spinner_active(False)
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()

    def reset_trailer_btn_ui(self):
        if hasattr(self, 'trailer_spinner'):
            self.trailer_spinner.stop()
            self.trailer_spinner.set_visible(False)
        if hasattr(self, 'trailer_icon'):
            self.trailer_icon.set_visible(True)
        if hasattr(self, 'trailer_btn'):
            has_trailer = bool(getattr(self, 'trailer_url', None))
            self.trailer_btn.set_sensitive(has_trailer)

    def on_trailer_clicked(self, *args, **kwargs):
        trailer_url = None
        for a in args:
            if isinstance(a, str) and a.strip():
                trailer_url = a.strip()
                break
        if not trailer_url:
            trailer_url = getattr(self, "trailer_url", None)
        if not trailer_url and hasattr(self, "movie_details") and self.movie_details:
            from . import api
            trailer_url = api.extract_trailer_id(self.movie_details)
        if not trailer_url and hasattr(self, "movie_stub") and self.movie_stub:
            from . import api
            trailer_url = api.extract_trailer_id(self.movie_stub)

        if not trailer_url:
            print("[Trailer] No trailer URL found.")
            return

        print(f"[Trailer] Playing trailer: {trailer_url}")
        playback_trace_step("trailer clicked", begin_source="trailer clicked")

        stub_title = self.movie_stub.get('name') or self.movie_stub.get('title') if hasattr(self, 'movie_stub') else ""
        details_title = self.movie_details.get('name') or self.movie_details.get('title') if (hasattr(self, 'movie_details') and self.movie_details) else ""
        trailer_title = f"{details_title or stub_title or 'Unknown Title'} (Trailer)"

        if hasattr(self, 'trailer_icon'):
            self.trailer_icon.set_visible(False)
        if hasattr(self, 'trailer_spinner'):
            self.trailer_spinner.set_visible(True)
            self.trailer_spinner.start()
        if hasattr(self, 'trailer_btn'):
            self.trailer_btn.set_sensitive(False)

        if self.window:
            self.window.show_player_loading(_("Loading trailer..."), title=trailer_title)

        def progress_callback(stats):
            if not isinstance(stats, dict): return
            url = stats.get("url")
            if url and self.window:
                headers = {}
                if stats.get("user_agent"):
                    headers["User-Agent"] = stats.get("user_agent")
                audio_url = stats.get("audio_url")
                self.window._play_stream(url, trailer_title, headers=headers, audio_url=audio_url)
                self.reset_trailer_btn_ui()
            elif stats.get("closed") or stats.get("error"):
                self.reset_trailer_btn_ui()
                if self.window:
                    self.window.hide_player_loading()
                    if stats.get("status"):
                        self.window._show_toast(stats.get("status"))
            elif stats.get("status") and self.window:
                self.window.update_player_loading(stats.get("status"))

        from . import player
        player.play_trailer(trailer_url, progress_callback=progress_callback)



    def on_stop_clicked(self, btn=None):
        if self.window and hasattr(self.window, 'mpv'):
            self.window.mpv.stop()
        from . import player
        item_id = self.movie_stub.get("id")
        to_stop = []
        with player._engines_lock:
            for h, eng in list(player._engines.items()):
                if eng.is_alive() and eng.item_id == item_id:
                    to_stop.append(h)
        # stop_engine_explicit() takes _engines_lock itself; calling it while
        # holding the lock deadlocks the UI thread.
        for h in to_stop:
            player.stop_engine_explicit(h)
