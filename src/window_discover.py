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

"""The Home/Discover feed: catalog rows, Continue Watching row, lazy batches, TMDb pages and view prewarming."""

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
from . import window_discover_filters
from .window_common import (
    DISCOVER_ROW_CARD_LIMIT,
    DISCOVER_ROW_FILL_PAGES,
    _is_event_set,
    _wrap_horizontal_carousel,
    _discover_item_release_sort_key,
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
    """The Home/Discover feed: catalog rows, Continue Watching row, lazy batches, TMDb pages and view prewarming."""

    def _discover_row_card_metrics(self):
        """Return a responsive row count and poster width."""
        viewport = getattr(self, "discover_scrolled", None)
        width = viewport.get_width() if viewport and hasattr(viewport, "get_width") else 0
        if width <= 0 and hasattr(self, "get_width"):
            width = self.get_width()
        from . import appearance
        if width > 0:
            appearance.set_viewport_width(width)
        card_width = appearance.card_metrics(viewport_width=width if width > 0 else None)[0]
        if width <= 0:
            return 15, card_width

        gap = appearance.CARD_GAP
        usable_width = max(1, width - 2 * appearance.EDGE_INSET)
        visible_count = max(1, min(DISCOVER_ROW_CARD_LIMIT, int((usable_width + gap) // (card_width + gap))))
        return visible_count, card_width

    def _stacked_row_count(self, max_rows, card_count, card_width):
        """Rows a section uses: no more than ``max_rows`` (Continue Watching /
        Catalog Rows) and only rows its cards fill across the window, so no
        row stops short with a gap on the right; the rest scroll sideways."""
        try:
            max_rows = max(1, int(max_rows))
        except (TypeError, ValueError):
            return 1
        if max_rows == 1 or card_count <= 0:
            return 1
        from . import appearance
        viewport = getattr(self, "discover_scrolled", None)
        width = viewport.get_width() if viewport and hasattr(viewport, "get_width") else 0
        if width <= 0 and hasattr(self, "get_width"):
            width = self.get_width()
        if width <= 0 or card_width <= 0:
            return max_rows
        gap = appearance.CARD_GAP
        usable_width = max(1, width - 2 * appearance.EDGE_INSET)
        per_row = max(1, int((usable_width + gap) // (card_width + gap)))
        return max(1, min(max_rows, card_count // per_row))

    def _reflow_stacked_rows(self):
        """Fit every stacked Home/Discover row to the current window width and
        card size: as many lines as its cards need, up to its maximum."""
        from . import appearance
        roots = [getattr(self, "discover_box", None)]
        views = getattr(self, "_discover_views", None)
        if isinstance(views, dict):
            roots += [v.get("box") for v in views.values() if isinstance(v, dict)]
        # Distinct roots only. No id() check while walking: PyGObject makes
        # short-lived wrappers for plain child widgets, and a freed wrapper's
        # id is reused by the next one, which then looked "seen" and its
        # whole subtree (a catalog row) was skipped.
        pending = []
        for r in roots:
            if r is not None and not any(r is p for p in pending):
                pending.append(r)
        while pending:
            w = pending.pop()
            lines = getattr(w, "_row_lines", None)
            if lines:
                cards = _row_cards(w)
                if cards:
                    first = cards[0]
                    if hasattr(first, "has_css_class") and first.has_css_class("continue-card"):
                        card_width = appearance.cw_card_metrics()[0]
                    else:
                        card_width = appearance.item_card_metrics(first.movie_data)[0]
                    _reflow_card_row(w, self._stacked_row_count(len(lines), len(cards), card_width))
                continue
            child = w.get_first_child() if hasattr(w, "get_first_child") else None
            while child is not None:
                pending.append(child)
                child = child.get_next_sibling()
        if hasattr(self, "_queue_home_hero_fit"):
            self._queue_home_hero_fit()
        return False

    def _queue_stacked_rows_reflow(self):
        timer = getattr(self, "_stacked_rows_reflow_timer", 0)
        if timer:
            GLib.source_remove(timer)

        def _run():
            self._stacked_rows_reflow_timer = 0
            return self._reflow_stacked_rows()

        self._stacked_rows_reflow_timer = GLib.timeout_add(80, _run)

    def _fit_discover_row_card(self, card):
        """Size a row card from the poster card style preferences."""
        from . import appearance
        # Continue Watching and Live TV/Radio have their own landscape switches.
        if hasattr(card, "has_css_class") and card.has_css_class("continue-card"):
            metrics = appearance.cw_card_metrics()
        elif hasattr(card, "movie_data"):
            metrics = appearance.item_card_metrics(card.movie_data)
        else:
            metrics = appearance.card_metrics()
        if hasattr(card, "apply_card_metrics"):
            card.apply_card_metrics(metrics)
            return
        card_width, poster_height, card_height, _landscape, _labels = metrics
        card.set_size_request(card_width, card_height)
        poster = getattr(card, "poster_image", None)
        if poster is not None:
            poster.set_size_request(card_width, poster_height)

    def _setup_auto_card_resize(self):
        """Watch library viewport width changes so Auto Card Size refits cards."""
        if getattr(self, "_auto_card_resize_connected", False):
            return
        self._auto_card_resize_connected = True

        for attr in ("discover_scrolled", "content_scrolled", "unique_scrolled", "search_scrolled"):
            sc = getattr(self, attr, None)
            if sc is not None and hasattr(sc, "get_hadjustment"):
                sc.get_hadjustment().connect("notify::page-size", self._on_viewport_width_maybe_changed)

        for box_attr in ("favorites_box", "history_box", "watched_box", "continue_watching_box"):
            box = getattr(self, box_attr, None)
            if box is not None and hasattr(box, "get_ancestor"):
                sc = box.get_ancestor(Gtk.ScrolledWindow)
                if sc is not None and hasattr(sc, "get_hadjustment"):
                    sc.get_hadjustment().connect("notify::page-size", self._on_viewport_width_maybe_changed)

        for sig in ("notify::default-width", "notify::maximized", "notify::fullscreened", "map"):
            if hasattr(self, "connect"):
                self.connect(sig, self._on_viewport_width_maybe_changed)

        for stack_attr in ("main_stack", "library_stack"):
            st = getattr(self, stack_attr, None)
            if st is not None and hasattr(st, "connect"):
                st.connect("notify::visible-child-name", self._on_viewport_width_maybe_changed)

    def _current_library_viewport_width(self):
        for attr in ("discover_scrolled", "content_scrolled", "unique_scrolled", "search_scrolled"):
            sc = getattr(self, attr, None)
            if sc is not None and hasattr(sc, "get_mapped") and sc.get_mapped():
                w = sc.get_width()
                if w > 0:
                    return w
        if hasattr(self, "get_width"):
            try:
                w = self.get_width()
            except (TypeError, AttributeError, RuntimeError):
                w = 0
            if w > 0:
                return w
        return 0

    def _on_viewport_width_maybe_changed(self, *_args):
        if getattr(self, "_window_resize_animating", False):
            return
        main_stack = getattr(self, "main_stack", None)
        if main_stack is not None and hasattr(main_stack, "get_visible_child_name"):
            if main_stack.get_visible_child_name() == "player":
                return
        width = self._current_library_viewport_width()
        if width <= 0:
            return
        from . import appearance, app_prefs
        # Before the unchanged-width exit: rows built while the window was
        # still at its starting size need this even when another refresh
        # already recorded the final width.
        self._queue_stacked_rows_reflow()
        if not appearance.set_viewport_width(width):
            return
        if not app_prefs.get("poster_card_auto"):
            return
        self._queue_auto_card_relayout()

    def _queue_auto_card_relayout(self):
        timer = getattr(self, "_auto_card_relayout_timer", 0)
        if timer:
            GLib.source_remove(timer)
        self._auto_card_relayout_timer = GLib.timeout_add(60, self._apply_auto_card_relayout)

    def _apply_auto_card_relayout(self):
        self._auto_card_relayout_timer = 0
        from . import appearance, app_prefs
        if not app_prefs.get("poster_card_auto"):
            return False
        metrics_key = (
            appearance.card_metrics(),
            appearance.cw_card_metrics(),
            appearance.live_tv_card_metrics(),
        )
        if getattr(self, "_last_auto_layout_metrics", None) == metrics_key:
            return False
        self._last_auto_layout_metrics = metrics_key
        appearance.apply()
        self._sync_visible_cards_to_appearance()
        if hasattr(self, "_queue_home_hero_fit"):
            self._queue_home_hero_fit()
        return False

    def _sync_cards_in_container(
        self,
        root,
        card_metrics=None,
        cw_metrics=None,
        live_metrics=None,
        restyle=False,
    ):
        """Resize (and optionally restyle) all card descendants inside ``root``."""
        if root is None:
            return
        from . import appearance
        if card_metrics is None:
            card_metrics = appearance.card_metrics()
        if cw_metrics is None:
            cw_metrics = appearance.cw_card_metrics()
        if live_metrics is None:
            live_metrics = appearance.live_tv_card_metrics()
        cw_layout = (card_metrics[0], cw_metrics)
        container_types = (
            Gtk.Box, Gtk.FlowBox, Gtk.FlowBoxChild,
            Gtk.ScrolledWindow, Gtk.Viewport, Gtk.Overlay,
            Gtk.Revealer, Gtk.Frame, Gtk.Stack,
        )
        try:
            gi.require_version("Adw", "1")
            from gi.repository import Adw as _Adw
            container_types = container_types + (_Adw.Clamp, _Adw.Bin, _Adw.ViewStack)
        except Exception:
            pass
        from . import grid_shapes
        # Each entry carries the live TV/radio metrics of the grid it is in:
        # a grid mixing them with other titles gives them the ordinary shape.
        stack = [(root, live_metrics)]
        while stack:
            w, grid_live_metrics = stack.pop()
            if isinstance(w, Gtk.FlowBox):
                grid_live_metrics = grid_shapes.live_metrics_for(w, card_metrics, live_metrics)
            if getattr(w, "_is_home_hero", False):
                if restyle and hasattr(w, "sync_title_image"):
                    w.sync_title_image()
                continue
            if getattr(w, "_is_cw_scroll", False) or (hasattr(w, "_cw_card_width") and isinstance(w, (Gtk.Overlay, Gtk.ScrolledWindow))):
                w._cw_card_width = cw_layout
            if hasattr(w, "apply_card_metrics") or hasattr(w, "apply_card_appearance"):
                is_cw = bool(
                    getattr(w, "_is_cw_card", False)
                    or (hasattr(w, "has_css_class") and w.has_css_class("continue-card"))
                )
                if is_cw:
                    metrics = cw_metrics
                elif appearance.is_live_tv_or_radio_type(
                    (getattr(w, "movie_data", None) or {}).get("type")
                ):
                    metrics = grid_live_metrics
                else:
                    metrics = card_metrics
                if restyle and hasattr(w, "apply_card_appearance"):
                    w.apply_card_appearance(metrics)
                elif hasattr(w, "apply_card_metrics"):
                    w.apply_card_metrics(metrics)
                continue
            if isinstance(w, container_types):
                child = w.get_first_child()
                while child is not None:
                    stack.append((child, grid_live_metrics))
                    child = child.get_next_sibling()

    def _sync_visible_cards_to_appearance(self, restyle=False):
        """Sync every currently populated card grid/row to the active appearance metrics."""
        from . import appearance
        card_metrics = appearance.card_metrics()
        cw_metrics = appearance.cw_card_metrics()
        live_metrics = appearance.live_tv_card_metrics()
        self._last_auto_layout_metrics = (card_metrics, cw_metrics, live_metrics)
        visited = set()
        roots = []
        for attr in (
            "discover_box",
            "content_flowbox",
            "unique_flowbox",
            "search_movies_flowbox",
            "search_series_flowbox",
            "search_anime_flowbox",
            "search_tv_flowbox",
            "favorites_box",
            "history_box",
            "watched_box",
            "continue_watching_box",
            "details_box",
            "person_box",
        ):
            widget = getattr(self, attr, None)
            if widget is not None and id(widget) not in visited:
                visited.add(id(widget))
                roots.append(widget)
        views = getattr(self, "_discover_views", None)
        if isinstance(views, dict):
            for view_data in views.values():
                box = view_data.get("box") if isinstance(view_data, dict) else None
                if box is not None and id(box) not in visited:
                    visited.add(id(box))
                    roots.append(box)
        for widget in roots:
            self._sync_cards_in_container(
                widget,
                card_metrics=card_metrics,
                cw_metrics=cw_metrics,
                live_metrics=live_metrics,
                restyle=restyle,
            )
        # Card size changed: stacked rows may now need more or fewer lines.
        self._reflow_stacked_rows()
        if restyle and hasattr(self, "_queue_home_hero_fit"):
            self._queue_home_hero_fit()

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
                
                if is_home and self._current_discover_type in ("all", "movie_series") and not self._current_discover_addon and not cur_genre and not cur_lang and not cur_country and not cur_network:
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
        if is_home and (not filter_media_type or filter_media_type in ("all", "movie_series")) and not filter_addon_url and not cur_genre and not cur_lang and not cur_country and not cur_network:
            # The hero banner is added by the first row that has backdrops.
            new_box._is_home_feed = True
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

    def _load_next_discover_batch(self, req_id, batch_size=4):
        abort_ev = getattr(self, "_discover_abort_event", None)
        if getattr(self, "_discover_is_loading_rows", False):
            debug_log(f"_load_next_discover_batch SKIPPED: already loading rows (req_id={req_id})")
            return
        if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
            debug_log(f"_load_next_discover_batch SKIPPED: outdated req_id {req_id} vs current {getattr(self, 'discover_request_id', 0)}")
            return
        if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() != "library":
            self._set_discover_spinner_active(False)
            return
        if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "discover":
            self._set_discover_spinner_active(False)
            return
        if not hasattr(self, "_discover_catalog_list") or self._discover_next_row_index >= len(self._discover_catalog_list):
            debug_log(f"_load_next_discover_batch SKIPPED: all rows loaded ({self._discover_next_row_index}/{len(self._discover_catalog_list) if hasattr(self, '_discover_catalog_list') else 0})")
            self._set_discover_spinner_active(False)
            return
            
        self._discover_is_loading_rows = True
        self._set_discover_spinner_active(True)
        self._cancel_discover_batch_timer()
        
        target_box = getattr(self, "discover_box", None)
        # Deeper TMDb pages repeat titles the fan-out of the first page already
        # showed, so the ids rendered in this view are snapshotted here on the
        # main thread; workers read the copy instead of a shared live set.
        tmdb_seen_snapshot = set(getattr(target_box, "_tmdb_seen_ids", ()) or ())
        start_idx = self._discover_next_row_index
        end_idx = min(start_idx + batch_size, len(self._discover_catalog_list))
        batch_items = self._discover_catalog_list[start_idx:end_idx]
        cur_network = getattr(self, "current_network", None)
        if not isinstance(cur_network, str) or cur_network in ("All Networks", _("All Networks"), "Network", _("Network"), "All"):
            cur_network = None
        
        debug_log(f"_load_next_discover_batch START (req_id={req_id}, rows {start_idx}..{end_idx} of {len(self._discover_catalog_list)})", f"Titles: {[b.get('title') for b in batch_items]}")
        
        row_slots = []
        if target_box:
            self._show_discover_loading_placeholder(target_box)
            for _slot_item in batch_items:
                slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                slot._is_populated = False
                slot._is_catalog_row = False
                target_box.append(slot)
                row_slots.append(slot)

        def worker():
            from . import api, database
            import concurrent.futures
            if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
                # A newer request owns the loading flag: leave it alone, or
                # its rows get loaded a second time.
                if req_id == getattr(self, "discover_request_id", 0):
                    self._discover_is_loading_rows = False
                def _cleanup_early():
                    for s in row_slots:
                        if target_box and s.get_parent() == target_box and not getattr(s, "_is_populated", False):
                            target_box.remove(s)
                    return False
                GLib.idle_add(_cleanup_early)
                return
            debug_log(f"discover worker START (req_id={req_id}, batch {start_idx}..{end_idx})")

            def _row_cancelled():
                return req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev)

            slot_by_row = {id(ri): row_slots[i] for i, ri in enumerate(batch_items) if i < len(row_slots)}

            def _partial_renderer(row_info):
                """on_batch for the content filter: a row shows its first
                confirmed cards while the rest of its age ratings are
                looked up; the full list then tops the same row up."""
                slot = slot_by_row.get(id(row_info))
                if slot is None:
                    return None
                shown = []

                def on_batch(batch):
                    shown.extend(batch)
                    snapshot = list(shown)

                    def _apply():
                        if _row_cancelled() or slot.get_parent() != target_box:
                            return False
                        self._populate_discover_row_slot(slot, row_info, snapshot, target_box, partial=True)
                        return False
                    GLib.idle_add(_apply)
                return on_batch

            try:
                def _fetch_single_row(row_info):
                    """Fetch a single catalog row's items. Runs in parallel."""
                    if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
                        return None
                    on_batch = _partial_renderer(row_info)
                    try:
                        m_type = row_info.get("media_type", "movie")
                        c_id = row_info.get("catalog_id")
                        m_url = row_info.get("manifest_url")
                        row_title = row_info.get("title", "Catalog")

                        if row_info.get("_source") == "tmdb_catalog":
                            from . import tmdb_helper
                            req_page = max(1, int(row_info.get("tmdb_page") or 1))
                            items, page_total = self._fetch_tmdb_catalog_row_page(
                                row_info, req_page, abort_ev, fallback=True)
                            total_pages = max(int(row_info.get("tmdb_total_pages") or 0), page_total)
                            # Hidden watched / unreleased / filtered titles leave
                            # the row short: top it up from the next pages. Only
                            # pages already cached are read here; the rest are
                            # fetched after the row is on screen, because on a
                            # fresh install each page costs an age-rating lookup
                            # per title (see _top_up_tmdb_catalog_row).
                            seen = {str(it.get("id")) for it in items}
                            page = req_page
                            topup_page = None
                            while (len(items) < DISCOVER_ROW_CARD_LIMIT
                                   and page < req_page + DISCOVER_ROW_FILL_PAGES
                                   and (not total_pages or page < total_pages)
                                   and not _is_event_set(abort_ev)
                                   and req_id == getattr(self, "discover_request_id", 0)):
                                page += 1
                                more, _t = self._fetch_tmdb_catalog_row_page(
                                    row_info, page, abort_ev, cache_only=True)
                                if more is None:
                                    topup_page = page
                                    break
                                if not more:
                                    break
                                for it in more:
                                    key = str(it.get("id"))
                                    if key not in seen:
                                        seen.add(key)
                                        items.append(it)
                            row_info["tmdb_total_pages"] = total_pages
                            debug_log(
                                f"discover TMDB catalog {c_id} -> {len(items)} items",
                                f"TMDB reports {total_pages} pages"
                                + (f", pages {topup_page}+ after the row shows" if topup_page else ""),
                            )
                            if topup_page:
                                row_info = dict(row_info, _tmdb_topup_page=topup_page)
                            return (row_info, items or [])

                        if row_info.get("_source") == "tmdb_search":
                            from . import tmdb_helper
                            query = str(row_info.get("query") or "").strip()
                            if not query:
                                return (row_info, [])
                            # Own key: the Unique view caches 50-item pages under the plain one.
                            cache_key = f"tmdb-search:{query.casefold()}:{m_type}:title1:p1:row{DISCOVER_ROW_CARD_LIMIT}"
                            items = database.get_cached_catalog(cache_key)
                            if items is None:
                                items, _total = tmdb_helper.fetch_title_search_page(
                                    query=query, media_type=m_type, page=1, limit=DISCOVER_ROW_CARD_LIMIT)
                                if items and not _is_event_set(abort_ev):
                                    database.save_cached_catalog(cache_key, items)
                            items = list(items or [])
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items, media_type=m_type, is_cancelled=_row_cancelled)
                            debug_log(f"home search TMDb '{query}' -> {len(items)} items")
                            return (row_info, items)

                        if row_info.get("_source") == "catalog_search":
                            query = str(row_info.get("query") or "").strip()
                            if not query:
                                return (row_info, [])
                            raw_items = api.fetch_items(
                                media_type=m_type,
                                query=query,
                                catalog_id=c_id or "top",
                                target_manifest_url=m_url,
                                target_catalog_id=row_info.get("target_catalog_id", c_id),
                                page=1,
                                limit=25,
                                title_only=True,
                                timeout=3.5,
                                is_cancelled=(lambda: _is_event_set(abort_ev)),
                            )
                            if _is_event_set(abort_ev):
                                return None
                            items = list(raw_items or [])
                            if database.is_adult_content_hidden():
                                items = [it for it in items if not api.is_adult_item(it)]
                            if items:
                                database.hydrate_items_from_metadata(items, media_type=m_type)
                                api.hydrate_missing_catalog_items(items, media_type=m_type)
                            debug_log(f"home search '{row_title}': '{query}' -> {len(items)} items")
                            return (row_info, items)

                        if row_info.get("_source") == "genre_cache":
                            current_l = getattr(self, "current_language", None)
                            if not isinstance(current_l, str) or current_l in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
                                current_l = None
                            current_c = getattr(self, "current_country", None)
                            if not isinstance(current_c, str) or current_c in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
                                current_c = None
                            req_country = row_info.get("country") or current_c
                            if req_country and not row_info.get("genre"):
                                items = database.get_cached_items_by_country(
                                    req_country,
                                    media_type=m_type,
                                    year=row_info.get("year"),
                                    sort_mode=row_info.get("sort_mode"),
                                    limit=24,
                                    language=row_info.get("language") or current_l,
                                )
                            else:
                                items = database.get_cached_items_by_genre(
                                    row_info.get("genre"),
                                    media_type=m_type,
                                    year=row_info.get("year"),
                                    country=req_country,
                                    sort_mode=row_info.get("sort_mode"),
                                    limit=24,
                                    language=row_info.get("language") or current_l,
                                )
                            if current_l:
                                items = api.filter_items_by_genre(items, current_l, media_type=m_type)
                            if current_c:
                                items = api.filter_items_by_country(items, current_c, media_type=m_type)
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items or [], media_type=m_type, is_cancelled=_row_cancelled)
                            debug_log(f"discover genre cache: '{row_info.get('genre') or row_info.get('language') or req_country}' -> {len(items)} items")
                            return (row_info, items)

                        if row_info.get("_source") == "tmdb_network":
                            from . import tmdb_helper
                            network_name = row_info.get("network") or cur_network
                            req_page = max(1, int(row_info.get("tmdb_page") or 1))
                            network_key = str(network_name or "").casefold()
                            network_sort = str(getattr(self, "current_sort", "Recent") or "Recent")
                            tmdb_key = (f"tmdb-network:{network_key}:{m_type}:{network_sort}:{getattr(self, 'current_genre', None) or ''}:"
                                        f"{getattr(self, 'current_year', None) or ''}:{getattr(self, 'current_language', None) or ''}:"
                                        f"{getattr(self, 'current_country', None) or ''}:p{req_page}:row{DISCOVER_ROW_CARD_LIMIT}")
                            network_cache_age = 24 if tmdb_helper.is_india_watch_provider(network_name) else database.CATALOG_CACHE_HOURS
                            items = database.get_cached_catalog(tmdb_key, max_age_hours=network_cache_age)
                            total_pages = int(row_info.get("tmdb_total_pages") or 0)
                            if not items:
                                items, page_total = tmdb_helper.fetch_network_catalog_page(
                                    network_name, media_type=m_type, page=req_page,
                                    limit=DISCOVER_ROW_CARD_LIMIT,
                                    genre=getattr(self, "current_genre", None),
                                    year=getattr(self, "current_year", None),
                                    language=getattr(self, "current_language", None),
                                    country=getattr(self, "current_country", None),
                                    sort_mode=getattr(self, "current_sort", None),
                                )
                                total_pages = max(total_pages, int(page_total or 0))
                                if items and not _is_event_set(abort_ev):
                                    database.save_cached_catalog(tmdb_key, items)
                            row_info["tmdb_total_pages"] = total_pages
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items or [], media_type=m_type, is_cancelled=_row_cancelled)
                            items = [it for it in (items or []) if not api.is_hidden_unreleased(it)]
                            debug_log(
                                f"discover TMDb network page {req_page}: {network_name} -> {len(items or [])} items",
                                f"TMDb reports {total_pages} pages",
                            )
                            return (row_info, items or [])

                        if row_info.get("_source") == "tmdb_country":
                            from . import tmdb_helper
                            req_country = row_info.get("country") or getattr(self, "current_country", None)
                            req_genre = row_info.get("genre")
                            req_lang = row_info.get("language")
                            req_year = row_info.get("year")
                            req_sort = row_info.get("sort_mode")
                            try:
                                req_page = max(1, int(row_info.get("tmdb_page") or 1))
                            except (TypeError, ValueError):
                                req_page = 1
                            tmdb_key = (
                                f"tmdb-country:{req_country}:{m_type}:{req_genre or ''}:"
                                f"{req_year or ''}:{req_sort or ''}:{req_lang or ''}:p{req_page}:row{DISCOVER_ROW_CARD_LIMIT}"
                            )
                            items = database.get_cached_catalog(tmdb_key, max_age_hours=database.CATALOG_CACHE_HOURS)
                            if not items:
                                items = database.get_cached_catalog(tmdb_key.replace(f":row{DISCOVER_ROW_CARD_LIMIT}", ":row36"), max_age_hours=database.CATALOG_CACHE_HOURS)
                            total_pages = int(row_info.get("tmdb_total_pages") or 0)
                            if not items:
                                items, page_total = tmdb_helper.fetch_country_catalog_page(
                                    country=req_country,
                                    media_type=m_type,
                                    genre=req_genre,
                                    year=req_year,
                                    sort_mode=req_sort,
                                    language=req_lang,
                                    limit=DISCOVER_ROW_CARD_LIMIT,
                                    page=req_page,
                                    exclude_ids=tmdb_seen_snapshot,
                                )
                                total_pages = max(total_pages, int(page_total or 0))
                                if items and not _is_event_set(abort_ev):
                                    database.save_cached_catalog(tmdb_key, items)
                            elif items and not database.is_catalog_cache_fresh(tmdb_key, max_age_hours=database.CATALOG_CACHE_HOURS):
                                def _bg_refresh_tmdb():
                                    try:
                                        fresh, p_tot = tmdb_helper.fetch_country_catalog_page(
                                            country=req_country,
                                            media_type=m_type,
                                            genre=req_genre,
                                            year=req_year,
                                            sort_mode=req_sort,
                                            language=req_lang,
                                            limit=DISCOVER_ROW_CARD_LIMIT,
                                            page=req_page,
                                            exclude_ids=tmdb_seen_snapshot,
                                        )
                                        if fresh and not _is_event_set(abort_ev):
                                            database.save_cached_catalog(tmdb_key, fresh)
                                    except Exception:
                                        pass
                                threading.Thread(target=api.run_in_background_requests, args=(_bg_refresh_tmdb,), daemon=True).start()
                            # The row carries the cursor the next page is queued
                            # from; the main thread only reads it after this batch.
                            if not items:
                                # Nothing this deep, so stop offering further pages
                                # instead of probing to the cap on every scroll.
                                row_info["tmdb_exhausted"] = True
                            row_info["tmdb_total_pages"] = total_pages
                            if req_genre:
                                items = api.filter_items_by_genre(items, req_genre, media_type=m_type)
                            if req_lang:
                                items = api.filter_items_by_genre(items, req_lang, media_type=m_type)
                            if req_country:
                                items = api.filter_items_by_country(items, req_country, media_type=m_type)
                            if req_year and str(req_year).strip().isdigit():
                                items = [
                                    it for it in items
                                    if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(str(req_year).strip())
                                ]
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items, media_type=m_type, is_cancelled=_row_cancelled)
                            items = [it for it in items if not api.is_hidden_unreleased(it)]
                            debug_log(f"discover tmdb page {req_page}: '{req_country or req_lang}' -> {len(items) if items else 0} items", f"TMDb reports {total_pages} pages")
                            return (row_info, items)

                        current_g = getattr(self, "current_genre", None)
                        if not isinstance(current_g, str) or current_g in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
                            current_g = None
                        current_y = getattr(self, "current_year", None)
                        if not isinstance(current_y, (str, int)) or str(current_y) in ("All Years", _("All Years"), "Year", _("Year"), "All"):
                            current_y = None
                        current_l = getattr(self, "current_language", None)
                        if not isinstance(current_l, str) or current_l in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
                            current_l = None
                        current_c = getattr(self, "current_country", None)
                        if not isinstance(current_c, str) or current_c in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
                            current_c = None

                        if current_g and not api.catalog_supports_filter(row_info, current_g):
                            debug_log(f"discover row SKIPPED: '{row_title}' — genre '{current_g}' not supported")
                            return (row_info, [])

                        if current_g and m_type in ("tv", "channel", "live", "music", "radio", "podcast"):
                            debug_log(f"discover row SKIPPED: '{row_title}' — narrative genres do not apply to {m_type}")
                            return (row_info, [])

                        if current_l and not api.catalog_supports_filter(row_info, current_l):
                            # The provider cannot filter by this language, so
                            # every result would be discarded by the local
                            # language filter. Skip it without a network call.
                            debug_log(f"discover row SKIPPED: '{row_title}' — language '{current_l}' not supported")
                            return (row_info, [])

                        supports_country_extra, _country_options = api.catalog_supports_extra(
                            row_info, ["country", "origin_country", "countries"]
                        )
                        supports_network_extra, _network_options = api.catalog_supports_extra(
                            row_info, ["network", "networks", "provider", "providers"]
                        )
                        country_lang = None
                        if current_c and not (supports_country_extra or api.catalog_supports_genre(row_info, current_c)):
                            # Manifests expose sections per cinema (Hindi, Tamil,
                            # Telugu…) but almost never a country, so the country is
                            # fetched through its own languages instead of dropped.
                            country_lang = api.catalog_language_for_country(row_info, current_c)
                            if not country_lang and not current_l:
                                debug_log(f"discover row SKIPPED: '{row_title}' — country '{current_c}' not supported")
                                return (row_info, [])

                        effective_lang = current_l or country_lang

                        fetch_genre = current_g
                        if not current_g and effective_lang:
                            # Send language to providers that declare support;
                            # otherwise fetch normally and filter using local
                            # metadata after the response arrives.
                            if api.catalog_supports_filter(row_info, effective_lang):
                                fetch_genre = effective_lang
                        elif not current_g and current_c and not supports_country_extra:
                            if api.catalog_supports_genre(row_info, current_c):
                                fetch_genre = current_c
                        elif not current_g and current_y and (c_id in ("year", "years", "acc85513", "tmdb.year") or api.catalog_supports_genre(row_info, current_y)):
                            fetch_genre = current_y

                        genre_suffix = f":{fetch_genre}" if fetch_genre else ""
                        year_suffix = f":y{current_y}" if current_y else ""
                        lang_suffix = f":l{current_l}" if current_l else ""
                        country_suffix = f":c{current_c}" if current_c else ""
                        network_suffix = f":n{cur_network}" if cur_network else ""
                        cache_key = f"discover:{m_url}:{c_id}:{m_type}{genre_suffix}{year_suffix}{lang_suffix}{country_suffix}{network_suffix}:row{DISCOVER_ROW_CARD_LIMIT}"
                        cached = database.get_cached_catalog(cache_key, max_age_hours=database.CATALOG_CACHE_HOURS)
                        if not cached:
                            cached = database.get_cached_catalog(cache_key.replace(f":row{DISCOVER_ROW_CARD_LIMIT}", ":row36"), max_age_hours=database.CATALOG_CACHE_HOURS)
                        if not cached and fetch_genre:
                            base_cached = database.get_cached_catalog(f"discover:{m_url}:{c_id}:{m_type}{year_suffix}{lang_suffix}{country_suffix}:row{DISCOVER_ROW_CARD_LIMIT}", max_age_hours=database.CATALOG_CACHE_HOURS)
                            if not base_cached:
                                base_cached = database.get_cached_catalog(f"discover:{m_url}:{c_id}:{m_type}{year_suffix}{lang_suffix}{country_suffix}:row36", max_age_hours=database.CATALOG_CACHE_HOURS)
                            if base_cached:
                                cached = api.filter_items_by_genre(base_cached, fetch_genre, media_type=m_type)
                        if _is_event_set(abort_ev):
                            return None
                        if cached:
                            database.hydrate_items_from_metadata(cached, media_type=m_type)
                            api.hydrate_missing_catalog_items(cached, media_type=m_type)
                            if effective_lang and api.catalog_supports_filter(row_info, effective_lang):
                                for it in cached:
                                    it.setdefault("language", effective_lang)
                            if current_c and (supports_country_extra or api.catalog_supports_genre(row_info, current_c) or country_lang):
                                for it in cached:
                                    it.setdefault("country", current_c)
                            if current_g:
                                cached = api.filter_items_by_genre(cached, current_g, media_type=m_type)
                            elif cached and m_type:
                                cached = [it for it in cached if api.is_item_type_compatible(it, m_type)]
                            if cached and effective_lang:
                                cached = api.filter_items_by_genre(cached, effective_lang, media_type=m_type)
                            if cached and current_c and not supports_country_extra:
                                cached = api.filter_items_by_country(cached, current_c, media_type=m_type)
                            if cached and cur_network and not supports_network_extra:
                                cached = api.filter_items_by_network(cached, cur_network, media_type=m_type)
                            if cached and current_y and c_id not in ("year", "years", "acc85513", "tmdb.year") and not api.catalog_supports_genre(row_info, current_y):
                                cached = [it for it in cached if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(current_y)]
                            if not cached and (current_g or current_l or current_c or cur_network):
                                cached = None
                            if cached:
                                if not database.is_catalog_cache_fresh(cache_key, max_age_hours=database.CATALOG_CACHE_HOURS):
                                    def _bg_refresh_provider(m_type=m_type, c_id=c_id, m_url=m_url, fetch_genre=fetch_genre, cache_key=cache_key):
                                        try:
                                            fresh_items = api.fetch_items(
                                                media_type=m_type,
                                                catalog_id=c_id,
                                                catalog_url=m_url,
                                                genre=fetch_genre or "",
                                                page=1,
                                                limit=DISCOVER_ROW_CARD_LIMIT,
                                                timeout=4.0,
                                                extra_filters={"year": current_y, "language": current_l, "country": current_c, "network": cur_network},
                                            )
                                            if fresh_items:
                                                database.save_cached_catalog(cache_key, fresh_items)
                                        except Exception:
                                            pass
                                    threading.Thread(target=api.run_in_background_requests, args=(_bg_refresh_provider,), daemon=True).start()
                                if database.is_adult_content_hidden():
                                    cached = api.prefilter_kids_safe_items(
                                        cached, media_type=m_type, on_batch=on_batch, is_cancelled=_row_cancelled)
                                cached = [it for it in cached if not api.is_hidden_unreleased(it)]
                                debug_log(f"discover row CACHE HIT: '{row_title}'", f"{len(cached)} items")
                                return (row_info, cached)
                        if _is_event_set(abort_ev):
                            return None

                        # Do not let an in-session health check hide catalogs
                        # that have no local results yet; fetch_items handles
                        # transport failures and timeout.
                        debug_log(f"discover row FETCHING from API: '{row_title}' (type={m_type}, id={c_id}, genre={fetch_genre})")
                        is_plugin_row = (
                            row_info.get("_source") in ("custom_plugin", "nuvio_plugin")
                            or str(m_url or "").startswith(("custom://", "nuvio://"))
                        )
                        items = api.fetch_items(
                            media_type=m_type,
                            catalog_id=c_id,
                            catalog_url=m_url,
                            genre=fetch_genre or "",
                            page=1,
                            limit=DISCOVER_ROW_CARD_LIMIT,
                            timeout=8.0 if is_plugin_row else 2.5,
                            is_cancelled=(lambda: _is_event_set(abort_ev)),
                            extra_filters={"year": current_y, "language": current_l, "country": current_c, "network": cur_network},
                        )
                        if _is_event_set(abort_ev):
                            return None
                        if items:
                            database.hydrate_items_from_metadata(items, media_type=m_type)
                            api.hydrate_missing_catalog_items(items, media_type=m_type)
                            if effective_lang and api.catalog_supports_filter(row_info, effective_lang):
                                for it in items:
                                    it.setdefault("language", effective_lang)
                            if current_c and (supports_country_extra or api.catalog_supports_genre(row_info, current_c) or country_lang):
                                for it in items:
                                    it.setdefault("country", current_c)
                            if not _is_event_set(abort_ev):
                                database.save_cached_catalog(cache_key, items)
                            if current_g:
                                items = api.filter_items_by_genre(items, current_g, media_type=m_type)
                            elif m_type:
                                items = [it for it in items if api.is_item_type_compatible(it, m_type)]
                            if effective_lang:
                                items = api.filter_items_by_genre(items, effective_lang, media_type=m_type)
                            if current_c and not supports_country_extra:
                                items = api.filter_items_by_country(items, current_c, media_type=m_type)
                            if cur_network and not supports_network_extra:
                                items = api.filter_items_by_network(items, cur_network, media_type=m_type)
                            if current_y and c_id not in ("year", "years", "acc85513", "tmdb.year") and not api.catalog_supports_genre(row_info, current_y):
                                items = [it for it in items if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(current_y)]
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(
                                    items, media_type=m_type, on_batch=on_batch, is_cancelled=_row_cancelled)
                            items = [it for it in items if not api.is_hidden_unreleased(it)]
                        debug_log(f"discover row FETCHED from API: '{row_title}'", f"Got {len(items) if items else 0} items")
                        return (row_info, items)
                    except Exception as e:
                        logger.error(f"Error fetching discover row {row_info.get('title')}: {e}")
                        return (row_info, None)

                # Fetch all rows in this batch in parallel and stream completed rows immediately
                results = [None] * len(batch_items)
                executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(max(len(batch_items), 1), 3))
                self._discover_active_pool = executor
                batch_timeout = max(10.0, len(batch_items) * 1.5)
                try:
                    try:
                        # Rows load as background work: a search typed meanwhile goes first.
                        def _fetch_row_reported(ri):
                            name = ri.get("title", "Catalog")
                            self._report_discover_loading(target_box, name)
                            try:
                                return _fetch_single_row(ri)
                            finally:
                                self._report_discover_loading(target_box, name, finished=True)
                        future_to_idx = {executor.submit(api.run_in_background_requests, _fetch_row_reported, ri): idx for idx, ri in enumerate(batch_items)}
                    except RuntimeError:
                        # Executor or Python interpreter shutting down
                        return
                    try:
                        for future in concurrent.futures.as_completed(future_to_idx, timeout=batch_timeout):
                            if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
                                executor.shutdown(wait=False, cancel_futures=True)
                                break
                            idx = future_to_idx[future]
                            try:
                                res = future.result()
                                results[idx] = res
                                if res and res[1]:
                                    def _render_slot(slot_idx=idx, r_data=res):
                                        if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
                                            if slot_idx < len(row_slots):
                                                s = row_slots[slot_idx]
                                                if target_box and s.get_parent() == target_box and not getattr(s, "_is_populated", False):
                                                    target_box.remove(s)
                                            return False
                                        if slot_idx < len(row_slots):
                                            self._populate_discover_row_slot(row_slots[slot_idx], r_data[0], r_data[1], target_box)
                                        return False
                                    GLib.idle_add(_render_slot)
                                else:
                                    def _remove_slot(slot_idx=idx):
                                        if slot_idx < len(row_slots):
                                            slot = row_slots[slot_idx]
                                            if target_box and slot.get_parent() == target_box and not getattr(slot, "_is_populated", False):
                                                target_box.remove(slot)
                                        return False
                                    GLib.idle_add(_remove_slot)
                            except Exception as e:
                                logger.debug(f"Error processing row result: {e}")
                    except concurrent.futures.TimeoutError:
                        debug_log(f"discover batch timeout reached for req_id={req_id} (batch {start_idx}..{end_idx})")
                finally:
                    # Rows still loading when the batch gives up keep their slot
                    # and render when they arrive: on an empty cache (a new
                    # install) TMDb can take far longer than the batch waits,
                    # and dropping them left Home with "No items found".
                    late = {}
                    if req_id == getattr(self, "discover_request_id", 0) and not _is_event_set(abort_ev):
                        late = {f: i for f, i in future_to_idx.items() if not f.done()}

                    def _clean_unfin_slots():
                        for i, s in enumerate(row_slots):
                            if i in late.values():
                                s._awaiting_late_row = True
                                continue
                            if target_box and s.get_parent() == target_box and not getattr(s, "_is_populated", False):
                                target_box.remove(s)
                        return False
                    GLib.idle_add(_clean_unfin_slots)

                    def _on_late_row(fut, slot_idx):
                        def _apply():
                            slot = row_slots[slot_idx]
                            slot._awaiting_late_row = False
                            res = None
                            if not fut.cancelled():
                                try:
                                    res = fut.result()
                                except Exception:
                                    res = None
                            current = (req_id == getattr(self, "discover_request_id", 0)
                                       and not _is_event_set(abort_ev))
                            if current and res and res[1] and slot.get_parent() == target_box:
                                debug_log(f"discover late row arrived: '{res[0].get('title')}' (req_id={req_id})")
                                self._populate_discover_row_slot(slot, res[0], res[1], target_box)
                            elif target_box and slot.get_parent() == target_box and not getattr(slot, "_is_populated", False):
                                target_box.remove(slot)
                            if current:
                                self._finish_discover_late_rows(target_box)
                                self._maybe_reveal_discover_feed(target_box)
                            return False
                        GLib.idle_add(_apply)

                    if late:
                        debug_log(f"discover batch keeps {len(late)} slow rows loading (req_id={req_id})")
                        executor.shutdown(wait=False)
                        for fut, slot_idx in late.items():
                            fut.add_done_callback(lambda f, i=slot_idx: _on_late_row(f, i))
                    else:
                        executor.shutdown(wait=False, cancel_futures=True)
                    if getattr(self, "_discover_active_pool", None) is executor:
                        self._discover_active_pool = None

                rows_added_in_batch = sum(1 for r in results if r and r[1])

                def _finish_batch(added_count=rows_added_in_batch):
                    is_aborted = (req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev))
                    if is_aborted:
                        for s in row_slots:
                            if target_box and s.get_parent() == target_box and not getattr(s, "_is_populated", False):
                                target_box.remove(s)
                        if req_id != getattr(self, "discover_request_id", 0):
                            # Superseded (a filter change or another page
                            # reloaded the view): the flag, row index and
                            # spinner now belong to the newer request.
                            return False
                        self._discover_is_loading_rows = False
                        self._set_discover_spinner_active(False)
                        rendered_count = 0
                        if target_box:
                            c = target_box.get_first_child()
                            while c:
                                if getattr(c, "_is_catalog_row", False):
                                    rendered_count += 1
                                c = c.get_next_sibling()
                        self._discover_next_row_index = min(start_idx + rendered_count, len(self._discover_catalog_list))
                        v_key = self._get_discover_view_key()
                        if hasattr(self, "_discover_views") and v_key in self._discover_views:
                            self._discover_views[v_key]["next_row_index"] = self._discover_next_row_index
                        return False

                    self._discover_next_row_index = end_idx
                    v_key = self._get_discover_view_key()
                    if hasattr(self, "_discover_views") and v_key in self._discover_views:
                        self._discover_views[v_key]["next_row_index"] = end_idx

                    self._discover_is_loading_rows = False
                    debug_log(f"discover batch finished for req_id={req_id} (added {added_count} rows, next_idx={end_idx})")

                    if added_count == 0:
                        self._discover_empty_batches = getattr(self, "_discover_empty_batches", 0) + 1
                    else:
                        self._discover_empty_batches = 0

                    is_home = (getattr(self, "category_btn_stack", None) and hasattr(self.category_btn_stack, "get_visible_child_name") and self.category_btn_stack.get_visible_child_name() == "home")
                    has_content = bool(target_box and _first_feed_child(target_box))
                    more_catalogs = self._discover_next_row_index < len(self._discover_catalog_list)

                    active_l = getattr(self, "current_language", None)
                    if not isinstance(active_l, str) or active_l in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
                        active_l = None
                    active_c = getattr(self, "current_country", None)
                    if not isinstance(active_c, str) or active_c in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
                        active_c = None
                    limit_empty = 2 if (active_l or active_c) else 4

                    if added_count == 0 and more_catalogs:
                        # Nothing appeared. Before parking, hand the network source
                        # the slot the provider rows just vacated: a filter most
                        # addons cannot answer is exactly when TMDb should fetch.
                        if self._queue_next_discover_tmdb_page(insert_at=self._discover_next_row_index):
                            self._discover_scroll_parked_rows = None
                            self._discover_scroll_parked_upper = None
                            debug_log(f"discover lazy load continues with a TMDb page at row {self._discover_next_row_index}",
                                      f"{len(self._discover_catalog_list) - self._discover_next_row_index} catalog rows left, none answered this filter")
                            self._load_next_discover_batch(req_id, batch_size=1)
                            return False

                    late_pending = False
                    if target_box and more_catalogs:
                        c = target_box.get_first_child()
                        while c is not None and not late_pending:
                            late_pending = bool(getattr(c, "_awaiting_late_row", False))
                            c = c.get_next_sibling()
                    if late_pending:
                        # Rows of this batch are still loading: the next batch
                        # would only compete with them for the same TMDb slots
                        # and push the rows on screen back. It starts when the
                        # last of them lands (_finish_discover_late_rows).
                        self._discover_resume_after_late = req_id
                        debug_log(f"discover next batch waits for this batch's slow rows (req_id={req_id})")
                        return False

                    # Gentle continuous background population of remaining catalog rows
                    if not more_catalogs:
                        self._set_discover_spinner_active(False)
                        self._discover_scroll_parked_rows = None
                        self._discover_scroll_parked_upper = None
                    elif is_home or has_content or getattr(self, "_discover_empty_batches", 0) < limit_empty:
                        def _schedule_next_batch():
                            self._discover_batch_timer_id = None
                            if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
                                self._set_discover_spinner_active(False)
                                return False
                            if getattr(self, "_discover_is_loading_rows", False):
                                return False
                            if hasattr(self, "main_stack") and self.main_stack.get_visible_child_name() != "library":
                                self._set_discover_spinner_active(False)
                                return False
                            if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "discover":
                                self._set_discover_spinner_active(False)
                                return False
                            current_cat = self.category_btn_stack.get_visible_child_name() if hasattr(self, "category_btn_stack") else None
                            if is_home and current_cat != "home":
                                self._set_discover_spinner_active(False)
                                return False
                            if not is_home and current_cat == "home":
                                self._set_discover_spinner_active(False)
                                return False
                            next_batch_size = min(4, len(self._discover_catalog_list) - self._discover_next_row_index) if is_home else 4
                            self._load_next_discover_batch(req_id, batch_size=next_batch_size)
                            return False

                        self._cancel_discover_batch_timer()
                        adj = self.discover_scrolled.get_vadjustment() if hasattr(self, "discover_scrolled") else None
                        page_size = adj.get_page_size() if adj else 0
                        upper = adj.get_upper() if adj else 0
                        value = adj.get_value() if adj else 0
                        is_screen_filled = bool(page_size > 0 and upper > page_size)
                        # Build rows ahead of the reader, not every catalog at
                        # once: each installed addon adds rows, and building all
                        # their cards on the UI thread froze the window at start.
                        # Once a screen and a half waits below the view, the rest
                        # load as the user scrolls (_on_discover_scroll).
                        rows_ahead = upper - (value + page_size)
                        if is_screen_filled and rows_ahead > max(1200, page_size * 1.5):
                            debug_log(f"discover lazy load waits for scrolling (req_id={req_id})",
                                      f"{len(self._discover_catalog_list) - self._discover_next_row_index} rows left")
                            self._set_discover_spinner_active(False)
                        else:
                            batch_delay = 40 if is_home else (40 if is_screen_filled else 20)
                            self._discover_batch_timer_id = GLib.timeout_add(batch_delay, _schedule_next_batch)
                    else:
                        self._set_discover_spinner_active(False)
                    if not has_content and (not more_catalogs or getattr(self, "_discover_empty_batches", 0) >= limit_empty):
                        # Evict the empty view from _discover_views so it won't be cached as blank
                        v_key = self._get_discover_view_key()
                        self._set_discover_spinner_active(False)
                        if hasattr(self, "_discover_views") and v_key in self._discover_views:
                            self._discover_views.pop(v_key, None)

                        self._append_discover_empty_state(target_box, active_l, active_c)
                    self._maybe_reveal_discover_feed(target_box)
                    return False

                GLib.idle_add(_finish_batch)
            except Exception as e:
                logger.error(f"Error in discover batch worker: {e}")
                def _reset_flag():
                    if req_id == getattr(self, "discover_request_id", 0):
                        self._discover_is_loading_rows = False
                        self._set_discover_spinner_active(False)
                    return False
                GLib.idle_add(_reset_flag)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_discover_late_rows(self, target_box):
        """After a slow row landed or failed: once nothing is loading and the
        page is still empty, say so instead of spinning forever."""
        if target_box is None or getattr(self, "discover_box", None) is not target_box:
            return
        if getattr(self, "_discover_is_loading_rows", False):
            return
        child = target_box.get_first_child()
        has_rows = False
        while child is not None:
            if getattr(child, "_awaiting_late_row", False):
                return
            if getattr(child, "_is_populated", False) or getattr(child, "_is_catalog_row", False):
                has_rows = True
            child = child.get_next_sibling()
        req_id = getattr(self, "discover_request_id", 0)
        more = self._discover_next_row_index < len(getattr(self, "_discover_catalog_list", ()) or ())
        if more:
            if getattr(self, "_discover_resume_after_late", None) == req_id:
                self._discover_resume_after_late = None
                debug_log(f"discover slow rows done, next batch starts (req_id={req_id})")
                self._load_next_discover_batch(req_id, batch_size=4)
            return
        if has_rows:
            return
        if _first_feed_child(target_box) is not None:
            return
        v_key = self._get_discover_view_key()
        if hasattr(self, "_discover_views"):
            self._discover_views.pop(v_key, None)
        self._set_discover_spinner_active(False)
        active_l = getattr(self, "current_language", None)
        if not isinstance(active_l, str) or active_l in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            active_l = None
        active_c = getattr(self, "current_country", None)
        if not isinstance(active_c, str) or active_c in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            active_c = None
        self._append_discover_empty_state(target_box, active_l, active_c)

    def _make_discover_row_card(self, it, row_info, base_index):
        """A catalog row's card for ``it``, or None when it is hidden (adult,
        unreleased, watched)."""
        from .movie_widget import MovieWidget
        from . import database, api
        if database.is_adult_content_hidden() and (api.is_adult_item(it) or api.is_content_filtered(it)):
            return None
        if api.is_hidden_unreleased(it):
            return None
        if database.is_hidden_watched(it):
            return None
        c_id = row_info.get("catalog_id")
        if not it.get("type"):
            it["type"] = row_info.get("media_type", "movie")
        if not it.get("catalog_name"):
            it["catalog_name"] = row_info.get("catalog_name", c_id)
        if not it.get("catalog_id"):
            it["catalog_id"] = c_id
        if not it.get("manifest_url"):
            it["manifest_url"] = row_info.get("manifest_url")
        if not it.get("addon_name"):
            it["addon_name"] = row_info.get("addon_name") or ""
        card = MovieWidget(it, self._on_movie_clicked)
        card._hide_when_watched = True
        card._discover_base_index = base_index
        card.set_hexpand(False)
        self._fit_discover_row_card(card)
        card.set_visible(self._discover_result_matches_item(it))
        return card

    def _fetch_tmdb_catalog_row_page(self, row_info, page, abort_ev=None, cache_only=False, fallback=False,
                                     on_progress=None):
        """One page of a built-in TMDb catalog row (Popular, Trending, ...),
        with hidden titles removed, and TMDb's page count (0 when unknown).

        ``cache_only`` returns None for a page not cached yet instead of
        fetching it. ``fallback`` asks Cinemeta when TMDb gives nothing for an
        unfiltered row. ``on_progress(done, total)`` follows the age-rating
        lookups (see prefilter_kids_safe_items)."""
        from . import api, database, tmdb_helper
        m_type = row_info.get("media_type", "movie")
        c_id = row_info.get("catalog_id")
        r_genre = row_info.get("genre") or getattr(self, "current_genre", None)
        r_year = row_info.get("year") or getattr(self, "current_year", None)
        r_lang = row_info.get("language") or getattr(self, "current_language", None)
        r_country = row_info.get("country") or getattr(self, "current_country", None)
        r_network = row_info.get("network") or getattr(self, "current_network", None)
        total_pages = 0
        tmdb_key = (
            f"tmdb-default:{c_id}:{m_type}:p{page}:"
            f"row{DISCOVER_ROW_CARD_LIMIT}:{r_genre}:{r_year}:{r_lang}:{r_country}:{r_network}"
        )
        page_items = database.get_cached_catalog(
            tmdb_key, max_age_hours=database.CATALOG_CACHE_HOURS
        )
        if not page_items:
            if cache_only:
                return None, 0
            page_items, page_total = tmdb_helper.fetch_default_tmdb_catalog_page(
                catalog_id=c_id,
                media_type=m_type,
                page=page,
                limit=DISCOVER_ROW_CARD_LIMIT,
                genre=r_genre,
                year=r_year,
                language=r_lang,
                country=r_country,
                network=r_network,
            )
            total_pages = int(page_total or 0)
            if (fallback and not page_items and c_id != tmdb_helper.TMDB_HINDI_CATALOG_ID
                    and not (r_genre or r_year or r_lang or r_country or r_network)):
                # Fallback to Cinemeta if TMDb is unreachable
                cinemeta_cat_id = "year" if c_id == "new-on-streaming" else ("imdbRating" if c_id == "top-rated" else "top")
                page_items = api.fetch_items(
                    media_type=m_type,
                    catalog_id=cinemeta_cat_id,
                    catalog_url="https://v3-cinemeta.strem.io/manifest.json",
                    page=page,
                    is_cancelled=(lambda: _is_event_set(abort_ev))
                ) or []
            if page_items and not _is_event_set(abort_ev):
                database.save_cached_catalog(tmdb_key, page_items)
        if database.is_adult_content_hidden():
            page_items = api.prefilter_kids_safe_items(page_items or [], media_type=m_type,
                                                       on_progress=on_progress)
        return [it for it in (page_items or [])
                if not api.is_hidden_unreleased(it) and not database.is_hidden_watched(it)], total_pages

    def _top_up_tmdb_catalog_row(self, row, row_info, have, catalog_rows):
        """Fetch the rest of a TMDb catalog row's pages after it is shown.

        The row first shows its first page; the pages that fill it to
        DISCOVER_ROW_CARD_LIMIT come here, in the background, so a fresh
        install shows Home rows before every title's age rating is checked."""
        first = int(row_info.get("_tmdb_topup_page") or 0)
        if not first or have >= DISCOVER_ROW_CARD_LIMIT:
            return
        from . import api, database
        m_type = row_info.get("media_type", "movie")
        last = max(1, int(row_info.get("tmdb_page") or 1)) + DISCOVER_ROW_FILL_PAGES
        total_pages = int(row_info.get("tmdb_total_pages") or 0)
        known = {str(c.movie_data.get("id")) for c in _row_cards(row) if c.movie_data.get("id")}
        request_id = getattr(self, "discover_request_id", 0)
        abort_ev = getattr(self, "_discover_abort_event", None)

        def _still_wanted():
            return (getattr(self, "discover_request_id", 0) == request_id
                    and not _is_event_set(abort_ev))

        def _add(new_items):
            if not _still_wanted() or row.get_parent() is None:
                return False
            database.hydrate_items_from_metadata(new_items, media_type=m_type)
            base = len(_row_cards(row))
            for i, it in enumerate(new_items):
                card = self._make_discover_row_card(it, row_info, base + i)
                if card is not None:
                    _append_row_card(row, card)
            if catalog_rows > 1 and hasattr(self, "_reflow_stacked_rows"):
                self._reflow_stacked_rows()
            return False

        def _worker():
            total = have
            for page in range(first, last + 1):
                if total >= DISCOVER_ROW_CARD_LIMIT or not _still_wanted():
                    break
                if total_pages and page > total_pages:
                    break
                try:
                    items, _t = self._fetch_tmdb_catalog_row_page(row_info, page, abort_ev)
                except Exception as e:
                    debug_log(f"TMDb row top-up page {page} failed: {e}")
                    break
                fresh = []
                for it in items or []:
                    key = str(it.get("id") or "")
                    if key and key not in known:
                        known.add(key)
                        fresh.append(it)
                if not items:
                    break
                fresh = fresh[: max(0, DISCOVER_ROW_CARD_LIMIT - total)]
                if fresh:
                    total += len(fresh)
                    GLib.idle_add(_add, fresh)
            debug_log(f"TMDb row top-up done: '{row_info.get('title')}' -> {total} cards")

        threading.Thread(target=api.run_in_background_requests, args=(_worker,),
                         daemon=True, name="TmdbRowTopUp").start()

    # Extra catalog pages a stacked row may fetch to fill its rows.
    STACKED_ROW_MAX_EXTRA_PAGES = 4

    def _top_up_stacked_row(self, row, row_info, have, card_width, max_rows):
        """Fetch the catalog's next pages in the background until a stacked
        row has enough titles to fill its rows across the window (Catalog
        Rows above 1; Home's first page alone fills about one row)."""
        if row_info.get("_source") in (
            "genre_cache", "tmdb_search", "catalog_search", "tmdb_network", "tmdb_country",
            "local_cache", "continue_watching",
        ):
            return
        if any(getattr(self, a, None) for a in (
            "current_genre", "current_year", "current_language", "current_country", "current_network",
        )):
            return  # filtered rows: later pages are not the same listing
        m_type = row_info.get("media_type", "movie")
        c_id = row_info.get("catalog_id")
        m_url = row_info.get("manifest_url")
        if not c_id or not m_url or card_width <= 0:
            return
        from . import appearance, api, database
        viewport = getattr(self, "discover_scrolled", None)
        width = viewport.get_width() if viewport and hasattr(viewport, "get_width") else 0
        if width <= 0 and hasattr(self, "get_width"):
            width = self.get_width()
        usable = max(1, (width or 1920) - 2 * appearance.EDGE_INSET)
        per_row = max(1, int((usable + appearance.CARD_GAP) // (card_width + appearance.CARD_GAP)))
        # A little past full rows, so a wider window or watched titles do not leave gaps.
        target = min(DISCOVER_ROW_CARD_LIMIT * max_rows, per_row * max_rows + per_row)
        if have >= target:
            return
        known = {str(c.movie_data.get("id")) for c in _row_cards(row) if c.movie_data.get("id")}
        request_id = getattr(self, "discover_request_id", 0)

        def _still_wanted():
            return row.get_root() is not None and getattr(self, "discover_request_id", 0) == request_id

        def _add(new_items):
            if not _still_wanted():
                return False
            database.hydrate_items_from_metadata(new_items, media_type=m_type)
            base = len(_row_cards(row))
            for i, it in enumerate(new_items):
                card = self._make_discover_row_card(it, row_info, base + i)
                if card is not None:
                    _append_row_card(row, card)
            self._reflow_stacked_rows()
            return False

        def _worker():
            total = have
            for page in range(2, 2 + self.STACKED_ROW_MAX_EXTRA_PAGES):
                if total >= target:
                    break
                try:
                    items = api.fetch_items(
                        media_type=m_type, catalog_id=c_id, catalog_url=m_url,
                        page=page, limit=DISCOVER_ROW_CARD_LIMIT, timeout=4.0,
                    ) or []
                except Exception as e:
                    debug_log(f"stacked row top-up page {page} failed: {e}")
                    break
                fresh = []
                for it in items:
                    key = str(it.get("id") or "")
                    if not key or key in known:
                        continue
                    if m_type and not api.is_item_type_compatible(it, m_type):
                        continue
                    known.add(key)
                    fresh.append(it)
                if not fresh:
                    break  # last page, or a catalog that ignores paging
                if database.is_adult_content_hidden():
                    fresh = api.prefilter_kids_safe_items(
                        fresh, media_type=m_type,
                        # Worker thread: no GTK calls, the request id is enough.
                        is_cancelled=lambda: getattr(self, "discover_request_id", 0) != request_id)
                    if not fresh:
                        continue
                fresh = fresh[: max(0, target - total)]
                total += len(fresh)
                GLib.idle_add(_add, fresh)

        threading.Thread(target=api.run_in_background_requests, args=(_worker,), daemon=True, name="StackedRowTopUp").start()

    def _populate_discover_row_slot(self, slot, row_info, items, target_box, partial=False):
        """Build a Home/Discover row in ``slot``. With ``partial`` the items
        are the row's first titles whose age ratings are confirmed; a later
        call on the same slot adds the rest to the row already shown."""
        if not items or not slot:
            return
        if getattr(slot, "_is_populated", False) and getattr(slot, "_sec_row", None) is not None:
            self._extend_discover_row_slot(slot, items, partial=partial)
            return
        if getattr(target_box, "_hold_reveal", False):
            slot.set_visible(False)
            slot._hidden_for_reveal = True
        else:
            self._remove_discover_loading_placeholder(target_box)
        debug_log(
            f"_populate_discover_row_slot START: '{row_info.get('title', 'Catalog')}'",
            f"{len(items)} cards",
        )
        from .movie_widget import MovieWidget
        from . import database, api

        m_type = row_info.get("media_type", "movie")
        c_id = row_info.get("catalog_id")
        m_url = row_info.get("manifest_url")
        row_title = row_info.get("title", "Catalog")
        c_name = row_info.get("catalog_name", c_id)
        current_g = getattr(self, "current_genre", None)
        current_y = getattr(self, "current_year", None)
        if current_g and current_g not in row_title:
            row_title = f"{row_title} · {current_g}"
        if current_y and current_y not in row_title:
            row_title = f"{row_title} · {current_y}"

        sec_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sec_header.add_css_class("discover-section-header")
        if target_box and _first_feed_child(target_box) == slot:
            sec_header.add_css_class("first-section-header")

        sec_title = Gtk.Label(label=row_title, halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        sec_title.add_css_class("discover-section-title")
        sec_header.append(sec_title)

        see_all_btn = Gtk.Button(label=_("See All"))
        see_all_btn.add_css_class("discover-see-all-btn")
        see_all_btn.add_css_class("flat")
        see_all_btn.set_halign(Gtk.Align.END)
        see_all_btn.set_valign(Gtk.Align.CENTER)
        see_all_btn.set_hexpand(True)
        if row_info.get("_source") in ("genre_cache", "tmdb_search", "catalog_search"):
            see_all_btn.set_visible(False)

        cat_obj = {
            "catalog_id": c_id,
            "catalog_name": c_name,
            "manifest_url": m_url,
            "display_name": row_title,
            "_source": row_info.get("_source"),
            "tmdb_sort": row_info.get("tmdb_sort"),
        }
        if row_info.get("_source") == "tmdb_network":
            see_all_btn.connect("clicked", lambda *_a: self._open_network_see_all())
        else:
            see_all_btn.connect("clicked", lambda *a, cat_dict=cat_obj, m_type_val=m_type, title_val=row_title: getattr(self, "_open_catalog_grid")(m_type_val, cat_dict, title_val))
        sec_header.append(see_all_btn)

        sec_scroll = Gtk.ScrolledWindow()
        sec_scroll.set_hexpand(True)
        sec_scroll.add_css_class("discover-row-scroll")
        sec_carousel = _wrap_horizontal_carousel(sec_scroll)

        from . import appearance
        if appearance.is_live_tv_or_radio_type(m_type):
            sec_carousel.add_css_class("live-tv-scroll")
            sec_carousel._is_live_tv_scroll = True
        catalog_rows = 1 if appearance.is_live_tv_or_radio_type(m_type) else app_prefs.get("home_catalog_rows")

        sort_mode = str(getattr(self, "current_sort", "") or "").strip().lower()
        items = [it for it in (items or []) if not api.is_hidden_unreleased(it)]
        row_id = str(row_info.get("catalog_id") or "").lower()
        row_name = str(row_info.get("catalog_name") or row_info.get("title") or "").lower()
        is_date_row = (
            row_info.get("tmdb_sort") == "date"
            or any(k in row_id or k in row_name for k in ("new", "recent", "latest", "last added"))
        )
        if row_info.get("_source") == "tmdb_catalog" and row_info.get("tmdb_sort") == "date":
            items = sorted(items, key=lambda item: str(item.get("release_date") or ""), reverse=True)
        elif is_date_row and sort_mode in ("recent", "new", "latest", "last added"):
            items = sorted(items, key=_discover_item_release_sort_key, reverse=True)

        base_item_order = {id(item): index for index, item in enumerate(items)}
        # Drop watched titles before taking the row's share, so the titles
        # after them fill the row instead of leaving it short.
        display_items = [it for it in items if not database.is_hidden_watched(it)][:DISCOVER_ROW_CARD_LIMIT * catalog_rows]
        if row_info.get("_source") == "tmdb_country" and target_box is not None:
            # What this view already showed; the next TMDb page is fetched
            # against a snapshot of the set taken on the main thread.
            seen_ids = getattr(target_box, "_tmdb_seen_ids", None)
            if seen_ids is None:
                seen_ids = set()
                target_box._tmdb_seen_ids = seen_ids
            seen_ids.update(str(it.get("id")) for it in display_items if it.get("id"))
        database.hydrate_items_from_metadata(display_items, media_type=m_type)
        row_cards = []
        for it in display_items:
            card = self._make_discover_row_card(
                it, row_info, base_item_order.get(id(it), len(base_item_order)))
            if card is not None:
                row_cards.append((card, it))

        line_width = appearance.item_card_metrics(row_cards[0][1])[0] if row_cards else 0
        sec_row = _new_card_row(catalog_rows, self._stacked_row_count(catalog_rows, len(row_cards), line_width))
        sec_row._is_discover_row_box = True
        for card, _item in row_cards:
            _append_row_card(sec_row, card)
        if catalog_rows > 1 and hasattr(self, "_queue_stacked_rows_reflow"):
            # Built before the window reached its final size: fit it once laid out.
            self._queue_stacked_rows_reflow()
            # A partial row tops up from later pages only once its own
            # page is complete (_extend_discover_row_slot).
            if hasattr(self, "_top_up_stacked_row") and not partial:
                self._top_up_stacked_row(sec_row, row_info, len(display_items), line_width, catalog_rows)

        slot._sec_row = sec_row
        slot._row_info = row_info
        slot._row_limit = DISCOVER_ROW_CARD_LIMIT * catalog_rows
        slot._row_max_lines = catalog_rows
        slot._row_partial = partial

        if row_info.get("_source") == "tmdb_catalog" and row_info.get("_tmdb_topup_page"):
            topup = (lambda r=sec_row, ri=row_info, n=len(display_items), cr=catalog_rows:
                     self._top_up_tmdb_catalog_row(r, ri, n, cr))
            if getattr(target_box, "_hold_reveal", False):
                # Behind the loading screen the next rows need TMDb's request
                # slots more than these off-screen cards: start at reveal.
                target_box._deferred_topups = getattr(target_box, "_deferred_topups", []) + [topup]
            else:
                topup()

        sec_scroll.set_child(sec_row)
        slot.append(sec_header)
        slot.append(sec_carousel)
        slot._is_populated = True
        slot._is_catalog_row = True
        debug_log(f"_populate_discover_row_slot appended row: '{row_title}' ({len(display_items)} cards)")
        self._collect_home_hero_row(target_box, m_type, c_id, c_name,
                                    [c.movie_data for c in _row_cards(sec_row)])
        if getattr(target_box, "_home_hero", None) is not None:
            self._queue_home_hero_fit()
        self._report_discover_loading(target_box, None)
        self._maybe_reveal_discover_feed(target_box)

    def _extend_discover_row_slot(self, slot, items, partial=False):
        """Add to a row already shown the titles of ``items`` it lacks (the
        rest of a row first shown with its first confirmed cards)."""
        from . import api, appearance, database
        row = slot._sec_row
        row_info = getattr(slot, "_row_info", {}) or {}
        cards = _row_cards(row)
        known = {str(c.movie_data.get("id")) for c in cards
                 if getattr(c, "movie_data", None) and c.movie_data.get("id")}
        room = max(0, getattr(slot, "_row_limit", DISCOVER_ROW_CARD_LIMIT) - len(cards))
        fresh = [it for it in items
                 if str(it.get("id")) not in known
                 and not api.is_hidden_unreleased(it)
                 and not database.is_hidden_watched(it)][:room]
        if fresh:
            database.hydrate_items_from_metadata(fresh, media_type=row_info.get("media_type", "movie"))
            base = len(cards)
            for i, it in enumerate(fresh):
                card = self._make_discover_row_card(it, row_info, base + i)
                if card is not None:
                    _append_row_card(row, card)
            if getattr(row, "_row_lines", None):
                self._queue_stacked_rows_reflow()
        debug_log(f"_populate_discover_row_slot topped up row: '{row_info.get('title', 'Catalog')}'",
                  f"+{len(fresh)} cards ({'partial' if partial else 'complete'})")
        if not partial and getattr(slot, "_row_partial", False):
            slot._row_partial = False
            max_lines = getattr(slot, "_row_max_lines", 1)
            cards = _row_cards(row)
            if max_lines > 1 and cards and hasattr(self, "_top_up_stacked_row"):
                line_width = appearance.item_card_metrics(cards[0].movie_data)[0]
                self._top_up_stacked_row(row, row_info, len(cards), line_width, max_lines)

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
