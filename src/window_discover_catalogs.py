# window_discover_catalogs.py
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
    _strip_catalog_type_suffix,
    user_catalog_rankers,
)

"""The catalog list behind Home and Discover: which addon, plugin and TMDb rows show, in which order."""

import gi
from gettext import gettext as _
import time
from .utils import (
    logger,
    debug_log,
)
import collections
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import GLib
from . import app_prefs
from . import window_discover_filters
from .window_common import (
    HOME_ALLOWED_MEDIA_TYPES,
    HOME_EXCLUDED_MEDIA_TYPES,
)
from . import window_discover_dropdowns


class DiscoverCatalogListMixin:
    """The catalog list behind Home and Discover: which addon, plugin and TMDb rows show, in which order."""

    def _queue_discover_manifest_fetch(self, manifest_url):
        """Fetch an addon manifest's catalogs in the background for the addon view."""
        if not manifest_url:
            return
        inflight = getattr(self, "_discover_manifest_inflight", None)
        if inflight is None:
            inflight = self._discover_manifest_inflight = set()
        if manifest_url in inflight:
            return
        inflight.add(manifest_url)
        self._discover_manifest_pending = manifest_url

        def _fetch_worker():
            found = False
            try:
                from . import api, database
                for addon in database.get_addons():
                    if addon.get("manifest_url") == manifest_url:
                        found = bool(api.get_addon_catalogs(addon, cache_only=False))
                        break
            except Exception as e:
                logger.debug(f"Discover manifest fetch failed for {manifest_url}: {e}")

            def _apply():
                inflight.discard(manifest_url)
                if getattr(self, "_discover_manifest_pending", None) == manifest_url:
                    self._discover_manifest_pending = None
                try:
                    on_discover = (
                        hasattr(self, "library_stack")
                        and self.library_stack.get_visible_child_name() == "discover"
                    )
                except Exception:
                    on_discover = False
                if found and on_discover and getattr(self, "_current_discover_addon", None) == manifest_url:
                    self._refresh_discover_page(
                        filter_media_type=getattr(self, "_current_discover_type", "all") or "all",
                        filter_addon_url=manifest_url,
                        force_refresh=True,
                    )
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_fetch_worker, daemon=True, name="DiscoverManifestFetch").start()

    def _get_discover_catalog_list(self, filter_media_type=None, filter_addon_url=None, force_refresh=False, is_home=False):
        cur_sort = getattr(self, "current_sort", "Popular")
        if not isinstance(cur_sort, str):
            cur_sort = "Popular"
        cur_year = getattr(self, "current_year", None)
        if not isinstance(cur_year, (str, int)) or str(cur_year) in ("All Years", _("All Years"), "Year", _("Year"), "All"):
            cur_year = None
        cur_genre = getattr(self, "current_genre", None)
        if not isinstance(cur_genre, str) or cur_genre in ("All Genres", _("All Genres"), "Genre", _("Genre"), "All"):
            cur_genre = None
        cur_lang = getattr(self, "current_language", None)
        if not isinstance(cur_lang, str) or cur_lang in ("All Languages", _("All Languages"), "Language", _("Language"), "All"):
            cur_lang = None
        cur_country = getattr(self, "current_country", None)
        if not isinstance(cur_country, str) or cur_country in ("All Countries", _("All Countries"), "Country", _("Country"), "All"):
            cur_country = None
        cur_network = getattr(self, "current_network", None)
        if not isinstance(cur_network, str) or cur_network in ("All Networks", _("All Networks"), "Network", _("Network"), "All"):
            cur_network = None
        from . import plugins, custom_plugins
        if filter_addon_url:
            if str(filter_addon_url).startswith("nuvio://"):
                nuvio_catalogs = [
                    cat for cat in plugins.get_catalogs(filter_media_type or "all")
                    if str(cat.get("manifest_url") or "") == str(filter_addon_url)
                ]
            else:
                nuvio_catalogs = []
            custom_catalogs = [
                cat for cat in custom_plugins.get_catalogs(filter_media_type or "all")
                if str(cat.get("manifest_url") or "") == str(filter_addon_url)
            ]
        elif not is_home and app_prefs.get("discover_custom_plugin_catalogs"):
            # Preferences (on by default): All Catalogs browses custom plugins too.
            nuvio_catalogs = []
            custom_catalogs = list(custom_plugins.get_catalogs(filter_media_type or "all"))
        else:
            nuvio_catalogs = []
            custom_catalogs = []
        # "All Providers": only addons and custom plugins that also stream.
        provider_urls = None
        if not is_home and not filter_addon_url and window_discover_dropdowns.DiscoverDropdownsMixin._discover_providers_only(self):
            provider_urls = window_discover_filters.stream_provider_urls()
            custom_catalogs = [c for c in custom_catalogs if c.get("manifest_url") in provider_urls]
        plugin_catalog_signature = tuple(sorted(
            (str(c.get("manifest_url") or ""), str(c.get("catalog_id") or ""), str(c.get("type") or ""))
            for c in (nuvio_catalogs + custom_catalogs)
        ))
        cache_key = (
            ("home", filter_media_type or "all", filter_addon_url or "", cur_sort, cur_genre or "", cur_year or "", cur_lang or "", cur_country or "", cur_network or "", plugin_catalog_signature)
            if is_home else
            (filter_media_type or "all", filter_addon_url or "", cur_sort, cur_genre or "", cur_year or "", cur_lang or "", cur_country or "", cur_network or "", plugin_catalog_signature,
             tuple(sorted(provider_urls)) if provider_urls is not None else None)
        )
        cached_res = None
        if not force_refresh and hasattr(self, "_discover_catalog_list_cache") and cache_key in self._discover_catalog_list_cache:
            ts = getattr(self, "_discover_catalog_list_cache_timestamps", {}).get(cache_key, 0)
            if ts and (time.time() - ts) >= 24 * 3600:
                self._discover_catalog_list_cache.pop(cache_key, None)
                if hasattr(self, "_discover_catalog_list_cache_timestamps"):
                    self._discover_catalog_list_cache_timestamps.pop(cache_key, None)
            else:
                cached_res = list(self._discover_catalog_list_cache[cache_key])
            if cached_res:
                from . import api
                # Evict rows whose provider has since gone offline for the
                # session, so a stale cache entry never keeps a dead provider
                # in the list. Rows without a manifest_url (local cache rows)
                # are always kept.
                online_rows = [
                    row for row in cached_res
                    if (
                        row.get("_source") in ("nuvio_plugin", "custom_plugin")
                        and (str(row.get("manifest_url") or ""), str(row.get("catalog_id") or ""), str(row.get("media_type") or "")) in plugin_catalog_signature
                    ) or (
                        row.get("_source") not in ("nuvio_plugin", "custom_plugin")
                        and (not row.get("manifest_url") or api.is_addon_online(row.get("manifest_url")))
                    )
                ]
                if len(online_rows) == len(cached_res):
                    # A temporary provider health failure must not invalidate a
                    # previously known catalog list. Rows can still render from
                    # local result caches while the provider is down.
                    debug_log(f"_get_discover_catalog_list CACHE HIT for {cache_key}", f"{len(cached_res)} rows")
                    return cached_res
                if online_rows:
                    debug_log(f"_get_discover_catalog_list CACHE EVICTED offline providers for {cache_key}", f"{len(cached_res) - len(online_rows)} rows dropped")
                    self._discover_catalog_list_cache[cache_key] = list(online_rows)
                    return list(online_rows)
            self._discover_catalog_list_cache.pop(cache_key, None)

        debug_log(f"_get_discover_catalog_list START for {cache_key}")
        from . import database, api
        addons = database.get_addons()
        rows = []
        
        # Keep TMDB first, then Anime and the remaining addon catalogs.
        def addon_sort_key(addon):
            name = addon.get('name', '').lower()
            if 'tmdb' in name or 'movie database' in name: return 0
            if 'kitsu' in name or 'animestream' in name or 'onlyanimes' in name or 'anime' in name: return 1
            if 'cinemeta' in name: return 2
            if 'iptv' in name or 'channel' in name: return 8
            return 5

        addon_ranks = app_prefs.addon_rank_map()
        sorted_addons = sorted(
            [a for a in addons if a.get('enabled', True)],
            key=lambda a: (-addon_ranks.get(a.get('manifest_url') or '', 0), addon_sort_key(a)),
        )
        type_priority = {'movie': 0, 'series': 1, 'anime': 2, 'tv': 3, 'channel': 4, 'live': 5, 'music': 6, 'radio': 7, 'podcast': 8}
        seen_row_keys = set()

        # Built-in TMDb catalogs: primary movie and series catalogs (PopcornBox Catalog)
        from . import tmdb_helper, tmdb_languages
        popcorn_addon = next((a for a in addons if a.get("id") == tmdb_helper.TMDB_BUILTIN_ADDON_ID or a.get("manifest_url") == tmdb_helper.TMDB_BUILTIN_MANIFEST_URL), None)
        popcorn_enabled = bool(
            popcorn_addon
            and popcorn_addon.get("enabled", True)
            and popcorn_addon.get("catalogs_enabled", True)
        )
        popcorn_turned_off = tmdb_helper.builtin_catalog_turned_off(addons)
        is_builtin_tmdb_selection = filter_addon_url == tmdb_helper.TMDB_BUILTIN_MANIFEST_URL
        # TMDb filters by genre and year itself, so its rows stay for those.
        # Without them a genre showed only addon catalogs that list it plus
        # locally cached titles: with PopcornBox Catalog as the only catalog,
        # Family, Fantasy and most genres came up empty. Language, country and
        # network get dedicated TMDb rows below instead.
        if (
            provider_urls is None
            and (popcorn_enabled or is_builtin_tmdb_selection)
            and (not filter_addon_url or is_builtin_tmdb_selection)
            and (is_builtin_tmdb_selection or not (cur_lang or cur_country or cur_network))
        ):
            # The primary language is for Home; Discover has its own language
            # filter, so there the catalog lists every language.
            home_language = tmdb_languages.primary_language() if is_home else ""
            for cat in tmdb_helper.get_default_tmdb_catalogs(filter_media_type or "all"):
                if home_language:
                    cat["home_language"] = home_language
                c_type = cat.get("media_type", "movie")
                if cur_genre and not tmdb_helper.tmdb_can_filter_genre(cur_genre, c_type):
                    continue  # e.g. Horror on series: TMDb TV has no such genre
                row_key = (cat.get("manifest_url"), cat.get("catalog_id"), c_type)
                if row_key in seen_row_keys:
                    continue
                seen_row_keys.add(row_key)
                rows.append(cat)

        # The secondary language's catalog: its own built-in addon with its own toggle. Its
        # rows have one language by definition, so a language, country or network
        # filter hides them unless the addon itself is the selection.
        is_hindi_selection = filter_addon_url == tmdb_helper.TMDB_HINDI_MANIFEST_URL
        if (
            provider_urls is None
            and (is_hindi_selection or tmdb_helper.builtin_catalogs_enabled(
                addons, tmdb_helper.TMDB_HINDI_ADDON_ID, tmdb_helper.TMDB_HINDI_MANIFEST_URL))
            and (not filter_addon_url or is_hindi_selection)
            and (is_hindi_selection or not (cur_lang or cur_country or cur_network))
        ):
            for cat in tmdb_helper.get_hindi_tmdb_catalogs(filter_media_type or "all"):
                c_type = cat.get("media_type", "movie")
                if cur_genre and not tmdb_helper.tmdb_can_filter_genre(cur_genre, c_type):
                    continue
                row_key = (cat.get("manifest_url"), cat.get("catalog_id"), c_type)
                if row_key in seen_row_keys:
                    continue
                seen_row_keys.add(row_key)
                rows.append(cat)

        for addon in sorted_addons:
            addon_name = addon.get('name', 'Addon')
            m_url = addon.get('manifest_url', '')
            if not m_url:
                continue
            if filter_addon_url and m_url != filter_addon_url:
                continue
            if m_url.startswith('builtin:'):
                continue
            if not filter_addon_url and not addon.get("catalogs_enabled", True):
                continue
            if provider_urls is not None and m_url not in provider_urls:
                continue
                
            catalogs = api.get_addon_catalogs(addon, cache_only=True)
            if not catalogs and filter_addon_url:
                # Manifest fetch is network I/O: never do it on the GTK thread.
                # Queue it in the background and refresh the view when it lands.
                self._queue_discover_manifest_fetch(m_url)
                continue
            if not catalogs:
                continue
                
            grouped = {}
            for cat in catalogs:
                if not api.is_catalog_browsable(cat):
                    continue

                cat_media_kind = str(cat.get("type") or "").strip().lower()
                if is_home and cat_media_kind in HOME_EXCLUDED_MEDIA_TYPES:
                    continue

                # Channel catalogs answer only the categories they declare
                # (a channel list's countries), never a TMDb genre.
                if cur_genre and cat_media_kind in ("tv", "channel", "live", "music", "radio", "podcast") \
                        and cur_genre not in window_discover_filters.declared_genre_options([cat]):
                    continue

                if cur_genre and not filter_addon_url and not api.catalog_supports_filter(cat, cur_genre):
                    continue

                if cur_lang and not filter_addon_url and not api.catalog_supports_filter(cat, cur_lang):
                    continue

                if cur_country and not filter_addon_url and not (
                    api.catalog_supports_extra(cat, ["country", "origin_country", "countries"])[0]
                    or api.catalog_supports_genre(cat, cur_country)
                    or api.catalog_language_for_country(cat, cur_country)
                ):
                    continue

                if cur_year and cur_year not in ("All Years", _("All Years"), "Year", _("Year"), "All"):
                    c_type_raw = str(cat.get('type') or 'movie').lower()
                    if c_type_raw in ('tv', 'channel', 'live', 'radio'):
                        continue
                    cat_extra = cat.get('extra') or []
                    year_opts = [opt for ex in cat_extra if isinstance(ex, dict) and ex.get('name') == 'year' for opt in (ex.get('options') or [])]
                    if year_opts and not any(str(cur_year).strip() == str(y).strip() for y in year_opts):
                        continue

                # Check media type filter if specified
                if filter_media_type and filter_media_type != "all":
                    if not api.is_catalog_type_match(cat, filter_media_type, addon_name):
                        continue

                c_id = cat.get('id', '')
                c_name = cat.get('name') or c_id
                c_type = cat.get('type') or 'movie'
                
                clean_name = c_name
                if addon_name and clean_name.lower().startswith(addon_name.lower()):
                    clean_name = clean_name[len(addon_name):].lstrip(' -|:·')
                if clean_name.lower() in ['tpbctlg-movies', 'tpbctlg-series']:
                    clean_name = 'Popular'
                
                group_key = clean_name.lower().strip()
                if not group_key:
                    group_key = str(c_id).lower().strip()
                    
                if group_key not in grouped:
                    grouped[group_key] = []
                grouped[group_key].append(cat)
                
            show_catalog_type = app_prefs.get("home_show_catalog_type")
            for g_key, cat_group in grouped.items():
                sorted_group = sorted(cat_group, key=lambda c: type_priority.get(c.get('type', 'movie'), 99))
                for cat in sorted_group:
                    c_id = cat.get('id')
                    c_name = cat.get('name') or c_id
                    raw_type = cat.get('type', 'movie')
                    c_type = raw_type
                    if str(c_type).lower() not in ('movie', 'series', 'anime', 'tv', 'channel', 'live', 'music', 'radio'):
                        if api.is_catalog_type_match(cat, 'movie', addon_name):
                            c_type = 'movie'
                        elif api.is_catalog_type_match(cat, 'series', addon_name):
                            c_type = 'series'
                        elif api.is_catalog_type_match(cat, 'anime', addon_name):
                            c_type = 'anime'
                        elif api.is_catalog_type_match(cat, 'tv', addon_name):
                            c_type = 'tv'

                    if is_home:
                        norm_c_type = str(c_type).strip().lower()
                        norm_raw_type = str(raw_type).strip().lower()
                        if norm_c_type in HOME_EXCLUDED_MEDIA_TYPES or norm_raw_type in HOME_EXCLUDED_MEDIA_TYPES:
                            continue
                        if norm_c_type not in HOME_ALLOWED_MEDIA_TYPES and norm_raw_type not in HOME_ALLOWED_MEDIA_TYPES:
                            continue
                    
                    row_key = (m_url, c_id, c_type)
                    if row_key in seen_row_keys:
                        continue
                    seen_row_keys.add(row_key)
                    
                    type_display = 'Movies' if c_type == 'movie' else ('Series' if c_type == 'series' else ('Anime' if c_type == 'anime' else ('TV Channels' if str(c_type).lower() in ['tv', 'channel', 'channels', 'tvchannel', 'live'] else ('Radios (Music)' if str(c_type).lower() in ['music', 'radio', 'podcast'] else c_type.title()))))
                    clean_name = c_name
                    if addon_name and clean_name.lower().startswith(addon_name.lower()):
                        clean_name = clean_name[len(addon_name):].lstrip(' -|:·')
                    if clean_name.lower() in ['tpbctlg-movies', 'tpbctlg-series']:
                        clean_name = 'Popular'
                    if not clean_name:
                        clean_name = c_id.title() if c_id else 'Catalog'
                        
                    if filter_addon_url:
                        if filter_media_type and filter_media_type not in ("all", "movie_series"):
                            row_title = f'{clean_name.title()}'
                        else:
                            if type_display.lower() in clean_name.lower():
                                row_title = f'{clean_name.title()}'
                            else:
                                row_title = f'{clean_name.title()} - {type_display}'
                    elif 'cinemeta' in addon_name.lower():
                        if popcorn_enabled and not filter_addon_url:
                            row_title = f'Cinemeta - {clean_name.title()} - {type_display}'
                        else:
                            row_title = f'{clean_name.title()} - {type_display}'
                    elif addon_name.lower() in clean_name.lower():
                        row_title = f'{clean_name} ({type_display})'
                    elif type_display.lower() == addon_name.lower() or type_display.lower() in clean_name.lower():
                        row_title = f'{addon_name} - {clean_name}'
                    else:
                        row_title = f'{addon_name} - {clean_name} ({type_display})'
                    # Without "Show Catalog Type" the suffix is dropped later,
                    # only where the shorter title stays unique.
                    short_title = (row_title if show_catalog_type
                                   else _strip_catalog_type_suffix(row_title, type_display))
                    suffix = ""
                    if cur_lang and cur_lang.lower() not in row_title.lower():
                        suffix += f" · {cur_lang}"
                    if cur_country and cur_country.lower() not in row_title.lower():
                        suffix += f" · {cur_country}"
                    row_title += suffix

                    rows.append({
                        'addon_name': addon_name,
                        'media_type': c_type,
                        'raw_type': raw_type,
                        'catalog_id': c_id,
                        'catalog_name': c_name,
                        'manifest_url': m_url,
                        # Keep the manifest's filter declarations with the row;
                        # the async loader uses them to decide whether genre
                        # filtering can be sent to this catalog.
                        'genres': list(cat.get('genres') or []),
                        'extra': list(cat.get('extra') or []),
                        'extraSupported': list(cat.get('extraSupported') or []),
                        'supports_pagination': api.catalog_supports_pagination(cat),
                        'title': row_title,
                        '_short_title': short_title + suffix,
                    })

        # Nuvio plugin providers expose their catalog sections on selection.
        if filter_addon_url and nuvio_catalogs:
            for cat in nuvio_catalogs:
                c_type = str(cat.get("type") or "movie").strip().lower()
                row_key = (cat.get("manifest_url"), cat.get("catalog_id"), c_type)
                if row_key in seen_row_keys:
                    continue
                seen_row_keys.add(row_key)
                name = cat.get("addon_name") or "Nuvio"
                rows.append({
                    "_source": "nuvio_plugin",
                    "addon_name": name,
                    "media_type": c_type,
                    "raw_type": c_type,
                    "catalog_id": cat.get("catalog_id"),
                    "catalog_name": cat.get("catalog_name") or cat.get("catalog_id"),
                    "manifest_url": cat.get("manifest_url"),
                    "genres": list(cat.get("genres") or []),
                    "extra": list(cat.get("extra") or []),
                    "extraSupported": list(cat.get("extraSupported") or []),
                    "supports_pagination": bool(cat.get("supports_pagination", True)),
                    "title": f"{name} - {cat.get('catalog_name') or cat.get('catalog_id')}",
                })

        # Custom plugins expose their own catalog sections. List them on
        # selection, and in All Catalogs when Preferences opt in; there they
        # follow the addons and skip filters they cannot apply.
        if custom_catalogs:
            for cat in custom_catalogs:
                c_type = str(cat.get("type") or "movie").strip().lower()
                if not filter_addon_url and (
                    cur_network
                    or (cur_genre and not api.catalog_supports_filter(cat, cur_genre))
                    or (cur_lang and not api.catalog_supports_filter(cat, cur_lang))
                    or (cur_country and not api.catalog_supports_genre(cat, cur_country))
                ):
                    continue
                row_key = (cat.get("manifest_url"), cat.get("catalog_id"), c_type)
                if row_key in seen_row_keys:
                    continue
                seen_row_keys.add(row_key)
                name = cat.get("addon_name") or "Custom Plugin"
                rows.append({
                    "_source": "custom_plugin",
                    "addon_name": name,
                    "media_type": c_type,
                    "raw_type": c_type,
                    "catalog_id": cat.get("catalog_id"),
                    "catalog_name": cat.get("catalog_name") or cat.get("catalog_id"),
                    "manifest_url": cat.get("manifest_url"),
                    "genres": list(cat.get("genres") or []),
                    "extra": list(cat.get("extra") or []),
                    "extraSupported": list(cat.get("extraSupported") or []),
                    "supports_pagination": bool(cat.get("supports_pagination", True)),
                    "title": f"{name} - {cat.get('catalog_name') or cat.get('catalog_id')}",
                })

        # If no provider can filter this genre/language/country, use matching items indexed in
        # the local metadata database instead of leaving Discover empty. When a
        # provider does support the genre/language/country, keep provider rows only so the list
        # is not duplicated with a synthetic cached-results row.
        #
        # Country is different: its options come from local metadata, and a
        # catalog that happens to declare the country as a genre option (for
        # example a per-country IPTV feed queried with genre="India") can still
        # return nothing. Never let such a catalog suppress the cached row, or
        # Discover ends up empty while Unique (which always prepends that row)
        # shows results for the same filter.
        if (cur_genre or cur_lang or cur_country) and not filter_addon_url and provider_urls is None and not any(r.get("_source") == "genre_cache" for r in rows):
            match_target = cur_genre or cur_lang or cur_country
            if cur_country or not rows or not any(api.catalog_supports_genre(r, match_target) for r in rows):
                parts = [p for p in (cur_genre, cur_lang, cur_country) if isinstance(p, str) and p]
                title_label = " · ".join(parts) if parts else "Cached"
                rows.insert(0, {
                    "_source": "genre_cache",
                    "addon_name": "",
                    "media_type": filter_media_type or "all",
                    "catalog_id": None,
                    "catalog_name": title_label,
                    "manifest_url": None,
                    "genre": cur_genre,
                    "language": cur_lang,
                    "country": cur_country,
                    "year": cur_year,
                    "sort_mode": cur_sort,
                    "title": f"{title_label} — Cached Results",
                })

        # Country and language cards straight from TMDb's discover endpoint. Most
        # Stremio addons cannot filter by country at all (the country list is
        # metadata-derived) and only some expose a language section, so this is the
        # row that actually fetches cards for the selection — and the only one that
        # can browse deeper than its first page.
        tmdb_target = cur_country or cur_lang
        tmdb_target_code = (database.get_country_iso_code(cur_country) if cur_country
                            else database.get_language_code(cur_lang))
        # Both rows query TMDb directly, so they follow PopcornBox Catalog's
        # switch: with it off, filters only narrow the enabled addons' rows.
        if (not popcorn_turned_off and provider_urls is None and tmdb_target and tmdb_target_code and not filter_addon_url and (filter_media_type or "all") in (
            "all", "movie_series", "movie", "series"
        )):
            prefix = {"Recent": "Recent", "Featured": "Top Rated"}.get(cur_sort, "Popular")
            tmdb_label = f"{prefix} in {tmdb_target}"
            if cur_genre:
                tmdb_label = f"{cur_genre} · {tmdb_label}"
            if cur_year:
                tmdb_label = f"{tmdb_label} ({cur_year})"
            rows.insert(0, {
                "_source": "tmdb_country",
                "addon_name": "",
                "media_type": filter_media_type or "all",
                "catalog_id": None,
                "catalog_name": tmdb_label,
                "manifest_url": None,
                "genre": cur_genre,
                "language": cur_lang,
                "country": cur_country,
                "year": cur_year,
                "sort_mode": cur_sort,
                # Load-more state: the page this row stands for, and how many
                # TMDb reported when it was fetched.
                "tmdb_page": 1,
                "tmdb_total_pages": 0,
                "supports_pagination": True,
                "title": tmdb_label,
            })

            # TMDb can apply the language (and optional genre) filter directly
            # in its discover request. When that row is available, don't also
            # load the synthetic local-cache row: hydrating a large set of
            # cached metadata can hold up the same filtered view without adding
            # results that the TMDb query cannot already provide.
            if cur_lang:
                rows = [row for row in rows if row.get("_source") != "genre_cache"]

        # A selected Network gets its own TMDb catalog row. TV results are
        # queried by network and movie results by the matching production
        # company, mirroring the catalogs shown by the detail dialog.
        if not popcorn_turned_off and provider_urls is None and cur_network and not filter_addon_url and (filter_media_type or "all") in (
            "all", "movie_series", "movie", "series"
        ):
            network_label = f"{cur_network} · TMDb"
            rows.insert(0, {
                "_source": "tmdb_network",
                "addon_name": "TMDb",
                "media_type": filter_media_type or "all",
                "catalog_id": f"tmdb-network:{cur_network.casefold()}",
                "catalog_name": network_label,
                "manifest_url": None,
                "network": cur_network,
                "tmdb_page": 1,
                "tmdb_total_pages": 0,
                "supports_pagination": True,
                "title": network_label,
            })

        if cur_network and not filter_addon_url and any(row.get("_source") == "tmdb_network" for row in rows):
            # A network selection is answered by the TMDb network catalog above.
            # Most addon pages lack network metadata, so retaining them here only
            # creates empty rows and repeats expensive metadata work.
            rows = [row for row in rows if row.get("_source") == "tmdb_network"]

        if (cur_lang or cur_country) and not filter_addon_url:
            # A direct TMDb row can combine country/language with genre and year.
            # Avoid addon rows that would trigger metadata hydration without
            # improving the filtered result set.
            tmdb_rows = [
                row for row in rows
                if row.get("_source") in ("tmdb_country", "tmdb_network")
            ]
            if tmdb_rows:
                rows = tmdb_rows

        # "Show Catalog Type" off: use the title without its type suffix unless
        # another row would end up with the same name ("Popular" for both the
        # movie and the series catalog keeps "Popular - Movies"/"- Series").
        short_counts = collections.Counter(row.get("_short_title") or row["title"] for row in rows)
        for row in rows:
            short = row.pop("_short_title", None)
            if short and short_counts[short] == 1:
                row["title"] = short

        # Deduplicate row titles to avoid GTK "duplicate child name" warnings
        seen_titles = {}
        for row in rows:
            title = row['title']
            if title in seen_titles:
                seen_titles[title] += 1
                # Make the duplicate title unique by appending a counter
                row['title'] = f"{title} ({seen_titles[title]})"
            else:
                seen_titles[title] = 1

        # Prioritize rows matching current_sort
        def catalog_priority_key(row):
            if row.get("_source") == "tmdb_catalog":
                if cur_year or cur_sort in ("Recent", "New", "Last Added"):
                    return 0 if row.get("tmdb_sort") == "date" else (1 if row.get("tmdb_sort") == "popular" else 2)
                elif cur_sort == "Featured":
                    return 0 if row.get("tmdb_sort") == "rating" else (1 if row.get("tmdb_sort") == "popular" else 2)
                else:
                    return 0 if row.get("tmdb_sort") == "popular" else (1 if row.get("tmdb_sort") == "date" else 2)
            cid = str(row.get("catalog_id", "")).lower()
            cname = str(row.get("catalog_name", "")).lower()
            if cur_year or cur_sort in ("Recent", "New", "Last Added"):
                if cid == "year" or any(k in cname or k in cid for k in ("new", "recent", "latest", "last added")):
                    return 0
                if cid in ["top", "kitsu-anime-trending"] or "popular" in cname:
                    return 1
                return 2
            elif cur_sort == "Featured":
                if cid in ["imdbrating", "kitsu-anime-top"] or "featured" in cname or "top rated" in cname:
                    return 0
                if cid in ["top", "kitsu-anime-trending"] or "popular" in cname:
                    return 1
                return 2
            else:
                if cid in ["top", "kitsu-anime-trending"] or "popular" in cname or "trending" in cname:
                    return 0
                if cid in ["imdbrating", "kitsu-anime-top"] or "featured" in cname:
                    return 1
                return 2

        def row_type_priority(row):
            # Local cached results lead the list, matching Unique; otherwise an
            # "all" media type would sort them behind every provider row.
            if row.get("_source") == "genre_cache":
                return -2
            if row.get("_source") == "tmdb_catalog":
                if row.get("manifest_url") == tmdb_helper.TMDB_HINDI_MANIFEST_URL:
                    # The secondary language's rows stay together, movies
                    # first, after PopcornBox Catalog's.
                    return -2.75 if row.get("media_type") == "movie" else -2.5
                row_type = str(row.get("media_type") or "").strip().lower()
                return -4 if row_type == "movie" else -3
            if row.get("_source") in ("tmdb_country", "tmdb_network"):
                return -1
            row_type = str(row.get("media_type") or row.get("raw_type") or "").strip().lower()
            if row_type in ("movie", "movies", "film", "films"):
                return 0
            if row_type in ("series", "tvshow", "tv_series", "tvshows"):
                return 1
            if row_type == "anime":
                return 2
            if row_type in ("tv", "channel", "channels", "tvchannel", "live"):
                return 3
            if row_type in ("music", "radio", "podcast"):
                return 4
            return 5

        # Keep entertainment catalogs first in both Home and Discover, with
        # live TV and audio catalogs grouped after movies/series. When a country
        # or language is selected, the catalogs that can actually answer it lead
        # the list: lazy batches are four rows deep, so burying them behind
        # providers that get skipped locally means nothing ever loads.
        def row_filter_priority(row):
            if not (cur_country or cur_lang):
                return 0
            if row.get("_source"):
                return 0
            if cur_lang and api.catalog_supports_filter(row, cur_lang):
                return 0
            if cur_country and (api.catalog_supports_genre(row, cur_country)
                                or api.catalog_language_for_country(row, cur_country)):
                return 0
            return 1

        # Preferences > Addons & Catalogs: hidden catalogs, explicit catalog
        # order, then addon priority. Empty by default (historic order).
        is_hidden, user_catalog_rank, user_addon_rank = user_catalog_rankers()
        if not filter_addon_url:
            shown = [row for row in rows if not is_hidden(row)]
            # A type picked by name ("TV Channels") whose catalogs are all
            # hidden lists them anyway: hiding keeps them out of the mixed
            # feeds, and an empty page would answer nothing.
            if shown or is_home or (filter_media_type or "all") in ("all", "movie_series"):
                rows = shown

        # Custom plugins in All Catalogs are slow: their rows load last.
        def plugin_last(row):
            return 1 if not filter_addon_url and row.get("_source") == "custom_plugin" else 0

        rows.sort(key=lambda row: (
            plugin_last(row),
            row_filter_priority(row),
            user_catalog_rank(row),
            user_addon_rank(row),
            row_type_priority(row),
            catalog_priority_key(row),
        ))

        if not hasattr(self, "_discover_catalog_list_cache"):
            self._discover_catalog_list_cache = {}
        if not hasattr(self, "_discover_catalog_list_cache_timestamps"):
            self._discover_catalog_list_cache_timestamps = {}
        if rows:
            self._discover_catalog_list_cache[cache_key] = rows
            self._discover_catalog_list_cache_timestamps[cache_key] = time.time()
        else:
            self._discover_catalog_list_cache.pop(cache_key, None)
            self._discover_catalog_list_cache_timestamps.pop(cache_key, None)
        debug_log(f"_get_discover_catalog_list DONE for {cache_key}", f"Generated {len(rows)} catalog rows")
        return rows
