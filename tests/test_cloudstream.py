"""CloudStream support: repositories, installs, the provider scrapers and
their place in the custom-plugin registry. The bridge (Java) is faked, except
in BridgeIntegrationTest, which runs the real one with the offline test
plugin when Java and a built bridge are available."""

import hashlib
import io
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import database
from src import cloudstream
from src import cloudstream_titles
from src import custom_plugins


def _package(manifest=None, dex=True):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest or {"name": "Prov", "pluginClassName": "a.B", "version": 3}))
        if dex:
            zf.writestr("classes.dex", b"dex\n035")
    return buf.getvalue()


PROVIDER = {
    "name": "Hub Movies", "plugin": "HubMovies", "plugin_version": 3, "file": "HubMovies.jar",
    "main_url": "https://hub.example", "lang": "hi", "types": ["Movie", "TvSeries"],
    "has_main_page": True, "sections": [{"name": "Latest Movies", "data": "/movies"},
                                        {"name": "Web Series", "data": "/series"}],
}

MOVIE_LOAD = {"name": "Sintel", "url": "https://hub.example/sintel", "type": "Movie", "kind": "movie",
              "data": "https://hub.example/sintel|play", "year": 2010, "imdb_id": "tt1727587",
              "tmdb_id": None, "tags": ["Animation"], "plot": "A girl and a dragon.", "actors": []}
SERIES_LOAD = {"name": "Show", "url": "https://hub.example/show", "type": "TvSeries", "kind": "series", "year": 2020,
               "episodes": [{"season": 1, "episode": 1, "data": "s1e1"}, {"season": 1, "episode": 2, "data": "s1e2"},
                            {"season": 2, "episode": 1, "data": "s2e1"}]}
LINKS = {"links": [{"name": "Hub 1080p", "source": "Hub", "url": "https://cdn.example/v.m3u8", "type": "M3U8",
                    "quality": 1080, "referer": "https://hub.example/", "headers": {}},
                   {"name": "Torrent", "source": "T", "url": "https://x/t.torrent", "type": "TORRENT", "quality": 0}],
         "subtitles": [{"lang": "English", "lang_tag": "en", "url": "https://cdn.example/en.vtt"}]}


class FakeBridge:
    """Answers bridge_call like the Java bridge would, from fixed data."""

    def __init__(self):
        self.calls = []
        self.search_items = [{"name": "Sintel", "url": "https://hub.example/sintel", "type": "Movie", "year": 2010}]
        self.loads = {"https://hub.example/sintel": MOVIE_LOAD, "https://hub.example/show": SERIES_LOAD}

    def __call__(self, method, params=None, timeout=60.0):
        self.calls.append((method, dict(params or {})))
        if method == "main_page" and params.get("section") == 2:
            return {"lists": [
                {"name": "Trending", "items": [{"name": "Sintel", "url": "https://hub.example/sintel", "type": "Movie"}]},
                {"name": "Classics", "items": [{"name": "Show", "url": "https://hub.example/show", "type": "TvSeries"}]},
            ], "has_next": False}
        if method == "main_page":
            return {"lists": [{"name": "x", "items": [
                {"name": "Sintel", "url": "https://hub.example/sintel", "type": "Movie", "year": 2010, "poster": "p.jpg"},
                {"name": "Show", "url": "https://hub.example/show", "type": "TvSeries"}]}], "has_next": False}
        if method == "search":
            return {"items": list(self.search_items), "has_next": False}
        if method == "load":
            return self.loads.get(params["url"])
        if method == "links":
            return LINKS
        if method == "convert":
            Path(params["dst"]).write_bytes(b"jar")
            return {"name": "HubMovies", "version": 3, "compatible": True, "missing": []}
        raise AssertionError(f"unexpected bridge call {method}")


class CloudStreamTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(database, "DB_FILE", Path(self.tmp.name) / "data.json"),
            patch.object(database, "BASE_DIR", Path(self.tmp.name)),
        ]
        for p in self.patches:
            p.start()
        database._json_cache = None
        database._json_cache_valid = False
        database.set_setting("hide_adult_content", True)
        cloudstream._PROVIDERS = None
        cloudstream._HANDLES.clear()
        cloudstream._LOAD_CACHE.clear()
        cloudstream._LOOKUP_CACHE.clear()
        cloudstream._SEARCH_CACHE.clear()
        cloudstream._MAIN_CACHE.clear()
        cloudstream._ROWS = None
        self.bridge = FakeBridge()
        self.bridge_patch = patch.object(cloudstream, "bridge_call", self.bridge)
        self.bridge_patch.start()

    def tearDown(self):
        self.bridge_patch.stop()
        cloudstream._PROVIDERS = None
        cloudstream._HANDLES.clear()
        for p in reversed(self.patches):
            p.stop()
        database._json_cache = None
        database._json_cache_valid = False
        self.tmp.cleanup()

    def load_provider(self, provider=PROVIDER):
        cloudstream._store_providers([dict(provider)], [])
        return next(s for s in cloudstream.get_scrapers() if s.provider_name == provider["name"])


