# window_search.py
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

"""Header and Discover search: entering/leaving search mode and running queries."""

import gi
from .utils import (
    logger,
)
import concurrent.futures
from . import database
from . import api
from .api import fetch_items
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from .window_common import (
    _is_event_set,
)
from . import window_discover


class SearchMixin:
    """Header and Discover search: entering/leaving search mode and running queries."""

    def _open_search(self, *args):
        """win.open-search: flip the header search toggle."""
        button = getattr(self, "search_btn", None)
        if button is not None and hasattr(button, "set_active"):
            button.set_active(not button.get_active())
        else:
            self._enter_discover_search_mode()

    def _set_header_search_active(self, active):
        button = getattr(self, "search_btn", None)
        if button is None or not hasattr(button, "get_active") or button.get_active() == bool(active):
            return
        self._syncing_header_search = True
        try:
            button.set_active(bool(active))
        finally:
            self._syncing_header_search = False

    def _on_header_search_toggled(self, button):
        if getattr(self, "_syncing_header_search", False):
            return
        if button.get_active():
            self._enter_discover_search_mode()
        else:
            self._exit_discover_search_mode()

    def _discover_search_row_open(self):
        """Whether the search row is open: True / False, or None when the
        window has no search row to ask."""
        revealer = getattr(self, "advanced_search_revealer", None)
        if isinstance(revealer, Gtk.Revealer):
            if getattr(revealer, "_close_pending", False):
                return False
            return bool(revealer.get_reveal_child())
        box = getattr(self, "advanced_search_box", None)
        if box is None or not hasattr(box, "get_visible"):
            return None
        return bool(box.get_visible())

    @staticmethod
    def _reveal_instantly(revealer, reveal):
        duration = revealer.get_transition_duration()
        revealer.set_transition_duration(0)
        revealer.set_reveal_child(reveal)
        revealer.set_transition_duration(duration)

    def _set_discover_search_row_shown(self, shown):
        """Slide the search row open or closed.

        When the dropdown toolbar slides at the same time (Home and the other
        standalone pages, or Discover with its dropdowns closed), the toolbar's
        slide carries the row: the row snaps open before it and closes after
        it, instead of a second slide nested inside the first. Once closed the
        row is hidden too."""
        shown = bool(shown)
        # Loading shows beside the search box while the row is open, on
        # Discover too; the header bar's spinner takes over once it closes.
        search_spinner = getattr(self, "search_spinner", None)
        if search_spinner is not None and hasattr(search_spinner, "set_visible"):
            search_spinner.set_visible(shown)
        header_spinner = getattr(self, "discover_spinner", None)
        if header_spinner is not None and hasattr(header_spinner, "set_visible"):
            header_spinner.set_visible(not shown)
        revealer = getattr(self, "advanced_search_revealer", None)
        box = getattr(self, "advanced_search_box", None)
        if not isinstance(revealer, Gtk.Revealer):
            if box is not None and hasattr(box, "set_visible"):
                box.set_visible(shown)
            return
        if not getattr(revealer, "_collapse_hides", False):
            revealer._collapse_hides = True

            def _hide_when_closed(rev, _pspec):
                if not rev.get_reveal_child() and not rev.get_child_revealed():
                    rev.set_visible(False)

            revealer.connect("notify::child-revealed", _hide_when_closed)
        SearchMixin._cancel_search_row_close(revealer)
        if box is not None and not box.get_visible():
            box.set_visible(True)
        outer = getattr(self, "discover_options_revealer", None)
        outer = outer if isinstance(outer, Gtk.Revealer) else None

        if shown:
            revealer.set_visible(True)
            if outer is not None and not outer.get_child_revealed():
                SearchMixin._reveal_instantly(revealer, True)
            else:
                revealer.set_reveal_child(True)
            return

        if not revealer.get_reveal_child() and not revealer.get_child_revealed():
            revealer.set_visible(False)
            return
        # Closing: the caller may close the toolbar right after this (search
        # exit restores it), so decide once this call chain has finished.
        revealer._close_pending = True

        def _snap_closed():
            SearchMixin._cancel_search_row_close(revealer)
            SearchMixin._reveal_instantly(revealer, False)
            revealer.set_visible(False)

        def _decide():
            revealer._close_idle = 0
            if outer is not None and not outer.get_reveal_child():
                if not outer.get_child_revealed():
                    _snap_closed()
                    return False

                def _outer_closed(o, _pspec):
                    if not o.get_child_revealed():
                        _snap_closed()

                revealer._close_outer = (outer, outer.connect("notify::child-revealed", _outer_closed))
                return False
            revealer._close_pending = False
            revealer.set_reveal_child(False)
            return False

        revealer._close_idle = GLib.idle_add(_decide)

    @staticmethod
    def _cancel_search_row_close(revealer):
        revealer._close_pending = False
        source = getattr(revealer, "_close_idle", 0)
        if source:
            GLib.source_remove(source)
            revealer._close_idle = 0
        pending = getattr(revealer, "_close_outer", None)
        if pending:
            pending[0].disconnect(pending[1])
            revealer._close_outer = None

    def _set_discover_search_layout(self, standalone):
        """Discover: the dropdowns show in the header bar above the search row.
        Elsewhere: the search row alone. The row itself is laid out the same
        way in both (clamped to a comfortable width)."""
        self._discover_search_standalone = bool(standalone)
        self._sync_header_filters()

    def _sync_header_filters(self):
        """The header bar's Discover dropdowns show while the filters are on:
        the toolbar revealer is open and not only for a search row of its own."""
        toolbar = getattr(self, "discover_toolbar", None)
        if toolbar is None or not hasattr(toolbar, "set_visible"):
            return
        revealer = getattr(self, "discover_options_revealer", None)
        revealed = bool(revealer is not None and revealer.get_reveal_child())
        shown = revealed and not getattr(self, "_discover_search_standalone", False)
        if toolbar.get_visible() != shown:
            toolbar.set_visible(shown)
        # The app icon and name take the title area back while the filters are off.
        for widget in getattr(self, "_library_app_title", ()) or ():
            if widget.get_visible() == shown:
                widget.set_visible(not shown)

    def _enter_discover_search_mode(self):
        """Show the search row in place: under the dropdowns in Discover, or
        on its own on Home / Movies / Series / Anime."""
        category = (
            self.category_btn_stack.get_visible_child_name()
            if hasattr(self, "category_btn_stack") else "home"
        )
        revealer = getattr(self, "discover_options_revealer", None)
        self._discover_search_restore = {
            "revealed": bool(revealer.get_reveal_child()) if revealer else False,
        }
        # Discover always shows the dropdowns with search; elsewhere they
        # stay as they were (shown only if the filter button had them open).
        filters_open = bool(revealer.get_reveal_child()) if revealer else False
        self._set_discover_search_layout(standalone=(category != "discover" and not filters_open))
        self._set_header_search_active(True)
        if revealer is not None:
            revealer.set_reveal_child(True)
        self._set_discover_search_row_shown(True)
        self.discover_search_entry.grab_focus()

    def _exit_discover_search_mode(self):
        """Clear search and filter, hide the row and return to the unsearched view."""
        restore = getattr(self, "_discover_search_restore", None)
        standalone = getattr(self, "_discover_search_standalone", False)
        self._end_discover_search_query()
        revealer = getattr(self, "discover_options_revealer", None)
        if revealer is not None and isinstance(restore, dict) and not standalone:
            revealer.set_reveal_child(bool(restore.get("revealed")))

    def _open_header_search(self, *args):
        self.header_stack.set_visible_child_name("search_header")
        self.search_entry.grab_focus()

    def _close_search(self, *args):
        self.search_entry.set_text("")
        self.header_stack.set_visible_child_name("library_header")
        self.library_stack.set_visible_child_name("content")

    def _on_search_changed(self, entry):
        if getattr(self, "search_timeout_id", None):
            GLib.source_remove(self.search_timeout_id)
            self.search_timeout_id = None
            
        self._current_search_id = getattr(self, "_current_search_id", 0) + 1
        current_search_id = self._current_search_id
            
        query = entry.get_text().strip()
        if not query:
            self.library_stack.set_visible_child_name("content")
            return
            
        def trigger_search():
            if self._current_search_id != current_search_id:
                return False
            self.search_timeout_id = None
            if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "search_results":
                self._push_current_nav_state()
            self.library_stack.set_visible_child_name("search_results")
            
            from .movie_widget import cancel_pending_image_downloads
            cancel_pending_image_downloads()
            
            for cat in ["movies", "series", "anime", "tv"]:
                section = getattr(self, f"search_{cat}_section", None)
                flowbox = getattr(self, f"search_{cat}_flowbox", None)
                if section:
                    section.set_visible(False)
                if flowbox:
                    while flowbox.get_first_child() is not None:
                        flowbox.remove(flowbox.get_first_child())
                
            selected_idx = self.search_catalog_dropdown.get_selected()
            target_manifest_url = None
            target_catalog_id = None
            if hasattr(self, "search_catalogs_list") and selected_idx < len(self.search_catalogs_list):
                cat_obj = self.search_catalogs_list[selected_idx]
                target_manifest_url = cat_obj["manifest_url"]
                target_catalog_id = cat_obj["catalog_id"]
                
            def do_search_category(media_type, section_attr, flowbox_attr):
                if self._current_search_id != current_search_id:
                    return
                try:
                    def is_cancelled_fn():
                        return (self._current_search_id != current_search_id) or _is_event_set(getattr(self, "_search_abort_event", None))

                    def on_batch(batch):
                        if self._current_search_id == current_search_id and batch and not _is_event_set(getattr(self, "_search_abort_event", None)):
                            database.hydrate_items_from_metadata(batch, media_type=media_type)
                            api.hydrate_missing_catalog_items(batch, media_type=media_type)
                            # Drop what the content filters hide before any card
                            # (and its poster download) exists.
                            batch = api.prefilter_kids_safe_items(
                                list(batch), media_type=media_type, drop_unverified=True)
                            if not batch:
                                return
                            def update_ui():
                                if self._current_search_id != current_search_id or _is_event_set(getattr(self, "_search_abort_event", None)):
                                    return False
                                section = getattr(self, section_attr, None)
                                flowbox = getattr(self, flowbox_attr, None)
                                if flowbox and section:
                                    self._append_flowbox(flowbox, batch, None, hide_watched=False)
                                    section.set_visible(True)
                                return False
                            GLib.idle_add(update_ui)
                    fetch_items(
                        media_type=media_type,
                        query=query,
                        on_item_found=on_batch,
                        target_manifest_url=target_manifest_url,
                        target_catalog_id=target_catalog_id,
                        is_cancelled=is_cancelled_fn
                    )
                except Exception as e:
                    logger.error(f"Search error ({media_type}): {e}")

            if not getattr(self, "_search_pool", None):
                self._search_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
                
            try:
                self._search_pool.submit(do_search_category, "movie", "search_movies_section", "search_movies_flowbox")
                self._search_pool.submit(do_search_category, "series", "search_series_section", "search_series_flowbox")
                if getattr(self, "anime_supported", False):
                    self._search_pool.submit(do_search_category, "anime", "search_anime_section", "search_anime_flowbox")
                if getattr(self, "tv_supported", False):
                    self._search_pool.submit(do_search_category, "tv", "search_tv_section", "search_tv_flowbox")
            except RuntimeError:
                pass
            return False

        self.search_timeout_id = GLib.timeout_add(500, trigger_search)

    def _on_discover_search_mode_toggled(self, button):
        """Filter button: show or hide the quick filter beside the search."""
        if getattr(self, "_syncing_discover_filter_btn", False):
            return
        active = button.get_active()
        quick = getattr(self, "discover_quick_filter_entry", None)
        if quick is not None:
            quick.set_visible(active)
            # The entry takes the button's place; its own filter icon turns it back.
            button.set_visible(not active)
        if active:
            if quick is not None:
                quick.grab_focus()
        else:
            self._clear_discover_quick_filter()

    def _on_discover_search_stop(self, _entry):
        # Escape in the search entry closes search mode like the header toggle.
        button = getattr(self, "search_btn", None)
        if button is not None and button.get_active():
            button.set_active(False)

    def _show_rows_after_search(self, from_home):
        """The catalog rows a search was started from, with the type and
        catalog still picked in Discover's dropdowns."""
        if from_home:
            self._refresh_discover_page()
        else:
            self._refresh_discover_page(
                filter_media_type=getattr(self, "_current_discover_type", None),
                filter_addon_url=getattr(self, "_current_discover_addon", None))

    def _end_discover_search_query(self):
        from_discover = getattr(self, "_search_originated_from_discover", False)
        from_content = getattr(self, "_search_originated_from_content", False)
        from_home = getattr(self, "_search_originated_from_home", False)
        # Read before the row is closed (that clears the query). Opening and
        # closing search without typing leaves the grid as it was: no reload,
        # which used to refetch every catalog while the row slid shut.
        had_query = bool(str(getattr(self, "current_discover_search_query", "") or "").strip())
        # Search is closed: background loading need not wait for it any more.
        api.set_foreground_priority(False)
        self._set_discover_results_search_visible(False)
        self._on_discover_results_search_changed()
        self._search_originated_from_discover = False
        self._search_originated_from_home = False
        self._search_originated_from_content = False
        if from_discover and (from_home or not self._is_unique_mode_active()):
            if hasattr(self, "library_stack"):
                self.library_stack.set_visible_child_name("discover")
            self._show_rows_after_search(from_home)
        elif from_content and not self._is_unique_mode_active():
            if hasattr(self, "library_stack"):
                self.library_stack.set_visible_child_name("content")
            self._refresh_content()
        elif had_query:
            stack = getattr(self, "library_stack", None)
            vis_page = stack.get_visible_child_name() if stack else ""
            if vis_page == "unique":
                self._refresh_unique_combined_view()
            elif vis_page == "content":
                self._refresh_content()
            elif vis_page == "discover" and window_discover.DiscoverFeedMixin._is_home_category(self):
                # Swap the Home search rows back for the normal Home rows.
                self._refresh_discover_page()

    def _on_discover_search_changed(self, _entry):
        # Keep current_discover_search_query synchronized with entry text
        self.current_discover_search_query = self._discover_result_search_query()
        # Instantly filter visible cards on screen locally without blocking or network calls
        if getattr(self, "_discover_search_debounce_timer", None):
            GLib.source_remove(self._discover_search_debounce_timer)
            self._discover_search_debounce_timer = None
        self._on_discover_results_search_changed()

        if getattr(self, "_clearing_search_for_filter", False):
            self._search_originated_from_discover = False
            self._search_originated_from_home = False
            self._search_originated_from_content = False
            return

        stack = getattr(self, "library_stack", None)
        visible_page = stack.get_visible_child_name() if stack else ""
        if self.current_discover_search_query:
            if visible_page == "discover":
                # Home searches too land in the Unique grid, with matching
                # Continue Watching cards first.
                self._search_originated_from_discover = True
                self._search_originated_from_home = window_discover.DiscoverFeedMixin._is_home_category(self)
                self.library_stack.set_visible_child_name("unique")
                visible_page = "unique"
            elif visible_page == "content":
                self._search_originated_from_content = True
                self.library_stack.set_visible_child_name("unique")
                visible_page = "unique"
        elif not self.current_discover_search_query and visible_page == "unique":
            # Home always returns to its rows; Home search is Unique-only.
            if not self._is_unique_mode_active() or getattr(self, "_search_originated_from_home", False):
                if getattr(self, "_search_originated_from_content", False):
                    self._search_originated_from_content = False
                    self.library_stack.set_visible_child_name("content")
                    self._refresh_content()
                    return
                else:
                    self._search_originated_from_discover = False
                    from_home = getattr(self, "_search_originated_from_home", False)
                    self._search_originated_from_home = False
                    self.library_stack.set_visible_child_name("discover")
                    self._show_rows_after_search(from_home)
                    return

        # Stop the previous Unique query immediately. Its results must not arrive
        # during the debounce window and be mistaken for the replacement query.
        if visible_page == "unique":
            self.unique_request_id = getattr(self, "unique_request_id", 0) + 1
            abort_ev = getattr(self, "_unique_abort_event", None)
            if abort_ev:
                abort_ev.set()
            pool = getattr(self, "_unique_active_pool", None)
            if pool:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                self._unique_active_pool = None
            self.is_fetching_unique = False
            self.has_more_unique = False

        # Debounce DB and catalog searches while keeping the visible cards filtered immediately.
        if visible_page in ("unique", "content"):
            # Show activity from the first keystroke, not only once the
            # debounced query starts; the refresh then owns the spinner.
            self._set_discover_spinner_active(True)
            def _debounced_refresh():
                self._discover_search_debounce_timer = None
                cur_page = self.library_stack.get_visible_child_name() if hasattr(self, "library_stack") else ""
                if cur_page == "unique":
                    self._refresh_unique_combined_view()
                elif cur_page == "content":
                    self._refresh_content()
                return False
            self._discover_search_debounce_timer = GLib.timeout_add(500, _debounced_refresh)

    def _on_discover_search_activated(self, _entry):
        # Enter runs the current query immediately instead of leaving a delayed
        # refresh queued to run a second time.
        if getattr(self, "_discover_search_debounce_timer", None):
            GLib.source_remove(self._discover_search_debounce_timer)
            self._discover_search_debounce_timer = None
        self.current_discover_search_query = self._discover_result_search_query()
        self._on_discover_results_search_changed()
        stack = getattr(self, "library_stack", None)
        visible_page = stack.get_visible_child_name() if stack else ""
        if self.current_discover_search_query:
            if visible_page == "discover":
                self._search_originated_from_discover = True
                self._search_originated_from_home = window_discover.DiscoverFeedMixin._is_home_category(self)
                self.library_stack.set_visible_child_name("unique")
                visible_page = "unique"
            elif visible_page == "content":
                self._search_originated_from_content = True
                self.library_stack.set_visible_child_name("unique")
                visible_page = "unique"
        if visible_page == "unique":
            self._refresh_unique_combined_view()
        elif visible_page == "content":
            self._refresh_content()
