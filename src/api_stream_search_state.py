# api_stream_search_state.py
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

"""The state of one stream search: _StreamSearch holds what _get_torrents_streamed_all's steps share (the request, resolved ids, futures, tier gates), and those steps (fetching from addons and plugins, catalog-first lookups, tiering, filtering) as its methods."""

import urllib.request
import urllib.parse
import urllib.error
import time
from . import database
from . import tmdb_helper
from . import plugins
from .tmdb_helper import resolve_all_provider_ids
import concurrent.futures
from .content_filters import is_type_match
from .catalog_capabilities import addon_has_id_backed_catalog
from .stream_types import is_torrent_stream
from .stream_matching import (
    filter_movie_streams,
    canonical_id_kind,
    strict_stream_title_mismatch,
)
from .stream_release_names import MATCH_MISMATCH, match_stream_to_episode
from .stream_processing import process_raw_streams
from . import same_film_posts
from . import provider_failures


class _StreamSearch:
    """The shared state of one stream search (_get_torrents_streamed_all): what used to be locals its nested functions captured, and those functions as methods."""

    def _slog(self, message):
        from .app_log import stream_search_log
        stream_search_log(f"[{self.search_label}] +{time.monotonic() - self.search_t0:5.1f}s {message}")

    def _title_kind(self):
        """Anime, other animation or live action (provider_focus), "" when
        not known. Looked up only when a provider's turn depends on it."""
        from . import provider_focus
        kind = provider_focus.title_kind(self.media_type)
        if kind or self.live_channel:
            return kind
        custom = (self.custom_plugins.get_enabled_scrapers_for_type(self.media_type)
                  if self.custom_plugins.scrapers_enabled() else [])
        depends = any(provider_focus.provider_focus(s) in (provider_focus.ANIME, provider_focus.ANIMATION) for s in custom)
        if depends and (self.known_tmdb_id or str(self.imdb_id).startswith(("tt", "tmdb:"))):
            try:
                kind = provider_focus.title_kind(
                    self.media_type, tmdb_helper.tmdb_data_for(self.imdb_id, self.media_type, self.known_tmdb_id))
            except Exception as e:
                print(f"[STREAM DEBUG] title kind not known: {e}")
        if not kind and self.catalog_scraper is not None and provider_focus.provider_focus(self.catalog_scraper) == provider_focus.ANIME:
            kind = provider_focus.ANIME  # opened from an anime site
        return kind

    def _drop_other_language_films(self, streams, addon_name=""):
        """Drop movie releases tagged with a language the film was not made
        in (stream_matching.stream_language_mismatch): "Oh.My.Ghost.2022.KOREAN"
        for the Tamil "Oh My Ghost" (2022)."""
        from .stream_matching import stream_language_mismatch
        if not any(isinstance(s, dict) and stream_language_mismatch(s, "xx", addon_name) for s in streams):
            return streams  # no release names a language: no TMDB lookup needed
        if "code" not in self.film_language:
            try:
                self.film_language["code"] = tmdb_helper.original_language_for(self.imdb_id, self.media_type, self.known_tmdb_id)
            except Exception:
                self.film_language["code"] = ""
        code = self.film_language["code"]
        if not code:
            return streams
        kept = []
        for stream in streams:
            lang = stream_language_mismatch(stream, code, addon_name) if isinstance(stream, dict) else ""
            if lang:
                print(f"[STREAM DEBUG] discarded {lang!r} release of another film (film language {code!r}) "
                      f"title={self.title!r} url={(stream.get('url') or '')[:80]}")
                continue
            kept.append(stream)
        return kept

    def _filter_mismatched_movie_streams(self, streams, allow_html_probe=False, addon_name=""):
        """Drop streams belonging to a different title, wrong format, or HTML redirect pages."""
        filtered_list = _api.filter_non_media_html_streams(streams, allow_network_probe=allow_html_probe)
        if not self.title:
            return filtered_list
        if self.season is None or self.episode is None:
            # Movies: one verdict per stream (stream_matching.filter_movie_streams).
            from .stream_matching import filter_movie_streams
            accepted, rejected = filter_movie_streams(filtered_list, self.title, self.expected_year, strict=True)
            for stream in rejected:
                print(f"[STREAM DEBUG] discarded stream of another title title={self.title!r} url={(stream.get('url') or '')[:80]}")
            return self._drop_other_language_films(accepted, addon_name)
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
                and strict_stream_title_mismatch(stream, self.title) == MATCH_MISMATCH
            ):
                print(f"[STREAM DEBUG] discarded direct stream without exact title sequence title={self.title!r} url={(stream.get('url') or '')[:80]}")
                continue
            if match_stream_to_episode(stream, self.season, self.episode, ep_title=self.ep_title, series_title=self.title) == MATCH_MISMATCH:
                print(f"[STREAM DEBUG] discarded episode/movie-mismatched stream title={self.title!r} url={(stream.get('url') or '')[:80]}")
                continue
            accepted.append(stream)
        return accepted

    def _parse_catalog_streams(self, raw_streams):
        return process_raw_streams(
            list(raw_streams or []), season=self.season, episode=self.episode, ep_title=self.ep_title, title=self.title,
            expected_year=self.expected_year, preferred_provider=self.route_provider_name,
            title_is_adult=self.route_title_is_adult,
        )

    def _save_catalog_result(self, raw_streams):
        # Saved even when this lookup was dropped ("More" pressed while it
        # ran): it is this title's own result, so a later search reuses it.
        # Not without streams: a site that did not answer looks the same.
        if self.catalog_cache_key and raw_streams:
            database.save_cached_streams(self.catalog_cache_key, self._parse_catalog_streams(raw_streams))

    def _ask_other_posts(self):
        """Ask the plugin for the film's other posts, side by side with its
        own one. Returns a function that waits for their labelled streams."""
        posts = (getattr(self, "catalog_other_posts", None) or [])[:same_film_posts.MAX_OTHER_POSTS]
        if not posts:
            return lambda: []

        def ask(post_id):
            streams = self.custom_plugins.execute_custom_scraper(
                self.catalog_scraper, imdb_id=post_id, media_type=self.media_type, season=self.season,
                episode=self.episode, title=self.catalog_title_for_lookup, year=self.catalog_year_for_lookup,
                tmdb_id=self.catalog_tmdb_for_lookup, timeout=_ss.CATALOG_PLUGIN_TIMEOUT, fresh=self.force_refresh,
            ) or []
            return [s for s in streams
                    if strict_stream_title_mismatch(s, self.catalog_title_for_lookup, own_page=self.catalog_by_own_route) != MATCH_MISMATCH]

        deadline = time.monotonic() + _ss.CATALOG_PLUGIN_TIMEOUT
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(posts), thread_name_prefix="other-posts")
        asked = [(post_id, pool.submit(ask, post_id)) for post_id in posts]
        pool.shutdown(wait=False)

        def collect():
            found = []
            for post_id, future in asked:
                try:
                    streams = future.result(timeout=max(0.0, deadline - time.monotonic()))
                except Exception as e:
                    print(f"[STREAM DEBUG] other post failed {str(post_id)[:100]!r}: {type(e).__name__}: {e}")
                    continue
                found.extend(self._labelled(streams, post_id))
            return found
        return collect

    def _labelled(self, streams, post_id):
        return same_film_posts.label_streams(streams, same_film_posts.post_label(
            post_id, self.catalog_title_for_lookup, self.catalog_year_for_lookup))

    def _run_catalog_plugin(self):
        print(f"[STREAM DEBUG] catalog plugin first lookup starting plugin={getattr(self.catalog_scraper, 'name', '')!r} id={str(self.catalog_lookup_id)[:120]!r} s={self.season} e={self.episode}")
        other_streams = self._ask_other_posts()
        c_streams = self.custom_plugins.execute_custom_scraper(
            self.catalog_scraper,
            imdb_id=self.catalog_lookup_id,
            media_type=self.media_type,
            season=self.season,
            episode=self.episode,
            title=self.catalog_title_for_lookup,
            year=self.catalog_year_for_lookup,
            tmdb_id=self.catalog_tmdb_for_lookup,
            timeout=_ss.CATALOG_PLUGIN_TIMEOUT,
            fresh=self.force_refresh,
        ) or []
        # The card is this plugin's own, but still drop streams that name
        # a different title outright.
        raw_count = len(c_streams)
        c_streams = [
            stream for stream in c_streams
            if strict_stream_title_mismatch(stream, self.catalog_title_for_lookup, own_page=self.catalog_by_own_route) != MATCH_MISMATCH
        ]
        if self.catalog_by_own_route and raw_count and not c_streams and self.catalog_title_for_lookup:
            # Every file on the saved post is another title: the site
            # reused the post. Find where this title lives now and ask again.
            try:
                moved_route = self.custom_plugins.find_route_by_title(
                    str(getattr(self.catalog_scraper, "id", "")), self.catalog_title_for_lookup, self.media_type,
                    year=self.catalog_year_for_lookup, exclude_id=self.catalog_lookup_id,
                )
            except Exception as e:
                print(f"[STREAM DEBUG] catalog plugin title re-lookup failed: {e}")
                moved_route = None
            if moved_route:
                print(f"[STREAM DEBUG] saved post {str(self.catalog_lookup_id)[:100]!r} now holds another title; "
                      f"retrying {self.catalog_title_for_lookup!r} at {moved_route[:100]!r}")
                c_streams = [
                    stream for stream in (self.custom_plugins.execute_custom_scraper(
                        self.catalog_scraper, imdb_id=moved_route, media_type=self.media_type, season=self.season,
                        episode=self.episode, title=self.catalog_title_for_lookup, year=self.catalog_year_for_lookup,
                        tmdb_id=self.catalog_tmdb_for_lookup, timeout=_ss.CATALOG_PLUGIN_TIMEOUT, fresh=self.force_refresh,
                    ) or [])
                    if strict_stream_title_mismatch(stream, self.catalog_title_for_lookup, own_page=self.catalog_by_own_route) != MATCH_MISMATCH
                ]
        others = other_streams()
        if others:
            # The same file can be on two posts; the opened card's comes first.
            urls = {s.get("url") for s in c_streams if isinstance(s, dict) and s.get("url")}
            c_streams = self._labelled(c_streams, self.catalog_lookup_id)
            for stream in others:
                url = stream.get("url") if isinstance(stream, dict) else None
                if url and url in urls:
                    continue
                urls.add(url)
                c_streams.append(stream)
        if self.catalog_by_own_route:
            # Found on the plugin's own page for this card, not by a title
            # search, so the title checks keep links that do not name the
            # film (a host label such as "<Host> 720p").
            c_streams = [
                dict(stream, own_page=True) if isinstance(stream, dict) else stream
                for stream in c_streams
            ]
        print(f"[STREAM DEBUG] catalog plugin first lookup returned {len(c_streams)} stream(s)")
        self._save_catalog_result(c_streams)
        return c_streams

    def _collect_catalog_first(self, wait_budget):
        """Wait up to wait_budget seconds for the catalog plugin's streams."""
        if self.catalog_future is None or self.catalog_first_done:
            return self.initial_custom_streams
        try:
            c_streams = self.catalog_future.result(timeout=max(0.0, wait_budget))
        except concurrent.futures.TimeoutError:
            return self.initial_custom_streams
        except Exception as e:
            print(f"[STREAM DEBUG] catalog plugin first lookup failed: {e}")
            c_streams = []
        self.catalog_first_done = True
        self.initial_custom_streams = list(c_streams or [])
        return self.initial_custom_streams

    def _has_wrong_tmdb(self, stream):
        if not isinstance(stream, dict):
            return False
        stored_tmdb = stream.get("plugin_scraper_tmdb_id")
        if not stored_tmdb:
            return False
        return str(stored_tmdb).strip() != str(self.known_tmdb_id).strip()

    def _keep_non_anime_cache_stream(self, stream):
        if not isinstance(stream, dict) or is_torrent_stream(stream):
            return True
        scraper_id = str(stream.get("plugin_scraper_id") or "")
        if stream.get("is_nuvio_plugin") and scraper_id in self.anime_only_ids:
            return False
        cached_names = stream.get("addon_names") or []
        if isinstance(cached_names, str):
            cached_names = [cached_names]
        else:
            cached_names = list(cached_names)
        if stream.get("addon_name"):
            cached_names.append(stream.get("addon_name"))
        return not any(
            str(name).strip().casefold() in self.anime_only_provider_names
            for name in cached_names
            if name
        )

    def _custom_is_torrent(self, s):
        return plugins.is_torrent_capable_scraper({
            "raw_id": getattr(s, "id", ""),
            "name": getattr(s, "name", ""),
            "description": getattr(s, "description", ""),
            "formats": getattr(s, "formats", None) or [],
        })

    def _tier_kind(self, name, fallback):
        return self.app_prefs.provider_kind(name) or fallback

    def _in_tier(self, name):
        return str(name or "").strip().casefold() in self.tier_names

    def fetch_from_addon(self, addon_orig, cur_id):
        if self.abort_event and self.abort_event.is_set():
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

        # What the "stream" resource says about itself beats the general lists.
        own = [r for r in resources or [] if isinstance(r, dict) and str(r.get("name", "")).lower() == "stream"]
        if own and all(r.get("types") is not None for r in own):
            addon_types = [t for r in own for t in r["types"]]
        if own and all(r.get("idPrefixes") is not None for r in own):
            addon_prefixes = [p for r in own for p in r["idPrefixes"]]

        matched_media_type = self.actual_media
        if addon_types is not None:
            type_match = next((t for t in addon_types if is_type_match(t, self.actual_media)), None)
            if not type_match and self.actual_media == "anime" and str(cur_id).startswith(("tt", "tmdb:")):
                type_match = next((t for t in addon_types if is_type_match(t, "series")), None)
            if type_match:
                matched_media_type = type_match
            else:
                has_cat_match = any(is_type_match(cat.get("type"), self.actual_media) for cat in (addon.get("catalogs") or []))
                has_prefix_match = addon_prefixes and any(str(cur_id).startswith(p) for p in addon_prefixes)
                if not (has_cat_match or has_prefix_match):
                    print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: media type mismatch")
                    return addon.get("name", "Unknown"), []

        if addon_prefixes is not None:
            if not any(str(cur_id).startswith(p) for p in addon_prefixes):
                print(f"[STREAM DEBUG] addon skipped addon={addon.get('name')!r} id={cur_id!r}: ID prefix mismatch prefixes={addon_prefixes!r}")
                return addon.get("name", "Unknown"), []

        if not _api.has_stream_resource(addon, media_type=self.actual_media, item_id=cur_id):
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

        series_types = ["series", "tv", "anime", "tvshow"]
        if any(is_type_match(matched_media_type, known) for known in ("movie", "music", "events", "other")):
            resource_type = "series"
        else:
            # "series", or a type of the addon's own naming ("Space Shows").
            resource_type = urllib.parse.quote(str(matched_media_type), safe="")
            series_types.append(matched_media_type)
        if (matched_media_type in series_types or self.actual_media in ["series", "anime", "tv"]) and self.season is not None and self.episode is not None:
            if clean_cur_id.startswith(("tt", "tmdb:")):
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(clean_cur_id, safe=':')}:{self.season}:{self.episode}.json"
            elif clean_cur_id.startswith("kitsu:"):
                parts = clean_cur_id.split(":")
                kitsu_base = ":".join(parts[:2]) if len(parts) >= 2 else clean_cur_id
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(kitsu_base, safe=':')}:{self.episode}.json"
            else:
                # Custom episode ID (e.g. hse-..., hmm-..., htv-..., yt_id:..., etc.)
                url = f"{base_url}stream/{resource_type}/{urllib.parse.quote(str(cur_id), safe=':')}.json"
        else:
            url = f"{base_url}stream/{urllib.parse.quote(str(matched_media_type), safe='')}/{urllib.parse.quote(str(cur_id), safe=':')}.json"

        print(f"[STREAM DEBUG] addon request start addon={addon.get('name')!r} id={cur_id!r} type={matched_media_type!r}")
        # Providers can take longer than a short UI interaction to return a
        # stream list. The old 5s limit caused the first details-page search to
        # fail while an immediate manual retry often succeeded.
        # Omit retries: _request_addon_streams already defaults to the
        # configured stream-provider retry policy.
        streams = _api._request_addon_streams(
            addon, url, timeout=self.provider_timeout, abort_event=self.abort_event,
            bypass_url_cache=self.force_refresh,
        )
        self._note_failure(addon.get("name"), None if streams else provider_failures.noted())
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
        if streams and self.is_movie_request:
            streams = _api.drop_tiny_movie_files(streams, abort_event=self.abort_event)
        return addon.get("name", "Unknown"), streams

    def fetch_from_plugin(self, scraper_obj, target_tmdb_id):
        if self.abort_event and self.abort_event.is_set():
            return scraper_obj.get("name", "Plugin"), []
        from . import plugins
        provider_name = plugins.get_scraper_provider_name(scraper_obj)
        streams = plugins.execute_scraper(
            scraper_obj,
            target_tmdb_id,
            self.actual_media,
            season=self.season,
            episode=self.episode,
            timeout=self.provider_timeout,
            expected_title=self.title,
        )
        self._note_failure(scraper_obj.get("name"), getattr(streams, "_failure", None))
        print(f"[STREAM DEBUG] plugin scraper done scraper={scraper_obj.get('name')!r} raw_cards={len(streams or [])}")
        if streams and self.is_movie_request:
            streams = _api.drop_tiny_movie_files(streams, abort_event=self.abort_event)
        return provider_name, streams

    def fetch_from_custom_plugin(self, scraper_obj):
        if self.abort_event and self.abort_event.is_set():
            return getattr(scraper_obj, "name", "Custom Plugin"), []
        from . import custom_plugins
        scraper_name = getattr(scraper_obj, "name", "Custom Plugin")
        scraper_id = getattr(scraper_obj, "id", "")

        # The opened catalog's plugin was already asked first: reuse its result.
        if self.catalog_future is not None and str(getattr(scraper_obj, "id", "")) == str(getattr(self.catalog_scraper, "id", "")):
            if self.catalog_seeded:
                return scraper_name, []  # already in all_raw_streams
            remaining = _ss.CATALOG_PLUGIN_TIMEOUT + 5.0 - (time.monotonic() - self.catalog_started_at)
            return scraper_name, list(self._collect_catalog_first(remaining))
        plugin_imdb_id = self.imdb_id
        if self.target_custom_route:
            if self.target_custom_route.lstrip().startswith("{"):
                from . import custom_plugins
                prefix = custom_plugins.route_owner_plugin(self.target_custom_route)
            else:
                prefix = self.target_custom_route.split(":", 1)[0].lower().replace("custom.", "")
            s_name_clean = scraper_name.lower().replace(" ", "")
            s_id_clean = scraper_id.lower().replace("custom.", "")
            if prefix in (s_name_clean, s_id_clean) or s_name_clean in prefix or s_id_clean in prefix:
                if self.initial_custom_streams:
                    return scraper_name, self.initial_custom_streams
                plugin_imdb_id = self.target_custom_route

        try:
            # Plugins scrape slow sites: they get their own preference
            # (Custom Plugin Timeout, 15-120 s), or the provider one if longer.
            custom_timeout = max(self.custom_plugin_timeout, float(self.provider_timeout or 15.0))
            streams = custom_plugins.execute_custom_scraper(
                scraper_obj,
                imdb_id=plugin_imdb_id,
                media_type=self.actual_media,
                season=self.season,
                episode=self.episode,
                title=self.title,
                year=self.expected_year,
                tmdb_id=self.initial_tmdb_id,
                timeout=custom_timeout,
                fresh=self.force_refresh,
            )
            print(f"[STREAM DEBUG] custom scraper done scraper={scraper_name!r} raw_cards={len(streams or [])}")
            if (not streams and plugin_imdb_id == self.imdb_id and self.search_title
                    # CloudStream providers already searched by title and
                    # accepted only a page with the same IMDb/TMDb id.
                    and not getattr(scraper_obj, "is_cloudstream", False)
                    and custom_plugins._scraper_serves(scraper_obj, custom_plugins.CAPABILITY_CATALOG)
                    and not (self.abort_event and self.abort_event.is_set())):
                # Catalog plugins (blog-style sites) answer
                # only for their own catalog's entries, never an IMDb/TMDB id:
                # look the title up in that catalog (exact title, and year
                # when both are known) and ask for that entry's streams.
                route = custom_plugins.find_route_by_title(
                    scraper_id, self.search_title, self.actual_media, self.expected_year, timeout=8.0)
                if route:
                    streams = custom_plugins.execute_custom_scraper(
                        scraper_obj, imdb_id=route, media_type=self.actual_media, season=self.season,
                        episode=self.episode, title=self.title, year=self.expected_year, tmdb_id=self.initial_tmdb_id,
                        timeout=custom_timeout, fresh=self.force_refresh)
                    streams = [dict(st, own_page=True) for st in streams or [] if isinstance(st, dict)]
                    print(f"[STREAM DEBUG] custom catalog title match scraper={scraper_name!r} "
                          f"route={route[:70]!r} raw_cards={len(streams)}")
            if streams and self.is_movie_request:
                streams = _api.drop_tiny_movie_files(streams, abort_event=self.abort_event)
            return scraper_name, streams
        except Exception as e:
            print(f"[STREAM DEBUG] custom scraper failed scraper={scraper_name!r}: {e}")
            return scraper_name, []

    def title_search_alt_titles(self):
        """TMDb's other names for the title, fetched once per lookup."""
        with self.alt_titles_lock:
            if not self.alt_titles_box:
                tmdb_ref = self.known_tmdb_id or (self.imdb_id if str(self.imdb_id or "").startswith("tmdb:") else None)
                alt_media = "series" if self.season is not None or self.actual_media in ("series", "anime") else "movie"
                self.alt_titles_box.append(_api.tmdb_alternative_titles(tmdb_ref, alt_media) if tmdb_ref else [])
            return self.alt_titles_box[0]

    def fetch_by_title_search(self, addon, direct_future=None):
        """Streams `addon` has for entries of its own catalogs named like the title."""
        name = addon.get("name", "Unknown")
        is_cancelled = (lambda: bool(self.abort_event and self.abort_event.is_set()))
        try:
            found = _api.find_addon_title_ids(addon, self.search_title, self.actual_media, self.expected_year,
                                         self.season, self.episode, is_cancelled=is_cancelled,
                                         alt_titles=self.title_search_alt_titles())
        except Exception as e:
            print(f"[STREAM DEBUG] title search error addon={name!r}: {type(e).__name__}: {e}")
            return name, []
        found = [i for i in found if i != self.imdb_id]
        if not found or is_cancelled():
            return name, []
        # The same addon already answered for the requested id: asking again
        # spends its rate limit (one addon allows a stream request every ~2 s).
        if direct_future is not None:
            try:
                _n, direct_streams = direct_future.result(timeout=self.provider_timeout + 10)
            except Exception:
                direct_streams = []
            if direct_streams:
                print(f"[STREAM DEBUG] title search skipped addon={name!r}: direct lookup has {len(direct_streams)} streams")
                return name, []
        collected = []
        for item_id in found:
            if is_cancelled():
                break
            _n, streams = self.fetch_from_addon(addon, item_id)
            # Matched by exact title (and episode): this title's own streams,
            # as for a card opened from the addon's catalog. The title check
            # would drop "Roktofolok [Hindi]" files named "Roktofolok.720p".
            collected.extend(dict(s, own_page=True) for s in streams or [] if isinstance(s, dict))
        print(f"[STREAM DEBUG] title search done addon={name!r} ids={len(found)} streams={len(collected)}")
        return name, collected

    def _job(self, name, fn, use_slot=True):
        """``fn`` as submitted: held back until its tier starts (tiered search)."""
        return self.tier_gate.wrap(name, fn, use_slot) if self.tier_gate is not None else fn

    # Fire off ID resolution in the background immediately so it is not
    # queued behind dozens of plugin scrapers.
    def resolve_and_submit(self):
        if self.live_channel:
            # A channel has no film/episode IDs to look up (TMDB by
            # its name): asking only made the search end seconds later.
            return []
        from .tmdb_helper import resolve_all_provider_ids
        resolver_ids = [self.imdb_id]
        if self.known_tmdb_id:
            resolver_ids.append(f"tmdb:{self.known_tmdb_id}")
        ids_to_fetch = resolve_all_provider_ids(resolver_ids, self.media_type, self.title)
        print(f"[STREAM DEBUG] ID resolver id={self.imdb_id!r} returned {len(ids_to_fetch or [])} IDs: {ids_to_fetch!r}")
        requested_ids = {str(i) for i in resolver_ids if i}
        return [i for i in (ids_to_fetch or []) if str(i) not in requested_ids]

    # Custom plugins and Stremio addons go into the pool before the
    # Nuvio scrapers: there can be dozens of those, each a Deno
    # process, and a source queued behind them waits a whole wave of
    # the pool even when it answers in a second or two.
    # 1b. Custom drop-in Python scrapers, in search order: plugins
    # that look the title up by IMDb/TMDB ID now, the ones with their
    # own catalog and the title-searching ones after the Stremio
    # addons (Preferences > Provider Priority's default order).
    def _custom_search_tier(self, c_scraper):
        if str(getattr(c_scraper, "lookup", "") or "").lower() == "id":
            return 0
        try:
            c_id = str(getattr(c_scraper, "id", ""))
            if (self.custom_plugins.CAPABILITY_CATALOG in self.custom_plugins.get_scraper_capabilities(c_scraper)
                    and self.custom_plugins.is_capability_enabled(c_id, self.custom_plugins.CAPABILITY_CATALOG)):
                return 1
        except Exception:
            pass
        return 2

    def _submit_custom(self, c_scraper):
        c_name = getattr(c_scraper, "name", "Custom Plugin")
        print(f"[STREAM DEBUG] submitting custom scraper={c_name!r} id={self.imdb_id!r}")
        c_fut = self.executor.submit(self._job(c_name, self.fetch_from_custom_plugin), c_scraper)
        self.future_to_addon[c_fut] = ({"name": c_name, "is_custom_plugin": True}, self.imdb_id)
        self.futures.add(c_fut)
        # Custom plugins often scrape several backends and answer
        # well after the first stream (one takes ~15-20 s), so,
        # like Nuvio plugins, they keep the full collection budget
        # instead of the 15 s grace that follows the first stream.
        self.plugin_futures.add(c_fut)

    def _ask_owner(self, addon):
        """A card resolved to IMDb is asked by its IMDb id; the addon that
        owns the card also has streams under its own id (some addons'
        episodes are only there), so ask it with that id as well."""
        card_id = self.owner_card_id
        if not card_id or not _api.addon_owns_item_id(addon, card_id) or _api.addon_owns_item_id(addon, str(self.imdb_id)):
            return
        own_id = _api.route_owner_own_id(card_id, self.season, self.episode)
        if own_id and own_id != self.imdb_id:
            print(f"[STREAM DEBUG] owner own ID accepted addon={addon.get('name')!r} id={own_id[:60]!r}")
            fut = self.executor.submit(self._job(addon.get("name"), self.fetch_from_addon), addon, own_id)
            self.future_to_addon[fut] = (addon, own_id)
            self.futures.add(fut)

    def _submit_torrent_addons(self):
        if self.torrent_addons_submitted or not self.torrent_stream_addons:
            return
        self.torrent_addons_submitted = True
        print(f"[STREAM DEBUG] submitting {len(self.torrent_stream_addons)} torrent addon(s)")
        for addon in self.torrent_stream_addons:
            if self.abort_event and self.abort_event.is_set():
                return
            m_url = addon.get("manifest_url", "")
            if m_url in self.queried_addon_urls:
                continue
            self._ask_owner(addon)
            if _api.has_stream_resource(addon, media_type=self.actual_media, item_id=self.imdb_id):
                print(f"[STREAM DEBUG] direct ID accepted torrent addon={addon.get('name')!r} id={self.imdb_id!r}")
                fut = self.executor.submit(self._job(addon.get("name"), self.fetch_from_addon), addon, self.imdb_id)
                self.future_to_addon[fut] = (addon, self.imdb_id)
                self.queried_addon_urls.add(m_url)
                self.futures.add(fut)
            elif self.latest_resolved_ids:
                for cur_id in self.latest_resolved_ids:
                    if _api.has_stream_resource(addon, media_type=self.actual_media, item_id=cur_id):
                        print(f"[STREAM DEBUG] resolved ID accepted torrent addon={addon.get('name')!r} id={cur_id!r}")
                        fut = self.executor.submit(self._job(addon.get("name"), self.fetch_from_addon), addon, cur_id)
                        self.future_to_addon[fut] = (addon, cur_id)
                        self.queried_addon_urls.add(m_url)
                        self.futures.add(fut)
                        break

    def _note_failure(self, name, reason):
        """Why ``name`` had no streams (provider_failures); called on its worker."""
        if name and reason:
            self.provider_failures[str(name).strip()] = reason

    def _note_answer(self, provider, count):
        name = str((provider or {}).get("name") or "").strip()
        if not name:
            return
        elapsed = time.time() - self.refresh_started_at
        if self.tier_gate is not None and name.casefold() in self.tier_gate.started:
            # From when its tier started, not from the search's start.
            elapsed = time.monotonic() - self.tier_gate.started[name.casefold()]
        prev = self.provider_answers.get(name)
        if prev:
            count, elapsed = prev[0] + count, min(prev[1], elapsed)
        if count:
            self.provider_failures.pop(name, None)
        reason = self.provider_failures.get(name)
        self.provider_answers[name] = (count, elapsed, reason == provider_failures.TIMEOUT)
        self._slog(f"  {name}: {count} stream(s) in {elapsed:.1f}s" + (f" ({reason})" if reason else ""))

    def _opened_tiers_answered(self):
        for f in self.futures:
            if f is self.resolve_future:
                return False
            provider = self.future_to_addon.get(f, (None, None))[0] or {}
            if self.tier_gate.is_open(provider.get("name")):
                return False
        return True


# Names defined in api_stream_search, and api's patched names, are looked up
# there when called. Imported last: api_stream_search imports this module first.
from . import api_stream_search as _ss  # noqa: E402
from . import api as _api  # noqa: E402
