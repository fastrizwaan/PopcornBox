import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    (Path(_schema_dir.name) / _schema_path.name).write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

from gi.repository import Gio
res_file = Path("build-dir/files/share/popcorn-box/popcornbox.gresource")
if res_file.exists():
    try:
        Gio.resources_register(Gio.Resource.load(str(res_file)))
    except Exception:
        pass

from src import window
from src.window_next_episode import next_episode_pill_state


def ticks(a, b, step=0.5):
    """Playback positions from a to b as the player reports them."""
    n = int(round((b - a) / step))
    return [round(a + i * step, 3) for i in range(n + 1)]


def run(times, duration=810.0, ending_from=None, autoplay=True, countdown_len=15.0):
    """Feed playback positions; return (visible, seconds_left) per tick."""
    state, out = None, []
    for t in times:
        ending = ending_from is not None and t >= ending_from
        visible, state, left = next_episode_pill_state(t, duration, ending, state, autoplay, countdown_len)
        out.append((visible, None if left is None else round(left, 1)))
    return out


class TestPillState(unittest.TestCase):
    def test_hidden_before_credits_and_last_seconds(self):
        self.assertEqual(run([700.0]), [(False, None)])

    def test_credits_start_countdown(self):
        # Credits from 778 s (as in the screenshot, 32 s before the end).
        times = ticks(778.0, 793.0)
        out = dict(zip(times, run(times, ending_from=778.0)))
        self.assertEqual([out[t] for t in (778.0, 779.0, 785.0, 793.0)],
                         [(True, 15.0), (True, 14.0), (True, 8.0), (True, 0.0)])

    def test_without_segments_shows_in_last_seconds_and_ends_before_eof(self):
        times = ticks(794.0, 809.0)
        out = dict(zip(times, run(times)))
        self.assertEqual(out[794.0], (False, None))
        self.assertEqual(out[795.0], (True, 14.5))  # deadline = end - 0.5 s
        self.assertEqual(out[809.0], (True, 0.5))

    def test_paused_countdown_does_not_run(self):
        times = ticks(778.0, 780.0) + [780.0, 780.0]
        out = run(times, ending_from=778.0)
        self.assertEqual([left for _v, left in out[-3:]], [13.0, 13.0, 13.0])

    def test_seek_restarts_countdown(self):
        times = [778.0, 778.5] + ticks(785.0, 790.0)
        out = dict(zip(times, run(times, ending_from=778.0)))
        self.assertEqual(out[785.0][1], 15.0)  # 6.5 s jump: restarted at 785
        self.assertEqual(out[790.0][1], 10.0)

    def test_autoplay_off_shows_pill_without_timer(self):
        self.assertEqual(run([778.0], ending_from=778.0, autoplay=False), [(True, None)])

    def test_end_of_file_hides(self):
        self.assertEqual(run([810.0], ending_from=778.0), [(False, None)])


class TestPillWindow(unittest.TestCase):
    def make_win(self, autoplay=True, has_next=True, ending=True):
        win = MagicMock()
        win.next_ep_dismissed = False
        win.next_ep_auto_triggered = False
        win._next_episode_transition_in_progress = False
        win._next_ep_countdown = None
        win._is_auto_play_next_enabled.return_value = autoplay
        win._has_next_episode.return_value = has_next
        win._ending_segment_active.return_value = ending
        win._update_next_episode_pill = window.PopcornBoxWindow._update_next_episode_pill.__get__(win, window.PopcornBoxWindow)
        return win

    def test_countdown_label_and_autoplay(self):
        win = self.make_win()
        win._update_next_episode_pill(778.0, 810.0)
        win.next_ep_label.set_text.assert_called_with("15s")
        win._set_next_episode_banner_visible.assert_called_with(True)
        for t in ticks(778.5, 785.5):
            win._update_next_episode_pill(t, 810.0)
        win.next_ep_label.set_text.assert_called_with("8s")
        win._try_play_next_episode.assert_not_called()
        for t in ticks(786.0, 793.5):
            win._update_next_episode_pill(t, 810.0)
        win._try_play_next_episode.assert_called_once()

    def test_cancelled_hides_and_never_plays(self):
        win = self.make_win()
        win.next_ep_dismissed = True
        win._update_next_episode_pill(800.0, 810.0)
        win._set_next_episode_banner_visible.assert_called_with(False)
        win._try_play_next_episode.assert_not_called()

    def test_no_next_episode(self):
        win = self.make_win(has_next=False)
        win._update_next_episode_pill(800.0, 810.0)
        win._set_next_episode_banner_visible.assert_called_with(False)

    def test_autoplay_off_no_timer(self):
        win = self.make_win(autoplay=False)
        win._update_next_episode_pill(800.0, 810.0)
        win.next_ep_label.set_visible.assert_called_with(False)
        win.next_ep_dismiss_btn.set_tooltip_text.assert_called_with("Dismiss")
        win._set_next_episode_banner_visible.assert_called_with(True)


if __name__ == "__main__":
    unittest.main()
