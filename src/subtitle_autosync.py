# subtitle_autosync.py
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


"""Give a subtitle file the timing of the video it is shown with.

The lines of any subtitle made for this very video, in whatever language,
start when people start to speak. A file made for another release has the same
rhythm, but later, faster, or with other breaks between its parts. So each
line is given one of a few likely offsets, changing it as rarely as possible,
and the result counts only if it is far better than chance would give."""

import bisect
import math
import re
from collections import namedtuple

# Films are sped up or slowed down between these frame rates.
_RATES = (1.0, 25 / 23.976, 23.976 / 25, 25 / 24, 24 / 25, 24 / 23.976, 23.976 / 24)
# The furthest a file may be off, and how close two lines must start.
MAX_OFFSET = 180.0
CLOSE = 0.35
_BIN = 0.1
# What a change of offset costs, in lines that match.
_CHANGE = 7.0
_MIN_PART = 10
MIN_LINES = 20

# parts: [(from this line on, offset)]; share: of the lines, how many match;
# chance: how many would without being related.
Match = namedtuple("Match", "rate parts share chance score error")


def match(lines, reference):
    """How to move ``lines`` (their starts, in seconds, in order) onto
    ``reference``, or None when that is not certain."""
    lines, reference = list(lines), sorted(reference)
    if len(lines) < MIN_LINES or len(reference) < MIN_LINES:
        return None
    # The rate only shows over the whole file; the offsets come after.
    ranked = sorted(((_peaks([t * rate for t in lines], reference), rate) for rate in _RATES),
                    key=lambda found: -found[0][0][1] if found[0] else 0)
    ranked = ranked[:3] + [r for r in ranked[3:] if r[1] == 1.0]
    fits = [f for f in (_fit([t * rate for t in lines], reference, peaks, rate) for peaks, rate in ranked) if f]
    best = max(fits, key=lambda f: _worth(f, len(lines)), default=None)
    return best if best and _certain(best, len(lines)) else None


def _worth(found, count):
    """Lines that match, less what each change and another rate cost: a
    slightly wrong rate with many small changes also fits quite well."""
    return found.share * count - _CHANGE * (len(found.parts) - 1) - (0 if found.rate == 1.0 else _CHANGE)


def _certain(found, count):
    # Measured: whole files for another video reach 0.19 above chance at most,
    # those for another release of the same one 0.26 at least. In a short file
    # chance does better by changing the offset often, so changes count here.
    gain = found.share - found.chance
    return found.score >= 8.0 and gain >= 0.25 and gain - _CHANGE * (len(found.parts) - 1) / count >= 0.18


