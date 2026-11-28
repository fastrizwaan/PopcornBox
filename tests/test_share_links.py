"""Share text, service URLs and app deep links for the details-page Share menu."""
import unittest
from urllib.parse import parse_qs, urlparse

from src import share_links as sl

MOVIE = {"id": "tt0111161", "tmdb_id": 278, "title": "The Shawshank Redemption", "year": 1994, "type": "movie"}


def _q(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


class ShareTextTest(unittest.TestCase):
    def test_message_lists_every_link(self):
        self.assertEqual(sl.share_text(MOVIE), "\n".join([
            "The Shawshank Redemption (1994)",
            "IMDb: https://www.imdb.com/title/tt0111161/",
            "TMDB: https://www.themoviedb.org/movie/278",
            "Stremio Web: https://web.stremio.com/#/detail/movie/tt0111161",
            "Stremio: stremio:///detail/movie/tt0111161",
            "Nuvio: nuvio://meta?type=movie&id=tt0111161",
        ]))

    def test_whatsapp_web_url(self):
        url = sl.share_url("whatsapp", MOVIE)
        self.assertTrue(url.startswith("https://web.whatsapp.com/send?"))
        self.assertEqual(_q(url)["text"], sl.share_text(MOVIE))
        self.assertNotIn("+", url)  # spaces encoded as %20, not '+'

    def test_tmdb_only_series(self):
        d = {"id": "tmdb:1399", "title": "Show"}
        self.assertIsNone(sl.imdb_link(d, "series"))
        self.assertEqual(sl.tmdb_link(d, "series"), "https://www.themoviedb.org/tv/1399")
        self.assertEqual(sl.nuvio_link(d, "series"), "nuvio://meta?type=series&id=tmdb%3A1399")
        self.assertIsNone(sl.stremio_link(d, "series"))
        self.assertIsNone(sl.stremio_app_link(d, "series"))

    def test_no_ids_hides_link_only_services(self):
        d = {"id": "kitsu:1", "title": "Anime"}
        self.assertIsNone(sl.share_url("facebook", d))
        self.assertIsNone(sl.share_url("reddit", d))
        self.assertIsNone(sl.nuvio_link(d))
        self.assertEqual(_q(sl.share_url("whatsapp", d))["text"], "Anime")

    def test_episode_id_uses_show_id(self):
        d = {"id": "tt0944947:1:1", "title": "GoT", "type": "series"}
        self.assertEqual(sl.stremio_app_link(d), "stremio:///detail/series/tt0944947")
        self.assertEqual(sl.nuvio_link(d), "nuvio://meta?type=series&id=tt0944947")

    def test_telegram_does_not_repeat_url(self):
        tg = _q(sl.share_url("telegram", MOVIE))
        self.assertEqual(tg["url"], "https://www.imdb.com/title/tt0111161/")
        self.assertNotIn("imdb.com", tg["text"])
        self.assertIn("nuvio://meta", tg["text"])

    def test_email_and_unknown(self):
        self.assertTrue(sl.share_url("email", MOVIE).startswith("mailto:?subject="))
        self.assertIsNone(sl.share_url("unknown", MOVIE))


class ParseAppLinkTest(unittest.TestCase):
    def check(self, url, kind, item_id):
        self.assertEqual(sl.parse_app_link(url), {"type": kind, "id": item_id}, url)

    def test_round_trips_own_links(self):
        for d, mt in ((MOVIE, None), ({"id": "tmdb:1399"}, "series")):
            for build in (sl.stremio_link, sl.stremio_app_link, sl.nuvio_link):
                url = build(d, mt)
                if url:
                    meta = sl.parse_app_link(url)
                    self.assertIsNotNone(meta, url)

    def test_stremio_forms(self):
        self.check("stremio:///detail/series/tt0944947", "series", "tt0944947")
        self.check("stremio:///detail/series/tt0944947/tt0944947:1:1", "series", "tt0944947")
        self.check("stremio://detail/movie/tt0111161", "movie", "tt0111161")
        self.check("https://web.stremio.com/#/detail/series/tt0944947", "series", "tt0944947")

    def test_nuvio_forms(self):
        # Same cases as Nuvio's AppUrlBridgeTest.
        self.check("nuvio://meta?type=series&id=tt0944947", "series", "tt0944947")
        self.check("nuvio://series/tt0944947", "series", "tt0944947")
        self.check("nuvio://imdb/series/tt0944947", "series", "tt0944947")
        self.check("nuvio://tmdb/tv/1399", "series", "tmdb:1399")
        self.check("nuvio://meta?type=tv&tmdb=1399", "series", "tmdb:1399")
        self.check("nuvio://meta?type=series&id=tmdb%3A1399", "series", "tmdb:1399")
        self.check("nuvio://detail/movie/imdb:tt0111161", "movie", "tt0111161")
        # GIO hands URIs to do_open as "nuvio://meta/?..." (extra slash).
        self.check("nuvio://meta/?type=series&id=tmdb%3A1399", "series", "tmdb:1399")

    def test_rejects_other_links(self):
        for url in ("nuvio://auth/trakt?code=abc", "nuvio://downloads", "nuvio://party/K7M2QX",
                    "stremio://free.example.xyz/manifest.json", "nuvio://free.example.xyz/manifest.json",
                    "https://evil.example/#/detail/movie/tt1", "nuvio://meta?type=book&id=tt1", "", None):
            self.assertIsNone(sl.parse_app_link(url), url)


if __name__ == "__main__":
    unittest.main()
