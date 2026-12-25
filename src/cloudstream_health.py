# cloudstream_health.py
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

"""Which CloudStream providers answer. Those that do not are left out of catalogs, search and stream lists.

A provider is offline only when two rows of its home page and a search all
fail, twice, while another provider answers: a lost connection says nothing
about the sites. Verdicts are kept in cloudstream/health.json and checked again
in the background; any page a provider does answer brings it back at once.
"""

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import database
from .cloudstream_repos import data_dir, get_installed, get_repositories

logger = logging.getLogger("PopcornBox.CloudStream")

ONLINE = "online"
OFFLINE = "offline"
SETUP = "setup"  # it wants an account or a server address first

# How long a verdict stands before the provider is asked again.
RECHECK_SECONDS = {ONLINE: 24 * 3600, OFFLINE: 6 * 3600, SETUP: 24 * 3600}
# A verdict nothing has confirmed for so long hides nothing any more.
STALE_SECONDS = 2 * 24 * 3600
CHECK_WORKERS = 4
# Seconds a call may take in the first try, and in the second for those that failed it.
CHECK_TIMEOUTS = (20.0, 45.0)
CHECK_QUERY = "love"

_SETUP_ERROR = re.compile(r"log(ged)? ?in\b|\bconfigur|\b(extension|addon|plugin) settings\b", re.I)

_LOCK = threading.RLock()
_CHECKING = threading.Lock()
_VERDICTS = None
_VERDICTS_PATH = None
_DOWN_FILES = (0.0, frozenset())
DOWN_FILES_SECONDS = 10
_LISTENERS = []


def add_listener(callback):
    """Called (on a worker thread) with True when the set of hidden providers changed, else False."""
    if callback not in _LISTENERS:
        _LISTENERS.append(callback)


def _notify(hidden_changed):
    for callback in list(_LISTENERS):
        try:
            callback(hidden_changed)
        except Exception as e:
            logger.debug(f"CloudStream health listener failed: {e}")


# --- verdicts -------------------------------------------------------------

def _verdicts() -> dict:
    global _VERDICTS, _VERDICTS_PATH
    path = data_dir() / "health.json"
    if _VERDICTS is None or _VERDICTS_PATH != path:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        _VERDICTS = {k: v for k, v in saved.items() if isinstance(v, dict)} if isinstance(saved, dict) else {}
        _VERDICTS_PATH = path
    return _VERDICTS


def _save():
    try:
        tmp = _VERDICTS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_VERDICTS), encoding="utf-8")
        os.replace(tmp, _VERDICTS_PATH)
    except OSError as e:
        logger.debug(f"Could not save the CloudStream provider health: {e}")


def _verdict(handle):
    """The stored verdict on this version of the provider, unless it is too old to count."""
    entry = _verdicts().get(handle.id)
    if not entry or str(entry.get("version")) != str(handle.version):
        return None  # an update may have repaired it
    return entry if 0 <= time.time() - float(entry.get("checked_at") or 0) < STALE_SECONDS else None


def _record(handle, status, error="") -> bool:
    """Store a verdict; True when the status is a new one."""
    with _LOCK:
        old = _verdict(handle)
        _verdicts()[handle.id] = {"status": status, "error": error, "version": str(handle.version),
                                  "checked_at": time.time()}
        return (old or {}).get("status") != status


def _marked_down(file) -> bool:
    """Whether the plugin's repository lists it as down."""
    global _DOWN_FILES
    read_at, files = _DOWN_FILES
    if time.time() - read_at > DOWN_FILES_SECONDS:  # asked for every provider in turn
        down = {(repo["url"], p.get("internal_name")) for repo in get_repositories()
                for p in repo.get("plugins") or [] if p.get("status") == 0}
        files = {str(v.get("file")) for v in get_installed().values()
                 if (v.get("repo_url"), v.get("internal_name")) in down} if down else set()
        _DOWN_FILES = (time.time(), files)
    return str(file) in files


def state(handle) -> dict:
    """{"status": ONLINE, OFFLINE, SETUP or "" (not known), "error", "by_author"}."""
    with _LOCK:
        entry = _verdict(handle)
    if entry:
        return {"status": entry.get("status") or "", "error": entry.get("error") or "", "by_author": False}
    if _marked_down(handle._filename):
        return {"status": OFFLINE, "error": "", "by_author": True}
    return {"status": "", "error": "", "by_author": False}


