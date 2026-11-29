"""Resuming deep into a stream whose host ignores HTTP Range (src/window_tracks.py).

Such a host (Google's video-downloads CDN) always sends the whole file, so the
seek proxy has to download everything up to the resume point before a frame
plays. When another stream is queued, playback moves on to it instead.
"""
import sys
import threading
import types
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import seek_proxy, window_tracks
from src.window_tracks import TracksMixin

SLOW = "https://video-downloads.googleusercontent.com/abc"
FAST = "https://fast.example/video.mkv"
TORRENT = "magnet:?xt=urn:btih:" + "a" * 40


class _Settings:
    def __init__(self, hosts=()):
        self.store = {window_tracks.RANGE_IGNORING_HOSTS_KEY: list(hosts)}

    def get(self, key, default=None):
        return self.store.get(key, default)

    def set(self, key, value):
        self.store[key] = value


def _patch_settings(settings):
    return patch.multiple("src.database", get_setting=settings.get, set_setting=settings.set)


class TestQueueOrder(unittest.TestCase):
    def test_known_slow_host_goes_last_on_deep_resume(self):
        queue = [{"url": SLOW}, {"url": FAST}, {"magnet": TORRENT}]
        with _patch_settings(_Settings(["video-downloads.googleusercontent.com"])):
            self.assertEqual(window_tracks.order_for_deep_resume(queue, 3011),
                             [{"url": FAST}, {"magnet": TORRENT}, {"url": SLOW}])
            # Near the start nothing changes: little has to be downloaded.
            self.assertEqual(window_tracks.order_for_deep_resume(queue, 30), queue)

    def test_nothing_better_keeps_the_order(self):
        queue = [{"url": SLOW}, {"url": SLOW + "2"}]
        with _patch_settings(_Settings(["video-downloads.googleusercontent.com"])):
            self.assertEqual(window_tracks.order_for_deep_resume(queue, 3011), queue)

    def test_hosts_are_remembered_once(self):
        settings = _Settings()
        with _patch_settings(settings):
            window_tracks.remember_range_ignoring_host(SLOW)
            window_tracks.remember_range_ignoring_host(SLOW + "?x=1")
            self.assertEqual(settings.store[window_tracks.RANGE_IGNORING_HOSTS_KEY],
                             ["video-downloads.googleusercontent.com"])
            self.assertTrue(window_tracks.is_range_ignoring_url(SLOW))
            self.assertFalse(window_tracks.is_range_ignoring_url(FAST))


class _Mpv(types.SimpleNamespace):
    def __setitem__(self, key, value):
        self.options = {**getattr(self, "options", {}), key: value}


class _Win(TracksMixin):
    def __init__(self, queue, start):
        self.stream_queue = queue
        self.stream_queue_index = 0
        self.stream_request_id = 7
        self.mpv = _Mpv(path=SLOW, seekable=False, pause=False, command=MagicMock())
        self._seek_proxy_candidate = {"url": SLOW, "headers": {}, "request_id": 7, "start": start}
        self.played = []
        self.toasts = []

    def _play_current_stream_from_queue(self, request_id):
        self.played.append((request_id, self.stream_queue_index))

    def _show_toast(self, msg, *a, **k):
        self.toasts.append(msg)

    def _arm_track_plan(self, url):
        self.armed = url

    def _on_audio_preloaded_hook(self):
        pass


class TestHookDecision(unittest.TestCase):
    def _run(self, win):
        done = threading.Event()
        idle_calls = []
        with patch.object(seek_proxy, "prepare", return_value=(seek_proxy.RESULT_PROXIED, "http://127.0.0.1:1/seek/x/v")), \
             patch.object(seek_proxy, "close_all") as close_all, \
             patch.object(window_tracks.GLib, "idle_add", lambda fn, *a: idle_calls.append((fn, a))), \
             _patch_settings(_Settings()):
            handed_off = win._maybe_reload_through_seek_proxy(done.set)
            self.assertTrue(handed_off)
            self.assertTrue(done.wait(5), "the mpv hook must always be continued")
        for fn, args in idle_calls:
            fn(*args)
        return close_all

    def test_deep_resume_moves_to_the_next_stream(self):
        win = _Win([{"url": SLOW}, {"url": FAST}], start=3011.0)
        close_all = self._run(win)
        close_all.assert_called()
        self.assertTrue(win.mpv.pause, "the abandoned file must not play from 0")
        self.assertEqual(win.played, [(7, 1)])
        win.mpv.command.assert_not_called()  # no proxied reload
        self.assertTrue(win.toasts)

    def test_shallow_resume_uses_the_proxy(self):
        win = _Win([{"url": SLOW}, {"url": FAST}], start=30.0)
        self._run(win)
        self.assertEqual(win.played, [])
        win.mpv.command.assert_called_once()
        self.assertEqual(win.mpv.command.call_args[0][:2], ("loadfile", "http://127.0.0.1:1/seek/x/v"))

    def test_deep_resume_without_alternatives_uses_the_proxy(self):
        win = _Win([{"url": SLOW}], start=3011.0)
        self._run(win)
        self.assertEqual(win.played, [])
        self.assertFalse(win.mpv.pause)
        args = win.mpv.command.call_args[0]
        self.assertEqual(args[0], "loadfile")
        self.assertIn("start=3011.00", args)


class TestProgressEstimate(unittest.TestCase):
    def test_bytes_needed(self):
        self.assertEqual(seek_proxy.bytes_needed_for(3250, 6500, 2_000_000_000), 1_000_000_000)
        self.assertEqual(seek_proxy.bytes_needed_for(10, 0, 100), 0)
        self.assertEqual(seek_proxy.bytes_needed_for(9999, 100, 100), 100)


if __name__ == "__main__":
    unittest.main()
