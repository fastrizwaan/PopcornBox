"""Subtitles given the timing of the video (subtitle_index, subtitle_autosync,
window_subtitle_sync)."""
import functools
import http.server
import os
import random
import re
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

from src import subtitle_autosync as sync  # noqa: E402
from src import subtitle_files, subtitle_index, window_subtitle_sync, window_tracks  # noqa: E402
from src.window_subtitle_sync import SubtitleSyncMixin  # noqa: E402
from src.window_tracks import TracksMixin  # noqa: E402


def film(seed, count=400):
    """When the lines of a film start: every few seconds, never evenly."""
    rnd, t, starts = random.Random(seed), 5.0, []
    for _ in range(count):
        t += rnd.choice((1.4, 2.1, 2.9, 3.6, 5.2, 11.0)) + rnd.uniform(0, 1.2)
        starts.append(round(t, 3))
    return starts


def other_language(starts, seed=9):
    """The same film by another translator: lines joined, left out, moved."""
    rnd = random.Random(seed)
    return [t + rnd.gauss(0, 0.08) for t in starts if rnd.random() > 0.2]


def srt(starts, end=1.2):
    def ts(t):
        ms = round(t * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i + 1}\n{ts(t)} --> {ts(t + end)}\nLine {i}\n\n" for i, t in enumerate(starts))


class Matching(unittest.TestCase):
    def setUp(self):
        self.video = film(1)
        self.lines = other_language(self.video)

    def errors(self, moved, truth):
        found = sync.match(moved, self.video)
        self.assertIsNotNone(found)
        off = sorted(abs(t * found.rate + sync.offset_of(found.parts, i) - r)
                     for i, (t, r) in enumerate(zip(moved, truth)))
        return found, off[int(len(off) * 0.95)]

    def test_one_offset(self):
        found, off = self.errors([t + 42.5 for t in self.lines], self.lines)
        self.assertEqual((found.rate, len(found.parts)), (1.0, 1))
        self.assertLess(off, 0.1)

    def test_another_frame_rate(self):
        found, off = self.errors([(t - 2) * 23.976 / 25 for t in self.lines], self.lines)
        self.assertAlmostEqual(found.rate, 25 / 23.976, places=4)
        self.assertLess(off, 0.15)

    def test_commercial_breaks_cut_out(self):
        breaks = (self.lines[60], self.lines[150], self.lines[250])
        found, off = self.errors([t + 2.0 * sum(t >= b for b in breaks) for t in self.lines], self.lines)
        self.assertEqual(len(found.parts), 4)
        for (line, _offset), at in zip(found.parts[1:], (60, 150, 250)):
            self.assertAlmostEqual(line, at, delta=3)
        self.assertLess(off, 0.15)

    def test_a_file_that_fits_is_left_alone(self):
        found, _off = self.errors(self.lines, self.lines)
        self.assertLess(sync.largest_move(found, self.lines), window_subtitle_sync.SMALLEST_MOVE)

    def test_another_film_is_refused(self):
        for seed in range(20, 32):
            self.assertIsNone(sync.match(film(seed), self.video), seed)

    def test_a_short_file_for_another_film_is_refused(self):
        for seed in range(40, 60):
            for count in (20, 40, 150):
                begin = random.Random(seed).randrange(200)
                self.assertIsNone(sync.match(film(seed)[begin:begin + count], self.video), (seed, count))

    def test_too_few_lines_are_refused(self):
        self.assertIsNone(sync.match(self.lines[:10], self.video))


class Retiming(unittest.TestCase):
    def found(self, *parts, rate=1.0):
        return sync.Match(rate, list(parts), 0.9, 0.1, 30, 0.05)

    def test_srt_by_parts(self):
        text = srt([10, 20, 30])
        moved = sync.retime(text, self.found((0, 1.5), (2, -3.0)), [10, 20, 30])
        self.assertEqual([round(c[0], 3) for c in sync.cues(moved)], [11.5, 21.5, 27.0])
        self.assertEqual(re.sub(r"[\d:,]+ -->.*", "", moved), re.sub(r"[\d:,]+ -->.*", "", text))

    def test_webvtt_keeps_its_settings(self):
        text = "WEBVTT\n\n00:01.000 --> 00:02.000 line:80%\nHi\n"
        self.assertIn("00:00:03.000 --> 00:00:04.000 line:80%\nHi", sync.retime(text, self.found((0, 2.0)), [1.0]))

    def test_ass(self):
        text = "[Events]\nDialogue: 0,0:00:10.00,0:00:12.50,Default,,0,0,0,,Hello, you\n"
        self.assertEqual(sync.cues(text), [(10.0, 12.5, True)])
        self.assertIn("Dialogue: 0,0:00:09.00,0:00:11.50,Default,,0,0,0,,Hello, you",
                      sync.retime(text, self.found((0, -1.0)), [10.0]))

    def test_sounds_and_songs_are_no_lines(self):
        text = ("1\n00:00:01,000 --> 00:00:02,000\n[door slams]\n\n2\n00:00:03,000 --> 00:00:04,000\n♪ la la ♪\n\n"
                "3\n00:00:05,000 --> 00:00:06,000\n<i>Come in.</i>\n\n4\n00:00:07,000 --> 00:00:08,000\n你好\n")
        self.assertEqual(sync.spoken(sync.cues(text)), [5.0, 7.0])

    def test_other_encodings_keep_their_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.srt")
            data = srt([1.0]).encode() + "Привет".encode("cp1251")
            with open(path, "wb") as f:
                f.write(data)
            text, encoding = sync.read_text(path)
            self.assertEqual(text.encode(encoding), data)


