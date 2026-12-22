# loading_info.py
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

"""The words on the player's loading screen: one short line on what it is
doing, and one on the link, on what comes next or on why the last one failed."""

from gettext import gettext as _

from .stream_types import is_torrent_stream

# A wait shorter than this needs no count of seconds.
COUNT_AFTER_SECONDS = 4
# The next stream is announced this long before it is tried.
ANNOUNCE_NEXT_SECONDS = 10
# How long the last link's failure is told.
NOTE_SECONDS = 5
# At most this many of the user's audio languages are counted.
MAX_LANGUAGES = 3


def provider_name(stream):
    if not isinstance(stream, dict):
        return ""
    names = stream.get("addon_names")
    return str((names[0] if isinstance(names, list) and names else stream.get("addon_name")) or "").strip()


def audio_name(stream, title_language="", track_language=""):
    """The audio to expect: the chosen track's language once the file is
    open, else the first of the user's languages the link names, else the
    first it names; "Original (Tamil)" for a link naming none."""
    from . import media_languages as ml
    from .i18n import known_name
    name = ml.get_language_name(track_language) if track_language else ""
    if name and name.lower() not in ("und", "unknown", "mul", "zxx", "mis"):
        return known_name(name)
    named = ml.stream_audio_languages(stream)
    if not named:
        return ml.audio_filter_label(ml.ORIGINAL_AUDIO, title_language)
    mine = [n for rset in ml.preferred_audio_rank_sets() for n in named if n in rset]
    return ml.audio_filter_label((mine or named)[0])


def _quality(stream):
    quality = str(stream.get("quality") or "").strip()
    if quality.isdigit():
        quality += "p"
    return "" if quality.lower() in ("unknown", "none", "auto", "other") else quality


def playing_line(stream, title_language="", track_language=""):
    """"Playing Hindi · 1080p"."""
    what = " · ".join(p for p in (audio_name(stream, title_language, track_language), _quality(stream)) if p)
    return _("Playing {what}").format(what=what)


def links_summary(streams, title_language=""):
    """"Links found: 32 · English 12 · Hindi 9 · 1080p 14": all of them, those
    in each of the user's audio languages and those in the resolution they
    prefer. A link can count in several."""
    from . import app_prefs
    from . import media_languages as ml
    from .window_common import is_first_choice_quality
    streams = [s for s in streams or [] if isinstance(s, dict)]
    if not streams:
        return ""
    parts = [_("Links found: {n}").format(n=len(streams))]
    keys = [ml.stream_audio_filter_keys(s, title_language) for s in streams]
    for rset in ml.preferred_audio_rank_sets()[:MAX_LANGUAGES]:
        hits = [next((k for k in ks if k in rset), None) for ks in keys]
        hits = [k for k in hits if k]
        if hits:
            parts.append(f"{ml.audio_filter_label(hits[0])} {len(hits)}")
    first = app_prefs.quality_order()[0]
    wanted = sum(map(is_first_choice_quality, streams))
    if wanted and first != "More":
        parts.append(f"{first} {wanted}")
    return " · ".join(parts)


def describe_stream(stream, title_language=""):
    """"Hindi · 1080p · 1.4 GB"."""
    if not isinstance(stream, dict):
        return ""
    if stream.get("is_local"):
        return _("Downloaded file")
    size = stream.get("size")
    size = size.strip() if isinstance(size, str) and any(c.isdigit() for c in size) else ""
    if size.isdigit():
        size = ""
    name = provider_name(stream) if is_torrent_stream(stream) else ""
    return " · ".join(part for part in (name, audio_name(stream, title_language), _quality(stream), size) if part)


def failure_reason(error):
    """A stream error in plain words."""
    text = str(error or "").lower()

    def has(*words):
        return any(word in text for word in words)
    if has("timed out", "timeout"):
        return _("it took too long to answer")
    if has("ended early"):
        return _("it stopped right away")
    if has("too slow"):
        return _("it was too slow")
    if has("429", "too many requests"):
        return _("the server is too busy")
    if has("403", "401", "forbidden", "unauthorized"):
        return _("the server refused it")
    if has("404", "410", "not found"):
        return _("the file is gone")
    if has("500", "502", "503", "504", "server error", "bad gateway"):
        return _("the server has a problem")
    if has("unrecognized", "invalid data", "codec", "demuxer", "not a valid", "no audio or video"):
        return _("it is not a playable video")
    return _("it did not open")


def failure_note(stream, error):
    """What happened to the link tried before this one."""
    return _("{name} skipped: {reason}").format(
        name=provider_name(stream) or _("Last stream"), reason=failure_reason(error))


def speed_text(bytes_per_second):
    try:
        speed = float(bytes_per_second or 0)
    except (TypeError, ValueError):
        return ""
    if speed < 1024:
        return ""
    if speed >= 1024 * 1024:
        return _("{n} MB/s").format(n=f"{speed / 1048576:.1f}")
    return _("{n} KB/s").format(n=f"{speed / 1024:.0f}")


def seconds_text(waited):
    return _("{n} s").format(n=int(waited))


def status_line(name, waited, started=False, opened=False, playing=False, speed=None, position=None):
    """What the player is doing with a link: ``started`` once it asks the
    server, ``opened`` once the server sends the video, ``playing`` once only
    the picture is missing. ``position`` is (number, total) in the queue."""
    if playing:
        return _("Starting")
    if opened:
        rate = speed_text(speed)
        return _("Loading video") + (f" · {rate}" if rate else "")
    if started and waited >= COUNT_AFTER_SECONDS:
        text = _("Waiting for {name}").format(name=name) if name else _("Waiting for the server")
        return f"{text} · {seconds_text(waited)}"
    text = _("Connecting to {name}").format(name=name) if name else _("Connecting")
    if position and position[1] > 1:
        text += " · " + _("{n} of {total}").format(n=position[0], total=position[1])
    return text


def detail_line(about, waited, note=None, remaining=None, has_next=False):
    """The line below: why the last link failed, then ``about`` the link
    itself, then when the player moves on."""
    if note and waited < NOTE_SECONDS:
        return note
    if remaining is not None and 0 < remaining <= ANNOUNCE_NEXT_SECONDS and waited >= COUNT_AFTER_SECONDS:
        text = _("Next stream in {n} s") if has_next else _("Looking for another stream in {n} s")
        return text.format(n=int(remaining + 0.999))
    return about or note or ""


def search_line(waited, summary):
    """While the providers are still being asked for links."""
    if summary:
        return summary
    return seconds_text(waited) if waited >= COUNT_AFTER_SECONDS else ""
