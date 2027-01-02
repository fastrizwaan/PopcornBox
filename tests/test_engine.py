"""The engine without GTK: a real engine_server process in which "gi" and
"mpv" cannot be imported, asked over HTTP like an interface would.

The addon and the plugin repositories are local. The Nuvio test needs Deno,
the CloudStream one Java and a built bridge; without them they are skipped."""

import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_PLUGIN = ROOT / "cloudstream-bridge/testplugin/build/libs/testplugin.jar"

START = """
import sys
class NoGtk:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("gi", "mpv"):
            raise ImportError(f"{name} is not there")
sys.meta_path.insert(0, NoGtk())
sys.path.insert(0, sys.argv.pop(1))
from src.engine_server import main
main()
"""

FILM = {"id": "tt1254207", "type": "movie", "name": "Big Buck Bunny", "releaseInfo": "2008", "genres": ["Animation"]}
SHOW = {"id": "tt9000001", "type": "series", "name": "Local Show", "releaseInfo": "2015", "videos": [
    {"id": f"tt9000001:1:{n}", "season": 1, "episode": n, "title": f"Part {n}", "released": "2015-01-01T00:00:00.000Z"}
    for n in (1, 2)]}
SCRAPER = """
async function getStreams(tmdbId, mediaType, season, episode) {
  return [{ name: "Test 720p", title: "Big Buck Bunny 2008 720p", url: "https://cdn.example/nuvio.mp4", quality: "720p" }];
}
module.exports = { getStreams };
"""
ANSWERS = {
    "/addon/manifest.json": {
        "id": "test.addon", "name": "Test Addon", "version": "1.0.0", "description": "", "types": ["movie", "series"],
        "resources": ["catalog", "meta", "stream", "subtitles"], "idPrefixes": ["tt"],
        "catalogs": [{"type": "movie", "id": "films", "name": "Films", "extra": [{"name": "search"}]}]},
    "/addon/catalog/movie/films.json": {"metas": [FILM]},
    "/addon/meta/movie/tt1254207.json": {"meta": dict(FILM, description="A rabbit.")},
    "/addon/stream/movie/tt1254207.json": {"streams": [
        {"name": "Test\n720p", "title": "Big Buck Bunny 2008 720p", "url": "https://cdn.example/720.mp4"},
        {"name": "Test\n1080p", "title": "Big Buck Bunny 2008 1080p", "url": "https://cdn.example/1080.mp4"}]},
    "/addon/meta/series/tt9000001.json": {"meta": SHOW},
    "/addon/stream/series/tt9000001:1:2.json": {"streams": [
        {"name": "Test\n1080p", "title": "Local Show S01E02 1080p", "url": "https://cdn.example/s01e02.mp4"}]},
    "/addon/subtitles/movie/tt1254207.json": {"subtitles": [
        {"id": "1", "lang": "eng", "url": "https://cdn.example/en.srt"}]},
    "/nuvio/manifest.json": {"name": "Test Nuvio", "version": "1.0.0", "scrapers": [
        {"id": "testnuvio", "name": "Test Nuvio", "version": "1.0.0", "filename": "test.js",
         "supportedTypes": ["movie", "tv"], "enabled": True}]},
    "/nuvio/test.js": SCRAPER,
}


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urllib.parse.unquote(self.path.split("?")[0])
        answer = ANSWERS.get(path)
        if answer is None and path.startswith("/addon/catalog/movie/films/search="):
            answer = {"metas": [FILM] if "bunny" in path.lower() else []}
        body = (answer if isinstance(answer, str) else json.dumps(answer or {})).encode()
        self.send_response(404 if answer is None else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class EngineServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.site.server_close)
        cls.addClassCleanup(cls.site.shutdown)
        cls.base = f"http://127.0.0.1:{cls.site.server_address[1]}"
        home = Path(cls.tmp.name) / "home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "POPCORN_TEST"}
        env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
        cls.log = open(Path(cls.tmp.name) / "log", "w+")
        cls.addClassCleanup(cls.log.close)
        cls.process = subprocess.Popen(
            [sys.executable, "-c", START, str(ROOT), "--data", f"{cls.tmp.name}/data", "--cache", f"{cls.tmp.name}/cache"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=cls.log, text=True, env=env)
        cls.addClassCleanup(cls._stop)
        line = cls.process.stdout.readline()
        if not line:
            cls.log.seek(0)
            raise AssertionError("the engine did not start: " + cls.log.read()[-3000:])
        cls.hello = json.loads(line)
        cls.home = home

    @classmethod
    def _stop(cls):
        cls.process.stdin.close()
        try:
            cls.process.wait(timeout=15)
        finally:
            cls.process.kill()
            cls.process.wait()
            cls.process.stdout.close()

    def ask(self, body, token=None, host=None, path="/v1/call"):
        connection = http.client.HTTPConnection("127.0.0.1", self.hello["port"], timeout=90)
        self.addCleanup(connection.close)
        headers = {"Authorization": f"Bearer {token or self.hello['token']}"}
        if host:
            headers["Host"] = host
        connection.request("POST", path, body, headers)
        answer = connection.getresponse()
        text = answer.read()
        return answer.status, json.loads(text) if text else None

    def call(self, method, **params):
        status, answer = self.ask(json.dumps({"method": method, "params": params}))
        self.assertEqual(status, 200)
        self.assertTrue(answer["ok"], answer)
        return answer["result"]

    def refused(self, method, **params):
        answer = self.ask(json.dumps({"method": method, "params": params}))[1]
        self.assertFalse(answer["ok"], answer)
        return answer["error"]

    def add_addon(self):
        url = f"{self.base}/addon/manifest.json"
        self.call("addons.add", url=f"{self.base}/addon")
        self.addCleanup(self.call, "addons.remove", manifest_url=url)
        return url

    def streams(self, **params):
        job = self.call("streams.start", **params)["job"]
        version, streams, deadline = 0, [], time.monotonic() + 80
        while time.monotonic() < deadline:
            news = self.call("streams.poll", job=job, version=version, wait=10)
            version = news["version"]
            if news["streams"] is not None:
                streams = news["streams"]
            if news["complete"]:
                self.assertIsNone(news["error"])
                return streams
        self.fail("the search did not end")

    def test_only_the_interface_with_the_token_is_answered(self):
        body = json.dumps({"method": "status"})
        self.assertEqual(self.ask(body)[0], 200)
        self.assertEqual(self.ask(body, token="wrong")[0], 401)
        self.assertEqual(self.ask(body, token="wröng".encode().decode("latin-1"))[0], 401)
        self.assertEqual(self.ask(body, host="evil.example")[0], 403)
        self.assertEqual(self.ask(body, path="/other")[0], 404)

    def test_bad_requests_are_explained(self):
        self.assertIn("Unknown method", self.refused("nothing.here"))
        self.assertIn("details", self.refused("details"))
        self.assertIn("season", self.refused("streams.start", id="tt0944947", type="series"))
        self.assertIn("Unknown job", self.refused("streams.poll", job="x"))
        self.assertFalse(self.ask("not json")[1]["ok"])

    def test_addon_from_catalog_to_streams(self):
        url = self.add_addon()
        catalog = next(c for c in self.call("catalogs.list", type="movie") if c["manifest_url"] == url)
        items = self.call("catalogs.items", manifest_url=url, catalog_id=catalog["catalog_id"], type="movie")
        self.assertEqual([i["title"] for i in items], ["Big Buck Bunny"])
        found = self.call("search", query="bunny", type="movie", manifest_url=url)
        self.assertEqual([i["id"] for i in found], ["tt1254207"])
        streams = self.streams(id="tt1254207", type="movie", title="Big Buck Bunny", year="2008")
        # Best first: 1080p is the first choice by default.
        self.assertEqual([s["url"] for s in streams], ["https://cdn.example/1080.mp4", "https://cdn.example/720.mp4"])

    def test_details_subtitles_and_an_episode(self):
        self.add_addon()
        film = self.call("details", id="tt1254207", type="movie", title="Big Buck Bunny", year="2008")
        self.assertEqual(film["title"], "Big Buck Bunny")
        subtitles = self.call("subtitles", id="tt1254207", type="movie", title="Big Buck Bunny")
        self.assertIn("https://cdn.example/en.srt", json.dumps(subtitles))
        show = self.call("details", id="tt9000001", type="series", title="Local Show")
        self.assertEqual([(v["season"], v["episode"]) for v in show["videos"]], [(1, 1), (1, 2)])
        streams = self.streams(id="tt9000001", type="series", season=1, episode=2, title="Local Show")
        self.assertEqual([s["url"] for s in streams], ["https://cdn.example/s01e02.mp4"])

    def test_library_and_settings_stay_in_the_given_folder(self):
        self.call("library.add", list="favorites", item={"id": "tt1254207", "title": "Big Buck Bunny", "type": "movie"})
        self.assertEqual([i["id"] for i in self.call("library.list", list="favorites")], ["tt1254207"])
        self.call("library.remove", list="favorites", id="tt1254207")
        self.assertEqual(self.call("library.list", list="favorites"), [])
        self.call("settings.set", key="audio-languages", value="hi,en")
        self.assertEqual(self.call("settings.get")["audio-languages"], "hi,en")
        self.call("settings.set", key="audio-languages", value="")
        self.assertIn("Unknown setting", self.refused("settings.set", key="stremio_auth_key", value="x"))
        self.assertEqual([p for p in self.home.rglob("*") if p.is_file()], [])

    def test_nuvio_plugin_gives_streams(self):
        if not self.call("status")["nuvio"]["available"]:
            self.skipTest("no Deno")
        self.call("nuvio.add", url=f"{self.base}/nuvio/manifest.json")
        self.addCleanup(self.call, "nuvio.remove", manifest_url=f"{self.base}/nuvio/manifest.json")
        listed = self.call("nuvio.list")["providers"]
        self.assertEqual(len(listed), 1)
        self.assertNotIn("code", listed[0])
        streams = self.streams(id="tt1254207", type="movie", title="Big Buck Bunny", year="2008", tmdb_id="10378")
        self.assertIn("https://cdn.example/nuvio.mp4", [s["url"] for s in streams])

    def test_cloudstream_plugin_from_repository_to_streams(self):
        if not (self.call("status")["cloudstream"]["available"] and TEST_PLUGIN.is_file()):
            self.skipTest("no Java, bridge or test plugin")
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        shutil.copy(TEST_PLUGIN, repo / "PopcornBoxTest.jar")
        digest = hashlib.sha256(TEST_PLUGIN.read_bytes()).hexdigest()
        (repo / "repo.json").write_text(json.dumps({"name": "Local", "pluginLists": ["plugins.json"]}))
        (repo / "plugins.json").write_text(json.dumps([
            {"internalName": "PopcornBoxTest", "url": "PopcornBoxTest.jar", "version": 1, "fileHash": f"sha256-{digest}"}]))
        self.call("cloudstream.add", url=str(repo))
        self.assertEqual(self.call("cloudstream.install", names=["PopcornBoxTest"]),
                         {"installed": ["PopcornBoxTest"], "failed": {}})
        rows = [c for c in self.call("catalogs.list", type="movie") if "cloudstream" in c["manifest_url"]]
        row = next(c for c in rows if "Movies" in c["display_name"])
        items = self.call("catalogs.items", manifest_url=row["manifest_url"], catalog_id=row["catalog_id"], type="movie")
        self.assertEqual([i["title"] for i in items], ["Big Buck Bunny", "Sintel"])
        sintel = items[1]
        self.assertEqual(self.call("details", id=sintel["id"], type="movie", title="Sintel")["title"], "Sintel")
        streams = self.streams(id=sintel["id"], type="movie", title="Sintel", year="2010",
                               catalog_plugin_id=sintel.get("catalog_plugin_id"))
        self.assertEqual(sorted(s["quality"] for s in streams), ["1080p", "720p"])


if __name__ == "__main__":
    unittest.main()
