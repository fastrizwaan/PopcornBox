"""Catalog > details > streams for every kind of source, through the functions
the app's pages use: Stremio addons (from a local server), custom plugins (in
their real runner), Nuvio scrapers (in Deno) and CloudStream providers (with
a bridge that answers from fixed data). Only the network beyond this computer
is missing. tools/addon_check.py does the same with live addons; what it finds
broken gets a case here."""

import concurrent.futures
import json
import os
import shutil
import sys
import tempfile
import random
import string
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["POPCORN_TEST"] = "1"
sys.modules.setdefault("mpv", MagicMock())
sys.modules.setdefault("libtorrent", MagicMock())

from src import stream_release_names
from src import api, api_requests, cloudstream, custom_plugins, database, plugins, tmdb_helper  # noqa: E402

_urlopen = urllib.request.urlopen
_DENO = shutil.which("deno") or next(
    (str(p) for p in (Path("build-dir/files/bin/deno").resolve(),) if os.access(p, os.X_OK)), None)


def _in_worker(fn, *args, **kwargs):
    """The app asks from worker threads; its request layer never waits for a
    busy host on the main one."""
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        return pool.submit(fn, *args, **kwargs).result()


_provider_slot = api._acquire_provider_slot


def _unpaced_slot(host, min_interval=0.4, **kwargs):
    """Requests to one host are spaced out; this one is on this computer."""
    return _provider_slot(host, min_interval=0.0, **kwargs)


def _local_only(req, *args, **kwargs):
    url = req if isinstance(req, str) else req.full_url
    if urllib.parse.urlsplit(url).hostname != "127.0.0.1":
        raise urllib.error.URLError("no network in this test")
    return _urlopen(req, *args, **kwargs)


