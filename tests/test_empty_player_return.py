"""Leaving the player screen when playback gives up before any media plays."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.modules["mpv"] = MagicMock()

schema_temp_dir = tempfile.TemporaryDirectory()
schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if schema_path.exists():
    dest = Path(schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    dest.write_text(schema_path.read_text())
    subprocess.run(["glib-compile-schemas", schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = schema_temp_dir.name

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(res_file)))
    except Exception:
        pass

from src.window import PopcornBoxWindow  # noqa: E402


def _window(page="player", idle=True, eof=False):
    win = MagicMock()
    win.main_stack.get_visible_child_name.return_value = page
    win.mpv.idle_active = idle
    win.mpv.eof_reached = eof
    return win


class TestReturnFromEmptyPlayer(unittest.TestCase):
    def test_leaves_blank_player(self):
        win = _window()
        PopcornBoxWindow._return_from_empty_player(win)
        win.hide_player_loading.assert_called_once()
        win._leave_player_page.assert_called_once()
        self.assertFalse(win._next_episode_transition_in_progress)

    def test_leaves_after_finished_file_parked_by_keep_open(self):
        win = _window(idle=False, eof=True)
        PopcornBoxWindow._return_from_empty_player(win)
        win._leave_player_page.assert_called_once()

    def test_stays_while_media_plays(self):
        win = _window(idle=False, eof=False)
        PopcornBoxWindow._return_from_empty_player(win)
        win.hide_player_loading.assert_called_once()
        win._leave_player_page.assert_not_called()

    def test_does_not_navigate_from_other_pages(self):
        win = _window(page="details")
        PopcornBoxWindow._return_from_empty_player(win)
        win._leave_player_page.assert_not_called()


if __name__ == "__main__":
    unittest.main()
