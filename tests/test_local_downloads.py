"""Continue plays the downloaded copy (local_downloads.py)."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import database, local_downloads  # noqa: E402
from src.window_play_queue import PlayQueueMixin  # noqa: E402

MAGNET = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"


class TestDownloadStream(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        base = patch.object(database, "BASE_DIR", Path(self.tmp) / "popcorn-box")
        base.start()
        self.addCleanup(base.stop)
        os.makedirs(database.BASE_DIR, exist_ok=True)
        database.clear_downloads()
        self.addCleanup(database.clear_downloads)

    def http(self, h, item_id, finished, season=None, episode=None):
        path = os.path.join(self.tmp, f"{h}.mp4")
        Path(path + ("" if finished else ".part")).write_bytes(b"video")
        database.add_download(h, "Robots", item_id=item_id, media_type="movie", season=season, episode=episode,
                              is_http=True, url="https://cdn.example/x.m3u8", file_path=path)
        return path

    def test_finished_http_download_plays_its_file(self):
        path = self.http("http_a", "tmdb:9928", finished=True)
        stream = local_downloads.download_stream(["tt0358082", "tmdb:9928"])
        self.assertEqual(stream["url"], path)
        self.assertTrue(stream["is_local"])
        self.assertEqual(stream["from_download"], "http_a")

    def test_partial_http_download_is_not_played(self):
        self.http("http_b", "tmdb:9928", finished=False)
        self.assertIsNone(local_downloads.download_stream(["tmdb:9928"]))

    def test_torrent_download_plays_through_its_torrent(self):
        database.add_download("0123456789abcdef0123456789abcdef01234567", "Robots", magnet=MAGNET, file_index=2,
                              item_id="tt0358082", media_type="movie", is_download_only=True)
        stream = local_downloads.download_stream(["tt0358082"])
        self.assertEqual(stream["magnet"], MAGNET)
        self.assertEqual(stream["file_index"], 2)
        self.assertTrue(stream["from_download"])

    def test_only_the_same_title_and_episode(self):
        self.http("http_c", "tt1", finished=True, season=1, episode=2)
        self.assertIsNone(local_downloads.download_stream(["tt2"]))
        self.assertIsNone(local_downloads.download_stream(["tt1"]))  # the series, no episode
        self.assertIsNone(local_downloads.download_stream(["tt1"], 1, 3))
        self.assertIsNotNone(local_downloads.download_stream(["tt1"], "1", "2"))

    def test_download_goes_first_once(self):
        local = {"url": "/x.mp4", "is_local": True, "from_download": "h"}
        web = {"url": "https://cdn.example/a.m3u8"}
        queue = local_downloads.with_download_first(local, [dict(local), web])
        self.assertEqual(queue, [local, web])


class Queue(PlayQueueMixin):
    def __init__(self, stream):
        self.stream_request_id = 1
        self.stream_queue = [stream, {"url": "https://cdn.example/a.m3u8"}]
        self.stream_queue_index = 0
        self.stream_queue_title = "Robots"
        self._current_playing_item = {}
        self._play_stream = MagicMock()
        self._try_next_stream_in_queue = MagicMock()
        self.show_player_loading = MagicMock()
        self._start_stream_loading_watchdog = MagicMock()
        self._player_display_title = lambda t: t


class TestQueue(unittest.TestCase):
    def test_local_file_plays_and_a_missing_one_falls_through(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
            q = Queue({"url": f.name, "is_local": True, "from_download": "h"})
            q._play_current_stream_from_queue(1)
            q._play_stream.assert_called_once()
            self.assertEqual(q._play_stream.call_args[0][0], f.name)
        q = Queue({"url": "/gone/Robots.mp4", "is_local": True, "from_download": "h"})
        q._play_current_stream_from_queue(1)
        q._play_stream.assert_not_called()
        q._try_next_stream_in_queue.assert_called_once()

    def test_torrent_from_downloads_stays_a_download(self):
        q = Queue({"magnet": MAGNET, "url": MAGNET, "file_index": 0, "from_download": "h"})
        q.details_box = MagicMock()
        q.details_box.get_first_child.return_value = None
        with patch("src.player.play_magnet") as play_magnet:
            q._play_current_stream_from_queue(1)
        self.assertTrue(play_magnet.call_args.kwargs["is_download"])


class TestDetailsPlay(unittest.TestCase):
    def page(self, **kw):
        page = MagicMock(media_type="movie", is_channel=False, movie_stub={"id": "tt0358082", "title": "Robots"},
                         movie_details={}, remembered_working_stream=None, _user_explicitly_selected_stream=False,
                         _play_mode="remembered")
        page._playback_ids.return_value = ["tt0358082"]
        for k, v in kw.items():
            setattr(page, k, v)
        return page

    def test_continue_plays_the_download(self):
        from src.details_streams import DetailsStreamsMixin
        local = {"url": "/d/Robots.mp4", "is_local": True, "from_download": "h"}
        page = self.page()
        with patch.object(local_downloads, "download_stream", return_value=local):
            self.assertTrue(DetailsStreamsMixin._play_download_instead(page))
        queue = page.window.play_stream_with_failover.call_args[0][0]
        self.assertIs(queue[0], local)

    def test_play_best_and_a_picked_stream_do_not(self):
        from src.details_streams import DetailsStreamsMixin
        local = {"url": "/d/Robots.mp4", "is_local": True, "from_download": "h"}
        for page in (self.page(_play_mode="rules"), self.page(_user_explicitly_selected_stream=True)):
            with patch.object(local_downloads, "download_stream", return_value=local):
                self.assertFalse(DetailsStreamsMixin._play_download_instead(page))
            page.window.play_stream_with_failover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