class _Addon(BaseHTTPRequestHandler):
    """Serves server.pages: {path without .json: reply}."""

    def do_GET(self):
        self.server.asked.append(self.path)
        reply = self.server.pages.get(urllib.parse.unquote(self.path).removesuffix(".json"))
        body = json.dumps(reply or {}).encode()
        self.send_response(200 if reply is not None else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ContractTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="popcornbox-contract-"))
        (self.tmp / "api").mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for target, name, value in (
                (database, "DB_FILE", self.tmp / "data.json"), (database, "BASE_DIR", self.tmp),
                (database, "CONFIG_DIR", self.tmp), (api, "CACHE_DIR", str(self.tmp / "api")),
                (urllib.request, "urlopen", _local_only), (api, "_acquire_provider_slot", _unpaced_slot),
                (api, "_is_dns_poisoned", lambda *a, **k: False),
                # No title lookups on TMDB; a test that needs one names its answer.
                (tmdb_helper, "resolve_to_tmdb_id", lambda *a, **k: None),
                (tmdb_helper, "resolve_tmdb_id_for_kind", lambda *a, **k: None),
                (tmdb_helper, "_tmdb_id_to_imdb", lambda *a, **k: None)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self._forget()
        self.addCleanup(self._forget)
        database._read_db()
        for addon in list(database.get_addons()):
            database.remove_addon(addon_id=addon.get("id"), manifest_url=addon.get("manifest_url"))

    @staticmethod
    def _forget():
        database._json_cache = None
        database._json_cache_valid = False
        api.clear_stream_url_cache()
        api.clear_provider_cooldown()
        api.reset_addon_session_status()
        api_requests._MEM_CACHE.clear()
        api_requests._OFFLINE_HOSTS.clear()

    def streams(self, card, season=None, episode=None, item_id=None, live=False, addon=None, plugin_id=None):
        """What the card's page lists."""
        route = api.card_route_id(card["id"])
        return _in_worker(
            api.get_torrents_streamed,
            item_id or card["id"], card["type"], season, episode, callback=lambda *a, **k: None, title=card["title"],
            expected_year=card.get("year"), catalog_title=card["title"], custom_plugin_route_id=route,
            catalog_plugin_id=plugin_id, catalog_only=bool(addon or plugin_id), live_channel=live, catalog_addon=addon)


class StremioAddonTest(ContractTestBase):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Addon)
        self.server.pages, self.server.asked = {}, []
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def install(self, media_type, items, streams, meta=None, **manifest):
        """An addon with one catalog of items, and streams by id."""
        self.url = f"http://127.0.0.1:{self.server.server_port}/manifest.json"
        catalog = {"type": media_type, "id": "main", "name": "Main", **manifest.pop("catalog", {})}
        manifest = {"id": "org.example.one", "name": "Example One", "version": "1.0.0", "types": [media_type],
                    "resources": ["catalog", "meta", "stream"], "catalogs": [catalog], **manifest}
        self.server.pages["/manifest"] = manifest
        self.server.pages[f"/catalog/{media_type}/main"] = {"metas": [
            {"type": media_type, "poster": "https://img.example/p.jpg", **i} for i in items]}
        for item in items:
            self.server.pages[f"/meta/{media_type}/{item['id']}"] = {"meta": {"type": media_type, **item, **(meta or {})}}
        for item_id, found in streams.items():
            self.server.pages[f"/stream/{media_type}/{item_id}"] = {"streams": found}
        # Installed the way the Addons page does it.
        fetched = api._get_cached_request(self.url, max_age_hours=0, timeout=8.0)
        database.add_addon(dict(fetched, manifest_url=self.url))

    def card(self, media_type, **kwargs):
        cards = _in_worker(api.fetch_items, media_type, catalog_id="main", catalog_url=self.url, **kwargs)
        self.assertTrue(cards, f"no cards; asked {self.server.asked}")
        return cards[0]

    def assertUrls(self, streams, *urls):
        self.assertEqual([s.get("url") for s in streams], list(urls), f"asked {self.server.asked}")

    def test_film_by_imdb_id_with_a_label_that_does_not_name_it(self):
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": "Example One", "title": "Server A\n1080p · MP4", "url": "https://cdn.example/f/27.m3u8"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("movie")), "https://cdn.example/f/27.m3u8")

    def test_dub_by_imdb_id_from_an_addon_named_after_its_language(self):
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": "Spanish Films\n1080p", "title": "The Quiet Harbour 1080p\nLatino / Castellano",
                                     "infoHash": "ab" * 20}]}, idPrefixes=["tt"], name="Spanish Films")
        with patch.object(tmdb_helper, "original_language_for", return_value="en"):
            streams = self.streams(self.card("movie"))
        self.assertEqual([s["hash"] for s in streams], ["ab" * 20])

    def test_film_by_imdb_id_that_names_another_film(self):
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": "Example One", "url": "https://cdn.example/Loud.Mountain.2004.1080p.WEB-DL.mkv",
                                     "behaviorHints": {"videoSize": 2_000_000_000}}]}, idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("movie")))

    def test_film_by_imdb_id_whose_label_states_another_year(self):
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": "Example One", "title": "Loud Mountain (2004)", "url": "https://cdn.example/m.m3u8"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("movie")))

    def test_account_notice_is_no_stream(self):
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": "Example One", "title": "Invalid API key!", "url": "https://cdn.example/n.m3u8"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("movie")))

    def test_episode_by_imdb_id_with_a_label_that_does_not_name_it(self):
        self.install("series", [{"id": "tt7000002", "name": "Harbour Lights", "releaseInfo": "2020"}],
                     {"tt7000002:1:2": [{"name": "Example One", "title": "Episode 2\nFonte Alfa · Full HD", "url": "https://cdn.example/q/x"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("series"), 1, 2), "https://cdn.example/q/x")

    def test_own_ids_declared_for_the_stream_resource_only(self):
        self.install("movie", [{"id": "exa:one", "name": "Φτηνά Φώτα"}],
                     {"exa:one": [{"name": "Example One", "url": "https://cdn.example/vod/M01_fthna-fota/index.m3u8"}]},
                     resources=["catalog", {"name": "meta", "types": ["movie"], "idPrefixes": ["exa:"]},
                                {"name": "stream", "types": ["movie"], "idPrefixes": ["tt7000003", "exa:"]}])
        self.assertUrls(self.streams(self.card("movie")), "https://cdn.example/vod/M01_fthna-fota/index.m3u8")
        addon = database.get_addons()[0]
        self.assertTrue(api.addon_owns_item_id(addon, "exa:one"))
        self.assertFalse(api.addon_owns_item_id(addon, "tt7000003"))  # one film's shared id

    def test_episodes_with_own_ids(self):
        videos = [{"id": f"exa:s:{n}", "season": 1, "episode": n, "title": f"Part {n}"} for n in (1, 2)]
        self.install("series", [{"id": "exa:s", "name": "Harbour Lights"}],
                     {"exa:s:2": [{"name": "Example One", "description": "Audio", "url": "https://cdn.example/d/video.m3u8"}]},
                     meta={"videos": videos}, idPrefixes=["exa:"])
        card = self.card("series")
        details = _in_worker(api.fetch_movie_details, card["id"], "series", title=card["title"])
        self.assertEqual([v["id"] for v in details["videos"]], ["exa:s:1", "exa:s:2"])
        self.assertUrls(self.streams(card, 1, 2, item_id="exa:s:2", addon="Example One"), "https://cdn.example/d/video.m3u8")

    def test_details_of_an_own_id_without_a_colon(self):
        videos = [{"id": f"exa_show:{n}", "season": 4, "episode": n, "title": f"Part {n}"} for n in (1, 2)]
        self.install("series", [{"id": "exa_show", "name": "Harbour Lights"}],
                     {"exa_show:1": [{"name": "Example One", "url": "https://cdn.example/4x1.m3u8"}]},
                     meta={"videos": videos, "description": "A town by the sea."},
                     resources=["catalog", {"name": "meta", "types": ["series"], "idPrefixes": ["exa_"]},
                                {"name": "stream", "types": ["series"], "idPrefixes": ["exa_"]}])
        card = self.card("series")
        for prefer_tmdb in (True, False):
            details = _in_worker(api.fetch_movie_details, card["id"], "series", title=card["title"], prefer_tmdb=prefer_tmdb,
                                 use_cache=False)
            self.assertEqual((details["title"], details["description"]), ("Harbour Lights", "A town by the sea."))
            self.assertEqual([(v["id"], v["season"]) for v in details["videos"]], [("exa_show:1", 4), ("exa_show:2", 4)])
        self.assertUrls(self.streams(card, 4, 1, item_id="exa_show:1", addon="Example One"), "https://cdn.example/4x1.m3u8")

    def test_film_by_imdb_id_labelled_with_quality_only(self):
        # Without a file name the label must not be taken for one.
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": None, "title": "720P \u2022 Original \u2022 1.40 GB", "url": "https://cdn.example/fa3545fdfcf6cb29f3af88bd37ab00ac.mp4"},
                                    {"name": "Example One", "title": "O Porto (2019)", "url": "https://cdn.example/dff64dc779c25cc39251d135a5d6dd0a.mp4"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("movie")), "https://cdn.example/fa3545fdfcf6cb29f3af88bd37ab00ac.mp4", "https://cdn.example/dff64dc779c25cc39251d135a5d6dd0a.mp4")

    def test_series_of_a_type_named_by_the_addon(self):
        self.install("Space Shows", [{"id": "tt7000002", "name": "Harbour Lights"}],
                     {"tt7000002:1:2": [{"name": "Example One", "title": "Episode 2", "url": "https://cdn.example/1x2.m3u8"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("Space Shows"), 1, 2), "https://cdn.example/1x2.m3u8")

    def test_anime_from_an_addon_for_series(self):
        self.install("series", [{"id": "tt7000002", "name": "Harbour Lights"}],
                     {"tt7000002:1:2": [{"name": "Example One", "title": "Episode 2", "url": "https://cdn.example/1x2.m3u8"}]},
                     idPrefixes=["tt"])
        self.assertUrls(self.streams(dict(self.card("series"), type="anime"), 1, 2), "https://cdn.example/1x2.m3u8")

    def test_resource_types_and_prefixes_beyond_the_general_ones(self):
        self.install("late", [{"id": "xy_one", "name": "The Quiet Harbour"}],
                     {"xy_one": [{"name": "Example One", "url": "https://cdn.example/one.m3u8"}]},
                     idPrefixes=["tt"], resources=["catalog", {"name": "stream", "types": ["movie"], "idPrefixes": ["tt", "xy"]}])
        self.server.pages["/stream/movie/xy_one"] = self.server.pages.pop("/stream/late/xy_one")
        self.assertUrls(self.streams(dict(self.card("late"), type="movie")), "https://cdn.example/one.m3u8")

    def test_two_letter_prefix(self):
        addon = {"manifest_url": "https://addon.example/manifest.json", "idPrefixes": ["xy"]}
        self.assertTrue(api.addon_owns_item_id(addon, "xy:55:the-quiet-harbour"))
        self.assertFalse(api.addon_owns_item_id(addon, "xylophone"))
        self.assertFalse(api.addon_owns_item_id(dict(addon, idPrefixes=["tt"]), "tt7000001"))

    def test_episode_file_name_without_the_show(self):
        self.install("series", [{"id": "tt7000002", "name": "Harbour Lights"}],
                     {"tt7000002:1:2": [{"name": "Example One", "description": "Harbour Lights", "infoHash": "cd" * 20,
                                         "behaviorHints": {"filename": "S01E02 - Low Tide.mp4"}}]}, idPrefixes=["tt"])
        self.assertEqual([s["hash"] for s in self.streams(self.card("series"), 1, 2)], ["cd" * 20])

    def test_card_without_a_colon_whose_page_found_the_imdb_id(self):
        for kind, stream in (("direct", {"url": "https://cdn.example/one.m3u8"}), ("torrent", {"infoHash": "ef" * 20})):
            with self.subTest(kind):
                database.get_addons() and database.remove_addon(manifest_url=self.url)
                self.install("movie", [{"id": f"exa-{kind}-55", "name": "The Quiet Harbour"}],
                             {f"exa-{kind}-55": [{"name": "Example One", "title": "The Quiet Harbour 1080p", **stream}]},
                             idPrefixes=["exa"], name="Example One" if kind == "direct" else "Example Torrents")
                self.assertEqual(len(self.streams(self.card("movie"), item_id="tt7000001")), 1, f"asked {self.server.asked}")

    def test_details_of_a_film_with_an_own_id_without_a_colon(self):
        self.install("movie", [{"id": "exa_film", "name": "The Quiet Harbour"}], {}, meta={"description": "A town by the sea."},
                     idPrefixes=["exa_"])
        details = _in_worker(api.fetch_movie_details, "exa_film", "movie", title="The Quiet Harbour", prefer_tmdb=True, use_cache=False)
        self.assertEqual((details["title"], details["description"]), ("The Quiet Harbour", "A town by the sea."))

    def test_stream_with_null_fields_keeps_the_others(self):
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": [{"name": "Example One", "title": None, "description": None, "behaviorHints": None, "sources": None,
                                     "subtitles": None, "infoHash": "ab" * 20},
                                    {"name": "Example One", "url": "https://cdn.example/f/27.m3u8"}]}, idPrefixes=["tt"])
        self.assertEqual(len(self.streams(self.card("movie"))), 2)

    def test_link_to_the_settings_page_is_no_stream(self):
        notice = [{"name": "Example One\nUPDATE!", "title": "Open Configure to update", "url": "https://addon.example/configure"}]
        self.install("movie", [{"id": "tt7000001", "name": "The Quiet Harbour", "releaseInfo": "2019"}],
                     {"tt7000001": notice}, idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("movie")))
        database.remove_addon(manifest_url=self.url)
        self.install("series", [{"id": "tt7000002", "name": "Harbour Lights"}], {"tt7000002:1:2": notice}, idPrefixes=["tt"])
        self.assertUrls(self.streams(self.card("series"), 1, 2))

    def test_token_in_a_link_is_no_file_name(self):
        rng = random.Random(7)
        letters = string.ascii_letters + string.digits + "-_"
        tokens = ["".join(rng.choices(letters, k=n)) + ".mp4" for n in (64, 128, 300) for _ in range(200)]
        self.assertGreater(sum(map(stream_release_names.is_opaque_identifier, tokens)), 0.98 * len(tokens))
        for name in ("The-Quiet-Harbour-Returns-Again-2019-1080p-WEB-DL-x264-AAC5-1-ESub.mkv",
                     "TheQuietHarbourReturnsAgainToTheSea2019HindiDubbed.mp4"):
            self.assertFalse(stream_release_names.is_opaque_identifier(name), name)

    def test_an_addon_that_mentions_anime_still_has_films(self):
        self.install("movie", [{"id": "exa:one", "name": "The Quiet Harbour"}],
                     {"exa:one": [{"name": "Example One", "url": "https://cdn.example/a.m3u8"}]},
                     idPrefixes=["exa:"], description="Films, series and anime")
        self.assertUrls(self.streams(self.card("movie")), "https://cdn.example/a.m3u8")

    def test_channel_of_an_addon_without_id_prefixes(self):
        self.install("tv", [{"id": "city-one-sd", "name": "City One"}],
                     {"city-one-sd": [{"title": "На живо", "url": "https://live.example/play/first/index.m3u8"}]})
        self.assertUrls(self.streams(self.card("tv"), live=True), "https://live.example/play/first/index.m3u8")

    def test_radio_station(self):
        self.install("radio", [{"id": "exa:fm", "name": "Harbour FM"}],
                     {"exa:fm": [{"title": "128 kbps", "url": "https://live.example/fm.mp3"}]}, idPrefixes=["exa:"])
        self.assertUrls(self.streams(self.card("radio"), live=True), "https://live.example/fm.mp3")

    def test_event_named_like_a_film(self):
        self.install("sports", [{"id": "exa:e1", "name": "North vs South"}],
                     {"exa:e1": [{"title": "Low quality", "url": "https://live.example/e1.m3u8"}]}, idPrefixes=["exa"])
        with patch.object(tmdb_helper, "resolve_to_tmdb_id", return_value="815"), \
                patch.object(tmdb_helper, "_tmdb_id_to_imdb", return_value="tt7000009"):
            streams = self.streams(self.card("sports"), addon="Example One")
        self.assertUrls(streams, "https://live.example/e1.m3u8")

    def test_type_and_genre_with_spaces(self):
        extra = [{"name": "genre", "isRequired": True, "options": ["Slow Food"]}]
        self.install("Boat Stories", [{"id": "exa:f", "name": "Bread"}],
                     {"exa:f": [{"title": "HD", "url": "https://cdn.example/bread.m3u8"}]},
                     idPrefixes=["exa:"], catalog={"extra": extra})
        self.server.pages["/catalog/Boat Stories/main/genre=Slow Food"] = self.server.pages.pop("/catalog/Boat Stories/main")
        card = self.card("Boat Stories", genre="Slow Food")
        self.assertUrls(self.streams(card), "https://cdn.example/bread.m3u8")

    def test_info_card_beside_streams_does_not_pause_the_addon(self):
        self.install("movie", [{"id": "exa:one", "name": "The Quiet Harbour"}],
                     {"exa:one": [{"title": "1080p", "url": "https://cdn.example/a.m3u8"},
                                  {"title": "Hitting an hourly limit? Open the settings", "externalUrl": "https://example.org/set"}]},
                     idPrefixes=["exa:"])
        self.assertUrls(self.streams(self.card("movie")), "https://cdn.example/a.m3u8")
        self.assertFalse(api.is_provider_in_cooldown(self.url))

    def test_request_headers_are_kept(self):
        headers = {"Referer": "https://player.example/", "User-Agent": "Example/1.0"}
        self.install("tv", [{"id": "exa:c", "name": "City One"}],
                     {"exa:c": [{"title": "HD", "url": "https://live.example/c.m3u8",
                                 "behaviorHints": {"notWebReady": True, "proxyHeaders": {"request": headers}}}]},
                     idPrefixes=["exa:"])
        stream = self.streams(self.card("tv"), live=True)[0]
        from src.stream_processing import extract_stream_headers
        self.assertEqual({k: v for k, v in extract_stream_headers(stream).items() if k in headers}, headers)


