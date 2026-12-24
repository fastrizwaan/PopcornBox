# api_addon_resources.py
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

"""What installed addons offer: their catalogs, resources (meta, stream, subtitles, search), the available catalogs, and network-based filtering."""

import json
import urllib.request
import urllib.parse
import urllib.error
import time
import logging
from . import database
from . import tmdb_helper
from . import plugins
import threading
from .content_filters import is_type_match, is_catalog_type_match
from .metadata_utils import (
    register_hydration_listener,
    unregister_hydration_listener,
    is_imdb_id,
)


def get_addon_catalogs(addon, cache_only=False):
    """Return the catalogs for an addon. If catalogs is empty, attempts to fetch
    from cached/remote manifest and persists to database."""
    if not addon or not isinstance(addon, dict):
        return []
    if not addon.get("catalogs_enabled", True):
        return []
    catalogs = addon.get("catalogs")
    if catalogs:
        return catalogs
        
    m_url = addon.get("manifest_url", "")
    if not m_url or m_url.startswith("builtin:"):
        return []
        
    try:
        manifest_data = _api._get_cached_request(m_url, max_age_hours=168, cache_only=cache_only, timeout=3.5)
        if manifest_data and isinstance(manifest_data.get("catalogs"), list) and manifest_data["catalogs"]:
            found_cats = manifest_data["catalogs"]
            addon["catalogs"] = found_cats
            try:
                from . import database
                database.update_addon_catalogs(m_url, found_cats)
            except Exception:
                pass
            return found_cats
    except Exception:
        pass
        
    return []


def fetch_addon_directory_catalog(catalog_url, cache_only=False):
    """Fetch and parse an addon directory catalog (returns list of normalized addon item dicts)."""
    if not catalog_url:
        return []
    try:
        data = _api._get_cached_request(catalog_url, max_age_hours=12, cache_only=cache_only, timeout=8.0)
        if not data and not cache_only:
            try:
                import urllib.request, json
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                    'Accept': 'application/json'
                }
                req = urllib.request.Request(catalog_url, headers=headers)
                with urllib.request.urlopen(req, timeout=8.0, context=_api._SSL_CONTEXT) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
            except Exception:
                pass
        if not data or not isinstance(data, dict):
            return []
        addons = data.get("addons", [])
        results = []
        for item in addons:
            if not isinstance(item, dict):
                continue
            manifest = item.get("manifest") if isinstance(item.get("manifest"), dict) else item
            transport_url = item.get("transportUrl") or manifest.get("manifest_url") or item.get("manifest_url")
            if not transport_url:
                continue
            addon_id = manifest.get("id") or item.get("id")
            name = manifest.get("name") or addon_id or "Addon"
            version = manifest.get("version", "1.0.0")
            description = manifest.get("description", "")
            types = manifest.get("types") or []
            logo = manifest.get("logo") or manifest.get("icon")
            bh = manifest.get("behaviorHints") or {}
            configurable = bh.get("configurable", False) or "/configure" in transport_url
            configuration_required = bh.get("configurationRequired", False)

            results.append({
                "id": addon_id,
                "name": name,
                "version": version,
                "description": description,
                "types": types,
                "logo": logo,
                "transport_url": transport_url,
                "configurable": configurable,
                "configuration_required": configuration_required,
                "manifest": manifest
            })
        return results
    except Exception as e:
        logging.error(f"Error fetching addon directory catalog {catalog_url}: {e}")
        return []


