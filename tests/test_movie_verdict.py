"""One verdict per movie stream (stream_matching.classify_movie_stream /
movie_stream_verdict / filter_movie_streams)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import stream_matching as sm

WRONG_FILE = ("https://x.r2.cloudflarestorage.com/hax/f7942b8483b0407d9ba5316b74e5c232?X-Amz-Expires=1"
              "&response-content-disposition=attachment%3B%20filename%3D%22Three%20Thousand%20Years%20of%20Longing"
              "%20%282022%29%20720p.mkv%22")


def _direct(title, url="https://cdn.example/a1b2c3d4e5f60718.mp4", size="864.97 MB", addon="MoviesDrive", **extra):
    return {"stream_title": title, "title": title, "url": url, "is_http": True, "size": size,
            "addon_name": addon, "addon_names": [addon], **extra}


class TestVerdict(unittest.TestCase):
    def test_judged_once_and_cached_per_title_year_and_mode(self):
        s = _direct("Rizwan (2020) 1080p WEB-DL")
        with patch.object(sm, "_movie_mismatch_source", wraps=sm._movie_mismatch_source) as judge:
            for _ in range(3):
                self.assertEqual(sm.movie_stream_verdict(s, "Rizwan", "2020"), sm.MATCH_UNKNOWN)
            self.assertEqual(judge.call_count, 1)
            sm.movie_stream_verdict(s, "Rizwan", "2019")  # another year: judged again
            self.assertEqual(judge.call_count, 2)

    def test_wrong_year_is_proof(self):
        s = _direct("Love (2008) 1080p")
        self.assertEqual(sm.classify_movie_stream(s, "Love", "2015"), (sm.MATCH_MISMATCH, True))

    def test_strict_mode_needs_the_title_for_title_searched_direct_links(self):
        label_only = _direct("HubCloud - Instant [1080p] • Some Other Film")
        self.assertEqual(sm.movie_stream_verdict(dict(label_only), "Rizwan", None, strict=True), sm.MATCH_MISMATCH)
        # Found by IMDb/TMDB ID: the ID proves the film, labels need not name it.
        by_id = dict(label_only, id_lookup=True)
        self.assertEqual(sm.movie_stream_verdict(by_id, "Rizwan", None, strict=True), sm.MATCH_UNKNOWN)

    def test_mirrors_of_a_proven_wrong_file_are_rejected_and_marked(self):
        wrong = _direct("Rizwan - HubCloud - FSL Server [720p]", url=WRONG_FILE)
        mirror = _direct("Rizwan - HubCloud - Instant [720p]", url="https://video-downloads.googleusercontent.com/x")
        other = _direct("Rizwan - HubCloud - Instant [1080p]", url="https://video-downloads.googleusercontent.com/y",
                        size="2.06 GB")
        kept, rejected = sm.filter_movie_streams([wrong, mirror, other], "Rizwan", "2020", strict=True)
        self.assertEqual(kept, [other])
        self.assertIn(mirror, rejected)
        self.assertTrue(mirror[sm.TITLE_VERDICT_KEY]["mirror_of_wrong_file"])
        # Later readers see the same verdict without judging again.
        self.assertEqual(sm.movie_stream_verdict(mirror, "Rizwan", "2020", strict=True), sm.MATCH_MISMATCH)

    def test_label_only_rejections_do_not_take_mirrors(self):
        label_wrong = _direct("Riwaj (2019) 720p", url="https://video-downloads.googleusercontent.com/z")
        same_size = _direct("Rizwan - HubCloud - Instant [720p]", url="https://video-downloads.googleusercontent.com/w")
        kept, _rejected = sm.filter_movie_streams([label_wrong, same_size], "Rizwan", "2020", strict=True)
        self.assertEqual(kept, [same_size])

    def test_wrapper_keeps_its_contract(self):
        self.assertEqual(sm.match_stream_to_movie(_direct("Love (2008)"), target_title="Love", expected_year="2015"),
                         sm.MATCH_MISMATCH)
        self.assertEqual(sm.match_stream_to_movie(_direct("Love (2015) 1080p"), target_title="Love"),
                         sm.MATCH_UNKNOWN)


if __name__ == "__main__":
    unittest.main()
