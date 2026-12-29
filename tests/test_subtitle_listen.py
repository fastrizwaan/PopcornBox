"""Subtitles are given their timing by listening (subtitle_listen, speech)."""
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

from src import growing_file, subtitle_autosync, window_subtitle_sync

if np is not None:
    from src import sound_reader, speech, subtitle_listen


def film(seed, count=400):
    """[(start, end)] of what is said in a made-up film."""
    rng, at, lines = random.Random(seed), 20.0, []
    for _ in range(count):
        length = rng.uniform(0.8, 3.5)
        lines.append((at, at + length))
        at += length + rng.choice([0.3, 0.6, 1.5, 4.0, 9.0]) * rng.uniform(0.7, 1.4)
    return lines


def heard(lines, seed=1):
    """What speech.speech_in() finds in it, with mistakes."""
    rng = np.random.default_rng(seed)
    sound = np.full(int((lines[-1][1] + 90) / speech.STEP), 0.15, np.float32)
    for start, end in lines:
        # Lines appear a little before they are noticed.
        sound[int((start + 0.25) / speech.STEP):int((end + 0.1) / speech.STEP)] = 0.8
    return np.clip(sound + rng.normal(0, 0.2, len(sound)), 0, 1).astype(np.float32)


def samples(sound):
    some = np.full_like(sound, np.nan)
    long = round(sound_reader.SAMPLE_SECONDS / speech.STEP)
    for start in sound_reader.sample_starts(len(sound) * speech.STEP):
        at = round(start / speech.STEP)
        some[at:at + long] = sound[at:at + long]
    return some


@unittest.skipIf(np is None, "needs numpy")
class TestMatch(unittest.TestCase):
    def assert_right(self, lines, wanted, found, share=0.95):
        self.assertIsNotNone(found)
        near = [abs(start * found.rate + subtitle_autosync.offset_of(found.parts, i) - right[0]) < 0.4
                for i, ((start, _end), right) in enumerate(zip(lines, wanted))]
        self.assertGreaterEqual(sum(near) / len(near), share)

    def test_a_shifted_file(self):
        right = film(1)
        lines = [(s + 7.3, e + 7.3) for s, e in right]
        self.assert_right(lines, right, subtitle_listen.match(lines, heard(right), True))
        self.assert_right(lines, right, subtitle_listen.match(lines, samples(heard(right)), False))

    def test_a_file_in_time_stays(self):
        right = film(2)
        found = subtitle_listen.match(right, heard(right), True)
        self.assertLess(subtitle_autosync.largest_move(found, [s for s, _ in right]),
                        window_subtitle_sync.SMALLEST_MOVE)

    def test_another_frame_rate(self):
        right = film(3)
        rate = 25 / 23.976
        lines = [(s / rate, e / rate) for s, e in right]
        found = subtitle_listen.match(lines, heard(right), True)
        self.assertAlmostEqual(found.rate, rate, 3)
        self.assert_right(lines, right, found)

    def test_breaks_that_were_cut_out(self):
        right = film(4)
        lines = [(s + 2 * (i >= 130) + 2 * (i >= 260), e + 2 * (i >= 130) + 2 * (i >= 260))
                 for i, (s, e) in enumerate(right)]
        found = subtitle_listen.match(lines, heard(right), True)
        self.assertEqual(len(found.parts), 3)
        self.assert_right(lines, right, found)

    def test_a_file_for_another_video_is_refused(self):
        sound = heard(film(5))
        for seed in range(20, 26):
            self.assertIsNone(subtitle_listen.match(film(seed), sound, True))
            self.assertIsNone(subtitle_listen.match(film(seed), samples(sound), False))

    def test_too_little_to_go_by(self):
        right = film(6)
        self.assertIsNone(subtitle_listen.match(right[:20], heard(right), True))
        self.assertIsNone(subtitle_listen.match(right, np.full(9000, np.nan, np.float32), False))


