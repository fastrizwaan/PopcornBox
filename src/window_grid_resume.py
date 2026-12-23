# window_grid_resume.py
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

"""Carrying on with a card grid that was left while it was loading."""

KINDS = ("unique", "content")


class GridResumeMixin:
    """Opening a title or playing cancels the loading of the Unique and See All
    grids. The grid itself is kept and shown again on the way back, so what was
    cut off is remembered here and carried on with then.

    Per grid: ``ids``, the requests cancelled by leaving (a refresh cancels too,
    but its old cards are not wanted any more); ``loading``, whether a page was
    being fetched; ``held``, callables that add fetched cards not shown yet."""

    def _grid_pause(self, kind):
        pauses = getattr(self, "_grid_pauses", None)
        if pauses is None:
            pauses = self._grid_pauses = {}
        return pauses.setdefault(kind, {"ids": set(), "loading": False, "held": []})

    def _note_interrupted_grids(self):
        """Call before the grids' requests are cancelled."""
        for kind in KINDS:
            pause = self._grid_pause(kind)
            pause["ids"].add(getattr(self, f"{kind}_request_id", 0))
            if getattr(self, f"is_fetching_{kind}", False):
                pause["loading"] = True

    def _forget_interrupted_grid(self, kind):
        """The grid starts over: nothing of the old one is wanted."""
        self._grid_pause(kind).update(ids=set(), loading=False, held=[])

    def _grid_was_left(self, kind, req_id):
        return req_id in self._grid_pause(kind)["ids"]

    def _hold_grid_cards(self, kind, req_id, add_cards):
        """Main thread: the cancelled request ``req_id`` still has cards. They
        are marked as seen, so no later page brings them again."""
        if not self._grid_was_left(kind, req_id):
            return False
        if self.main_stack.get_visible_child_name() == "library":
            add_cards()  # a slow worker reported after the user came back
        else:
            self._grid_pause(kind)["held"].append(add_cards)
        return False

    def _resume_interrupted_grid(self, kind):
        """The grid is on screen again as it was left."""
        pause = self._grid_pause(kind)
        loading, held = pause["loading"], pause["held"]
        pause["loading"], pause["held"] = False, []
        if kind == "content":
            if loading and self.current_catalog and self.content_page == 1:
                self._refresh_content()
                return
            load_more, scrolled, on_scroll = (
                self._fetch_content_page, getattr(self, "content_scrolled", None), self._on_content_scroll)
        else:
            load_more, scrolled, on_scroll = (
                self._load_next_unique_batch, getattr(self, "unique_scrolled", None), self._on_unique_scroll)
        for add_cards in held:
            add_cards()
        if loading:
            load_more()
        elif hasattr(scrolled, "get_vadjustment"):
            # The check that fills a tall window was cancelled as well.
            on_scroll(scrolled.get_vadjustment())
