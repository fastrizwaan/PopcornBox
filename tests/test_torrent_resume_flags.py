"""Fast-resume data must actually be requested (src/libtorrent_stream.py).

A flag looked up on a name libtorrent 2.0 does not have (resume_data_flags_t)
used to abort every save, so completed torrents were re-checked on restart.
"""
import sys
import types
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src import libtorrent_stream as ls


def _engine(lt):
    e = ls.TorrentStreamEngine.__new__(ls.TorrentStreamEngine)
    e.lt = lt
    return e


class TestSaveFlags(unittest.TestCase):
    def test_libtorrent_2_flag_on_torrent_handle(self):
        lt = types.SimpleNamespace(torrent_handle=types.SimpleNamespace(save_info_dict=2))
        self.assertEqual(_engine(lt)._save_resume_flags(), 2)

    def test_older_bindings_flag(self):
        lt = types.SimpleNamespace(save_resume_flags_t=types.SimpleNamespace(save_info_dict=4))
        self.assertEqual(_engine(lt)._save_resume_flags(), 4)

    def test_no_flag_still_saves(self):
        self.assertEqual(_engine(types.SimpleNamespace())._save_resume_flags(), 0)

    def test_save_is_requested_with_the_flag(self):
        lt = types.SimpleNamespace(torrent_handle=types.SimpleNamespace(save_info_dict=2))
        e = _engine(lt)
        e.handle = MagicMock()
        e.session = MagicMock()
        e.session.wait_for_alert.return_value = None
        e.session.pop_alerts.return_value = []
        e._save_resume_data_locked(timeout=0)
        e.handle.save_resume_data.assert_called_once_with(2)

    def test_real_libtorrent_has_the_flag(self):
        try:
            import libtorrent as lt
        except ImportError:
            self.skipTest("libtorrent not available")
        self.assertIsNotNone(_engine(lt)._save_resume_flags())
        self.assertNotEqual(_engine(lt)._save_resume_flags(), 0)


if __name__ == "__main__":
    unittest.main()
