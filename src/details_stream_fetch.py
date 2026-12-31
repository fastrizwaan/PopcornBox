# details_stream_fetch.py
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

"""Searching a details page's streams: the title's language, provider sets and tiers, a catalog's own stream source, the provider dropdown and fetch_torrents_async."""

from gettext import gettext as _, ngettext
import time
from .utils import debug_log, playback_trace
import threading
import gi
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, GLib, Gtk
from .window_common import (
    _streams_match,
    _stream_identity,
    _stream_matches_provider,
    _merge_stream_lists,
    is_torrent_stream,
    is_direct_stream,
    _normalize_stream_quality,
    play_rank_allows,
    play_should_wait_for_id_stream,
    play_should_wait_for_type,
    ID_STREAM_GRACE_SECONDS,
    PREFERRED_TYPE_WAIT_SECONDS,
)


class DetailsStreamFetchMixin:
    """Searching a details page's streams: the title's language, provider sets and tiers, a catalog's own stream source, the provider dropdown and fetch_torrents_async."""

    def _title_audio_language(self):
        """The title's original language code ("en"), or "" when unknown: a
        stream that names no language is ranked as carrying that audio."""
        from . import database
        for src in (getattr(self, "movie_details", None), getattr(self, "movie_stub", None)):
            if not isinstance(src, dict):
                continue
            for key in ("original_language", "language"):
                value = src.get(key)
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else ""
                code = database.get_language_code(value) if isinstance(value, str) else None
                if code:
                    return code
        return ""

    def _title_language_for_search(self):
        """The title's original language for deciding a stream with no
        audio label is in a preferred language, which ends the search
        (stream_tiers.is_satisfying). Only for an IMDb/TMDB title: a catalog
        entry's ("chan:...") language is a guess (a title-only TMDB match, a
        catalog tag), and a Tamil film taken for English stopped the search
        at its "Original Audio" 1080p, with no English or Hindi stream."""
        ids = [str(src.get(k) or "") for src in (getattr(self, "movie_details", None) or {}, self.movie_stub or {})
               if isinstance(src, dict) for k in ("imdb_id", "id")]
        if not any(i.startswith(("tt", "tmdb:")) for i in ids):
            return ""
        return self._title_audio_language()

    def _movie_verdict(self, stream, m_title):
        """Whether ``stream`` is this movie: the one shared verdict
        (stream_matching.movie_stream_verdict, cached on the stream), judged
        with the movie's year like the stream search did."""
        from . import api
        details = getattr(self, "movie_details", {}) or {}
        stub = getattr(self, "movie_stub", {}) or {}
        year = str(details.get("year") or stub.get("year") or "")[:4] or None
        return api.movie_stream_verdict(stream, m_title, year)

    def _update_asking_label(self):
        """Show which providers the running search is waiting for."""
        label = getattr(self, "stream_asking_label", None)
        tiering = getattr(self, "_asking_tiering", None) or {}
        gate = tiering.get("gate")
        running = (not getattr(self, "_destroyed", False)
                   and getattr(self, "_fetching_streams", False) and label is not None)
        names = gate.asking() if (running and gate is not None) else []
        if label is not None:
            if names:
                shown = ", ".join(names[:8])
                if len(names) > 8:
                    shown += " " + _("+%d more") % (len(names) - 8)
                label.set_text(_("Asking %s…") % shown)
                label.set_tooltip_text("\n".join(names))
            label.set_visible(bool(names))
        if running:
            return True
        self._asking_timer = 0
        self._asking_tiering = None
        return False

    def _set_provider_spinner_active(self, active: bool):
        def _apply():
            spinner = getattr(self, "provider_spinner", None)
            if spinner is not None and hasattr(spinner, "set_visible"):
                is_act = bool(active)
                spinner.set_visible(is_act)
                if is_act:
                    spinner.start()
                else:
                    spinner.stop()
            # Every list render and fetch start/stop passes through here.
            self._update_stream_summary()
            return False
        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            GLib.idle_add(_apply)

    def update_provider_dropdown_model(self):
        if not hasattr(self, 'provider_dropdown'): return
        from . import api
        result_providers = set()

        # Offer only providers that returned a stream for this item. Installed
        # addons and enabled plugin scrapers are not necessarily available for
        # every title, and listing them here leads to empty provider filters.
        streams = getattr(self, 'torrents', []) or []
        season = getattr(self, 'selected_season', None)
        episode = getattr(self, 'selected_episode', None)
        if season is not None and episode is not None and not getattr(self, 'is_channel', False):
            try:
                streams = [
                    stream for stream in streams
                    if api.match_stream_to_episode(stream, season, episode)
                    != api.MATCH_MISMATCH
                ]
            except Exception:
                pass
        else:
            m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")
            if m_title:
                try:
                    streams = [
                        stream for stream in streams
                        if self._movie_verdict(stream, m_title)
                        != api.MATCH_MISMATCH
                    ]
                except Exception:
                    pass

        for stream in streams:
            names = stream.get("addon_names") or []
            if isinstance(names, str):
                names = [names]
            if not names and stream.get("addon_name"):
                names = [stream["addon_name"]]
            result_providers.update(name for name in names if name)

        provider_strings = ["All Providers"] + sorted(result_providers)
        
        curr_model = self.provider_dropdown.get_model()
        curr_strings = []
        if curr_model:
            for i in range(curr_model.get_n_items()):
                curr_strings.append(curr_model.get_string(i))
                
        if curr_strings != provider_strings:
            curr_sel = self.provider_dropdown.get_selected()
            curr_name = curr_strings[curr_sel] if (curr_strings and curr_sel != Gtk.INVALID_LIST_POSITION and 0 <= curr_sel < len(curr_strings)) else "All Providers"
            
            self._ignore_provider_signals = True
            try:
                self.provider_dropdown.set_model(Gtk.StringList.new(provider_strings))
                if curr_name in provider_strings:
                    self.provider_dropdown.set_selected(provider_strings.index(curr_name))
                else:
                    self.provider_dropdown.set_selected(0)
            finally:
                self._ignore_provider_signals = False

    def _fallback_to_all_providers(self):
        """Replace a provider filter that yields no streams with All Providers."""
        if not hasattr(self, "provider_dropdown"):
            return
        model = self.provider_dropdown.get_model()
        if not model or model.get_n_items() == 0 or model.get_string(0) != "All Providers":
            return
        if self.provider_dropdown.get_selected() == 0:
            return
        self._ignore_provider_signals = True
        try:
            self.provider_dropdown.set_selected(0)
        finally:
            self._ignore_provider_signals = False
        self.update_quality_dropdown()
        GLib.idle_add(self._refetch_after_provider_fallback)

    def _note_stream_search_cut_off(self):
        """Call before a running search is cancelled for playback or another
        page: its list is incomplete, so coming back searches again."""
        if getattr(self, "_fetching_streams", False) and not getattr(self, "_background_fetch", False):
            self._stream_search_cut_off = True

    def _refetch_after_provider_fallback(self):
        if self._is_current_details_page() and not getattr(self, "_fetching_streams", False):
            self.fetch_torrents_async(force=True)
        return False

    def _refetch_for_selected_episode(self):
        if not self._is_current_details_page() or getattr(self, "_fetching_streams", False):
            return False
        sel_v = getattr(self, "selected_video", None)
        sel_s = getattr(self, "selected_season", None)
        sel_e = getattr(self, "selected_episode", None)
        if isinstance(sel_v, dict) and sel_v.get("id") and sel_s is not None and sel_e is not None:
            if getattr(self, "_stream_item_key", None) == f"{sel_v.get('id')}_{sel_s}_{sel_e}":
                return False
        self.fetch_torrents_async(force=False)
        return False

    def _refresh_other_source_in_background(self, stream_item_key):
        """Warm the source filter the user is not currently looking at."""
        if getattr(self, "is_channel", False):
            return
        if self._showing_catalog_only_streams():
            # Only the opened catalog was asked; the rest waits for "More".
            return
        scope = {1: "direct", 2: "torrent"}.get(getattr(self, "source_idx", 0))
        if not scope:
            return
        other_scope = "torrent" if scope == "direct" else "direct"
        if any(
            (is_direct_stream(t) if other_scope == "direct" else is_torrent_stream(t))
            for t in (getattr(self, "torrents", []) or [])
        ):
            return

        def _run():
            if not self._is_current_details_page():
                return False
            if getattr(self, "_stream_item_key", None) != stream_item_key:
                return False
            if getattr(self, "_fetching_streams", False):
                return False
            self.fetch_torrents_async(
                force=False, source_scope_override=other_scope, background=True
            )
            return False

        GLib.timeout_add(400, _run)

    def _showing_catalog_only_streams(self):
        """The list holds only the opened catalog's streams (see "More")."""
        return any(
            isinstance(t, dict) and t.get("catalog_scoped")
            for t in (getattr(self, "torrents", None) or [])
        )

    def _catalog_stream_addon(self):
        """Name of the Stremio addon that issued this card's ID and also has
        its streams ("abc:..."), or None for a TMDB/Cinemeta card."""
        from . import api, database
        ids = []
        for src in (getattr(self, "movie_stub", None), getattr(self, "movie_details", None)):
            if isinstance(src, dict) and src.get("id"):
                ids.append(str(src["id"]))
        ids = [i for i in ids if not i.startswith(("tt", "tmdb:"))]
        if not ids:
            return None
        try:
            for addon in database.get_addons():
                if not api.addon_declares_resource(addon, "stream"):
                    continue
                if any(api.addon_owns_item_id(addon, i) for i in ids):
                    return str(addon.get("name") or "").strip() or None
        except Exception as e:
            print(f"[STREAM DEBUG] catalog addon lookup failed: {e}")
        return None

    def _wants_catalog_only_streams(self, provider_scope, source_scope, catalog_scraper, catalog_addon=None):
        """Ask only the opened catalog's stream plugin (or the Stremio addon
        whose catalog card this is), unless the user asked for more."""
        if catalog_scraper is None and not catalog_addon:
            return False  # not from a catalog whose provider also has streams
        if catalog_scraper is None:
            if getattr(self, "_catalog_streams_expanded", False) or provider_scope or source_scope == "torrent":
                return False
            rem_ws = getattr(self, "remembered_working_stream", None)
            if isinstance(rem_ws, dict) and rem_ws:
                names = [rem_ws.get("addon_name"), *(rem_ws.get("addon_names") or [])]
                # Another provider's link: search them all so Continue finds it.
                return any(str(n or "").strip().casefold() == catalog_addon.casefold() for n in names)
            return True
        if getattr(self, "_catalog_streams_expanded", False) or provider_scope or source_scope == "torrent":
            return False
        rem_ws = getattr(self, "remembered_working_stream", None)
        if not (isinstance(rem_ws, dict) and rem_ws):
            return True
        if not rem_ws.get("is_custom_plugin"):
            # The remembered link is an addon's or a torrent: Continue needs it.
            return False

        def _norm(value):
            return str(value or "").strip().casefold().replace("custom.", "").replace(" ", "")

        rem_ids = {_norm(rem_ws.get("custom_plugin_id")), _norm(rem_ws.get("addon_name"))}
        rem_ids.update(_norm(n) for n in (rem_ws.get("addon_names") or []))
        rem_ids.discard("")
        # Another plugin's link: search them all so Continue finds it.
        return bool(rem_ids & {_norm(getattr(catalog_scraper, "id", "")), _norm(getattr(catalog_scraper, "name", ""))})

    def _opened_catalog_falls_short(self, streams):
        """True when the opened catalog has streams, none in the first-choice
        resolution, and no stream found so far is a preferred one
        (stream_tiers.is_satisfying)."""
        from . import stream_tiers
        if getattr(self, "is_channel", False):
            return False
        opened = [s for s in streams or [] if isinstance(s, dict) and s.get("from_opened_catalog")]
        return (bool(opened) and not stream_tiers.first_choice_streams(opened)
                and not stream_tiers.is_satisfying(streams, self._title_language_for_search()))

    def _play_waits_for_id_stream(self, streams):
        """True while Play should keep holding catalog-found and title-searched
        streams for an ID-based one: at most ID_STREAM_GRACE_SECONDS from the
        first hold of this search. A timer plays the best found when it runs out.
        The opened catalog's own streams count as ID-based, but when none is in
        the preferred resolution the other providers are being asked
        for one: Play gives them the same time."""
        if not play_should_wait_for_id_stream(streams) and not self._opened_catalog_falls_short(streams):
            return False
        gen = getattr(self, '_fetch_gen', 0)
        type_wait = getattr(self, '_type_wait', None)
        if (isinstance(type_wait, tuple) and type_wait[0] == gen
                and time.monotonic() - type_wait[1] >= PREFERRED_TYPE_WAIT_SECONDS):
            return False  # Play already waited its limit in this search
        started = getattr(self, '_id_stream_wait', None)
        now = time.monotonic()
        if not started or started[0] != gen:
            self._id_stream_wait = (gen, now)

            def _grace_over():
                if (self._is_current_details_page() and getattr(self, '_fetch_gen', 0) == gen
                        and getattr(self, '_auto_play_on_streams_loaded', False)
                        and getattr(self, 'torrents', None)):
                    self._auto_play_on_streams_loaded = False
                    playback_trace("auto-play: no ID-based stream in time, playing the best found")
                    self.on_watch_clicked(None)
                return GLib.SOURCE_REMOVE
            GLib.timeout_add_seconds(ID_STREAM_GRACE_SECONDS, _grace_over)
            return True
        return now - started[1] < ID_STREAM_GRACE_SECONDS

    def _play_waits_for_type(self, streams, source_idx):
        """True while Play should keep waiting for a stream of the chip's
        preferred type: at most PREFERRED_TYPE_WAIT_SECONDS from the first
        wait of this search. A timer then plays the best found."""
        if not play_should_wait_for_type(streams, source_idx):
            return False
        gen = getattr(self, '_fetch_gen', 0)
        started = getattr(self, '_type_wait', None)
        now = time.monotonic()
        if not started or started[0] != gen:
            self._type_wait = (gen, now)

            def _wait_over():
                if (self._is_current_details_page() and getattr(self, '_fetch_gen', 0) == gen
                        and getattr(self, '_auto_play_on_streams_loaded', False)
                        and getattr(self, '_fetching_streams', False)
                        and getattr(self, 'torrents', None)):
                    self._auto_play_on_streams_loaded = False
                    playback_trace("auto-play: no preferred stream type in time, playing the best found")
                    self.on_watch_clicked(None)
                return GLib.SOURCE_REMOVE
            GLib.timeout_add_seconds(PREFERRED_TYPE_WAIT_SECONDS, _wait_over)
            return True
        return now - started[1] < PREFERRED_TYPE_WAIT_SECONDS

    def has_unsearched_provider_sets(self):
        """True while the tiered search has provider sets it did not ask."""
        state = getattr(self, "_tier_state", None)
        if not isinstance(state, dict) or not state.get("plan") or state.get("all_searched"):
            return False
        return int(state.get("searched_to") or 0) < len(state["plan"])

    def search_more_for_player(self):
        """Failover ran out of streams: ask the next provider sets, as
        "Search More Providers" does. Their streams join the player's queue
        and this list. When only the opened catalog's provider was asked,
        every source is searched, as "More" does. False when every set was
        asked or a search runs."""
        if getattr(self, "_fetching_streams", False):
            return False
        if self._showing_catalog_only_streams() and not getattr(self, "_catalog_streams_expanded", False):
            self._search_all_stream_sources()
            return True
        if not self.has_unsearched_provider_sets():
            return False
        self.fetch_torrents_async(tier_request="more")
        return True

    def _search_all_stream_sources(self, *_args):
        """"More": search every source, not just the opened catalog's plugin."""
        self._catalog_streams_expanded = True
        self.fetch_torrents_async(force=False)

    def _more_streams_button(self):
        btn = Gtk.Button(label=_("More streams from all providers"))
        btn.add_css_class("pill")
        btn.set_halign(Gtk.Align.CENTER)
        btn.set_margin_top(12)
        btn.set_margin_bottom(12)
        btn.add_css_class("panel-pill")
        btn.set_can_shrink(True)
        btn.set_tooltip_text(_("Only this catalog's provider was searched. Search every provider."))
        btn.connect("clicked", self._search_all_stream_sources)
        return btn

    def _stream_tiering(self, stream_item_key, tier_request, background, tiered, catalog_names=()):
        """The ``tiering`` request for api.get_torrents_streamed (see
        stream_tiers), or None to ask every provider at once."""
        from . import stream_tiers
        size = stream_tiers.tier_size()
        if not tiered or size <= 0:
            return None
        state = getattr(self, "_tier_state", None)
        if not state or state.get("key") != stream_item_key:
            state = {"key": stream_item_key, "plan": None, "searched_to": 0, "all_searched": False}
            self._tier_state = state
        plan = state.get("plan")
        searched_to = int(state.get("searched_to") or 0)
        include_unplanned = bool(state.get("all_searched"))
        if tier_request == "all" and plan is not None:
            search, auto, include_unplanned = (searched_to, len(plan)), False, True
        elif tier_request == "more" and plan:
            # Groups one after another until one brings new streams.
            search, auto = (searched_to, None), True
        elif searched_to > 0:
            # A refresh (or the other source's warm-up) asks the tiers already asked.
            search, auto = (0, searched_to), False
        else:
            # Every tier may be asked; they start one after another until a
            # preferred stream is found (stream_tiers.TierGate).
            search, auto = ((0, 1), False) if background else ((0, None), True)
        pinned = [n for n in catalog_names if n]
        rem_ws = getattr(self, "remembered_working_stream", None)
        if isinstance(rem_ws, dict):
            # Continue needs the remembered stream's provider in the first round.
            pinned += [rem_ws.get("addon_name"), *(rem_ws.get("addon_names") or [])]
        return {
            "plan": plan,
            "search": search,
            "auto": auto,
            # "Search More Providers" stops at the first new streams; the
            # automatic search at the first preferred one.
            "goal": "new" if tier_request == "more" else "preferred",
            "include_unplanned": include_unplanned,
            "searched_to": searched_to,
            "pinned": [str(n) for n in pinned if n],
            "size": size,
            "title_language": self._title_language_for_search(),
            # The title, not the episode: a series keeps its providers.
            "title_key": str(
                (getattr(self, "movie_details", None) or {}).get("imdb_id")
                or self.movie_stub.get("imdb_id") or self.movie_stub.get("id") or stream_item_key
            ),
        }

    def _report_more_tiers_result(self, tiering, before, after):
        """Toast what "Search More Providers" / "Search All Streams" found:
        without it a search that found nothing new looked like no search."""
        plan = tiering.get("plan") or []
        start = (tiering.get("search") or (0, None))[0]
        end = int(tiering.get("searched_to") or start)
        asked = sum(len(tier) for tier in plan[start:end])
        known = {_stream_identity(s) for s in before or [] if isinstance(s, dict)}
        new = sum(1 for s in after if isinstance(s, dict) and _stream_identity(s) not in known)
        if new:
            msg = ngettext("Asked %(n)d more provider: %(k)d new stream",
                           "Asked %(n)d more providers: %(k)d new streams", asked) % {"n": asked, "k": new}
        else:
            msg = ngettext("Asked %(n)d more provider: no new streams",
                           "Asked %(n)d more providers: no new streams", asked) % {"n": asked}
        window = getattr(self, "window", None)
        if window is not None and hasattr(window, "_show_toast"):
            window._show_toast(msg)

    def _more_tiers_left(self):
        """Providers of tiers not asked yet for the shown item (0 when none)."""
        state = getattr(self, "_tier_state", None)
        if not state or state.get("key") != getattr(self, "_stream_item_key", None):
            return 0
        if state.get("all_searched"):
            return 0
        plan = state.get("plan") or []
        return sum(len(tier) for tier in plan[int(state.get("searched_to") or 0):])

    def _more_tiers_buttons(self):
        """"Search more providers" / "Search all streams" while tiers are left."""
        if getattr(self, "_fetching_streams", False):
            return None
        left = self._more_tiers_left()
        if left <= 0:
            return None
        # Side by side when both fit, else on two lines: a plain row was wider
        # than the panel and pushed its right edge out of the window.
        box = Adw.WrapBox(child_spacing=8, line_spacing=8, align=0.5)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        more = Gtk.Button(label=_("Search More Providers"))
        more.add_css_class("pill")
        more.set_tooltip_text(
            ngettext("%d provider was not asked yet. Ask the next few.",
                     "%d providers were not asked yet. Ask the next few.", left) % left)
        more.connect("clicked", lambda *_a: self.fetch_torrents_async(tier_request="more"))
        more.add_css_class("panel-pill")
        more.set_can_shrink(True)
        box.append(more)
        every = Gtk.Button(label=_("Search All Streams"))
        every.add_css_class("pill")
        every.set_tooltip_text(_("Ask every provider not asked yet"))
        every.connect("clicked", lambda *_a: self.fetch_torrents_async(tier_request="all"))
        every.add_css_class("panel-pill")
        every.set_can_shrink(True)
        box.append(every)
        return box

    def _stream_title_ids(self, movie_details=None):
        """Every ID this page's title is known by (tt…, tmdb:…, provider IDs)."""
        ids = set()
        for src in (getattr(self, "movie_stub", None), movie_details or getattr(self, "movie_details", None)):
            if not isinstance(src, dict):
                continue
            for key in ("id", "imdb_id"):
                if src.get(key):
                    ids.add(str(src[key]))
            if src.get("tmdb_id"):
                tmdb = str(src["tmdb_id"])
                ids.add(tmdb if tmdb.startswith("tmdb:") else f"tmdb:{tmdb}")
            for alias in src.get("alias_ids") or []:
                if alias:
                    ids.add(str(alias))
        return ids

    def fetch_torrents_async(self, force=False, source_scope_override=None, background=False, tier_request=None):
        if (
            not force and not background and not source_scope_override and not tier_request
            and not getattr(self, "_stream_gate_open", True)
        ):
            # The page's own details and artwork load first; the search they
            # would compete with starts once they are in (details_page
            # _open_stream_gate), so it is only remembered here.
            self._stream_gate_pending = True
            print("[STREAM DEBUG] stream search waits for the page's details and artwork")
            return
        selected_video = getattr(self, 'selected_video', None)
        if not selected_video and hasattr(self, 'current_episodes') and self.current_episodes:
            selected_video = self.current_episodes[0]
            self.selected_video = selected_video
        video_id = selected_video.get("id") if (selected_video and isinstance(selected_video, dict)) else None
        if video_id and self._is_placeholder_channel_video([selected_video], getattr(self, "movie_details", None)):
            # A live channel's stand-in S1E1 (``<channel id>:1:1``) is not an
            # ID its addon knows: asking for it returns nothing and the empty
            # result replaced the channel's own streams. Ask for the channel.
            video_id = str(video_id)[:-len(":1:1")]
        
        movie_details = getattr(self, "movie_details", {}) or {}
        from . import database, api
        stub_id = self.movie_stub.get("id") or self.movie_stub.get("imdb_id")
        det_id = movie_details.get("id") or movie_details.get("imdb_id")
        check_id = det_id or stub_id or video_id
        if getattr(self, "_is_content_filtered", False) or (database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_adult_item(movie_details) or api.is_content_filtered(self.movie_stub) or api.is_content_filtered(movie_details) or (check_id and api.is_content_filtered({"id": check_id})))):
            print("[SAFE SEARCH] Stream extraction blocked for mature/adult content")
            self._lockdown_filtered_content()
            return

        known_tmdb_id = movie_details.get("tmdb_id")
        expected_year = movie_details.get("year")
        custom_plugin_route_id = movie_details.get("custom_plugin_route_id")
        catalog_plugin_id = self.movie_stub.get("catalog_plugin_id") or movie_details.get("catalog_plugin_id")
        if not custom_plugin_route_id:
            stub_route_id = self.movie_stub.get("id")
            if api.card_route_id(stub_route_id):
                custom_plugin_route_id = stub_route_id
            elif selected_video and isinstance(selected_video, dict):
                vid_cand = str(selected_video.get("id", ""))
                if api.is_custom_plugin_route_id(vid_cand):
                    custom_plugin_route_id = vid_cand
        details_id = movie_details.get("id")
        if str(movie_details.get("metadata_source", "")).lower() == "tmdb" and movie_details.get("tmdb_id"):
            resolved_imdb_id = movie_details.get("imdb_id")
            details_id = resolved_imdb_id if str(resolved_imdb_id or "").startswith("tt") else f"tmdb:{movie_details['tmdb_id']}"
        canonical_details_id = (
            details_id if details_id and str(details_id).startswith(("tt", "tmdb:")) else None
        )
        # A movie's selected_video can be a trailer or provider route inherited
        # from its search card. Once details resolve a canonical ID, use that
        # ID for stream discovery so generic add-ons and title searches run.
        # For series, preserve the selected episode ID (which may include S/E).
        if self.media_type == "movie" and canonical_details_id:
            item_id = canonical_details_id
        else:
            item_id = video_id or canonical_details_id or self.movie_stub.get("alias_ids") or self.movie_stub.get("id")
        # Alias IDs are useful for metadata resolution, but the stream endpoint
        # expects one provider ID. `get_torrents_streamed` normalizes too, while
        # doing this here keeps request keys and UI diagnostics unambiguous.
        if isinstance(item_id, (list, tuple)):
            item_id = next((candidate for candidate in item_id if candidate), None)
        
        req_media_type = self.media_type
        if video_id and str(video_id).startswith("tt") and self.media_type not in ["series", "anime"]:
            req_media_type = "movie"

        sel_season = getattr(self, 'selected_season', None) if req_media_type in ["series", "anime", "tv"] and not self.is_channel else None
        sel_episode = getattr(self, 'selected_episode', None) if req_media_type in ["series", "anime", "tv"] and not self.is_channel else None

        provider_scope = None
        if hasattr(self, 'provider_dropdown'):
            model = self.provider_dropdown.get_model()
            selected = self.provider_dropdown.get_selected()
            if model and selected != Gtk.INVALID_LIST_POSITION and selected < model.get_n_items():
                selected_name = model.get_string(selected)
                if selected_name != "All Providers":
                    provider_scope = selected_name
        selected_source_scope = {1: "direct", 2: "torrent"}.get(getattr(self, "source_idx", 0))
        # Ordinary discovery still fills the complete candidate list. A user
        # initiated refresh is scoped to the active source filter so Direct,
        # Torrent, and All can be refreshed independently. An explicit source
        # override fetches that source even when it is not a forced refresh.
        source_scope = source_scope_override or (selected_source_scope if force else None)
        if source_scope not in ("direct", "torrent"):
            source_scope = None

        print(
            f"[STREAM DEBUG] UI fetch requested page_id={id(self)} id={item_id!r} media={req_media_type!r} "
            f"season={sel_season!r} episode={sel_episode!r} force={force} background={background} "
            f"provider_scope={provider_scope!r} selected_source={selected_source_scope!r} "
            f"refresh_source_scope={source_scope!r}"
        )

        # Guard: For episodic content, do not query streams until season and episode are resolved
        if req_media_type in ["series", "anime", "tv"] and not self.is_channel and (sel_season is None or sel_episode is None):
            print("[STREAM DEBUG] UI fetch skipped: series season/episode is not resolved")
            # Invalidate the previous episode's worker before returning. Otherwise
            # its callback can still populate streams for an episode that is no
            # longer selected (or leave the loading state stuck on screen).
            self._fetch_gen = getattr(self, '_fetch_gen', 0) + 1
            if getattr(self, 'stream_abort_event', None):
                self.stream_abort_event.set()
            self._fetching_streams = False
            self._active_stream_force = False
            self._background_fetch = False
            self._pending_forced_stream_refresh = False
            self._set_provider_spinner_active(False)
            self.torrents = []
            self._last_torrents_hash = None
            self.current_t_list = []
            self.render_streams_list()
            return

        key_item_id = item_id[0] if isinstance(item_id, (list, tuple)) and item_id else item_id
        # Opening a TMDb card starts a lookup under tmdb:<id>; the details load
        # then resolves the IMDb ID and asks again under tt<id>. Same title, so
        # keep the first key: a new key would abort the running lookup, whose
        # provider request keeps holding its host slot, so the replacement
        # request for that host is skipped and the page ends with no streams.
        prev_key_item_id = getattr(self, "_stream_key_item_id", None)
        if (
            req_media_type == "movie"
            and prev_key_item_id
            and str(prev_key_item_id) != str(key_item_id)
            and {str(prev_key_item_id), str(key_item_id)} <= self._stream_title_ids(movie_details)
        ):
            key_item_id = prev_key_item_id
        stream_item_key = f"{key_item_id}_{sel_season}_{sel_episode}"
        same_stream_item = getattr(self, "_stream_item_key", None) == stream_item_key
        if force:
            self._last_forced_stream_item_key = stream_item_key
            self._last_forced_stream_refresh_at = time.monotonic()
        elif (
            not source_scope_override
            and not tier_request
            and getattr(self, "_last_forced_stream_item_key", None) == stream_item_key
            and getattr(self, "_stream_item_key", None) == stream_item_key
            and time.monotonic() - getattr(self, "_last_forced_stream_refresh_at", 0) < 12
            and (getattr(self, "_fetching_streams", False) or bool(getattr(self, "torrents", None)))
        ):
            # A details refresh can finish after the user's forced source
            # refresh and otherwise start a second, all-source request. Only
            # suppress it while that refresh is active or actually produced
            # the streams currently on screen; an empty result must stay
            # retryable so the listing can populate without another reload.
            print(f"[STREAM DEBUG] automatic fetch coalesced after manual refresh key={stream_item_key!r}")
            return

        catalog_scraper = None
        if catalog_plugin_id or custom_plugin_route_id:
            try:
                catalog_scraper, _name = api.catalog_stream_plugin(
                    req_media_type, custom_plugin_route_id, catalog_plugin_id)
            except Exception as e:
                print(f"[STREAM DEBUG] catalog stream plugin lookup failed: {e}")
        catalog_addon = None if catalog_scraper is not None else self._catalog_stream_addon()
        catalog_only = self._wants_catalog_only_streams(provider_scope, source_scope, catalog_scraper,
                                                        catalog_addon)
        fetch_key = stream_item_key
        if catalog_only:
            fetch_key += "_catalog"
        if provider_scope:
            fetch_key += f"_provider_{provider_scope.casefold()}"
        if source_scope:
            fetch_key += f"_source_{source_scope}"
        if tier_request:
            tier_state = getattr(self, "_tier_state", None) or {}
            fetch_key += f"_tiers_{tier_request}_{tier_state.get('searched_to', 0)}"
        if getattr(self, '_last_fetch_key', None) == fetch_key:
            # Never cancel an active lookup for the same item just because a
            # later UI trigger requests a forced refresh. The provider HTTP
            # request may continue holding its host slot after its abort event
            # is set, leaving the replacement request unable to run and making
            # the original results stale. Share the in-flight lookup; a forced
            # refresh can still run after it completes.
            already_fetching = getattr(self, '_fetching_streams', False)
            has_results = bool(getattr(self, 'torrents', None))
            if already_fetching:
                if force and not getattr(self, "_active_stream_force", False):
                    self._pending_forced_stream_refresh = True
                    self._pending_forced_stream_item_key = stream_item_key
                    print(f"[STREAM DEBUG] forced refresh queued behind active lookup key={fetch_key!r}")
                    return
                print(
                    f"[STREAM DEBUG] UI fetch coalesced key={fetch_key!r} "
                    f"already_fetching={already_fetching} cards={len(getattr(self, 'torrents', []) or [])} force={force}"
                )
                return
            if not force and has_results and not source_scope_override:
                print(f"[STREAM DEBUG] UI fetch coalesced key={fetch_key!r} cards={len(getattr(self, 'torrents', []) or [])}")
                return
        if same_stream_item and getattr(self, "_fetching_streams", False) and not force and getattr(self, "_active_stream_force", False):
            print(f"[STREAM DEBUG] automatic fetch coalesced with active manual refresh key={fetch_key!r}")
            return
        self._last_fetch_key = fetch_key
        self._stream_key_item_id = key_item_id

        self._fetching_streams = True
        self._stream_search_cut_off = False
        self._active_stream_force = bool(force)
        self._background_fetch = bool(background)
        if not background:
            if hasattr(self.window, "_give_line_to_search"):
                self.window._give_line_to_search()
            self._set_provider_spinner_active(True)
            search_parts = [part for part in (provider_scope, source_scope.title() if source_scope else None) if part]
            self._stream_loading_status = (
                _("Searching {what} streams...").format(what=' '.join(search_parts))
                if search_parts else _("Searching streams...")
            )
            if hasattr(self, 'progress_label') and self.progress_label:
                # The loading line shows the search; no text.
                self.progress_label.set_text("")
        
        previous_streams = list(getattr(self, "torrents", []) or [])
        self._stream_item_key = stream_item_key
        if not same_stream_item:
            self.current_t_list = []
            self.torrents = []
            self._last_torrents_hash = None
            self._user_explicitly_selected_stream = False
            from . import database
            lookup_ids = []
            for k in ("id", "imdb_id"):
                v = self.movie_stub.get(k)
                if v and str(v) not in lookup_ids:
                    lookup_ids.append(str(v))
            for a in self.movie_stub.get("alias_ids") or []:
                if a and str(a) not in lookup_ids:
                    lookup_ids.append(str(a))
            cw_stream = database.get_working_stream(lookup_ids, sel_season, sel_episode) if lookup_ids else None
            self.remembered_working_stream = cw_stream or getattr(self, "remembered_working_stream", None)
            self.selected_torrent = self.remembered_working_stream
            if hasattr(self, 'provider_dropdown'):
                self._ignore_provider_signals = True
                try:
                    self.provider_dropdown.set_selected(0)
                finally:
                    self._ignore_provider_signals = False
            while child := self.quality_button_box.get_first_child():
                self.quality_button_box.remove(child)
            self.update_quality_dropdown()
        else:
            # Keep the last good list visible while a same-item refresh runs.
            self.render_streams_list()

        self._fetch_gen = getattr(self, '_fetch_gen', 0) + 1
        current_gen = self._fetch_gen
        print(f"[STREAM DEBUG] UI fetch started generation={current_gen} key={fetch_key!r}")
        series_title = movie_details.get("title") or self.movie_stub.get("title") or self.movie_stub.get("name")
        ep_title = (selected_video.get("title") if selected_video else None) or (selected_video.get("name") if selected_video else None)
        target_title = series_title or ep_title
        catalog_title = (
            movie_details.get("catalog_title")
            or self.movie_stub.get("catalog_title")
            or getattr(self, "catalog_title", None)
        )
        
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        self.stream_abort_event = threading.Event()
        current_abort_event = self.stream_abort_event
        
        batch_timer = [None]
        latest_batch = [None]

        def process_batch():
            batch_timer[0] = None
            if not latest_batch[0]:
                return False
            torrents, is_cached, is_complete = latest_batch[0]
            if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                print(f"[STREAM DEBUG] UI batch ignored generation={current_gen}: page changed or request became stale")
                return False

            if is_complete:
                tier_state = getattr(self, "_tier_state", None)
                if tier_request and tiering is not None and not background:
                    self._report_more_tiers_result(tiering, previous_streams, torrents or [])
                if tiering is not None and tier_state and tier_state.get("key") == stream_item_key:
                    tier_state["plan"] = tiering.get("plan")
                    tier_state["searched_to"] = max(
                        int(tier_state.get("searched_to") or 0), int(tiering.get("searched_to") or 0))
                    tier_state["all_searched"] = bool(
                        tier_state.get("all_searched") or tiering.get("all_searched"))
                self._fetching_streams = False
                self._active_stream_force = False
                self._background_fetch = False
                self._set_provider_spinner_active(False)
                if not background and hasattr(self, 'progress_label') and self.progress_label:
                    # Nothing found shows as the "No Streams" pill.
                    self.progress_label.set_text("")
                if not background and not torrents and provider_scope:
                    # The selected provider returned nothing (disabled, cooling
                    # down or simply empty). Fall back to all providers instead
                    # of leaving an empty list that needs a manual reload.
                    print(f"[STREAM DEBUG] provider produced no streams; falling back to All Providers provider={provider_scope!r}")
                    self._pending_forced_stream_refresh = False
                    GLib.idle_add(self._fallback_to_all_providers)
                if (
                    getattr(self, "_pending_forced_stream_refresh", False)
                    and getattr(self, "_pending_forced_stream_item_key", None) == stream_item_key
                ):
                    self._pending_forced_stream_refresh = False
                    def _run_queued_stream_refresh():
                        if self._is_current_details_page() and getattr(self, "_stream_item_key", None) == stream_item_key:
                            self.fetch_torrents_async(force=True)
                        return False
                    GLib.idle_add(_run_queued_stream_refresh)
                elif getattr(self, "_pending_forced_stream_refresh", False):
                    self._pending_forced_stream_refresh = False
            elif is_cached:
                if not background and hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text("")

            had_torrents = bool(getattr(self, "torrents", None))
            new_streams = torrents or []
            if background:
                # A silent source refresh must never drop the cards already on
                # screen when its own response only covers one category.
                new_streams = _merge_stream_lists(previous_streams, new_streams)
            self.torrents = new_streams
            if is_complete and not background:
                self._stream_failures = (tiering or {}).get("failures") or {}
            print(
                f"[STREAM DEBUG] UI batch applied generation={current_gen} cards={len(self.torrents)} "
                f"cached={is_cached} complete={is_complete} background={background}"
            )
            playback_trace(
                "streams batch applied",
                f"cards={len(self.torrents)} cached={is_cached} complete={is_complete}",
            )
            sel_prov_sig = None
            if hasattr(self, "provider_dropdown"):
                p_model = self.provider_dropdown.get_model()
                p_idx = self.provider_dropdown.get_selected()
                if p_model and p_idx != Gtk.INVALID_LIST_POSITION and p_idx < p_model.get_n_items():
                    sel_prov_sig = p_model.get_string(p_idx)
            streams_sig = (
                tuple(_stream_identity(s) for s in new_streams),
                tuple(tuple(s.get("addon_names") or ()) for s in new_streams if isinstance(s, dict)),
                getattr(self, "source_idx", 0),
                sel_prov_sig,
                sel_season,
                sel_episode,
            )
            if streams_sig != getattr(self, "_last_torrents_hash", None):
                self._last_torrents_hash = streams_sig
                self.update_quality_dropdown()
            elif is_complete and (not new_streams or tiering is not None):
                # Spinner was active while fetching; replace it with the empty
                # state (or bring back the "Search More Providers" buttons).
                self.render_streams_list()

            if is_complete or had_torrents != bool(self.torrents):
                self.update_continue_btn()
                self.update_sidebar_visibility()

            if self.window and getattr(self.window, "stream_queue", None) is not None:
                q_page = getattr(self.window, "stream_queue_details_page", None)
                q_key = getattr(self.window, "stream_queue_item_key", None)
                if (q_page is self or q_page is None) and (not q_key or q_key == stream_item_key):
                    filtered_new = list(new_streams)
                    if sel_season is not None and sel_episode is not None:
                        from . import api
                        filtered_new = [t for t in filtered_new if api.match_stream_to_episode(t, sel_season, sel_episode, ep_title) != api.MATCH_MISMATCH]
                    else:
                        m_title = getattr(self, "movie_details", {}).get("title") or getattr(self, "movie_stub", {}).get("title") or getattr(self, "movie_stub", {}).get("name")
                        if m_title:
                            from . import api
                            filtered_new = [t for t in filtered_new if self._movie_verdict(t, m_title) != api.MATCH_MISMATCH]
                    # Direct takes direct links only; Torrents prefers
                    # torrents but may fall back to direct links (the queue
                    # orders them, see play_rank_key).
                    source_idx = getattr(self, 'source_idx', 0)
                    filtered_new = [t for t in filtered_new if play_rank_allows(t, source_idx)]
                    self.window._extend_stream_queue(filtered_new)
                    if is_complete and getattr(self.window, "_waiting_for_more_streams", False):
                        if self.window.stream_queue_index >= len(self.window.stream_queue):
                            self.window._cancel_stream_waiting_watchdog()
                            self.window._waiting_for_more_streams = False
                            # The next provider set, or the end.
                            self.window._handle_streams_exhausted_or_discover(
                                getattr(self.window, "stream_request_id", 0))

            rem_ws = getattr(self, "remembered_working_stream", None)
            if (
                is_complete and not background
                and isinstance(rem_ws, dict) and rem_ws
                and self._showing_catalog_only_streams()
                and not any(_streams_match(t, rem_ws) for t in (self.torrents or []))
            ):
                # The remembered link came from another plugin: search them all.
                print("[STREAM DEBUG] remembered stream not in the catalog's streams; searching every source")
                GLib.idle_add(self._search_all_stream_sources)
                return False  # auto-play waits for that search
            elif is_complete and not background:
                self._refresh_other_source_in_background(stream_item_key)

            pref_prov = getattr(self, 'preferred_direct_provider', None)
            pref_q = getattr(self, 'user_selected_quality', None)
            if _normalize_stream_quality(pref_q) == "All" or getattr(self, "is_live", False) is True:
                # "All" is no quality filter. No stream normalizes to "All",
                # so treating it as a preference held auto-play until the
                # whole search had finished.
                pref_q = None

            has_pref_stream = False
            if pref_prov and pref_q:
                has_pref_stream = any(
                    t.get('is_http') and _stream_matches_provider(t, pref_prov) and _normalize_stream_quality(t) == pref_q
                    for t in (self.torrents or [])
                )
            elif pref_prov:
                has_pref_stream = any(
                    t.get('is_http') and _stream_matches_provider(t, pref_prov)
                    for t in (self.torrents or [])
                )
            elif pref_q:
                has_pref_stream = any(
                    _normalize_stream_quality(t) == pref_q
                    for t in (self.torrents or [])
                )

            from . import api
            active_bg = getattr(self, "active_binge_group", None) or (getattr(self.window, "active_binge_group", None) if self.window else None)
            has_bg_stream = bool(active_bg and any(api.stream_matches_binge_group(t, active_bg) for t in (self.torrents or [])))
            rem_ws = getattr(self, "remembered_working_stream", None)
            has_rem_stream = bool(rem_ws and any(_streams_match(t, rem_ws) for t in (self.torrents or [])))

            ready_for_auto_play = False
            if self.torrents:
                if has_rem_stream or has_bg_stream or has_pref_stream or is_complete or (not pref_prov and not pref_q and not active_bg and not rem_ws):
                    ready_for_auto_play = True
                if (getattr(self, "_play_mode", None) == "remembered" and isinstance(rem_ws, dict)
                        and not has_rem_stream and not is_complete):
                    # Continue waits for the remembered stream (or the end
                    # of the search) rather than the first preferred one.
                    ready_for_auto_play = False

            if ready_for_auto_play and getattr(self, '_auto_play_on_streams_loaded', False):
                self._auto_play_on_streams_loaded = False
                playback_trace("auto-play triggered (streams ready)", f"cards={len(self.torrents)}")
                GLib.idle_add(self.on_watch_clicked, None)
            elif is_complete and not self.torrents and getattr(self, '_auto_play_on_streams_loaded', False):
                self._auto_play_on_streams_loaded = False
                if self.window:
                    self.window._return_from_empty_player()
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("No streams available."))
            elif ready_for_auto_play and getattr(self, '_auto_play_next', False):
                self._auto_play_next = False
                GLib.idle_add(self.on_watch_clicked, None)
            elif is_complete and not self.torrents and getattr(self, '_auto_play_next', False):
                self._auto_play_next = False
                if self.window:
                    self.window._return_from_empty_player()
                if hasattr(self, 'progress_label') and self.progress_label:
                    self.progress_label.set_text(_("No streams available."))
            return False

        def on_stream_batch(torrents, is_cached=False, is_complete=False):
            if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                print(
                    f"[STREAM DEBUG] UI callback dropped generation={current_gen} "
                    f"current_generation={getattr(self, '_fetch_gen', 0)} page_current={self._is_current_details_page()}"
                )
                return
            print(
                f"[STREAM DEBUG] UI callback received generation={current_gen} cards={len(torrents or [])} "
                f"cached={is_cached} complete={is_complete}"
            )
            latest_batch[0] = (torrents, is_cached, is_complete)
            if is_complete or is_cached or (torrents and not getattr(self, "torrents", None)):
                if batch_timer[0]:
                    GLib.source_remove(batch_timer[0])
                    batch_timer[0] = None
                process_batch()
            elif not batch_timer[0]:
                batch_timer[0] = GLib.timeout_add(300, process_batch)

        if getattr(self, '_auto_play_next', False) or getattr(self, '_auto_play_on_streams_loaded', False):
            def _fallback_autoplay_check():
                if not self._is_current_details_page() or getattr(self, '_fetch_gen', 0) != current_gen:
                    return False
                if (getattr(self, '_auto_play_next', False) or getattr(self, '_auto_play_on_streams_loaded', False)) and getattr(self, 'torrents', None):
                    self._auto_play_next = False
                    self._auto_play_on_streams_loaded = False
                    playback_trace("fallback auto-play after 2.5s wait", f"cards={len(self.torrents)}")
                    GLib.idle_add(self.on_watch_clicked, None)
                return False
            GLib.timeout_add(2500, _fallback_autoplay_check)

        live_channel = bool(getattr(self, "is_channel", False))
        tiering = self._stream_tiering(
            stream_item_key, tier_request, background,
            # A catalog-only search uses it only when the catalog's own
            # result is not enough and every source is searched.
            tiered=not (provider_scope or live_channel),
            catalog_names=[getattr(catalog_scraper, "name", None), catalog_addon],
        )
        if tiering is not None and not background:
            self._asking_tiering = tiering
            if not getattr(self, "_asking_timer", 0):
                self._asking_timer = GLib.timeout_add(500, self._update_asking_label)

        def fetch():
            playback_trace("stream fetch worker start", f"force={force} background={background}")
            try:
                if current_abort_event and current_abort_event.is_set():
                    print(f"[STREAM DEBUG] worker not started generation={current_gen}: already cancelled")
                    return
                from . import api
                print(f"[STREAM DEBUG] worker calling API generation={current_gen} id={item_id!r}")
                api.get_torrents_streamed(
                    item_id,
                    req_media_type,
                    sel_season,
                    sel_episode,
                    callback=lambda t, is_cached=False, is_complete=False: GLib.idle_add(on_stream_batch, t, is_cached, is_complete),
                    title=target_title,
                    abort_event=current_abort_event,
                    ep_title=ep_title,
                    force_refresh=force,
                    provider_scope=provider_scope,
                    source_scope=source_scope,
                    known_tmdb_id=known_tmdb_id,
                    expected_year=expected_year,
                    catalog_title=catalog_title,
                    custom_plugin_route_id=custom_plugin_route_id,
                    other_posts=self.movie_stub.get("other_posts"),
                    catalog_plugin_id=catalog_plugin_id,
                    catalog_only=catalog_only,
                    live_channel=live_channel,
                    catalog_addon=catalog_addon if catalog_only else None,
                    tiering=tiering,
                )
                print(f"[STREAM DEBUG] worker API returned generation={current_gen}")
            except RuntimeError as e:
                if "shutdown" in str(e).lower() or "interpreter" in str(e).lower():
                    return
                raise
            except Exception as e:
                import traceback
                print(f"[STREAM DEBUG] worker failed generation={current_gen}: {type(e).__name__}: {e}")
                traceback.print_exc()
                debug_log(f"Stream fetch error: {e}")
                if not current_abort_event.is_set():
                    fallback_streams = previous_streams if same_stream_item else []
                    GLib.idle_add(on_stream_batch, fallback_streams, bool(fallback_streams), True)
        threading.Thread(target=fetch, daemon=True).start()
