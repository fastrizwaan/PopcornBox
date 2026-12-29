# subtitle_listen.py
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


"""Give a subtitle file the timing of a video by listening to it.

For videos without subtitles of their own. Lines are shown while somebody
speaks and start when somebody starts, so each line is laid over what
speech.py heard at every offset; the offset where the most lines agree is the
right one, if it stands out from all others."""

import numpy as np

from .speech import STEP
from .subtitle_autosync import _RATES, Match

# The furthest a file may be off, and how far its parts may lie apart.
MAX_OFFSET = 60.0
_APART = 15.0
# Speech is noticed, and lines are shown, this much off from each other.
_LATE = 0.25
_CHANGE = 25.0
_SMALL_CHANGE = 9.0
_MIN_PART, _SURE_PART = 10, 30
_BREAK = 4.0
_NO_RIVAL = 8.0
MIN_LINES = 40


def _table(speech, lines, reach):
    """(agreement of each line at each offset, whether it was heard there).
    ``speech`` is nan where nothing was heard."""
    known = ~np.isnan(speech)
    level = np.where(known, (speech - np.nanmean(speech)) / max(float(np.nanstd(speech)), 1e-6), 0)
    half = round(reach / STEP)
    pad = half + 200
    level, known = np.pad(level, pad), np.pad(known, pad)
    total = np.concatenate([[0.0], np.cumsum(level, dtype=np.float64)])
    heard = np.concatenate([[0], np.cumsum(known)])
    after, before, near = round(0.5 / STEP), round(0.6 / STEP), round(0.1 / STEP)
    x = np.arange(before, len(level) - after)
    rise = np.zeros(len(level), np.float32)
    rise[x] = (total[x + after] - total[x]) / after - (total[x - near] - total[x - before]) / (before - near)
    whole = np.zeros(len(level), bool)
    whole[x] = heard[x + after] - heard[x - before] == after + before
    many = 2 * half + 1
    agree, valid = np.zeros((len(lines), many), np.float32), np.zeros((len(lines), many), bool)
    for row, (start, end) in enumerate(lines):
        at = round(start / STEP) + pad - half
        wide = max(8, round(min(end - start, 4.0) / STEP))
        if at < 0 or at + many + wide >= len(total):
            continue
        ok = whole[at:at + many] & (heard[at + wide:at + wide + many] - heard[at:at + many] == wide)
        agree[row] = ((total[at + wide:at + wide + many] - total[at:at + many]) / wide + 0.5 * rise[at:at + many]) * ok
        valid[row] = ok
    return agree, valid


def _path(agree, cost):
    """(worth, offset index of each line) of the best way through ``agree``
    when each change of offset costs ``cost``."""
    worth = np.zeros(agree.shape[1])
    stays, tops = [], []
    for row in agree:
        top = int(worth.argmax())
        stay = worth >= worth[top] - cost
        stays.append(stay)
        tops.append(top)
        worth = np.where(stay, worth, worth[top] - cost) + row
    at = int(worth.argmax())
    best, path = float(worth[at]), []
    for stay, top in zip(reversed(stays), reversed(tops)):
        path.append(at)
        at = at if stay[at] else top
    return best, path[::-1]


def _mean(agree, valid):
    """What a line heard agrees on average, on the best way."""
    worth, path = _path(agree, _CHANGE)
    return worth / max(int(valid[np.arange(len(path)), path].sum()), 1)


