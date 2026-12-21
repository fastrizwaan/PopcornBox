# window_discover_search.py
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

"""Narrowing Discover's results: the results search, the quick filter, the search-people toggle, result ordering and the empty state."""

from gettext import gettext as _
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from . import i18n
from .window_common import _extract_active_discover_query


def restore_flowbox_grid_layout(flowbox):
    """Put back the card grid layout an empty-state message replaced."""
    layout = getattr(flowbox, "_empty_layout", None)
    if isinstance(layout, tuple) and len(layout) == 3:
        flowbox._empty_layout = None
        halign, per_line, homogeneous = layout
        flowbox.set_halign(halign)
        flowbox.set_max_children_per_line(per_line)
        flowbox.set_homogeneous(homogeneous)


class DiscoverResultsSearchMixin:
    """Narrowing Discover's results: the results search, the quick filter, the search-people toggle, result ordering and the empty state."""

    def _add_search_people_toggle(self):
        """A toggle beside the search entry: whether a search also lists the
        people its words name (actors, directors) as cards before the titles.
        Saved as the search_people preference."""
        from . import app_prefs
        entry = getattr(self, "discover_search_entry", None)
        holder = entry.get_parent() if entry is not None else None
        box = holder.get_parent() if holder is not None else None
        if box is None or getattr(self, "search_people_btn", None) is not None:
            return
        btn = Gtk.ToggleButton(icon_name="avatar-default-symbolic")
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_can_focus(False)
        btn.add_css_class("flat")
        btn.add_css_class("circular")
        btn.set_active(bool(app_prefs.get("search_people")))
        self._sync_search_people_tooltip(btn)
        btn.connect("toggled", self._on_search_people_toggled)
        box.insert_child_after(btn, holder)
        self.search_people_btn = btn

    def _sync_search_people_tooltip(self, btn):
        btn.set_tooltip_text(_("People in results: on") if btn.get_active()
                             else _("People in results: off"))

    def _on_search_people_toggled(self, btn):
        from . import app_prefs
        app_prefs.set("search_people", bool(btn.get_active()))
        self._sync_search_people_tooltip(btn)
        flowbox = getattr(self, "unique_flowbox", None)
        if not btn.get_active():
            # Take the people already shown away now.
            child = flowbox.get_first_child() if flowbox is not None else None
            while child is not None:
                nxt = child.get_next_sibling()
                card = child.get_child() if hasattr(child, "get_child") else child
                if getattr(card, "_is_person_search_card", False):
                    flowbox.remove(child)
                child = nxt
            if flowbox is not None:
                GLib.idle_add(self._update_flowbox_empty_state, flowbox)
        else:
            query = _extract_active_discover_query(self)
            if query and flowbox is not None and hasattr(self, "_start_person_card_search"):
                from . import tmdb_helper
                if not tmdb_helper.parse_direct_id_query(query):
                    self._start_person_card_search(query)

    def _set_discover_results_search_visible(self, visible):
        self._set_discover_search_row_shown(visible)
        if not visible:
            # Navigation closed the search row: drop search mode without
            # restoring anything, and turn both toggles off quietly.
            self._discover_search_restore = None
            self._set_header_search_active(False)
            self._syncing_discover_filter_btn = True
            try:
                button = getattr(self, "discover_search_btn", None)
                if button and hasattr(button, "get_active") and button.get_active():
                    button.set_active(False)
                if button and hasattr(button, "set_visible"):
                    button.set_visible(True)
            finally:
                self._syncing_discover_filter_btn = False
            quick = getattr(self, "discover_quick_filter_entry", None)
            if quick is not None and hasattr(quick, "set_visible"):
                quick.set_visible(False)
            if getattr(self, "_discover_search_debounce_timer", None):
                GLib.source_remove(self._discover_search_debounce_timer)
                self._discover_search_debounce_timer = None
            self._clear_discover_search_on_filter_change()
            self._clear_discover_quick_filter()
            if getattr(self, "_discover_search_standalone", False):
                # The row was shown without the dropdowns: collapse it. The
                # dropdown row comes back the next time the revealer opens.
                self._discover_search_standalone = False
                revealer = getattr(self, "discover_options_revealer", None)
                if revealer is not None and hasattr(revealer, "set_reveal_child"):
                    revealer.set_reveal_child(False)

    def _create_empty_filter_box(self, message):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box._is_empty_box = True
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_top(60)
        box.add_css_class("dim-label")

        lbl = Gtk.Label(label=message)
        lbl.add_css_class("title-3")
        box.append(lbl)

        active_q = _extract_active_discover_query(self)
        if DiscoverResultsSearchMixin._discover_quick_filter_text(self):
            clear_btn = Gtk.Button(label=_("Clear Filter"))
            clear_btn.set_halign(Gtk.Align.CENTER)
            clear_btn.add_css_class("suggested-action")
            clear_btn.add_css_class("pill")
            clear_btn.connect("clicked", lambda _b: self._clear_discover_quick_filter())
            box.append(clear_btn)
        elif active_q:
            clear_btn = Gtk.Button(label=_("Clear Search Filter"))
            clear_btn.set_halign(Gtk.Align.CENTER)
            clear_btn.add_css_class("suggested-action")
            clear_btn.add_css_class("pill")
            def _on_clear_clicked(_btn):
                self._clear_discover_search_on_filter_change()
                self._set_discover_results_search_visible(False)
                self._on_discover_results_search_changed()
                self.reload_catalog_grid()
            clear_btn.connect("clicked", _on_clear_clicked)
            box.append(clear_btn)
        else:
            reset_btn = Gtk.Button(label=_("Reset Filters"))
            reset_btn.set_halign(Gtk.Align.CENTER)
            reset_btn.add_css_class("suggested-action")
            reset_btn.add_css_class("pill")
            def _on_reset_clicked(_btn):
                self._reset_discover_filters()
            reset_btn.connect("clicked", _on_reset_clicked)
            box.append(reset_btn)
        return box

    def _update_flowbox_empty_state(self, flowbox):
        if not flowbox:
            return
        has_visible_cards = False
        empty_box = None
        ch = flowbox.get_first_child()
        while ch is not None:
            widget = ch.get_child() if hasattr(ch, "get_child") else ch
            if widget is not None and getattr(widget, "_is_empty_box", False):
                empty_box = ch
            elif ch.get_child_visible():
                has_visible_cards = True
            ch = ch.get_next_sibling()

        if has_visible_cards:
            if empty_box is not None:
                flowbox.remove(empty_box)
            restore_flowbox_grid_layout(flowbox)
        else:
            is_fetching = False
            if flowbox == getattr(self, "unique_flowbox", None):
                is_fetching = getattr(self, "is_fetching_unique", False)
            elif flowbox == getattr(self, "content_flowbox", None):
                is_fetching = getattr(self, "is_fetching_content", False)

            if not is_fetching:
                active_q = _extract_active_discover_query(self)
                cur_genre = getattr(self, "current_genre", None)
                if cur_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
                    cur_genre = None
                quick_q = DiscoverResultsSearchMixin._discover_quick_filter_text(self)
                if quick_q:
                    msg = _("No results matching filter '{query}'.").format(query=quick_q)
                elif active_q and cur_genre:
                    msg = _("No {genre} items matching '{query}'.").format(genre=i18n.display(cur_genre), query=active_q)
                elif active_q:
                    msg = _("No items matching '{query}'.").format(query=active_q)
                elif getattr(self, "current_language", None):
                    msg = _("No items found for this language.")
                elif getattr(self, "current_country", None):
                    msg = _("No items found for this country.")
                elif cur_genre:
                    msg = _("No items found for this genre.")
                elif getattr(self, "current_year", None):
                    msg = _("No items found for this year.")
                else:
                    msg = _("No items found for this filter.")
                if empty_box is not None:
                    flowbox.remove(empty_box)
                new_empty = DiscoverResultsSearchMixin._create_empty_filter_box(self, msg)
                # The centred grid keeps a width of its own, so the message
                # sat in its first column, left of centre. While it is the
                # only thing shown the grid spans the view in a single column
                # (cards put the grid back, below).
                if not getattr(flowbox, "_empty_layout", None):
                    flowbox._empty_layout = (
                        flowbox.get_halign(), flowbox.get_max_children_per_line(),
                        flowbox.get_homogeneous())
                flowbox.set_halign(Gtk.Align.FILL)
                flowbox.set_max_children_per_line(1)
                flowbox.set_homogeneous(True)
                flowbox.append(new_empty)

    def _on_discover_results_search_changed(self, *_args):
        for flowbox_name in ("content_flowbox", "unique_flowbox"):
            flowbox = getattr(self, flowbox_name, None)
            if flowbox and hasattr(flowbox, "invalidate_filter"):
                flowbox.invalidate_filter()
                GLib.idle_add(self._update_flowbox_empty_state, flowbox)

        # Home/Discover rows use Gtk.Box rather than FlowBox, so they need
        # the same query applied directly to their MovieWidget children.
        root = getattr(self, "discover_box", None)
        if root is not None:
            active_q = _extract_active_discover_query(self)
            quick_q = DiscoverResultsSearchMixin._discover_quick_filter_text(self)
            filtering = bool(active_q or quick_q)
            pending = [root]
            while pending:
                widget = pending.pop()
                item = getattr(widget, "movie_data", None)
                if not isinstance(item, dict) and getattr(widget, "_is_cw_card", False):
                    item = getattr(widget, "item_data", None)
                if isinstance(item, dict) and hasattr(widget, "set_visible"):
                    widget.set_visible(self._discover_result_matches_item(item))
                if hasattr(widget, "get_first_child"):
                    child = widget.get_first_child()
                    while child is not None:
                        pending.append(child)
                        child = child.get_next_sibling()

            # Update slot visibility so empty rows don't display disconnected headers
            any_slot_visible = False
            slot = root.get_first_child()
            while slot is not None:
                if getattr(slot, "_is_home_hero", False):
                    slot.set_visible(not filtering)
                    slot = slot.get_next_sibling()
                    continue
                if getattr(slot, "_is_empty_box", False):
                    slot = slot.get_next_sibling()
                    continue
                if hasattr(slot, "set_visible") and hasattr(slot, "get_first_child"):
                    if not filtering:
                        slot.set_visible(True)
                        any_slot_visible = True
                    else:
                        cards = []
                        sub_pending = [slot]
                        while sub_pending:
                            w = sub_pending.pop()
                            if isinstance(getattr(w, "movie_data", None), dict):
                                cards.append(w)
                            elif hasattr(w, "get_first_child"):
                                ch = w.get_first_child()
                                while ch is not None:
                                    sub_pending.append(ch)
                                    ch = ch.get_next_sibling()
                        if cards:
                            has_vis = any(c.get_visible() for c in cards)
                            slot.set_visible(has_vis)
                            if has_vis:
                                any_slot_visible = True
                slot = slot.get_next_sibling()

            # Continue Watching is a header + carousel pair rather than a row
            # slot; show both only while one of its cards matches.
            cw_header = cw_scroll = None
            child = root.get_first_child()
            while child is not None:
                if getattr(child, "_is_cw_header", False):
                    cw_header = child
                elif getattr(child, "_is_cw_scroll", False):
                    cw_scroll = child
                child = child.get_next_sibling()
            if cw_scroll is not None:
                cw_visible = True
                if filtering:
                    cw_visible = False
                    sub_pending = [cw_scroll]
                    while sub_pending and not cw_visible:
                        w = sub_pending.pop()
                        if getattr(w, "_is_cw_card", False):
                            cw_visible = w.get_visible()
                        elif hasattr(w, "get_first_child"):
                            ch = w.get_first_child()
                            while ch is not None:
                                sub_pending.append(ch)
                                ch = ch.get_next_sibling()
                cw_scroll.set_visible(cw_visible)
                if cw_header is not None:
                    cw_header.set_visible(cw_visible)
                if cw_visible:
                    any_slot_visible = True

            empty_banner = getattr(root, "_discover_empty_banner", None)
            if not any_slot_visible and filtering:
                if not empty_banner or empty_banner.get_parent() != root:
                    msg = _("No items matching '{query}'.").format(query=quick_q or active_q)
                    empty_banner = self._create_empty_filter_box(msg)
                    root._discover_empty_banner = empty_banner
                    root.append(empty_banner)
            else:
                if empty_banner and empty_banner.get_parent() == root:
                    root.remove(empty_banner)
                    root._discover_empty_banner = None

    def _discover_result_search_query(self):
        if self._discover_search_row_open() is False:
            return ""
        entry = getattr(self, "discover_search_entry", None)
        if entry is not None and hasattr(entry, "get_text"):
            try:
                txt = entry.get_text()
                if isinstance(txt, str):
                    return txt.strip().casefold()
            except Exception:
                pass
        return ""

    def _is_discover_search_title_only(self) -> bool:
        # "Search PopcornBox..." always searches titles; the quick filter
        # beside it is what matches descriptions, dates and genres.
        return True

    def _get_active_discover_search_query(self) -> str:
        return _extract_active_discover_query(self)

    def _discover_quick_filter_text(self) -> str:
        """Text of the local quick filter shown beside the Discover search."""
        if self._discover_search_row_open() is False:
            return ""
        entry = getattr(self, "discover_quick_filter_entry", None)
        if entry is not None and hasattr(entry, "get_text"):
            try:
                txt = entry.get_text()
                if isinstance(txt, str):
                    return txt.strip().casefold()
            except Exception:
                pass
        return ""

    @staticmethod
    def _discover_quick_filter_matches(item, text) -> bool:
        """Substring match of the quick filter on title, description, date and genre."""
        if not text:
            return True
        if not isinstance(item, dict):
            return False
        parts = []
        for key in (
            "title", "name", "original_title", "original_name",
            "description", "overview",
            "year", "releaseInfo", "released", "release_date", "first_air_date", "air_date", "date",
            "genres", "genre",
        ):
            val = item.get(key)
            if isinstance(val, (list, tuple, set)):
                parts.append(" ".join(str(x.get("name", "")) if isinstance(x, dict) else str(x) for x in val if x))
            elif val:
                parts.append(str(val))
        return text in " ".join(parts).casefold()

    def _on_discover_quick_filter_changed(self, entry):
        has_text = bool(entry.get_text()) if hasattr(entry, "get_text") else False
        if hasattr(entry, "set_icon_from_icon_name"):
            entry.set_icon_from_icon_name(
                Gtk.EntryIconPosition.SECONDARY, "edit-clear-symbolic" if has_text else None
            )
        # Local only: re-run the visibility filter on the cards already loaded.
        self._on_discover_results_search_changed()

    def _on_discover_quick_filter_icon_release(self, entry, icon_pos):
        if icon_pos == Gtk.EntryIconPosition.SECONDARY:
            entry.set_text("")
        elif icon_pos == Gtk.EntryIconPosition.PRIMARY:
            # The filter icon inside the entry collapses it back to the button.
            button = getattr(self, "discover_search_btn", None)
            if button is not None and button.get_active():
                button.set_active(False)

    def _clear_discover_quick_filter(self):
        entry = getattr(self, "discover_quick_filter_entry", None)
        if entry is not None and hasattr(entry, "get_text") and entry.get_text():
            entry.set_text("")

    def _discover_result_matches_item(self, item):
        quick_q = DiscoverResultsSearchMixin._discover_quick_filter_text(self)
        if quick_q and not DiscoverResultsSearchMixin._discover_quick_filter_matches(item, quick_q):
            return False
        query = _extract_active_discover_query(self)
        if not query:
            return True
        if not isinstance(item, dict):
            return False
        # Found by id, or as the work of the person searched for: the query
        # need not appear in the title.
        hit_ids = getattr(self, "_unique_search_hit_ids", None)
        if hit_ids and item.get("id") in hit_ids:
            return True

        if self._is_discover_search_title_only():
            parts = []
            for key in ("title", "name"):
                val = item.get(key)
                if val:
                    parts.append(str(val))
            searchable = " ".join(parts)
            return query.casefold() in searchable.casefold()

        parts = []
        for key in ("title", "name", "description", "overview", "genres", "catalog_name", "addon_name", "year", "releaseInfo"):
            val = item.get(key)
            if isinstance(val, (list, tuple, set)):
                parts.append(" ".join(str(x) for x in val if x))
            elif val:
                parts.append(str(val))
        searchable = " ".join(parts)
        return query.casefold() in searchable.casefold()

    def _discover_result_filter(self, flowbox_child, _user_data=None):
        widget = flowbox_child.get_child() if hasattr(flowbox_child, "get_child") else flowbox_child
        if widget is not None:
            if getattr(widget, "_is_empty_box", False) or (hasattr(widget, "has_css_class") and widget.has_css_class("dim-label")):
                return True
        item = getattr(widget, "movie_data", None)
        if item is None:
            item = getattr(widget, "item_data", None)
        if (
            isinstance(item, dict)
            and flowbox_child.get_parent() is getattr(self, "unique_flowbox", None)
            and item.get("id") in getattr(self, "_unique_hidden_ids", ())
        ):
            return False
        return self._discover_result_matches_item(item)

    def _discover_flowbox_sort_func(self, child1, child2, _user_data=None):
        w1 = child1.get_child() if hasattr(child1, "get_child") else child1
        w2 = child2.get_child() if hasattr(child2, "get_child") else child2
        if getattr(w1, "_is_empty_box", False):
            return 1
        if getattr(w2, "_is_empty_box", False):
            return -1
        idx1 = getattr(w1, "_load_index", getattr(child1, "_load_index", 0))
        idx2 = getattr(w2, "_load_index", getattr(child2, "_load_index", 0))
        if idx1 != idx2:
            return -1 if idx1 < idx2 else 1
        return 0