def element(number, content):
    size = len(content) | 1 << 56
    return number.to_bytes((number.bit_length() + 7) // 8, "big") + size.to_bytes(8, "big") + content


def number(value):
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def matroska(starts, codec=b"S_TEXT/UTF8", film_bytes=3_000_000):
    """A file whose index comes after the film, as most have it."""
    entry = element(0xD7, number(3)) + element(0x83, number(17)) + element(0x86, codec) + element(0x22B59C, b"fre")
    parts = [element(0x1549A966, element(0x2AD7B1, number(1_000_000))), element(0x1654AE6B, element(0xAE, entry))]
    cluster = element(0x1F43B675, bytes(film_bytes))
    cues = element(0x1C53BB6B, b"".join(
        element(0xBB, element(0xB3, number(round(t * 1000))) + element(0xB7, element(0xF7, number(3)))) for t in starts))

    def seek_head(at):
        return element(0x114D9B74, element(0x4DBB, element(0x53AB, number(0x1C53BB6B))
                                           + element(0x53AC, at.to_bytes(8, "big"))))
    before = len(seek_head(0)) + sum(map(len, parts)) + len(cluster)
    return element(0x1A45DFA3, b"") + element(0x18538067, seek_head(before) + b"".join(parts) + cluster + cues)


def box(kind, content):
    return struct.pack(">I4s", len(content) + 8, kind) + content


def mp4(starts, length=1.0, scale=1000):
    times, sizes, at = [], [], 0.0
    for t in starts:
        times += [round((t - at) * scale), round(length * scale)]
        sizes += [2, 20]
        at = t + length
    table = box(b"stbl", box(b"stsd", bytes(8) + box(b"tx3g", bytes(8)))
                + box(b"stts", struct.pack(">II", 0, len(times)) + b"".join(struct.pack(">II", 1, d) for d in times))
                + box(b"stsz", struct.pack(">III", 0, 0, len(sizes)) + struct.pack(f">{len(sizes)}I", *sizes)))
    media = box(b"mdia", box(b"mdhd", struct.pack(">IIIIIHH", 0, 0, 0, scale, 0, 0x15C7, 0))
                + box(b"hdlr", bytes(8) + b"sbtl" + bytes(13)) + box(b"minf", table))
    return box(b"ftyp", b"isom" + bytes(4)) + box(b"mdat", bytes(500_000)) + box(b"moov", box(b"trak", media))


class Ranged(http.server.SimpleHTTPRequestHandler):
    whole_only = False

    def do_GET(self):
        with open(self.translate_path(self.path), "rb") as f:
            data = f.read()
        asked = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or "")
        if not asked or self.whole_only:
            self.send_response(200)
        else:
            a, b = int(asked[1]), min(int(asked[2]), len(data) - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
            data = data[a:b + 1]
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def log_message(self, *_args):
        pass


class Index(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.starts = film(3, 60)

    def write(self, name, data):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def serve(self, handler=Ranged):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler, directory=self.folder))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/"

    def same(self, tracks):
        self.assertEqual(len(tracks), 1)
        for a, b in zip(tracks[0]["starts"], self.starts, strict=True):
            self.assertAlmostEqual(a, b, places=2)

    def test_matroska_on_the_web_reads_little(self):
        self.write("a.mkv", matroska(self.starts))
        source = subtitle_index.Source(self.serve() + "a.mkv")
        tracks = subtitle_index.subtitle_tracks(source)
        self.same(tracks)
        self.assertEqual(tracks[0]["lang"], "fre")
        self.assertLess(source.bytes, 300_000)

    def test_mp4(self):
        tracks = subtitle_index.subtitle_tracks(subtitle_index.Source(self.write("a.mp4", mp4(self.starts))))
        self.same(tracks)
        self.assertEqual(tracks[0]["lang"], "eng")

    def test_picture_subtitles_list_when_they_are_taken_off(self):
        both = sorted([*self.starts, *(t + 1 for t in self.starts)])
        self.same(subtitle_index.subtitle_tracks(subtitle_index.Source(
            self.write("a.mkv", matroska(both, b"S_HDMV/PGS")))))

    def test_hosts_that_send_the_whole_file_are_left(self):
        self.write("a.mkv", matroska(self.starts))
        whole = type("Whole", (Ranged,), {"whole_only": True})
        with self.assertRaises(subtitle_index.NoIndex):
            subtitle_index.subtitle_tracks(subtitle_index.Source(self.serve(whole) + "a.mkv"))

    def test_a_running_download_is_only_read_where_it_is_complete(self):
        data, arrived = matroska(self.starts), [False]

        def read(at, length):
            return data[at:at + length] if arrived[0] or at + length <= 1_000_000 else None

        def tracks():
            return subtitle_index.subtitle_tracks(subtitle_index.Source(
                "http://127.0.0.1:1/stream", download=(len(data), read)))
        with self.assertRaises(subtitle_index.NotYet):
            tracks()
        arrived[0] = True
        self.same(tracks())

    def test_broken_files_have_no_index(self):
        good = matroska(self.starts, film_bytes=1000)
        rnd = random.Random(5)
        for data in [b"", b"\x1a\x45\xdf\xa3", bytes(4000), b"\0\0\0\x08ftyp\0\0\0\0moov", good[:900],
                     *(bytes(rnd.randrange(256) if rnd.random() < 0.02 else b for b in good) for _ in range(40))]:
            try:
                subtitle_index.subtitle_tracks(subtitle_index.Source(self.write("x", data)))
            except subtitle_index.NoIndex:
                pass


