# window_close.py
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Window close cleanup: stop background work, save progress, sync and shut mpv down."""

import mpv

from .preferences import settings
from .save_session import is_same_playlist
from .utils import logger
from . import seek_proxy

class CloseCleanupMixin:
    """Cleanup run when the window closes (do_close_request stays on the window class)."""

    def _free_render_context(self):
        """Free mpv's render context before the core quits. While it is
        alive mpv cannot shut its video output down, so quitting waited out
        its whole timeout."""
        ctx = getattr(self, "mpv_ctx", None)
        area = getattr(self, "gl_area", None)
        if ctx is None or area is None or not area.get_realized():
            return
        try:
            area.make_current()
            ctx.free()
        except Exception as e:
            logger.debug(f"Freeing the mpv render context failed: {e}")
        self.mpv_ctx = None

    def _run_close_cleanup(self):
        if getattr(self, "_close_cleanup_done", False):
            return
        self._close_cleanup_done = True
        self._destroyed = True
        try:
            from . import settings_sync
            settings_sync.disconnect_window(self)
        except Exception:
            pass

        # Signal all abort events to stop background threads immediately
        for ev_name in (
            "_search_abort_event",
            "_unique_abort_event",
            "_discover_abort_event",
            "_content_abort_event",
            "page_abort_event",
            "stream_abort_event",
            "_live_check_abort_event",
        ):
            ev = getattr(self, ev_name, None)
            if ev:
                ev.set()

        # Shut down active background thread pools cleanly
        for pool_name in ("_search_pool", "_unique_active_pool", "_discover_active_pool"):
            pool = getattr(self, pool_name, None)
            if pool:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                setattr(self, pool_name, None)

        try:
            from .movie_widget import cancel_pending_image_downloads
            cancel_pending_image_downloads()
        except Exception:
            pass

        # 1. Persist in-progress video position to database before closing
        try:
            if getattr(self, "_current_playing_item", None) and hasattr(self, "mpv"):
                curr_pos = float(self.mpv.time_pos or 0.0)
                curr_dur = float(self.mpv.duration or 0.0)
                if curr_pos <= 0:
                    curr_pos = float(self._current_playing_item.get("position") or 0.0)
                if curr_dur <= 0:
                    curr_dur = float(self._current_playing_item.get("duration") or 0.0)
                if curr_pos > 0:
                    prog = min(1.0, max(0.0, curr_pos / curr_dur)) if curr_dur > 0 else float(self._current_playing_item.get("progress") or 0.01)
                    self._current_playing_item["position"] = curr_pos
                    self._current_playing_item["duration"] = curr_dur
                    self._current_playing_item["progress"] = prog
                    import time
                    self._current_playing_item["last_watched"] = int(time.time())
                self._capture_current_track_preferences(self._current_playing_item)
                from . import database
                if curr_pos > 0 and prog < 0.92:
                    database.save_continue_watching(self._current_playing_item)
        except Exception as e:
            logger.debug(f"Error persisting playing item on close: {e}")

        # 2. Sync to Stremio on app closing (with short timeout so closing is fast)
        try:
            from . import stremio_sync
            if stremio_sync.is_sync_enabled() or stremio_sync.is_addon_sync_enabled():
                import threading
                sync_thread = threading.Thread(target=lambda: stremio_sync.sync_library(force=True), daemon=True)
                sync_thread.start()
                sync_thread.join(timeout=2.5)
        except Exception as e:
            logger.debug(f"Stremio sync on close error: {e}")

        try:
            seek_proxy.close_all()
        except Exception:
            pass

        try:
            if getattr(self, "preview_player", None):
                self.preview_player.terminate()
                self.preview_player = None
            self._free_render_context()
            if hasattr(self, "mpv") and self.mpv:
                same_playlist = is_same_playlist(self.mpv.playlist)
                save_pos = settings.get_boolean("save-video-position")
                if same_playlist or save_pos:
                    self.mpv.quit_watch_later()
                else:
                    self.mpv.quit()
                self.mpv.wait_for_shutdown(timeout=3)
        except (mpv.ShutdownError, Exception):
            pass

        if getattr(self, "inhibit_cookie", 0):
            try:
                self.app.uninhibit(self.inhibit_cookie)
            except Exception:
                pass
            self.inhibit_cookie = 0

        try:
            from . import player
            player.cleanup_torrents_and_cache_on_exit()
        except Exception:
            pass
