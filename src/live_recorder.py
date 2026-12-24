# live_recorder.py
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


"""Recording live streams (channels, radio, live events) for a chosen time.

A live stream has no end to download to: ffmpeg copies it into a Matroska
file, which plays while it grows. Every interruption starts another piece
(``name.mkv.part``, ``.part.r1``, ...); the pieces are joined at the end.
http_downloader.py runs record() on the download's worker thread."""

import glob
import http.client
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

from gettext import gettext as _, ngettext

logger = logging.getLogger("PopcornBox.LiveRecorder")

DEFAULT_SECONDS = 3600
# The times offered in Downloads.
CHOICES = (15 * 60, 30 * 60, 3600, 90 * 60, 2 * 3600, 3 * 3600, 4 * 3600, 6 * 3600, 12 * 3600)

STALL_SECONDS = 40          # nothing written for this long: connect again
MAX_IDLE_TRIES = 6          # connections in a row that brought nothing...
MAX_FIRST_TRIES = 3         # ...and before anything was recorded
MIN_FREE_BYTES = 1024 ** 3  # stop before the disk is full
_SNIFF_BYTES = 512 * 1024


# A live stream never ends by itself: were the app killed, ffmpeg would
# record on for ever. PR_SET_PDEATHSIG ends it with the thread that waits on it.
_TIED_TO_APP = [sys.executable or "python3", "-I", "-S", "-c", (
    "import ctypes, os, sys\n"
    "ctypes.CDLL(None).prctl(1, 15)\n"
    "os.execvp(sys.argv[1], sys.argv[1:])")]


def duration_label(seconds):
    minutes = int(seconds) // 60
    if minutes < 60:
        return ngettext("{n} minute", "{n} minutes", minutes).format(n=minutes)
    if minutes % 60:
        return _("{n} hours").format(n=f"{minutes / 60:g}")
    hours = minutes // 60
    return ngettext("{n} hour", "{n} hours", hours).format(n=hours)


def clock(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def _open(url, headers, ssl_ctx):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15, context=ssl_ctx)


def sniff(url, headers, ssl_ctx=None, depth=0):
    """What ``url`` holds: "hls", "dash" or "raw" when it is live, "file" for
    anything with an end, which downloads the ordinary way."""
    with _open(url, headers, ssl_ctx) as resp:
        final_url = resp.geturl() or url
        kind = (resp.headers.get("Content-Type") or "").lower()
        head = resp.read(1024)
        text = head.lstrip(b"\xef\xbb\xbf \r\n\t")
        is_m3u = text.startswith(b"#EXTM3U")
        if is_m3u or b"<MPD" in head:
            text = (head + resp.read(_SNIFF_BYTES)).decode("utf-8", "replace")
        elif resp.headers.get("Content-Length") and not kind.startswith("application/vnd.apple"):
            return "file"
        else:
            return "raw"
    if not is_m3u:
        return "dash" if re.search(r"<MPD[^>]*\stype=[\"']dynamic", text) else "file"
    if "#EXT-X-STREAM-INF" in text and depth < 2:
        variant = re.search(r"#EXT-X-STREAM-INF[^\n]*\n(?:\s*#[^\n]*\n)*\s*([^#\s][^\r\n]*)", text)
        if variant:
            return sniff(urllib.parse.urljoin(final_url, variant[1].strip()), headers, ssl_ctx, depth + 1)
    return "file" if "#EXT-X-ENDLIST" in text else "hls"


def pieces(part_path):
    """The recorded pieces of ``part_path`` on disk, in order."""
    extra = glob.glob(glob.escape(part_path) + ".r*")
    extra = [p for p in extra if re.fullmatch(r"\.r\d+", p[len(part_path):])]
    extra.sort(key=lambda p: int(p.rsplit(".r", 1)[1]))
    return [p for p in [part_path] + extra if os.path.isfile(p) and os.path.getsize(p) > 0]


def _next_piece(part_path):
    if not pieces(part_path):
        return part_path
    n = 1
    while os.path.exists(f"{part_path}.r{n}"):
        n += 1
    return f"{part_path}.r{n}"


