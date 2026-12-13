import unittest
from unittest.mock import patch

from src import content_advisory


def breakdown(**votes):
    return [{"severityLevel": level, "voteCount": count} for level, count in votes.items()]


class ContentAdvisoryTest(unittest.TestCase):
    def test_most_voted_severity_must_beat_none(self):
        self.assertEqual(content_advisory.most_voted_severity(breakdown(none=538, mild=566, moderate=61)), "mild")
        self.assertEqual(content_advisory.most_voted_severity(breakdown(none=900, mild=10)), "")
        self.assertEqual(content_advisory.most_voted_severity([]), "")

    def test_parse_warnings_orders_most_severe_first(self):
        payload = {"parentsGuide": [
            {"category": "SEXUAL_CONTENT", "severityBreakdowns": breakdown(none=1, mild=5)},
            {"category": "VIOLENCE", "severityBreakdowns": breakdown(none=1, severe=9)},
            {"category": "PROFANITY", "severityBreakdowns": breakdown(none=9, moderate=1)},
            {"category": "UNKNOWN", "severityBreakdowns": breakdown(severe=9)},
        ]}
        self.assertEqual(content_advisory.parse_warnings(payload), [("Violence", "Severe"), ("Nudity", "Mild")])

    def test_fetch_warnings_ignores_non_imdb_ids(self):
        with patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(content_advisory.fetch_warnings("tmdb:603"), [])
            urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
