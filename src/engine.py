# engine.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""PopcornBox without its window: catalogs, search, details, streams, addons,
plugins and the library, for interfaces other than the GTK one.

Every method takes and returns plain JSON data. call("catalogs.items", {...})
runs one by name; engine_server offers the same over HTTP, and an Android app
can embed Python and use call_json() directly. Calls block until they are
done, so an interface makes them off its own thread. A stream search takes
long and finds streams bit by bit: streams.start returns a job, streams.poll
what it has found so far.

Set POPCORNBOX_DATA_DIR and POPCORNBOX_CACHE_DIR before importing this.
"""

import inspect
import json
import logging
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import api
from . import app_log
from . import cloudstream
from . import cloudstream_repos
from . import custom_plugin_repos
from . import custom_plugins
from . import database
from . import hls_inspect
from . import main_thread
from . import media_languages
from . import plugins
from . import settings_store
from . import stream_processing
from . import stream_rank
from . import stream_tiers
from . import stream_types
from . import tmdb_helper

logger = logging.getLogger("PopcornBox.Engine")

API_VERSION = 1

MAX_FINISHED_JOBS = 20
# A job nobody polls for this long belongs to an interface that went away.
JOB_ABANDONED_SECONDS = 120


class EngineError(Exception):
    """A request the engine cannot carry out; its text is for the caller."""


def to_json_data(value):
    """value with only what JSON can hold: callables and internal "_" keys go."""
    if isinstance(value, dict):
        return {str(k): to_json_data(v) for k, v in value.items()
                if not callable(v) and not str(k).startswith("_")}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_json_data(v) for v in value if not callable(v)]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    return str(value)


def addon_manifest_url(raw):
    """An addon's manifest address from what the user typed or a stremio:// link."""
    url = str(raw or "").strip()
    if url.startswith("stremio://"):
        url = "https://" + url[len("stremio://"):]
    if url and "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise EngineError("Not an addon address")
    if not parts.path.endswith("manifest.json"):
        parts = parts._replace(path=parts.path.rstrip("/") + "/manifest.json")
    return urllib.parse.urlunsplit(parts)


def _allowed(items, media_type):
    """items without what the content filters hide, looking up unknown ratings."""
    items = [it for it in items or [] if isinstance(it, dict)]
    if not database.is_adult_content_hidden():
        return items
    items = api.prefilter_kids_safe_items(items, media_type=media_type, drop_unverified=True) or []
    return [it for it in items if not (api.is_adult_item(it) or api.is_content_filtered(it))]


def _listed(items, media_type):
    """items as a catalog or search shows them: allowed, and released unless the user wants all."""
    return [it for it in _allowed(items, media_type) if not api.is_hidden_unreleased(it)]


def _saved_allowed(items):
    """Library items the content filters show, by the window's rules."""
    if not database.is_adult_content_hidden():
        return items
    if database.is_adults_only_mode():
        return api.prefilter_kids_safe_items([dict(it) for it in items if isinstance(it, dict)])
    return [it for it in items
            if isinstance(it, dict) and not (api.is_adult_item(it) or api.is_content_filtered(it))]


_ONLY_KEYS = ("adults-only-r", "adults-only-content", "adults-only-18")
_HIDE_KEYS = ("hide-adult-content", "hide-restricted-content", "kids-safe-mode")


def _filter_switches(key, on):
    """Every content filter switch to set when one is flipped. They go
    together as in the window (settings_sync): hiding R-rated titles and Kids
    Safe Mode hide 18+ too, and an "Only" mode excludes all the others."""
    if key in _ONLY_KEYS:
        return {**(dict.fromkeys(_HIDE_KEYS + _ONLY_KEYS, False) if on else {}), key: on}
    if on:
        return {**dict.fromkeys(_ONLY_KEYS, False), "hide-adult-content": True, key: True}
    return dict.fromkeys(_HIDE_KEYS, False) if key == "hide-adult-content" else {key: False}


