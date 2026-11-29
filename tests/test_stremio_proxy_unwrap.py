"""Links wrapped in another app's local streaming-server proxy (127.0.0.1:11470)
are played directly with their headers (stream_processing.unwrap_stremio_proxy_url)."""
import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src import stream_processing as sp

WRAPPED = ("http://127.0.0.1:11470/proxy/d=https%3A%2F%2Fbcdnxw.hakunaymatata.com&h=User-Agent%3AMozilla%2F5.0+"
           "%28Windows+NT+10.0%3B+Win64%3B+x64%29+AppleWebKit%2F537.36+%28KHTML%2C+like+Gecko%29+Chrome%2F154.0.0.0"
           "+Safari%2F537.36&h=Referer%3Ahttps%3A%2F%2Fmovie-box.co%2F/resource/97eb38d976d45c4117bc6f4538b4674f.mp4"
           "?sign=788602ba60885c944497ead2aa3635da&t=1795980123")


class TestUnwrap(unittest.TestCase):
    def test_destination_path_query_and_headers(self):
        url, headers = sp.unwrap_stremio_proxy_url(WRAPPED)
        self.assertEqual(url, "https://bcdnxw.hakunaymatata.com/resource/97eb38d976d45c4117bc6f4538b4674f.mp4"
                              "?sign=788602ba60885c944497ead2aa3635da&t=1795980123")
        self.assertEqual(headers["Referer"], "https://movie-box.co/")
        self.assertTrue(headers["User-Agent"].startswith("Mozilla/5.0 (Windows NT 10.0; Win64; x64)"))

    def test_other_links_are_left_alone(self):
        self.assertIsNone(sp.unwrap_stremio_proxy_url("https://cdn.example/proxy/d=x/v.mp4"))
        self.assertIsNone(sp.unwrap_stremio_proxy_url("http://127.0.0.1:11470/proxy/d=file%3A%2F%2F%2Fetc/passwd"))
        self.assertIsNone(sp.unwrap_stremio_proxy_url("http://127.0.0.1:11470/abc/0"))


if __name__ == "__main__":
    unittest.main()