class CustomPluginTest(ContractTestBase):
    PLUGIN = '''
class Scraper:
    id = "custom.exampletwo"
    name = "Example Two"
    media_types = ["movie"]
    catalog_sections = [{"id": "new", "name": "New", "type": "movie"}]

    def get_catalog_items(self, catalog_id, genre=None, page=1, query=None, **kwargs):
        return [{"id": "exampletwo:https://site.example/quiet-harbour-2019/", "title": "The Quiet Harbour (2019)",
                 "type": "movie", "medium_cover_image": "https://img.example/p.jpg"}]

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, **kwargs):
        if not imdb_id.startswith("exampletwo:"):
            return []
        return [{"name": "Example Two", "title": "Server 1", "quality": "1080p", "size": "1.4 GB", "url": "https://cdn.example/two.m3u8",
                 "headers": {"Referer": "https://site.example/"}}]
'''

    def test_catalog_to_streams(self):
        custom_plugins._LOADED_SCRAPERS.clear()
        custom_plugins._LOADED_MODULES.clear()
        custom_plugins._probe_cache = None
        custom_plugins.set_custom_plugins_enabled(True)
        (custom_plugins.get_custom_plugins_dir() / "exampletwo.py").write_text(self.PLUGIN)
        self.assertEqual([s.id for s in custom_plugins.load_all_custom_scrapers(force_reload=True)], ["custom.exampletwo"])
        self.addCleanup(custom_plugins._LOADED_SCRAPERS.clear)
        row = custom_plugins.get_catalogs("movie")[0]
        card = api.fetch_items("movie", catalog_id=row["catalog_id"], catalog_url=row["manifest_url"])[0]
        streams = self.streams(card, plugin_id="custom.exampletwo")
        self.assertEqual([(s["url"], s["quality"]) for s in streams], [("https://cdn.example/two.m3u8", "1080p")])
        self.assertEqual(streams[0]["headers"]["Referer"], "https://site.example/")
        self.assertEqual(streams[0]["size"], "1.4 GB")


