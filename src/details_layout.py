# details_layout.py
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

"""Building the details page's widgets: page state, backdrop and header, hero, credit rows, sidebar with its episode and stream pages, and the first details load."""

import re
from gettext import gettext as _
from . import i18n
from .loading_spinner import LoadingSpinner
from .utils import open_uri
import threading
import time
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import (
    Adw,
    Gio,
    GLib,
    GObject,
    Gtk,
    Pango,
)
from .window_common import (
    _wrap_horizontal_carousel,
    _stream_matches_provider,
    is_torrent_stream,
    is_direct_stream,
    _normalize_stream_quality,
)
from .details_streams_panel import STREAM_GATE_TIMEOUT_MS, _stream_gate_settle_ms


class _LoadingLine(Gtk.ProgressBar):
    """Indeterminate progress line. Fades instead of hiding, so the panel's
    layout does not jump when loading starts or stops."""

    def __init__(self):
        super().__init__()
        self.add_css_class("loading-line")
        self.set_pulse_step(0.06)
        self.set_opacity(0)
        self.set_can_target(False)
        self._timer = None
        self.connect("unrealize", lambda *_a: self.stop())

    def set_visible(self, visible):
        self.set_opacity(1 if visible else 0)
        # Lets CSS give the line room only while it is showing.
        if visible:
            self.add_css_class("showing")
        else:
            self.remove_css_class("showing")

    def start(self):
        if self._timer is None:
            self._timer = GLib.timeout_add(50, self._tick)

    def stop(self):
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None

    def _tick(self):
        self.pulse()
        return True


class _PillLabel(Gtk.Label):
    """A dropdown button's text, centered in the whole pill rather than in the
    space left of its arrow; a long text moves left instead of being cut."""

    # The arrow with its gap, less the pill's wider left padding (style.css,
    # .stream-filters).
    ARROW_SPACE = 16

    def __init__(self):
        super().__init__(xalign=0.5, ellipsize=Pango.EllipsizeMode.END)

    def do_size_allocate(self, width, height, baseline):
        free = width - self.get_layout().get_pixel_size()[0]
        # Never past the end of the label, where the arrow begins.
        xalign = min(1.0, 0.5 + self.ARROW_SPACE / (2 * free)) if free > 0 else 0.0
        if abs(self.get_xalign() - xalign) > 0.001:
            self.set_xalign(xalign)
        Gtk.Label.do_size_allocate(self, width, height, baseline)


def _ellipsize_dropdown_label(dropdown, centered=False):
    """Let the dropdown's button be narrower than its text, which is then cut
    with "…". GTK's own label never shrinks, so "All Languages", "All
    Resolutions" and "All Providers" side by side pushed the panel's right edge
    out of the window. The open list keeps GTK's rows (with the check mark)."""
    dropdown.set_list_factory(dropdown.get_factory())
    factory = Gtk.SignalListItemFactory()

    def _setup(_f, list_item):
        list_item.set_child(_PillLabel() if centered else Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))

    def _bind(_f, list_item):
        list_item.get_child().set_label(i18n.display(list_item.get_item().get_string()))

    factory.connect("setup", _setup)
    factory.connect("bind", _bind)
    dropdown.set_factory(factory)


