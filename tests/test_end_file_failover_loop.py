"""A stream that fails at once must not reload itself in a tight loop.

The error branch of the mpv end-file handler used to rewind a one-item
playlist to position 0, which reloaded the same dead URL; it failed again
within a millisecond, forever, pinning a CPU core. Each failure also queued
another failover, so several streams were skipped at once.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, call, patch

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

from src import window_observers as observers_mod  # noqa: E402
from src.window import PopcornBoxWindow as W  # noqa: E402


class _Event:
    def __init__(self, reason, error=b"loading failed"):
        self._d = {"reason": reason, "file_error": error}

    def as_dict(self):
        return self._d


class Host:
    _setup_observers = W._setup_observers
    _on_mpv_log = W._on_mpv_log

    def __init__(self, queue):
        self.callbacks = {}
        self.mpv = MagicMock()
        self.mpv.event_callback.side_effect = lambda name: (
            lambda fn: self.callbacks.setdefault(name, fn)
        )
        self.mpv.playlist_pos = 0
        self.mpv.playlist_count = 1
        self.stream_queue = list(queue)
        self.stream_queue_index = 0
        self.is_loading_stream = True
        self.loaded_path = "https://cdn.example/dead.m3u8"
        self._current_playing_item = {"stream_url": self.loaded_path}
        self._is_playing_trailer = MagicMock(return_value=False)
        self._try_next_stream_in_queue = MagicMock()
        self._reset_stall_monitor = MagicMock()
        self.error_count = 0
        self.spinner = MagicMock()
        self.start_page = MagicMock()


class TestEndFileFailoverLoop(unittest.TestCase):
    def setUp(self):
        self.idle_calls = []
        p = patch.object(observers_mod, "idle_add_once",
                         side_effect=lambda fn, *a: self.idle_calls.append(fn))
        p.start()
        self.addCleanup(p.stop)

    def _host(self, queue):
        host = Host(queue)
        host._setup_observers()
        return host

    def test_stream_queue_failure_does_not_rewind_playlist(self):
        host = self._host([{"url": "a"}, {"url": "b"}])
        host.callbacks["start-file"](None)
        # MagicMock gives each instance its own class, so this stays local.
        pos = PropertyMock(return_value=0)
        type(host.mpv).playlist_pos = pos
        host.callbacks["end-file"](_Event(b"error"))
        # Rewinding (assigning 0) would reload the dead URL in a tight loop.
        self.assertNotIn(call(0), pos.call_args_list)
        self.assertIn(host._try_next_stream_in_queue, self.idle_calls)

    def test_http_status_is_kept_for_the_load_that_failed(self):
        host = self._host([{"url": "a"}, {"url": "b"}])
        host.callbacks["start-file"](None)
        host._on_mpv_log("error", "ffmpeg", "https: HTTP error 429 Too Many Requests\n")
        self.assertEqual(host._stream_http_status, 429)
        host.callbacks["start-file"](None)
        self.assertIsNone(host._stream_http_status)

    def test_any_error_while_opening_is_traced(self):
        host = self._host([{"url": "a"}])
        host.callbacks["start-file"](None)
        with patch.object(observers_mod, "playback_trace") as trace:
            host._on_mpv_log("error", "ffmpeg", "https: Odd reason for https://cdn.example/a?key=1\n")
            trace.assert_called_once_with("mpv error", "ffmpeg: https: Odd reason for <link>")
            trace.reset_mock()
            host._on_mpv_log("warn", "vo", "unrelated")
            host._mpv_file_loaded = True
            host._on_mpv_log("error", "ffmpeg", "video: a damaged frame")
            trace.assert_not_called()

    def test_repeated_errors_for_same_load_fail_over_once(self):
        host = self._host([{"url": "a"}, {"url": "b"}, {"url": "c"}])
        host.callbacks["start-file"](None)
        host.mpv.playlist_pos = 0
        for _ in range(3):
            host.callbacks["end-file"](_Event(b"error"))
        self.assertEqual(self.idle_calls.count(host._try_next_stream_in_queue), 1)

        # The next stream's own load fails over again.
        host.callbacks["start-file"](None)
        host.callbacks["end-file"](_Event(b"error"))
        self.assertEqual(self.idle_calls.count(host._try_next_stream_in_queue), 2)

    def test_hls_fast_start_playlist_entries_wait_for_proxy(self):
        # mpv opens a text/plain HLS master (vaplayer /plp/ links) as a plain
        # playlist: the master ends with "redirect", then every host-less
        # entry starts and fails. While the HLS proxy probe runs, none of
        # that may skip streams in the queue.
        host = self._host([{"url": "a"}, {"url": "b"}, {"url": "c"}, {"url": "d"}])
        host._hls_prep_url = "https://host.example/plp/abc?token=t"
        host.callbacks["start-file"](None)
        host.callbacks["end-file"](_Event(b"redirect", error=None))
        for _ in range(3):
            host.callbacks["start-file"](None)
            host.callbacks["end-file"](_Event(b"error"))
        self.assertNotIn(host._try_next_stream_in_queue, self.idle_calls)
        self.assertTrue(host._hls_fast_start_error)

    def test_hls_error_after_file_loaded_still_fails_over(self):
        host = self._host([{"url": "a"}, {"url": "b"}])
        host._hls_prep_url = "https://host.example/live.m3u8"
        host.callbacks["start-file"](None)
        host._mpv_file_loaded = True  # set by file-loaded once the file opened
        host.callbacks["end-file"](_Event(b"error"))
        self.assertIn(host._try_next_stream_in_queue, self.idle_calls)

    def test_local_playlist_still_rewinds_on_last_item_error(self):
        host = self._host([])
        host.is_loading_stream = False
        host.mpv.playlist_pos = 2
        host.mpv.playlist_count = 3
        host._show_toast = MagicMock()
        host.callbacks["start-file"](None)
        host.mpv.playlist_pos = 2
        host.callbacks["end-file"](_Event(b"error"))
        self.assertEqual(host.mpv.playlist_pos, 0)


if __name__ == "__main__":
    unittest.main()