class RepositoryTests(CloudStreamTestBase):
    def test_repository_candidates(self):
        self.assertEqual(cloudstream.repository_candidates("https://github.com/user/repo"), [
            "https://raw.githubusercontent.com/user/repo/builds/repo.json",
            "https://raw.githubusercontent.com/user/repo/master/repo.json",
            "https://raw.githubusercontent.com/user/repo/main/repo.json",
            "https://raw.githubusercontent.com/user/repo/builds/plugins.json",
        ])
        self.assertEqual(cloudstream.repository_candidates("cloudstreamrepo://example.com/r/repo.json"),
                         ["https://example.com/r/repo.json"])
        self.assertEqual(
            cloudstream.repository_candidates("https://raw.githubusercontent.com/u/r/refs/heads/builds/repo.json"),
            ["https://raw.githubusercontent.com/u/r/builds/repo.json"])
        self.assertEqual(cloudstream.repository_candidates("https://github.com/u/r/blob/main/x/repo.json"),
                         ["https://raw.githubusercontent.com/u/r/main/x/repo.json"])
        self.assertEqual(cloudstream.repository_candidates("https://codeberg.org/u/r")[0],
                         "https://codeberg.org/u/r/raw/branch/builds/repo.json")
        self.assertEqual(cloudstream.repository_candidates(self.tmp.name),
                         [Path(self.tmp.name).as_uri() + "/repo.json", Path(self.tmp.name).as_uri() + "/plugins.json"])
        with self.assertRaises(ValueError):
            cloudstream.repository_candidates("  ")

    def test_jsdelivr_mirror(self):
        self.assertEqual(cloudstream._jsdelivr_mirror("https://raw.githubusercontent.com/u/r/refs/heads/builds/p.json"),
                         "https://cdn.jsdelivr.net/gh/u/r@builds/p.json")
        self.assertIsNone(cloudstream._jsdelivr_mirror("https://example.com/p.json"))

    def test_fetch_repository_resolves_lists_and_packages(self):
        pages = {
            "https://raw.githubusercontent.com/u/r/builds/repo.json": json.dumps(
                {"name": "U Repo", "manifestVersion": 1, "pluginLists": ["plugins.json"]}),
            "https://raw.githubusercontent.com/u/r/builds/plugins.json": json.dumps([
                {"internalName": "HubMovies", "name": "Hub Movies", "url": "HubMovies.cs3", "version": 3,
                 "tvTypes": ["Movie"], "fileHash": "sha256-" + "a" * 64,
                 "jarUrl": "jar/HubMovies.jar", "jarHash": "sha256-" + "b" * 64},
                {"internalName": "HubMovies", "url": "old/HubMovies.cs3", "version": 1},
                {"name": "no internal name", "url": "x.cs3"},
            ]),
        }

        def fake_get(url, limit=0, timeout=0):
            if url not in pages:
                raise OSError("404")
            return pages[url].encode()

        with patch.object(cloudstream, "_http_get", fake_get):
            repo = cloudstream.fetch_repository("https://github.com/u/r")
        self.assertEqual(repo["name"], "U Repo")
        self.assertEqual(len(repo["plugins"]), 1)
        plugin = repo["plugins"][0]
        self.assertEqual(plugin["url"], "https://raw.githubusercontent.com/u/r/builds/HubMovies.cs3")
        self.assertEqual(plugin["version"], 3)
        self.assertEqual(plugin["sha256"], "a" * 64)
        self.assertEqual(plugin["jar_url"], "https://raw.githubusercontent.com/u/r/builds/jar/HubMovies.jar")
        self.assertEqual(plugin["jar_sha256"], "b" * 64)

    @staticmethod
    def _package(code):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            zf.writestr("manifest.json", json.dumps({"pluginClassName": "x.P"}))
            zf.writestr("classes.dex", code)
        return out.getvalue()

    def _list_pages(self, code):
        base = "https://example.com/all/"
        return {
            base + "repo.json": json.dumps({"name": "All", "pluginLists": ["plugins.json"]}).encode(),
            base + "plugins.json": json.dumps([{"internalName": "Adder", "url": "Adder.cs3", "version": 2}]).encode(),
            base + "Adder.cs3": self._package(code),
            "https://example.org/db.json": json.dumps([
                {"url": "https://one.example/repo.json", "verified": True}, base + "repo.json",
                "https://gone.example/repo.json", "https://one.example/repo.json"]).encode(),
            "https://one.example/repo.json": json.dumps({"name": "One", "pluginLists": ["p.json"]}).encode(),
            "https://one.example/p.json": json.dumps(
                [{"internalName": "A", "url": "A.cs3", "tvTypes": ["Movie"]}]).encode(),
        }

    ADDER_CODE = (b"\0Lcom/lagradost/cloudstream3/MainAPIKt;"  # helpers, no provider
                  b"\0Lcom/lagradost/cloudstream3/plugins/RepositoryManager;\0\raddRepository\0"
                  b"\x1bhttps://example.org/db.json\0")

    def _get(self, pages):
        def fake_get(url, limit=0, timeout=0):
            if url not in pages:
                raise OSError("404")
            return pages[url]
        return patch.object(cloudstream, "_http_get", fake_get)

    def test_repository_of_repositories_offers_its_list(self):
        with self._get(self._list_pages(self.ADDER_CODE)):
            repo = cloudstream.add_repository("https://example.com/all/repo.json")
            self.assertEqual(repo["repository_list"], "https://example.org/db.json")
            self.assertEqual(repo["plugins"], [])
            listed = cloudstream.listed_repositories(repo["url"])
        self.assertEqual([(r["name"], len(r["plugins"])) for r in listed],
                         [("One", 1), ("https://gone.example/repo.json", 0)])
        self.assertEqual(len(cloudstream.get_repositories()), 1)  # none added unasked
        cloudstream.add_fetched_repositories(listed[:1])
        self.assertEqual([r["name"] for r in cloudstream.get_repositories()], ["All", "One"])

    def test_plugin_with_providers_is_no_repository_list(self):
        for code in (b"\0https://example.org/db.json\0",
                     self.ADDER_CODE + b"\0Lcom/lagradost/cloudstream3/MainAPI;\0"):
            with self._get(self._list_pages(code)):
                repo = cloudstream.fetch_repository("https://example.com/all/repo.json")
            self.assertIsNone(repo["repository_list"])
            self.assertEqual(len(repo["plugins"]), 1)

    def test_older_saved_repository_is_checked_at_once(self):
        url = "https://example.com/all/repo.json"
        plugin = {"internal_name": "Adder", "name": "Adder", "url": "u", "version": 2, "repo_url": url}
        cloudstream._save_repositories([{"url": url, "name": "All", "plugins": [plugin], "fetched_at": time.time()}])
        key = cloudstream.plugin_key(url, "Adder")
        cloudstream._save_installed({key: cloudstream._installed_entry(plugin, key, 2, "Adder.jar", "")})
        with self._get(self._list_pages(self.ADDER_CODE)), patch.object(cloudstream, "reload_plugins"):
            self.assertEqual(cloudstream.refresh_due_repositories(), 1)
            self.assertEqual(cloudstream.refresh_due_repositories(), 0)
        self.assertEqual(cloudstream.get_installed(), {})
        self.assertTrue(cloudstream.get_repositories()[0]["repository_list"])

    def test_plugins_json_alone_is_a_repository(self):
        payload = json.dumps([{"internalName": "A", "url": "A.cs3", "version": 2}]).encode()
        with patch.object(cloudstream, "_http_get", return_value=payload):
            repo = cloudstream.fetch_repository("https://example.com/builds/plugins.json")
        self.assertEqual([p["internal_name"] for p in repo["plugins"]], ["A"])
        self.assertEqual(repo["plugins"][0]["url"], "https://example.com/builds/A.cs3")

    def test_package_urls_with_spaces_are_escaped(self):
        url = "https://raw.githubusercontent.com/u/r/builds/My Plugin.cs3"
        escaped = "https://raw.githubusercontent.com/u/r/builds/My%20Plugin.cs3"
        payload = json.dumps([{"internalName": "My Plugin", "url": url, "version": 1}])
        plugins = cloudstream.parse_plugin_list("https://example.com/plugins.json", payload, "r")
        self.assertEqual(plugins[0]["url"], escaped)
        # A list saved before this was fixed still holds the raw URL.
        with patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"data"
            self.assertEqual(cloudstream._http_get(url), b"data")
        self.assertEqual(urlopen.call_args[0][0].full_url, escaped)
        self.assertEqual(cloudstream.quote_url(escaped + "?a=b%2Fc&d=e"), escaped + "?a=b%2Fc&d=e")

    def test_parse_file_hash(self):
        self.assertEqual(cloudstream.parse_file_hash("sha256-" + "AB" * 32), "ab" * 32)
        self.assertEqual(cloudstream.parse_file_hash("cd" * 32), "cd" * 32)
        self.assertIsNone(cloudstream.parse_file_hash("md5-abc"))


