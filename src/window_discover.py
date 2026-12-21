# window_discover.py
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

"""The Home/Discover feed: refreshing the page, cached views and prewarming them, scrolling for more, and the row helpers the feed modules share."""

import gi
from gettext import gettext as _
import time
from .loading_spinner import LoadingSpinner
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
    _is_event_set,
    _extract_active_discover_query,
)
from . import window_discover_dropdowns


def _strip_catalog_type_suffix(title, type_display):
    """Drop a trailing " - Movies" / " (Movies)" type suffix from a row title."""
    for suffix in (f" - {type_display}", f" ({type_display})"):
        if type_display and title.endswith(suffix) and len(title) > len(suffix):
            return title[: -len(suffix)]
    return title


def _first_feed_child(box):
    """First child of a Home/Discover box, skipping the hero banner and the
    loading spinner."""
    child = box.get_first_child() if box is not None else None
    while child is not None and (getattr(child, "_is_home_hero", False)
                                 or getattr(child, "_is_loading_placeholder", False)):
        child = child.get_next_sibling()
    return child


def _natural_height(widget, width):
    if widget is None or not widget.get_visible():
        return 0
    return widget.measure(Gtk.Orientation.VERTICAL, width)[1]


def _stacked_rows_extra_height(widget, width):
    """Height a section gains from stacked rows (Continue Watching / Catalog
    Rows above 1): every line after the first, with the gaps between them."""
    pending = [widget] if widget is not None else []
    while pending:
        w = pending.pop()
        lines = getattr(w, "_row_lines", None)
        if lines:
            shown = [line for line in lines if line.get_visible()]
            extra = sum(_natural_height(line, width) for line in shown[1:])
            return extra + w.get_spacing() * max(0, len(shown) - 1)
        child = w.get_first_child()
        while child is not None:
            pending.append(child)
            child = child.get_next_sibling()
    return 0


def home_hero_target_height(box, hero, page_height, minimum, maximum, bottom_pad, fallback_below=0):
    """Hero height so hero + the section below it + ``bottom_pad`` fill
    ``page_height``; None while that section has not been built yet, unless
    ``fallback_below`` (its height last time) stands in for it."""
    if page_height <= 0:
        return None
    width = box.get_width() or -1
    below = hero.get_next_sibling()
    below_h = 0
    if getattr(below, "_is_cw_header", False):
        # Continue Watching is a header + carousel pair.
        cw = below.get_next_sibling()
        below_h = _natural_height(below, width) + _natural_height(cw, width) - _stacked_rows_extra_height(cw, width)
    elif getattr(below, "_is_catalog_row", False):
        below_h = _natural_height(below, width) - _stacked_rows_extra_height(below, width)
    if below_h <= 0:
        below_h = int(fallback_below or 0)
    if below_h <= 0:
        return None
    hero_extra = hero.get_margin_top() + hero.get_margin_bottom() + box.get_margin_top()
    target = page_height - below_h - bottom_pad - hero_extra
    return max(minimum, min(maximum, int(target)))


def _row_cards(row):
    """MovieWidget children of a row box, in order (column by column when the
    row is stacked into several lines, see _new_card_row)."""
    lines = getattr(row, "_row_lines", None)
    if lines:
        per_line = [_row_cards(line) for line in lines]
        return [
            line_cards[i]
            for i in range(max((len(c) for c in per_line), default=0))
            for line_cards in per_line
            if i < len(line_cards)
        ]
    cards = []
    child = row.get_first_child()
    while child is not None:
        if isinstance(getattr(child, "movie_data", None), dict):
            cards.append(child)
        child = child.get_next_sibling()
    return cards


