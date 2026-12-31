# api_stream_search.py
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

"""The full stream search across addons, plugins and catalogs (get_torrents_streamed and friends)."""

import urllib.request
import urllib.parse
import urllib.error
import time
from . import database
from . import tmdb_helper
from . import plugins
from . import provider_failures
import concurrent.futures
import threading
from .net_utils import _get_provider_host
from .content_filters import ADULT_KEYWORD_REGEX
from .stream_types import (
    is_torrent_stream,
    is_direct_stream,
    is_youtube_stream,
    is_torrent_addon,
)
from .stream_matching import (
    is_custom_plugin_route_id,
    clean_media_title,
    _STREAM_ADULT_MARKERS_RE,
)
from .stream_processing import (
    check_stream_rate_limit_warning,
    _get_stream_provider_options,
    get_custom_plugin_timeout,
    get_stream_cache_key,
    process_raw_streams,
    _is_cached_torrent_stream,
    _stream_has_exact_provider,
    _stream_matches_source_scope,
    _merge_parsed_streams,
    _mark_opened_catalog,
)


def catalog_stream_plugin(media_type, route_id=None, catalog_plugin_id=None):
    """The enabled stream plugin of the catalog a card was opened from.

    Returns (scraper or None, provider name or None). A custom route such as
    "sitename:https://..." names its plugin by prefix; a catalog card with a
    plain IMDb ID carries catalog_plugin_id. Addon IDs ("chan:...") and
    catalog-only plugins give no scraper, but a route still gives its name.
    """
    from . import custom_plugins
    route_id = route_id if is_custom_plugin_route_id(route_id) else None
    scrapers = (
        custom_plugins.get_enabled_scrapers_for_type(media_type, include_offline=True)
        if custom_plugins.scrapers_enabled()
        else []
    )
    if route_id:
        if route_id.lstrip().startswith("{"):
            # A JSON item ID names no plugin: the one whose catalog listed it.
            prefix = custom_plugins.route_owner_plugin(route_id)
        else:
            prefix = route_id.split(":", 1)[0].lower().replace("custom.", "")
        # An exact id first: "cloudstream.sitename" must not go to a Python
        # plugin named "SiteName" that the looser match below would accept.
        for scraper in scrapers:
            if (getattr(scraper, "id", None) or "").lower().replace("custom.", "") == prefix:
                return scraper, getattr(scraper, "name", None) or prefix
        for scraper in scrapers:
            scraper_name = (getattr(scraper, "name", None) or "").lower().replace(" ", "")
            scraper_id = (getattr(scraper, "id", None) or "").lower().replace("custom.", "")
            if (
                prefix in (scraper_name, scraper_id)
                or scraper_name in prefix
                or scraper_id in prefix
            ):
                return scraper, getattr(scraper, "name", None) or prefix
    if catalog_plugin_id:
        # Also for a route whose prefix is not the plugin's name ("ab:item"
        # from "custom.archive_box"): the card tells which plugin listed it.
        wanted = str(catalog_plugin_id).strip().casefold()
        for scraper in scrapers:
            if str(getattr(scraper, "id", "")).strip().casefold() == wanted:
                return scraper, getattr(scraper, "name", None) or catalog_plugin_id
    # Every source is asked anyway: the name still ranks its streams first.
    return None, prefix if route_id else None


# Runs the opened catalog's own plugin ahead of the main provider pool.
_CATALOG_FIRST_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="catalog-first")


# How long other sources wait for the opened catalog's plugin before starting.
CATALOG_FIRST_HEAD_START = 4.0


# How long the opened catalog's plugin may take. Site scrapers that unlock
# link lockers (one site: ~12-21 s) were killed at 12 s and lost every stream.
CATALOG_PLUGIN_TIMEOUT = 30.0
# How long the opened catalog's plugin is waited for alone; from then on the
# other providers are asked too, while it goes on.
CATALOG_ALONE_SECONDS = 8.0


# How long a catalog plugin's own result (even an empty one) is reused.
CATALOG_RESULT_MAX_AGE = 1800

# A title opened from a provider's catalog: once enough providers had a
# stream, those already asked get this long to answer.
OPENED_ENOUGH_GRACE_SECONDS = 3.0


def _cached_stream_to_raw(c):
    """Turn a cached (parsed) stream card back into a raw provider stream."""
    return {
        "infoHash": c.get("infoHash") or (c.get("hash") if _is_cached_torrent_stream(c) else None),
        "url": c.get("url"),
        "externalUrl": c.get("externalUrl"),
        "sources": c.get("sources") or [],
        "seeders": c.get("seeders"),
        "is_external": c.get("is_external"),
        "ytId": c.get("ytId"),
        "is_trailer": c.get("is_trailer"),
        "name": c.get("title") or "",
        "title": c.get("stream_title") or "",
        "fileIdx": c.get("file_index"),
        "saved_at": c.get("saved_at"),
        "expires_at": c.get("expires_at"),
        "has_expiring_credentials": c.get("has_expiring_credentials"),
        "binge_group": c.get("binge_group"),
        "is_hls": bool(c.get("is_hls")),
        "addon_names": c.get("addon_names") or [],
        "behaviorHints": c.get("behaviorHints") or ({"filename": c.get("filename")} if c.get("filename") else {}),
        "addon_name": c.get("addon_name") or (c.get("addon_names")[0] if c.get("addon_names") else "Cache"),
        "is_nuvio_plugin": bool(c.get("is_nuvio_plugin")),
        "plugin_scraper_id": c.get("plugin_scraper_id"),
        "plugin_scraper_tmdb_id": c.get("plugin_scraper_tmdb_id"),
        "is_custom_plugin": bool(c.get("is_custom_plugin")),
        "custom_plugin_id": c.get("custom_plugin_id"),
        "id_lookup": bool(c.get("id_lookup")),
        "id_source": c.get("id_source") or "",
        "catalog_backed": bool(c.get("catalog_backed")),
        "own_page": bool(c.get("own_page")),
        "site_audio_language": c.get("site_audio_language") or "",
        "is_youtube": bool(c.get("is_youtube") or is_youtube_stream(c)),
        # Without its Referer a link from the cache answers 404 (some sites') when played or downloaded.
        "headers": c.get("headers"),
        "subtitles": c.get("subtitles") or [],
    }


def torrents_disabled():
    """Preferences > Disable Torrents: no torrent/magnet stream is searched,
    listed or played."""
    try:
        from . import app_prefs
        return bool(app_prefs.get("streams_disable_torrents"))
    except Exception:
        return False


def drop_torrent_streams(streams):
    """The streams without torrents/magnets while torrents are disabled."""
    if not torrents_disabled() or not isinstance(streams, list):
        return streams
    return [s for s in streams if not (isinstance(s, dict) and is_torrent_stream(s))]


def get_torrents_streamed(imdb_id, media_type="movie", season=None, episode=None, callback=None, title=None, abort_event=None, ep_title=None, force_refresh=False, provider_scope=None, source_scope=None, known_tmdb_id=None, expected_year=None, catalog_title=None, custom_plugin_route_id=None, catalog_plugin_id=None, catalog_only=False, live_channel=False, catalog_addon=None, tiering=None, other_posts=None):
    """Collect streams for one title (see _get_torrents_streamed_all).

    With Preferences > Disable Torrents on, the search runs in its direct-only
    mode, so torrent addons and torrent scrapers are never asked, and any
    torrent/magnet card a direct source returns is dropped."""
    if torrents_disabled():
        if source_scope == "torrent":
            if callback:
                callback([], is_cached=False, is_complete=True)
            return []
        source_scope = "direct"
        if callback:
            deliver = callback

            def callback(streams, *args, **kwargs):
                return deliver(drop_torrent_streams(streams), *args, **kwargs)

    def _search(cb):
        return _api._get_torrents_streamed_all(
            imdb_id, media_type, season, episode, callback=cb, title=title,
            abort_event=abort_event, ep_title=ep_title, force_refresh=force_refresh,
            provider_scope=provider_scope, source_scope=source_scope,
            known_tmdb_id=known_tmdb_id, expected_year=expected_year,
            catalog_title=catalog_title, custom_plugin_route_id=custom_plugin_route_id,
            catalog_plugin_id=catalog_plugin_id, catalog_only=catalog_only,
            live_channel=live_channel, catalog_addon=catalog_addon, tiering=tiering,
            other_posts=other_posts)

    if tiering is None:
        return drop_torrent_streams(_search(callback))
    return drop_torrent_streams(_search_by_tiers(_search, callback, tiering, abort_event))


def _search_by_tiers(search, callback, tiering, abort_event):
    """Run ``search`` over provider tiers (see stream_tiers).

    ``tiering`` is shared with the details page: ``plan`` (tiers of provider
    names, built by the first search), ``search`` ((start, stop) tiers that
    may be asked, stop None for all), ``auto`` (start them one after another,
    stopping once a stream in the preferred resolution and audio is found;
    else ask them all at once), ``title_language``. It is updated with
    ``searched_to``, the first tier not asked yet."""
    result = search(callback)
    if abort_event and abort_event.is_set():
        return []
    plan = tiering.get("plan") or []
    start, stop = tiering.get("search") or (0, None)
    stop = len(plan) if stop is None else stop
    reached = tiering.get("opened_to", stop)
    tiering["searched_to"] = max(int(tiering.get("searched_to") or 0), min(int(reached), len(plan)))
    if tiering.get("include_unplanned"):
        tiering["all_searched"] = True
    return result


def _catalog_is_enough(cards, live_channel=False, tiered=False):
    """Whether a catalog's own result is the whole result: it has a direct
    link, and the search has no provider sets to stop between. In a tiered
    search the opened provider counts as one of the providers to find
    (stream_tiers.TierGate.count_opened) and the others are asked for the
    rest. A live channel has just the streams its own source lists.

    A torrent-only result (a torrent catalog's card) also gets the other
    providers' direct links, unless Preferences > Streams > "Find Direct Links
    for Torrent Catalogs" is off."""
    if not cards:
        return False
    if not any(isinstance(c, dict) and is_direct_stream(c) and not is_torrent_stream(c) for c in cards):
        try:
            from . import app_prefs
            return not app_prefs.get("streams_direct_for_torrent_catalogs")
        except Exception:
            return False
    if live_channel:
        return True
    from . import stream_tiers
    return _has_direct_media(cards) and (not tiered or stream_tiers.preferred_target() <= 1)