@unittest.skipIf(np is None, "needs numpy")
class TestSpeech(unittest.TestCase):
    def test_silence_and_noise_are_no_speech(self):
        noise = np.random.default_rng(1).normal(0, 0.01, speech.RATE * 8).astype(np.float32)
        for sound in (np.zeros(speech.RATE * 8, np.float32), noise):
            found = speech.speech_in(sound, lambda: False)
            self.assertAlmostEqual(len(found) * speech.STEP, 8, delta=0.1)
            self.assertLess(float(found.mean()), 0.2)

    def test_it_can_be_stopped(self):
        self.assertIsNone(speech.speech_in(np.zeros(speech.RATE * 8, np.float32), lambda: True))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_the_reader_keeps_the_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "sound.mka")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=40", "-c:a", "flac", path],
                           check=True)
            sound = sound_reader.Sound({"url": path, "headers": {}, "hls": False, "audio": None}, lambda: False)
            self.assertAlmostEqual(len(sound.speech()) * speech.STEP, 40, delta=0.2)
            self.assertAlmostEqual(len(sound.speech(10, 5)) * speech.STEP, 5, delta=0.2)
            broken = sound_reader.Sound({"url": path, "headers": {}, "hls": False, "audio": {"index": 3}}, lambda: False)
            with self.assertRaises(sound_reader.Unheard):
                broken.speech()


class TestWhenItListens(unittest.TestCase):
    def window(self, **more):
        window = window_subtitle_sync.SubtitleSyncMixin()
        window._autosync_current = lambda job: True
        window._playback_ready = True
        for name, value in more.items():
            setattr(window, name, value)
        return window

    def test_off(self):
        window = self.window(_file_on_disk=mock.Mock())
        with mock.patch.object(window_subtitle_sync.app_prefs, "get", return_value="never"):
            self.assertIsNone(window._autosync_listen({"film": "/f.mkv"}))
        window._file_on_disk.assert_not_called()

    @unittest.skipIf(np is None, "needs numpy")
    def test_files_only_leaves_streams_alone(self):
        window = self.window(_sound_source=mock.Mock())
        with mock.patch.object(window_subtitle_sync.app_prefs, "get", return_value="files"):
            self.assertIsNone(window._autosync_listen({"film": "https://host.example/f.mkv"}))
        window._sound_source.assert_not_called()

    def test_after_a_failed_comparison_only_files_are_heard(self):
        for references in ([], [[1.0] * 30]):
            window = self.window(_autosync_references=lambda job, r=references: r, _synced_text=lambda *a: None,
                                 _autosync_listen=mock.Mock(return_value=None))
            job = {"film": "/f.mkv", "others": []}
            window._autosync_work(job)
            window._autosync_listen.assert_called_once_with(job, only_files=bool(references))

    @unittest.skipIf(np is None, "needs numpy")
    def test_a_refused_stream_is_not_heard(self):
        window = self.window(_sound_source=mock.Mock())
        with mock.patch.object(window_subtitle_sync.app_prefs, "get", return_value="always"):
            self.assertIsNone(window._autosync_listen({"film": "https://host.example/f.mkv"}, only_files=True))
        window._sound_source.assert_not_called()

    @unittest.skipIf(np is None, "needs numpy")
    def test_a_huge_stream_is_not_read_twice(self):
        source = {"url": "https://host.example/f.mkv", "of": None, "hls": False, "headers": {}, "length": 3600.0,
                  "size": 40_000_000_000}
        with mock.patch.object(sound_reader, "Sound") as sound:
            with self.assertRaises(window_subtitle_sync._NotHeard):
                self.window()._heard_speech({}, source, False)
        sound.assert_not_called()

    def test_a_running_download_is_not_whole(self):
        going = [True]
        with mock.patch.object(growing_file, "_ensure_server", return_value=1), \
                mock.patch.dict(growing_file._files, clear=True):
            url = growing_file.url_for("/x/f.mkv.part", lambda: going[0])
            self.assertTrue(growing_file.is_growing(url))
            going[0] = False
            self.assertFalse(growing_file.is_growing(url))
        self.assertFalse(growing_file.is_growing("https://host.example/f.mkv"))

    def test_the_player_comes_first(self):
        mpv = SimpleNamespace(paused_for_cache=False, demuxer_cache_duration=3.0, duration=3600.0, time_pos=10.0)
        window = self.window(mpv=mpv)
        self.assertFalse(window._player_has_enough())
        mpv.demuxer_cache_duration = 40.0
        self.assertTrue(window._player_has_enough())
        mpv.paused_for_cache = True
        self.assertFalse(window._player_has_enough())


if __name__ == "__main__":
    unittest.main()
