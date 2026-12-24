# window_unique_batches.py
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

"""Loading the Unique view in batches: fetching the next pages of every source on a worker thread, de-duplicating them and delivering the cards in slices."""

from gettext import gettext as _
from .utils import logger, debug_log
import threading
import time
from . import database
from . import api
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
from .window_common import (
    MAX_ADDON_SEARCH_PAGES,
    _is_event_set,
    _discover_item_release_sort_key,
    _is_plugin_catalog_url,
    _extract_active_discover_query,
)
from . import grid_shapes
from . import window_discover_filters
from . import window_discover_search


# Unique sources that exist only while a search query is active.
_SEARCH_SOURCES = frozenset(("query_cache", "catalog_search", "tmdb_search"))


# Search sources that answer fast and best: their first page leads the first batch.
_FIRST_PAGE_FIRST_SOURCES = frozenset(("query_cache", "tmdb_search", "direct_id"))


# CloudStream providers searched at once. They are live sites behind one bridge process, answering in
# anything from 0.3 to 20 s, so they run beside the batches instead of in them.
CLOUDSTREAM_SEARCH_WORKERS = 16


def _is_cloudstream_search(cat) -> bool:
    return (cat.get("_source") == "catalog_search"
            and str(cat.get("manifest_url") or "").startswith("custom://catalog/cloudstream."))


