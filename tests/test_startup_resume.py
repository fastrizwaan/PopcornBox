"""Kept torrents resume at startup in the background, one at a time (src/player.py)."""
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import player


def _rec(h, finished=False, paused=False, http=False):
    return {"info_hash": h, "magnet": "" if http else f"magnet:?xt=urn:btih:{h}",
            "finished": finished, "paused": paused, "is_http": http}


class TestPlan(unittest.TestCase):
    def test_unfinished_first_then_seeding_with_limits(self):
        downloads = [_rec("s1", finished=True), _rec("d1"), _rec("s2", finished=True),
                     _rec("d2"), _rec("d3"), _rec("p", paused=True), _rec("h", http=True)]
        plan = player.plan_startup_resume(downloads, max_downloads=2, max_seeding=1)
        self.assertEqual([d["info_hash"] for d in plan], ["d1", "d2", "s1"])

    def test_zero_limits_resume_nothing(self):
        self.assertEqual(player.plan_startup_resume([_rec("d"), _rec("s", finished=True)], 0, 0), [])


class TestSequentialResume(unittest.TestCase):
    def test_starts_one_at_a_time_and_waits_while_streaming(self):
        A, B, C = "a" * 40, "b" * 40, "c" * 40
        records = [_rec(A), _rec(B), _rec(C, finished=True)]
        prefs = {"torrent_max_resumed_downloads": 5, "torrent_max_seeding": 5}
        events = []
        done = threading.Event()

        def fake_start(magnet, *_a):
            h = magnet.rsplit(":", 1)[1]
            with player._engines_lock:
                # The previous torrent must have registered before this one starts.
                events.append((h, sorted(player._engines), sorted(player._launching_engines)))
                player._launching_engines.add(h)

            def register():
                time.sleep(0.05)
                with player._engines_lock:
                    player._launching_engines.discard(h)
                    player._engines[h] = object()
                if len(events) == len(records):
                    done.set()
            threading.Thread(target=register, daemon=True).start()

        started = threading.Event()
        real_sleep = time.sleep

        with patch.object(player, "_engines", {}), \
             patch.object(player, "_launching_engines", set()), \
             patch.object(player, "_streaming_hash", "playing"), \
             patch.object(player, "RESUME_GAP_SECONDS", 0.01), \
             patch.object(player, "prune_kept_downloads", lambda *a, **k: started.set() or []), \
             patch.object(player, "download_magnet_background", fake_start), \
             patch("src.player.time.sleep", lambda s: real_sleep(min(s, 0.02))), \
             patch("src.app_prefs.get", lambda k: prefs[k]), \
             patch("src.database.get_downloads", lambda: records):
            player.init_background_downloads()
            self.assertTrue(started.wait(2))
            real_sleep(0.2)
            self.assertEqual(events, [], "nothing starts while something is streaming")
            player._streaming_hash = None
            self.assertTrue(done.wait(5))

        self.assertEqual([e[0] for e in events], [A, B, C])
        self.assertEqual(events[1][1:], ([A], []))
        self.assertEqual(events[2][1:], ([A, B], []))


class TestSchedule(unittest.TestCase):
    def test_waits_for_ready_then_starts_once(self):
        callbacks = []
        ready = {"v": False}
        with patch.object(player, "_resume_scheduled", False), \
             patch.object(player.GLib, "timeout_add_seconds", lambda _s, cb: callbacks.append(cb)), \
             patch.object(player, "init_background_downloads") as start:
            player.schedule_background_resume(lambda: ready["v"])
            player.schedule_background_resume(lambda: True)  # ignored: already scheduled
            self.assertEqual(len(callbacks), 1)
            tick = callbacks[0]
            for _ in range(5):
                self.assertTrue(tick())  # not ready yet: keep polling
            start.assert_not_called()
            ready["v"] = True
            self.assertFalse(tick())
            start.assert_called_once()

    def test_gives_up_waiting_after_the_maximum(self):
        callbacks = []
        with patch.object(player, "_resume_scheduled", False), \
             patch.object(player.GLib, "timeout_add_seconds", lambda _s, cb: callbacks.append(cb)), \
             patch.object(player, "init_background_downloads") as start:
            player.schedule_background_resume(lambda: False)
            tick = callbacks[0]
            while tick():
                pass
            start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
