# window_addons.py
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

"""The Addons page: installed addons, addon catalogs, health status, install/remove and supported media types."""

import gi
import locale
import urllib.request
import urllib.parse
from gettext import gettext as _
import time
from . import database, i18n, tmdb_languages
from .utils import (
    logger,
    debug_log,
    open_uri,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, GLib, Gtk, Pango


# The built-in TMDb catalogs' language settings, by addon id.
_LANGUAGE_SETTINGS = {
    "popcornbox.catalog": tmdb_languages.SETTING_PRIMARY,
    "popcornbox.hindi": tmdb_languages.SETTING_SECONDARY,
}


def _builtin_language_dropdown(setting, on_changed, on_secondary_enabled=None):
    """A searchable dropdown of TMDb's languages for one built-in catalog;
    saves the choice, then calls on_changed(). Choosing a primary language may
    turn the secondary catalog on; on_secondary_enabled() is then called."""
    names = sorted(((code, i18n.language_name(name)) for code, name in tmdb_languages.TMDB_LANGUAGES.items()),
                   key=lambda entry: locale.strxfrm(entry[1]))
    names.insert(0, (tmdb_languages.ALL_LANGUAGES, _("All Languages")))
    if setting == tmdb_languages.SETTING_PRIMARY:
        current = tmdb_languages.primary_language()
        tooltip = _("Primary language: the language of these rows on Home. Discover shows all languages.")
    else:
        current = tmdb_languages.secondary_language()
        tooltip = _("Secondary language: the language of these movies and series")
    codes = [code for code, _name in names]

    dropdown = Gtk.DropDown.new_from_strings([name for _code, name in names])
    dropdown.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
    dropdown.set_enable_search(True)
    dropdown.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)
    dropdown.set_valign(Gtk.Align.CENTER)
    dropdown.set_tooltip_text(tooltip)
    dropdown.set_selected(codes.index(current or tmdb_languages.ALL_LANGUAGES))

    def on_selected(dd, _pspec):
        index = dd.get_selected()
        if index < len(codes):
            database.set_setting(setting, codes[index])
            secondary_enabled = (setting == tmdb_languages.SETTING_PRIMARY
                                 and tmdb_languages.enable_secondary_for_primary())
            on_changed()
            if secondary_enabled and on_secondary_enabled is not None:
                on_secondary_enabled()
    dropdown.connect("notify::selected", on_selected)
    return dropdown


