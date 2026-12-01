"""A stopped torrent engine parks its libtorrent session for reuse instead
of destroying it: the destructor holds the GIL for seconds, freezing the UI."""

import unittest
from unittest.mock import MagicMock

from src import libtorrent_stream as ls


class TestSessionParking(unittest.TestCase):
    def setUp(self):
        ls._session_pool.clear()

    def tearDown(self):
        ls._session_pool.clear()

    def test_park_empties_pauses_and_pools(self):
        session, handle = MagicMock(), MagicMock()
        session.get_torrents.return_value = []
        self.assertTrue(ls._park_session(session, handle))
        session.remove_torrent.assert_called_with(handle)
        session.pause.assert_called_once()
        self.assertEqual(ls._session_pool, [session])

    def test_take_resumes_and_drains_old_alerts(self):
        session = MagicMock()
        ls._session_pool.append(session)
        self.assertIs(ls._take_parked_session(), session)
        session.resume.assert_called_once()
        session.pop_alerts.assert_called()
        self.assertIsNone(ls._take_parked_session())

    def test_pool_is_capped(self):
        for _ in range(ls._SESSION_POOL_MAX):
            self.assertTrue(ls._park_session(MagicMock()))
        self.assertFalse(ls._park_session(MagicMock()))

    def test_engine_stop_parks_its_session(self):
        engine = ls.TorrentStreamEngine.__new__(ls.TorrentStreamEngine)
        engine.stopped = MagicMock()
        engine._save_resume_data = MagicMock()
        engine.httpd = None
        engine.session = MagicMock()
        engine.session.get_torrents.return_value = []
        engine.handle = MagicMock()
        session = engine.session
        engine.stop()
        self.assertIsNone(engine.session)
        self.assertEqual(ls._session_pool, [session])


if __name__ == "__main__":
    unittest.main()
