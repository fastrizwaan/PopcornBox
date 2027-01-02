"""Plugins run by the app that embeds the engine (Android), not by Deno and
Java processes, and a stream search continued with further providers."""

import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src import api, cloudstream, database, engine, main_thread, plugins, tmdb_helper


class HostTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DB_FILE", Path(tmp.name) / "data.json"), ("BASE_DIR", Path(tmp.name))):
            p = patch.object(database, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.forget()
        self.addCleanup(self.forget)
        no_process = patch.object(subprocess, "Popen", side_effect=AssertionError("started a process"))
        no_process.start()
        self.addCleanup(no_process.stop)

    @staticmethod
    def forget():
        database.flush_writes()
        database._json_cache = None
        database._json_cache_valid = False
        cloudstream._PROVIDERS = None
        cloudstream._HANDLES.clear()


class ScriptHostTest(HostTestBase):
    SCRAPER = {"id": "s1", "name": "Scripted", "code": "module.exports = {}", "supported_types": ["movie"],
               "allowed_hosts": ["site.example"]}

    def host(self, function):
        plugins.set_js_host(function)
        self.addCleanup(plugins.set_js_host, None)
        self.addCleanup(plugins.clear_scraper_cooldown)

    def test_scraper_runs_in_the_host(self):
        asked = []

        def run(payload, allowed_hosts, timeout):
            asked.append((json.loads(payload), allowed_hosts, timeout))
            return 0, json.dumps([{"name": "A", "title": "Film 1080p", "url": "https://cdn.example/a.mp4"}]), ""

        self.host(run)
        self.assertTrue(plugins.is_runtime_available())
        streams = plugins.execute_scraper(self.SCRAPER, "10378", "movie", timeout=5)
        self.assertEqual([s["url"] for s in streams], ["https://cdn.example/a.mp4"])
        payload, hosts, timeout = asked[0]
        self.assertEqual((payload["action"], payload["tmdbId"], timeout), ("getStreams", "10378", 5.0))
        self.assertEqual(list(hosts), list(plugins.resolve_scraper_allowed_hosts(self.SCRAPER)))

    def test_host_failures_are_told_apart(self):
        def too_slow(*_args):
            raise TimeoutError

        self.host(too_slow)
        self.assertEqual(plugins.execute_scraper(self.SCRAPER, "1", "movie", timeout=5)._scraper_error,
                         plugins.SCRAPER_ERROR_TIMEOUT)
        plugins.set_js_host(lambda *_args: (1, "", "broken"))
        self.assertEqual(plugins.execute_scraper(self.SCRAPER, "1", "movie", timeout=5)._scraper_error,
                         plugins.SCRAPER_ERROR_CRASH)


class BridgeHostTest(HostTestBase):
    def host(self, function):
        cloudstream.set_bridge_host(function)
        self.addCleanup(cloudstream.set_bridge_host, None)

    def test_requests_go_to_the_host(self):
        asked = []

        def bridge(method, params, timeout):
            asked.append(method)
            if method == "load_plugins":
                return {"providers": [{"name": "Site", "file": "Site.jar"}], "errors": []}
            if method == "search":
                raise RuntimeError("site\nis down")
            return {"pong": True}

        self.host(bridge)
        self.assertEqual(cloudstream.runtime_status(), (True, "ready"))
        self.assertEqual(cloudstream.bridge_call("ping"), {"pong": True})
        self.assertEqual(cloudstream.bridge_call("ping"), {"pong": True})
        self.assertEqual(asked, ["configure", "load_plugins", "ping", "ping"])
        self.assertEqual([p["name"] for p in cloudstream.list_providers()], ["Site"])
        with self.assertRaisesRegex(cloudstream.BridgeError, "^site is down$"):
            cloudstream.bridge_call("search")

    def test_host_that_cannot_start(self):
        def broken(*_args):
            raise OSError("no memory")

        self.host(broken)
        with self.assertRaises(cloudstream.BridgeStopped):
            cloudstream.bridge_call("ping")


class CallTest(HostTestBase):
    def test_calls_are_never_on_the_main_thread(self):
        """There, requests that have to wait for their turn are refused."""
        seen = []
        with patch.object(tmdb_helper, "fetch_default_tmdb_catalog_page",
                          side_effect=lambda *a, **k: (seen.append(threading.current_thread()), ([], 0))[1]):
            params = {"manifest_url": "builtin:x", "catalog_id": "y"}
            self.assertEqual(engine.Engine().call("catalogs.items", params), [])
        self.assertEqual(len(seen), 1)
        self.assertIsNot(seen[0], threading.main_thread())
        with self.assertRaisesRegex(engine.EngineError, "season"):
            engine.Engine().call("streams.start", {"id": "tt0944947", "type": "series"})

    def test_a_title_nobody_knows_has_no_page(self):
        nothing = {"id": "tt1", "title": "Media Item", "description": "Synopsis temporarily unavailable."}
        with patch.object(api, "fetch_movie_details", return_value=nothing):
            self.assertIsNone(engine.Engine().call("details", {"id": "tt1"}))
            self.assertIsNotNone(engine.Engine().call("details", {"id": "tt1", "title": "Media Item"}))


class StreamJobTest(HostTestBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(main_thread.set_dispatcher, None)
        self.engine = engine.Engine()

    def finished(self, job):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            news = self.engine.call("streams.poll", {"job": job, "wait": 5})
            if news["complete"]:
                return news
        self.fail("the search did not end")

    def test_more_providers_add_to_what_was_found(self):
        first = {"name": "One", "title": "Film 720p", "quality": "720p", "url": "https://cdn.example/1.mp4", "is_http": True}
        second = {"name": "Two", "title": "Film 1080p", "quality": "1080p", "url": "https://cdn.example/2.mp4", "is_http": True}
        searches = []

        def search(*_args, callback=None, tiering=None, **_kwargs):
            searches.append(tiering["search"])
            tiering["plan"] = [["One"], ["Two"]]
            tiering["searched_to"] = len(searches)
            return [dict(first if len(searches) == 1 else second)]

        with patch.object(api, "get_torrents_streamed", search):
            job = self.engine.call("streams.start", {"id": "tt1254207", "title": "Film"})["job"]
            news = self.finished(job)
            self.assertTrue(news["more_available"])
            more = self.finished(self.engine.call("streams.more", {"job": job})["job"])
        self.assertEqual(searches, [(0, None), (1, None)])
        self.assertFalse(more["more_available"])
        self.assertEqual([s["url"][-5:] for s in more["streams"]], ["2.mp4", "1.mp4"])

    def test_failure_and_cancel(self):
        with patch.object(api, "get_torrents_streamed", side_effect=ValueError("bad")):
            job = self.engine.call("streams.start", {"id": "tt1254207"})["job"]
            self.assertEqual(self.finished(job)["error"], "ValueError: bad")
        self.assertTrue(self.engine.call("streams.cancel", {"job": job}))
        with self.assertRaises(engine.EngineError):
            self.engine.call("streams.poll", {"job": job})



class StreamAddressTest(HostTestBase):
    def address(self, **stream):
        return engine.Engine().call("streams.address", {"stream": stream})

    def test_what_a_player_needs(self):
        found = self.address(url="https://cdn.example/m.m3u8#pb-variant=1080p%2Fa.m3u8", headers={"Referer": "https://site.example/"},
                             subtitles=[{"url": "https://cdn.example/a.srt", "lang": "en"}, {"lang": "fr"}])
        self.assertEqual((found["kind"], found["url"], found["variant"]), ("direct", "https://cdn.example/m.m3u8", "1080p/a.m3u8"))
        self.assertEqual(found["headers"]["Referer"], "https://site.example/")
        self.assertEqual([s["lang"] for s in found["subtitles"]], ["en"])

    def test_what_is_not_a_file(self):
        self.assertEqual(self.address(url="magnet:?xt=urn:btih:" + "a" * 40)["kind"], "torrent")
        self.assertEqual(self.address(externalUrl="https://site.example/watch")["kind"], "page")
        found = self.address(ytId="abcdefghijk")
        self.assertEqual((found["kind"], found["url"]), ("youtube", "https://www.youtube.com/watch?v=abcdefghijk"))


class ContentFilterTest(HostTestBase):
    """Kids Safe Mode, turned on as an interface does, in every method that shows titles."""

    KIDS = {"id": "tt0000001", "type": "movie", "title": "Family Film", "year": "2010", "certification": "G",
            "us_certification": "G", "certification_country": "US", "genres": ["Family"]}
    ADULT = {"id": "tt0000002", "type": "movie", "title": "Grim Film", "year": "2010", "certification": "R",
             "us_certification": "R", "certification_country": "US", "genres": ["Horror"]}

    def setUp(self):
        super().setUp()
        self.addCleanup(main_thread.set_dispatcher, None)
        self.engine = engine.Engine()
        pages = {it["id"]: it for it in (self.KIDS, self.ADULT)}
        for target, name, answer in (
                (api, "fetch_items", lambda **_k: [dict(self.KIDS), dict(self.ADULT)]),
                (api, "fetch_movie_details", lambda id, *_a, **_k: dict(pages[id]) if id in pages else None),
                (tmdb_helper, "fetch_title_search_page", lambda *_a, **_k: ([dict(self.KIDS)], 1)),
                (tmdb_helper, "fetch_direct_id_items", lambda *_a: [dict(self.ADULT)]),
                (tmdb_helper, "fetch_default_tmdb_catalog_page", lambda *_a, **_k: ([dict(self.KIDS), dict(self.ADULT)], 1)),
                (api, "get_torrents_streamed", lambda *_a, **_k: [])):
            p = patch.object(target, name, side_effect=answer)
            p.start()
            self.addCleanup(p.stop)
        for item in pages.values():
            self.engine.call("library.add", {"list": "favorites", "item": dict(item)})

    def shown(self, method, **params):
        return [it["title"] for it in self.engine.call(method, params)]

    def test_everything_is_shown_without_a_filter(self):
        self.assertEqual(len(self.shown("catalogs.items", manifest_url="x", catalog_id="y")), 2)
        self.assertEqual(len(self.shown("catalogs.items", manifest_url="builtin://popcornbox-catalog", catalog_id="popular")), 2)
        # TMDB and the addons both name the family film: it is listed once.
        self.assertEqual(self.shown("search", query="film", type="movie"), ["Family Film", "Grim Film"])
        self.assertEqual(self.shown("search", query="tt0000002"), ["Grim Film"])
        self.assertEqual(len(self.shown("library.list", list="favorites")), 2)
        self.assertIn("job", self.engine.call("streams.start", {"id": "plugin:page"}))

    def test_kids_safe_mode(self):
        self.engine.call("settings.set", {"key": "kids-safe-mode", "value": True})
        self.assertEqual(self.shown("catalogs.items", manifest_url="x", catalog_id="y"), ["Family Film"])
        self.assertEqual(self.shown("catalogs.items", manifest_url="builtin://popcornbox-catalog", catalog_id="popular"),
                         ["Family Film"])
        self.assertEqual(self.shown("search", query="film", type="movie"), ["Family Film"])
        self.assertEqual(self.shown("search", query="tt0000002"), [])
        self.assertEqual(self.shown("library.list", list="favorites"), ["Family Film"])
        self.assertEqual(self.engine.call("details", {"id": "tt0000001"})["title"], "Family Film")
        self.assertIn("job", self.engine.call("streams.start", {"id": "tt0000001"}))
        # By id alone, under a harmless title, and a plugin's page nothing is known about.
        for method, params in (("details", {"id": "tt0000002"}), ("streams.start", {"id": "tt0000002"}),
                               ("streams.start", {"id": "tt0000002", "title": "Family Film"}),
                               ("streams.start", {"id": "plugin:page"})):
            with self.subTest(method=method, params=params), self.assertRaisesRegex(engine.EngineError, "Hidden"):
                self.engine.call(method, params)

    def test_switches_go_together(self):
        def on():
            return {k for k, v in self.engine.call("settings.get").items()
                    if v is True and k in engine._ONLY_KEYS + engine._HIDE_KEYS}

        def flip(key, value):
            self.engine.call("settings.set", {"key": key, "value": value})

        flip("kids-safe-mode", True)
        self.assertEqual(on(), {"kids-safe-mode", "hide-adult-content"})
        flip("adults-only-18", True)
        self.assertEqual(on(), {"adults-only-18"})
        flip("hide-restricted-content", True)
        self.assertEqual(on(), {"hide-restricted-content", "hide-adult-content"})
        flip("hide-adult-content", False)
        self.assertEqual(on(), set())

    def test_an_unreleased_title_still_has_a_page(self):
        with patch.object(api, "is_hidden_unreleased", return_value=True):
            self.assertEqual(self.shown("catalogs.items", manifest_url="x", catalog_id="y"), [])
            self.assertEqual(self.engine.call("details", {"id": "tt0000001"})["title"], "Family Film")


if __name__ == "__main__":
    unittest.main()