class _StreamJob:
    """One stream search running in the background."""

    def __init__(self, request, tiering):
        self.id = uuid.uuid4().hex
        self.request = request
        self.tiering = tiering
        self.streams = []
        self.version = 0
        self.complete = False
        self.error = None
        self.abort = threading.Event()
        self.changed = threading.Condition()
        self.last_polled = time.monotonic()

    def update(self, streams, complete=False, error=None):
        with self.changed:
            if self.complete:
                return
            if streams is not None:
                self.streams = self._ranked(streams)
            self.complete = bool(complete)
            self.error = error
            self.version += 1
            self.changed.notify_all()

    def _ranked(self, streams):
        """Best first, in the order Play picks them."""
        request = self.request
        return sorted((s for s in streams if isinstance(s, dict)), reverse=True,
                      key=lambda s: stream_rank.play_rank_key(
                          s, sel_s=request.get("season"), sel_e=request.get("episode"),
                          ep_t=request.get("episode_title"), title_lang=request.get("title_language") or ""))

    def more_available(self):
        tiering = self.tiering or {}
        return len(tiering.get("plan") or []) > int(tiering.get("searched_to") or 0)


class Engine:
    def __init__(self):
        self._jobs = {}
        self._jobs_lock = threading.Lock()
        # There is no interface thread here: a callback runs where it is posted.
        main_thread.set_dispatcher(lambda callback, *args: callback(*args))
        app_log.set_log_dir(database.CONFIG_DIR)
        media_languages.seed_audio_languages()
        self._methods = {
            "status": self.status,
            "catalogs.list": self.catalogs_list,
            "catalogs.items": self.catalogs_items,
            "search": self.search,
            "details": self.details,
            "subtitles": self.subtitles,
            "streams.start": self.streams_start,
            "streams.more": self.streams_more,
            "streams.poll": self.streams_poll,
            "streams.cancel": self.streams_cancel,
            "streams.address": self.streams_address,
            "sources.add": self.sources_add,
            "addons.list": self.addons_list,
            "addons.add": self.addons_add,
            "addons.remove": self.addons_remove,
            "addons.enable": self.addons_enable,
            "nuvio.list": self.nuvio_list,
            "nuvio.add": self.nuvio_add,
            "nuvio.remove": self.nuvio_remove,
            "nuvio.refresh": self.nuvio_refresh,
            "nuvio.enable": self.nuvio_enable,
            "custom.list": self.custom_list,
            "custom.add": self.custom_add,
            "custom.remove": self.custom_remove,
            "custom.refresh": self.custom_refresh,
            "custom.enable": self.custom_enable,
            "cloudstream.list": self.cloudstream_list,
            "cloudstream.add": self.cloudstream_add,
            "cloudstream.remove": self.cloudstream_remove,
            "cloudstream.install": self.cloudstream_install,
            "cloudstream.uninstall": self.cloudstream_uninstall,
            "library.list": self.library_list,
            "library.add": self.library_add,
            "library.remove": self.library_remove,
            "settings.get": self.settings_get,
            "settings.set": self.settings_set,
        }

    # --- calling -------------------------------------------------------------

    def methods(self):
        return sorted(self._methods)

    def call(self, method, params=None):
        """Run one method; EngineError for a request that makes no sense."""
        function = self._methods.get(str(method))
        if function is None:
            raise EngineError(f"Unknown method: {method}")
        if params is not None and not isinstance(params, dict):
            raise EngineError("params must be an object")
        try:
            inspect.signature(function).bind(**(params or {}))
        except TypeError as e:
            raise EngineError(f"{method}: {e}") from None
        def run():
            return to_json_data(function(**(params or {})))

        # On the main thread the app never waits, as that would freeze its
        # window: requests that would have to are refused there. An app that
        # embeds Python may well call from the thread Python calls the main one.
        if threading.current_thread() is threading.main_thread():
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="EngineCall") as pool:
                return pool.submit(run).result()
        return run()

    def call_json(self, request):
        """call() from and to JSON text: {"method", "params"} gives
        {"ok": true, "result"} or {"ok": false, "error"}. Never raises."""
        try:
            data = json.loads(request)
            if not isinstance(data, dict):
                raise EngineError("The request must be an object")
            return json.dumps({"ok": True, "result": self.call(data.get("method"), data.get("params"))})
        except (EngineError, ValueError) as e:
            return json.dumps({"ok": False, "error": str(e)})
        except Exception as e:
            logger.exception("Engine call failed")
            return json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"})

    def close(self):
        """Stop searches and plugin processes, and write what is still unsaved."""
        with self._jobs_lock:
            jobs, self._jobs = list(self._jobs.values()), {}
        for job in jobs:
            job.abort.set()
        cloudstream.shutdown_bridge()
        database.flush_progress()
        database.flush_writes()

    # --- what is here --------------------------------------------------------

    def status(self):
        ready, message = cloudstream.runtime_status()
        return {
            "api_version": API_VERSION,
            "methods": self.methods(),
            "nuvio": {"available": plugins.is_runtime_available(), "enabled": plugins.is_plugins_enabled()},
            "cloudstream": {"available": ready, "message": message, "enabled": cloudstream.is_enabled()},
        }

    # --- browsing ------------------------------------------------------------

    def catalogs_list(self, type="movie"):
        """Catalogs of every enabled addon and plugin for one media type."""
        found = list(api.get_available_catalogs(type, cache_only=False))
        for source in (plugins, custom_plugins):
            try:
                found += source.get_catalogs(type)
            except Exception as e:
                logger.warning(f"Listing plugin catalogs failed: {e}")
        return found

    def catalogs_items(self, manifest_url, catalog_id, type="movie", page=1, limit=50, genre="", filters=None):
        """One page of a catalog from catalogs.list. filters may hold year, and
        for the built-in catalogs language, country, network and sort_by too."""
        page = max(1, int(page))
        if str(manifest_url).startswith("builtin:"):
            return _listed(self._builtin_items(catalog_id, type, page, genre, filters or {}), type)
        items = api.fetch_items(
            media_type=type, catalog_id=catalog_id, catalog_url=manifest_url, genre=genre or "",
            page=page, limit=max(1, min(int(limit), 200)), timeout=15.0, extra_filters=filters)
        return _listed(items, type)

    @staticmethod
    def _builtin_items(catalog_id, type, page, genre, filters):
        wanted = {k: filters.get(k) or None for k in ("year", "language", "country", "network", "sort_by")}
        wanted["genre"] = genre or None
        # The rating mode changes what TMDB is asked for.
        key = "engine:" + json.dumps([catalog_id, type, page, wanted, database.rating_mode()], sort_keys=True)
        items = database.get_cached_catalog(key, max_age_hours=database.CATALOG_CACHE_HOURS)
        if not items:
            items, _pages = tmdb_helper.fetch_default_tmdb_catalog_page(catalog_id, media_type=type, page=page, **wanted)
            if items:
                database.save_cached_catalog(key, items)
        return items or []

    def search(self, query, type=None, manifest_url=None, catalog_id=None, page=1, limit=50):
        """Titles matching query, or the one an IMDb/TMDB id or link names: of
        one type, or movies and series; from one catalog, or from TMDB and
        every addon that can search."""
        query = str(query or "").strip()
        if not query:
            return []
        types = [type] if type else ["movie", "series"]
        page, limit = max(1, int(page)), max(1, min(int(limit), 200))
        if not manifest_url and tmdb_helper.parse_direct_id_query(query):
            found = tmdb_helper.fetch_direct_id_items(query) or []
            return [it for kind in types for it in _listed([i for i in found if i.get("type") == kind], kind)]

        def from_addons(media_type):
            return api.fetch_items(
                media_type=media_type, query=query, page=page, limit=limit, timeout=10.0, catalog_url=manifest_url,
                target_manifest_url=manifest_url, target_catalog_id=catalog_id)

        def from_tmdb(media_type):
            return tmdb_helper.fetch_title_search_page(query, media_type, page=page, limit=limit)[0]

        sources = [from_addons] if manifest_url else [from_tmdb, from_addons]
        with ThreadPoolExecutor(max_workers=len(types) * len(sources)) as pool:
            asked = [(kind, pool.submit(source, kind)) for kind in types for source in sources]
        found, seen = [], set()
        for kind, answer in asked:
            if answer.exception() is not None:
                logger.warning(f"A search source failed: {answer.exception()}")
                continue
            for item in _listed(answer.result(), kind):
                ids = {str(i) for i in (item.get("id"), item.get("imdb_id")) if i}
                if not ids & seen:
                    found.append(item)
                seen |= ids
        return found

    def details(self, id, type="movie", title=None, year=None):
        """A title's page (with its episodes), or None when nobody knows it."""
        found = api.fetch_movie_details(id, type, title=title, expected_year=year)
        # Without an answer from anywhere the page is a placeholder. A name only
        # the placeholder has must not be searched for.
        if not isinstance(found, dict) or not title and found.get("title") in (None, "", "Media Item"):
            return None
        if not _allowed([dict(found)], type):
            raise EngineError("Hidden by the content filters")
        return found

    def _check_allowed(self, id, type, title, year):
        """Refuse a title the filters hide. Judged by its page: an id, or a
        title alone, says nothing about its rating."""
        if not database.is_adult_content_hidden():
            return
        card = {"id": id, "title": title, "year": year, "type": type}
        found = api.fetch_movie_details(id, type, title=title, expected_year=year)
        known = isinstance(found, dict)
        if not (known or title) or not _allowed([{**card, **(found if known else {})}], type):
            raise EngineError("Hidden by the content filters")

    def subtitles(self, id, type="movie", season=None, episode=None, title=None):
        return api.get_subtitles(id, type, season=season, episode=episode, title=title)

    # --- streams -------------------------------------------------------------

    def streams_start(self, id, type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None,
                      episode_title=None, route_id=None, catalog_plugin_id=None, title_language="", refresh=False):
        """Search streams for a film or an episode; returns {"job": id}.

        route_id is the id of the opened card, when a plugin's catalog listed
        it, and catalog_plugin_id that card's own field of the same name.
        title_language is the title's original language ("en") when an IMDb or
        TMDB page names it: streams that name no language count as that one."""
        if type in ("series", "anime") and (season is None or episode is None):
            raise EngineError("A series needs season and episode")
        self._check_allowed(id, type, title, year)
        request = {
            "id": id, "type": type, "season": season, "episode": episode, "title": title, "year": year,
            "tmdb_id": tmdb_id, "episode_title": episode_title, "refresh": bool(refresh),
            "route_id": route_id or (id if api.card_route_id(id) else None),
            "catalog_plugin_id": catalog_plugin_id, "title_language": str(title_language or ""),
        }
        size = stream_tiers.tier_size()
        tiering = None
        if size > 0:
            tiering = {
                "plan": None, "search": (0, None), "auto": True, "goal": "preferred", "include_unplanned": False,
                "searched_to": 0, "pinned": self._opened_provider(request), "size": size,
                "title_language": request["title_language"],
                "title_key": str(id),
            }
        return self._run_job(_StreamJob(request, tiering))

    def _opened_provider(self, request):
        """The plugin whose card was opened: it belongs in the first round."""
        if not (request["route_id"] or request["catalog_plugin_id"]):
            return []
        _scraper, name = api.catalog_stream_plugin(request["type"], request["route_id"], request["catalog_plugin_id"])
        return [str(name)] if name else []

    def streams_more(self, job):
        """Ask the providers an earlier job stopped short of, in a new job."""
        before = self._job(job)
        if not before.complete:
            raise EngineError("The search is still running")
        if not before.more_available():
            raise EngineError("Every provider was asked")
        tiering = dict(before.tiering, search=(int(before.tiering["searched_to"]), None), auto=True, goal="new")
        return self._run_job(_StreamJob(dict(before.request, refresh=False), tiering), before.streams)

    def _run_job(self, job, earlier=()):
        self._forget_old_jobs()
        with self._jobs_lock:
            self._jobs[job.id] = job
        request = job.request

        def merged(streams):
            return list(streams or []) + [
                old for old in earlier if not any(api.streams_match(old, s) for s in streams or [])]

        def on_batch(streams, is_cached=False, is_complete=False):
            job.update(merged(streams))

        def run():
            try:
                streams = api.get_torrents_streamed(
                    request["id"], request["type"], request["season"], request["episode"], callback=on_batch,
                    title=request["title"], abort_event=job.abort, ep_title=request["episode_title"],
                    force_refresh=request["refresh"], known_tmdb_id=request["tmdb_id"],
                    expected_year=request["year"], catalog_title=request["title"],
                    custom_plugin_route_id=request["route_id"], catalog_plugin_id=request["catalog_plugin_id"],
                    tiering=job.tiering)
                job.update(merged(streams) if streams else None, complete=True)
            except Exception as e:
                logger.exception("Stream search failed")
                job.update(None, complete=True, error=f"{type(e).__name__}: {e}")

        threading.Thread(target=run, daemon=True, name="EngineStreams").start()
        return {"job": job.id}

    def _job(self, job_id):
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise EngineError("Unknown job")
        return job

    def _forget_old_jobs(self):
        now = time.monotonic()
        with self._jobs_lock:
            for job in self._jobs.values():
                if not job.complete and now - job.last_polled > JOB_ABANDONED_SECONDS:
                    job.abort.set()
            finished = sorted((j for j in self._jobs.values() if j.complete or j.abort.is_set()),
                              key=lambda j: j.last_polled)
            for job in finished[:-MAX_FINISHED_JOBS]:
                del self._jobs[job.id]

    def streams_poll(self, job, version=0, wait=0):
        """What a job found, best stream first. With the version of the last
        answer, waits up to wait (25 at most) seconds for news, and leaves
        "streams" out (None) when there is none."""
        found = self._job(job)
        found.last_polled = time.monotonic()
        with found.changed:
            found.changed.wait_for(lambda: found.version > int(version) or found.complete or found.abort.is_set(),
                                   timeout=max(0.0, min(float(wait), 25.0)))
            return {
                "version": found.version, "complete": found.complete, "error": found.error,
                "streams": found.streams if found.version > int(version) else None,
                "more_available": found.complete and found.more_available(),
            }

    def streams_cancel(self, job):
        found = self._job(job)
        found.abort.set()
        with found.changed:
            found.changed.notify_all()
        with self._jobs_lock:
            self._jobs.pop(found.id, None)
        return True

    def streams_address(self, stream):
        """What a player needs to open a stream: its url and headers, the one
        variant of an HLS master it is ("" for all of them) and its subtitles.
        "kind" is "direct", "youtube", or "torrent" or "page", which cannot be
        opened as a file."""
        if not isinstance(stream, dict):
            raise EngineError("stream must be an object")
        url, variant = hls_inspect.split_variant_pin(stream.get("url") or "")
        if stream_types.is_torrent_stream(stream):
            kind = "torrent"
        elif stream_types.is_youtube_stream(stream):
            kind = "youtube"
            video = stream.get("ytId") or stream.get("youtube_id")
            url = url or (f"https://www.youtube.com/watch?v={video}" if video else stream.get("externalUrl") or "")
        else:
            kind = "direct" if url.startswith(("http://", "https://")) else "page"
        return {
            "kind": kind, "url": url, "variant": variant or "",
            "headers": stream_processing.extract_stream_headers(stream, url=url) if kind == "direct" else {},
            "subtitles": [s for s in stream.get("subtitles") or [] if isinstance(s, dict) and s.get("url")],
        }

    # --- anything that can be added ------------------------------------------

    def sources_add(self, url):
        """Add what an address or a short code leads to: a Stremio addon, a
        Nuvio, CloudStream or custom plugin repository, or a custom plugin."""
        raw = str(url or "").strip()
        if not raw:
            raise EngineError("Type an address or a short code")
        if raw.lower().startswith("cloudstreamrepo://") or "://cs.repo/?" in raw:
            kind, address = "cloudstream", raw
        elif raw.lower().startswith("stremio://"):
            kind, address = "addon", raw
        else:
            kind, address = self._recognize(cloudstream_repos.open_short_code(raw))
        if kind == "cloudstream":
            added = self.cloudstream_add(address)
            message = f"{added.get('name')}: {len(added.get('plugins') or [])} plugins to choose from"
        elif kind == "addon":
            message = f"Added {self.addons_add(address).get('name') or 'the addon'}"
        elif kind == "nuvio":
            message = self.nuvio_add(address)
        else:
            message = self.custom_add(address)
        return {"kind": kind, "message": message}

    @staticmethod
    def _recognize(address):
        """(kind, address) by what the address answers with."""
        if "://" not in address:
            address = "https://" + address
        parts = urllib.parse.urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise EngineError("Use an http:// or https:// address, or a short code")
        if parts.path.lower().endswith((".py", ".zip")):
            return "custom", address
        found = [plugins.normalize_manifest_url(address), custom_plugin_repos.normalize_url(address),
                 *cloudstream_repos.repository_candidates(address)]
        problem = None
        for candidate in dict.fromkeys(found):
            try:
                data = json.loads(custom_plugin_repos._fetch(candidate, 4 * 1024 * 1024, 10.0).decode("utf-8-sig"))
            except (custom_plugin_repos.RepositoryError, ValueError) as e:
                problem = problem or e
                continue
            if isinstance(data, list):
                if any(isinstance(p, dict) and p.get("internalName") for p in data):
                    return "cloudstream", address
            elif isinstance(data, dict):
                if data.get("type") == custom_plugin_repos.MANIFEST_TYPE:
                    return "custom", candidate
                if isinstance(data.get("pluginLists"), list):
                    return "cloudstream", address
                if isinstance(data.get("scrapers"), list):
                    return "nuvio", candidate
                if data.get("id") and ("resources" in data or "catalogs" in data):
                    return "addon", candidate
        raise EngineError("No addon or plugin repository was found there" + (f" ({problem})" if problem else ""))

    # --- Stremio addons ------------------------------------------------------

    def addons_list(self):
        return database.get_addons()

    def addons_add(self, url):
        url = addon_manifest_url(cloudstream_repos.open_short_code(url))
        manifest = api._get_cached_request(url, max_age_hours=0, timeout=8.0)
        if not isinstance(manifest, dict) or not (manifest.get("id") or manifest.get("name")):
            raise EngineError("The addon did not answer with a manifest")
        manifest = dict(manifest, manifest_url=url, enabled=True)
        manifest.setdefault("id", f"custom.{urllib.parse.urlsplit(url).netloc}")
        database.add_addon(manifest)
        api.set_addon_online_status(url, True)
        api.reset_addon_session_status(url)
        return manifest

    def addons_remove(self, manifest_url):
        database.remove_addon(manifest_url=manifest_url)
        return True

    def addons_enable(self, manifest_url, enabled=True):
        addon = next((a for a in database.get_addons() if a.get("manifest_url") == manifest_url), None)
        if addon is None:
            raise EngineError("Unknown addon")
        database.set_addon_enabled(addon.get("id"), bool(enabled), manifest_url=manifest_url)
        api.invalidate_catalogs_cache()
        return True

    # --- Nuvio plugins -------------------------------------------------------

    def nuvio_list(self):
        """Repositories and their providers (without the providers' code)."""
        return {
            "repositories": plugins.get_installed_repositories(),
            "providers": [{k: v for k, v in s.items() if k != "code"} for s in plugins.get_all_scrapers()],
        }

    def nuvio_add(self, url):
        done, message, _repository = plugins.install_repository(cloudstream_repos.open_short_code(url))
        if not done:
            raise EngineError(message)
        return message

    def nuvio_remove(self, manifest_url):
        plugins.remove_repository(manifest_url)
        return True

    def nuvio_refresh(self, manifest_url):
        done, message, *_rest = plugins.refresh_repository(manifest_url)
        if not done:
            raise EngineError(message)
        return message

    def nuvio_enable(self, enabled=True, provider_id=None):
        """Turn one provider, or (without provider_id) all Nuvio plugins, on or off."""
        if provider_id is None:
            plugins.set_plugins_enabled(bool(enabled))
        else:
            plugins.toggle_scraper(provider_id, bool(enabled))
        return True

    # --- custom plugins ------------------------------------------------------

    def custom_list(self):
        """Repositories and the plugins that are installed."""
        return {"repositories": custom_plugin_repos.get_repositories(), "plugins": custom_plugins.get_all_custom_scrapers()}

    @staticmethod
    def _done(answer):
        done, message = answer
        if not done:
            raise EngineError(message)
        return message

    def custom_add(self, url):
        """A repository's address, or that of a .py plugin or a .zip of them."""
        url = cloudstream_repos.open_short_code(url)
        if urllib.parse.urlsplit(url).path.lower().endswith((".py", ".zip")):
            return self._done(custom_plugins.import_plugin_url(url))
        return self._done(custom_plugin_repos.install_repository(url))

    def custom_remove(self, url=None, filename=None):
        """Remove a repository, or one plugin that came without one."""
        return self._done(custom_plugins.delete_plugin_file(filename) if filename else custom_plugin_repos.remove_repository(url))

    def custom_refresh(self, url):
        return self._done(custom_plugin_repos.update_repository(url))

    def custom_enable(self, plugin_id, enabled=True):
        custom_plugins.toggle_scraper(plugin_id, bool(enabled))
        return True

    # --- CloudStream plugins -------------------------------------------------

    def cloudstream_list(self):
        return {
            "repositories": cloudstream.get_repositories(),
            "plugins": cloudstream.repository_plugins(),
            "installed": cloudstream.get_installed(),
            "providers": cloudstream.list_providers(),
            "errors": cloudstream.load_errors(),
        }

    def cloudstream_add(self, url):
        return cloudstream.add_repository(url)

    def cloudstream_remove(self, url):
        cloudstream.remove_repository(url)
        return True

    def cloudstream_install(self, names):
        """Install plugins of the added repositories by their "internal_name" or key."""
        wanted = {str(n) for n in names}
        chosen = [p for p in cloudstream.repository_plugins()
                  if wanted & {str(p.get(k)) for k in ("key", "internal_name", "internalName", "name")}]
        if not chosen:
            raise EngineError("No such plugin in the added repositories")
        done, failed = cloudstream.install_plugins(chosen)
        return {"installed": done, "failed": failed}

    def cloudstream_uninstall(self, keys):
        cloudstream.uninstall_plugins(list(keys))
        return True

    # --- library -------------------------------------------------------------

    _LISTS = {
        "favorites": (database.get_favorites, database.add_favorite, database.remove_favorite),
        "watched": (database.get_watched, database.add_watched, database.remove_watched),
        "history": (database.get_history, database.add_history, database.remove_history),
        "continue_watching": (database.get_continue_watching, database.save_continue_watching,
                              lambda item_id: database.remove_continue_watching(item_id, user_action=True)),
    }

    def _list(self, name):
        if name not in self._LISTS:
            raise EngineError(f"Unknown list: {name}")
        return self._LISTS[name]

    def library_list(self, list):
        return _saved_allowed(self._list(list)[0]())

    def library_add(self, list, item):
        """Add or update an item; for continue_watching it carries the position."""
        if not isinstance(item, dict) or not (item.get("id") or item.get("imdb_id")):
            raise EngineError("The item needs an id")
        self._list(list)[1](item)
        return True

    def library_remove(self, list, id):
        self._list(list)[2](id)
        return True

    # --- settings ------------------------------------------------------------

    def settings_get(self):
        """The player and content settings. Accounts and keys are not in here."""
        return {key: settings_store.settings.get_value(key) for key in settings_store.SCHEMA}

    def settings_set(self, key, value):
        if key not in settings_store.SCHEMA:
            raise EngineError(f"Unknown setting: {key}")
        store = settings_store.settings
        if key not in _ONLY_KEYS + _HIDE_KEYS:
            return store.set_value(key, value)
        before = store.get_value(key)
        store.set_value(key, value)
        for switch, on in _filter_switches(key, store.get_value(key)).items():
            store.set_value(switch, on)
        if store.get_value(key) != before:
            # Saved lists and streams were filtered by the old rules.
            database.clear_all_cached_catalogs()
            database.clear_all_cached_streams()
            api.invalidate_catalogs_cache()
        return True
