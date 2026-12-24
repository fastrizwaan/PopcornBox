# window_card_layout.py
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

"""Sizing feed and grid cards to the window: card metrics, stacked rows, reflowing them when the width changes, and restyling cards when the appearance preferences change."""

import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from . import app_prefs
from .window_common import DISCOVER_ROW_CARD_LIMIT
from .window_discover import _reflow_card_row
from .window_discover import _row_cards


class CardLayoutMixin:
    """Sizing feed and grid cards to the window: card metrics, stacked rows, reflowing them when the width changes, and restyling cards when the appearance preferences change."""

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
        # Each entry carries the live TV/radio metrics of the grid it is in (one
        # mixing them with other titles gives them the ordinary shape) and the
        # metrics of all its cards, when the grid has one fixed shape (Unique).
        stack = [(root, live_metrics, None)]
        while stack:
            w, grid_live_metrics, fixed_metrics = stack.pop()
            if isinstance(w, Gtk.FlowBox):
                grid_live_metrics = grid_shapes.live_metrics_for(w, card_metrics, live_metrics)
                fixed_metrics = grid_shapes.fixed_metrics(w, card_metrics, live_metrics)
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
                if fixed_metrics is not None:
                    metrics = fixed_metrics
                elif is_cw:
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
                    stack.append((child, grid_live_metrics, fixed_metrics))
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