def _peaks(lines, reference):
    """[(offset, votes)]: the offsets that put most lines on a line of the
    reference, over the whole film and over each stretch of it."""
    size = int(2 * MAX_OFFSET / _BIN) + 1
    stretch = max(40, len(lines) // 8)
    found = {}
    total = [0] * size
    for begin in range(0, len(lines), stretch):
        votes = [0] * size
        for t in lines[begin:begin + stretch]:
            low = bisect.bisect_left(reference, t - MAX_OFFSET)
            high = bisect.bisect_right(reference, t + MAX_OFFSET)
            for r in reference[low:high]:
                votes[int((r - t + MAX_OFFSET) / _BIN)] += 1
        for i, v in enumerate(votes):
            total[i] += v
        for offset, count in _highest(votes, 3):
            found.setdefault(offset, count)
    best = _highest(total, 4)
    for offset, count in best:
        found[offset] = max(count, found.get(offset, 0))
    first = [offset for offset, _count in best]
    rest = sorted((o for o in found if o not in first), key=lambda o: -found[o])
    return [(o, found[o]) for o in (first + rest)]


def _highest(votes, many):
    """The ``many`` highest offsets, each counted over 0.5 s around it."""
    around = [0] * len(votes)
    running = sum(votes[:2])
    for i in range(len(votes)):
        running += (votes[i + 2] if i + 2 < len(votes) else 0) - (votes[i - 3] if i >= 3 else 0)
        around[i] = running
    taken = []
    for i in sorted(range(len(votes)), key=lambda i: -around[i])[:400]:
        if all(abs(i - j) > 6 for j in taken):
            taken.append(i)
            if len(taken) == many:
                break
    return [((i + 0.5) * _BIN - MAX_OFFSET, around[i]) for i in taken if around[i]]


def _distance(t, reference):
    """From ``t`` to the nearest line of the reference, with its sign."""
    i = bisect.bisect_left(reference, t)
    near = reference[max(0, i - 1):i + 1]
    return min((r - t for r in near), key=abs)


def _good(distance):
    return max(0.0, 1.0 - (distance / CLOSE) ** 2)


def _fit(lines, reference, peaks, rate):
    offsets = []
    for offset, _votes in peaks:
        offset = _centre(lines, reference, offset)
        if all(abs(offset - o) > 0.15 for o in offsets):
            offsets.append(offset)
    offsets = offsets[:24]
    if not offsets:
        return None
    parts = _assign(lines, reference, offsets)
    # The exact offset of each part, from its own lines.
    exact = []
    for n, (begin, offset) in enumerate(parts):
        end = parts[n + 1][0] if n + 1 < len(parts) else len(lines)
        exact.append((begin, _centre(lines[begin:end], reference, offset)))
    return _judge(lines, reference, exact, rate)


def _centre(lines, reference, offset):
    """``offset`` moved to the middle of the lines that match with it."""
    for reach in (0.6, CLOSE):
        near = sorted(d for d in (_distance(t + offset, reference) for t in lines) if abs(d) <= reach)
        if len(near) < 4:
            return offset
        offset += near[len(near) // 2]
    return offset


def _assign(lines, reference, offsets):
    """[(from this line on, offset)]: the best offset for each line when a
    change costs _CHANGE and must keep the lines in their order."""
    scores = [0.0] * len(offsets)
    came_from = []
    for t in lines:
        top = max(range(len(offsets)), key=scores.__getitem__)
        row, new = [], []
        for k, offset in enumerate(offsets):
            stay, change = scores[k], scores[top] - _CHANGE
            row.append(k if stay >= change else top)
            new.append(max(stay, change) + _good(_distance(t + offset, reference)))
        scores = new
        came_from.append(row)
    k = max(range(len(offsets)), key=scores.__getitem__)
    chosen = []
    for row in reversed(came_from):
        chosen.append(k)
        k = row[k]
    chosen.reverse()
    parts = []
    for i, k in enumerate(chosen):
        if not parts or offsets[k] != parts[-1][1]:
            parts.append((i, offsets[k]))
    # A few lines alone are no part: they go with the ones before them.
    kept = []
    for n, part in enumerate(parts):
        end = parts[n + 1][0] if n + 1 < len(parts) else len(lines)
        if end - part[0] >= _MIN_PART or len(parts) == 1:
            if not kept:
                part = (0, part[1])
            if not kept or part[1] != kept[-1][1]:
                kept.append(part)
    return kept or [(0, offsets[chosen[0]])]


def offset_of(parts, line):
    return parts[bisect.bisect_right([p[0] for p in parts], line) - 1][1]


def _judge(lines, reference, parts, rate):
    moved = [t + offset_of(parts, i) for i, t in enumerate(lines)]
    # Lines outside of what the reference covers say nothing.
    moved = [t for t in moved if reference[0] - 5 <= t <= reference[-1] + 5]
    if len(moved) < MIN_LINES:
        return None

    def share(shift):
        return sum(_good(_distance(t + shift, reference)) for t in moved) / len(moved)
    here = share(0.0)
    # The same lines in wrong places: what chance gives.
    others = [share(sign * shift) for shift in (3.1, 4.7, 6.3, 8.9, 11.7, 14.3, 17.9, 23.1) for sign in (1, -1)]
    chance = sum(others) / len(others)
    spread = max(math.sqrt(sum((o - chance) ** 2 for o in others) / len(others)),
                 math.sqrt(max(chance, 0.02) * 0.5 / len(moved)))
    near = sorted(abs(d) for d in (_distance(t, reference) for t in moved) if abs(d) <= CLOSE)
    return Match(rate, parts, here, chance, (here - chance) / spread, near[len(near) // 2] if near else 9.9)


# Files

_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
_CUE = re.compile(rf"^([ \t]*){_TIME}([ \t]*-->[ \t]*){_TIME}", re.M)
_ASS = re.compile(r"^(Dialogue:[^,\n]*,[ \t]*)(\d+):(\d{2}):(\d{2})\.(\d{2})([ \t]*,[ \t]*)(\d+):(\d{2}):(\d{2})\.(\d{2})", re.M)
# Sounds, songs and names in brackets are not in every subtitle.
_ASIDE = re.compile(r"<[^>]*>|\{[^}]*\}|\[[^\]]*\]|\([^)]*\)|^[^a-z\n]{2,}:", re.M)


def read_text(path):
    with open(path, "rb") as f:
        data = f.read(8 * 1024 * 1024)
    for start, name in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(start):
            return data.decode(name, "replace"), name
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        # Every byte stays what it was; only the times change.
        return data.decode("latin-1"), "latin-1"


def _seconds(h, m, s, part):
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(part.ljust(3, "0")) / 1000


def _pattern(text):
    return _CUE if _CUE.search(text) else _ASS


def cues(text):
    """[(start, end, whether somebody speaks)] in the order of the file."""
    pattern = _pattern(text)
    found = list(pattern.finditer(text))
    result = []
    for n, m in enumerate(found):
        g = m.groups()
        if pattern is _CUE:
            said = text[m.end():found[n + 1].start() if n + 1 < len(found) else len(text)]
            # Without the settings after the times, and the next line's number.
            said = said.partition("\n")[2]
            said = re.sub(r"\n\s*\d+\s*\Z", "", said) if n + 1 < len(found) else said
        else:
            said = text[m.end():].partition("\n")[0].split(",", 7)[-1]
        speaks = "♪" not in said and "♫" not in said and any(c.isalnum() for c in _ASIDE.sub("", said))
        result.append((_seconds(*g[1:5]), _seconds(*g[6:10]), speaks))
    return result


def spoken(timed):
    """The starts of the lines to compare, in order."""
    return sorted({start for start, _end, speaks in timed if speaks})


def retime(text, found, lines):
    """``text`` with its times moved as ``found`` says. ``lines`` are the
    starts it was found with."""
    borders = [lines[begin] for begin, _offset in found.parts]

    def moved(t):
        return found.parts[max(0, bisect.bisect_right(borders, t + 1e-6) - 1)][1]

    pattern = _pattern(text)
    starts = sorted(max(0.0, c[0] * found.rate + moved(c[0])) for c in cues(text))

    def change(m):
        g = m.groups()
        start, end = _seconds(*g[1:5]), _seconds(*g[6:10])
        offset = moved(start)
        new, until = start * found.rate + offset, end * found.rate + offset
        if until <= 0:
            # Cut from this video: never shown.
            new = until = 0.0
        new = max(0.0, new)
        # Where a break was cut out, a line must not stay over the next one.
        if moved(end + 5) < offset:
            after = bisect.bisect_right(starts, new + 1e-3)
            if after < len(starts):
                until = max(new + 0.3, min(until, starts[after])) if until > new else until
        write = _write_ass if pattern is _ASS else _write_cue
        sep = "," if pattern is _CUE and "," in m.group(0) else "."
        return f"{g[0]}{write(new, sep)}{g[5]}{write(until, sep)}"
    return pattern.sub(change, text)


def _write_cue(t, sep):
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"


def _write_ass(t, _sep):
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def largest_move(found, lines):
    """The furthest any line is moved, in seconds."""
    return max((abs(t * found.rate + offset_of(found.parts, i) - t) for i, t in enumerate(lines)), default=0.0)
