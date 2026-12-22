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

"""The words under the player's loading spinner: which link is being opened,
how far it has got, when the player moves on and why the last link failed."""

import urllib.parse
from gettext import gettext as _

from .stream_types import is_torrent_stream

# Shorter waits need no countdown.
COUNTDOWN_AFTER_SECONDS = 5


def provider_name(stream):
    if not isinstance(stream, dict):
        return ""
    names = stream.get("addon_names")
    return str((names[0] if isinstance(names, list) and names else stream.get("addon_name")) or "").strip()


def _host(stream):
    url = str(stream.get("url") or "")
    if not url.startswith(("http://", "https://")):
        return ""
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    if host in ("localhost", "127.0.0.1", "::1"):
        return ""
    # A storage host's long random name says nothing: "….r2.example.com".
    parts = host.split(".")
    return ".".join(parts[-3:]) if len(host) > 32 and len(parts) > 3 else host


def describe_stream(stream):
    """"CineSite · 1080p · 1.4 GB · cdn.example.com"."""
    if not isinstance(stream, dict):
        return ""
    if stream.get("is_local"):
        return _("Downloaded file")
    quality = str(stream.get("quality") or "").strip()
    if quality.isdigit():
        quality += "p"
    if quality.lower() in ("unknown", "none", "auto", "other"):
        quality = ""
    size = stream.get("size")
    size = size.strip() if isinstance(size, str) and any(c.isdigit() for c in size) else ""
    if size.isdigit():
        size = ""
    where = _("Torrent") if is_torrent_stream(stream) else _host(stream)
    return " · ".join(part for part in (provider_name(stream), quality, size, where) if part)


def failure_reason(error):
    """A stream error in plain words."""
    text = str(error or "").lower()

    def has(*words):
        return any(word in text for word in words)
    if has("timed out", "timeout"):
        return _("it took too long to answer")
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
    return _("{name} did not play: {reason}.").format(
        name=provider_name(stream) or _("The last stream"), reason=failure_reason(error))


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


def progress_line(waited, started=False, opened=False, speed=None, remaining=None, has_next=False):
    """How far the link has got: ``started`` once the player asks the server,
    ``opened`` once the server sends the video."""
    if opened:
        line = _("Connected. Loading the video")
        rate = speed_text(speed)
        if rate:
            line += f" · {rate}"
    elif started:
        line = _("Waiting for the server to answer")
    else:
        line = _("Preparing the link")
    line += " · " + _("{n} s").format(n=int(waited))
    if remaining is not None and waited >= COUNTDOWN_AFTER_SECONDS and remaining > 0:
        line += "\n" + (_("Trying the next stream in {n} s") if has_next
                        else _("Looking for other streams in {n} s")).format(n=int(remaining + 0.999))
    return line


def search_line(waited, found):
    """While the providers are still being asked for links."""
    line = _("Asking your providers for links")
    if found:
        line += " · " + _("{n} found so far").format(n=found)
    return line + " · " + _("{n} s").format(n=int(waited))
