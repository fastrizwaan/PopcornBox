# season_queue_row.py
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

"""Season downloads in the window: the "Download Season?" question and the
queue's rows on the Downloads page."""

from gettext import gettext as _, ngettext

import gi
gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, GLib, Gtk, Pango

from . import app_prefs, season_downloads


def season_name(season):
    return _("Specials") if season == 0 else _("Season {n}").format(n=season)


def describe_plan(plan):
    """The question's text for a season_downloads.plan_season() result."""
    wanted, have, unaired = (len(plan[k]) for k in ("wanted", "have", "unaired"))
    if not wanted:
        lines = [_("There is nothing to download.")]
    else:
        lines = [ngettext("{n} episode will be downloaded.", "{n} episodes will be downloaded.",
                          wanted).format(n=wanted)]
    if have:
        lines.append(ngettext("{n} is already downloaded or in the queue.",
                              "{n} are already downloaded or in the queue.", have).format(n=have))
    if unaired:
        lines.append(ngettext("{n} has not aired yet.", "{n} have not aired yet.", unaired).format(n=unaired))
    text = " ".join(lines)
    if wanted:
        text += "\n\n" + _("Streams are picked in the order of your Preferences.")
        days = int(app_prefs.get("torrent_keep_days"))
        limited = app_prefs.get("torrent_storage_limit") != app_prefs.STORAGE_LIMIT_OFF
        if days > 0 and limited:
            text += " " + ngettext(
                "Downloads are deleted after {n} day, or sooner when they pass the storage limit (Preferences › Downloads).",
                "Downloads are deleted after {n} days, or sooner when they pass the storage limit (Preferences › Downloads).",
                days).format(n=days)
        elif days > 0:
            text += " " + ngettext(
                "Downloads are deleted after {n} day (Preferences › Downloads).",
                "Downloads are deleted after {n} days (Preferences › Downloads).", days).format(n=days)
        elif limited:
            text += " " + _("The oldest downloads are deleted when they pass the storage limit "
                            "(Preferences › Downloads).")
    return text


def ask_download_season(parent, title, season, plan, on_confirm):
    dialog = Adw.AlertDialog(
        heading=_("Download {season}?").format(season=season_name(season)),
        body=f"{title}\n\n{describe_plan(plan)}",
    )
    if plan["wanted"]:
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("download", _("Download"))
        dialog.set_response_appearance("download", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("download")
        dialog.connect("response", lambda _d, response: response == "download" and on_confirm())
    else:
        dialog.set_heading(season_name(season))
        dialog.add_response("cancel", _("Close"))
    dialog.set_close_response("cancel")
    dialog.present(parent)
    return dialog


def describe_batch(batch, status):
    """One line on how a queued season is doing."""
    n = season_downloads.summary(batch)
    parts = [_("{done} of {total} downloaded").format(done=n["done"], total=n["total"])]
    if n["downloading"]:
        parts.append(_("{n} in progress").format(n=n["downloading"]))
    searching = status.get("searching")
    if searching and searching[0] == batch["id"]:
        parts.append(_("finding a stream for episode {n}").format(n=searching[1]))
    elif n["waiting"]:
        parts.append(_("waiting for free disk space") if status.get("low_disk")
                     else _("{n} waiting").format(n=n["waiting"]))
    if n["failed"]:
        failed = ", ".join(str(e["episode"]) for e in batch["episodes"] if e["state"] == "failed")
        parts.append(_("no working stream for episode {list}").format(list=failed))
    return " · ".join(parts)


class SeasonQueueRow(Gtk.Box):
    def __init__(self, batch, on_changed):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=14,
                         margin_start=8, margin_end=8, margin_top=5, margin_bottom=5)
        self.add_css_class("dl-row")
        self.add_css_class("dl-card")
        self.batch_id = batch["id"]
        self._on_changed = on_changed
        self._hashes = self._download_hashes(batch)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=True, valign=Gtk.Align.CENTER)
        title = Gtk.Label(label=f"{batch['title']} · {season_name(batch['season'])}", halign=Gtk.Align.START,
                          ellipsize=Pango.EllipsizeMode.END)
        title.add_css_class("dl-title")
        box.append(title)
        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.add_css_class("dl-progress")
        box.append(self.progress_bar)
        self.status_label = Gtk.Label(halign=Gtk.Align.START, xalign=0, wrap=True)
        self.status_label.add_css_class("dl-status")
        box.append(self.status_label)
        self.append(box)

        self.retry_btn = self._button("view-refresh-symbolic", _("Try the missing episodes again"),
                                      lambda: season_downloads.retry_season(self.batch_id))
        self.remove_btn = self._button("window-close-symbolic",
                                       _("Stop: episodes already started keep downloading"), self._remove)
        self._poll_id = 0
        self.connect("map", self._on_map)
        self.connect("unmap", self._on_unmap)
        self._show(batch)

    def _button(self, icon, tooltip, handler):
        btn = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
        btn.add_css_class("circular")
        btn.add_css_class("dl-action")
        btn.connect("clicked", lambda _b: (handler(), self.update()))
        self.append(btn)
        return btn

    @staticmethod
    def _download_hashes(batch):
        return {e["info_hash"] for e in batch["episodes"] if e.get("info_hash")}

    def _on_map(self, *_a):
        if not self._poll_id:
            self._poll_id = GLib.timeout_add(1000, self._poll)

    def _on_unmap(self, *_a):
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0

    def _poll(self):
        self.update()
        return GLib.SOURCE_CONTINUE

    def _remove(self):
        season_downloads.remove_season(self.batch_id)

    def update(self):
        batch = next((b for b in season_downloads.snapshot() if b["id"] == self.batch_id), None)
        hashes = self._download_hashes(batch) if batch else None
        if hashes != self._hashes:
            # A new episode started, or the season is done: the page's list
            # of downloads is out of date.
            self._hashes = hashes
            GLib.idle_add(self._on_changed)
        if batch:
            self._show(batch)

    def _show(self, batch):
        counts = season_downloads.summary(batch)
        self.progress_bar.set_fraction(counts["done"] / counts["total"] if counts["total"] else 0)
        text = describe_batch(batch, season_downloads.status())
        if self.status_label.get_text() != text:
            self.status_label.set_text(text)
        self.retry_btn.set_visible(counts["failed"] > 0)
