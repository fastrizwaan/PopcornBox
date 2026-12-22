"""Download a whole season: what is queued, which streams are tried, season
packs, failures, pausing and deleting."""

import threading
import types
import unittest
from unittest.mock import MagicMock, patch

from src import api, app_prefs, database, player, season_downloads as sd, season_queue_row

PACK = "a" * 40
NOW = "2026-01-10"


def episodes(n, **released):
    return [{"episode": i, "id": f"tt1:1:{i}", "title": f"Part {i}",
             "released": released.get(f"e{i}", "2020-01-01T00:00:00Z")} for i in range(1, n + 1)]


def http(ep, name="Alpha", quality="1080p", **extra):
    return {"is_http": True, "url": f"https://cdn.example/{name}/{quality}/{ep}.mkv",
            "name": name, "title": f"Show.S01E{ep:02d}.{quality}.{name}.mkv", "quality": quality, **extra}


def pack(index=None, seeders=50):
    return {"url": f"magnet:?xt=urn:btih:{PACK}", "file_index": index, "seeders": seeders,
            "quality": "1080p", "title": "Show.S01.1080p.PACK"}


class QueueCase(unittest.TestCase):
    def setUp(self):
        self.db = {"downloads": [], "settings": {}}
        self.http_state = {}
        self.streams = {}
        self.searches = []
        self.started = []
        self.prefs = {"season_parallel_downloads": 2}
        real_get = app_prefs.get
        patches = [
            patch.object(database, "_read_db", side_effect=lambda: self.db),
            patch.object(database, "_write_db"),
            patch.object(app_prefs, "get", side_effect=lambda k: self.prefs[k] if k in self.prefs else real_get(k)),
            patch.object(api, "get_torrents_streamed", side_effect=self._find),
            patch.object(api, "torrents_disabled", return_value=False),
            patch.object(sd.http_downloader, "start_http_download", side_effect=self._start_http),
            patch.object(sd.http_downloader, "get_http_download_stats", side_effect=self.http_state.get),
            patch.object(sd.http_downloader, "delete_http_download",
                         side_effect=lambda h, *_a: database.remove_download(h)),
            patch.object(sd, "_enough_disk", return_value=True),
            patch.object(sd, "_online", return_value=True),
            patch.object(sd, "start"),   # the tests run the rounds themselves
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        for store in (sd._candidates, sd._last_stream, sd._progress, sd._search_aborts):
            store.clear()
        sd._stop.clear()

    def _find(self, _id, _type, season=None, episode=None, **_kw):
        self.searches.append(episode)
        return list(self.streams.get(episode, []))

    def _start_http(self, url, season=None, episode=None, item_id=None, **_kw):
        h = f"http_{len(self.started)}"
        self.started.append(url)
        database.add_download(h, "x", item_id=item_id, season=season, episode=episode, is_http=True,
                              url=url, status="downloading")
        self.http_state[h] = {"status": "downloading", "downloaded": 0}
        return h

    def add(self, n=3):
        return sd.add_season("Show", ["tt1"], "series", 1, episodes(n))

    def states(self):
        return {e["episode"]: e["state"] for b in sd.snapshot() for e in b["episodes"]}

    def hash_of(self, number):
        return next(e["info_hash"] for e in sd.snapshot()[0]["episodes"] if e["episode"] == number)


class TestPlan(QueueCase):
    def test_skips_downloaded_queued_and_unaired(self):
        self.db["downloads"] = [
            {"item_id": "tt1", "season": 1, "episode": 1, "is_http": True, "status": "paused"},
            {"item_id": "tt1", "season": 1, "episode": 9, "finished": True, "episodes_done": [[1, 2]]},
        ]
        plan = sd.plan_season(episodes(5, e5="2026-02-01"), 1, ["tt1"], queued={3}, today=NOW)
        self.assertEqual([[e["episode"] for e in plan[k]] for k in ("wanted", "have", "unaired")],
                         [[4], [1, 2, 3], [5]])

    def test_other_shows_failed_and_half_watched_torrents_do_not_count(self):
        downloads = [
            {"item_id": "tt2", "season": 1, "episode": 1, "finished": True},
            {"item_id": "tt1", "season": 1, "episode": 1, "is_http": True, "status": "failed"},
            {"item_id": "tt1", "season": 1, "episode": 1, "finished": False},
            {"item_id": "tt1", "season": 2, "episode": 1, "finished": True},
        ]
        self.assertFalse(sd.has_download(downloads, ["tt1"], 1, 1))

    def test_an_episode_without_a_date_or_out_today_is_wanted(self):
        self.assertTrue(sd.is_aired({}, NOW))
        self.assertTrue(sd.is_aired({"released": NOW + "T20:00:00Z"}, NOW))
        self.assertFalse(sd.is_aired({"released": "2026-01-11"}, NOW))


class TestQueue(QueueCase):
    def test_only_so_many_at_once_then_the_next(self):
        self.streams = {i: [http(i)] for i in range(1, 4)}
        self.add()
        self.assertTrue(sd.tick())
        self.assertEqual(self.states(), {1: "downloading", 2: "downloading", 3: "waiting"})
        self.assertEqual(self.searches, [1, 2])
        self.http_state[self.hash_of(1)] = {"status": "finished"}
        sd.tick()
        self.assertEqual(self.states(), {1: "done", 2: "downloading", 3: "downloading"})

    def test_finished_season_leaves_the_queue_and_says_so(self):
        self.streams = {1: [http(1)]}
        said = []
        self.addCleanup(sd.set_notifier, None)
        sd.set_notifier(said.append)
        self.add(1)
        sd.tick()
        self.http_state["http_0"] = {"status": "finished"}
        self.assertFalse(sd.tick())
        self.assertEqual(sd.snapshot(), [])
        self.assertEqual(len(said), 1)

    def test_a_failed_link_is_replaced_by_the_next_stream(self):
        self.streams = {1: [http(1, "Alpha"), http(1, "Beta")]}
        self.add(1)
        sd.tick()
        self.http_state["http_0"] = {"status": "failed"}
        sd.tick()
        self.assertEqual(len(set(self.started)), 2)
        self.assertEqual(self.searches, [1])   # no second search
        self.assertEqual([d["info_hash"] for d in self.db["downloads"]], ["http_1"])
        self.http_state["http_1"] = {"status": "failed"}
        sd.tick()
        self.assertEqual(self.states(), {1: "failed"})
        self.assertEqual(self.db["downloads"], [])

    def test_no_streams_fails_only_that_episode_and_can_be_retried(self):
        self.streams = {2: [http(2)]}
        batch = self.add(2)
        sd.tick()
        self.assertEqual(self.states(), {1: "failed", 2: "downloading"})
        self.streams[1] = [http(1)]
        sd.retry_season(batch)
        sd.tick()
        self.assertEqual(self.states(), {1: "downloading", 2: "downloading"})

    def test_a_stalled_download_is_given_up(self):
        self.streams = {1: [http(1)]}
        self.add(1)
        sd.tick()
        sd.tick()
        sd._progress["http_0"] = (0, sd._progress["http_0"][1] - sd.STALL_SECONDS - 1)
        sd.tick()
        self.assertEqual(self.states(), {1: "failed"})

    def test_pausing_frees_the_slot_and_is_respected(self):
        self.streams = {i: [http(i)] for i in (1, 2)}
        self.prefs["season_parallel_downloads"] = 1
        self.add(2)
        sd.tick()
        self.http_state["http_0"] = {"status": "paused"}
        database.update_http_download_status("http_0", status="paused")
        with patch.object(sd.http_downloader, "resume_http_download") as resume:
            sd.tick()
        resume.assert_not_called()
        self.assertEqual(len(self.started), 2)

    def test_deleting_the_download_drops_the_episode(self):
        self.streams = {1: [http(1)]}
        self.add(1)
        sd.tick()
        database.remove_download("http_0")
        sd.tick()
        self.assertEqual(sd.snapshot(), [])
        self.assertEqual(len(self.started), 1)

    def test_a_download_cut_off_by_closing_the_app_resumes(self):
        self.streams = {1: [http(1)]}
        self.add(1)
        sd.tick()
        self.http_state["http_0"] = {"status": "paused"}   # record still "downloading"
        with patch.object(sd.http_downloader, "resume_http_download") as resume:
            sd.tick()
        resume.assert_called_once()

    def test_removing_the_season_while_it_searches_starts_nothing(self):
        batch = self.add(1)

        def find(*_a, abort_event=None, **_kw):
            sd.remove_season(batch)
            self.assertTrue(abort_event.is_set())
            return [http(1)]
        with patch.object(api, "get_torrents_streamed", side_effect=find):
            sd.tick()
        self.assertEqual(self.started, [])

    def test_low_disk_space_and_offline_hold_the_queue(self):
        self.streams = {1: [http(1)]}
        self.add(1)
        with patch.object(sd, "_online", return_value=False):
            self.assertTrue(sd.tick())
        self.assertEqual(self.searches, [])
        with patch.object(sd, "_enough_disk", return_value=False):
            self.assertTrue(sd.tick())
            self.assertTrue(sd.status()["low_disk"])
        self.assertEqual(self.states(), {1: "waiting"})
        sd.tick()
        self.assertEqual(self.states(), {1: "downloading"})

    def test_queued_seasons_are_safe_from_the_storage_limit(self):
        self.streams = {i: [http(i)] for i in (1, 2)}
        self.add(2)
        sd.tick()
        self.assertEqual(sd.protected_hashes(), {"http_0", "http_1"})


class TestRanking(QueueCase):
    BATCH = {"season": 1, "title": "Show", "title_lang": ""}

    def rank(self, streams, previous=None):
        return sd.rank_streams(streams, self.BATCH, {"episode": 2, "title": "Part 2"}, previous)

    def test_unusable_streams_are_left_out(self):
        wrong = http(3)
        self.assertEqual(self.rank([
            wrong, {"url": "https://www.youtube.com/watch?v=x"}, {"externalUrl": "https://site.example"},
            {"url": "file:///etc/passwd"}, {"url": "https://vidorigin.example/embed/1"},
        ]), [])

    def test_torrents_are_left_out_when_disabled(self):
        with patch.object(api, "torrents_disabled", return_value=True):
            self.assertEqual(self.rank([pack()]), [])

    def test_same_release_wins_only_within_the_same_quality(self):
        previous = http(1, "Beta", behaviorHints={"bingeGroup": "beta"})
        alpha, beta = http(2, "Alpha"), http(2, "Beta", behaviorHints={"bingeGroup": "beta"})
        self.assertIs(self.rank([alpha, beta], previous)[0], beta)
        low = http(2, "Beta", quality="480p", behaviorHints={"bingeGroup": "beta"})
        self.assertIs(self.rank([alpha, low], previous)[0], alpha)


class FakeEngine:
    """A running season pack; three episodes and a sample."""

    def __init__(self, *args):
        self.ready_event = threading.Event()
        self.ready_event.set()
        self.alive = True
        self.sizes = [100, 100, 100]
        self.done = [0, 0, 0]
        self.target = {"index": 0}
        self.handle = types.SimpleNamespace(file_progress=lambda: list(self.done))
        self.set_download_limit = self.resume = MagicMock()

    def is_alive(self):
        return self.alive

    def _files(self):
        return [{"index": i, "path": f"Show.S01/Show.S01E{i + 1:02d}.1080p.mkv", "size": s}
                for i, s in enumerate(self.sizes)]

    def switch_target_file(self, index):
        self.target = {"index": index}


class TestSeasonPack(QueueCase):
    def setUp(self):
        super().setUp()
        self.engine = FakeEngine()
        self.launches = []

        def launch(*args):
            self.launches.append(args)
            player._engines[PACK] = self.engine
        p = patch.object(player, "download_magnet_background", side_effect=launch)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(player._engines.clear)
        self.addCleanup(setattr, player, "_streaming_hash", None)
        self.streams = {i: [pack()] for i in (1, 2, 3)}

    def test_one_episode_after_another_in_one_torrent(self):
        self.add(3)
        sd.tick()
        self.assertEqual(self.states(), {1: "downloading", 2: "waiting", 3: "waiting"})
        for n in (1, 2):
            self.engine.done[n - 1] = 100
            sd.tick()
            sd.tick()
            self.assertEqual(self.states()[n + 1], "downloading")
            self.assertEqual(self.engine.target["index"], n)
        self.engine.done[2] = 100
        self.assertFalse(sd.tick())
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.db["downloads"][0]["episodes_done"], [[1, 1], [1, 2], [1, 3]])
        self.assertTrue(all(sd.has_download(self.db["downloads"], ["tt1"], 1, n) for n in (1, 2, 3)))

    def test_never_moves_a_torrent_that_is_playing(self):
        self.add(2)
        sd.tick()
        player._streaming_hash = PACK
        self.engine.target = {"index": 2}
        sd.tick()
        self.assertEqual(self.engine.target["index"], 2)
        player._streaming_hash = None
        sd.tick()
        self.assertEqual(self.engine.target["index"], 0)

    def test_pack_without_the_episode_is_skipped(self):
        self.streams = {7: [pack()]}
        sd.add_season("Show", ["tt1"], "series", 1, [{"episode": 7, "id": "tt1:1:7"}])
        with patch.object(player, "stop_engine_explicit") as stop:
            sd.tick()
            sd.tick()
        stop.assert_called_once_with(PACK)
        self.assertEqual(self.states(), {7: "failed"})

    def test_paused_torrent_is_not_restarted(self):
        self.add(2)
        sd.tick()
        self.engine.alive = False
        database.set_download_paused(PACK, True)
        sd.tick()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.states(), {1: "downloading", 2: "waiting"})

    def test_torrents_deleted_on_exit_are_fetched_again(self):
        self.add(1)
        sd.tick()
        self.db["downloads"] = []
        sd.resume_at_startup()
        self.assertEqual(self.states(), {1: "waiting"})


class TestTexts(QueueCase):
    def test_question_and_queue_line(self):
        plan = sd.plan_season(episodes(3, e3="2099-01-01"), 1, ["tt1"], queued={1})
        text = season_queue_row.describe_plan(plan)
        self.assertIn("1 episode will be downloaded.", text)
        self.assertIn("1 is already downloaded", text)
        self.assertIn("1 has not aired yet.", text)
        self.assertIn("deleted after 7 days", text)
        self.streams = {1: [http(1)]}
        self.add(3)
        sd.tick()
        line = season_queue_row.describe_batch(sd.snapshot()[0], sd.status())
        self.assertIn("0 of 3 downloaded", line)
        self.assertIn("1 in progress", line)
        self.assertIn("no working stream for episode 2, 3", line)


if __name__ == "__main__":
    unittest.main()