class InstallTests(CloudStreamTestBase):
    def offered(self, data, sha=None):
        repo_url = "https://example.com/repo.json"
        return {"internal_name": "HubMovies", "name": "Hub Movies", "url": "https://example.com/HubMovies.cs3",
                "version": 3, "repo_url": repo_url, "sha256": sha if sha is not None else hashlib.sha256(data).hexdigest()}

    def test_install_converts_and_records(self):
        data = _package()
        with patch.object(cloudstream, "_http_get", return_value=data), \
                patch.object(cloudstream, "reload_plugins") as reload_mock:
            done, failed = cloudstream.install_plugins([self.offered(data)])
        self.assertEqual((done, failed), (["Hub Movies"], {}))
        reload_mock.assert_called_once()
        info = cloudstream.get_installed()["https://example.com/repo.json#HubMovies"]
        self.assertEqual(info["version"], 3)
        self.assertTrue((cloudstream.packages_dir() / "HubMovies.cs3").is_file())
        self.assertTrue((cloudstream.plugins_dir() / "HubMovies.jar").is_file())
        convert = [c for c in self.bridge.calls if c[0] == "convert"][0][1]
        self.assertTrue(convert["dst"].endswith("plugins/HubMovies.jar"))

    def test_several_plugins_install_side_by_side(self):
        data = _package()
        names = [f"Plugin{i}" for i in range(6)]
        offered = [dict(self.offered(data), internal_name=n, name=n, url=f"https://example.com/{n}.cs3") for n in names]
        # The same plugin name from another repository: both kept, in separate files.
        offered.append(dict(self.offered(data), internal_name="Plugin0", name="Plugin0 (mirror)",
                            repo_url="https://mirror.example/repo.json"))
        running, peak, lock = [0], [0], threading.Lock()

        def convert(method, params=None, timeout=0):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.3)
            Path(params["dst"]).write_bytes(b"jar")
            with lock:
                running[0] -= 1
            return {"compatible": True, "missing": []}

        steps = []
        started = time.time()
        with patch.object(cloudstream, "_http_get", return_value=data), \
                patch.object(cloudstream, "bridge_call", convert), \
                patch.object(cloudstream, "reload_plugins") as reload_mock:
            done, failed = cloudstream.install_plugins(offered, progress=lambda i, n, name: steps.append(i))
        self.assertEqual(failed, {})
        self.assertEqual(done, names + ["Plugin0 (mirror)"])  # the order asked
        self.assertEqual(peak[0], cloudstream.INSTALL_WORKERS)
        self.assertLess(time.time() - started, 7 * 0.3)
        self.assertEqual(sorted(steps), list(range(7)))
        reload_mock.assert_called_once()  # loaded once, at the end
        files = [info["file"] for info in cloudstream.get_installed().values()]
        self.assertEqual(len(set(files)), 7)
        self.assertEqual(cloudstream._CLAIMED, {})

    def test_one_out_of_memory_beside_others_is_tried_again_alone(self):
        data = _package()
        names = ["Plugin0", "Big", "TooBig", "Plugin1"]
        offered = [dict(self.offered(data), internal_name=n, name=n, url=f"https://example.com/{n}.cs3") for n in names]
        running, tries, lock = [0], [], threading.Lock()

        def convert(method, params=None, timeout=0):
            name = Path(params["dst"]).stem
            with lock:
                running[0] += 1
                tries.append(name)
                again = tries.count(name) > 1
            time.sleep(0.1)
            with lock:
                beside = running[0] - 1
                running[0] -= 1
            if name == "TooBig" or (name == "Big" and not again):
                raise RuntimeError("OutOfMemoryError: Java heap space")
            if again:
                self.assertEqual(beside, 0)
            Path(params["dst"]).write_bytes(b"jar")
            return {"compatible": True, "missing": []}

        steps = []
        with patch.object(cloudstream, "_http_get", return_value=data), \
                patch.object(cloudstream, "bridge_call", convert), patch.object(cloudstream, "reload_plugins"):
            done, failed = cloudstream.install_plugins(offered, progress=lambda i, n, name: steps.append((i, n)))
        self.assertEqual(done, ["Plugin0", "Big", "Plugin1"])
        self.assertEqual(list(failed), ["TooBig"])
        self.assertEqual(sorted(tries), sorted(names + ["Big", "TooBig"]))
        self.assertTrue(all(i < n for i, n in steps))

    def test_repositories_and_plugins_survive_a_restart(self):
        data = _package()
        repo_url = "https://example.com/repo.json"
        cloudstream._save_repositories([{"url": repo_url, "name": "Repo", "plugins": []}])
        cloudstream.set_auto_update_enabled(False)
        with patch.object(cloudstream, "_http_get", return_value=data), patch.object(cloudstream, "reload_plugins"):
            cloudstream.install_plugins([self.offered(data)])
        database.flush_writes()
        database._json_cache = None
        database._json_cache_valid = False
        self.assertEqual([r["url"] for r in cloudstream.get_repositories()], [repo_url])
        self.assertEqual(list(cloudstream.get_installed()), [f"{repo_url}#HubMovies"])
        self.assertFalse(cloudstream.is_auto_update_enabled())

    def test_adding_a_repository_again_takes_back_its_plugin_files(self):
        data = _package()
        offered = self.offered(data)
        with patch.object(cloudstream, "_http_get", return_value=data), patch.object(cloudstream, "reload_plugins"):
            cloudstream.install_plugins([offered])
            cloudstream._save_installed({})  # what older versions did at every start
            repo = {"url": offered["repo_url"], "name": "Repo",
                    "plugins": [dict(offered, version=4), dict(offered, internal_name="NotInstalled")]}
            with patch.object(cloudstream, "fetch_repository", return_value=repo):
                cloudstream.add_repository(offered["repo_url"])
            plugins = {p["internal_name"]: p for p in cloudstream.repository_plugins()}
            self.assertEqual(plugins["HubMovies"]["installed_version"], 3)
            self.assertTrue(plugins["HubMovies"]["update_available"])
            self.assertFalse(plugins["NotInstalled"]["installed"])
            cloudstream.remove_repository(offered["repo_url"])
        self.assertEqual(list(cloudstream.plugins_dir().iterdir()) + list(cloudstream.packages_dir().iterdir()), [])

    def test_checksum_mismatch_is_refused(self):
        data = _package()
        with patch.object(cloudstream, "_http_get", return_value=data), \
                patch.object(cloudstream, "reload_plugins"):
            done, failed = cloudstream.install_plugins([self.offered(data, sha="0" * 64)])
        self.assertEqual(done, [])
        self.assertIn("checksum", failed["Hub Movies"])
        self.assertEqual(cloudstream.get_installed(), {})

    def test_static_gaps_do_not_refuse_a_plugin(self):
        data = _package()

        def convert(method, params=None, timeout=0):
            Path(params["dst"]).write_bytes(b"jar")
            return {"compatible": False, "missing": [
                "missing class android.webkit.WebView (in a.Provider.load)",
                "missing method com.lagradost.cloudstream3.Foo.bar()V (in a.Provider.search)"]}

        with patch.object(cloudstream, "_http_get", return_value=data), \
                patch.object(cloudstream, "bridge_call", convert), \
                patch.object(cloudstream, "reload_plugins"):
            done, failed = cloudstream.install_plugins([self.offered(data)])
        self.assertEqual((done, failed), (["Hub Movies"], {}))
        info = cloudstream.get_installed()["https://example.com/repo.json#HubMovies"]
        self.assertEqual(info["missing"], "android.webkit.WebView, com.lagradost.cloudstream3.Foo")
        self.assertTrue((cloudstream.plugins_dir() / "HubMovies.jar").exists())
        cloudstream._store_providers([dict(PROVIDER)], [])
        self.assertEqual(cloudstream.provider_rows()[0]["missing"], info["missing"])

    def test_desktop_jar_is_preferred(self):
        cs3, jar = _package(), _package(dex=False)
        offered = dict(self.offered(cs3), jar_url="https://example.com/HubMovies.jar",
                       jar_sha256=hashlib.sha256(jar).hexdigest())
        fetched = []

        def get(url, limit=0, timeout=0):
            fetched.append(url)
            return jar if url.endswith(".jar") else cs3

        with patch.object(cloudstream, "_http_get", get), patch.object(cloudstream, "reload_plugins"):
            done, _failed = cloudstream.install_plugins([offered])
        self.assertEqual(done, ["Hub Movies"])
        self.assertEqual(fetched, ["https://example.com/HubMovies.jar"])
        info = cloudstream.get_installed()["https://example.com/repo.json#HubMovies"]
        self.assertEqual(info["package"], "HubMovies.jar")

    def test_broken_desktop_jar_falls_back_to_cs3(self):
        cs3 = _package()
        offered = dict(self.offered(cs3), jar_url="https://example.com/HubMovies.jar", jar_sha256="0" * 64)
        with patch.object(cloudstream, "_http_get", return_value=cs3), patch.object(cloudstream, "reload_plugins"):
            done, _failed = cloudstream.install_plugins([offered])
        self.assertEqual(done, ["Hub Movies"])
        info = cloudstream.get_installed()["https://example.com/repo.json#HubMovies"]
        self.assertEqual((info["package"], info["package_url"]), ("HubMovies.cs3", "https://example.com/HubMovies.cs3"))

    def test_package_without_manifest_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("classes.dex", b"x")
        with self.assertRaises(ValueError):
            cloudstream._inspect_package(buf.getvalue())
        with self.assertRaises(ValueError):
            cloudstream._inspect_package(b"not a zip")

    def test_updates_are_offered_for_newer_versions(self):
        repo_url = "https://example.com/repo.json"
        cloudstream._save_repositories([{"url": repo_url, "name": "R", "plugins": [
            {"internal_name": "HubMovies", "name": "Hub Movies", "url": "u", "version": 4, "repo_url": repo_url}]}])
        cloudstream._save_installed({f"{repo_url}#HubMovies": {"version": 3, "file": "HubMovies.jar",
                                                                "repo_url": repo_url, "internal_name": "HubMovies"}})
        updates = cloudstream.available_updates()
        self.assertEqual([u["internal_name"] for u in updates], ["HubMovies"])
        self.assertEqual(updates[0]["installed_version"], 3)


