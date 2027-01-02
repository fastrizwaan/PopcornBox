# app_log.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The app's logger and its diagnostic logs, for modules that also run without GTK."""

import logging
import os
import sys
import threading
import time

logger = logging.getLogger("popcornbox")

_log_dir = None
_search_log_lock = threading.Lock()


def set_log_dir(path):
    """The folder stream-search.log is written to (none until this is called)."""
    global _log_dir
    _log_dir = str(path) if path else None


_APP_START_TIME = time.perf_counter()

def debug_log(step_name, detail=""):
    elapsed = time.perf_counter() - _APP_START_TIME
    thread_name = threading.current_thread().name
    msg = f"[DEBUG-STARTUP +{elapsed:6.3f}s | {thread_name}] {step_name}"
    if detail:
        msg += f" -> {detail}"
    print(msg, flush=True)


def stream_search_log(line):
    """Append a line to stream-search.log (beside playback-timing.log): when a
    details page searched, each provider tier's start, every provider's answer
    and the search's end, to see where a slow search spent its time."""
    if not _log_dir or "unittest" in sys.modules or "pytest" in sys.modules:
        return
    try:
        log_path = os.path.join(_log_dir, "stream-search.log")
        try:
            if os.path.getsize(log_path) > 512 * 1024:
                os.truncate(log_path, 0)
        except OSError:
            pass
        with _search_log_lock:
            with open(log_path, "a") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {line}\n")
    except Exception:
        pass
