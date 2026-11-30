import os
import tempfile
import unittest

from src import subtitle_fit as sf


def srt(last_end, cues=3):
    """SRT whose cues end at last_end seconds."""
    def ts(x):
        return f"{int(x) // 3600:02d}:{int(x) // 60 % 60:02d}:{int(x) % 60:02d},{int(round(x % 1 * 1000)) % 1000:03d}"
    step = last_end / cues
    return "\n".join(f"{i + 1}\n{ts(i * step)} --> {ts((i + 1) * step)}\nline {i}\n" for i in range(cues))


class TestSubtitleFit(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def file(self, name, text):
        path = os.path.join(self.dir.name, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_timeline_parsing(self):
        tl = sf.subtitle_timeline(self.file("a.srt", srt(1748.64)))
        self.assertEqual(tl["cues"], 3)
        self.assertAlmostEqual(tl["last"], 1748.64, places=2)
        self.assertEqual(sf.subtitle_timeline(self.file("empty.srt", "")), {"cues": 0})
        self.assertIsNone(sf.subtitle_timeline("https://x/a.srt"))
        self.assertIsNone(sf.subtitle_timeline(os.path.join(self.dir.name, "missing.srt")))

    def test_webvtt_cues_without_hours(self):
        vtt = "WEBVTT\n\n00:01.000 --> 00:04.500\nhello\n\n59:58.000 --> 1:00:02.250\nbye\n"
        tl = sf.subtitle_timeline(self.file("a.vtt", vtt))
        self.assertEqual(tl["cues"], 2)
        self.assertAlmostEqual(tl["first"], 1.0, places=2)
        self.assertAlmostEqual(tl["last"], 3602.25, places=2)

    def test_cunk_on_cinema_sources(self):
        # Real case: the iPlayer subtitle (last line 1748.6 s) and a
        # different cut (802.9 s), on the 1768.1 s and the 1624.0 s source.
        ip = self.file("ip.srt", srt(1748.64))
        other = self.file("other.srt", srt(802.88))
        # 1768 s source: the iPlayer file fits even when ranked second.
        best, good, _ = sf.pick_best_fit([(0, other), (1, ip)], 1768.1)
        self.assertEqual((best, good), (1, True))
        # 1624 s source (another edit): the iPlayer file runs past the end,
        # the other ends 13 minutes early; neither fits.
        best, good, _ = sf.pick_best_fit([(0, ip), (1, other)], 1624.0)
        self.assertFalse(good)
        self.assertFalse(sf.fits(sf.subtitle_timeline(ip), 1624.0))

    def test_closest_fit_wins_and_ties_keep_ranking(self):
        a = self.file("a.srt", srt(5300))
        b = self.file("b.srt", srt(5390))
        c = self.file("c.srt", srt(5390.5))
        best, good, _ = sf.pick_best_fit([(0, a), (1, b)], 5400)
        self.assertEqual((best, good), (1, True))
        best, _good, _ = sf.pick_best_fit([(0, b), (1, c)], 5400)
        self.assertEqual(best, 0)

    def test_unknown_timelines_keep_ranking(self):
        best, good, _ = sf.pick_best_fit([(0, "https://x/a.srt")], 1000)
        self.assertIsNone(best)
        self.assertFalse(good)
        self.assertIsNone(sf.fit_score({"cues": 3, "last": 10}, None))

    def test_allowed_gap(self):
        self.assertEqual(sf.allowed_gap(600), 180.0)
        self.assertAlmostEqual(sf.allowed_gap(7200), 864.0)


if __name__ == "__main__":
    unittest.main()