def _has_direct_media(streams):
    from . import stream_tiers
    return stream_tiers.has_media(
        [s for s in streams or [] if isinstance(s, dict) and is_direct_stream(s) and not is_torrent_stream(s)])


def _get_torrents_streamed_all(imdb_id, media_type="movie", season=None, episode=None, callback=None, title=None, abort_event=None, ep_title=None, force_refresh=False, provider_scope=None, source_scope=None, known_tmdb_id=None, expected_year=None, catalog_title=None, custom_plugin_route_id=None, catalog_plugin_id=None, catalog_only=False, live_channel=False, catalog_addon=None, tiering=None, other_posts=None):
    """Collect streams for one title from every enabled source.

    catalog_plugin_id names the custom plugin whose catalog card was opened
    (cards may carry plain IMDb IDs, e.g. a Cinemeta-backed catalog). That
    plugin, or the plugin owning a custom route ID, is asked first and its
    streams are shown and ranked before every other source.

    catalog_only asks that plugin alone: when its streams are enough (see
    _catalog_is_enough) they are the whole result, each marked "catalog_scoped" (the page offers "More" to
    search every source). When not, every source is searched as usual.
    Its own result is cached, so that later search does not ask it again.

    catalog_addon names the Stremio addon whose catalog card was opened when
    that addon also has the card's streams (it issued the card's ID, e.g.
    "abc:..."). With catalog_only, it alone is asked first, the same
    way as a catalog plugin.

    other_posts are the plugin's other posts of the opened film (see
    same_film_posts): it is asked for their streams too.

    live_channel (a live TV / IPTV channel) skips the Nuvio plugin scrapers:
    they look up films and episodes by TMDB ID and never have a channel's
    streams, but each was still asked and slowed the search by seconds.
    """
    search = _StreamSearch()
    search.provider_failures = {}  # name -> why it had no streams, see provider_failures
    search.imdb_id = imdb_id
    search.media_type = media_type
    search.season = season
    search.episode = episode
    search.title = title
    search.abort_event = abort_event
    search.ep_title = ep_title
    search.force_refresh = force_refresh
    search.provider_scope = provider_scope
    search.source_scope = source_scope
    search.known_tmdb_id = known_tmdb_id
    search.expected_year = expected_year
    search.live_channel = live_channel
    search.search_t0 = time.monotonic()
    search.search_label = f"{search.imdb_id}" + (f" S{search.season}E{search.episode}" if search.season is not None else "")

    if database.is_adult_content_hidden():
        check_item = {"id": search.imdb_id, "title": search.title}
        if _api.is_adult_item(check_item):
            print(f"[SAFE SEARCH] get_torrents_streamed blocked for filtered content: {search.imdb_id} - {search.title}")
            return []

    original_id = search.imdb_id
    # Callers may pass the full alias list used by metadata lookup. Addon
    # stream URLs and prefix checks require a single concrete provider ID.
    if isinstance(search.imdb_id, (list, tuple)):
        search.imdb_id = next((candidate for candidate in search.imdb_id if candidate), None)

    # Details pages already resolve the selected item to TMDB. Reuse that
    # verified ID for Nuvio scrapers instead of doing a second title/IMDb
    # lookup here. Accept either a numeric ID or the common tmdb:<id> form.
    search.known_tmdb_id = str(search.known_tmdb_id or "").strip()
    if search.known_tmdb_id.startswith("tmdb:"):
        search.known_tmdb_id = search.known_tmdb_id.split(":", 1)[1].split(":", 1)[0]
    if not search.known_tmdb_id.isdigit():
        search.known_tmdb_id = None

    search.expected_year = str(search.expected_year or "").strip()[:4]
    if len(search.expected_year) != 4 or not search.expected_year.isdigit():
        search.expected_year = ""
    requested_media_type = str(search.media_type or "movie").strip().lower()
    is_non_anime_media_request = requested_media_type in (
        "movie", "series", "show", "tvshow", "tv_show", "tv"
    )
    # Size guard for direct files: a film, not an episode (episodes and shorts can be small).
    search.is_movie_request = requested_media_type == "movie" and search.season is None and search.episode is None

    if not search.title and search.imdb_id:
        try:
            meta = tmdb_helper.get_tmdb_metadata(search.imdb_id, search.media_type or "movie")
            if meta and meta.get("title"):
                search.title = meta.get("title")
                if not search.expected_year and meta.get("year"):
                    search.expected_year = str(meta.get("year"))[:4]
        except Exception:
            pass

    search.film_language = {}

    print(
        f"[STREAM DEBUG] API start original_id={original_id!r} normalized_id={search.imdb_id!r} "
        f"media={search.media_type!r} season={search.season!r} episode={search.episode!r} force={search.force_refresh} "
        f"title={search.title!r} known_tmdb_id={search.known_tmdb_id!r} expected_year={search.expected_year!r}"
    )

    if not search.imdb_id:
        if callback: callback([], is_cached=False, is_complete=True)
        return []

    if search.abort_event and search.abort_event.is_set():
        if callback: callback([], is_cached=False, is_complete=True)
        return []

    if search.season is not None and search.episode is not None and isinstance(search.imdb_id, str) and ":" in search.imdb_id:
        parts = search.imdb_id.split(":")
        if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
            clean_base = ":".join(parts[:-2])
            if clean_base.startswith(("tt", "tmdb:")):
                search.imdb_id = clean_base
            elif clean_base == custom_plugin_route_id and any(
                    _api.addon_owns_item_id(a, clean_base) for a in database.get_addons() if a.get("enabled", True)):
                # "<card id>:1:1" is the page's stand-in for a card without an
                # episode list; its addon knows the card id only.
                search.imdb_id = _api.route_owner_own_id(clean_base, search.season, search.episode) or search.imdb_id
        elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
            search.imdb_id = parts[0]

    search.target_custom_route = None
    for cand in (custom_plugin_route_id, original_id):
        if is_custom_plugin_route_id(cand):
            search.target_custom_route = cand
            break
    # The card's own id at the addon that listed it, also when it has no colon.
    search.owner_card_id = search.target_custom_route or _api.card_route_id(custom_plugin_route_id or original_id)

    # A custom catalog item already has a provider-authored title and route.
    # Prefer that title over a possibly ambiguous TMDB title for stream
    # matching, especially for short films and catalog-only releases.
    search.route_title_is_adult = False
    if search.target_custom_route:
        route_catalog_title = str(catalog_title or "").strip()
        route_owned_by_addon = any(
            _api.addon_owns_item_id(a, search.target_custom_route) for a in database.get_addons() if a.get("enabled", True)
        )
        if not route_catalog_title and not route_owned_by_addon:
            # Plugin routes carry a URL slug ("sitename:https://.../title-2022/");
            # an addon's own id ("chan:<base64>") has no title in it.
            route_data = search.target_custom_route.split(":", 1)[1] if ":" in search.target_custom_route else ""
            route_path = urllib.parse.urlsplit(route_data).path
            route_slug = route_path.rstrip("/").split("/")[-1]
            route_catalog_title = route_slug.replace("-", " ").replace("_", " ").strip()
        if route_catalog_title:
            # Cleaning drops tags such as "[18+]"; remember them for the
            # adult-stream check in process_raw_streams.
            search.route_title_is_adult = bool(
                _STREAM_ADULT_MARKERS_RE.search(route_catalog_title)
                or ADULT_KEYWORD_REGEX.search(route_catalog_title)
            )
            clean_route_title, route_year = clean_media_title(route_catalog_title, search.media_type)
            if clean_route_title:
                search.title = clean_route_title
                if route_year:
                    search.expected_year = str(route_year)
                print(
                    f"[STREAM DEBUG] custom route catalog title selected "
                    f"title={search.title!r} year={search.expected_year!r} route={search.target_custom_route[:120]!r}"
                )

    from . import custom_plugins
    search.custom_plugins = custom_plugins  # STATE-IMPORT-COPY
    matching_custom_route_scraper, search.route_provider_name = _api.catalog_stream_plugin(
        search.media_type, search.target_custom_route, catalog_plugin_id)

    # Ask the opened catalog's own plugin first, in the background, before the
    # ID resolution and cache work below. Its streams are shown as soon as
    # they arrive and other sources get a short head start budget after it.
    search.catalog_scraper = matching_custom_route_scraper
    search.catalog_future = None
    search.catalog_started_at = time.monotonic()
    clean_source_scope_pre = str(search.source_scope).strip().lower() if search.source_scope else None
    search.catalog_cache_key = None
    catalog_cached = None  # parsed cards of a fresh earlier lookup
    if search.catalog_scraper is not None and clean_source_scope_pre != "torrent":
        search.catalog_cache_key = (
            get_stream_cache_key(search.target_custom_route or search.imdb_id, search.media_type, search.season, search.episode)
            + ":catalog:" + urllib.parse.quote(str(getattr(search.catalog_scraper, "id", "") or "").casefold(), safe="")
        )
        if not search.force_refresh:
            c_res = database.get_cached_streams(search.catalog_cache_key, max_age_hours=24, return_age=True)
            c_cards, c_age = c_res if isinstance(c_res, tuple) and len(c_res) == 2 else (c_res, None)
            if (
                isinstance(c_cards, list) and c_cards
                and c_age is not None and c_age < CATALOG_RESULT_MAX_AGE
                and not any(
                    not _is_cached_torrent_stream(c)
                    and database.is_stream_stale(c, max_age_seconds=CATALOG_RESULT_MAX_AGE)
                    for c in c_cards if isinstance(c, dict)
                )
            ):
                catalog_cached = [c for c in c_cards if isinstance(c, dict)]
                print(f"[STREAM DEBUG] catalog plugin result reused cards={len(catalog_cached)} age_seconds={c_age:.0f}")

    if catalog_cached is not None:
        # Asked a moment ago: hand its streams to the search as an answer
        # already in, so the plugin is not asked again.
        search.catalog_future = concurrent.futures.Future()
        search.catalog_future.set_result([_cached_stream_to_raw(c) for c in catalog_cached])
    elif (
        search.catalog_scraper is not None
        and clean_source_scope_pre != "torrent"
        and not (search.abort_event and search.abort_event.is_set())
    ):
        search.catalog_lookup_id = search.target_custom_route or search.imdb_id
        search.catalog_by_own_route = bool(search.target_custom_route)
        search.catalog_title_for_lookup = search.title
        search.catalog_year_for_lookup = search.expected_year
        search.catalog_tmdb_for_lookup = search.known_tmdb_id
        search.catalog_other_posts = list(other_posts or []) if search.catalog_by_own_route else []

        search.catalog_future = _CATALOG_FIRST_EXECUTOR.submit(search._run_catalog_plugin)

    if catalog_only and search.catalog_future is not None and not search.provider_scope:
        # Ask the opened catalog's plugin alone; everything else waits for the
        # page's "More" button, or for this plugin to come back empty.
        try:
            c_raw = search.catalog_future.result(timeout=CATALOG_ALONE_SECONDS)
        except concurrent.futures.TimeoutError:
            search._slog(f"opened catalog: no answer in {CATALOG_ALONE_SECONDS:.0f}s; asking every provider meanwhile")
            c_raw = []
        except Exception as e:
            print(f"[STREAM DEBUG] catalog-only lookup failed: {type(e).__name__}: {e}")
            c_raw = []
        if search.abort_event and search.abort_event.is_set():
            return []
        c_cards = search._parse_catalog_streams(search._filter_mismatched_movie_streams(list(c_raw or [])))
        if search.is_movie_request:
            c_cards = _api.drop_tiny_movie_files(c_cards, allow_network_probe=False)
        if _catalog_is_enough(c_cards, search.live_channel, tiering is not None):
            c_cards = [dict(c, catalog_scoped=True) for c in c_cards]
            print(f"[STREAM DEBUG] catalog-only result cards={len(c_cards)}; other sources not asked")
            if callback:
                callback(c_cards, is_cached=catalog_cached is not None, is_complete=True)
            return c_cards
        if c_cards:
            # Its streams stay (the search below reuses this lookup) and are
            # listed now; other sources are asked for more.
            print(f"[STREAM DEBUG] catalog lookup found {len(c_cards)} card(s); searching other sources")
            search._slog(f"opened catalog: {len(c_cards)} stream(s) listed; asking others too")
            if callback and _has_direct_media(c_cards):
                callback(c_cards, is_cached=False, is_complete=False)
        else:
            print("[STREAM DEBUG] catalog-only lookup found nothing; searching every source")

    if catalog_only and search.catalog_future is None and catalog_addon and not search.provider_scope:
        # A Stremio addon's catalog card: ask that addon alone first, as for
        # a catalog plugin. "More" (or an empty result) searches every
        # source: ID-based ones, then other catalogs, then title searches.
        try:
            a_cards = _api._get_torrents_streamed_all(
                original_id, search.media_type, search.season, search.episode, callback=None, title=search.title,
                abort_event=search.abort_event, ep_title=search.ep_title, force_refresh=search.force_refresh,
                provider_scope=catalog_addon, source_scope=search.source_scope,
                known_tmdb_id=search.known_tmdb_id, expected_year=search.expected_year,
                catalog_title=catalog_title, custom_plugin_route_id=custom_plugin_route_id,
                catalog_plugin_id=catalog_plugin_id, catalog_only=False,
                live_channel=search.live_channel) or []
        except Exception as e:
            print(f"[STREAM DEBUG] catalog addon-only lookup failed: {type(e).__name__}: {e}")
            a_cards = []
        if search.abort_event and search.abort_event.is_set():
            return []
        if _catalog_is_enough(a_cards, search.live_channel, tiering is not None):
            a_cards = [dict(c, catalog_scoped=True, from_opened_catalog=True)
                       for c in a_cards if isinstance(c, dict)]
            print(f"[STREAM DEBUG] catalog addon-only result addon={catalog_addon!r} "
                  f"cards={len(a_cards)}; other sources not asked")
            if callback:
                callback(a_cards, is_cached=False, is_complete=True)
            return a_cards
        print(f"[STREAM DEBUG] catalog addon {catalog_addon!r} found "
              f"{len(a_cards)} card(s); searching other sources")
        if callback and _has_direct_media(a_cards):
            callback([dict(c, from_opened_catalog=True) for c in a_cards if isinstance(c, dict)],
                     is_cached=False, is_complete=False)

    # Past this point the opened catalog's own result was not enough, so
    # every source is searched; in provider sets like any other search
    # (asking them all at once could stall Play behind the slowest).
    # Not "More" or "Search More Providers", which look for others.
    opened_first = catalog_only and (tiering or {}).get("goal") != "new"
    opened_name = str(getattr(search.catalog_scraper, "name", "") or catalog_addon or "").casefold()
    catalog_only = False

    # A channel or an event is no film, though one may have the same name:
    # only its own addon has its streams.
    from . import live_items
    is_broadcast = search.live_channel or live_items.is_broadcast_type(search.media_type)

    if search.target_custom_route and not is_broadcast:
        if not (isinstance(search.imdb_id, str) and search.imdb_id.startswith("tt")):
            route_tmdb_id = search.known_tmdb_id
            resolved_route_imdb = None
            try:
                # The post page's own IMDb link beats a TMDB title search.
                resolved_route_imdb = _api._verified_route_imdb(search.target_custom_route, search.title, search.media_type)
                if resolved_route_imdb and not route_tmdb_id:
                    route_tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(resolved_route_imdb, search.media_type)
            except Exception as e:
                print(f"[STREAM DEBUG] custom route page IMDb lookup failed: {e}")
            try:
                if not resolved_route_imdb and not route_tmdb_id and search.title:
                    route_tmdb_id = tmdb_helper.resolve_to_tmdb_id(search.target_custom_route, search.media_type, search.title, year=search.expected_year)
                if route_tmdb_id and not resolved_route_imdb:
                    is_tv_route = str(search.media_type or "").lower() in ("series", "tv", "show", "anime")
                    for _attempt in range(2):  # the TMDB lookup has a short timeout; retry once
                        resolved_route_imdb = tmdb_helper._tmdb_id_to_imdb(route_tmdb_id, "tv" if is_tv_route else "movie")
                        if resolved_route_imdb:
                            break
                    if not resolved_route_imdb:
                        print(f"[STREAM DEBUG] custom route has TMDB {route_tmdb_id!r} but no IMDb ID; providers get tmdb:{route_tmdb_id}")
            except Exception as e:
                print(f"[STREAM DEBUG] custom route IMDb resolution failed route={search.target_custom_route[:80]!r}: {e}")
            if route_tmdb_id and not search.known_tmdb_id:
                search.known_tmdb_id = str(route_tmdb_id)
            if resolved_route_imdb:
                print(
                    f"[STREAM DEBUG] custom route resolved for all providers "
                    f"route={search.target_custom_route[:80]!r} imdb={resolved_route_imdb!r} tmdb={search.known_tmdb_id!r}"
                )
                search.imdb_id = resolved_route_imdb
                if str(search.media_type or "").strip().lower() not in ("movie", "series", "tv", "show", "anime"):
                    # Addon catalogs label films "other"; resolved to
                    # an IMDb film, it is a movie, so movie-only addons are
                    # asked too, as Stremio does.
                    search.media_type = "movie"

    search.initial_custom_streams = []
    search.catalog_first_done = False

    if is_custom_plugin_route_id(str(search.imdb_id)) and not is_broadcast:
        canonical_id = f"tmdb:{search.known_tmdb_id}" if search.known_tmdb_id else None
        if not canonical_id and search.title:
            try:
                resolved_tmdb_id = tmdb_helper.resolve_to_tmdb_id(
                    str(search.imdb_id), search.media_type, search.title, year=search.expected_year
                )
                if resolved_tmdb_id:
                    canonical_id = f"tmdb:{resolved_tmdb_id}"
            except Exception as e:
                print(f"[STREAM DEBUG] Custom plugin route title resolution failed: {e}")
        if canonical_id:
            print(f"[STREAM DEBUG] Custom plugin route fallback to canonical {canonical_id!r}")
            search.imdb_id = canonical_id

    if str(search.imdb_id).startswith("http://") or str(search.imdb_id).startswith("https://"):
        parts = str(search.imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else (search.title or "Live Stream")
        stream_obj = [{
            "url": stream_url,
            "name": "Live Stream",
            "title": item_title,
            "behaviorHints": {"filename": "stream.mp3"}
        }]
        if callback: callback(stream_obj, is_cached=False, is_complete=True)
        return stream_obj

    if str(search.imdb_id).startswith("yt_id:"):
        from .youtube_resolve import extract_youtube_id
        yt_vid = extract_youtube_id(search.imdb_id)
        if not yt_vid:
            parts = str(search.imdb_id).split(":")
            yt_vid = parts[-1]
        watch_url = f"https://www.youtube.com/watch?v={yt_vid}"
        stream_title = search.ep_title or search.title or "YouTube Stream"
        stream_obj = [{
            "ytId": yt_vid,
            "url": watch_url,
            "name": "YouTube",
            "title": stream_title,
            "addon_name": "YouTube",
            "addon_names": ["YouTube"],
            "is_http": True,
            "is_youtube": True,
            "quality": "1080p",
            "behaviorHints": {"filename": f"{stream_title}.mp4"}
        }]
        if callback: callback(stream_obj, is_cached=False, is_complete=True)
        return stream_obj

    # A provider-filtered refresh has its own cache namespace. It can reuse
    # matching entries from the global cache for an immediate display, but it
    # must not make the all-provider cache appear freshly refreshed.
    base_cache_key = get_stream_cache_key(search.imdb_id, search.media_type, search.season, search.episode)
    search.provider_scope = str(search.provider_scope).strip() if search.provider_scope else None
    search.source_scope = str(search.source_scope).strip().lower() if search.source_scope else None
    if search.source_scope not in ("direct", "torrent"):
        search.source_scope = None
    provider_cache_suffix = (
        ":provider:" + urllib.parse.quote(search.provider_scope.casefold(), safe="")
        if search.provider_scope else ""
    )
    aggregate_cache_key = base_cache_key + provider_cache_suffix
    cache_key = aggregate_cache_key
    direct_source_cache_key = aggregate_cache_key + ":source:direct"
    torrent_source_cache_key = aggregate_cache_key + ":source:torrent"
    cache_res = database.get_cached_streams(aggregate_cache_key, max_age_hours=24, return_age=True)
    if isinstance(cache_res, tuple) and len(cache_res) == 2:
        cached, cache_age = cache_res
    else:
        cached, cache_age = cache_res, 0.0
    cached = list(cached) if isinstance(cached, (list, tuple)) else []

    if search.provider_scope:
        if cached:
            cached = [s for s in cached if _stream_has_exact_provider(s, search.provider_scope)]
        global_res = database.get_cached_streams(base_cache_key, max_age_hours=24, return_age=True)
        if isinstance(global_res, tuple) and len(global_res) == 2:
            global_cached, global_age = global_res
        else:
            global_cached, global_age = global_res, 0.0
        global_matches = [
            s for s in (global_cached or [])
            if _stream_has_exact_provider(s, search.provider_scope)
        ]
        if global_matches and (
            not cached
            or (global_age is not None and (cache_age is None or global_age < cache_age))
        ):
            cached = global_matches
            cache_age = global_age

    if not cached and not search.provider_scope and not search.source_scope:
        d_res = database.get_cached_streams(direct_source_cache_key, max_age_hours=24, return_age=True)
        t_res = database.get_cached_streams(torrent_source_cache_key, max_age_hours=24, return_age=True)
        d_cached = d_res[0] if isinstance(d_res, tuple) else d_res
        t_cached = t_res[0] if isinstance(t_res, tuple) else t_res
        if d_cached or t_cached:
            cached = _merge_parsed_streams(d_cached or [], t_cached or [])
            d_age = d_res[1] if isinstance(d_res, tuple) and d_res[1] is not None else 999999
            t_age = t_res[1] if isinstance(t_res, tuple) and t_res[1] is not None else 999999
            cache_age = min(d_age, t_age)
            if cache_age == 999999:
                cache_age = 0.0

    if cached:
        cached = [s for s in cached if not check_stream_rate_limit_warning(s)]
    aggregate_cached = list(cached or [])
    aggregate_cache_age = cache_age

    source_cache_key = None
    cache_candidates = aggregate_cached
    if search.source_scope:
        source_cache_key = aggregate_cache_key + ":source:" + search.source_scope
        source_res = database.get_cached_streams(source_cache_key, max_age_hours=24, return_age=True)
        if isinstance(source_res, tuple) and len(source_res) == 2:
            source_cached, source_cache_age = source_res
        else:
            source_cached, source_cache_age = source_res, 0.0
        source_cached = [
            s for s in (source_cached or [])
            if _stream_matches_source_scope(s, search.source_scope)
            and (not search.provider_scope or _stream_has_exact_provider(s, search.provider_scope))
            and not check_stream_rate_limit_warning(s)
        ]
        aggregate_candidates = [
            s for s in aggregate_cached
            if _stream_matches_source_scope(s, search.source_scope)
        ]
        if source_cached and (
            not aggregate_candidates
            or (source_cache_age is not None and (aggregate_cache_age is None or source_cache_age < aggregate_cache_age))
        ):
            cache_candidates = source_cached
            cache_age = source_cache_age
        else:
            cache_candidates = aggregate_candidates
            cache_age = aggregate_cache_age
        cached = [
            s for s in aggregate_cached
            if not _stream_matches_source_scope(s, search.source_scope)
        ] + list(cache_candidates)

    # Disabling plugin providers must also hide plugin cards that were cached
    # before the toggle (or by an earlier app session). Provider labels alone
    # cannot identify them reliably once grouping changes, so stream parsing
    # carries the explicit marker.
    if not plugins.is_plugins_enabled():
        cached = [s for s in cached if not s.get("is_nuvio_plugin")]
        cache_candidates = [s for s in cache_candidates if not s.get("is_nuvio_plugin")]

    # Drop cached Nuvio plugin streams that were fetched for a different TMDB
    # item.  This can happen when two movies share an IMDb ID in the cache (a
    # stale entry) or when the details page corrects the item ID after a first
    # lookup stored results under the old TMDB ID.  Stremio addon streams are
    # keyed by provider URL (which embeds the item ID) so they are not affected.
    if search.known_tmdb_id:

        wrong_before = sum(1 for s in cached if search._has_wrong_tmdb(s))
        if wrong_before:
            print(
                f"[STREAM DEBUG] dropping {wrong_before} cached plugin stream(s) "
                f"with wrong TMDB ID (expected {search.known_tmdb_id!r})"
            )
        cached = [s for s in cached if not search._has_wrong_tmdb(s)]
        cache_candidates = [s for s in cache_candidates if not search._has_wrong_tmdb(s)]

    search.title_kind = search._title_kind()
    # A film or series that is anime is what anime scrapers are for.
    is_non_anime_media_request = is_non_anime_media_request and search.title_kind != "anime"
    if is_non_anime_media_request and search.source_scope != "torrent":
        cached_type_scrapers = [
            scraper for scraper in plugins.get_all_scrapers()
            if plugins.scraper_is_anime_only(scraper)
        ]
        search.anime_only_ids = {str(scraper.get("id") or "") for scraper in cached_type_scrapers}
        search.anime_only_provider_names = {
            str(name).strip().casefold()
            for scraper in cached_type_scrapers
            for name in (scraper.get("name"), scraper.get("raw_id"))
            if name
        }
        if search.anime_only_ids:

            before_cache_type_filter = len(cached)
            cached = [s for s in cached if search._keep_non_anime_cache_stream(s)]
            cache_candidates = [s for s in cache_candidates if search._keep_non_anime_cache_stream(s)]
            if len(cached) != before_cache_type_filter:
                print(
                    f"[STREAM DEBUG] removed cached anime-only Nuvio direct streams "
                    f"count={before_cache_type_filter - len(cached)}"
                )

    cached = search._filter_mismatched_movie_streams(cached)
    cache_candidates = search._filter_mismatched_movie_streams(cache_candidates)
    if search.is_movie_request:
        # Cached cards are shown at once, so only sizes already known count here.
        cached = _api.drop_tiny_movie_files(cached, allow_network_probe=False)
        cache_candidates = _api.drop_tiny_movie_files(cache_candidates, allow_network_probe=False)

    print(
        f"[STREAM DEBUG] cache key={cache_key!r} cards={len(cached or [])} "
        f"age_seconds={cache_age!r} force={search.force_refresh} "
        f"provider_scope={search.provider_scope!r} source_scope={search.source_scope!r}"
    )

    # Torrent entries can remain useful longer, but direct HTTP links still
    # need their own expiry and age checks even in a mixed result set.
    has_torrents = bool(
        any(_is_cached_torrent_stream(s) for s in cache_candidates)
        if search.source_scope else any(_is_cached_torrent_stream(s) for s in (cached or []))
    )
    max_fresh_age = 1800 if search.source_scope == "direct" or (not search.source_scope and not has_torrents) else 7200
    usable_cached = [
        s for s in (cached or [])
        if _is_cached_torrent_stream(s) or not database.is_stream_stale(s, max_age_seconds=1800)
    ]
    usable_cache_candidates = [
        s for s in (cache_candidates or [])
        if _is_cached_torrent_stream(s) or not database.is_stream_stale(s, max_age_seconds=1800)
    ]
    search.actual_media = search.media_type
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    print(f"[STREAM DEBUG] enabled addons={len(addons)} media={search.actual_media!r}")

    all_stream_addons = [
        a for a in addons
        if not a.get("manifest_url", "").startswith("builtin://")
        and _api.has_stream_resource(a, media_type=search.actual_media)
        and (
            not search.provider_scope
            or str(a.get("name") or "").strip().casefold() == search.provider_scope.casefold()
        )
    ]

    direct_stream_addons = [a for a in all_stream_addons if not is_torrent_addon(a)]
    search.torrent_stream_addons = [a for a in all_stream_addons if is_torrent_addon(a)]

    if search.source_scope == "direct":
        all_stream_addons = direct_stream_addons
        search.torrent_stream_addons = []
    elif search.source_scope == "torrent":
        all_stream_addons = search.torrent_stream_addons
        direct_stream_addons = []

    plugin_scrapers = (
        plugins.get_enabled_scrapers_for_type(search.actual_media)
        if plugins.is_plugins_enabled()
        else []
    )
    if search.source_scope == "torrent":
        plugin_scrapers = [s for s in plugin_scrapers if plugins.is_torrent_capable_scraper(s)]
    elif search.source_scope == "direct":
        plugin_scrapers = [s for s in plugin_scrapers if not plugins.is_torrent_capable_scraper(s)]
    if is_non_anime_media_request and search.source_scope != "torrent":
        anime_only_scrapers = [s for s in plugin_scrapers if plugins.scraper_is_anime_only(s)]
        if search.source_scope == "direct":
            plugin_scrapers = [s for s in plugin_scrapers if not plugins.scraper_is_anime_only(s)]
        else:
            # A mixed search still preserves explicitly torrent-capable anime
            # scrapers, but they cannot contribute direct streams to a regular
            # TV-series request.
            plugin_scrapers = [
                s for s in plugin_scrapers
                if not plugins.scraper_is_anime_only(s) or plugins.is_torrent_capable_scraper(s)
            ]
        if anime_only_scrapers:
            print(
                f"[STREAM DEBUG] filtered anime-only Nuvio scrapers for non-anime request "
                f"request count={len(anime_only_scrapers)} source_scope={search.source_scope!r}"
            )
    if search.provider_scope:
        plugin_scrapers = [
            s for s in plugin_scrapers
            if plugins.get_scraper_provider_name(s).strip().casefold() == search.provider_scope.casefold()
            or str(s.get("name") or "").strip().casefold() == search.provider_scope.casefold()
        ]
    plugin_scrapers = [
        s for s in plugin_scrapers
        if not plugins.is_scraper_in_cooldown(s.get("id"))
    ]
    if search.live_channel and plugin_scrapers:
        print(f"[STREAM DEBUG] live channel: skipping {len(plugin_scrapers)} Nuvio plugin scrapers")
        plugin_scrapers = []
    plugin_scrapers_before_dedup = len(plugin_scrapers)
    plugin_scrapers = plugins.sort_scrapers_by_health(plugins.deduplicate_scrapers(plugin_scrapers))

    from . import custom_plugins
    search.custom_plugins = custom_plugins  # STATE-IMPORT-COPY
    enabled_custom_scrapers = (
        search.custom_plugins.get_enabled_scrapers_for_type(search.actual_media)
        if search.custom_plugins.scrapers_enabled()
        else []
    )

    if search.source_scope == "torrent":
        # Torrent-only search: custom torrent plugins
        # may be the only torrent sources installed.
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if search._custom_is_torrent(s)]
    elif torrents_disabled():
        # Preferences > Disable Torrents: do not ask torrent plugins; magnets
        # from any other plugin are dropped in get_torrents_streamed. A
        # Direct-only search still asks them all: some return
        # both kinds, and only their direct links are kept.
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if not search._custom_is_torrent(s)]
    if search.provider_scope:
        enabled_custom_scrapers = [
            s for s in enabled_custom_scrapers
            if getattr(s, "name", "").strip().casefold() == search.provider_scope.casefold()
            or getattr(s, "id", "").strip().casefold() == search.provider_scope.casefold()
        ]
    asked_last = set()
    if not search.provider_scope and not search.live_channel:
        from . import provider_focus
        first, later, skipped = provider_focus.sort_out(
            enabled_custom_scrapers, search.title_kind,
            [getattr(search.catalog_scraper, "name", None), *((tiering or {}).get("pinned") or ())])
        enabled_custom_scrapers = first + later
        asked_last = {str(getattr(s, "name", "")).strip().casefold() for s in later}
        if skipped:
            search._slog(f"title is {search.title_kind or 'of unknown kind'}: {len(skipped)} provider(s) of other kinds not asked")

    # Tiered search (stream_tiers): only the providers of the tiers in
    # tiering["search"]; a TierGate starts those tiers one after another.
    search.tier_names = None
    search.tier_fresh_names = None
    tier_of = {}
    tier_count = 0
    tier_auto = False
    tier_not_asked = []
    if tiering is not None and not search.provider_scope and not catalog_only and not search.live_channel:
        from . import stream_tiers, app_prefs
        search.stream_tiers = stream_tiers  # STATE-IMPORT-COPY
        search.app_prefs = app_prefs  # STATE-IMPORT-COPY

        tier_eligible = [
            # Torrent addons are asked after every direct provider: the ID
            # sets are for direct streams.
            (a.get("name"), search.stream_tiers.TORRENT_KIND if is_torrent_addon(a)
             else search._tier_kind(a.get("name"), search.app_prefs._addon_stream_kind(a)))
            for a in all_stream_addons
        ]
        # So are torrent Nuvio plugins and custom torrent plugins:
        # they look titles up by ID too.
        tier_eligible += [
            (s.get("name"), search.stream_tiers.TORRENT_KIND if plugins.is_torrent_capable_scraper(s)
             else search._tier_kind(s.get("name"), search.app_prefs.PROVIDER_ID))
            for s in plugin_scrapers
        ]
        tier_eligible += [
            (getattr(s, "name", ""), search.stream_tiers.TORRENT_KIND if is_torrent_addon({
                "name": getattr(s, "name", ""), "id": getattr(s, "id", ""),
                "description": getattr(s, "description", ""),
            }) else search._tier_kind(
                getattr(s, "name", ""),
                search.app_prefs.PROVIDER_ID if str(getattr(s, "lookup", "") or "").lower() == "id"
                else search.app_prefs.PROVIDER_TITLE,
            ))
            for s in enabled_custom_scrapers
        ]
        if not tiering.get("title_language") and str(search.imdb_id).startswith("tt"):
            # The page's details were not loaded yet, or the card has the
            # provider's own ID: streams naming no language did not count.
            try:
                tiering["title_language"] = tmdb_helper.original_language_for(
                    search.imdb_id, search.media_type, search.known_tmdb_id) or ""
            except Exception as e:
                print(f"[STREAM DEBUG] title language not known: {e}")
        if not tiering.get("plan"):
            in_turn = [[p for p in tier_eligible if (str(p[0]).strip().casefold() in asked_last) == last]
                       for last in (False, True)]
            tiering["plan"] = [tier for providers in in_turn if providers for tier in search.stream_tiers.build_plan(
                providers, tiering.get("size") or search.stream_tiers.tier_size(), tiering.get("pinned") or (),
                title_key=tiering.get("title_key"))]
        tier_plan = tiering["plan"]
        tier_start, tier_stop = tiering.get("search") or (0, None)
        tier_stop = len(tier_plan) if tier_stop is None else min(tier_stop, len(tier_plan))
        tier_auto = bool(tiering.get("auto", True))
        for rel, tier in enumerate(tier_plan[tier_start:tier_stop]):
            for n in tier:
                tier_of.setdefault(str(n).strip().casefold(), rel)
        if tiering.get("include_unplanned"):
            planned = {str(n).strip().casefold() for tier in tier_plan for n in tier}
            for n, _k in tier_eligible:
                if str(n).strip().casefold() not in planned:
                    tier_of.setdefault(str(n).strip().casefold(), 0)
        tier_count = max(1, tier_stop - tier_start)
        search.tier_names = set(tier_of)
        # A cached result is fresh when the first tier to ask already answered.
        search.tier_fresh_names = {n for n, rel in tier_of.items() if rel == 0} if tier_auto else set(search.tier_names)
        tier_not_asked = [n for n, _k in tier_eligible if str(n).strip().casefold() not in search.tier_names]
        tiering["opened_to"] = tier_start + (1 if tier_auto else tier_count)

        all_stream_addons = [a for a in all_stream_addons if search._in_tier(a.get("name"))]
        direct_stream_addons = [a for a in direct_stream_addons if search._in_tier(a.get("name"))]
        search.torrent_stream_addons = [a for a in search.torrent_stream_addons if search._in_tier(a.get("name"))]
        plugin_scrapers = [s for s in plugin_scrapers if search._in_tier(s.get("name"))]
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if search._in_tier(getattr(s, "name", ""))]
        print(
            f"[STREAM DEBUG] tier search tiers={tier_start}-{tier_stop - 1} of {len(tier_plan)} "
            f"auto={tier_auto} first={sorted(search.tier_fresh_names)!r} later={len(tier_not_asked)}"
        )
        search._slog(
            f"search {search.title!r} (audio {tiering.get('title_language') or '?'}): "
            f"tiers {tier_start + 1}-{tier_stop} of {len(tier_plan)} "
            f"({'one after another' if tier_auto else 'all at once'}); first: "
            + ", ".join(n for n in (tier_plan[tier_start] if tier_start < len(tier_plan) else []))
        )

    has_cached_plugins = any(s.get("is_nuvio_plugin") for s in (cache_candidates or []))
    has_cached_addons = any(
        not s.get("is_nuvio_plugin") and not s.get("is_custom_plugin")
        for s in (cache_candidates or [])
    )
    has_cached_custom = any(s.get("is_custom_plugin") for s in (cache_candidates or []))
    missing_plugin_streams = bool(
        plugins.is_plugins_enabled()
        and plugin_scrapers
        and not has_cached_plugins
        and not search.provider_scope
    )
    has_non_youtube_custom = any(
        getattr(s, "id", "") != "custom.youtube" for s in enabled_custom_scrapers
    )
    missing_custom_streams = bool(
        bool(enabled_custom_scrapers)
        and has_non_youtube_custom
        and not has_cached_custom
        and not search.provider_scope
    )
    missing_addon_streams = bool(
        all_stream_addons
        and not has_cached_addons
        and not search.provider_scope
    )
    # A lookup that ran out of time before every provider answered was saved
    # without those providers; ask them again rather than serving it as fresh.
    all_cache_gaps = database.get_stream_cache_gaps(cache_key) if not search.provider_scope else []
    cache_gaps = all_cache_gaps
    if search.tier_names is not None:
        # Providers of later tiers are gaps too, but not this round's to fill.
        cache_gaps = [g for g in all_cache_gaps if str(g).strip().casefold() in search.tier_fresh_names]
    if cache_gaps:
        print(f"[STREAM DEBUG] cached result is missing timed-out providers={cache_gaps!r}; refreshing")
    is_fresh = bool(
        cache_candidates and len(usable_cache_candidates) == len(cache_candidates)
        and not search.force_refresh
        and not cache_gaps
        and not missing_plugin_streams
        and not missing_custom_streams
        and not missing_addon_streams
        and cache_age is not None
        and cache_age < max_fresh_age
    )

    usable_cached = _mark_opened_catalog(usable_cached, search.route_provider_name)
    if is_fresh:
        print(f"[STREAM DEBUG] cache hit: returning {len(cached or [])} fresh cards without provider requests")
        search._slog(f"cache hit: {len(usable_cached)} card(s), no provider asked")
        if callback: callback(usable_cached, is_cached=True, is_complete=True)
        return usable_cached

    if usable_cached and callback:
        print(f"[STREAM DEBUG] delivering {len(usable_cached)} usable cached cards while provider refresh runs")
        callback(usable_cached, is_cached=True, is_complete=False)

    # Give the opened catalog's plugin a head start: show its streams on top
    # before the other providers are asked, so they are never buried or late.
    if search.catalog_future is not None:
        head_start_left = CATALOG_FIRST_HEAD_START - (time.monotonic() - search.catalog_started_at)
        first_streams = search._collect_catalog_first(head_start_left)
        if search.abort_event and search.abort_event.is_set():
            return []
        if first_streams and callback:
            parsed_first = process_raw_streams(list(first_streams), season=search.season, episode=search.episode, ep_title=search.ep_title, title=search.title, expected_year=search.expected_year, preferred_provider=search.route_provider_name, title_is_adult=search.route_title_is_adult)
            search.first_keys = {(s.get("hash"), s.get("file_index")) for s in parsed_first}
            merged_first = parsed_first + [
                s for s in usable_cached
                if isinstance(s, dict) and (s.get("hash"), s.get("file_index")) not in search.first_keys
            ]
            print(f"[STREAM DEBUG] delivering {len(parsed_first)} catalog plugin card(s) before other providers")
            callback(merged_first, is_cached=False, is_complete=False)

    print(
        f"[STREAM DEBUG] stream-capable addons={len(all_stream_addons)} "
        f"plugins={len(plugin_scrapers)} unique/{plugin_scrapers_before_dedup} enabled "
        f"custom_plugins={len(enabled_custom_scrapers)} "
        f"provider_scope={search.provider_scope!r} "
        f"names={[a.get('name', 'Unknown') for a in all_stream_addons]}"
    )
    if not all_stream_addons and not plugin_scrapers and not enabled_custom_scrapers:
        print(f"[STREAM DEBUG] no stream-capable addons, plugins or custom scrapers; returning cached cards={len(cached or [])}")
        if callback: callback(usable_cached, is_cached=False, is_complete=True)
        return usable_cached

    search.refresh_started_at = time.time()
    timed_out_providers = []

    search.provider_timeout, provider_retries = _get_stream_provider_options()
    search.custom_plugin_timeout = get_custom_plugin_timeout()
    retry_backoff_budget = sum(min(1.5 * (2 ** attempt), 4.0) for attempt in range(provider_retries))
    # Each retry reacquires a host slot (bounded to 4s) before making the HTTP
    # request. Use one total deadline for collection, including all attempts.
    provider_collection_timeout = (4.0 + search.provider_timeout) * (provider_retries + 1) + retry_backoff_budget + 1.0
    print(
        f"[STREAM DEBUG] provider policy timeout={search.provider_timeout}s retries={provider_retries} "
        f"collection_budget={provider_collection_timeout:.1f}s"
    )

    all_raw_streams = list(search.initial_custom_streams)
    search.catalog_seeded = search.catalog_first_done
    if cached and not search.force_refresh:
        cache_seed_streams = usable_cache_candidates if search.source_scope else usable_cached
        for c in cache_seed_streams:
            raw = _cached_stream_to_raw(c)
            all_raw_streams.append(raw)

    final_streams = None
    # When a provider-encoded ID (e.g. dsx:...) resolves to a canonical tt id,
    # the details page may fetch the same item again under that tt id. Mirror
    # the results into its cache key so the second pass does not re-hit every
    # provider.
    alias_cache_ids = []

    title_search_addons = []
    search.search_title = str(search.title or catalog_title or "").strip()
    try:
        from . import app_prefs
        search.app_prefs = app_prefs  # STATE-IMPORT-COPY
        title_search_on = bool(search.app_prefs.get("streams_search_addon_catalogs"))
    except Exception:
        title_search_on = False
    if title_search_on and search.search_title:
        for addon in direct_stream_addons:
            # The addon that issued the requested id already answers for it.
            if _api.addon_owns_item_id(addon, str(search.imdb_id or "")) and not str(search.imdb_id or "").startswith(("tt", "tmdb:")):
                continue
            if search.target_custom_route and _api.addon_owns_item_id(addon, search.target_custom_route):
                continue
            if _api._get_search_catalogs_for_addon(addon, "other", cache_only=True) or \
                    _api._get_search_catalogs_for_addon(addon, "series" if search.season is not None else "movie", cache_only=True):
                title_search_addons.append(addon)
        if title_search_addons:
            print(f"[STREAM DEBUG] title search addons={[a.get('name') for a in title_search_addons]} title={search.search_title!r}")

    search.alt_titles_box = []
    search.alt_titles_lock = threading.Lock()

    total_providers = len(all_stream_addons) + len(plugin_scrapers) + len(enabled_custom_scrapers) + len(title_search_addons)
    max_workers_limit = 24
    num_workers = min(max(total_providers, 4), max_workers_limit) if total_providers > 0 else 1
    search.tier_gate = None
    search.provider_answers = {}
    if search.tier_names is not None and total_providers > 0:
        from . import stream_tiers
        search.stream_tiers = stream_tiers  # STATE-IMPORT-COPY
        search.tier_gate = search.stream_tiers.TierGate(tier_of, tier_count, auto=tier_auto, abort_event=search.abort_event,
                                          slots=max_workers_limit)
        tiering["gate"] = search.tier_gate  # the details page lists tier_gate.asking()
        if opened_first and _has_direct_media(search.initial_custom_streams):
            search.tier_gate.count_opened(search.initial_custom_streams, tiering.get("title_language") or "")
        if (tiering.get("goal") != "new"
                and search.tier_gate.note_preferred(usable_cached, tiering.get("title_language") or "")):
            # The cache already has enough preferred streams: refresh the
            # first tier only. Fewer still count towards the search's goal.
            search.tier_gate.mark_satisfied()
        # Every request is submitted now; a later tier's waits for its turn
        # without a worker slot (the gate allows max_workers_limit at once).
        num_workers = min(total_providers + 4, 256)

    if num_workers > 0 and total_providers > 0:
        if search.abort_event and search.abort_event.is_set():
            return []
        try:
            # Explicit executor: the `with` form waits for every worker on exit,
            # which nullifies the wait() timeout handled inside the loop.
            search.executor = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers)
        except RuntimeError:
            return []
        search.future_to_addon = {}
        search.provider_answers = {}  # name -> (stream count, seconds, timed out), see stream_tiers
        direct_futures_by_url = {}
        search.futures = set()
        search.plugin_futures = set()
        search.queried_addon_urls = set()
        queried_plugin_ids = set()
        effective_collection_timeout = provider_collection_timeout
        if enabled_custom_scrapers:
            # Custom plugins may use their whole time limit.
            effective_collection_timeout = max(effective_collection_timeout, search.custom_plugin_timeout + 6.0)
        if search.catalog_future is not None and not search.catalog_future.done():
            # The opened catalog's plugin may need its whole time limit.
            effective_collection_timeout = max(
                effective_collection_timeout,
                CATALOG_PLUGIN_TIMEOUT + 6.0 - (time.monotonic() - search.catalog_started_at),
            )
        collection_deadline = time.monotonic() + effective_collection_timeout
        print(f"[STREAM DEBUG] effective provider collection budget={effective_collection_timeout:.1f}s")

        try:

            scoped_provider_cooling = bool(
                search.provider_scope
                and all_stream_addons
                and all(
                    _api.is_provider_in_cooldown(_get_provider_host(a.get("manifest_url", "")))
                    for a in all_stream_addons
                )
            )
            if scoped_provider_cooling:
                print(f"[STREAM DEBUG] skipping ID resolution: scoped provider {search.provider_scope!r} is cooling down")

            if not (search.abort_event and search.abort_event.is_set()) and not scoped_provider_cooling:
                search.resolve_future = search.executor.submit(search.resolve_and_submit)
            else:
                search.resolve_future = None

            # Direct stream providers:
            # 1. Plugin scrapers (Nuvio) & Custom drop-in plugins
            search.initial_tmdb_id = search.known_tmdb_id
            if not search.initial_tmdb_id and (plugin_scrapers or enabled_custom_scrapers):
                search.initial_tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(search.imdb_id, search.actual_media, search.title, year=search.expected_year)
                if search.initial_tmdb_id:
                    print(
                        f"[STREAM DEBUG] TMDB ID resolved from title for plugins: "
                        f"id={search.imdb_id!r} title={search.title!r} → tmdb_id={search.initial_tmdb_id!r} "
                        f"(known_tmdb_id was not supplied by the details page)"
                    )
                else:
                    print(
                        f"[STREAM DEBUG] No TMDB ID available for plugins: "
                        f"id={search.imdb_id!r} title={search.title!r} — plugin scrapers will wait for ID resolver"
                    )

            later_custom_scrapers = []
            for c_scraper in sorted(enabled_custom_scrapers or [], key=search._custom_search_tier):
                if search.abort_event and search.abort_event.is_set():
                    return []
                if search._custom_search_tier(c_scraper) == 0:
                    search._submit_custom(c_scraper)
                else:
                    later_custom_scrapers.append(c_scraper)

            # 2. Direct Stremio addons (if any)
            for addon in direct_stream_addons:
                if search.abort_event and search.abort_event.is_set():
                    return []
                m_url = addon.get("manifest_url", "")
                if _api.has_stream_resource(addon, media_type=search.actual_media, item_id=search.imdb_id):
                    print(f"[STREAM DEBUG] direct ID accepted direct addon={addon.get('name')!r} id={search.imdb_id!r}")
                    d_fut = search.executor.submit(search._job(addon.get("name"), search.fetch_from_addon), addon, search.imdb_id)
                    search.future_to_addon[d_fut] = (addon, search.imdb_id)
                    search.futures.add(d_fut)
                    search.queried_addon_urls.add(m_url)
                    direct_futures_by_url[m_url] = d_fut
                else:
                    print(f"[STREAM DEBUG] direct ID not supported direct addon={addon.get('name')!r} id={search.imdb_id!r}")
                search._ask_owner(addon)

            # 2b. Optional: find the title by name in each addon's own catalogs
            # and ask for those entries (an addon lists "Roktofolok [Hindi]"
            # under its own id and has nothing for the TMDb id).
            for addon in title_search_addons:
                if search.abort_event and search.abort_event.is_set():
                    return []
                # It mostly waits for the addon's direct lookup: no worker slot.
                t_fut = search.executor.submit(
                    search._job(addon.get("name"), search.fetch_by_title_search, use_slot=False),
                    addon, direct_futures_by_url.get(addon.get("manifest_url", "")))
                search.future_to_addon[t_fut] = (addon, None)
                search.futures.add(t_fut)

            # 2c. Custom plugins with their own catalog, then title-searching ones.
            for c_scraper in later_custom_scrapers:
                if search.abort_event and search.abort_event.is_set():
                    return []
                search._submit_custom(c_scraper)

            # 3. Nuvio plugin scrapers
            if search.initial_tmdb_id and plugin_scrapers:
                for scraper in plugin_scrapers:
                    if search.abort_event and search.abort_event.is_set():
                        return []
                    print(f"[STREAM DEBUG] direct TMDB ID accepted plugin={scraper.get('name')!r} tmdb_id={search.initial_tmdb_id!r}")
                    p_fut = search.executor.submit(search._job(scraper.get("name"), search.fetch_from_plugin), scraper, search.initial_tmdb_id)
                    search.future_to_addon[p_fut] = (scraper, search.initial_tmdb_id)
                    search.futures.add(p_fut)
                    search.plugin_futures.add(p_fut)
                    queried_plugin_ids.add(scraper.get("id"))

            # 4. Torrent addons staging:
            search.torrent_addons_submitted = False
            search.latest_resolved_ids = []

            has_direct_providers = bool(
                search.source_scope != "torrent"
                and (plugin_scrapers or direct_stream_addons or enabled_custom_scrapers)
            )
            if not has_direct_providers:
                search._submit_torrent_addons()

            direct_priority_deadline = time.monotonic() + 1.5 if (has_direct_providers and search.torrent_stream_addons and not search.torrent_addons_submitted) else 0.0

            if search.resolve_future:
                search.futures.add(search.resolve_future)

            first_stream_at = None
            last_incremental_cb_at = 0.0
            timed_out_providers = []

            enough_at = None
            while search.futures:
                if search.abort_event and search.abort_event.is_set():
                    return []

                if search.tier_gate is not None and search.tier_gate.step(bool(all_raw_streams), search._opened_tiers_answered()):
                    print(f"[STREAM DEBUG] tier search: starting tier {search.tier_gate.opened + 1} of {search.tier_gate.count}")
                    search._slog(f"tier {tier_start + search.tier_gate.opened + 1} started: " + ", ".join(
                        sorted(n for n, rel in tier_of.items() if rel == search.tier_gate.opened)))

                if not search.torrent_addons_submitted and search.torrent_stream_addons:
                    has_direct_streams = any(is_direct_stream(s) for s in all_raw_streams)
                    deadline_passed = (time.monotonic() >= direct_priority_deadline)
                    all_direct_done = all(f.done() for f in search.future_to_addon.keys() if f != search.resolve_future)
                    if has_direct_streams or deadline_passed or all_direct_done:
                        search._submit_torrent_addons()

                if all_raw_streams and first_stream_at is None:
                    first_stream_at = time.monotonic()

                active_deadline = collection_deadline + (search.tier_gate.held if search.tier_gate is not None else 0.0)
                hard_deadline = active_deadline
                resolve_pending = bool(search.resolve_future and search.resolve_future in search.futures)
                plugin_pending = bool(search.plugin_futures & search.futures)
                if (
                    first_stream_at is not None
                    and not resolve_pending
                    and not plugin_pending
                    and (search.torrent_addons_submitted or not search.torrent_stream_addons)
                ):
                    # After the first stream, the rest get the user's provider
                    # timeout (Preferences → Provider Request Timeout), not a
                    # fixed grace that could cut off slower providers.
                    active_deadline = min(hard_deadline, first_stream_at + float(search.provider_timeout))

                if not search.torrent_addons_submitted and search.torrent_stream_addons:
                    wait_timeout = max(0.0, min(direct_priority_deadline - time.monotonic(), active_deadline - time.monotonic()))
                else:
                    wait_timeout = max(0.0, active_deadline - time.monotonic())
                enough_found = opened_first and search.tier_gate is not None and search.tier_gate.satisfied
                if enough_found:
                    # Those still asked get a moment, not their whole time.
                    if enough_at is None:
                        enough_at = time.monotonic()
                    active_deadline = min(active_deadline, enough_at + OPENED_ENOUGH_GRACE_SECONDS)
                    wait_timeout = min(wait_timeout, max(0.0, active_deadline - time.monotonic()))
                next_tier_at = search.tier_gate.next_open_at() if search.tier_gate is not None else None
                if next_tier_at is not None:
                    wait_timeout = min(wait_timeout, max(0.0, next_tier_at - time.monotonic()))

                done, search.futures = concurrent.futures.wait(search.futures, return_when=concurrent.futures.FIRST_COMPLETED, timeout=wait_timeout)
                if search.abort_event and search.abort_event.is_set():
                    return []
                if not done:
                    if not search.torrent_addons_submitted and search.torrent_stream_addons:
                        search._submit_torrent_addons()
                        continue
                    if next_tier_at is not None and time.monotonic() < active_deadline:
                        continue  # time to start the next tier (top of the loop)
                    if search.tier_gate is not None:
                        search.tier_gate.cancel()
                    timed_out_providers = sorted({
                        str((search.future_to_addon[f][0] or {}).get("name") or "Unknown")
                        for f in search.futures if f in search.future_to_addon
                        and (search.tier_gate is None or search.tier_gate.is_open((search.future_to_addon[f][0] or {}).get("name")))
                    })
                    for name in timed_out_providers:
                        if name not in search.provider_answers and not enough_found:
                            search.provider_answers[name] = (0, time.time() - search.refresh_started_at, True)
                            search._note_failure(name, provider_failures.TIMEOUT)
                    print(f"[STREAM DEBUG] provider collection timed out pending={len(search.futures)} providers={timed_out_providers!r}")
                    search._slog(("enough found, not waiting for: " if enough_found else "timed out waiting for: ") + ", ".join(timed_out_providers))
                    break

                batch_new_streams = False
                batch_last_addon = None
                for future in done:
                    if future == search.resolve_future:
                        try:
                            resolved_ids = future.result() or []
                            search.latest_resolved_ids = resolved_ids
                            if resolved_ids:
                                from .tmdb_helper import _decode_provider_item_id
                                is_encoded_id = bool(_decode_provider_item_id(search.imdb_id))
                                target_addons = all_stream_addons if search.torrent_addons_submitted else direct_stream_addons
                                for addon in target_addons:
                                    if search.abort_event and search.abort_event.is_set():
                                        return []
                                    m_url = addon.get("manifest_url", "")
                                    # Never query an addon twice for the same media item!
                                    if m_url in search.queried_addon_urls:
                                        continue
                                    for cur_id in resolved_ids:
                                        if _api.has_stream_resource(addon, media_type=search.actual_media, item_id=cur_id):
                                            print(f"[STREAM DEBUG] resolved ID accepted addon={addon.get('name')!r} id={cur_id!r}")
                                            new_fut = search.executor.submit(search._job(addon.get("name"), search.fetch_from_addon), addon, cur_id)
                                            search.future_to_addon[new_fut] = (addon, cur_id)
                                            search.queried_addon_urls.add(m_url)
                                            search.futures.add(new_fut)
                                            break
                                if is_encoded_id:
                                    canonical_id = next(
                                        (str(i) for i in resolved_ids if str(i).startswith("tt")),
                                        None,
                                    )
                                    if canonical_id and canonical_id != search.imdb_id and canonical_id not in alias_cache_ids:
                                        alias_cache_ids.append(canonical_id)

                            if plugin_scrapers and len(queried_plugin_ids) < len(plugin_scrapers):
                                resolved_tmdb = None
                                for cand in (resolved_ids or []):
                                    s_cand = str(cand)
                                    if s_cand.startswith("tmdb:"):
                                        resolved_tmdb = s_cand.split("tmdb:", 1)[1].split(":", 1)[0]
                                        if resolved_tmdb.isdigit():
                                            break
                                        resolved_tmdb = None
                                    elif s_cand.isdigit():
                                        resolved_tmdb = s_cand
                                        break
                                if not resolved_tmdb:
                                    resolved_tmdb = search.known_tmdb_id or tmdb_helper.resolve_tmdb_id_for_kind(
                                        search.imdb_id, search.actual_media, search.title, year=search.expected_year
                                    )
                                plugin_target_id = resolved_tmdb or (
                                    search.imdb_id if isinstance(search.imdb_id, str) and search.imdb_id.startswith("tt") else None
                                )
                                if plugin_target_id:
                                    for scraper in plugin_scrapers:
                                        if scraper.get("id") not in queried_plugin_ids:
                                            if search.abort_event and search.abort_event.is_set():
                                                return []
                                            print(f"[STREAM DEBUG] resolved ID accepted plugin={scraper.get('name')!r} target_id={plugin_target_id!r}")
                                            new_fut = search.executor.submit(search._job(scraper.get("name"), search.fetch_from_plugin), scraper, plugin_target_id)
                                            search.future_to_addon[new_fut] = (scraper, plugin_target_id)
                                            queried_plugin_ids.add(scraper.get("id"))
                                            search.futures.add(new_fut)
                                            search.plugin_futures.add(new_fut)
                        except Exception as e:
                            print(f"Error resolving IDs: {e}")
                    else:
                        addon_obj = None
                        try:
                            addon_orig_info = search.future_to_addon.get(future, (None, None))
                            addon_obj = addon_orig_info[0] if addon_orig_info else None
                            addon_name, streams = future.result()
                            if search.tier_gate is not None and streams is search.stream_tiers.NOT_ASKED:
                                continue  # its tier never started
                            if (
                                isinstance(addon_obj, dict)
                                and not addon_obj.get("manifest_url")  # a scraper, not a Stremio addon
                                and is_non_anime_media_request
                                and plugins.scraper_is_anime_only(addon_obj)
                            ):
                                before_type_filter = len(streams or [])
                                streams = [s for s in (streams or []) if is_torrent_stream(s)]
                                if len(streams) != before_type_filter:
                                    print(
                                        f"[STREAM DEBUG] removed direct output from anime-only Nuvio scraper "
                                        f"provider={addon_name!r} count={before_type_filter - len(streams)}"
                                    )
                            requested_id = addon_orig_info[1] if addon_orig_info else None
                            if streams and _api.answers_for_own_id(addon_obj, requested_id):
                                # Asked for its own id ("abc:..."): these
                                # are this card's streams. The title check would
                                # drop them for a card named "Title [Hindi]" when
                                # the files read "Title.1080p.Hindi".
                                streams = [
                                    dict(s, own_page=True) if isinstance(s, dict) else s
                                    for s in streams
                                ]
                            if streams and addon_obj and addon_obj.get("id"):
                                streams = search._filter_mismatched_movie_streams(streams, allow_html_probe=True,
                                                                                  addon_name=addon_name)
                            else:
                                streams = search._filter_mismatched_movie_streams(streams, allow_html_probe=False)
                            search._note_answer(addon_obj, len(streams or []))
                            # Named: a provider counts once, however many streams it has.
                            found = [s if s.get("addon_name") else dict(s, addon_name=addon_name)
                                     for s in streams or [] if isinstance(s, dict)]
                            if (opened_first and search.tier_gate is not None
                                    and str(addon_name or "").casefold() == opened_name and _has_direct_media(streams)):
                                search.tier_gate.count_opened(found, tiering.get("title_language") or "")
                                found = all_raw_streams + found  # those that came first may count now
                            if (streams and search.tier_gate is not None and not search.tier_gate.satisfied
                                    and (search.stream_tiers.has_media(streams) if tiering.get("goal") == "new"
                                         else search.tier_gate.note_preferred(found, tiering.get("title_language") or ""))):
                                search.tier_gate.mark_satisfied()
                                print(f"[STREAM DEBUG] tier search: enough preferred streams with {addon_name!r}; "
                                      f"tiers after {search.tier_gate.opened + 1} of {search.tier_gate.count} not asked")
                                search._slog(f"{'new' if tiering.get('goal') == 'new' else 'preferred'} stream from {addon_name}: tiers after "
                                      f"{tier_start + search.tier_gate.opened + 1} not asked")
                            if streams:
                                # Successful response — clear any previous failure count for Stremio addons
                                if addon_obj and addon_obj.get("manifest_url") and not addon_obj.get("raw_id"):
                                    _api._record_addon_success(addon_obj.get("manifest_url", ""))
                                added_any = False
                                for s in streams:
                                    if check_stream_rate_limit_warning(s):
                                        continue
                                    s = dict(s) if isinstance(s, dict) else s
                                    if not s.get("addon_name"):
                                        s["addon_name"] = addon_name
                                    all_raw_streams.append(s)
                                    added_any = True
                                if added_any:
                                    batch_new_streams = True
                                    batch_last_addon = addon_name
                                if not search.torrent_addons_submitted and search.torrent_stream_addons and any(is_direct_stream(s) for s in streams):
                                    search._submit_torrent_addons()
                        except Exception as e:
                            search._note_answer(addon_obj, 0)
                            print(f"[STREAM DEBUG] addon future failed addon={addon_obj.get('name') if addon_obj else 'Unknown'!r}: {type(e).__name__}: {e}")

                if batch_new_streams and search.futures and callback and not (search.abort_event and search.abort_event.is_set()):
                    now_mono = time.monotonic()
                    if last_incremental_cb_at == 0.0 or (now_mono - last_incremental_cb_at) >= 0.35:
                        last_incremental_cb_at = now_mono
                        current_parsed = process_raw_streams(list(all_raw_streams), season=search.season, episode=search.episode, ep_title=search.ep_title, title=search.title, expected_year=search.expected_year, preferred_provider=search.route_provider_name, title_is_adult=search.route_title_is_adult)
                        print(f"[STREAM DEBUG] incremental results addon={batch_last_addon!r} raw_total={len(all_raw_streams)} parsed_cards={len(current_parsed)}")
                        if search.source_scope:
                            current_scope = [s for s in current_parsed if _stream_matches_source_scope(s, search.source_scope)]
                            preserved_scope = [s for s in usable_cached if not _stream_matches_source_scope(s, search.source_scope)]
                            callback(preserved_scope + current_scope, is_cached=False, is_complete=False)
                        else:
                            callback(current_parsed, is_cached=False, is_complete=False)
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            if search.tier_gate is not None:
                search.tier_gate.cancel()  # requests of tiers never started return at once
            try:
                search.executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        if search.tier_gate is not None:
            search.asked = {n for n, rel in tier_of.items() if rel <= search.tier_gate.opened}
            search.tier_names = search.asked
            tier_not_asked = [n for n, _k in tier_eligible if str(n).strip().casefold() not in search.asked]
            tiering["opened_to"] = tier_start + search.tier_gate.opened + 1
        if search.provider_answers and not (search.abort_event and search.abort_event.is_set()):
            try:
                from . import stream_tiers
                search.stream_tiers = stream_tiers  # STATE-IMPORT-COPY
                search.stream_tiers.record_search(search.provider_answers)
            except Exception as e:
                print(f"[STREAM DEBUG] provider stats not recorded: {e}")

    # Cancellation invalidates persistence as well as UI callbacks. The HTTP
    # workers may finish in the background, but an obsolete request must not
    # mutate the cache after a newer item/source has been selected.
    if search.abort_event and search.abort_event.is_set():
        print(f"[STREAM DEBUG] cache write skipped: request cancelled id={search.imdb_id!r}")
        return []

    parsed_streams = process_raw_streams(all_raw_streams, season=search.season, episode=search.episode, ep_title=search.ep_title, title=search.title, expected_year=search.expected_year, preferred_provider=search.route_provider_name, title_is_adult=search.route_title_is_adult)
    selected_scope_streams = None
    other_scope_streams = []
    if search.source_scope:
        selected_scope_streams = [s for s in parsed_streams if _stream_matches_source_scope(s, search.source_scope)]
        # A scoped refresh still asks every provider, so the other source
        # category is refreshed too. Keep it instead of throwing it away:
        # otherwise switching Direct/Torrents afterwards shows an empty list
        # (and provider dropdown) until the user reloads the page.
        other_scope_streams = [s for s in parsed_streams if not _stream_matches_source_scope(s, search.source_scope)]
        preserved_scope = [s for s in usable_cached if not _stream_matches_source_scope(s, search.source_scope)]
        merged_other = _merge_parsed_streams(other_scope_streams, preserved_scope)
        final_streams = merged_other + selected_scope_streams if (merged_other or selected_scope_streams) else []
    else:
        final_streams = parsed_streams
    print(f"[STREAM DEBUG] collection finished raw_cards={len(all_raw_streams)} parsed_cards={len(final_streams or [])} cached_fallback={bool(not final_streams and cached)}")

    if final_streams:
        if search.source_scope:
            if selected_scope_streams:
                if other_scope_streams and not search.provider_scope:
                    # Both categories came back from this all-provider pass, so
                    # persist a complete result and let the page keep the other
                    # category ready for an instant source switch.
                    merged_streams = database.save_cached_streams_full(
                        cache_key, direct_source_cache_key, torrent_source_cache_key,
                        final_streams, started_at=search.refresh_started_at, abort_event=search.abort_event,
                    )
                else:
                    merged_streams = database.save_cached_streams_partial(
                        cache_key, source_cache_key, selected_scope_streams, search.source_scope,
                        started_at=search.refresh_started_at, abort_event=search.abort_event,
                        preserved_streams=usable_cached,
                    )
                if search.abort_event and search.abort_event.is_set():
                    return []
                if merged_streams is not None:
                    final_streams = merged_streams
        else:
            merged_streams = database.save_cached_streams_full(
                cache_key, direct_source_cache_key, torrent_source_cache_key,
                final_streams, started_at=search.refresh_started_at, abort_event=search.abort_event,
            )
            if search.abort_event and search.abort_event.is_set():
                return []
            if merged_streams is not None:
                final_streams = merged_streams
        for alias_id in alias_cache_ids[:1]:
            alias_key = get_stream_cache_key(alias_id, search.media_type, search.season, search.episode) + provider_cache_suffix
            if alias_key != cache_key:
                if search.source_scope:
                    if selected_scope_streams:
                        if other_scope_streams and not search.provider_scope:
                            database.save_cached_streams_full(
                                alias_key, alias_key + ":source:direct", alias_key + ":source:torrent",
                                final_streams, started_at=search.refresh_started_at, abort_event=search.abort_event,
                            )
                        else:
                            database.save_cached_streams_partial(
                                alias_key, alias_key + ":source:" + search.source_scope,
                                selected_scope_streams, search.source_scope,
                                started_at=search.refresh_started_at, abort_event=search.abort_event,
                                preserved_streams=usable_cached,
                            )
                else:
                    database.save_cached_streams_full(
                        alias_key, alias_key + ":source:direct", alias_key + ":source:torrent",
                        final_streams, started_at=search.refresh_started_at, abort_event=search.abort_event,
                    )
        final_streams = [
            stream for stream in final_streams
            if _is_cached_torrent_stream(stream)
            or not database.is_stream_stale(stream, max_age_seconds=1800)
        ]
        if not search.provider_scope and not (search.abort_event and search.abort_event.is_set()):
            gaps = timed_out_providers
            if search.tier_names is not None:
                # Providers of tiers not asked yet stay gaps, so "Search all"
                # asks them; this round's answered providers are filled.
                gaps = sorted(
                    {g for g in all_cache_gaps if str(g).strip().casefold() not in search.tier_names}
                    | set(tier_not_asked) | set(timed_out_providers)
                )
            database.save_stream_cache_gaps(cache_key, gaps, search.refresh_started_at)
        print(f"[STREAM DEBUG] saved {len(final_streams)} cards to cache key={cache_key!r} aliases={alias_cache_ids[:1]!r}")

    result_to_deliver = final_streams if final_streams else usable_cached
    if tiering is not None:
        tiering["failures"] = dict(search.provider_failures)  # for the details page
    search._slog(
        f"done: {len(result_to_deliver or [])} card(s), {len(search.provider_answers)} provider(s) answered"
        + (f", {len(tier_not_asked)} not asked" if search.tier_names is not None else "")
    )
    if callback:
        print(f"[STREAM DEBUG] final callback cards={len(result_to_deliver or [])} cached={bool(not final_streams and cached)} complete=True")
        callback(result_to_deliver, is_cached=bool(not final_streams and cached), is_complete=True)

    return result_to_deliver


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
# _StreamSearch is only used when a search runs; imported last because its
# module looks names up here and in api.
from .api_stream_search_state import _StreamSearch  # noqa: E402