def addon_has_resource(addon, resource_name, media_type=None, item_id=None):
    """
    Check if an addon supports a given resource ('catalog', 'meta', 'stream', 'subtitles'),
    optionally checking for compatibility with media_type ('movie', 'series', 'anime', 'tv', etc.)
    and item_id (e.g. 'tt...', 'kitsu:...', 'tmdb:...', 'dsf:...', 'iptv:...').
    """
    if not isinstance(addon, dict):
        return False
    if not addon.get("enabled", True):
        return False
    if media_type and str(media_type).strip().lower() in ("movie_series", "movies_series", "movie+series", "movies+series"):
        return addon_has_resource(addon, resource_name, media_type="movie", item_id=item_id) or addon_has_resource(addon, resource_name, media_type="series", item_id=item_id)
        
    manifest_url = addon.get("manifest_url", "")
    if manifest_url and not _api.is_addon_online(manifest_url):
        return False
        
    addon_id = str(addon.get("id", "")).lower()
    
    # Specific known built-in / default addon behavior overrides
    if addon_id == "cinemeta" or "cinemeta" in manifest_url.lower():
        if resource_name in ["catalog", "meta"]:
            if media_type and not is_type_match(media_type, "movie") and not is_type_match(media_type, "series"):
                return False
            if item_id and not str(item_id).startswith("tt"):
                return False
            return True
        return False  # Cinemeta does NOT provide streams or subtitles
        
    if addon_id == "anime-kitsu" or "anime-kitsu" in manifest_url.lower():
        if resource_name in ["catalog", "meta"]:
            if media_type and not (is_type_match(media_type, "anime") or is_type_match(media_type, "series") or is_type_match(media_type, "movie")):
                return False
            if item_id and resource_name == "meta" and not str(item_id).startswith("kitsu:"):
                return False
            return True
        return False  # Anime Kitsu does NOT provide streams or subtitles

    if addon_id == "local.iptv-org" or "iptv-org" in manifest_url.lower():
        if media_type and not is_type_match(media_type, "tv"):
            return False
        return True

    # Check resources field in manifest
    resources = addon.get("resources")

    # Addons that only declare "addon_catalog" are addon-directory providers (e.g. stremio-addons.net).
    # They must NEVER be treated as having catalog/meta/stream resources.
    if resources is not None:
        resource_names = set(
            (r if isinstance(r, str) else r.get("name", "")).lower()
            for r in resources
        )
        if resource_names and resource_names <= {"addon_catalog"}:
            return False

    # If resources is missing or None, infer based on catalogs or defaults
    if resources is None:
        if resource_name == "catalog" and _api.get_addon_catalogs(addon, cache_only=True):
            resources = ["catalog"]
        elif resource_name == "stream":
            resources = ["stream"]
        else:
            resources = ["stream", "meta", "catalog"]

    has_res = own_types = own_prefixes = False
    for r in resources:
        if isinstance(r, str):
            if r.lower() == resource_name.lower():
                has_res = True
                break
        elif isinstance(r, dict):
            if str(r.get("name", "")).lower() == resource_name.lower():
                # Check resource-level types
                r_types = r.get("types")
                if r_types is not None and media_type:
                    type_ok = any(is_type_match(t, media_type) for t in r_types)
                    if not type_ok and media_type == "anime":
                        type_ok = any("anime" in str(t).lower() for t in r_types)
                    if not type_ok:
                        continue  # This resource entry does not match media_type
                        
                # Check resource-level idPrefixes
                r_prefixes = r.get("idPrefixes")
                if r_prefixes is not None and item_id:
                    if not any(str(item_id).startswith(p) for p in r_prefixes):
                        continue  # This resource entry does not match item_id prefix

                # What a resource says about itself is more exact than the
                # manifest's general lists, which may leave some of it out.
                own_types, own_prefixes = r_types is not None, r_prefixes is not None
                has_res = True
                break

    if not has_res:
        return False

    # Check top-level addon types
    addon_types = addon.get("types")
    if addon_types is not None and media_type and not own_types:
        type_match = any(is_type_match(t, media_type) for t in addon_types)
        if not type_match and media_type == "anime":
            type_match = any("anime" in str(t).lower() for t in addon_types) or any("anime" in str(c.get("type", "")).lower() for c in _api.get_addon_catalogs(addon, cache_only=True))
        if not type_match:
            # Fallback check catalogs if catalog resource
            if resource_name == "catalog":
                type_match = any(is_type_match(c.get("type"), media_type) for c in _api.get_addon_catalogs(addon, cache_only=True))
            if not type_match:
                return False

    # Check top-level addon idPrefixes
    addon_prefixes = addon.get("idPrefixes")
    if addon_prefixes is not None and item_id and not own_prefixes:
        if not any(str(item_id).startswith(p) for p in addon_prefixes):
            return False

    return True


def has_meta_resource(addon, media_type=None, item_id=None):
    """Return True if the addon supports metadata ('meta') resource for this item."""
    return addon_has_resource(addon, "meta", media_type=media_type, item_id=item_id)


def has_stream_resource(addon, media_type=None, item_id=None):
    """Return True if the addon supports stream ('stream') resource for this item."""
    if not addon.get("streams_enabled", True):
        return False
    if addon_has_resource(addon, "stream", media_type=media_type, item_id=item_id):
        return True
    # An anime opened by its IMDb or TMDB id is a series to most addons.
    return (str(media_type or "").lower() == "anime"
            and (item_id is None or str(item_id).startswith(("tt", "tmdb:")))
            and addon_has_resource(addon, "stream", media_type="series", item_id=item_id))


