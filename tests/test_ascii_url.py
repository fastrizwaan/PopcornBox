"""Poster URLs with non-ASCII characters are percent-encoded before the GET."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src.api import ascii_url  # noqa: E402


class AsciiUrlTests(unittest.TestCase):
    def test_en_dash_in_path(self):
        self.assertEqual(
            ascii_url("https://vegamoviez.cv/wp-content/uploads/2022/11/Star-Wars-Andor-Season-1-–-2-200x300.jpg"),
            "https://vegamoviez.cv/wp-content/uploads/2022/11/Star-Wars-Andor-Season-1-%E2%80%93-2-200x300.jpg")

    def test_existing_escapes_and_query_kept(self):
        self.assertEqual(ascii_url("https://a.b/x%20y.jpg?q=1&r=é"), "https://a.b/x%20y.jpg?q=1&r=%C3%A9")

    def test_idn_host(self):
        self.assertEqual(ascii_url("https://münchen.de/a.png"), "https://xn--mnchen-3ya.de/a.png")

    def test_ascii_unchanged(self):
        url = "https://image.tmdb.org/t/p/w300/abc.jpg?x=1"
        self.assertIs(ascii_url(url), url)


if __name__ == "__main__":
    unittest.main()
