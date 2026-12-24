# window_unique.py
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

"""The Unique view: deduplicated results combined across catalogs, loaded in slices as the user scrolls."""

import gi
from gettext import gettext as _
from .utils import debug_log
import threading
from . import database
from . import api
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
from .window_common import (
    _is_plugin_catalog_url,
    _selected_plugin_search_catalogs,
    _extract_active_discover_query,
    _filter_items_from_available_addons,
)
from . import grid_shapes
from . import window_discover
from . import window_discover_filters
from . import window_discover_dropdowns


class UniqueViewMixin:
    """The Unique view: deduplicated results combined across catalogs, loaded in slices as the user scrolls."""

    def _is_unique_mode_active(self):
        for btn_name in ("unique_check", "library_unique_check"):
            btn = getattr(self, btn_name, None)
            if btn is not None and hasattr(btn, "get_active") and btn.get_active() is True:
                return True
        return False

    def _set_unique_checks_silently(self, active):
        """Tick or untick the Unique checkboxes and the toggle-unique action
        without running the toggle handler (no refresh, saved preference kept)."""
        self._syncing_unique_check = True
        try:
            for btn_name in ("unique_check", "library_unique_check"):
                btn = getattr(self, btn_name, None)
                if btn is not None and hasattr(btn, "set_active"):
                    btn.set_active(bool(active))
            act = self.lookup_action("toggle-unique") if hasattr(self, "lookup_action") else None
            if act:
                act.set_state(GLib.Variant.new_boolean(bool(active)))
        finally:
            self._syncing_unique_check = False

    def _is_home_search_active(self):
        return bool(_extract_active_discover_query(self)) and window_discover.DiscoverFeedMixin._is_home_category(self)

    def _unique_dedupe_enabled(self):
        """Whether the Unique grid drops duplicates across sources: always
        for a search, whatever the Unique toggle says; else the toggle decides."""
        return bool(_extract_active_discover_query(self)) or self._is_unique_mode_active()

    def _cancel_unique_background(self):
        """Cancel only unique-view background fetching (threads + pools), without touching discover/content/search."""
        self.unique_request_id = getattr(self, "unique_request_id", 0) + 1
        self.is_fetching_unique = False
        if hasattr(self, "_unique_abort_event") and self._unique_abort_event:
            self._unique_abort_event.set()
        self._unique_abort_event = threading.Event()
        if hasattr(self, "_unique_active_pool") and self._unique_active_pool:
            try:
                self._unique_active_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._unique_active_pool = None
        try:
            from .movie_widget import cancel_pending_image_downloads
            cancel_pending_image_downloads()
        except Exception:
            pass

    def _cancel_discover_background(self):
        """Cancel only discover multi-row view background fetching."""
        self.discover_request_id = getattr(self, "discover_request_id", 0) + 1
        self._discover_is_loading_rows = False
        if hasattr(self, "_discover_abort_event") and self._discover_abort_event:
            self._discover_abort_event.set()
        self._discover_abort_event = threading.Event()
        if hasattr(self, "_discover_active_pool") and self._discover_active_pool:
            try:
                self._discover_active_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._discover_active_pool = None
        self._active_discover_view_key = None

    def _on_unique_toggled(self, button):
        if getattr(self, "_syncing_unique_check", False) is True:
            return
        is_active = button.get_active()
        cat_btn = self.category_btn_stack.get_visible_child_name() if hasattr(self, "category_btn_stack") else ""

        # Sync checkbox state across all unique check buttons
        self._syncing_unique_check = True
        try:
            if hasattr(self, "lookup_action"):
                act = self.lookup_action("toggle-unique")
                if act and hasattr(act, "get_state") and act.get_state():
                    state = act.get_state()
                    if hasattr(state, "get_boolean") and state.get_boolean() != is_active:
                        act.set_state(GLib.Variant.new_boolean(is_active))
            if hasattr(self, "library_unique_check") and self.library_unique_check and self.library_unique_check != button:
                if hasattr(self.library_unique_check, "get_active") and self.library_unique_check.get_active() != is_active:
                    self.library_unique_check.set_active(is_active)
            if hasattr(self, "unique_check") and self.unique_check and self.unique_check != button:
                if hasattr(self.unique_check, "get_active") and self.unique_check.get_active() != is_active:
                    self.unique_check.set_active(is_active)
        finally:
            self._syncing_unique_check = False

        debug_log(f"_on_unique_toggled: active={is_active}")
        self._set_discover_spinner_active(True)
        active_q = _extract_active_discover_query(self)
        if active_q:
            # An active search query is in progress. Staying on the search view
            # is essential regardless of whether Unique is enabled or disabled:
            # the toggle decides the view shown once the search ends.
            self._cancel_unique_background()
            self._cancel_discover_background()
            if hasattr(self, "discover_back_box"):
                self.discover_back_box.set_visible(False)
            if hasattr(self, "library_stack"):
                self.library_stack.set_visible_child_name("unique")
            self._refresh_unique_combined_view()
            return
        if is_active:
            # Cancel both unique and discover background work so unique has full resources
            self._cancel_unique_background()
            self._cancel_discover_background()
            if hasattr(self, "discover_back_box"):
                self.discover_back_box.set_visible(False)
            if hasattr(self, "library_stack"):
                prev_page = self.library_stack.get_visible_child_name()
                self._unique_was_content_page = (prev_page == "content")
                self.library_stack.set_visible_child_name("unique")
            self._refresh_unique_combined_view()
        else:
            self._cancel_unique_background()
            if cat_btn in ("movies", "series", "anime", "home", "discover"):
                self._unique_was_content_page = False
                self.current_catalog = None
                if hasattr(self, "discover_back_box"):
                    self.discover_back_box.set_visible(False)
                if hasattr(self, "library_stack"):
                    self.library_stack.set_visible_child_name("discover")
                filter_type = getattr(self, "_current_discover_type", "all")
                if cat_btn == "movies":
                    filter_type = "movie"
                elif cat_btn == "series":
                    filter_type = "series"
                elif cat_btn == "anime":
                    filter_type = "anime"
                filter_addon = getattr(self, "_current_discover_addon", None)
                self._refresh_discover_page(filter_media_type=filter_type, filter_addon_url=filter_addon, force_refresh=True)
            else:
                cur_cat = getattr(self, "current_catalog", None)
                if isinstance(cur_cat, dict) and getattr(self, "_unique_was_content_page", False) is True:
                    self._unique_was_content_page = False
                    if hasattr(self, "discover_back_box"):
                        self.discover_back_box.set_visible(True)
                    if hasattr(self, "library_stack"):
                        self.library_stack.set_visible_child_name("content")
                    self._refresh_content()
                else:
                    self._unique_was_content_page = False
                    if hasattr(self, "discover_back_box"):
                        self.discover_back_box.set_visible(False)
                    if hasattr(self, "library_stack"):
                        self.library_stack.set_visible_child_name("discover")
                    filter_type = getattr(self, "_current_discover_type", "all")
                    filter_addon = getattr(self, "_current_discover_addon", None)
                    self._refresh_discover_page(filter_media_type=filter_type, filter_addon_url=filter_addon, force_refresh=True)

    def _on_unique_scroll(self, adj):
        if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "unique":
            return
        if not hasattr(adj, "get_value"):
            return
        if getattr(self, "is_fetching_unique", False):
            return
        val = adj.get_value()
        page_size = adj.get_page_size()
        upper = adj.get_upper()
        if page_size > 0 and (val + page_size >= upper - 800 or upper <= page_size):
            if not getattr(self, "has_more_unique", True):
                exhausted = getattr(self, "unique_exhausted_catalogs", None)
                retryable_catalogs = getattr(self, "unique_retryable_catalogs", None)
                if not isinstance(exhausted, set) or not isinstance(retryable_catalogs, set):
                    return
                lock = getattr(self, "_unique_lock", None)
                if lock is not None:
                    with lock:
                        retryable = exhausted & retryable_catalogs
                        if not retryable:
                            return
                        exhausted.difference_update(retryable)
                        retryable_catalogs.difference_update(retryable)
                        streaks = getattr(self, "unique_empty_streak", None)
                        if isinstance(streaks, dict):
                            for key in retryable:
                                streaks[key] = 0
                else:
                    retryable = exhausted & retryable_catalogs
                    if not retryable:
                        return
                    exhausted.difference_update(retryable)
                    retryable_catalogs.difference_update(retryable)
                    streaks = getattr(self, "unique_empty_streak", None)
                    if isinstance(streaks, dict):
                        for key in retryable:
                            streaks[key] = 0
                self.has_more_unique = True
            self._load_next_unique_batch()

    def _is_unique_item(self, item):
        if not isinstance(item, dict):
            return False

        from . import database, api
        if database.is_adult_content_hidden() and api.is_adult_item(item):
            return False

        filter_type = getattr(self, "_current_unique_media_type", None)
        if isinstance(filter_type, str) and filter_type and filter_type != "all":
            from . import api
            if not api.is_item_type_compatible(item, filter_type):
                return False

        filter_lang = getattr(self, "current_language", None)
        if isinstance(filter_lang, str) and filter_lang and filter_lang not in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            from . import api
            if not api.filter_items_by_genre([item], filter_lang):
                return False

        filter_country = getattr(self, "current_country", None)
        if isinstance(filter_country, str) and filter_country and filter_country not in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            from . import api
            if not api.filter_items_by_country([item], filter_country, media_type=filter_type):
                return False

        canon_id = None
        for key in ("imdb_id", "id"):
            val = item.get(key)
            if val and str(val).startswith("tt"):
                canon_id = str(val).split(":")[0]
                break
        if not canon_id:
            val = item.get("id") or item.get("imdb_id")
            if val:
                canon_id = str(val).split(":")[0] if str(val).startswith("tt") else str(val)

        is_unique_active = getattr(self, "_current_unique_mode_enabled", None)
        if not isinstance(is_unique_active, bool) and hasattr(self, "_is_unique_mode_active"):
            try:
                res = self._is_unique_mode_active()
                if isinstance(res, bool):
                    is_unique_active = res
                elif hasattr(res, "__bool__"):
                    is_unique_active = bool(res)
            except Exception:
                pass
        if not isinstance(is_unique_active, bool):
            is_unique_active = True

        if is_unique_active:
            if canon_id and canon_id in self.unique_seen_ids:
                return False

            title = (item.get("title") or item.get("name") or "").strip().lower()
            year = str(item.get("year") or "").strip()[:4]
            title_key = (title, year) if (title and year) else ((title,) if title else None)
            if title_key and title_key in self.unique_seen_keys:
                return False

            if canon_id:
                self.unique_seen_ids.add(canon_id)
            if title_key:
                self.unique_seen_keys.add(title_key)
            return True
        else:
            # Unique is disabled: do not deduplicate across different addons/manifests!
            # Only deduplicate exact duplicate entries within the same manifest/catalog feed.
            item_addon = str(item.get("manifest_url") or item.get("addon_name") or "")
            unique_per_addon_id = f"{item_addon}:{canon_id}" if canon_id else None
            if unique_per_addon_id and unique_per_addon_id in self.unique_seen_ids:
                return False
            title = (item.get("title") or item.get("name") or "").strip().lower()
            year = str(item.get("year") or "").strip()[:4]
            title_key = (item_addon, title, year) if (title and year) else ((item_addon, title) if title else None)
            if title_key and title_key in self.unique_seen_keys:
                return False

            if unique_per_addon_id:
                self.unique_seen_ids.add(unique_per_addon_id)
            if title_key:
                self.unique_seen_keys.add(title_key)
            return True

    def _refresh_unique_combined_view(self):
        from .movie_widget import cancel_pending_image_downloads
        cancel_pending_image_downloads()

        self._forget_interrupted_grid("unique")
        self.unique_request_id = getattr(self, "unique_request_id", 0) + 1
        self.is_fetching_unique = False
        if hasattr(self, "_unique_abort_event") and self._unique_abort_event:
            self._unique_abort_event.set()
        self._unique_abort_event = threading.Event()
        if hasattr(self, "_unique_active_pool") and self._unique_active_pool:
            try:
                self._unique_active_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._unique_active_pool = None

        self._unique_auto_fill_count = 0
        self._unique_hidden_ids = set()
        home_search = self._is_home_search_active()
        self._current_unique_mode_enabled = self._unique_dedupe_enabled()
        with self._unique_lock:
            self.has_more_unique = True
            self.unique_seen_ids.clear()
            self.unique_seen_keys.clear()
            self.unique_page_per_catalog.clear()
            self.unique_exhausted_catalogs.clear()
            if hasattr(self, "unique_retryable_catalogs"):
                self.unique_retryable_catalogs.clear()
            self.unique_productive_catalogs = []
            self.unique_empty_streak = {}
            self.unique_catalog_idx = 0

        # Clear flowbox on GTK main thread instantly
        if hasattr(self, "unique_flowbox"):
            if hasattr(self.unique_flowbox, "remove_all"):
                self.unique_flowbox.remove_all()
            else:
                while self.unique_flowbox.get_first_child() is not None:
                    self.unique_flowbox.remove(self.unique_flowbox.get_first_child())

        # Ensure library_stack displays unique and back button is hidden
        if hasattr(self, "library_stack") and self.library_stack.get_visible_child_name() != "unique":
            self.library_stack.set_visible_child_name("unique")
        if hasattr(self, "discover_back_box") and hasattr(self.discover_back_box, "set_visible"):
            self.discover_back_box.set_visible(False)

        # Determine media type and filter variables
        filter_type = getattr(self, "_current_discover_type", "all")
        if filter_type == "all" and hasattr(self, "category_btn_stack"):
            cat_btn = self.category_btn_stack.get_visible_child_name()
            if cat_btn == "movies":
                filter_type = "movie"
            elif cat_btn == "series":
                filter_type = "series"
            elif cat_btn == "anime":
                filter_type = "anime"
        self._current_unique_media_type = filter_type

        filter_addon = getattr(self, "_current_discover_addon", None)
        from . import api, database
        catalogs = list(self._get_discover_catalog_list(filter_media_type=filter_type, filter_addon_url=filter_addon))
        # The provider may be temporarily marked offline while its cached
        # catalog and Unique pages are still usable.

        # Unique may still have provider catalogs whose first pages contain
        # no items for the selected genre. Put the indexed DB results first so
        # the filter can populate immediately while provider rows continue.
        section_scope = getattr(self, "_unique_section_scope", None)
        if not isinstance(section_scope, dict):
            section_scope = None
        selected_genre = getattr(self, "current_genre", None)
        if not isinstance(selected_genre, str) or selected_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
            selected_genre = None

        selected_lang = getattr(self, "current_language", None)
        if not isinstance(selected_lang, str) or selected_lang in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            selected_lang = None

        selected_country = getattr(self, "current_country", None)
        if not isinstance(selected_country, str) or selected_country in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            selected_country = None

        # "All Providers": search and browse only addons and custom plugins
        # that also provide streams.
        provider_urls = None
        from . import window_discover_filters
        if not filter_addon and window_discover_dropdowns.DiscoverDropdownsMixin._discover_providers_only(self):
            provider_urls = window_discover_filters.stream_provider_urls()

        active_query = _extract_active_discover_query(self)
        if active_query:
            query_title_only = self._is_discover_search_title_only()
            # 1. DB-first: instant local results from SQLite cache
            query_cache_cat = {
                "_source": "query_cache",
                "addon_name": "",
                "media_type": filter_type or "all",
                "catalog_id": "query_cache",
                "catalog_name": f"Search: {active_query}",
                "manifest_url": None,
                "query": active_query,
                "title_only": query_title_only,
                "genre": selected_genre,
                "language": selected_lang,
                "country": selected_country,
                "year": getattr(self, "current_year", None),
                "sort_mode": getattr(self, "current_sort", None),
            }
            # 2. Then search catalogs to query all addons for the title substring
            search_catalog_entries = []
            seen_search_keys = set()
            types_to_search = (
                [filter_type] if filter_type not in ("all", None, "movie_series")
                else ["movie", "series"] + (["anime"] if getattr(self, "anime_supported", False) else [])
                # Some addons type every catalog "other" (films and series alike);
                # without it a search never asks those catalogs.
                + ["other"]
            )
            # Catalogs hidden in Preferences > Addons > Home & Discover
            # Catalogs are not searched either, unless their addon is the
            # one picked in Discover (browsing shows them there too).
            from . import app_prefs
            hidden_catalogs = set(app_prefs.get("hidden_catalogs") or [])
            for mt in types_to_search:
                # Query each catalog independently, like SearchRepository does in
                # NuvioDesktop. A slow addon then cannot hold up every other result.
                avail = [
                    sc for sc in api.get_available_search_catalogs(mt, only_working=True)
                    # Plugin catalogs are searched only when picked in Discover.
                    if not _is_plugin_catalog_url(sc.get("manifest_url"))
                    or sc.get("manifest_url") == filter_addon
                ]
                avail += _selected_plugin_search_catalogs(filter_addon, section_scope, mt)
                for sc in avail:
                    m_url = sc.get("manifest_url")
                    c_id = sc.get("catalog_id")
                    if filter_addon and m_url != filter_addon:
                        continue
                    if provider_urls is not None and m_url not in provider_urls:
                        continue
                    if hidden_catalogs and not filter_addon and any(
                        app_prefs.catalog_row_key(m_url, c_id, t) in hidden_catalogs
                        for t in {mt, sc.get("type"), sc.get("media_type")} if t
                    ):
                        continue
                    if section_scope:
                        if m_url != section_scope.get("manifest_url") or str(c_id) != str(section_scope.get("catalog_id")):
                            continue
                    skey = (m_url, c_id, mt)
                    if skey not in seen_search_keys:
                        seen_search_keys.add(skey)
                        search_catalog_entries.append({
                            "_source": "catalog_search",
                            "addon_name": sc.get("addon_name", ""),
                            "manifest_url": m_url,
                            "catalog_id": c_id,
                            "target_catalog_id": c_id,
                            "catalog_name": sc.get("catalog_name") or c_id,
                            "supports_pagination": bool(sc.get("supports_pagination", False)),
                            "media_type": mt,
                            "query": active_query,
                            # Keep title-only and title-plus-description behavior in sync with the filter.
                            "title_only": query_title_only,
                            "genre": selected_genre,
                            "language": selected_lang,
                            "country": selected_country,
                            "year": getattr(self, "current_year", None),
                            "sort_mode": getattr(self, "current_sort", None),
                        })
            tmdb_search_cat = {
                "_source": "tmdb_search",
                "addon_name": "TMDb",
                "media_type": filter_type or "all",
                "catalog_id": "tmdb_search",
                "catalog_name": "TMDb Title Search",
                "manifest_url": None,
                "query": active_query,
                "title_only": query_title_only,
                "genre": selected_genre,
                "language": selected_lang,
                "country": selected_country,
                "year": getattr(self, "current_year", None),
                "sort_mode": getattr(self, "current_sort", None),
                "supports_pagination": True,
                "tmdb_total_pages": 0,
            }
            # TMDb title search follows PopcornBox Catalog's switch. "All
            # Providers" asks the providers alone: no TMDb, no local cache.
            from . import tmdb_helper
            # An IMDb or TMDb id or URL names one title, as in Stremio: show
            # that title alone instead of searching for the id as text.
            direct_id = tmdb_helper.parse_direct_id_query(active_query)
            # Cards these two sources find pass the grid's text filter.
            self._unique_search_hit_ids = set()
            if direct_id:
                catalogs = [{
                    "_source": "direct_id",
                    "addon_name": "TMDb",
                    "media_type": filter_type or "all",
                    "catalog_id": "direct_id",
                    "catalog_name": "Title by id",
                    "manifest_url": None,
                    "query": active_query,
                    "supports_pagination": False,
                }]
            elif provider_urls is not None:
                catalogs = search_catalog_entries
            elif tmdb_helper.builtin_catalog_turned_off(database.get_addons()):
                catalogs = [query_cache_cat] + search_catalog_entries
            else:
                catalogs = [query_cache_cat, tmdb_search_cat] + search_catalog_entries
            if not direct_id and provider_urls is None:
                self._start_person_card_search(active_query)
        elif (selected_genre or selected_lang or selected_country) and not filter_addon and provider_urls is None and not section_scope and not any(c.get("_source") in ("genre_cache", "tmdb_country", "tmdb_network") for c in catalogs):
            parts = [p for p in (selected_genre, selected_lang, selected_country) if p]
            cache_title = " · ".join(parts) if parts else _("Cached")
            catalogs.insert(0, {
                "_source": "genre_cache",
                "addon_name": "",
                "media_type": filter_type or "all",
                "catalog_id": None,
                "catalog_name": cache_title,
                "manifest_url": None,
                "genre": selected_genre,
                "language": selected_lang,
                "country": selected_country,
                "year": getattr(self, "current_year", None) if isinstance(getattr(self, "current_year", None), str) else None,
                "sort_mode": getattr(self, "current_sort", None) if isinstance(getattr(self, "current_sort", None), str) else None,
            })

        # Country or language cards from TMDb's discover endpoint. Local caches can
        # only offer titles some addon happened to tag with this filter, which is
        # why selecting e.g. India in Unique mode showed almost nothing; TMDb
        # filters by origin country and by the country's own languages.
        tmdb_target = selected_country or selected_lang
        tmdb_target_code = (
            database.get_country_iso_code(selected_country) if selected_country
            else database.get_language_code(selected_lang)
        )
        if (
            tmdb_target and tmdb_target_code and not active_query
            and not filter_addon and not section_scope
            and (filter_type or "all") in ("all", "movie", "series")
            and not any(c.get("_source") in ("tmdb_country", "tmdb_network") for c in catalogs)
        ):
            catalogs.insert(0, {
                "_source": "tmdb_country",
                "addon_name": "",
                "media_type": filter_type or "all",
                "catalog_id": "tmdb_country",
                "catalog_name": f"{tmdb_target} · TMDb",
                "manifest_url": None,
                "genre": selected_genre,
                "language": selected_lang,
                "country": selected_country,
                "year": getattr(self, "current_year", None) if isinstance(getattr(self, "current_year", None), str) else None,
                "sort_mode": getattr(self, "current_sort", None) if isinstance(getattr(self, "current_sort", None), str) else None,
                "supports_pagination": True,
                "tmdb_total_pages": 0,
            })

        # Direct TMDb country/language rows can combine these filters with genre
        # and year. Use them as the only sources in global filtered views so
        # addon metadata hydration cannot freeze the UI before cards arrive.
        if (
            (selected_lang or selected_country)
            and not active_query and not filter_addon and not section_scope
            and any(c.get("_source") in ("tmdb_country", "tmdb_network") for c in catalogs)
        ):
            catalogs = [
                c for c in catalogs
                if c.get("_source") in ("tmdb_country", "tmdb_network")
            ]

        # In Discover, Unique means remove duplicates within the selected
        # section. Without this scope it aggregates every sibling catalog from
        # the selected addon (for example, showing sports networks while the
        # user selected PK & IN Channels).
        if section_scope:
            catalogs = [
                c for c in catalogs
                if c.get("_source") in ("genre_cache", "query_cache", "catalog_search")
                or (
                    c.get("manifest_url") == section_scope.get("manifest_url")
                    and str(c.get("catalog_id") or "") == str(section_scope.get("catalog_id") or "")
                )
            ]

        if not catalogs and filter_addon and not section_scope:
            self._current_discover_addon = None
            catalogs = list(self._get_discover_catalog_list(filter_media_type=filter_type, filter_addon_url=None))

        # Prioritize current_catalog if available in compatible catalogs (only when not searching)
        cur_cat = getattr(self, "current_catalog", None)
        # A picked section is the only source: an earlier section left in
        # current_catalog must not come back and fill the grid with its cards.
        if section_scope and cur_cat and (
            cur_cat.get("manifest_url") != section_scope.get("manifest_url")
            or str(cur_cat.get("catalog_id") or "") != str(section_scope.get("catalog_id") or "")
        ):
            cur_cat = None
        if not active_query and cur_cat:
            c_id = cur_cat.get("catalog_id")
            m_url = cur_cat.get("manifest_url")
            match_idx = next((i for i, c in enumerate(catalogs) if c.get("catalog_id") == c_id and c.get("manifest_url") == m_url), None)
            cache_prefix_len = sum(1 for c in catalogs if c.get("_source") in ("genre_cache", "query_cache"))
            if match_idx is not None:
                cat_item = catalogs.pop(match_idx)
                catalogs.insert(cache_prefix_len, cat_item)
            elif not filter_addon or filter_addon == m_url:
                c_type = cur_cat.get("media_type") or cur_cat.get("type") or filter_type
                if api.is_type_match(c_type, filter_type):
                    catalogs.insert(cache_prefix_len, {
                        "addon_name": cur_cat.get("addon_name", ""),
                        "manifest_url": m_url,
                        "catalog_id": c_id,
                        "catalog_name": cur_cat.get("catalog_name") or cur_cat.get("name") or c_id,
                        "media_type": c_type
                    })

        # A global query cache or genre cache row is always first, even when a previously
        # selected provider catalog was otherwise prioritized.
        query_cache_idx = next((i for i, c in enumerate(catalogs) if c.get("_source") == "query_cache"), None)
        if query_cache_idx not in (None, 0):
            catalogs.insert(0, catalogs.pop(query_cache_idx))
        genre_cache_idx = next((i for i, c in enumerate(catalogs) if c.get("_source") == "genre_cache"), None)
        if genre_cache_idx not in (None, 0):
            catalogs.insert(0, catalogs.pop(genre_cache_idx))

        selected_network = getattr(self, "current_network", None)
        if (
            selected_network
            and not active_query
            and not section_scope
        ):
            network_catalogs = [c for c in catalogs if c.get("_source") == "tmdb_network"]
            if network_catalogs:
                # The TMDb catalog is already filtered by the selected network.
                # Use it as the Unique source instead of scanning every addon and
                # waiting on metadata hydration for each provider page.
                catalogs = network_catalogs

        if hasattr(self, "unique_flowbox"):
            grid_shapes.set_shape(self.unique_flowbox, live=grid_shapes.is_live_selection(filter_type, catalogs))
        if home_search:
            self._add_continue_watching_search_cards()

        self.unique_catalogs = catalogs
        debug_log(
            f"unique view sources ({len(catalogs)})",
            ", ".join(f"{c.get('catalog_id') or c.get('_source')}:{c.get('media_type')}" for c in catalogs[:8])
            + (f" scope={section_scope.get('catalog_id')}" if section_scope else ""),
        )
        self.unique_catalogs_by_key = {
            (c.get("manifest_url"), c.get("catalog_id"), c.get("media_type")): c
            for c in catalogs
        }
        if not self.unique_catalogs:
            self.has_more_unique = False
            self.is_fetching_unique = False
            self._set_discover_spinner_active(False)
            if hasattr(self, "unique_flowbox"):
                self._update_flowbox_empty_state(self.unique_flowbox)
            return

        self._load_next_unique_batch()

    def _start_person_card_search(self, query):
        """Put cards for the people a search names at the front of the grid.

        Runs beside the catalog search rather than in its batches, which
        spend every slot on addon searches first. A card opens the person's
        page, like a cast member on a details page."""
        from . import app_prefs
        if not app_prefs.get("search_people"):
            return
        req_id = getattr(self, "unique_request_id", 0)

        def _worker():
            from . import tmdb_helper
            try:
                cards = tmdb_helper.fetch_person_cards(query)
            except Exception as e:
                debug_log("person search failed", str(e))
                cards = []
            if cards:
                GLib.idle_add(self._add_person_search_cards, cards, req_id, query)

        threading.Thread(target=_worker, daemon=True, name="PersonSearch").start()

    def _add_person_search_cards(self, cards, req_id, query):
        from .movie_widget import MovieWidget
        if req_id != getattr(self, "unique_request_id", 0) and not self._grid_was_left("unique", req_id):
            return False
        if _extract_active_discover_query(self) != query:
            return False
        from . import app_prefs
        if not app_prefs.get("search_people"):
            return False
        flowbox = getattr(self, "unique_flowbox", None)
        if flowbox is None:
            return False
        hit_ids = getattr(self, "_unique_search_hit_ids", None)
        # Ahead of Continue Watching cards and search results in both sorts.
        position = 0
        for person in cards:
            if isinstance(hit_ids, set):
                hit_ids.add(person.get("id"))
            card = MovieWidget(person, self._on_movie_clicked)
            card._load_index = -2
            card._discover_release_sort_key = "\uffff\uffff"
            card._is_person_search_card = True
            flowbox.insert(card, position)
            position += 1
        debug_log(f"person search '{query}'", f"{len(cards)} people")
        GLib.idle_add(self._update_flowbox_empty_state, flowbox)
        return False

    def _add_continue_watching_search_cards(self):
        """Put Continue Watching items matching the Home search first in the Unique
        grid, as Continue Watching cards with their play button. They are
        registered as seen so the same title is not repeated by search results."""
        from . import database
        from .movie_widget import ContinueWatchingWidget
        if not hasattr(self, "unique_flowbox"):
            return
        cw_items = _filter_items_from_available_addons(database.get_continue_watching())
        for item in cw_items:
            if not self._discover_result_matches_item(item):
                continue
            with self._unique_lock:
                if not self._is_unique_item(item):
                    continue
            card = ContinueWatchingWidget(
                item,
                self._on_movie_clicked,
                on_remove_clicked=self._on_remove_continue_watching,
                on_play_clicked=self._on_continue_watching_clicked,
            )
            card._is_cw_card = True
            # Stay ahead of streamed search results in both sort orders.
            card._load_index = -1
            card._discover_release_sort_key = "\uffff"
            grid_shapes.adopt(self.unique_flowbox, card)
            self.unique_flowbox.append(card)