class ScraperTests(CloudStreamTestBase):
    def test_sections_and_registry(self):
        scraper = self.load_provider()
        self.assertEqual(scraper.id, "cloudstream.hubmovies")
        sections = scraper.catalog_sections
        browse = [s for s in sections if not s.get("search_only")]
        self.assertEqual([(s["id"], s["type"]) for s in browse], [("0", "movie"), ("1", "series")])
        self.assertTrue(all(not s["supports_search"] for s in browse))
        # One search section per media type; never a browse row.
        catalogs = custom_plugins.get_catalogs("all")
        self.assertEqual({c["catalog_id"] for c in catalogs}, {"0", "1"})
        searchable = custom_plugins.get_catalogs("series", include_search_only=True)
        self.assertEqual([c["catalog_id"] for c in searchable if "search" in c["extraSupported"]], ["__search__series"])
        self.assertEqual(catalogs[0]["manifest_url"], "custom://catalog/cloudstream.hubmovies")

    def test_unnamed_sections_are_mixed_rows(self):
        """AnimeHub's "Latest Updated"/"Top Rated" hold movies and series: neither kind may be dropped."""
        anime = dict(PROVIDER, name="AnimeHub", file="AnimeHub.jar", types=["Anime", "AnimeMovie", "OVA"],
                     sections=[{"name": "Latest Updated", "data": "/a"}, {"name": "Movies", "data": "/m"},
                               {"name": "Top Rated", "data": "/t"}])
        scraper = self.load_provider(anime)
        browse = [(s["name"], s["type"]) for s in scraper.catalog_sections if not s.get("search_only")]
        self.assertEqual(browse, [("Latest Updated", "movie_series"), ("Movies", "movie"), ("Top Rated", "movie_series")])
        movie_rows = [c["catalog_name"] for c in custom_plugins.get_catalogs("movie")]
        series_rows = [c["catalog_name"] for c in custom_plugins.get_catalogs("series")]
        self.assertEqual(movie_rows, ["Latest Updated", "Movies", "Top Rated"])
        self.assertEqual(series_rows, ["Latest Updated", "Top Rated"])
        self.assertEqual(custom_plugins.get_catalogs("tv"), [])
        # They are on the Anime page too, search included.
        anime_rows = custom_plugins.get_catalogs("anime", include_search_only=True)
        self.assertEqual([c["catalog_name"] for c in anime_rows], ["Latest Updated", "Movies", "Top Rated", "Search", "Search"])
        self.assertEqual({c["type"] for c in anime_rows}, {"anime"})
        from src.content_filters import is_item_type_compatible
        self.assertTrue(is_item_type_compatible({"type": "series"}, "movie_series"))
        self.assertTrue(is_item_type_compatible({"type": "movie"}, "movie_series"))
        series_only = dict(PROVIDER, name="Dramas", file="D.jar", types=["TvSeries", "AsianDrama"],
                           sections=[{"name": "Latest", "data": "/"}])
        self.assertEqual(self.load_provider(series_only).catalog_sections[0]["type"], "series")
        movies_only = dict(PROVIDER, name="Films", file="F.jar", types=["Movie"], sections=[{"name": "Latest", "data": "/"}])
        self.assertEqual(self.load_provider(movies_only).catalog_sections[0]["type"], "movie")

    def test_anime_rows_of_a_provider_with_other_kinds(self):
        mixed = dict(PROVIDER, name="Everything", file="E.jar", types=["Movie", "TvSeries", "Anime"],
                     sections=[{"name": "Latest", "data": "/"}, {"name": "Popular Anime", "data": "/a"}])
        self.load_provider(mixed)
        self.assertEqual([c["catalog_name"] for c in custom_plugins.get_catalogs("anime")], ["Popular Anime"])
        self.load_provider()  # films and series only
        self.assertEqual(custom_plugins.get_catalogs("anime"), [])

    def test_section_with_several_lists_becomes_several_rows(self):
        three = dict(PROVIDER, sections=PROVIDER["sections"] + [{"name": "Home", "data": "/"}])
        scraper = self.load_provider(three)
        self.assertEqual([s["id"] for s in scraper.catalog_sections if not s.get("search_only")], ["0", "1", "2"])
        merged = scraper.get_catalog_items("2")
        self.assertEqual([c["title"] for c in merged], ["Sintel", "Show"])
        rows = [(s["id"], s["name"]) for s in scraper.catalog_sections if not s.get("search_only")]
        self.assertEqual(rows, [("0", "Latest Movies"), ("1", "Web Series"), ("2.0", "Trending"), ("2.1", "Classics")])
        self.assertEqual([c["title"] for c in scraper.get_catalog_items("2.1")], ["Show"])
        self.assertEqual([c["title"] for c in scraper.get_catalog_items("2.0")], ["Sintel"])
        # One request served the section and both its rows; the names are kept for the next run.
        self.assertEqual(sum(1 for m, p in self.bridge.calls if m == "main_page" and p["section"] == 2), 1)
        self.assertEqual(json.loads((cloudstream.data_dir() / "rows.json").read_text())["Hub Movies"]["2"],
                         ["Trending", "Classics"])
        # A one-list section stays one row.
        scraper.get_catalog_items("0")
        self.assertNotIn("0", cloudstream._row_names("Hub Movies"))

    def _untitled_home(self, lists):
        """A provider with one unnamed section of several lists of nameless cards."""
        scraper = self.load_provider(dict(PROVIDER, name="Posters", file="P.jar", sections=[{"name": "", "data": ""}]))
        answers = {"lists": lists}

        def bridge(method, params=None, timeout=60.0):
            return {"lists": answers["lists"], "has_next": False} if method == "main_page" else self.bridge(method, params, timeout)
        patcher = patch.object(cloudstream, "bridge_call", bridge)
        patcher.start()
        self.addCleanup(patcher.stop)
        return scraper, answers

    def test_posters_without_names_are_kept(self):
        def item(n):
            return {"name": "", "url": f'{{"id":"{n}"}}', "type": "Anime", "poster": f"https://img/{n}.jpg"}
        scraper, _ = self._untitled_home([{"name": "Korean", "items": [item(1), item(2), {"name": "", "url": "x"}]},
                                          {"name": "Comedy Movies", "items": [item(3)]}])
        cards = custom_plugins.fetch_catalog_items(scraper.id, "0")
        self.assertEqual([c["id"] for c in cards], [f'cloudstream.posters:{{"id":"{n}"}}' for n in (1, 2, 3)])
        self.assertEqual([c["title"] for c in cards], ["", "", ""])
        # "Anime" is the default type: in a row of movies the card is a movie.
        self.assertEqual([c["type"] for c in cards], ["series", "series", "movie"])

    def test_rows_are_found_by_name_when_the_site_reorders_them(self):
        korean = {"name": "Korean", "items": [{"name": "K", "url": "k", "type": "TvSeries"}]}
        horror = {"name": "Horror", "items": [{"name": "H", "url": "h", "type": "Movie"}]}
        scraper, answers = self._untitled_home([korean, horror])
        scraper.get_catalog_items("0")
        changes = []
        with patch.object(cloudstream, "_ROW_LISTENERS", [lambda: changes.append(1)]):
            cloudstream._MAIN_CACHE.clear()
            answers["lists"] = [horror, korean]
            self.assertEqual([c["title"] for c in scraper.get_catalog_items("0.0")], ["K"])
            self.assertEqual([c["title"] for c in scraper.get_catalog_items("0.1")], ["H"])
            self.assertEqual(changes, [])
        answers["lists"] = [horror]
        self.assertEqual(scraper.get_catalog_items("0.0", page=2), [])
        self.assertEqual([c["title"] for c in scraper.get_catalog_items("0.1", page=2)], ["H"])

    def test_film_sent_as_one_unnumbered_episode_is_a_film(self):
        scraper = self.load_provider()
        episode = {"season": None, "episode": None, "name": "Film", "data": "film-data"}
        self.bridge.loads["film"] = {"name": "Film", "url": "film", "type": "Movie", "kind": "series", "episodes": [episode]}
        self.bridge.loads["short"] = {"name": "Short", "url": "short", "type": "TvSeries", "kind": "series", "episodes": [episode]}
        meta = scraper.route_meta(scraper.route("film"))
        self.assertEqual(meta["type"], "movie")
        self.assertNotIn("videos", meta)
        scraper.get_streams(scraper.route("film"), "movie")
        self.assertEqual(self.bridge.calls[-1][1]["data"], "film-data")
        self.assertEqual(scraper.route_meta(scraper.route("short"))["type"], "series")

    def test_untitled_card_takes_name_and_kind_from_its_page(self):
        self.load_provider()
        from src import api, tmdb_helper
        route = "cloudstream.hubmovies:https://hub.example/sintel"
        with patch.object(tmdb_helper, "fetch_tmdb_standalone_metadata", return_value=None), \
                patch.object(api, "_verified_route_imdb", return_value=None):
            details = api.fetch_movie_details(route, "series", title="", use_cache=False)
            self.assertEqual((details["title"], details["type"]), ("Sintel", "movie"))
            # The page did not load: nothing is guessed from the id.
            self.assertIsNone(api.fetch_movie_details('cloudstream.hubmovies:{"id":"9"}', "series", title="", use_cache=False))

    def test_anime_card_is_not_taken_for_the_live_action_show(self):
        """TMDb listed the 2023 "ONE PIECE" before the 1999 anime: an AnimeLamp card got its details."""
        from src import api, tmdb_helper
        self.load_provider(dict(PROVIDER, name="AnimeLamp", types=["Anime", "AnimeMovie", "OVA"]))
        route = "cloudstream.animelamp:https://hub.example/one-piece"
        found = {"results": [
            {"id": 111110, "name": "ONE PIECE", "first_air_date": "2023-08-31", "genre_ids": [10759, 10765]},
            {"id": 37854, "name": "One Piece", "first_air_date": "1999-10-20", "genre_ids": [10759, 35, 16]}]}
        with patch.object(tmdb_helper, "get_tmdb_api_key", return_value="k"), \
                patch.object(tmdb_helper, "_get_cached_request", return_value=found):
            self.assertEqual(tmdb_helper.resolve_tmdb_ref(route, "series", "ONE PIECE")[0], "37854")
            self.assertEqual(tmdb_helper.resolve_tmdb_ref(None, "series", "ONE PIECE", anime=True)[0], "37854")
            # Any other card: TMDb's own order.
            self.assertEqual(tmdb_helper.resolve_tmdb_ref(None, "series", "ONE PIECE")[0], "111110")

        # The page did not load, and the wrong show was saved for the card.
        saved = {"id": route, "title": "ONE PIECE", "year": "2023", "type": "series", "imdb_id": "tt11737520",
                 "metadata_source": "tmdb", "genres": ["Action & Adventure"], "description": "Live action.",
                 "medium_cover_image": "p.jpg", "videos": [{"season": 1, "episode": 1, "id": "x:1:1"}]}
        anime = dict(saved, imdb_id="tt0388629", year="1999", genres=["Animation"], description="Anime.")
        for answer, year in ((anime, "1999"), (None, "2023")):  # nothing better found: the saved one stays
            with patch.object(database, "get_cached_metadata", side_effect=lambda *a, **k: dict(saved)), \
                    patch.object(api, "_verified_route_imdb", return_value=None), \
                    patch.object(api, "_save_and_return_meta", side_effect=lambda meta, *a, **k: meta), \
                    patch.object(tmdb_helper, "fetch_tmdb_standalone_metadata", return_value=answer) as lookup:
                details = api.fetch_movie_details(route, "series", title="ONE PIECE")
            self.assertEqual(details["year"], year)
            self.assertTrue(lookup.call_args.kwargs["anime"])

    def test_anime_ids_are_read_from_the_page(self):
        """CloudStream hands a page's AniList id over inside one JSON text; it was never read."""
        from src import title_identity
        route = "cloudstream.hubmovies:https://hub.example/show"
        self.load_provider()
        sync = {"": '{"AniList":"21","Mal":"22"}'}
        self.assertEqual(cloudstream_titles._sync_id({"sync": sync}, "anilist"), 21)
        self.assertEqual(cloudstream_titles._sync_id({"sync": sync}, "mal"), 22)
        self.bridge.loads["https://hub.example/show"] = dict(SERIES_LOAD, type="Anime", sync=sync)
        handle = cloudstream.scraper_for_route(route)
        ids = {"imdb_id": "tt0388629", "tmdb_id": "37854", "season": None}
        with patch.object(title_identity, "anime_ids", return_value=ids) as ask:
            self.assertEqual(handle.get_item_ids(route), {"imdb_id": "tt0388629", "tmdb_id": "37854", "type": "series"})
            ask.assert_called_with(21, 22)
            self.assertNotIn("own_episodes", handle.route_meta(route))
        # The entry of a later season: the show's ids and episodes are not this page's.
        with patch.object(title_identity, "anime_ids", return_value=dict(ids, season=2)):
            self.assertEqual(handle.get_item_ids(route), {})
            self.assertTrue(handle.route_meta(route)["own_episodes"])
        with patch.object(title_identity, "anime_ids", return_value=None):  # not reached: not "none"
            self.assertRaises(cloudstream.BridgeError, handle.get_item_ids, route)

    def test_page_of_one_later_season_keeps_its_own_numbers(self):
        # A page of season 18 alone, its episodes counted through the whole show.
        page = {"name": "Show", "url": "https://hub.example/s18", "type": "Anime", "kind": "series",
                "episodes": [{"season": 18, "episode": n, "data": f"e{n}"} for n in range(373, 394)]}
        scraper = cloudstream.CloudStreamScraper(PROVIDER)
        route = scraper.route(page["url"])
        videos = [{"season": 18, "episode": n} for n in range(373, 394)]
        with patch.object(cloudstream.database, "get_cached_metadata", return_value={"videos": videos}):
            for episode in (373, 380, 393):
                numbers = scraper._own_number(f"{route}:18:{episode}", page, 18, episode)
                self.assertEqual(cloudstream._playable_data(page, *numbers), f"e{episode}")

    def test_long_anime_list_is_counted_through_tmdb_seasons(self):
        route = "cloudstream.hubmovies:https://hub.example/show"
        self.load_provider()
        self.bridge.loads["https://hub.example/show"] = dict(
            SERIES_LOAD, episodes=[{"season": None, "episode": n, "data": f"e{n}"} for n in range(1, 6)])
        videos = [{"season": s, "episode": e} for s, e in ((0, 1), (1, 1), (1, 2), (2, 1), (2, 2), (2, 3))]
        handle = cloudstream.scraper_for_route(route)
        with patch.object(database, "get_cached_metadata", return_value={"videos": videos}):
            for wanted, data in (((1, 2), "e2"), ((2, 1), "e3"), ((2, 3), "e5")):
                handle.get_streams(route, "series", *wanted)
                self.assertEqual(self.bridge.calls[-1][1]["data"], data)

    def test_anime_page_gets_anilist_details(self):
        self.load_provider()
        self.bridge.loads["https://hub.example/show"] = dict(SERIES_LOAD, sync={"anilist": "101", "MAL": "5"},
                                                              plot="", trailers=["https://www.youtube.com/watch?v=abc"])
        media = {"title": {"english": "The Show", "romaji": "Show"}, "bannerImage": "https://img/banner.jpg",
                 "averageScore": 84, "genres": ["Action"], "seasonYear": 2020, "description": "<i>A</i> show.",
                 "coverImage": {"extraLarge": "https://img/cover.jpg"}}
        with patch.object(cloudstream_titles, "anilist_media", return_value=media) as lookup:
            meta = cloudstream.route_meta("cloudstream.hubmovies:https://hub.example/show")
        lookup.assert_called_once_with(101, 5)
        self.assertEqual(meta["aliases"], ["The Show"])
        self.assertEqual(meta["background"], "https://img/banner.jpg")
        self.assertEqual(meta["imdbRating"], "8.4")
        self.assertEqual(meta["description"], "A show.")
        self.assertEqual(meta["genres"], ["Action"])
        self.assertEqual(meta["trailer"], "https://www.youtube.com/watch?v=abc")

    def test_cloudstream_scrapers_do_not_need_custom_plugins_switch(self):
        self.load_provider()
        custom_plugins.set_custom_plugins_enabled(False)
        ids = [s.id for s in custom_plugins.get_enabled_scrapers_for_type("movie")]
        self.assertIn("cloudstream.hubmovies", ids)
        self.assertTrue(custom_plugins.scrapers_enabled())
        cloudstream.set_enabled(False)
        self.assertEqual(custom_plugins.get_enabled_scrapers_for_type("movie"), [])
        # The Custom page lists Python plugin files only.
        self.assertFalse(any(s["id"].startswith("cloudstream.") for s in custom_plugins.get_all_custom_scrapers()))

    def test_adult_providers_hidden_with_the_filter(self):
        cloudstream._store_providers([dict(PROVIDER, name="Adult Site", types=["NSFW"], file="A.jar")], [])
        self.assertEqual([s.id for s in cloudstream.get_scrapers()], [])
        database.set_setting("hide_adult_content", False)
        self.assertEqual([s.id for s in cloudstream.get_scrapers()], ["cloudstream.adultsite"])

    def test_catalog_items_and_search(self):
        scraper = self.load_provider()
        items = custom_plugins.fetch_catalog_items(scraper.id, "0")
        self.assertEqual([i["id"] for i in items], ["cloudstream.hubmovies:https://hub.example/sintel",
                                                    "cloudstream.hubmovies:https://hub.example/show"])
        self.assertEqual([i["type"] for i in items], ["movie", "series"])
        self.assertEqual(items[0]["catalog_plugin_id"], "cloudstream.hubmovies")
        self.bridge.search_items.append({"name": "Show", "url": "https://hub.example/show", "type": "TvSeries"})
        movies = custom_plugins.fetch_catalog_items(scraper.id, "__search__movie", query="s")
        series = custom_plugins.fetch_catalog_items(scraper.id, "__search__series", query="s")
        self.assertEqual([i["title"] for i in movies], ["Sintel"])
        self.assertEqual([i["type"] for i in series], ["series"])
        # The second section reused the first search.
        self.assertEqual(sum(1 for c in self.bridge.calls if c[0] == "search"), 1)
        self.assertEqual(custom_plugins.fetch_catalog_items(scraper.id, "__search__movie"), [])

    def test_search_stops_at_the_providers_last_page(self):
        scraper = self.load_provider()
        section = f"{cloudstream.CATALOG_SEARCH_ID}movie"
        self.assertTrue(scraper.get_catalog_items(section, query="last page"))
        self.assertEqual(scraper.get_catalog_items(section, query="last page", page=2), [])
        self.assertEqual(sum(1 for c in self.bridge.calls if c[0] == "search"), 1)

    def test_streams_for_own_card(self):
        scraper = self.load_provider()
        streams = custom_plugins.execute_custom_scraper(
            scraper, imdb_id="cloudstream.hubmovies:https://hub.example/sintel", media_type="movie", timeout=10)
        self.assertEqual(len(streams), 1)  # the .torrent file link is skipped
        st = streams[0]
        self.assertEqual(st["url"], "https://cdn.example/v.m3u8")
        self.assertTrue(st["is_hls"])
        self.assertEqual(st["quality"], "1080p")
        self.assertEqual(st["headers"], {"Referer": "https://hub.example/"})
        self.assertEqual(st["custom_plugin_id"], "cloudstream.hubmovies")
        self.assertTrue(st["has_expiring_credentials"])
        self.assertTrue(st["title"].startswith("Sintel (2010) 1080p"))
        self.assertEqual(st["subtitles"][0]["lang"], "en")
        # Only a refresh asks the bridge to skip the links it remembers.
        links = [c[1] for c in self.bridge.calls if c[0] == "links"]
        self.assertFalse(links[-1]["fresh"])
        custom_plugins.execute_custom_scraper(
            scraper, imdb_id="cloudstream.hubmovies:https://hub.example/sintel", media_type="movie",
            timeout=10, fresh=True)
        links = [c[1] for c in self.bridge.calls if c[0] == "links"]
        self.assertTrue(links[-1]["fresh"])

    def test_episode_streams_use_the_site_episode(self):
        scraper = self.load_provider()
        route = "cloudstream.hubmovies:https://hub.example/show"
        custom_plugins.execute_custom_scraper(scraper, imdb_id=f"{route}:2:1", media_type="series",
                                              season=2, episode=1, timeout=10)
        links = [c[1] for c in self.bridge.calls if c[0] == "links"]
        self.assertEqual(links[-1]["data"], "s2e1")
        self.assertEqual(custom_plugins.execute_custom_scraper(
            scraper, imdb_id=route, media_type="series", season=3, episode=1, timeout=10), [])

    def test_other_cards_need_a_matching_id(self):
        scraper = self.load_provider()
        found = custom_plugins.execute_custom_scraper(scraper, imdb_id="tt1727587", media_type="movie",
                                                      title="Sintel", year="2010", tmdb_id="45745", timeout=10)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["id_lookup"])
        cloudstream._LOOKUP_CACHE.clear()
        other = custom_plugins.execute_custom_scraper(scraper, imdb_id="tt0000001", media_type="movie",
                                                      title="Sintel", year="2010", tmdb_id="1", timeout=10)
        self.assertEqual(other, [])  # the page names tt1727587: another film

    def test_the_opened_card_is_asked_twice(self):
        scraper = self.load_provider()
        route = "cloudstream.hubmovies:https://hub.example/sintel"
        for failing, answer in (("load", cloudstream.BridgeError("timed out")), ("links", {"links": []})):
            cloudstream._LOAD_CACHE.clear()
            asked = []

            def once_bad(op, *args, **kwargs):
                asked.append(op)
                if op == failing and asked.count(op) == 1:
                    if isinstance(answer, Exception):
                        raise answer
                    return answer
                return self.bridge(op, *args, **kwargs)
            with patch.object(cloudstream, "bridge_call", once_bad):
                self.assertTrue(scraper.get_streams(imdb_id=route, media_type="movie"), failing)
            self.assertEqual(asked.count(failing), 2)

    def test_a_search_without_results_is_not_remembered(self):
        scraper = self.load_provider()
        args = dict(imdb_id="tt1727587", media_type="movie", title="Sintel", year="2010", tmdb_id="45745", timeout=10)
        with patch.object(cloudstream, "bridge_call", return_value={"items": []}):
            self.assertEqual(custom_plugins.execute_custom_scraper(scraper, **args), [])
        self.assertEqual(len(custom_plugins.execute_custom_scraper(scraper, **args)), 1)

    def test_title_match_is_on_by_default(self):
        scraper = self.load_provider()
        self.bridge.loads["https://hub.example/sintel"] = dict(MOVIE_LOAD, imdb_id=None)
        args = dict(imdb_id="tt0000002", media_type="movie", title="Sintel", year="2010", tmdb_id="2", timeout=10)
        self.assertTrue(cloudstream.is_title_match_enabled())
        cloudstream.set_title_match_enabled(False)
        self.assertEqual(custom_plugins.execute_custom_scraper(scraper, **args), [])
        self.assertEqual(scraper.lookup, "id")
        cloudstream.set_title_match_enabled(True)
        by_title = custom_plugins.execute_custom_scraper(scraper, **args)
        self.assertEqual(len(by_title), 1)
        self.assertFalse(by_title[0]["id_lookup"])  # ranked below ID matches
        self.assertEqual(scraper.lookup, "")
        cloudstream._LOOKUP_CACHE.clear()
        wrong_year = dict(args, year="1999")
        self.assertEqual(custom_plugins.execute_custom_scraper(scraper, **wrong_year), [])

    def test_route_meta_and_item_ids(self):
        scraper = self.load_provider()
        meta = cloudstream.route_meta("cloudstream.hubmovies:https://hub.example/show")
        self.assertEqual(meta["type"], "series")
        self.assertEqual([(v["season"], v["episode"]) for v in meta["videos"]], [(1, 1), (1, 2), (2, 1)])
        self.assertEqual(meta["videos"][0]["id"], "cloudstream.hubmovies:https://hub.example/show:1:1")
        self.assertEqual(scraper.get_item_ids("cloudstream.hubmovies:https://hub.example/sintel"),
                         {"imdb_id": "tt1727587", "type": "movie"})
        from src import api
        self.assertEqual(api._route_owner_addon_meta("cloudstream.hubmovies:https://hub.example/sintel")["name"], "Sintel")

    def test_catalog_stream_plugin_prefers_the_exact_owner(self):
        scraper = self.load_provider()
        lookalike = MagicMock()
        lookalike.id = "custom.hubmovies"
        lookalike.name = "Hub Movies"
        from src import api
        with patch.object(custom_plugins, "get_enabled_scrapers_for_type", return_value=[lookalike, scraper]):
            owner, _name = api.catalog_stream_plugin("movie", route_id="cloudstream.hubmovies:https://hub.example/x")
        self.assertIs(owner, scraper)

    def test_catalog_stream_plugin_of_a_route_with_another_prefix(self):
        """"ab:item" cards of "custom.archive_box": the prefix names no plugin, the card does."""
        box = MagicMock()
        box.id = "custom.archive_box"
        box.name = "Archive Box"
        other = MagicMock()
        other.id = "custom.other"
        other.name = "Other"
        from src import api
        with patch.object(custom_plugins, "scrapers_enabled", return_value=True), \
             patch.object(custom_plugins, "get_enabled_scrapers_for_type", return_value=[other, box]):
            self.assertEqual(api.catalog_stream_plugin("movie", "ab:some-item", "custom.archive_box"), (box, "Archive Box"))
            # The route's own name wins; nothing known leaves only the prefix.
            self.assertIs(api.catalog_stream_plugin("movie", "other:x", "custom.archive_box")[0], other)
            self.assertEqual(api.catalog_stream_plugin("movie", "ab:some-item"), (None, "ab"))
            self.assertEqual(api.catalog_stream_plugin("movie", "tt1", None), (None, None))

    def test_episode_numbering(self):
        loaded = {"kind": "series", "episodes": [
            {"data": "a", "season": None, "episode": None}, {"data": "b"},
            {"data": "c", "season": 1, "episode": 1, "dub": "Dubbed"}]}
        eps = cloudstream._episodes(loaded)
        self.assertEqual([(e["season"], e["episode"], e["data"]) for e in eps], [(1, 1, "a"), (1, 2, "b")])
        self.assertEqual(cloudstream._playable_data(loaded, 1, 2), "b")
        self.assertIsNone(cloudstream._playable_data(loaded, None, None))
        self.assertEqual(cloudstream._playable_data({"kind": "movie", "data": "m"}, None, None), "m")

    def test_page_kind_is_known_once_the_page_was_read(self):
        self.load_provider()
        route = "cloudstream.hubmovies:https://hub.example/show"
        handle = cloudstream.scraper_for_route(route)
        self.assertIsNone(cloudstream.page_kind(route))
        handle.load("https://hub.example/show")
        self.assertEqual(cloudstream.page_kind(route), "series")
        self.assertEqual(cloudstream.page_kind("tt1727587"), "")

    def test_a_list_does_not_turn_a_saved_series_into_a_film(self):
        route = "cloudstream.hubmovies:https://hub.example/show"
        videos = [{"id": f"{route}:1:1", "season": 1, "episode": 1, "title": "One"}]
        database.save_cached_metadata(route, "series", {"id": route, "title": "Show", "type": "series", "videos": videos})
        database.save_cached_metadata(route, "movie", {"id": route, "title": "Show", "type": "movie"})
        self.assertEqual(database.get_cached_metadata(route)["type"], "series")
        database.save_cached_catalog("k", [{"id": route, "title": "Show", "type": "movie"}])
        saved = database.get_cached_metadata(route)
        self.assertEqual((saved["type"], len(saved["videos"])), ("series", 1))

    def test_seasons_sent_as_one_are_told_apart_by_their_links(self):
        def page(*links):
            return {"kind": "series", "episodes": [
                {"season": 1, "episode": n, "data": data} for n, data in links]}
        eps = cloudstream._episodes(page((2, "https://x.example/show-2x2"), (1, "https://x.example/show-2x1"),
                                         (2, "https://x.example/show-1x2"), (1, "https://x.example/show-1x1")))
        self.assertEqual([(e["season"], e["episode"], e["data"][-3:]) for e in eps],
                         [(1, 1, "1x1"), (1, 2, "1x2"), (2, 1, "2x1"), (2, 2, "2x2")])
        # Two copies of one episode, or a link that names no season: no season is made up.
        for other in ("https://y.example/show-1x1", "https://x.example/first"):
            eps = cloudstream._episodes(page((1, "https://x.example/show-1x1"), (1, other)))
            self.assertEqual([(e["season"], e["episode"]) for e in eps], [(1, 1)])
        # Numbers that do not repeat stay as the page has them.
        eps = cloudstream._episodes({"episodes": [{"season": 18, "episode": 373, "data": "show-1x373"}]})
        self.assertEqual((eps[0]["season"], eps[0]["episode"]), (18, 373))

    def test_unlabelled_hls_link_shows_its_playlists_resolutions(self):
        """A provider's links say "unknown" (400): the master playlist, asked with the link's Referer, knows."""
        master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=600000,RESOLUTION=1280x720\n720.m3u8\n"
                  "#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1920x800\n1080.m3u8\n")
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.headers.get("Referer"))
                body = master.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        scraper = self.load_provider()
        link = {"name": "Hub", "type": "M3U8", "quality": 400, "headers": {"referer": "https://hub.example"},
                "url": f"http://127.0.0.1:{server.server_port}/v.m3u8"}
        good, dead = scraper._streams(MOVIE_LOAD, {"links": [link, dict(link, url="http://127.0.0.1:9/x.m3u8")]}, None, None)
        # Called a video file by its plugin.
        named = dict(link, type="VIDEO", url=f"http://127.0.0.1:{server.server_port}/getm3u8/ab12")
        (named,) = scraper._streams(MOVIE_LOAD, {"links": [named]}, None, None)
        self.assertEqual((named["quality"], named["is_hls"]), ("1080p", True))
        self.assertEqual(asked, ["https://hub.example"] * 2)
        self.assertEqual(good["quality"], "1080p")
        self.assertEqual(good["title"], "Sintel (2010) 1080p · 720p | Hub")
        self.assertIsNone(dead["quality"])
        self.assertEqual(dead["title"], "Sintel (2010) | Hub")

    def test_cached_stream_keeps_its_headers_and_subtitles(self):
        from src.api_stream_search import _cached_stream_to_raw
        from src.stream_processing import process_raw_streams
        subs = [{"url": "https://cdn.example/en.vtt", "lang": "en"}]
        raw = {"name": "Hub", "title": "Sintel 1080p", "url": "https://cdn.example/v.m3u8", "addon_name": "Hub",
               "headers": {"referer": "https://hub.example"}, "subtitles": subs}
        first = process_raw_streams([raw], title="Sintel")
        again = process_raw_streams([_cached_stream_to_raw(first[0])], title="Sintel")
        self.assertEqual(again[0]["headers"], {"referer": "https://hub.example"})
        self.assertEqual(again[0]["subtitles"], subs)

    def test_dubbing_site_names_the_audio_of_its_links(self):
        from src.api_stream_search import _cached_stream_to_raw
        from src.media_languages import stream_audio_languages
        from src.stream_processing import process_raw_streams
        scraper = self.load_provider()
        item = "cloudstream.hubmovies:https://hub.example/sintel"
        for code, expected in (("es", ["spanish"]), ("hi", [])):
            scraper.language = code
            found = custom_plugins.execute_custom_scraper(scraper, imdb_id=item, media_type="movie", timeout=10)
            for _again in range(2):  # shown, then from the cache
                found = process_raw_streams(found, title="Sintel")
                self.assertEqual(stream_audio_languages(found[0]), expected)
                found = [_cached_stream_to_raw(found[0])]

    def test_quality_labels(self):
        self.assertEqual(cloudstream._quality_label(2160), "2160p")
        self.assertEqual(cloudstream._quality_label(1080), "1080p")
        self.assertEqual(cloudstream._quality_label(360), "360p")
        self.assertEqual(cloudstream._quality_label(400), "")  # Qualities.Unknown
        self.assertEqual(cloudstream._quality_label(-1), "")
        self.assertEqual(cloudstream._quality_label(None), "")