def _new_card_row(max_rows=1, rows=None):
    """A Home/Discover card row: one horizontal box, or with ``max_rows`` > 1
    a stack of that many lines scrolling together, ``rows`` of them in use
    (the rest hidden until a wider/narrower window needs them, see
    _reflow_card_row). Add cards with _append_row_card."""
    from . import appearance
    try:
        max_rows = max(1, int(max_rows))
    except (TypeError, ValueError):
        max_rows = 1
    if max_rows == 1:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=appearance.CARD_GAP)
    else:
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=appearance.CARD_GAP)
        row._row_lines = []
        for _i in range(max_rows):
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=appearance.CARD_GAP)
            row.append(line)
            row._row_lines.append(line)
        row._row_next = 0
        _set_active_lines(row, max_rows if rows is None else rows)
    row.add_css_class("discover-row-box")
    return row


def _set_active_lines(row, rows):
    try:
        rows = int(rows)
    except (TypeError, ValueError):
        rows = len(row._row_lines)
    row._row_active = max(1, min(len(row._row_lines), rows))
    for i, line in enumerate(row._row_lines):
        line.set_visible(i < row._row_active)


def _append_row_card(row, card):
    """Add a card to a row from _new_card_row. Stacked rows fill column by
    column (1 above 2, then 3 above 4...), so the first columns hold the
    catalog's first titles."""
    lines = getattr(row, "_row_lines", None)
    if not lines:
        row.append(card)
        return
    lines[row._row_next % row._row_active].append(card)
    row._row_next += 1


def _reflow_card_row(row, rows):
    """Lay a stacked row's cards out again over ``rows`` lines, same order.
    Returns True when it changed."""
    lines = getattr(row, "_row_lines", None)
    if not lines:
        return False
    rows = max(1, min(len(lines), int(rows)))
    if rows == getattr(row, "_row_active", None):
        return False
    cards = _row_cards(row)
    for card in cards:
        parent = card.get_parent()
        if parent is not None:
            parent.remove(card)
    _set_active_lines(row, rows)
    row._row_next = 0
    for card in cards:
        _append_row_card(row, card)
    return True


def user_catalog_rankers():
    """(is_hidden, catalog_rank, addon_rank) from Preferences for catalog rows.

    Only real catalog rows (addon catalogs and the built-in TMDb rows) are
    user-orderable. Local-cache, country and network rows always lead once an
    order exists, because Discover loads rows in lazy batches of four and
    burying them means they never load. Each rank is constant while its
    preference is empty, so the default order is exactly the historic one.
    """
    from . import app_prefs
    catalog_order = {k: i for i, k in enumerate(app_prefs.get("catalog_order"))}
    hidden = set(app_prefs.get("hidden_catalogs"))
    addon_ranks = app_prefs.addon_rank_map()

    def orderable(row):
        return row.get("_source") in (None, "tmdb_catalog")

    def key(row):
        return app_prefs.catalog_row_key(
            row.get("manifest_url"), row.get("catalog_id"),
            row.get("raw_type") or row.get("media_type"))

    def is_hidden(row):
        return bool(hidden) and orderable(row) and key(row) in hidden

    def catalog_rank(row):
        if not catalog_order:
            return 0
        if not orderable(row):
            return -1
        return catalog_order.get(key(row), len(catalog_order))

    def addon_rank(row):
        if not addon_ranks:
            return 0
        if not orderable(row):
            return -(len(addon_ranks) + 1)
        return -addon_ranks.get(row.get("manifest_url") or "", 0)

    return is_hidden, catalog_rank, addon_rank

