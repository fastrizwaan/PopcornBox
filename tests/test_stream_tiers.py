"""Tiered stream search: a few providers first, the next only when needed."""
import os
import subprocess
import sys
import tempfile
import threading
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
    def test_id_providers_first_then_catalog_then_title(self):
        providers = [("T1", "title"), ("C1", "catalog"), ("A", "id"), ("B", "id"),
                     ("C", "id"), ("D", "id"), ("C2", "catalog")]
        plan = stream_tiers.build_plan(providers, 3)
        # Four ID providers make two groups of two, dealt in turn.
        self.assertEqual(plan, [["A", "C"], ["B", "D"], ["C1", "C2"], ["T1"]])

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

    def test_pinned_join_first_tier(self):
        plan = stream_tiers.build_plan(
            [("A", "id"), ("B", "id"), ("C", "id"), ("Cat", "catalog")], 2, pinned=["cat"])
        self.assertEqual(plan, [["Cat", "A", "C"], ["B"]])

    def test_stats_survive_restart(self):
        stream_tiers.record_search({"A": (3, 1.5, False)})
        before = stream_tiers.score("A")
        stream_tiers._stats = None
        self.assertAlmostEqual(stream_tiers.score("A"), before)
        self.assertGreater(before, stream_tiers.score("Never Asked"))


class TestSearchByTiers(unittest.TestCase):
    PLAN = [["A"], ["B"], ["C"], ["D"], ["E"]]

    def _run(self, answers, satisfied_after=None, **tiering):
        tiering = dict({"plan": [list(t) for t in self.PLAN], "search": (0, 1), "auto": True}, **tiering)
        asked = []
        delivered = []

        def search(cb):
            start, stop = tiering["search"]
            asked.append((start, stop))
            streams = answers.get(start, [])
            cb(streams, is_cached=False, is_complete=True)
            return streams

        def satisfying(streams, _lang=""):
            return satisfied_after is not None and len(asked) - 1 >= satisfied_after

        with patch.object(stream_tiers, "is_satisfying", side_effect=satisfying):
            api._search_by_tiers(search, lambda s, is_cached=False, is_complete=False:
                                 delivered.append((list(s), is_complete)), tiering, threading.Event())
        return asked, delivered, tiering

    def test_stops_at_first_tier_with_preferred_stream(self):
        asked, delivered, tiering = self._run({0: [{"url": "a"}]}, satisfied_after=0)
        self.assertEqual(asked, [(0, 1)])
        self.assertEqual(tiering["searched_to"], 1)
        self.assertEqual([c for _s, c in delivered], [False, True])

    def test_goes_on_while_nothing_preferred_then_stops(self):
        streams = [{"url": "720"}]
        asked, delivered, _t = self._run({0: streams, 1: streams, 2: streams, 3: streams})
        self.assertEqual(asked, [(0, 1), (1, 2), (2, 3)])  # MAX_AUTO_TIERS rounds
        self.assertTrue(delivered[-1][1])
        self.assertFalse(any(c for _s, c in delivered[:-1]))

    def test_nothing_found_asks_every_remaining_tier(self):
        asked, _d, tiering = self._run({})
        self.assertEqual(asked, [(0, 1), (1, 2), (2, 3), (3, 5)])
        self.assertEqual(tiering["searched_to"], 5)

    def test_manual_round_is_not_extended(self):
        asked, _d, _t = self._run({}, search=(1, 5), auto=False, include_unplanned=True)
        self.assertEqual(asked, [(1, 5)])


if __name__ == "__main__":
    unittest.main()
