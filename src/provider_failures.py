# provider_failures.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Why a stream provider answered with nothing: it ran out of time, its site
refused or could not be reached, it needs setting up. Shown in
stream-search.log and under "No Streams", where all of these used to look the
same as a provider that simply does not have the title."""

import re
import threading
from gettext import gettext as _

NEEDS_SETUP = "needs setup"
TIMEOUT = "timed out"
REFUSED = "site refused"
UNREACHABLE = "site not reachable"
PAUSED = "paused after earlier errors"
ERROR = "plugin error"

ORDER = (TIMEOUT, REFUSED, UNREACHABLE, PAUSED, NEEDS_SETUP, ERROR)

# What scrapers write to stderr, the most telling first. A 404 is left out:
# many sites answer it for a title they do not have.
_OUTPUT_PATTERNS = (
    (NEEDS_SETUP, re.compile(r"\bno\b[^\n]{0,30}\b(?:token|cookie|api key)\b[^\n]*\bsettings\b", re.I)),
    (TIMEOUT, re.compile(r"due to timeout|timed out|TimeoutError", re.I)),
    (REFUSED, re.compile(r"\b(?:HTTP|status)(?: error| code)?[: ]*(?:401|403|429|451)\b", re.I)),
    (UNREACHABLE, re.compile(r"fetch failed|error sending request|\b(?:HTTP|status)(?: error| code)?[: ]*5\d\d\b", re.I)),
)

_current = threading.local()


def from_output(stderr):
    """The reason a scraper that found nothing gave on stderr, or None."""
    for reason, pattern in _OUTPUT_PATTERNS:
        if pattern.search(stderr or ""):
            return reason
    return None


def from_http_status(code):
    return REFUSED if code in (401, 402, 403, 429, 451) else UNREACHABLE if code >= 500 else None


def from_exception(error):
    text = f"{type(error).__name__} {error}".lower()
    return TIMEOUT if "timed out" in text or "timeout" in text else UNREACHABLE


def note(reason):
    """Remember why this thread's addon request failed (None: it did not)."""
    _current.reason = reason


def noted():
    return getattr(_current, "reason", None)


def summary(failures):
    """Lines for the streams panel from ``{provider: reason}``."""
    labels = {
        TIMEOUT: _("Timed out"),
        REFUSED: _("Site refused"),
        UNREACHABLE: _("Site not reachable"),
        PAUSED: _("Paused after earlier errors"),
        NEEDS_SETUP: _("Needs setup"),
        ERROR: _("Plugin error"),
    }
    lines = []
    for reason in ORDER:
        names = sorted((n for n, r in (failures or {}).items() if r == reason), key=str.casefold)
        if names:
            lines.append(f"{labels[reason]}: {', '.join(names)}")
    return "\n".join(lines)