class Host(SubtitleSyncMixin, TracksMixin):
    def __init__(self, video, *files):
        self._file_load_seq, self._mpv_file_loaded = 1, True
        self._current_playing_item = {"id": "tt1", "type": "movie"}
        self.mpv = MagicMock(path=video, idle_active=False)
        self.mpv.track_list = [{"type": "sub", "id": 1, "lang": "fre"}] + [
            {"type": "sub", "id": n + 2, "lang": "eng", "title": "External (eng)", "external": True,
             "external-filename": f, "selected": n == 0} for n, f in enumerate(files)]
        self.delay, self._show_toast = 0.0, MagicMock()
        self._get_saved_external_subtitle = lambda *_a, **_kw: None
        self._autosync_listen = MagicMock(return_value=None)  # tests/test_subtitle_listen.py

    def get_user_sub_delay(self):
        return self.delay

    def _apply_external_subtitle(self, path, lang=None, title=None, remember=True, **_kw):
        for t in self.mpv.track_list:
            t["selected"] = False
        self.mpv.track_list.append({"type": "sub", "id": 9, "lang": lang, "title": title, "external": True,
                                    "external-filename": path, "selected": True})

    def run_sync(self):
        """As the player does, but all at once."""
        with patch.object(window_subtitle_sync.threading, "Thread") as thread, \
                patch.object(window_subtitle_sync.GLib, "idle_add", lambda f, *a: f(*a)):
            self._autosync_subtitle()
            if thread.called:
                thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
            return thread.called

    def shown(self):
        return next(t for t in self.mpv.track_list if t.get("selected"))


