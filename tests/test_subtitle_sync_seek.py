import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules["mpv"] = MagicMock()

_schema_temp_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    _dest = Path(_schema_temp_dir.name) / "io.github.fastrizwaan.PopcornBox.gschema.xml"
    _dest.write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_temp_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_temp_dir.name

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

from src import hls_proxy  # noqa: E402
from src.window_player_close import PlayerCloseMixin  # noqa: E402
from src.window_player_input import PlayerInputMixin  # noqa: E402
from src.window_tracks import TracksMixin  # noqa: E402


class _FakeMpv(dict):
    """Dict-backed mpv stand-in supporting both property indexing and attribute reads."""

    def __init__(self, **attrs):
        super().__init__({"sub-delay": 0.0, "sub-speed": 1.0})
        for k, v in attrs.items():
            setattr(self, k, v)
        self.commands = []

    def command(self, *args):
        self.commands.append(args)

    def command_async(self, *args):
        self.commands.append(("async",) + args)


class _SyncHost(TracksMixin, PlayerInputMixin):
    def __init__(self, mpv_obj):
        self.mpv = mpv_obj
        self._is_hls_proxy_active = False
        self._hls_session_id = None
        self._hls_total_duration = None
        self._mpv_file_loaded = True
        self._hls_loading_target = None
        self._hls_pending_seek_target = None
        self._hls_seek_debounce_id = None
        self._seek_debounce_id = None
        self._hls_time_offset = 0.0
        self._snapshot_external_subtitles = MagicMock()
        self._arm_track_plan = MagicMock()


class TestHlsActualOffsetSync(unittest.TestCase):
    def tearDown(self):
        for sid in list(hls_proxy._sessions):
            hls_proxy.close_session(sid)

    def test_slice_snaps_to_exact_segment_and_preserves_fractional_precision(self):
        session = hls_proxy.HlsSession("sess_frac", "https://cdn.example.com/master.m3u8")
        session.segments = [
            (4.004, "#EXTINF:4.004,", "https://cdn.example.com/seg0.m4s"),
            (4.004, "#EXTINF:4.004,", "https://cdn.example.com/seg1.m4s"),
            (4.004, "#EXTINF:4.004,", "https://cdn.example.com/seg2.m4s"),
        ]
        session.cumulative_times = [0.0, 4.004, 8.008]
        session.total_duration = 12.012
        session.is_fmp4 = True
        hls_proxy._sessions["sess_frac"] = session

        self.assertAlmostEqual(hls_proxy.get_actual_offset("sess_frac", 6.5), 4.004, places=6)
        self.assertAlmostEqual(hls_proxy.get_next_segment_offset("sess_frac", 6.5), 8.008, places=6)

        sliced_url = hls_proxy.get_sliced_url("sess_frac", offset=8.008)
        qs_offset = float(sliced_url.split("offset=")[1])
        body, actual = session.slice_manifest(qs_offset)
        self.assertAlmostEqual(actual, 8.008, places=6)
        self.assertIn(b"seg2.m4s", body)
        self.assertNotIn(b"seg1.m4s", body)

    def test_prepare_hls_stream_async_reports_snapped_actual_offset(self):
        manifest = """#EXTM3U
#EXT-X-TARGETDURATION:10
#EXT-X-MAP:URI="init.mp4"
#EXTINF:10.0,
seg0.m4s
#EXTINF:10.0,
seg1.m4s
#EXTINF:10.0,
seg2.m4s
#EXT-X-ENDLIST
"""
        mock_resp = MagicMock()
        mock_resp.read.side_effect = io.BytesIO(manifest.encode("utf-8")).read
        mock_resp.geturl.return_value = "https://cdn.example.com/playlist.m3u8"
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        captured = []
        with patch("urllib.request.urlopen", return_value=mock_resp), \
             patch("src.api.is_provider_in_cooldown", return_value=False), \
             patch("src.hls_proxy.start_proxy_port", return_value=9999), \
             patch("src.hls_proxy.GLib.idle_add", side_effect=lambda fn, *a: captured.append(a)), \
             patch("src.hls_proxy.threading.Thread", side_effect=lambda target, **kw: SimpleNamespace(start=target)):
            hls_proxy.prepare_hls_stream_async(
                "https://cdn.example.com/playlist.m3u8",
                seek_target=16.0,
                callback=lambda *a: None,
            )

        self.assertEqual(len(captured), 1)
        is_fmp4, sid, playback_url, total_dur, actual_offset, blocked, _subs = captured[0]
        self.assertTrue(is_fmp4)
        self.assertFalse(blocked)
        self.assertAlmostEqual(total_dur, 30.0)
        # Must report segment 1's actual start (10.0), not the raw 16.0 resume target.
        self.assertAlmostEqual(actual_offset, 10.0)
        self.assertIn("offset=10.000000", playback_url)
        hls_proxy.close_session(sid)

    def test_extract_subtitles_keeps_multi_segment_playlist_url(self):
        master = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",URI="subs/en.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=2000000,SUBTITLES="subs"
video.m3u8
"""
        sub_m3u8 = """#EXTM3U
