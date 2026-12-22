"""The CloudStream bridge loads its plugins at every start: only a provider set
that differs from the saved one is announced, as the news drops every stream
list and cancels a running search."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import cloudstream

ONE = {"name": "SiteOne", "file": "one.cs3", "sections": [{"name": "Latest"}]}
TWO = {"name": "SiteTwo", "file": "two.cs3", "sections": []}


class ProviderNoticeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.told = MagicMock()
        for patcher in (
            patch.object(cloudstream, "_providers_cache_file", lambda: Path(folder.name) / "providers.json"),
            patch.object(cloudstream, "get_installed", lambda: {}),
            patch.object(cloudstream, "_LISTENERS", [self.told]),
            patch.object(cloudstream, "_PROVIDERS", None),
            patch.object(cloudstream, "_LOAD_ERRORS", []),
            patch.object(cloudstream, "_HANDLES", {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _restart(self):
        cloudstream._PROVIDERS = None
        self.told.reset_mock()

    def test_the_same_providers_after_a_restart_are_no_news(self):
        cloudstream._store_providers([ONE, TWO], [])
        self.told.assert_called_once()
        self._restart()
        cloudstream._store_providers([dict(TWO), dict(ONE)], [])
        self.told.assert_not_called()

    def test_changes_are_announced(self):
        cloudstream._store_providers([ONE], [])
        for providers, errors in (([ONE, TWO], []), ([ONE], []), ([dict(ONE, sections=[])], []),
                                  ([dict(ONE, sections=[])], ["two.cs3: broken"]), ([], [])):
            with self.subTest(providers=providers, errors=errors):
                self._restart()
                cloudstream._store_providers(providers, errors)
                self.told.assert_called_once()


if __name__ == "__main__":
    unittest.main()