@unittest.skipUnless(_DENO, "needs Deno (build the Flatpak once, or install it)")
class NuvioScraperTest(ContractTestBase):
    CODE = '''
async function getStreams(tmdbId, mediaType, season, episode) {
    if (String(tmdbId) !== "9001") return [];
    return [{name: "Example Three", title: "Harbour Lights 720p", quality: "720p",
             url: "https://cdn.example/three" + (season ? `-s${season}e${episode}` : "") + ".m3u8",
             headers: {Referer: "https://site.example/"}}];
}
module.exports = {getStreams};
'''

    def setUp(self):
        super().setUp()
        real_which = shutil.which
        p = patch.object(plugins.shutil, "which", lambda name, *a, **k: _DENO if name == "deno" else real_which(name, *a, **k))
        p.start()
        self.addCleanup(p.stop)
        plugins._runtime_checked = False
        plugins._js_runtime_cmd = None
        self.addCleanup(setattr, plugins, "_runtime_checked", False)
        self.assertTrue(plugins.is_runtime_available())
        scraper = {"id": "repo:three", "raw_id": "three", "name": "Example Three", "enabled": True, "code": self.CODE,
                   "repository_url": "https://repo.example/manifest.json", "supported_types": ["movie", "tv"]}
        for target, name, value in ((plugins, "is_plugins_enabled", lambda: True), (plugins, "get_all_scrapers", lambda: [scraper])):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def ask(self, media_type, season=None, episode=None):
        return _in_worker(api.get_torrents_streamed, "tt7000004", media_type, season, episode, callback=lambda *a, **k: None,
                                         title="Harbour Lights", known_tmdb_id="9001", expected_year="2020")

    def test_film(self):
        streams = self.ask("movie")
        self.assertEqual([(s["url"], s["quality"]) for s in streams], [("https://cdn.example/three.m3u8", "720p")])
        self.assertEqual(streams[0]["headers"]["Referer"], "https://site.example/")

    def test_episode(self):
        self.assertEqual([s["url"] for s in self.ask("series", 2, 3)], ["https://cdn.example/three-s2e3.m3u8"])