BRIDGE_DIR = Path(__file__).resolve().parent.parent / "cloudstream-bridge"
UI_JAR = BRIDGE_DIR / "testpluginui/build/libs/testplugin-ui.jar"


class HealthTests(CloudStreamTestBase):
    """Providers that do not answer are left out, and come back when they do."""

    def setUp(self):
        super().setUp()
        self.health = cloudstream.cloudstream_health
        self.health._DOWN_FILES = (0.0, frozenset())
        self.addCleanup(setattr, self.health, "_DOWN_FILES", (0.0, frozenset()))
        self.changes = []
        listeners = patch.object(self.health, "_LISTENERS", [self.changes.append])
        listeners.start()
        self.addCleanup(listeners.stop)
        self.down = {}
        cloudstream._store_providers([dict(PROVIDER), dict(PROVIDER, name="Other Site", file="Other.jar")], [])
        self.site, self.other = (next(s for s in cloudstream.get_scrapers() if s.name == n)
                                 for n in ("Hub Movies", "Other Site"))
        answer = self.bridge.__call__

        def call(method, params=None, timeout=60.0):
            error = self.down.get((params or {}).get("provider"))
            if isinstance(error, Exception):
                raise error
            if error == "empty":
                return {"lists": [], "items": []}
            return answer(method, params, timeout)

        bridge = patch.object(cloudstream, "bridge_call", call)
        bridge.start()
        self.addCleanup(bridge.stop)

    def listed(self):
        return {c["addon_name"] for c in custom_plugins.get_catalogs("all")}

    def test_offline_provider_is_left_out_until_it_answers(self):
        self.down["Hub Movies"] = cloudstream.BridgeError("HTTP 500")
        self.health.check([self.site, self.other])
        self.assertEqual(self.health.state(self.site), {"status": "offline", "error": "HTTP 500", "by_author": False})
        self.assertEqual(self.health.state(self.other)["status"], "online")
        self.assertEqual(self.listed(), {"Other Site"})
        self.assertEqual([s.name for s in custom_plugins.get_enabled_scrapers_for_type("movie")], ["Other Site"])
        self.assertEqual(self.changes, [True])
        # A saved card of it still finds its provider.
        self.assertIs(cloudstream.scraper_for_route(self.site.route("https://hub.example/sintel")), self.site)
        from src.api_stream_search import catalog_stream_plugin
        self.assertIs(catalog_stream_plugin("movie", self.site.route("https://hub.example/sintel"))[0], self.site)
        # Kept across a restart.
        self.health._VERDICTS = None
        self.assertTrue(self.site.is_offline)

        self.down.clear()
        self.site.get_catalog_items("0")
        self.assertFalse(self.site.is_offline)
        self.assertEqual(self.listed(), {"Hub Movies", "Other Site"})

    def test_empty_home_page_is_online_when_search_answers(self):
        with patch.object(cloudstream, "_main_page", return_value=[]):
            self.assertEqual(self.health.check([self.site])[self.site.id][0], "online")
        self.down["Hub Movies"] = "empty"
        cloudstream._SEARCH_CACHE.clear()
        self.assertEqual(self.health.check([self.site, self.other])[self.site.id][0], "offline")

    def test_lost_connection_or_bridge_says_nothing(self):
        self.down = dict.fromkeys(("Hub Movies", "Other Site"), cloudstream.BridgeError("no route"))
        self.assertEqual(self.health.check([self.site, self.other]), {})
        self.down = dict.fromkeys(("Hub Movies", "Other Site"), cloudstream.BridgeStopped("stopped"))
        self.assertEqual(self.health.check([self.site, self.other]), {})
        self.assertEqual(self.listed(), {"Hub Movies", "Other Site"})
        # One alone is judged against a provider known to answer.
        self.down = {"Hub Movies": cloudstream.BridgeError("gone")}
        self.health.check([self.other])
        self.health.check([self.site], [self.site, self.other])
        self.assertTrue(self.site.is_offline)

    def test_provider_that_wants_an_account(self):
        self.down["Hub Movies"] = cloudstream.BridgeError("Not logged in. Open the extension settings.")
        self.health.check([self.site, self.other])
        self.assertEqual(self.health.state(self.site)["status"], "setup")
        self.assertEqual(self.listed(), {"Other Site"})

    def test_verdicts_age_and_end_with_an_update(self):
        self.down["Hub Movies"] = cloudstream.BridgeError("gone")
        self.health.check([self.site, self.other])
        self.assertFalse(self.health.is_due(self.site))
        entry = self.health._verdicts()[self.site.id]
        entry["checked_at"] -= self.health.RECHECK_SECONDS["offline"] + 60
        self.assertTrue(self.health.is_due(self.site))
        self.assertTrue(self.site.is_offline)
        entry["checked_at"] -= self.health.STALE_SECONDS
        self.assertFalse(self.site.is_offline)
        entry["checked_at"] = time.time()
        self.assertTrue(self.site.is_offline)
        self.site.version = "4"
        self.assertFalse(self.site.is_offline)

    def test_plugin_marked_as_down_by_its_repository(self):
        plugin = {"internal_name": "HubMovies", "name": "Hub", "url": "x", "version": 3, "status": 0,
                  "repo_url": "https://r.example/repo.json"}
        cloudstream._save_repositories([{"url": plugin["repo_url"], "name": "R", "plugins": [plugin]}])
        cloudstream._save_installed({"k": cloudstream._installed_entry(plugin, "k", 3, "HubMovies.jar", ""),
                                     "o": {"file": "Other.jar"}})
        self.health._DOWN_FILES = (0.0, frozenset())
        self.assertTrue(self.health.state(self.site)["by_author"])
        self.assertTrue(self.site.is_offline)
        self.health.check([self.site])  # it answers all the same
        self.assertFalse(self.site.is_offline)

    def test_error_text_is_one_readable_line(self):
        text = cloudstream._error_text("Marker not found: \x89PNG\r\n\x1a\n\ufffd\x00\x00IHDR" + "x" * 900)
        self.assertTrue(text.startswith("Marker not found: PNG IHDR"))
        self.assertTrue(text.isprintable())
        self.assertLessEqual(len(text), 301)


