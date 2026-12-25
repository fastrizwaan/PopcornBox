# details_actions.py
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

"""The details page's action buttons: share, favourite and watched, Continue/Restart/Best stream with the stream history menu, and the trailer."""

import re
from gettext import gettext as _
from . import i18n
from .utils import playback_trace_step, open_uri
import threading
import time
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, Gdk, GLib
from .window_common import _is_event_set


def stream_history_label(entry, now=None):
    """A Played Before entry: "English · <Provider> · 1080p · 1.76 GB — 3 days ago".
    The language is the audio track that played, else the one the stream names."""
    from . import api
    from .media_languages import stream_audio_languages
    parts = []
    lang = str(entry.get("audio_track_lang") or "").strip()
    lang_name = i18n.known_name(api.get_language_name(lang)) if lang else ""
    if not lang_name:
        named = stream_audio_languages(entry)
        lang_name = ", ".join(i18n.known_name(n.title()) for n in named[:2])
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


class DetailsActionsMixin:
    """The details page's action buttons: share, favourite and watched, Continue/Restart/Best stream with the stream history menu, and the trailer."""

    def _start_fast_trailer_fetch(self, item_id, fetch_id, abort_event):
        """Query trailer-capable addons for a trailer ytId after metadata is loaded."""
        if getattr(self, "trailer_url", None):
            return

        def _fast_fetch():
            from . import api
            yt_id = api.fetch_trailer_link_fast(item_id, self.media_type, abort_event=abort_event)
            if _is_event_set(abort_event):
                GLib.idle_add(self._update_page_when_shown, _look_up_again)
            elif yt_id:
                GLib.idle_add(self._apply_trailer_url, yt_id, fetch_id)

        def _look_up_again():
            """Play or another page stopped the lookup: the page shown again
            has a new abort event, until then this waits."""
            if self._details_load_stopped(fetch_id):
                return
            if _is_event_set(self._trailer_fast_abort):
                self._held_page_updates.append(_look_up_again)
            else:
                self._start_fast_trailer_fetch(item_id, fetch_id, self._trailer_fast_abort)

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
            self.detail_fav_btn.set_tooltip_text(_("Add to Favorites"))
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
            self.detail_fav_btn.set_tooltip_text(_("Remove from Favorites"))
            self.detail_fav_btn.set_icon_name("starred-symbolic")

    def toggle_watched(self, details):
        from . import database
        if database.is_watched(details):
            database.remove_watched(details)
            self.detail_seen_btn.set_tooltip_text(_("Mark as Seen"))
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
            self.detail_seen_btn.set_tooltip_text(_("Marked as Seen"))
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
        if not getattr(self, "is_channel", False):
            last = Gio.Menu()
            last.append(_("Reset This Title…"), "details.reset-title")
            menu.append_section(None, last)
        visible = menu.get_n_items() > 0
        menu_btn.set_visible(visible)
        if visible:
            self.continue_split.add_css_class("has-menu")
        else:
            self.continue_split.remove_css_class("has-menu")

    def _on_reset_title_clicked(self):
        """Ask, then open the title as if for the first time."""
        details = getattr(self, "movie_details", None) or {}
        name = details.get("title") or self.movie_stub.get("title") or self.movie_stub.get("name") or ""
        dialog = Adw.AlertDialog(
            heading=_("Reset This Title?"),
            body=_("“{title}” will open as if for the first time. Its saved position, the streams played before, "
                   "the audio, subtitle, provider and quality choices, and the title picked for it are cleared, "
                   "for a series in all episodes. With Stremio sync on, the position is cleared there too.\n\n"
                   "Favorites, Seen and downloads are kept.").format(title=name))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("reset", _("Reset"))
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response):
            if response == "reset" and self.window is not None:
                self.window._reset_title(self)

        dialog.connect("response", on_response)
        dialog.present(self.window)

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

    def _show_watch_live_btn(self, details=None):
        """Live streams have no position to continue at and their links soon
        expire: the button plays one from the list just searched."""
        self._stream_history = []
        self._refresh_continue_menu()
        if getattr(self, "_continue_btn_hid", None):
            self.continue_btn.disconnect(self._continue_btn_hid)
            self._continue_btn_hid = None
        primary_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
        if not self._can_play_streams(primary_id, details, None, None):
            self.continue_btn.set_visible(False)
            return
        self.continue_label.set_text(_("Watch"))
        self.continue_btn.set_tooltip_text(_("Watch Live TV"))
        self.continue_btn.set_visible(True)
        self._continue_btn_hid = self.continue_btn.connect("clicked", self._on_play_best_clicked)

    def update_continue_btn(self, details=None):
        from . import database, api
        self._set_restart_visible(False)
        self._set_best_stream_visible(False)
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(details or getattr(self, "movie_details", {})) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(details or getattr(self, "movie_details", {})))):
            if hasattr(self, "continue_btn") and self.continue_btn:
                self.continue_btn.set_visible(False)
                self.continue_btn.set_sensitive(False)
            return
        if getattr(self, "is_live", False) is True:
            self._show_watch_live_btn(details)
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
                lbl_parts.append(_("Continue"))
                lbl_parts.append(f"S{s_label}:E{e_label}")
                if cw_dur > cw_pos and cw_pos > 0:
                    rem_mins = int((cw_dur - cw_pos) / 60)
                    if rem_mins > 0:
                        lbl_parts.append(_("({n}m left)").format(n=rem_mins))
                self.continue_btn.set_tooltip_text(_("Continue Watching"))
                self._set_restart_visible(True)
            else:
                lbl_parts.append(_("Play"))
                lbl_parts.append(f"S{s_label}:E{e_label}")
                self.continue_btn.set_tooltip_text(_("Play Season {season} Episode {episode}").format(season=s_label, episode=e_label))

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
                lbl_parts = [_("Continue")]
                if v_title:
                    lbl_parts.append(v_title)
                if dur > pos:
                    rem_mins = int((dur - pos) / 60)
                    if rem_mins > 0:
                        lbl_parts.append(_("({n}m left)").format(n=rem_mins))
                self.continue_label.set_text(" ".join(lbl_parts))
                self.continue_btn.set_tooltip_text(_("Continue Watching"))
                self._set_restart_visible(True)
            elif self.is_channel:
                self.continue_label.set_text(_("Watch"))
                self.continue_btn.set_tooltip_text(_("Watch Live TV"))
            else:
                lbl_text = _("Play {title}").format(title=v_title) if v_title else _("Play")
                self.continue_label.set_text(lbl_text)
                self.continue_btn.set_tooltip_text(lbl_text)
            self.continue_btn.set_visible(True)

            self._continue_btn_hid = self.continue_btn.connect("clicked", self._on_continue_clicked)
        else:
            pos = float((cw_item or {}).get("position") or 0.0)
            dur = float((cw_item or {}).get("duration") or 0.0)
            if pos > 0:
                lbl_parts = [_("Continue")]
                if dur > pos:
                    rem_mins = int((dur - pos) / 60)
                    if rem_mins > 0:
                        lbl_parts.append(_("({n}m left)").format(n=rem_mins))
                self.continue_label.set_text(" ".join(lbl_parts))
                self.continue_btn.set_tooltip_text(_("Continue Watching"))
                self._set_restart_visible(True)
            else:
                self.continue_label.set_text(_("Play"))
                self.continue_btn.set_tooltip_text(_("Play Movie"))
            self.continue_btn.set_visible(True)

            self._continue_btn_hid = self.continue_btn.connect("clicked", self._on_continue_clicked)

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
        trailer_title = _("{title} (Trailer)").format(title=details_title or stub_title or _("Unknown Title"))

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
                        self.window._show_toast(i18n.stream_status(stats.get("status")))
            elif stats.get("status") and self.window:
                self.window.update_player_loading(i18n.stream_status(stats.get("status")))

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
