"""Files opened from outside (Open With, command line) show the player page."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Gio

ROOT = Path(__file__).resolve().parent.parent


class OpenFileShowsPlayerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        subprocess.run(["glib-compile-schemas", f"--targetdir={folder.name}", str(ROOT / "data")], check=True)
        os.environ["GSETTINGS_SCHEMA_DIR"] = folder.name
        if "mpv" not in sys.modules:
            mpv_mock = MagicMock()
            mpv_mock.ShutdownError = type("ShutdownError", (Exception,), {})
            sys.modules["mpv"] = mpv_mock
        for path in ("build-dir/files/share/popcorn-box/popcornbox.gresource", "popcornbox.gresource"):
            if (ROOT / path).exists():
                Gio.resources_register(Gio.Resource.load(str(ROOT / path)))
                break
        try:
            from src import main
        except Exception as e:
            raise unittest.SkipTest(f"needs the built resources: {e}")
        cls.main = main

    def open_file(self, live_window, new_windows):
        win = MagicMock()
        app = SimpleNamespace(
            _live_window=lambda: win if live_window else None,
            find_first_file=lambda _gfile: None,
            get_windows=lambda: [win],
        )
        with patch.object(self.main, "PopcornBoxWindow", return_value=win) as cls, \
                patch.object(self.main, "settings") as settings:
            settings.get_boolean.return_value = new_windows
            self.main.PopcornBoxApplication.do_open(app, [Gio.File.new_for_path("/videos/a.mkv")], 1, "")
        return cls, [c[0] for c in win.mock_calls]

    def test_new_window_never_shows_home(self):
        cls, names = self.open_file(live_window=False, new_windows=False)
        cls.assert_called_once()
        self.assertLess(names.index("_show_player_page"), names.index("mpv.loadfile"))
        self.assertLess(names.index("_show_player_page"), names.index("present"))

    def test_open_window_is_reused(self):
        cls, names = self.open_file(live_window=True, new_windows=False)
        cls.assert_not_called()
        self.assertLess(names.index("_prepare_opened_media"), names.index("mpv.loadfile"))

    def prepare(self, add, item=None, loading=False, idle=True):
        from src.window import PopcornBoxWindow
        win = MagicMock(_current_playing_item=item, is_loading_stream=loading)
        win.mpv.idle_active = idle
        PopcornBoxWindow._prepare_opened_media(win, add=add)
        return win._stop_playback.called, win._show_player_page.called

    def test_opening_ends_the_catalog_title(self):
        self.assertEqual(self.prepare(add=False, item={"id": "tt1"}, idle=False), (True, True))
        self.assertEqual(self.prepare(add=False, loading=True), (True, True))
        self.assertEqual(self.prepare(add=False, idle=False), (False, True))

    def test_adding_leaves_what_plays_alone(self):
        self.assertEqual(self.prepare(add=True, item={"id": "tt1"}, idle=False), (False, False))
        self.assertEqual(self.prepare(add=True, loading=True), (False, False))
        self.assertEqual(self.prepare(add=True), (False, True))


if __name__ == "__main__":
    unittest.main()
