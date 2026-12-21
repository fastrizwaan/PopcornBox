# window_discover_rows.py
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

"""Filling a Home/Discover row: its cards, TMDB catalog pages, topping up stacked rows and extending a row as it is scrolled."""

from gettext import gettext as _
from . import i18n
from .utils import debug_log
import threading
import gi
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
    DISCOVER_ROW_FILL_PAGES,
    _is_event_set,
    _wrap_horizontal_carousel,
    _discover_item_release_sort_key,
)
from .window_discover import _append_row_card
from .window_discover import _first_feed_child
from .window_discover import _new_card_row
from .window_discover import _row_cards


class DiscoverRowFillMixin:
    """Filling a Home/Discover row: its cards, TMDB catalog pages, topping up stacked rows and extending a row as it is scrolled."""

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
        home_lang = row_info.get("home_language")
        total_pages = 0
        tmdb_key = (
            f"tmdb-default:{c_id}:{m_type}:p{page}:"
            f"row{DISCOVER_ROW_CARD_LIMIT}:{r_genre}:{r_year}:{r_lang}:{r_country}:{r_network}:"
            f"o{tmdb_helper.catalog_language_code(c_id, r_lang, r_country, r_network, home_lang)}"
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
                home_language=home_lang,
            )
            total_pages = int(page_total or 0)
            if (fallback and not page_items and tmdb_helper.cinemeta_can_stand_in(c_id, home_lang)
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

        sec_title = Gtk.Label(label=i18n.display(row_title), halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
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
            "home_language": row_info.get("home_language"),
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
