"""Local loads create mpv's render context first (window_player_input)."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio

_res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if _res_file.exists():
    Gio.resources_register(Gio.Resource.load(str(_res_file)))

from src.window_player_input import PlayerInputMixin


class _Win:
    _ensure_video_output_ready = PlayerInputMixin._ensure_video_output_ready

    def __init__(self, rooted=True, realize_creates_context=True):
        self.gl_area = MagicMock()
        self.gl_area.get_root.return_value = object() if rooted else None

        def realize():
            # What _on_realize_area does when the area is realized.
            if realize_creates_context:
                self.fbo = object()

        self.gl_area.realize.side_effect = realize


class TestEnsureVideoOutputReady(unittest.TestCase):
    def test_realizes_hidden_area_before_loading(self):
        win = _Win()
        self.assertTrue(win._ensure_video_output_ready())
        win.gl_area.set_visible.assert_called_once_with(True)
        win.gl_area.realize.assert_called_once()

    def test_no_work_once_context_exists(self):
        win = _Win()
        win.fbo = object()
        self.assertTrue(win._ensure_video_output_ready())
        win.gl_area.realize.assert_not_called()

    def test_not_in_a_window_yet(self):
        win = _Win(rooted=False)
        self.assertFalse(win._ensure_video_output_ready())
        win.gl_area.realize.assert_not_called()

    def test_context_creation_failure_is_reported(self):
        win = _Win(realize_creates_context=False)
        self.assertFalse(win._ensure_video_output_ready())


if __name__ == "__main__":
    unittest.main()
