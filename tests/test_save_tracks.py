"""Subtitles saved with a download, and the save icons in the track menus."""
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from src import (api, api_subtitles, clips, database, http_downloader, local_downloads, player,  # noqa: E402
                 subtitle_sidecars, window_track_save)
from src.window_subtitles import SubtitlesMixin  # noqa: E402

SRT = b"1\n00:00:01,000 --> 00:00:03,000\nHello\n\n2\n00:00:20,000 --> 00:00:22,000\nBye\n"


class _Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = {"downloads": []}
        for target, name, value in (
                (database, "_read_db", lambda: self.db), (database, "_write_db", lambda db: None),
                (http_downloader, "get_downloads_dir", lambda: self.dir),
                (api, "_parse_preferred_languages", lambda: ["en", "hi"])):
            p = patch.object(target, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)

    def path(self, name, data=b"x"):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def wait(self, done, seconds=40):
        end = time.monotonic() + seconds
        while not done():
            self.assertLess(time.monotonic(), end, "took too long")
            time.sleep(0.05)


class TestSidecars(_Store):
    def save(self, video, found, bodies, **more):
        def fetch(url):
            if url not in bodies:
                raise OSError("gone")
            return bodies[url]
        with patch.object(api, "get_subtitles", return_value=found), \
                patch.object(api_subtitles, "_fetch_subtitle_bytes", side_effect=fetch):
            return subtitle_sidecars.save(video, item_id="tt1", **more)

    def test_one_in_each_language_under_the_name_of_the_video(self):
        video = os.path.join(self.dir, "Ocean's Eleven, & more.mkv")
        found = [{"url": "http://a/1", "lang": "eng"}, {"url": "http://a/2", "lang": "eng"},
                 {"url": "http://a/3", "lang": "eng"}, {"url": "http://a/4", "lang": "hin"}]
        written = self.save(video, found, {
            "http://a/1": b"<html>gone</html>", "http://a/2": SRT, "http://a/3": SRT, "http://a/4": b"WEBVTT\n\n" + SRT})
        self.assertEqual([os.path.basename(p) for p in written],
                         ["Ocean's Eleven, & more.en.srt", "Ocean's Eleven, & more.hi.vtt"])
        self.assertEqual(subtitle_sidecars.best_for(video), written[0])
        self.assertEqual(self.save(video, found, {"http://a/2": SRT}), [])  # there already

    def test_a_deleted_download_and_files_of_a_torrent_are_left_alone(self):
        video = os.path.join(self.dir, "Film.mkv")
        found = [{"url": "http://a/1", "lang": "eng"}]
        self.assertEqual(self.save(video, found, {"http://a/1": SRT}, still_wanted=lambda: False), [])
        self.assertEqual(self.save(video, found, {"http://a/1": SRT}, avoid={os.path.join(self.dir, "Film.en.srt")}), [])
        self.assertEqual(os.listdir(self.dir), [])

    def test_deleting_takes_only_its_own_subtitles(self):
        video = self.path("Avatar.mkv")
        for name in ("Avatar.en.srt", "Avatar.hi.vtt", "Avatar 2.en.srt", "Avatar.The Way.en.srt", "Avatar.notes.srt"):
            self.path(name, SRT)
        http_downloader.delete_http_download("http_x", video)
        self.assertEqual(sorted(os.listdir(self.dir)), ["Avatar 2.en.srt", "Avatar.The Way.en.srt", "Avatar.notes.srt"])

    def test_the_subtitle_of_another_episode_is_not_used(self):
        first, second = self.path("Show.S01E01.mkv"), self.path("Show.S01E02.mkv")
        subtitle = self.path("Show.S01E01.en.srt", SRT)
        self.assertTrue(subtitle_sidecars.of_another_video(subtitle, second))
        self.assertFalse(subtitle_sidecars.of_another_video(subtitle, first))
        self.assertFalse(subtitle_sidecars.of_another_video(self.path("English.srt"), second))

    def torrent(self, index, season_folder="Show S01"):
        names = [f"{season_folder}/Show.E01.mkv", f"{season_folder}/Show.E02.mkv"]
        engine = SimpleNamespace(info_hash="abc", session_dir=self.dir, season=1, episode=index + 1,
                                 target={"path": names[index], "index": index},
                                 _files=lambda: [{"path": n} for n in names])
        engine._target_path = lambda: os.path.join(self.dir, engine.target["path"])
        return engine

    def test_a_torrent_gets_them_for_the_episode_that_was_downloaded(self):
        record = {"info_hash": "abc", "item_id": "tt1", "media_type": "series", "season": 1, "episode": 2,
                  "file_index": 1, "is_download_only": True}
        self.db["downloads"].append(record)
        with patch.object(api, "get_subtitles", return_value=[{"url": "http://a/1", "lang": "eng"}]), \
                patch.object(api_subtitles, "_fetch_subtitle_bytes", return_value=SRT):
            self.assertIsNone(subtitle_sidecars.save_for_torrent(self.torrent(0)))  # the first one plays
            record["is_download_only"] = False
            self.assertIsNone(subtitle_sidecars.save_for_torrent(self.torrent(1)))  # only streamed
            record["is_download_only"] = True
            self.assertEqual(os.listdir(self.dir), [])
            video = subtitle_sidecars.save_for_torrent(self.torrent(1))  # its folder is not there yet
            self.wait(lambda: subtitle_sidecars.files_for(video), 5)
        self.assertEqual(os.listdir(os.path.join(self.dir, "Show S01")), ["Show.E02.en.srt"])

    def test_the_torrent_asks_again_until_it_is_at_that_episode(self):
        from src import libtorrent_stream
        stopped, answers = threading.Event(), [None, "/E02", "/E02"]
        engine = SimpleNamespace(stopped=stopped, stats=lambda: {"progress": 0.1}, info_hash="abc", target={"index": 1},
                                 _target_path=lambda: "/E02", _save_resume_data=lambda **k: None)
        naps = []

        def nap(_seconds):
            naps.append(1)
            if len(naps) == 4:
                stopped.set()
        with patch.object(subtitle_sidecars, "save_for_torrent", side_effect=answers) as asked, \
                patch.object(libtorrent_stream, "time", SimpleNamespace(time=time.time, sleep=nap)):
            libtorrent_stream.TorrentStreamEngine._start_monitor(engine)
            self.assertTrue(stopped.wait(5))
        self.assertEqual(asked.call_count, 2)

    def test_a_link_that_names_its_format_is_left_to_ffmpeg(self):
        self.assertNotIn("hls", clips._input("https://x/hls/a.mp4?b=1", {}, True))
        self.assertIn("hls", clips._input("https://x/film?token=1", {}, True))

    def test_shown_unless_something_else_was_chosen(self):
        def applies(chosen=None, saved=None, tracks=()):
            win = SimpleNamespace(_get_saved_subtitle_preference=lambda: chosen,
                                  _get_saved_external_subtitle=lambda: saved, mpv=SimpleNamespace(track_list=list(tracks)))
            return SubtitlesMixin._saved_sidecar_applies(win)
        inside = {"type": "sub", "id": 1, "lang": "en"}
        self.assertTrue(applies())
        self.assertFalse(applies({"disabled": True}))
        self.assertFalse(applies(saved={"user": True}))
        self.assertFalse(applies(tracks=[inside]))


