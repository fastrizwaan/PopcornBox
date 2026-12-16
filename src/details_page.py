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
from .loading_spinner import LoadingSpinner
from .utils import (
    playback_trace_step,
    open_uri,
)
import threading
import time
from .movie_widget import (
    load_image_into_picture,
)
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib, GObject, Gtk, Pango
from .window_common import (
    _is_event_set,
    _wrap_horizontal_carousel,
    _stream_matches_provider,
    is_torrent_stream,
    is_direct_stream,
    _normalize_stream_quality,
)
from .details_streams import DetailsStreamsMixin


# Longest the first stream search waits for the page's details, artwork and
# cast, on top of the delay it then lets the finished page settle for
# (Preferences → Streams → Stream Search Delay). It was 8 s when a search
# asked every provider at once; a tiered search (stream_tiers) starts with a
# few, and on a profile with nothing cached the artwork alone held the
# search back the whole 9 s.
STREAM_GATE_TIMEOUT_MS = 2000


def _stream_gate_settle_ms():
    from . import app_prefs
    try:
        return max(0, int(app_prefs.get("stream_search_delay_seconds"))) * 1000
    except Exception:
        return 0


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


def stream_history_label(entry, now=None):
    """A Played Before entry: "English · NetMirror · 1080p · 1.76 GB — 3 days ago".
    The language is the audio track that played, else the one the stream names."""
    from . import api
    from .media_languages import stream_audio_languages
    parts = []
    lang = str(entry.get("audio_track_lang") or "").strip()
    lang_name = api.get_language_name(lang) if lang else ""
    if not lang_name:
        named = stream_audio_languages(entry)
        lang_name = ", ".join(n.title() for n in named[:2])
    if lang_name:
        parts.append(lang_name)
    provider = entry.get("addon_name") or (entry.get("addon_names") or [None])[0]
    if provider:
        parts.append(str(provider))
    quality = str(entry.get("quality") or "").strip()
    if quality and quality.lower() != "unknown":
        parts.append(quality)
    size = str(entry.get("size") or "").strip()
    if not re.search(r"[KMGT]i?B", size, re.I):
        m = re.search(r"(\d+(?:\.\d+)?\s*[MGT]i?B)\b", str(entry.get("stream_title") or entry.get("title") or ""), re.I)
        size = m.group(1) if m else ""
    if size:
        parts.append(size)
    if len(parts) < 2:
        first = str(entry.get("stream_title") or entry.get("title") or entry.get("filename") or "").strip()
        first = first.splitlines()[0] if first else _("Stream")
        parts = [first[:60] + ("…" if len(first) > 60 else "")]
    label = " · ".join(parts)
    try:
        played = float(entry.get("played_at") or 0.0)
    except (TypeError, ValueError):
        played = 0.0
    if played:
        import datetime
        now = time.time() if now is None else now
        days = (datetime.date.fromtimestamp(now) - datetime.date.fromtimestamp(played)).days
        if days <= 0:
            when = _("today")
        elif days == 1:
            when = _("yesterday")
        elif days < 7:
            when = _("%d days ago") % days
        else:
            when = time.strftime("%d %b", time.localtime(played))
        label += f" — {when}"
    return label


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
        back_btn.set_tooltip_text("Back")
        back_btn.add_css_class("flat")
        def on_back_clicked(btn):
            if self.close_streams_panel_if_open():
                return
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
            # The fact lines look their ratings and facts up again too.
            self._cc_ratings = {}
            self._cc_rating_links = {}
            self._hero_lookup_facts = {}
            self._hero_lookup_key = None
            # Reload drops this title's cached stream lists: a plugin may have
            # relabelled its streams since (NetMirror listed its English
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
        # The poster is no longer shown (the backdrop carries the artwork);
        # the widget is kept because image loading still targets it.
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
        self.title_logo.connect("notify::paintable", self._on_title_logo_loaded)

        title_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_hbox.set_valign(Gtk.Align.START)
        self.title_hbox = title_hbox
        
        title_str = self.movie_stub.get("title", "")
        self.title_label = Gtk.Label(label=title_str if title_str else "Loading...")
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
        self.copy_btn.set_tooltip_text("Copy Title")
        self.copy_btn.add_css_class("details-osd-btn")
        self.copy_btn.add_css_class("circular")
        action_hbox.append(self.copy_btn)

        self.detail_fav_btn = Gtk.Button(icon_name="non-starred-symbolic")
        self.detail_fav_btn.set_tooltip_text("Add to Favorites")
        self.detail_fav_btn.add_css_class("details-osd-btn")
        self.detail_fav_btn.add_css_class("circular")
        action_hbox.append(self.detail_fav_btn)

        self.detail_seen_btn = Gtk.Button(icon_name="eye-closed-symbolic")
        self.detail_seen_btn.set_tooltip_text("Mark as Seen")
        self.detail_seen_btn.add_css_class("details-osd-btn")
        self.detail_seen_btn.add_css_class("circular")
        # Gold star / green eye while on; the icon is what the code toggles.
        self.detail_fav_btn.connect("notify::icon-name", self._sync_toggle_highlight, "starred-symbolic", "is-fav")
        self.detail_seen_btn.connect("notify::icon-name", self._sync_toggle_highlight, "eye-open-negative-filled-symbolic", "is-seen")
        action_hbox.append(self.detail_seen_btn)

        self.g_btn = Gtk.Button(icon_name="goa-account-google-symbolic")
        self.g_btn.set_tooltip_text("Search Online")
        self.g_btn.add_css_class("details-osd-btn")
        self.g_btn.add_css_class("circular")
        action_hbox.append(self.g_btn)

        self.share_btn = Gtk.MenuButton(icon_name="folder-publicshare-symbolic")
        self.share_btn.set_tooltip_text(_("Share"))
        self.share_btn.add_css_class("details-osd-btn")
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
        self.trailer_label = Gtk.Label(label="Trailer")
        self.trailer_box.append(self.trailer_icon)
        self.trailer_box.append(self.trailer_spinner)
        self.trailer_box.append(self.trailer_label)
        self.trailer_btn.set_child(self.trailer_box)
        self.trailer_btn.add_css_class("trailer-btn")
        self.trailer_btn.add_css_class("details-osd-btn")
        self.trailer_btn.set_tooltip_text("Watch Trailer")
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

        # Shown instead of the fact lines when the title is filtered (Kids
        # Safe Mode / Hide 18+).
        self.filtered_label = Gtk.Label(label="")
        self.filtered_label.set_halign(Gtk.Align.START)
        self.filtered_label.set_wrap(True)
        self.filtered_label.add_css_class("details-meta")
        self.filtered_label.set_visible(False)
        meta_detail_vbox.append(self.filtered_label)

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

        self.play_next_check = Gtk.CheckButton(label="Play Next Ep")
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

        self.crew_title_label = Gtk.Label(label="Crew")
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
        self.prev_season_btn.set_tooltip_text("Previous Season")
        self.prev_season_btn.add_css_class("circular")
        self.prev_season_btn.add_css_class("panel-round-btn")
        self.prev_season_btn.connect("clicked", lambda b: self._change_season_delta(-1))
        self.season_nav_box.append(self.prev_season_btn)

        self.season_dropdown = Gtk.DropDown.new_from_strings([])
        self.season_dropdown.set_valign(Gtk.Align.CENTER)
        self.season_dropdown.set_hexpand(True)
        self.season_dropdown.add_css_class("panel-dropdown")
        self.season_nav_box.append(self.season_dropdown)

        self.next_season_btn = Gtk.Button(icon_name="go-next-symbolic")
        self.next_season_btn.set_tooltip_text("Next Season")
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
        self.episodes_page_vbox.append(self.ep_search_entry)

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
            inner.append(Gtk.Label(label=title))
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
        self.stream_full_box.append(self.stream_header_box)

        # Source Filter Toggle Box (All / Direct / Torrents)
        self.source_segmented_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.source_segmented_box.add_css_class("linked")
        self.source_segmented_box.set_hexpand(True)
        self.source_segmented_box.set_halign(Gtk.Align.START)

        self.source_all_btn = Gtk.ToggleButton(label="All")
        self.source_direct_btn = Gtk.ToggleButton(label="Direct")
        self.source_torrent_btn = Gtk.ToggleButton(label="Torrents")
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
        self.audio_dropdown.set_hexpand(True)
        self.audio_dropdown.connect("notify::selected", self._on_audio_dropdown_changed)
        self.stream_header_box.append(self.audio_dropdown)

        self.quality_dropdown = Gtk.DropDown.new_from_strings([_("All Resolutions")])
        self.quality_dropdown.set_tooltip_text(_("Resolution"))
        self.quality_dropdown.add_css_class("panel-dropdown")
        self.quality_dropdown.set_hexpand(True)
        self.quality_dropdown.connect("notify::selected", self._on_quality_dropdown_changed)
        self.stream_header_box.append(self.quality_dropdown)

        # Provider Filter Dropdown
        self.provider_dropdown = Gtk.DropDown.new_from_strings(["All Providers"])
        self.provider_dropdown.set_valign(Gtk.Align.CENTER)
        self.provider_dropdown.set_tooltip_text(_("Stream providers"))
        self.provider_dropdown.add_css_class("panel-dropdown")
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
        self.progress_label.add_css_class("dim-label")
        # Only takes space with a message: an empty label still reserved a
        # text line (plus box spacing) under the collapsed stream card.
        self.progress_label.set_visible(False)
        self.progress_label.connect(
            "notify::label", lambda lbl, _p: lbl.set_visible(bool(lbl.get_label())))
        self.streams_page_vbox.append(self.progress_label)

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
        self.sidebar_stack.connect("notify::visible-child-name", lambda *_a: self._apply_streams_expanded())
        self.stream_expand_btn.set_active(bool(database.get_setting("streams_panel_expanded", False)))
        self.stream_expand_btn.connect("toggled", self._on_stream_expand_toggled)
        self._apply_streams_expanded()
        self.update_sidebar_visibility()

        # The first automatic stream search waits for the full details, the
        # artwork and the cast, then the Stream Search Delay more (see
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
        for picture in (self.backdrop_pic, self.poster):
            picture.connect("notify::paintable", lambda *_a: self._maybe_open_stream_gate())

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
        if not getattr(self, "_details_load_started", False):
            # No details load to wait for.
            self._open_stream_gate("no details load")

    def _collection_movie_data(self, episode_item, episode_num):
        """The movie item a collection entry opens as its own details page."""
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
        return movie_data

    def _collection_queue(self):
        """Every movie of this collection, in order, as the items they open as."""
        videos = getattr(self, "current_episodes", None) or getattr(self, "videos", None) or []
        queue = []
        for i, v in enumerate(videos):
            if isinstance(v, dict):
                queue.append(self._collection_movie_data(v, v.get("episode", i + 1)))
        return queue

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

    def _is_placeholder_channel_video(self, videos, details=None):
        """The channel's only "video" is the S1E1 stand-in api synthesizes
        (id ``<item id>:1:1``), not a real video of the channel."""
        if not self.is_channel or not isinstance(videos, list) or len(videos) != 1:
            return False
        video = videos[0] if isinstance(videos[0], dict) else {}
        stub = getattr(self, "movie_stub", {}) or {}
        owners = {stub.get("id"), stub.get("imdb_id"), (details or {}).get("id")}
        return str(video.get("id") or "") in {f"{o}:1:1" for o in owners if o}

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

    def _fetch_streams_after_episode_list(self):
        """Search the selected episode's streams; while the page is building
        its season and episode lists, only after the episode list is shown.

        Opening a series picks an episode by itself, and its stream search
        started at once: results streaming in took the UI thread from the
        episode list, which was still being added a slice at a time, so the
        list showed late. An episode the user picks searches at once."""
        if getattr(self, "_building_series_dropdowns", False):
            self._streams_after_episodes = True
        else:
            self.fetch_torrents_async(force=False)

    def _release_streams_after_episodes(self):
        if not getattr(self, "_streams_after_episodes", False):
            return
        self._streams_after_episodes = False
        if not getattr(self, "_destroyed", False) and self._is_current_details_page():
            self.fetch_torrents_async(force=False)

    def render_episodes_list(self):
        while child := self.episodes_list_box.get_first_child():
            self.episodes_list_box.remove(child)

        if not hasattr(self, 'current_episodes') or not self.current_episodes:
            empty_lbl = Gtk.Label(label="No items available")
            empty_lbl.add_css_class("dim-label")
            empty_lbl.set_margin_top(16)
            self.episodes_list_box.append(empty_lbl)
            self._release_streams_after_episodes()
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
            self._release_streams_after_episodes()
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
            thumb_pic.set_size_request(128, 72)
            thumb_pic.set_content_fit(Gtk.ContentFit.COVER)
            thumb_pic.add_css_class("ep-card-thumb")
            thumb_pic.set_overflow(Gtk.Overflow.HIDDEN)

            thumb_url = ep.get("thumbnail") or backdrop_cover
            if thumb_url:
                # Display size: a Gtk.Picture's natural size is the image's own.
                load_image_into_picture(thumb_url, thumb_pic, width=128, height=72)

            hbox.append(thumb_pic)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            vbox.set_hexpand(True)
            vbox.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            if self.is_channel:
                card_title_text = ep_title
            elif self.media_type in ["series", "anime"]:
                card_title_text = f"{ep_num}. {ep_title}"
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
                w_badge = Gtk.Label(label=_("Watched"))
                w_badge.add_css_class("ep-watched-badge")
                title_row.append(w_badge)

            vbox.append(title_row)

            if released:
                date_text = str(released).split('T')[0]
                try:
                    from datetime import datetime
                    date_text = datetime.strptime(date_text, "%Y-%m-%d").strftime("%b %-d, %Y")
                except ValueError:
                    pass
                date_lbl = Gtk.Label(label=date_text)
                date_lbl.add_css_class("ep-card-date")
                date_lbl.set_halign(Gtk.Align.START)
                vbox.append(date_lbl)

            # Compact rows (Stremio): the synopsis shows on the left once picked.
            if overview:
                btn.set_tooltip_text(overview[:300])

            hbox.append(vbox)
            if self.is_channel:
                opens_streams = getattr(self, "_channel_card_opens_streams", False)
                play_icon = Gtk.Image.new_from_icon_name(
                    "go-next-symbolic" if opens_streams else "media-playback-start-symbolic")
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
                            movie_data = self._collection_movie_data(episode_item, episode_num)
                            # The player's previous/next buttons step through
                            # the collection this movie was opened from.
                            self.window._collection_queue = self._collection_queue()
                            self.window._on_movie_clicked(movie_data)
                        return

                    # The user asked for this episode's streams: no waiting
                    # for artwork, and not the page's earlier pick first.
                    self._stream_gate_pending = False
                    self._open_stream_gate("episode clicked")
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
                            self.stream_ep_title_label.set_text(f"S{s_val} E{episode_num} · {this_ep_title}")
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
                    if self.is_channel and not getattr(self, "_channel_card_opens_streams", False):
                        self.render_episodes_list()
                        media_title = episode_item.get("title") or episode_item.get("name") or "Video"
                        if self.window:
                            self.window.show_player_loading("Loading video...", media_title)
                        self._auto_play_on_streams_loaded = True
                        self.fetch_torrents_async(force=True)
                    else:
                        self._open_streams_panel()
                        if self.media_type in ["series", "anime", "tv"] and not self.is_channel:
                            self._show_episode_details(episode_item)
                        self.render_episodes_list()
                        # Not forced: opening the episode the page already
                        # searched (or is searching) keeps those streams
                        # instead of clearing them and asking every provider
                        # again. The streams panel's reload still forces.
                        self.fetch_torrents_async(force=False)
                return cb

            btn.connect("clicked", make_ep_cb(ep, ep_num))
            return btn

        # Cards are added in slices of ~8 ms (at least one card), so clicks
        # and redraws get in between; a fixed 10 cards per slice blocked the
        # UI for long stretches on a long season.
        def append_batch(start_idx):
            if render_gen != getattr(self, '_ep_render_gen', 0) or getattr(self, '_destroyed', False):
                return False
            deadline = time.perf_counter() + 0.008
            i = start_idx
            while i < len(filtered_eps):
                self.episodes_list_box.append(build_ep_card(filtered_eps[i]))
                i += 1
                if time.perf_counter() >= deadline:
                    break
            if i < len(filtered_eps):
                GLib.idle_add(append_batch, i)
            else:
                self._release_streams_after_episodes()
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

        When no stream addon or plugin is installed or switched on (and the item
        is not playable by itself), do not show the stream providers widget on
        the right of movie details. See _can_play_streams.
        """
        if not hasattr(self, "sidebar_box"):
            return

        # Multi-item content (series, anime, channel, collections) lists its
        # episodes/videos in the panel, so it is always shown for them.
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
        should_show = self._can_play_streams(primary_id, details, working_stream, cw_item)
        self.sidebar_box.set_visible(should_show)

    @staticmethod
    def _is_local_media(value):
        """A downloaded file on this computer (plays without any stream source)."""
        if isinstance(value, dict):
            value = value.get("url") or value.get("stream_url") or value.get("file_path")
        text = str(value or "")
        return text.startswith(("/", "file://")) and not text.startswith("//")

    def _can_play_streams(self, primary_id, details=None, working_stream=None, cw_item=None):
        """Whether the stream panel and the Play button have anything to offer.

        An enabled stream source (Stremio addon with streams on, Nuvio scraper,
        custom plugin with its stream role on) is needed: with every source
        switched off the page looks as it does with none installed. Cached
        streams, a remembered working stream or a Continue Watching queue from
        those sources do not count. The exceptions play without a source: the
        item's own stream (a channel, a direct link) and a downloaded file.
        """
        from . import api
        details = details or {}
        if (self.movie_stub.get("stream_url") or self.movie_stub.get("magnet")
                or details.get("stream_url") or details.get("magnet")):
            return True
        if self._is_local_media(working_stream) or self._is_local_media((cw_item or {}).get("stream_url")):
            return True
        return bool(api.has_stream_addons(self.media_type, primary_id, only_working=False)
                    or api.has_stream_addons(self.media_type, None, only_working=False))

    def _open_streams_panel(self):
        """Switch the panel from the episode list to the picked episode's streams."""
        self._user_navigated_to_streams = True
        self.sidebar_stack.set_visible_child_name("streams")
        self.update_sidebar_visibility()

    # --- Compact streams summary --------------------------------------------

    def _on_stream_expand_toggled(self, btn):
        from . import database
        database.set_setting("streams_panel_expanded", bool(btn.get_active()))
        self._apply_streams_expanded()

    def _on_stream_chip_clicked(self, source_idx):
        """All / Direct / Torrents chip: pick that stream type (the same as
        the type dropdown) and show the full list."""
        btn = (self.source_all_btn, self.source_direct_btn, self.source_torrent_btn)[source_idx]
        btn.set_active(True)
        if not self.stream_expand_btn.get_active():
            self.stream_expand_btn.set_active(True)

    def _apply_streams_expanded(self):
        """Show or hide the full stream view. Collapsed on the streams page,
        the panel shrinks to the compact card instead of a tall empty pane."""
        if not hasattr(self, "stream_expand_btn"):
            return
        expanded = self.stream_expand_btn.get_active()
        if expanded:
            self.stream_full_revealer.set_visible(True)
        self.stream_full_revealer.set_reveal_child(expanded)
        if not expanded and not self.stream_full_revealer.get_child_revealed():
            # Already collapsed (first load): no transition will end to hide it.
            self.stream_full_revealer.set_visible(False)
        self.stream_full_revealer.set_vexpand(expanded)
        self.stream_expand_btn.set_tooltip_text(
            _("Hide stream list") if expanded else _("Show all streams and filters")
        )
        self.stream_expand_btn.set_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")
        on_streams = self.sidebar_stack.get_visible_child_name() == "streams"
        self.sidebar_box.set_valign(Gtk.Align.START if (on_streams and not expanded) else Gtk.Align.FILL)

    def close_streams_panel_if_open(self):
        """Back from an episode's / collection item's streams to the list.

        Returns True when the streams panel of a multi-item title was open
        and has been closed, so a Back press goes no further.
        """
        if getattr(self, "_destroyed", False) or not hasattr(self, "sidebar_stack"):
            return False
        if self.sidebar_stack.get_visible_child_name() != "streams":
            return False
        if not self.stream_back_btn.get_visible():
            return False
        self._close_streams_panel()
        return True

    def _close_streams_panel(self):
        """Back to the episode list; the hero shows the series again."""
        self._user_navigated_to_streams = False
        if hasattr(self, 'stream_ep_title_label'):
            self.stream_ep_title_label.set_visible(False)
        self.sidebar_stack.set_visible_child_name("episodes")
        self._show_series_details()
        self.update_sidebar_visibility()

    # --- Stream filter dropdowns ------------------------------------------
    # The source toggles and quality toggles remain the state other code
    # reads and sets; the dropdowns are the visible controls.

    def _on_audio_dropdown_changed(self, dropdown, _pspec):
        if getattr(self, "_syncing_filter_dropdowns", False):
            return
        idx = dropdown.get_selected()
        keys = getattr(self, "_audio_filter_keys", [None])
        key = keys[idx] if 0 <= idx < len(keys) else None
        if key == getattr(self, "selected_audio_filter", None):
            return
        # Only this page: not saved. Until the user picks one, the page
        # shows the first of Preferences > Audio Languages streams have.
        self.selected_audio_filter = key
        self._audio_filter_user_set = True
        self.update_quality_dropdown()

    def set_audio_filter_options(self, keys, labels):
        """Show these audio entries (after All Languages) in the dropdown."""
        if not hasattr(self, "audio_dropdown"):
            return
        keys = [None] + list(keys)
        labels = [_("All Languages")] + list(labels)
        self._syncing_filter_dropdowns = True
        try:
            model = self.audio_dropdown.get_model()
            current = [model.get_string(i) for i in range(model.get_n_items())] if model else []
            if current != labels:
                self.audio_dropdown.set_model(Gtk.StringList.new(labels))
            self._audio_filter_keys = keys
            sel = getattr(self, "selected_audio_filter", None)
            idx = keys.index(sel) if sel in keys else 0
            if self.audio_dropdown.get_selected() != idx:
                self.audio_dropdown.set_selected(idx)
            self.audio_dropdown.set_sensitive(len(keys) > 1)
        finally:
            self._syncing_filter_dropdowns = False

    def _on_quality_dropdown_changed(self, dropdown, _pspec):
        if getattr(self, "_syncing_filter_dropdowns", False):
            return
        idx = dropdown.get_selected()
        buttons = list(getattr(self, "quality_buttons", []) or [])
        if 0 <= idx < len(buttons) and not buttons[idx].get_active():
            buttons[idx].set_active(True)

    def _sync_filter_dropdowns(self):
        """Mirror the backing quality toggles into the Resolution dropdown."""
        if not hasattr(self, "quality_dropdown"):
            return
        self._syncing_filter_dropdowns = True
        try:
            buttons = list(getattr(self, "quality_buttons", []) or [])
            labels = [(_("All Resolutions") if b.get_label() == "All" else b.get_label()) for b in buttons]
            model = self.quality_dropdown.get_model()
            current = [model.get_string(i) for i in range(model.get_n_items())] if model else []
            if labels and current != labels:
                self.quality_dropdown.set_model(Gtk.StringList.new(labels))
            active = next((i for i, b in enumerate(buttons) if b.get_active()), 0)
            if labels and self.quality_dropdown.get_selected() != active:
                self.quality_dropdown.set_selected(active)
            self.quality_dropdown.set_sensitive(bool(labels) and self.quality_button_box.get_visible())
        finally:
            self._syncing_filter_dropdowns = False

    def update_quality_dropdown(self):
        DetailsStreamsMixin.update_quality_dropdown(self)
        self._sync_filter_dropdowns()

    # --- Episode details in the hero (Stremio style) ------------------------

    def _show_episode_details(self, ep):
        """Replace the series overview on the left with the picked episode."""
        from datetime import datetime
        title = ep.get("title") or ep.get("name") or _("Episode {n}").format(n=ep.get("episode", ""))
        self.ep_info_title.set_text(title)
        self.ep_info_title.set_tooltip_text(title)
        parts = []
        released = str(ep.get("released") or ep.get("air_date") or ep.get("firstAired") or "").split("T")[0]
        if released:
            try:
                parts.append(datetime.strptime(released, "%Y-%m-%d").strftime("%b %-d, %Y"))
            except ValueError:
                parts.append(released)
        runtime = ep.get("runtime") or (getattr(self, "movie_details", None) or {}).get("runtime")
        if runtime:
            parts.append(f"{runtime} min" if str(runtime).isdigit() else str(runtime))
        self.ep_info_meta.set_text("      ".join(parts))
        self.ep_info_meta.set_visible(bool(parts))
        overview = (ep.get("overview") or ep.get("description") or "").strip()
        self.ep_info_overview.set_text(overview)
        self.ep_info_overview.set_tooltip_text(overview or None)
        self.ep_info_overview.set_visible(bool(overview))
        thumb = ep.get("thumbnail") or ep.get("still") or ""
        self.ep_info_thumb.set_visible(bool(thumb))
        if thumb:
            # Decoded at display size: a Gtk.Picture takes the image's own size.
            load_image_into_picture(thumb, self.ep_info_thumb, width=224, height=126, is_priority=True)
        for w in self._series_info_widgets:
            w.set_visible(False)
        self.ep_info_box.set_visible(True)
        self._queue_hero_fit()

    def _show_series_details(self):
        if not hasattr(self, "ep_info_box") or not self.ep_info_box.get_visible():
            return
        self.ep_info_box.set_visible(False)
        for w in self._series_info_widgets:
            w.set_visible(bool(getattr(w, "_series_had_content", True)))
        self.genre_label.set_visible(bool(self.genre_label.get_text()))
        self.catalog_source_label.set_visible(bool(self.catalog_source_label.get_text()) and self.catalog_source_label.get_text() != "")
        self._queue_hero_fit()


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
        self._details_load_started = True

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
                        self._stream_gate_details_ready = True
                        self._maybe_open_stream_gate()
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
                        # The streams panel is always the stack's page now, so
                        # only the user's episode pick decides for series.
                        if self.media_type not in ["series", "anime", "tv"] or getattr(self, '_user_navigated_to_streams', False):
                            print(
                                f"[STREAM DEBUG] details refresh triggers stream lookup media={self.media_type!r} "
                                f"user_navigated={getattr(self, '_user_navigated_to_streams', False)}"
                            )
                            self.fetch_torrents_async(force=False)
                        else:
                            print(
                                f"[STREAM DEBUG] details refresh does not trigger stream lookup media={self.media_type!r} "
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
                        c_media = self.media_type
                        if str(details.get("metadata_source", "")).lower() == "tmdb" and details.get("tmdb_id"):
                            c_id = f"tmdb:{details['tmdb_id']}"
                            c_media = "series" if self._tmdb_kind(details) == "tv" else "movie"
                        elif not str(c_id).startswith("tt"):
                            # Provider ids (bollyflix:...) resolve best through their IMDb alias.
                            c_id = next((str(i) for i in (details.get("imdb_id"), *(self.movie_stub.get("alias_ids") or []))
                                         if i and str(i).startswith("tt")), c_id)
                        c_title = details.get("title") or self.movie_stub.get("title")
                        cc = fetch_credits_and_companies(c_id, c_media, title=c_title)
                        if self._destroyed or _is_event_set(getattr(self, 'page_abort_event', None)):
                            return
                        cc = cc or {}
                        if str(details.get("rating_source") or ("TMDB" if str(details.get("metadata_source", "")).lower() == "tmdb" else "IMDb")) == "TMDB":
                            # TMDB metadata carries no IMDb rating; Cinemeta does.
                            tt_id = next((str(i) for i in (details.get("imdb_id"), details.get("id"), *(self.movie_stub.get("alias_ids") or []))
                                          if i and str(i).startswith("tt")), None)
                            if tt_id:
                                from . import api as _api
                                kind = "series" if self.media_type in ("series", "anime", "tv") else "movie"
                                meta = _api._get_cached_request(
                                    f"https://v3-cinemeta.strem.io/meta/{kind}/{tt_id.split(':')[0]}.json", max_age_hours=24, timeout=5.0)
                                rating = ((meta or {}).get("meta") or {}).get("imdbRating")
                                if rating:
                                    cc["imdb_rating"] = rating
                        if not cc.get("logo"):
                            # Stremio's artwork service when TMDB has no logo.
                            tt = next((str(i) for i in (details.get("imdb_id"), details.get("id"), *(self.movie_stub.get("alias_ids") or []))
                                       if i and str(i).startswith("tt")), None)
                            if tt and not details.get("logo"):
                                cc["logo"] = f"https://images.metahub.space/logo/medium/{tt.split(':')[0]}/img"
                        if cc and (cc.get("cast") or cc.get("crew") or cc.get("production_companies") or cc.get("networks")
                                   or cc.get("logo") or cc.get("recommendations") or cc.get("tmdb_rating") or cc.get("imdb_rating")):
                            details["credits_data"] = cc
                            def apply_credits():
                                if fetch_id == self._details_fetch_id and self._is_current_details_page() and not _is_event_set(getattr(self, 'page_abort_event', None)):
                                    self.render_cast_and_production(cc)
                                    self._apply_tmdb_extras(cc)
                                return False
                            GLib.idle_add(apply_credits)
                    except Exception as e:
                        print(f"[CREDITS] Failed to fetch credits: {e}")
                    finally:
                        # Queued after apply_credits: the cast is on the page first.
                        GLib.idle_add(self._on_stream_gate_credits_done, fetch_id)

                threading.Thread(target=fetch_credits, daemon=True).start()
            else:
                print(f"[CARD CLICK Step 7 WARNING] api.fetch_movie_details returned None for '{item_id}'")
                GLib.idle_add(lambda: self._open_stream_gate("no details") and False)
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

    def _on_stream_gate_credits_done(self, fetch_id):
        if fetch_id == getattr(self, "_details_fetch_id", fetch_id):
            self._stream_gate_credits_ready = True
            self._maybe_open_stream_gate()
        return False

    def _maybe_open_stream_gate(self):
        """Open the Stream Search Delay after the full details are applied, the
        backdrop and poster they asked for are showing and the cast is in."""
        if getattr(self, "_stream_gate_open", True) or not self._stream_gate_details_ready:
            return
        if not getattr(self, "_stream_gate_credits_ready", True):
            return
        if getattr(self, "_wanted_backdrop_url", None) and self.backdrop_pic.get_paintable() is None:
            return
        if self.poster.get_paintable() is None and getattr(self, "_loaded_poster_url", None):
            return
        if getattr(self, "_stream_gate_settle_timer", 0):
            return
        delay = _stream_gate_settle_ms()
        if delay <= 0:
            self._open_stream_gate("page loaded")
            return
        self._stream_gate_settle_timer = GLib.timeout_add(delay, self._on_stream_gate_settled)

    def _on_stream_gate_settled(self):
        self._stream_gate_settle_timer = 0
        self._open_stream_gate("page loaded")
        return False

    def _cancel_stream_gate_timers(self):
        for name in ("_stream_gate_timer", "_stream_gate_settle_timer"):
            if getattr(self, name, 0):
                GLib.source_remove(getattr(self, name))
                setattr(self, name, 0)

    def _on_stream_gate_timeout(self):
        self._stream_gate_timer = 0
        waiting = [name for name, pending in (
            ("details", not getattr(self, "_stream_gate_details_ready", True)),
            ("cast", not getattr(self, "_stream_gate_credits_ready", True)),
            ("backdrop", bool(getattr(self, "_wanted_backdrop_url", None))
             and self.backdrop_pic.get_paintable() is None),
            ("poster", self.poster.get_paintable() is None and bool(getattr(self, "_loaded_poster_url", None))),
        ) if pending]
        self._open_stream_gate("timeout, still loading: " + (", ".join(waiting) or "nothing"))
        return False

    def _open_stream_gate(self, reason=""):
        """Let stream searches run, and start the one that waited."""
        if getattr(self, "_stream_gate_open", True):
            return
        self._stream_gate_open = True
        self._cancel_stream_gate_timers()
        print(f"[STREAM DEBUG] stream search released ({reason})")
        started = getattr(self, "_stream_gate_opened_wait_started", None)
        if started is not None:
            from .utils import stream_search_log
            title = (self.movie_stub or {}).get("title") or (self.movie_stub or {}).get("name") or ""
            stream_search_log(f"page {title!r}: search started {time.monotonic() - started:.1f}s after "
                              f"the page opened ({reason})")
        if self._stream_gate_pending and not self._destroyed and self._is_current_details_page():
            self._stream_gate_pending = False
            self.fetch_torrents_async(force=False)

    def _lockdown_filtered_content(self, badge=None):
        self._is_content_filtered = True
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()
        # A stream search started from the card (before details showed the
        # title is filtered) listens on its own event; stop it too.
        stream_abort = getattr(self, "stream_abort_event", None)
        if stream_abort is not None:
            stream_abort.set()
        self._fetching_streams = False
        # The card that opened this page passed the filters only because it
        # had no rating yet; hide it (and copies in other rows) right away.
        try:
            from .movie_widget import hide_cards_for_item
            hide_cards_for_item(getattr(self, "window", None), self.movie_stub)
        except Exception as e:
            print(f"[SAFE SEARCH] hiding filtered cards failed: {e}")
        self.torrents = []
        self._last_torrents_hash = None
        self.current_t_list = []
        self.selected_torrent = None
        if hasattr(self, "continue_btn") and self.continue_btn:
            self.continue_btn.set_visible(False)
            self.continue_btn.set_sensitive(False)
        self._set_restart_visible(False)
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
            self.title_label.set_tooltip_text(None)  # never the filtered title's name
        # The notice replaces the fact lines; they stay hidden (also when the
        # series view comes back) and are no longer refilled.
        if hasattr(self, "hero_facts") and self.hero_facts:
            self.hero_facts._series_had_content = False
            self.hero_facts.set_visible(False)
        from . import database
        if database.is_kids_safe_mode():
            det = getattr(self, "movie_details", {}) or {}
            sub_badge = badge or det.get("certification") or self.movie_stub.get("certification") or ""
            cert_txt = f" (Rated {sub_badge})" if sub_badge else ""
            if hasattr(self, "desc_label") and self.desc_label:
                self.desc_label.set_text(_(f"This content{cert_txt} is filtered because 'Kids Safe Mode (Under 16)' is enabled in Preferences."))
            notice = _("Mature Content Filtered (Kids Safe Mode)")
        elif database.is_18_only_mode():
            if hasattr(self, "desc_label") and self.desc_label:
                self.desc_label.set_text(_("This content is filtered because '18+ Only' is enabled in Preferences."))
            notice = _("Rated Below 18 (18+ Only)")
        elif database.is_adults_only_mode():
            if hasattr(self, "desc_label") and self.desc_label:
                self.desc_label.set_text(_("This content is filtered because 'R-Rated & 18+ Only' is enabled in Preferences."))
            notice = _("Rated Below R (R-Rated & 18+ Only)")
        else:
            if hasattr(self, "desc_label") and self.desc_label:
                self.desc_label.set_text(_("This content is filtered because 'Hide 18+ / Explicit Content' is enabled in Preferences."))
            notice = _("18+ / Explicit Content Blocked")
        if hasattr(self, "meta_label") and self.meta_label:
            self.meta_label.set_text(notice)
        if hasattr(self, "filtered_label") and self.filtered_label:
            self.filtered_label.set_text(notice)
            self.filtered_label.set_visible(True)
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

    def _set_restart_visible(self, visible):
        """Offer Play from Beginning in the split button's dropdown."""
        self._restart_available = bool(visible)
        self._refresh_continue_menu()

    def _set_best_stream_visible(self, visible):
        """Offer Play Best Stream: Continue plays the remembered link, this
        picks one by the ranking rules (Preferences > Streams) instead."""
        self._best_stream_available = bool(visible)
        self._refresh_continue_menu()

    def _refresh_continue_menu(self):
        menu_btn = getattr(self, "continue_menu_btn", None)
        menu = getattr(self, "_continue_menu", None)
        if menu_btn is None or menu is None:
            return
        menu.remove_all()
        if getattr(self, "_restart_available", False):
            menu.append(_("Play from Beginning"), "details.play-from-beginning")
        if getattr(self, "_best_stream_available", False):
            menu.append(_("Play Best Stream"), "details.play-best-stream")
        history = getattr(self, "_stream_history", None) or []
        if history:
            # Streams that played before: one in another language, say, can
            # be played again days later.
            section = Gio.Menu()
            now = time.time()
            labels = [stream_history_label(entry, now) for entry in history]
            for idx, entry in enumerate(history):
                label = labels[idx]
                if labels.count(label) > 1:
                    # Two streams alike in language, provider and quality.
                    hint = str(entry.get("stream_title") or entry.get("title") or "").strip()
                    hint = hint.splitlines()[0] if hint else ""
                    if hint:
                        label += f" ({hint[:40]}{'…' if len(hint) > 40 else ''})"
                item = Gio.MenuItem.new(label, None)
                item.set_action_and_target_value("details.play-history", GLib.Variant("i", idx))
                section.append_item(item)
            menu.append_section(_("Played Before"), section)
        visible = menu.get_n_items() > 0
        menu_btn.set_visible(visible)
        if visible:
            self.continue_split.add_css_class("has-menu")
        else:
            self.continue_split.remove_css_class("has-menu")

    def _on_continue_clicked(self, btn):
        """Continue with the remembered link (the one that last played)."""
        self._play_mode = "remembered"
        self.on_watch_clicked(btn)

    def _load_stream_history(self):
        """Read the streams that played for this title (the selected episode)."""
        from . import database
        is_series = self.media_type in ["series", "anime", "tv"] and not getattr(self, "is_channel", False)
        season = getattr(self, "selected_season", None) if is_series else None
        episode = getattr(self, "selected_episode", None) if is_series else None
        ids = self._playback_ids()
        try:
            self._stream_history = database.get_stream_history(ids, season, episode) if ids else []
        except Exception:
            self._stream_history = []
        self._refresh_continue_menu()

    def _on_play_history_clicked(self, idx):
        """Play a stream from Played Before as Continue would: its fresh copy
        from the list when there is one, at the saved position."""
        history = getattr(self, "_stream_history", None) or []
        if not 0 <= idx < len(history):
            return
        self._user_explicitly_selected_stream = False
        self.selected_torrent = None
        if hasattr(self, "_clear_stream_row_highlight"):
            self._clear_stream_row_highlight()
        self.remembered_working_stream = dict(history[idx])
        self._on_continue_clicked(None)

    def _on_play_best_clicked(self, btn):
        """Play the stream the ranking rules pick, ignoring a remembered link
        and any stream picked in the list."""
        self._play_mode = "rules"
        self._user_explicitly_selected_stream = False
        self.selected_torrent = None
        if hasattr(self, "_clear_stream_row_highlight"):
            self._clear_stream_row_highlight()
        self.on_watch_clicked(btn)

    @staticmethod
    def _sync_toggle_highlight(btn, _pspec, on_icon, css_class):
        if btn.get_icon_name() == on_icon:
            btn.add_css_class(css_class)
        else:
            btn.remove_css_class(css_class)

    def _playback_ids(self):
        """Every id the Continue Watching row of this title may be stored under."""
        ids = []
        det = getattr(self, "movie_details", None) or {}
        for src in (self.movie_stub.get("alias_ids") or []) + [
                self.movie_stub.get("id"), self.movie_stub.get("imdb_id"), det.get("id"), det.get("imdb_id")]:
            if src and str(src) not in ids:
                ids.append(str(src))
        sel_v = getattr(self, "selected_video", None)
        if isinstance(sel_v, dict):
            for src in (sel_v.get("id"), sel_v.get("imdb_id")):
                if src and str(src) not in ids:
                    ids.append(str(src))
        return ids

    def _on_restart_clicked(self, btn):
        """Play what Continue would play, from 0:00 instead of the saved position."""
        import time
        is_series = self.media_type in ["series", "anime", "tv"] and not self.is_channel
        if self.window:
            self.window._start_from_beginning = {
                "ids": self._playback_ids(),
                "season": getattr(self, "selected_season", None) if is_series else None,
                "episode": getattr(self, "selected_episode", None) if is_series else None,
                # Streams may still be loading; an abandoned request must not
                # make some later playback start from 0:00.
                "until": time.time() + 120,
            }
        self._on_continue_clicked(btn)

    def update_continue_btn(self, details=None):
        from . import database, api
        self._set_restart_visible(False)
        self._set_best_stream_visible(False)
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
                catalog_plugin_id = self.movie_stub.get("catalog_plugin_id") or det.get("catalog_plugin_id")
                if catalog_plugin_id:
                    cw_item["catalog_plugin_id"] = catalog_plugin_id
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
        self._set_best_stream_visible(bool(working_stream))
        self._load_stream_history()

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

        if not self._can_play_streams(primary_id, details, working_stream, cw_item):
            # Every stream source is off (or none is installed): no Play button.
            self.continue_btn.set_visible(False)
            self._set_best_stream_visible(False)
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
                self._set_restart_visible(True)
            else:
                lbl_parts.append("Play")
                lbl_parts.append(f"S{s_label}:E{e_label}")
                self.continue_btn.set_tooltip_text(f"Play Season {s_label} Episode {e_label}")

            lbl_text = " ".join(lbl_parts)
            self.continue_label.set_text(lbl_text)
            self.continue_btn.set_visible(True)

            self._continue_btn_hid = self.continue_btn.connect("clicked", self._on_continue_clicked)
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
                self._set_restart_visible(True)
            elif self.is_channel:
                self.continue_label.set_text(_("Watch"))
                self.continue_btn.set_tooltip_text(_("Watch Live TV"))
            else:
                lbl_text = f"Play {v_title}" if v_title else "Play"
                self.continue_label.set_text(lbl_text)
                self.continue_btn.set_tooltip_text(lbl_text)
            self.continue_btn.set_visible(True)

            self._continue_btn_hid = self.continue_btn.connect("clicked", self._on_continue_clicked)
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
                self._set_restart_visible(True)
            else:
                self.continue_label.set_text("Play")
                self.continue_btn.set_tooltip_text("Play Movie")
            self.continue_btn.set_visible(True)

            self._continue_btn_hid = self.continue_btn.connect("clicked", self._on_continue_clicked)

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
            self._wanted_backdrop_url = details.get("background")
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
        # Held to two lines: the full title is in the tooltip.
        self.title_label.set_tooltip_text(d_title or None)

        # Disconnect any previously connected signal handlers before reconnecting
        # to avoid duplicate callbacks when build_ui() is called a second time.
        for attr in ('_copy_btn_hid', '_g_btn_hid', '_imdb_btn_hid',
                     '_fav_btn_hid', '_seen_btn_hid', '_trailer_btn_hid',
                     '_continue_btn_hid', '_ep_dropdown_hid', '_season_dropdown_hid', '_tmdb_btn_hid'):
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
                        '_tmdb_btn_hid': self.tmdb_btn,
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
            meta_parts.append(str(details.get("certification")))
        if details.get("runtime"):
            meta_parts.append(str(details.get("runtime")))
        lang = details.get("language")
        if lang and str(lang).strip().lower() != "english":
            meta_parts.append(str(lang).strip())
        self.meta_label.set_text("  ·  ".join(meta_parts))

        genres = details.get("genre") or details.get("genres") or []
        if isinstance(genres, str):
            genres = [g for g in re.split(r"\s*,\s*", genres) if g]
        genres = [str(g).strip() for g in genres if g and str(g).strip()]
        self.genre_label.set_text(" • ".join(genres[:4]))
        self.genre_label.set_visible(bool(genres))

        # IMDb and TMDB badges. With TMDB metadata, imdbRating holds TMDB's
        # vote average, so it is shown as TMDB, never labelled IMDb.
        imdb_id = next((str(i) for i in (details.get("imdb_id"), details.get("id"), self.movie_stub.get("imdb_id"),
                                          *(self.movie_stub.get("alias_ids") or [])) if i and str(i).startswith("tt")), None)
        tmdb_id = details.get("tmdb_id")
        tmdb_metadata = str(details.get("metadata_source", "")).lower() == "tmdb" and bool(tmdb_id)
        rating_source = details.get("rating_source") or ("TMDB" if tmdb_metadata else "IMDb")
        raw_rating = details.get("imdbRating") or details.get("rating") or details.get("vote_average") or ""
        imdb_rating = None if rating_source == "TMDB" else raw_rating
        tmdb_rating = details.get("tmdb_rating") or (raw_rating if rating_source == "TMDB" else None)
        tmdb_kind = self._tmdb_kind(details)
        self._set_rating_badge(self.imdb_btn, self.imdb_value_label, imdb_rating,
                               f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None, "_imdb_btn_hid")
        self._set_rating_badge(self.tmdb_btn, self.tmdb_value_label, tmdb_rating,
                               f"https://www.themoviedb.org/{tmdb_kind}/{tmdb_id}" if tmdb_id else None, "_tmdb_btn_hid")
        self._rating_links = {
            "IMDb": f"https://www.imdb.com/title/{imdb_id.split(':')[0]}/" if imdb_id else None,
            "TMDB": f"https://www.themoviedb.org/{tmdb_kind}/{tmdb_id}" if tmdb_id else None,
        }
        # Replaced, not merged: a rating these details no longer carry (say
        # a card's TMDB score first taken for IMDb's) must not linger.
        from .home_hero import rating_text
        self._page_ratings = {k: v for k, v in (("imdb_rating", rating_text(imdb_rating)),
                                                ("tmdb_rating", rating_text(tmdb_rating))) if v}
        self._refresh_hero_facts(details)

        if details.get("logo"):
            self._set_title_logo(details.get("logo"))
            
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

        if self.ep_info_box.get_visible():
            for w in self._series_info_widgets:
                w.set_visible(False)

        new_desc = str(details.get("description") or details.get("overview") or "").strip()
        current_desc = self.desc_label.get_text().strip() if hasattr(self, "desc_label") and self.desc_label else ""
        if not current_desc or current_desc in ("Loading...", "No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
            self.desc_label.set_text(new_desc)
        elif new_desc and (not current_desc or (len(current_desc) < 30 and len(new_desc) > len(current_desc))):
            self.desc_label.set_text(new_desc)
        
        cast_str = ", ".join(details.get("cast", []))
        if cast_str and not self.cast_section_box.get_visible():
            self.cast_label.set_text(f"Cast: {cast_str}")
            # Not in the layout: it appeared, then vanished when the cast row
            # loaded, shifting everything below it.
            self.cast_label.set_visible(False)
        else:
            self.cast_label.set_visible(False)

        self._queue_hero_fit()
        if details.get("credits_data"):
            self.render_cast_and_production(details["credits_data"])
            self._apply_tmdb_extras(details["credits_data"])
            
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
            # A live TV channel has no videos of its own; api adds a
            # placeholder S1E1 for every "tv" item. Its card opens the
            # channel's links, like an episode, instead of auto-playing one.
            self._channel_card_opens_streams = self._is_placeholder_channel_video(videos, details)

            self.stream_back_btn.set_visible(has_multiple)
            if self.is_channel:
                self.stream_back_btn.set_tooltip_text(_("Back to videos"))
            elif self.media_type in ["series", "anime"]:
                self.stream_back_btn.set_tooltip_text(_("Back to episodes"))
            else:
                self.stream_back_btn.set_tooltip_text(_("Back to movies"))
            if has_multiple and not getattr(self, '_user_navigated_to_streams', False):
                self.sidebar_stack.set_visible_child_name("episodes")
            else:
                self.sidebar_stack.set_visible_child_name("streams")
            self.update_sidebar_visibility()

            if hasattr(self, 'ep_search_entry'):
                if self.is_channel:
                    self.ep_search_entry.set_placeholder_text("Search videos...")
                elif self.media_type in ["series", "anime"]:
                    self.ep_search_entry.set_placeholder_text(_("search videos"))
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

            is_episodic = not self.is_channel and (len(self.seasons) > 1 or self.media_type in ["series", "anime"])
            show_seasons = is_episodic and len(self.seasons) > 1
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(show_seasons)
            if hasattr(self, 'season_single_label'):
                only = self.seasons[0] if self.seasons else 1
                self.season_single_label.set_text((_("Specials") if only == 0 else _("Season {n}").format(n=only)).upper())
                self.season_single_label.set_visible(is_episodic and not show_seasons)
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
                            self.stream_ep_title_label.set_text(f"S{s_val} E{self.selected_episode} · {ep_title}")
                        else:
                            self.stream_ep_title_label.set_text(f"▶ {ep_title}")
                        self.stream_ep_title_label.set_visible(True)
                    self.update_continue_btn()
                    if not getattr(self, "_suppress_stream_reload", False):
                        self._fetch_streams_after_episode_list()
                    self.render_episodes_list()
                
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
                    if not getattr(self, "_suppress_stream_reload", False):
                        self._fetch_streams_after_episode_list()
                    self.render_episodes_list()
                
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
                # Play was clicked before the list existed: play now.
                self._play_pending_episode()
        elif self.media_type in ["series", "anime", "tv"] and not self.is_channel:
            self.sidebar_stack.set_visible_child_name("episodes")
            self.update_sidebar_visibility()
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

    @staticmethod
    def _build_rating_badge(source, css_class):
        """[IMDb 7.4]-style badge button; the value label is returned too."""
        btn = Gtk.Button()
        btn.add_css_class("rating-badge")
        btn.add_css_class(css_class)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tag = Gtk.Label(label=source)
        tag.add_css_class("rating-badge-tag")
        value = Gtk.Label(label="")
        value.add_css_class("rating-badge-value")
        box.append(tag)
        box.append(value)
        btn.set_child(box)
        btn.set_visible(False)
        return btn, value

    def _set_rating_badge(self, btn, value_label, rating, url, hid_attr):
        old = getattr(self, hid_attr, None)
        if old:
            try:
                btn.disconnect(old)
            except Exception:
                pass
            setattr(self, hid_attr, None)
        text = ""
        if rating not in (None, "", 0, "0", "0.0", "N/A"):
            try:
                text = f"{float(rating):.1f}"
            except (TypeError, ValueError):
                text = str(rating)
        if not text:
            btn.set_visible(False)
            return
        value_label.set_text(text)
        btn.set_tooltip_text(url or "")
        btn.set_sensitive(bool(url))
        if url:
            setattr(self, hid_attr, btn.connect("clicked", lambda b: open_uri(url, self.window)))
        btn.set_visible(True)

    def _set_title_logo(self, url):
        if not url or url == self._title_logo_url:
            return
        self._title_logo_url = url
        # Decoded at 2x the display box for HiDPI, from the largest artwork
        # (TMDB's original rather than its 500px copy), and only ever shrunk,
        # so it is resized once and stays crisp. LogoPicture shows it at the
        # box size.
        from .title_logos import sized_logo_url
        max_w, max_h = self.TITLE_LOGO_MAX
        load_image_into_picture(sized_logo_url(url, max_w * 2), self.title_logo,
                                width=max_w * 2, height=max_h * 2, crop=False,
                                upscale=False, is_priority=True)

    # Gap between title + genres and the rest of the hero: it stretches so the
    # hero fills the first screen and the next section starts below the fold
    # (HERO_FOLD_SLACK past it, covering the section's own top spacing), but
    # never beyond HERO_GAP_MAX, so very tall screens do not get a huge hole.
    HERO_GAP_MIN = 32
    HERO_GAP_MIN_EPISODE = 8   # the picked episode's block is tall
    HERO_GAP_MAX = 360
    HERO_FOLD_SLACK = 0

    def _queue_hero_fit(self):
        if getattr(self, "_hero_fit_pending", False):
            return
        self._hero_fit_pending = True
        GLib.idle_add(self._fit_hero_to_view)

    def _fit_hero_to_view(self):
        """Pin the hero's bottom group (buttons, ratings, synopsis) to the
        bottom of the first screen: the hero is one screen tall (plus
        HERO_FOLD_SLACK) and the gap under the genres absorbs the rest, so
        content arriving above or below never moves the group. On very tall
        screens the gap stops at HERO_GAP_MAX."""
        self._hero_fit_pending = False
        if getattr(self, "_destroyed", False):
            return False
        page = int(self._left_vadjustment.get_page_size())
        if page <= 0:
            return False
        width = self.hero_detail_vbox.get_width() or 600
        _min, natural, _b1, _b2 = self.hero_detail_vbox.measure(Gtk.Orientation.VERTICAL, width)
        content = natural + self.hero_detail_vbox.get_margin_top() + self.hero_detail_vbox.get_margin_bottom()
        height = min(page + self.HERO_FOLD_SLACK, content + self.HERO_GAP_MAX)
        min_gap = self.HERO_GAP_MIN_EPISODE if self.ep_info_box.get_visible() else self.HERO_GAP_MIN
        height = max(height, content + min_gap)
        if height != getattr(self, "_hero_height", None):
            self._hero_height = height
            self.hero_box.set_size_request(-1, height)
        return False

    # Width of the right panel (episodes / streams), including its margin.
    SIDEBAR_WIDTH = 454

    # Largest box the title artwork is fitted into (keeps its aspect ratio).
    TITLE_LOGO_MAX = (440, 130)

    def _on_title_logo_loaded(self, picture, _pspec):
        # Swap the text title for the artwork only once it has loaded.
        paintable = picture.get_paintable()
        loaded = paintable is not None
        if loaded:
            # LogoPicture measures itself from the new artwork.
            picture.queue_resize()
        picture.set_visible(loaded)
        self.title_hbox.set_visible(not loaded)
        self._queue_hero_fit()

    # --- fact lines under the title (home_hero.HeroFacts) -----------------------

    def _rating_links_dict(self):
        if not isinstance(getattr(self, "_rating_links", None), dict):
            self._rating_links = {}
        return self._rating_links

    def _tmdb_kind(self, details=None):
        """'movie' or 'tv' for TMDB links: TMDB's own kind when known (an IMDb
        id opened as a series may be a TMDB movie), else the page's type."""
        details = details or {}
        kind = str(details.get("tmdb_type") or "").lower()
        if kind in ("movie", "tv"):
            return kind
        media = details.get("type") or self.media_type
        return "tv" if media in ("series", "anime", "tv") else "movie"

    def _rating_page_url(self, source):
        url = self._rating_links_dict().get(source) or (getattr(self, "_cc_rating_links", None) or {}).get(source)
        facts = dict(getattr(self, "_hero_lookup_facts", None) or {})
        if not url:
            # Ids the loaded details already carry (a new title has no rating
            # links yet, but its IMDb / TMDB pages exist).
            for key, value in self._details_ids(getattr(self, "movie_details", None)).items():
                facts.setdefault(key, value)
        if not url and source == "IMDb":
            # The lookup found the IMDb id (TMDB external ids) the details lacked.
            tt = str(facts.get("imdb_id") or "")
            if tt.startswith("tt"):
                url = f"https://www.imdb.com/title/{tt.split(':')[0]}/"
        if not url and source == "TMDB":
            # The lookup resolved the TMDB title (and its kind) from the IMDb id.
            tmdb_id = str(facts.get("tmdb_id") or "")
            if tmdb_id.isdigit():
                kind = facts.get("tmdb_type") if facts.get("tmdb_type") in ("movie", "tv") else self._tmdb_kind()
                url = f"https://www.themoviedb.org/{kind}/{tmdb_id}"
        return url

    def _facts_item(self, details):
        """The catalog-style item HeroFacts reads: stub plus loaded details."""
        item = dict(self.movie_stub or {})
        item.update({k: v for k, v in (details or {}).items() if v not in (None, "", [])})
        # A channel (YouTube, live TV) is neither a Movie nor a Series.
        item["type"] = "channel" if self.is_channel else (self.media_type or item.get("type") or "movie")
        genres = item.get("genre") or item.get("genres") or []
        if isinstance(genres, str):
            genres = [g for g in re.split(r"\s*,\s*", genres) if g]
        item["genres"] = [str(g).strip() for g in genres if g and str(g).strip()]
        if not item.get("original_language"):
            # Details name the language ("Hindi"); the fact line shows its code.
            from . import database
            code = database.get_language_code(item.get("language"))
            if code:
                item["original_language"] = code
        return item

    @staticmethod
    def _fact_runtime(value):
        """'142', 142 or '142 min' -> '2h 22m', as the Home banner writes it;
        other text ('2h 22m', 'Live') as is."""
        from .hero_details import format_runtime
        text = str(value or "").strip()
        m = re.fullmatch(r"(\d+)\s*(?:m|min|mins|minutes)?\.?", text, re.IGNORECASE)
        return format_runtime(int(m.group(1))) if m else text

    def _hero_facts_inputs(self, details):
        """(item, facts) for HeroFacts from ``details``, the page's ratings
        (details, then TMDB / Cinemeta extras) and the looked-up facts."""
        details = details or {}
        ratings = {**(getattr(self, "_page_ratings", None) or {}), **(getattr(self, "_cc_ratings", None) or {})}
        item = self._facts_item(details)
        # imdbRating holds TMDB's score when the metadata is TMDB's, and a
        # card's rating may be IMDb's: only the ratings above say which.
        item.pop("imdbRating", None)
        item.pop("vote_average", None)
        if ratings.get("tmdb_rating"):
            item["rating"] = ratings["tmdb_rating"]  # hero_meta reads it as TMDB's
        else:
            item.pop("rating", None)
        facts = {}
        if str(details.get("certification") or "").strip():
            facts["certification"] = str(details["certification"]).strip()
        runtime = self._fact_runtime(details.get("runtime"))
        if runtime:
            facts["runtime"] = runtime
        facts.update(getattr(self, "_hero_lookup_facts", None) or {})
        if ratings.get("imdb_rating"):
            facts["imdb_rating"] = ratings["imdb_rating"]  # the page's own rating wins
        if ratings.get("tmdb_rating"):
            facts["tmdb_rating"] = ratings["tmdb_rating"]
        for key, value in self._details_ids(details).items():
            facts.setdefault(key, value)  # links even before the title has a rating
        return item, facts

    @staticmethod
    def _details_ids(details):
        """{"imdb_id", "tmdb_id", "tmdb_type"} the loaded details carry."""
        details = details if isinstance(details, dict) else {}
        ids = {}
        tt = next((str(i).split(":")[0] for i in (details.get("imdb_id"), *(details.get("alias_ids") or []))
                   if i and str(i).startswith("tt")), "")
        if tt:
            ids["imdb_id"] = tt
        if str(details.get("tmdb_id") or "").isdigit():
            ids["tmdb_id"] = str(details["tmdb_id"])
            if details.get("tmdb_type") in ("movie", "tv"):
                ids["tmdb_type"] = details["tmdb_type"]
        return ids

    def _hero_lookup_ref(self, item):
        """(tmdb id, IMDb id) the fact lookup can go by, or None when there is
        nothing to look up (no ids, or not a film / series)."""
        if self.is_channel or self.is_collection or str(item.get("type")) not in ("movie", "series", "anime", "tv"):
            return None
        from . import hero_details
        tmdb_id, _c_type = hero_details._tmdb_ref(item)
        tt = next((str(i).split(":")[0] for i in (item.get("imdb_id"), item.get("id"), *(item.get("alias_ids") or []))
                   if i and str(i).startswith("tt")), "")
        return (tmdb_id or "", tt) if (tmdb_id or tt) else None

    def _refresh_hero_facts(self, details):
        """Fill the fact lines from ``details`` now, then from the same TMDB /
        Cinemeta lookup the Home banner uses (cached, usually instant). The
        lookup runs again when the details bring ids it did not have."""
        if getattr(self, "_is_content_filtered", False):
            return
        item, facts = self._hero_facts_inputs(details)
        self.hero_facts.set_item(item, facts)
        ref = self._hero_lookup_ref(item)
        if ref is not None and ref != self._hero_lookup_key:
            self._hero_lookup_key = ref
            self._start_hero_facts_lookup(item, ref)

    def _start_hero_facts_lookup(self, item, ref):
        from . import database, hero_details
        if database._is_testing():
            return  # no network lookups from unit tests
        lookup_item = dict(item)
        if ref[1] and not str(lookup_item.get("imdb_id") or "").startswith("tt"):
            lookup_item["imdb_id"] = ref[1]  # found among alias_ids: fetch() reads imdb_id

        def worker():
            facts = hero_details.fetch(lookup_item)

            def apply():
                if (getattr(self, "_destroyed", False) or getattr(self, "_is_content_filtered", False)
                        or ref != self._hero_lookup_key or not facts):
                    return False  # gone, filtered, or a newer lookup is on its way
                self._hero_lookup_facts = dict(facts)
                details = getattr(self, "movie_details", None) or {}
                tmdb_id = str(facts.get("tmdb_id") or "")
                if details and tmdb_id.isdigit() and not str(details.get("tmdb_id") or "").strip():
                    # Resolved from the IMDb id: the share menu gains its TMDB link.
                    details["tmdb_id"] = tmdb_id
                    if facts.get("tmdb_type") in ("movie", "tv"):
                        details["tmdb_type"] = facts["tmdb_type"]
                    self._update_share_menu(details)
                self._refresh_hero_facts(details)
                return False
            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="DetailsFacts").start()

    def _apply_tmdb_extras(self, cc):
        if not cc or getattr(self, "_destroyed", False):
            return
        if cc.get("logo"):
            self._set_title_logo(cc["logo"])
        details = getattr(self, "movie_details", None) or {}
        if cc.get("imdb_rating"):
            tt_id = next((str(i) for i in (details.get("imdb_id"), details.get("id"), self.movie_stub.get("imdb_id"),
                                           *(self.movie_stub.get("alias_ids") or [])) if i and str(i).startswith("tt")), None)
            self._set_rating_badge(self.imdb_btn, self.imdb_value_label, cc["imdb_rating"],
                                   f"https://www.imdb.com/title/{tt_id.split(':')[0]}/" if tt_id else None, "_imdb_btn_hid")
            if tt_id:
                self._rating_links_dict()["IMDb"] = f"https://www.imdb.com/title/{tt_id.split(':')[0]}/"
                self._cc_rating_links["IMDb"] = self._rating_links_dict()["IMDb"]
        if cc.get("tmdb_id"):
            # TMDB goes with IMDb everywhere: the link (and the share menu's
            # Copy TMDB) needs only the id, which the credits lookup resolved
            # from the IMDb id, with TMDB's own movie / tv kind.
            kind = cc.get("tmdb_type") if cc.get("tmdb_type") in ("movie", "tv") else self._tmdb_kind(details)
            if not str(details.get("tmdb_id") or "").strip() or str(details.get("tmdb_id")) == str(cc["tmdb_id"]):
                details["tmdb_id"] = str(cc["tmdb_id"])
                details["tmdb_type"] = kind
            url = f"https://www.themoviedb.org/{kind}/{cc['tmdb_id']}"
            if cc.get("tmdb_rating"):
                self._set_rating_badge(self.tmdb_btn, self.tmdb_value_label, cc["tmdb_rating"], url, "_tmdb_btn_hid")
                details["tmdb_rating"] = cc["tmdb_rating"]
            self._rating_links_dict()["TMDB"] = url
            self._cc_rating_links["TMDB"] = url
            if details:
                self._update_share_menu(details)
        if cc.get("imdb_rating") or cc.get("tmdb_rating"):
            from .home_hero import rating_text
            for key in ("imdb_rating", "tmdb_rating"):
                value = rating_text(cc.get(key))
                if value:
                    self._cc_ratings[key] = value
            self._refresh_hero_facts(details)
        self.render_more_like_this(cc.get("recommendations") or [])

    def render_more_like_this(self, items):
        from . import api, database
        while child := self.more_hbox.get_first_child():
            self.more_hbox.remove(child)
        hide_adult = database.is_adult_content_hidden()
        shown = 0
        for item in items:
            if hide_adult and (api.is_adult_item(item) or api.is_content_filtered(item)):
                continue
            if api.is_hidden_unreleased(item):
                continue
            if database.is_hidden_watched(item):
                continue
            self.more_hbox.append(self._build_more_card(item))
            shown += 1
        self.more_section_box.set_visible(shown > 0)

    def _build_more_card(self, item):
        """A Home-style poster card (same size, radius, labels and landscape
        setting as catalog rows) for one recommendation."""
        from .movie_widget import MovieWidget
        it = dict(item)
        it.setdefault("catalog_name", _("More Like This"))
        it.setdefault("addon_name", "TMDB")

        def on_clicked(data):
            if self.window and hasattr(self.window, "_on_movie_clicked"):
                self.window._on_movie_clicked(data)

        card = MovieWidget(it, on_clicked)
        card.set_hexpand(False)
        card.set_valign(Gtk.Align.START)
        return card

    def _build_person_card(self, member, role_text=""):
        from .movie_widget import load_image_into_picture
        card_btn = Gtk.Button()
        card_btn.add_css_class("cast-member-btn")
        name = member.get("name", "")
        role_tip = f" ({role_text})" if role_text else ""
        card_btn.set_tooltip_text(f"{name}{role_tip}")

        btn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        btn_box.set_size_request(88, -1)

        circle = Gtk.Box()
        circle.add_css_class("cast-avatar-circle")
        circle.set_halign(Gtk.Align.CENTER)
        circle.set_valign(Gtk.Align.CENTER)
        circle.set_overflow(Gtk.Overflow.HIDDEN)

        if member.get("photo"):
            pic = Gtk.Picture()
            pic.set_size_request(76, 76)
            pic.set_can_shrink(True)
            pic.set_content_fit(Gtk.ContentFit.COVER)
            pic.add_css_class("cast-avatar-pic")
            # A Gtk.Picture's natural width is the loaded image's (152px), so
            # the circle grew to the card's width and the photo sat off
            # centre; the clamp holds it to the circle's 76px.
            pic_clamp = Adw.Clamp(maximum_size=76, tightening_threshold=76)
            pic_clamp.set_child(pic)
            circle.append(pic_clamp)
            load_image_into_picture(member["photo"], pic, width=152, height=152)
        else:
            initial = (name[:1] if name else "?").upper()
            init_lbl = Gtk.Label(label=initial)
            init_lbl.add_css_class("cast-avatar-initials")
            # Homogeneous: the one child gets the circle's full width, so the
            # letter is centred. (hexpand would spread up and stretch the card.)
            circle.set_homogeneous(True)
            circle.append(init_lbl)

        btn_box.append(circle)

        name_lbl = Gtk.Label(label=name)
        name_lbl.set_lines(1)
        name_lbl.set_max_width_chars(11)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        name_lbl.set_halign(Gtk.Align.CENTER)
        name_lbl.set_justify(Gtk.Justification.CENTER)
        name_lbl.add_css_class("cast-member-name")
        btn_box.append(name_lbl)

        if role_text:
            role_lbl = Gtk.Label(label=role_text)
            role_lbl.set_lines(1)
            role_lbl.set_max_width_chars(12)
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
        self._cancel_stream_gate_timers()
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
                    self.window._return_from_empty_player()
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
