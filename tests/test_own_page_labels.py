"""Streams found on the opened card's own page are often labelled only with
the provider, the quality and the file host. Such a label is not another
film's title; a longer name on a reused page still is."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src.stream_matching import MATCH_MISMATCH, strict_stream_title_mismatch  # noqa: E402


def stream(name, url="https://cdn.example/hls/ab12cd34ef56/master.m3u8"):
    return {"name": name, "title": f"{name} 720p", "url": url, "addon_name": "Film Barn", "addon_names": ["Film Barn"]}


class TestOwnPageLabels(unittest.TestCase):
    def dropped(self, name, own_page=True, **kw):
        return strict_stream_title_mismatch(stream(name, **kw), "Quiet River", own_page=own_page) == MATCH_MISMATCH

    def test_provider_quality_and_host_is_no_title(self):
        for name in ("FilmBarn 720p Boxhost", "Film Barn S4E5 720p (Boxhost [FAST DOWNLOAD [R9]])",
                     "Film Barn [HD 1080p] Boxhost [Second Server [V2]]", "Boxhost [Fast Second Server]"):
            self.assertFalse(self.dropped(name), name)

    def test_another_film_is_still_dropped(self):
        self.assertTrue(self.dropped("Film Barn Loud Mountain 720p"))
        self.assertTrue(self.dropped("Film Barn 720p Boxhost", url="https://cdn.example/Loud.Mountain.2020.720p.mkv"))

    def test_other_searches_stay_strict(self):
        self.assertTrue(self.dropped("FilmBarn 720p Boxhost", own_page=False))


if __name__ == "__main__":
    unittest.main()