class AddonsMixin:
    """The Addons page: installed addons, addon catalogs, health status, install/remove and supported media types."""

    def _normalize_addon_url(self, raw_url):
        url = (raw_url or "").strip()
        if not url:
            return ""
        if url.startswith("stremio://"):
            url = "https://" + url[len("stremio://"):]
        elif not url.startswith("http://") and not url.startswith("https://"):
            url = "https://" + url

        parsed = urllib.parse.urlparse(url)
        path = parsed.path or ""
        if not path.endswith("/manifest.json") and not path.endswith(".json"):
            new_path = path.rstrip("/") + "/manifest.json"
            url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, new_path, parsed.params, parsed.query, parsed.fragment))
        return url

    def _update_supported_media_types(self):
        from . import api, plugins
        all_addons = api.database.get_addons()

        def _get_supported_types(addons):
            types_found = set()
            for addon in addons:
                if not addon.get("enabled", True): continue
                if not addon.get("catalogs_enabled", True): continue
                if not api.has_catalog_resource(addon): continue
                for cat in api.get_addon_catalogs(addon, cache_only=True):
                    if not api.is_catalog_browsable(cat): continue
                    c_type = cat.get("type")
                    if c_type:
                        types_found.add(str(c_type).lower())
                    if api.is_catalog_type_match(cat, "anime", addon.get("name")):
                        types_found.add("anime")
                    if api.is_catalog_type_match(cat, "tv", addon.get("name")):
                        types_found.add("tv")
            return types_found

        supported_types = _get_supported_types(all_addons)
        try:
            supported_types.update(
                str(c.get("type") or "").strip().lower()
                for c in plugins.get_catalogs("all")
                if c.get("type")
            )
        except Exception:
            pass
        self.anime_supported = ("anime" in supported_types)
        self.tv_supported = any(t in supported_types for t in ["tv", "channel", "tvchannel"])
        if hasattr(self, "update_category_buttons_visibility"):
            self.update_category_buttons_visibility()

        # Build dynamic media types based on Stremio addons, always including "Type" as the primary filter
        type_items = [
            ("Type", "all"),
            ("Movies+Series", "movie_series"),
            ("Movies", "movie"),
            ("Series", "series"),
        ]

        known_mappings = [
            (["tv", "channel", "tvchannel"], "tv", "TV Channels"),
            (["anime"], "anime", "Anime"),
            (["music", "radio"], "music", "Radio / Music"),
            (["live"], "live", "Live Streams"),
        ]

        added_keys = {"all", "movie_series", "movie", "series"}

        for check_list, key_name, label_name in known_mappings:
            if any(t in supported_types for t in check_list):
                if key_name not in added_keys:
                    type_items.append((label_name, key_name))
                    added_keys.add(key_name)

        for t in sorted(supported_types):
            if t not in added_keys and t not in ["movie", "movies", "series", "tv", "channel", "tvchannel", "anime", "music", "radio", "live"]:
                type_items.append((t.title(), t))
                added_keys.add(t)

        dropdowns = []
        if getattr(self, "type_dropdown", None):
            dropdowns.append(self.type_dropdown)
        if getattr(self, "media_type_dropdown", None) and self.media_type_dropdown not in dropdowns:
            dropdowns.append(self.media_type_dropdown)

        prev_key = None
        old_items = getattr(self, "_discover_type_items", None)
        active_dd = dropdowns[0] if dropdowns else None
        if old_items and active_dd and hasattr(active_dd, "get_selected"):
            sel = active_dd.get_selected()
            if isinstance(sel, int) and 0 <= sel < len(old_items):
                prev_key = old_items[sel][1]

        target_idx = 0
        if prev_key:
            for idx, item in enumerate(type_items):
                if item[1] == prev_key:
                    target_idx = idx
                    break

        self._discover_type_items = type_items
        self.media_type_keys = [it[1] for it in type_items]
        self.media_type_labels = [it[0] for it in type_items]

        sync_prev = getattr(self, "_syncing_discover_toolbar", False)
        self._syncing_discover_toolbar = True
        try:
            for dd in dropdowns:
                if hasattr(dd, "set_model"):
                    dd.set_model(Gtk.StringList.new([it[0] for it in type_items]))
                    if hasattr(dd, "set_selected"):
                        dd.set_selected(target_idx)
        finally:
            self._syncing_discover_toolbar = sync_prev

    def _update_catalog_dropdown(self):
        from . import api
        m_type = getattr(self, "current_media_type", "movie")
        if hasattr(self, "_catalog_list_cache") and m_type in self._catalog_list_cache:
            del self._catalog_list_cache[m_type]
        cats = api.get_available_catalogs(m_type)
        if hasattr(self, "_catalog_list_cache"):
            self._catalog_list_cache[m_type] = cats
        if hasattr(self, "catalog_dropdown") and hasattr(self.catalog_dropdown, "set_model"):
            self.all_catalogs = cats
            cat_names = [c["display_name"] for c in cats]
            if not cat_names:
                cat_names = ["No Catalogs Found"]
            self.catalog_dropdown.set_model(Gtk.StringList.new(cat_names))
            if hasattr(self, "current_catalog") and self.current_catalog:
                idx = next((i for i, c in enumerate(cats) if c.get("catalog_id") == self.current_catalog.get("catalog_id") and c.get("manifest_url") == self.current_catalog.get("manifest_url")), 0)
                self.catalog_dropdown.set_selected(idx)

    def _refresh_active_library_view(self):
        from . import api, database
        lib_page = self.library_stack.get_visible_child_name() if hasattr(self, "library_stack") else "discover"
        # Trust the visible page: the Unique checkbox can still be set on the
        # persisted Discover preference while Home is showing the discover
        # page, and refreshing the hidden Unique view leaves Home stale.
        if lib_page == "unique":
            if hasattr(self, "_refresh_unique_combined_view"):
                self._refresh_unique_combined_view()
            self._addons_dirty = False
            return
        if lib_page == "content":
            curr_cat = getattr(self, "current_catalog", None)
            m_type = getattr(self, "current_media_type", "movie")
            if m_type == "anime" and not getattr(self, "anime_supported", False):
                still_exists = False
            else:
                available = api.get_available_catalogs(m_type)
                still_exists = any(
                    c.get("catalog_id") == curr_cat.get("catalog_id") and c.get("manifest_url") == curr_cat.get("manifest_url")
                    for c in available
                ) if curr_cat else False

            if not still_exists:
                self.discover_back_box.set_visible(False)
                self.library_stack.set_visible_child_name("discover")
                if hasattr(self, "category_btn_stack"):
                    self.category_btn_stack.set_visible_child_name("home")
                self._refresh_discover_page(filter_media_type="all", force_refresh=True)
            else:
                self._refresh_content()
        elif lib_page == "discover":
            cur_type = getattr(self, "_current_discover_type", "all")
            cur_addon = getattr(self, "_current_discover_addon", None)
            if cur_addon:
                addon_exists = any(a.get("manifest_url") == cur_addon and a.get("enabled", True) and a.get("catalogs_enabled", True) for a in database.get_addons())
                # Plugin and built-in catalogs are no addons: Discover's own list has them.
                listed = getattr(self, "_discover_catalog_items", None)
                if not addon_exists and isinstance(listed, list) and not str(cur_addon).startswith("http"):
                    addon_exists = any(it.get("manifest_url") == cur_addon for it in listed)
                if not addon_exists:
                    cur_addon = None
                    cur_type = "all"
                    if hasattr(self, "category_btn_stack"):
                        self.category_btn_stack.set_visible_child_name("home")
            supported_keys = getattr(self, "media_type_keys", ["all", "movie_series", "movie", "series"])
            if cur_type != "all" and cur_type not in supported_keys:
                cur_type = "all"
                if hasattr(self, "category_btn_stack"):
                    self.category_btn_stack.set_visible_child_name("home")
            if cur_type == "anime" and not getattr(self, "anime_supported", False):
                cur_type = "all"
                if hasattr(self, "category_btn_stack"):
                    self.category_btn_stack.set_visible_child_name("home")
            self._refresh_discover_page(filter_media_type=cur_type, filter_addon_url=cur_addon, force_refresh=True)
        elif lib_page == "search_results":
            query = self.search_entry.get_text().strip() if hasattr(self, "search_entry") else ""
            if query:
                self._on_search_changed(self.search_entry)
        self._addons_dirty = False

    def _update_search_catalog_dropdown(self):
        # Addon changes can start a second build while the first is still
        # fetching; only the newest result may update the dropdown.
        req_id = getattr(self, "_search_catalog_req_id", 0) + 1
        self._search_catalog_req_id = req_id

        def _bg_worker():
            from . import api, database
            movie_cats = api.get_available_search_catalogs("movie", only_working=True)
            series_cats = api.get_available_search_catalogs("series", only_working=True)
            anime_cats = api.get_available_search_catalogs("anime", only_working=True) if getattr(self, "anime_supported", False) else []
            if not movie_cats and not series_cats:
                movie_cats = api.get_available_search_catalogs("movie", only_working=False)
                series_cats = api.get_available_search_catalogs("series", only_working=False)

            seen_cat_keys = set()
            new_list = [{"display_name": "Catalog", "manifest_url": None, "catalog_id": None}]

            for cat in movie_cats + series_cats + anime_cats:
                key = (cat["manifest_url"], cat["catalog_id"])
                if key not in seen_cat_keys:
                    seen_cat_keys.add(key)
                    new_list.append({
                        "display_name": cat["display_name"],
                        "manifest_url": cat["manifest_url"],
                        "catalog_id": cat["catalog_id"]
                    })

            search_cat_names = [c["display_name"] for c in new_list]

            def _apply_ui():
                if getattr(self, "_search_catalog_req_id", 0) != req_id:
                    return False
                self.search_catalogs_list = new_list
                if hasattr(self, "search_catalog_dropdown"):
                    self.search_catalog_dropdown.set_model(Gtk.StringList.new(search_cat_names))
                    saved_search_cat = database.get_setting("search_catalog_idx", 0)
                    if 0 <= saved_search_cat < len(search_cat_names):
                        self.search_catalog_dropdown.set_selected(saved_search_cat)
                    else:
                        self.search_catalog_dropdown.set_selected(0)
                return False

            GLib.idle_add(_apply_ui)

        threading.Thread(target=_bg_worker, daemon=True, name="SearchCatalogDropdownBuilder").start()

    def _on_addons_changed(self):
        from .movie_widget import cancel_pending_image_downloads
        from . import api, database
        cancel_pending_image_downloads()
        # Reset session-blocked addons so they get a fresh attempt after the list changes
        api.reset_addon_session_status()
        api.invalidate_catalogs_cache()
        # SQLite caches alone are not enough: in-memory endpoint responses
        # (including 10 min negative entries) and per-host cooldowns otherwise
        # keep hiding the reloaded providers until a manual refresh.
        api.clear_stream_url_cache()
        api.clear_provider_cooldown()
        database.clear_all_cached_streams()
        database.clear_all_cached_catalogs()

        # 0. Existing details pages hold provider-dependent state from the old
        # addon set; reset them so the next visit fetches a populated listing.
        details_box = getattr(self, "details_box", None)
        if details_box is not None and hasattr(details_box, "get_first_child"):
            child = details_box.get_first_child()
            seen_children = set()
            while child and child not in seen_children:
                seen_children.add(child)
                if hasattr(child, "handle_addons_changed"):
                    try:
                        child.handle_addons_changed()
                    except Exception:
                        pass
                child = child.get_next_sibling() if hasattr(child, "get_next_sibling") else None

        # 1. Invalidate all cached discover views & catalog lists
        if hasattr(self, "_discover_views"):
            self._discover_views.clear()
        if hasattr(self, "_discover_catalog_list_cache"):
            self._discover_catalog_list_cache.clear()
        if hasattr(self, "_catalog_list_cache"):
            self._catalog_list_cache.clear()

        # 2. Update dynamic media types & button visibility (Anime, TV channels, etc.)
        self._update_supported_media_types()

        # 3. Update dropdowns. Rebuilding their models emits notify::selected,
        # which reloads the discover grid; that resolves to the Unique view
        # while the checkbox is set and would replace the page the user is
        # on (even from the Addons page) with a hidden, unrelated refresh.
        sync_prev = getattr(self, "_syncing_discover_toolbar", False)
        self._syncing_discover_toolbar = True
        try:
            self._update_search_catalog_dropdown()
            self._update_catalog_dropdown()
            if hasattr(self, "_populate_discover_catalog_dropdown"):
                cur_t = self._get_current_discover_type() if hasattr(self, "_get_current_discover_type") else "all"
                from .window_discover_dropdowns import rebuild_catalog_dropdown
                rebuild_catalog_dropdown(self, cur_t)
        finally:
            self._syncing_discover_toolbar = sync_prev
        if hasattr(self, "_update_addon_catalog_dropdown"):
            self._update_addon_catalog_dropdown()

        # 4. Mark library views dirty for navigation
        self._addons_dirty = True

        # 5. Rebuild menus
        self._menus_built = False
        self._menus_building = False
        if hasattr(self, "_built_menu_models"):
            self._built_menu_models.clear()
        self._ensure_all_menus_built()
        self._prewarm_discover_views()

        # 6. Update active view state immediately if user is in library
        cur_main = self.main_stack.get_visible_child_name() if hasattr(self, "main_stack") else "library"
        if cur_main == "library":
            self._refresh_active_library_view()

    def _setup_addons_page(self):
        if not hasattr(self, "addon_catalog_dropdown") or not self.addon_catalog_dropdown:
            return

        self._addon_catalog_sources = []
        self._addon_types_list = [
            ("all", _("All")),
            ("movie", _("Movies")),
            ("series", _("Series")),
            ("anime", _("Anime")),
            ("subtitles", _("Subtitles")),
            ("other", _("Other")),
        ]

        # Setup type filter dropdown
        type_labels = [label for t_val, label in self._addon_types_list]
        self.addon_type_dropdown.set_model(Gtk.StringList.new(type_labels))
        self.addon_type_dropdown.set_selected(0)
        self.addon_type_dropdown.connect("notify::selected", lambda *a: self.addons_listbox.invalidate_filter())

        # Setup search entry and url entry
        self.addon_search_entry.connect("search-changed", lambda *a: self.addons_listbox.invalidate_filter())
        self.addon_search_entry.connect("activate", lambda *a: self.addons_listbox.invalidate_filter())
        self.addon_url_entry.connect("changed", lambda *a: self.addons_listbox.invalidate_filter())
        self.addon_url_entry.connect("activate", lambda *a: self._add_addon())

        # Setup filter func on listbox
        self.addons_listbox.set_filter_func(self._addon_filter_func)

        # Setup catalog source dropdown
        self._update_addon_catalog_dropdown()
        self.addon_catalog_dropdown.connect("notify::selected", self._on_addon_catalog_selected)

    def _update_addon_catalog_dropdown(self, select_id=None):
        if not hasattr(self, "addon_catalog_dropdown") or not self.addon_catalog_dropdown:
            return
        from . import api
        prev_selected_id = select_id
        if not prev_selected_id and hasattr(self, "_addon_catalog_sources") and self._addon_catalog_sources:
            cur_idx = self.addon_catalog_dropdown.get_selected()
            if 0 <= cur_idx < len(self._addon_catalog_sources):
                prev_selected_id = self._addon_catalog_sources[cur_idx].get("id")

        self._addon_catalog_sources = api.get_addon_directory_catalogs()
        display_names = []
        # Start each fresh app session on the installed list. When the user
        # has already chosen a directory during this session, keep that choice
        # while refreshing the available sources.
        target_idx = next(
            (idx for idx, src in enumerate(self._addon_catalog_sources) if src.get("is_installed_view")),
            0,
        )

        for idx, src in enumerate(self._addon_catalog_sources):
            name = i18n.known_name(src.get("name", "Unknown"))
            if src.get("installed") and not src.get("is_installed_view"):
                disp = f"{name} 🟢"
            else:
                disp = name
            display_names.append(disp)
            if prev_selected_id and src.get("id") == prev_selected_id:
                target_idx = idx

        self._updating_addon_catalog_dropdown = True
        self.addon_catalog_dropdown.set_model(Gtk.StringList.new(display_names))
        if 0 <= target_idx < len(display_names):
            self.addon_catalog_dropdown.set_selected(target_idx)
        self._updating_addon_catalog_dropdown = False

    def _on_addon_catalog_selected(self, dropdown, pspec):
        if getattr(self, "_updating_addon_catalog_dropdown", False):
            return
        selected = dropdown.get_selected()
        if not hasattr(self, "_addon_catalog_sources") or selected >= len(self._addon_catalog_sources):
            return
        source = self._addon_catalog_sources[selected]
        if source.get("is_installed_view"):
            if hasattr(self, "addon_type_dropdown"):
                self.addon_type_dropdown.set_sensitive(False)
            self._populate_installed_addons()
        else:
            if hasattr(self, "addon_type_dropdown"):
                self.addon_type_dropdown.set_sensitive(True)
            self._load_addon_catalog(source)

    def _populate_addons(self, scroll_to_url=None):
        debug_log("_populate_addons START")
        if not hasattr(self, "addon_catalog_dropdown") or not self.addon_catalog_dropdown:
            self._populate_installed_addons(scroll_to_url=scroll_to_url)
            return

        self._update_addon_catalog_dropdown()
        selected = self.addon_catalog_dropdown.get_selected()
        if hasattr(self, "_addon_catalog_sources") and 0 <= selected < len(self._addon_catalog_sources):
            source = self._addon_catalog_sources[selected]
            if source.get("is_installed_view"):
                self._populate_installed_addons(scroll_to_url=scroll_to_url)
            else:
                self._load_addon_catalog(source)
        else:
            self._populate_installed_addons(scroll_to_url=scroll_to_url)

    def _probe_addon_status_async(self, manifest_url, status_label, addon_name="Unknown", force_network=False):
        if str(manifest_url or "").startswith("builtin:"):
            self._apply_addon_status(status_label, True, _("Built in"))
            return
        from . import api

        def worker():
            started = time.time()
            latency_ms = 0
            if not manifest_url:
                is_on = False
                reason = _("Offline")
            elif force_network:
                # The explicit check always probes live: a cached verdict is
                # exactly what the user is asking us to look past.
                is_on = api.probe_addon_manifest_online(manifest_url)
                latency_ms = int((time.time() - started) * 1000)
                api.set_addon_online_status(manifest_url, is_on)
                if is_on:
                    api.reset_addon_session_status(manifest_url)
                    api.clear_provider_cooldown(manifest_url)
                try:
                    from . import database
                    database.update_addon_health(
                        manifest_url,
                        online=is_on,
                        latency_ms=latency_ms,
                        error=None if is_on else "Manifest probe failed",
                    )
                except Exception:
                    pass
                reason = _("Online") if is_on else _("Offline — manifest unreachable")
            elif api.is_provider_in_cooldown(manifest_url):
                rem = api.get_provider_cooldown_remaining(manifest_url)
                reason_detail = api.get_provider_cooldown_reason(manifest_url)
                manifest_alive = api.check_addon_manifest_online(manifest_url)
                if manifest_alive:
                    is_on = "cooldown"
                    reason = _("Online — cooling down (%ds remaining%s)") % (
                        rem, f": {reason_detail}" if reason_detail else ""
                    )
                else:
                    is_on = False
                    reason = _("Temporarily unavailable (%ds cooldown%s)") % (
                        rem, f": {reason_detail}" if reason_detail else ""
                    )
            elif not api.is_addon_online(manifest_url):
                is_on = False
                reason = _("Offline")
            else:
                # Default checks reuse the manifest cache (no burst of live
                # requests for every installed addon). Cooldown and session
                # health above still surface providers that recently failed.
                is_on = api.check_addon_manifest_online(manifest_url)
                if is_on:
                    api._record_addon_success(manifest_url)
                else:
                    api.set_addon_online_status(manifest_url, False)
                reason = _("Online (cached)") if is_on else _("Offline")
            debug_log(f"addon status '{addon_name}' ({manifest_url})", reason)
            GLib.idle_add(self._apply_addon_status, status_label, is_on, reason)

        threading.Thread(target=worker, daemon=True, name="AddonStatusProbe").start()

    def _apply_addon_status(self, status_label, is_on, reason):
        try:
            if is_on in ("cooldown", "cooling"):
                status_label.set_label("🟡")
            elif is_on:
                status_label.set_label("🟢")
            else:
                status_label.set_label("🔴")
            status_label.set_tooltip_text(reason)
        except Exception:
            pass
        return False

    def _apply_addon_health_results(self, results):
        """Refresh visible addon rows with the background health-check verdicts."""
        if not results:
            return False
        widgets_by_url = getattr(self, "_addon_status_widgets", None)
        if not widgets_by_url:
            return False
        for manifest_url, entry in results.items():
            status_label = widgets_by_url.get(manifest_url)
            if not status_label:
                continue
            is_on = bool(entry.get("online"))
            self._apply_addon_status(
                status_label, is_on, _("Online") if is_on else _("Offline")
            )
        return False

    def _select_installed_addon_view(self):
        dropdown = getattr(self, "addon_catalog_dropdown", None)
        sources = getattr(self, "_addon_catalog_sources", []) or []
        if dropdown is None:
            return
        for idx, source in enumerate(sources):
            if source.get("is_installed_view"):
                if dropdown.get_selected() != idx:
                    self._updating_addon_catalog_dropdown = True
                    try:
                        dropdown.set_selected(idx)
                    finally:
                        self._updating_addon_catalog_dropdown = False
                if hasattr(self, "addon_type_dropdown"):
                    self.addon_type_dropdown.set_sensitive(False)
                return

    def _populate_installed_addons(self, scroll_to_url=None):
        debug_log("_populate_installed_addons START")
        if hasattr(self, "addon_catalog_spinner"):
            self.addon_catalog_spinner.stop()
            self.addon_catalog_spinner.set_visible(False)
        if hasattr(self, "addon_catalog_status_label"):
            self.addon_catalog_status_label.set_visible(False)

        while self.addons_listbox.get_first_child() is not None:
            self.addons_listbox.remove(self.addons_listbox.get_first_child())

        from . import database, api
        addons = database.get_addons()
        addons = sorted(
            addons,
            key=lambda a: (
                0 if a.get("id") == "popcornbox.catalog" else
                1 if a.get("id") == "popcornbox.hindi" else
                2 if "cinemeta" in str(a.get("id", "")).lower() else 3
            ),
        )
        debug_log(f"_populate_installed_addons DB returned {len(addons)} addons")
        self._addon_status_widgets = {}
        target_row = None
        for addon in addons:
            # Capabilities come from the manifest, not from health/toggle state:
            # a disabled or offline addon must still expose its toggles.
            has_cats = bool(addon.get("catalogs")) or api.addon_declares_resource(addon, "catalog")
            has_streams = api.addon_declares_resource(addon, "stream")

            name_str = GLib.markup_escape_text(addon.get("name", "Unknown") or "Unknown")
            desc_str = GLib.markup_escape_text(i18n.display(addon.get("description", "") or ""))

            status_tags = []
            if has_cats and not addon.get("catalogs_enabled", True):
                status_tags.append(_("Catalogs disabled"))
            if has_streams and not addon.get("streams_enabled", True):
                status_tags.append(_("Media disabled"))
            if status_tags:
                tag_str = " • ".join(status_tags)
                desc_str = f"{desc_str} ({tag_str})" if desc_str else f"({tag_str})"

            row = Adw.ActionRow(title=name_str, subtitle=desc_str)
            row._is_catalog_row = False
            row._addon_title = (addon.get("name") or "Unknown").lower()
            row._addon_desc = (addon.get("description") or "").lower()
            row._addon_types = [str(t).lower() for t in addon.get("types", [])]

            status_box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            status_label = Gtk.Label(label="⚪", valign=Gtk.Align.CENTER)
            status_label.set_tooltip_text(_("Checking status…"))
            status_box.append(status_label)
            row.add_prefix(status_box)

            manifest_url = addon.get("manifest_url", "")
            if manifest_url:
                self._addon_status_widgets[manifest_url] = status_label
                self._probe_addon_status_async(
                    manifest_url, status_label, addon.get("name", "Unknown")
                )
            else:
                self._apply_addon_status(status_label, False, _("Offline"))

            desc_str_orig = GLib.markup_escape_text(i18n.display(addon.get("description", "") or ""))
            row_state = {
                "addon": addon,
                "manifest_url": manifest_url,
                "row": row,
                "has_cats": has_cats,
                "has_streams": has_streams,
                "desc_str_orig": desc_str_orig,
                "updating_sync": False,
                "cat_toggle": None,
                "stream_toggle": None,
                "cat_check": None,
                "stream_check": None,
            }

            def update_row_subtitle(state=row_state):
                tags = []
                cur_addon = state["addon"]
                if state["has_cats"] and not cur_addon.get("catalogs_enabled", True):
                    tags.append(_("Catalogs disabled"))
                if state["has_streams"] and not cur_addon.get("streams_enabled", True):
                    tags.append(_("Media disabled"))
                s = state["desc_str_orig"]
                if tags:
                    tag_str = " • ".join(tags)
                    s = f"{s} ({tag_str})" if s else f"({tag_str})"
                state["row"].set_subtitle(s)

            def on_cat_changed(active, state=row_state):
                if state["updating_sync"]:
                    return
                state["updating_sync"] = True
                try:
                    state["addon"]["catalogs_enabled"] = bool(active)
                    cat_toggle = state["cat_toggle"]
                    if cat_toggle and cat_toggle.get_active() != active:
                        cat_toggle.set_active(active)
                    cat_check = state["cat_check"]
                    if cat_check and cat_check.get_active() != active:
                        cat_check.set_active(active)
                    update_row_subtitle(state)
                finally:
                    state["updating_sync"] = False
                database.set_addon_catalogs_enabled(state["addon"].get("id"), active, manifest_url=state["manifest_url"])
                if active and state["manifest_url"]:
                    # Re-enabling is an explicit retry: drop a stale offline
                    # verdict so the addon's catalogs are usable immediately.
                    api.set_addon_online_status(state["manifest_url"], True)
                self._on_addons_changed()

            def on_stream_changed(active, state=row_state):
                if state["updating_sync"]:
                    return
                state["updating_sync"] = True
                try:
                    state["addon"]["streams_enabled"] = bool(active)
                    stream_toggle = state["stream_toggle"]
                    if stream_toggle and stream_toggle.get_active() != active:
                        stream_toggle.set_active(active)
                    stream_check = state["stream_check"]
                    if stream_check and stream_check.get_active() != active:
                        stream_check.set_active(active)
                    update_row_subtitle(state)
                finally:
                    state["updating_sync"] = False
                database.set_addon_streams_enabled(state["addon"].get("id"), active, manifest_url=state["manifest_url"])
                if active and state["manifest_url"]:
                    api.set_addon_online_status(state["manifest_url"], True)
                self._on_addons_changed()

            def on_enable_changed(active, state=row_state):
                state["addon"]["enabled"] = bool(active)
                database.set_addon_enabled(state["addon"].get("id"), active, manifest_url=state["manifest_url"])
                if active and state["manifest_url"]:
                    api.set_addon_online_status(state["manifest_url"], True)
                self._on_addons_changed()

            box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)

            language_setting = _LANGUAGE_SETTINGS.get(addon.get("id"))
            if language_setting:
                box.append(_builtin_language_dropdown(
                    language_setting, self._on_addons_changed,
                    # The list shows the secondary catalog as off until rebuilt.
                    on_secondary_enabled=lambda: GLib.idle_add(self._populate_installed_addons)))

            if has_cats:
                cat_toggle = Gtk.ToggleButton(label=_("Catalog"), valign=Gtk.Align.CENTER)
                cat_toggle.set_active(addon.get("catalogs_enabled", True))
                cat_toggle.set_tooltip_text(_("Enable/disable catalogs from this addon"))
                cat_toggle.add_css_class("flat")
                cat_toggle.connect("toggled", lambda btn, handler=on_cat_changed: handler(btn.get_active()))
                row_state["cat_toggle"] = cat_toggle
                box.append(cat_toggle)

            if has_streams:
                stream_toggle = Gtk.ToggleButton(label=_("Media"), valign=Gtk.Align.CENTER)
                stream_toggle.set_active(addon.get("streams_enabled", True))
                stream_toggle.set_tooltip_text(_("Enable/disable media streams from this addon"))
                stream_toggle.add_css_class("flat")
                stream_toggle.connect("toggled", lambda btn, handler=on_stream_changed: handler(btn.get_active()))
                row_state["stream_toggle"] = stream_toggle
                box.append(stream_toggle)

            enable_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
            enable_switch.set_active(addon.get("enabled", True))
            enable_switch.connect("notify::active", lambda sw, pspec, handler=on_enable_changed: handler(sw.get_active()))
            box.append(enable_switch)

            menu_btn = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER)
            menu_btn.add_css_class("flat")

            popover = Gtk.Popover()
            popover_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            popover.set_child(popover_box)
            menu_btn.set_popover(popover)

            if has_cats or has_streams:
                features_lbl = Gtk.Label(label=_("Addon Features"), xalign=0.0)
                features_lbl.add_css_class("dim-label")
                features_lbl.set_margin_top(4)
                features_lbl.set_margin_bottom(2)
                popover_box.append(features_lbl)

            if has_cats:
                cat_check = Gtk.CheckButton(label=_("Enable Catalogs"))
                cat_check.set_active(addon.get("catalogs_enabled", True))
                cat_check.connect("toggled", lambda btn, pop=popover, handler=on_cat_changed: (pop.popdown(), handler(btn.get_active())))
                row_state["cat_check"] = cat_check
                popover_box.append(cat_check)

            if has_streams:
                stream_check = Gtk.CheckButton(label=_("Enable Media / Streams"))
                stream_check.set_active(addon.get("streams_enabled", True))
                stream_check.connect("toggled", lambda btn, pop=popover, handler=on_stream_changed: (pop.popdown(), handler(btn.get_active())))
                row_state["stream_check"] = stream_check
                popover_box.append(stream_check)

            if has_cats or has_streams:
                sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                sep.set_margin_top(4)
                sep.set_margin_bottom(4)
                popover_box.append(sep)

            if addon.get("behaviorHints", {}).get("configurable", False) or "/configure" in manifest_url:
                config_btn = Gtk.Button(label=_("Configure"))
                config_btn.add_css_class("flat")
                def on_config(btn, m_url=manifest_url, pop=popover):
                    pop.popdown()
                    c_url = m_url.replace("/manifest.json", "/configure") if m_url.endswith("/manifest.json") else m_url
                    open_uri(c_url, self)
                config_btn.connect("clicked", on_config)
                popover_box.append(config_btn)

            if manifest_url:
                check_status_btn = Gtk.Button(label=_("Check Status"))
                check_status_btn.add_css_class("flat")
                def on_check_status(btn, m_url=manifest_url, lbl=status_label, pop=popover, aname=addon.get("name", "Unknown")):
                    pop.popdown()
                    self._probe_addon_status_async(m_url, lbl, aname, force_network=True)
                check_status_btn.connect("clicked", on_check_status)
                popover_box.append(check_status_btn)

            copy_btn = Gtk.Button(label=_("Copy URL"))
            copy_btn.add_css_class("flat")
            def on_copy(btn, m_url=manifest_url, pop=popover):
                pop.popdown()
                self.get_clipboard().set(m_url)
                self._show_toast(_("Copied URL to clipboard"))
            copy_btn.connect("clicked", on_copy)
            popover_box.append(copy_btn)

            if not str(manifest_url or "").startswith("builtin:") and addon.get("id") != "popcornbox.catalog":
                remove_btn = Gtk.Button(label=_("Delete"))
                remove_btn.add_css_class("flat")
                remove_btn.add_css_class("destructive-action")
                remove_btn.connect("clicked", lambda btn, a=addon, pop=popover: (pop.popdown(), self._remove_addon(a)))
                popover_box.append(remove_btn)

            box.append(menu_btn)

            row.add_suffix(box)
            self.addons_listbox.append(row)
            if scroll_to_url and manifest_url == scroll_to_url:
                target_row = row

        if target_row:
            # grab_focus() returns True on success, which would keep this idle
            # source alive and steal focus back on every tick, so the URL entry
            # could no longer be clicked after an install. Run it once.
            def _focus_once(row=target_row):
                row.grab_focus()
                return GLib.SOURCE_REMOVE
            GLib.idle_add(_focus_once)
        self.addons_listbox.invalidate_filter()

    def _load_addon_catalog(self, source):
        while self.addons_listbox.get_first_child() is not None:
            self.addons_listbox.remove(self.addons_listbox.get_first_child())
        self._addon_status_widgets = {}

        catalog_url = source.get("url")
        if not catalog_url:
            return

        if hasattr(self, "addon_catalog_status_label"):
            self.addon_catalog_status_label.set_visible(False)
        if hasattr(self, "addon_catalog_spinner"):
            self.addon_catalog_spinner.set_visible(True)
            self.addon_catalog_spinner.start()

        req_id = getattr(self, "_addon_catalog_req_id", 0) + 1
        self._addon_catalog_req_id = req_id

        def fetch():
            from . import api
            addons = api.fetch_addon_directory_catalog(catalog_url)
            def apply():
                if getattr(self, "_addon_catalog_req_id", 0) != req_id:
                    return False
                if hasattr(self, "addon_catalog_spinner"):
                    self.addon_catalog_spinner.stop()
                    self.addon_catalog_spinner.set_visible(False)
                if not addons:
                    if hasattr(self, "addon_catalog_status_label"):
                        self.addon_catalog_status_label.set_text(_("No addons found."))
                        self.addon_catalog_status_label.set_visible(True)
                    return False

                if hasattr(self, "addon_catalog_status_label"):
                    self.addon_catalog_status_label.set_visible(False)
                self._render_catalog_addons(addons)
                self.addons_listbox.invalidate_filter()
                return False
            GLib.idle_add(apply)

        threading.Thread(target=fetch, daemon=True).start()

    def _render_catalog_addons(self, addons):
        from . import database
        from .movie_widget import load_image_into_picture, load_remote_image
        installed_addons = database.get_addons()
        installed_urls = {a.get("manifest_url") for a in installed_addons if a.get("manifest_url")}
        installed_ids = {a.get("id") for a in installed_addons if a.get("id")}
        for item in addons:
            addon_id = item.get("id")
            transport_url = item.get("transport_url", "")
            is_installed = (transport_url in installed_urls) or (addon_id in installed_ids)

            row = Gtk.ListBoxRow()
            # ListBoxRow may otherwise allocate its child at natural width and
            # center it, causing each catalog entry's logo/text to shift based
            # on the length of its description.
            row.set_hexpand(True)
            row.set_halign(Gtk.Align.FILL)
            row._is_catalog_row = True
            row._addon_data = item
            row._addon_name = str(item.get("name", "")).lower()
            row._addon_desc = str(item.get("description", "")).lower()
            row._addon_types = [str(t).lower() for t in item.get("types", [])]
            row._addon_id = str(addon_id or "").lower()

            card_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            card_box.set_hexpand(True)
            card_box.set_halign(Gtk.Align.FILL)
            card_box.set_margin_top(10)
            card_box.set_margin_bottom(10)
            card_box.set_margin_start(14)
            card_box.set_margin_end(14)

            # Use the image itself as the fixed-width first column. A wrapper
            # around the image can grow to its natural width and shift the text
            # column differently for each addon.
            logo_url = item.get("logo")
            if logo_url:
                logo_widget = Gtk.Picture()
                logo_widget.set_size_request(56, 56)
                logo_widget.set_can_shrink(True)
                logo_widget.set_content_fit(Gtk.ContentFit.COVER)
                load_image_into_picture(logo_url, logo_widget, width=56, height=56, crop=True, is_priority=True)
            else:
                logo_widget = Gtk.Image(icon_name="application-x-addon-symbolic")
                logo_widget.set_pixel_size(32)
                logo_widget.set_size_request(56, 56)
            logo_widget.add_css_class("card")
            logo_widget.set_valign(Gtk.Align.CENTER)
            logo_widget.set_halign(Gtk.Align.CENTER)
            logo_widget.set_hexpand(False)
            logo_widget.set_vexpand(False)
            card_box.append(logo_widget)

            # Middle: Info
            mid_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            mid_box.set_hexpand(True)
            mid_box.set_valign(Gtk.Align.CENTER)

            title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_label = Gtk.Label(label=item.get("name", _("Unknown")), xalign=0)
            title_label.add_css_class("title-3")
            title_label.set_ellipsize(Pango.EllipsizeMode.END)
            title_box.append(title_label)

            ver = item.get("version")
            if ver:
                ver_label = Gtk.Label(label=f"v{ver}", xalign=0)
                ver_label.add_css_class("dim-label")
                ver_label.add_css_class("caption")
                title_box.append(ver_label)
            mid_box.append(title_box)

            types = item.get("types", [])
            if types:
                types_str = " · ".join(str(t).title() for t in types if t)
                type_label = Gtk.Label(label=types_str, xalign=0)
                type_label.add_css_class("dim-label")
                type_label.add_css_class("caption")
                mid_box.append(type_label)

            desc = item.get("description", "")
            if desc:
                desc_label = Gtk.Label(label=desc, xalign=0)
                desc_label.set_wrap(True)
                desc_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                desc_label.set_lines(2)
                desc_label.set_ellipsize(Pango.EllipsizeMode.END)
                desc_label.add_css_class("body")
                mid_box.append(desc_label)

            card_box.append(mid_box)

            # Right: Action Buttons
            btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            btn_box.set_valign(Gtk.Align.CENTER)
            self._update_catalog_row_buttons(row, item, btn_box, is_installed)
            card_box.append(btn_box)

            row.set_child(card_box)
            self.addons_listbox.append(row)

    def _update_catalog_row_buttons(self, row, addon_data, action_box, is_installed):
        while action_box.get_first_child() is not None:
            action_box.remove(action_box.get_first_child())

        transport_url = addon_data.get("transport_url", "")
        configurable = addon_data.get("configurable", False) or "/configure" in transport_url

        if is_installed:
            if configurable:
                cfg_btn = Gtk.Button(label=_("Configure"))
                cfg_btn.add_css_class("flat")
                def on_cfg(b, url=transport_url):
                    c_url = url.replace("/manifest.json", "/configure") if url.endswith("/manifest.json") else url
                    open_uri(c_url, self)
                cfg_btn.connect("clicked", on_cfg)
                action_box.append(cfg_btn)

            uninst_btn = Gtk.Button(label=_("Uninstall"))
            uninst_btn.add_css_class("destructive-action")
            uninst_btn.connect("clicked", lambda b: self._uninstall_catalog_addon(addon_data, row, uninst_btn, action_box))
            action_box.append(uninst_btn)
        else:
            inst_btn = Gtk.Button(label=_("Install"))
            inst_btn.add_css_class("suggested-action")
            inst_btn.connect("clicked", lambda b: self._install_catalog_addon(addon_data, row, inst_btn, action_box))
            action_box.append(inst_btn)

            if configurable and addon_data.get("configuration_required", False):
                cfg_btn = Gtk.Button(label=_("Configure"))
                cfg_btn.add_css_class("flat")
                def on_cfg(b, url=transport_url):
                    c_url = url.replace("/manifest.json", "/configure") if url.endswith("/manifest.json") else url
                    open_uri(c_url, self)
                cfg_btn.connect("clicked", on_cfg)
                action_box.append(cfg_btn)

        share_btn = Gtk.Button(label=_("Share addon"))
        share_btn.add_css_class("flat")
        def on_share(b, url=transport_url):
            self.get_clipboard().set(url)
            self._show_toast(_("Copied addon URL to clipboard"))
        share_btn.connect("clicked", on_share)
        action_box.append(share_btn)

    def _install_catalog_addon(self, addon_data, row, install_btn, action_box):
        install_btn.set_sensitive(False)
        manifest = dict(addon_data.get("manifest") or {})
        transport_url = addon_data.get("transport_url") or manifest.get("manifest_url")
        manifest["manifest_url"] = transport_url
        if not manifest.get("id"):
            manifest["id"] = addon_data.get("id")
        addon_name = manifest.get("name") or manifest.get("id") or "Addon"

        from . import database, api
        database.add_addon(manifest)
        if transport_url:
            api.set_addon_online_status(transport_url, True)
            api.reset_addon_session_status(transport_url)

        self._show_toast(_("Installed addon: {name}").format(name=addon_name))
        self._on_addons_changed()
        self._update_catalog_row_buttons(row, addon_data, action_box, is_installed=True)

    def _uninstall_catalog_addon(self, addon_data, row, uninstall_btn, action_box):
        uninstall_btn.set_sensitive(False)
        addon_id = addon_data.get("id")
        transport_url = addon_data.get("transport_url")
        addon_name = addon_data.get("name") or addon_id or "Addon"

        from . import database, api
        database.remove_addon(addon_id=addon_id, manifest_url=transport_url)
        if transport_url:
            with api._ADDON_ONLINE_LOCK:
                api._ADDON_ONLINE_STATUS.pop(transport_url, None)
                api._ADDON_SESSION_FAILURES.pop(transport_url, None)
                api._ADDON_SESSION_BLOCKED.discard(transport_url)

        self._show_toast(_("Uninstalled addon: {name}").format(name=addon_name))
        self._on_addons_changed()
        self._update_catalog_row_buttons(row, addon_data, action_box, is_installed=False)

    def _add_addon(self, *args):
        raw_url = self.addon_url_entry.get_text()
        url = self._normalize_addon_url(raw_url)
        if not url: return
        from . import database, api
        
        self.addon_url_entry.set_text("")
        self._show_toast(_("Installing addon..."))

        def fetch_and_add():
            try:
                # Force a fresh fetch but let the shared cache store it, so the
                # status check that follows does not hit the addon again.
                manifest = api._get_cached_request(url, max_age_hours=0, timeout=8.0)
                if not isinstance(manifest, dict):
                    raise ValueError("Invalid manifest")
                manifest["manifest_url"] = url
                if not manifest.get("id"):
                    addon_id = urllib.parse.urlparse(url).netloc
                    manifest["id"] = f"custom.{addon_id}"
                addon_name = manifest.get("name") or manifest.get("id")
                database.add_addon(manifest)
                api.set_addon_online_status(url, True)
                api.reset_addon_session_status(url)

                def on_success():
                    is_catalog_addon = bool(manifest.get("addonCatalogs") or "addon_catalog" in manifest.get("resources", []))
                    if is_catalog_addon:
                        self._update_addon_catalog_dropdown(select_id=manifest.get("id"))
                        if hasattr(self, "addon_catalog_dropdown"):
                            self._on_addon_catalog_selected(self.addon_catalog_dropdown, None)
                    else:
                        # Show the installed list so the new row is visible even
                        # when the user added it while browsing a directory.
                        self._select_installed_addon_view()
                        self._populate_addons(scroll_to_url=url)
                    self._on_addons_changed()
                    self._show_toast(_("Installed addon: {name}").format(name=addon_name))
                GLib.idle_add(on_success)
            except Exception as e:
                logger.error(f"Failed to add addon: {e}")
                def show_force_add_dialog():
                    dialog = Adw.MessageDialog(
                        heading=_("Addon is Offline"),
                        body=_("Failed to connect to the addon or invalid manifest. Do you want to force add it anyway?"),
                        transient_for=self
                    )
                    dialog.add_response("cancel", _("Cancel"))
                    dialog.add_response("add", _("Force Add"))
                    dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
                    
                    def on_response(dlg, response):
                        if response == "add":
                            parsed_netloc = urllib.parse.urlparse(url).netloc or url.replace("https://", "").replace("http://", "").split("/")[0]
                            addon_id = parsed_netloc
                            manifest = {
                                "id": f"offline.{addon_id}",
                                "name": addon_id,
                                "description": _("Offline addon (Forced addition)"),
                                "manifest_url": url,
                                "types": ["movie", "series", "anime", "tv", "other"],
                                "catalogs": [],
                                "resources": ["stream", "meta", "catalog"]
                            }
                            database.add_addon(manifest)
                            self._populate_addons(scroll_to_url=url)
                            self._on_addons_changed()
                            self._show_toast(_("Added addon: {name}").format(name=addon_id))
                    dialog.connect("response", on_response)
                    dialog.present()
                GLib.idle_add(show_force_add_dialog)
                
        threading.Thread(target=fetch_and_add, daemon=True).start()
        
    def _remove_addon(self, addon):
        from . import database, api
        addon_id = addon.get("id")
        manifest_url = addon.get("manifest_url")
        addon_name = addon.get("name") or addon_id or "Addon"
        if addon_id or manifest_url:
            database.remove_addon(addon_id=addon_id, manifest_url=manifest_url)
            if manifest_url:
                with api._ADDON_ONLINE_LOCK:
                    api._ADDON_ONLINE_STATUS.pop(manifest_url, None)
                    api._ADDON_SESSION_FAILURES.pop(manifest_url, None)
                    api._ADDON_SESSION_BLOCKED.discard(manifest_url)
            self._update_addon_catalog_dropdown()
            self._populate_addons()
            self._on_addons_changed()
            self._show_toast(_("Removed addon: {name}").format(name=addon_name))

    def _addon_filter_func(self, row):
        search_text = ""
        search_entry = getattr(self, "addon_search_entry", None)
        if search_entry and hasattr(search_entry, "get_text"):
            search_text = search_entry.get_text().strip().lower()
        if not search_text:
            url_entry = getattr(self, "addon_url_entry", None)
            if url_entry and hasattr(url_entry, "get_text"):
                t = url_entry.get_text().strip().lower()
                if not t.startswith("http"):
                    search_text = t

        selected_type = "all"
        if hasattr(self, "addon_type_dropdown") and self.addon_type_dropdown and hasattr(self, "_addon_types_list"):
            sel_idx = self.addon_type_dropdown.get_selected()
            if 0 <= sel_idx < len(self._addon_types_list):
                selected_type = self._addon_types_list[sel_idx][0]

        if getattr(row, "_is_catalog_row", False):
            if search_text:
                name = getattr(row, "_addon_name", "")
                desc = getattr(row, "_addon_desc", "")
                aid = getattr(row, "_addon_id", "")
                types = getattr(row, "_addon_types", [])
                if not (search_text in name or search_text in desc or search_text in aid or any(search_text in t for t in types)):
                    return False

            if selected_type != "all":
                types = getattr(row, "_addon_types", [])
                data = getattr(row, "_addon_data", {})
                res = [str(r).lower() for r in (data.get("resources") or []) if isinstance(r, str)]
                if selected_type == "movie":
                    return any("movie" in t for t in types)
                elif selected_type == "series":
                    return any(t in ["series", "tv"] for t in types)
                elif selected_type == "anime":
                    return any("anime" in t for t in types) or "anime" in getattr(row, "_addon_name", "") or "anime" in getattr(row, "_addon_desc", "")
                elif selected_type == "subtitles":
                    return "subtitles" in res or any("sub" in t for t in types) or "subtitle" in getattr(row, "_addon_name", "")
                elif selected_type == "other":
                    is_standard = any("movie" in t or "series" in t or "anime" in t or "tv" in t for t in types) or "subtitles" in res
                    return not is_standard
            return True
        else:
            if not search_text:
                return True
            title = row.get_title().lower() if hasattr(row, "get_title") and row.get_title() else ""
            subtitle = row.get_subtitle().lower() if hasattr(row, "get_subtitle") and row.get_subtitle() else ""
            return search_text in title or search_text in subtitle