class CloudStreamProviderTest(ContractTestBase):
    PROVIDER = {"name": "Example Four", "plugin": "ExampleFour", "plugin_version": 1, "file": "ExampleFour.jar",
                "main_url": "https://four.example", "lang": "en", "types": ["Movie"], "has_main_page": True,
                "sections": [{"name": "Latest", "data": "/latest"}]}
    PAGE = {"name": "The Quiet Harbour", "url": "https://four.example/quiet", "type": "Movie", "kind": "movie",
            "data": "quiet|play", "year": 2019}

    def bridge(self, method, params=None, timeout=60.0):
        """The Java side is covered by test_cloudstream.BridgeIntegrationTest."""
        if method in ("main_page", "search"):
            items = [{"name": self.PAGE["name"], "url": self.PAGE["url"], "type": "Movie", "poster": "https://img.example/p.jpg"}]
            return {"lists": [{"name": "Latest", "items": items}], "items": items, "has_next": False}
        if method == "load":
            return dict(self.PAGE)
        if method == "links":
            return {"links": [{"name": "Server C", "source": "Example Four", "url": "https://cdn.example/four.m3u8",
                               "quality": 1080, "type": "M3U8", "referer": "https://four.example/", "headers": {}}],
                    "subtitles": []}
        raise AssertionError(method)

    def test_catalog_to_streams(self):
        def forget():
            cloudstream._PROVIDERS = cloudstream._ROWS = None
            for cache in (cloudstream._HANDLES, cloudstream._LOAD_CACHE, cloudstream._LOOKUP_CACHE,
                          cloudstream._SEARCH_CACHE, cloudstream._MAIN_CACHE):
                cache.clear()
        forget()
        self.addCleanup(forget)
        with patch.object(cloudstream, "bridge_call", self.bridge):
            cloudstream._store_providers([dict(self.PROVIDER)], [])
            handle = cloudstream.get_scrapers()[0]
            card = api.fetch_items("movie", catalog_id="0", catalog_url=custom_plugins.catalog_url(handle.id))[0]
            self.assertEqual(card["title"], "The Quiet Harbour")
            streams = self.streams(card, plugin_id=handle.id)
        self.assertEqual([(s["url"], s["quality"]) for s in streams], [("https://cdn.example/four.m3u8", "1080p")])
        self.assertEqual(streams[0]["headers"]["Referer"], "https://four.example/")


if __name__ == "__main__":
    unittest.main()
