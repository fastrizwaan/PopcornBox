# stall_watch.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in main-loop stall logger (set POPCORNBOX_STALL_LOG=1).

A 10 ms GLib heartbeat on the main loop and a sampler thread: whenever the
heartbeat is late by more than the threshold, the main thread's Python stack
is recorded, and when the loop recovers one report per stall is printed with
its length and the stacks seen. A stall whose stack ends inside the GTK main
loop (no app frames) was spent in GTK/GSK itself, e.g. layout or rendering.
"""

import collections
import os
import sys
import threading
import time
import traceback

from gi.repository import GLib

_started = False


def enabled():
    return os.environ.get("POPCORNBOX_STALL_LOG", "").strip() not in ("", "0", "false", "no")


def start(threshold_ms=None):
    global _started
    if _started or not enabled():
        return
    _started = True
    try:
        threshold = float(threshold_ms or os.environ.get("POPCORNBOX_STALL_MS") or 250) / 1000.0
    except ValueError:
        threshold = 0.25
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
                frame = sys._current_frames().get(main_id)
                stack = "".join(traceback.format_stack(frame, limit=16)) if frame else "<no frame>\n"
                if current is None:
                    current = [gap, collections.Counter()]
                    next_live_report = 3.0
                current[0] = gap
                current[1][stack] += 1
                if gap >= next_live_report:
                    # A freeze that never ends would otherwise never be
                    # reported: show where the main thread is while it lasts.
                    next_live_report = gap + 10.0
                    print(f"[STALL] main loop still blocked after {gap:.1f} s, now in:\n{stack}",
                          file=sys.stderr, flush=True)
            elif current is not None:
                gap_ms, stacks = current[0] * 1000, current[1]
                current = None
                lines = [f"[STALL] main loop blocked {gap_ms:.0f} ms"]
                for stack, n in stacks.most_common(3):
                    lines.append(f"[STALL] --- {n} sample(s) ---\n{stack}")
                print("\n".join(lines), file=sys.stderr, flush=True)

    GLib.timeout_add(10, heartbeat)
    threading.Thread(target=sampler, name="stall-watch", daemon=True).start()
    print(f"[STALL] watching the main loop (threshold {threshold * 1000:.0f} ms)", file=sys.stderr, flush=True)
