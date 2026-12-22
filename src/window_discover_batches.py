# window_discover_batches.py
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

"""Loading the Home/Discover feed in batches: fetching the next catalogs' rows on a worker thread and adding the late rows when they arrive."""

from gettext import gettext as _
from .utils import logger, debug_log
import threading
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from .window_common import (
    DISCOVER_ROW_CARD_LIMIT,
    DISCOVER_ROW_FILL_PAGES,
    _is_event_set,
)
from .window_discover import _first_feed_child
from . import catalog_lanes
from . import window_discover_dropdowns


def _children(box):
    child = box.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


class DiscoverBatchesMixin:
    """Loading the Home/Discover feed in batches: fetching the next catalogs' rows on a worker thread and adding the late rows when they arrive."""

    def _discover_lane_pools(self, req_id):
        """The lane pools of this feed request, shared by its batches. Main thread."""
        pools = getattr(self, "_discover_active_pool", None)
        if isinstance(pools, catalog_lanes.LanePools) and pools.req_id == req_id and not pools.closed:
            return pools
        if isinstance(pools, catalog_lanes.LanePools):
            pools.shutdown(cancel_futures=True)
        pools = self._discover_active_pool = catalog_lanes.LanePools(req_id)
        return pools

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
                slot._lane = catalog_lanes.lane_of(_slot_item)
                slot._row_info = _slot_item
                slot._row_request_id = req_id
                target_box.append(slot)
                row_slots.append(slot)

        executor = DiscoverBatchesMixin._discover_lane_pools(self, req_id)

        def worker():
            from . import api, database
            late_count = 0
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

                        # A channel catalog answers the categories it declares
                        # ("India", "Cricket"), never a TMDb genre.
                        channel_genre = bool(current_g) and m_type in (
                            "tv", "channel", "live", "music", "radio", "podcast")
                        if channel_genre and current_g not in window_discover_dropdowns.declared_genre_options([row_info]):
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
                        # The unfiltered row in the cache does not stand in for the
                        # genre's: most catalogs name no genres, so nearly every
                        # title in it would stay.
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
                            # Channels are already the category asked for; their
                            # cards name no genre to check it by.
                            if current_g and not channel_genre:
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

                        def _ask_catalog():
                            return api.fetch_items(
                                media_type=m_type,
                                catalog_id=c_id,
                                catalog_url=m_url,
                                genre=fetch_genre or "",
                                page=1,
                                limit=DISCOVER_ROW_CARD_LIMIT,
                                # A picked genre is often a page the addon has
                                # yet to load from its own site.
                                timeout=8.0 if is_plugin_row or fetch_genre else 2.5,
                                is_cancelled=(lambda: _is_event_set(abort_ev)),
                                extra_filters={"year": current_y, "language": current_l, "country": current_c, "network": cur_network},
                            )

                        # Often one catalog alone has the picked genre: a failed
                        # request, or a host resting after two, left the page
                        # empty. Wait for the host and ask once more.
                        if fetch_genre and not is_plugin_row:
                            api.wait_until_host_is_asked_again(m_url, _row_cancelled)
                        items = _ask_catalog()
                        if items is None and fetch_genre and not is_plugin_row and not _row_cancelled():
                            api.wait_until_host_is_asked_again(m_url, _row_cancelled)
                            items = _ask_catalog()
                        if _is_event_set(abort_ev):
                            return None
                        if items is None and current_g and not channel_genre:
                            # Not reachable: the unfiltered row's titles known to
                            # be of this genre, shown but not cached as its answer.
                            known = database.get_cached_catalog(
                                f"discover:{m_url}:{c_id}:{m_type}{year_suffix}{lang_suffix}{country_suffix}"
                                f"{network_suffix}:row{DISCOVER_ROW_CARD_LIMIT}",
                                max_age_hours=database.CATALOG_CACHE_HOURS) or []
                            database.hydrate_items_from_metadata(known, media_type=m_type)
                            known = [it for it in known if it.get("genres") and not api.is_hidden_unreleased(it)]
                            return (row_info, api.filter_items_by_genre(known, current_g, media_type=m_type))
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
                            if current_g and not channel_genre:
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

                # Fetch the batch's rows in parallel, each in its provider kind's
                # lane, and stream completed rows immediately
                results = [None] * len(batch_items)
                future_to_idx = {}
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
                        lane_by_future = {}
                        for idx, ri in enumerate(batch_items):
                            lane = catalog_lanes.lane_of(ri)
                            fut = executor.submit(lane, api.run_in_background_requests, _fetch_row_reported, ri)
                            future_to_idx[fut] = idx
                            lane_by_future[fut] = lane
                    except RuntimeError:
                        # Executor or Python interpreter shutting down
                        return
                    for future in catalog_lanes.iter_batch(lane_by_future, batch_timeout):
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
                finally:
                    # Rows still loading when the batch gives up keep their slot
                    # and render when they arrive: on an empty cache (a new
                    # install) TMDb can take far longer than the batch waits,
                    # and dropping them left Home with "No items found".
                    late = {}
                    if req_id == getattr(self, "discover_request_id", 0) and not _is_event_set(abort_ev):
                        late = {f: i for f, i in future_to_idx.items() if results[i] is None and not f.cancelled()}
                    late_count = len(late)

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
                            elif not current and not getattr(slot, "_is_populated", False):
                                # Cancelled by leaving the view: the empty slot
                                # stays and is loaded again on return
                                # (_requeue_lost_discover_rows).
                                slot._row_lost = True
                            elif target_box and slot.get_parent() == target_box and not getattr(slot, "_is_populated", False):
                                target_box.remove(slot)
                            if current:
                                self._finish_discover_late_rows(target_box)
                                self._maybe_reveal_discover_feed(target_box)
                            return False
                        GLib.idle_add(_apply)

                    if late:
                        debug_log(f"discover batch keeps {len(late)} slow rows loading (req_id={req_id})")
                        for fut, slot_idx in late.items():
                            fut.add_done_callback(lambda f, i=slot_idx: _on_late_row(f, i))
                    if req_id != getattr(self, "discover_request_id", 0) or _is_event_set(abort_ev):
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

                    if added_count == 0 and not late_count:
                        self._discover_empty_batches = getattr(self, "_discover_empty_batches", 0) + 1
                    elif added_count:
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

                    if added_count == 0 and more_catalogs and not late_count:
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

                    late_pending = bool(target_box and more_catalogs
                                        and catalog_lanes.late_rows_hold_next_batch(_children(target_box)))
                    if late_pending:
                        # TMDb or addon rows are still loading (the next batch
                        # would only compete with them for the same hosts), or
                        # many slow-lane rows are. It starts when they land
                        # (_finish_discover_late_rows).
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

    def _requeue_lost_discover_rows(self, view_data):
        """Main thread, when a kept view is shown again: rows that were still
        loading when it was left go back in front of the rows not loaded yet."""
        target_box = view_data.get("box")
        rows = view_data.get("catalog_list")
        if target_box is None or not rows:
            return
        req_id = getattr(self, "discover_request_id", 0)
        lost = []
        for slot in list(_children(target_box)):
            if getattr(slot, "_is_populated", False):
                continue
            if getattr(slot, "_row_lost", False) is True or (
                    getattr(slot, "_awaiting_late_row", False) is True
                    and getattr(slot, "_row_request_id", req_id) != req_id):
                lost.append(slot._row_info)
                target_box.remove(slot)
        if not lost:
            return
        lost_ids = {id(row) for row in lost}
        next_index = view_data.get("next_row_index", 0)
        loaded = [row for row in rows[:next_index] if id(row) not in lost_ids]
        waiting = [row for row in rows[next_index:] if id(row) not in lost_ids]
        rows[:] = loaded + lost + waiting
        view_data["next_row_index"] = len(loaded)
        debug_log(f"discover loads {len(lost)} rows again that were cut off by leaving the view")

    def _finish_discover_late_rows(self, target_box):
        """After a slow row landed or failed: once nothing is loading and the
        page is still empty, say so instead of spinning forever."""
        if target_box is None or getattr(self, "discover_box", None) is not target_box:
            return
        if getattr(self, "_discover_is_loading_rows", False):
            return
        slots = list(_children(target_box))
        req_id = getattr(self, "discover_request_id", 0)
        more = self._discover_next_row_index < len(getattr(self, "_discover_catalog_list", ()) or ())
        if more:
            if (getattr(self, "_discover_resume_after_late", None) == req_id
                    and not catalog_lanes.late_rows_hold_next_batch(slots)):
                self._discover_resume_after_late = None
                debug_log(f"discover slow rows done, next batch starts (req_id={req_id})")
                self._load_next_discover_batch(req_id, batch_size=4)
            return
        if any(getattr(s, "_awaiting_late_row", False) or getattr(s, "_is_populated", False)
               or getattr(s, "_is_catalog_row", False) for s in slots):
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
