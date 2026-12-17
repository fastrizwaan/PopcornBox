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
from .tmdb_helper import resolve_all_provider_ids
import concurrent.futures
import threading
from .net_utils import _get_provider_host
from .content_filters import is_type_match, ADULT_KEYWORD_REGEX, is_adult_item
from .catalog_capabilities import addon_has_id_backed_catalog
from .stream_types import (
    is_torrent_stream,
    is_direct_stream,
    is_youtube_stream,
    is_torrent_addon,
)
from .stream_matching import (
    is_custom_plugin_route_id,
    clean_media_title,
    filter_movie_streams,
    canonical_id_kind,
    strict_stream_title_mismatch,
    _STREAM_ADULT_MARKERS_RE,
)
from .stream_release_names import MATCH_MISMATCH, match_stream_to_episode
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
    "9kmovies:https://..." names its plugin by prefix; a catalog card with a
    plain IMDb ID carries catalog_plugin_id. Addon IDs ("cnc:...") and
    catalog-only plugins give no scraper, but a route still gives its name.
    """
    from . import custom_plugins
    route_id = route_id if is_custom_plugin_route_id(route_id) else None
    scrapers = (
        custom_plugins.get_enabled_scrapers_for_type(media_type)
        if custom_plugins.scrapers_enabled()
        else []
    )
    if route_id:
        if route_id.lstrip().startswith("{") and "movieid" in route_id.lower():
            prefix = "castletv"
        else:
            prefix = route_id.split(":", 1)[0].lower().replace("custom.", "")
        # An exact id first: "cloudstream.hdhub4u" must not go to a Python
        # plugin named "HDHub4u" that the looser match below would accept.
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
        # Every source is asked anyway: the name still ranks its streams first.
        return None, prefix
    if catalog_plugin_id:
        wanted = str(catalog_plugin_id).strip().casefold()
        for scraper in scrapers:
            if str(getattr(scraper, "id", "")).strip().casefold() == wanted:
                return scraper, getattr(scraper, "name", None) or catalog_plugin_id
    return None, None


# Runs the opened catalog's own plugin ahead of the main provider pool.
_CATALOG_FIRST_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="catalog-first")


# How long other sources wait for the opened catalog's plugin before starting.
CATALOG_FIRST_HEAD_START = 4.0


# How long the opened catalog's plugin may take. Site scrapers that unlock
# link lockers (9KMovies: ~12-21 s) were killed at 12 s and lost every stream.
CATALOG_PLUGIN_TIMEOUT = 30.0


# How long a catalog plugin's own result (even an empty one) is reused.
CATALOG_RESULT_MAX_AGE = 1800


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
        "is_youtube": bool(c.get("is_youtube") or is_youtube_stream(c)),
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


def get_torrents_streamed(imdb_id, media_type="movie", season=None, episode=None, callback=None, title=None, abort_event=None, ep_title=None, force_refresh=False, provider_scope=None, source_scope=None, known_tmdb_id=None, expected_year=None, catalog_title=None, custom_plugin_route_id=None, catalog_plugin_id=None, catalog_only=False, live_channel=False, catalog_addon=None, tiering=None):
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
            live_channel=live_channel, catalog_addon=catalog_addon, tiering=tiering)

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


def _get_torrents_streamed_all(imdb_id, media_type="movie", season=None, episode=None, callback=None, title=None, abort_event=None, ep_title=None, force_refresh=False, provider_scope=None, source_scope=None, known_tmdb_id=None, expected_year=None, catalog_title=None, custom_plugin_route_id=None, catalog_plugin_id=None, catalog_only=False, live_channel=False, catalog_addon=None, tiering=None):
    """Collect streams for one title from every enabled source.

    catalog_plugin_id names the custom plugin whose catalog card was opened
    (cards may carry plain IMDb IDs, e.g. a Cinemeta-backed catalog). That
    plugin, or the plugin owning a custom route ID, is asked first and its
    streams are shown and ranked before every other source.

    catalog_only asks that plugin alone: when it has streams they are the
    whole result, each marked "catalog_scoped" (the page offers "More" to
    search every source). When it has none, every source is searched as usual.
    Its own result is cached, so that later search does not ask it again.

    catalog_addon names the Stremio addon whose catalog card was opened when
    that addon also has the card's streams (it issued the card's ID, e.g.
    CNCVerse "cnc:..."). With catalog_only, it alone is asked first, the same
    way as a catalog plugin.

    live_channel (a live TV / IPTV channel) skips the Nuvio plugin scrapers:
    they look up films and episodes by TMDB ID and never have a channel's
    streams, but each was still asked and slowed the search by seconds.
    """
    search_t0 = time.monotonic()
    search_label = f"{imdb_id}" + (f" S{season}E{episode}" if season is not None else "")

    def _slog(message):
        from .utils import stream_search_log
        stream_search_log(f"[{search_label}] +{time.monotonic() - search_t0:5.1f}s {message}")

    if database.is_adult_content_hidden():
        check_item = {"id": imdb_id, "title": title}
        if _api.is_adult_item(check_item):
            print(f"[SAFE SEARCH] get_torrents_streamed blocked for filtered content: {imdb_id} - {title}")
            return []

    original_id = imdb_id
    # Callers may pass the full alias list used by metadata lookup. Addon
    # stream URLs and prefix checks require a single concrete provider ID.
    if isinstance(imdb_id, (list, tuple)):
        imdb_id = next((candidate for candidate in imdb_id if candidate), None)

    # Details pages already resolve the selected item to TMDB. Reuse that
    # verified ID for Nuvio scrapers instead of doing a second title/IMDb
    # lookup here. Accept either a numeric ID or the common tmdb:<id> form.
    known_tmdb_id = str(known_tmdb_id or "").strip()
    if known_tmdb_id.startswith("tmdb:"):
        known_tmdb_id = known_tmdb_id.split(":", 1)[1].split(":", 1)[0]
    if not known_tmdb_id.isdigit():
        known_tmdb_id = None

    expected_year = str(expected_year or "").strip()[:4]
    if len(expected_year) != 4 or not expected_year.isdigit():
        expected_year = ""
    requested_media_type = str(media_type or "movie").strip().lower()
    is_non_anime_media_request = requested_media_type in (
        "movie", "series", "show", "tvshow", "tv_show", "tv"
    )
    # Size guard for direct files: a film, not an episode (episodes and shorts can be small).
    is_movie_request = requested_media_type == "movie" and season is None and episode is None

    if not title and imdb_id:
        try:
            meta = tmdb_helper.get_tmdb_metadata(imdb_id, media_type or "movie")
            if meta and meta.get("title"):
                title = meta.get("title")
                if not expected_year and meta.get("year"):
                    expected_year = str(meta.get("year"))[:4]
        except Exception:
            pass

    film_language = {}

    def _drop_other_language_films(streams):
        """Drop movie releases tagged with a language the film was not made
        in (stream_matching.stream_language_mismatch): "Oh.My.Ghost.2022.KOREAN"
        for the Tamil "Oh My Ghost" (2022)."""
        from .stream_matching import stream_language_mismatch
        if not any(isinstance(s, dict) and stream_language_mismatch(s, "xx") for s in streams):
            return streams  # no release names a language: no TMDB lookup needed
        if "code" not in film_language:
            try:
                film_language["code"] = tmdb_helper.original_language_for(imdb_id, media_type, known_tmdb_id)
            except Exception:
                film_language["code"] = ""
        code = film_language["code"]
        if not code:
            return streams
        kept = []
        for stream in streams:
            lang = stream_language_mismatch(stream, code) if isinstance(stream, dict) else ""
            if lang:
                print(f"[STREAM DEBUG] discarded {lang!r} release of another film (film language {code!r}) "
                      f"title={title!r} url={(stream.get('url') or '')[:80]}")
                continue
            kept.append(stream)
        return kept

    def _filter_mismatched_movie_streams(streams, allow_html_probe=False):
        """Drop streams belonging to a different title, wrong format, or HTML redirect pages."""
        filtered_list = _api.filter_non_media_html_streams(streams, allow_network_probe=allow_html_probe)
        if not title:
            return filtered_list
        if season is None or episode is None:
            # Movies: one verdict per stream (stream_matching.filter_movie_streams).
            from .stream_matching import filter_movie_streams
            accepted, rejected = filter_movie_streams(filtered_list, title, expected_year, strict=True)
            for stream in rejected:
                print(f"[STREAM DEBUG] discarded stream of another title title={title!r} url={(stream.get('url') or '')[:80]}")
            return _drop_other_language_films(accepted)
        # Episodes: the series title, then the season/episode.
        accepted = []
        for stream in filtered_list:
            if not isinstance(stream, dict):
                accepted.append(stream)
                continue
            if stream.get("own_page"):
                # Asked for by the owning addon's own episode id: this episode.
                accepted.append(stream)
                continue
            if (
                not is_torrent_stream(stream)
                and strict_stream_title_mismatch(stream, title) == MATCH_MISMATCH
            ):
                print(f"[STREAM DEBUG] discarded direct stream without exact title sequence title={title!r} url={(stream.get('url') or '')[:80]}")
                continue
            if match_stream_to_episode(stream, season, episode, ep_title=ep_title, series_title=title) == MATCH_MISMATCH:
                print(f"[STREAM DEBUG] discarded episode/movie-mismatched stream title={title!r} url={(stream.get('url') or '')[:80]}")
                continue
            accepted.append(stream)
        return accepted

    print(
        f"[STREAM DEBUG] API start original_id={original_id!r} normalized_id={imdb_id!r} "
        f"media={media_type!r} season={season!r} episode={episode!r} force={force_refresh} "
        f"title={title!r} known_tmdb_id={known_tmdb_id!r} expected_year={expected_year!r}"
    )

    if not imdb_id:
        if callback: callback([], is_cached=False, is_complete=True)
        return []

    if abort_event and abort_event.is_set():
        if callback: callback([], is_cached=False, is_complete=True)
        return []

    if season is not None and episode is not None and isinstance(imdb_id, str) and ":" in imdb_id:
        parts = imdb_id.split(":")
        if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
            clean_base = ":".join(parts[:-2])
            if clean_base.startswith(("tt", "tmdb:")):
                imdb_id = clean_base
        elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
            imdb_id = parts[0]

    target_custom_route = None
    for cand in (custom_plugin_route_id, original_id):
        if is_custom_plugin_route_id(cand):
            target_custom_route = cand
            break

    # A custom catalog item already has a provider-authored title and route.
    # Prefer that title over a possibly ambiguous TMDB title for stream
    # matching, especially for short films and catalog-only releases.
    route_title_is_adult = False
    if target_custom_route:
        route_catalog_title = str(catalog_title or "").strip()
        route_owned_by_addon = any(
            _api.addon_owns_item_id(a, target_custom_route) for a in database.get_addons() if a.get("enabled", True)
        )
        if not route_catalog_title and not route_owned_by_addon:
            # Plugin routes carry a URL slug ("vegamovies:https://.../title-2022/");
            # an addon's own id ("cnc:<base64>") has no title in it.
            route_data = target_custom_route.split(":", 1)[1] if ":" in target_custom_route else ""
            route_path = urllib.parse.urlsplit(route_data).path
            route_slug = route_path.rstrip("/").split("/")[-1]
            route_catalog_title = route_slug.replace("-", " ").replace("_", " ").strip()
        if route_catalog_title:
            # Cleaning drops tags such as "[18+]"; remember them for the
            # adult-stream check in process_raw_streams.
            route_title_is_adult = bool(
                _STREAM_ADULT_MARKERS_RE.search(route_catalog_title)
                or ADULT_KEYWORD_REGEX.search(route_catalog_title)
            )
            clean_route_title, route_year = clean_media_title(route_catalog_title, media_type)
            if clean_route_title:
                title = clean_route_title
                if route_year:
                    expected_year = str(route_year)
                print(
                    f"[STREAM DEBUG] custom route catalog title selected "
                    f"title={title!r} year={expected_year!r} route={target_custom_route[:120]!r}"
                )

    from . import custom_plugins
    matching_custom_route_scraper, route_provider_name = _api.catalog_stream_plugin(
        media_type, target_custom_route, catalog_plugin_id)

    # Ask the opened catalog's own plugin first, in the background, before the
    # ID resolution and cache work below. Its streams are shown as soon as
    # they arrive and other sources get a short head start budget after it.
    catalog_scraper = matching_custom_route_scraper
    catalog_future = None
    catalog_started_at = time.monotonic()
    clean_source_scope_pre = str(source_scope).strip().lower() if source_scope else None
    catalog_cache_key = None
    catalog_cached = None  # parsed cards of a fresh earlier lookup ([] = had none)
    if catalog_scraper is not None and clean_source_scope_pre != "torrent":
        catalog_cache_key = (
            get_stream_cache_key(target_custom_route or imdb_id, media_type, season, episode)
            + ":catalog:" + urllib.parse.quote(str(getattr(catalog_scraper, "id", "") or "").casefold(), safe="")
        )
        if not force_refresh:
            c_res = database.get_cached_streams(catalog_cache_key, max_age_hours=24, return_age=True)
            c_cards, c_age = c_res if isinstance(c_res, tuple) and len(c_res) == 2 else (c_res, None)
            if (
                isinstance(c_cards, list)
                and c_age is not None and c_age < CATALOG_RESULT_MAX_AGE
                and not any(
                    not _is_cached_torrent_stream(c)
                    and database.is_stream_stale(c, max_age_seconds=CATALOG_RESULT_MAX_AGE)
                    for c in c_cards if isinstance(c, dict)
                )
            ):
                catalog_cached = [c for c in c_cards if isinstance(c, dict)]
                print(f"[STREAM DEBUG] catalog plugin result reused cards={len(catalog_cached)} age_seconds={c_age:.0f}")

    def _parse_catalog_streams(raw_streams):
        return process_raw_streams(
            list(raw_streams or []), season=season, episode=episode, ep_title=ep_title, title=title,
            expected_year=expected_year, preferred_provider=route_provider_name,
            title_is_adult=route_title_is_adult,
        )

    def _save_catalog_result(raw_streams):
        # Saved even when this lookup was dropped ("More" pressed while it
        # ran): it is this title's own result, so a later search reuses it.
        if catalog_cache_key:
            database.save_cached_streams(catalog_cache_key, _parse_catalog_streams(raw_streams))

    if catalog_cached is not None:
        # Asked a moment ago: hand its streams to the search as an answer
        # already in, so the plugin is not asked again.
        catalog_future = concurrent.futures.Future()
        catalog_future.set_result([_cached_stream_to_raw(c) for c in catalog_cached])
    elif (
        catalog_scraper is not None
        and clean_source_scope_pre != "torrent"
        and not (abort_event and abort_event.is_set())
    ):
        catalog_lookup_id = target_custom_route or imdb_id
        catalog_by_own_route = bool(target_custom_route)
        catalog_title_for_lookup = title
        catalog_year_for_lookup = expected_year
        catalog_tmdb_for_lookup = known_tmdb_id

        def _run_catalog_plugin():
            print(f"[STREAM DEBUG] catalog plugin first lookup starting plugin={getattr(catalog_scraper, 'name', '')!r} id={str(catalog_lookup_id)[:120]!r} s={season} e={episode}")
            c_streams = custom_plugins.execute_custom_scraper(
                catalog_scraper,
                imdb_id=catalog_lookup_id,
                media_type=media_type,
                season=season,
                episode=episode,
                title=catalog_title_for_lookup,
                year=catalog_year_for_lookup,
                tmdb_id=catalog_tmdb_for_lookup,
                timeout=CATALOG_PLUGIN_TIMEOUT,
                fresh=force_refresh,
            ) or []
            # The card is this plugin's own, but still drop streams that name
            # a different title outright.
            raw_count = len(c_streams)
            c_streams = [
                stream for stream in c_streams
                if strict_stream_title_mismatch(stream, catalog_title_for_lookup) != MATCH_MISMATCH
            ]
            if catalog_by_own_route and raw_count and not c_streams and catalog_title_for_lookup:
                # Every file on the saved post is another title: the site
                # reused the post. Find where this title lives now and ask again.
                try:
                    moved_route = custom_plugins.find_route_by_title(
                        str(getattr(catalog_scraper, "id", "")), catalog_title_for_lookup, media_type,
                        year=catalog_year_for_lookup, exclude_id=catalog_lookup_id,
                    )
                except Exception as e:
                    print(f"[STREAM DEBUG] catalog plugin title re-lookup failed: {e}")
                    moved_route = None
                if moved_route:
                    print(f"[STREAM DEBUG] saved post {str(catalog_lookup_id)[:100]!r} now holds another title; "
                          f"retrying {catalog_title_for_lookup!r} at {moved_route[:100]!r}")
                    c_streams = [
                        stream for stream in (custom_plugins.execute_custom_scraper(
                            catalog_scraper, imdb_id=moved_route, media_type=media_type, season=season,
                            episode=episode, title=catalog_title_for_lookup, year=catalog_year_for_lookup,
                            tmdb_id=catalog_tmdb_for_lookup, timeout=CATALOG_PLUGIN_TIMEOUT, fresh=force_refresh,
                        ) or [])
                        if strict_stream_title_mismatch(stream, catalog_title_for_lookup) != MATCH_MISMATCH
                    ]
            if catalog_by_own_route:
                # Found on the plugin's own page for this card, not by a title
                # search, so the title checks keep links that do not name the
                # film (a host label such as "StreamTape 720p").
                c_streams = [
                    dict(stream, own_page=True) if isinstance(stream, dict) else stream
                    for stream in c_streams
                ]
            print(f"[STREAM DEBUG] catalog plugin first lookup returned {len(c_streams)} stream(s)")
            _save_catalog_result(c_streams)
            return c_streams

        catalog_future = _CATALOG_FIRST_EXECUTOR.submit(_run_catalog_plugin)

    if catalog_only and catalog_future is not None and not provider_scope:
        # Ask the opened catalog's plugin alone; everything else waits for the
        # page's "More" button, or for this plugin to come back empty.
        try:
            c_raw = catalog_future.result(timeout=CATALOG_PLUGIN_TIMEOUT + 5.0)
        except Exception as e:
            print(f"[STREAM DEBUG] catalog-only lookup failed: {type(e).__name__}: {e}")
            c_raw = []
        if abort_event and abort_event.is_set():
            return []
        c_cards = _parse_catalog_streams(_filter_mismatched_movie_streams(list(c_raw or [])))
        if is_movie_request:
            c_cards = _api.drop_tiny_movie_files(c_cards, allow_network_probe=False)
        if c_cards:
            c_cards = [dict(c, catalog_scoped=True) for c in c_cards]
            print(f"[STREAM DEBUG] catalog-only result cards={len(c_cards)}; other sources not asked")
            if callback:
                callback(c_cards, is_cached=catalog_cached is not None, is_complete=True)
            return c_cards
        print("[STREAM DEBUG] catalog-only lookup found nothing; searching every source")

    if catalog_only and catalog_future is None and catalog_addon and not provider_scope:
        # A Stremio addon's catalog card: ask that addon alone first, as for
        # a catalog plugin. "More" (or an empty result) searches every
        # source: ID-based ones, then other catalogs, then title searches.
        try:
            a_cards = _api._get_torrents_streamed_all(
                original_id, media_type, season, episode, callback=None, title=title,
                abort_event=abort_event, ep_title=ep_title, force_refresh=force_refresh,
                provider_scope=catalog_addon, source_scope=source_scope,
                known_tmdb_id=known_tmdb_id, expected_year=expected_year,
                catalog_title=catalog_title, custom_plugin_route_id=custom_plugin_route_id,
                catalog_plugin_id=catalog_plugin_id, catalog_only=False,
                live_channel=live_channel) or []
        except Exception as e:
            print(f"[STREAM DEBUG] catalog addon-only lookup failed: {type(e).__name__}: {e}")
            a_cards = []
        if abort_event and abort_event.is_set():
            return []
        if a_cards:
            a_cards = [dict(c, catalog_scoped=True, from_opened_catalog=True)
                       for c in a_cards if isinstance(c, dict)]
            print(f"[STREAM DEBUG] catalog addon-only result addon={catalog_addon!r} "
                  f"cards={len(a_cards)}; other sources not asked")
            if callback:
                callback(a_cards, is_cached=False, is_complete=True)
            return a_cards
        print(f"[STREAM DEBUG] catalog addon {catalog_addon!r} found nothing; searching every source")

    if target_custom_route:
        if not (isinstance(imdb_id, str) and imdb_id.startswith("tt")):
            route_tmdb_id = known_tmdb_id
            resolved_route_imdb = None
            try:
                # The post page's own IMDb link beats a TMDB title search.
                resolved_route_imdb = _api._verified_route_imdb(target_custom_route, title, media_type)
                if resolved_route_imdb and not route_tmdb_id:
                    route_tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(resolved_route_imdb, media_type)
            except Exception as e:
                print(f"[STREAM DEBUG] custom route page IMDb lookup failed: {e}")
            try:
                if not resolved_route_imdb and not route_tmdb_id and title:
                    route_tmdb_id = tmdb_helper.resolve_to_tmdb_id(None, media_type, title, year=expected_year)
                if route_tmdb_id and not resolved_route_imdb:
                    is_tv_route = str(media_type or "").lower() in ("series", "tv", "show", "anime")
                    for _attempt in range(2):  # the TMDB lookup has a short timeout; retry once
                        resolved_route_imdb = tmdb_helper._tmdb_id_to_imdb(route_tmdb_id, "tv" if is_tv_route else "movie")
                        if resolved_route_imdb:
                            break
                    if not resolved_route_imdb:
                        print(f"[STREAM DEBUG] custom route has TMDB {route_tmdb_id!r} but no IMDb ID; providers get tmdb:{route_tmdb_id}")
            except Exception as e:
                print(f"[STREAM DEBUG] custom route IMDb resolution failed route={target_custom_route[:80]!r}: {e}")
            if route_tmdb_id and not known_tmdb_id:
                known_tmdb_id = str(route_tmdb_id)
            if resolved_route_imdb:
                print(
                    f"[STREAM DEBUG] custom route resolved for all providers "
                    f"route={target_custom_route[:80]!r} imdb={resolved_route_imdb!r} tmdb={known_tmdb_id!r}"
                )
                imdb_id = resolved_route_imdb
                if str(media_type or "").strip().lower() not in ("movie", "series", "tv", "show", "anime"):
                    # Addon catalogs label films "other" (CNCVerse); resolved to
                    # an IMDb film, it is a movie, so movie-only addons such as
                    # PenguPlay are asked too, as Stremio does.
                    media_type = "movie"

    initial_custom_streams = []
    catalog_first_done = False

    def _collect_catalog_first(wait_budget):
        """Wait up to wait_budget seconds for the catalog plugin's streams."""
        nonlocal initial_custom_streams, catalog_first_done
        if catalog_future is None or catalog_first_done:
            return initial_custom_streams
        try:
            c_streams = catalog_future.result(timeout=max(0.0, wait_budget))
        except concurrent.futures.TimeoutError:
            return initial_custom_streams
        except Exception as e:
            print(f"[STREAM DEBUG] catalog plugin first lookup failed: {e}")
            c_streams = []
        catalog_first_done = True
        initial_custom_streams = list(c_streams or [])
        return initial_custom_streams

    if is_custom_plugin_route_id(str(imdb_id)):
        canonical_id = f"tmdb:{known_tmdb_id}" if known_tmdb_id else None
        if not canonical_id and title:
            try:
                resolved_tmdb_id = tmdb_helper.resolve_to_tmdb_id(
                    None, media_type, title, year=expected_year
                )
                if resolved_tmdb_id:
                    canonical_id = f"tmdb:{resolved_tmdb_id}"
            except Exception as e:
                print(f"[STREAM DEBUG] Custom plugin route title resolution failed: {e}")
        if canonical_id:
            print(f"[STREAM DEBUG] Custom plugin route fallback to canonical {canonical_id!r}")
            imdb_id = canonical_id

    if str(imdb_id).startswith("http://") or str(imdb_id).startswith("https://"):
        parts = str(imdb_id).split("||")
        stream_url = parts[0]
        item_title = parts[1] if len(parts) > 1 and parts[1] else (title or "Live Stream")
        stream_obj = [{
            "url": stream_url,
            "name": "Live Stream",
            "title": item_title,
            "behaviorHints": {"filename": "stream.mp3"}
        }]
        if callback: callback(stream_obj, is_cached=False, is_complete=True)
        return stream_obj

    if str(imdb_id).startswith("yt_id:"):
        from .youtube_resolve import extract_youtube_id
        yt_vid = extract_youtube_id(imdb_id)
        if not yt_vid:
            parts = str(imdb_id).split(":")
            yt_vid = parts[-1]
        watch_url = f"https://www.youtube.com/watch?v={yt_vid}"
        stream_title = ep_title or title or "YouTube Stream"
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
    base_cache_key = get_stream_cache_key(imdb_id, media_type, season, episode)
    provider_scope = str(provider_scope).strip() if provider_scope else None
    source_scope = str(source_scope).strip().lower() if source_scope else None
    if source_scope not in ("direct", "torrent"):
        source_scope = None
    provider_cache_suffix = (
        ":provider:" + urllib.parse.quote(provider_scope.casefold(), safe="")
        if provider_scope else ""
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

    if provider_scope:
        if cached:
            cached = [s for s in cached if _stream_has_exact_provider(s, provider_scope)]
        global_res = database.get_cached_streams(base_cache_key, max_age_hours=24, return_age=True)
        if isinstance(global_res, tuple) and len(global_res) == 2:
            global_cached, global_age = global_res
        else:
            global_cached, global_age = global_res, 0.0
        global_matches = [
            s for s in (global_cached or [])
            if _stream_has_exact_provider(s, provider_scope)
        ]
        if global_matches and (
            not cached
            or (global_age is not None and (cache_age is None or global_age < cache_age))
        ):
            cached = global_matches
            cache_age = global_age

    if not cached and not provider_scope and not source_scope:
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
    if source_scope:
        source_cache_key = aggregate_cache_key + ":source:" + source_scope
        source_res = database.get_cached_streams(source_cache_key, max_age_hours=24, return_age=True)
        if isinstance(source_res, tuple) and len(source_res) == 2:
            source_cached, source_cache_age = source_res
        else:
            source_cached, source_cache_age = source_res, 0.0
        source_cached = [
            s for s in (source_cached or [])
            if _stream_matches_source_scope(s, source_scope)
            and (not provider_scope or _stream_has_exact_provider(s, provider_scope))
            and not check_stream_rate_limit_warning(s)
        ]
        aggregate_candidates = [
            s for s in aggregate_cached
            if _stream_matches_source_scope(s, source_scope)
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
            if not _stream_matches_source_scope(s, source_scope)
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
    if known_tmdb_id:
        def _has_wrong_tmdb(stream):
            if not isinstance(stream, dict):
                return False
            stored_tmdb = stream.get("plugin_scraper_tmdb_id")
            if not stored_tmdb:
                return False
            return str(stored_tmdb).strip() != str(known_tmdb_id).strip()

        wrong_before = sum(1 for s in cached if _has_wrong_tmdb(s))
        if wrong_before:
            print(
                f"[STREAM DEBUG] dropping {wrong_before} cached plugin stream(s) "
                f"with wrong TMDB ID (expected {known_tmdb_id!r})"
            )
        cached = [s for s in cached if not _has_wrong_tmdb(s)]
        cache_candidates = [s for s in cache_candidates if not _has_wrong_tmdb(s)]

    if is_non_anime_media_request and source_scope != "torrent":
        cached_type_scrapers = [
            scraper for scraper in plugins.get_all_scrapers()
            if plugins.scraper_is_anime_only(scraper)
        ]
        anime_only_ids = {str(scraper.get("id") or "") for scraper in cached_type_scrapers}
        anime_only_provider_names = {
            str(name).strip().casefold()
            for scraper in cached_type_scrapers
            for name in (scraper.get("name"), scraper.get("raw_id"))
            if name
        }
        if anime_only_ids:
            def _keep_non_anime_cache_stream(stream):
                if not isinstance(stream, dict) or is_torrent_stream(stream):
                    return True
                scraper_id = str(stream.get("plugin_scraper_id") or "")
                if stream.get("is_nuvio_plugin") and scraper_id in anime_only_ids:
                    return False
                cached_names = stream.get("addon_names") or []
                if isinstance(cached_names, str):
                    cached_names = [cached_names]
                else:
                    cached_names = list(cached_names)
                if stream.get("addon_name"):
                    cached_names.append(stream.get("addon_name"))
                return not any(
                    str(name).strip().casefold() in anime_only_provider_names
                    for name in cached_names
                    if name
                )

            before_cache_type_filter = len(cached)
            cached = [s for s in cached if _keep_non_anime_cache_stream(s)]
            cache_candidates = [s for s in cache_candidates if _keep_non_anime_cache_stream(s)]
            if len(cached) != before_cache_type_filter:
                print(
                    f"[STREAM DEBUG] removed cached anime-only Nuvio direct streams "
                    f"count={before_cache_type_filter - len(cached)}"
                )

    cached = _filter_mismatched_movie_streams(cached)
    cache_candidates = _filter_mismatched_movie_streams(cache_candidates)
    if is_movie_request:
        # Cached cards are shown at once, so only sizes already known count here.
        cached = _api.drop_tiny_movie_files(cached, allow_network_probe=False)
        cache_candidates = _api.drop_tiny_movie_files(cache_candidates, allow_network_probe=False)

    print(
        f"[STREAM DEBUG] cache key={cache_key!r} cards={len(cached or [])} "
        f"age_seconds={cache_age!r} force={force_refresh} "
        f"provider_scope={provider_scope!r} source_scope={source_scope!r}"
    )

    # Torrent entries can remain useful longer, but direct HTTP links still
    # need their own expiry and age checks even in a mixed result set.
    has_torrents = bool(
        any(_is_cached_torrent_stream(s) for s in cache_candidates)
        if source_scope else any(_is_cached_torrent_stream(s) for s in (cached or []))
    )
    max_fresh_age = 1800 if source_scope == "direct" or (not source_scope and not has_torrents) else 7200
    usable_cached = [
        s for s in (cached or [])
        if _is_cached_torrent_stream(s) or not database.is_stream_stale(s, max_age_seconds=1800)
    ]
    usable_cache_candidates = [
        s for s in (cache_candidates or [])
        if _is_cached_torrent_stream(s) or not database.is_stream_stale(s, max_age_seconds=1800)
    ]
    actual_media = media_type
    addons = [a for a in database.get_addons() if a.get("enabled", True)]
    print(f"[STREAM DEBUG] enabled addons={len(addons)} media={actual_media!r}")

    all_stream_addons = [
        a for a in addons
        if not a.get("manifest_url", "").startswith("builtin://")
        and _api.has_stream_resource(a, media_type=actual_media)
        and (
            not provider_scope
            or str(a.get("name") or "").strip().casefold() == provider_scope.casefold()
        )
    ]

    direct_stream_addons = [a for a in all_stream_addons if not is_torrent_addon(a)]
    torrent_stream_addons = [a for a in all_stream_addons if is_torrent_addon(a)]

    if source_scope == "direct":
        all_stream_addons = direct_stream_addons
        torrent_stream_addons = []
    elif source_scope == "torrent":
        all_stream_addons = torrent_stream_addons
        direct_stream_addons = []

    plugin_scrapers = (
        plugins.get_enabled_scrapers_for_type(actual_media)
        if plugins.is_plugins_enabled()
        else []
    )
    if source_scope == "torrent":
        plugin_scrapers = [s for s in plugin_scrapers if plugins.is_torrent_capable_scraper(s)]
    elif source_scope == "direct":
        plugin_scrapers = [s for s in plugin_scrapers if not plugins.is_torrent_capable_scraper(s)]
    if is_non_anime_media_request and source_scope != "torrent":
        anime_only_scrapers = [s for s in plugin_scrapers if plugins.scraper_is_anime_only(s)]
        if source_scope == "direct":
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
                f"request count={len(anime_only_scrapers)} source_scope={source_scope!r}"
            )
    if provider_scope:
        plugin_scrapers = [
            s for s in plugin_scrapers
            if plugins.get_scraper_provider_name(s).strip().casefold() == provider_scope.casefold()
            or str(s.get("name") or "").strip().casefold() == provider_scope.casefold()
        ]
    plugin_scrapers = [
        s for s in plugin_scrapers
        if not plugins.is_scraper_in_cooldown(s.get("id"))
    ]
    if live_channel and plugin_scrapers:
        print(f"[STREAM DEBUG] live channel: skipping {len(plugin_scrapers)} Nuvio plugin scrapers")
        plugin_scrapers = []
    plugin_scrapers_before_dedup = len(plugin_scrapers)
    plugin_scrapers = plugins.sort_scrapers_by_health(plugins.deduplicate_scrapers(plugin_scrapers))

    from . import custom_plugins
    enabled_custom_scrapers = (
        custom_plugins.get_enabled_scrapers_for_type(actual_media)
        if custom_plugins.scrapers_enabled()
        else []
    )

    def _custom_is_torrent(s):
        return plugins.is_torrent_capable_scraper({
            "raw_id": getattr(s, "id", ""),
            "name": getattr(s, "name", ""),
            "description": getattr(s, "description", ""),
            "formats": getattr(s, "formats", None) or [],
        })

    if source_scope == "torrent":
        # Torrent-only search: custom torrent plugins (e.g. Torrentio, YTS)
        # may be the only torrent sources installed.
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if _custom_is_torrent(s)]
    elif torrents_disabled():
        # Preferences > Disable Torrents: do not ask torrent plugins; magnets
        # from any other plugin are dropped in get_torrents_streamed. A
        # Direct-only search still asks them all: some (CineStream) return
        # both kinds, and only their direct links are kept.
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if not _custom_is_torrent(s)]
    if provider_scope:
        enabled_custom_scrapers = [
            s for s in enabled_custom_scrapers
            if getattr(s, "name", "").strip().casefold() == provider_scope.casefold()
            or getattr(s, "id", "").strip().casefold() == provider_scope.casefold()
        ]

    # Tiered search (stream_tiers): only the providers of the tiers in
    # tiering["search"]; a TierGate starts those tiers one after another.
    tier_names = None
    tier_fresh_names = None
    tier_of = {}
    tier_count = 0
    tier_auto = False
    tier_not_asked = []
    if tiering is not None and not provider_scope and not catalog_only and not live_channel:
        from . import stream_tiers, app_prefs

        def _tier_kind(name, fallback):
            return app_prefs.provider_kind(name) or fallback

        tier_eligible = [
            # Torrent addons are asked after every direct provider: the ID
            # sets are for direct streams.
            (a.get("name"), stream_tiers.TORRENT_KIND if is_torrent_addon(a)
             else _tier_kind(a.get("name"), app_prefs._addon_stream_kind(a)))
            for a in all_stream_addons
        ]
        # So are torrent Nuvio plugins and custom plugins (Torrentio, YTS):
        # they look titles up by ID too.
        tier_eligible += [
            (s.get("name"), stream_tiers.TORRENT_KIND if plugins.is_torrent_capable_scraper(s)
             else _tier_kind(s.get("name"), app_prefs.PROVIDER_ID))
            for s in plugin_scrapers
        ]
        tier_eligible += [
            (getattr(s, "name", ""), stream_tiers.TORRENT_KIND if is_torrent_addon({
                "name": getattr(s, "name", ""), "id": getattr(s, "id", ""),
                "description": getattr(s, "description", ""),
            }) else _tier_kind(
                getattr(s, "name", ""),
                app_prefs.PROVIDER_ID if str(getattr(s, "lookup", "") or "").lower() == "id"
                else app_prefs.PROVIDER_TITLE,
            ))
            for s in enabled_custom_scrapers
        ]
        if not tiering.get("plan"):
            tiering["plan"] = stream_tiers.build_plan(
                tier_eligible, tiering.get("size") or stream_tiers.tier_size(), tiering.get("pinned") or (),
                title_key=tiering.get("title_key"))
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
        tier_names = set(tier_of)
        # A cached result is fresh when the first tier to ask already answered.
        tier_fresh_names = {n for n, rel in tier_of.items() if rel == 0} if tier_auto else set(tier_names)
        tier_not_asked = [n for n, _k in tier_eligible if str(n).strip().casefold() not in tier_names]
        tiering["opened_to"] = tier_start + (1 if tier_auto else tier_count)

        def _in_tier(name):
            return str(name or "").strip().casefold() in tier_names

        all_stream_addons = [a for a in all_stream_addons if _in_tier(a.get("name"))]
        direct_stream_addons = [a for a in direct_stream_addons if _in_tier(a.get("name"))]
        torrent_stream_addons = [a for a in torrent_stream_addons if _in_tier(a.get("name"))]
        plugin_scrapers = [s for s in plugin_scrapers if _in_tier(s.get("name"))]
        enabled_custom_scrapers = [s for s in enabled_custom_scrapers if _in_tier(getattr(s, "name", ""))]
        print(
            f"[STREAM DEBUG] tier search tiers={tier_start}-{tier_stop - 1} of {len(tier_plan)} "
            f"auto={tier_auto} first={sorted(tier_fresh_names)!r} later={len(tier_not_asked)}"
        )
        _slog(
            f"search {title!r} (audio {tiering.get('title_language') or '?'}): "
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
        and not provider_scope
    )
    has_non_youtube_custom = any(
        getattr(s, "id", "") != "custom.youtube" for s in enabled_custom_scrapers
    )
    missing_custom_streams = bool(
        bool(enabled_custom_scrapers)
        and has_non_youtube_custom
        and not has_cached_custom
        and not provider_scope
    )
    missing_addon_streams = bool(
        all_stream_addons
        and not has_cached_addons
        and not provider_scope
    )
    # A lookup that ran out of time before every provider answered was saved
    # without those providers; ask them again rather than serving it as fresh.
    all_cache_gaps = database.get_stream_cache_gaps(cache_key) if not provider_scope else []
    cache_gaps = all_cache_gaps
    if tier_names is not None:
        # Providers of later tiers are gaps too, but not this round's to fill.
        cache_gaps = [g for g in all_cache_gaps if str(g).strip().casefold() in tier_fresh_names]
    if cache_gaps:
        print(f"[STREAM DEBUG] cached result is missing timed-out providers={cache_gaps!r}; refreshing")
    is_fresh = bool(
        cache_candidates and len(usable_cache_candidates) == len(cache_candidates)
        and not force_refresh
        and not cache_gaps
        and not missing_plugin_streams
        and not missing_custom_streams
        and not missing_addon_streams
        and cache_age is not None
        and cache_age < max_fresh_age
    )

    usable_cached = _mark_opened_catalog(usable_cached, route_provider_name)
    if is_fresh:
        print(f"[STREAM DEBUG] cache hit: returning {len(cached or [])} fresh cards without provider requests")
        _slog(f"cache hit: {len(usable_cached)} card(s), no provider asked")
        if callback: callback(usable_cached, is_cached=True, is_complete=True)
        return usable_cached

    if usable_cached and callback:
        print(f"[STREAM DEBUG] delivering {len(usable_cached)} usable cached cards while provider refresh runs")
        callback(usable_cached, is_cached=True, is_complete=False)

    # Give the opened catalog's plugin a head start: show its streams on top
    # before the other providers are asked, so they are never buried or late.
    if catalog_future is not None:
        head_start_left = CATALOG_FIRST_HEAD_START - (time.monotonic() - catalog_started_at)
        first_streams = _collect_catalog_first(head_start_left)
        if abort_event and abort_event.is_set():
            return []
        if first_streams and callback:
            parsed_first = process_raw_streams(list(first_streams), season=season, episode=episode, ep_title=ep_title, title=title, expected_year=expected_year, preferred_provider=route_provider_name, title_is_adult=route_title_is_adult)
            first_keys = {(s.get("hash"), s.get("file_index")) for s in parsed_first}
            merged_first = parsed_first + [
                s for s in usable_cached
                if isinstance(s, dict) and (s.get("hash"), s.get("file_index")) not in first_keys
            ]
            print(f"[STREAM DEBUG] delivering {len(parsed_first)} catalog plugin card(s) before other providers")
            callback(merged_first, is_cached=False, is_complete=False)

    print(
        f"[STREAM DEBUG] stream-capable addons={len(all_stream_addons)} "
        f"plugins={len(plugin_scrapers)} unique/{plugin_scrapers_before_dedup} enabled "
        f"custom_plugins={len(enabled_custom_scrapers)} "
        f"provider_scope={provider_scope!r} "
        f"names={[a.get('name', 'Unknown') for a in all_stream_addons]}"
    )
    if not all_stream_addons and not plugin_scrapers and not enabled_custom_scrapers:
        print(f"[STREAM DEBUG] no stream-capable addons, plugins or custom scrapers; returning cached cards={len(cached or [])}")
        if callback: callback(usable_cached, is_cached=False, is_complete=True)
        return usable_cached

    refresh_started_at = time.time()
    timed_out_providers = []

    provider_timeout, provider_retries = _get_stream_provider_options()
    custom_plugin_timeout = get_custom_plugin_timeout()
    retry_backoff_budget = sum(min(1.5 * (2 ** attempt), 4.0) for attempt in range(provider_retries))
    # Each retry reacquires a host slot (bounded to 4s) before making the HTTP
    # request. Use one total deadline for collection, including all attempts.
    provider_collection_timeout = (4.0 + provider_timeout) * (provider_retries + 1) + retry_backoff_budget + 1.0
    print(
        f"[STREAM DEBUG] provider policy timeout={provider_timeout}s retries={provider_retries} "
        f"collection_budget={provider_collection_timeout:.1f}s"
    )

    def fetch_from_addon(addon_orig, cur_id):
        if abort_event and abort_event.is_set():
            print(f"[STREAM DEBUG] addon request cancelled before start addon={addon_orig.get('name', 'Unknown')!r}")
            return addon_orig.get("name", "Unknown"), []
        addon = dict(addon_orig)  # Shallow copy to avoid mutating shared dict in concurrent threads
        resources = addon.get("resources")
        manifest_url = addon.get("manifest_url", "")
        addon_types = addon.get("types")
        addon_prefixes = addon.get("idPrefixes")
        
        if addon.get("id") == "local.iptv-org":
            streams_data = _api._get_cached_request("https://iptv-org.github.io/api/streams.json", max_age_hours=24)
            strms = [s for s in streams_data if s.get("channel") == cur_id] if streams_data else []
            valid_strms = []
            for s in strms:
                height = s.get("height", "")
                res_str = f"{height}p" if height else "Live"
                valid_strms.append({
                    "url": s.get("url"),
                    "name": "IPTV-Org",
                    "title": f"Resolution: {res_str}",
                    "behaviorHints": {"filename": "live.m3u8"}
                })
            return addon.get("name", "Unknown"), valid_strms

        if (resources is None or addon_types is None or "idPrefixes" not in addon) and manifest_url:
            try:
                manifest_data = _api._get_cached_request(manifest_url, max_age_hours=168)
                if manifest_data:
                    resources = manifest_data.get("resources", [])
                    addon["resources"] = resources
                    addon_types = manifest_data.get("types", [])
                    addon["types"] = addon_types
                    addon_prefixes = manifest_data.get("idPrefixes")
                    addon["idPrefixes"] = addon_prefixes
            except Exception:
                pass
                
        matched_media_type = actual_media
        if addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, actual_media)), None)
            if type_match:
                matched_media_type = type_match
            else:
                has_cat_match = any(is_type_match(cat.get("type"), actual_media) for cat in (addon.get("catalogs") or []))
                has_prefix_match = addon_prefixes and any(str(cur_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: media type mismatch")
                    return addon.get("name", "Unknown"), []
            
        if addon_prefixes is not None:
            if not any(str(cur_id).startswith(p) for p in addon_prefixes):
                print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: ID prefix mismatch prefixes={addon_prefixes!r}")
                return addon.get("name", "Unknown"), []
                
        if not _api.has_stream_resource(addon, media_type=actual_media, item_id=cur_id):
            print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: stream resource mismatch")
            return addon.get("name", "Unknown"), []
                
        if "manifest.json" in manifest_url:
            base_url = manifest_url.rsplit('manifest.json', 1)[0]
        else:
            base_url = manifest_url
        if not base_url.endswith('/'):
            base_url += '/'
            
        clean_cur_id = str(cur_id)
        if ":" in clean_cur_id:
            parts = clean_cur_id.split(":")
            if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
                clean_cur_id = ":".join(parts[:-2])
            elif len(parts) == 2 and parts[-1].isdigit() and parts[0].startswith("tt"):
                clean_cur_id = parts[0]

        resource_type = matched_media_type if matched_media_type in ["series", "tv", "anime", "tvshow"] else "series"
        if (matched_media_type in ["series", "tv", "anime", "tvshow"] or actual_media in ["series", "anime", "tv"]) and season is not None and episode is not None:
            if clean_cur_id.startswith(("tt", "tmdb:")):
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(clean_cur_id, safe=':')}:{season}:{episode}.json"
            elif clean_cur_id.startswith("kitsu:"):
                parts = clean_cur_id.split(":")
                kitsu_base = ":".join(parts[:2]) if len(parts) >= 2 else clean_cur_id
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(kitsu_base, safe=':')}:{episode}.json"
            else:
                # Custom episode ID (e.g. hse-..., hmm-..., htv-..., yt_id:..., etc.)
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(str(cur_id), safe=':')}.json"
        else:
            url = f"{base_url}stream/{matched_media_type}/{urllib.parse.quote(str(cur_id), safe=':')}.json"
            
        print(f"[STREAM DEBUG] addon request start addon={addon.get('name')!r} id={cur_id!r} type={matched_media_type!r}")
        # Providers can take longer than a short UI interaction to return a
        # stream list. The old 5s limit caused the first details-page search to
        # fail while an immediate manual retry often succeeded.
        # Omit retries: _request_addon_streams already defaults to the
        # configured stream-provider retry policy.
        streams = _api._request_addon_streams(
            addon, url, timeout=provider_timeout, abort_event=abort_event,
            bypass_url_cache=force_refresh,
        )
        print(f"[STREAM DEBUG] addon request done addon={addon.get('name')!r} id={cur_id!r} raw_cards={len(streams or [])}")
        # Streams requested by a database ID (tt..., tmdb:...) are tied to that
        # title; mark them so they rank above title-searched sources. Copy the
        # dicts: _request_addon_streams may hand back cached objects.
        id_kind = canonical_id_kind(clean_cur_id)
        if id_kind and streams:
            if "catalogs" not in addon and manifest_url:
                try:
                    manifest_data = _api._get_cached_request(manifest_url, max_age_hours=168) or {}
                    addon["catalogs"] = manifest_data.get("catalogs") or []
                    if addon.get("idPrefixes") is None:
                        addon["idPrefixes"] = manifest_data.get("idPrefixes")
                except Exception:
                    pass
            catalog_backed = id_kind in ("imdb", "tmdb") and addon_has_id_backed_catalog(addon)
            streams = [
                dict(s, id_source=id_kind, catalog_backed=catalog_backed) if isinstance(s, dict) else s
                for s in streams
            ]
        if streams and is_movie_request:
            streams = _api.drop_tiny_movie_files(streams, abort_event=abort_event)
        return addon.get("name", "Unknown"), streams

    def fetch_from_plugin(scraper_obj, target_tmdb_id):
        if abort_event and abort_event.is_set():
            return scraper_obj.get("name", "Plugin"), []
        from . import plugins
        provider_name = plugins.get_scraper_provider_name(scraper_obj)
        streams = plugins.execute_scraper(
            scraper_obj,
            target_tmdb_id,
            actual_media,
            season=season,
            episode=episode,
            timeout=provider_timeout,
            expected_title=title,
        )
        print(f"[STREAM DEBUG] plugin scraper done scraper={scraper_obj.get('name')!r} raw_cards={len(streams or [])}")
        if streams and is_movie_request:
            streams = _api.drop_tiny_movie_files(streams, abort_event=abort_event)
        return provider_name, streams

    def fetch_from_custom_plugin(scraper_obj):
        if abort_event and abort_event.is_set():
            return getattr(scraper_obj, "name", "Custom Plugin"), []
        from . import custom_plugins
        scraper_name = getattr(scraper_obj, "name", "Custom Plugin")
        scraper_id = getattr(scraper_obj, "id", "")

        # The opened catalog's plugin was already asked first: reuse its result.
        if catalog_future is not None and str(getattr(scraper_obj, "id", "")) == str(getattr(catalog_scraper, "id", "")):
            if catalog_seeded:
                return scraper_name, []  # already in all_raw_streams
            remaining = CATALOG_PLUGIN_TIMEOUT + 5.0 - (time.monotonic() - catalog_started_at)
            return scraper_name, list(_collect_catalog_first(remaining))
        plugin_imdb_id = imdb_id
        if target_custom_route:
            if target_custom_route.lstrip().startswith("{") and "movieid" in target_custom_route.lower():
                prefix = "castletv"
            else:
                prefix = target_custom_route.split(":", 1)[0].lower().replace("custom.", "")
            s_name_clean = scraper_name.lower().replace(" ", "")
            s_id_clean = scraper_id.lower().replace("custom.", "")
            if prefix in (s_name_clean, s_id_clean) or s_name_clean in prefix or s_id_clean in prefix:
                if initial_custom_streams:
                    return scraper_name, initial_custom_streams
                plugin_imdb_id = target_custom_route

        try:
            # Plugins scrape slow sites: they get their own preference
            # (Custom Plugin Timeout, 15-120 s), or the provider one if longer.
            custom_timeout = max(custom_plugin_timeout, float(provider_timeout or 15.0))
            streams = custom_plugins.execute_custom_scraper(
                scraper_obj,
                imdb_id=plugin_imdb_id,
                media_type=actual_media,
                season=season,
                episode=episode,
                title=title,
                year=expected_year,
                tmdb_id=initial_tmdb_id,
                timeout=custom_timeout,
                fresh=force_refresh,
            )
            print(f"[STREAM DEBUG] custom scraper done scraper={scraper_name!r} raw_cards={len(streams or [])}")
            if (not streams and plugin_imdb_id == imdb_id and search_title
                    # CloudStream providers already searched by title and
                    # accepted only a page with the same IMDb/TMDb id.
                    and not getattr(scraper_obj, "is_cloudstream", False)
                    and custom_plugins._scraper_serves(scraper_obj, custom_plugins.CAPABILITY_CATALOG)
                    and not (abort_event and abort_event.is_set())):
                # Catalog plugins (DudeFilms, BollyFlix, 9KMovies...) answer
                # only for their own catalog's entries, never an IMDb/TMDB id:
                # look the title up in that catalog (exact title, and year
                # when both are known) and ask for that entry's streams.
                route = custom_plugins.find_route_by_title(
                    scraper_id, search_title, actual_media, expected_year, timeout=8.0)
                if route:
                    streams = custom_plugins.execute_custom_scraper(
                        scraper_obj, imdb_id=route, media_type=actual_media, season=season,
                        episode=episode, title=title, year=expected_year, tmdb_id=initial_tmdb_id,
                        timeout=custom_timeout, fresh=force_refresh)
                    streams = [dict(st, own_page=True) for st in streams or [] if isinstance(st, dict)]
                    print(f"[STREAM DEBUG] custom catalog title match scraper={scraper_name!r} "
                          f"route={route[:70]!r} raw_cards={len(streams)}")
            if streams and is_movie_request:
                streams = _api.drop_tiny_movie_files(streams, abort_event=abort_event)
            return scraper_name, streams
        except Exception as e:
            print(f"[STREAM DEBUG] custom scraper failed scraper={scraper_name!r}: {e}")
            return scraper_name, []

    all_raw_streams = list(initial_custom_streams)
    catalog_seeded = catalog_first_done
    if cached and not force_refresh:
        cache_seed_streams = usable_cache_candidates if source_scope else usable_cached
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
    search_title = str(title or catalog_title or "").strip()
    try:
        from . import app_prefs
        title_search_on = bool(app_prefs.get("streams_search_addon_catalogs"))
    except Exception:
        title_search_on = False
    if title_search_on and search_title:
        for addon in direct_stream_addons:
            # The addon that issued the requested id already answers for it.
            if _api.addon_owns_item_id(addon, str(imdb_id or "")) and not str(imdb_id or "").startswith(("tt", "tmdb:")):
                continue
            if target_custom_route and _api.addon_owns_item_id(addon, target_custom_route):
                continue
            if _api._get_search_catalogs_for_addon(addon, "other", cache_only=True) or \
                    _api._get_search_catalogs_for_addon(addon, "series" if season is not None else "movie", cache_only=True):
                title_search_addons.append(addon)
        if title_search_addons:
            print(f"[STREAM DEBUG] title search addons={[a.get('name') for a in title_search_addons]} title={search_title!r}")

    alt_titles_box = []
    alt_titles_lock = threading.Lock()

    def title_search_alt_titles():
        """TMDb's other names for the title, fetched once per lookup."""
        with alt_titles_lock:
            if not alt_titles_box:
                tmdb_ref = known_tmdb_id or (imdb_id if str(imdb_id or "").startswith("tmdb:") else None)
                alt_media = "series" if season is not None or actual_media in ("series", "anime") else "movie"
                alt_titles_box.append(_api.tmdb_alternative_titles(tmdb_ref, alt_media) if tmdb_ref else [])
            return alt_titles_box[0]

    def fetch_by_title_search(addon, direct_future=None):
        """Streams `addon` has for entries of its own catalogs named like the title."""
        name = addon.get("name", "Unknown")
        is_cancelled = (lambda: bool(abort_event and abort_event.is_set()))
        try:
            found = _api.find_addon_title_ids(addon, search_title, actual_media, expected_year,
                                         season, episode, is_cancelled=is_cancelled,
                                         alt_titles=title_search_alt_titles())
        except Exception as e:
            print(f"[STREAM DEBUG] title search error addon={name!r}: {type(e).__name__}: {e}")
            return name, []
        found = [i for i in found if i != imdb_id]
        if not found or is_cancelled():
            return name, []
        # The same addon already answered for the requested id: asking again
        # spends its rate limit (CNCVerse allows a stream request every ~2 s).
        if direct_future is not None:
            try:
                _n, direct_streams = direct_future.result(timeout=provider_timeout + 10)
            except Exception:
                direct_streams = []
            if direct_streams:
                print(f"[STREAM DEBUG] title search skipped addon={name!r}: direct lookup has {len(direct_streams)} streams")
                return name, []
        collected = []
        for item_id in found:
            if is_cancelled():
                break
            _n, streams = fetch_from_addon(addon, item_id)
            # Matched by exact title (and episode): this title's own streams,
            # as for a card opened from the addon's catalog. The title check
            # would drop "Roktofolok [Hindi]" files named "Roktofolok.720p".
            collected.extend(dict(s, own_page=True) for s in streams or [] if isinstance(s, dict))
        print(f"[STREAM DEBUG] title search done addon={name!r} ids={len(found)} streams={len(collected)}")
        return name, collected

    total_providers = len(all_stream_addons) + len(plugin_scrapers) + len(enabled_custom_scrapers) + len(title_search_addons)
    max_workers_limit = 24
    num_workers = min(max(total_providers, 4), max_workers_limit) if total_providers > 0 else 1
    tier_gate = None
    provider_answers = {}
    if tier_names is not None and total_providers > 0:
        from . import stream_tiers
        tier_gate = stream_tiers.TierGate(tier_of, tier_count, auto=tier_auto, abort_event=abort_event,
                                          slots=max_workers_limit)
        tiering["gate"] = tier_gate  # the details page lists tier_gate.asking()
        if (tiering.get("goal") != "new"
                and tier_gate.note_preferred(usable_cached, tiering.get("title_language") or "")):
            # The cache already has enough preferred streams: refresh the
            # first tier only. Fewer still count towards the search's goal.
            tier_gate.mark_satisfied()
        # Every request is submitted now; a later tier's waits for its turn
        # without a worker slot (the gate allows max_workers_limit at once).
        num_workers = min(total_providers + 4, 256)

    def _job(name, fn, use_slot=True):
        """``fn`` as submitted: held back until its tier starts (tiered search)."""
        return tier_gate.wrap(name, fn, use_slot) if tier_gate is not None else fn
    if num_workers > 0 and total_providers > 0:
        if abort_event and abort_event.is_set():
            return []
        try:
            # Explicit executor: the `with` form waits for every worker on exit,
            # which nullifies the wait() timeout handled inside the loop.
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=num_workers)
        except RuntimeError:
            return []
        future_to_addon = {}
        provider_answers = {}  # name -> (stream count, seconds, timed out), see stream_tiers
        direct_futures_by_url = {}
        futures = set()
        plugin_futures = set()
        queried_addon_urls = set()
        queried_plugin_ids = set()
        effective_collection_timeout = provider_collection_timeout
        if enabled_custom_scrapers:
            # Custom plugins may use their whole time limit.
            effective_collection_timeout = max(effective_collection_timeout, custom_plugin_timeout + 6.0)
        if catalog_future is not None and not catalog_future.done():
            # The opened catalog's plugin may need its whole time limit.
            effective_collection_timeout = max(
                effective_collection_timeout,
                CATALOG_PLUGIN_TIMEOUT + 6.0 - (time.monotonic() - catalog_started_at),
            )
        collection_deadline = time.monotonic() + effective_collection_timeout
        print(f"[STREAM DEBUG] effective provider collection budget={effective_collection_timeout:.1f}s")

        try:
            # Fire off ID resolution in the background immediately so it is not
            # queued behind dozens of plugin scrapers.
            def resolve_and_submit():
                if live_channel:
                    # A channel has no film/episode IDs to look up (TMDB by
                    # its name): asking only made the search end seconds later.
                    return []
                from .tmdb_helper import resolve_all_provider_ids
                resolver_ids = [imdb_id]
                if known_tmdb_id:
                    resolver_ids.append(f"tmdb:{known_tmdb_id}")
                ids_to_fetch = resolve_all_provider_ids(resolver_ids, media_type, title)
                print(f"[STREAM DEBUG] ID resolver id={imdb_id!r} returned {len(ids_to_fetch or [])} IDs: {ids_to_fetch!r}")
                requested_ids = {str(i) for i in resolver_ids if i}
                return [i for i in (ids_to_fetch or []) if str(i) not in requested_ids]

            scoped_provider_cooling = bool(
                provider_scope
                and all_stream_addons
                and all(
                    _api.is_provider_in_cooldown(_get_provider_host(a.get("manifest_url", "")))
                    for a in all_stream_addons
                )
            )
            if scoped_provider_cooling:
                print(f"[STREAM DEBUG] skipping ID resolution: scoped provider {provider_scope!r} is cooling down")

            if not (abort_event and abort_event.is_set()) and not scoped_provider_cooling:
                resolve_future = executor.submit(resolve_and_submit)
            else:
                resolve_future = None

            # Direct stream providers:
            # 1. Plugin scrapers (Nuvio) & Custom drop-in plugins
            initial_tmdb_id = known_tmdb_id
            if not initial_tmdb_id and (plugin_scrapers or enabled_custom_scrapers):
                initial_tmdb_id = tmdb_helper.resolve_tmdb_id_for_kind(imdb_id, actual_media, title, year=expected_year)
                if initial_tmdb_id:
                    print(
                        f"[STREAM DEBUG] TMDB ID resolved from title for plugins: "
                        f"id={imdb_id!r} title={title!r} → tmdb_id={initial_tmdb_id!r} "
                        f"(known_tmdb_id was not supplied by the details page)"
                    )
                else:
                    print(
                        f"[STREAM DEBUG] No TMDB ID available for plugins: "
                        f"id={imdb_id!r} title={title!r} — plugin scrapers will wait for ID resolver"
                    )
            # Custom plugins and Stremio addons go into the pool before the
            # Nuvio scrapers: there can be dozens of those, each a Deno
            # process, and a source queued behind them waits a whole wave of
            # the pool even when it answers in a second or two.
            # 1b. Custom drop-in Python scrapers, in search order: plugins
            # that look the title up by IMDb/TMDB ID now, the ones with their
            # own catalog and the title-searching ones after the Stremio
            # addons (Preferences > Provider Priority's default order).
            def _custom_search_tier(c_scraper):
                if str(getattr(c_scraper, "lookup", "") or "").lower() == "id":
                    return 0
                try:
                    c_id = str(getattr(c_scraper, "id", ""))
                    if (custom_plugins.CAPABILITY_CATALOG in custom_plugins.get_scraper_capabilities(c_scraper)
                            and custom_plugins.is_capability_enabled(c_id, custom_plugins.CAPABILITY_CATALOG)):
                        return 1
                except Exception:
                    pass
                return 2

            def _submit_custom(c_scraper):
                c_name = getattr(c_scraper, "name", "Custom Plugin")
                print(f"[STREAM DEBUG] submitting custom scraper={c_name!r} id={imdb_id!r}")
                c_fut = executor.submit(_job(c_name, fetch_from_custom_plugin), c_scraper)
                future_to_addon[c_fut] = ({"name": c_name, "is_custom_plugin": True}, imdb_id)
                futures.add(c_fut)
                # Custom plugins often scrape several backends and answer
                # well after the first stream (Peachify takes ~15-20 s), so,
                # like Nuvio plugins, they keep the full collection budget
                # instead of the 15 s grace that follows the first stream.
                plugin_futures.add(c_fut)

            later_custom_scrapers = []
            for c_scraper in sorted(enabled_custom_scrapers or [], key=_custom_search_tier):
                if abort_event and abort_event.is_set():
                    return []
                if _custom_search_tier(c_scraper) == 0:
                    _submit_custom(c_scraper)
                else:
                    later_custom_scrapers.append(c_scraper)

            # 2. Direct Stremio addons (if any)
            for addon in direct_stream_addons:
                if abort_event and abort_event.is_set():
                    return []
                m_url = addon.get("manifest_url", "")
                if _api.has_stream_resource(addon, media_type=actual_media, item_id=imdb_id):
                    print(f"[STREAM DEBUG] direct ID accepted direct addon={addon.get('name')!r} id={imdb_id!r}")
                    d_fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, imdb_id)
                    future_to_addon[d_fut] = (addon, imdb_id)
                    futures.add(d_fut)
                    queried_addon_urls.add(m_url)
                    direct_futures_by_url[m_url] = d_fut
                else:
                    print(f"[STREAM DEBUG] direct ID not supported direct addon={addon.get('name')!r} id={imdb_id!r}")
                # A card resolved to IMDb is asked by its IMDb id; the addon
                # that owns the card also has streams under its own id
                # (CNCVerse's MovieBox episodes are only there), so ask it
                # with that id as well.
                if target_custom_route and _api.addon_owns_item_id(addon, target_custom_route) \
                        and not _api.addon_owns_item_id(addon, str(imdb_id)):
                    own_id = _api.route_owner_own_id(target_custom_route, season, episode)
                    if own_id and own_id != imdb_id:
                        print(f"[STREAM DEBUG] owner own ID accepted direct addon={addon.get('name')!r} id={own_id[:60]!r}")
                        o_fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, own_id)
                        future_to_addon[o_fut] = (addon, own_id)
                        futures.add(o_fut)

            # 2b. Optional: find the title by name in each addon's own catalogs
            # and ask for those entries (CNCVerse lists "Roktofolok [Hindi]"
            # under its own id and has nothing for the TMDb id).
            for addon in title_search_addons:
                if abort_event and abort_event.is_set():
                    return []
                # It mostly waits for the addon's direct lookup: no worker slot.
                t_fut = executor.submit(
                    _job(addon.get("name"), fetch_by_title_search, use_slot=False),
                    addon, direct_futures_by_url.get(addon.get("manifest_url", "")))
                future_to_addon[t_fut] = (addon, None)
                futures.add(t_fut)

            # 2c. Custom plugins with their own catalog, then title-searching ones.
            for c_scraper in later_custom_scrapers:
                if abort_event and abort_event.is_set():
                    return []
                _submit_custom(c_scraper)

            # 3. Nuvio plugin scrapers
            if initial_tmdb_id and plugin_scrapers:
                for scraper in plugin_scrapers:
                    if abort_event and abort_event.is_set():
                        return []
                    print(f"[STREAM DEBUG] direct TMDB ID accepted plugin={scraper.get('name')!r} tmdb_id={initial_tmdb_id!r}")
                    p_fut = executor.submit(_job(scraper.get("name"), fetch_from_plugin), scraper, initial_tmdb_id)
                    future_to_addon[p_fut] = (scraper, initial_tmdb_id)
                    futures.add(p_fut)
                    plugin_futures.add(p_fut)
                    queried_plugin_ids.add(scraper.get("id"))

            # 4. Torrent addons staging:
            torrent_addons_submitted = False
            latest_resolved_ids = []

            def _submit_torrent_addons():
                nonlocal torrent_addons_submitted
                if torrent_addons_submitted or not torrent_stream_addons:
                    return
                torrent_addons_submitted = True
                print(f"[STREAM DEBUG] submitting {len(torrent_stream_addons)} torrent addon(s)")
                for addon in torrent_stream_addons:
                    if abort_event and abort_event.is_set():
                        return
                    m_url = addon.get("manifest_url", "")
                    if m_url in queried_addon_urls:
                        continue
                    if _api.has_stream_resource(addon, media_type=actual_media, item_id=imdb_id):
                        print(f"[STREAM DEBUG] direct ID accepted torrent addon={addon.get('name')!r} id={imdb_id!r}")
                        fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, imdb_id)
                        future_to_addon[fut] = (addon, imdb_id)
                        queried_addon_urls.add(m_url)
                        futures.add(fut)
                    elif latest_resolved_ids:
                        for cur_id in latest_resolved_ids:
                            if _api.has_stream_resource(addon, media_type=actual_media, item_id=cur_id):
                                print(f"[STREAM DEBUG] resolved ID accepted torrent addon={addon.get('name')!r} id={cur_id!r}")
                                fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, cur_id)
                                future_to_addon[fut] = (addon, cur_id)
                                queried_addon_urls.add(m_url)
                                futures.add(fut)
                                break

            has_direct_providers = bool(
                source_scope != "torrent"
                and (plugin_scrapers or direct_stream_addons or enabled_custom_scrapers)
            )
            if not has_direct_providers:
                _submit_torrent_addons()

            direct_priority_deadline = time.monotonic() + 1.5 if (has_direct_providers and torrent_stream_addons and not torrent_addons_submitted) else 0.0

            if resolve_future:
                futures.add(resolve_future)

            first_stream_at = None
            last_incremental_cb_at = 0.0
            timed_out_providers = []

            def _note_answer(provider, count):
                name = str((provider or {}).get("name") or "").strip()
                if not name:
                    return
                elapsed = time.time() - refresh_started_at
                if tier_gate is not None and name.casefold() in tier_gate.started:
                    # From when its tier started, not from the search's start.
                    elapsed = time.monotonic() - tier_gate.started[name.casefold()]
                prev = provider_answers.get(name)
                if prev:
                    count, elapsed = prev[0] + count, min(prev[1], elapsed)
                provider_answers[name] = (count, elapsed, False)
                _slog(f"  {name}: {count} stream(s) in {elapsed:.1f}s")

            def _opened_tiers_answered():
                for f in futures:
                    if f is resolve_future:
                        return False
                    provider = future_to_addon.get(f, (None, None))[0] or {}
                    if tier_gate.is_open(provider.get("name")):
                        return False
                return True

            while futures:
                if abort_event and abort_event.is_set():
                    return []

                if tier_gate is not None and tier_gate.step(bool(all_raw_streams), _opened_tiers_answered()):
                    print(f"[STREAM DEBUG] tier search: starting tier {tier_gate.opened + 1} of {tier_gate.count}")
                    _slog(f"tier {tier_start + tier_gate.opened + 1} started: " + ", ".join(
                        sorted(n for n, rel in tier_of.items() if rel == tier_gate.opened)))

                if not torrent_addons_submitted and torrent_stream_addons:
                    has_direct_streams = any(is_direct_stream(s) for s in all_raw_streams)
                    deadline_passed = (time.monotonic() >= direct_priority_deadline)
                    all_direct_done = all(f.done() for f in future_to_addon.keys() if f != resolve_future)
                    if has_direct_streams or deadline_passed or all_direct_done:
                        _submit_torrent_addons()

                if all_raw_streams and first_stream_at is None:
                    first_stream_at = time.monotonic()

                active_deadline = collection_deadline
                resolve_pending = bool(resolve_future and resolve_future in futures)
                plugin_pending = bool(plugin_futures & futures)
                if (
                    first_stream_at is not None
                    and not resolve_pending
                    and not plugin_pending
                    and (torrent_addons_submitted or not torrent_stream_addons)
                ):
                    # After the first stream, the rest get the user's provider
                    # timeout (Preferences → Provider Request Timeout), not a
                    # fixed grace that could cut off slower providers.
                    active_deadline = min(collection_deadline, first_stream_at + float(provider_timeout))

                if not torrent_addons_submitted and torrent_stream_addons:
                    wait_timeout = max(0.0, min(direct_priority_deadline - time.monotonic(), active_deadline - time.monotonic()))
                else:
                    wait_timeout = max(0.0, active_deadline - time.monotonic())
                next_tier_at = tier_gate.next_open_at() if tier_gate is not None else None
                if next_tier_at is not None:
                    wait_timeout = min(wait_timeout, max(0.0, next_tier_at - time.monotonic()))

                done, futures = concurrent.futures.wait(futures, return_when=concurrent.futures.FIRST_COMPLETED, timeout=wait_timeout)
                if abort_event and abort_event.is_set():
                    return []
                if not done:
                    if not torrent_addons_submitted and torrent_stream_addons:
                        _submit_torrent_addons()
                        continue
                    if next_tier_at is not None and time.monotonic() < active_deadline:
                        continue  # time to start the next tier (top of the loop)
                    if tier_gate is not None:
                        tier_gate.cancel()
                    timed_out_providers = sorted({
                        str((future_to_addon[f][0] or {}).get("name") or "Unknown")
                        for f in futures if f in future_to_addon
                        and (tier_gate is None or tier_gate.is_open((future_to_addon[f][0] or {}).get("name")))
                    })
                    for name in timed_out_providers:
                        if name not in provider_answers:
                            provider_answers[name] = (0, time.time() - refresh_started_at, True)
                    print(f"[STREAM DEBUG] provider collection timed out pending={len(futures)} providers={timed_out_providers!r}")
                    _slog("timed out waiting for: " + ", ".join(timed_out_providers))
                    break

                batch_new_streams = False
                batch_last_addon = None
                for future in done:
                    if future == resolve_future:
                        try:
                            resolved_ids = future.result() or []
                            latest_resolved_ids = resolved_ids
                            if resolved_ids:
                                from .tmdb_helper import _decode_provider_item_id
                                is_encoded_id = bool(_decode_provider_item_id(imdb_id))
                                target_addons = all_stream_addons if torrent_addons_submitted else direct_stream_addons
                                for addon in target_addons:
                                    if abort_event and abort_event.is_set():
                                        return []
                                    m_url = addon.get("manifest_url", "")
                                    # Never query an addon twice for the same media item!
                                    if m_url in queried_addon_urls:
                                        continue
                                    for cur_id in resolved_ids:
                                        if _api.has_stream_resource(addon, media_type=actual_media, item_id=cur_id):
                                            print(f"[STREAM DEBUG] resolved ID accepted addon={addon.get('name')!r} id={cur_id!r}")
                                            new_fut = executor.submit(_job(addon.get("name"), fetch_from_addon), addon, cur_id)
                                            future_to_addon[new_fut] = (addon, cur_id)
                                            queried_addon_urls.add(m_url)
                                            futures.add(new_fut)
                                            break
                                if is_encoded_id:
                                    canonical_id = next(
                                        (str(i) for i in resolved_ids if str(i).startswith("tt")),
                                        None,
                                    )
                                    if canonical_id and canonical_id != imdb_id and canonical_id not in alias_cache_ids:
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
                                    resolved_tmdb = known_tmdb_id or tmdb_helper.resolve_tmdb_id_for_kind(
                                        imdb_id, actual_media, title, year=expected_year
                                    )
                                plugin_target_id = resolved_tmdb or (
                                    imdb_id if isinstance(imdb_id, str) and imdb_id.startswith("tt") else None
                                )
                                if plugin_target_id:
                                    for scraper in plugin_scrapers:
                                        if scraper.get("id") not in queried_plugin_ids:
                                            if abort_event and abort_event.is_set():
                                                return []
                                            print(f"[STREAM DEBUG] resolved ID accepted plugin={scraper.get('name')!r} target_id={plugin_target_id!r}")
                                            new_fut = executor.submit(_job(scraper.get("name"), fetch_from_plugin), scraper, plugin_target_id)
                                            future_to_addon[new_fut] = (scraper, plugin_target_id)
                                            queried_plugin_ids.add(scraper.get("id"))
                                            futures.add(new_fut)
                                            plugin_futures.add(new_fut)
                        except Exception as e:
                            print(f"Error resolving IDs: {e}")
                    else:
                        addon_obj = None
                        try:
                            addon_orig_info = future_to_addon.get(future, (None, None))
                            addon_obj = addon_orig_info[0] if addon_orig_info else None
                            addon_name, streams = future.result()
                            if tier_gate is not None and streams is stream_tiers.NOT_ASKED:
                                continue  # its tier never started
                            if (
                                isinstance(addon_obj, dict)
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
                            if streams and _api.addon_owns_item_id(addon_obj, requested_id):
                                # Asked for its own id (CNCVerse "cnc:..."): these
                                # are this card's streams. The title check would
                                # drop them for a card named "Title [Hindi]" when
                                # the files read "Title.1080p.Hindi".
                                streams = [
                                    dict(s, own_page=True) if isinstance(s, dict) else s
                                    for s in streams
                                ]
                            if streams and addon_obj and addon_obj.get("id"):
                                streams = _filter_mismatched_movie_streams(streams, allow_html_probe=True)
                            else:
                                streams = _filter_mismatched_movie_streams(streams, allow_html_probe=False)
                            _note_answer(addon_obj, len(streams or []))
                            if (streams and tier_gate is not None and not tier_gate.satisfied
                                    and (stream_tiers.has_media(streams) if tiering.get("goal") == "new"
                                         else tier_gate.note_preferred(streams, tiering.get("title_language") or ""))):
                                tier_gate.mark_satisfied()
                                print(f"[STREAM DEBUG] tier search: enough preferred streams with {addon_name!r}; "
                                      f"tiers after {tier_gate.opened + 1} of {tier_gate.count} not asked")
                                _slog(f"{'new' if tiering.get('goal') == 'new' else 'preferred'} stream from {addon_name}: tiers after "
                                      f"{tier_start + tier_gate.opened + 1} not asked")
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
                                if not torrent_addons_submitted and torrent_stream_addons and any(is_direct_stream(s) for s in streams):
                                    _submit_torrent_addons()
                        except Exception as e:
                            _note_answer(addon_obj, 0)
                            print(f"[STREAM DEBUG] addon future failed addon={addon_obj.get('name') if addon_obj else 'Unknown'!r}: {type(e).__name__}: {e}")

                if batch_new_streams and futures and callback and not (abort_event and abort_event.is_set()):
                    now_mono = time.monotonic()
                    if last_incremental_cb_at == 0.0 or (now_mono - last_incremental_cb_at) >= 0.35:
                        last_incremental_cb_at = now_mono
                        current_parsed = process_raw_streams(list(all_raw_streams), season=season, episode=episode, ep_title=ep_title, title=title, expected_year=expected_year, preferred_provider=route_provider_name, title_is_adult=route_title_is_adult)
                        print(f"[STREAM DEBUG] incremental results addon={batch_last_addon!r} raw_total={len(all_raw_streams)} parsed_cards={len(current_parsed)}")
                        if source_scope:
                            current_scope = [s for s in current_parsed if _stream_matches_source_scope(s, source_scope)]
                            preserved_scope = [s for s in usable_cached if not _stream_matches_source_scope(s, source_scope)]
                            callback(preserved_scope + current_scope, is_cached=False, is_complete=False)
                        else:
                            callback(current_parsed, is_cached=False, is_complete=False)
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                return []
            raise
        finally:
            if tier_gate is not None:
                tier_gate.cancel()  # requests of tiers never started return at once
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        if tier_gate is not None:
            asked = {n for n, rel in tier_of.items() if rel <= tier_gate.opened}
            tier_names = asked
            tier_not_asked = [n for n, _k in tier_eligible if str(n).strip().casefold() not in asked]
            tiering["opened_to"] = tier_start + tier_gate.opened + 1
        if provider_answers and not (abort_event and abort_event.is_set()):
            try:
                from . import stream_tiers
                stream_tiers.record_search(provider_answers)
            except Exception as e:
                print(f"[STREAM DEBUG] provider stats not recorded: {e}")

    # Cancellation invalidates persistence as well as UI callbacks. The HTTP
    # workers may finish in the background, but an obsolete request must not
    # mutate the cache after a newer item/source has been selected.
    if abort_event and abort_event.is_set():
        print(f"[STREAM DEBUG] cache write skipped: request cancelled id={imdb_id!r}")
        return []

    parsed_streams = process_raw_streams(all_raw_streams, season=season, episode=episode, ep_title=ep_title, title=title, expected_year=expected_year, preferred_provider=route_provider_name, title_is_adult=route_title_is_adult)
    selected_scope_streams = None
    other_scope_streams = []
    if source_scope:
        selected_scope_streams = [s for s in parsed_streams if _stream_matches_source_scope(s, source_scope)]
        # A scoped refresh still asks every provider, so the other source
        # category is refreshed too. Keep it instead of throwing it away:
        # otherwise switching Direct/Torrents afterwards shows an empty list
        # (and provider dropdown) until the user reloads the page.
        other_scope_streams = [s for s in parsed_streams if not _stream_matches_source_scope(s, source_scope)]
        preserved_scope = [s for s in usable_cached if not _stream_matches_source_scope(s, source_scope)]
        merged_other = _merge_parsed_streams(other_scope_streams, preserved_scope)
        final_streams = merged_other + selected_scope_streams if (merged_other or selected_scope_streams) else []
    else:
        final_streams = parsed_streams
    print(f"[STREAM DEBUG] collection finished raw_cards={len(all_raw_streams)} parsed_cards={len(final_streams or [])} cached_fallback={bool(not final_streams and cached)}")

    if final_streams:
        if source_scope:
            if selected_scope_streams:
                if other_scope_streams and not provider_scope:
                    # Both categories came back from this all-provider pass, so
                    # persist a complete result and let the page keep the other
                    # category ready for an instant source switch.
                    merged_streams = database.save_cached_streams_full(
                        cache_key, direct_source_cache_key, torrent_source_cache_key,
                        final_streams, started_at=refresh_started_at, abort_event=abort_event,
                    )
                else:
                    merged_streams = database.save_cached_streams_partial(
                        cache_key, source_cache_key, selected_scope_streams, source_scope,
                        started_at=refresh_started_at, abort_event=abort_event,
                        preserved_streams=usable_cached,
                    )
                if abort_event and abort_event.is_set():
                    return []
                if merged_streams is not None:
                    final_streams = merged_streams
        else:
            merged_streams = database.save_cached_streams_full(
                cache_key, direct_source_cache_key, torrent_source_cache_key,
                final_streams, started_at=refresh_started_at, abort_event=abort_event,
            )
            if abort_event and abort_event.is_set():
                return []
            if merged_streams is not None:
                final_streams = merged_streams
        for alias_id in alias_cache_ids[:1]:
            alias_key = get_stream_cache_key(alias_id, media_type, season, episode) + provider_cache_suffix
            if alias_key != cache_key:
                if source_scope:
                    if selected_scope_streams:
                        if other_scope_streams and not provider_scope:
                            database.save_cached_streams_full(
                                alias_key, alias_key + ":source:direct", alias_key + ":source:torrent",
                                final_streams, started_at=refresh_started_at, abort_event=abort_event,
                            )
                        else:
                            database.save_cached_streams_partial(
                                alias_key, alias_key + ":source:" + source_scope,
                                selected_scope_streams, source_scope,
                                started_at=refresh_started_at, abort_event=abort_event,
                                preserved_streams=usable_cached,
                            )
                else:
                    database.save_cached_streams_full(
                        alias_key, alias_key + ":source:direct", alias_key + ":source:torrent",
                        final_streams, started_at=refresh_started_at, abort_event=abort_event,
                    )
        final_streams = [
            stream for stream in final_streams
            if _is_cached_torrent_stream(stream)
            or not database.is_stream_stale(stream, max_age_seconds=1800)
        ]
        if not provider_scope and not (abort_event and abort_event.is_set()):
            gaps = timed_out_providers
            if tier_names is not None:
                # Providers of tiers not asked yet stay gaps, so "Search all"
                # asks them; this round's answered providers are filled.
                gaps = sorted(
                    {g for g in all_cache_gaps if str(g).strip().casefold() not in tier_names}
                    | set(tier_not_asked) | set(timed_out_providers)
                )
            database.save_stream_cache_gaps(cache_key, gaps, refresh_started_at)
        print(f"[STREAM DEBUG] saved {len(final_streams)} cards to cache key={cache_key!r} aliases={alias_cache_ids[:1]!r}")

    result_to_deliver = final_streams if final_streams else usable_cached
    _slog(
        f"done: {len(result_to_deliver or [])} card(s), {len(provider_answers)} provider(s) answered"
        + (f", {len(tier_not_asked)} not asked" if tier_names is not None else "")
    )
    if callback:
        print(f"[STREAM DEBUG] final callback cards={len(result_to_deliver or [])} cached={bool(not final_streams and cached)} complete=True")
        callback(result_to_deliver, is_cached=bool(not final_streams and cached), is_complete=True)

    return result_to_deliver


# Names that tests patch on api (or that api rebinds) are looked up
# there at call time. Imported last: api imports this module first.
from . import api as _api  # noqa: E402
