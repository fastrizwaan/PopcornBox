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

from src import (api, api_subtitles, clips, database, download_checks, hls_proxy, http_downloader, local_downloads, player,  # noqa: E402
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


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class TestWholeVideos(_Store):
    """A download is completed only when all of the video is there."""

    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.media, True)

        def ffmpeg(*args):
            subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, cwd=cls.media)
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x90:r=10:d=40", "-f", "lavfi", "-i", "sine=300:d=40",
               "-f", "lavfi", "-i", "sine=900:d=40", "-map", "0", "-map", "1", "-map", "2", "-c:v", "mpeg2video", "-g", "10",
               "-r", "25", "-c:a", "aac", "-metadata:s:a:0", "language=fra", "-metadata:s:a:1", "language=eng", "all.mp4")
        hls = ["-c", "copy", "-hls_time", "5", "-hls_list_size", "0", "-hls_playlist_type", "vod"]
        ffmpeg("-i", "all.mp4", "-map", "0:v", "-map", "0:a:0", *hls, "-hls_segment_filename", "ts%d.ts", "ts.m3u8")
        ffmpeg("-i", "all.mp4", "-map", "0:v", "-map", "0:a:0", *hls, "-hls_segment_type", "fmp4",
               "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", "mp%d.m4s", "mp.m3u8")
        ffmpeg("-i", "all.mp4", "-map", "0:v", *hls, "-hls_segment_filename", "v%d.ts", "v.m3u8")
        ffmpeg("-i", "all.mp4", "-map", "0:a:1", *hls, "-hls_segment_filename", "a%d.ts", "a.m3u8")
        with open(os.path.join(cls.media, "key"), "wb") as f:
            f.write(b"0123456789abcdef")
        with open(os.path.join(cls.media, "keyinfo"), "w", encoding="utf-8") as f:
            f.write("key\nkey\n")
        ffmpeg("-i", "all.mp4", "-map", "0:v", "-map", "0:a:0", *hls, "-hls_key_info_file", "keyinfo",
               "-hls_segment_filename", "k%d.ts", "k.m3u8")
        ffmpeg("-i", "all.mp4", "-map", "0", "-c", "copy", "-f", "dash", "-seg_duration", "5",
               "-adaptation_sets", "id=0,streams=0 id=1,streams=1 id=2,streams=2", "dash.mpd")
        # Segments that are only numbered: nothing says which is the last.
        ffmpeg("-i", "all.mp4", "-map", "0", "-c", "copy", "-f", "dash", "-seg_duration", "5", "-use_timeline", "0",
               "-init_seg_name", "n-init-$RepresentationID$.m4s", "-media_seg_name", "n-$RepresentationID$-$Number$.m4s",
               "-adaptation_sets", "id=0,streams=0 id=1,streams=1 id=2,streams=2", "number.mpd")

    def setUp(self):
        super().setUp()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Host)
        self.server.files = {}
        for name in os.listdir(self.media):
            with open(os.path.join(self.media, name), "rb") as f:
                self.server.files["/" + name] = f.read()
        self.server.files["/master.m3u8"] = (
            b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="a.m3u8"\n'
            b'#EXT-X-STREAM-INF:BANDWIDTH=90000,RESOLUTION=160x90,AUDIO="a"\nv.m3u8\n')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        for p in (patch.object(subtitle_sidecars, "save_in_background"),
                  patch.object(api, "_is_remote_http_url", return_value=True),
                  patch.object(hls_proxy.time, "sleep", side_effect=lambda s, nap=time.sleep: nap(min(s, 0.05)))):
            p.start()
            self.addCleanup(p.stop)

    def download(self, name):
        self.db["downloads"].clear()
        key = http_downloader.start_http_download(
            f"http://127.0.0.1:{self.server.server_address[1]}/{name}", clean_title=name.split(".")[0])
        self.wait(lambda: self.db["downloads"][0]["status"] != "downloading")
        return key, self.db["downloads"][0]

    def info(self, path):
        out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_tags=language",
                                       "-of", "csv=p=0", path], text=True).split()
        return out, http_downloader._probe_media_duration(path)

    def frames(self, path):
        return int(subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v", "-count_packets", "-show_entries", "stream=nb_read_packets",
             "-of", "csv=p=0", path], text=True).split(",")[0])

    def test_every_kind_of_playlist_is_downloaded_whole(self):
        for name in ("ts.m3u8", "mp.m3u8", "k.m3u8", "master.m3u8", "dash.mpd", "number.mpd"):
            with self.subTest(name):
                _key, record = self.download(name)
                self.assertEqual(record["status"], "finished")
                streams, length = self.info(record["file_path"])
                self.assertEqual(len(streams), 2)
                self.assertAlmostEqual(length, 40, delta=1.5)
                self.assertFalse(hls_proxy._sessions)

    def test_dash_takes_the_language_that_is_liked(self):
        for liked in ("eng", "fra"):
            with patch.object(http_downloader.media_languages, "_parse_preferred_audio_languages", return_value=[liked]):
                _key, record = self.download("dash.mpd")
            self.assertIn(f"audio,{liked}", self.info(record["file_path"])[0])

    def test_a_piece_that_is_missing(self):
        """Not completed, and what comes before it is kept: once the piece is
        there the download goes on."""
        for name, piece in (("ts.m3u8", "/ts4.ts"), ("mp.m3u8", "/mp4.m4s"), ("master.m3u8", "/v4.ts")):
            with self.subTest(name):
                kept = self.server.files.pop(piece)
                with self.assertLogs(http_downloader.logger, "ERROR") as logs:
                    key, record = self.download(name)
                self.assertIn("stopped sending", " ".join(logs.output))
                self.assertEqual(record["status"], "failed")
                part = record["file_path"] + ".part"
                until = download_checks.complete_until(part)
                self.assertTrue(9 < until < 25.5, until)
                self.assertAlmostEqual(self.frames(part), until * 25, delta=15)  # no hole
                self.server.files[piece] = kept
                record["status"] = "downloading"
                http_downloader.resume_http_download(record)
                self.wait(lambda: record["status"] != "downloading")
                self.assertEqual(record["status"], "finished")
                self.assertAlmostEqual(self.info(record["file_path"])[1], 40, delta=1.5)
                self.assertAlmostEqual(self.frames(record["file_path"]), 1000, delta=15)  # none twice
                http_downloader.delete_http_download(key)

    def test_the_sound_was_written_further_than_the_picture(self):
        key, record = self.download("master.m3u8")
        os.remove(record["file_path"])
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-t", "12", "-i", "all.mp4", "-t", "31", "-i", "all.mp4",
                        "-map", "0:v", "-map", "1:a:1", "-c", "copy", "-movflags", "frag_keyframe+empty_moov",
                        "-f", "mp4", record["file_path"] + ".part"], check=True, cwd=self.media)
        record["status"] = "downloading"
        http_downloader._active_downloads.pop(key, None)
        http_downloader.resume_http_download(record)
        self.wait(lambda: record["status"] != "downloading")
        self.assertEqual(record["status"], "finished")
        self.assertAlmostEqual(self.frames(record["file_path"]), 1000, delta=15)

    def test_a_piece_missing_in_dash(self):
        piece = next(n for n in self.server.files if n.startswith("/chunk-stream0-") and "4." in n)
        del self.server.files[piece]
        self.assertEqual(self.download("dash.mpd")[1]["status"], "failed")
        del self.server.files["/n-0-4.m4s"]
        self.assertEqual(self.download("number.mpd")[1]["status"], "failed")

    def test_what_is_no_video_is_not_saved(self):
        manifest = self.server.files["/dash.mpd"]
        for body in (b"<!DOCTYPE html><html><body>Link expired</body></html>", b'{"error": "expired"}', b"Not found",
                     b"body { color: red }\n" * 2000,
                     b"\x89PNG\r\n\x1a\n" + bytes(5000),
                     manifest.replace(b"<Representation", b"<ContentProtection/><Representation", 1),
                     manifest.replace(b'type="static"', b'type="dynamic"')):
            with self.subTest(body[:30]):
                self.server.files["/film.mp4"] = body
                with self.assertLogs(http_downloader.logger, "ERROR") as logs:
                    key, record = self.download("film.mp4")
                self.assertEqual(record["status"], "failed")
                self.assertRegex(" ".join(logs.output), "instead of the video|copy protected|live stream")
                self.assertFalse(os.path.exists(record["file_path"]))
                http_downloader.delete_http_download(key)
        self.server.files["/film.mp4"] = self.server.files["/all.mp4"]
        self.assertEqual(self.download("film.mp4")[1]["status"], "finished")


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