def is_stream_provider(addon, media_type=None, item_id=None):
    """
    Return True if the addon provides media playback streams (direct http or torrent).
    Excludes catalog-only addons (Cinemeta, TMDB Catalogs, CyberFlix, etc.) and non-stream addons.
    """
    if not isinstance(addon, dict) or not addon.get("enabled", True) or not addon.get("streams_enabled", True):
        return False
    manifest_url = addon.get("manifest_url", "")
    if manifest_url.startswith("builtin:"):
        return False
    addon_id = str(addon.get("id", "")).lower()
    # Explicit exclusions for known catalog-only addons
    if addon_id in ["cinemeta", "anime-kitsu", "tmdb-addon", "com.linvo.cinemeta"] or "cinemeta" in manifest_url.lower():
        return False
    if "tmdb" in addon_id and "catalog" in addon_id:
        return False
    return has_stream_resource(addon, media_type=media_type, item_id=item_id)


def is_catalog_provider(addon, media_type=None):
    """
    Return True if the addon provides catalogs for browsing.
    Must have 'catalog' resource and at least one browsable catalog.
    Media providers (stream-only addons without catalogs) return False.
    """
    if not isinstance(addon, dict) or not addon.get("enabled", True) or not addon.get("catalogs_enabled", True):
        return False
    if not _api.has_catalog_resource(addon, media_type=media_type):
        return False
    catalogs = _api.get_addon_catalogs(addon, cache_only=True)
    if not catalogs:
        return False
    if media_type:
        addon_name = addon.get("name", "")
        if any(is_catalog_type_match(c, media_type, addon_name) for c in catalogs):
            return True
        addon_types = addon.get("types") or []
        if any(is_type_match(t, media_type) for t in addon_types):
            return True
        return False
    return True


def is_search_provider(addon, media_type=None):
    """
    Return True if the addon provides catalogs that support keyword search.
    Pure media providers (torrent/direct stream without search catalog) return False.
    """
    if not isinstance(addon, dict) or not addon.get("enabled", True) or not addon.get("catalogs_enabled", True):
        return False
    if not _api.has_catalog_resource(addon, media_type=media_type):
        return False
    c_type = "series" if media_type == "series" else (media_type or "movie")
    search_cats = _api._get_search_catalogs_for_addon(addon, c_type, cache_only=True)
    return len(search_cats) > 0


def get_catalog_addons(media_type=None, only_working=True):
    """Return enabled addons that provide browsable catalogs."""
    from . import database
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    return [
        a for a in addons 
        if _api.is_catalog_provider(a, media_type=media_type)
        and (not only_working or _api.is_addon_online(a.get("manifest_url", "")))
    ]


def get_search_addons(media_type=None, only_working=True):
    """Return enabled addons that provide search catalogs."""
    from . import database
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    return [
        a for a in addons 
        if is_search_provider(a, media_type=media_type)
        and (not only_working or _api.is_addon_online(a.get("manifest_url", "")))
    ]


def get_stream_addons(media_type=None, item_id=None, only_working=True):
    """Return enabled media providers that provide streams/torrents for this item."""
    from . import database
    addons = [a for a in database.get_addons() if a.get("enabled", True) and a.get("streams_enabled", True)]
    return [
        a for a in addons 
        if not a.get("manifest_url", "").startswith("builtin://") 
        and is_stream_provider(a, media_type=media_type, item_id=item_id)
        and (not only_working or _api.is_addon_online(a.get("manifest_url", "")))
    ]


def has_stream_addons(media_type=None, item_id=None, only_working=True):
    """Return True if there is at least one enabled stream/torrent addon or Nuvio/custom plugin for this media type and item."""
    if len(_api.get_stream_addons(media_type=media_type, item_id=item_id, only_working=only_working)) > 0:
        return True
    try:
        from . import plugins
        if plugins.is_plugins_enabled() and len(plugins.get_enabled_scrapers_for_type(media_type or "movie")) > 0:
            return True
    except Exception:
        pass
    try:
        from . import custom_plugins
        if custom_plugins.scrapers_enabled() and len(custom_plugins.get_enabled_scrapers_for_type(media_type or "movie")) > 0:
            return True
    except Exception:
        pass
    return False


