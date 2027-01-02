# window_navigation.py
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

"""Back/forward navigation history, page switching, addon import/export, backup/restore and the local library pages."""

import gi
from gettext import gettext as _, ngettext
from .utils import (
    logger,
    idle_add_once,
)
from .preferences import settings
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, GLib, Gtk
from .window_common import (
    _filter_items_from_available_addons,
)


class NavigationMixin:
    """Back/forward navigation history, page switching, addon import/export, backup/restore and the local library pages."""

    def _is_same_movie(self, movie_a, movie_b):
        if not movie_a or not movie_b:
            return False
        if movie_a is movie_b:
            return True

        def _get_ids(m):
            ids = set()
            for key in ("id", "imdb_id"):
                v = m.get(key)
                if v:
                    if isinstance(v, (list, tuple, set)):
                        ids.update(str(x) for x in v if x)
                    else:
                        ids.add(str(v))
            for aid in m.get("alias_ids", []):
                if aid:
                    ids.add(str(aid))
            return ids

        ids_a = _get_ids(movie_a)
        ids_b = _get_ids(movie_b)
        if ids_a and ids_b and (ids_a & ids_b):
            return True

        title_a = (movie_a.get("title") or movie_a.get("name") or "").strip().lower()
        title_b = (movie_b.get("title") or movie_b.get("name") or "").strip().lower()
        year_a = str(movie_a.get("year") or "").strip()
        year_b = str(movie_b.get("year") or "").strip()
        type_a = str(movie_a.get("type") or "").strip().lower()
        type_b = str(movie_b.get("type") or "").strip().lower()

        if title_a and title_b and title_a == title_b:
            if year_a and year_b and year_a == year_b:
                return True
            if type_a and type_b and type_a == type_b:
                return True

        return False

    def _on_mouse_back_clicked(self):
        self._go_back()

    def _restore_nav_entry(self, entry):
        if not entry or not isinstance(entry, dict):
            self.main_stack.set_visible_child_name("library")
            return

        main_page = entry.get("main_page", "library")
        if main_page == "details":
            movie_data = entry.get("movie_data")
            existing = self.details_box.get_first_child() if hasattr(self, "details_box") else None
            if existing and not getattr(existing, "_destroyed", False) and (not movie_data or self._is_same_movie(getattr(existing, "movie_stub", None), movie_data)):
                self.main_stack.set_visible_child_name("details")
                if hasattr(existing, "_rearm_background_fetching"):
                    # Playback/cancellation tripped the page's abort events.
                    existing._rearm_background_fetching()
                if hasattr(existing, "update_continue_btn"):
                    existing.update_continue_btn()
                if hasattr(existing, "fetch_torrents_async") and not getattr(existing, "_fetching_streams", False):
                    stream_count = len(getattr(existing, "torrents", [])) if hasattr(existing, "torrents") else 0
                    if stream_count == 0 or getattr(existing, "_stream_search_cut_off", False) is True:
                        existing.fetch_torrents_async(force=False)
            elif movie_data:
                self._on_movie_clicked(movie_data, push_history=False)
            elif existing and not getattr(existing, "_destroyed", False):
                self.main_stack.set_visible_child_name("details")
                if hasattr(existing, "_rearm_background_fetching"):
                    existing._rearm_background_fetching()
                if hasattr(existing, "fetch_torrents_async") and not getattr(existing, "_fetching_streams", False):
                    stream_count = len(getattr(existing, "torrents", [])) if hasattr(existing, "torrents") else 0
                    if stream_count == 0 or getattr(existing, "_stream_search_cut_off", False) is True:
                        existing.fetch_torrents_async(force=False)
            else:
                self.main_stack.set_visible_child_name("library")
        elif main_page == "person":
            p = entry.get("person_data")
            existing = self.person_box.get_first_child() if hasattr(self, "person_box") else None
            existing_id = None
            if existing:
                p_data = getattr(existing, "person_data", None)
                if isinstance(p_data, dict):
                    existing_id = p_data.get("id")
                if existing_id is None:
                    existing_id = getattr(existing, "person_id", None)
            if existing and not getattr(existing, "_destroyed", False) and p and str(existing_id) == str(p.get("id", "")):
                self.main_stack.set_visible_child_name("person")
            elif p:
                self.open_person_details(p.get("id"), p.get("name", ""), p.get("photo_url"), push_history=False)
            elif existing and not getattr(existing, "_destroyed", False):
                self.main_stack.set_visible_child_name("person")
            else:
                self.main_stack.set_visible_child_name("library")
        elif main_page == "library":
            self.main_stack.set_visible_child_name("library")
            cat_name = entry.get("category_btn", "home")
            show_movies = settings.get_boolean("show-movies-button")
            show_series = settings.get_boolean("show-series-button")
            show_anime = settings.get_boolean("show-anime-button") and getattr(self, "anime_supported", False)
            if (cat_name == "movies" and not show_movies) or \
               (cat_name == "series" and not show_series) or \
               (cat_name == "anime" and not show_anime):
                cat_name = "home"
                entry["library_page"] = "discover"

            lib_page = entry.get("library_page")
            same_view = False
            if hasattr(self, "library_stack") and lib_page:
                # The toggle can be off on the Unique page: a search shows there.
                unique_on = bool(entry.get("unique_active", lib_page == "unique"))
                same_view = (self.library_stack.get_visible_child_name() == lib_page
                             and hasattr(self, "category_btn_stack")
                             and self.category_btn_stack.get_visible_child_name() == cat_name)
                self.library_stack.set_visible_child_name(lib_page)
                if same_view:
                    # Still showing what was left: nothing to reload.
                    self._set_unique_checks_silently(unique_on)
                else:
                    for btn_name in ("unique_check", "library_unique_check"):
                        btn = getattr(self, btn_name, None)
                        if btn is not None and hasattr(btn, "set_active"):
                            btn.set_active(unique_on)
                if lib_page == "search_results" and hasattr(self, "header_stack"):
                    self._open_header_search()
            if hasattr(self, "category_btn_stack"):
                self.category_btn_stack.set_visible_child_name(cat_name)
                m_type = "movie" if cat_name == "movies" else ("series" if cat_name == "series" else ("anime" if cat_name == "anime" else "all"))
                self._update_genre_dropdown(m_type)
                self._update_sort_dropdown(m_type)
            if same_view and lib_page in ("unique", "content") and not getattr(self, "_addons_dirty", False):
                self._resume_interrupted_grid(lib_page)
            if getattr(self, "_addons_dirty", False):
                self._refresh_active_library_view()
            elif cat_name == "home" and hasattr(self, "_update_continue_watching_section"):
                GLib.idle_add(self._update_continue_watching_section)

            if lib_page == "discover" or (not lib_page and hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() == "discover"):
                v_key = self._get_discover_view_key()
                if hasattr(self, "_discover_views") and v_key in self._discover_views:
                    v_data = self._discover_views[v_key]
                    self._requeue_lost_discover_rows(v_data)
                    if v_data.get("box") is getattr(self, "discover_box", None):
                        self._discover_next_row_index = v_data.get("next_row_index", 0)
                    nxt = v_data.get("next_row_index", 0)
                    total = len(v_data.get("catalog_list", []))
                    if nxt < total and not getattr(self, "_discover_is_loading_rows", False):
                        is_home = (cat_name == "home")
                        resume_batch = min(3, total - nxt) if is_home else 4
                        self._load_next_discover_batch(self.discover_request_id, batch_size=resume_batch)
        elif main_page in ["favorites", "history", "watched", "downloads", "continue_watching"]:
            self.main_stack.set_visible_child_name(main_page)
            self._populate_local_db_page(main_page)
        elif main_page == "preferences":
            self._open_preferences(push_history=False)
            view = getattr(self, "_preferences_view", None)
            if view is not None and entry.get("prefs_section"):
                view.show_section(entry["prefs_section"])
        elif main_page == "addons":
            self._populate_addons()
            if hasattr(self, "plugins_sub_stack") and self.plugins_sub_stack:
                self.plugins_sub_stack.set_visible_child_name("addons")
            self.main_stack.set_visible_child_name("plugins")
        elif main_page == "plugins":
            self._populate_addons()
            self._populate_plugins()
            self._populate_custom_plugins()
            if entry.get("plugins_tab") and getattr(self, "plugins_sub_stack", None):
                self.plugins_sub_stack.set_visible_child_name(entry["plugins_tab"])
            self.main_stack.set_visible_child_name("plugins")
        elif main_page == "player":
            is_active_player = bool(
                getattr(self, "_current_playing_item", None)
                or getattr(self, "is_loading_stream", False)
                or (hasattr(self, "mpv") and self.mpv and not getattr(self.mpv, "idle_active", True))
            )
            if is_active_player:
                self.main_stack.set_visible_child_name("player")
                if hasattr(self, "_hide_ui_timeout"):
                    self._hide_ui_timeout(s=2)
            else:
                if hasattr(self, "nav_stack") and self.nav_stack:
                    prev = self.nav_stack.pop()
                    self._restore_nav_entry(prev)
                else:
                    self.main_stack.set_visible_child_name("library")
                    if getattr(self, "_addons_dirty", False):
                        self._refresh_active_library_view()
        else:
            self.main_stack.set_visible_child_name("library")
            if getattr(self, "_addons_dirty", False):
                self._refresh_active_library_view()

    def _push_current_nav_state(self):
        if not hasattr(self, "nav_stack"):
            self.nav_stack = []
        main_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else "library"
        if main_page == "player":
            is_active_player = bool(
                getattr(self, "_current_playing_item", None)
                or getattr(self, "is_loading_stream", False)
                or (hasattr(self, "mpv") and self.mpv and not getattr(self.mpv, "idle_active", True))
            )
            if is_active_player:
                current = {"main_page": "player"}
                if not self.nav_stack or self.nav_stack[-1] != current:
                    self.nav_stack.append(current)
                    if len(self.nav_stack) > 50:
                        self.nav_stack.pop(0)
            return
        lib_page = "content"
        if hasattr(self, "library_stack") and hasattr(self.library_stack, "get_visible_child_name"):
            lib_page = self.library_stack.get_visible_child_name() or "content"
        cat_btn = "movies"
        if hasattr(self, "category_btn_stack") and hasattr(self.category_btn_stack, "get_visible_child_name"):
            cat_btn = self.category_btn_stack.get_visible_child_name() or "movies"
        current = {
            "main_page": main_page,
            "library_page": lib_page,
            "category_btn": cat_btn,
            "unique_active": self._is_unique_mode_active() is True,
        }
        if main_page == "details":
            page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
            if page and hasattr(page, "movie_stub") and page.movie_stub:
                merged_stub = dict(page.movie_stub)
                if hasattr(page, "movie_details") and isinstance(page.movie_details, dict):
                    for k, v in page.movie_details.items():
                        if k not in merged_stub and v:
                            merged_stub[k] = v
                if hasattr(page, "media_type") and isinstance(page.media_type, str) and page.media_type:
                    merged_stub["type"] = page.media_type
                current["movie_data"] = merged_stub
        elif main_page == "person":
            page = self.person_box.get_first_child() if hasattr(self, "person_box") else None
            if page and hasattr(page, "person_data") and page.person_data:
                current["person_data"] = page.person_data
        elif main_page == "preferences":
            view = getattr(self, "_preferences_view", None)
            if view is not None and hasattr(view, "current_section"):
                current["prefs_section"] = view.current_section()
        elif main_page == "plugins":
            sub = getattr(self, "plugins_sub_stack", None)
            if sub is not None and sub.get_visible_child_name():
                current["plugins_tab"] = sub.get_visible_child_name()

        if not self.nav_stack or self.nav_stack[-1] != current:
            self.nav_stack.append(current)
            if len(self.nav_stack) > 50:
                self.nav_stack.pop(0)

    def _go_back(self, *args):
        current_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else None
        if current_page == "details" and hasattr(self, "details_box"):
            page = self.details_box.get_first_child()
            if page is not None and hasattr(page, "close_streams_panel_if_open") \
                    and page.close_streams_panel_if_open():
                return
        self._cancel_all_background_fetching()
        if current_page == "player":
            self._close_player(remove_torrent=True)
            return

        if current_page == "person" and hasattr(self, "person_box"):
            while child := self.person_box.get_first_child():
                if hasattr(child, "destroy_page"):
                    child.destroy_page()
                elif hasattr(child, "_destroyed"):
                    child._destroyed = True
                self.person_box.remove(child)
        elif current_page == "details" and hasattr(self, "details_box"):
            while child := self.details_box.get_first_child():
                if hasattr(child, "destroy_page"):
                    child.destroy_page()
                elif hasattr(child, "_destroyed"):
                    child._destroyed = True
                if hasattr(child, "_live_check_abort_event"):
                    child._live_check_abort_event.set()
                self.details_box.remove(child)
            self.previous_page_before_player = None

        if hasattr(self, "nav_stack") and self.nav_stack:
            prev = self.nav_stack.pop()
            self._restore_nav_entry(prev)
        else:
            self.main_stack.set_visible_child_name("library")
            if getattr(self, "_addons_dirty", False):
                self._refresh_active_library_view()

    def _open_preferences(self, *args, push_history=True):
        """Preferences as a page of this window (preferences_page)."""
        from .preferences_page import PAGE_NAME, PreferencesView
        if self.main_stack.get_visible_child_name() == PAGE_NAME:
            return
        if push_history:
            self._push_current_nav_state()
        self._drop_preferences_view()
        view = PreferencesView(self)
        self._preferences_view = view
        self._preferences_host().append(view)
        if not getattr(self, "_preferences_leave_hooked", False):
            self._preferences_leave_hooked = True
            self.main_stack.connect("notify::visible-child-name", self._on_main_page_changed_for_prefs)
        self.main_stack.set_visible_child_name(PAGE_NAME)

    def _preferences_host(self):
        """The stack page Preferences is built in, kept once added.

        Like details_box and person_box: AdwViewStack touches the page it left
        when its transition ends, so removing that page before then crashed.
        """
        from .preferences_page import PAGE_NAME
        host = self.main_stack.get_child_by_name(PAGE_NAME)
        if host is None:
            host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
            self.main_stack.add_named(host, PAGE_NAME)
        return host

    def _on_main_page_changed_for_prefs(self, stack, _pspec):
        from .preferences_page import PAGE_NAME
        view = getattr(self, "_preferences_view", None)
        if view is not None and stack.get_visible_child_name() != PAGE_NAME:
            # Left the page: apply as closing the dialog did. The page is
            # rebuilt on the next visit, so it is dropped once hidden.
            view.finish()
            GLib.idle_add(self._drop_preferences_view, view)

    def _drop_preferences_view(self, view=None):
        current = getattr(self, "_preferences_view", None)
        target = view or current
        if target is None:
            return False
        target.finish()
        host = target.get_parent()
        if host is not None:
            host.remove(target)
        if target is current:
            self._preferences_view = None
        return False

    def _open_addons(self, *args):
        self._open_plugins(initial_tab="addons")

    def _open_plugins(self, *args, initial_tab=None):
        self._cancel_all_background_fetching()
        self._push_current_nav_state()
        self._populate_addons()
        self._populate_plugins()
        self._populate_custom_plugins()
        if hasattr(self, "plugins_sub_stack") and self.plugins_sub_stack:
            self.plugins_sub_stack.set_visible_child_name(initial_tab or "nuvio")
        self.main_stack.set_visible_child_name("plugins")

    def _back_to_library(self, *args):
        self._go_back()

    def _import_addons(self, *args):
        dialog = Gtk.FileDialog(title=_("Import Addons"))
        def on_open_response(dialog, result):
            try:
                file = dialog.open_finish(result)
                if not file: return
                path = file.get_path()

                def _import_worker():
                    from . import database
                    import json
                    imported_count = 0
                    try:
                        with open(path, "r") as f:
                            addons = json.load(f)
                        for a in addons:
                            if isinstance(a, dict) and (a.get("manifest_url") or a.get("id")):
                                # One remote sync at the end instead of one per addon
                                database.add_addon(a, sync_to_remote=False)
                                imported_count += 1
                    except Exception as e:
                        logger.error(f"Failed to import addons: {e}")
                        idle_add_once(self._show_toast, _("Failed to import addons"))
                        return

                    def _apply_import():
                        self._populate_addons()
                        self._on_addons_changed()
                        self._show_toast(ngettext("Imported {n} addon", "Imported {n} addons", imported_count).format(n=imported_count))
                        return False

                    GLib.idle_add(_apply_import)

                threading.Thread(target=_import_worker, daemon=True, name="AddonImportWorker").start()
            except Exception as e:
                logger.error(f"Failed to import addons: {e}")
                self._show_toast(_("Failed to import addons"))
        dialog.open(self, None, on_open_response)

    def _export_addons(self, *args):
        dialog = Gtk.FileDialog(title=_("Export Addons"), initial_name="addons.json")
        def on_save_response(dialog, result):
            try:
                file = dialog.save_finish(result)
                if not file: return
                path = file.get_path()
                from . import database
                # get_addons() is served from the in-memory DB cache; only the
                # file write needs to leave the GTK thread.
                addons = database.get_addons()

                def _export_worker():
                    import json
                    try:
                        with open(path, "w") as f:
                            json.dump(addons, f, indent=4)
                        idle_add_once(self._show_toast, _("Exported addons successfully"))
                    except Exception as e:
                        logger.error(f"Failed to export addons: {e}")
                        idle_add_once(self._show_toast, _("Failed to export addons"))

                threading.Thread(target=_export_worker, daemon=True, name="AddonExportWorker").start()
            except Exception as e:
                logger.error(f"Failed to export addons: {e}")
                self._show_toast(_("Failed to export addons"))
        dialog.save(self, None, on_save_response)

    def _on_backup_config(self, *args):
        from . import backup
        dialog = Gtk.FileDialog(
            title=_("Backup Configuration"),
            initial_name=backup.get_default_backup_filename()
        )
        def on_save_response(dialog, result):
            try:
                file = dialog.save_finish(result)
                if not file: return
                path = file.get_path()

                def _worker():
                    success, msg, summary = backup.create_backup(path)
                    toast_msg = msg if success else _("Backup failed")
                    idle_add_once(self._show_toast, toast_msg)

                threading.Thread(target=_worker, daemon=True, name="BackupWorker").start()
            except Exception as e:
                logger.error(f"Failed to start backup: {e}")
                self._show_toast(_("Backup failed"))
        dialog.save(self, None, on_save_response)

    def _on_restore_config(self, *args):
        from . import backup
        dialog = Gtk.FileDialog(title=_("Restore Configuration"))

        filter_all = Gtk.FileFilter()
        filter_all.set_name(_("PopcornBox Backups (*.zip, *.json)"))
        filter_all.add_pattern("*.zip")
        filter_all.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filter_all)
        dialog.set_filters(filters)

        def on_open_response(dialog, result):
            try:
                file = dialog.open_finish(result)
                if not file: return
                path = file.get_path()

                def _worker():
                    success, msg, summary = backup.restore_backup(path)
                    def _apply():
                        toast_msg = msg if success else _("Restore failed")
                        self._show_toast(toast_msg)
                        if success:
                            from . import settings_sync
                            settings_sync.after_restore()
                            if hasattr(self, "_populate_addons"):
                                self._populate_addons()
                            if hasattr(self, "_populate_plugins"):
                                self._populate_plugins()
                            if hasattr(self, "_populate_custom_plugins"):
                                self._populate_custom_plugins()
                            if hasattr(self, "_on_addons_changed"):
                                self._on_addons_changed()
                            if hasattr(self, "_ensure_all_menus_built"):
                                self._ensure_all_menus_built()
                            if hasattr(self, "_update_continue_watching_section"):
                                self._update_continue_watching_section()
                            if hasattr(self, "main_stack"):
                                curr_page = self.main_stack.get_visible_child_name()
                                if curr_page in ("continue_watching", "favorites", "history") and hasattr(self, "_populate_local_db_page"):
                                    self._populate_local_db_page(curr_page)
                            if hasattr(self, "_refresh_active_library_view"):
                                self._refresh_active_library_view()
                            if hasattr(self, "update_category_buttons_visibility"):
                                self.update_category_buttons_visibility()
                        return False
                    GLib.idle_add(_apply)

                threading.Thread(target=_worker, daemon=True, name="RestoreWorker").start()
            except Exception as e:
                logger.error(f"Failed to start restore: {e}")
                self._show_toast(_("Restore failed"))
        dialog.open(self, None, on_open_response)

    def switch_to_library_page(self, page_name: str):
        self.library_stack.set_visible_child_name(page_name)

    def _on_library_stack_changed(self, *args):
        pass

    def _open_local_page(self, page_name):
        self._cancel_all_background_fetching()
        self._push_current_nav_state()
        self.main_stack.set_visible_child_name(page_name)
        self._populate_local_db_page(page_name)
        
    def _show_downloads_after_starting(self):
        """A download just started: pause the video if one plays, then show
        the Downloads page with it."""
        mpv = getattr(self, "mpv", None)
        try:
            if mpv is not None and not getattr(mpv, "idle_active", True) and not mpv.pause:
                mpv.pause = True
        except Exception as e:
            print("Pause before Downloads failed:", e)
        if self.main_stack.get_visible_child_name() == "downloads":
            self._reload_downloads_page()
            return
        self._open_local_page("downloads")

    def _populate_local_db_page(self, page_name):
        from . import database
        items = []
        if page_name == "favorites":
            items = database.get_favorites()
        elif page_name == "history":
            items = database.get_history()
        elif page_name == "watched":
            items = database.get_watched()
        elif page_name == "continue_watching":
            items = database.get_continue_watching()
        elif page_name == "downloads":
            items = database.get_downloads()
            self._populate_downloads_listbox(self.downloads_listbox, items)
            return
        container = getattr(self, f"{page_name}_box", None)
        if not container:
            return
            
        while child := container.get_first_child():
            container.remove(child)
            
        m_type = getattr(self, "local_media_type_filter", "all")
        
        prefix_map = {"favorites": "fav", "history": "hist", "watched": "watch", "continue_watching": "cw"}
        prefix = prefix_map.get(page_name, page_name)
        search_entry = getattr(self, f"{prefix}_search_entry", None)
        query = search_entry.get_text().strip().lower() if search_entry else ""
        
        if query:
            items = [
                i for i in items 
                if query in str(i.get("title") or "").lower() 
                or query in str(i.get("name") or "").lower()
                or query in str(i.get("description") or "").lower()
            ]

        items = _filter_items_from_available_addons(items)
            
        movies = []
        series = []
        anime = []
        tv = []
        for i in items:
            t = str(i.get("type", "")).lower()
            if t == "anime":
                anime.append(i)
            elif t in ["tv", "channel", "tvchannel"]:
                tv.append(i)
            elif t == "series" or i.get("season") is not None or i.get("episode") is not None:
                series.append(i)
            else:
                movies.append(i)
        
        def _on_remove_local_item(item_data, card_widget):
            if not item_data: return
            if page_name == "favorites":
                database.remove_favorite(item_data)
            elif page_name == "history":
                database.remove_history(item_data)
            elif page_name == "watched":
                database.remove_watched(item_data)
            elif page_name == "continue_watching":
                database.remove_continue_watching(item_data, blacklist=True, user_action=True)
                if hasattr(self, "_update_continue_watching_section"):
                    self._update_continue_watching_section()
                
            parent = card_widget.get_parent()
            flowbox = None
            if parent and isinstance(parent, Gtk.FlowBoxChild):
                flowbox = parent.get_parent()
                if flowbox:
                    flowbox.remove(parent)
            elif parent:
                parent.remove(card_widget)

            if flowbox and not flowbox.get_first_child():
                prev_lbl = flowbox.get_prev_sibling()
                if prev_lbl and isinstance(prev_lbl, Gtk.Label):
                    container.remove(prev_lbl)
                container.remove(flowbox)
                if not container.get_first_child():
                    empty_msg = _("No in-progress items to continue watching.") if page_name == "continue_watching" else (_("No watched items yet.") if page_name == "watched" else (_("No favorites yet.") if page_name == "favorites" else _("No history yet.")))
                    empty_lbl = Gtk.Label(label=empty_msg)
                    empty_lbl.add_css_class("dim-label")
                    empty_lbl.set_margin_top(32)
                    container.append(empty_lbl)

        def _add_section(title, data):
            if not data: return
            lbl = Gtk.Label(label=title, halign=Gtk.Align.START)
            lbl.add_css_class("title-2")
            lbl.set_margin_top(12)
            lbl.set_margin_bottom(12)
            container.append(lbl)
            
            flowbox = Gtk.FlowBox(
                max_children_per_line=40, min_children_per_line=1,
                # Centred like the See All grid (content_flowbox).
                selection_mode=Gtk.SelectionMode.NONE, halign=Gtk.Align.CENTER,
                valign=Gtk.Align.START,
                row_spacing=12, column_spacing=10
            )
            if page_name == "continue_watching":
                from .movie_widget import ContinueWatchingWidget
                for item in data:
                    card = ContinueWatchingWidget(
                        item,
                        self._on_movie_clicked,
                        on_remove_clicked=_on_remove_local_item,
                        on_play_clicked=self._on_continue_watching_clicked
                    )
                    flowbox.append(card)
            else:
                self._populate_flowbox(flowbox, data, on_remove_clicked=_on_remove_local_item)
            container.append(flowbox)

        has_sections = False
        if m_type in ["all", "movie"] and movies:
            _add_section(_("Movies"), movies)
            has_sections = True
        if m_type in ["all", "series"] and series:
            _add_section(_("Series"), series)
            has_sections = True
        if m_type in ["all", "anime"] and anime:
            _add_section(_("Anime"), anime)
            has_sections = True
        if m_type in ["all", "tv"] and tv:
            _add_section(_("TV Channels"), tv)
            has_sections = True

        if not has_sections:
            empty_msg = _("No in-progress items to continue watching.") if page_name == "continue_watching" else (_("No watched items yet.") if page_name == "watched" else (_("No favorites yet.") if page_name == "favorites" else _("No history yet.")))
            empty_lbl = Gtk.Label(label=empty_msg)
            empty_lbl.add_css_class("dim-label")
            empty_lbl.set_margin_top(32)
            container.append(empty_lbl)

    def _reload_downloads_page(self):
        """The season queue started or finished an episode."""
        if self.main_stack.get_visible_child_name() == "downloads":
            self._populate_local_db_page("downloads")
        return False

    def _update_download_sections(self, listbox):
        """A download was deleted: count again, drop sections left empty."""
        rows, index = [], 0
        while (row := listbox.get_row_at_index(index)) is not None:
            rows.append(row)
            index += 1
        counts = {}
        for row in rows:
            if hasattr(row, "count_label"):
                header = row
                counts[header] = 0
            else:
                counts[header] += 1
        for header, count in counts.items():
            if count:
                header.count_label.set_text(str(count))
            else:
                listbox.remove(header)
        if not any(counts.values()):
            self._populate_downloads_listbox(listbox, [])

    def _populate_downloads_listbox(self, listbox, items):
        listbox.set_placeholder(None)
        while child := listbox.get_first_child():
            listbox.remove(child)

        from . import season_downloads
        seasons = season_downloads.snapshot()
        if not items and not seasons:
            empty = Adw.StatusPage(
                icon_name="folder-download-symbolic",
                title=_("No Downloads"),
                description=_("Downloaded movies and episodes, and torrents kept after "
                              "watching, show up here"),
            )
            empty.add_css_class("compact")
            # Not a row: the placeholder gets the page's whole height, so the
            # message is in the middle.
            listbox.set_placeholder(empty)
            return

        saved_streams = [d for d in items if d.get("record_seconds")]
        clip_items = [d for d in items if d.get("clip") and not d["clip"].get("kind")]
        track_items = [d for d in items if (d.get("clip") or {}).get("kind")]
        http_items = [d for d in items if d.get("is_http") and not d.get("record_seconds") and not d.get("clip")]
        torrent_items = [d for d in items if not d.get("is_http")]

        from .download_row import DownloadItemRow

        def on_removed():
            self._update_download_sections(listbox)

        def _create_section_header(title, count):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.add_css_class("dl-section-header")
            box.set_margin_top(18)
            box.set_margin_bottom(4)
            box.set_margin_start(12)
            box.set_margin_end(12)
            lbl = Gtk.Label(label=title, halign=Gtk.Align.START)
            lbl.add_css_class("dl-section-title")
            box.append(lbl)
            count_lbl = Gtk.Label(label=str(count), valign=Gtk.Align.CENTER)
            count_lbl.add_css_class("dl-section-count")
            box.append(count_lbl)
            row = Gtk.ListBoxRow()
            row.set_child(box)
            row.set_activatable(False)
            row.set_selectable(False)
            row.count_label = count_lbl
            return row

        if seasons:
            from .season_queue_row import SeasonQueueRow
            listbox.append(_create_section_header(_("Seasons"), len(seasons)))
            for batch in seasons:
                row = Gtk.ListBoxRow(activatable=False, selectable=False)
                row.set_child(SeasonQueueRow(batch, self._reload_downloads_page))
                listbox.append(row)

        if saved_streams:
            listbox.append(_create_section_header(_("Saved Streams"), len(saved_streams)))
            for dl in saved_streams:
                listbox.append(DownloadItemRow(dl, on_removed))

        if clip_items:
            listbox.append(_create_section_header(_("Clips"), len(clip_items)))
            for dl in clip_items:
                listbox.append(DownloadItemRow(dl, on_removed))

        if track_items:
            listbox.append(_create_section_header(_("Audio and Subtitles"), len(track_items)))
            for dl in track_items:
                listbox.append(DownloadItemRow(dl, on_removed))

        if http_items:
            listbox.append(_create_section_header(_("Direct Downloads"), len(http_items)))
            for dl in http_items:
                listbox.append(DownloadItemRow(dl, on_removed))

        if torrent_items:
            listbox.append(_create_section_header(_("Torrents"), len(torrent_items)))
            for dl in torrent_items:
                listbox.append(DownloadItemRow(dl, on_removed))