def is_hidden(handle) -> bool:
    return state(handle)["status"] in (OFFLINE, SETUP)


def note_answer(handle):
    """The provider just returned titles, whoever asked."""
    with _LOCK:
        entry = _verdict(handle)
        if entry and entry.get("status") == ONLINE and time.time() - entry["checked_at"] < 3600:
            return
        was_hidden = is_hidden(handle)
        _record(handle, ONLINE)
        _save()
    if was_hidden:
        logger.info(f"CloudStream {handle.name} answers again")
        _notify(True)


# --- checks ---------------------------------------------------------------

class _NoVerdict(Exception):
    """The bridge itself failed: nothing is known about the site."""


def _ask(handle, timeout):
    """(status, error) from two rows of the home page, then a search."""
    from . import cloudstream
    errors = []
    asks = [lambda i=i: [item for lst in cloudstream._main_page(handle, i, 1, timeout=timeout, fresh=True)
                         for item in lst.get("items") or []] for i in range(min(2, len(handle._sections)))]
    asks.append(lambda: cloudstream._cached_search(handle, CHECK_QUERY, 1))
    for ask in asks:
        try:
            if ask():
                return ONLINE, ""
        except cloudstream.BridgeStopped as e:
            raise _NoVerdict(str(e))
        except Exception as e:
            errors.append(str(e) or type(e).__name__)
    setup = next((e for e in errors if _SETUP_ERROR.search(e)), None)
    if setup:
        return SETUP, setup
    return OFFLINE, errors[0] if errors else ""


def _ask_all(handles, timeout) -> dict:
    """{provider id: (status, error)}, without those the bridge failed on."""
    def work(handle):
        try:
            return handle.id, _ask(handle, timeout)
        except _NoVerdict:
            return handle.id, None

    if not handles:
        return {}
    with ThreadPoolExecutor(max_workers=CHECK_WORKERS, thread_name_prefix="cs-health") as pool:
        return {pid: answer for pid, answer in pool.map(work, handles) if answer}


def is_due(handle) -> bool:
    with _LOCK:
        entry = _verdict(handle)
    if not entry:
        return True
    return time.time() - entry["checked_at"] > RECHECK_SECONDS.get(entry.get("status"), 0)


def check(handles, others=()) -> dict:
    """Ask ``handles`` and store the verdicts; background threads only. ``others``
    are providers one of which may be asked whether the connection works.
    Returns the answers, {} when nothing can be said."""
    handles = list(handles)
    answers = _ask_all(handles, CHECK_TIMEOUTS[0])
    failed = [h for h in handles if answers.get(h.id, ("",))[0] == OFFLINE]
    answers.update(_ask_all(failed, CHECK_TIMEOUTS[1]))
    if any(status == OFFLINE for status, _e in answers.values()) \
            and not any(status == ONLINE for status, _e in answers.values()):
        asked = {h.id for h in handles}
        known = [h for h in others if h.id not in asked and state(h)["status"] == ONLINE][:3]
        if not any(status == ONLINE for status, _e in _ask_all(known, CHECK_TIMEOUTS[0]).values()):
            logger.info("CloudStream: no provider answers, probably no connection; nothing recorded")
            return {}
    changed = hidden_changed = False
    with _LOCK:
        for handle in handles:
            if handle.id not in answers:
                continue
            was_hidden = is_hidden(handle)
            changed |= _record(handle, *answers[handle.id])
            hidden_changed |= is_hidden(handle) != was_hidden
        _save()
    if changed:
        _notify(hidden_changed)
    return answers


def check_due(force=False) -> int:
    """Check the switched-on providers whose verdict is missing or old (all of them
    with ``force``). Background threads only. Returns how many were asked."""
    from . import cloudstream, custom_plugins
    if database._is_testing() or not cloudstream.is_enabled():
        return 0
    with _CHECKING:  # one round at a time; the next one asks only who is due by then
        handles = [h for h in cloudstream.get_scrapers() if custom_plugins.is_scraper_enabled(h.id)]
        due = [h for h in handles if force or is_due(h)]
        if due:
            answers = check(due, handles)
            offline = sum(1 for status, _e in answers.values() if status != ONLINE)
            logger.info(f"CloudStream: checked {len(due)} providers, {offline} do not answer")
        return len(due)
