# window_player_dialogs.py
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

"""The player's open and add dialogs: folders, files, playlists, subtitles (including the subtitle search), audio tracks, addon search, URLs and sessions."""

import os
import mpv
import shutil
from typing import cast
from gettext import gettext as _
from urllib.parse import urlparse
from .save_session import save_last_playlist_file
from .utils import (
    logger,
    idle_add_once,
    display,
    SUB_EXTS,
    CONFIG_DIR,
    LAST_PLAYLIST_FILE,
)
from .playlist import Playlist
from .preferences import settings
import threading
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
    Gdk,
    GLib,
    Gtk,
)


class PlayerDialogsMixin:
    """The player's open and add dialogs: folders, files, playlists, subtitles (including the subtitle search), audio tracks, addon search, URLs and sessions."""

    def _on_open_folder_dialog(self, action, *args):
        add_mode = False if action.props.name == "open-folder" else True
        title = _("Add Folder") if add_mode else _("Open Folder")
        dialog = Gtk.FileDialog(title=title)
        curr_path = self.mpv.path

        if isinstance(curr_path, str) and os.path.exists(curr_path):
            folder_path = os.path.dirname(curr_path)
            dialog.set_initial_folder(Gio.File.new_for_path(folder_path))

        def on_open_response(dialog, result):
            try:
                folder = dialog.select_folder_finish(result)

                if not add_mode:
                    self.mpv.stop()
                    self.mpv.pause = False
                    self.shuffle_toggle_btn.set_active(False)

                path = folder.get_path()
                self._clear_stream_failover()
                self._ensure_video_output_ready()
                self.mpv.loadfile(path, "append-play")

            except GLib.Error as e:
                logger.warning(f"Dialog error: {e}")

        dialog.select_folder(self, None, on_open_response)
        return Gdk.EVENT_STOP  # so "<shift><primary>i" doesn't trigger inspector

    def _on_clear_and_add(self, _action, _param):
        self._open_add_dialog(_("Open Files"), "clear-and-add")

    def _on_add_playlist_dialog(self, _action, _param):
        self._open_add_dialog(_("Add Files"), "playlist-add")
        return Gdk.EVENT_STOP

    def _on_add_sub_dialog(self, _action, _param):
        self._open_add_dialog(_("Add Subtitle"), "sub-add")

    def _on_search_subtitles_dialog(self, _action=None, _param=None):
        playing = dict(getattr(self, "_current_playing_item", None) or {})
        page = None
        details = {}
        stub = {}
        if hasattr(self, "details_box"):
            try:
                page = self.details_box.get_first_child()
                if page:
                    details = getattr(page, "movie_details", {}) or {}
                    stub = getattr(page, "movie_stub", {}) or {}
            except Exception:
                page = None

        item_id = playing.get("imdb_id") or playing.get("id") or playing.get("tmdb_id")
        if not item_id:
            item_id = details.get("imdb_id") or details.get("id") or stub.get("imdb_id") or stub.get("id")
        if not item_id:
            item_id = getattr(self, "current_imdb_id", None)

        media_type = str(playing.get("type") or getattr(page, "media_type", None) or getattr(self, "selected_media_type", "movie") or "movie").lower()
        season = playing.get("season")
        episode = playing.get("episode")
        is_series = media_type in ("series", "tv", "anime") or season is not None or episode is not None
        if is_series:
            if season is None:
                season = getattr(self, "stream_queue_season", None)
            if episode is None:
                episode = getattr(self, "stream_queue_episode", None)
            stream_label = playing.get("stream_title") or getattr(self, "stream_queue_title", "") or ""
            if season is None or episode is None:
                import re
                match = re.search(r"[sS](\d+)[eE](\d+)", str(stream_label)) or re.search(r"(\d+)x(\d+)", str(stream_label))
                if match:
                    if season is None:
                        season = int(match.group(1))
                    if episode is None:
                        episode = int(match.group(2))
            if season is None:
                season = getattr(self, "selected_season", None)
            if episode is None:
                episode = getattr(self, "selected_episode", None)
            media_type = "anime" if media_type == "anime" else "series"
        else:
            season = None
            episode = None
            media_type = "movie"

        title = playing.get("title") or playing.get("name") or details.get("title") or details.get("name") or stub.get("title") or stub.get("name") or getattr(self, "stream_queue_title", "")
        if not title:
            try:
                title = self.mpv.media_title or self.mpv.filename or ""
            except Exception:
                title = ""

        item_context = dict(playing)
        if not item_context.get("id"):
            item_context["id"] = item_id
        if not item_context.get("imdb_id"):
            item_context["imdb_id"] = item_id
        item_context["type"] = media_type
        item_context["season"] = season
        item_context["episode"] = episode
        if not item_context.get("title"):
            item_context["title"] = title
        item_context["year"] = item_context.get("year") or details.get("year") or stub.get("year")
        extra_ids = [details.get("imdb_id"), details.get("id"), details.get("tmdb_id"), stub.get("imdb_id"), stub.get("id")]
        aliases = list(item_context.get("alias_ids") or [])
        for extra_id in extra_ids:
            if extra_id and extra_id not in (item_context.get("id"), item_context.get("imdb_id"), item_context.get("tmdb_id")) and extra_id not in aliases:
                aliases.append(extra_id)
        if aliases:
            item_context["alias_ids"] = aliases

        from .subtitle_search_dialog import SubtitleSearchDialog
        dialog = SubtitleSearchDialog(
            window=self,
            title=title,
            imdb_id=item_id,
            media_type=media_type,
            season=season,
            episode=episode,
            item_context=item_context,
        )
        dialog.present(self)

    def _on_add_audio_dialog(self, _action, _param):
        self._open_add_dialog(_("Add Audio"), "audio-add")

    def _open_add_dialog(self, title, mode):
        filter = Gtk.FileFilter()
        dialog = Gtk.FileDialog(title=title)
        filters_list = Gio.ListStore.new(Gtk.FileFilter)
        filters_list.append(filter)
        dialog.set_filters(filters_list)
        dialog.set_default_filter(filter)

        curr_path = self.mpv.path
        if isinstance(curr_path, str) and os.path.exists(curr_path):
            folder_path = os.path.dirname(curr_path)
            dialog.set_initial_folder(Gio.File.new_for_path(folder_path))

        if mode == "sub-add":
            filter.set_name(_("Subtitles"))
            for sub in SUB_EXTS:
                s = sub.lstrip(".")
                filter.add_suffix(s)
        elif mode == "audio-add":
            filter.set_name(_("Audio"))
            for m in ["video/*", "audio/*"]:
                filter.add_mime_type(m)
        else:
            filter.set_name(_("Media"))
            for m in ["video/*", "audio/*", "image/*"]:
                filter.add_mime_type(m)

        dialog.open_multiple(
            self,
            None,
            lambda d, res: self._on_open_response(d, res, mode),
        )

        if isinstance(self.visible_dialog, Playlist):
            self.visible_dialog.spinner.set_visible(True)

    def _on_search_addons(self, *args):
        dialog = Adw.Window(title=_("Search Addons"), default_width=600, default_height=500)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        dialog.set_content(box)

        search_entry = Gtk.SearchEntry(placeholder_text=_("Search movies/tv..."))
        search_entry.set_hexpand(True)
        search_entry.set_margin_top(10)
        search_entry.set_margin_start(10)
        search_entry.set_margin_end(10)

        list_box = Gtk.ListBox()
        list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(list_box)
        scrolled.set_vexpand(True)
        
        box.append(search_entry)
        box.append(scrolled)
        
        search_state = {"req_id": 0, "timeout_id": None}

        def _apply_results(items, req_id):
            if req_id != search_state["req_id"]:
                return False
            list_box.remove_all()
            for item in items:
                row = Gtk.ListBoxRow()
                lbl = Gtk.Label(label=f"{item.get('title', _("Unknown"))} ({item.get('year', '')})")
                lbl.set_halign(Gtk.Align.START)
                lbl.set_margin_top(10)
                lbl.set_margin_bottom(10)
                lbl.set_margin_start(10)
                row.set_child(lbl)
                row.item_data = item
                list_box.append(row)
            return False

        def _run_search(query, req_id):
            search_state["timeout_id"] = None
            def worker():
                from . import api
                try:
                    items = api.fetch_items(query=query)
                except Exception as e:
                    print(f"Search error: {e}")
                    items = []
                GLib.idle_add(_apply_results, items, req_id)
            threading.Thread(target=worker, daemon=True).start()
            return False

        def on_search_changed(entry):
            query = entry.get_text().strip()
            if search_state["timeout_id"]:
                GLib.source_remove(search_state["timeout_id"])
                search_state["timeout_id"] = None
            if not query:
                search_state["req_id"] += 1
                list_box.remove_all()
                return
            search_state["req_id"] += 1
            req_id = search_state["req_id"]
            # Debounce: search-changed fires per keystroke and each search is a
            # full provider round-trip.
            search_state["timeout_id"] = GLib.timeout_add(
                350, lambda: _run_search(query, req_id)
            )

        search_entry.connect("search-changed", on_search_changed)
        
        def on_row_activated(lb, row):
            item = getattr(row, "item_data", None)
            if not item:
                return

            def worker():
                from . import api
                try:
                    item_type = item.get("type", "movie")
                    details = api.fetch_movie_details(item["id"], media_type=item_type, title=item.get("title"))
                    if not details:
                        print("No details returned for selected item.")
                        return
                    streams = api.get_torrents_streamed(
                        details["id"],
                        media_type=item_type,
                        title=item.get("title") or details.get("name"),
                        known_tmdb_id=details.get("tmdb_id"),
                        expected_year=details.get("year"),
                    )
                    direct_stream = next(
                        (s["url"] for s in streams if s.get("is_http") and s.get("url")),
                        None,
                    )
                    if not direct_stream:
                        print("No direct HTTP stream found for this item.")
                        return

                    def play():
                        dialog.close()
                        self._ensure_video_output_ready()
                        self.mpv.loadfile(direct_stream, "replace")
                        self.mpv.pause = False
                        return False
                    GLib.idle_add(play)
                except Exception as e:
                    print(f"Playback error: {e}")

            threading.Thread(target=worker, daemon=True).start()
                
        list_box.connect("row-activated", on_row_activated)
        dialog.set_transient_for(self)
        dialog.present()

    def _on_open_response(self, dialog, result, mode):
        try:
            files = dialog.open_multiple_finish(result)

            if mode == "clear-and-add":
                self.mpv.stop()
                self.shuffle_toggle_btn.set_active(False)

            for file in files:
                path = file.get_path() or file.get_uri()

                if mode == "sub-add":
                    self._apply_external_subtitle(path, lang="und", title=os.path.basename(path), remember=True, copy_to_managed=True)
                elif mode == "audio-add":
                    self.mpv.audio_add(path)
                else:
                    self._clear_stream_failover()
                    self._ensure_video_output_ready()
                    self.mpv.loadfile(path, "append-play")

            if mode == "clear-and-add":
                self.mpv.pause = False
        except GLib.Error as e:
            logger.warning(f"Dialog error: {e}")
        finally:
            if isinstance(self.visible_dialog, Playlist):
                self.visible_dialog.spinner.set_visible(False)

    def _on_open_sub_menu(self, *args):
        self._show_ui()
        self.subtitles_menu_btn.popup()

    def _on_open_audio_menu(self, *args):
        self._show_ui()
        self.audio_tracks_menu_btn.popup()

    def _on_open_chapters_menu(self, *args):
        if not self.mpv.chapters:
            return
        self._show_ui()
        self.chapters_menu_btn.popup()

    def _on_save_session(self, *args, close=False):
        settings.set_boolean("save-session", True)
        save_last_playlist_file(self.mpv)
        if close:
            self.close()
        else:
            idle_add_once(self._show_toast, _("Session Saved"))

    def _on_clear_session(self, *args):
        def _clear_worker():
            try:
                if os.path.exists(LAST_PLAYLIST_FILE):
                    os.remove(LAST_PLAYLIST_FILE)
                watch_later_dir = os.path.join(CONFIG_DIR, "watch_later")
                if os.path.exists(watch_later_dir):
                    shutil.rmtree(watch_later_dir)
                idle_add_once(self._show_toast, _("Saved session cleared"))
            except Exception as e:
                logger.error(f"Error clearing session: {e}")

        threading.Thread(target=_clear_worker, daemon=True, name="ClearSessionWorker").start()

    def _on_open_url(self, *args, add=False):
        mode = "append-play" if add else "replace"
        view = Adw.ToolbarView()
        header_bar = Adw.HeaderBar()
        h_title = _("Add URL") if add else _("Open URL")
        header_bar.set_title_widget(Adw.WindowTitle(title=h_title))
        view.add_top_bar(header_bar)

        content_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_bottom=18,
            margin_start=18,
            margin_end=18,
        )

        view.set_content(content_box)
        entry_row = Adw.EntryRow(title=_("URL"), activates_default=True)
        list_box = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"]
        )
        list_box.append(entry_row)
        content_box.append(list_box)

        btn_open = Gtk.Button(
            label=_("Add") if add else _("Open"),
            css_classes=["pill", "suggested-action"],
            halign=Gtk.Align.CENTER,
            sensitive=False,
        )

        content_box.append(btn_open)
        dialog = Adw.Dialog(content_width=450, child=view, default_widget=btn_open)
        self.url = ""

        def is_valid_input(text):
            url = text.strip()
            parsed = urlparse(url)
            if parsed.scheme in cast(list, self.mpv.protocol_list):
                self.url = url
                return True
            elif os.path.exists(url):
                self.url = url
                return True
            elif url:
                self.url = f"https://{url}"
                return True
            return False

        def on_text_changed(*args):
            is_valid = is_valid_input(entry_row.get_text())
            btn_open.set_sensitive(is_valid)

        entry_row.connect("notify::text", on_text_changed)

        def open_url(*args):
            dialog.close()
            try:
                self._clear_stream_failover()
                self._ensure_video_output_ready()
                self.mpv.loadfile(self.url, mode)
                if mode == "replace":
                    self.mpv.pause = False
                    self.shuffle_toggle_btn.set_active(False)
            except mpv.ShutdownError:
                pass

        def on_clipboard_read(clipboard, result):
            try:
                text = clipboard.read_text_finish(result)
                if text and (parsed := urlparse(text)):
                    if parsed.scheme in cast(list, self.mpv.protocol_list):
                        entry_row.insert_text(text, 0)
            except Exception:
                pass

        if display and (clipboard := display.get_clipboard()):
            clipboard.read_text_async(None, on_clipboard_read)

        btn_open.connect("clicked", open_url)
        dialog.present(self)

    def _on_add_url(self, *args):
        self._on_open_url(add=True)
        return Gdk.EVENT_STOP