def probe_addon_manifest_online(manifest_url, timeout=4.0):
    """Live manifest probe used by the addon manager's explicit status check.

    Unlike check_addon_manifest_online(), this never answers from the manifest
    cache: a stale entry made dead providers look healthy and cleared their
    session block.
    """
    if not manifest_url or manifest_url.startswith("builtin:"):
        return True
    return _api._fetch_addon_manifest_live(manifest_url, timeout=timeout) is not None


def has_catalog_resource(addon, media_type=None):
    """Return True if the addon supports catalog ('catalog') resource for this media type."""
    if not addon.get("catalogs_enabled", True):
        return False
    return addon_has_resource(addon, "catalog", media_type=media_type)


def has_subtitles_resource(addon, media_type=None, item_id=None):
    """Return True if the addon supports subtitles ('subtitles') resource for this item."""
    return addon_has_resource(addon, "subtitles", media_type=media_type, item_id=item_id)


def is_catalog_browsable(cat):
    """
    Return True if the catalog can be browsed directly without search or other required parameters.
    Catalogs with isRequired=True for 'search' (or in extraRequired) are search-only catalogs.
    """
    if not isinstance(cat, dict):
        return False
    extra_req = cat.get("extraRequired") or []
    if "search" in extra_req:
        return False
    extra = cat.get("extra") or []
    for ex in extra:
        if isinstance(ex, dict):
            name = ex.get("name", "")
            is_req = ex.get("isRequired", False)
            if is_req:
                if name == "search":
                    return False
                if name != "genre" and not ex.get("options"):
                    return False
    return True


def hydrate_network_metadata(items, media_type=None, timeout=20.0):
    """Wait briefly for provider metadata on this visible batch before filtering it."""
    if not database.METADATA_HYDRATION_ENABLED or not items:
        return
    pending = {}
    by_id = {}
    by_type = {}
    for item in items:
        if not isinstance(item, dict) or item.get("networks"):
            continue
        if str(item.get("type") or media_type or "").lower() not in ("series", "anime", "tv", "tvshow"):
            continue
        candidates = [item.get("imdb_id"), item.get("id")]
        item_id = next((str(value).strip() for value in candidates if is_imdb_id(value)), None)
        if item_id:
            by_id.setdefault(item_id, []).append(item)
            item_type = str(item.get("type") or media_type or "movie").lower()
            by_type.setdefault(item_type, []).append(item)
    if not by_id:
        return

    for item_id, matched_items in by_id.items():
        done = threading.Event()

        def _on_ready(_title=None, _year=None, _poster=None, event=done, targets=matched_items, hydration_id=item_id):
            cached = database.get_cached_metadata(hydration_id)
            if cached:
                for target in targets:
                    for field in ("networks", "production_companies"):
                        if not target.get(field) and cached.get(field):
                            target[field] = list(cached[field])
            event.set()

        pending[item_id] = (done, _on_ready)
        register_hydration_listener(item_id, _on_ready)

    try:
        for item_type, typed_items in by_type.items():
            _api.hydrate_missing_catalog_items(typed_items, media_type=item_type)
        for item_id, (event, _callback) in pending.items():
            cached = database.get_cached_metadata(item_id)
            if cached and (cached.get("networks") or cached.get("production_companies")):
                for target in by_id[item_id]:
                    for field in ("networks", "production_companies"):
                        if not target.get(field) and cached.get(field):
                            target[field] = list(cached[field])
                event.set()

        deadline = time.monotonic() + max(0.0, float(timeout))
        for event, _callback in pending.values():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            event.wait(remaining)
    finally:
        for item_id, (_event, callback) in pending.items():
            unregister_hydration_listener(item_id, callback)