def _size(paths):
    return sum(os.path.getsize(p) for p in paths if os.path.exists(p))


def join(part_path):
    """Join the pieces into ``part_path``. False leaves them as they are."""
    parts = pieces(part_path)
    if len(parts) < 2:
        if parts and parts[0] != part_path:
            os.replace(parts[0], part_path)
        return True
    listing, merged = part_path + ".concat.txt", part_path + ".merged"
    try:
        with open(listing, "w", encoding="utf-8") as f:
            for p in parts:
                f.write("file '" + os.path.abspath(p).replace("'", "'\\''") + "'\n")
        done = subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", listing,
             "-map", "0", "-c", "copy", "-f", "matroska", merged],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=1800)
        # A piece it could not take in would be lost with the originals.
        if done.returncode != 0 or _size([merged]) < _size(parts) * 0.9:
            logger.warning(f"Could not join a recording: {done.stderr[-300:]!r}")
            return False
        os.replace(merged, part_path)
        for p in parts[1:]:
            os.remove(p)
        return True
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f"Could not join a recording: {e}")
        return False
    finally:
        for p in (listing, merged):
            if os.path.exists(p):
                os.remove(p)


def _keep_apart(part_path):
    """Pieces that would not join become files of their own."""
    base, ext = os.path.splitext(part_path.removesuffix(".part"))
    for n, piece in enumerate(pieces(part_path)[1:], 2):
        os.replace(piece, f"{base} - {n}{ext}")


def _commands(kind, url, headers, out_path, hls_flags, direct):
    """The ffmpeg command lines of one recording, each piped into the next.

    A broadcast carries what a player must know about AAC sound inside the
    sound itself. Matroska wants it in the file's head, where ffmpeg puts it
    only at the end of the recording: until then players guess, and HE-AAC
    does not play. A pass through MP4 has it known before the file is begun.
    ``direct`` leaves that out, for sound that is not AAC."""
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if kind == "hls":
        cmd += ["-allowed_extensions", "ALL", *hls_flags]
    cmd += ["-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto", "-rw_timeout", "20000000"]
    sent = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k.lower() != "range")
    if sent:
        cmd += ["-headers", sent]
    cmd += ["-i", url, "-sn", "-dn", "-c", "copy"]
    to_file = ["-progress", "pipe:1", "-nostats", "-flush_packets", "1", "-f", "matroska", out_path]
    if direct:
        return [cmd + to_file]
    return [
        cmd + ["-bsf:a", "aac_adtstoasc", "-f", "mp4", "-frag_duration", "1000000",
               "-movflags", "+frag_keyframe+delay_moov+default_base_moof", "pipe:1"],
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "mp4", "-analyzeduration", "500000",
         "-i", "pipe:0", "-c", "copy", *to_file],
    ]


