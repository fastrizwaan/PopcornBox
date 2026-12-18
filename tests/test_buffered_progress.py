"""The seek bar shows how far mpv has buffered as the scale's fill level."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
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
from gi.repository import Gio, GLib, Gtk

res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(res_file)))
    except Exception:
        pass

from src.window import PopcornBoxWindow as PlayerUiMixin  # noqa: E402


class TestBufferedProgress(unittest.TestCase):
    def _host(self, duration=2777.0, hls_offset=None):
        adj = Gtk.Adjustment(lower=0, upper=duration, value=0)
        scale = Gtk.Scale(adjustment=adj, orientation=Gtk.Orientation.HORIZONTAL)
        scale.set_restrict_to_fill_level(False)
        scale.set_show_fill_level(False)
        host = SimpleNamespace(video_progress_scale=scale, video_progress_adj=adj)
        if hls_offset is not None:
            host._is_hls_proxy_active = True
            host._hls_time_offset = hls_offset
        return host

    def test_shows_buffered_end(self):
        host = self._host()
        PlayerUiMixin._update_buffered(host, 184.8)
        self.assertTrue(host.video_progress_scale.get_show_fill_level())
        self.assertAlmostEqual(host.video_progress_scale.get_fill_level(), 184.8)

    def test_fill_grows_while_the_playhead_stands_still(self):
        """Paused: only the buffer moves, and the bar must follow it."""
        def named(widget, name):
            child = widget.get_first_child()
            while child:
                found = child if child.get_css_name() == name else named(child, name)
                if found:
                    return found
                child = child.get_next_sibling()
            return None

        def settle():
            loop = GLib.MainLoop()
            GLib.timeout_add(250, loop.quit)
            loop.run()

        host = self._host(duration=100.0)
        scale = host.video_progress_scale
        window = Gtk.Window(default_width=600, default_height=60, child=scale)
        self.addCleanup(window.destroy)
        window.present()
        settle()
        if not scale.get_width():
            self.skipTest("no window was mapped")
        widths = []
        for end in (20.0, 60.0):
            PlayerUiMixin._update_buffered(host, end)
            settle()
            widths.append(named(scale, "fill").compute_bounds(scale)[1].get_width())
        self.assertGreater(widths[1], widths[0] * 2)

    def test_clamped_to_duration(self):
        host = self._host(duration=100.0)
        PlayerUiMixin._update_buffered(host, 150.0)
        self.assertAlmostEqual(host.video_progress_scale.get_fill_level(), 100.0)

    def test_hidden_without_cache_or_duration(self):
        host = self._host()
        PlayerUiMixin._update_buffered(host, 50.0)
        PlayerUiMixin._update_buffered(host, None)  # local file / stopped
        self.assertFalse(host.video_progress_scale.get_show_fill_level())

        live = self._host(duration=0.0)  # live stream: no duration
        PlayerUiMixin._update_buffered(live, 30.0)
        self.assertFalse(live.video_progress_scale.get_show_fill_level())

    def test_hls_proxy_offset_applied(self):
        host = self._host(hls_offset=600.0)
        PlayerUiMixin._update_buffered(host, 40.0)
        self.assertAlmostEqual(host.video_progress_scale.get_fill_level(), 640.0)

    def test_seeking_past_buffer_is_not_restricted(self):
        host = self._host()
        PlayerUiMixin._update_buffered(host, 10.0)
        self.assertFalse(host.video_progress_scale.get_restrict_to_fill_level())


if __name__ == "__main__":
    unittest.main()
