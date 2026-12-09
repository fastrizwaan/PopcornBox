import unittest
import tempfile
import os
import sys
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    import subprocess
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

from src import database
from src import plugins
from src import api


class TestNuvioPlugins(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_file = Path(self.temp_dir.name) / "test_data.json"
        self.patcher_db = patch.object(database, "DB_FILE", self.db_file)
        self.patcher_db.start()
        database._json_cache = None
        database._json_cache_valid = False

    def tearDown(self):
        database._json_cache = None
        database._json_cache_valid = False
        self.patcher_db.stop()
        self.temp_dir.cleanup()

    def test_normalize_manifest_url(self):
        self.assertEqual(
            plugins.normalize_manifest_url("https://github.com/D3adlyRocket/All-in-One-Nuvio"),
            "https://raw.githubusercontent.com/D3adlyRocket/All-in-One-Nuvio/refs/heads/main/manifest.json",
        )
        self.assertEqual(
            plugins.normalize_manifest_url("https://github.com/user/repo/blob/main/manifest.json"),
            "https://raw.githubusercontent.com/user/repo/main/manifest.json",
        )
        self.assertEqual(
            plugins.normalize_manifest_url("https://example.com/repo"),
            "https://example.com/repo/manifest.json",
        )
        self.assertEqual(
            plugins.normalize_manifest_url("https://example.com/manifest.json"),
            "https://example.com/manifest.json",
        )

    def test_js_runtime_detection(self):
        runtime_cmd = plugins.find_js_runtime()
        if runtime_cmd is None:
            self.skipTest("Sandbox-capable Deno is not installed")
        self.assertTrue(len(runtime_cmd) >= 1)
        # Runner bundle path should exist
        bundle_path = plugins.get_runner_bundle_path()
        self.assertTrue(os.path.exists(bundle_path), f"Bundle not found at {bundle_path}")

    def test_repository_lifecycle_and_db(self):
        manifest_url = "https://example.com/test-repo/manifest.json"
        repo_data = {
            "manifest_url": manifest_url,
            "name": "Test Repo",
            "version": "1.0.0",
            "description": "A test repository",
            "scraper_count": 1,
        }
        scraper_data = [{
            "id": f"{manifest_url}:test-scraper",
            "raw_id": "test-scraper",
            "repository_url": manifest_url,
            "name": "Test Scraper",
            "description": "Scrapes test streams",
            "version": "1.0.0",
            "filename": "test.js",
            "supported_types": ["movie", "tv"],
            "enabled": True,
            "code": "async function getStreams() { return []; }; module.exports = { getStreams };",
        }]

        # Save repository and scraper
        database.save_plugin_repository(repo_data)
        database.save_plugin_scrapers(scraper_data)

        # Verify retrieval
        repos = plugins.get_installed_repositories()
        self.assertEqual(len(repos), 1)
        self.assertEqual(repos[0]["name"], "Test Repo")

        scrapers = plugins.get_all_scrapers()
        self.assertEqual(len(scrapers), 1)
        self.assertEqual(scrapers[0]["name"], "Test Scraper")
        self.assertTrue(scrapers[0]["enabled"])

        # Test toggle
        plugins.toggle_scraper(scrapers[0]["id"], False)
        scrapers = plugins.get_all_scrapers()
        self.assertFalse(scrapers[0]["enabled"])

        plugins.toggle_scraper(scrapers[0]["id"], True)
        scrapers = plugins.get_all_scrapers()
        self.assertTrue(scrapers[0]["enabled"])

        # Test remove repository
        plugins.remove_repository(manifest_url)
        self.assertEqual(len(plugins.get_installed_repositories()), 0)
        self.assertEqual(len(plugins.get_all_scrapers()), 0)

    @unittest.skipUnless(plugins.is_runtime_available(), "Sandbox-capable Deno is not installed")
    def test_execute_scraper_and_stream_formatting(self):
        js_code = """
        async function getStreams(tmdbId, mediaType, season, episode) {
            return [
                {
                    name: "Alpha Provider",
                    title: "The Matrix 1080p Bluray",
                    url: "https://stream.example.com/matrix.mp4",
                    quality: "1080p",
                    size: "2.1 GB",
                    headers: {
                        "Referer": "https://stream.example.com/",
                        "User-Agent": "CustomAgent/1.0"
                    }
                }
            ];
        }
        module.exports = { getStreams };
        """
        scraper = {
            "id": "repo:alpha",
            "raw_id": "alpha",
            "name": "Alpha Provider",
            "repository_url": "https://example.com/repo/manifest.json",
            "supported_types": ["movie"],
            "enabled": True,
            "code": js_code,
        }

        streams = plugins.execute_scraper(scraper, tmdb_id=603, media_type="movie")
        self.assertEqual(len(streams), 1)
        s = streams[0]
        self.assertEqual(s["url"], "https://stream.example.com/matrix.mp4")
        self.assertEqual(s["quality"], "1080p")
        self.assertTrue(s["is_nuvio_plugin"])
        self.assertEqual(s["addon_name"], "Alpha Provider")
        self.assertIn("Referer", s["headers"])
        self.assertEqual(s["headers"]["Referer"], "https://stream.example.com/")
        self.assertIn("proxyHeaders", s["behaviorHints"])

    def test_global_plugin_toggle(self):
        plugins.set_plugins_enabled(True)
        self.assertTrue(plugins.is_plugins_enabled())

        plugins.set_plugins_enabled(False)
        self.assertFalse(plugins.is_plugins_enabled())

        plugins.set_plugins_enabled(True)
        self.assertTrue(plugins.is_plugins_enabled())

    def test_has_stream_addons_with_plugins(self):
        manifest_url = "https://example.com/repo/manifest.json"
        scraper_data = [{
            "id": f"{manifest_url}:beta",
            "raw_id": "beta",
            "repository_url": manifest_url,
            "name": "Beta Provider",
            "supported_types": ["movie"],
            "enabled": True,
            "code": "async function getStreams() { return []; } module.exports = { getStreams };",
        }]
        database.save_plugin_scrapers(scraper_data)

        # Plugins enabled
        plugins.set_plugins_enabled(True)
        self.assertTrue(api.has_stream_addons("movie"))

        # Plugins disabled. Custom drop-in plugins are a separate stream
        # source, so isolate them from this check.
        plugins.set_plugins_enabled(False)
        from src import custom_plugins
        with patch.object(api, "get_stream_addons", return_value=[]), \
             patch.object(custom_plugins, "is_custom_plugins_enabled", return_value=False):
            self.assertFalse(api.has_stream_addons("movie"))

        plugins.set_plugins_enabled(True)

    def test_resolve_scraper_allowed_hosts(self):
        # 1. Unconstrained scraper (no declared hosts)
        scraper_dynamic = {
            "id": "repo:dynamic",
            "name": "Dynamic Scraper",
            "repository_url": "https://example.com/repo/manifest.json",
        }
        self.assertIsNone(plugins.resolve_scraper_allowed_hosts(scraper_dynamic))

        # 2. Scraper with declared hosts in manifest metadata
        scraper_scoped = {
            "id": "repo:scoped",
            "name": "Scoped Scraper",
            "repository_url": "https://custom.repo.org/manifest.json",
            "allowed_hosts": ["video.provider.net", "api.provider.net"],
        }
        resolved = plugins.resolve_scraper_allowed_hosts(scraper_scoped)
        self.assertIsNotNone(resolved)
        self.assertIn("api.themoviedb.org", resolved)
        self.assertIn("custom.repo.org", resolved)
        self.assertIn("video.provider.net", resolved)
        self.assertIn("api.provider.net", resolved)

        # 3. User setting override
        plugins.save_scraper_settings("repo:custom", {"allowed_hosts": ["override.host.com"]})
        scraper_custom = {
            "id": "repo:custom",
            "name": "Custom Settings Scraper",
            "repository_url": "https://example.com/manifest.json",
        }
        custom_resolved = plugins.resolve_scraper_allowed_hosts(scraper_custom)
        self.assertIsNotNone(custom_resolved)
        self.assertIn("override.host.com", custom_resolved)

    def test_build_scraper_command_scoping(self):
        mock_deno_cmd = ["/app/bin/deno", "run", "--no-config", "--no-prompt", "--allow-net", "/app/runner.js"]
        with patch.object(plugins, "find_js_runtime", return_value=mock_deno_cmd):
            # Dynamic scraper -> preserves --allow-net
            scraper_dynamic = {"id": "repo:dyn", "name": "Dyn"}
            cmd_dynamic = plugins.build_scraper_command(scraper_dynamic)
            self.assertIn("--allow-net", cmd_dynamic)
            self.assertIn("--no-prompt", cmd_dynamic)

            # Scoped scraper -> replaces --allow-net with host allow-list
            scraper_scoped = {
                "id": "repo:scoped",
                "name": "Scoped",
                "repository_url": "https://repo.org/manifest.json",
                "allowed_hosts": ["stream.org"],
            }
            cmd_scoped = plugins.build_scraper_command(scraper_scoped)
            self.assertNotIn("--allow-net", cmd_scoped)
            self.assertTrue(any(arg.startswith("--allow-net=") for arg in cmd_scoped))
            self.assertTrue(any("stream.org" in arg for arg in cmd_scoped))
            self.assertTrue(any("api.themoviedb.org" in arg for arg in cmd_scoped))
            self.assertIn("--no-prompt", cmd_scoped)

    def test_scrapers_cannot_reach_loopback(self):
        mock_deno_cmd = ["/app/bin/deno", "run", "--no-config", "--no-prompt", "--allow-net", "/app/runner.js"]
        with patch.object(plugins, "find_js_runtime", return_value=mock_deno_cmd), \
                patch("src.doh.get_doh_env", return_value={}):
            for scraper in ({"id": "repo:dyn", "name": "Dyn"},
                            {"id": "repo:s", "name": "S", "allowed_hosts": ["localhost", "stream.org"]}):
                cmd = plugins.build_scraper_command(scraper)
                deny = [a for a in cmd if a.startswith("--deny-net=")]
                self.assertEqual(len(deny), 1, cmd)
                for host in ("127.0.0.1", "localhost", "[::1]"):
                    self.assertIn(host, deny[0].split("=", 1)[1].split(","))
                self.assertEqual(cmd[-1], "/app/runner.js")

    def test_doh_proxy_hop_stays_reachable_for_scrapers(self):
        # Deno applies --deny-net to the proxy connection too, so with the
        # DoH proxy active only the app's own stream-server ports are denied.
        from src import local_server
        mock_deno_cmd = ["/app/bin/deno", "run", "--no-config", "--no-prompt", "--allow-net", "/app/runner.js"]
        doh_env = {"HTTP_PROXY": "http://127.0.0.1:41000"}
        with patch.object(plugins, "find_js_runtime", return_value=mock_deno_cmd), \
                patch("src.doh.get_doh_env", return_value=doh_env), \
                patch.object(local_server, "_active_ports", {41001, 41002}):
            cmd = plugins.build_scraper_command({"id": "repo:dyn", "name": "Dyn"})
        deny = next(a for a in cmd if a.startswith("--deny-net=")).split("=", 1)[1].split(",")
        self.assertIn("127.0.0.1:41001", deny)
        self.assertIn("127.0.0.1:41002", deny)
        self.assertIn("localhost", deny)
        self.assertIn("[::1]", deny)
        self.assertNotIn("127.0.0.1", deny)
        self.assertFalse(any(d.endswith(":41000") for d in deny))

    def test_nuvio_desktop_content_id_and_media_type_parity(self):
        self.assertEqual(plugins.plugin_content_id("tmdb:1421:1:1", 1, 1), "1421")
        self.assertEqual(plugins.plugin_content_id("tmdb/999/1/2", 1, 2), "999")
        self.assertEqual(plugins.plugin_content_id("tt2575988:5:8", 5, 8), "tt2575988")
        self.assertEqual(plugins.js_plugin_media_type("tv", ["movie", "series"], 1, 1), "series")
        self.assertEqual(plugins.js_plugin_media_type("tv", ["movie", "tv"], 1, 1), "tv")
        self.assertEqual(plugins.js_plugin_media_type("tv", ["series"], None, None), "tv")
        self.assertEqual(plugins.js_plugin_media_type("movie", ["movie", "series"], None, None), "movie")

        scraper = {
            "id": "repo:series_scraper",
            "name": "SeriesScraper",
            "supported_types": ["movie", "series"],
            "code": "module.exports = { getStreams: async () => [] };",
        }
        captured = {}
        proc = MagicMock()
        proc.returncode = 0
        proc.poll.return_value = 0

        def _fake_comm(input_data, timeout=None):
            captured["payload"] = json.loads(input_data)
            return ("[]", "")

        proc.communicate.side_effect = _fake_comm
        with patch.object(plugins, "build_scraper_command", return_value=["deno", "run", "runner.js"]), \
             patch("subprocess.Popen", return_value=proc):
            plugins.execute_scraper(scraper, "tmdb:1421:1:2", "tv", season=1, episode=2)
        self.assertEqual(captured["payload"]["tmdbId"], "1421")
        self.assertEqual(captured["payload"]["mediaType"], "series")

    def test_runner_strips_leading_shebang(self):
        runtime_cmd = plugins.find_js_runtime()
        if runtime_cmd is None:
            bundle_path = Path("src/nuvio_runner.bundle.js")
            self.assertIn("cleanedCode", bundle_path.read_text())
            return

        scraper = {
            "id": "repo:shebang_scraper",
            "name": "ShebangScraper",
            "supported_types": ["movie"],
            "code": (
                "#!/usr/bin/env node\n"
                "async function getStreams(tmdbId, mediaType) {\n"
                "  return [{ name: 'ShebangTest', title: 'Test 1080p', url: 'https://cdn.example.com/' + tmdbId + '.mp4' }];\n"
                "}\n"
                "module.exports = { getStreams };\n"
            ),
        }
        streams = plugins.execute_scraper(scraper, "603", "movie", timeout=10)
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]["url"], "https://cdn.example.com/603.mp4")

    def test_discards_unquoted_mismatched_selected_result(self):
        scraper = {
            "id": "repo:castle_mock",
            "name": "Castle",
            "supported_types": ["movie", "series"],
            "code": "module.exports = { getStreams: async () => [] };",
        }
        proc = MagicMock()
        proc.returncode = 0
        proc.poll.return_value = 0
        proc.communicate.return_value = (
            "[Castle] Using first result: Dexter: Resurrection (id: 10270796681198818)\n"
            '[{"name": "Castle - 1080P", "title": "Dexter\'s Laboratory S01E01", "url": "https://cdn.example.com/dexter.m3u8"}]\n',
            "",
        )
        with patch.object(plugins, "build_scraper_command", return_value=["deno", "run", "runner.js"]), \
             patch("subprocess.Popen", return_value=proc):
            streams = plugins.execute_scraper(
                scraper, "4229", "tv", season=1, episode=1, expected_title="Dexter's Laboratory"
            )
        self.assertEqual(streams, [])


    def test_refresh_due_repositories_uses_six_hour_interval(self):
        import time as _time
        now = _time.time()
        fresh = {"manifest_url": "https://example.com/fresh/manifest.json", "last_updated": now - 60}
        stale = {"manifest_url": "https://example.com/stale/manifest.json", "last_updated": now - 7 * 3600}
        never = {"manifest_url": "https://example.com/never/manifest.json"}
        self.assertFalse(plugins.is_repository_refresh_due(fresh, now))
        self.assertTrue(plugins.is_repository_refresh_due(stale, now))
        self.assertTrue(plugins.is_repository_refresh_due(never, now))

        with patch.object(plugins, "is_plugins_enabled", return_value=True), \
             patch.object(plugins, "get_installed_repositories", return_value=[fresh, stale, never]), \
             patch.object(plugins, "refresh_repository", return_value=(True, "ok", {})) as refresh:
            self.assertEqual(plugins.refresh_due_repositories(), 2)
        self.assertEqual(
            [c.args[0] for c in refresh.call_args_list],
            [stale["manifest_url"], never["manifest_url"]],
        )

        with patch.object(plugins, "is_plugins_enabled", return_value=False), \
             patch.object(plugins, "refresh_repository") as refresh:
            self.assertEqual(plugins.refresh_due_repositories(), 0)
        refresh.assert_not_called()

    def test_einthusan_asset_filename_and_id_queried_nuvio_matching(self):
        from src import stream_matching as sm
        self.assertTrue(sm.is_opaque_identifier("D0449.mp4"))
        self.assertFalse(sm.is_opaque_identifier("M3GAN.mkv"))

    def test_mixdrop_random_file_code_is_not_another_title(self):
        from src import stream_matching as sm
        for code in ("1nn94nq0ikqgp9l.mp4", "4ddvmdn4bmv4pw.mp4", "gjj0kjnmie4gmv.mp4", "vkk7z3p7sq8dr6z.mp4"):
            self.assertTrue(sm.is_opaque_identifier(code), code)
        for name in ("Sukumari2026.mp4", "Interstellar.2014.mkv", "Spider-Man.mkv", "Mission.Impossible.2.mkv"):
            self.assertFalse(sm.is_opaque_identifier(name), name)
        stream = {
            "name": "BollyFlix 480p (MixDrop)",
            "title": "BollyFlix 480p (MixDrop) 480",
            "url": "https://nwb9pvzgc3.mxcontent.net/v2/1nn94nq0ikqgp9l.mp4?s=x&e=1",
            "addon_name": "BollyFlix",
            "addon_names": ["BollyFlix"],
            "is_custom_plugin": True,
            "id_lookup": False,
            "behaviorHints": {},
        }
        self.assertNotEqual(sm.strict_stream_title_mismatch(stream, "Oh..! Sukumari"), sm.MATCH_MISMATCH)
        # A named file for another film is still refused.
        other = dict(stream, url="https://cdn.example/Kantara.2022.1080p.mp4")
        self.assertEqual(sm.strict_stream_title_mismatch(other, "Oh..! Sukumari"), sm.MATCH_MISMATCH)

        einthusan_stream = {
            "name": "Einthusan | 480p | Hindi",
            "title": "🎦 3 Idiots - (2009)\n💎 480p | 🗣️ Hindi\n🎞️ MP4",
            "url": "https://cdn1.einthusan.io/etv/content/D0449.mp4?e=1796469365",
            "addon_name": "Einthustan",
            "is_nuvio_plugin": True,
            "plugin_scraper_tmdb_id": "20453",
        }
        kept, rejected = sm.filter_movie_streams([einthusan_stream], "3 Idiots", "2009", strict=True)
        self.assertEqual(len(kept), 1)
        self.assertEqual(rejected, [])

        dooflix_stream = {
            "name": "DooFlix",
            "title": "DooFlix - Server",
            "url": "https://cdn.example.com/stream.m3u8",
            "addon_name": "DooFlix",
            "is_nuvio_plugin": True,
            "plugin_scraper_tmdb_id": "603",
        }
        wrong_movie_stream = {
            "name": "DooFlix",
            "title": "Wrong Film (2018) 1080p",
            "url": "https://cdn.example.com/wrong.m3u8",
            "addon_name": "DooFlix",
            "is_nuvio_plugin": True,
            "plugin_scraper_tmdb_id": "603",
        }
        kept, rejected = sm.filter_movie_streams(
            [dooflix_stream, wrong_movie_stream], "The Matrix", "1999", strict=True
        )
        self.assertEqual(kept, [dooflix_stream])
        self.assertEqual(rejected, [wrong_movie_stream])
        self.assertEqual(sm.strict_stream_title_mismatch(dooflix_stream, "Breaking Bad"), sm.MATCH_UNKNOWN)

    def test_static_inspect_avoids_false_positive_search_on_graphql_vars(self):
        scraper = {
            "id": "repo:vidnest-anime",
            "name": "VidnestAnime",
            "code": (
                "function mapAnime(title) {\n"
                "  const q = `query ($search: String) { Media(search: $search) { id } }`;\n"
                "  return { query: q, variables: { search: title } };\n"
                "}\n"
                "async function getStreams(tmdbId, mediaType) { return []; }\n"
                "module.exports = { getStreams };\n"
            ),
            "capabilities": {"hasGetStreams": True, "hasSearch": True},
        }
        self.assertFalse(plugins.scraper_has_search(scraper))

    def test_stream_says_hls_recognizes_m3u8_label(self):
        from src.window_playback import _stream_says_hls
        s = {
            "url": "https://planetaryodyssey.xyz/movie/abc",
            "title": "The Matrix (1999)\n1080p | M3U8 | Nova",
        }
        self.assertTrue(_stream_says_hls(s, s["url"]))


if __name__ == "__main__":
    unittest.main()
