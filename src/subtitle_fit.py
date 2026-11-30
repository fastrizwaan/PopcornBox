# subtitle_fit.py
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

"""How well a subtitle file's timeline fits a video's length.

Subtitles are timed for one release. Another edit of the same episode (cut
intro, broadcast vs streaming version) shifts or drops dialogue, so the
subtitles drift. A file whose last line comes after the video ends, or long
before it, was made for a different version. Comparing timelines cannot
prove a fit, but it reliably rules out the wrong cut."""

import re

# SRT always writes hours; WebVTT may leave them out ("01:02.500 --> ...").
_SRT_CUE = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[,.](\d{1,3})")
_ASS_CUE = re.compile(
    r"^Dialogue:\s*[^,]*,(\d+):(\d{2}):(\d{2})\.(\d{2}),(\d+):(\d{2}):(\d{2})\.(\d{2})", re.M)


def subtitle_timeline(path):
    """{"cues", "first", "last"} of a local SRT/VTT/ASS file, {"cues": 0}
    when no cue was found, or None when it cannot be read."""
    if not path or str(path).startswith(("http://", "https://", "memory://")):
        return None
    try:
        with open(path, "rb") as f:
            text = f.read(4 * 1024 * 1024).decode("utf-8", "replace")
    except OSError:
        return None
    starts, ends = [], []
    for g in _SRT_CUE.findall(text):
        starts.append(int(g[0] or 0) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3].ljust(3, "0")) / 1000)
        ends.append(int(g[4] or 0) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7].ljust(3, "0")) / 1000)
    if not starts:
        for g in _ASS_CUE.findall(text):
            starts.append(int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 100)
            ends.append(int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 100)
    if not starts:
        return {"cues": 0}
    return {"cues": len(starts), "first": min(starts), "last": max(ends)}


def allowed_gap(duration):
    """Longest plausible stretch after the last line: end credits, up to
    12% of the video (3 minutes minimum)."""
    return max(180.0, 0.12 * float(duration))


def fit_score(timeline, duration):
    """Lower is better; None when unknown. A last line after the video ends
    is always worse than any line that ends inside it."""
    if not timeline or not timeline.get("cues") or not duration or duration <= 0:
        return None
    overrun = timeline["last"] - float(duration)
    if overrun > 1.0:
        return 100000.0 + overrun
    return max(0.0, -overrun)


def fits(timeline, duration):
    score = fit_score(timeline, duration)
    return score is not None and score <= allowed_gap(duration)


def pick_best_fit(candidates, duration):
    """candidates: [(key, path)] in preference order. Returns (key, fits,
    {key: timeline}); key is None when no candidate's timeline is known, so
    the caller keeps its own order. Ties keep the earlier (better ranked)
    candidate."""
    timelines = {key: subtitle_timeline(path) for key, path in candidates}
    best_key, best_score = None, None
    for key, _path in candidates:
        score = fit_score(timelines[key], duration)
        if score is None:
            continue
        if best_score is None or score < best_score - 1.0:
            best_key, best_score = key, score
    if best_key is None:
        return None, False, timelines
    return best_key, best_score <= allowed_gap(duration), timelines
