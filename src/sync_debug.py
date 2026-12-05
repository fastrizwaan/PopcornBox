# sync_debug.py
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

"""[SYNC DEBUG] output for playback start: when video, audio and each
subtitle load, the video frame rate, each subtitle file's frame rate and
timeline, and periodic A/V and subtitle sync samples.

Off by default; set POPCORNBOX_SYNC_DEBUG=1 to turn it on. Times are seconds
since the playback request (the Watch click)."""

import os
import sys
import threading
import time

_lock = threading.Lock()
_t0 = time.perf_counter()
_sampler = {"gen": 0}
_milestones = set()

# Common release frame rates, to name a mismatch between a subtitle file and
# the video it is shown over.
_KNOWN_FPS = (23.976, 24.0, 25.0, 29.97, 30.0, 50.0, 59.94, 60.0)


def enabled():
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return False
    return os.environ.get("POPCORNBOX_SYNC_DEBUG", "0") == "1"


def mark_start(title=""):
    """New playback request: restart the clock and the one-shot milestones."""
    global _t0
    with _lock:
        _t0 = time.perf_counter()
        _milestones.clear()
        _sampler["gen"] += 1
    log(f"=== playback request: {title} ===")


def log(msg):
    if not enabled():
        return
    print(f"[SYNC DEBUG] +{time.perf_counter() - _t0:7.3f}s {msg}", flush=True)


def milestone(name, detail=""):
    """Log the first occurrence of name in this request only."""
    with _lock:
        if name in _milestones:
            return
        _milestones.add(name)
    log(f"FIRST {name}" + (f" :: {detail}" if detail else ""))


def _get(mpv, prop):
    """Live property value (mpv[...] in python-mpv reads options instead)."""
    try:
        return getattr(mpv, prop.replace("-", "_"))
    except Exception:
        return None


def _fmt(v, nd=3):
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return "-" if v is None else str(v)


def video_fps(mpv):
    """(container fps, decoder-estimated fps)."""
    return _get(mpv, "container-fps"), _get(mpv, "estimated-vf-fps")


def describe_video(mpv, reason):
    params = _get(mpv, "video-params") or {}
    c_fps, e_fps = video_fps(mpv)
    log(f"VIDEO ({reason}) codec={_get(mpv, 'video-codec')} size={params.get('w')}x{params.get('h')} "
        f"container-fps={_fmt(c_fps)} estimated-fps={_fmt(e_fps)} hwdec={_get(mpv, 'hwdec-current')} "
        f"duration={_fmt(_get(mpv, 'duration'), 1)} time-pos={_fmt(_get(mpv, 'time-pos'))}")


def analyze_subtitle_file(path):
    """Cue count and timeline of a local subtitle file, or None."""
    from .subtitle_fit import subtitle_timeline
    return subtitle_timeline(path)


def nearest_fps(fps):
    if not fps:
        return None
    return min(_KNOWN_FPS, key=lambda k: abs(k - fps))


def fps_drift_note(sub_fps, vid_fps):
    """How far a subtitle made for sub_fps drifts over vid_fps video, or ''."""
    try:
        sub_fps = float(sub_fps)
        vid_fps = float(vid_fps)
    except (TypeError, ValueError):
        return ""
    if sub_fps <= 0 or vid_fps <= 0:
        return ""
    ratio = vid_fps / sub_fps
    if abs(ratio - 1) < 0.002:
        return f"fps match ({sub_fps:.3f} ~ {vid_fps:.3f}) -> no drift"
    drift_per_hour = abs(ratio - 1) * 3600
    return (f"FPS MISMATCH subtitle={sub_fps:.3f} video={vid_fps:.3f} -> drifts "
            f"{drift_per_hour:.0f}s per hour (fix: sub-speed={ratio:.5f} or another release)")


def timeline_note(info, duration):
    """Compare a subtitle file's last cue with the video length."""
    if not info or not info.get("cues") or not duration:
        return ""
    last = info["last"]
    ratio = last / float(duration)
    note = f"cues={info['cues']} first={info['first']:.1f}s last={last:.1f}s video={float(duration):.1f}s"
    if ratio > 1.01:
        guess = ""
        for a in _KNOWN_FPS:
            for b in _KNOWN_FPS:
                if a != b and abs(a / b - ratio) < 0.004:
                    guess = f" (looks like a {b:g} fps subtitle on {a:g} fps video)"
                    break
            if guess:
                break
        note += f" -> SUBTITLE LONGER THAN VIDEO by {(ratio - 1) * 100:.1f}%{guess}: likely another release, will drift"
    return note