#EXT-X-TARGETDURATION:6
#EXTINF:6.0,
seg0.vtt
#EXTINF:6.0,
seg1.vtt
#EXT-X-ENDLIST
"""
        mock_resp = MagicMock()
        mock_resp.read.side_effect = io.BytesIO(sub_m3u8.encode("utf-8")).read
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        with patch("urllib.request.urlopen", return_value=mock_resp):
            session = hls_proxy.HlsSession("sess_sub", "https://cdn.example.com/master.m3u8")
            subs = session._extract_subtitles(master, "https://cdn.example.com/master.m3u8", {})
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["url"], "https://cdn.example.com/subs/en.m3u8")


class TestSubtitleTimingAndHlsSeek(unittest.TestCase):
    def tearDown(self):
        for sid in list(hls_proxy._sessions):
            hls_proxy.close_session(sid)

    def _register_10s_session(self, sid="sess_10s"):
        session = hls_proxy.HlsSession(sid, "https://cdn.example.com/master.m3u8")
        session.segments = [
            (10.0, "#EXTINF:10.0,", f"https://cdn.example.com/seg{i}.m4s") for i in range(6)
        ]
        session.cumulative_times = [float(i * 10) for i in range(6)]
        session.total_duration = 60.0
        session.is_fmp4 = True
        hls_proxy._sessions[sid] = session
        return session

    def test_seek_hls_proxy_aligns_sub_delay_to_actual_segment_offset(self):
        self._register_10s_session("sess_seek")
        host = _SyncHost(_FakeMpv(time_pos=2.0, duration=60.0))
        host._is_hls_proxy_active = True
        host._hls_session_id = "sess_seek"
        host._hls_total_duration = 60.0

        host._seek_hls_proxy(16.0)

        self.assertAlmostEqual(host._hls_time_offset, 10.0)
        self.assertAlmostEqual(host.mpv["sub-delay"], -10.0)
        self.assertAlmostEqual(host.get_user_sub_delay(), 0.0)
        self.assertIn("offset=10.000000", host.mpv.commands[-1][1])

    def test_user_sub_delay_preserved_and_reconciled_across_seeks(self):
        self._register_10s_session("sess_delay")
        host = _SyncHost(_FakeMpv(time_pos=0.0, duration=60.0))
        host._is_hls_proxy_active = True
        host._hls_session_id = "sess_delay"

        host.set_user_sub_delay(1.5)
        host._seek_hls_proxy(24.0)  # snaps to 20.0
        self.assertAlmostEqual(host.mpv["sub-delay"], -18.5)
        self.assertAlmostEqual(host.get_user_sub_delay(), 1.5)

        # Simulate mpv resetting sub-delay during loadfile; _sync_mpv_sub_delay restores it.
        host.mpv["sub-delay"] = 0.0
        host._sync_mpv_sub_delay()
        self.assertAlmostEqual(host.mpv["sub-delay"], -18.5)

        host._reset_subtitle_timing()
        self.assertAlmostEqual(host._hls_time_offset, 0.0)
        self.assertAlmostEqual(host.mpv["sub-delay"], 0.0)
        self.assertAlmostEqual(host.mpv["sub-speed"], 1.0)

    def test_non_rebased_hls_clock_clears_offset(self):
        host = _SyncHost(_FakeMpv(time_pos=120.4, duration=300.0))
        host._is_hls_proxy_active = True
        host._hls_time_offset = 120.0
        self.assertAlmostEqual(host.mpv["sub-delay"], -120.0)

        host._reconcile_non_rebased_hls_clock(120.4)
        self.assertAlmostEqual(host._hls_time_offset, 0.0)
        self.assertAlmostEqual(host.mpv["sub-delay"], 0.0)

    def test_rapid_right_and_left_seeks_coalesce_and_advance_past_long_segment(self):
        self._register_10s_session("sess_rapid")
        host = _SyncHost(_FakeMpv(time_pos=2.0, duration=60.0))
        host._is_hls_proxy_active = True
        host._hls_session_id = "sess_rapid"
        host._hls_total_duration = 60.0

        callbacks = []
        def fake_timeout(ms, fn):
            callbacks.append(fn)
            return len(callbacks)

        with patch("src.window_player_input.GLib.timeout_add", side_effect=fake_timeout), \
             patch("src.window_player_input.GLib.source_remove"):
            # Single RIGHT from 2s (+5s = 7s) inside a 10s segment advances to 10s instead of jumping back to 0s.
            host._queue_hls_relative_seek(5.0)
            self.assertAlmostEqual(host._hls_pending_seek_target, 7.0)
            callbacks[-1]()
            self.assertAlmostEqual(host._hls_time_offset, 10.0)
            self.assertAlmostEqual(host.mpv["sub-delay"], -10.0)

            # Rapid double LEFT while loadfile is still in flight (_mpv_file_loaded=False, stale time_pos=2.0)
            # accumulates from _hls_loading_target (10.0) -> 5.0 -> 0.0, not 2.0 + 10.0 = 12.0.
            host._queue_hls_relative_seek(-5.0)
            host._queue_hls_relative_seek(-5.0)
            self.assertAlmostEqual(host._hls_pending_seek_target, 0.0)
            callbacks[-1]()
            self.assertAlmostEqual(host._hls_time_offset, 0.0)
            self.assertAlmostEqual(host.mpv["sub-delay"], 0.0)


class TestCloseAndFastStartSync(unittest.TestCase):
    def test_close_player_resets_subtitle_timing_before_watch_later(self):
        call_order = []
        win = MagicMock()
        win.mpv = MagicMock()
        win.mpv.write_watch_later_config.side_effect = lambda: call_order.append("write_watch_later")
        win._reset_subtitle_timing.side_effect = lambda: call_order.append("reset_sub_timing")
        win._current_playing_item = None
        win.nav_stack = []

        with patch("src.window_player_close.is_same_playlist", return_value=False), \
             patch("src.window_player_close.settings.get_boolean", return_value=True), \
             patch("src.window_player_close.threading.Thread"):
            PlayerCloseMixin._close_player(win)

        self.assertIn("reset_sub_timing", call_order)
        self.assertIn("write_watch_later", call_order)
        self.assertLess(call_order.index("reset_sub_timing"), call_order.index("write_watch_later"))


if __name__ == "__main__":
    unittest.main()
