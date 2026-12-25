"""Tiered stream search: a few providers first, the next only when needed."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.modules.setdefault("mpv", MagicMock())

_schema_dir = tempfile.TemporaryDirectory()
_schema_path = Path("data/io.github.fastrizwaan.PopcornBox.gschema.xml")
if _schema_path.exists():
    (Path(_schema_dir.name) / _schema_path.name).write_text(_schema_path.read_text())
    subprocess.run(["glib-compile-schemas", _schema_dir.name], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = _schema_dir.name

from src import api, database, stream_tiers


class _StatsDir(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        patcher = patch.object(database, "CONFIG_DIR", Path(self._dir.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._dir.cleanup)
        stream_tiers._stats = None
        self.addCleanup(setattr, stream_tiers, "_stats", None)
        prio = patch("src.app_prefs.provider_priority", return_value=[])
        self.priority = prio.start()
        self.addCleanup(prio.stop)


class TestBuildPlan(_StatsDir):
    def test_defaults(self):
        from src import app_prefs
        self.assertEqual([app_prefs.default(k) for k in (
            "stream_tier_size", "stream_preferred_target",
            "stream_first_round_id_sets", "stream_first_round_catalog_sets")], [4, 3, 1, 1])

    def test_id_providers_first_then_catalog_then_title(self):
        providers = [("T1", "title"), ("C1", "catalog"), ("A", "id"), ("B", "id"),
                     ("C", "id"), ("D", "id"), ("C2", "catalog")]
        plan = stream_tiers.build_plan(providers, 3, catalog_sets=0)
        # Groups of three: the ID group, then the ID leftover with the
        # catalog providers, then what is left; ID providers first.
        self.assertEqual(plan, [["A", "B", "C"], ["D", "C1", "C2"], ["T1"]])
        # The option: a catalog set asked with the first ID set.
        plan = stream_tiers.build_plan(providers, 3, catalog_sets=1)
        self.assertEqual(plan, [["A", "B", "C", "D", "C1", "C2"], ["T1"]])

    def test_torrent_addons_are_never_in_id_sets(self):
        providers = [("Torrentflow", "torrent"), ("A", "id"), ("B", "id"), ("T1", "title")]
        plan = stream_tiers.build_plan(providers, 2)
        self.assertEqual(plan, [["A", "B"], ["T1", "Torrentflow"]])
        plan = stream_tiers.build_plan([("Torrentflow", "torrent"), ("A", "id")], 1, id_sets=2)
        self.assertEqual(plan, [["A"], ["Torrentflow"]])

    def test_every_group_has_three(self):
        providers = ([(f"I{i}", "id") for i in range(93)] + [(f"C{i}", "catalog") for i in range(7)]
                     + [("T1", "title"), ("T2", "title")])
        plan = stream_tiers.build_plan(providers, 3, catalog_sets=0)
        # 31 ID sets, then 2 catalog sets, then the rest: every one of three.
        self.assertEqual([len(t) for t in plan], [3] * 34)
        kinds = [[n[0] for n in t] for t in plan]
        self.assertEqual(kinds[:31], [["I"] * 3] * 31)
        self.assertEqual(kinds[31:33], [["C"] * 3] * 2)
        self.assertEqual(plan[33], ["C6", "T1", "T2"])

    def test_groups_are_dealt_so_each_has_a_good_provider(self):
        stream_tiers.record_search({
            "Best": (9, 1.0, False), "Good": (9, 2.0, False),
            "Weak": (0, 9.0, False), "Worst": (0, 20.0, True),
        })
        plan = stream_tiers.build_plan(
            [("Worst", "id"), ("Weak", "id"), ("Good", "id"), ("Best", "id")], 2, title_key="t1")
        self.assertEqual(plan, [["Best", "Weak"], ["Good", "Worst"]])

    def test_titles_take_groups_in_turn(self):
        providers = [(n, "id") for n in "ABCDEFGHI"]
        firsts = [stream_tiers.build_plan(providers, 3, title_key=f"tt{i}")[0] for i in range(4)]
        self.assertEqual(firsts, [["A", "D", "G"], ["B", "E", "H"], ["C", "F", "I"], ["A", "D", "G"]])

    def test_title_keeps_its_group(self):
        providers = [(n, "id") for n in "ABCDEF"]
        first = stream_tiers.build_plan(providers, 3, title_key="tt1")
        stream_tiers.build_plan(providers, 3, title_key="tt2")
        stream_tiers._stats = None  # also after a restart
        self.assertEqual(stream_tiers.build_plan(providers, 3, title_key="tt1"), first)

    def test_user_priority_leads_the_deal(self):
        self.priority.return_value = ["Mine"]
        plan = stream_tiers.build_plan([("A", "id"), ("B", "id"), ("Mine", "id")], 2, title_key="t")
        self.assertEqual(plan[0][0], "Mine")

    PROVIDERS = ([(f"I{i}", "id") for i in range(9)] + [(f"C{i}", "catalog") for i in range(6)]
                 + [("T1", "title")])

    def test_first_round_two_id_sets_no_catalog(self):
        plan = stream_tiers.build_plan(self.PROVIDERS, 3, id_sets=2, catalog_sets=0, mix=False)
        self.assertEqual([n[0] for n in plan[0]], ["I"] * 6)
        self.assertEqual([len(t) for t in plan], [6, 3, 3, 3, 1])

    def test_first_round_prefers_a_set_of_catalog_providers_only(self):
        providers = [(f"I{i}", "id") for i in range(5)] + [(f"C{i}", "catalog") for i in range(5)]
        plan = stream_tiers.build_plan(providers, 2, id_sets=1, catalog_sets=1, mix=False)
        # I4 is left over and pairs with C0; round 1 takes C1+C2 instead.
        self.assertEqual([n[0] for n in plan[0]], ["I", "I", "C", "C"])
        self.assertIn(["I4", "C0"], plan)

    def test_first_round_catalog_only(self):
        plan = stream_tiers.build_plan(self.PROVIDERS, 3, id_sets=0, catalog_sets=1, mix=False)
        self.assertEqual([n[0] for n in plan[0]], ["C"] * 3)
        self.assertEqual([n[0] for n in plan[1]], ["I"] * 3)

    def test_mix_puts_one_catalog_provider_in_each_set(self):
        plan = stream_tiers.build_plan(self.PROVIDERS, 3, id_sets=1, catalog_sets=1, mix=True)
        self.assertEqual([len(t) for t in plan], [3, 3, 3, 3, 3, 1])
        catalog_counts = [sum(1 for n in t if n.startswith("C")) for t in plan[:5]]
        self.assertEqual(sorted(catalog_counts), [1, 1, 1, 1, 2])  # 6 catalog over 5 sets

    def test_pinned_join_first_tier(self):
        plan = stream_tiers.build_plan(
            [("A", "id"), ("B", "id"), ("C", "id"), ("Cat", "catalog")], 2, pinned=["cat"])
        self.assertEqual(plan, [["Cat", "A"], ["B", "C"]])

    def test_stats_survive_restart(self):
        stream_tiers.record_search({"A": (3, 1.5, False)})
        before = stream_tiers.score("A")
        stream_tiers._stats = None
        self.assertAlmostEqual(stream_tiers.score("A"), before)
        self.assertGreater(before, stream_tiers.score("Never Asked"))


class TestWebPageUrl(unittest.TestCase):
    def test_pages_are_not_media(self):
        from src.stream_types import is_web_page_url
        self.assertTrue(is_web_page_url(
            "https://www.fzfilms.cms/movie-J%C3%A3o_1080P-.html/season-0/episode-0-"))
        self.assertTrue(is_web_page_url("https://h.example/watch.htm"))
        for url in ("https://x.example/v/film.mp4", "https://x.example/master.m3u8?next=a.html",
                    "https://cdn.example/stream.php?id=4", "https://pixeldrain.dev/u/negn6f",
                    "magnet:?xt=urn:btih:abc", None):
            self.assertFalse(is_web_page_url(url), url)


class TestTierGate(unittest.TestCase):
    def test_asking_lists_started_unanswered_providers(self):
        import threading
        gate = stream_tiers.TierGate({"a": 0, "b": 0, "c": 1}, 2, auto=True)
        release = threading.Event()
        jobs = [threading.Thread(target=gate.wrap(n, lambda: release.wait(5))) for n in ("A", "B", "C")]
        for j in jobs:
            j.start()
        deadline = time.monotonic() + 2
        while len(gate.asking()) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(sorted(gate.asking()), ["A", "B"])  # C's tier is not open
        release.set()
        gate.cancel()
        for j in jobs:
            j.join(5)
        self.assertEqual(gate.asking(), [])

    def test_later_tier_waits_then_runs_when_opened(self):
        gate = stream_tiers.TierGate({"a": 0, "b": 1}, 2, auto=True)
        ran = []
        job = gate.wrap("b", lambda: ran.append("b") or ("b", ["s"]))
        t = threading.Thread(target=lambda: ran.append(job()))
        t.start()
        t.join(0.3)
        self.assertEqual(ran, [])  # tier 1 not opened: no request
        gate.open(1)
        t.join(2)
        self.assertEqual(ran, ["b", ("b", ["s"])])

    def test_cancelled_tier_is_never_asked(self):
        gate = stream_tiers.TierGate({"a": 0, "b": 1}, 2, auto=True)
        called = []
        job = gate.wrap("b", lambda: called.append(1))
        gate.mark_satisfied()
        self.assertEqual(job(), ("b", stream_tiers.NOT_ASKED))
        self.assertEqual(called, [])

    def test_step_opens_on_time_or_when_all_answered(self):
        gate = stream_tiers.TierGate({}, 6, auto=True, round_seconds=3.0)
        t0 = gate.opened_at
        self.assertFalse(gate.step(False, False, now=t0 + 1))
        self.assertTrue(gate.step(False, False, now=t0 + 3.1))  # its time is up
        self.assertEqual(gate.opened, 1)
        self.assertTrue(gate.step(False, True, now=gate.opened_at))  # all answered
        self.assertEqual(gate.opened, 2)

    def test_no_new_group_while_the_player_opens_a_stream(self):
        opening = [True]
        stream_tiers.set_player_opening(lambda: opening[0])
        self.addCleanup(stream_tiers.set_player_opening, None)
        gate = stream_tiers.TierGate({}, 6, auto=True, round_seconds=3.0)
        self.assertEqual(gate.opened, 0)  # the first is asked at once
        t0 = gate.opened_at
        self.assertFalse(gate.step(True, True, now=t0 + 4))
        self.assertGreater(gate.next_open_at(), t0 + 4)  # the loop does not spin
        self.assertFalse(gate.step(True, True, now=t0 + 14))
        self.assertAlmostEqual(gate.held, 10, places=3)
        opening[0] = False
        self.assertTrue(gate.step(True, True, now=t0 + 15))
        self.assertAlmostEqual(gate.held, 11, places=3)
        opening[0] = True
        self.assertFalse(gate.step(True, True, now=t0 + 20))
        self.assertTrue(gate.step(True, True, now=t0 + 20 + stream_tiers.HOLD_SECONDS))  # not for ever

    def test_always_one_group_at_a_time(self):
        for have_streams in (False, True):
            gate = stream_tiers.TierGate({}, 6, auto=True)
            for expected in range(1, 6):
                self.assertTrue(gate.step(have_streams, True))
                self.assertEqual(gate.opened, expected)  # never several at once
            self.assertFalse(gate.more_to_open())

    def test_manual_search_opens_everything_at_once(self):
        gate = stream_tiers.TierGate({}, 4, auto=False)
        self.assertEqual(gate.opened, 3)
        self.assertIsNone(gate.next_open_at())


class _Scraper:
    lookup = "id"

    def __init__(self, name):
        self.id = "custom." + name.lower()
        self.name = name


class TestTieredSearchEndToEnd(_StatsDir):
    """The real collection loop with fake providers on a clock."""

    PLAN = [["A", "B"], ["C", "D"], ["E", "F"], ["G", "H"]]

    def _run(self, behaviour, round_seconds=0.3, target=1, **tiering_extra):
        started = {}
        t0 = time.monotonic()

        def fake_custom(scraper, imdb_id=None, **kw):
            started[scraper.name] = time.monotonic() - t0
            entry = behaviour.get(scraper.name, (0.05, None))
            if callable(entry):
                entry = entry(imdb_id)
            delay, quality, *url = entry
            time.sleep(delay)
            if not quality:
                return []
            return [{"name": f"{scraper.name} {quality}", "title": f"Film {quality}",
                     "url": url[0] if url else f"https://{scraper.name.lower()}.example/v/{quality}.m3u8",
                     "is_http": True,
                     "is_custom_plugin": True, "addon_name": scraper.name, "addon_names": [scraper.name]}]

        tiering = dict({"plan": [list(t) for t in self.PLAN], "search": (0, None), "auto": True}, **tiering_extra)
        scrapers = [_Scraper(n) for t in self.PLAN for n in t]
        from src.stream_types import is_web_page_url
        preferred = lambda streams, _l="": [
            s for s in streams or []
            if "1080p" in str(s.get("name")) and not is_web_page_url(s.get("url"))]
        with patch("src.api.database.get_addons", return_value=[]), \
             patch("src.api.database.get_cached_streams", side_effect=lambda k, *a, **kw: (None, None) if kw.get("return_age") else None), \
             patch("src.api.database.save_stream_cache_gaps"), \
             patch("src.api.database.get_stream_cache_gaps", return_value=[]), \
             patch("src.api.database.save_cached_streams_full", side_effect=lambda *a, **k: a[3]), \
             patch("src.plugins.is_plugins_enabled", return_value=False), \
             patch("src.tmdb_helper.resolve_all_provider_ids", return_value=[]), \
             patch("src.tmdb_helper.resolve_to_tmdb_id", return_value=None), \
             patch("src.tmdb_helper.resolve_tmdb_id_for_kind", return_value="123"), \
             patch("src.custom_plugins.is_custom_plugins_enabled", return_value=True), \
             patch("src.custom_plugins.get_enabled_scrapers_for_type", return_value=scrapers), \
             patch("src.custom_plugins.execute_custom_scraper", side_effect=fake_custom), \
             patch.object(stream_tiers, "preferred_streams", side_effect=preferred), \
             patch.object(stream_tiers, "preferred_target", return_value=target), \
             patch.object(stream_tiers, "ROUND_SECONDS", round_seconds):
            # TierGate's default was bound at definition: pass the patched one.
            orig_init = stream_tiers.TierGate.__init__
            with patch.object(stream_tiers.TierGate, "__init__",
                              lambda self, *a, **k: orig_init(self, *a, **dict(k, round_seconds=round_seconds))):
                results = api.get_torrents_streamed("tt7654321", media_type="movie", title="Film",
                                                    force_refresh=True, tiering=tiering)
        return started, results, tiering, time.monotonic() - t0

    def test_fast_preferred_stream_skips_other_tiers(self):
        started, results, tiering, took = self._run({"A": (0.05, "1080p")})
        self.assertEqual(sorted(started), ["A", "B"])
        self.assertEqual(tiering["searched_to"], 1)
        self.assertLess(took, 2.0)

    def test_slow_empty_tier_does_not_hold_back_the_next(self):
        started, results, tiering, took = self._run({
            "A": (1.5, None), "B": (1.5, None), "C": (0.05, "1080p")})
        self.assertLess(started["C"], 1.0)  # started before tier 0 answered
        self.assertNotIn("E", started)
        self.assertEqual(tiering["searched_to"], 2)

    def test_streams_without_preferred_go_on_until_preferred(self):
        found = {n: (0.05, "720p") for n in "ABCDEFGH"}
        found["G"] = (0.05, "1080p")
        started, results, tiering, took = self._run(found)
        # 720p everywhere: tier after tier, until tier 4 brings 1080p.
        self.assertEqual(sorted(started), list("ABCDEFGH"))
        self.assertEqual(tiering["searched_to"], 4)
        self.assertLess(started["G"], 2.0)

    def test_search_goes_on_until_three_preferred_streams(self):
        found = {"A": (0.05, "1080p"), "D": (0.05, "1080p"), "G": (0.05, "1080p"), "H": (0.05, "1080p")}
        started, results, tiering, took = self._run(found, target=3)
        # One preferred stream in each of tiers 1, 2 and 4: the third ends it.
        self.assertEqual(sorted(started), list("ABCDEFGH"))
        self.assertEqual(tiering["searched_to"], 4)
        started, results, tiering, took = self._run({"A": (0.05, "1080p"), "B": (0.05, "1080p"),
                                                     "C": (0.05, "1080p")}, target=3)
        self.assertEqual(tiering["searched_to"], 2)
        self.assertNotIn("E", started)
        # Fewer providers than that: every set, then the search ends.
        started, results, tiering, took = self._run({"A": (0.05, "1080p")}, target=3)
        self.assertEqual(tiering["searched_to"], 4)

    def test_catalog_plugin_is_asked_for_its_own_entry_of_the_title(self):
        # Asked by IMDb id it has nothing; its catalog has the title.
        behaviour = {"A": lambda ident: (0.05, "1080p") if ident == "a:film-2026" else (0.05, None)}
        with patch("src.custom_plugins._scraper_serves", side_effect=lambda sc, cap: sc.name == "A"), \
             patch("src.custom_plugins.find_route_by_title",
                   side_effect=lambda pid, title, *a, **k: "a:film-2026" if pid == "custom.a" else None) as find:
            started, results, tiering, took = self._run(behaviour)
        self.assertEqual([c.args[:2] for c in find.call_args_list], [("custom.a", "Film")])
        self.assertTrue(any("1080p" in str(s.get("name")) for s in results))
        self.assertEqual(tiering["searched_to"], 1)  # the preferred stream ended the search

    def test_web_page_decoy_is_not_a_preferred_stream(self):
        decoy = "https://www.fzfilms.cms/movie-Film_1080P-.html/season-0/episode-0-"
        started, results, tiering, took = self._run({"A": (0.05, "1080p", decoy), "C": (0.05, "1080p")})
        self.assertIn("C", started)  # the decoy did not end the search
        self.assertFalse(any("fzfilms" in str(s.get("url")) for s in results))
        self.assertTrue(any(s.get("url", "").startswith("https://c.example/") for s in results))

    def test_search_more_stops_at_the_first_new_streams(self):
        started, results, tiering, took = self._run(
            {"E": (0.05, "480p")}, search=(1, None), goal="new")
        self.assertNotIn("A", started)  # tier 1 was asked before
        self.assertIn("E", started)
        self.assertNotIn("G", started)
        self.assertEqual(tiering["searched_to"], 3)

    def test_nothing_found_asks_every_tier(self):
        started, results, tiering, took = self._run({})
        self.assertEqual(sorted(started), list("ABCDEFGH"))
        self.assertEqual(tiering["searched_to"], 4)


if __name__ == "__main__":
    unittest.main()


class TestTitleLanguageForSearch(unittest.TestCase):
    def _page(self, stub, details=None):
        from src.details_stream_fetch import DetailsStreamFetchMixin
        page = DetailsStreamFetchMixin.__new__(DetailsStreamFetchMixin)
        page.movie_stub = stub
        page.movie_details = details or {}
        return page

    def test_imdb_title_uses_its_language(self):
        page = self._page({"id": "tt1234567"}, {"original_language": "en"})
        self.assertEqual(page._title_language_for_search(), "en")

    def test_catalog_entry_language_is_not_trusted(self):
        # A Tamil film from a ChanVerse catalog was taken for English: its
        # unlabeled "Original Audio" 1080p ended the search.
        page = self._page({"id": "chan:abc"}, {"language": "English"})
        self.assertEqual(page._title_language_for_search(), "")
        orig = {"title": "Film\nFilmCrateIN (Original Audio) DASH\n1080p", "name": "X 1080p", "quality": "1080p",
                "url": "https://x.example/a.mpd"}
        tamil = dict(orig, title="Film\nFilmCrateIN (Tamil Audio)\nAudio: Tamil\n1080p")
        with patch("src.media_languages.preferred_audio_rank_sets",
                   return_value=[{"en", "eng", "english"}, {"hi", "hin", "hindi"}]):
            self.assertFalse(stream_tiers.is_satisfying([orig, tamil], page._title_language_for_search()))
            self.assertTrue(stream_tiers.is_satisfying([orig, tamil], "en"))

    def test_any_chosen_audio_language_in_1080p_is_enough(self):
        hindi = {"title": "Film\nAudio: Hindi\n1080p", "name": "X 1080p", "quality": "1080p",
                 "url": "https://x.example/h.mpd"}
        hindi_720 = dict(hindi, title="Film\nAudio: Hindi\n720p", name="X 720p", quality="720p")
        tamil = dict(hindi, title="Film\nAudio: Tamil\n1080p")
        with patch("src.media_languages.preferred_audio_rank_sets",
                   return_value=[{"en", "eng", "english"}, {"hi", "hin", "hindi"}]):
            self.assertTrue(stream_tiers.is_satisfying([hindi], ""))
            self.assertFalse(stream_tiers.is_satisfying([hindi_720, tamil], ""))
            # Three preferred streams, in any mix of the chosen languages.
            # Three providers with one, in any mix of the chosen languages.
            hindi = dict(hindi, addon_names=["P1"])
            english = dict(hindi, title="Film\nAudio: English\n1080p", url="https://x.example/e.mpd",
                           addon_names=["P2"])
            third = dict(hindi, url="https://y.example/h.mpd", addon_names=["P3"])
            self.assertFalse(stream_tiers.is_satisfying([hindi, english, tamil], "", need=3))
            self.assertTrue(stream_tiers.is_satisfying([hindi, english, third], "", need=3))
            # Five links of one provider count once.
            same = [dict(hindi, url=f"https://x.example/{i}.mpd") for i in range(5)]
            self.assertFalse(stream_tiers.is_satisfying(same, "", need=2))
            # A torrent never ends the search: it is for a direct stream.
            torrent = dict(hindi, url="magnet:?xt=urn:btih:abc", infoHash="abc")
            self.assertFalse(stream_tiers.is_satisfying([torrent], ""))