def filter_items_by_network(items, network, media_type=None, metadata_timeout=20.0):
    """Filter catalog items by TMDB TV network; production studios are not networks."""
    from . import tmdb_networks
    if not network or str(network).casefold() in ("all", "all networks"):
        return items
    hydrate_network_metadata(items, media_type=media_type, timeout=metadata_timeout)
    listed = tmdb_networks.find(network)
    if listed:
        return [it for it in items or [] if isinstance(it, dict) and tmdb_networks.matches(listed, it.get("networks"))]
    target = str(network).strip().casefold()
    aliases = {
        "amazon prime": {"amazon prime", "amazon prime video"},
        "amazon prime video": {"amazon prime", "amazon prime video"},
        "prime video": {"amazon prime video", "prime video"},
        "hbo": {"hbo", "home box office"},
        "max": {"hbo max", "max"},
        "apple": {"apple tv+", "apple tv plus"},
        "apple tv+": {"apple tv+", "apple tv plus"},
        "netflix": {"netflix", "netflix originals"},
        "disney+": {"disney", "walt disney"},
        "paramount+": {"paramount"},
        "hulu": {"hulu"},
        "peacock": {"peacock", "nbcuniversal"},
    }
    accepted = aliases.get(target, {target})
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        names = set()
        for entry in item.get("networks", []) or []:
            name = entry.get("name") if isinstance(entry, dict) else entry
            if name:
                names.add(str(name).strip().casefold())
        if names & accepted or any(any(alias in name for alias in accepted) for name in names):
            result.append(item)
    return result


_AVAILABLE_CATALOGS_CACHE = {}


_AVAILABLE_CATALOGS_LOCK = threading.Lock()


def invalidate_catalogs_cache():
    with _AVAILABLE_CATALOGS_LOCK:
        _AVAILABLE_CATALOGS_CACHE.clear()


def get_available_catalogs(c_type="movie", cache_only=True):
    with _AVAILABLE_CATALOGS_LOCK:
        if c_type in _AVAILABLE_CATALOGS_CACHE:
            return list(_AVAILABLE_CATALOGS_CACHE[c_type])

    from . import database
    catalogs = []
    addons = [a for a in database.get_addons() if _api.has_catalog_resource(a, media_type=c_type)]
    
    for addon in addons:
        addon_name = addon.get("name", "Unknown Addon")
        manifest_url = addon.get("manifest_url", "")
        if manifest_url == "builtin://popcornbox-catalog" or addon.get("id") == "popcornbox.catalog":
            from . import tmdb_helper
            catalogs.extend(tmdb_helper.get_default_tmdb_catalogs(c_type))
            continue
        if manifest_url == "builtin://popcornbox-hindi" or addon.get("id") == "popcornbox.hindi":
            from . import tmdb_helper
            catalogs.extend(tmdb_helper.get_hindi_tmdb_catalogs(c_type))
            continue
        if not manifest_url or manifest_url.startswith("builtin:"):
            continue
            
        base_url = manifest_url.rsplit("manifest.json", 1)[0]
        if not base_url.endswith("/"): base_url += "/"
            
        addon_catalogs = _api.get_addon_catalogs(addon, cache_only=cache_only)
        for cat in addon_catalogs:
            if not _api.is_catalog_browsable(cat):
                continue

            cat_type = cat.get("type")
            cat_name = cat.get("name") or ""
            cat_id = cat.get("id", "")

            matched = is_catalog_type_match(cat, c_type, addon_name)

            if matched:
                genres = list(cat.get("genres") or [])
                extra = cat.get("extra") or []
                for ex in extra:
                    if isinstance(ex, dict) and ex.get("name") == "genre":
                        opts = ex.get("options", [])
                        if opts:
                            genres = list(opts)
                        break
                        
                if not cat_name or cat_name.lower() == "catalog":
                    if str(cat_id).lower() in ["tpbctlg-movies", "tpbctlg-series"]:
                        display_name = f"{addon_name} - Popular"
                    else:
                        display_name = f"{addon_name} - {cat_id}"
                else:
                    display_name = f"{addon_name} - {cat_name}" if addon_name.lower() not in cat_name.lower() else cat_name
                
                catalogs.append({
                    "addon_name": addon_name,
                    "manifest_url": manifest_url,
                    "base_url": base_url,
                    "catalog_id": cat.get("id"),
                    "catalog_name": cat_name,
                    "display_name": display_name,
                    "genres": genres,
                    "extra": extra,
                    "extraSupported": cat.get("extraSupported", []),
                    "type": cat_type or c_type
                })
    if c_type == "anime":
        def get_anime_priority(cat):
            n = (str(cat.get("addon_name")) + " " + str(cat.get("display_name"))).lower()
            if "animestream" in n: return 0
            if "anime kitsu" in n or "kitsu" in n: return 1
            if "onlyanimes" in n: return 2
            if "anime" in n: return 3
            return 4
        catalogs.sort(key=get_anime_priority)

    with _AVAILABLE_CATALOGS_LOCK:
        _AVAILABLE_CATALOGS_CACHE[c_type] = list(catalogs)

    return catalogs


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
