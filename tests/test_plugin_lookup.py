import base64
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.plugin_lookup import searches_by_title  # noqa: E402

_STD = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_OBF = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/"


def _obfuscated(text):
    """``text`` as an obfuscator.io string-table entry."""
    return base64.b64encode(text.encode()).decode().rstrip("=").translate(str.maketrans(_STD, _OBF))


class TestSearchesByTitle(unittest.TestCase):
    def test_id_based_embed(self):
        code = "const url = `https://vidchain.pro/api/b/movie/${tmdbId}`; const p = new URLSearchParams();"
        self.assertFalse(searches_by_title(code))

    def test_site_search(self):
        self.assertTrue(searches_by_title("fetch(`${BASE}/?s=${encodeURIComponent(title)}`)"))
        self.assertTrue(searches_by_title("fetch(BASE + '/search?q=' + q)"))

    def test_obfuscated_site_search(self):
        # SiteCb: the endpoint only appears in the encoded string table.
        code = "function _0x576f(){const a=['%s','%s'];return a;}" % (
            _obfuscated("/film-api/v1.1.0/movie/searchByKeyword?"), _obfuscated("application/json"))
        self.assertNotIn("searchByKeyword", code)
        self.assertTrue(searches_by_title(code))

    def test_lookups_by_id_and_tmdb_search_do_not_count(self):
        code = ("const subs = `https://sub.wyzie.ru/search?id=${tmdbId}`;"
                "const t = `https://api.themoviedb.org/3/search/movie?query=${q}`;"
                "const u = `${BASE}/movie/${tmdbId}`;")
        self.assertFalse(searches_by_title(code))

    def test_empty(self):
        self.assertFalse(searches_by_title(""))
        self.assertFalse(searches_by_title(None))


if __name__ == "__main__":
    unittest.main()
