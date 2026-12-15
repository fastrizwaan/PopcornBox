# stall_watch.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in main-loop stall logger (set POPCORNBOX_STALL_LOG=1).

A 10 ms GLib heartbeat on the main loop and a sampler thread: whenever the
heartbeat is late by more than the threshold, the main thread's Python stack
is recorded, and when the loop recovers one report per stall is printed with
its length and the stacks seen. Reports go to stderr and to stalls.log in
the app's cache folder (replaced at each start). A stall whose stack ends inside the GTK main
loop (no app frames) was spent in GTK/GSK itself, e.g. layout or rendering,
or waiting for the interpreter lock. So each report also lists what the other
threads were running during the stall, leaving out threads parked in a wait
(sleep, lock, queue, select, socket read): a busy worker there is what keeps
the main thread from running Python.
"""

import collections
import os
import sys
import threading
import time
import traceback

from gi.repository import GLib

_started = False
_log_file = None


def log_path():
    return os.path.join(GLib.get_user_cache_dir(), "stalls.log")


def _report(text):
    print(text, file=sys.stderr, flush=True)
    if _log_file is not None:
        try:
            _log_file.write(f"{time.strftime('%H:%M:%S')} {text}\n")
            _log_file.flush()
        except (OSError, ValueError):
            pass


def enabled():
    return os.environ.get("POPCORNBOX_STALL_LOG", "").strip() not in ("", "0", "false", "no")


# Innermost functions of a thread that is waiting, not running Python.
_IDLE_FUNCS = frozenset((
    "wait", "sleep", "acquire", "get", "select", "poll", "_worker", "recv", "recv_into",
    "read", "readinto", "readline", "accept", "_wait_for_tstate_lock", "join", "communicate",
    "_communicate", "_try_wait", "_read_status", "do_handshake", "connect", "create_connection",
    "getaddrinfo", "run_forever", "_run_once", "result", "sampler", "serve_forever",
))


def _busy_threads(frames, main_id, names):
    """'thread: file:line func' of the threads running Python right now."""
    busy = []
    for ident, frame in frames.items():
        if ident == main_id or frame is None:
            continue
        name = names.get(ident, str(ident))
        if name == "stall-watch" or frame.f_code.co_name in _IDLE_FUNCS:
            continue
        # The innermost frame of the app's own code says what the work is.
        where = frame
        f = frame
        while f is not None:
            if "popcornbox" in f.f_code.co_filename:
                where = f
                break
            f = f.f_back
        busy.append(f"{name}: {os.path.basename(where.f_code.co_filename)}:{where.f_lineno} "
                    f"{where.f_code.co_name} (in {frame.f_code.co_name})")
    return busy


def start(threshold_ms=None):
    global _started, _log_file
    if _started or not enabled():
        return
    _started = True
    try:
        threshold = float(threshold_ms or os.environ.get("POPCORNBOX_STALL_MS") or 250) / 1000.0
    except ValueError:
        threshold = 0.25
    try:
        _log_file = open(log_path(), "w", encoding="utf-8")
    except OSError:
        _log_file = None
    main_id = threading.get_ident()
    last_tick = [time.monotonic()]

    def heartbeat():
        last_tick[0] = time.monotonic()
        return True

    def sampler():
        current = None
        next_live_report = 0.0
        while True:
            time.sleep(0.03)
            gap = time.monotonic() - last_tick[0]
            if gap > threshold:
                frames = sys._current_frames()
                frame = frames.get(main_id)
                stack = "".join(traceback.format_stack(frame, limit=16)) if frame else "<no frame>\n"
                if current is None:
                    current = [gap, collections.Counter(), collections.Counter(), 0]
                    next_live_report = 3.0
                current[0] = gap
                current[1][stack] += 1
                current[3] += 1
                names = {t.ident: t.name for t in threading.enumerate()}
                for busy in _busy_threads(frames, main_id, names):
                    current[2][busy] += 1
                if gap >= next_live_report:
                    # A freeze that never ends would otherwise never be
                    # reported: show where the main thread is while it lasts.
                    next_live_report = gap + 10.0
                    _report(f"[STALL] main loop still blocked after {gap:.1f} s, now in:\n{stack}")
            elif current is not None:
                gap_ms, stacks, busy, samples = current[0] * 1000, current[1], current[2], current[3]
                current = None
                lines = [f"[STALL] main loop blocked {gap_ms:.0f} ms ({samples} samples)"]
                for stack, n in stacks.most_common(3):
                    lines.append(f"[STALL] --- {n} sample(s) ---\n{stack}")
                if busy:
                    lines.append("[STALL] busy threads meanwhile:")
                    for where, n in busy.most_common(6):
                        lines.append(f"[STALL]   {n}x {where}")
                _report("\n".join(lines))

    GLib.timeout_add(10, heartbeat)
    threading.Thread(target=sampler, name="stall-watch", daemon=True).start()
    _report(f"[STALL] watching the main loop (threshold {threshold * 1000:.0f} ms)")
