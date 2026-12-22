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


def _direct(title, url="https://cdn.example/a1b2c3d4e5f60718.mp4", size="864.97 MB", addon="FilmsDrive", **extra):
    return {"stream_title": title, "title": title, "url": url, "is_http": True, "size": size,
            "addon_name": addon, "addon_names": [addon], **extra}


class TestVerdict(unittest.TestCase):
    def test_judged_once_and_cached_per_title_year_and_mode(self):
        s = _direct("Rizwan (2020) 1080p WEB-DL")
        from src import title_match
        with patch.object(title_match, "judge_stream", wraps=title_match.judge_stream) as judge:
            for _ in range(3):
                self.assertEqual(sm.movie_stream_verdict(s, "Rizwan", "2020"), sm.MATCH_UNKNOWN)
            self.assertEqual(judge.call_count, 1)
            sm.movie_stream_verdict(s, "Rizwan", "2019")  # another year: judged again
            self.assertEqual(judge.call_count, 2)

    def test_wrong_year_is_proof_only_in_a_file_name(self):
        in_file = _direct("Love 1080p", url="https://cdn.example/Love.2008.1080p.BluRay.mkv")
        self.assertEqual(sm.classify_movie_stream(in_file, "Love", "2015"), (sm.MATCH_MISMATCH, True))
        in_label = _direct("Love (2008) 1080p")
        self.assertEqual(sm.classify_movie_stream(in_label, "Love", "2015"), (sm.MATCH_MISMATCH, False))

    def test_real_file_of_another_year_beats_a_searched_title_label(self):
        # A bridge names the file after the search ("Up.1976...") while the
        # link is another film: the real file's other year decides.
        wrong = _direct("VegaFilms 1080p", url="https://cdn.example/Denise.Calls.Up.1995.1080p.BluRay.mkv",
                        behaviorHints={"filename": "Up.1976.1080p.BluRay.REMUX.mkv"})
        self.assertEqual(sm.classify_movie_stream(wrong, "Up!", "1976"), (sm.MATCH_MISMATCH, True))
        # A translated title of the same year is still this film.
        translated = _direct("1080p", url="https://cdn.example/Oben.2009.1080p.BluRay.mkv",
                             behaviorHints={"filename": "Up.2009.1080p.BluRay.mkv"})
        self.assertEqual(sm.classify_movie_stream(translated, "Up", "2009"), (sm.MATCH_UNKNOWN, False))

    def test_strict_mode_needs_the_title_for_title_searched_direct_links(self):
        label_only = _direct("HostCloud - Instant [1080p]", name="HostCloud [Instant]")
        self.assertEqual(sm.movie_stream_verdict(dict(label_only), "Rizwan", None, strict=True), sm.MATCH_MISMATCH)
        # Found by IMDb/TMDB ID: the ID proves the film, labels need not name it.
        by_id = dict(label_only, id_lookup=True)
        self.assertEqual(sm.movie_stream_verdict(by_id, "Rizwan", None, strict=True), sm.MATCH_UNKNOWN)

    def test_mirrors_of_a_proven_wrong_file_are_rejected_and_marked(self):
        wrong = _direct("Rizwan - HostCloud - FSL Server [720p]", url=WRONG_FILE)
        mirror = _direct("Rizwan - HostCloud - Instant [720p]", url="https://video-downloads.googleusercontent.com/x")
        other = _direct("Rizwan - HostCloud - Instant [1080p]", url="https://video-downloads.googleusercontent.com/y",
                        size="2.06 GB")
        kept, rejected = sm.filter_movie_streams([wrong, mirror, other], "Rizwan", "2020", strict=True)
        self.assertEqual(kept, [other])
        self.assertIn(mirror, rejected)
        self.assertTrue(mirror[sm.TITLE_VERDICT_KEY]["mirror_of_wrong_file"])
        # Later readers see the same verdict without judging again.
        self.assertEqual(sm.movie_stream_verdict(mirror, "Rizwan", "2020", strict=True), sm.MATCH_MISMATCH)

    def test_label_only_rejections_do_not_take_mirrors(self):
        label_wrong = _direct("Riwaj (2019) 720p", url="https://video-downloads.googleusercontent.com/z")
        same_size = _direct("Rizwan - HostCloud - Instant [720p]", url="https://video-downloads.googleusercontent.com/w")
        kept, _rejected = sm.filter_movie_streams([label_wrong, same_size], "Rizwan", "2020", strict=True)
        self.assertEqual(kept, [same_size])

    def test_wrapper_keeps_its_contract(self):
        self.assertEqual(sm.match_stream_to_movie(_direct("Love (2008)"), target_title="Love", expected_year="2015"),
                         sm.MATCH_MISMATCH)
        self.assertEqual(sm.match_stream_to_movie(_direct("Love (2015) 1080p"), target_title="Love"),
                         sm.MATCH_UNKNOWN)


