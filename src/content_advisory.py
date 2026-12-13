# content_advisory.py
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

"""Content advisory shown when a title starts playing: Nudity, Violence,
Profanity, Alcohol & Drugs and Frightening Scenes with their severity, taken
from the IMDb Parents Guide votes (severity with the most votes, if it beats
the "none" votes)."""

import json
import logging
import threading
import urllib.parse
import urllib.request
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk

logger = logging.getLogger(__name__)

PARENTS_GUIDE_URL = "https://api.tiffara.com/titles/{}/parentsGuide"
TIMEOUT_S = 10

CATEGORIES = {
    "SEXUAL_CONTENT": _("Nudity"),
    "VIOLENCE": _("Violence"),
    "PROFANITY": _("Profanity"),
    "ALCOHOL_DRUGS": _("Alcohol & Drugs"),
    "FRIGHTENING_INTENSE_SCENES": _("Frightening Scenes"),
}
SEVERITIES = {
    "severe": _("Severe"),
    "moderate": _("Moderate"),
    "mild": _("Mild"),
}
SEVERITY_ORDER = ["severe", "moderate", "mild"]

_cache: dict = {}
_cache_lock = threading.Lock()


def most_voted_severity(breakdowns):
    """The severity most people voted for, or "" when "none" got more votes."""
    votes = {}
    for item in breakdowns or []:
        if not isinstance(item, dict):
            continue
        level = str(item.get("severityLevel") or "").lower()
        try:
            votes[level] = votes.get(level, 0) + int(item.get("voteCount") or 0)
        except (TypeError, ValueError):
            continue
    none_votes = votes.pop("none", 0)
    votes = {level: count for level, count in votes.items() if level in SEVERITIES}
    if not votes:
        return ""
    severity = max(votes, key=lambda level: (votes[level], -SEVERITY_ORDER.index(level)))
    return severity if votes[severity] > none_votes else ""


def parse_warnings(payload):
    """[(category, severity label)] from a parentsGuide response, most severe first."""
    categories = payload.get("parentsGuide") if isinstance(payload, dict) else None
    warnings = []
    for category in categories or []:
        if not isinstance(category, dict):
            continue
        name = CATEGORIES.get(category.get("category") or "")
        severity = most_voted_severity(category.get("severityBreakdowns"))
        if name and severity:
            warnings.append((severity, name))
    warnings.sort(key=lambda warning: SEVERITY_ORDER.index(warning[0]))
    return [(name, SEVERITIES[severity]) for severity, name in warnings]


def fetch_warnings(imdb_id):
    """Content warnings for an IMDb title id ("tt…"); [] when unknown. Blocking."""
    imdb_id = str(imdb_id or "").split(":")[0].strip()
    if not imdb_id.startswith("tt"):
        return []
    with _cache_lock:
        if imdb_id in _cache:
            return _cache[imdb_id]
    url = PARENTS_GUIDE_URL.format(urllib.parse.quote(imdb_id, safe=""))
    request = urllib.request.Request(url, headers={"User-Agent": "PopcornBox", "Accept": "application/json"})
    try:
        ssl_ctx = None
        try:
            from .api import _SSL_CONTEXT as ssl_ctx
        except Exception:
            pass
        with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=ssl_ctx) as response:
            warnings = parse_warnings(json.loads(response.read().decode("utf-8")))
    except Exception as error:
        # Not cached: a network hiccup should not hide the advisory for the session.
        logger.debug(f"[Advisory] no parents guide for {imdb_id}: {error}")
        return []
    with _cache_lock:
        _cache[imdb_id] = warnings
    return warnings


def row_markup(name, severity):
    name = GLib.markup_escape_text(name)
    severity = GLib.markup_escape_text(severity)
    return f'<span weight="600">{name}</span><span alpha="70%"> – </span>{severity}'


SHOW_MS = 5000
ROW_STEP_MS = 80
ROW_HIDE_STEP_MS = 60


class AdvisoryOverlay(Gtk.Box):
    """A white rule that grows beside the warnings, each fading in, then out."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.add_css_class("content-advisory")
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.START)
        self.set_margin_top(72)
        self.set_margin_start(32)
        self.set_can_target(False)
        self.set_opacity(0)
        self.set_visible(False)

        self.line = Gtk.Box(valign=Gtk.Align.START)
        self.line.add_css_class("content-advisory-line")
        self.line.set_size_request(-1, 0)
        self.append(self.line)

        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.append(self.rows)

        self._generation = 0
        self._animation = None
        self._timeout_id = 0

    def _clear_rows(self):
        child = self.rows.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.rows.remove(child)
            child = following

    def cancel(self):
        """Stop any running advisory and hide it at once."""
        self._generation += 1
        if self._timeout_id:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = 0
        animation, self._animation = self._animation, None
        if animation is not None:
            animation.pause()
        self._clear_rows()
        self.line.set_size_request(-1, 0)
        self.set_opacity(0)
        self.set_visible(False)

    def _run(self, steps, generation):
        if generation != self._generation:
            return
        if not steps:
            self._animation = None
            self.cancel()
            return
        step, rest = steps[0], steps[1:]

        def next_step(*_args):
            if generation == self._generation:
                self._timeout_id = 0
                self._run(rest, generation)
            return GLib.SOURCE_REMOVE

        if step[0] == "wait":
            self._timeout_id = GLib.timeout_add(step[1], next_step)
            return
        _kind, widget, target, start, end, duration = step
        animation = Adw.TimedAnimation.new(widget, start, end, duration, target)
        animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        animation.connect("done", next_step)
        self._animation = animation
        animation.play()

    def _fade(self, widget, start, end, duration):
        return ("anim", widget, Adw.PropertyAnimationTarget.new(widget, "opacity"), start, end, duration)

    def _grow(self, start, end, duration):
        target = Adw.CallbackAnimationTarget.new(lambda value: self.line.set_size_request(-1, round(value)))
        return ("anim", self.line, target, start, end, duration)

    def show_warnings(self, warnings):
        self.cancel()
        if not warnings:
            return
        labels = []
        for name, severity in warnings:
            label = Gtk.Label(use_markup=True, xalign=0.0, opacity=0)
            label.set_markup(row_markup(name, severity))
            self.rows.append(label)
            labels.append(label)
        self.set_visible(True)
        height = self.rows.measure(Gtk.Orientation.VERTICAL, -1)[1]

        steps = [self._fade(self, 0, 1, 300), self._grow(0, height, 400)]
        for label in labels:
            steps += [("wait", ROW_STEP_MS), self._fade(label, 0, 1, 200)]
        steps.append(("wait", SHOW_MS))
        for label in reversed(labels):
            steps += [("wait", ROW_HIDE_STEP_MS), self._fade(label, 1, 0, 150)]
        steps += [self._grow(height, 0, 300), self._fade(self, 1, 0, 200)]
        self._run(steps, self._generation)
