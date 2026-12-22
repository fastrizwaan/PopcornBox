# details_episodes.py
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

"""The details page's episode list: seasons, episode rows and the picked episode's details."""

from gettext import gettext as _
from . import i18n
from .utils import playback_trace_step
import time
from . import api
from .movie_widget import load_image_into_picture
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk, Pango


class DetailsEpisodesMixin:
    """The details page's episode list: seasons, episode rows and the picked episode's details."""

    def _change_season_delta(self, delta):
        if not hasattr(self, 'seasons') or not self.seasons: return
        curr_idx = self.season_dropdown.get_selected()
        if curr_idx == Gtk.INVALID_LIST_POSITION: curr_idx = 0
        new_idx = curr_idx + delta
        if 0 <= new_idx < len(self.seasons):
            self.season_dropdown.set_selected(new_idx)

    def _on_download_season_clicked(self):
        """Ask, then queue the shown season's episodes (season_downloads.py)."""
        from . import season_downloads, season_queue_row
        episodes = list(getattr(self, "current_episodes", None) or [])
        if not episodes or getattr(self, "_is_content_filtered", False):
            return
        idx = self.season_dropdown.get_selected()
        seasons = getattr(self, "seasons", None) or [1]
        season = seasons[idx] if 0 <= idx < len(seasons) else seasons[0]
        stub, details = self.movie_stub or {}, getattr(self, "movie_details", None) or {}
        item_ids = [i for i in (stub.get("id"), stub.get("imdb_id"), details.get("imdb_id"), details.get("id"),
                                *(stub.get("alias_ids") or [])) if i]
        title = details.get("title") or stub.get("title") or stub.get("name") or _("Series")
        route_id = details.get("custom_plugin_route_id")
        if not route_id and api.is_custom_plugin_route_id(stub.get("id")):
            route_id = stub.get("id")
        plan = season_downloads.plan_season(episodes, season, item_ids)

        def queue():
            season_downloads.add_season(
                title, item_ids, self.media_type, season, plan["wanted"],
                details=details, title_lang=self._title_audio_language(),
                catalog_plugin_id=stub.get("catalog_plugin_id") or details.get("catalog_plugin_id"),
                custom_plugin_route_id=route_id)
            if self.window:
                self.window._show_toast(_("Downloading the season. See the Downloads page for progress."), timeout=6)
            self._show_downloads_page()

        season_queue_row.ask_download_season(self.window or self, title, season, plan, queue)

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
            empty_lbl = Gtk.Label(label=_("No items available"))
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
            ep_title = i18n.episode_title(ep.get("title") or ep.get("name")) or (_("Video {n}").format(n=ep_num) if self.is_channel else (_("Episode {n}").format(n=ep_num) if self.media_type in ["series", "anime"] else _("Movie {n}").format(n=ep_num)))
            overview = ep.get("overview") or ""
            if query:
                match_q = (query in ep_title.lower() or query in str(ep_num) or query in overview.lower())
                if not match_q: continue
            filtered_eps.append(ep)

        if not filtered_eps:
            no_match_text = _("No matching videos found") if self.is_channel else (_("No matching episodes found") if self.media_type in ["series", "anime"] else _("No matching movies found"))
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
            ep_title = i18n.episode_title(ep.get("title") or ep.get("name")) or (_("Video {n}").format(n=ep_num) if self.is_channel else (_("Episode {n}").format(n=ep_num) if self.media_type in ["series", "anime"] else _("Movie {n}").format(n=ep_num)))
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
            ep_name_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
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
                        this_ep_title = episode_item.get("title") or episode_item.get("name") or (_("Video {n}").format(n=episode_num) if self.is_channel else _("Episode {n}").format(n=episode_num))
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
                        media_title = episode_item.get("title") or episode_item.get("name") or _("Video")
                        if self.window:
                            self.window.show_player_loading(_("Loading video..."), media_title)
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

    def _show_episode_details(self, ep):
        """Replace the series overview on the left with the picked episode."""
        from datetime import datetime
        title = i18n.episode_title(ep.get("title") or ep.get("name")) or _("Episode {n}").format(n=ep.get("episode", ""))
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
            parts.append(_("{n} min").format(n=runtime) if str(runtime).isdigit() else str(runtime))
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