class Player(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.starts = film(1)
        self.video = self.write("film.mkv", matroska(self.starts, film_bytes=1000))
        self.late = self.write("late.srt", srt([t + 6 for t in other_language(self.starts)]).encode())
        prefs = patch.object(window_subtitle_sync.app_prefs, "get", lambda _key: True)
        prefs.start()
        self.addCleanup(prefs.stop)

    def write(self, name, data):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_a_synced_copy_is_shown_and_the_file_stays(self):
        host = Host(self.video, self.late)
        host.run_sync()
        shown = host.shown()
        self.assertEqual(shown["title"], "External (eng), synced")
        with open(shown["external-filename"], encoding="utf-8") as f:
            first = sync.cues(f.read())[0][0]
        self.assertAlmostEqual(first, other_language(self.starts)[0], delta=0.1)
        self.assertEqual(subtitle_files.unsynced(shown["external-filename"], "x"), (self.late, "External (eng)"))
        self.assertIn(self.late, [t.get("external-filename") for t in host.mpv.track_list])

    def test_picking_the_file_itself_again_is_respected(self):
        host = Host(self.video, self.late)
        host.run_sync()
        host.shown()["selected"] = False
        host.mpv.track_list[1]["selected"] = True
        self.assertFalse(host.run_sync())
        # Also once the same video is opened again, without the copy.
        host._loaded_subtitle_key = ("tt1", None, None)
        host._snapshot_external_subtitles()
        self.assertEqual([t["path"] for t in host._carried_subtitles["tracks"]], [self.late])
        host.mpv.track_list.pop()
        host._file_load_seq = 2
        self.assertFalse(host.run_sync())

    def test_another_stream_gets_the_file_not_the_copy(self):
        host = Host(self.video, self.late)
        host.run_sync()
        host._loaded_subtitle_key = ("tt1", None, None)
        host._snapshot_external_subtitles()
        self.assertEqual([(t["path"], t["title"], t["selected"]) for t in host._carried_subtitles["tracks"]],
                         [(self.late, "External (eng)", True)])

    def test_only_the_file_is_remembered(self):
        host = Host(self.video, self.late)
        host.run_sync()
        copy = host.shown()
        host._get_saved_external_subtitle = lambda **_kw: None
        host._external_subtitle_setting_keys = lambda *_a: ["k"]
        with patch("src.database.set_setting") as saved:
            host._remember_external_subtitle(copy["external-filename"], lang="eng", title=copy["title"])
        self.assertEqual((saved.call_args.args[1]["path"], saved.call_args.args[1]["title"]),
                         (self.late, "External (eng)"))

    def test_the_choice_of_the_file_itself_outlasts_the_app(self):
        store = {}

        def host():
            made = Host(self.video, self.late)
            del made._get_saved_external_subtitle
            made._copy_external_subtitle_to_managed_dir = str
            made._external_subtitle_setting_keys = lambda *_a, **_kw: ["k"]
            made._remember_subtitle_preference = made._format_sub_label = MagicMock()
            return made

        def pick(on, track_id):
            for t in on.mpv.track_list:
                t["selected"] = t["id"] == track_id
            with patch.object(window_tracks, "_", str):
                on._on_subtitle_selected(MagicMock(), MagicMock(get_int32=lambda: track_id))
        with patch("src.database.set_setting", store.__setitem__), \
                patch("src.database.get_setting", lambda key, default=None: store.get(key, default)):
            first = host()
            first.run_sync()
            pick(first, 2)
            self.assertEqual((store["k"]["path"], store["k"]["own_timing"]), (self.late, True))
            self.assertFalse(host().run_sync())  # the app started again
            # The synced one again: from now on synced as before.
            pick(first, 9)
            self.assertEqual(store["k"]["path"], self.late)
            self.assertNotIn("own_timing", store["k"])
            self.assertTrue(host().run_sync())

    def test_a_torrent_is_never_asked_for_its_index(self):
        with open(self.video, "rb") as f:
            data = f.read()
        answers = [None, None]
        engine = MagicMock(stream_url="http://127.0.0.1:9", target={"size": len(data)})
        engine.read_downloaded = lambda at, n: answers.pop() if answers else data[at:at + n]
        host = Host("http://127.0.0.1:9/stream?idx=0", self.late)
        from src import player
        with patch.dict(player._engines, {"h": engine}, clear=True), \
                patch.object(subtitle_index.Source, "_fetch", side_effect=AssertionError("asked")), \
                patch.object(window_subtitle_sync, "TORRENT_WAIT", 0):
            host.run_sync()
        self.assertTrue(subtitle_files.is_synced_copy(host.shown()["external-filename"]))
        with patch.dict(player._engines, clear=True), \
                patch.object(subtitle_index.Source, "_fetch", side_effect=AssertionError("asked")) as fetch:
            Host("http://127.0.0.1:9/stream?idx=0", self.late).run_sync()
            fetch.assert_not_called()

    def test_a_delay_set_by_hand_is_kept(self):
        host = Host(self.video, self.late)
        host.delay = 1.5
        self.assertFalse(host.run_sync())

    def test_another_film_changes_nothing_but_a_fitting_file_is_found(self):
        wrong = self.write("wrong.srt", srt(film(77)).encode())
        host = Host(self.video, wrong)
        host.run_sync()
        self.assertEqual(host.shown()["external-filename"], wrong)
        host = Host(self.video, wrong, self.late)
        host.run_sync()
        self.assertEqual(subtitle_files.unsynced(host.shown()["external-filename"])[0], self.late)
        # Never when the user chose the file.
        host = Host(self.video, wrong, self.late)
        host._user_selected_subtitle = True
        host.run_sync()
        self.assertEqual(host.shown()["external-filename"], wrong)

    def test_a_file_that_fits_gets_no_copy(self):
        good = self.write("good.srt", srt(other_language(self.starts)).encode())
        host = Host(self.video, good)
        host.run_sync()
        self.assertEqual(host.shown()["external-filename"], good)
        host._show_toast.assert_not_called()


if __name__ == "__main__":
    unittest.main()
