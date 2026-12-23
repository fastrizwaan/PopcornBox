# window_home_hero.py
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
    home_hero_target_height,
)

"""The Home hero banner: collecting its slides from the first rows, attaching it and fitting its height."""

import gi
import itertools
import random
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
from gi.repository import GLib
from . import app_prefs
from .window_common import (
    _extract_active_discover_query,
)


# Settings that change the height of the row under the banner.
HERO_FIT_PREFS = ("continue_watching_landscape", "poster_landscape", "live_tv_landscape",
                  "poster_card_auto", "poster_card_width", "poster_labels_movie", "poster_labels_series",
                  "poster_labels_anime", "poster_labels_live")


def hero_fit_prefs(one_source=False):
    """Those settings as text, starting with whether Continue Watching shows
    (``one_source``: Home is filled from one addon or plugin). How many rows it
    has does not count: they go on below the fold."""
    cw = bool(app_prefs.get("home_cw_rows")) and (not one_source or bool(app_prefs.get("home_cw_other_sources")))
    return "|".join([str(cw)] + [str(app_prefs.get(k)) for k in HERO_FIT_PREFS])


class HomeHeroMixin:
    """The Home hero banner: collecting its slides from the first rows, attaching it and fitting its height."""

    # Longest the rows wait for the banner's first image once they are in.
    HOME_HERO_IMAGE_WAIT_SECONDS = 5

    # How long the banner waits for the rest of its source rows after the
    # first Home row arrives (they usually come in together).
    HOME_HERO_COLLECT_MS = 800

    HOME_HERO_COLLECT_RETRIES = 4

    def _collect_home_hero_row(self, target_box, m_type, c_id, c_name, items):
        """Gather the Home rows the banner picks from (Popular / New on
        streaming, movies and series); build it once all four are in, or
        shortly after the first row. Without any of them, the first row with
        backdrops is used, as before."""
        if target_box is None or not getattr(target_box, "_is_home_feed", False):
            return
        if getattr(target_box, "_home_hero", None) is not None:
            return
        if getattr(target_box, "_pending_hero", None) is not None:
            return
        from .home_hero import HERO_SOURCE_COUNT, hero_source_key
        pool = getattr(target_box, "_hero_pool", None)
        if pool is None:
            pool = target_box._hero_pool = {}
        key = hero_source_key(m_type, c_id, c_name)
        if key is None and getattr(target_box, "_home_source", None) and items:
            # Home filled from one source: its first rows feed the banner.
            key = ("source", str(m_type), str(c_id))
        if key is not None:
            pool[key] = list(items or [])
        elif getattr(target_box, "_hero_fallback", None) is None and items:
            target_box._hero_fallback = list(items)
        if len(pool) >= HERO_SOURCE_COUNT:
            self._build_home_hero_from_pool(target_box)
            return
        if not getattr(target_box, "_hero_collect_pending", False):
            target_box._hero_collect_pending = True

            tries = [0]

            def _later():
                # Source rows not in yet (slow network): wait a little longer
                # before settling for the fallback row.
                if not getattr(target_box, "_hero_pool", None) and tries[0] < self.HOME_HERO_COLLECT_RETRIES:
                    tries[0] += 1
                    return GLib.SOURCE_CONTINUE
                self._build_home_hero_from_pool(target_box)
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(self.HOME_HERO_COLLECT_MS, _later)

    def _build_home_hero_from_pool(self, target_box):
        if getattr(target_box, "_home_hero", None) is not None:
            return
        if getattr(target_box, "_pending_hero", None) is not None:
            return
        from . import hero_details
        from .home_hero import HERO_MAX_ITEMS, mix_hero_items
        from .movie_widget import image_is_cached
        pool = getattr(target_box, "_hero_pool", None) or {}
        items = mix_hero_items([pool[k] for k in sorted(pool)])
        if not items:
            items = list(getattr(target_box, "_hero_fallback", None) or [])
        candidates = self._home_hero_candidates(target_box, pool)
        if not any(hero_details.hero_url(it) for it in items):
            # No catalog sent any wide picture: start from the posters.
            items = [{**it, "background": it.get("medium_cover_image") or it.get("poster")} for it in candidates]
        if not items:
            # Nothing usable yet: let the next row try again.
            target_box._hero_collect_pending = False
            return
        # Artwork found on an earlier visit is used from the start.
        picks = []
        for item in items[:HERO_MAX_ITEMS]:
            better = None if hero_details.has_backdrop(item) else hero_details.saved_version(item)
            picks.append(better if better and image_is_cached(hero_details.hero_url(better)) else item)
        self._maybe_add_home_hero(target_box, picks + items[HERO_MAX_ITEMS:])
        if getattr(target_box, "_home_hero", None) is not None:
            self._queue_home_hero_fit()
        self._improve_home_hero(target_box, candidates)

    def _home_hero_candidates(self, target_box, pool):
        """The movies and series the banner may show, taken in turn from each
        source row, in random order."""
        from . import appearance
        groups = [list(pool[k]) for k in sorted(pool)] or [list(getattr(target_box, "_hero_fallback", None) or [])]
        for group in groups:
            random.shuffle(group)
        candidates, seen = [], set()
        for item in (it for turn in itertools.zip_longest(*groups) for it in turn):
            item_id = str((item or {}).get("id") or (item or {}).get("imdb_id") or "")
            if not item_id or item_id in seen or appearance.is_live_tv_or_radio_type(item.get("type")):
                continue
            seen.add(item_id)
            candidates.append(item)
        return candidates

    def _improve_home_hero(self, target_box, candidates):
        """The banner is up with what its catalog sent; other sources often
        send only a small poster. Get such titles their real artwork and
        synopsis, and change each slide as soon as its picture is in."""
        hero = getattr(target_box, "_home_hero", None) or getattr(target_box, "_pending_hero", None)
        if hero is None:
            return
        from . import appearance, hero_details, window_backdrop
        shown = [it for it in hero._items if not appearance.is_live_tv_or_radio_type(it.get("type"))]
        ids = {str(it.get("id") or it.get("imdb_id") or "") for it in hero._items}
        spares = [it for it in candidates if str(it.get("id") or it.get("imdb_id") or "") not in ids]
        hero.on_item_replaced = lambda old, new: window_backdrop.replace_assigned(
            self, hero_details.hero_url(old), hero_details.hero_url(new))

        def on_result(item, better):
            if better is not None:
                hero.replace_item(item, better)
            elif not hero.remove_item(item):
                self._drop_home_hero(target_box, hero)

        hero_details.improve_async(shown, spares, on_result)

    def _drop_home_hero(self, target_box, hero):
        """Take down a banner that has no title left to show."""
        if getattr(target_box, "_pending_hero", None) is hero:
            target_box._pending_hero = None
        if getattr(target_box, "_home_hero", None) is hero:
            target_box._home_hero = None
            target_box.remove(hero)
            from . import hero_header, window_backdrop
            hero_header.queue_update(self)
            window_backdrop.queue_update(self)

    def _seed_home_hero_from_cache(self, target_box):
        """Put Home's banner up first, from the rows the last launch cached.

        Its source rows (Popular / New on streaming, movies and series) are
        cached for good once fetched, so after the first launch the banner
        needs no network to be built. Titles whose backdrop is already on
        disk go first, so its first image paints at once too. The first
        launch has no cache; its loading screen covers the banner instead."""
        from . import database, app_prefs as prefs
        if not database.get_setting("home_loaded_once", False) or not prefs.get("home_show_hero"):
            return
        if getattr(target_box, "_home_hero", None) is not None:
            return
        from .home_hero import HomeHero, hero_backdrop_url, hero_source_key, mix_hero_items, pick_hero_items
        from .movie_widget import image_is_cached
        groups = []
        for row in getattr(self, "_discover_catalog_list", None) or ():
            if row.get("_source") != "tmdb_catalog":
                continue
            m_type = row.get("media_type", "movie")
            c_id = row.get("catalog_id")
            if hero_source_key(m_type, c_id, row.get("catalog_name") or "") is None:
                continue
            try:
                items, _t = self._fetch_tmdb_catalog_row_page(row, 1, cache_only=True)
            except Exception as e:
                debug_log(f"Home banner from cache: {c_id}/{m_type} unreadable: {e}")
                continue
            if items:
                groups.append(items)
        mixed = mix_hero_items(groups, limit=10_000) if groups else []
        # The first slide is one whose backdrop is already on disk, so it
        # paints at once; the rest stay a fresh random mix each launch.
        first = next((it for it in mixed if image_is_cached(hero_backdrop_url(it))), None)
        picks = pick_hero_items(([first] if first else []) + mixed)
        if not picks:
            debug_log("Home banner from cache: nothing cached, it comes with the rows")
            return
        from . import window_backdrop
        hero = HomeHero(picks, lambda item, **kw: self._open_from_hero(hero, item, **kw),
                        bottom_fade=lambda: window_backdrop.hero_fade(self))
        painted = hero.paint_first_slide_from_cache()
        self._attach_home_hero(target_box, hero)
        debug_log(f"Home banner from cache: {len(picks)} slides, first image painted: {painted}")

    def _maybe_add_home_hero(self, target_box, items):
        """Put the hero banner at the top of the Home feed, built from the
        first row whose (already filtered) items have backdrops."""
        if target_box is None or not getattr(target_box, "_is_home_feed", False):
            return
        if getattr(target_box, "_home_hero", None) is not None:
            return
        if getattr(target_box, "_pending_hero", None) is not None:
            return
        if not app_prefs.get("home_show_hero"):
            return
        from .home_hero import HomeHero, pick_hero_items
        picks = pick_hero_items(items)
        if not picks:
            return
        from . import window_backdrop
        hero = HomeHero(picks, lambda item, **kw: self._open_from_hero(hero, item, **kw),
                        bottom_fade=lambda: window_backdrop.hero_fade(self))
        # Built off the page so its first image, logo and details download
        # first: put on the page empty, the banner showed a dark box for
        # seconds. Behind the first-launch loading screen it goes up at
        # reveal; otherwise as soon as its first image is painted.
        target_box._pending_hero = hero
        if getattr(target_box, "_hold_reveal", False):
            self._report_discover_loading(target_box, None)
            return
        started = time.monotonic()

        def _when_ready():
            if getattr(target_box, "_pending_hero", None) is not hero:
                return False  # attached by a reveal, or replaced
            if hero.first_image_ready() or time.monotonic() - started >= self.HOME_HERO_IMAGE_WAIT_SECONDS:
                target_box._pending_hero = None
                self._attach_home_hero(target_box, hero)
                return False
            return True
        if _when_ready():
            GLib.timeout_add(100, _when_ready)

    def _open_from_hero(self, hero, item, auto_play=False):
        """Open a banner title's details page with the pictures and facts its
        slide already shows, so they do not load (and change) once more."""
        art = hero.slide_art(item)
        self._on_movie_clicked(item, auto_play=auto_play)
        page = self.details_box.get_first_child()
        if art and hasattr(page, "adopt_hero_art"):
            page.adopt_hero_art(art)

    def _attach_home_hero(self, target_box, hero):
        # Start at the height it was fitted to last time, so the first layout
        # (when the window size becomes known) has nothing to change.
        from . import database
        last = int(database.get_setting("home_hero_height", 0) or 0)
        if self.HOME_HERO_MIN <= last <= self.HOME_HERO_MAX:
            hero.set_hero_height(last)
        # The artwork lines up with the window backdrop below the banner.
        hero.set_backdrop_frame(getattr(self, "_backdrop_layer", None))
        target_box.prepend(hero)
        target_box._home_hero = hero
        # The banner starts right under the header bar, without the feed's top gap.
        target_box.set_margin_top(0)
        # Hidden while a Home search/quick filter is narrowing the rows.
        quick = getattr(self, "_discover_quick_filter_text", None)
        filtering = bool(_extract_active_discover_query(self) or (quick() if callable(quick) else ""))
        hero.set_visible(not filtering)
        # Header bar over the hero (hero_header.py) follows the new Home box.
        from . import hero_header, window_backdrop
        # Home's blurred backdrop follows the hero's slide.
        hero.on_slide_changed = lambda: window_backdrop.queue_update(self)
        hero_header.queue_update(self)
        # Home's blurred backdrop comes from the hero's images, now available.
        window_backdrop.queue_update(self)
        # Refit whenever the viewport is resized (window resize / maximize).
        scrolled = getattr(self, "discover_scrolled", None)
        if scrolled is not None and not getattr(self, "_home_hero_fit_connected", False):
            self._home_hero_fit_connected = True
            scrolled.get_vadjustment().connect("notify::page-size", lambda *_a: self._queue_home_hero_fit())
        self._queue_home_hero_fit()

    # The hero fills the first screen together with the section right below
    # it (Continue Watching, else the first catalog row), so no half-cut row
    # or stray section title shows at the bottom: the next section starts
    # exactly at the bottom edge (its header has no top margin, so any extra
    # space would show its title). The visible gap under the row is the row's
    # own bottom padding (12px for Continue Watching, see style.css). Clamped
    # so a small window keeps a usable banner and a maximized one is not huge.
    HOME_HERO_MIN = 356  # title, facts and buttons (home_hero.HERO_DESC_LINES)

    HOME_HERO_MAX = 720

    HOME_HERO_BOTTOM_PAD = 0

    def _queue_home_hero_fit(self):
        if getattr(self, "_home_hero_fit_pending", False):
            return
        self._home_hero_fit_pending = True
        GLib.idle_add(self._fit_home_hero)

    def _fit_home_hero(self):
        self._home_hero_fit_pending = False
        box = getattr(self, "discover_box", None)
        hero = getattr(box, "_home_hero", None) if box is not None else None
        scrolled = getattr(self, "discover_scrolled", None)
        if hero is None or scrolled is None or hero.get_parent() is not box:
            return False
        from . import database
        page = int(scrolled.get_vadjustment().get_page_size())
        if page <= 0:
            return False
        prefs = hero_fit_prefs(getattr(self, "_home_source_active", False) is True)
        last_below = int(database.get_setting("home_hero_below_height", 0) or 0)
        if database.get_setting("home_hero_below_prefs", "") != prefs:
            last_below = 0  # another row's height (Continue Watching since hidden, other cards)
        target = home_hero_target_height(
            box, hero, page, self.HOME_HERO_MIN, self.HOME_HERO_MAX, self.HOME_HERO_BOTTOM_PAD)
        if target:
            # Remember the row under the banner and the height that fits: next
            # launch the banner goes up before any row, already at this size.
            below = page - target - self.HOME_HERO_BOTTOM_PAD - (
                hero.get_margin_top() + hero.get_margin_bottom() + box.get_margin_top())
            if self.HOME_HERO_MIN < target < self.HOME_HERO_MAX and below > 0 and below != last_below:
                database.set_setting("home_hero_below_height", int(below))
                database.set_setting("home_hero_below_prefs", prefs)
            if target != database.get_setting("home_hero_height", 0):
                database.set_setting("home_hero_height", int(target))
        if getattr(hero, "_fitted_page", None) == (page, prefs):
            # Fitted for this window size already: rows, Continue Watching or
            # their pictures arriving must not resize the banner under the
            # user. Only a window resize (another page size) or a setting
            # that changes the row below refits it.
            return False
        if not target:
            target = home_hero_target_height(
                box, hero, page, self.HOME_HERO_MIN, self.HOME_HERO_MAX, self.HOME_HERO_BOTTOM_PAD,
                fallback_below=last_below)
        if target:
            hero._fitted_page = (page, prefs)
            hero.set_hero_height(target)
        return False
