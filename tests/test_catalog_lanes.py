import threading
import time
import unittest
from types import SimpleNamespace


from src import catalog_lanes as lanes
from src.window_discover_batches import DiscoverBatchesMixin


class FakeBox:
    """Just enough of a Gtk.Box: ordered children."""

    def __init__(self, children):
        self.items = list(children)
        for c in self.items:
            c.get_next_sibling = lambda c=c: self._after(c)

    def _after(self, child):
        i = self.items.index(child) + 1
        return self.items[i] if i < len(self.items) else None

    def get_first_child(self):
        return self.items[0] if self.items else None

    def remove(self, child):
        self.items.remove(child)


def slot(**attrs):
    return SimpleNamespace(**{"_is_populated": False, "_awaiting_late_row": False, **attrs})


class TestCatalogLanes(unittest.TestCase):
    def test_lane_of(self):
        for row, lane in (
            ({"_source": "custom_plugin", "manifest_url": "custom://catalog/cloudstream.x"}, lanes.LANE_CLOUDSTREAM),
            ({"_source": "custom_plugin", "manifest_url": "custom://catalog/mine"}, lanes.LANE_PLUGIN),
            ({"_source": "nuvio_plugin", "manifest_url": "nuvio://catalog/a"}, lanes.LANE_PLUGIN),
            ({"_source": "tmdb_catalog"}, lanes.LANE_TMDB),
            ({"_source": "genre_cache"}, lanes.LANE_TMDB),
            ({"manifest_url": "https://example.org/manifest.json"}, lanes.LANE_STREMIO),
        ):
            self.assertEqual(lanes.lane_of(row), lane, row)

    def test_stuck_cloudstream_rows_block_neither_lanes_nor_the_batch(self):
        pools = lanes.LanePools(1)
        release = threading.Event()
        try:
            futures = {pools.submit(lanes.LANE_CLOUDSTREAM, release.wait, 20): lanes.LANE_CLOUDSTREAM
                       for _ in range(6)}
            addon = pools.submit(lanes.LANE_STREMIO, lambda: "row")
            futures[addon] = lanes.LANE_STREMIO
            started = time.monotonic()
            self.assertEqual(list(lanes.iter_batch(futures, 10.0)), [addon])
            self.assertLess(time.monotonic() - started, 4.0)
        finally:
            release.set()
            pools.shutdown(wait=True, cancel_futures=True)
        with self.assertRaises(RuntimeError):
            pools.submit(lanes.LANE_TMDB, lambda: None)

    def test_what_holds_the_next_batch(self):
        slow = slot(_awaiting_late_row=True, _lane=lanes.LANE_CLOUDSTREAM)
        tmdb = slot(_awaiting_late_row=True, _lane=lanes.LANE_TMDB)
        self.assertFalse(lanes.late_rows_hold_next_batch([slot(), slow]))
        self.assertTrue(lanes.late_rows_hold_next_batch([slow, tmdb]))
        self.assertTrue(lanes.late_rows_hold_next_batch([slow] * lanes.MAX_LATE_SLOW_ROWS))

    def test_rows_cut_off_by_leaving_the_view_load_again(self):
        rows = [{"title": t} for t in "abcde"]
        box = FakeBox([
            slot(_row_info=rows[0], _is_populated=True),
            slot(_row_info=rows[1], _row_lost=True),
            slot(_row_info=rows[2], _awaiting_late_row=True, _row_request_id=1),
        ])
        view = {"box": box, "catalog_list": rows, "next_row_index": 4}
        DiscoverBatchesMixin._requeue_lost_discover_rows(SimpleNamespace(discover_request_id=2), view)
        self.assertEqual([r["title"] for r in rows], list("adbce"))
        self.assertEqual(view["next_row_index"], 2)
        self.assertEqual(len(box.items), 1)


if __name__ == "__main__":
    unittest.main()
