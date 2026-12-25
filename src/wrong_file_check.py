# wrong_file_check.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Notice when a stream turns out to be a different movie.

Some sites list the right title and IMDb ID but link another film's files
(one site's "Rizwan" served "Three Thousand Years of Longing"). The stream
name then looks right, and only the file itself tells: once it is open, its
own title tag and its running time.

- A title tag naming a different movie (a release-style name with a year)
  is proof: playback moves on to the next stream.
- So is the file name its server gives (Content-Disposition), when that has
  a year or a season in it.
- A file at least OTHER_FILM_RATIO times as long as the movie, and an hour
  longer, is no cut of it (a season in one file): playback moves on too.
- A running time far from the movie's (at least RUNTIME_MIN_DIFF minutes and
  RUNTIME_MIN_RATIO of it) is a strong hint, not proof (extended cuts exist),
  so the user is offered another stream instead.
"""

import email.message
import re
import urllib.request

RUNTIME_MIN_DIFF = 15        # minutes
RUNTIME_MIN_RATIO = 0.15     # of the expected running time
OTHER_FILM_RATIO = 2

VERDICT_TITLE = "title"
VERDICT_RUNTIME = "runtime"
VERDICT_LENGTH = "length"    # as VERDICT_RUNTIME, but beyond doubt


def runtime_minutes(value):
    """Minutes from 130, "130 min", "2h 10m", "2h"; None if unknown."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    text = str(value).strip().lower()
    if not text:
        return None
    m = re.match(r"^(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?$", text)
    if m and (m.group(1) or m.group(2)):
        return float(int(m.group(1) or 0) * 60 + int(m.group(2) or 0)) or None
    m = re.search(r"(\d+(?:\.\d+)?)", text)
    return float(m.group(1)) if m and float(m.group(1)) > 0 else None


def format_minutes(minutes):
    minutes = int(round(minutes or 0))
    h, m = divmod(minutes, 60)
    return f"{h}h {m}m" if h else f"{m}m"


def _named_title(container_title):
    """The container title if it reads like a release name (a year in it);
    tags like "sitename.com" or "Untitled" say nothing about the film."""
    text = str(container_title or "").strip()
    if not text or not re.search(r"\b(?:19|20)\d{2}\b|\bS\d{1,2}(?:E\d{1,3})?\b", text):
        return ""
    return text


def served_file_name(url, headers=None, timeout=6.0):
    """The name a server gives the file behind a link whose URL has none, or ""."""
    if not str(url or "").startswith(("http://", "https://")):
        return ""
    from . import api
    from .stream_release_names import get_stream_url_filename
    if get_stream_url_filename(url):
        return ""  # compared when the stream was listed
    # A GET, as signed links refuse HEAD.
    request = urllib.request.Request(url, headers={**{k: v for k, v in (headers or {}).items() if v}, "Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=api._SSL_CONTEXT) as response:
            message = email.message.Message()
            message["Content-Disposition"] = response.headers.get("Content-Disposition") or ""
            return str(message.get_filename() or "")
    except Exception:
        return ""


def judge(target_title, expected_minutes, duration_seconds, container_title=None, target_year=None,
          file_name=None):
    """(verdict, detail) for an opened movie file; (None, "") when it looks
    right or there is not enough to tell."""
    for named in filter(None, (_named_title(container_title), _named_title(file_name))) if target_title else ():
        from .stream_release_names import check_movie_title_mismatch
        try:
            mismatch = check_movie_title_mismatch(target_title, named)
        except Exception:
            mismatch = False
        if mismatch:
            return VERDICT_TITLE, named
    expected = runtime_minutes(expected_minutes)
    if expected and duration_seconds and duration_seconds > 0:
        actual = duration_seconds / 60.0
        diff = abs(actual - expected)
        if actual >= OTHER_FILM_RATIO * expected and diff >= 60:
            return VERDICT_LENGTH, f"{format_minutes(actual)}|{format_minutes(expected)}"
        if diff >= RUNTIME_MIN_DIFF and diff >= RUNTIME_MIN_RATIO * expected:
            return VERDICT_RUNTIME, f"{format_minutes(actual)}|{format_minutes(expected)}"
    return None, ""