class DiscoverFeedMixin:
    """The Home/Discover feed: refreshing the page, cached views and prewarming them, scrolling for more, and the row helpers the feed modules share."""

    def _get_discover_view_key(self):
        cat_btn = "home"
        if hasattr(self, "category_btn_stack") and hasattr(self.category_btn_stack, "get_visible_child_name"):
            cat_btn = self.category_btn_stack.get_visible_child_name() or "home"
        cur_lang = getattr(self, "current_language", None)
        if not isinstance(cur_lang, str) or cur_lang in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            cur_lang = None
        cur_country = getattr(self, "current_country", None)
        if not isinstance(cur_country, str) or cur_country in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            cur_country = None
        cur_network = getattr(self, "current_network", None)
        if not isinstance(cur_network, str) or cur_network in ("All Networks", _("All Networks"), "Network", _("Network"), "All"):
            cur_network = None
        cur_genre = getattr(self, "current_genre", None)
        if not isinstance(cur_genre, str) or cur_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
            cur_genre = None
        cur_year = getattr(self, "current_year", None)
        if not isinstance(cur_year, (str, int)) or str(cur_year) in ("All Years", _("All Years"), "Year", _("Year"), "All"):
            cur_year = None
        cur_sort = getattr(self, "current_sort", "Popular")
        if not isinstance(cur_sort, str):
            cur_sort = "Popular"
        addon_part = getattr(self, '_current_discover_addon', None) or 'all'
        if addon_part == 'all' and window_discover_dropdowns.DiscoverDropdownsMixin._discover_providers_only(self):
            addon_part = 'providers'
        key = f"{cat_btn}|{getattr(self, '_current_discover_type', 'all')}|{addon_part}|{cur_genre or 'all'}|{cur_year or 'all'}|{cur_lang or 'all'}|{cur_country or 'all'}|{cur_network or 'all'}|{cur_sort}"
        return key

    def _is_home_category(self) -> bool:
        stack = getattr(self, "category_btn_stack", None)
        if stack is None or not hasattr(stack, "get_visible_child_name"):
            return False
        return stack.get_visible_child_name() == "home"

    def _refresh_discover_page(self, filter_media_type=None, filter_addon_url=None, custom_title=None, force_refresh=False):
        debug_log(f"_refresh_discover_page START (media_type={filter_media_type}, addon={filter_addon_url}, force={force_refresh})")
        active_q = _extract_active_discover_query(self)
        if active_q:
            if DiscoverFeedMixin._is_home_category(self):
                self._search_originated_from_discover = True
                self._search_originated_from_home = True
            if hasattr(self, "library_stack"):
                self.library_stack.set_visible_child_name("unique")
            self._refresh_unique_combined_view()
            return
        from . import database

        home_source = None
        if (DiscoverFeedMixin._is_home_category(self) and (filter_media_type or "all") == "all"
                and hasattr(self, "_home_source_url")):
            # Home filled from the source chosen in its header title menu.
            home_source = self._home_source_url()
            if home_source and not filter_addon_url:
                filter_addon_url = home_source
        self._home_source_active = bool(home_source) and filter_addon_url == home_source

        self._current_discover_type = filter_media_type or "all"
        self._current_discover_addon = filter_addon_url

        view_key = self._get_discover_view_key()
        if not force_refresh and getattr(self, "_active_discover_view_key", None) == view_key:
            if getattr(self, "_discover_is_loading_rows", False):
                debug_log(f"_refresh_discover_page IGNORED: view '{view_key}' is already actively loading")
                return
        
        # Increment request ID to cancel any pending background loaders from previous tab
        self.discover_request_id = getattr(self, "discover_request_id", 0) + 1
        req_id = self.discover_request_id
        self._active_discover_view_key = view_key
        self._discover_is_loading_rows = False
        self._discover_auto_fill_count = 0
        self._discover_empty_batches = 0
        self._cancel_discover_batch_timer()
        if hasattr(self, "_discover_abort_event") and self._discover_abort_event:
            self._discover_abort_event.set()
        self._discover_abort_event = threading.Event()
        if hasattr(self, "_discover_active_pool") and self._discover_active_pool:
            try:
                self._discover_active_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._discover_active_pool = None
        
        if not hasattr(self, "_discover_views"):
            self._discover_views = {}

        is_home = (getattr(self, "category_btn_stack", None) and hasattr(self.category_btn_stack, "get_visible_child_name") and self.category_btn_stack.get_visible_child_name() == "home")
        cur_lang = getattr(self, "current_language", None)
        if not isinstance(cur_lang, str) or cur_lang in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            cur_lang = None
        cur_country = getattr(self, "current_country", None)
        if not isinstance(cur_country, str) or cur_country in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            cur_country = None
        cur_network = getattr(self, "current_network", None)
        if not isinstance(cur_network, str) or cur_network in ("All Networks", _("All Networks"), "Network", _("Network"), "All"):
            cur_network = None
        cur_genre = getattr(self, "current_genre", None)
        if not isinstance(cur_genre, str) or cur_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
            cur_genre = None
        
        # 1. Instant cache hit: Switch visible view immediately with zero refetch
        if hasattr(self, "_discover_views") and view_key in self._discover_views:
            _created_at = self._discover_views[view_key].get("created_at", 0)
            if _created_at and (time.time() - _created_at) >= 24 * 3600:
                self._discover_views.pop(view_key, None)

        if not force_refresh and view_key in self._discover_views:
            view_data = self._discover_views[view_key]
            from .window_discover_batches import DiscoverBatchesMixin
            DiscoverBatchesMixin._requeue_lost_discover_rows(self, view_data)
            target_box = view_data.get("box")

            rendered_rows = 0
            if target_box:
                c = target_box.get_first_child()
                while c:
                    if getattr(c, "_is_catalog_row", False):
                        rendered_rows += 1
                    c = c.get_next_sibling()

            has_valid_content = bool(target_box and _first_feed_child(target_box) and getattr(target_box, "_has_empty_label", False) is not True)
            total_catalogs = len(view_data.get("catalog_list", []))
            if rendered_rows == 0 and total_catalogs > 0:
                view_data["next_row_index"] = 0

            if has_valid_content:
                debug_log(f"_refresh_discover_page INSTANT CACHE HIT for view '{view_key}' (rendered_rows={rendered_rows})")
                self._discover_catalog_list = view_data["catalog_list"]
                self._discover_next_row_index = view_data.get("next_row_index", 0)
                view_data["request_id"] = req_id
                
                if hasattr(self, "discover_scrolled") and self.discover_scrolled.get_child() != target_box:
                    self.discover_scrolled.set_child(target_box)
                self.discover_box = target_box
                # Left before its first load finished: show what is there and
                # let the rest load in place.
                self._reveal_discover_feed(target_box)
                self._sync_cards_in_container(target_box)
                self._on_discover_results_search_changed()
                
                if is_home and self._current_discover_type in ("all", "movie_series") and (not self._current_discover_addon or self._home_source_active) and not cur_genre and not cur_lang and not cur_country and not cur_network:
                    self._update_continue_watching_section()
                elif not is_home and isinstance(target_box, Gtk.Box):
                    # Ensure no continue watching widgets exist in non-home discover boxes
                    c = target_box.get_first_child()
                    while c:
                        nxt = c.get_next_sibling()
                        if getattr(c, "_is_cw_header", False) or c.has_css_class("continue-watching-header") or getattr(c, "_is_cw_scroll", False) or c.has_css_class("continue-watching-scroll"):
                            target_box.remove(c)
                        c = nxt
                    
                debug_log(f"_refresh_discover_page DONE (cache hit)")
                if self._discover_next_row_index < len(self._discover_catalog_list):
                    if not has_valid_content:
                        self._set_discover_spinner_active(True)
                    else:
                        self._set_discover_spinner_active(False)
                    def _resume_load():
                        if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(getattr(self, "_discover_abort_event", None)):
                            return False
                        if getattr(self, "_discover_is_loading_rows", False):
                            return False
                        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() != "library":
                            return False
                        if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "discover":
                            return False
                        current_cat = self.category_btn_stack.get_visible_child_name() if hasattr(self, "category_btn_stack") else None
                        if is_home and current_cat != "home":
                            return False
                        if not is_home and current_cat == "home":
                            return False
                        resume_batch = min(4, len(self._discover_catalog_list) - self._discover_next_row_index) if is_home else 4
                        self._load_next_discover_batch(req_id, batch_size=resume_batch)
                        return False
                    self._discover_batch_timer_id = GLib.timeout_add(40 if is_home else 30, _resume_load)
                else:
                    self._set_discover_spinner_active(False)
                return
            else:
                self._discover_views.pop(view_key, None)

        debug_log(f"_refresh_discover_page CACHE MISS for view '{view_key}', constructing new view")
        from .movie_widget import cancel_pending_image_downloads
        cancel_pending_image_downloads()
        
        new_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        # Same insets as Home everywhere: no gap under the floating header
        # (hero_header.py insets by its height), 8px at the bottom.
        new_box.set_margin_top(0)
        new_box.set_margin_bottom(8)
        # No side margin: rows scroll to the window edge; headers, rows and
        # the hero inset themselves by 12px (style.css / home_hero.py).
        new_box.set_margin_start(0)
        new_box.set_margin_end(0)
        
        if hasattr(self, "discover_scrolled"):
            self.discover_scrolled.set_child(new_box)
        self.discover_box = new_box
        
        # Continue Watching Section ONLY on Home feed when no filters are active
        if is_home and (not filter_media_type or filter_media_type in ("all", "movie_series")) and (not filter_addon_url or self._home_source_active) and not cur_genre and not cur_lang and not cur_country and not cur_network:
            # The hero banner is added by the first row that has backdrops.
            new_box._is_home_feed = True
            new_box._home_source = filter_addon_url if self._home_source_active else None
            self._update_continue_watching_section()

        # Setup Sequential Row Loading List
        self._discover_catalog_list = self._get_discover_catalog_list(filter_media_type=filter_media_type, filter_addon_url=filter_addon_url, force_refresh=force_refresh, is_home=is_home)
        if getattr(new_box, "_is_home_feed", False):
            self._seed_home_hero_from_cache(new_box)
        self._discover_next_row_index = 0
        self._discover_empty_batches = 0
        self._discover_auto_fill_count = 0
        self._discover_scroll_parked_rows = None
        self._discover_scroll_parked_upper = None

        if not self._discover_catalog_list:
            if filter_addon_url and getattr(self, "_discover_manifest_pending", None) == filter_addon_url:
                # The addon's manifest is being fetched in the background;
                # show a spinner rather than a premature "no catalogs" state.
                loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
                loading_box.set_valign(Gtk.Align.CENTER)
                loading_box.set_halign(Gtk.Align.CENTER)
                loading_box.set_margin_top(60)
                spinner = LoadingSpinner(spinning=True)
                loading_box.append(spinner)
                loading_lbl = Gtk.Label(label=_("Loading catalogs…"))
                loading_lbl.add_css_class("dim-label")
                loading_box.append(loading_lbl)
                new_box.append(loading_box)
                self._set_discover_spinner_active(False)
                debug_log(f"_refresh_discover_page waiting for manifest of {filter_addon_url}")
                return

            if filter_addon_url:
                self._current_discover_addon = None

            empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            empty_box.set_valign(Gtk.Align.CENTER)
            empty_box.set_halign(Gtk.Align.CENTER)
            empty_box.set_margin_top(60)

            if cur_lang:
                empty_lbl = Gtk.Label(label=_("No items found for this language."))
            elif cur_country:
                empty_lbl = Gtk.Label(label=_("No items found for this country."))
            elif cur_genre:
                empty_lbl = Gtk.Label(label=_("No items found for this genre."))
            elif getattr(self, "current_year", None):
                empty_lbl = Gtk.Label(label=_("No items found for this year."))
            elif filter_addon_url:
                empty_lbl = Gtk.Label(label=_("No catalogs available for this addon."))
            else:
                empty_lbl = Gtk.Label(label=_("No items found for this filter."))
            empty_lbl.add_css_class("title-3")
            empty_lbl.add_css_class("dim-label")
            empty_box.append(empty_lbl)

            reset_btn = Gtk.Button(label=_("Show All Catalogs"))
            reset_btn.add_css_class("pill")
            reset_btn.add_css_class("suggested-action")
            reset_btn.set_halign(Gtk.Align.CENTER)

            def _on_reset_clicked(_b):
                if hasattr(self, "_leave_home_source"):
                    self._leave_home_source()
                self._current_discover_addon = None
                self.current_genre = None
                self.current_year = None
                self.current_language = None
                self.current_country = None
                if hasattr(self, "_discover_catalog_list_cache"):
                    self._discover_catalog_list_cache.clear()
                if hasattr(self, "catalog_dropdown") and self.catalog_dropdown:
                    self._syncing_discover_toolbar = True
                    try:
                        self.catalog_dropdown.set_selected(0)
                    finally:
                        self._syncing_discover_toolbar = False
                if hasattr(self, "country_dropdown") and self.country_dropdown:
                    self._syncing_discover_toolbar = True
                    try:
                        self.country_dropdown.set_selected(0)
                    finally:
                        self._syncing_discover_toolbar = False
                if hasattr(self, "language_dropdown") and self.language_dropdown:
                    self._syncing_discover_toolbar = True
                    try:
                        self.language_dropdown.set_selected(0)
                    finally:
                        self._syncing_discover_toolbar = False
                self.current_sort = "Popular"
                self._sync_library_sort_dropdown_selection("Popular")
                self._sync_library_genre_dropdown_selection(None)
                self._refresh_discover_page(filter_media_type=self._current_discover_type or "all", filter_addon_url=None, force_refresh=True)

            reset_btn.connect("clicked", _on_reset_clicked)
            empty_box.append(reset_btn)

            new_box.append(empty_box)
            new_box._has_empty_label = True
            debug_log(f"_refresh_discover_page DONE (empty catalog list)")
            self._set_discover_spinner_active(False)
            return

        if "|q:" in view_key:
            # Keep only the latest Home search view; every keystroke would
            # otherwise leave a detached row box behind.
            for old_key in [k for k in self._discover_views if "|q:" in k and k != view_key]:
                self._discover_views.pop(old_key, None)
        self._discover_views[view_key] = {
            "box": new_box,
            "catalog_list": self._discover_catalog_list,
            "next_row_index": 0,
            "request_id": req_id,
            "created_at": time.time(),
        }
        
        # Keep Home responsive on slower machines: start with only a few rows and
        # let the paced background loader fill the rest while the user can browse.
        # Filtered Discover views keep their larger initial batch.
        initial_batch = min(4, len(self._discover_catalog_list)) if is_home else 6
        debug_log(f"_refresh_discover_page dispatching initial batch of {initial_batch} rows (req_id={req_id}, is_home={is_home})")
        self._set_discover_spinner_active(True)
        self._load_next_discover_batch(req_id, batch_size=initial_batch)
        debug_log(f"_refresh_discover_page DONE")

    def _on_discover_scroll(self, adj):
        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() != "library":
            return
        if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "discover":
            return
        target_box = getattr(self, "discover_box", None)
        if target_box is None or (hasattr(target_box, "get_mapped") and not target_box.get_mapped()):
            return
        val = adj.get_value()
        page_size = adj.get_page_size()
        upper = adj.get_upper()
        at_bottom = page_size > 0 and upper > page_size and val + page_size >= upper - 600

        parked_rows = getattr(self, "_discover_scroll_parked_rows", None)
        if parked_rows is not None:
            # Releasing the park needs a real change: more rows were consumed at
            # another offset, or the viewport grew because something appeared.
            if self._discover_next_row_index != parked_rows or upper > getattr(self, "_discover_scroll_parked_upper", 0) + 1:
                self._discover_scroll_parked_rows = None
                self._discover_scroll_parked_upper = None
            elif not at_bottom:
                self._discover_scroll_parked_rows = None
                self._discover_scroll_parked_upper = None
            else:
                self._set_discover_spinner_active(False)
                return

        if getattr(self, "_discover_is_loading_rows", False):
            return
        if not hasattr(self, "_discover_catalog_list"):
            return
        if self._discover_next_row_index >= len(self._discover_catalog_list) and at_bottom:
            # The catalog rows ran out. TMDb is the one source that can hand over
            # more results, so keep browsing its pages for this filter.
            if not self._queue_next_discover_tmdb_page():
                self._set_discover_spinner_active(False)
                return

        # Fetch next batch if user scrolled near the bottom; a row of cards is
        # taller than the 600px trigger band, so the growing viewport moves the
        # edge away and paces the batches itself.
        if at_bottom:
            debug_log(f"_on_discover_scroll TRIGGERING NEXT BATCH: val={val:.1f}, page_size={page_size:.1f}, upper={upper:.1f}")
            self._cancel_discover_batch_timer()
            self._load_next_discover_batch(getattr(self, "discover_request_id", 0), batch_size=4)

    def _queue_next_discover_tmdb_page(self, insert_at=None):
        """Append the next TMDb discover page as a row; True when one was queued.

        Provider rows are what they are, so a filter that outran them would
        otherwise stop at one page of results. Each extra page is a request per
        media type and is only spent when the user reaches the bottom, capped by
        tmdb_helper._MAX_DISCOVER_PAGES. `insert_at` places the page where the
        lazy loader is about to read next, which is how a network page takes the
        slot of provider rows that answered nothing.
        """
        rows = getattr(self, "_discover_catalog_list", None) or []
        tmdb_rows = [r for r in rows if r.get("_source") == "tmdb_country"]
        if not tmdb_rows or any(r.get("tmdb_exhausted") for r in tmdb_rows):
            if tmdb_rows:
                debug_log("discover TMDb browse finished", f"{len(tmdb_rows)} page(s) fetched")
            return False
        from . import tmdb_helper
        try:
            total_pages = max(int(r.get("tmdb_total_pages") or 0) for r in tmdb_rows)
        except (TypeError, ValueError):
            total_pages = 0
        if not total_pages:
            # A first page served from the 24 h cache never told us how deep this
            # filter goes, so browse to the cap and stop at the first empty page.
            total_pages = tmdb_helper._MAX_DISCOVER_PAGES
        next_page = len(tmdb_rows) + 1
        if total_pages < next_page:
            debug_log(f"discover TMDb browse finished", f"{len(tmdb_rows)} of {total_pages} page(s) fetched")
            return False
        page_row = dict(tmdb_rows[0])
        page_row["tmdb_page"] = next_page
        page_row["tmdb_total_pages"] = 0
        page_row.pop("tmdb_exhausted", None)
        base_title = str(tmdb_rows[0].get("title") or "More results")
        page_row["title"] = f"{base_title} · more" if next_page == 2 else f"{base_title} · more {next_page - 1}"
        page_row["catalog_name"] = page_row["title"]
        # Keep the new page adjacent to the pages it extends, and never ahead of
        # rows the lazy loader already rendered: insert_at is where loading is,
        # last_tmdb_idx + 1 is where the next page belongs in reading order.
        last_tmdb_idx = max(i for i, r in enumerate(rows) if r.get("_source") == "tmdb_country")
        if insert_at is None:
            position = len(rows)
        else:
            position = max(int(insert_at), last_tmdb_idx + 1)
        rows.insert(max(0, min(position, len(rows))), page_row)
        # Row titles double as GTK widget names, so keep them unique after the
        # list has already been built and de-duplicated.
        titles = [str(r.get("title") or "") for r in rows]
        if titles.count(page_row["title"]) > 1:
            page_row["title"] = f"{page_row['title']} ({titles.count(page_row['title'])})"
            page_row["catalog_name"] = page_row["title"]
        view_key = self._get_discover_view_key()
        if getattr(self, "_discover_views", None) and view_key in self._discover_views:
            self._discover_views[view_key]["catalog_list"] = rows
        debug_log(f"discover queued TMDb page {next_page}", f"TMDb reported {total_pages} pages")
        return True

    def _prewarm_discover_views(self):
        """Pre-fetch Movie, Series, and Anime discover catalog data in the background into SQLite cache."""
        # Addon changes can arrive in bursts; without this guard each one queues
        # a delayed worker that fetches the same uncached rows in parallel.
        if getattr(self, "_discover_prewarm_running", False):
            debug_log("_prewarm_discover_views already running, skipping duplicate")
            return
        self._discover_prewarm_running = True
        self._discover_prewarm_abort_event = threading.Event()
        abort_ev = self._discover_prewarm_abort_event
        debug_log("_prewarm_discover_views scheduling background prewarm thread")
        def bg_prewarm():
            import time
            import concurrent.futures
            for _ in range(15):
                if _is_event_set(abort_ev):
                    return
                time.sleep(0.1)  # Wait for initial app startup and UI rendering to complete
            if _is_event_set(abort_ev):
                return
            # GTK widgets may only be touched on the main thread: ask it, and
            # skip the prewarm if it is too busy to answer.
            on_home = {}
            answered = threading.Event()

            def _check_on_home():
                try:
                    on_home["ok"] = (
                        (not hasattr(self, "main_stack")
                         or self.main_stack.get_visible_child_name() == "library")
                        and (not hasattr(self, "category_btn_stack")
                             or self.category_btn_stack.get_visible_child_name() == "home")
                    )
                finally:
                    answered.set()
                return GLib.SOURCE_REMOVE

            GLib.idle_add(_check_on_home)
            if not answered.wait(5.0) or not on_home.get("ok"):
                return
            debug_log("bg_prewarm thread woke up after 1.5s delay")
            from . import api, database

            all_uncached = []
            for m_type in ["movie", "series", "anime"]:
                if _is_event_set(abort_ev):
                    return
                try:
                    cat_list = self._get_discover_catalog_list(filter_media_type=m_type)
                    if not cat_list:
                        continue
                    for row_info in cat_list[:4]:
                        if _is_event_set(abort_ev):
                            return
                        mt = row_info.get("media_type", m_type)
                        c_id = row_info.get("catalog_id")
                        m_url = row_info.get("manifest_url")
                        cache_key = f"discover:{m_url}:{c_id}:{mt}:row{DISCOVER_ROW_CARD_LIMIT}"
                        cached = database.get_cached_catalog(cache_key, max_age_hours=database.CATALOG_CACHE_HOURS)
                        if not cached:
                            cached = database.get_cached_catalog(cache_key.replace(f":row{DISCOVER_ROW_CARD_LIMIT}", ":row36"), max_age_hours=database.CATALOG_CACHE_HOURS)
                        if cached is None:
                            all_uncached.append((mt, c_id, m_url, cache_key))
                except Exception as e:
                    logger.debug(f"Prewarm error for {m_type}: {e}")

            if not all_uncached or _is_event_set(abort_ev):
                debug_log("bg_prewarm: All initial catalogs already cached, nothing to prewarm")
                return

            debug_log(f"bg_prewarm: Fetching {len(all_uncached)} uncached catalog rows")
            def _fetch_one(args):
                # Rows on screen first: the prewarm asks the same addon
                # hosts, whose request windows hold only a few at a time.
                waited = 0.0
                while getattr(self, "_discover_is_loading_rows", False) and waited < 30.0:
                    if _is_event_set(abort_ev):
                        return
                    time.sleep(0.25)
                    waited += 0.25
                if _is_event_set(abort_ev):
                    return
                mt, c_id, m_url, cache_key = args
                try:
                    items = api.fetch_items(media_type=mt, catalog_id=c_id, catalog_url=m_url, page=1, limit=DISCOVER_ROW_CARD_LIMIT, is_cancelled=lambda: _is_event_set(abort_ev))
                    if items and not _is_event_set(abort_ev):
                        database.save_cached_catalog(cache_key, items)
                except Exception:
                    pass

            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(all_uncached), 6)) as executor:
                    list(executor.map(_fetch_one, all_uncached))
                debug_log("bg_prewarm: Completed prewarming all rows")
            except (RuntimeError, Exception):
                pass

        def _run_prewarm():
            try:
                bg_prewarm()
            finally:
                self._discover_prewarm_running = False

        threading.Thread(target=_run_prewarm, daemon=True).start()
