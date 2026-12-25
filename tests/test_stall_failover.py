"""A direct stream that keeps pausing for cache is swapped for the next one."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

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

from src import window_failover, window_playback  # noqa: E402
from src.window import PopcornBoxWindow as W  # noqa: E402

DIRECT = {"url": "https://pengu.uk/play/a", "is_http": True, "addon_name": "PengoPlay"}
NEXT = {"url": "https://cdn.example/b.mp4", "is_http": True, "addon_name": "Other"}
TORRENT = {"magnet": "magnet:?xt=urn:btih:abc", "infoHash": "abc", "is_torrent": True}


class Host:
    STALL_SINGLE_SECONDS = W.STALL_SINGLE_SECONDS
    STALL_WINDOW_SECONDS = W.STALL_WINDOW_SECONDS
    STALL_COUNT_LIMIT = W.STALL_COUNT_LIMIT
    STALL_TOTAL_SECONDS = W.STALL_TOTAL_SECONDS
    STALL_COUNT_LIMIT_LOWER = W.STALL_COUNT_LIMIT_LOWER
    STALL_SINGLE_SECONDS_LOWER = W.STALL_SINGLE_SECONDS_LOWER
    STALL_MIN_COUNTED_SECONDS = W.STALL_MIN_COUNTED_SECONDS
    STALL_AFTER_SEEK_SECONDS = W.STALL_AFTER_SEEK_SECONDS
    _reset_stall_monitor = W._reset_stall_monitor
    _current_queue_stream = W._current_queue_stream
    _stall_failover_possible = W._stall_failover_possible
    _on_cache_stall_change = W._on_cache_stall_change
    _on_long_stall = W._on_long_stall
    _switch_from_slow_stream = W._switch_from_slow_stream
    _lower_quality = W._lower_quality
    _continue_in_lower_quality = W._continue_in_lower_quality
    _reopen_stream = W._reopen_stream
    _on_user_pause_change = W._on_user_pause_change

    def __init__(self, queue=None, duration=1465.0):
        self.stream_queue = list(queue if queue is not None else [DIRECT, NEXT])
        self.stream_queue_index = 0
        self.stream_request_id = 7
        self.is_loading_stream = False
        self.mpv = MagicMock(duration=duration)
        self._current_playing_item = {"id": "tt0121955", "season": 1, "episode": 1}
        self._is_playing_trailer = MagicMock(return_value=False)
        self._show_toast = MagicMock()
        self._advance_to_next_stream_in_queue = MagicMock()
        self._play_stream = MagicMock()
        self.show_player_loading = MagicMock()
        self._start_stream_loading_watchdog = MagicMock()


class TestStallFailover(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.timers = []
        patches = [
            patch.object(window_failover.time, "monotonic", side_effect=lambda: self.clock[0]),
            patch.object(window_failover.GLib, "timeout_add_seconds",
                         side_effect=lambda s, fn, *a: self.timers.append((s, fn, a)) or len(self.timers)),
            patch.object(window_failover.GLib, "source_remove"),
            patch("src.database.clear_working_stream"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _stall(self, host, seconds):
        host._on_cache_stall_change(True)
        self.clock[0] += seconds
        host._on_cache_stall_change(False)
        self.clock[0] += 10

    def test_repeated_stalls_switch_stream(self):
        host = Host()
        for _ in range(3):
            self._stall(host, 3)
        host._advance_to_next_stream_in_queue.assert_not_called()
        self._stall(host, 3)
        host._advance_to_next_stream_in_queue.assert_called_once_with(7, DIRECT)
        host._show_toast.assert_called_once()

    def test_total_buffering_time_switches_stream(self):
        host = Host()
        self._stall(host, 16)
        self._stall(host, 15)
        host._advance_to_next_stream_in_queue.assert_called_once()

    def test_one_long_stall_switches_stream(self):
        host = Host()
        host._on_cache_stall_change(True)
        seconds, fn, args = self.timers[-1]
        self.assertEqual(seconds, W.STALL_SINGLE_SECONDS)
        fn(*args)
        host._advance_to_next_stream_in_queue.assert_called_once_with(7, DIRECT)

    def test_short_and_old_stalls_do_not_count(self):
        host = Host()
        for _ in range(6):
            self._stall(host, 0.5)  # quick refills
        self._stall(host, 3)
        self.clock[0] += W.STALL_WINDOW_SECONDS + 1  # ages out
        for _ in range(3):
            self._stall(host, 3)
        host._advance_to_next_stream_in_queue.assert_not_called()

    def test_stall_after_seek_does_not_count(self):
        host = Host()
        for _ in range(5):
            host._last_seek_at = self.clock[0]
            self._stall(host, 5)
        host._advance_to_next_stream_in_queue.assert_not_called()

    def test_no_switch_without_alternative_torrent_live_or_loading(self):
        cases = [
            Host(queue=[DIRECT]),                 # nothing else to try
            Host(queue=[TORRENT, NEXT]),          # torrents ramp up slowly
            Host(duration=0),                     # live stream
        ]
        loading = Host()
        loading.is_loading_stream = True          # startup: loading watchdog
        cases.append(loading)
        for host in cases:
            for _ in range(6):
                self._stall(host, 5)
            host._advance_to_next_stream_in_queue.assert_not_called()

    def test_live_hls_with_growing_duration_does_not_switch(self):
        # mpv reports a live HLS duration that grows with what was read;
        # switching would reconnect at the live edge and drop the buffer.
        host = Host(duration=8.0)
        host.mpv.file_format = "hls"
        host.mpv.seekable = False
        for _ in range(6):
            self._stall(host, 5)
        host._advance_to_next_stream_in_queue.assert_not_called()

    def test_vod_hls_still_switches(self):
        host = Host()
        host.mpv.file_format = "hls"
        host.mpv.seekable = True
        for _ in range(4):
            self._stall(host, 3)
        host._advance_to_next_stream_in_queue.assert_called_once()

    def test_user_pause_stops_timing_the_stall(self):
        # People pause a slow stream to let the buffer fill.
        host = Host()
        host._on_cache_stall_change(True)
        _seconds, fn, args = self.timers[-1]
        host._on_user_pause_change(True)
        self.clock[0] += 60
        fn(*args)  # a timer that already fired before removal
        host._on_cache_stall_change(False)
        host._advance_to_next_stream_in_queue.assert_not_called()
        self.assertEqual(getattr(host, "_stall_history", []), [])

    def test_resume_while_refilling_times_a_new_stall(self):
        host = Host()
        host.mpv.paused_for_cache = True
        host._on_user_pause_change(False)
        _seconds, fn, args = self.timers[-1]
        fn(*args)
        host._advance_to_next_stream_in_queue.assert_called_once_with(7, DIRECT)



class TestStreamSaysHls(unittest.TestCase):
    """pengu.uk/play/... links are HLS masters without saying so in the URL."""

    URL = "https://pengu.uk/play/5Myvb79GHVRU"

    def test_label_in_title_or_filename(self):
        says = window_playback._stream_says_hls
        self.assertTrue(says({"url": self.URL, "stream_title": "PengoPlay 1080p - Show S01E01 \u2022 1080p \u2022 HLS \u2022"}, self.URL))
        self.assertTrue(says({"url": self.URL, "filename": "HLS"}, self.URL))
        self.assertFalse(says({"url": self.URL, "stream_title": "Show 1080p MP4 BluRay"}, self.URL))
        self.assertFalse(says({"url": self.URL, "stream_title": "Flashlight.S01E01"}, self.URL))

    def test_its_provider_says_so(self):
        from src.api_stream_search import _cached_stream_to_raw
        from src.stream_processing import process_raw_streams
        raw = {"url": self.URL, "name": "Site", "title": "Example Film (2020)", "is_hls": True, "is_custom_plugin": True}
        card = process_raw_streams([raw], title="Example Film", expected_year="2020")[0]
        self.assertTrue(window_playback._stream_says_hls(card, self.URL))
        self.assertTrue(_cached_stream_to_raw(card)["is_hls"])
        self.assertFalse(window_playback._stream_says_hls(dict(card, is_hls=False), self.URL))

    def test_its_address_says_so(self):
        for url, says in (("https://site.example/getm3u8/ab12", True), ("https://site.example/video/ab12?from=m3u8", False)):
            self.assertEqual(window_playback._stream_says_hls({"url": url, "is_hls": False}, url), says)

    def test_only_for_the_stream_being_played(self):
        stream = {"url": "https://pengu.uk/play/other", "stream_title": "\u2022 HLS \u2022"}
        self.assertFalse(window_playback._stream_says_hls(stream, self.URL))
        self.assertFalse(window_playback._stream_says_hls(None, self.URL))



MASTER = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",LANGUAGE="en",NAME="English",URI="en.m3u8"\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=900,RESOLUTION=854x480,AUDIO="a"\n480p/i.m3u8\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=8000,RESOLUTION=1920x1080,AUDIO="a"\n1080p/i.m3u8\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=3000,RESOLUTION=1280x720,AUDIO="a"\n720p/i.m3u8\n')


class TestOneQuality(unittest.TestCase):
    """FFmpeg reads every quality of a playlist first: from a slow server, open the best alone."""
    URL, BEST = "https://cdn.example/play/x", "https://cdn.example/720p/i.m3u8"

    def open(self, **state):
        win = MagicMock(stream_request_id=3, _mpv_file_loaded=False, is_loading_stream=True, _stream_source_url=self.URL)
        for key, value in state.items():
            setattr(win, key, value)
        W._open_one_quality(win, 3, self.URL, self.BEST, {})
        return win

    def test_still_opening(self):
        win = self.open()
        win.mpv.loadfile.assert_called_once_with(self.BEST, "replace")
        win._start_stream_loading_watchdog.assert_called_once_with(3)

    def test_opened_or_left(self):
        for state in ({"_mpv_file_loaded": True}, {"stream_request_id": 4}, {"is_loading_stream": False},
                      {"_stream_source_url": "https://other.example/x"}):
            self.open(**state).mpv.loadfile.assert_not_called()


class TestLowerQuality(unittest.TestCase):
    """A stream with lower qualities goes on in one of them instead."""

    setUp = TestStallFailover.setUp

    def session(self, url):
        from src import hls_proxy
        session = hls_proxy.HlsSession("lower1", url)
        with patch.object(session, "_correct_mislabeled_variants", side_effect=lambda text, *_a: text), \
             patch.object(session, "_master_segments_disguised", return_value=False):
            session.fetch_and_parse(text=MASTER)
        hls_proxy._sessions["lower1"] = session
        self.addCleanup(hls_proxy._sessions.pop, "lower1", None)

    def stall(self, host, seconds):
        host._on_cache_stall_change(True)
        self.clock[0] += seconds
        host._on_cache_stall_change(False)
        self.clock[0] += 5

    def test_steps_down_until_the_lowest(self):
        url = "https://h.example/v/master.m3u8"
        for height in (720, 480):
            self.session(url)
            host = Host()
            host._hls_master_session = "lower1"
            self.stall(host, 2)
            host._play_stream.assert_not_called()
            self.stall(host, 2)
            url = host._play_stream.call_args[0][0]
            self.assertIn(f"{height}p", url)
            self.assertTrue(url.startswith("https://h.example/v/master.m3u8#"))
            self.assertTrue(host._play_stream.call_args[1]["preserve_queue"])
            host._advance_to_next_stream_in_queue.assert_not_called()
        self.session(url)
        host = Host()
        host._hls_master_session = "lower1"
        self.assertIsNone(host._lower_quality())
        self.stall(host, 2)
        self.stall(host, 2)
        host._play_stream.assert_not_called()

    def test_long_stall_and_no_other_stream(self):
        self.session("https://h.example/v/master.m3u8")
        host = Host(queue=[DIRECT])
        host._hls_master_session = "lower1"
        host._on_cache_stall_change(True)
        seconds, callback, args = self.timers[-1]
        self.assertEqual(seconds, W.STALL_SINGLE_SECONDS_LOWER)
        callback(*args)
        self.assertIn("720p", host._play_stream.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
