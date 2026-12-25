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
from gi.repository import Adw, GLib, Gtk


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


def _configure_url(manifest_url):
    """An addon's configuration page: /configure in place of /manifest.json."""
    if manifest_url.endswith("/manifest.json"):
        return manifest_url[:-len("/manifest.json")] + "/configure"
    return manifest_url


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
        from . import api, custom_plugins, plugins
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
        try:
            for c in custom_plugins.get_catalogs("all"):
                supported_types.add(str(c.get("type") or "movie").strip().lower())
                if c.get("is_anime"):
                    supported_types.add("anime")
        except Exception as e:
            logger.debug(f"Unable to list custom plugin media types: {e}")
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
        stack = getattr(self, "plugins_sub_stack", None)
        if stack is None or getattr(self, "addons_listbox", None) is not None:
            return
        from . import plugin_page_parts as parts

        more = parts.MenuButton(lambda: [(_("Import Addons"), lambda _w: self._import_addons()),
                                         (_("Export Addons"), lambda _w: self._export_addons())])
        page = parts.PluginPage("application-x-addon-symbolic", _("Stremio Addons"),
                                _("Addons bring catalogs, streams and subtitles from the web into PopcornBox."),
                                more)
        self.addon_add_bar = parts.AddBar(_("Paste Stremio addon manifest URL to install..."),
                                          lambda _e: self._add_addon(), _("Install"))
        self.addon_url_entry = self.addon_add_bar.entry
        page.add_bar(self.addon_add_bar)

        self._addon_types_list = [
            ("all", _("All")),
            ("movie", _("Movies")),
            ("series", _("Series")),
            ("anime", _("Anime")),
            ("subtitles", _("Subtitles")),
            ("other", _("Other")),
        ]
        self.addon_view_toggle = Adw.ToggleGroup(valign=Gtk.Align.CENTER)
        self.addon_view_toggle.add_css_class("round")
        for name, label in (("installed", _("Installed")), ("discover", _("Discover"))):
            self.addon_view_toggle.add(Adw.Toggle(name=name, label=label))
        self.addon_view_toggle.set_active_name("installed")
        self.addon_catalog_dropdown = Gtk.DropDown(valign=Gtk.Align.CENTER, visible=False)
        self.addon_type_dropdown = Gtk.DropDown(model=Gtk.StringList.new([label for _t, label in self._addon_types_list]),
                                                valign=Gtk.Align.CENTER, visible=False)
        self.addon_search_entry = Gtk.SearchEntry(placeholder_text=_("Search addons..."), hexpand=True,
                                                  valign=Gtk.Align.CENTER)
        controls = Gtk.Box(spacing=8)
        for widget in (self.addon_view_toggle, self.addon_search_entry, self.addon_catalog_dropdown,
                       self.addon_type_dropdown):
            controls.append(widget)
        page.append(controls)

        self.addon_catalog_spinner = Adw.Spinner(halign=Gtk.Align.CENTER, width_request=32, height_request=32,
                                                 margin_top=36, margin_bottom=36, visible=False)
        self.addon_catalog_status_label = Gtk.Label(halign=Gtk.Align.CENTER, margin_top=36, margin_bottom=36,
                                                    visible=False)
        self.addon_catalog_status_label.add_css_class("dim-label")
        self.addon_catalog_status_label.add_css_class("title-4")
        self.addons_listbox = parts.list_box(_("No addons found."), "")
        page.append(self.addon_catalog_spinner)
        page.append(self.addon_catalog_status_label)
        page.append(self.addons_listbox)

        refilter = parts.filter_list(self.addons_listbox, self._addon_filter_func, self._addon_filtering)
        self.addon_type_dropdown.connect("notify::selected", refilter)
        self.addon_search_entry.connect("search-changed", refilter)
        self.addon_view_toggle.connect("notify::active-name", self._on_addon_view_changed)
        self._addon_catalog_sources = []
        self._update_addon_catalog_dropdown()
        self.addon_catalog_dropdown.connect("notify::selected", self._on_addon_catalog_selected)
        stack.add_titled_with_icon(page, "addons", _("Stremio Addons"), "application-x-addon-symbolic")

    def _addon_browsing(self):
        toggle = getattr(self, "addon_view_toggle", None)
        return toggle is not None and toggle.get_active_name() == "discover"

    def _on_addon_view_changed(self, toggle, _pspec):
        browsing = toggle.get_active_name() == "discover"
        self.addon_catalog_dropdown.set_visible(browsing and len(self._addon_catalog_sources) > 1)
        self.addon_type_dropdown.set_visible(browsing)
        self._populate_addons()


    def _update_addon_catalog_dropdown(self, select_id=None):
        """The addon directories (Official Addons, and those installed addons
        offer) in the Discover view's dropdown. ``select_id`` switches to Discover."""
        dropdown = getattr(self, "addon_catalog_dropdown", None)
        if dropdown is None:
            return
        from . import api
        prev_id = select_id
        sources = getattr(self, "_addon_catalog_sources", None) or []
        if not prev_id and 0 <= dropdown.get_selected() < len(sources):
            prev_id = sources[dropdown.get_selected()].get("id")
        self._addon_catalog_sources = [s for s in api.get_addon_directory_catalogs() if not s.get("is_installed_view")]
        names = [i18n.known_name(s.get("name", "Unknown")) for s in self._addon_catalog_sources]
        target = next((i for i, s in enumerate(self._addon_catalog_sources) if prev_id and s.get("id") == prev_id), 0)
        self._updating_addon_catalog_dropdown = True
        try:
            dropdown.set_model(Gtk.StringList.new(names))
            if names:
                dropdown.set_selected(target)
        finally:
            self._updating_addon_catalog_dropdown = False
        if select_id and getattr(self, "addon_view_toggle", None) is not None:
            self.addon_view_toggle.set_active_name("discover")
        elif getattr(self, "addon_view_toggle", None) is not None:
            dropdown.set_visible(self._addon_browsing() and len(names) > 1)


    def _on_addon_catalog_selected(self, dropdown, pspec):
        if getattr(self, "_updating_addon_catalog_dropdown", False) or not self._addon_browsing():
            return
        selected = dropdown.get_selected()
        if 0 <= selected < len(getattr(self, "_addon_catalog_sources", [])):
            self._load_addon_catalog(self._addon_catalog_sources[selected])


    def _populate_addons(self, scroll_to_url=None):
        debug_log("_populate_addons START")
        dropdown = getattr(self, "addon_catalog_dropdown", None)
        if dropdown is None or not self._addon_browsing():
            self._populate_installed_addons(scroll_to_url=scroll_to_url)
            return
        self._update_addon_catalog_dropdown()
        selected = dropdown.get_selected()
        if 0 <= selected < len(self._addon_catalog_sources):
            self._load_addon_catalog(self._addon_catalog_sources[selected])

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
        """Say nothing while an addon works; name the problem when it doesn't."""
        try:
            for kind in ("warning", "error"):
                status_label.remove_css_class(f"plugin-chip-{kind}")
            if is_on in ("cooldown", "cooling"):
                status_label.set_label("●")
                status_label.add_css_class("plugin-chip-warning")
            elif is_on:
                status_label.set_label("")
            else:
                status_label.set_label(_("Offline"))
                status_label.add_css_class("plugin-chip-error")
            status_label.set_visible(bool(status_label.get_label()))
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
        toggle = getattr(self, "addon_view_toggle", None)
        if toggle is not None and toggle.get_active_name() != "installed":
            toggle.set_active_name("installed")


    def _populate_installed_addons(self, scroll_to_url=None):
        debug_log("_populate_installed_addons START")
        from . import database
        from . import plugin_page_parts as parts
        # A directory still loading must not add its rows to this list.
        self._addon_catalog_req_id = getattr(self, "_addon_catalog_req_id", 0) + 1
        self.addon_catalog_spinner.set_visible(False)
        self.addon_catalog_status_label.set_visible(False)
        self.addons_listbox.set_visible(True)
        parts.clear(self.addons_listbox)

        addons = sorted(database.get_addons(), key=lambda a: (
            0 if a.get("id") == "popcornbox.catalog" else
            1 if a.get("id") == "popcornbox.hindi" else
            2 if "cinemeta" in str(a.get("id", "")).lower() else 3))
        debug_log(f"_populate_installed_addons DB returned {len(addons)} addons")
        self._addon_status_widgets = {}
        target_row = None
        for addon in addons:
            row = self._installed_addon_row(addon)
            self.addons_listbox.append(row)
            if scroll_to_url and addon.get("manifest_url") == scroll_to_url:
                target_row = row

        if target_row:
            # grab_focus() returns True on success, which would keep this idle
            # source alive and steal focus back on every tick. Run it once.
            def _focus_once(row=target_row):
                row.grab_focus()
                return GLib.SOURCE_REMOVE
            GLib.idle_add(_focus_once)
        self.addons_listbox.invalidate_filter()

    def _installed_addon_row(self, addon):
        from . import database, api
        from . import plugin_page_parts as parts
        # Capabilities come from the manifest, not from health/toggle state:
        # a disabled or offline addon must still expose its toggles.
        has_cats = bool(addon.get("catalogs")) or api.addon_declares_resource(addon, "catalog")
        has_streams = api.addon_declares_resource(addon, "stream")
        has_subtitles = api.addon_declares_resource(addon, "subtitles")
        manifest_url = addon.get("manifest_url", "")
        builtin = str(manifest_url or "").startswith("builtin:")
        name = addon.get("name") or "Unknown"
        secondary = addon.get("id") == tmdb_languages.SECONDARY_ADDON_ID
        if secondary:
            name = tmdb_languages.secondary_addon_name()

        def subtitle():
            tags = []
            if has_cats and not addon.get("catalogs_enabled", True):
                tags.append(_("Catalogs disabled"))
            if has_streams and not addon.get("streams_enabled", True):
                tags.append(_("Media disabled"))
            kinds = list(addon.get("types") or [])
            if has_subtitles and not has_streams and not has_cats:
                kinds = ["subtitles"]
            return parts.summary(i18n.display(addon.get("description", "") or ""),
                                 parts.media_types_text(kinds), *tags)

        status = parts.chip("")
        status.set_visible(False)
        if builtin:
            pass
        elif manifest_url:
            self._addon_status_widgets[manifest_url] = status
            self._probe_addon_status_async(manifest_url, status, name)
        else:
            self._apply_addon_status(status, False, _("Offline"))

        switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=addon.get("enabled", True))
        language_setting = _LANGUAGE_SETTINGS.get(addon.get("id"))
        language = None
        if language_setting:
            def language_changed():
                if secondary:
                    row.set_title(GLib.markup_escape_text(tmdb_languages.secondary_addon_name()))
                self._on_addons_changed()

            language = _builtin_language_dropdown(
                language_setting, language_changed,
                # The list shows the secondary catalog as off until rebuilt.
                on_secondary_enabled=lambda: GLib.idle_add(self._populate_installed_addons))

        row = parts.row(name, subtitle(), language, status, switch, logo=addon.get("logo"))
        row._is_catalog_row = False

        def set_part(key, active, store):
            addon[key] = bool(active)
            store(addon.get("id"), active, manifest_url=manifest_url)
            if active and manifest_url:
                # Turning something on is an explicit retry: drop a stale
                # offline verdict so it is usable immediately.
                api.set_addon_online_status(manifest_url, True)
            row.set_subtitle(subtitle())
            self._on_addons_changed()

        switch.connect("notify::active", lambda sw, _p: set_part("enabled", sw.get_active(), database.set_addon_enabled))

        def items():
            out = []
            if has_cats:
                out.append((_("Enable Catalogs"), lambda w: set_part(
                    "catalogs_enabled", w.get_active(), database.set_addon_catalogs_enabled),
                    addon.get("catalogs_enabled", True)))
            if has_streams:
                out.append((_("Enable Media / Streams"), lambda w: set_part(
                    "streams_enabled", w.get_active(), database.set_addon_streams_enabled),
                    addon.get("streams_enabled", True)))
            out.append(None)
            if addon.get("behaviorHints", {}).get("configurable", False) or "/configure" in manifest_url:
                out.append((_("Configure"), lambda _w: open_uri(_configure_url(manifest_url), self)))
            if manifest_url and not builtin:
                out.append((_("Check Status"), lambda _w: self._probe_addon_status_async(
                    manifest_url, status, name, force_network=True)))
                out.append((_("Copy URL"), lambda _w: self._copy_to_clipboard(manifest_url, _("Copied URL to clipboard"))))
            if not builtin and addon.get("id") != "popcornbox.catalog":
                out += [None, (_("Delete"), lambda _w: self._remove_addon(addon), "destructive")]
            return out

        row.add_suffix(parts.MenuButton(items))
        return row


    def _load_addon_catalog(self, source):
        from . import plugin_page_parts as parts
        parts.clear(self.addons_listbox)
        self._addon_status_widgets = {}
        catalog_url = source.get("url")
        if not catalog_url:
            return
        self.addon_catalog_status_label.set_visible(False)
        self.addons_listbox.set_visible(False)
        self.addon_catalog_spinner.set_visible(True)
        req_id = getattr(self, "_addon_catalog_req_id", 0) + 1
        self._addon_catalog_req_id = req_id

        def fetch():
            from . import api
            addons = api.fetch_addon_directory_catalog(catalog_url)

            def apply():
                if getattr(self, "_addon_catalog_req_id", 0) != req_id:
                    return False
                self.addon_catalog_spinner.set_visible(False)
                if not addons:
                    self.addon_catalog_status_label.set_text(_("No addons found."))
                    self.addon_catalog_status_label.set_visible(True)
                    return False
                self.addons_listbox.set_visible(True)
                self._render_catalog_addons(addons)
                self.addons_listbox.invalidate_filter()
                return False
            GLib.idle_add(apply)

        threading.Thread(target=fetch, daemon=True).start()


    def _render_catalog_addons(self, addons):
        from . import database
        from . import plugin_page_parts as parts
        installed_addons = database.get_addons()
        installed_urls = {a.get("manifest_url") for a in installed_addons if a.get("manifest_url")}
        installed_ids = {a.get("id") for a in installed_addons if a.get("id")}
        for item in addons:
            addon_id = item.get("id")
            is_installed = (item.get("transport_url", "") in installed_urls) or (addon_id in installed_ids)
            action_box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
            row = parts.row(item.get("name") or _("Unknown"),
                            parts.summary(i18n.display(item.get("description", "") or ""),
                                          parts.media_types_text(item.get("types")),
                                          f"v{item['version']}" if item.get("version") else ""),
                            action_box, logo=item.get("logo"))
            row._is_catalog_row = True
            row._addon_data = item
            row._addon_name = str(item.get("name", "")).lower()
            row._addon_desc = str(item.get("description", "")).lower()
            row._addon_types = [str(t).lower() for t in item.get("types", [])]
            row._addon_id = str(addon_id or "").lower()
            self._update_catalog_row_buttons(row, item, action_box, is_installed)
            self.addons_listbox.append(row)


    def _update_catalog_row_buttons(self, row, addon_data, action_box, is_installed):
        from . import plugin_page_parts as parts
        while action_box.get_first_child() is not None:
            action_box.remove(action_box.get_first_child())
        url = addon_data.get("transport_url", "")
        configurable = addon_data.get("configurable", False) or "/configure" in url
        if is_installed:
            action_box.append(parts.chip(_("Installed"), "success"))
        else:
            install = Gtk.Button(label=_("Install"), valign=Gtk.Align.CENTER)
            install.add_css_class("suggested-action")
            install.connect("clicked", lambda b: self._install_catalog_addon(addon_data, row, b, action_box))
            action_box.append(install)

        def items():
            out = []
            if configurable and (is_installed or addon_data.get("configuration_required", False)):
                out.append((_("Configure"), lambda _w: open_uri(_configure_url(url), self)))
            out.append((_("Share addon"), lambda _w: self._copy_to_clipboard(url, _("Copied addon URL to clipboard"))))
            if is_installed:
                out += [None, (_("Uninstall"), lambda w: self._uninstall_catalog_addon(addon_data, row, w, action_box),
                               "destructive")]
            return out

        action_box.append(parts.MenuButton(items))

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

        self.addon_url_entry.set_sensitive(False)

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
                    self.addon_url_entry.set_sensitive(True)
                    self.addon_url_entry.set_text("")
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
                    self.addon_url_entry.set_sensitive(True)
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

    def _addon_filtering(self):
        """True while a search or a type filter can hide addons."""
        if self.addon_search_entry.get_text().strip():
            return True
        types = getattr(self, "_addon_types_list", None) or []
        sel = self.addon_type_dropdown.get_selected()
        return self._addon_browsing() and 0 <= sel < len(types) and types[sel][0] != "all"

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
