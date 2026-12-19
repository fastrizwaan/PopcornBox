# window_menus.py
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

"""Category menu models for the Home, Movies, Series and Anime buttons."""

import re
import gi
from gettext import gettext as _
import hashlib
from .utils import (
    logger,
    debug_log,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Gio, GLib


class CategoryMenusMixin:
    """Category menu models for the Home, Movies, Series and Anime buttons."""

    def _clean_cat_name(self, cat, addon_name, media_type):
        raw_name = cat.get("catalog_name") or cat.get("catalog_id") or "Catalog"
        display_name = cat.get("display_name") or ""
        
        name = display_name if display_name else raw_name
        if addon_name and name.lower().startswith(addon_name.lower()):
            name = name[len(addon_name):].lstrip(" -|:·")
        if name.lower() in ['tpbctlg-movies', 'tpbctlg-series']:
            name = 'Popular'
            
        words = []
        if media_type == "movie":
            words = ["Movies", "Movie"]
        elif media_type == "series":
            words = ["Series", "TV Shows", "TV Show", "TV"]
        elif media_type == "anime":
            words = ["Anime"]
            
        for w in words:
            name = re.sub(rf'\b{w}\b\s*[·\-:]*\s*', '', name, flags=re.IGNORECASE)
            name = re.sub(rf'\s*[·\-:]*\s*\b{w}\b', '', name, flags=re.IGNORECASE)
            
        name = name.strip(" -|:·")
        if not name:
            cat_id = cat.get("catalog_id", "")
            if cat_id and cat_id.lower() not in ["top", "movie", "series", "anime"]:
                name = cat_id.title()
            else:
                name = (cat.get("catalog_name") or "Main").title()
        return name

    def _prepare_menu_data(self, media_type):
        from . import api
        catalogs = api.get_available_catalogs(media_type)
        
        addons_map = {}
        for cat in catalogs:
            addon_name = cat.get("addon_name") or "Addon"
            m_url = cat.get("manifest_url") or ""
            if not m_url or not api.is_addon_online(m_url):
                continue
            key = (addon_name, m_url)
            if key not in addons_map:
                addons_map[key] = []
            addons_map[key].append(cat)
        result_addons = []

        for (addon_name, m_url), addon_cats in addons_map.items():
            addon_cat_items = []
            for cat in addon_cats:
                cat_id = cat.get("catalog_id", "")
                clean_name = self._clean_cat_name(cat, addon_name, media_type)
                target_str = f"{media_type}|{m_url}|{cat_id}|All"
                addon_cat_items.append({
                    "name": clean_name,
                    "target": target_str,
                    "cat_id": cat_id,
                })
            result_addons.append((addon_name, m_url, addon_cat_items))

        def menu_addon_sort_key(item):
            name = str(item[0]).lower()
            if 'popcorn' in name or 'tmdb' in name or 'movie database' in name: return 0
            if 'kitsu' in name or 'animestream' in name or 'onlyanimes' in name or 'anime' in name: return 1
            if 'cinemeta' in name: return 2
            if 'iptv' in name or 'channel' in name: return 8
            return 5
        result_addons.sort(key=menu_addon_sort_key)
            
        return result_addons

    def _build_addon_submenu(self, addon_name, m_url, media_type, addon_cat_items):
        """Build a single addon's Gio.Menu from its prepared data. Runs in background thread."""
        addon_menu = Gio.Menu.new()
        
        # 1. Top item: All catalogs from this addon (e.g. "★ All Cinemeta Movies")
        m_label = "Movies" if media_type == "movie" else ("Series" if media_type == "series" else ("Anime" if media_type == "anime" else media_type.title()))
        all_addon_item = Gio.MenuItem.new(f"★ All {addon_name} {m_label}", None)
        target_str = f"{media_type}|{m_url}|{addon_name}"
        all_addon_item.set_action_and_target_value("win.select-addon-discover", GLib.Variant("s", target_str))
        addon_menu.append_item(all_addon_item)

        # 2. Direct catalog items (genres are selected cleanly via header genre_dropdown in grid view)
        for cat_data in addon_cat_items:
            item = Gio.MenuItem.new(cat_data["name"], None)
            item.set_action_and_target_value("win.select-catalog-genre", GLib.Variant("s", cat_data["target"]))
            addon_menu.append_item(item)
            
        return addon_menu

    def _prepare_discover_catalog_data(self):
        """Prepare list of (addon_name, manifest_url) for addons with browsable catalogs. Runs in background thread."""
        from . import database, api
        addons = database.get_addons()

        def addon_sort_key(addon):
            name = addon.get('name', '').lower()
            if 'popcorn' in name or 'tmdb' in name or 'movie database' in name: return 0
            if 'kitsu' in name or 'animestream' in name or 'onlyanimes' in name or 'anime' in name: return 1
            if 'cinemeta' in name: return 2
            if 'iptv' in name or 'channel' in name: return 8
            return 5

        sorted_addons = sorted([a for a in addons if a.get('enabled', True)], key=addon_sort_key)
        result_addons = []
        seen_urls = set()
        for addon in sorted_addons:
            addon_name = addon.get('name', 'Addon')
            m_url = addon.get('manifest_url', '')
            if not m_url or m_url in seen_urls:
                continue
            if m_url.startswith('builtin:'):
                continue
            if not api.is_addon_online(m_url):
                continue
            if not api.has_catalog_resource(addon):
                continue
            cats = api.get_addon_catalogs(addon, cache_only=False)
            if not any(api.is_catalog_browsable(c) for c in (cats or [])):
                continue
            seen_urls.add(m_url)
            result_addons.append((addon_name, m_url))
        from . import tmdb_helper
        popcorn_addon = next((a for a in addons if a.get("id") == tmdb_helper.TMDB_BUILTIN_ADDON_ID or a.get("manifest_url") == tmdb_helper.TMDB_BUILTIN_MANIFEST_URL), None)
        popcorn_enabled = bool(
            popcorn_addon
            and popcorn_addon.get("enabled", True)
            and popcorn_addon.get("catalogs_enabled", True)
        )
        if tmdb_helper.builtin_catalogs_enabled(addons, tmdb_helper.TMDB_HINDI_ADDON_ID, tmdb_helper.TMDB_HINDI_MANIFEST_URL):
            result_addons.insert(0, (tmdb_helper.TMDB_SECONDARY_ADDON_NAME, tmdb_helper.TMDB_HINDI_MANIFEST_URL))
        if popcorn_enabled:
            result_addons.insert(0, ("PopcornBox Catalog", tmdb_helper.TMDB_BUILTIN_MANIFEST_URL))
        return result_addons

    def _build_discover_menu(self, catalog_addons=None):
        """Construct the Gio.Menu model for Discover button."""
        if not hasattr(self, "media_type_keys") or not self.media_type_keys:
            return None
            
        menu = Gio.Menu.new()
        
        # 1. All Types (default)
        all_item = Gio.MenuItem.new(_("All Types"), None)
        all_item.set_action_and_target_value("win.select-discover-type", GLib.Variant("s", "all"))
        menu.append_item(all_item)
        
        # 2. Submenu: Catalog (placed directly below All Types)
        catalog_menu = Gio.Menu.new()
        if catalog_addons:
            for addon_name, m_url in catalog_addons:
                cat_item = Gio.MenuItem.new(addon_name, None)
                target_str = f"all|{m_url}|{addon_name}"
                cat_item.set_action_and_target_value("win.select-addon-discover", GLib.Variant("s", target_str))
                catalog_menu.append_item(cat_item)
        else:
            placeholder_item = Gio.MenuItem.new(_("★ All Catalogs"), None)
            placeholder_item.set_action_and_target_value("win.select-discover-type", GLib.Variant("s", "all"))
            catalog_menu.append_item(placeholder_item)

        cat_sub_item = Gio.MenuItem.new_submenu(_("Catalog"), catalog_menu)
        menu.append_item(cat_sub_item)
        
        # 3. Media types (Movies, Series, TV Channels, Anime, ...)
        for key, label in zip(getattr(self, "media_type_keys", []), getattr(self, "media_type_labels", [])):
            if key == "all":
                continue
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("win.select-discover-type", GLib.Variant("s", key))
            menu.append_item(item)
            
        return menu

    def _init_default_category_menus(self):
        """Immediately assign valid initial menu models and defer background full menu construction."""
        debug_log("_init_default_category_menus START")
        btn = getattr(self, "home_active_btn", None)
        if btn and btn.get_menu_model() is None:
            menu = Gio.Menu.new()
            top_item = Gio.MenuItem.new(_("★ Home"), None)
            top_item.set_action_and_target_value("win.switch-to-home", None)
            menu.append_item(top_item)
            unique_item = Gio.MenuItem.new(_("Unique View"), "win.toggle-unique")
            menu.append_item(unique_item)
            btn.set_menu_model(menu)
        btn = getattr(self, "discover_active_btn", None)
        if btn and hasattr(btn, "get_menu_model") and btn.get_menu_model() is None:
            initial_menu = self._build_discover_menu()
            if initial_menu and hasattr(btn, "set_menu_model"):
                btn.set_menu_model(initial_menu)
        for m_type, btn_name in [("movie", "movies_active_btn"), ("series", "series_active_btn"), ("anime", "anime_active_btn")]:
            btn = getattr(self, btn_name, None)
            if btn and btn.get_menu_model() is None:
                m_label = "Movies" if m_type == "movie" else ("Series" if m_type == "series" else "Anime")
                menu = Gio.Menu.new()
                top_item = Gio.MenuItem.new(f"★ All {m_label} (All Catalogs)", None)
                action_name = "win.switch-to-movies" if m_type == "movie" else ("win.switch-to-series" if m_type == "series" else "win.switch-to-anime")
                top_item.set_action_and_target_value(action_name, None)
                menu.append_item(top_item)
                btn.set_menu_model(menu)
        debug_log("_init_default_category_menus applied placeholder models, scheduling background full menu build")
        self._schedule_deferred_menu_build(500)

    def _build_full_menu_model(self, media_type, prepared_data):
        """Construct the complete Gio.Menu model in the background thread."""
        m_label = "Movies" if media_type == "movie" else ("Series" if media_type == "series" else ("Anime" if media_type == "anime" else media_type.title()))
        menu = Gio.Menu.new()
        
        top_item = Gio.MenuItem.new(f"★ All {m_label} (All Catalogs)", None)
        if media_type == "movie":
            top_item.set_action_and_target_value("win.switch-to-movies", None)
        elif media_type == "series":
            top_item.set_action_and_target_value("win.switch-to-series", None)
        elif media_type == "anime":
            top_item.set_action_and_target_value("win.switch-to-anime", None)
        menu.append_item(top_item)

        for addon_idx, (addon_name, m_url, addon_cat_items) in enumerate(prepared_data):
            try:
                addon_menu = self._build_addon_submenu(addon_name, m_url, media_type, addon_cat_items)
                addon_sub_item = Gio.MenuItem.new_submenu(addon_name, addon_menu)
                addon_h = hashlib.md5(f"{media_type}:{m_url}:{addon_name}:{addon_idx}".encode()).hexdigest()[:12]
                addon_sub_item.set_attribute_value("id", GLib.Variant("s", f"addon_{addon_h}"))
                menu.append_item(addon_sub_item)
            except Exception as e:
                logger.error(f"Error appending addon menu '{addon_name}': {e}")

        return menu

    def _ensure_all_menus_built(self):
        if getattr(self, "_menus_built", False):
            return
        cur_gen = getattr(self, "_menu_build_generation", 0) + 1
        self._menu_build_generation = cur_gen
        self._menus_building = True

        btn_map = {
            "movie": getattr(self, "movies_active_btn", None),
            "series": getattr(self, "series_active_btn", None),
        }
        disc_btn = getattr(self, "discover_active_btn", None)
        if disc_btn and hasattr(disc_btn, "set_menu_model"):
            btn_map["discover"] = disc_btn
        if getattr(self, "anime_supported", False):
            btn_map["anime"] = getattr(self, "anime_active_btn", None)

        media_types = [k for k in btn_map.keys() if btn_map.get(k)]
        debug_log(f"_ensure_all_menus_built (gen={cur_gen}) starting bg_prepare thread for media_types: {media_types}")

        def bg_prepare():
            try:
                debug_log(f"bg_prepare menus thread START (gen={cur_gen})")
                try:
                    from . import custom_plugins
                    # Loading happens on the custom plugin loader thread; wait for it.
                    custom_plugins.wait_for_custom_scrapers()
                except Exception:
                    pass
                built_menus = {}

                # 1. Discover menu with Catalog submenu
                if "discover" in media_types:
                    try:
                        cat_addons = self._prepare_discover_catalog_data()
                        built_menus["discover"] = self._build_discover_menu(catalog_addons=cat_addons)
                        debug_log(f"bg_prepare built Discover menu with {len(cat_addons)} catalog addons")
                    except Exception as e:
                        logger.error(f"Error preparing discover catalog menu data: {e}")
                        built_menus["discover"] = None

                # 2. Movie, Series, Anime category menus
                for m_type in ["movie", "series", "anime"]:
                    if m_type not in media_types:
                        continue
                    try:
                        data = self._prepare_menu_data(m_type)
                        built_menus[m_type] = self._build_full_menu_model(m_type, data)
                        debug_log(f"bg_prepare built full Gio.Menu model for {m_type} ({len(data)} online addons)")
                    except Exception as e:
                        logger.error(f"Error preparing menu data for {m_type}: {e}")
                        built_menus[m_type] = None

                def apply_all():
                    if getattr(self, "_menu_build_generation", 0) != cur_gen:
                        debug_log(f"apply_all menus discarded stale build (gen {cur_gen} vs {getattr(self, '_menu_build_generation', 0)})")
                        return False
                    debug_log("apply_all menus storing built models and smoothly attaching to buttons ahead of time")
                    self._built_menu_models = built_menus
                    self._menus_built = True
                    self._menus_building = False

                    # Smoothly attach built models to buttons across idle ticks BEFORE click
                    def attach_step(items):
                        if not items:
                            return False
                        m_type, btn = items.pop(0)
                        model = built_menus.get(m_type)
                        if btn and model:
                            if btn.get_active():
                                # If menu is currently popped up, update once closed to avoid disrupting user
                                def on_deactivate(b, pspec):
                                    if not b.get_active():
                                        b.disconnect_by_func(on_deactivate)
                                        b.set_menu_model(model)
                                btn.connect("notify::active", on_deactivate)
                            else:
                                btn.set_menu_model(model)
                        if items:
                            GLib.idle_add(lambda: attach_step(items))
                        return False

                    items_to_attach = [(mt, btn_map[mt]) for mt in media_types if btn_map.get(mt)]
                    GLib.idle_add(lambda: attach_step(items_to_attach))
                    debug_log("apply_all menus on main thread DONE")
                    return False

                GLib.idle_add(apply_all)
            except Exception as e:
                logger.error(f"Unexpected error in bg_prepare menus: {e}")
            finally:
                def reset_flag():
                    if getattr(self, "_menu_build_generation", 0) == cur_gen and not getattr(self, "_menus_built", False):
                        self._menus_building = False
                    return False
                GLib.idle_add(reset_flag)

        threading.Thread(target=bg_prepare, daemon=True).start()

    def _schedule_deferred_menu_build(self, delay_ms=500):
        if getattr(self, "_menu_build_scheduled", False) or getattr(self, "_menus_built", False):
            return
        self._menu_build_scheduled = True
        def run_build():
            self._menu_build_scheduled = False
            self._ensure_all_menus_built()
            return False
        GLib.timeout_add(delay_ms, run_build)
