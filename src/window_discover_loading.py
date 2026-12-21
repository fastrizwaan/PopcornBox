# window_discover_loading.py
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
from . import i18n
from .window_discover import (
    _first_feed_child,
)

"""The Home/Discover loading screen, revealing the feed once rows are in, and the empty state."""

import gi
from gettext import gettext as _
import time
from .utils import (
    debug_log,
)
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk


def N_(message):
    """Mark a string for translation without translating it yet."""
    return message


class DiscoverLoadingMixin:
    """The Home/Discover loading screen, revealing the feed once rows are in, and the empty state."""

    def _show_discover_loading_placeholder(self, target_box):
        """A spinner in the middle of a page that has nothing on it yet: a slow
        first fetch (an empty cache on a new install) leaves the page blank
        for many seconds otherwise."""
        if target_box is None or getattr(target_box, "_has_empty_label", False):
            return
        if _first_feed_child(target_box) is not None:
            child = target_box.get_first_child()
            while child is not None:
                if getattr(child, "_is_catalog_row", False) or getattr(child, "_is_populated", False):
                    return
                child = child.get_next_sibling()
        if getattr(target_box, "_loading_placeholder", None) is not None:
            return
        from . import database
        first_launch = not database.get_setting("home_loaded_once", False)
        is_home = getattr(target_box, "_is_home_feed", False)
        if is_home and not first_launch:
            # Later launches load Home from the cache in about a second, and
            # the banner is already up (_seed_home_hero_from_cache): no
            # loading screen for everyday use.
            return

        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        holder._is_loading_placeholder = True
        holder.add_css_class("discover-loading")
        holder.set_halign(Gtk.Align.CENTER)
        holder.set_valign(Gtk.Align.CENTER)
        holder.set_vexpand(True)
        holder.set_margin_top(24)
        holder.set_margin_bottom(24)
        try:
            from gi.repository import Adw
            spinner = Adw.Spinner()
        except (ImportError, AttributeError):
            spinner = Gtk.Spinner()
            spinner.start()
        spinner.set_size_request(48, 48)
        spinner.set_halign(Gtk.Align.CENTER)
        spinner.set_margin_bottom(12)
        holder.append(spinner)

        if is_home and first_launch:
            title_text = _("Setting up PopcornBox")
            note_text = _("This takes a few seconds the first time. After that, PopcornBox opens right away.")
        elif is_home:
            title_text = _("Loading Home")
            note_text = ""
        else:
            title_text = _("Loading catalogs")
            note_text = ""
        title = Gtk.Label(label=title_text)
        title.add_css_class("title-2")
        title.set_justify(Gtk.Justification.CENTER)
        holder.append(title)

        status = Gtk.Label(label=_("Getting ready…"))
        status.add_css_class("dim-label")
        status.set_wrap(True)
        status.set_justify(Gtk.Justification.CENTER)
        status.set_max_width_chars(48)
        holder.append(status)

        bar = Gtk.ProgressBar()
        bar.set_size_request(240, -1)
        bar.set_halign(Gtk.Align.CENTER)
        bar.set_margin_top(14)
        bar.set_visible(is_home and first_launch)
        holder.append(bar)
        holder._progress_bar = bar

        note = Gtk.Label(label=note_text)
        note.add_css_class("caption")
        note.add_css_class("dim-label")
        note.set_wrap(True)
        note.set_justify(Gtk.Justification.CENTER)
        note.set_max_width_chars(48)
        note.set_margin_top(12)
        note.set_visible(bool(note_text))
        holder.append(note)

        holder._status_label = status
        holder._progress = {}
        holder._tick = 0
        target_box.append(holder)
        target_box._loading_placeholder = holder

        def _rotate():
            # Several rows load at once: take turns naming them, so the line
            # keeps moving while a slow one is still out.
            if getattr(target_box, "_loading_placeholder", None) is not holder:
                return False
            holder._tick += 1
            self._report_discover_loading(target_box, None)
            return True
        GLib.timeout_add(2500, _rotate)
        if is_home and first_launch:
            # The first Home is shown in one piece: rows that finish are kept
            # hidden until every row (and its banner) is ready, see
            # _maybe_reveal_discover_feed. The cap stops one slow addon from
            # holding the whole page back.
            target_box._hold_reveal = True

            def _cap():
                if getattr(target_box, "_hold_reveal", False):
                    debug_log("Home reveal cap reached; showing the rows that are ready")
                    self._reveal_discover_feed(target_box)
                return False
            GLib.timeout_add_seconds(self.HOME_REVEAL_CAP_SECONDS, _cap)

    # Longest the Home loading screen waits for every row before showing
    # whatever is ready.
    HOME_REVEAL_CAP_SECONDS = 45

    def _maybe_reveal_discover_feed(self, target_box):
        """Show a held Home feed once every row has landed or failed.

        Rows still topping up from later TMDb pages do not hold it: those
        cards go past the right edge of the window (about 11 s more on a
        fresh install for titles nobody sees yet)."""
        if target_box is None or not getattr(target_box, "_hold_reveal", False):
            return
        if getattr(self, "discover_box", None) is not target_box:
            return
        if getattr(self, "_discover_is_loading_rows", False):
            return
        if self._discover_next_row_index < len(getattr(self, "_discover_catalog_list", ()) or ()):
            return
        child = target_box.get_first_child()
        while child is not None:
            if getattr(child, "_awaiting_late_row", False):
                return
            child = child.get_next_sibling()
        if getattr(target_box, "_home_hero", None) is None and getattr(target_box, "_pending_hero", None) is None and (
                getattr(target_box, "_hero_pool", None) or getattr(target_box, "_hero_fallback", None)):
            # Rows are in before the banner's collect delay ran out: build it
            # now so its first image can load before the page shows.
            self._build_home_hero_from_pool(target_box)
        hero = getattr(target_box, "_pending_hero", None)
        if hero is not None and not hero.first_image_ready():
            started = getattr(target_box, "_hero_wait_started", None)
            if started is None:
                started = target_box._hero_wait_started = time.monotonic()
                self._report_discover_loading(target_box, None)
            if time.monotonic() - started < self.HOME_HERO_IMAGE_WAIT_SECONDS:
                if not getattr(target_box, "_hero_wait_timer", 0):
                    def _again():
                        target_box._hero_wait_timer = 0
                        self._maybe_reveal_discover_feed(target_box)
                        return False
                    target_box._hero_wait_timer = GLib.timeout_add(100, _again)
                return
            debug_log("Home banner image still loading; revealing without it")
        self._reveal_discover_feed(target_box)

    def _reveal_discover_feed(self, target_box):
        if target_box is None or not getattr(target_box, "_hold_reveal", False):
            return
        target_box._hold_reveal = False
        pending = getattr(target_box, "_pending_hero", None)
        if pending is not None:
            target_box._pending_hero = None
            self._attach_home_hero(target_box, pending)
        elif getattr(target_box, "_home_hero", None) is None and (
                getattr(target_box, "_hero_pool", None) or getattr(target_box, "_hero_fallback", None)):
            self._build_home_hero_from_pool(target_box)
        shown = 0
        child = target_box.get_first_child()
        while child is not None:
            if getattr(child, "_hidden_for_reveal", False):
                child._hidden_for_reveal = False
                child.set_visible(True)
            if getattr(child, "_is_populated", False):
                shown += 1
            child = child.get_next_sibling()
        debug_log(f"Home revealed with {shown} rows")
        if shown:
            self._remove_discover_loading_placeholder(target_box)
            # Later starts are served from the cache in a second or two and
            # show rows as they land instead.
            try:
                from . import database
                database.set_setting("home_loaded_once", True)
            except Exception:
                pass
        if getattr(target_box, "_home_hero", None) is not None:
            from . import hero_header, window_backdrop
            self._queue_home_hero_fit()
            hero_header.queue_update(self)
            window_backdrop.queue_update(self)
        if hasattr(self, "_queue_stacked_rows_reflow"):
            self._queue_stacked_rows_reflow()
        for topup in getattr(target_box, "_deferred_topups", None) or []:
            topup()
        target_box._deferred_topups = []

    def _report_discover_loading(self, target_box, row_title, finished=False):
        """Tell the loading screen a row started or finished (``row_title``),
        or only that something changed (None). Safe from any thread."""
        def _apply():
            holder = getattr(target_box, "_loading_placeholder", None) if target_box is not None else None
            if holder is None or not hasattr(holder, "_progress"):
                return False
            progress = holder._progress
            if row_title is not None:
                if finished:
                    progress.pop(row_title, None)
                else:
                    progress.pop(row_title, None)
                    progress[row_title] = True  # newest last
            rows_total = len(getattr(self, "_discover_catalog_list", ()) or ())
            ready = 0
            c = target_box.get_first_child()
            while c is not None:
                if getattr(c, "_is_populated", False):
                    ready += 1
                c = c.get_next_sibling()
            hero_wait = getattr(target_box, "_hero_wait_started", None) is not None
            in_flight = list(progress)
            if in_flight:
                # Newest first, then the others in turn.
                in_flight = [in_flight[-1 - getattr(holder, "_tick", 0) % len(in_flight)]]
            holder._status_label.set_label(self._discover_loading_text(in_flight, hero_wait))
            bar = getattr(holder, "_progress_bar", None)
            if bar is not None and rows_total:
                # The banner is the last step: rows fill the bar up to 90 %.
                frac = 0.9 * ready / rows_total
                if hero_wait or ready >= rows_total:
                    frac = 0.95
                bar.set_fraction(max(bar.get_fraction(), min(1.0, frac)))
            return False
        GLib.idle_add(_apply)

    # What the loading screen says while a built-in row loads.
    _LOADING_PHRASES = {
        ("popular", "movie"): N_("Finding the most popular movies right now…"),
        ("popular", "series"): N_("Rounding up the shows everyone talks about…"),
        ("new-on-streaming", "movie"): N_("Checking what just landed on streaming…"),
        ("new-on-streaming", "series"): N_("Looking for new episodes and fresh series…"),
        ("trending", "movie"): N_("Seeing what's trending this week…"),
        ("trending", "series"): N_("Catching up on this week's trending shows…"),
        ("top-rated", "movie"): N_("Digging up the all-time great films…"),
        ("top-rated", "series"): N_("Picking the highest-rated series…"),
    }

    def _discover_loading_text(self, rows_in_flight, hero_wait=False):
        if hero_wait:
            return _("Setting the spotlight…")
        if not rows_in_flight:
            return _("Putting it all together…")
        name = rows_in_flight[-1]
        for row in getattr(self, "_discover_catalog_list", ()) or ():
            if row.get("title") == name:
                phrase = self._LOADING_PHRASES.get((row.get("catalog_id"), row.get("media_type")))
                if phrase:
                    return _(phrase)
                break
        return _("Loading {row}…").format(row=i18n.display(name))

    def _remove_discover_loading_placeholder(self, target_box):
        holder = getattr(target_box, "_loading_placeholder", None) if target_box is not None else None
        if holder is None:
            return
        target_box._loading_placeholder = None
        if holder.get_parent() is target_box:
            target_box.remove(holder)

    def _append_discover_empty_state(self, target_box, active_l=None, active_c=None):
        """The "No items found" message and its Show All Catalogs button."""
        if target_box is None or getattr(target_box, "_has_empty_label", False):
            return
        self._remove_discover_loading_placeholder(target_box)
        empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        empty_box.set_valign(Gtk.Align.CENTER)
        empty_box.set_halign(Gtk.Align.CENTER)
        empty_box.set_margin_top(60)

        if active_l:
            empty_lbl = Gtk.Label(label=_("No items found for this language."))
        elif active_c:
            empty_lbl = Gtk.Label(label=_("No items found for this country."))
        elif getattr(self, "current_year", None):
            empty_lbl = Gtk.Label(label=_("No items found for this year."))
        elif getattr(self, "current_genre", None):
            empty_lbl = Gtk.Label(label=_("No items found for this genre."))
        else:
            empty_lbl = Gtk.Label(label=_("No items found."))
        empty_lbl.add_css_class("title-3")
        empty_lbl.add_css_class("dim-label")
        empty_box.append(empty_lbl)

        reset_btn = Gtk.Button(label=_("Show All Catalogs"))
        reset_btn.add_css_class("pill")
        reset_btn.add_css_class("suggested-action")
        reset_btn.set_halign(Gtk.Align.CENTER)

        def _on_reset_empty_batch(_b):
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

        reset_btn.connect("clicked", _on_reset_empty_batch)
        empty_box.append(reset_btn)

        if target_box:
            target_box.append(empty_box)
            target_box._has_empty_label = True
