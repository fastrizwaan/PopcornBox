import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src import sync_debug


class TestSubtitleAnalysis(unittest.TestCase):
    def _write(self, text, suffix=".srt"):
        fd, path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_srt_timeline(self):
        path = self._write("1\n00:00:01,500 --> 00:00:03,000\nhi\n\n2\n01:02:03,250 --> 01:02:05,000\nbye\n")
        info = sync_debug.analyze_subtitle_file(path)
        self.assertEqual(info["cues"], 2)
        self.assertAlmostEqual(info["first"], 1.5)
        self.assertAlmostEqual(info["last"], 3725.0)

    def test_vtt_and_ass_timelines(self):
        vtt = self._write("WEBVTT\n\n00:00:02.000 --> 00:00:04.000\nhi\n", ".vtt")
        self.assertEqual(sync_debug.analyze_subtitle_file(vtt)["cues"], 1)
        ass = self._write("[Events]\nDialogue: 0,0:00:05.00,0:00:07.50,Default,,0,0,0,,hi\n", ".ass")
        info = sync_debug.analyze_subtitle_file(ass)
        self.assertEqual(info["cues"], 1)
        self.assertAlmostEqual(info["last"], 7.5)

    def test_remote_path_not_read(self):
        self.assertIsNone(sync_debug.analyze_subtitle_file("https://example.com/a.srt"))

    def test_fps_drift(self):
        self.assertIn("no drift", sync_debug.fps_drift_note(23.976, 23.976))
        # mpv: sub-speed=25/23.976 plays subtitles timed for 23.976 fps at 25 fps.
        note = sync_debug.fps_drift_note(23.976, 25)
        self.assertIn("FPS MISMATCH", note)
        self.assertIn("sub-speed=1.04271", note)
        self.assertEqual(sync_debug.fps_drift_note(None, 24), "")

    def test_timeline_longer_than_video_names_fps_pair(self):
        # A subtitle timed for 23.976 fps on a 25 fps (PAL speed-up) video
        # runs 4.3% longer than the video.
        note = sync_debug.timeline_note({"cues": 900, "first": 10.0, "last": 3600 * 25 / 23.976}, 3600)
        self.assertIn("SUBTITLE LONGER THAN VIDEO", note)
        self.assertIn("23.976 fps subtitle on 25 fps video", note)

    def test_timeline_within_video(self):
        note = sync_debug.timeline_note({"cues": 900, "first": 10.0, "last": 3500.0}, 3600)
        self.assertNotIn("LONGER", note)


class TestSavedExternalApplies(unittest.TestCase):
    def test_rules(self):
        from src.window_subtitles import _saved_external_applies
        inbuilt = [{"type": "sub", "id": 1, "external": False}]
        only_external = [{"type": "sub", "id": 2, "external": True}]
        # A user's pick always applies.
        self.assertTrue(_saved_external_applies({"path": "/x.srt", "user": True}, inbuilt))
        # An automatic save never replaces the video's own subtitles...
        self.assertFalse(_saved_external_applies({"path": "/x.srt"}, inbuilt))
        # ...but is still used when the video has none.
        self.assertTrue(_saved_external_applies({"path": "/x.srt"}, only_external))
        self.assertTrue(_saved_external_applies({"path": "/x.srt"}, []))


if __name__ == "__main__":
    unittest.main()