def describe_subtitle_tracks(mpv, meta=None, reason=""):
    tracks = [t for t in (_get(mpv, "track-list") or []) if t.get("type") == "sub"]
    duration = _get(mpv, "duration")
    _c_fps, e_fps = video_fps(mpv)
    vid_fps = e_fps or _c_fps
    log(f"SUBTITLE TRACKS ({reason}) count={len(tracks)} sid={_get(mpv, 'sid')} "
        f"sub-delay={_fmt(_get(mpv, 'sub-delay'))} sub-speed={_fmt(_get(mpv, 'sub-speed'))}")
    for t in tracks:
        path = t.get("external-filename")
        kind = "EXTERNAL" if t.get("external") else "INBUILT"
        log(f"  sub id={t.get('id')} {kind} selected={t.get('selected')} lang={t.get('lang')} "
            f"codec={t.get('codec')} title={t.get('title')!r}" + (f" file={path}" if path else ""))
        if path:
            info = analyze_subtitle_file(path)
            note = timeline_note(info, duration)
            if note:
                log(f"    timeline: {note}")
            m = (meta or {}).get(path) or {}
            if m.get("fps"):
                log(f"    release fps: {fps_drift_note(m['fps'], vid_fps) or m['fps']}"
                    + (f" release={m.get('release')!r}" if m.get("release") else ""))
            elif m:
                log(f"    release fps unknown (provider sent none)" + (f" release={m.get('release')!r}" if m.get("release") else ""))


def sample(mpv, tag="sample"):
    pos = _get(mpv, "time-pos")
    apts = _get(mpv, "audio-pts")
    avsync = _get(mpv, "avsync")
    text = _get(mpv, "sub-text")
    sub_start = _get(mpv, "sub-start")
    sub_end = _get(mpv, "sub-end")
    sync = ""
    if isinstance(avsync, (int, float)):
        sync = "A/V OK" if abs(avsync) <= 0.1 else f"A/V OUT OF SYNC by {avsync:+.3f}s"
    sub_state = "no subtitle on screen"
    delay = _get(mpv, "sub-delay") or 0.0
    if text:
        # sub-start/sub-end are in the subtitle file's timeline; on screen a
        # cue shows at its time + sub-delay (a sliced HLS start sets
        # sub-delay to -offset, so the file timeline differs from time-pos).
        sub_state = f"sub file {_fmt(sub_start, 2)}-{_fmt(sub_end, 2)}"
        if isinstance(sub_start, (int, float)) and isinstance(sub_end, (int, float)):
            vs, ve = sub_start + delay, sub_end + delay
            if delay:
                sub_state += f" = video {vs:.2f}-{ve:.2f}"
            if isinstance(pos, (int, float)) and not (vs - 0.1 <= pos <= ve + 0.1):
                sub_state += " (shown outside its cue time!)"
        sub_state += f" {str(text)[:40]!r}"
    log(f"{tag} pos={_fmt(pos)} audio-pts={_fmt(apts)} avsync={_fmt(avsync)} [{sync or 'no audio clock'}] "
        f"video-fps={_fmt(_get(mpv, 'estimated-vf-fps'), 3)} "
        f"drops={_get(mpv, 'frame-drop-count')}/{_get(mpv, 'decoder-frame-drop-count')} "
        f"cache={_fmt(_get(mpv, 'demuxer-cache-duration'), 1)}s buffering={_get(mpv, 'paused-for-cache')} "
        f"sid={_get(mpv, 'sid')} sub-delay={_fmt(_get(mpv, 'sub-delay'))} | {sub_state}")
    if isinstance(apts, (int, float)):
        milestone("audio playing", f"audio-pts={apts:.3f} pos={_fmt(pos)}")
    if text:
        milestone("subtitle on screen", f"pos={_fmt(pos)} cue={_fmt(sub_start, 2)}-{_fmt(sub_end, 2)}")


def run_async(fn, *args):
    """Run a describe_* call on a worker thread, never on the GTK thread.

    The GTK thread is mpv's render thread. While mpv reconfigures video
    (a new file, a hwdec change) its core waits for that thread to render,
    so a property read there (hwdec-current, video-params, ...) blocks
    forever and the whole app hangs."""
    if not enabled():
        return

    def run():
        try:
            fn(*args)
        except Exception:
            pass

    threading.Thread(target=run, daemon=True, name="SyncDebug").start()


def start_sampler(mpv, reason, seconds=30.0):
    """Sample every 0.5 s for the first 6 s, then every 2 s, for `seconds`.
    A new call replaces the running sampler. Samples run on a worker
    thread (see run_async for why not on the GTK thread)."""
    if not enabled():
        return
    with _lock:
        _sampler["gen"] += 1
        gen = _sampler["gen"]
    began = time.perf_counter()
    log(f"sampling sync for {seconds:.0f}s ({reason})")

    def run():
        delay = 0.5
        while True:
            time.sleep(delay)
            if gen != _sampler["gen"]:
                return
            elapsed = time.perf_counter() - began
            try:
                if _get(mpv, "idle-active"):
                    return
                sample(mpv)
            except Exception:
                return
            if elapsed >= seconds:
                log(f"sampling done ({reason})")
                return
            delay = 0.5 if elapsed < 6 else 2.0

    threading.Thread(target=run, daemon=True, name="SyncDebugSampler").start()