class UniqueBatchesMixin:
    """Loading the Unique view in batches: fetching the next pages of every source on a worker thread, de-duplicating them and delivering the cards in slices."""

    def _append_unique_slice_to_ui(self, items, req_id):
        """Append streamed unique cards to flowbox in idle slices without prematurely resetting is_fetching_unique."""
        abort_ev = getattr(self, "_unique_abort_event", None)
        if not items:
            return
        if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
            self._hold_grid_cards(
                "unique", req_id, lambda: self._append_unique_slice_to_ui(items, self.unique_request_id))
            return

        self._unique_empty_batches = 0
        from .movie_widget import MovieWidget
        SLICE_SIZE = 6
        slices = [items[i:i + SLICE_SIZE] for i in range(0, len(items), SLICE_SIZE)]
        # A Home search still finds watched titles.
        hide_watched = not _extract_active_discover_query(self)
        recent_first = str(getattr(self, "current_sort", "") or "").strip().lower() in (
            "recent", "new", "latest", "last added", "date"
        )

        def _append_next(slice_idx):
            if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                left = items[slice_idx * SLICE_SIZE:]
                if left:
                    self._hold_grid_cards(
                        "unique", req_id, lambda: self._append_unique_slice_to_ui(left, self.unique_request_id))
                return False
            if slice_idx < len(slices):
                chunk = slices[slice_idx]
                if hasattr(self, "unique_flowbox"):
                    # Remove any placeholder or empty state before adding cards
                    child = self.unique_flowbox.get_first_child()
                    while child:
                        w = child.get_child() if hasattr(child, "get_child") else child
                        if w and (getattr(w, "_is_empty_box", False) or (hasattr(w, "has_css_class") and w.has_css_class("dim-label"))):
                            self.unique_flowbox.remove(child)
                            window_discover_filters.restore_flowbox_grid_layout(self.unique_flowbox)
                            break
                        child = child.get_next_sibling()
                    for it in chunk:
                        if api.is_hidden_unreleased(it):
                            continue
                        if hide_watched and database.is_hidden_watched(it):
                            continue
                        card = MovieWidget(it, self._on_movie_clicked)
                        card._hide_when_watched = hide_watched
                        grid_shapes.adopt(self.unique_flowbox, card)
                        if recent_first:
                            release_key = _discover_item_release_sort_key(it)
                            card._discover_release_sort_key = release_key
                            position = 0
                            child = self.unique_flowbox.get_first_child()
                            while child:
                                existing_card = child.get_child() if hasattr(child, "get_child") else child
                                existing_key = getattr(existing_card, "_discover_release_sort_key", "")
                                if release_key > existing_key:
                                    break
                                position += 1
                                child = child.get_next_sibling()
                            self.unique_flowbox.insert(card, position)
                        else:
                            self.unique_flowbox.append(card)
                    GLib.idle_add(self._update_flowbox_empty_state, self.unique_flowbox)
                GLib.idle_add(_append_next, slice_idx + 1)
            return False

        GLib.idle_add(_append_next, 0)

    def _deliver_unique_slices_to_ui(self, items, req_id, has_more=True):
        """Deliver prepared items to GTK main thread in small non-blocking slices of 6 widgets."""
        abort_ev = getattr(self, "_unique_abort_event", None)
        if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
            return

        if not items:
            cur_empty = getattr(self, "_unique_empty_batches", 0)
            if not isinstance(cur_empty, int):
                cur_empty = 0
            cur_empty += 1
            self._unique_empty_batches = cur_empty
            self.is_fetching_unique = False
            if not has_more:
                self._set_discover_spinner_active(False)
                self.has_more_unique = False
                if hasattr(self, "unique_flowbox"):
                    window_discover_search.DiscoverResultsSearchMixin._update_flowbox_empty_state(self, self.unique_flowbox)
            else:
                # Keep the indicator running over the short gap before the
                # next batch instead of blinking on every page.
                GLib.timeout_add(100, self._load_next_unique_batch)
            return

        self._unique_empty_batches = 0
        from .movie_widget import MovieWidget
        SLICE_SIZE = 6
        slices = [items[i:i + SLICE_SIZE] for i in range(0, len(items), SLICE_SIZE)]
        # A Home search still finds watched titles.
        hide_watched = not _extract_active_discover_query(self)

        def _deliver_next_slice(slice_idx):
            if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                self.is_fetching_unique = False
                self._set_discover_spinner_active(False)
                return False

            if slice_idx < len(slices):
                chunk = slices[slice_idx]
                if hasattr(self, "unique_flowbox"):
                    for it in chunk:
                        if hide_watched and database.is_hidden_watched(it):
                            continue
                        card = MovieWidget(it, self._on_movie_clicked)
                        card._hide_when_watched = hide_watched
                        grid_shapes.adopt(self.unique_flowbox, card)
                        self.unique_flowbox.append(card)
                    # Remove empty label if cards are added
                    c = self.unique_flowbox.get_first_child()
                    widget = c.get_child() if (c and hasattr(c, "get_child")) else c
                    if widget and (getattr(widget, "_is_empty_box", False) or (hasattr(widget, "has_css_class") and widget.has_css_class("dim-label"))):
                        self.unique_flowbox.remove(c)
                        window_discover_filters.restore_flowbox_grid_layout(self.unique_flowbox)
                    GLib.idle_add(self._update_flowbox_empty_state, self.unique_flowbox)
                GLib.idle_add(_deliver_next_slice, slice_idx + 1)
                return False

            self.is_fetching_unique = False
            if not has_more and not items:
                self.has_more_unique = False
            # Check if viewport needs more cards to fill the window
            if getattr(self, "has_more_unique", True) and hasattr(self, "unique_scrolled") and self.unique_scrolled is not None:
                self._on_unique_scroll(self.unique_scrolled.get_vadjustment())
            if not getattr(self, "is_fetching_unique", False):
                self._set_discover_spinner_active(False)
            return False

        GLib.idle_add(_deliver_next_slice, 0)

    def _resolve_tmdb_search_runtimes(self, items, cache_key, req_id, abort_ev):
        """Resolve runtimes for TMDb search movies already shown in the Unique grid.

        Runs off the main thread. Shorts are handed to the main thread, which
        hides them through the grid filter, so cards still arriving are hidden
        too. The page is cached only once every runtime was looked up, without
        the shorts; the shown item dicts are never modified here."""
        from . import tmdb_helper, database
        pending_ids = [
            str(it.get("raw_id")) for it in items
            if it.get("type") == "movie" and not it.get("runtime") and it.get("raw_id")
        ]
        if not pending_ids:
            database.save_cached_catalog(cache_key, items)
            return

        def _cancelled():
            return _is_event_set(abort_ev) or req_id != getattr(self, "unique_request_id", 0)

        def _worker():
            runtimes, complete = tmdb_helper.resolve_movie_runtimes(pending_ids, is_cancelled=_cancelled)
            min_minutes = tmdb_helper.MIN_TMDB_MOVIE_RUNTIME_MINUTES
            short_ids = set()
            kept = []
            for it in items:
                runtime = runtimes.get(str(it.get("raw_id"))) if it.get("type") == "movie" else None
                if runtime is not None and runtime < min_minutes:
                    short_ids.add(it.get("id"))
                    continue
                kept.append(dict(it, runtime=f"{int(runtime)} min") if runtime is not None else it)
            if complete and kept:
                database.save_cached_catalog(cache_key, kept)
            if short_ids and not _cancelled():
                GLib.idle_add(self._hide_unique_items, short_ids, req_id)

        threading.Thread(target=api.run_in_background_requests, args=(_worker,), daemon=True).start()

    def _hide_unique_items(self, item_ids, req_id):
        """Main thread: hide these ids in the current Unique grid, including
        cards from the same request that have not been appended yet."""
        if req_id != getattr(self, "unique_request_id", 0):
            return False
        self._unique_hidden_ids.update(item_ids)
        flowbox = getattr(self, "unique_flowbox", None)
        if flowbox is not None:
            flowbox.invalidate_filter()
            self._update_flowbox_empty_state(flowbox)
        return False

    def _load_next_unique_batch(self):
        if getattr(self, "is_fetching_unique", False) or not getattr(self, "has_more_unique", True):
            return
        if not getattr(self, "unique_catalogs", None):
            return

        self.is_fetching_unique = True
        self._set_discover_spinner_active(True)
        self._current_unique_mode_enabled = self._unique_dedupe_enabled()
        req_id = self.unique_request_id
        # A search is what the user is waiting on: background loading (Home
        # rows, lookups) steps aside until this batch is in.
        searching = bool(_extract_active_discover_query(self))
        if searching:
            api.set_foreground_priority(True)
        abort_ev = getattr(self, "_unique_abort_event", None)
        cur_genre = getattr(self, "current_genre", None)
        if not isinstance(cur_genre, str) or cur_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
            cur_genre = None
        cur_year = getattr(self, "current_year", None)
        if not isinstance(cur_year, (str, int)) or str(cur_year) in ("All Years", _("All Years"), "Year", _("Year"), "All"):
            cur_year = None
        cur_lang = getattr(self, "current_language", None)
        if not isinstance(cur_lang, str) or cur_lang in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            cur_lang = None
        cur_country = getattr(self, "current_country", None)
        if not isinstance(cur_country, str) or cur_country in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            cur_country = None
        cur_network = getattr(self, "current_network", None)
        if not isinstance(cur_network, str) or cur_network in ("All Networks", _("All Networks"), "Network", _("Network"), "All"):
            cur_network = None
        cur_sort = getattr(self, "current_sort", "Popular")
        if not isinstance(cur_sort, str):
            cur_sort = "Popular"
        unique_lock = self._unique_lock

        def worker():
            from . import api, database
            import concurrent.futures

            target_batch_count = 36
            collected = []
            num_catalogs = len(self.unique_catalogs)
            pending_catalog_searches = {
                (cat.get("manifest_url"), cat.get("catalog_id"), cat.get("media_type"))
                for cat in self.unique_catalogs
                if cat.get("_source") == "catalog_search"
                and self.unique_page_per_catalog.get(
                    (cat.get("manifest_url"), cat.get("catalog_id"), cat.get("media_type")), 1
                ) == 1
                and (cat.get("manifest_url"), cat.get("catalog_id"), cat.get("media_type"))
                not in self.unique_exhausted_catalogs
            }
            # Search every catalog through five pages before stopping the initial
            # filtered load. Later scrolls can continue paging up to page 25.
            search_page_passes = ((len(pending_catalog_searches) + 5) // 6) * 5
            max_passes = max(4 if cur_genre else 3, num_catalogs + 2 if pending_catalog_searches else 0, search_page_passes + 2)
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)
            self._unique_active_pool = pool
            # CloudStream searches under way: {future: catalog key}. They outlive
            # the pass that started them; no pass waits for them while it has
            # other sources to ask.
            site_pool = None
            site_searches = {}

            def _answers(batch_futures):
                """Results as they arrive, until this batch is in (or, with no
                batch, until every CloudStream search is)."""
                waiting = set(batch_futures)
                for fut in concurrent.futures.as_completed([*batch_futures, *site_searches], timeout=15.0):
                    yield fut
                    waiting.discard(fut)
                    if batch_futures and not waiting:
                        return

            # Cards a catalog page handed to the grid while its age ratings
            # were still being looked up, per (catalog key, page): its final
            # result counts them, as they are already seen and shown.
            streamed = {}

            def _unique_streamer(cat_key, page):
                """on_batch for the content filter: confirmed cards go to the
                grid now instead of when the whole page is checked."""
                if cur_network:
                    return None  # the network filter runs on the final result

                def on_batch(batch):
                    with unique_lock:
                        if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                            return
                        new = [it for it in batch if self._is_unique_item(it)]
                        if not new:
                            return
                        collected.extend(new)
                        streamed[(cat_key, page)] = streamed.get((cat_key, page), 0) + len(new)
                    GLib.idle_add(self._append_unique_slice_to_ui, new, req_id)
                return on_batch

            try:
                while True:
                    wants_more = max_passes > 0 and (len(collected) < target_batch_count or pending_catalog_searches)
                    if not wants_more and not site_searches:
                        break
                    max_passes -= 1
                    if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                        return

                    # Select batch catalogs under lock to prevent concurrent modification
                    with unique_lock:
                        if len(self.unique_exhausted_catalogs) >= num_catalogs:
                            break

                        batch_cats = []
                        site_cats = []
                        # Sources not to pick now: exhausted, or still being searched.
                        busy = self.unique_exhausted_catalogs | set(site_searches.values())
                        if not wants_more:
                            busy = set(self.unique_catalogs_by_key)  # only wait for the sites
                        # Deeper TMDb pages repeat what page 1 already showed, so
                        # they are fetched against a snapshot of this view's TMDb
                        # ids; workers never touch the live set. ids are plain here
                        # but addon-prefixed when dedupe is off, hence the lstrip.
                        unique_tmdb_seen = {
                            str(sid).lstrip(":")
                            for sid in self.unique_seen_ids
                            if "tmdb:" in str(sid)
                        }
                        # The quick, best search sources answer first: the local
                        # cache, TMDb and an id lookup take their first page in
                        # the first batch. Behind the addon searches (five pages
                        # each, a batch waiting on its slowest site) TMDb's cards
                        # used to arrive many batches late.
                        for cat in self.unique_catalogs:
                            if cat.get("_source") not in _FIRST_PAGE_FIRST_SOURCES:
                                continue
                            cat_key = (cat.get("manifest_url"), cat.get("catalog_id"), cat.get("media_type"))
                            if cat_key in busy:
                                continue
                            if self.unique_page_per_catalog.get(cat_key, 1) != 1:
                                continue
                            batch_cats.append((cat, cat_key, 1))
                        # Advance catalog search sources through their first five
                        # pages before spending the batch on ordinary catalog pages.
                        pending_search_cats = []
                        for cat_key in pending_catalog_searches:
                            cat = getattr(self, "unique_catalogs_by_key", {}).get(cat_key)
                            if not cat or cat_key in busy:
                                continue
                            page = self.unique_page_per_catalog.get(cat_key, 1)
                            if _is_cloudstream_search(cat):
                                site_cats.append((cat, cat_key, page))
                                continue
                            pending_search_cats.append((page, cat, cat_key))
                        # A provider's movie and series searches share one request:
                        # ask every provider once before the second ones take a slot.
                        site_cats.sort(key=lambda entry: (str(entry[1][2]), str(entry[1][0])))
                        busy |= {entry[1] for entry in site_cats}
                        pending_search_cats.sort(key=lambda entry: entry[0])
                        for page, cat, cat_key in pending_search_cats:
                            if len(batch_cats) >= 6:
                                break
                            if cat_key in [bc_k for _bc_cat, bc_k, _bc_pg in batch_cats]:
                                continue
                            batch_cats.append((cat, cat_key, page))

                        # 1. Productive catalogs first (catalogs that previously yielded matching items)
                        prod_to_remove = []
                        for cat_key in list(getattr(self, "unique_productive_catalogs", [])):
                            if cat_key in self.unique_exhausted_catalogs:
                                prod_to_remove.append(cat_key)
                                continue
                            cat = getattr(self, "unique_catalogs_by_key", {}).get(cat_key)
                            if not cat:
                                prod_to_remove.append(cat_key)
                                continue
                            page = self.unique_page_per_catalog.get(cat_key, 1)
                            if cat_key not in busy and cat_key not in [bc_k for _bc_cat, bc_k, _bc_pg in batch_cats]:
                                batch_cats.append((cat, cat_key, page))
                            if len(batch_cats) >= 6:
                                break
                        for pk in prod_to_remove:
                            if pk in getattr(self, "unique_productive_catalogs", []):
                                self.unique_productive_catalogs.remove(pk)

                        # 2. Fill remaining batch slots (up to 6) from unexhausted catalogs
                        for _cat_idx in range(num_catalogs):
                            if len(batch_cats) >= 6:
                                break
                            cat = self.unique_catalogs[self.unique_catalog_idx]
                            cat_key = (cat.get("manifest_url"), cat.get("catalog_id"), cat.get("media_type"))
                            self.unique_catalog_idx = (self.unique_catalog_idx + 1) % num_catalogs
                            if cat_key not in busy and cat_key not in [bc_k for _bc_cat, bc_k, _bc_pg in batch_cats]:
                                page = self.unique_page_per_catalog.get(cat_key, 1)
                                batch_cats.append((cat, cat_key, page))

                    # Later pages of a site, picked like any other source's.
                    site_cats += [entry for entry in batch_cats if _is_cloudstream_search(entry[0])]
                    batch_cats = [entry for entry in batch_cats if not _is_cloudstream_search(entry[0])]
                    if not batch_cats and not site_cats and not site_searches:
                        break

                    def _fetch_cat(cat_info, key, page):
                        if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                            return None
                        m_type = cat_info.get("media_type", "movie")
                        c_id = cat_info.get("catalog_id")
                        m_url = cat_info.get("manifest_url")
                        c_name = cat_info.get("catalog_name") or cat_info.get("name") or c_id
                        a_name = cat_info.get("addon_name", "")
                        if cat_info.get("_source") == "query_cache":
                            items = database.get_cached_items_by_search(
                                cat_info.get("query"),
                                media_type=None if m_type in ("all", "discover") else m_type,
                                genre=cat_info.get("genre"),
                                year=cat_info.get("year"),
                                country=cat_info.get("country") or cur_country,
                                sort_mode=cat_info.get("sort_mode"),
                                limit=50,
                                offset=max(0, page - 1) * 50,
                                title_only=bool(cat_info.get("title_only", False)),
                                language=cat_info.get("language") or cur_lang,
                                # Plugin titles only when that plugin is the picked catalog.
                                exclude_plugins=True,
                                allowed_manifest_url=(
                                    getattr(self, "_current_discover_addon", None)
                                    if _is_plugin_catalog_url(getattr(self, "_current_discover_addon", None))
                                    else None
                                ),
                            )
                            raw_count = len(items)
                            if cur_lang:
                                items = api.filter_items_by_genre(items, cur_lang, media_type=m_type)
                            if cur_country:
                                items = api.filter_items_by_country(items, cur_country, media_type=m_type)
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items or [], media_type=m_type)
                            database.hydrate_items_from_metadata(items, media_type=m_type)
                            api.hydrate_missing_catalog_items(items, media_type=m_type)
                            debug_log(f"unique query cache: '{cat_info.get('query')}' -> {len(items)} items (page {page})",
                                      f"{raw_count} before filters; lang={cur_lang!r} country={cur_country!r} "
                                      f"type={m_type!r} title_only={bool(cat_info.get('title_only'))} "
                                      f"year={cat_info.get('year')!r} genre={cat_info.get('genre')!r}")
                            return (key, page, items, raw_count, True)

                        if cat_info.get("_source") == "tmdb_catalog":
                            # TMDB catalog pages are fetched directly instead
                            # of through a Stremio manifest.
                            from . import tmdb_helper
                            if page > tmdb_helper._MAX_DISCOVER_PAGES:
                                return (key, page, [], 0, False)
                            tmdb_cache_key = (
                                f"tmdb-default-unique:{c_id}:{m_type}:p{page}:"
                                f"{cur_genre}:{cur_year}:{cur_lang}:{cur_country}:{cur_network}:"
                                f"o{tmdb_helper.catalog_language_code(c_id, cur_lang, cur_country, cur_network)}"
                            )
                            items = database.get_cached_catalog(
                                tmdb_cache_key,
                                max_age_hours=database.CATALOG_CACHE_HOURS,
                            )
                            from_cache = bool(items)
                            if not items:
                                items, total_pages = tmdb_helper.fetch_default_tmdb_catalog_page(
                                    catalog_id=c_id,
                                    media_type=m_type,
                                    page=page,
                                    limit=50,
                                    genre=cur_genre,
                                    year=cur_year,
                                    language=cur_lang,
                                    country=cur_country,
                                    network=cur_network,
                                )
                                cat_info["tmdb_total_pages"] = max(
                                    int(cat_info.get("tmdb_total_pages") or 0),
                                    int(total_pages or 0),
                                )
                                if items and not _is_event_set(abort_ev):
                                    database.save_cached_catalog(tmdb_cache_key, items)
                            if _is_event_set(abort_ev):
                                return None
                            items = items or []
                            # TMDb applied the country as with_origin_country, so
                            # every result is from it. Pages cached before the
                            # fetcher tagged items carry no country, and both the
                            # country filter below and _is_unique_item would drop
                            # every card.
                            country_tag = (
                                database.normalize_country_name(cur_country)
                                if cur_country and database.get_country_iso_code(cur_country) else ""
                            )
                            for item in items:
                                if country_tag and not (item.get("country") or item.get("countries")):
                                    item["country"] = country_tag
                                    item["countries"] = [country_tag]
                                item.setdefault("addon_name", a_name or "TMDB")
                                item.setdefault("catalog_name", c_name)
                                item.setdefault("catalog_id", c_id)
                                item.setdefault("manifest_url", m_url)
                                item.setdefault("type", m_type)
                            raw_count = len(items)
                            filtered = items
                            if cur_genre:
                                filtered = api.filter_items_by_genre(filtered, cur_genre, media_type=m_type)
                            if cur_lang:
                                filtered = api.filter_items_by_genre(filtered, cur_lang, media_type=m_type)
                            if cur_country:
                                filtered = api.filter_items_by_country(filtered, cur_country, media_type=m_type)
                            if cur_year:
                                year_prefix = str(cur_year).strip()
                                filtered = [
                                    item for item in filtered
                                    if str(item.get("year") or item.get("releaseInfo") or "").strip().startswith(year_prefix)
                                ]
                            if database.is_adult_content_hidden():
                                filtered = [item for item in filtered if not api.is_adult_item(item)]
                            filtered = [item for item in filtered if not api.is_hidden_unreleased(item)]
                            debug_log(
                                f"unique TMDb catalog '{c_id}' ({m_type}) -> {len(filtered)} items (page {page})",
                                f"TMDb reports {cat_info.get('tmdb_total_pages') or '?'} pages",
                            )
                            return (key, page, filtered, raw_count, from_cache)

                        if cat_info.get("_source") == "direct_id":
                            from . import tmdb_helper
                            if page > 1:
                                return (key, page, [], 0, False)
                            query = str(cat_info.get("query") or "").strip()
                            items = list(tmdb_helper.fetch_direct_id_items(query) or [])
                            if _is_event_set(abort_ev):
                                return None
                            raw_count = len(items)
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items, media_type=m_type)
                            if req_id == getattr(self, "unique_request_id", 0):
                                hit_ids = getattr(self, "_unique_search_hit_ids", None)
                                if isinstance(hit_ids, set):
                                    hit_ids.update(it.get("id") for it in items if it.get("id"))
                            debug_log(f"unique direct id '{query}' -> {raw_count} items")
                            return (key, page, items, raw_count, False)

                        if cat_info.get("_source") == "tmdb_search":
                            from . import tmdb_helper
                            query = str(cat_info.get("query") or "").strip()
                            if not query or page > tmdb_helper._MAX_TITLE_SEARCH_PAGES:
                                return (key, page, [], 0, False)
                            cache_key = (
                                f"tmdb-search:{query.casefold()}:{m_type}:"
                                f"title{int(bool(cat_info.get('title_only')))}:p{page}"
                            )
                            items = database.get_cached_catalog(cache_key)
                            if items is None:
                                # Cards go out as soon as the search answers. Movie
                                # runtimes (to drop shorts) are paced detail requests,
                                # so they resolve in the background, which hides any
                                # shorts and caches the page once it is complete.
                                items, total_pages = tmdb_helper.fetch_title_search_page(
                                    query=query, media_type=m_type, page=page, limit=50,
                                    resolve_runtimes=False)
                                cat_info["tmdb_total_pages"] = total_pages
                                if items and not _is_event_set(abort_ev):
                                    self._resolve_tmdb_search_runtimes(items, cache_key, req_id, abort_ev)
                            if _is_event_set(abort_ev):
                                return None
                            items = items or []
                            raw_count = len(items)
                            # TMDb title search is already scoped to titles and
                            # can return typo-tolerant matches (e.g. "trublood"
                            # -> "True Blood"). An exact local substring check
                            # here would discard those valid title-only results.
                            if cur_genre:
                                items = api.filter_items_by_genre(items, cur_genre, media_type=m_type)
                            if cur_lang:
                                items = api.filter_items_by_genre(items, cur_lang, media_type=m_type)
                            if cur_country:
                                items = api.filter_items_by_country(items, cur_country, media_type=m_type)
                            if cur_year:
                                items = [it for it in items if str(it.get("year") or "").startswith(cur_year)]
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items or [], media_type=m_type)
                            debug_log(f"unique TMDb title search '{query}' -> {raw_count} items (page {page})",
                                      f"TMDb reports {cat_info.get('tmdb_total_pages') or '?'} pages")
                            return (key, page, items, raw_count, False)

                        if cat_info.get("_source") == "tmdb_network":
                            from . import tmdb_helper
                            network_name = cat_info.get("network") or cur_network
                            network_key = str(network_name or "").casefold()
                            network_cache_key = (f"tmdb-network:{network_key}:{m_type}:{cur_sort}:{cur_genre or ''}:"
                                                 f"{cur_year or ''}:{cur_lang or ''}:{cur_country or ''}:p{page}:unique50")
                            network_cache_age = 24 if tmdb_helper.is_india_watch_provider(network_name) else database.CATALOG_CACHE_HOURS
                            items = database.get_cached_catalog(
                                network_cache_key, max_age_hours=network_cache_age
                            )
                            if not items:
                                items, total_pages = tmdb_helper.fetch_network_catalog_page(
                                    network_name, media_type=m_type, page=page, limit=50,
                                    genre=cur_genre, year=cur_year, language=cur_lang,
                                    country=cur_country, sort_mode=cur_sort,
                                )
                                cat_info["tmdb_total_pages"] = max(
                                    int(cat_info.get("tmdb_total_pages") or 0), int(total_pages or 0)
                                )
                                if items and not _is_event_set(abort_ev):
                                    database.save_cached_catalog(network_cache_key, items)
                            raw_count = len(items or [])
                            return (key, page, items or [], raw_count, True)

                        if cat_info.get("_source") == "genre_cache":
                            req_country = cat_info.get("country") or cur_country
                            if req_country and not cat_info.get("genre"):
                                items = database.get_cached_items_by_country(
                                    req_country,
                                    media_type=None if m_type in ("all", "discover") else m_type,
                                    year=cat_info.get("year"),
                                    sort_mode=cat_info.get("sort_mode"),
                                    limit=50,
                                    offset=max(0, page - 1) * 50,
                                    language=cat_info.get("language") or cur_lang,
                                )
                            else:
                                items = database.get_cached_items_by_genre(
                                    cat_info.get("genre"),
                                    media_type=None if m_type in ("all", "discover") else m_type,
                                    year=cat_info.get("year"),
                                    country=req_country,
                                    sort_mode=cat_info.get("sort_mode"),
                                    limit=50,
                                    offset=max(0, page - 1) * 50,
                                    language=cat_info.get("language") or cur_lang,
                                )
                            raw_count = len(items)
                            if cur_lang:
                                items = api.filter_items_by_genre(items, cur_lang, media_type=m_type)
                            if cur_country:
                                items = api.filter_items_by_country(items, cur_country, media_type=m_type)
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items or [], media_type=m_type)
                            debug_log(f"unique genre cache: '{cat_info.get('genre') or req_country}' -> {len(items)} items (page {page})")
                            return (key, page, items, raw_count, True)

                        if cat_info.get("_source") == "tmdb_country":
                            from . import tmdb_helper
                            req_country = cat_info.get("country") or cur_country
                            req_lang = cat_info.get("language") or cur_lang
                            # Discover answers a country, a language, or both; with
                            # neither there is nothing to ask TMDb for.
                            if not (req_country or req_lang):
                                return (key, page, [], 0, False)
                            known_pages = int(cat_info.get("tmdb_total_pages") or 0)
                            if page > tmdb_helper._MAX_DISCOVER_PAGES or (known_pages and page > known_pages):
                                return (key, page, [], 0, False)
                            tmdb_key = (
                                f"tmdb-country:{req_country or ''}:{m_type}:{cat_info.get('genre') or ''}:"
                                f"{cat_info.get('year') or ''}:{cat_info.get('sort_mode') or ''}:"
                                f"{req_lang or ''}:p{page}:unique50"
                            )
                            items = database.get_cached_catalog(
                                tmdb_key, max_age_hours=database.CATALOG_CACHE_HOURS
                            )
                            if not items:
                                items, total_pages = tmdb_helper.fetch_country_catalog_page(
                                    country=req_country,
                                    media_type=m_type,
                                    genre=cat_info.get("genre"),
                                    year=cat_info.get("year"),
                                    sort_mode=cat_info.get("sort_mode"),
                                    language=req_lang,
                                    limit=50,
                                    page=page,
                                    exclude_ids=unique_tmdb_seen,
                                )
                                if total_pages:
                                    cat_info["tmdb_total_pages"] = total_pages
                                if items and not _is_event_set(abort_ev):
                                    database.save_cached_catalog(tmdb_key, items)
                            if _is_event_set(abort_ev):
                                return None
                            items = items or []
                            raw_count = len(items)
                            if cat_info.get("genre"):
                                items = api.filter_items_by_genre(
                                    items, cat_info["genre"], media_type=m_type
                                )
                            if cur_lang:
                                items = api.filter_items_by_genre(items, cur_lang, media_type=m_type)
                            if cur_country:
                                items = api.filter_items_by_country(items, cur_country, media_type=m_type)
                            if database.is_adult_content_hidden():
                                items = api.prefilter_kids_safe_items(items, media_type=m_type)
                            items = [it for it in items if not api.is_hidden_unreleased(it)]
                            debug_log(f"unique tmdb: '{req_country or req_lang}' -> {len(items)} items (page {page})",
                                      f"TMDb reports {cat_info.get('tmdb_total_pages') or '?'} pages")
                            return (key, page, items, raw_count, False)

                        if cat_info.get("_source") == "catalog_search":
                            query = cat_info.get("query", "")
                            raw_items = api.fetch_items(
                                media_type=m_type,
                                query=query,
                                catalog_id=c_id or "top",
                                # Plugin catalogs are routed by their virtual URL.
                                catalog_url=m_url if _is_plugin_catalog_url(m_url) else None,
                                target_manifest_url=m_url,
                                target_catalog_id=cat_info.get("target_catalog_id", c_id),
                                genre=cur_genre or "",
                                page=page,
                                # Search catalogs commonly return 25 metas; use the same
                                # page size so page 2 starts at skip=25 instead of 50.
                                limit=25,
                                title_only=bool(cat_info.get("title_only", False)),
                                timeout=3.5,
                                is_cancelled=(lambda: _is_event_set(abort_ev))
                            )
                            if _is_event_set(abort_ev):
                                return None
                            items = list(raw_items) if raw_items is not None else None
                            if items:
                                if database.is_adult_content_hidden():
                                    items = [it for it in items if not api.is_adult_item(it)]
                                for it in items:
                                    if not it.get("addon_name"): it["addon_name"] = a_name
                                    if not it.get("catalog_name"): it["catalog_name"] = c_name
                                    if not it.get("catalog_id"): it["catalog_id"] = c_id
                                    if not it.get("manifest_url"): it["manifest_url"] = m_url
                                database.hydrate_items_from_metadata(items, media_type=m_type)
                                api.hydrate_missing_catalog_items(items, media_type=m_type)
                            filtered = items or []
                            if filtered and cur_genre:
                                filtered = api.filter_items_by_genre(filtered, cur_genre, media_type=m_type)
                            if filtered and cur_lang:
                                filtered = api.filter_items_by_genre(filtered, cur_lang, media_type=m_type)
                            if filtered and cur_country:
                                filtered = api.filter_items_by_country(filtered, cur_country, media_type=m_type)
                            if filtered and cur_year and c_id not in ("year", "years", "acc85513", "tmdb.year"):
                                filtered = [it for it in filtered if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(cur_year)]
                            raw_count = len(raw_items) if raw_items is not None else -1
                            debug_log(
                                f"unique catalog search '{c_name}' ({m_type}): '{query}' "
                                f"-> {len(filtered)} filtered items from {raw_count} search matches (page {page})"
                            )
                            return (key, page, filtered, raw_count, False)

                        if cur_genre and not api.catalog_supports_filter(cat_info, cur_genre):
                            debug_log(f"unique catalog '{c_id}' ({m_type}) skipped", f"does not declare genre {cur_genre!r}")
                            return (key, page, [], 0, False)

                        if cur_lang and not api.catalog_supports_filter(cat_info, cur_lang):
                            return (key, page, [], 0, False)

                        supports_country_extra, _country_options = api.catalog_supports_extra(
                            cat_info, ["country", "origin_country", "countries"]
                        )
                        if cur_country and not (supports_country_extra or api.catalog_supports_genre(cat_info, cur_country)):
                            # Same as the discover rows: a country is served by the
                            # catalogs of its languages, which manifests do declare.
                            country_lang = api.catalog_language_for_country(cat_info, cur_country)
                            if not country_lang and not cur_lang:
                                return (key, page, [], 0, False)
                        else:
                            country_lang = None

                        effective_lang = cur_lang or country_lang

                        fetch_genre = cur_genre
                        if not cur_genre and effective_lang:
                            if api.catalog_supports_filter(cat_info, effective_lang):
                                fetch_genre = effective_lang
                        elif not cur_genre and cur_country and not supports_country_extra:
                            if api.catalog_supports_genre(cat_info, cur_country):
                                fetch_genre = cur_country
                        elif not cur_genre and cur_year and c_id in ("year", "years", "acc85513", "tmdb.year"):
                            fetch_genre = cur_year

                        genre_suffix = f":{fetch_genre}" if fetch_genre else ""
                        year_suffix = f":y{cur_year}" if cur_year else ""
                        lang_suffix = f":l{cur_lang}" if cur_lang else ""
                        country_suffix = f":c{cur_country}" if cur_country else ""
                        network_suffix = f":n{cur_network}" if cur_network else ""
                        # Unique requests fetch 50 cards, while discover-row
                        # requests cache 20-card pages under the legacy key.
                        # Keep the cache entries separate so Unique cannot
                        # mistake that shorter page for the section's full set.
                        cache_key = f"discover:{m_url}:{c_id}:{m_type}{genre_suffix}{year_suffix}{lang_suffix}{country_suffix}{network_suffix}:unique50:p{page}"

                        cached = database.get_cached_catalog(cache_key, max_age_hours=database.CATALOG_CACHE_HOURS)

                        if _is_event_set(abort_ev):
                            return None

                        if cached:
                            if database.is_adult_content_hidden():
                                cached = [it for it in cached if not api.is_adult_item(it)]
                            for it in cached:
                                if not it.get("addon_name"): it["addon_name"] = a_name
                                if not it.get("catalog_name"): it["catalog_name"] = c_name
                                if not it.get("catalog_id"): it["catalog_id"] = c_id
                                if not it.get("manifest_url"): it["manifest_url"] = m_url
                            database.hydrate_items_from_metadata(cached, media_type=m_type)
                            api.hydrate_missing_catalog_items(cached, media_type=m_type)
                            if effective_lang and api.catalog_supports_filter(cat_info, effective_lang):
                                for it in cached:
                                    it.setdefault("language", effective_lang)
                            if cur_country and (supports_country_extra or api.catalog_supports_genre(cat_info, cur_country) or country_lang):
                                for it in cached:
                                    it.setdefault("country", cur_country)
                            filtered = cached
                            if cur_genre:
                                filtered = api.filter_items_by_genre(filtered, cur_genre, media_type=m_type)
                            elif filtered and m_type and m_type not in ("all", "discover"):
                                filtered = [it for it in filtered if api.is_item_type_compatible(it, m_type)]
                            if filtered and effective_lang:
                                filtered = api.filter_items_by_genre(filtered, effective_lang, media_type=m_type)
                            if filtered and cur_country and not supports_country_extra:
                                filtered = api.filter_items_by_country(filtered, cur_country, media_type=m_type)
                            if filtered and cur_year and c_id not in ("year", "years", "acc85513", "tmdb.year"):
                                filtered = [it for it in filtered if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(cur_year)]
                            debug_log(f"unique catalog '{c_id}' ({m_type}) cached",
                                      f"{len(filtered)} kept of {len(cached)} (page {page}, genre={fetch_genre!r})")
                            return (key, page, filtered, len(cached), True)

                        if _is_event_set(abort_ev):
                            return None

                        try:
                            is_plugin_cat = (
                                cat_info.get("_source") in ("custom_plugin", "nuvio_plugin")
                                or str(m_url or "").startswith(("custom://", "nuvio://"))
                            )
                            # Aggregated views give each catalog 2.5 s so one slow
                            # addon cannot hold the grid; a single picked section
                            # is the only source, and channel lists (one has
                            # 1,700 channels) take ~6 s to start on a cold server.
                            if is_plugin_cat:
                                cat_timeout = 8.0
                            elif getattr(self, "_unique_section_scope", None):
                                cat_timeout = 15.0
                            else:
                                cat_timeout = 2.5
                            raw_items = api.fetch_items(
                                media_type=m_type,
                                catalog_id=c_id,
                                catalog_url=m_url,
                                genre=fetch_genre or "",
                                page=page,
                                limit=50,
                                timeout=cat_timeout,
                                # One picked section: show its first cards while a
                                # long list is still downloading.
                                stream_first_page=bool(getattr(self, "_unique_section_scope", None)) and not is_plugin_cat,
                                is_cancelled=(lambda: _is_event_set(abort_ev)),
                                extra_filters={"year": cur_year, "language": cur_lang, "country": cur_country, "network": cur_network},
                            )
                            if _is_event_set(abort_ev):
                                return None
                            items = list(raw_items) if raw_items is not None else None
                            if items:
                                if database.is_adult_content_hidden():
                                    items = [it for it in items if not api.is_adult_item(it)]
                                for it in items:
                                    if not it.get("addon_name"): it["addon_name"] = a_name
                                    if not it.get("catalog_name"): it["catalog_name"] = c_name
                                    if not it.get("catalog_id"): it["catalog_id"] = c_id
                                    if not it.get("manifest_url"): it["manifest_url"] = m_url
                                database.hydrate_items_from_metadata(items, media_type=m_type)
                                api.hydrate_missing_catalog_items(items, media_type=m_type)
                                if effective_lang and api.catalog_supports_filter(cat_info, effective_lang):
                                    for it in items:
                                        it.setdefault("language", effective_lang)
                                if cur_country and (supports_country_extra or api.catalog_supports_genre(cat_info, cur_country) or country_lang):
                                    for it in items:
                                        it.setdefault("country", cur_country)
                                if not _is_event_set(abort_ev):
                                    database.save_cached_catalog(cache_key, items)
                            filtered = items or []
                            if filtered and cur_genre:
                                filtered = api.filter_items_by_genre(filtered, cur_genre, media_type=m_type)
                            elif filtered and m_type and m_type not in ("all", "discover"):
                                filtered = [it for it in filtered if api.is_item_type_compatible(it, m_type)]
                            if filtered and effective_lang:
                                filtered = api.filter_items_by_genre(filtered, effective_lang, media_type=m_type)
                            if filtered and cur_country and not supports_country_extra:
                                filtered = api.filter_items_by_country(filtered, cur_country, media_type=m_type)
                            if filtered and cur_year and c_id not in ("year", "years", "acc85513", "tmdb.year"):
                                filtered = [it for it in filtered if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(cur_year)]
                            # Addon titles carry no age rating TMDb filtered
                            # for: Kids Safe Mode and R-Rated / 18+ Only look
                            # them up here, in the pool thread (cached reads
                            # are filtered by get_cached_catalog).
                            if filtered and database.is_adult_content_hidden():
                                filtered = api.prefilter_kids_safe_items(
                                    list(filtered), media_type=m_type,
                                    on_batch=_unique_streamer(key, page),
                                    is_cancelled=lambda: _is_event_set(abort_ev))
                            raw_count = len(raw_items) if raw_items is not None else -1
                            debug_log(f"unique catalog '{c_id}' ({m_type}) fetched",
                                      f"{len(filtered)} kept of {raw_count} (page {page}, genre={fetch_genre!r}, timeout {cat_timeout}s)")
                            return (key, page, filtered, raw_count, False)
                        except Exception as e:
                            debug_log(f"unique catalog '{c_id}' ({m_type}) failed", str(e))
                            logger.debug(f"Unique worker catalog fetch error: {e}")
                            return (key, page, None, -1, False)

                    if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                        return

                    pass_added = 0
                    # Cached answers are listed first: results that had to come off
                    # the network are held in this pile and appended after the pass,
                    # so the grid fills from what this machine already has before it
                    # fills from what it just asked for.
                    saw_cached_slice = False
                    pending_network = []
                    try:
                        # Sources that answer from this machine are submitted first, so
                        # no network answer can be handed to the UI before them.
                        batch_cats = sorted(
                            batch_cats,
                            key=lambda ckp: 0 if ckp[0].get("_source") in ("query_cache", "genre_cache") else 1,
                        )
                        def _fetch_cat_verified(cat_info, key, page):
                            # Content filters run here, in the pool thread, so a
                            # title that fails them never becomes a card and its
                            # poster is never downloaded. Lookups are cached.
                            res = _fetch_cat(cat_info, key, page)
                            if not res or not res[2] or not database.is_adult_content_hidden():
                                return res
                            # Only search results are verified here. Browse
                            # sources (Discover, genres, countries) keep their
                            # own filtering: looking up every card of every
                            # page queues behind TMDb's request window.
                            if cat_info.get("_source") not in _SEARCH_SOURCES:
                                return res
                            if _is_event_set(abort_ev):
                                return None
                            started = time.monotonic()
                            checked = api.prefilter_kids_safe_items(
                                list(res[2]), media_type=cat_info.get("media_type") or "movie",
                                drop_unverified=True, is_cancelled=lambda: _is_event_set(abort_ev))
                            debug_log(
                                f"unique content filter {cat_info.get('_source') or 'addon'} "
                                f"'{cat_info.get('catalog_id') or cat_info.get('query') or ''}'",
                                f"{len(checked)}/{len(res[2])} kept in {time.monotonic() - started:.2f}s",
                            )
                            return (res[0], res[1], checked, res[3], res[4])

                        futures = [pool.submit(_fetch_cat_verified, c, k, p) for c, k, p in batch_cats]
                        if site_cats and site_pool is None:
                            site_pool = concurrent.futures.ThreadPoolExecutor(
                                max_workers=CLOUDSTREAM_SEARCH_WORKERS, thread_name_prefix="cs-search")
                        for c, k, p in site_cats:
                            site_searches[site_pool.submit(_fetch_cat_verified, c, k, p)] = k
                        # Allow each paginated catalog request time to try both URL forms
                        # before this page can be issued again.
                        for f in _answers(futures):
                            from_site = site_searches.pop(f, None) is not None
                            if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                                break
                            res = f.result()
                            if not res:
                                continue
                            cat_key, page, items, raw_count, from_cache = res
                            # Network metadata may still be arriving. Keep its
                            # bounded wait outside the Unique state lock so the
                            # GTK callbacks and other catalog results stay responsive.
                            cat_info = self.unique_catalogs_by_key.get(cat_key, {})
                            if (
                                cur_network
                                and cat_info.get("_source") not in ("tmdb_network", "tmdb_catalog")
                                and not api.catalog_supports_extra(cat_info, ["network", "networks", "provider", "providers"])[0]
                            ):
                                network_media_type = (
                                    cat_info.get("media_type")
                                    or getattr(self, "_current_unique_media_type", None)
                                    or "all"
                                )
                                items = api.filter_items_by_network(
                                    items or [], cur_network,
                                    media_type=network_media_type,
                                    metadata_timeout=0.5,
                                )
                            # Process results under lock to prevent state corruption
                            with unique_lock:
                                if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                                    break
                                cat_info = self.unique_catalogs_by_key.get(cat_key, {})
                                source = cat_info.get("_source")
                                is_catalog_search = source == "catalog_search"
                                if is_catalog_search and (
                                    raw_count == -1 or raw_count == 0 or page >= MAX_ADDON_SEARCH_PAGES
                                    or not cat_info.get("supports_pagination", False)
                                    or from_site  # more of a site's pages only on scroll
                                ):
                                    pending_catalog_searches.discard(cat_key)

                                if raw_count == -1:
                                    self.unique_exhausted_catalogs.add(cat_key)
                                    self.unique_retryable_catalogs.add(cat_key)
                                    if cat_key in getattr(self, "unique_productive_catalogs", []):
                                        self.unique_productive_catalogs.remove(cat_key)
                                    continue
                                if raw_count == 0:
                                    self.unique_exhausted_catalogs.add(cat_key)
                                    self.unique_retryable_catalogs.discard(cat_key)
                                    if cat_key in getattr(self, "unique_productive_catalogs", []):
                                        self.unique_productive_catalogs.remove(cat_key)
                                    continue

                                self.unique_retryable_catalogs.discard(cat_key)
                                page_limit = 25 if is_catalog_search else 50
                                supports_pagination = (
                                    source in ("query_cache", "genre_cache")
                                    or bool(cat_info.get("supports_pagination", False))
                                    or (not is_catalog_search and raw_count >= page_limit)
                                )
                                self.unique_page_per_catalog[cat_key] = page + 1
                                if not supports_pagination:
                                    self.unique_exhausted_catalogs.add(cat_key)

                                unique_new = []
                                for item in items or []:
                                    if database.is_adult_content_hidden() and api.is_adult_item(item):
                                        continue
                                    if self._is_unique_item(item):
                                        unique_new.append(item)
                                        collected.append(item)
                                        pass_added += 1

                                n_streamed = streamed.pop((cat_key, page), 0)
                                pass_added += n_streamed
                                if cat_info.get("manifest_url") and source not in ("query_cache", "genre_cache"):
                                    debug_log(f"unique catalog '{cat_key[1]}' added",
                                              f"{len(unique_new)} new of {len(items or [])}"
                                              + (f", {n_streamed} shown while checking" if n_streamed else ""))
                                if unique_new or n_streamed:
                                    self.unique_empty_streak[cat_key] = 0
                                    if not hasattr(self, "unique_productive_catalogs"):
                                        self.unique_productive_catalogs = []
                                    if cat_key not in self.unique_productive_catalogs:
                                        self.unique_productive_catalogs.append(cat_key)
                                    if not unique_new:
                                        pass  # every card already went out while being checked
                                    elif from_site:
                                        # Shown as each site answers, not held for the pass.
                                        GLib.idle_add(self._append_unique_slice_to_ui, unique_new, req_id)
                                    elif from_cache:
                                        saw_cached_slice = True
                                        GLib.idle_add(self._append_unique_slice_to_ui, unique_new, req_id)
                                    elif saw_cached_slice:
                                        # A cached slice is already on its way to the UI,
                                        # so this one goes behind it instead of cutting in.
                                        pending_network.extend(unique_new)
                                    else:
                                        # Nothing local has answered this pass; keep
                                        # streaming instead of holding every card back.
                                        GLib.idle_add(self._append_unique_slice_to_ui, unique_new, req_id)
                                else:
                                    # Providers can repeat pages or return items that
                                    # do not pass the active filters. Allow a few pages
                                    # to advance, then stop this source like Nuvio does.
                                    streak = self.unique_empty_streak.get(cat_key, 0) + 1
                                    self.unique_empty_streak[cat_key] = streak
                                    if streak >= 3:
                                        self.unique_exhausted_catalogs.add(cat_key)
                                        if cat_key in getattr(self, "unique_productive_catalogs", []):
                                            self.unique_productive_catalogs.remove(cat_key)

                    except (concurrent.futures.TimeoutError, RuntimeError):
                        pass
                    finally:
                        # Whatever was held back belongs after the cached slices, so it
                        # goes out when the pass ends rather than being dropped: these
                        # items are already marked as seen and would never return.
                        with unique_lock:
                            if pending_network:
                                # Held for the way back if the grid was left.
                                GLib.idle_add(self._append_unique_slice_to_ui, list(pending_network), req_id)
                                pending_network = []

                    if (pass_added and len(collected) >= target_batch_count
                            and not pending_catalog_searches and not site_searches):
                        break

                with unique_lock:
                    has_more = len(self.unique_exhausted_catalogs) < num_catalogs
                self.has_more_unique = has_more
                if not collected and not has_more:
                    GLib.idle_add(self._deliver_unique_slices_to_ui, [], req_id, False)
                elif not collected and has_more:
                    GLib.idle_add(self._deliver_unique_slices_to_ui, [], req_id, True)
            except (RuntimeError, Exception) as e:
                logger.debug(f"Unique batch worker stopped or encountered error: {e}")
                self._set_discover_spinner_active(False)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
                if site_pool is not None:
                    site_pool.shutdown(wait=False, cancel_futures=True)
                if getattr(self, "_unique_active_pool", None) is pool:
                    self._unique_active_pool = None

                def _finish_unique_batch():
                    if req_id == getattr(self, "unique_request_id", 0):
                        self.is_fetching_unique = False
                        if searching:
                            api.set_foreground_priority(False)
                    if _is_event_set(abort_ev) or req_id != getattr(self, "unique_request_id", 0):
                        if not getattr(self, "is_fetching_unique", False):
                            self._set_discover_spinner_active(False)
                        return False
                    
                    if collected:
                        def check_fill():
                            if req_id != getattr(self, "unique_request_id", 0) or _is_event_set(abort_ev):
                                self._set_discover_spinner_active(False)
                                return False
                            if not getattr(self, "has_more_unique", True) or getattr(self, "is_fetching_unique", False):
                                if not getattr(self, "is_fetching_unique", False):
                                    self._set_discover_spinner_active(False)
                                return False
                            loaded = False
                            if hasattr(self, "unique_scrolled") and self.unique_scrolled is not None:
                                adj = self.unique_scrolled.get_vadjustment()
                                if adj and hasattr(adj, "get_page_size"):
                                    page_size = adj.get_page_size()
                                    upper = adj.get_upper()
                                    value = adj.get_value()
                                    if page_size > 0 and upper <= page_size:
                                        # Sparse filters may need several source pages
                                        # before the grid becomes scrollable. Keep this
                                        # bounded while allowing enough batches to fill
                                        # a short viewport without a scroll event.
                                        auto_fill_count = getattr(self, "_unique_auto_fill_count", 0)
                                        if auto_fill_count < 8:
                                            self._unique_auto_fill_count = auto_fill_count + 1
                                            self._load_next_unique_batch()
                                            loaded = True
                                    elif page_size > 0 and value + page_size >= upper - 800:
                                        # Scroll signals can arrive while a batch is loading
                                        # and be ignored. Recheck the bottom after it finishes.
                                        self._load_next_unique_batch()
                                        loaded = True
                            if not loaded and not getattr(self, "is_fetching_unique", False):
                                self._set_discover_spinner_active(False)
                            return False
                        GLib.timeout_add(250, check_fill)
                    elif not getattr(self, "is_fetching_unique", False):
                        self._set_discover_spinner_active(False)
                    return False
                GLib.idle_add(_finish_unique_batch)

        threading.Thread(target=worker, daemon=True).start()
