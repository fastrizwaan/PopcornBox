"""Providers without streams say why: timed out, refused, needs setup."""
import io
import json
import os
import sys
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import api_requests, plugins, provider_failures as pf
from src.api_stream_search_state import _StreamSearch


class TestReasons(unittest.TestCase):
    def test_scraper_output(self):
        cases = {
            "[A] Request failed: The operation was aborted due to timeout": pf.TIMEOUT,
            "[A] Request failed for https://a.test/1: HTTP 403: Forbidden": pf.REFUSED,
            "[A] Error: fetch failed": pf.UNREACHABLE,
            "[A] No UI token (cookie) found in settings. Go to Scraper Settings to configure.": pf.NEEDS_SETUP,
            "[A] Search failed: HTTP 404: Not Found": None,
            "": None,
        }
        for text, reason in cases.items():
            self.assertEqual(pf.from_output(text), reason, text)

    def test_summary_groups_by_reason(self):
        self.assertEqual(
            pf.summary({"B": pf.TIMEOUT, "a": pf.TIMEOUT, "C": pf.REFUSED}),
            "Timed out: a, B\nSite refused: C")
        self.assertEqual(pf.summary(None), "")


class TestScraper(unittest.TestCase):
    def _run(self, stdout, stderr):
        proc = MagicMock(returncode=0)
        proc.communicate.return_value = (stdout, stderr)
        scraper = {"id": "r:t", "name": "T", "code": "x", "supported_types": ["movie"]}
        with patch.object(plugins, "find_js_runtime", return_value=["deno", "b.js"]), \
             patch("subprocess.Popen", return_value=proc):
            result = plugins.execute_scraper(scraper, 603, "movie", timeout=30)
        return result, json.loads(proc.communicate.call_args.args[0])

    def test_empty_result_keeps_reason_and_error_kind(self):
        result, payload = self._run("[]", "x: HTTP 403: Forbidden")
        self.assertEqual(result._scraper_error, plugins.SCRAPER_ERROR_EMPTY)
        self.assertEqual(result._failure, pf.REFUSED)
        self.assertEqual(payload["requestTimeoutMs"], 22500)

    def test_plain_empty_has_no_reason(self):
        self.assertIsNone(self._run("[]", "")[0]._failure)


class TestAddonRequest(unittest.TestCase):
    def _request(self, error):
        host = f"h{id(error)}.test"
        addon = {"name": "A", "manifest_url": f"https://{host}/manifest.json"}
        with patch("urllib.request.urlopen", side_effect=error), \
             patch.object(api_requests._api, "_record_addon_failure"):
            api_requests._request_addon_streams(addon, f"https://{host}/stream/movie/tt1.json", timeout=1, retries=0)
        return pf.noted(), addon, host

    def test_timeout_then_paused(self):
        reason, addon, host = self._request(TimeoutError("timed out"))
        self.assertEqual(reason, pf.TIMEOUT)
        api_requests._request_addon_streams(addon, f"https://{host}/stream/movie/tt2.json", timeout=1, retries=0)
        self.assertEqual(pf.noted(), pf.PAUSED)

    def test_refused(self):
        error = urllib.error.HTTPError("https://x.test", 403, "Forbidden", {}, io.BytesIO())
        self.assertEqual(self._request(error)[0], pf.REFUSED)


class TestSearchLog(unittest.TestCase):
    def test_reason_logged_and_dropped_once_streams_arrive(self):
        search = _StreamSearch()
        search.provider_failures, search.provider_answers = {}, {}
        search.refresh_started_at, search.tier_gate = 0, None
        lines = []
        search._slog = lines.append
        search._note_failure("A", pf.TIMEOUT)
        search._note_answer({"name": "A"}, 0)
        self.assertTrue(lines[-1].endswith("(timed out)"))
        self.assertTrue(search.provider_answers["A"][2])
        search._note_answer({"name": "A"}, 2)
        self.assertEqual(search.provider_failures, {})
        self.assertNotIn("(", lines[-1].replace("stream(s)", ""))


@unittest.skipUnless(plugins.find_js_runtime(), "no Deno")
class TestRunner(unittest.TestCase):
    def test_request_limit_follows_payload(self):
        code = ("const real=AbortSignal.timeout;let seen=0;AbortSignal.timeout=(ms)=>{seen=ms;return real.call(AbortSignal,ms)};"
                "module.exports.getStreams=async()=>{try{await fetch('http://127.0.0.1:9/')}catch(e){}"
                "return [{url:'https://a.test/v.mp4',title:String(seen)}]};")
        for limit, expected in ((22500, "22500"), (None, "15000")):
            rc, out, err = plugins._run_scraper_process(
                {"id": "t", "name": "T"},
                {"action": "getStreams", "code": code, "tmdbId": "1", "requestTimeoutMs": limit}, timeout=15)
            self.assertEqual(json.loads(out.strip().splitlines()[-1])[0]["title"], expected, err)


if __name__ == "__main__":
    unittest.main()