def match(lines, speech, whole):
    """How to move ``lines`` ([(start, end)], in order) onto ``speech``, as
    subtitle_autosync.match() tells it, or None when that is not certain.
    ``whole``: all of the video was heard, not samples of it."""
    if len(lines) < MIN_LINES or np.isnan(speech).all():
        return None
    half = round(MAX_OFFSET / STEP)
    found = None
    for rate in _RATES:
        agree, valid = _table(speech, [(s * rate, e * rate) for s, e in lines], MAX_OFFSET)
        total = agree.sum(axis=0)
        at = int(total.argmax())
        worth = _path(agree, _CHANGE)[0] - (0 if rate == 1.0 else 3.0)
        if total[at] > 0 and (found is None or worth > found[0]):
            # Other parts of the film may lie a few seconds off: no rivals.
            close = round(_NO_RIVAL / STEP)
            others = np.concatenate([total[:max(0, at - close)], total[at + close:]])
            found = worth, rate, at, float(others.max(initial=0) / total[at]), agree, valid
    if found is None:
        return None
    _worth, rate, at, rival, agree, valid = found
    mean = _mean(agree, valid)
    # The same sound backwards: what chance gives this very file.
    backwards = _table(speech[::-1], [(s * rate, e * rate) for s, e in lines], MAX_OFFSET)
    chance = max(_mean(*backwards), 0.0)
    apart = 0.0 if whole else _disagreement(speech, [(s * rate, e * rate) for s, e in lines])
    if not _certain(mean, chance, rival, int(valid[:, at].sum()), apart, whole):
        return None
    reach = round(_APART / STEP)
    low = max(0, at - reach)
    near = agree[:, low:at + reach + 1]
    _best, path = _path(near, _SMALL_CHANGE)
    offsets = [(low + i - half) * STEP - _LATE for i in path]
    return Match(rate, _parts(lines, offsets, valid[np.arange(len(path)), np.array(path) + low]),
                 mean, chance, 1 / max(rival, 0.01), 0.0)


def _disagreement(speech, lines):
    """How many seconds apart two halves of the samples, each on its own, put
    the lines: chance rarely picks one place twice."""
    known = np.concatenate([[False], ~np.isnan(speech), [False]])
    edges = np.flatnonzero(known[1:] != known[:-1])
    places = []
    for half in (0, 1):
        some = np.full_like(speech, np.nan)
        for begin, end in list(zip(edges[::2], edges[1::2]))[half::2]:
            some[begin:end] = speech[begin:end]
        if np.isnan(some).all():
            return float("inf")
        places.append(int(_table(some, lines, MAX_OFFSET)[0].sum(axis=0).argmax()))
    return abs(places[0] - places[1]) * STEP


def _certain(mean, chance, rival, heard, apart, whole):
    # Measured with all sound: files for another video reach 1.6 times chance,
    # the right ones 3.2. Ten samples say less: chance alone gets past any one
    # of these limits, so all of them count.
    if whole:
        return mean >= 2.3 * chance and mean >= 0.35 and rival <= 0.7
    if apart > 2.5:
        return False
    # Films talk less than series: fewer lines have to agree better.
    return (heard >= 50 and mean >= 0.55 and rival <= 0.6) or (heard >= 30 and mean >= 0.6 and rival <= 0.5)


def _parts(lines, offsets, heard):
    """[(from this line on, offset)], changing in the longest pause between
    the lines that were heard, where the break most likely was."""
    known = [i for i in range(len(lines)) if heard[i]]
    runs = []
    for i in known:
        if runs and abs(offsets[i] - runs[-1][2]) < 0.15:
            runs[-1][1] = i
            runs[-1][3] += 1
        else:
            runs.append([i, i, offsets[i], 1])
    kept = []
    sure = [run[2] for run in runs if run[3] >= _SURE_PART]
    for run in runs:
        if run[3] < _MIN_PART and len(runs) > 1:
            continue
        # A few lines can agree by chance far away; a break is some seconds.
        if run[3] < _SURE_PART and sure and min(abs(run[2] - o) for o in sure) > _BREAK:
            continue
        if kept and abs(run[2] - kept[-1][2]) < 0.15:
            kept[-1][1] = run[1]
        else:
            kept.append(run)
    if not kept:
        kept = [max(runs, key=lambda run: run[3])]
    parts = [(0, kept[0][2])]
    for last, run in zip(kept, kept[1:]):
        begin = max(range(last[1] + 1, run[0] + 1), key=lambda i: lines[i][0] - lines[i - 1][1])
        parts.append((begin, run[2]))
    return parts
