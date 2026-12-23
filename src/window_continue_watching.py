# window_continue_watching.py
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
from .window_discover import (
    _append_row_card,
    _first_feed_child,
    _new_card_row,
)

"""The Continue Watching row on Home: building it, its See All grid and the background refresh."""

import gi
from gettext import gettext as _
from .utils import (
    logger,
    debug_log,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from . import app_prefs
from .window_common import (
    DISCOVER_ROW_CARD_LIMIT,
    _wrap_horizontal_carousel,
    _filter_items_from_available_addons,
    _fresh_stream_candidates,
    _merge_fresh_stream_queue,
    _streams_match,
    is_user_picked_stream,
)


class ContinueWatchingMixin:
    """The Continue Watching row on Home: building it, its See All grid and the background refresh."""

    def _open_continue_watching_grid(self):
        from . import database
        from .movie_widget import ContinueWatchingWidget
        
        while child := self.content_flowbox.get_first_child():
            self.content_flowbox.remove(child)
            
        cw_items = _filter_items_from_available_addons(database.get_continue_watching())
        for item in cw_items:
            card = ContinueWatchingWidget(
                item,
                self._on_movie_clicked,
                on_remove_clicked=self._on_remove_continue_watching,
                on_play_clicked=self._on_continue_watching_clicked
            )
            self.content_flowbox.append(card)
            
        self.discover_grid_title.set_text(_("Continue Watching"))
        self.discover_back_box.set_visible(True)
        self.library_stack.set_visible_child_name("content")

    def _start_background_continue_watching_refresh(self, cw_items=None):
        """Proactively refresh stale HTTP stream links in Continue Watching in the background.
        
        Runs asynchronously without slowing down or disrupting the UI so that when the
        user clicks 'Continue Watching', the stream link is already fresh and resolves
        immediately from the same provider.
        """
        import time as _time
        last_run = getattr(self, "_last_cw_bg_refresh_time", 0)
        if _time.time() - last_run < 60:
            return
        if getattr(self, "_cw_bg_refresh_running", False):
            return
        self._last_cw_bg_refresh_time = _time.time()
        # Claim the flag before the thread starts; otherwise two calls in the
        # tiny window before the worker runs can both launch refreshes.
        self._cw_bg_refresh_running = True

        def _worker():
            try:
                from . import database, api
                items = cw_items if cw_items is not None else database.get_continue_watching()
                if not items:
                    return
                for item in items[:5]:
                    item_id = item.get("id") or item.get("imdb_id")
                    if not item_id:
                        continue
                    working_st = database.get_working_stream(item_id, item.get("season"), item.get("episode")) or item.get("selected_torrent")
                    if not working_st:
                        continue
                    if not database.is_stream_stale(working_st or item):
                        continue

                    target_prov = item.get("provider")
                    if not target_prov and isinstance(working_st, dict):
                        anames = working_st.get("addon_names", [])
                        target_prov = anames[0] if anames else working_st.get("addon_name")

                    try:
                        refreshed, fresh_queue = api.refresh_stream(
                            item_id,
                            media_type=item.get("type", "movie"),
                            season=item.get("season"),
                            episode=item.get("episode"),
                            old_stream=working_st,
                            provider=target_prov
                        )
                        fresh_candidates = _fresh_stream_candidates(refreshed, fresh_queue, working_st)
                        if is_user_picked_stream(working_st):
                            # Keep the user's pick: only its own fresh link may
                            # replace it, never another stream of the title.
                            own = next((c for c in fresh_candidates if _streams_match(c, working_st)), None)
                            fresh_candidates = [dict(own, user_picked=True)] if own else []
                        if fresh_candidates:
                            refreshed = fresh_candidates[0]
                            database.save_working_stream(item_id, item.get("season"), item.get("episode"), refreshed)
                            item["selected_torrent"] = refreshed
                            item["stream_url"] = refreshed.get("url") or refreshed.get("magnet")
                            if refreshed.get("magnet"):
                                item["magnet"] = refreshed["magnet"]
                            else:
                                item.pop("magnet", None)
                            item["last_refreshed"] = _time.time()
                            item["stream_queue"] = _merge_fresh_stream_queue(
                                fresh_candidates, item.get("stream_queue") or (), exclude_streams=[working_st]
                            )
                            item["stream_queue_index"] = 0
                            database.save_continue_watching(item)
                            logger.info(f"[CW-REFRESH] Proactively refreshed stream for {item.get('title')} from provider {target_prov}")
                    except Exception as ex:
                        logger.debug(f"[CW-REFRESH] Background refresh failed for {item_id}: {ex}")
            finally:
                self._cw_bg_refresh_running = False

        threading.Thread(target=_worker, daemon=True).start()

    def _update_continue_watching_section(self):
        from . import database
        from .movie_widget import ContinueWatchingWidget
        
        ms = getattr(self, "main_stack", None)
        is_library_visible = True
        if ms and hasattr(ms, "get_visible_child_name"):
            child_name = ms.get_visible_child_name()
            if isinstance(child_name, str) and child_name != "library":
                is_library_visible = False
        is_home = (
            is_library_visible
            and getattr(self, "category_btn_stack", None)
            and hasattr(self.category_btn_stack, "get_visible_child_name")
            and self.category_btn_stack.get_visible_child_name() == "home"
        )

        # Home filled from one addon or plugin (home_source.py) leaves it out
        # unless Preferences > Appearance asks for it there too.
        if is_home and getattr(self, "_home_source_active", False) is True:
            from . import app_prefs as prefs
            if not prefs.get("home_cw_other_sources"):
                is_home = False

        # Ensure no continue watching widgets exist in non-home discover boxes
        if not is_home:
            if is_library_visible and hasattr(self, "discover_box") and self.discover_box is not None and hasattr(self.discover_box, "get_first_child"):
                c = self.discover_box.get_first_child()
                while c:
                    nxt = c.get_next_sibling()
                    if getattr(c, "_is_cw_header", False) or (hasattr(c, "has_css_class") and c.has_css_class("continue-watching-header")) or getattr(c, "_is_cw_scroll", False) or (hasattr(c, "has_css_class") and c.has_css_class("continue-watching-scroll")):
                        self.discover_box.remove(c)
                    c = nxt
            if is_library_visible and hasattr(self, "_queue_home_hero_fit"):
                self._queue_home_hero_fit()  # the section may just have gone from under the banner
            debug_log("_update_continue_watching_section SKIPPED (not home or library inactive)")
            return

        # `discover_box` is updated whenever Home restores a cached view. Prefer
        # that active box over the first Home-like entry in `_discover_views`,
        # which may be an older detached view left behind by a previous filter.
        target_box = getattr(self, "discover_box", None)
        if not target_box and hasattr(self, "_discover_views"):
            try:
                active_key = self._get_discover_view_key()
            except Exception:
                active_key = None
            active_view = self._discover_views.get(active_key) if active_key else None
            if active_view:
                target_box = active_view.get("box")
            
        if not target_box:
            debug_log("_update_continue_watching_section SKIPPED (no target_box for home)")
            return
            
        debug_log("_update_continue_watching_section START")
        # Runs after this update (idle): the hero sizes itself to the section below it.
        if hasattr(self, "_queue_home_hero_fit"):
            self._queue_home_hero_fit()
        cw_items = _filter_items_from_available_addons(database.get_continue_watching())
        visible_card_count, card_width = self._discover_row_card_metrics()
        cw_rows = app_prefs.get("home_cw_rows")
        display_cw_items = cw_items[:max(DISCOVER_ROW_CARD_LIMIT, visible_card_count) * cw_rows]
        debug_log(f"_update_continue_watching_section DB returned {len(cw_items)} items (displaying {len(display_cw_items)})")
        
        self._start_background_continue_watching_refresh(cw_items)
        
        # Scan target_box to identify any existing Continue Watching header and scroll widgets
        existing_header = None
        existing_scroll = None
        extra_headers = []
        extra_scrolls = []
        
        child = target_box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            if getattr(child, "_is_cw_header", False) or child.has_css_class("continue-watching-header"):
                if existing_header is None:
                    existing_header = child
                else:
                    extra_headers.append(child)
            elif getattr(child, "_is_cw_scroll", False) or child.has_css_class("continue-watching-scroll"):
                if existing_scroll is None:
                    existing_scroll = child
                else:
                    extra_scrolls.append(child)
            child = next_child
            
        # Clean up any duplicate widgets that may have accumulated
        for h in extra_headers:
            target_box.remove(h)
        for s in extra_scrolls:
            target_box.remove(s)
            
        if not display_cw_items:
            if existing_header and existing_header.get_parent() == target_box:
                target_box.remove(existing_header)
            if existing_scroll and existing_scroll.get_parent() == target_box:
                target_box.remove(existing_scroll)
            first_c = _first_feed_child(target_box)
            if first_c and first_c.has_css_class("discover-section-header"):
                first_c.add_css_class("first-section-header")
            debug_log("_update_continue_watching_section DONE (no items to display)")
            return

        new_cw_ids = [str(item.get("id") or item.get("imdb_id")) + ":" + str(item.get("last_watched", 0)) for item in display_cw_items]
        # Rebuild when the poster card style changed (size, labels), not only the width.
        from . import appearance
        cw_metrics = appearance.cw_card_metrics()
        cw_line_count = self._stacked_row_count(cw_rows, len(display_cw_items), cw_metrics[0])
        cw_layout = (card_width, cw_metrics, cw_line_count)
        if (
            existing_scroll
            and getattr(existing_scroll, "_cw_item_ids", None) == new_cw_ids
            and getattr(existing_scroll, "_cw_card_width", None) == cw_layout
            and existing_scroll.get_child()
        ):
            debug_log("_update_continue_watching_section SKIPPED (already rendered matching cw_item_ids)")
            return
            
        if not existing_header:
            cw_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            cw_header.add_css_class("discover-section-header")
            cw_header.add_css_class("continue-watching-header")
            cw_header.add_css_class("first-section-header")
            cw_header._is_cw_header = True
            
            lbl = Gtk.Label(label=_("Continue Watching"), halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
            lbl.add_css_class("discover-section-title")
            cw_header.append(lbl)
            
            see_all_btn = Gtk.Button(label=_("See All"))
            see_all_btn.add_css_class("discover-see-all-btn")
            see_all_btn.add_css_class("flat")
            see_all_btn.set_halign(Gtk.Align.END)
            see_all_btn.set_valign(Gtk.Align.CENTER)
            see_all_btn.set_hexpand(True)
            see_all_btn.connect("clicked", lambda *a: self._open_continue_watching_grid())
            cw_header.append(see_all_btn)
            
            first_c = _first_feed_child(target_box)
            if first_c and first_c.has_css_class("first-section-header"):
                first_c.remove_css_class("first-section-header")
            # Continue Watching sits right under the hero banner, if any.
            hero = getattr(target_box, "_home_hero", None)
            if hero is not None and hero.get_parent() is target_box:
                target_box.insert_child_after(cw_header, hero)
            else:
                target_box.prepend(cw_header)
            existing_header = cw_header
        else:
            cw_header = existing_header
            cw_header.add_css_class("continue-watching-header")
            cw_header.add_css_class("first-section-header")
            cw_header._is_cw_header = True

        if not existing_scroll:
            cw_scroll = Gtk.ScrolledWindow()
            cw_scroll.set_hexpand(True)
            cw_scroll.add_css_class("discover-row-scroll")
            cw_container = _wrap_horizontal_carousel(cw_scroll)
            cw_container.add_css_class("continue-watching-scroll")
            cw_container._is_cw_scroll = True
            target_box.insert_child_after(cw_container, cw_header)
            existing_scroll = cw_container
        else:
            cw_container = existing_scroll
            cw_scroll = (
                cw_container.get_child()
                if isinstance(cw_container, Gtk.Overlay)
                else cw_container
            )
            cw_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
            h_sb = cw_scroll.get_hscrollbar()
            if h_sb:
                h_sb.set_visible(False)
            cw_container.add_css_class("continue-watching-scroll")
            cw_container._is_cw_scroll = True

        cw_container._cw_item_ids = new_cw_ids
        cw_container._cw_card_width = cw_layout
        cw_scroll._cw_item_ids = new_cw_ids
        cw_scroll._cw_card_width = cw_layout
        cw_row = _new_card_row(cw_rows, cw_line_count)
        cw_scroll.set_child(cw_row)
        
        # Populate Continue Watching cards
        for item in display_cw_items:
            card = ContinueWatchingWidget(
                item, 
                self._on_movie_clicked,
                on_remove_clicked=self._on_remove_continue_watching,
                on_play_clicked=self._on_continue_watching_clicked
            )
            card._is_cw_card = True
            card.set_hexpand(False)
            self._fit_discover_row_card(card)
            card.set_visible(self._discover_result_matches_item(item))
            _append_row_card(cw_row, card)

        page = self.details_box.get_first_child() if hasattr(self, "details_box") else None
        if page and hasattr(page, "update_continue_btn"):
            page.update_continue_btn()
        debug_log("_update_continue_watching_section DONE")

        # The first call can happen before the window receives its final
        # monitor-sized allocation. Rebuild once after presentation so Home
        # uses the actual viewport width.
        if not getattr(self, "_cw_initial_layout_check_scheduled", False):
            self._cw_initial_layout_check_scheduled = True

            def _refresh_cw_layout():
                if (
                    hasattr(self, "category_btn_stack")
                    and self.category_btn_stack.get_visible_child_name() == "home"
                ):
                    self._update_continue_watching_section()
                return False

            GLib.timeout_add(750, _refresh_cw_layout)
