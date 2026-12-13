import json
import unittest
from unittest.mock import patch

from src import api


class MetaStreamParserTest(unittest.TestCase):
    def test_metas_are_read_as_chunks_arrive(self):
        doc = json.dumps({"metas": [{"id": f"c{i}", "name": f"Channel {i}", "x": {"y": [1, "]}"]}} for i in range(5)]})
        parser = api._MetaStreamParser()
        seen = []
        for start in range(0, len(doc), 7):
            parser.feed(doc[start:start + 7])
            seen.append(len(parser.metas))
        self.assertEqual([m["id"] for m in parser.metas], [f"c{i}" for i in range(5)])
        self.assertEqual(parser.state, "done")
        self.assertEqual(parser.text, doc)
        # Metas became available progressively, not only at the end.
        self.assertLess(seen.index(1), len(seen) - 1)


class OversizedCatalogPagingTest(unittest.TestCase):
    def setUp(self):
        api._OVERSIZED_CATALOGS.clear()
        self.addon = {
            "name": "Big", "manifest_url": "https://big.example/manifest.json",
            "catalogs": [{"type": "tv", "id": "all", "extra": [{"name": "skip"}]}],
        }
        self.metas = [{"id": f"ch{i}", "name": f"Channel {i}", "poster": "p", "type": "tv"} for i in range(400)]

    def test_later_pages_come_from_the_first_response(self):
        requested = []

        def fake_request(url, **_kw):
            requested.append(url)
            return {"metas": self.metas}

        with patch("src.database.get_addons", return_value=[self.addon]), \
             patch("src.api._get_cached_request", side_effect=fake_request), \
             patch("src.database.save_cached_metadata"), \
             patch("src.database.get_cached_metadata", return_value=None):
            kw = dict(media_type="tv", catalog_id="all", catalog_url=self.addon["manifest_url"], limit=50)
            page1 = api.fetch_items(page=1, **kw)
            page3 = api.fetch_items(page=3, **kw)

        self.assertEqual([m["id"] for m in page1], [f"ch{i}" for i in range(50)])
        self.assertEqual([m["id"] for m in page3], [f"ch{i}" for i in range(100, 150)])
        # Page 3 asked for the same skip-less URL (served from cache), never skip=100.
        self.assertEqual(len(set(requested)), 1)
        self.assertNotIn("skip=", requested[-1])


if __name__ == "__main__":
    unittest.main()