class DetailsLayoutMixin:
    """Building the details page's widgets: page state, backdrop and header, hero, credit rows, sidebar with its episode and stream pages, and the first details load."""

    def _init_page_state(self, movie, on_back, window):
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
            # The resolution filter opens on a quality only when the user
            # picked it for this title. The quality of the stream played last
            # (a 720p failover, say) must not narrow the list: Preferences >
            # Quality Priority ranks the streams instead.
            if primary_id:
                self.preferred_direct_provider = database.get_setting(f"preferred_direct_provider_{primary_id}", None)
                if not self.user_selected_quality:
                    self.user_selected_quality = database.get_setting(f"quality_filter_{primary_id}", None)
                    # Picked for this title before: it opens on that.
                    self._quality_user_picked = bool(self.user_selected_quality)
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
        # Another title's resolution pick does not carry over: a pick is
        # only for its own title (quality_filter_<id>).
        if not self.user_selected_quality:
            self.user_selected_quality = "All"
        
        self.add_css_class("details-page")
        self.backdrop_pic = Gtk.Picture()
        self.backdrop_pic.set_can_shrink(True)
        self.backdrop_pic.set_content_fit(Gtk.ContentFit.COVER)
        self.backdrop_pic.set_hexpand(True)
        self.backdrop_pic.set_vexpand(True)
        self.set_child(self.backdrop_pic)

    def _build_backdrop_and_header(self, on_back):
        # Full backdrop under a dark gradient (Stremio style): readable text
        # on the left, artwork visible on the right.
        self.backdrop_scrim = Gtk.Box()
        self.backdrop_scrim.add_css_class("details-scrim")
        self.backdrop_scrim.set_can_target(False)
        self.add_overlay(self.backdrop_scrim)
        
        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_overlay(self.main_box)
        
        self.header_bar = Adw.HeaderBar()
        self.header_bar.add_css_class("flat")
        self.header_bar.add_css_class("details-headerbar")
        self.header_bar.set_show_end_title_buttons(True)

        self.header_title = Adw.WindowTitle(title="PopcornBox")
        self.header_bar.set_title_widget(self.header_title)

        back_btn = Gtk.Button(icon_name="go-previous-symbolic")
        back_btn.set_tooltip_text(_("Back"))
        back_btn.add_css_class("flat")
        def on_back_clicked(btn):
            if self.close_streams_panel_if_open():
                return
            on_back()
        back_btn.connect("clicked", on_back_clicked)
        self.header_bar.pack_start(back_btn)

        self.reload_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        self.reload_btn.set_tooltip_text(_("Reload Details & Streams"))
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
            # The fact lines look their ratings and facts up again too.
            self._cc_ratings = {}
            self._cc_rating_links = {}
            self._hero_lookup_facts = {}
            self._hero_lookup_key = None
            self._hero_art = None
            self._backdrop_url = None
            self._shown_credits = self._more_items = None
            # Reload drops this title's cached stream lists: a plugin may have
            # relabelled its streams since (one provider listed its English
            # "Gajab Raat" file as Hindi). The last working stream is kept;
            # it only picks its fresh copy in the new list.
            title_ids = []
            details = getattr(self, "movie_details", None) or {}
            for v in [self.movie_stub.get("id"), self.movie_stub.get("imdb_id"),
                      *(self.movie_stub.get("alias_ids") or []), primary_id,
                      details.get("id"), details.get("imdb_id"), details.get("custom_plugin_route_id")]:
                if v and str(v) not in title_ids:
                    title_ids.append(str(v))
            database.clear_title_cached_streams(title_ids)
            self._ui_built = False
            self.load_details_async(force_refresh=True)
            self.fetch_torrents_async(force=True)
        self.reload_btn.connect("clicked", on_reload)
        self.header_bar.pack_start(self.reload_btn)

        # An addon's card is one of several posts of the title.
        self.posts_btn = Gtk.Button(icon_name="view-list-symbolic")
        self.posts_btn.set_tooltip_text(_("All posts of this title"))
        self.posts_btn.add_css_class("flat")
        self.posts_btn.set_visible(False)
        self.posts_btn.connect("clicked", self._on_posts_clicked)
        self.header_bar.pack_start(self.posts_btn)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_tooltip_text(_("Menu"))
        menu_btn.add_css_class("flat")
        if self.window and hasattr(self.window, "primary_menu_btn") and self.window.primary_menu_btn:
            menu_model = self.window.primary_menu_btn.get_menu_model()
            if isinstance(menu_model, Gio.MenuModel):
                menu_btn.set_menu_model(menu_model)
        self.header_bar.pack_end(menu_btn)

        self.main_box.append(self.header_bar)

    def _build_hero(self):
        # Split Layout Container (Left: Overview, Right: Fixed Sidebar)
        self.split_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.split_hbox.set_margin_start(16)
        self.split_hbox.set_margin_end(0)
        self.split_hbox.set_margin_top(8)
        self.split_hbox.set_margin_bottom(14)
        self.split_hbox.set_vexpand(True)
        self.split_hbox.set_hexpand(True)
        # Overlay so the overview's scrollbar can float at the window's right
        # edge without taking layout space.
        self.split_overlay = Gtk.Overlay()
        self.split_overlay.set_vexpand(True)
        self.split_overlay.set_child(self.split_hbox)
        self.main_box.append(self.split_overlay)

        # Left Overview Column inside ScrolledWindow
        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_hexpand(True)
        left_scroll.set_vexpand(True)
        # EXTERNAL: still scrolls (wheel, touchpad, keyboard) but draws no bar
        # of its own; its scrollbar sits at the window's right edge instead
        # of between the overview and the sidebar (see edge_scrollbar below).
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)

        self.info_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.info_vbox.set_margin_end(12)
        left_scroll.set_child(self.info_vbox)

        # Hero: title logo (or title text), genres, actions, ratings, synopsis.
        # The poster is not shown (the backdrop carries the artwork); this
        # widget only takes one looked up for a title that has none.
        left_meta_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        left_meta_hbox.add_css_class("details-hero")

        self.poster = Gtk.Picture()
        self.poster.set_can_shrink(True)
        self.poster.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.poster.set_size_request(220, 330)
        self.poster.set_halign(Gtk.Align.START)
        self.poster.set_margin_top(12)

        meta_detail_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        meta_detail_vbox.set_hexpand(True)
        meta_detail_vbox.set_margin_top(24)

        # Title artwork (TMDB/Cinemeta logo). Hidden until it has loaded; the
        # text title stays visible until then and whenever there is no logo.
        # Sized to the artwork fitted into TITLE_LOGO_MAX, whatever resolution
        # it was decoded at (it is decoded at 2x for sharpness).
        from .title_logos import LogoPicture
        self.title_logo = LogoPicture(*self.TITLE_LOGO_MAX)
        self.title_logo.set_halign(Gtk.Align.START)
        self.title_logo.set_valign(Gtk.Align.START)
        self.title_logo.set_visible(False)
        self.title_logo.add_css_class("details-title-logo")
        self._title_logo_url = None
        self._backdrop_url = None
        self._start_id = (self.movie_stub or {}).get("id")
        self.title_logo.connect("notify::paintable", self._on_title_logo_loaded)

        title_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_hbox.set_valign(Gtk.Align.START)
        self.title_hbox = title_hbox
        
        from .stream_matching import display_title
        title_str = display_title({**self.movie_stub, "type": self.media_type})
        self.title_label = Gtk.Label(label=title_str if title_str else _("Loading..."))
        self.title_label.add_css_class("title-1")
        self.title_label.add_css_class("details-title")
        self.title_label.set_halign(Gtk.Align.START)
        self.title_label.set_wrap(True)
        # Two lines of the 40px title fit the title slot (TITLE_LOGO_MAX
        # high), so swapping the text for the logo moves nothing below.
        self.title_label.set_lines(2)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        title_hbox.append(self.title_label)

        action_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        action_hbox.set_valign(Gtk.Align.CENTER)
        action_hbox.set_margin_top(4)
        action_hbox.set_margin_bottom(4)
        action_hbox.set_margin_start(4)
        action_hbox.set_margin_end(4)

        self.copy_btn = Gtk.Button(icon_name="edit-copy-symbolic")
        self.copy_btn.set_tooltip_text(_("Copy Title"))
        self.copy_btn.add_css_class("details-osd-btn")
        self.copy_btn.add_css_class("circular")
        action_hbox.append(self.copy_btn)

        self.detail_fav_btn = Gtk.Button(icon_name="non-starred-symbolic")
        self.detail_fav_btn.set_tooltip_text(_("Add to Favorites"))
        self.detail_fav_btn.add_css_class("details-osd-btn")
        self.detail_fav_btn.add_css_class("circular")
        action_hbox.append(self.detail_fav_btn)

        self.detail_seen_btn = Gtk.Button(icon_name="eye-closed-symbolic")
        self.detail_seen_btn.set_tooltip_text(_("Mark as Seen"))
        self.detail_seen_btn.add_css_class("details-osd-btn")
        self.detail_seen_btn.add_css_class("circular")
        # Gold star / green eye while on; the icon is what the code toggles.
        self.detail_fav_btn.connect("notify::icon-name", self._sync_toggle_highlight, "starred-symbolic", "is-fav")
        self.detail_seen_btn.connect("notify::icon-name", self._sync_toggle_highlight, "eye-open-negative-filled-symbolic", "is-seen")
        action_hbox.append(self.detail_seen_btn)

        self.g_btn = Gtk.Button(icon_name="goa-account-google-symbolic")
        self.g_btn.set_tooltip_text(_("Search Online"))
        self.g_btn.add_css_class("details-osd-btn")
        self.g_btn.add_css_class("circular")
        action_hbox.append(self.g_btn)

        # A plugin's card whose title was found by name can be another one's.
        self.match_btn = Gtk.Button(icon_name="edit-find-replace-symbolic")
        self.match_btn.set_tooltip_text(_("Wrong title? Pick the right one"))
        self.match_btn.add_css_class("details-osd-btn")
        self.match_btn.add_css_class("circular")
        self.match_btn.set_visible(False)
        self.match_btn.connect("clicked", self._on_wrong_title_clicked)
        action_hbox.append(self.match_btn)

        self.share_btn = Gtk.MenuButton(icon_name="folder-publicshare-symbolic")
        self.share_btn.set_tooltip_text(_("Share"))
        self.share_btn.add_css_class("details-osd-btn")
        self.share_btn.add_css_class("circular")
        self._setup_share_actions()
        action_hbox.append(self.share_btn)

        self.continue_btn = Gtk.Button()
        self.continue_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.continue_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.continue_label = Gtk.Label(label=_("Continue"))
        self.continue_box.append(self.continue_icon)
        self.continue_box.append(self.continue_label)
        self.continue_btn.set_child(self.continue_box)
        self.continue_btn.add_css_class("continue-details-btn")
        self.continue_btn.set_tooltip_text(_("Continue Watching"))
        self.continue_btn.set_visible(False)
        self._continue_btn_hid = None

        # Split button: Continue, plus a dropdown with Play from Beginning
        # (while Continue resumes partway) and Play Best Stream (while Continue
        # uses a remembered link). Built from two buttons because
        # Adw.SplitButton cannot hide its arrow.
        self._continue_menu = Gio.Menu()
        self._restart_available = False
        self._best_stream_available = False
        self.continue_menu_btn = Gtk.MenuButton(icon_name="pan-down-symbolic")
        self.continue_menu_btn.set_menu_model(self._continue_menu)
        self.continue_menu_btn.set_tooltip_text(_("More playback options"))
        self.continue_menu_btn.add_css_class("continue-menu-btn")
        self.continue_menu_btn.set_visible(False)
        actions = Gio.SimpleActionGroup()
        restart_action = Gio.SimpleAction.new("play-from-beginning", None)
        restart_action.connect("activate", lambda *_a: self._on_restart_clicked(None))
        actions.add_action(restart_action)
        best_action = Gio.SimpleAction.new("play-best-stream", None)
        best_action.connect("activate", lambda *_a: self._on_play_best_clicked(None))
        actions.add_action(best_action)
        history_action = Gio.SimpleAction.new("play-history", GLib.VariantType.new("i"))
        history_action.connect("activate", lambda _a, idx: self._on_play_history_clicked(idx.get_int32()))
        actions.add_action(history_action)
        reset_action = Gio.SimpleAction.new("reset-title", None)
        reset_action.connect("activate", lambda *_a: self._on_reset_title_clicked())
        actions.add_action(reset_action)
        self._stream_history = []
        self.continue_split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.continue_split.add_css_class("continue-split")
        self.continue_split.insert_action_group("details", actions)
        self.continue_split.append(self.continue_btn)
        self.continue_split.append(self.continue_menu_btn)
        # Hiding Continue (done in many places) hides the whole split button.
        self.continue_btn.bind_property("visible", self.continue_split, "visible", GObject.BindingFlags.SYNC_CREATE)

        self.trailer_btn = Gtk.Button()
        self.trailer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.trailer_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.trailer_spinner = LoadingSpinner()
        self.trailer_spinner.set_visible(False)
        self.trailer_label = Gtk.Label(label=_("Trailer"))
        self.trailer_box.append(self.trailer_icon)
        self.trailer_box.append(self.trailer_spinner)
        self.trailer_box.append(self.trailer_label)
        self.trailer_btn.set_child(self.trailer_box)
        self.trailer_btn.add_css_class("trailer-btn")
        self.trailer_btn.add_css_class("details-osd-btn")
        self.trailer_btn.set_tooltip_text(_("Watch Trailer"))
        # Trailer first, then Play/Continue at the end of the row.
        action_hbox.append(self.trailer_btn)
        action_hbox.append(self.continue_split)

        # Own row: directly in the vertical box the logo is measured at the
        # full column width, gets extra height and floats away from the genres.
        logo_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        logo_row.append(self.title_logo)
        # Fixed-height title slot, sized for the logo. The text title sits at
        # its bottom, so swapping text for the logo moves nothing below it.
        self.title_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.title_area.set_size_request(-1, self.TITLE_LOGO_MAX[1])
        # Explicit: the filler's expand flag would otherwise spread to the
        # slot, which would then take part of the hero's gap.
        self.title_area.set_vexpand(False)
        title_top_fill = Gtk.Box()
        title_top_fill.set_vexpand(True)
        self.title_area.append(title_top_fill)
        self.title_area.append(logo_row)
        self.title_area.append(title_hbox)
        meta_detail_vbox.append(self.title_area)

        # Picked episode (shown instead of the series overview, as Stremio does)
        self.ep_info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.ep_info_box.add_css_class("details-episode-info")
        self.ep_info_box.set_visible(False)
        self.ep_info_box.set_margin_top(0)
        self.ep_info_thumb = Gtk.Picture()
        self.ep_info_thumb.set_can_shrink(True)
        self.ep_info_thumb.set_content_fit(Gtk.ContentFit.COVER)
        self.ep_info_thumb.set_size_request(224, 126)
        self.ep_info_thumb.set_halign(Gtk.Align.START)
        self.ep_info_thumb.set_overflow(Gtk.Overflow.HIDDEN)
        self.ep_info_thumb.add_css_class("details-episode-thumb")
        # Title and date above the still.
        self.ep_info_title = Gtk.Label(label="")
        self.ep_info_title.set_halign(Gtk.Align.START)
        self.ep_info_title.set_xalign(0)
        self.ep_info_title.set_wrap(True)
        self.ep_info_title.set_lines(2)
        self.ep_info_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.ep_info_title.add_css_class("details-episode-title")
        self.ep_info_meta = Gtk.Label(label="")
        self.ep_info_meta.set_halign(Gtk.Align.START)
        self.ep_info_meta.add_css_class("details-meta")
        ep_heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ep_heading.append(self.ep_info_title)
        ep_heading.append(self.ep_info_meta)
        self.ep_info_box.append(ep_heading)
        # In a horizontal box the still keeps its own size; directly in the
        # vertical box it is measured at the full column width and grows.
        thumb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        thumb_row.append(self.ep_info_thumb)
        self.ep_info_box.append(thumb_row)
        self.ep_info_overview = Gtk.Label(label="")
        self.ep_info_overview.set_halign(Gtk.Align.START)
        self.ep_info_overview.set_xalign(0)
        self.ep_info_overview.set_wrap(True)
        self.ep_info_overview.set_max_width_chars(105)
        # Five lines still keep the buttons on the first screen; anything
        # longer is in the tooltip.
        self.ep_info_overview.set_lines(5)
        self.ep_info_overview.set_ellipsize(Pango.EllipsizeMode.END)
        self.ep_info_overview.add_css_class("details-synopsis")
        self.ep_info_box.append(self.ep_info_overview)

        # Kept for older callers; the fact lines below replaced it on screen.
        self.genre_label = Gtk.Label(label="")
        self.genre_label.set_halign(Gtk.Align.START)
        self.genre_label.set_wrap(True)
        self.genre_label.add_css_class("details-genres")
        self.genre_label.set_visible(False)

        # The Home banner's two fact lines (Movie • Genre • 2h 39m • 2026 and
        # [PG-13 | RELEASED] • IMDb 7.7 • EN); the rating links to its site.
        # Ratings come from the loaded details (replaced on every build_ui)
        # and from the TMDB / Cinemeta extras, which win; the rest of the
        # facts from the same lookup the Home banner uses.
        self._page_ratings = {}
        self._cc_ratings = {}
        self._cc_rating_links = {}  # outlive build_ui, which replaces _rating_links
        self._hero_lookup_facts = {}
        self._hero_lookup_key = None
        self._rating_links = {}
        from .home_hero import HeroFacts
        facts_item, facts = self._hero_facts_inputs({})
        self.hero_facts = HeroFacts(facts_item, rating_url=self._rating_page_url,
                                    open_url=lambda url: open_uri(url, self.window))
        self.hero_facts.update(facts)
        self.hero_facts.add_css_class("details-hero-facts")
        self.hero_facts.set_halign(Gtk.Align.START)
        meta_detail_vbox.append(self.hero_facts)

        # Empty space between title + genres (top) and the rest (bottom), so
        # the hero fills the first screen and the cast starts below the fold.
        self.hero_spacer = Gtk.Box()
        self.hero_spacer.set_vexpand(True)
        meta_detail_vbox.append(self.hero_spacer)
        meta_detail_vbox.append(self.ep_info_box)

        action_hbox.set_margin_start(0)
        action_hbox.set_halign(Gtk.Align.START)
        self.action_hbox = action_hbox
        meta_detail_vbox.append(action_hbox)

        meta_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        meta_hbox.set_valign(Gtk.Align.CENTER)
        self.meta_hbox = meta_hbox

        year_str = self.movie_stub.get("year", "")
        self.meta_label = Gtk.Label(label=str(year_str) if year_str else "")
        self.meta_label.set_halign(Gtk.Align.START)
        self.meta_label.add_css_class("details-meta")
        meta_hbox.append(self.meta_label)

        # Kept for older callers; the rating badges replaced the dot.
        self.meta_dot = Gtk.Label(label="•")

        self.imdb_btn, self.imdb_value_label = self._build_rating_badge("IMDb", "rating-badge-imdb")
        meta_hbox.append(self.imdb_btn)
        self.tmdb_btn, self.tmdb_value_label = self._build_rating_badge("TMDB", "rating-badge-tmdb")
        meta_hbox.append(self.tmdb_btn)
        self._tmdb_btn_hid = None

        # Not on screen any more: the fact lines under the title show the
        # year, runtime and rating. The widgets stay for the code that fills them.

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
        self.desc_label.set_max_width_chars(105)
        self.desc_label.add_css_class("details-synopsis")
        # Hidden while an episode's own details are shown.
        self._series_info_widgets = [self.hero_facts, self.catalog_source_label, self.desc_label]
        meta_detail_vbox.append(self.desc_label)

        self.cast_label = Gtk.Label(label="")
        self.cast_label.set_wrap(True)
        self.cast_label.set_halign(Gtk.Align.START)
        self.cast_label.set_max_width_chars(80)
        self.cast_label.add_css_class("dim-label")
        self.cast_label.set_visible(False)

        action_row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_row2.set_margin_top(4)

        self.play_next_check = Gtk.CheckButton(label=_("Play Next Ep"))
        self.play_next_check.set_valign(Gtk.Align.CENTER)
        from .preferences import settings
        settings.bind("auto-play-next", self.play_next_check, "active")
        self.play_next_check.set_visible(self.media_type in ["series", "anime"])
        # Not shown: auto play is in Preferences and on the player's Next
        # Episode pill.
        action_row2.append(self.play_next_check)

        meta_detail_vbox.set_margin_bottom(28)
        # Readable width for the synopsis on wide windows.
        self.hero_clamp = Adw.Clamp(maximum_size=820, tightening_threshold=820)
        self.hero_clamp.set_halign(Gtk.Align.START)
        self.hero_clamp.set_hexpand(True)
        self.hero_clamp.set_child(meta_detail_vbox)
        self.hero_detail_vbox = meta_detail_vbox
        left_meta_hbox.append(self.hero_clamp)
        self.info_vbox.append(left_meta_hbox)
        self.hero_box = left_meta_hbox
        # The gap under the genres follows the visible height of the column.
        self._left_vadjustment = left_scroll.get_vadjustment()
        self._left_vadjustment.connect("notify::page-size", lambda *a: self._queue_hero_fit())
        return left_scroll

    def _build_credit_sections(self, left_scroll):
        # Cast Section Box (Horizontal Scroll)
        self.cast_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.cast_section_box.set_margin_top(16)
        self.cast_section_box.set_visible(False)

        self.cast_title_label = Gtk.Label(label=_("Cast"))
        self.cast_title_label.set_halign(Gtk.Align.START)
        self.cast_title_label.add_css_class("details-section-title")
        self.cast_section_box.append(self.cast_title_label)

        self.cast_scrolled = Gtk.ScrolledWindow()
        self.cast_scrolled.set_vexpand(False)
        self.cast_scrolled.add_css_class("details-horizontal-scroll")

        self.cast_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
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

        self.crew_title_label = Gtk.Label(label=_("Crew"))
        self.crew_title_label.set_halign(Gtk.Align.START)
        self.crew_title_label.add_css_class("details-section-title")
        self.crew_section_box.append(self.crew_title_label)

        self.crew_scrolled = Gtk.ScrolledWindow()
        self.crew_scrolled.set_vexpand(False)
        self.crew_scrolled.add_css_class("details-horizontal-scroll")

        self.crew_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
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

        self.prod_title_label = Gtk.Label(label=_("Production"))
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

        # More Like This (TMDB recommendations) closes the page.
        self.more_section_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.more_section_box.set_margin_top(14)
        self.more_section_box.set_margin_bottom(24)
        self.more_section_box.set_visible(False)
        more_title = Gtk.Label(label=_("More Like This"))
        more_title.set_halign(Gtk.Align.START)
        more_title.add_css_class("details-section-title")
        self.more_section_box.append(more_title)
        self.more_scrolled = Gtk.ScrolledWindow()
        self.more_scrolled.set_vexpand(False)
        self.more_scrolled.add_css_class("details-horizontal-scroll")
        self.more_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.more_hbox.set_margin_top(6)
        self.more_hbox.set_margin_bottom(8)
        self.more_hbox.set_margin_start(2)
        self.more_hbox.set_margin_end(6)
        self.more_scrolled.set_child(self.more_hbox)
        self.more_section_box.append(_wrap_horizontal_carousel(self.more_scrolled))
        self.info_vbox.append(self.more_section_box)

        self.split_hbox.append(left_scroll)

    def _build_sidebar_and_scrollbar(self, left_scroll):
        # Right Column (Fixed Glassmorphism Sidebar)
        self.sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.sidebar_box.set_margin_end(14)
        self.sidebar_box.set_hexpand(False)
        self.sidebar_box.set_vexpand(True)
        self.sidebar_box.add_css_class("details-sidebar")
        # Fixed-width slot: in a plain box the panel took its content's
        # natural width, so it resized as dropdown labels and stream titles
        # arrived. With an external (invisible) horizontal scrollbar its width
        # no longer follows the content.
        self.sidebar_holder = Gtk.ScrolledWindow()
        self.sidebar_holder.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        self.sidebar_holder.set_size_request(self.SIDEBAR_WIDTH, -1)
        self.sidebar_holder.set_hexpand(False)
        self.sidebar_holder.set_vexpand(True)
        self.sidebar_holder.set_child(self.sidebar_box)
        self.sidebar_box.bind_property("visible", self.sidebar_holder, "visible", GObject.BindingFlags.SYNC_CREATE)
        self.split_hbox.append(self.sidebar_holder)

        # The overview's scrollbar, floating at the window's right edge, with
        # GTK's overlay-scrollbar look (thin indicator, wider on hover) and
        # behaviour (shown while scrolling or hovered, then fades out).
        left_vadj = left_scroll.get_vadjustment()
        bar = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL, adjustment=left_vadj)
        bar.add_css_class("overlay-indicator")
        bar.add_css_class("details-edge-scrollbar")
        bar.set_halign(Gtk.Align.END)
        bar.set_valign(Gtk.Align.FILL)
        bar.set_margin_top(self.split_hbox.get_margin_top())
        bar.set_margin_bottom(self.split_hbox.get_margin_bottom())
        bar.set_visible(False)
        self.edge_scrollbar = bar
        self._edge_bar_hide_id = 0
        self._edge_bar_hovered = False

        def _hide_later():
            if self._edge_bar_hide_id:
                GLib.source_remove(self._edge_bar_hide_id)

            def hide():
                self._edge_bar_hide_id = 0
                if not self._edge_bar_hovered:
                    bar.remove_css_class("shown")
                return False

            self._edge_bar_hide_id = GLib.timeout_add(1000, hide)

        def _flash(*_a):
            bar.add_css_class("shown")
            _hide_later()

        def _sync_needed(adj, *_a):
            bar.set_visible(adj.get_upper() - adj.get_page_size() > 1)

        def _on_enter(*_a):
            self._edge_bar_hovered = True
            bar.add_css_class("hovering")
            bar.add_css_class("shown")

        def _on_leave(*_a):
            self._edge_bar_hovered = False
            bar.remove_css_class("hovering")
            _hide_later()

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", _on_enter)
        motion.connect("leave", _on_leave)
        bar.add_controller(motion)
        left_vadj.connect("changed", _sync_needed)
        left_vadj.connect("notify::page-size", _sync_needed)
        left_vadj.connect("value-changed", _flash)
        # Hovering the overview shows the bar too, like a ScrolledWindow.
        left_motion = Gtk.EventControllerMotion()
        left_motion.connect("motion", _flash)
        left_scroll.add_controller(left_motion)
        self.split_overlay.add_overlay(bar)

    def _build_episodes_page(self):
        self.sidebar_stack = Gtk.Stack()
        self.sidebar_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.sidebar_stack.set_transition_duration(250)
        self.sidebar_box.append(self.sidebar_stack)

        # Page 1: episodes / videos / collection movies (Stremio style:
        # season switcher, search, compact rows).
        self.episodes_page_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sidebar_stack.add_named(self.episodes_page_vbox, "episodes")

        self.season_nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.season_nav_box.add_css_class("season-nav-box")

        self.prev_season_btn = Gtk.Button(icon_name="go-previous-symbolic")
        self.prev_season_btn.set_tooltip_text(_("Previous Season"))
        self.prev_season_btn.add_css_class("circular")
        self.prev_season_btn.add_css_class("panel-round-btn")
        self.prev_season_btn.connect("clicked", lambda b: self._change_season_delta(-1))
        self.season_nav_box.append(self.prev_season_btn)

        self.season_dropdown = Gtk.DropDown.new_from_strings([])
        self.season_dropdown.set_valign(Gtk.Align.CENTER)
        self.season_dropdown.set_hexpand(True)
        self.season_dropdown.add_css_class("panel-dropdown")
        _ellipsize_dropdown_label(self.season_dropdown)
        self.season_nav_box.append(self.season_dropdown)

        self.next_season_btn = Gtk.Button(icon_name="go-next-symbolic")
        self.next_season_btn.set_tooltip_text(_("Next Season"))
        self.next_season_btn.add_css_class("circular")
        self.next_season_btn.add_css_class("panel-round-btn")
        self.next_season_btn.connect("clicked", lambda b: self._change_season_delta(1))
        self.season_nav_box.append(self.next_season_btn)
        self.episodes_page_vbox.append(self.season_nav_box)

        # One season (Stremio): a small "SEASON 1" caption instead of the switcher.
        self.season_single_label = Gtk.Label(label="")
        self.season_single_label.set_halign(Gtk.Align.START)
        self.season_single_label.add_css_class("season-single-label")
        self.season_single_label.set_visible(False)
        self.episodes_page_vbox.append(self.season_single_label)

        self.ep_search_entry = Gtk.SearchEntry()
        self.ep_search_entry.set_placeholder_text(_("search videos"))
        self.ep_search_entry.add_css_class("ep-search-entry")
        self.ep_search_entry.connect("search-changed", lambda e: self.render_episodes_list())
        self.ep_search_entry.set_hexpand(True)
        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        search_row.append(self.ep_search_entry)
        self.season_download_btn = Gtk.Button(icon_name="folder-download-symbolic")
        self.season_download_btn.set_tooltip_text(_("Download Season"))
        self.season_download_btn.set_valign(Gtk.Align.CENTER)
        self.season_download_btn.add_css_class("circular")
        self.season_download_btn.add_css_class("panel-round-btn")
        self.season_download_btn.set_visible(False)
        self.season_download_btn.connect("clicked", lambda b: self._on_download_season_clicked())
        search_row.append(self.season_download_btn)
        self.episodes_page_vbox.append(search_row)

        episodes_scroll = Gtk.ScrolledWindow()
        episodes_scroll.set_vexpand(True)
        episodes_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.episodes_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.episodes_list_box.set_margin_top(2)
        self.episodes_list_box.set_margin_bottom(4)
        self.episodes_list_box.set_margin_end(8)
        episodes_scroll.set_child(self.episodes_list_box)
        self.episodes_page_vbox.append(episodes_scroll)

        # Page 2: streams for the movie or the picked episode
        self.streams_page_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.sidebar_stack.add_named(self.streams_page_vbox, "streams")

        # "< S1 E1 · Pilot": back to the episode list
        self.stream_nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.stream_back_btn = Gtk.Button(icon_name="go-previous-symbolic")
        self.stream_back_btn.set_tooltip_text(_("Back to episodes"))
        self.stream_back_btn.add_css_class("flat")
        self.stream_back_btn.add_css_class("circular")
        self.stream_back_btn.connect("clicked", lambda b: self._close_streams_panel())
        self.stream_nav_box.append(self.stream_back_btn)

        self.stream_ep_title_label = Gtk.Label(label="")
        self.stream_ep_title_label.add_css_class("stream-ep-title")
        self.stream_ep_title_label.set_halign(Gtk.Align.START)
        self.stream_ep_title_label.set_hexpand(True)
        self.stream_ep_title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.stream_ep_title_label.set_visible(False)
        self.stream_nav_box.append(self.stream_ep_title_label)
        self.streams_page_vbox.append(self.stream_nav_box)

        # Compact summary (default): one row of [All N] [Direct N]
        # [Torrents N] [list]. A chip picks the stream type (and opens the
        # list); the list button only shows or hides the full view below
        # (resolution/provider filters and the stream rows of that type).
        self.stream_summary_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.stream_summary_box.add_css_class("stream-summary")

        chips_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        def _make_chip(title, tooltip):
            btn = Gtk.Button()
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            inner.set_halign(Gtk.Align.CENTER)
            inner.append(Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END))
            count = Gtk.Label(label="…")
            count.add_css_class("stream-chip-count")
            inner.append(count)
            btn.set_child(inner)
            btn.set_hexpand(True)
            btn.add_css_class("stream-chip")
            btn.set_tooltip_text(tooltip)
            btn._count_label = count
            chips_row.append(btn)
            return btn

        self.stream_all_chip = _make_chip(_("All"), "")
        self.stream_direct_chip = _make_chip(_("Direct"), "")
        self.stream_torrent_chip = _make_chip(_("Torrents"), "")
        self.stream_all_chip.connect("clicked", lambda b: self._on_stream_chip_clicked(0))
        self.stream_direct_chip.connect("clicked", lambda b: self._on_stream_chip_clicked(1))
        self.stream_torrent_chip.connect("clicked", lambda b: self._on_stream_chip_clicked(2))
        # Stands in for the three chips once a search found nothing; a click
        # searches again.
        self.stream_none_pill = Gtk.Button(label=_("No Streams"))
        self.stream_none_pill.set_hexpand(True)
        self.stream_none_pill.add_css_class("stream-chip")
        self.stream_none_pill.add_css_class("stream-none-pill")
        self.stream_none_pill.set_tooltip_text(_("Search for streams again"))
        self.stream_none_pill.set_visible(False)
        self.stream_none_pill.connect("clicked", lambda b: self.fetch_torrents_async(force=True))
        chips_row.append(self.stream_none_pill)

        self.stream_expand_btn = Gtk.ToggleButton(icon_name="pan-down-symbolic")
        self.stream_expand_btn.add_css_class("circular")
        self.stream_expand_btn.add_css_class("panel-round-btn")
        self.stream_expand_btn.add_css_class("stream-expand-btn")
        self.stream_expand_btn.set_valign(Gtk.Align.CENTER)
        chips_row.append(self.stream_expand_btn)
        self.stream_summary_box.append(chips_row)

    def _build_streams_page(self):
        self.streams_page_vbox.append(self.stream_summary_box)

        # Full view: filters and the stream list. Only this
        # wrapper is shown/hidden, since update_quality_dropdown keeps setting
        # the inner rows visible on every stream batch.
        self.stream_full_revealer = Gtk.Revealer()
        self.stream_full_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.stream_full_revealer.set_transition_duration(200)
        self.stream_full_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.stream_full_revealer.set_child(self.stream_full_box)
        self.streams_page_vbox.append(self.stream_full_revealer)
        # Hidden once fully collapsed, so it adds no box spacing under the card.
        self.stream_full_revealer.connect(
            "notify::child-revealed",
            lambda r, _p: r.set_visible(r.get_child_revealed() or r.get_reveal_child()))

        # Filters: [Stream Type] [Resolution] [Providers] dropdowns
        self.stream_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.stream_header_box.set_valign(Gtk.Align.CENTER)
        self.stream_header_box.add_css_class("stream-filters")
        self.stream_full_box.append(self.stream_header_box)

        # Source Filter Toggle Box (All / Direct / Torrents)
        self.source_segmented_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.source_segmented_box.add_css_class("linked")
        self.source_segmented_box.set_hexpand(True)
        self.source_segmented_box.set_halign(Gtk.Align.START)

        self.source_all_btn = Gtk.ToggleButton(label=_("All"))
        self.source_direct_btn = Gtk.ToggleButton(label=_("Direct"))
        self.source_torrent_btn = Gtk.ToggleButton(label=_("Torrents"))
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
        from . import api as _api
        torrents_off = _api.torrents_disabled()
        if torrents_off and self.source_idx == 2:
            # Preferences > Disable Torrents: a saved Torrents choice would
            # show an empty list. Use All for this page; the saved choice
            # stays for when torrents are turned back on.
            self.source_idx = 0
        self.source_torrent_btn.set_visible(not torrents_off)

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

        # The All / Direct / Torrents chips pick the stream type. This
        # dropdown filters by audio language, for this page only: the
        # languages the found streams name, Preferences > Audio Languages
        # first (details_streams.update_quality_dropdown fills it).
        self.selected_audio_filter = None  # None: every language
        self._audio_filter_keys = [None]
        self.audio_dropdown = Gtk.DropDown.new_from_strings([_("All Languages")])
        self.audio_dropdown.set_tooltip_text(_("Audio language"))
        self.audio_dropdown.add_css_class("panel-dropdown")
        _ellipsize_dropdown_label(self.audio_dropdown, centered=True)
        self.audio_dropdown.set_hexpand(True)
        self.audio_dropdown.connect("notify::selected", self._on_audio_dropdown_changed)
        self.stream_header_box.append(self.audio_dropdown)

        self.quality_dropdown = Gtk.DropDown.new_from_strings([_("All Resolutions")])
        self.quality_dropdown.set_tooltip_text(_("Resolution"))
        self.quality_dropdown.add_css_class("panel-dropdown")
        _ellipsize_dropdown_label(self.quality_dropdown, centered=True)
        self.quality_dropdown.set_hexpand(True)
        self.quality_dropdown.connect("notify::selected", self._on_quality_dropdown_changed)
        self.stream_header_box.append(self.quality_dropdown)

        # Provider Filter Dropdown
        # Its entries are compared by their English names.
        self.provider_dropdown = Gtk.DropDown.new_from_strings(["All Providers"])
        self.provider_dropdown.set_expression(i18n.display_expression())
        self.provider_dropdown.set_valign(Gtk.Align.CENTER)
        self.provider_dropdown.set_tooltip_text(_("Stream providers"))
        self.provider_dropdown.add_css_class("panel-dropdown")
        _ellipsize_dropdown_label(self.provider_dropdown, centered=True)
        self.provider_dropdown.set_hexpand(True)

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
                            finally:
                                self._ignore_source_toggle_signals = False

            GLib.idle_add(self.update_quality_dropdown)

        self.provider_dropdown.connect("notify::selected", on_provider_changed)
        self.stream_header_box.append(self.provider_dropdown)
        # Thin looping line under the filter dropdowns while providers are
        # searched (replaces the
        # spinner; same start/stop/set_visible interface).
        self.provider_spinner = _LoadingLine()
        self.provider_spinner.add_css_class("stream-card-loading")
        # Outside the full view, so loading still shows while collapsed. In
        # the chip card (no spacing), so the hidden line adds no height.
        self.stream_summary_box.append(self.provider_spinner)
        # The providers being asked right now, under the line while a search
        # runs (details_streams._update_asking_label).
        self.stream_asking_label = Gtk.Label(xalign=0)
        self.stream_asking_label.add_css_class("caption")
        self.stream_asking_label.add_css_class("dim-label")
        self.stream_asking_label.set_wrap(True)
        self.stream_asking_label.set_lines(2)
        self.stream_asking_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.stream_asking_label.set_margin_start(12)
        self.stream_asking_label.set_margin_end(12)
        self.stream_asking_label.set_margin_bottom(6)
        self.stream_asking_label.set_visible(False)
        self.stream_summary_box.append(self.stream_asking_label)
        # The "< S1 E1 · Pilot" row only exists for episodes.
        self.stream_back_btn.bind_property("visible", self.stream_nav_box, "visible", GObject.BindingFlags.SYNC_CREATE)
        self.update_provider_dropdown_model()

        # Holder for the backing quality toggles. Not shown: the resolution
        # dropdown stands in for them, and the manual "Check Direct" button is
        # gone (streams are checked and switched automatically).
        self.quality_row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        self.quality_row_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.quality_row_hbox.set_valign(Gtk.Align.CENTER)

        # Backing quality toggles (built by update_quality_dropdown); shown
        # through self.quality_dropdown instead.
        self.quality_button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.quality_button_box.add_css_class("linked")

        self.quality_row_box.append(self.quality_row_hbox)

        # Dropdown compatibility placeholders
        self.file_dropdown = Gtk.DropDown.new_from_strings([])
        self.episode_dropdown = Gtk.DropDown.new_from_strings([])

        # Streams List Scrolled Box
        streams_scroll = Gtk.ScrolledWindow()
        streams_scroll.set_vexpand(True)
        streams_scroll.set_overlay_scrolling(True)
        streams_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.streams_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.streams_list_box.set_margin_top(0)
        self.streams_list_box.set_margin_bottom(4)
        # Flush with the filter row on both sides.
        self.streams_list_box.set_margin_start(0)
        self.streams_list_box.set_margin_end(0)
        streams_scroll.set_child(self.streams_list_box)
        self.stream_full_box.append(streams_scroll)

        # Status / Buffering Label
        self.progress_label = Gtk.Label(label="")
        self.progress_label.set_halign(Gtk.Align.CENTER)
        self.progress_label.set_justify(Gtk.Justification.CENTER)
        self.progress_label.set_wrap(True)
        self.progress_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.progress_label.add_css_class("dim-label")
        # Only takes space with a message: an empty label still reserved a
        # text line (plus box spacing) under the collapsed stream card.
        self.progress_label.set_visible(False)
        self.progress_label.connect(
            "notify::label", lambda lbl, _p: lbl.set_visible(bool(lbl.get_label())))
        self.streams_page_vbox.append(self.progress_label)

    def _arm_stream_gate(self):
        from . import database
        # Set default stack page based on media_type / collections
        is_multi_item = (
            self.media_type in ["series", "anime"]
            or str(self.movie_stub.get("id", "")).startswith("ctmdb.")
            or self.movie_stub.get("type") == "collections"
            or "collection" in (self.movie_stub.get("title") or self.movie_stub.get("name") or "").lower()
        )
        self.stream_back_btn.set_visible(is_multi_item)
        self.sidebar_stack.set_visible_child_name("episodes" if is_multi_item else "streams")
        # Pages differ in height (the compact streams card is short).
        self.sidebar_stack.set_vhomogeneous(False)
        # The hidden page's width must not widen the shown one past the panel.
        self.sidebar_stack.set_hhomogeneous(False)
        self.sidebar_stack.connect("notify::visible-child-name", lambda *_a: self._apply_streams_expanded())
        self.stream_expand_btn.set_active(bool(database.get_setting("streams_panel_expanded", False)))
        self.stream_expand_btn.connect("toggled", self._on_stream_expand_toggled)
        self._apply_streams_expanded()
        self.update_sidebar_visibility()

        # The first automatic stream search waits for the full details, the
        # backdrop and the cast, then the Stream Search Delay more (see
        # _open_stream_gate): started together, the search's many provider
        # requests held up the backdrop, poster and cast photos.
        self._stream_gate_open = False
        self._stream_gate_opened_wait_started = time.monotonic()
        self._stream_gate_pending = False
        self._stream_gate_details_ready = False
        self._stream_gate_credits_ready = False
        self._stream_gate_settle_timer = 0
        self._stream_gate_timer = GLib.timeout_add(
            STREAM_GATE_TIMEOUT_MS + _stream_gate_settle_ms(), self._on_stream_gate_timeout)
        self.backdrop_pic.connect("notify::paintable", lambda *_a: self._maybe_open_stream_gate())

    def _load_initial_details(self):
        from . import database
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
        self._start_with_known_art()  # after the content filter's check
        self.load_details_async(force_refresh=not is_complete)
        if not getattr(self, "_details_load_started", False):
            # No details load to wait for.
            self._open_stream_gate("no details load")