def _bridge_ready():
    java = cloudstream._java_binary()
    lib = cloudstream._bridge_lib_dir()
    jar = BRIDGE_DIR / "testplugin/build/libs/testplugin.jar"
    return java, lib, jar if jar.is_file() else None


def _bridge_outdated():
    """The bridge built in this checkout is older than its source."""
    lib = cloudstream._bridge_lib_dir()
    if not lib or BRIDGE_DIR not in Path(lib).parents:
        return False
    built = (Path(lib) / "popcornbox-cloudstream-bridge.jar").stat().st_mtime
    return any(f.stat().st_mtime > built for f in (BRIDGE_DIR / "src").rglob("*.kt"))


@unittest.skipUnless(all(_bridge_ready()), "needs Java, a built bridge and the test plugin jar")
@unittest.skipIf(_bridge_outdated(), "cloudstream-bridge/build is older than its source: build it again")
class BridgeIntegrationTest(unittest.TestCase):
    """The real bridge with the offline test plugin, installed from a local repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(database, "DB_FILE", Path(self.tmp.name) / "data.json"),
            patch.object(database, "BASE_DIR", Path(self.tmp.name)),
            patch.object(custom_plugins, "is_sandbox_available", return_value=False),
        ]
        for p in self.patches:
            p.start()
        database._json_cache = None
        database._json_cache_valid = False
        cloudstream._PROVIDERS = None
        cloudstream._HANDLES.clear()
        cloudstream._LOAD_CACHE.clear()
        cloudstream._MAIN_CACHE.clear()
        cloudstream._ROWS = None

    def tearDown(self):
        cloudstream.shutdown_bridge()
        cloudstream._ROWS = None
        cloudstream._PROVIDERS = None
        cloudstream._HANDLES.clear()
        for p in reversed(self.patches):
            p.stop()
        database._json_cache = None
        database._json_cache_valid = False
        self.tmp.cleanup()

    def test_install_browse_and_stream(self):
        _java, _lib, jar = _bridge_ready()
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        shutil.copy(jar, repo / "PopcornBoxTest.jar")
        sha = hashlib.sha256((repo / "PopcornBoxTest.jar").read_bytes()).hexdigest()
        (repo / "repo.json").write_text(json.dumps({"name": "Local", "pluginLists": ["plugins.json"]}))
        (repo / "plugins.json").write_text(json.dumps([{"internalName": "PopcornBoxTest", "url": "PopcornBoxTest.jar",
                                                        "version": 1, "fileHash": f"sha256-{sha}"}]))
        cloudstream.add_repository(str(repo))
        done, failed = cloudstream.install_plugins(cloudstream.repository_plugins())
        self.assertEqual((done, failed), (["PopcornBoxTest"], {}))
        scraper = next(s for s in cloudstream.get_scrapers() if s.id == "cloudstream.popcornboxtest")
        items = scraper.get_catalog_items("0")
        self.assertEqual([i["title"] for i in items], ["Big Buck Bunny", "Sintel"])
        streams = custom_plugins.execute_custom_scraper(scraper, imdb_id="tt1727587", media_type="movie",
                                                        title="Sintel", year="2010", timeout=40)
        self.assertEqual(sorted(s["quality"] for s in streams), ["1080p", "720p"])
        cloudstream.uninstall_plugins(list(cloudstream.get_installed()))
        self.assertEqual(cloudstream.list_providers(), [])
        self.assertFalse(cloudstream._BRIDGE.alive())

    def _install_test_plugin(self):
        _java, _lib, jar = _bridge_ready()
        dst = cloudstream.plugins_dir() / "PopcornBoxTest.jar"
        dst.parent.mkdir(parents=True, exist_ok=True)
        cloudstream.bridge_call("convert", {"src": str(jar), "dst": str(dst)})
        cloudstream.reload_plugins()
        return next(s for s in cloudstream.get_scrapers() if s.id == "cloudstream.popcornboxtest")

    def test_rows_link_cache_and_provider_timeout(self):
        scraper = self._install_test_plugin()
        self.assertEqual([c["title"] for c in scraper.get_catalog_items("2")], ["Big Buck Bunny", "Sintel", "Test Series"])
        rows = [s["name"] for s in scraper.catalog_sections if not s.get("search_only")]
        self.assertEqual(rows, ["Movies", "Series", "Trending", "Classics"])
        self.assertEqual([c["title"] for c in scraper.get_catalog_items("2.1")], ["Test Series"])

        params = {"provider": "PopcornBox Test", "data": "https://example.invalid/movie/sintel|play"}
        first = cloudstream.bridge_call("links", params)
        again = cloudstream.bridge_call("links", params)
        self.assertNotIn("cached", first)
        self.assertTrue(again["cached"])
        self.assertEqual([l["url"] for l in again["links"]], [l["url"] for l in first["links"]])
        self.assertNotIn("cached", cloudstream.bridge_call("links", dict(params, fresh=True)))

        # The provider's own 2 s limit cuts a slow mirror; what was found is kept.
        started = time.time()
        slow = cloudstream.bridge_call("links", {"provider": "PopcornBox Test", "data": "slow|x", "links_timeout_ms": 20_000})
        self.assertLess(time.time() - started, 8.0)
        self.assertEqual([l["name"] for l in slow["links"]], ["Fast"])
        self.assertFalse(slow["complete"])

    @unittest.skipUnless(UI_JAR.is_file(), "needs the UI test plugin jar")
    def test_updated_jar_replaces_the_loaded_one(self):
        """An update puts another jar at the same path while the bridge runs: no class of the old one may stay."""
        _java, _lib, jar = _bridge_ready()
        dst = cloudstream.plugins_dir() / "Same.jar"
        dst.parent.mkdir(parents=True, exist_ok=True)
        for source, name in ((jar, "PopcornBox Test"), (UI_JAR, "PopcornBox UI Test"), (jar, "PopcornBox Test")):
            cloudstream.bridge_call("convert", {"src": str(source), "dst": str(dst)})
            loaded = cloudstream.bridge_call("load_plugins", {"dir": str(cloudstream.plugins_dir())})
            self.assertEqual((loaded["errors"], [p["name"] for p in loaded["providers"]]), ([], [name]))

    def test_a_host_that_keeps_hanging_is_skipped(self):
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/hang":
                    release.wait(30)
                    return
                self.send_response(429 if self.path == "/busy" else 200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        port = server.server_address[1]
        self._install_test_plugin()

        def get(host, path, seconds=20):
            query = {"provider": "PopcornBox Test", "query": f"get:http://{host}:{port}{path}", "page": 1}
            started = time.time()
            try:
                body = cloudstream.bridge_call("search", query, timeout=seconds)["items"][0]["name"]
            except cloudstream.BridgeError as e:
                body = str(e)
            return body, time.time() - started

        def hang_three(answering):
            threads = [threading.Thread(target=get, args=("127.0.0.1", "/hang", 6)) for _ in range(3)]
            for t in threads:
                t.start()
            time.sleep(1)
            if answering:
                self.assertEqual(get("localhost", "/")[0], "ok")
            for t in threads:
                t.join()
            time.sleep(0.5)

        hang_three(answering=False)  # nothing else answered: the network may be down
        self.assertEqual(get("127.0.0.1", "/busy")[0], "ok")  # an error page is an answer too
        hang_three(answering=True)
        body, seconds = get("127.0.0.1", "/")
        self.assertIn("skipped for now", body)
        self.assertLess(seconds, 1.0)
        self.assertEqual(get("localhost", "/")[0], "ok")  # other hosts are asked as before

    def test_cookies_are_kept_between_requests_and_runs(self):
        import http.server
        import threading as th

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = (self.headers.get("Cookie") or "-").encode()
                self.send_response(200)
                if not self.headers.get("Cookie"):
                    self.send_header("Set-Cookie", "sess=abc; Max-Age=3600; Path=/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        th.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        self._install_test_plugin()
        query = {"provider": "PopcornBox Test", "query": f"cookie-test:{url}", "page": 1}
        echoed = cloudstream.bridge_call("search", query)["items"][0]["name"]
        # The site's cookie came back, and the plugin's own Cookie header was kept.
        self.assertEqual(sorted(p.strip() for p in echoed.split(";")), ["mine=1", "sess=abc"])
        time.sleep(3)  # written to disk
        cloudstream.shutdown_bridge()
        echoed = cloudstream.bridge_call("search", query)["items"][0]["name"]
        self.assertIn("sess=abc", echoed)

    @unittest.skipUnless(UI_JAR.is_file(), "needs the UI test plugin jar")
    def test_plugin_with_android_settings_screen(self):
        """Its settings screen uses classes the host lacks: installed with warnings, and it browses and plays."""
        dst = cloudstream.plugins_dir() / "PopcornBoxUiTest.jar"
        dst.parent.mkdir(parents=True, exist_ok=True)
        report = cloudstream.bridge_call("convert", {"src": str(UI_JAR), "dst": str(dst)})
        self.assertTrue(report["compatible"])
        self.assertEqual(report["missing"], [])
        self.assertTrue(any("androidx.fragment.app.Fragment" in w for w in report["warnings"]))
        self.assertTrue(any("SettingsIcons" in w for w in report["warnings"]))
        loaded = cloudstream.bridge_call("load_plugins", {"dir": str(cloudstream.plugins_dir())})
        self.assertEqual(loaded["errors"], [])
        self.assertEqual([p["name"] for p in loaded["providers"]], ["PopcornBox UI Test"])
        links = cloudstream.bridge_call("links", {"provider": "PopcornBox UI Test", "data": "x|play"})
        self.assertEqual([l["url"] for l in links["links"]], ["https://cdn.ui.example.invalid/ed.mp4"])


if __name__ == "__main__":
    unittest.main()
