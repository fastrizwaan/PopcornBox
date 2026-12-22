"""Play picks and fails over by the selected stream-type chip, then by
Preferences: direct links before torrents, audio language order
(first choice, other chosen languages, others), then Quality Priority.

Direct plays direct links only. All goes direct, then torrents. Torrents
prefers torrents and falls back to direct links.
"""
import os
import subprocess
import sys
import tempfile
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

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio  # noqa: E402

_res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if _res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(_res_file)))
    except Exception:
        pass

from src import app_prefs  # noqa: E402
from src import media_languages as ml  # noqa: E402
from src.window_common import (  # noqa: E402
    play_rank_allows,
    play_rank_key,
    play_should_wait_for_type,
)


def _direct(name, lang, quality):
    return {"name": name, "title": f"Show S01E01 {quality} {lang}", "quality": quality,
            "url": f"https://d.example/{name}.m3u8", "is_http": True, "addon_names": ["Prov"]}


def _torrent(name, lang, quality, seeds=900):
    return {"name": name, "title": f"Show.S01E01.{quality}.WEB-DL.{lang}", "quality": quality,
            "infoHash": (name * 40)[:40], "seeders": seeds, "addon_names": ["Torrentflow"]}


D_EN_1080 = _direct("a", "English", "1080p")
D_EN_720 = _direct("b", "English", "720p")
D_HI_1080 = _direct("c", "Hindi", "1080p")
D_TA_1080 = _direct("d", "Tamil", "1080p")
T_EN_1080 = _torrent("e", "English", "1080p")
T_HI_1080 = _torrent("f", "Hindi", "1080p")
ALL = [T_HI_1080, D_TA_1080, T_EN_1080, D_HI_1080, D_EN_720, D_EN_1080]


class PlayFollowsChipAndPreferences(unittest.TestCase):
    def setUp(self):
        real_get = app_prefs.get

        def fake_get(key):
            if key == "stream_prefer_direct":
                return True
            if key == "stream_quality_order":
                return ["1080p", "720p", "More", "4K"]
            return real_get(key)

        for p in (patch.object(app_prefs, "get", fake_get),
                  patch.object(ml, "get_user_preferred_audio_languages", return_value="en, hi")):
            p.start()
            self.addCleanup(p.stop)
        ml._pref_audio_cache[:] = [0.0, None]
        self.addCleanup(lambda: ml._pref_audio_cache.__setitem__(slice(None), [0.0, None]))

    def _order(self, source_idx):
        allowed = [s for s in ALL if play_rank_allows(s, source_idx)]
        return [s["name"] for s in sorted(allowed, key=lambda s: play_rank_key(s, source_idx), reverse=True)]

    def test_all_goes_direct_then_torrents_by_language_then_resolution(self):
        # "en, hi": both languages before Tamil; among them resolution first,
        # then the language order (English 1080p, Hindi 1080p, English 720p).
        self.assertEqual(self._order(0), ["a", "c", "b", "d", "e", "f"])

    def test_torrents_prefers_torrents_then_falls_back_to_direct(self):
        self.assertEqual(self._order(2), ["e", "f", "a", "c", "b", "d"])

    def test_direct_uses_direct_links_only(self):
        self.assertEqual(self._order(1), ["a", "c", "b", "d"])

    def test_waits_until_the_preferred_type_is_in(self):
        self.assertTrue(play_should_wait_for_type([T_EN_1080], 0))
        self.assertFalse(play_should_wait_for_type([T_EN_1080, D_TA_1080], 0))
        self.assertTrue(play_should_wait_for_type([T_EN_1080], 1))
        self.assertTrue(play_should_wait_for_type([D_EN_1080], 2))
        self.assertFalse(play_should_wait_for_type([D_EN_1080, T_HI_1080], 2))


class DisableTorrents(unittest.TestCase):
    """Preferences > Disable Torrents: no torrent search, listing or play."""

    def setUp(self):
        real_get = app_prefs.get
        p = patch.object(app_prefs, "get",
                         lambda key: True if key == "streams_disable_torrents" else real_get(key))
        p.start()
        self.addCleanup(p.stop)

    def test_search_runs_direct_only_and_drops_magnets(self):
        from src import api
        seen = {}

        def fake_search(*args, **kwargs):
            seen["scope"] = kwargs.get("source_scope")
            kwargs["callback"]([T_EN_1080, D_EN_1080], is_cached=False, is_complete=True)
            return [T_EN_1080, D_EN_1080]

        delivered = []
        with patch.object(api, "_get_torrents_streamed_all", side_effect=fake_search):
            result = api.get_torrents_streamed("tt1", "movie",
                                               callback=lambda s, **k: delivered.append(s))
        self.assertEqual(seen["scope"], "direct")
        self.assertEqual(result, [D_EN_1080])
        self.assertEqual(delivered, [[D_EN_1080]])

    def test_torrent_only_search_is_not_run(self):
        from src import api
        with patch.object(api, "_get_torrents_streamed_all") as impl:
            self.assertEqual(api.get_torrents_streamed("tt1", source_scope="torrent"), [])
        impl.assert_not_called()

    def test_play_never_picks_a_torrent(self):
        for chip in (0, 1, 2):
            self.assertFalse(play_rank_allows(T_EN_1080, chip))
            self.assertTrue(play_rank_allows(D_EN_1080, chip))
        # Under the Torrents chip Play waits for direct links instead.
        self.assertTrue(play_should_wait_for_type([T_EN_1080], 2))

    def test_failover_queue_drops_torrents(self):
        from src import window
        win = MagicMock()
        win.stream_request_id = 0
        win.main_stack.get_visible_child_name.return_value = "details"
        win.details_box.get_first_child.return_value = None
        with patch("src.database.get_continue_watching_item", return_value=None), \
             patch("src.database.save_continue_watching_async"), \
             patch.object(window.PopcornBoxWindow, "_play_current_stream_from_queue"):
            window.PopcornBoxWindow.play_stream_with_failover(win, [T_EN_1080], title="X")
        win._return_from_empty_player.assert_called_once()
        win._play_current_stream_from_queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
