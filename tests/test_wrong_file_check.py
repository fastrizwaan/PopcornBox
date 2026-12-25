"""A stream named right that holds another film (src/wrong_file_check.py,
stream_matching.query_filename / drop_same_file_siblings)."""
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import stream_matching as sm
from src import wrong_file_check as wfc

R2 = ("https://x.r2.cloudflarestorage.com/hax/f7942b8483b0407d9ba5316b74e5c232?X-Amz-Expires=28800"
      "&response-content-disposition=attachment%3B%20filename%3D%22Download%20Three%20Thousand%20Years%20of"
      "%20Longing%20%282022%29%20WEB-DL%20English%20720p%20-filmsdrives.com.mkv%22&X-Amz-Signature=2f")


def _stream(url, title, size="864.97 MB", addon="FilmsDrive"):
    return {"url": url, "stream_title": f"{title} • 720 • {size}", "title": "HostCloud", "name": "HostCloud",
            "filename": title, "addon_name": addon, "addon_names": [addon], "size": size, "is_http": True}


class TestUrlFilename(unittest.TestCase):
    def test_content_disposition_name_is_read(self):
        self.assertTrue(sm.get_stream_url_filename(R2).startswith("Download Three Thousand Years of Longing (2022)"))

    def test_path_name_still_wins(self):
        self.assertEqual(sm.get_stream_url_filename("https://h/a/Rizwan.2020.mkv?filename=other.mkv"), "Rizwan.2020.mkv")

    def test_wrong_movie_link_is_a_mismatch(self):
        s = _stream(R2, "Rizwan - HostCloud - FSL Server [720p]")
        self.assertEqual(sm.match_stream_to_movie(s, target_title="Rizwan", expected_year="2020"), sm.MATCH_MISMATCH)

    def test_mirrors_of_the_same_file_go_too(self):
        bad = _stream(R2, "Rizwan - HostCloud - FSL Server [720p]")
        mirror = _stream("https://video-downloads.googleusercontent.com/abc", "Rizwan - HostCloud - Instant [720p]")
        other_size = _stream("https://video-downloads.googleusercontent.com/def", "Rizwan - Instant [1080p]", size="2.06 GB")
        other_site = _stream("https://cdn.example/x.mp4", "Rizwan 720p", addon="FilmCrate")
        kept = sm.drop_same_file_siblings([mirror, other_size, other_site], [bad])
        self.assertEqual(kept, [other_size, other_site])


class TestJudge(unittest.TestCase):
    def test_runtime_far_off_is_flagged(self):
        verdict, detail = wfc.judge("Rizwan", "130 min", 6501.5)
        self.assertEqual(verdict, wfc.VERDICT_RUNTIME)
        self.assertEqual(detail, "1h 48m|2h 10m")

    def test_small_differences_are_fine(self):
        self.assertEqual(wfc.judge("Rizwan", 130, 125 * 60)[0], None)   # 5 min
        self.assertEqual(wfc.judge("Short", 40, 50 * 60)[0], None)      # 10 min < 15

    def test_container_title_naming_another_film(self):
        verdict, detail = wfc.judge("Rizwan", None, 0, "Three Thousand Years of Longing (2022) 720p WEB-DL")
        self.assertEqual(verdict, wfc.VERDICT_TITLE)

    def test_uninformative_container_titles_are_ignored(self):
        self.assertEqual(wfc.judge("Rizwan", None, 0, "filmsdrives.com")[0], None)
        self.assertEqual(wfc.judge("Rizwan", None, 0, "Rizwan (2020) 1080p WEB-DL")[0], None)

    def test_much_longer_file_is_another_one(self):
        self.assertEqual(wfc.judge("Example", "111 min", 18768), (wfc.VERDICT_LENGTH, "5h 13m|1h 51m"))
        self.assertEqual(wfc.judge("Short", 20, 45 * 60)[0], wfc.VERDICT_RUNTIME)  # not an hour longer
        self.assertEqual(wfc.judge("Example", 111, 170 * 60)[0], wfc.VERDICT_RUNTIME)  # a long cut

    def test_name_the_server_gives(self):
        other = "Red.Hill.The.Lonely.Club.S01.1080p.WEB-DL.x265.mkv"
        self.assertEqual(wfc.judge("Red Mill: Vol. 1", None, 0, file_name=other), (wfc.VERDICT_TITLE, other))
        self.assertEqual(wfc.judge("Red Mill: Vol. 1", None, 0, file_name="Red Mill Vol.1 2003 1080p.mkv")[0], None)
        self.assertEqual(wfc.judge("Red Mill: Vol. 1", None, 0, file_name="rm1.mkv")[0], None)

    def test_served_file_name(self):
        response = MagicMock(headers={"Content-Disposition": "attachment; filename=Red.Hill.S01.1080p.mkv"})
        response.__enter__.return_value = response
        with patch("urllib.request.urlopen", return_value=response) as asked:
            self.assertEqual(wfc.served_file_name("https://files.example/api/file/ab?download", {"Referer": ""}),
                             "Red.Hill.S01.1080p.mkv")
            self.assertEqual(wfc.served_file_name("https://files.example/Red.Hill.2003.mkv"), "")
            self.assertEqual(wfc.served_file_name("magnet:?xt=urn:btih:abc"), "")
        asked.assert_called_once()
        with patch("urllib.request.urlopen", side_effect=OSError):
            self.assertEqual(wfc.served_file_name("https://files.example/api/file/ab"), "")

    def test_much_longer_file_is_left_for_the_next_stream(self):
        from src.window_player_loading import PlayerLoadingMixin
        win = MagicMock(stream_request_id=3, stream_queue=[{}, {}], stream_queue_index=0)
        win.mpv.path = "p"
        PlayerLoadingMixin._on_wrong_file(win, 3, "p", wfc.VERDICT_LENGTH, "5h 13m|1h 51m", "Example")
        win._skip_wrong_file.assert_called_once_with(3)

    def test_runtime_parsing(self):
        self.assertEqual(wfc.runtime_minutes("130 min"), 130)
        self.assertEqual(wfc.runtime_minutes("2h 10m"), 130)
        self.assertEqual(wfc.runtime_minutes(None), None)


if __name__ == "__main__":
    unittest.main()