class _Host(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = self.server.files.get(self.path) or self.server.files.get(self.path.split("?")[0])
        if self.path.startswith("/text") and not self.headers.get("Referer"):
            body = None
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args):
        pass


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class TestWithFfmpeg(_Store):
    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.media, True)
        with open(os.path.join(cls.media, "s.srt"), "wb") as f:
            f.write(SRT)
        cls.film = os.path.join(cls.media, "film.mkv")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:r=10:d=60",
             "-f", "lavfi", "-i", "sine=300:d=60", "-f", "lavfi", "-i", "sine=900:d=60",
             "-i", os.path.join(cls.media, "s.srt"), "-i", os.path.join(cls.media, "s.srt"),
             "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-map", "4", "-c:v", "mpeg4", "-g", "10", "-c:a:0", "aac",
             "-c:a:1", "ac3", "-c:s:0", "ass", "-c:s:1", "srt", cls.film], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", cls.film, "-map", "0:v", "-map", "0:a:0", "-c:a", "copy",
                        "-c:v", "mpeg2video", "-hls_time", "10", "-hls_list_size", "0", "-hls_segment_filename",
                        os.path.join(cls.media, "seg%d.ts"), os.path.join(cls.media, "v.m3u8")], check=True)

    def track(self, **clip):
        clip = {"start": 0.0, "end": 60.0, "url": self.film, "headers": {}, "hls": False, "video": {"index": 0},
                "audio": {"index": 0}, "item_id": "tt1", "media_type": "movie", **clip}
        key = clips.start(clip, "Film (English)")
        self.wait(lambda: self.db["downloads"][0]["status"] != "downloading")
        return key, self.db["downloads"][0]

    def codecs(self, path):
        return subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", path],
                                       text=True).split()

    def test_the_chosen_sound_is_saved(self):
        _key, record = self.track(kind="audio", codec="ac3", audio={"index": 1})
        self.assertEqual(record["status"], "finished")
        self.assertTrue(record["file_path"].endswith("Film (English).mka"))
        self.assertEqual(self.codecs(record["file_path"]), ["ac3"])
        self.assertGreater(http_downloader._probe_media_duration(record["file_path"]), 58)
        # Continue plays the film, and nothing downloads it again.
        self.assertIsNone(local_downloads.download_stream(["tt1"]))
        self.assertEqual(player._finished_http_downloads({"x": record}), {})

    def test_a_subtitle_inside_the_film(self):
        _key, record = self.track(kind="subtitle", codec="subrip", subtitle=1)
        self.assertEqual(record["status"], "finished")
        self.assertTrue(record["file_path"].endswith(".srt"))
        with open(record["file_path"], "rb") as f:
            text = f.read()
        self.assertIn(b"Hello", text)
        self.assertIn(b"00:00:20,000 --> 00:00:22,000", text)

    def test_a_film_that_stops_early_is_not_saved(self):
        for more in ({"kind": "audio", "codec": "aac"}, {"kind": "subtitle", "codec": "ass", "subtitle": 0}):
            self.db["downloads"].clear()
            _key, record = self.track(end=600.0, **more)
            self.assertEqual(record["status"], "failed")
            self.wait(lambda: not os.listdir(self.dir))

    def test_a_subtitle_file_is_copied(self):
        _key, record = self.track(kind="subtitle", file=True, url=os.path.join(self.media, "s.srt"))
        with open(record["file_path"], "rb") as f:
            self.assertEqual(f.read(), SRT)

    def host(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Host)
        server.files = {}
        self.server = server
        for name in os.listdir(self.media):
            if name.endswith(".ts"):
                with open(os.path.join(self.media, name), "rb") as f:
                    server.files["/" + name] = f.read()
        with open(os.path.join(self.media, "v.m3u8"), "rb") as f:
            server.files["/variant"] = f.read()
        server.files["/film?token=1"] = (b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=160x90\n/variant\n")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_a_playlist_that_does_not_say_so_is_downloaded_as_video(self):
        """VidSrc and StreamIMDB: no .m3u8 in the link, sent as text/plain."""
        with patch.object(subtitle_sidecars, "save_in_background"), patch.object(api, "_is_remote_http_url", return_value=True):
            for address in ("/film?token=1", "/variant"):
                self.db["downloads"].clear()
                key = http_downloader.start_http_download(self.host() + address, clean_title="Film")
                self.wait(lambda: self.db["downloads"][0]["status"] != "downloading")
                record = self.db["downloads"][0]
                self.assertEqual(record["status"], "finished")
                self.assertIn("aac", self.codecs(record["file_path"]))
                self.assertGreater(http_downloader._probe_media_duration(record["file_path"]), 55)
                http_downloader.delete_http_download(key)


    def test_the_subtitles_of_a_playlist_come_with_the_video(self):
        host = self.host()
        files = self.server.files
        files["/text.vtt"] = b"WEBVTT\n\n00:01.000 --> 00:03.000\nOwn\n"
        files["/text.m3u8"] = b"#EXTM3U\n#EXT-X-TARGETDURATION:60\n#EXTINF:60,\n/text.vtt\n#EXT-X-ENDLIST\n"
        files["/film?token=1"] = (
            b'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="English",LANGUAGE="en",URI="/text.m3u8"\n'
            b'#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=160x90,SUBTITLES="s"\n/variant\n')
        with patch.object(api, "_is_remote_http_url", return_value=True), \
                patch.object(api, "get_subtitles", return_value=[]) as search:
            http_downloader.start_http_download(host + "/film?token=1", clean_title="Film", item_id="tt1",
                                                headers={"Referer": "https://x/"})
            self.wait(lambda: self.db["downloads"][0]["status"] != "downloading")
            video = self.db["downloads"][0]["file_path"]
            self.wait(lambda: subtitle_sidecars.files_for(video), 10)
        with open(subtitle_sidecars.best_for(video), encoding="utf-8") as f:
            self.assertIn("Own", f.read())
        self.assertNotIn("stream_subtitles", search.call_args[1])  # they would be kept for other streams

    def test_the_sound_comes_from_the_smallest_picture_only_if_it_is_the_same(self):
        host = self.host()
        files = self.server.files
        master = b"#EXTM3U\n"
        for name, height in (("low", 90), ("high", 720)):
            master += b"#EXT-X-STREAM-INF:BANDWIDTH=%d,RESOLUTION=160x%d\n/%s\n" % (height * 1000, height, name.encode())
            files["/" + name] = files["/variant"].replace(b"seg", name.encode() + b"seg")
            for i in range(6):
                files[f"/{name}seg{i}.ts"] = files[f"/seg{i}.ts"]
        files["/film?token=1"] = master
        clip = {"url": host + "/film?token=1", "headers": {}}
        with patch.object(api, "_is_remote_http_url", return_value=True):
            for height in (90, 720):
                session = clips._open_sound(clip)
                self.addCleanup(session.stop_ahead)
                self.assertEqual(session.playing_height, height)
                files["/lowseg3.ts"] = files["/seg1.ts"]  # another sound now
            del files["/highseg4.ts"]
            with patch.object(time, "sleep"):
                _key, record = self.track(kind="audio", codec="aac", hls=True, **clip)
        self.assertEqual(record["status"], "failed")  # not saved with a hole

    def test_the_sound_of_a_playlist(self):
        with patch.object(api, "_is_remote_http_url", return_value=True):
            for address in ("/film?token=1", "/variant"):
                self.db["downloads"].clear()
                _key, record = self.track(kind="audio", codec="aac", hls=True, url=self.host() + address)
                self.assertEqual(record["status"], "finished")
                self.assertEqual(self.codecs(record["file_path"]), ["aac"])


class TestMenus(unittest.TestCase):
    def window(self, tracks, source):
        win = SimpleNamespace(mpv=SimpleNamespace(track_list=tracks, path="/v/film.mkv"), _clip_source=lambda: source and dict(source),
                              _clip_film_length=lambda: 60.0, _current_audio_track_id=lambda: 2, _show_toast=MagicMock(),
                              title_widget=SimpleNamespace(get_title=lambda: "Film"), _current_playing_item={"id": "tt1"})
        for name in ("_whole_video_source", "_start_track_save", "_on_save_audio", "_on_save_subtitle"):
            setattr(win, name, getattr(window_track_save.TrackSaveMixin, name).__get__(win))
        return win

    def test_what_is_shown_and_heard_is_saved(self):
        tracks = [{"type": "audio", "id": 2, "codec": "aac", "lang": "en"},
                  {"type": "sub", "id": 1, "external": True, "external-filename": "/x.srt"},
                  {"type": "sub", "id": 2, "codec": "ass"}, {"type": "sub", "id": 3, "codec": "subrip", "selected": True}]
        win = self.window(tracks, {"url": "/v/film.mkv", "of": "/v/film.mkv", "hls": False, "audio": {"index": 0}})
        with patch.object(clips, "start") as start:
            win._on_save_audio()
            win._on_save_subtitle()
        audio, subtitle = (c[0][0] for c in start.call_args_list)
        self.assertEqual((audio["kind"], audio["codec"], audio["end"]), ("audio", "aac", 60.0))
        self.assertEqual((subtitle["kind"], subtitle["subtitle"]), ("subtitle", 1))

    def test_nothing_shown(self):
        win = self.window([{"type": "sub", "id": 1}], None)
        with patch.object(clips, "start") as start:
            win._on_save_audio()
            win._on_save_subtitle()
        start.assert_not_called()
        self.assertEqual(win._show_toast.call_count, 2)


if __name__ == "__main__":
    unittest.main()