class TestTitleRule(unittest.TestCase):
    """The release-name rule (src/title_match.py) on real names from stream
    searches: correct films the old matcher rejected, and other films."""

    def check(self, title, year, good, bad):
        from src import title_match as tm
        for name in good:
            self.assertEqual(tm.judge_name(name, title, year), tm.MATCH, name)
        for name in bad:
            self.assertEqual(tm.judge_name(name, title, year), tm.OTHER, name)

    def test_numbers_and_short_titles(self):
        self.check("1917", 2019, ["1917.2019.iTA-ENG.Bluray.1080p.x264-CYBER.mkv", "1917 / 1917 (2019) BDRip 1080p",
                                  "🎬 1917 - (2019)"],
                   ["[VIDEO] Sega Dreamcast - 1917 (1998) [CD]"])
        self.check("RRR", 2022, ["RRR (2022)Malayalam 1080p HD AVC", "RRR (Rise Roar Revolt) (2022) 720p",
                                 "RRR. Рядом ревёт революция / RRR / Rise Roar Revolt (2022) BDRip 720p"], [])
        self.check("Blade Runner 2049", 2017, ["Blade Runner 2049 (2017) 2160p UHD BluRay"],
                   ["Blade Runner 2049 BTS interviews.mp4", "Blade Runner (1982) 1080p BluRay"])

    def test_alternative_names_and_spellings(self):
        self.check("Inception", 2010, ["Начало / Inception (2010) BDRip 1080p", "Incepcja - Inception *2010* [720p]",
                                       "Inception [iTunes 1080p]"], ["Origen (2010) [BluRay 720p]"])
        self.check("Deadpool & Wolverine", 2024, ["Deadpool and Wolverine (2024) 1080p", "Deadpool Wolverine (2024) 720p WEBRip"],
                   ["Deadpool 2 (2018) 1080p BluRay"])
        self.check("Dune: Part Two", 2024, ["Dune - Part Two - Dune - Parte due (2024) 1080p", "Dune.Part.Two.2024.1080p.WEB-DL"],
                   ["Dune (2021) 1080p BluRay"])
        self.check("The Matrix", 1999, ["thematrix.mkv", "The.Matrix.1999.1080p.BluRay.x265.mkv"],
                   ["The Matrix Reloaded (2003) 1080p", "The Matrix Trilogy (1999-2003) 1080p BluRay",
                    "Interstellar [EXTRAS ONLY] 2014 1080p"])

    def test_sequels_collections_and_other_films(self):
        self.check("Iron Man", 2008, ["Iron Man 1 (2008) 720p BRRip", "Iron.Man.2008.1080p.BluRay.x264"],
                   ["Iron Man 2 (2010) 1080p BluRay", "Iron Man Collection 720p", "Homem de Ferro 2008 [1080p]"])
        self.check("Family", 2023, ["Family (2023) 1080p WEB-DL"], ["Modern Family S01E01 1080p WEB-DL"])
        self.check("Rizwan", 2020, ["Rizwan 2020 WebRip 1080p Hindi DD 2.0 x264 ESub.mkv"],
                   ["Download Three Thousand Years of Longing (2022) WEB-DL English 720p -filmsdrives.com.mkv"])

    def test_youtube_made_up_file_name_is_not_evidence(self):
        video = {"url": "https://www.youtube.com/watch?v=PuhuMyd0P1M", "filename": "Rizwan (2020).mp4",
                 "stream_title": "YouTube [1080p] - YouTube • Latest Tamil Movies • 2:03:46 • Police Thriller",
                 "is_http": True, "addon_name": "YouTube", "addon_names": ["YouTube"]}
        self.assertEqual(sm.classify_movie_stream(video, "Rizwan", "2020")[0], sm.MATCH_MISMATCH)

    def test_labels_without_a_film_name_say_nothing(self):
        from src import title_match as tm
        # The stream's host ("HostCloud") comes with it, as a label word.
        for label in ("1080p | WEB | 2.85 GB | 👤 17", "HostCloud - Instant [1080p]", "YouTube • Netplex • 2:45:17"):
            self.assertEqual(tm.judge_name(label, "Jawan", 2023, labels=frozenset({"hostcloud"})), tm.UNKNOWN, label)


if __name__ == "__main__":
    unittest.main()