def _start(commands):
    """Run ``commands``, each reading what the one before it writes."""
    procs = []
    for command in commands:
        source = procs[-1].stdout if procs else subprocess.PIPE
        procs.append(subprocess.Popen(_TIED_TO_APP + command, stdin=source,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        if len(procs) > 1:
            source.close()  # the next one has it: its end is noticed
    return procs


def _stop(procs, wait):
    """Let ffmpeg finish the file; the pieces stay playable even if killed."""
    try:
        procs[0].stdin.write(b"q")
        procs[0].stdin.close()
    except (OSError, ValueError):
        pass
    for proc in procs:
        for end in (proc.terminate, proc.kill, None):
            try:
                proc.wait(timeout=wait)
                break
            except subprocess.TimeoutExpired:
                if end:
                    end()


def _read_progress(stream, state):
    for line in iter(stream.readline, b""):
        key, _sep, value = line.decode("ascii", "replace").strip().partition("=")
        if key == "out_time_us" and value.lstrip("-").isdigit():
            state["seconds"] = max(state["seconds"], int(value) / 1e6)


def _read_errors(stream, state):
    for line in iter(stream.readline, b""):
        state["error"] = state["error"] or line.decode("utf-8", "replace").strip()[:200]


def _run_piece(kind, url, headers, part_path, task, hls_flags, direct):
    """Record one connection. Returns the seconds it brought."""
    out_path = _next_piece(part_path)
    before, base = _size(pieces(part_path)), task["recorded_seconds"]
    state = {"seconds": 0.0, "error": ""}
    procs = _start(_commands(kind, url, headers, out_path, hls_flags, direct))
    proc = procs[-1]
    readers = [threading.Thread(target=_read_progress, args=(proc.stdout, state), daemon=True)]
    readers += [threading.Thread(target=_read_errors, args=(p.stderr, state), daemon=True) for p in procs]
    for reader in readers:
        reader.start()
    abort = task["abort_event"]
    last_size, grew_at, sampled_at = 0, time.monotonic(), time.monotonic()
    try:
        while proc.poll() is None:
            size, now = _size([out_path]), time.monotonic()
            if now > sampled_at:
                task["speed"] = max(0.0, (size - last_size) / (now - sampled_at))
            if size > last_size:
                grew_at = now
            last_size, sampled_at = size, now
            task["downloaded"] = before + size
            task["recorded_seconds"] = base + state["seconds"]
            if (abort.is_set() or task.get("finish") or is_full(task)
                    or now - grew_at > STALL_SECONDS or _disk_low(part_path)):
                break
            abort.wait(0.5)
    finally:
        if any(p.poll() is None for p in procs):
            _stop(procs, 0.8 if task.get("exiting") else 5)
        for reader in readers:
            reader.join(timeout=1.0)
        proc.stdout.close()
        for p in procs:
            p.stderr.close()
        task["speed"] = 0.0
    if not _size([out_path]) or state["seconds"] <= 0:
        if os.path.exists(out_path):
            os.remove(out_path)
        task["recorded_seconds"] = base
        logger.warning(f"Nothing recorded from a {kind} stream: {state['error']}")
        return 0.0
    task["recorded_seconds"] = base + state["seconds"]
    task["downloaded"] = _size(pieces(part_path))
    return state["seconds"]


def is_full(task):
    return task["recorded_seconds"] >= task["record_seconds"]


def _disk_low(path):
    try:
        return shutil.disk_usage(os.path.dirname(path)).free < MIN_FREE_BYTES
    except OSError:
        return False


def record(task, url, headers, part_path, probe_duration, hls_flags=(), ssl_ctx=None):
    """Record ``url`` until the time chosen (task["record_seconds"], which may
    change meanwhile), Stop, or the end of the broadcast.

    Returns "done" (``part_path`` holds the recording), "stopped" (paused, the
    app closing) or "file" (not live: nothing was recorded). Raises when the
    stream brought nothing at all."""
    abort = task["abort_event"]
    task["recorded_seconds"] = float(sum(probe_duration(p) for p in pieces(part_path)))
    task["downloaded"] = _size(pieces(part_path))
    idle, error, direct = 0, None, False
    while not (task.get("finish") or is_full(task) or abort.is_set()):
        if _disk_low(part_path):
            error = RuntimeError(_("Not enough free disk space"))
            break
        got = 0.0
        try:
            kind = sniff(url, headers, ssl_ctx)
            if kind == "file":
                if not pieces(part_path):
                    return "file"
                break  # the broadcast ended and its playlist was closed
            got = _run_piece(kind, url, headers, part_path, task, hls_flags,
                             direct or kind == "dash")
            if not got:
                direct = not direct
        except (OSError, http.client.HTTPException, ValueError) as e:
            error = e
        if got >= 5:
            idle = 0
        else:
            idle += 1
            if idle >= (MAX_IDLE_TRIES if pieces(part_path) else MAX_FIRST_TRIES):
                break
        if not (task.get("finish") or is_full(task)):
            abort.wait(min(15, 2 * max(1, idle)))
    if abort.is_set():
        return "stopped"
    if not pieces(part_path):
        raise error or RuntimeError(_("The live stream did not start"))
    if not join(part_path):
        _keep_apart(part_path)
    return "done"
