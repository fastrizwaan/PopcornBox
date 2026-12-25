"""The opened custom catalog's own plugin is asked first and listed on top."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    (Path(_schema_dir.name) / _schema_path.name).write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

from src import api


class _CatalogPlugin:
    id = "custom.filmjoy"
    name = "Filmjoy"


ADDON = {
    "name": "BigAddon",
    "manifest_url": "https://big.addon/manifest.json",
    "resources": [{"name": "stream", "types": ["movie"]}],
    "types": ["movie"],
    "idPrefixes": ["tt"],
    "enabled": True,
}


class TestCatalogPluginFirst(unittest.TestCase):
    def _run(self, plugin_streams=True, cached_catalog=None, plugin_torrents=False, quality="720p", label="", delay=0, **kwargs):
        events = []
        plugin = _CatalogPlugin()
        saved = {}

        def fake_custom(scraper, imdb_id=None, **kw):
            events.append(("plugin", imdb_id, kw.get("timeout")))
            time.sleep(delay)
            if not plugin_streams:
                return []
            if plugin_torrents:
                return [{"name": "Filmjoy 1080p", "title": "Heart.2026.1080p.WEB", "infoHash": "a" * 40,
                         "seeders": 50, "quality": "1080p", "is_custom_plugin": True,
                         "addon_name": "Filmjoy", "addon_names": ["Filmjoy"]}]
            return [{"name": f"Filmjoy {quality}", "title": f"Heart {quality}{label}", "url": "https://cj.example/v/0a1b2c3d4e5f.m3u8",
                     "is_http": True, "is_custom_plugin": True, "addon_name": "Filmjoy", "addon_names": ["Filmjoy"]}]

        def fake_req(addon, url, **kw):
            events.append(("addon", url))
            return [{"name": "2160p", "title": "Heart.2026.2160p", "url": "https://big.example/v/Heart.2026.2160p.mkv", "is_http": True}]

        def callback(streams, is_cached=False, is_complete=False):
            events.append(("callback", [s.get("addon_names", [""])[0] for s in streams], is_complete))

        def fake_get_cache(key, *a, **k):
            if ":catalog:" in str(key) and cached_catalog is not None:
                return (cached_catalog, 10.0) if k.get("return_age") else cached_catalog
            return (None, None) if k.get("return_age") else None

        with patch("src.api.database.get_addons", return_value=[ADDON]), \
             patch("src.api.database.get_cached_streams", side_effect=fake_get_cache), \
             patch("src.api.database.save_cached_streams", side_effect=lambda key, streams, *a, **k: saved.__setitem__(key, streams)), \
             patch("src.api.database.save_stream_cache_gaps"), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.tmdb_helper.resolve_all_provider_ids", return_value=[]), \
             patch("src.tmdb_helper.resolve_to_tmdb_id", return_value=None), \
             patch("src.api.database.save_cached_streams_full", side_effect=lambda *a, **k: a[3]), \
             patch.object(api, "fetch_items", return_value=[]), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=True), \
             patch("src.custom_plugins.get_enabled_scrapers_for_type", return_value=[plugin]), \
             patch("src.custom_plugins.execute_custom_scraper", side_effect=fake_custom), \
             patch("src.api._request_addon_streams", side_effect=fake_req):
            results = api.get_torrents_streamed("tt7654321", media_type="movie", title="Heart",
                                                force_refresh=kwargs.pop("force_refresh", True),
                                                callback=callback, **kwargs)
        self.saved = saved
        return events, results

    def test_imdb_id_card_from_custom_catalog(self):
        events, results = self._run(catalog_plugin_id="custom.filmjoy")
        kinds = [e[0] for e in events]
        # The plugin runs, and its streams reach the UI, before the addon is asked.
        self.assertEqual(kinds[0], "plugin")
        self.assertLess(kinds.index("callback"), kinds.index("addon"))
        self.assertEqual(events[kinds.index("callback")][1], ["Filmjoy"])
        # Asked once only, and ranked first despite the addon's better quality.
        self.assertEqual(kinds.count("plugin"), 1)
        self.assertEqual(results[0]["addon_names"][0], "Filmjoy")
        self.assertTrue(results[0]["from_opened_catalog"])
        self.assertEqual(len(results), 2)

    def test_catalog_only_asks_just_the_catalog_plugin(self):
        events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, quality="1080p",
                                    label=" English")
        kinds = [e[0] for e in events]
        self.assertEqual(kinds.count("plugin"), 1)
        self.assertNotIn("addon", kinds)
        self.assertEqual([s["addon_names"][0] for s in results], ["Filmjoy"])
        self.assertTrue(all(s.get("catalog_scoped") for s in results))
        # One final callback, complete, with the plugin's streams only.
        self.assertEqual([e for e in events if e[0] == "callback"], [("callback", ["Filmjoy"], True)])
        # Slow site scrapers get the longer time limit, and the result is kept.
        self.assertEqual(events[0][2], api.CATALOG_PLUGIN_TIMEOUT)
        self.assertTrue(any(":catalog:" in k for k in self.saved))

    def test_catalog_only_without_streams_searches_everything(self):
        events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, plugin_streams=False)
        kinds = [e[0] for e in events]
        self.assertIn("addon", kinds)
        self.assertEqual(kinds.count("plugin"), 1)  # not asked again
        self.assertTrue(results)
        self.assertFalse(any(s.get("catalog_scoped") for s in results))

    def test_an_empty_answer_is_not_kept(self):
        """A site that did not answer in time had "no streams" for half an hour."""
        self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, plugin_streams=False)
        self.assertFalse(any(":catalog:" in k for k in self.saved))
        events, _results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, cached_catalog=[],
                                     force_refresh=False)
        self.assertIn("plugin", [e[0] for e in events])  # one saved before is not used

    def test_slow_catalog_does_not_hold_up_the_others(self):
        """Its answer still counts when it comes, and it is not asked again."""
        with patch("src.api_stream_search.CATALOG_ALONE_SECONDS", 0.05):
            events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, quality="1080p",
                                        label=" English", delay=0.5)
        kinds = [e[0] for e in events]
        self.assertIn("addon", kinds)
        self.assertEqual(kinds.count("plugin"), 1)
        self.assertIn("Filmjoy", [s["addon_names"][0] for s in results])

    def test_catalog_only_with_torrents_only_also_gets_direct_links(self):
        """A torrent provider's card (QTX, Torrentflow): its torrents are not
        the whole result, every source is asked for direct links too."""
        events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, plugin_torrents=True)
        kinds = [e[0] for e in events]
        self.assertIn("addon", kinds)
        self.assertEqual(kinds.count("plugin"), 1)  # not asked again
        self.assertTrue(any(s.get("infoHash") for s in results))
        self.assertTrue(any(s.get("is_http") for s in results))
        self.assertFalse(any(s.get("catalog_scoped") for s in results))

    def test_fallback_after_an_empty_catalog_searches_in_provider_sets(self):
        """The catalog had nothing: every source is searched in sets, as in
        any search, not all at once."""
        tiering = {"plan": None, "search": (0, None), "auto": False, "size": 4, "pinned": [],
                   "title_language": "en", "title_key": "tt7654321"}
        events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True,
                                    plugin_streams=False, tiering=tiering)
        self.assertIn("addon", [e[0] for e in events])
        self.assertTrue(tiering.get("plan"))

    def test_catalog_result_alone_leaves_the_sets_unplanned(self):
        tiering = {"plan": None, "search": (0, None), "auto": False, "size": 4, "pinned": [],
                   "title_language": "en", "title_key": "tt7654321"}
        events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, tiering=tiering,
                                    quality="1080p")
        self.assertNotIn("addon", [e[0] for e in events])
        self.assertFalse(tiering.get("plan"))

    def test_a_catalog_without_a_preferred_stream_searches_everything(self):
        """Its 720p links are listed, and other providers are asked for 1080p."""
        events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, label=" English")
        kinds = [e[0] for e in events]
        self.assertIn("addon", kinds)
        self.assertEqual(kinds.count("plugin"), 1)
        self.assertEqual({s["addon_names"][0] for s in results}, {"Filmjoy", "BigAddon"})
        self.assertFalse(any(s.get("catalog_scoped") for s in results))

    def test_a_live_channel_keeps_to_its_own_source(self):
        events, _results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, live_channel=True)
        self.assertNotIn("addon", [e[0] for e in events])

    def test_when_a_catalog_is_enough(self):
        from src import app_prefs, media_languages
        from src.api_stream_search import _catalog_is_enough

        def link(title, quality="1080p"):
            return {"title": title, "quality": quality, "is_http": True, "url": "https://cj.example/a.mkv",
                    "addon_names": ["Filmjoy"]}
        sets = media_languages._build_language_rank_sets(["en", "hi"])
        with patch.object(media_languages, "preferred_audio_rank_sets", return_value=sets), \
                patch.object(app_prefs, "quality_order", return_value=["1080p", "720p", "More", "4K"]):
            for cards, enough in (
                ([link("Heart Hindi")], True),
                ([link("Heart Hindi", "720p")], False),
                ([link("Heart Hindi", "720p"), link("Heart Hindi")], True),
                ([link("Heart Tamil")], True),  # not a chosen language: "More" finds others
                ([link("Direct link")], True),
                ([link("Direct link", "Unknown")], False),
                ([], False),
            ):
                with self.subTest(cards=cards):
                    self.assertIs(_catalog_is_enough(cards), enough)

    def test_a_late_answer_of_the_opened_catalog_ends_the_search(self):
        """No provider set after the running one is asked."""
        from src import app_prefs
        from src.stream_tiers import TierGate
        # Before the others are asked (head start), and while they are.
        for head_start, quality, ends in ((4.0, "1080p", True), (4.0, "720p", False),
                                          (0.0, "1080p", True), (0.0, "720p", False)):
            tiering = {"plan": None, "search": (0, None), "auto": True, "size": 1, "pinned": ["Filmjoy"],
                       "title_language": "ta", "title_key": "tt7654321"}
            with patch("src.api_stream_search.CATALOG_ALONE_SECONDS", 0.05), \
                    patch("src.api_stream_search.CATALOG_FIRST_HEAD_START", head_start), \
                    patch.object(app_prefs, "quality_order", return_value=["1080p", "720p", "More", "4K"]), \
                    patch.object(TierGate, "mark_satisfied", autospec=True) as stopped:
                _events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, quality=quality,
                                            label=" Tamil", delay=0.5, tiering=tiering)
            self.assertIn("Filmjoy", [s["addon_names"][0] for s in results])
            self.assertIs(stopped.called, ends, (head_start, quality))

    def test_torrent_catalog_stays_alone_when_the_setting_is_off(self):
        from src import app_prefs
        real_get = app_prefs.get
        off = lambda key: False if key == "streams_direct_for_torrent_catalogs" else real_get(key)
        with patch.object(app_prefs, "get", side_effect=off):
            events, results = self._run(catalog_plugin_id="custom.filmjoy", catalog_only=True, plugin_torrents=True)
        self.assertNotIn("addon", [e[0] for e in events])
        self.assertTrue(results and all(s.get("catalog_scoped") for s in results))

    def test_new_setting_is_on_by_default_in_streams(self):
        from src import app_prefs
        pref = app_prefs.PREFS["streams_direct_for_torrent_catalogs"]
        self.assertIs(pref.default, True)
        self.assertEqual(pref.page, "streams")

    def test_more_reuses_the_catalog_result(self):
        cached = [{"title": "Filmjoy 720p", "stream_title": "Heart 720p", "url": "https://cj.example/v/0a1b2c3d4e5f.m3u8",
                   "is_http": True, "is_custom_plugin": True, "addon_name": "Filmjoy", "addon_names": ["Filmjoy"],
                   "saved_at": __import__("time").time()}]
        events, results = self._run(catalog_plugin_id="custom.filmjoy", cached_catalog=cached, force_refresh=False)
        kinds = [e[0] for e in events]
        self.assertNotIn("plugin", kinds)
        self.assertIn("addon", kinds)
        self.assertEqual(results[0]["addon_names"][0], "Filmjoy")
        self.assertEqual(len(results), 2)

    def test_catalog_only_ignored_without_a_catalog_plugin(self):
        events, results = self._run(catalog_only=True)
        self.assertIn("addon", [e[0] for e in events])
        self.assertFalse(any(s.get("catalog_scoped") for s in results))

    def test_plain_open_does_not_promote_plugin(self):
        events, results = self._run()
        self.assertFalse(any(s.get("from_opened_catalog") for s in results))


if __name__ == "__main__":
    unittest.main()
