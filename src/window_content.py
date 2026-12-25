# window_content.py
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

"""The See All content grid, Continue Watching activation, flowbox population and opening details pages."""

import gi
from gettext import gettext as _
import time
from . import i18n
from .utils import (
    logger,
    debug_log,
    playback_trace_step,
)
import threading
from . import database
from .stream_types import is_player_page_url
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib, Gtk
from .window_common import (
    resume_min_position_seconds,
    _is_event_set,
    _is_plugin_catalog_url,
    _extract_active_discover_query,
    _fresh_stream_candidates,
    _merge_fresh_stream_queue,
    order_resume_queue,
    is_user_picked_stream,
    _streams_match,
)
from .details_page import MovieDetailsPage


class ContentGridMixin:
    """The See All content grid, Continue Watching activation, flowbox population and opening details pages."""

    def _refresh_content(self):
        from .movie_widget import cancel_pending_image_downloads
        cancel_pending_image_downloads()
        self._forget_interrupted_grid("content")
        self.content_request_id = getattr(self, "content_request_id", 0) + 1
        self.is_fetching_content = False
        self._set_discover_spinner_active(True)
        if hasattr(self, "_content_abort_event") and self._content_abort_event:
            self._content_abort_event.set()
        self._content_abort_event = threading.Event()
        self.content_page = 1
        self.content_error_count = 0
        self.content_seen_ids.clear()
        self.has_more_content = True
        self._content_auto_fill_count = 0
        
        # Clear flowbox
        if hasattr(self.content_flowbox, "remove_all"):
            self.content_flowbox.remove_all()
        else:
            while self.content_flowbox.get_first_child() is not None:
                self.content_flowbox.remove(self.content_flowbox.get_first_child())
            
        if self.current_catalog:
            self._fetch_content_page()

    def _fetch_content_page(self):
        if not self.current_catalog or not getattr(self, "has_more_content", True):
            self._set_discover_spinner_active(False)
            return

        if getattr(self, "is_fetching_content", False):
            return

        self.is_fetching_content = True
        self._set_discover_spinner_active(True)

        current_req_id = getattr(self, "content_request_id", 0)
        abort_ev = getattr(self, "_content_abort_event", None)
        page_to_fetch = getattr(self, "content_page", 1)
        media_type = self.current_media_type
        catalog = dict(self.current_catalog)
        genre = self.current_genre
        year = getattr(self, "current_year", None)

        def fetch():
            # Once cancelled, the flag and the spinner belong to a newer request.
            if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                return
            from . import api, database
            import concurrent.futures
            items = []
            raw_count = 0
            active_discover_type = getattr(self, "_current_discover_type", "all")
            try:
                cat_url = catalog.get("manifest_url")
                cat_id = catalog.get("catalog_id")

                fetch_genre = genre
                cur_sort_val = getattr(self, "current_sort", None)
                cur_lang = getattr(self, "current_language", None)
                if not isinstance(cur_lang, str) or cur_lang in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
                    cur_lang = None
                cur_country = getattr(self, "current_country", None)
                if not isinstance(cur_country, str) or cur_country in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
                    cur_country = None
                cur_network = getattr(self, "current_network", None)
                if not isinstance(cur_network, str) or cur_network in ("All Networks", _("All Networks"), "Network", _("Network"), "All"):
                    cur_network = None
                supports_country_extra = (
                    api.catalog_supports_extra(catalog, ["country", "origin_country", "countries"])[0]
                    if catalog.get("_source") != "tmdb_catalog" else False
                )
                supports_network_extra = (
                    True if catalog.get("_source") == "tmdb_catalog"
                    else api.catalog_supports_extra(catalog, ["network", "networks", "provider", "providers"])[0]
                )
                supports_year_filter = bool(
                    year
                    and catalog.get("_source") != "tmdb_catalog"
                    and api.catalog_supports_genre(catalog, year)
                )

                genre_unsupported = bool(
                    genre
                    and catalog.get("_source") != "tmdb_catalog"
                    and not api.catalog_supports_genre(catalog, genre)
                )

                if cur_sort_val == "Year" or (cat_id == "year" and not genre):
                    fetch_genre = str(year) if year and str(year) not in ("All Years", "All", _("All Years"), "Year", _("Year")) else ""
                elif not genre and cur_lang:
                    fetch_genre = cur_lang if api.catalog_supports_genre(catalog, cur_lang) else ""
                elif not genre and cur_country and not supports_country_extra:
                    fetch_genre = cur_country if api.catalog_supports_genre(catalog, cur_country) else ""
                elif not genre and cur_sort_val == "Language":
                    fetch_genre = getattr(self, "current_language", None)

                genre_suffix = f":{fetch_genre}" if fetch_genre else ""
                year_suffix = f":y{year}" if year else ""
                lang_suffix = f":l{cur_lang}" if cur_lang else ""
                country_suffix = f":c{cur_country}" if cur_country else ""
                network_suffix = f":n{cur_network}" if cur_network else ""
                cache_key = f"discover:{cat_url}:{cat_id}:{active_discover_type}{genre_suffix}{year_suffix}{lang_suffix}{country_suffix}{network_suffix}:p{page_to_fetch}"
                if catalog.get("_source") == "tmdb_catalog":
                    from . import tmdb_helper
                    cache_key += f":o{tmdb_helper.catalog_language_code(cat_id, cur_lang, cur_country, cur_network, catalog.get('home_language'))}"

                # 1. DB-first: instant results from SQLite cache
                db_first_items = []
                target_db_mt = media_type if active_discover_type != "all" else None
                active_query = _extract_active_discover_query(self)
                if active_query:
                    query_title_only = self._is_discover_search_title_only()
                    # 1. DB-first: instant local results from SQLite cache
                    search_items = database.get_cached_items_by_search(
                        active_query,
                        media_type=target_db_mt,
                        genre=genre,
                        year=year,
                        country=cur_country,
                        sort_mode=cur_sort_val,
                        limit=80,
                        offset=(page_to_fetch - 1) * 80,
                        title_only=query_title_only,
                        language=cur_lang,
                        # Plugin titles only while browsing that plugin's own catalog.
                        exclude_plugins=True,
                        allowed_manifest_url=cat_url if _is_plugin_catalog_url(cat_url) else None,
                    )
                    database.hydrate_items_from_metadata(search_items, media_type=media_type)
                    api.hydrate_missing_catalog_items(search_items, media_type=media_type)
                    search_items = api.prefilter_kids_safe_items(search_items, media_type=media_type)
                    def apply_search_content(found_items=search_items):
                        if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                            return False
                        self.is_fetching_content = False
                        self._set_discover_spinner_active(False)
                        if found_items:
                            self.content_error_count = 0
                            if page_to_fetch == 1 and not (hasattr(self, "content_flowbox") and self.content_flowbox.get_first_child()):
                                self._populate_flowbox(self.content_flowbox, found_items, self.content_seen_ids)
                                self._schedule_deferred_menu_build(1000)
                            else:
                                self._append_flowbox(self.content_flowbox, found_items, self.content_seen_ids)
                            self.content_page = page_to_fetch + 1
                        return False
                    GLib.idle_add(apply_search_content)

                    # 2. Then search catalogs for title substring on page 1
                    if page_to_fetch == 1:
                        def on_content_search_batch(batch):
                            if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                return
                            new_items = []
                            for it in batch:
                                cid = it.get("id") or it.get("imdb_id")
                                if cid and cid not in self.content_seen_ids:
                                    q_l = active_query.lower()
                                    if q_l not in (it.get("title") or it.get("name") or "").lower():
                                        continue
                                    self.content_seen_ids.add(cid)
                                    new_items.append(it)
                            if new_items:
                                database.hydrate_items_from_metadata(new_items, media_type=media_type)
                                api.hydrate_missing_catalog_items(new_items, media_type=media_type)
                                new_items = api.prefilter_kids_safe_items(new_items, media_type=media_type)
                                def append_content_ui(items_to_add=new_items):
                                    if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                        return False
                                    self._append_flowbox(self.content_flowbox, items_to_add, self.content_seen_ids)
                                    return False
                                GLib.idle_add(append_content_ui)

                        try:
                            api.fetch_items(
                                media_type=media_type if media_type not in ("all", "discover") else "movie",
                                query=active_query,
                                catalog_id=cat_id,
                                catalog_url=cat_url,
                                title_only=True,
                                on_item_found=on_content_search_batch,
                                is_cancelled=(lambda: current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev))
                            )
                        except Exception as e:
                            logger.debug(f"Content catalog search error: {e}")

                        def finalize_content_search():
                            if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                return False
                            self.has_more_content = False
                            self.is_fetching_content = False
                            self._set_discover_spinner_active(False)
                            if hasattr(self, "content_flowbox"):
                                self._update_flowbox_empty_state(self.content_flowbox)
                            return False
                        GLib.idle_add(finalize_content_search)
                    return

                if page_to_fetch == 1:
                    if year and str(year) not in ("All Years", "All", _("All Years"), "Year", _("Year")):
                        db_first_items = database.get_cached_items_by_year(
                            year,
                            media_type=target_db_mt,
                            genre=genre,
                            country=cur_country,
                            sort_mode=cur_sort_val,
                            limit=80,
                            offset=0,
                            language=cur_lang,
                        )
                    elif genre:
                        db_first_items = database.get_cached_items_by_genre(
                            genre,
                            media_type=target_db_mt,
                            year=year,
                            country=cur_country,
                            sort_mode=cur_sort_val,
                            limit=80,
                            offset=0,
                            language=cur_lang,
                        )
                    elif cur_country:
                        db_first_items = database.get_cached_items_by_country(
                            cur_country,
                            media_type=target_db_mt,
                            year=year,
                            sort_mode=cur_sort_val,
                            limit=80,
                            offset=0,
                            language=cur_lang,
                        )
                    elif cur_lang:
                        db_first_items = database.get_cached_items_by_genre(
                            None,
                            media_type=target_db_mt,
                            year=year,
                            country=cur_country,
                            sort_mode=cur_sort_val,
                            limit=80,
                            offset=0,
                            language=cur_lang,
                        )
                    if db_first_items:
                        db_first_items = api.prefilter_kids_safe_items(
                            db_first_items, media_type=media_type,
                            is_cancelled=lambda: _is_event_set(abort_ev))
                    if db_first_items and not _is_event_set(abort_ev):
                        def apply_db_first(items_to_show=db_first_items):
                            if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                return False
                            self._populate_flowbox(self.content_flowbox, items_to_show, self.content_seen_ids)
                            self._schedule_deferred_menu_build(1000)
                            def check_fill_db():
                                if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                    return False
                                if getattr(self, "has_more_content", True) and hasattr(self, "content_scrolled") and self.content_scrolled:
                                    self._on_content_scroll(self.content_scrolled.get_vadjustment())
                                return False
                            GLib.timeout_add(150, check_fill_db)
                            return False
                        GLib.idle_add(apply_db_first)

                if genre_unsupported and not db_first_items:
                    debug_log(f"content: skipping catalog '{cat_id}' — genre '{genre}' not supported")
                    def apply_unsupported_genre():
                        if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                            return False
                        self.is_fetching_content = False
                        self.has_more_content = False
                        self._set_discover_spinner_active(False)
                        if not (hasattr(self, "content_flowbox") and self.content_flowbox.get_first_child()):
                            empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
                            empty_box.set_valign(Gtk.Align.CENTER)
                            empty_box.set_halign(Gtk.Align.CENTER)
                            empty_box.set_margin_top(60)
                            empty_box.add_css_class("dim-label")
                            empty_lbl = Gtk.Label(label=_("No items found for this genre."))
                            empty_lbl.add_css_class("title-3")
                            empty_box.append(empty_lbl)
                            self.content_flowbox.append(empty_box)
                        return False
                    GLib.idle_add(apply_unsupported_genre)
                    return

                # Cache-first: show instantly if we have a recent result
                cached = database.get_cached_catalog(cache_key, max_age_hours=database.CATALOG_CACHE_HOURS)
                if _is_event_set(abort_ev):
                    return
                if cached:
                    database.hydrate_items_from_metadata(cached, media_type=media_type)
                    api.hydrate_missing_catalog_items(cached, media_type=media_type)
                    if cur_lang and api.catalog_supports_genre(catalog, cur_lang):
                        for it in cached:
                            it.setdefault("language", cur_lang)
                    if cur_country and (supports_country_extra or api.catalog_supports_genre(catalog, cur_country)):
                        for it in cached:
                            it.setdefault("country", cur_country)
                    if genre:
                        cached = api.filter_items_by_genre(cached, genre, media_type=media_type)
                    elif cached and media_type and active_discover_type != "all":
                        cached = [it for it in cached if api.is_item_type_compatible(it, media_type)]
                    if cached and cur_lang:
                        cached = api.filter_items_by_genre(cached, cur_lang, media_type=media_type)
                    if cached and cur_country and not supports_country_extra:
                        cached = api.filter_items_by_country(cached, cur_country, media_type=media_type)
                    if cached and cur_network and not supports_network_extra:
                        cached = api.filter_items_by_network(cached, cur_network, media_type=media_type)
                    if cached and year and cat_id != "year" and not supports_year_filter:
                        cached = [it for it in cached if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(str(year))]
                    if cached and database.is_adult_content_hidden():
                        cached = api.prefilter_kids_safe_items(cached, media_type=media_type)
                    if cached:
                        cached = [it for it in cached if not api.is_hidden_unreleased(it)]
                    if cached and not _is_event_set(abort_ev):
                        database.save_cached_catalog(cache_key, cached)
                    c_id = str(catalog.get("catalog_id", "")).lower()
                    c_name = str(catalog.get("catalog_name", "") or catalog.get("display_name", "")).lower()
                    is_date_catalog = any(k in c_id or k in c_name for k in ("new", "latest", "recent", "last added", "year"))
                    if cached and catalog.get("_source") == "tmdb_catalog" and catalog.get("tmdb_sort") == "date":
                        cached.sort(key=lambda it: str(it.get("release_date") or ""), reverse=True)
                    elif cached and is_date_catalog and cur_sort_val in ("Recent", "New", "Last Added"):
                        cached.sort(key=lambda it: str(it.get("year") or it.get("releaseInfo") or "")[:4], reverse=True)
                    def apply_cached(cached_items=cached):
                        if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                            return False
                        self.is_fetching_content = False
                        self._set_discover_spinner_active(False)
                        if cached_items:
                            self.content_error_count = 0
                            if page_to_fetch == 1 and not (hasattr(self, "content_flowbox") and self.content_flowbox.get_first_child()):
                                self._populate_flowbox(self.content_flowbox, cached_items, self.content_seen_ids)
                                self._schedule_deferred_menu_build(1000)
                            else:
                                self._append_flowbox(self.content_flowbox, cached_items, self.content_seen_ids)
                            self.content_page = page_to_fetch + 1
                        def check_fill_cached():
                            if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                return False
                            if getattr(self, "has_more_content", True) and hasattr(self, "content_scrolled") and self.content_scrolled:
                                self._on_content_scroll(self.content_scrolled.get_vadjustment())
                            return False
                        GLib.timeout_add(150, check_fill_cached)
                        return False
                    GLib.idle_add(apply_cached)
                    return

                # No cache — fetch from network and save
                if _is_event_set(abort_ev):
                    return
                yr_str = str(year) if year and str(year) not in ("All Years", "All", _("All Years"), "Year", _("Year")) else ""
                if catalog.get("_source") == "tmdb_catalog":
                    from . import tmdb_helper
                    if media_type in ("all", "movie_series", "discover"):
                        items_by_type = []
                        total_pages = 0
                        for catalog_type in ("movie", "series"):
                            typed_items, typed_pages = tmdb_helper.fetch_default_tmdb_catalog_page(
                                catalog_id=cat_id,
                                media_type=catalog_type,
                                page=page_to_fetch,
                                limit=40,
                                genre=genre,
                                year=year,
                                language=cur_lang,
                                country=cur_country,
                                network=cur_network,
                                home_language=catalog.get("home_language"),
                            )
                            items_by_type.append(typed_items or [])
                            total_pages = max(total_pages, int(typed_pages or 0))
                        items = []
                        max_items = max((len(typed_items) for typed_items in items_by_type), default=0)
                        for index in range(max_items):
                            for typed_items in items_by_type:
                                if index < len(typed_items):
                                    items.append(typed_items[index])
                    else:
                        items, total_pages = tmdb_helper.fetch_default_tmdb_catalog_page(
                            catalog_id=cat_id,
                            media_type=media_type,
                            page=page_to_fetch,
                            limit=80,
                            genre=genre,
                            year=year,
                            language=cur_lang,
                            country=cur_country,
                            network=cur_network,
                            home_language=catalog.get("home_language"),
                        )
                    # Cinemeta cannot list one language: an empty page in Hindi stays empty.
                    if not items and tmdb_helper.cinemeta_can_stand_in(cat_id, catalog.get("home_language")) and not (genre or year or cur_lang or cur_country or cur_network):
                        cinemeta_cat_id = "year" if cat_id == "new-on-streaming" else ("imdbRating" if cat_id == "top-rated" else "top")
                        fallback_types = ("movie", "series") if media_type in ("all", "movie_series", "discover") else (media_type,)
                        fallback_by_type = [
                            api.fetch_items(
                                media_type=fallback_type,
                                catalog_id=cinemeta_cat_id,
                                catalog_url="https://v3-cinemeta.strem.io/manifest.json",
                                page=page_to_fetch,
                                is_cancelled=(lambda: _is_event_set(abort_ev))
                            ) or []
                            for fallback_type in fallback_types
                        ]
                        items = []
                        max_fallback_items = max((len(fallback_items) for fallback_items in fallback_by_type), default=0)
                        for index in range(max_fallback_items):
                            for fallback_items in fallback_by_type:
                                if index < len(fallback_items):
                                    items.append(fallback_items[index])
                    catalog["tmdb_total_pages"] = total_pages
                elif active_discover_type == "all" and (year or cur_sort_val == "Year" or cat_id == "year"):
                    def _fetch_sub(mt):
                        if _is_event_set(abort_ev):
                            return []
                        return api.fetch_items(
                            media_type=mt,
                            catalog_id=cat_id if cat_id == "year" else "year",
                            catalog_url=cat_url or "https://v3-cinemeta.strem.io/manifest.json",
                            genre=yr_str,
                            page=page_to_fetch,
                            is_cancelled=(lambda: _is_event_set(abort_ev)),
                            extra_filters={"year": year, "language": cur_lang, "country": cur_country, "network": cur_network},
                        ) or []

                    try:
                        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                            f_m = ex.submit(_fetch_sub, "movie")
                            f_s = ex.submit(_fetch_sub, "series")
                            m_items = f_m.result()
                            s_items = f_s.result()
                    except RuntimeError:
                        return
                    combined = []
                    max_len = max(len(m_items), len(s_items))
                    for i in range(max_len):
                        if i < len(m_items):
                            combined.append(m_items[i])
                        if i < len(s_items):
                            combined.append(s_items[i])
                    items = combined
                    if not items and page_to_fetch == 1 and yr_str:
                        for a in database.get_addons():
                            if _is_event_set(abort_ev):
                                break
                            m_u = a.get("manifest_url", "")
                            if not m_u or not a.get("enabled", True):
                                continue
                            addon_cats = api.get_addon_catalogs(a, cache_only=True)
                            for c in (addon_cats or []):
                                if c.get("id") in ("years", "year", "acc85513", "tmdb.year"):
                                    extra_res = api.fetch_items(
                                        media_type=c.get("type", "movie"),
                                        catalog_id=c.get("id"),
                                        catalog_url=m_u,
                                        genre=yr_str,
                                        page=page_to_fetch,
                                        is_cancelled=(lambda: _is_event_set(abort_ev))
                                    )
                                    if extra_res:
                                        items.extend(extra_res)
                            if items:
                                break
                elif (year and (cur_sort_val == "Year" or cat_id == "year")) or cat_id == "year":
                    target_mt = "series" if active_discover_type == "series" else ("anime" if active_discover_type == "anime" else "movie")
                    items = api.fetch_items(
                        media_type=target_mt,
                        catalog_id=cat_id if cat_id == "year" else "year",
                        catalog_url=cat_url or "https://v3-cinemeta.strem.io/manifest.json",
                        genre=yr_str,
                        page=page_to_fetch,
                        is_cancelled=(lambda: _is_event_set(abort_ev))
                    )
                    if not items and page_to_fetch == 1 and yr_str:
                        for a in database.get_addons():
                            if _is_event_set(abort_ev):
                                break
                            m_u = a.get("manifest_url", "")
                            if not m_u or not a.get("enabled", True):
                                continue
                            addon_cats = api.get_addon_catalogs(a, cache_only=True)
                            for c in (addon_cats or []):
                                if c.get("id") in ("years", "year", "acc85513", "tmdb.year") and api.is_type_match(c.get("type"), target_mt):
                                    extra_res = api.fetch_items(
                                        media_type=target_mt,
                                        catalog_id=c.get("id"),
                                        catalog_url=m_u,
                                        genre=yr_str,
                                        page=1,
                                        is_cancelled=(lambda: _is_event_set(abort_ev))
                                    )
                                    if extra_res:
                                        items = extra_res
                                        break
                            if items:
                                break
                else:
                    items = api.fetch_items(
                        media_type=media_type,
                        catalog_id=cat_id,
                        catalog_url=cat_url,
                        genre=fetch_genre or "",
                        page=page_to_fetch,
                        is_cancelled=(lambda: _is_event_set(abort_ev)),
                        extra_filters={"year": year, "language": cur_lang, "country": cur_country, "network": cur_network},
                        # The one section on screen: wait for a slow addon (big
                        # channel lists start ~6 s late) rather than show nothing.
                        timeout=15.0,
                        stream_first_page=True,
                    )

                if _is_event_set(abort_ev):
                    return
                raw_count = len(items) if items else 0
                if items:
                    database.hydrate_items_from_metadata(items, media_type=media_type)
                    api.hydrate_missing_catalog_items(items, media_type=media_type)
                    if cur_lang and api.catalog_supports_genre(catalog, cur_lang):
                        for it in items:
                            it.setdefault("language", cur_lang)
                    if cur_country and (supports_country_extra or api.catalog_supports_genre(catalog, cur_country)):
                        for it in items:
                            it.setdefault("country", cur_country)
                    if not _is_event_set(abort_ev):
                        database.save_cached_catalog(cache_key, items)
                if items and genre:
                    items = api.filter_items_by_genre(items, genre, media_type=media_type)
                elif items and media_type and active_discover_type != "all":
                    items = [it for it in items if api.is_item_type_compatible(it, media_type)]
                if items and cur_lang:
                    items = api.filter_items_by_genre(items, cur_lang, media_type=media_type)
                if items and cur_country and not supports_country_extra:
                    items = api.filter_items_by_country(items, cur_country, media_type=media_type)
                if items and cur_network and not supports_network_extra:
                    items = api.filter_items_by_network(items, cur_network, media_type=media_type)
                if items and year and cat_id != "year" and not supports_year_filter:
                    items = [it for it in items if str(it.get("year") or it.get("releaseInfo") or "").strip().startswith(str(year))]
                c_id = str(catalog.get("catalog_id", "")).lower()
                c_name = str(catalog.get("catalog_name", "") or catalog.get("display_name", "")).lower()
                is_date_catalog = any(k in c_id or k in c_name for k in ("new", "latest", "recent", "last added", "year"))
                # Sorted before the content filter, which keeps the order and
                # hands cards over in batches as their age ratings come in.
                if items and catalog.get("_source") == "tmdb_catalog" and catalog.get("tmdb_sort") == "date":
                    items.sort(key=lambda it: str(it.get("release_date") or ""), reverse=True)
                elif items and is_date_catalog and cur_sort_val in ("Recent", "New", "Last Added"):
                    items.sort(key=lambda it: str(it.get("year") or it.get("releaseInfo") or "")[:4], reverse=True)
                if items and database.is_adult_content_hidden():
                    def show_batch(batch):
                        # Cards whose rating is confirmed appear now; the
                        # rest follow (apply_results skips those shown).
                        def apply_batch():
                            if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                                return False
                            if page_to_fetch == 1 and not self.content_flowbox.get_first_child():
                                self._populate_flowbox(self.content_flowbox, batch, self.content_seen_ids)
                                self._schedule_deferred_menu_build(1000)
                            else:
                                self._append_flowbox(self.content_flowbox, batch, self.content_seen_ids)
                            return False
                        if not _is_event_set(abort_ev):
                            GLib.idle_add(apply_batch)
                    items = api.prefilter_kids_safe_items(
                        items, media_type=media_type, on_batch=show_batch,
                        is_cancelled=lambda: (current_req_id != getattr(self, "content_request_id", 0)
                                              or _is_event_set(abort_ev)))
                if items:
                    items = [it for it in items if not api.is_hidden_unreleased(it)]
            except Exception as e:
                logger.error(f"Error fetching content: {e}")
                items = None

            def apply_results():
                # Race condition guard: ignore if user selected another tab or catalog
                if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                    return False

                self.is_fetching_content = False
                self._set_discover_spinner_active(False)

                if items is None:
                    err_count = getattr(self, "content_error_count", 0) + 1
                    self.content_error_count = err_count
                    if err_count >= 2:
                        self.has_more_content = False
                elif items:
                    self.content_error_count = 0
                    if page_to_fetch == 1 and not (hasattr(self, "content_flowbox") and self.content_flowbox.get_first_child()):
                        self._populate_flowbox(self.content_flowbox, items, self.content_seen_ids)
                        self._schedule_deferred_menu_build(1000)
                    else:
                        self._append_flowbox(self.content_flowbox, items, self.content_seen_ids)
                    self.content_page = page_to_fetch + 1
                else:
                    if raw_count > 0 and page_to_fetch < 6:
                        # Server returned items, but client query/genre filter yielded none on this page: advance page and continue
                        self.content_page = page_to_fetch + 1
                        self.is_fetching_content = False
                        self._fetch_content_page()
                    else:
                        self.content_error_count = 0
                        self.has_more_content = False
                        if hasattr(self, "content_flowbox"):
                            self._update_flowbox_empty_state(self.content_flowbox)

                def check_fill_results():
                    if current_req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                        return False
                    if getattr(self, "has_more_content", True) and hasattr(self, "content_scrolled") and self.content_scrolled:
                        self._on_content_scroll(self.content_scrolled.get_vadjustment())
                    return False
                GLib.timeout_add(150, check_fill_results)
                return False

            GLib.idle_add(apply_results)

        threading.Thread(target=fetch, daemon=True).start()


    def _open_catalog_grid(self, media_type, catalog, title):
        from .movie_widget import cancel_pending_image_downloads
        cancel_pending_image_downloads()

        preserved_genre = getattr(self, "current_genre", None)
        if not isinstance(preserved_genre, str):
            preserved_genre = None
        self._syncing_dropdowns = True
        self._syncing_discover_toolbar = True
        try:
            self.current_media_type = media_type
            # A Home row opened with See All is scoped to that row's media type.
            # Keeping the Home "all" value here makes year catalogs fetch both
            # movies and series even when the selected row is series-only.
            self._current_discover_type = (
                "all"
                if str(media_type).strip().lower() in ("all", "movie_series", "movies_series", "movie+series", "movies+series", "discover")
                else media_type
            )
            self.current_genre = preserved_genre

            from . import api, tmdb_helper
            if hasattr(self, "_catalog_list_cache") and media_type in self._catalog_list_cache:
                provider_catalogs = list(self._catalog_list_cache[media_type])
            else:
                provider_catalogs = api.get_available_catalogs(media_type)
                if not hasattr(self, "_catalog_list_cache"):
                    self._catalog_list_cache = {}
                self._catalog_list_cache[media_type] = provider_catalogs
            self.all_catalogs = provider_catalogs

            target_cat = catalog
            target_idx = 0
            found = False
            for idx, c in enumerate(self.all_catalogs):
                if c.get("catalog_id") == catalog.get("catalog_id") and c.get("manifest_url") == catalog.get("manifest_url"):
                    target_cat = c
                    if catalog.get("home_language"):
                        # See All on a Home row keeps the row's language.
                        target_cat = dict(c, home_language=catalog["home_language"])
                    target_idx = idx
                    found = True
                    break
            if not found and target_cat and str(target_cat.get("manifest_url") or "").startswith(("custom://", "nuvio://")):
                self.all_catalogs.append(target_cat)
                target_idx = len(self.all_catalogs) - 1
            self.current_catalog = target_cat

            # Sync dropdowns without triggering signal cascades
            if hasattr(self, "media_type_keys") and media_type in self.media_type_keys:
                self.media_type_dropdown.set_selected(self.media_type_keys.index(media_type))

            cat_names = [c["display_name"] for c in self.all_catalogs] or ["No Catalogs Found"]
            self.catalog_dropdown.set_model(Gtk.StringList.new(cat_names))
            if self.all_catalogs:
                self.catalog_dropdown.set_selected(target_idx)

            genres = self.current_catalog.get("genres", []) if self.current_catalog else []
            if genres:
                genre_names = ["All"] + genres
                self.genre_dropdown.set_model(Gtk.StringList.new(genre_names))
                g_idx = genre_names.index(preserved_genre) if preserved_genre in genre_names else 0
                self.genre_dropdown.set_selected(g_idx)
                self.genre_dropdown.set_visible(True)
            else:
                self.genre_dropdown.set_visible(False)
            c_id = str(self.current_catalog.get("catalog_id", "")).lower()
            cat_name = str(self.current_catalog.get("catalog_name", "") or self.current_catalog.get("display_name", "")).lower()
            if self.current_catalog.get("_source") == "tmdb_catalog":
                self.current_sort = "Recent" if self.current_catalog.get("tmdb_sort") == "date" else "Popular"
            elif any(k in c_id or k in cat_name for k in ("new", "latest", "recent", "last added")):
                self.current_sort = "Recent"
            elif c_id in ["top", "kitsu-anime-trending"] or "popular" in cat_name:
                self.current_sort = "Popular"
            elif c_id in ["imdbrating", "kitsu-anime-top"] or "featured" in cat_name or "top rated" in cat_name:
                self.current_sort = "Featured"
            elif c_id in ("year", "years", "acc85513", "tmdb.year"):
                if getattr(self, "current_year", None):
                    self.current_sort = "Year"
                else:
                    self.current_sort = "Recent"
            else:
                self.current_sort = "Popular"
        except Exception as e:
            logger.error(f"Error opening catalog grid: {e}")
        finally:
            self._syncing_dropdowns = False
            self._syncing_discover_toolbar = False

        self._sync_library_genre_dropdown_selection(self.current_genre)
        self._sync_library_sort_dropdown_selection(getattr(self, "current_sort", "Popular"))

        disp_title = str(title or (self.current_catalog.get("display_name") if self.current_catalog else "Catalog"))
        cur_y = getattr(self, "current_year", None)
        if self.current_genre and isinstance(self.current_genre, str) and self.current_genre not in disp_title:
            disp_title += f" — {self.current_genre}"
        if isinstance(cur_y, str) and cur_y.isdigit() and len(cur_y) == 4 and cur_y not in disp_title:
            disp_title += f" ({cur_y})"
        if hasattr(self, "discover_grid_title") and hasattr(self.discover_grid_title, "set_text"):
            self.discover_grid_title.set_text(i18n.display(disp_title))
        if hasattr(self, "discover_back_box"):
            self.discover_back_box.set_visible(True)
        if hasattr(self, "library_stack"):
            self.library_stack.set_visible_child_name("content")
        self._refresh_content()

    def _on_continue_watching_clicked(self, item_data):
        if not item_data: return
        playback_trace_step("continue watching clicked", str(item_data.get("title") or "")[:60], begin_source="continue watching clicked")
        # Each click supersedes any in-flight stale-stream refresh. Without this,
        # a slow refresh for a previously clicked card can start playing after
        # the user has already chosen something else.
        self._cw_play_request_id = getattr(self, "_cw_play_request_id", 0) + 1
        request_id = self._cw_play_request_id
        p_id = item_data.get("id") or item_data.get("imdb_id")
        season = item_data.get("season")
        episode = item_data.get("episode")
        title = item_data.get("title") or item_data.get("name") or _("Stream")
        position = float(item_data.get("position") or 0.0)

        from . import database
        from . import api
        lookup_ids = []
        for k in ("id", "imdb_id"):
            v = item_data.get(k)
            if v and str(v) not in lookup_ids:
                lookup_ids.append(str(v))
        for a in item_data.get("alias_ids") or []:
            if a and str(a) not in lookup_ids:
                lookup_ids.append(str(a))
        working_stream = database.get_working_stream(lookup_ids or p_id, season, episode) or item_data.get("selected_torrent")

        # Downloaded: play that copy, the version chosen for this title.
        from . import local_downloads
        local = local_downloads.download_stream(lookup_ids, season, episode)
        if local:
            item = dict(item_data, selected_torrent=local, stream_queue_index=0,
                        stream_queue=local_downloads.with_download_first(local, item_data.get("stream_queue")))
            self._finish_continue_watching_play(item, local, title, p_id, position)
            return

        # Fast targeted refresh if stream link is stale (e.g. app restarted after a day or two)
        if database.is_stream_stale(working_stream or item_data) and p_id:
            self.show_player_loading(_("Connecting to stream..."), title)
            target_prov = item_data.get("provider")
            if not target_prov and isinstance(working_stream, dict):
                anames = working_stream.get("addon_names", [])
                target_prov = anames[0] if anames else working_stream.get("addon_name")
            if not target_prov:
                target_prov = getattr(self, "preferred_direct_provider", None) or database.get_setting(f"preferred_direct_provider_{p_id}", None)

            def _refresh_and_play():
                cur_ws = working_stream
                cur_item = dict(item_data)
                try:
                    refreshed, fresh_queue = api.refresh_stream(
                        p_id,
                        media_type=cur_item.get("type", "movie"),
                        season=season,
                        episode=episode,
                        old_stream=cur_ws,
                        provider=target_prov
                    )
                    # The fresh copy of a stream the user picked stays first.
                    fresh_candidates = order_resume_queue(
                        _fresh_stream_candidates(refreshed, fresh_queue, cur_ws), remembered=cur_ws)
                    if fresh_candidates:
                        prev_ws = cur_ws
                        cur_ws = fresh_candidates[0]
                        keep_pick = is_user_picked_stream(prev_ws)
                        if keep_pick and _streams_match(cur_ws, prev_ws):
                            # A copy: the refresh cache holds the original.
                            cur_ws = dict(cur_ws, user_picked=True)
                            fresh_candidates[0] = cur_ws
                            keep_pick = False
                        # Another stream may play now, but it does not
                        # replace the user's pick as the one to continue.
                        if not keep_pick:
                            database.save_working_stream(p_id, season, episode, cur_ws)
                        cur_item["selected_torrent"] = cur_ws
                        cur_item["stream_url"] = cur_ws.get("url") or cur_ws.get("magnet")
                        if cur_ws.get("magnet"):
                            cur_item["magnet"] = cur_ws["magnet"]
                        else:
                            cur_item.pop("magnet", None)
                        cur_item["last_refreshed"] = time.time()
                        cur_item["stream_queue"] = _merge_fresh_stream_queue(
                            fresh_candidates, cur_item.get("stream_queue") or (), exclude_streams=[working_stream]
                        )
                        cur_item["stream_queue_index"] = 0
                        database.save_continue_watching(cur_item)
                except Exception as e:
                    logger.error(f"Error refreshing stale stream on continue click: {e}")

                def _finish_on_main():
                    if request_id != getattr(self, "_cw_play_request_id", 0):
                        return
                    self._finish_continue_watching_play(cur_item, cur_ws, title, p_id, position)

                GLib.idle_add(_finish_on_main)

            threading.Thread(target=_refresh_and_play, daemon=True).start()
            return

        if request_id != getattr(self, "_cw_play_request_id", 0):
            return
        self._finish_continue_watching_play(item_data, working_stream, title, p_id, position)

    def _finish_continue_watching_play(self, item_data, working_stream, title, p_id, position):
        if not item_data: return
        season = item_data.get("season")
        episode = item_data.get("episode")
        stream_url = item_data.get("stream_url")
        magnet = item_data.get("magnet")
        stream_queue = item_data.get("stream_queue")

        if not magnet and not stream_url and item_data.get("hash"):
            from . import api
            t_name = item_data.get("stream_title") or title
            magnet = api.build_magnet(item_data.get("hash"), t_name)

        # A resume is not a quality choice: the stream played last time (maybe
        # a 720p failover) must not overwrite the user's preferred quality.
        # A download stays first: it is the version chosen for this title.
        if working_stream and isinstance(working_stream, dict) and not working_stream.get("from_download"):
            ws_key = working_stream.get("url") or working_stream.get("magnet")
            saved = [s for s in (stream_queue or []) if isinstance(s, dict) and s != working_stream
                     and (s.get("url") or s.get("magnet")) != ws_key]
            # A stream the user picked by hand resumes first. Otherwise stream
            # type, language, Provider Priority and resolution from Preferences come
            # first; the stream played before wins only among equals.
            stream_queue = order_resume_queue([working_stream] + saved, remembered=working_stream)
            item_data["stream_queue"] = stream_queue
            item_data["stream_queue_index"] = 0
            first = stream_queue[0]
            item_data["selected_torrent"] = first
            if first is not working_stream:
                logger.info("[RESUME] Saved stream is not the preferred type/resolution; "
                            f"starting with {first.get('stream_title') or first.get('title') or ''!r}")
                working_stream = first
            anames = working_stream.get("addon_names", [])
            prov = anames[0] if anames else working_stream.get("addon_name")
            if prov:
                if working_stream.get("is_http"):
                    self.preferred_direct_provider = prov
                    if p_id:
                        database.set_setting(f"preferred_direct_provider_{p_id}", prov)
                    database.set_setting("last_direct_provider", prov)
                self.preferred_provider = prov
                if p_id:
                    database.set_setting(f"preferred_provider_{p_id}", prov)
                database.set_setting("last_provider", prov)
                page = self.details_box.get_first_child() if hasattr(self, 'details_box') else None
                if page:
                    if working_stream.get("is_http"):
                        page.preferred_direct_provider = prov
                    page.preferred_provider = prov

            if working_stream.get("url"):
                stream_url = working_stream["url"]
                item_data["stream_url"] = stream_url
            if working_stream.get("magnet"):
                magnet = working_stream["magnet"]
                item_data["magnet"] = magnet

        from .live_items import is_live_entry
        if is_live_entry(item_data.get("type"), p_id, season, episode):
            item_data["is_live"] = True
            position = 0.0  # it plays what is on now
            if not stream_queue and str(stream_url or "").startswith(("http://", "https://")) and not is_player_page_url(str(stream_url)):
                # As a stream of a list, so that the player can record it.
                stream_queue = [{"url": stream_url, "is_http": True, "title": title,
                                 "stream_title": item_data.get("stream_title") or title}]
        self._current_playing_item = dict(item_data)
        if season is not None:
            self.selected_season = season
        if episode is not None:
            self.selected_episode = episode

        if p_id and item_data.get("type", "movie") in ["series", "anime", "tv"]:
            cached = database.get_cached_metadata(p_id, item_data.get("type", "series"))
            if not cached or not cached.get("videos"):
                def _warm_meta():
                    try:
                        api.fetch_movie_details(p_id, media_type=item_data.get("type", "series"), title=title)
                    except Exception:
                        pass
                threading.Thread(target=_warm_meta, daemon=True, name="MetadataWarmer").start()

        self._pending_seek_position = position if position > resume_min_position_seconds() else None
        
        curr_page = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else "library"
        prev_page = curr_page or "library"
        if prev_page != "player":
            self.previous_page_before_player = prev_page
            self._push_current_nav_state()
        
        if stream_queue and len(stream_queue) > 0:
            q_idx = int(item_data.get("stream_queue_index") or 0)
            self.play_stream_with_failover(
                stream_queue,
                initial_index=q_idx,
                title=title,
                previous_page=prev_page,
                season=item_data.get("season"),
                episode=item_data.get("episode"),
                imdb_id=p_id,
                media_type=item_data.get("type", "movie")
            )
        elif magnet or (stream_url and str(stream_url).startswith(("http://", "https://", "magnet:"))):
            target = stream_url or magnet
            if target and is_player_page_url(str(target)):
                self._return_from_empty_player()
                self._show_toast(_("Web page streams cannot be played."))
                return
            if str(target).startswith("magnet:"):
                fake_stream = {
                    "magnet": target,
                    "title": title,
                    "file_index": item_data.get("file_index"),
                    "sources": item_data.get("sources")
                }
                self.play_stream_with_failover(
                    [fake_stream],
                    initial_index=0,
                    title=title,
                    previous_page=prev_page,
                    season=item_data.get("season"),
                    episode=item_data.get("episode"),
                    imdb_id=p_id,
                    media_type=item_data.get("type", "movie")
                )
                return
            self.previous_page_before_player = prev_page
            headers = {}
            from . import api
            if working_stream and isinstance(working_stream, dict):
                headers = api.extract_stream_headers(working_stream, url=target)
            elif item_data.get("selected_torrent") and isinstance(item_data.get("selected_torrent"), dict):
                headers = api.extract_stream_headers(item_data["selected_torrent"], url=target)
            else:
                headers = api.extract_stream_headers({}, url=target)
            self._play_stream(
                target,
                title,
                headers=headers,
                start_time=self._pending_seek_position,
                item_id=p_id,
                media_type=item_data.get("type", "movie"),
                season=season,
                episode=episode,
            )
        else:
            # No saved link to resume: open the page and play the remembered
            # stream once the list has it (Continue, not Play Best Stream).
            self._on_movie_clicked(item_data, auto_play=True, resume=True)

    def _on_remove_continue_watching(self, item_data, widget):
        from . import database
        if item_data:
            database.remove_continue_watching(item_data, blacklist=True, user_action=True)
        parent = widget.get_parent()
        if parent and isinstance(parent, Gtk.FlowBoxChild):
            flowbox = parent.get_parent()
            if flowbox:
                flowbox.remove(parent)
        elif parent:
            parent.remove(widget)
            if not parent.get_first_child():
                grandparent = parent.get_parent()
                if grandparent and isinstance(grandparent, Gtk.ScrolledWindow):
                    box = grandparent.get_parent()
                    prev = grandparent.get_prev_sibling()
                    if box and prev and isinstance(prev, Gtk.Box):
                        box.remove(prev)
                    if box:
                        box.remove(grandparent)

    def _on_content_scroll(self, adj):
        if getattr(self, "is_fetching_content", False) or not getattr(self, "has_more_content", True):
            return
        if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "content":
            return
        val = adj.get_value()
        page_size = adj.get_page_size()
        upper = adj.get_upper()
        if page_size <= 0:
            return
        # Viewport unfilled (no scrollbar: upper <= page_size + 50) OR user scrolled near bottom
        is_near_bottom = (val + page_size >= upper - 500) and (val > 50)
        is_unfilled = upper <= page_size + 50
        if is_near_bottom:
            if getattr(self, "current_catalog", None):
                self._fetch_content_page()
        elif is_unfilled:
            try:
                auto_fills = int(getattr(self, "_content_auto_fill_count", 0))
            except (ValueError, TypeError):
                auto_fills = 0
            # A wide, tall window can show more than four catalog pages before
            # the grid gains a scrollbar. Keep filling while the viewport is
            # short of content, with a generous safety cap for providers that
            # repeat page one or return unusually large pages.
            if auto_fills < 12:
                self._content_auto_fill_count = auto_fills + 1
                if getattr(self, "current_catalog", None):
                    self._fetch_content_page()

    def _populate_flowbox(self, flowbox, items, seen_ids=None, on_remove_clicked=None):
        if hasattr(flowbox, "remove_all"):
            flowbox.remove_all()
        else:
            while flowbox.get_first_child() is not None:
                flowbox.remove(flowbox.get_first_child())
        flowbox._next_load_index = 0
        if seen_ids is not None:
            seen_ids.clear()
        flowbox._film_cards = {}
        self._append_flowbox(flowbox, items, seen_ids, on_remove_clicked=on_remove_clicked)

    def _append_flowbox(self, flowbox, items, seen_ids=None, on_remove_clicked=None, hide_watched=None):
        if not items:
            return
        from .window_discover_filters import restore_flowbox_grid_layout
        restore_flowbox_grid_layout(flowbox)
        from . import database, api
        from .movie_widget import MovieWidget

        # Local SQLite cache pass only: it is fast enough for the GTK thread.
        # Hydrate before filtering so cached mature certifications are checked.
        database.hydrate_items_from_metadata(items)

        # Library pages (they pass a remove handler) list watched titles on purpose.
        if hide_watched is None:
            hide_watched = on_remove_clicked is None
        valid_items = []
        for item in items:
            if database.is_adult_content_hidden() and (api.is_adult_item(item) or api.is_content_filtered(item)):
                continue
            if api.is_hidden_unreleased(item):
                continue
            if hide_watched and database.is_hidden_watched(item):
                continue
            item_id = item.get("id") or item.get("imdb_id")
            if seen_ids is not None and item_id:
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
            valid_items.append(item)

        if on_remove_clicked is None:
            # A later page can hold another post of a film already shown.
            from .same_film_posts import merge_posts
            if not hasattr(flowbox, "_film_cards"):
                flowbox._film_cards = {}
            valid_items = merge_posts(valid_items, flowbox._film_cards)

        if not valid_items:
            return

        # Anything still missing is hydrated per card by MovieWidget's polite
        # background queue (api.queue_metadata_hydration), which pushes results
        # back through GLib.idle_add. Never run api.hydrate_missing_catalog_items
        # here -- it blocks on network I/O while the first slice is being built.

        SLICE_SIZE = 12
        slices = [valid_items[i:i + SLICE_SIZE] for i in range(0, len(valid_items), SLICE_SIZE)]
        req_id = getattr(self, "content_request_id", 0)
        abort_ev = getattr(self, "_content_abort_event", None)
        content_type = (
            getattr(self, "current_media_type", None)
            if flowbox is getattr(self, "content_flowbox", None)
            else None
        )
        if content_type in ("all", "discover", "movie_series", None):
            content_type = None

        def _carry_on(slice_idx):
            nonlocal req_id, abort_ev
            req_id = getattr(self, "content_request_id", 0)
            abort_ev = getattr(self, "_content_abort_event", None)
            _deliver_next_slice(slice_idx)

        def _deliver_next_slice(slice_idx):
            if req_id != getattr(self, "content_request_id", 0) or _is_event_set(abort_ev):
                if flowbox is getattr(self, "content_flowbox", None) and slice_idx < len(slices):
                    self._hold_grid_cards("content", req_id, lambda: _carry_on(slice_idx))
                return False
            if slice_idx < len(slices):
                chunk = slices[slice_idx]
                for it in chunk:
                    if content_type and isinstance(it, dict) and not it.get("type"):
                        it["type"] = content_type
                    w = MovieWidget(it, self._on_movie_clicked, on_remove_clicked=on_remove_clicked)
                    w._hide_when_watched = hide_watched
                    w._load_index = getattr(flowbox, "_next_load_index", 0)
                    flowbox._next_load_index = w._load_index + 1
                    flowbox.append(w)
                if slice_idx + 1 < len(slices):
                    GLib.idle_add(_deliver_next_slice, slice_idx + 1)
            return False

        # Deliver first slice synchronously so the viewport fills instantly without delay
        _deliver_next_slice(0)

    def _on_movie_clicked(self, movie_data, push_history=True, auto_play=False, resume=False, return_to_list=False):
        """Open a title's details page. ``return_to_list`` (a live TV/music
        card's play button): leaving the player skips that page and goes
        back to the list the card was in."""
        if isinstance(movie_data, dict) and movie_data.get("type") == "person" and movie_data.get("person_id"):
            # A person card from search opens their page, not a title's.
            self.open_person_details(
                movie_data["person_id"], movie_data.get("name") or movie_data.get("title") or "",
                photo_url=movie_data.get("poster") or None, push_history=push_history)
            return
        if push_history:
            self._push_current_nav_state()

        item_id = movie_data.get("id") or movie_data.get("imdb_id")
        from . import api
        api.set_as_posted(item_id, bool(movie_data.get("as_posted")))
        title = movie_data.get("title") or movie_data.get("name")
        print(f"[CARD CLICK Step 1] Clicked movie card: '{title}' (id: {item_id})")
        from . import database
        self._cancel_all_background_fetching()
        print(f"[CARD CLICK Step 2] Canceled all background fetching and image downloads for clean navigation.")
        # add_history rewrites data.json with fsync; keep that disk work off the
        # GTK thread so the details page opens instantly.
        threading.Thread(
            target=database.add_history,
            args=(dict(movie_data),),
            daemon=True,
            name="AddHistoryWorker",
        ).start()
        
        while child := self.details_box.get_first_child():
            if hasattr(child, "destroy_page"):
                child.destroy_page()
            elif hasattr(child, "_destroyed"):
                child._destroyed = True
            if hasattr(child, "_live_check_abort_event"):
                child._live_check_abort_event.set()
            self.details_box.remove(child)
            
        def on_back():
            print(f"[CARD CLICK Nav] Back button clicked. Returning to previous view.")
            if hasattr(page, "destroy_page"):
                page.destroy_page()
            self._go_back()
            
        print(f"[CARD CLICK Step 3] Creating MovieDetailsPage widget...")
        page = MovieDetailsPage(movie_data, on_back, window=self)
        if auto_play:
            page._auto_play_on_streams_loaded = True
            page._auto_play_next = True
            if resume:
                page._play_mode = "remembered"
            page._return_past_details = bool(return_to_list)
            # Playing straight away: its streams do not wait for artwork.
            page._open_stream_gate("auto-play")
        self.details_box.append(page)
        self.main_stack.set_visible_child_name("details")
        print(f"[CARD CLICK Step 4] Switched main stack to details view.")

    def _reload_details_page_for_content_filter(self):
        """Rebuild the open details page after a content-filter preference changes.

        A page blocked by the 18+/Kids filter stays locked down (title,
        backdrop, trailer and streams hidden), so re-running its fetches is not
        enough; build a fresh page for the same title instead. The main stack
        is left alone so a details page hidden behind another view does not
        jump to the front. Kids mode and the 18+ switch toggle each other, so
        the rebuild is deferred to idle and coalesced into one.
        """
        if getattr(self, "_details_filter_reload_pending", False):
            return
        self._details_filter_reload_pending = True

        def _run():
            self._details_filter_reload_pending = False
            self._rebuild_details_page_for_content_filter()
            return False

        GLib.idle_add(_run)

    def _rebuild_details_page_for_content_filter(self):
        details_box = getattr(self, "details_box", None)
        if details_box is None:
            return
        old_page = details_box.get_first_child()
        if not isinstance(old_page, MovieDetailsPage):
            return
        movie_data = dict(old_page.movie_stub or {})
        if not movie_data:
            return
        if old_page._is_title_filtered():
            # Its rating is known: close it rather than load it again.
            old_page._close_quietly = True  # the switch said what changed
            old_page._lockdown_filtered_content()
            return
        self._replace_details_page(old_page, movie_data)

    def _reopen_details_as(self, old_page, route_id):
        """Load the plugin card ``route_id`` anew: the user picked its title.
        Only what the site says of the card is kept."""
        if self.details_box.get_first_child() is not old_page:
            return
        stub = old_page.movie_stub or {}
        name = stub.get("catalog_title") or stub.get("title") or stub.get("name") or ""
        card = {k: stub[k] for k in ("type", "catalog_plugin_id", "catalog_id", "addon_name", "other_posts",
                                     "medium_cover_image", "poster") if stub.get(k)}
        self._replace_details_page(old_page, dict(card, id=route_id, title=name, name=name, catalog_title=name))

    @staticmethod
    def _first_open_card(page):
        """The card of ``page``'s title as a list shows it. The page's own can
        come from Continue Watching, with a position, streams and track
        choices, or hold ids found since."""
        from . import api
        stub, details = page.movie_stub or {}, getattr(page, "movie_details", None) or {}
        keep = ("type", "year", "catalog_plugin_id", "catalog_id", "catalog_name", "addon_name", "manifest_url",
                "other_posts", "as_posted", "medium_cover_image", "poster")
        card = {k: stub[k] for k in keep if stub.get(k)}
        card.setdefault("type", page.media_type)
        name = stub.get("catalog_title") or stub.get("title") or stub.get("name") or details.get("title") or ""
        route = page._match_route(details) or next(
            (str(i) for i in stub.get("alias_ids") or [] if api.is_custom_plugin_route_id(i)), None)
        if route:
            # Which film a plugin's card is gets found out again.
            return dict(card, id=route, title=name, name=name, catalog_title=name)
        card.update({k: stub[k] for k in ("id", "imdb_id") if stub.get(k)})
        card.setdefault("id", card.get("imdb_id") or details.get("id"))
        return dict(card, title=name, name=name)

    def _reset_title(self, page):
        """Forget all that is saved of ``page``'s title, then open it anew."""
        if self.details_box.get_first_child() is not page or getattr(page, "_resetting", False):
            return
        from . import api, cloudstream
        page._resetting = True
        page.set_sensitive(False)
        details, stub = getattr(page, "movie_details", None) or {}, page.movie_stub or {}
        card = self._first_open_card(page)
        ids = [*page._playback_ids(), card["id"], details.get("custom_plugin_route_id")]
        titles = [d.get(k) for d in (stub, details) for k in ("title", "name", "catalog_title") if d.get(k)]
        year = str(details.get("year") or stub.get("year") or "")[:4]
        # Its searches stop first: a late answer would be saved again.
        page.destroy_page()
        self._start_from_beginning = None
        if not getattr(self, "_current_playing_item", None):
            self.stream_queue, self.stream_queue_index, self.stream_queue_item_id = [], 0, None

        def reopen(done):
            if (self.details_box.get_first_child() is page
                    and self.main_stack.get_visible_child_name() == "details"):
                self._on_movie_clicked(card, push_history=False)
                self._show_toast(_("Title reset") if done else _("Could not reset this title"), timeout=3)
            return False

        def work():
            done = False
            try:
                database.reset_title(ids, titles, year)
                api.reset_addon_session_status()
                api.clear_provider_cooldown()
                api.clear_stream_url_cache()
                with api._REFRESH_RESULT_CACHE_LOCK:
                    api._REFRESH_RESULT_CACHE.clear()
                cloudstream.forget_answers()
                done = True
            except Exception as e:
                print(f"[RESET] failed: {e!r}")
            GLib.idle_add(reopen, done)

        threading.Thread(target=work, daemon=True, name="ResetTitle").start()

    def _replace_details_page(self, old_page, movie_data):
        details_box = self.details_box
        if hasattr(old_page, "destroy_page"):
            old_page.destroy_page()
        elif hasattr(old_page, "_destroyed"):
            old_page._destroyed = True
        if hasattr(old_page, "_live_check_abort_event"):
            old_page._live_check_abort_event.set()
        details_box.remove(old_page)

        def on_back():
            if hasattr(page, "destroy_page"):
                page.destroy_page()
            self._go_back()

        page = MovieDetailsPage(movie_data, on_back, window=self)
        details_box.append(page)

    def _close_filtered_details_page(self, page):
        """Go back from ``page``, a title the filters hide, if it is showing.
        Says nothing of the filter or where it is set: children read it too."""
        if (getattr(page, "_destroyed", False) or self.details_box.get_first_child() is not page
                or self.main_stack.get_visible_child_name() != "details"):
            return False
        page.close_streams_panel_if_open()  # else Back would only close that
        self._go_back()
        if not getattr(page, "_close_quietly", False):
            self._show_toast(_("This title is not available"), timeout=3)
        return False

    def open_person_details(self, person_id, person_name="", photo_url=None, push_history=True):
        if push_history:
            self._push_current_nav_state()

        if not hasattr(self, "person_box") or not self.person_box:
            self.person_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
            if hasattr(self, "main_stack") and self.main_stack:
                self.main_stack.add_named(self.person_box, "person")

        self._cancel_all_background_fetching()

        while child := self.person_box.get_first_child():
            if hasattr(child, "destroy_page"):
                child.destroy_page()
            elif hasattr(child, "_destroyed"):
                child._destroyed = True
            self.person_box.remove(child)

        def on_back():
            if hasattr(page, "destroy_page"):
                page.destroy_page()
            self._go_back()

        from .person_page import PersonPage
        page = PersonPage(self, person_id, person_name=person_name, photo_url=photo_url, on_back=on_back)
        self.person_box.append(page)
        self.main_stack.set_visible_child_name("person")
