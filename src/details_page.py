# details_page.py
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

"""The movie/series details page (MovieDetailsPage)."""

import re
import gi
from gettext import gettext as _
from . import i18n
from . import live_items
from .utils import open_uri
import threading
from .movie_widget import (
    load_image_into_picture,
)
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Gdk, GLib, Gtk
from .window_common import _is_event_set
from .details_streams import DetailsStreamsMixin
from .details_stream_fetch import DetailsStreamFetchMixin
from .details_stream_list import DetailsStreamListMixin
from .details_episodes import DetailsEpisodesMixin
from .details_streams_panel import DetailsStreamsPanelMixin
from .details_actions import DetailsActionsMixin, stream_history_label  # noqa: F401 (tests import it from here)
from .details_hero import DetailsHeroMixin
from .details_credits import DetailsCreditsMixin
from .details_layout import DetailsLayoutMixin


class MovieDetailsPage(DetailsEpisodesMixin, DetailsStreamsPanelMixin, DetailsActionsMixin, DetailsHeroMixin, DetailsCreditsMixin, DetailsLayoutMixin, DetailsStreamsMixin, DetailsStreamFetchMixin, DetailsStreamListMixin, Gtk.Overlay):
    def _pinned_stream(self):
        """The stream to keep on top of the list: a remembered working stream or
        one the user picked. An automatic pick made while streams were still
        arriving is not pinned, so it cannot stay above better-ranked streams
        (such as the opened catalog's own) that arrive later."""
        rem_st = getattr(self, 'remembered_working_stream', None)
        if not rem_st and getattr(self, '_user_explicitly_selected_stream', False):
            rem_st = getattr(self, 'selected_torrent', None)
        window = getattr(self, 'window', None)
        if not rem_st and window:
            rem_st = getattr(window, 'remembered_working_stream', None)
        return rem_st

    def __init__(self, movie, on_back, window=None):
        super().__init__()
        self._init_page_state(movie, on_back, window)
        self._build_backdrop_and_header(on_back)
        left_scroll = self._build_hero()
        self._build_credit_sections(left_scroll)
        self._build_sidebar_and_scrollbar(left_scroll)
        self._build_episodes_page()
        self._build_streams_page()
        self._arm_stream_gate()
        self._held_page_updates = []
        self.connect("map", lambda *_a: self._held_page_updates and GLib.idle_add(self._apply_held_page_updates))
        self.connect("map", lambda *_a: self._close_when_filtered())
        self._load_initial_details()

    def _collection_movie_data(self, episode_item, episode_num):
        """The movie item a collection entry opens as its own details page."""
        year_val = ""
        rel = episode_item.get("released") or episode_item.get("release_date")
        if rel:
            year_val = str(rel).split("-")[0].strip()

        item_m_id = episode_item.get("id") or episode_item.get("imdb_id")
        if item_m_id and str(item_m_id).isdigit():
            item_m_id = f"tmdb:{item_m_id}"
        item_imdb_id = episode_item.get("imdb_id") or (item_m_id if str(item_m_id).startswith("tt") else None)
        item_title = episode_item.get("title") or episode_item.get("name") or _("Movie {n}").format(n=episode_num)
        item_thumb = episode_item.get("thumbnail") or episode_item.get("poster") or episode_item.get("medium_cover_image") or ""
        item_bg = episode_item.get("background") or episode_item.get("backdrop") or item_thumb

        item_desc = episode_item.get("overview") or episode_item.get("description") or ""
        rating_val = None
        if item_desc.startswith("[IMDB:") and "] " in item_desc:
            try:
                rating_val = item_desc.split("[IMDB: ")[1].split("⭐")[0].strip()
            except Exception:
                pass
            item_desc = item_desc.split("] ", 1)[1]

        best_id = item_imdb_id if (item_imdb_id and str(item_imdb_id).startswith("tt")) else item_m_id
        alias_ids = list(episode_item.get("alias_ids") or [])
        if item_imdb_id and item_imdb_id not in alias_ids:
            alias_ids.insert(0, item_imdb_id)
        if item_m_id and item_m_id not in alias_ids:
            alias_ids.append(item_m_id)

        movie_data = {
            "id": best_id,
            "imdb_id": item_imdb_id or best_id,
            "title": item_title,
            "name": item_title,
            "type": "movie",
            "year": year_val,
            "medium_cover_image": item_thumb,
            "poster": item_thumb,
            "background": item_bg,
            "description": item_desc,
            "overview": item_desc,
        }
        if rating_val:
            movie_data["imdbRating"] = rating_val
            movie_data["rating"] = rating_val
        elif episode_item.get("imdbRating") or episode_item.get("rating") or episode_item.get("vote_average"):
            r = str(episode_item.get("imdbRating") or episode_item.get("rating") or episode_item.get("vote_average"))
            movie_data["imdbRating"] = r
            movie_data["rating"] = r

        if alias_ids:
            movie_data["alias_ids"] = alias_ids
        return movie_data

    def _collection_queue(self):
        """Every movie of this collection, in order, as the items they open as."""
        videos = getattr(self, "current_episodes", None) or getattr(self, "videos", None) or []
        queue = []
        for i, v in enumerate(videos):
            if isinstance(v, dict):
                queue.append(self._collection_movie_data(v, v.get("episode", i + 1)))
        return queue

    @property
    def is_collection(self):
        mtype = getattr(self, "media_type", "")
        if mtype == "collections":
            return True
        stub = getattr(self, "movie_stub", {}) or {}
        item_id = str(stub.get("id", ""))
        if item_id.startswith("ctmdb.") or stub.get("type") == "collections" or stub.get("is_collection"):
            return True
        details = getattr(self, "movie_details", {}) or {}
        if isinstance(details, dict):
            det_id = str(details.get("id", ""))
            if det_id.startswith("ctmdb.") or details.get("type") == "collections" or details.get("is_collection"):
                return True
        return False

    def _is_placeholder_channel_video(self, videos, details=None):
        """The channel's only "video" is the S1E1 stand-in api synthesizes
        (id ``<item id>:1:1``), not a real video of the channel."""
        if not self.is_channel or not isinstance(videos, list) or len(videos) != 1:
            return False
        video = videos[0] if isinstance(videos[0], dict) else {}
        stub = getattr(self, "movie_stub", {}) or {}
        owners = {stub.get("id"), stub.get("imdb_id"), (details or {}).get("id")}
        return str(video.get("id") or "") in {f"{o}:1:1" for o in owners if o}

    @property
    def is_live(self):
        """A channel, radio station or live event: nothing to continue."""
        if not self.is_channel:
            return False
        details = getattr(self, "movie_details", None) or {}
        stub = getattr(self, "movie_stub", None) or {}
        videos = details.get("videos") or stub.get("videos") or []
        # The only "episode" of a channel is a stand-in for the channel.
        return len(videos) <= 1 and live_items.is_live({
            "type": self.media_type, "id": stub.get("id") or details.get("id"),
            "imdb_id": stub.get("imdb_id") or details.get("imdb_id")})

    @property
    def is_channel(self):
        mtype = str(getattr(self, "media_type", "")).lower()
        if getattr(self, "_live_channel_identity", False):
            return True
        if mtype in ("channel", "channels"):
            return True
        stub = getattr(self, "movie_stub", {}) or {}
        item_id = str(stub.get("id", ""))
        if item_id.startswith("yt_id:") or str(stub.get("type", "")).lower() in ("channel", "channels"):
            return True
        details = getattr(self, "movie_details", {}) or {}
        if isinstance(details, dict):
            det_id = str(details.get("id", ""))
            if det_id.startswith("yt_id:") or str(details.get("type", "")).lower() in ("channel", "channels"):
                return True

        # Some addon catalogs expose live events and channels as type="tv".
        # Treat explicit live markers as channels so they do not get episodic
        # S1:E1 labels and controls.
        if mtype == "tv":
            tv_items = (stub, details if isinstance(details, dict) else {})
            for item in tv_items:
                live_flag = item.get("is_live", item.get("live", item.get("isLive", False)))
                status = str(item.get("status") or item.get("live_status") or "").strip().lower()
                status = re.sub(r"^[^a-z]+", "", status)
                title = str(item.get("title") or item.get("name") or "").strip().lower()
                title = re.sub(r"^[^a-z0-9]+", "", title)
                if live_flag is True or str(live_flag).lower() in ("true", "yes", "1"):
                    return True
                if status.startswith("live") or status in ("ongoing", "in progress"):
                    return True
                if title.startswith(("live:", "live -", "live |")):
                    return True

                # IPTV catalog entries are sometimes represented as ordinary
                # `tv` metadata. Their card description/category is the stable
                # discriminator (metadata refresh can add videos and overwrite
                # the original catalog type).
                descriptive_fields = (
                    "description", "overview", "catalog", "catalog_name",
                    "catalog_title", "category", "genre", "source",
                    "source_name", "addon_name",
                )
                descriptor = " ".join(
                    str(item.get(field) or "").strip().lower()
                    for field in descriptive_fields
                )
                if re.search(r"\blive\s+(?:tv|channel|feed|stream)\b", descriptor):
                    self._live_channel_identity = True
                    return True
                if re.search(r"\b(?:iptv|live\s+channels?)\b", descriptor):
                    self._live_channel_identity = True
                    return True

            # Addon and IPTV channel catalogs commonly use `type="tv"` with
            # provider-specific IDs and no episode metadata. Keep recognized
            # series IDs and items with videos on the episodic path.
            has_videos = any(isinstance(item.get("videos"), list) and item.get("videos") for item in tv_items)
            if not has_videos and not item_id.startswith(("tt", "tmdb:", "imdb:", "tvdb:")):
                self._live_channel_identity = True
                return True
        return False

    def _is_current_details_page(self):
        if self._destroyed:
            return False
        if not self.window:
            return True
        try:
            current = self.window.details_box.get_first_child()
            return current is self
        except Exception:
            return False

    def _rearm_background_fetching(self, force=False):
        """Renew abort events tripped by navigation, playback or cancellation.

        A reused details page keeps the events that cancelled its previous
        requests, so later metadata/stream fetches are dropped before they can
        populate the page. `force` additionally discards bookkeeping left by a
        superseded request (manual reload).
        """
        if force or _is_event_set(getattr(self, "page_abort_event", None)):
            self.page_abort_event = threading.Event()
        if force or _is_event_set(getattr(self, "_trailer_fast_abort", None)):
            self._trailer_fast_abort = threading.Event()
        if force or _is_event_set(getattr(self, "_live_check_abort_event", None)):
            self._live_check_abort_event = threading.Event()
        if force or _is_event_set(getattr(self, "stream_abort_event", None)):
            abort_event = getattr(self, "stream_abort_event", None)
            if abort_event:
                abort_event.set()
            self.stream_abort_event = threading.Event()
            self._fetch_gen = getattr(self, "_fetch_gen", 0) + 1
            self._fetching_streams = False
            self._active_stream_force = False
            self._background_fetch = False
            self._pending_forced_stream_refresh = False
            self._last_fetch_key = None
            self._set_provider_spinner_active(False)

    # --- Compact streams summary --------------------------------------------

    # --- Stream filter dropdowns ------------------------------------------
    # The source toggles and quality toggles remain the state other code
    # reads and sets; the dropdowns are the visible controls.

    # --- Episode details in the hero (Stremio style) ------------------------

    def handle_addons_changed(self):
        """Drop provider-dependent state after the addon list/caches change."""
        play_waits = (getattr(self, "_auto_play_on_streams_loaded", False)
                      and getattr(self, "_fetching_streams", False))
        self._rearm_background_fetching(force=True)
        self.torrents = []
        self._last_torrents_hash = None
        self.current_t_list = []
        self.selected_torrent = None
        self._stream_item_key = None
        self._last_forced_stream_item_key = None
        self._last_forced_stream_refresh_at = 0
        self.update_provider_dropdown_model()
        self.update_quality_dropdown()
        self.update_sidebar_visibility()
        if play_waits:
            # The loading screen shows until this search ends, and it was just
            # cancelled: search the new sources.
            self.fetch_torrents_async(force=False)

    def _details_load_stopped(self, fetch_id):
        """Whether the details load ``fetch_id`` is no longer wanted: the page is
        gone, a newer load replaced it, or its title is filtered. Play and
        opening another page set ``page_abort_event`` too, but the user comes
        back to this page, so its details are still wanted then."""
        if self._destroyed or fetch_id != self._details_fetch_id:
            return True
        return bool(getattr(self, "_is_content_filtered", False)
                    and _is_event_set(getattr(self, "page_abort_event", None)))

    def _is_behind_another_page(self):
        stack = getattr(self.window, "main_stack", None) if self.window else None
        name = stack.get_visible_child_name() if stack is not None else None
        return isinstance(name, str) and name != "details"

    def _update_page_when_shown(self, update):
        """Run ``update`` now, or once the page is back on screen. Applied behind
        the player, details would start a stream search and could change the
        selected episode under the running playback."""
        if self._is_behind_another_page():
            self._held_page_updates.append(update)
        else:
            self._apply_held_page_updates()
            update()
        return False

    def _apply_held_page_updates(self):
        if self._destroyed or not self._held_page_updates or self._is_behind_another_page():
            return False
        # Leaving the page set its abort events.
        self._rearm_background_fetching()
        updates, self._held_page_updates = self._held_page_updates, []
        for update in updates:
            update()
        return False

    def _ask_for_cast_early(self):
        """Nothing saved for this title: when its id already names it, its
        cast is asked for next to the details. The answer goes to the request
        cache, where the cast lookup after the details finds it."""
        from . import database, hero_details, title_logos
        if self.is_channel or self.is_collection or database._is_testing():
            return
        tmdb_id, _kind = hero_details._tmdb_ref(self.movie_stub)
        c_id = f"tmdb:{tmdb_id}" if tmdb_id else title_logos._imdb_id(self.movie_stub)
        if not c_id:
            return
        from .tmdb_helper import fetch_credits_and_companies

        def work():
            try:
                fetch_credits_and_companies(c_id, self.media_type, title=self.movie_stub.get("title"))
            except Exception:
                pass  # asked again, and reported, with the details

        threading.Thread(target=work, daemon=True, name="EarlyCast").start()

    def load_details_async(self, force_refresh=False):
        candidate_ids = []
        if self.movie_stub.get("imdb_id"):
            candidate_ids.append(self.movie_stub["imdb_id"])
        if self.movie_stub.get("id"):
            candidate_ids.append(self.movie_stub["id"])
        for aid in (self.movie_stub.get("alias_ids") or []):
            if aid not in candidate_ids:
                candidate_ids.append(aid)
        item_id = candidate_ids if len(candidate_ids) > 1 else (candidate_ids[0] if candidate_ids else self.movie_stub.get("id"))
        existing_poster = self.movie_stub.get("medium_cover_image") or self.movie_stub.get("poster")
        self._details_fetch_id += 1
        fetch_id = self._details_fetch_id

        # Cancel any in-flight fast trailer fetch from a previous page
        if self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        self._trailer_fast_abort = threading.Event()
        fast_abort = self._trailer_fast_abort

        print(f"[CARD CLICK Step 6] load_details_async started (force_refresh={force_refresh}) for '{item_id}'")
        self._details_load_started = True

        # Step 1: Fetch Image & Metadata FIRST
        def fetch():
            if self._details_load_stopped(fetch_id):
                return
            from . import api
            if force_refresh:
                self._ask_for_cast_early()
            details = api.fetch_movie_details(
                item_id,
                self.media_type,
                title=getattr(self, "catalog_title", None) or self.movie_stub.get("title"),
                use_cache=not force_refresh,
                poster=existing_poster,
                prefer_tmdb=self.media_type in ("movie", "series", "anime"),
                expected_year=self.movie_stub.get("year"),
            )
            if self._details_load_stopped(fetch_id):
                return
            if details:
                if getattr(self, "catalog_title", None):
                    details.setdefault("catalog_title", self.catalog_title)
                # Retain any rich overview/rating from movie_stub if missing from fetched details
                if not details.get("description") or details.get("description") in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
                    stub_desc = self.movie_stub.get("description") or self.movie_stub.get("overview")
                    if stub_desc and stub_desc not in ("No synopsis available.", "Synopsis temporarily unavailable.", "HD"):
                        details["description"] = stub_desc
                if not details.get("imdbRating") and (self.movie_stub.get("imdbRating") or self.movie_stub.get("rating")):
                    details["imdbRating"] = self.movie_stub.get("imdbRating") or self.movie_stub.get("rating")

                poster = details.get("medium_cover_image")
                print(f"[CARD CLICK Step 7] api.fetch_movie_details completed. Poster URL: {poster}")
                def apply_details():
                    if self._is_current_details_page() and not self._details_load_stopped(fetch_id):
                        from . import database, api
                        if database.is_adult_content_hidden() and (api.is_adult_item(details) or api.is_adult_item(self.movie_stub) or api.is_content_filtered(details) or api.is_content_filtered(self.movie_stub)):
                            self._lockdown_filtered_content(badge=details.get("certification"))
                            return False
                        # Step 1 UI build (Metadata and Images displayed)
                        self.build_ui(details, is_refresh=True)
                        self._stream_gate_details_ready = True
                        self._maybe_open_stream_gate()
                        # Step 2: Now resolve trailer YouTube URL & direct stream
                        tr = api.extract_trailer_id(details) or (api.extract_trailer_id(self.movie_stub) if hasattr(self, "movie_stub") else None)
                        if tr:
                            self._apply_trailer_url(tr, fetch_id)
                        else:
                            trailer_lookup_id = item_id
                            if str(details.get("metadata_source", "")).lower() == "tmdb" and details.get("tmdb_id"):
                                trailer_lookup_id = f"tmdb:{details['tmdb_id']}"
                            # Play sets this load's own abort event; a page
                            # shown again has a new one.
                            self._start_fast_trailer_fetch(trailer_lookup_id, fetch_id, self._trailer_fast_abort)
                        # Step 3: Automatically fetch/revalidate streams for active movie or series episode
                        # The streams panel is always the stack's page now, so
                        # only the user's episode pick decides for series.
                        if self.media_type not in ["series", "anime", "tv"] or getattr(self, '_user_navigated_to_streams', False):
                            print(
                                f"[STREAM DEBUG] details refresh triggers stream lookup media={self.media_type!r} "
                                f"user_navigated={getattr(self, '_user_navigated_to_streams', False)}"
                            )
                            self.fetch_torrents_async(force=False)
                        else:
                            print(
                                f"[STREAM DEBUG] details refresh does not trigger stream lookup media={self.media_type!r} "
                                f"user_navigated={getattr(self, '_user_navigated_to_streams', False)}"
                            )
                    return False
                GLib.idle_add(self._update_page_when_shown, apply_details)

                # Fetch TMDB credits (Cast & Crew) and Production / Networks
                def fetch_credits():
                    if self._details_load_stopped(fetch_id):
                        return
                    try:
                        from .tmdb_helper import fetch_credits_and_companies
                        c_id = details.get("id") or item_id
                        c_media = self.media_type
                        if str(details.get("metadata_source", "")).lower() == "tmdb" and details.get("tmdb_id"):
                            c_id = f"tmdb:{details['tmdb_id']}"
                            c_media = "series" if self._tmdb_kind(details) == "tv" else "movie"
                        elif not str(c_id).startswith("tt"):
                            # Provider ids (sitename:...) resolve best through their IMDb alias.
                            c_id = next((str(i) for i in (details.get("imdb_id"), *(self.movie_stub.get("alias_ids") or []))
                                         if i and str(i).startswith("tt")), c_id)
                        c_title = details.get("title") or self.movie_stub.get("title")
                        cc = fetch_credits_and_companies(c_id, c_media, title=c_title)
                        if self._details_load_stopped(fetch_id):
                            return
                        cc = cc or {}
                        if str(details.get("rating_source") or ("TMDB" if str(details.get("metadata_source", "")).lower() == "tmdb" else "IMDb")) == "TMDB":
                            # TMDB metadata carries no IMDb rating; Cinemeta does.
                            tt_id = next((str(i) for i in (details.get("imdb_id"), details.get("id"), *(self.movie_stub.get("alias_ids") or []))
                                          if i and str(i).startswith("tt")), None)
                            if tt_id:
                                from . import api as _api
                                kind = "series" if self.media_type in ("series", "anime", "tv") else "movie"
                                meta = _api._get_cached_request(
                                    f"https://v3-cinemeta.strem.io/meta/{kind}/{tt_id.split(':')[0]}.json", max_age_hours=24, timeout=5.0)
                                rating = ((meta or {}).get("meta") or {}).get("imdbRating")
                                if rating:
                                    cc["imdb_rating"] = rating
                        if not cc.get("logo"):
                            # Stremio's artwork service when TMDB has no logo.
                            tt = next((str(i) for i in (details.get("imdb_id"), details.get("id"), *(self.movie_stub.get("alias_ids") or []))
                                       if i and str(i).startswith("tt")), None)
                            if tt and not details.get("logo"):
                                cc["logo"] = f"https://images.metahub.space/logo/medium/{tt.split(':')[0]}/img"
                        if cc and (cc.get("cast") or cc.get("crew") or cc.get("production_companies") or cc.get("networks")
                                   or cc.get("logo") or cc.get("recommendations") or cc.get("tmdb_rating") or cc.get("imdb_rating")):
                            details["credits_data"] = cc
                            def apply_credits():
                                if self._is_current_details_page() and not self._details_load_stopped(fetch_id):
                                    self.render_cast_and_production(cc)
                                    self._apply_tmdb_extras(cc)
                                return False
                            GLib.idle_add(self._update_page_when_shown, apply_credits)
                    except Exception as e:
                        print(f"[CREDITS] Failed to fetch credits: {e}")
                    finally:
                        # Queued after apply_credits: the cast is on the page first.
                        GLib.idle_add(self._on_stream_gate_credits_done, fetch_id)

                threading.Thread(target=fetch_credits, daemon=True).start()
            else:
                print(f"[CARD CLICK Step 7 WARNING] api.fetch_movie_details returned None for '{item_id}'")
                GLib.idle_add(lambda: self._open_stream_gate("no details") and False)
                from . import database, api
                is_safe_blocked = database.is_adult_content_hidden() and (api.is_adult_item(self.movie_stub) or api.is_content_filtered({"id": item_id}))
                def try_fast_trailer():
                    if fetch_id == self._details_fetch_id and self._is_current_details_page():
                        if is_safe_blocked:
                            self._lockdown_filtered_content()
                        else:
                            self._start_fast_trailer_fetch(item_id, fetch_id, fast_abort)
                    return False
                GLib.idle_add(try_fast_trailer)

        threading.Thread(target=fetch, daemon=True).start()

    def _lockdown_filtered_content(self, badge=None):
        self._is_content_filtered = True
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()
        # A stream search started from the card (before details showed the
        # title is filtered) listens on its own event; stop it too.
        stream_abort = getattr(self, "stream_abort_event", None)
        if stream_abort is not None:
            stream_abort.set()
        self._fetching_streams = False
        # The card that opened this page passed the filters only because it
        # had no rating yet; hide it (and copies in other rows) right away.
        try:
            from .movie_widget import hide_cards_for_item
            hide_cards_for_item(getattr(self, "window", None), self.movie_stub)
        except Exception as e:
            print(f"[SAFE SEARCH] hiding filtered cards failed: {e}")
        self.torrents = []
        self._last_torrents_hash = None
        self.current_t_list = []
        self.selected_torrent = None
        if hasattr(self, "continue_btn") and self.continue_btn:
            self.continue_btn.set_visible(False)
            self.continue_btn.set_sensitive(False)
        self._set_restart_visible(False)
        if hasattr(self, "trailer_btn") and self.trailer_btn:
            self.trailer_btn.set_visible(False)
            self.trailer_btn.set_sensitive(False)
        if hasattr(self, "play_next_check") and self.play_next_check:
            self.play_next_check.set_visible(False)
        if hasattr(self, "season_nav_box") and self.season_nav_box:
            self.season_nav_box.set_visible(False)
        if hasattr(self, "backdrop_pic") and self.backdrop_pic:
            self.backdrop_pic.set_visible(False)
        if hasattr(self, "title_label") and self.title_label:
            self.title_label.set_text(_("This title is not available"))
            self.title_label.set_tooltip_text(None)  # never the filtered title's name
        # The notice replaces the fact lines; they stay hidden (also when the
        # series view comes back) and are no longer refilled.
        if hasattr(self, "hero_facts") and self.hero_facts:
            self.hero_facts._series_had_content = False
            self.hero_facts.set_visible(False)
        if hasattr(self, "desc_label") and self.desc_label:
            self.desc_label.set_text("")
        if hasattr(self, "meta_label") and self.meta_label:
            self.meta_label.set_text("")
        if hasattr(self, "streams_list_box") and self.streams_list_box:
            self.render_streams_list()
        self._close_when_filtered()

    def _is_title_filtered(self):
        """Whether the filters in use now hide this page's title."""
        from . import api, database
        return database.is_adult_content_hidden() and any(
            api.is_adult_item(it) or api.is_content_filtered(it)
            for it in (self.movie_stub, getattr(self, "movie_details", None) or {}))

    def _close_when_filtered(self):
        """Leave a filtered title's page; one behind another page closes when
        it would show again. On idle: the page may still be being built."""
        if getattr(self, "_is_content_filtered", False) and self.window is not None:
            GLib.idle_add(self.window._close_filtered_details_page, self)

    def _match_route(self, details):
        """The plugin card id whose title the user may correct, or None."""
        from . import api
        ids = (details.get("custom_plugin_route_id"), self.movie_stub.get("id"), details.get("id"))
        return next((str(i) for i in ids if api.is_custom_plugin_route_id(i)), None)

    def _update_match_button(self, details):
        """"Wrong title?" for a plugin's card. Not in Kids Safe Mode or with
        R-rated titles hidden: another title's rating would show a hidden one."""
        from . import database, title_identity
        allowed = not (database.is_kids_safe_mode() or database.is_restricted_content_hidden())
        self.match_btn.set_visible(bool(allowed and self.window is not None and not self.is_channel
                                        and self._match_route(details)))
        from .addon_posts import owner_addon
        self.posts_btn.set_visible(bool(allowed and self.window is not None and not self.is_channel
                                        and owner_addon(self._match_route(details) or "")))
        if details.get("match_source") == title_identity.UNCLEAR:
            # Several titles fit: say so on the button.
            self.match_btn.remove_css_class("circular")
            self.match_btn.add_css_class("pill")
            self.match_btn.set_label(_("Which title is this?"))

    def _on_wrong_title_clicked(self, _btn):
        from .title_identity_dialog import TitleMatchDialog
        details = getattr(self, "movie_details", None) or {}
        route = self._match_route(details)
        if route:
            name = details.get("title") or self.movie_stub.get("title") or self.movie_stub.get("name")
            TitleMatchDialog(route, name, lambda: self.window._reopen_details_as(self, route),
                             backdrop=self.backdrop_pic).present(self.window)

    def _on_posts_clicked(self, _btn):
        from .addon_posts import AddonPostsDialog
        details = getattr(self, "movie_details", None) or {}
        route = self._match_route(details)
        if route:
            name = details.get("title") or self.movie_stub.get("title") or self.movie_stub.get("name")
            AddonPostsDialog(route, name, self.window._on_movie_clicked,
                             backdrop=self.backdrop_pic).present(self.window)

    def build_ui(self, details, is_refresh=False):
        if not details: return
        self.movie_details = details
        from . import database, api
        if database.is_adult_content_hidden() and (api.is_adult_item(details) or api.is_adult_item(self.movie_stub) or api.is_content_filtered(details) or api.is_content_filtered(self.movie_stub)):
            self._lockdown_filtered_content(badge=details.get("certification"))
            return
        if details.get("type"):
            self.media_type = details["type"]
        resolved_id = details.get("id") or details.get("imdb_id")
        if resolved_id and str(resolved_id).startswith("tt"):
            self.movie_stub["imdb_id"] = resolved_id
            alias_ids = self.movie_stub.get("alias_ids") or []
            if isinstance(alias_ids, list):
                if resolved_id not in alias_ids:
                    alias_ids.insert(0, resolved_id)
                self.movie_stub["alias_ids"] = alias_ids
        item_id = details.get("id") or self.movie_stub.get("id")
        print(f"[CARD CLICK Step 8] build_ui() running for '{item_id}'")
        if details.get("videos"):
            self.videos = details.get("videos")
        from . import database

        self._check_hero_art(details)
        if details.get("background"):
            self._wanted_backdrop_url = details.get("background")
            if not self._keeps_hero("backdrop"):
                self._load_backdrop(details.get("background"))
            
        cover = self.movie_stub.get("medium_cover_image") or self.movie_stub.get("poster")
        if not cover:
            from . import database
            cached = database.get_cached_metadata(self.movie_stub.get("id"))
            if cached and cached.get("medium_cover_image"):
                cover = cached["medium_cover_image"]
        if not cover:
            cover = details.get("medium_cover_image")
            
        print(f"[CARD CLICK Step 8a] Cover resolved to: '{cover}'")
            
        if cover:
            details["medium_cover_image"] = cover
        else:
            print(f"[CARD CLICK Step 8c] Cover is empty. Triggering fetch_fallback_poster.")
            from .movie_widget import fetch_fallback_poster
            fetch_fallback_poster(details.get("id") or self.movie_stub.get("id"), self.media_type, self.poster, details.get("title") or self.movie_stub.get("title"), width=360, height=540, is_priority=True)
            
        d_title = details.get("title", "")
        from .stream_matching import display_title
        self.title_label.set_text(display_title({**details, "type": self.media_type}))
        # Held to two lines: the full title is in the tooltip.
        self.title_label.set_tooltip_text(d_title or None)

        # Disconnect any previously connected signal handlers before reconnecting
        # to avoid duplicate callbacks when build_ui() is called a second time.
        for attr in ('_copy_btn_hid', '_g_btn_hid', '_imdb_btn_hid',
                     '_fav_btn_hid', '_seen_btn_hid', '_trailer_btn_hid',
                     '_continue_btn_hid', '_ep_dropdown_hid', '_season_dropdown_hid', '_tmdb_btn_hid'):
            hid = getattr(self, attr, None)
            if hid:
                try:
                    btn_map = {
                        '_copy_btn_hid': self.copy_btn,
                        '_g_btn_hid': self.g_btn,
                        '_imdb_btn_hid': self.imdb_btn,
                        '_fav_btn_hid': self.detail_fav_btn,
                        '_seen_btn_hid': self.detail_seen_btn,
                        '_trailer_btn_hid': self.trailer_btn,
                        '_continue_btn_hid': self.continue_btn,
                        '_ep_dropdown_hid': self.episode_dropdown,
                        '_season_dropdown_hid': self.season_dropdown,
                        '_tmdb_btn_hid': self.tmdb_btn,
                    }[attr]
                    btn_map.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, None)

        def on_copy_clicked(btn):
            try:
                clipboard = Gdk.Display.get_default().get_clipboard()
                clipboard.set(details.get("title", ""))
            except Exception as e:
                print(f"Failed to copy to clipboard: {e}")
        self._copy_btn_hid = self.copy_btn.connect("clicked", on_copy_clicked)
        
        def on_g_clicked(btn):
            import urllib.parse
            title = details.get("title", "")
            year = details.get("year", "")
            query = f'"{title}" {year} watch online stream' if year else f'"{title}" watch online stream'
            open_uri(f"https://www.google.com/search?q={urllib.parse.quote(query)}", self.window)
        self._g_btn_hid = self.g_btn.connect("clicked", on_g_clicked)
        self._update_share_menu(details)
        self._update_match_button(details)
        
        meta_parts = []
        if details.get("year"):
            meta_parts.append(str(details.get("year")))
        if details.get("certification"):
            meta_parts.append(str(details.get("certification")))
        if details.get("runtime"):
            meta_parts.append(str(details.get("runtime")))
        lang = details.get("language")
        if lang and str(lang).strip().lower() != "english":
            meta_parts.append(i18n.known_name(str(lang).strip()))
        self.meta_label.set_text("  ·  ".join(meta_parts))

        genres = details.get("genre") or details.get("genres") or []
        if isinstance(genres, str):
            genres = [g for g in re.split(r"\s*,\s*", genres) if g]
        genres = [str(g).strip() for g in genres if g and str(g).strip()]
        self.genre_label.set_text(" • ".join(i18n.genre_names(genres[:4])))
        self.genre_label.set_visible(bool(genres))

        # IMDb and TMDB badges. With TMDB metadata, imdbRating holds TMDB's
        # vote average, so it is shown as TMDB, never labelled IMDb.
        imdb_id = next((str(i) for i in (details.get("imdb_id"), details.get("id"), self.movie_stub.get("imdb_id"),
                                          *(self.movie_stub.get("alias_ids") or [])) if i and str(i).startswith("tt")), None)
        tmdb_id = details.get("tmdb_id")
        tmdb_metadata = str(details.get("metadata_source", "")).lower() == "tmdb" and bool(tmdb_id)
        rating_source = details.get("rating_source") or ("TMDB" if tmdb_metadata else "IMDb")
        raw_rating = details.get("imdbRating") or details.get("rating") or details.get("vote_average") or ""
        imdb_rating = None if rating_source == "TMDB" else raw_rating
        tmdb_rating = details.get("tmdb_rating") or (raw_rating if rating_source == "TMDB" else None)
        tmdb_kind = self._tmdb_kind(details)
        self._set_rating_badge(self.imdb_btn, self.imdb_value_label, imdb_rating,
                               f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None, "_imdb_btn_hid")
        self._set_rating_badge(self.tmdb_btn, self.tmdb_value_label, tmdb_rating,
                               f"https://www.themoviedb.org/{tmdb_kind}/{tmdb_id}" if tmdb_id else None, "_tmdb_btn_hid")
        self._rating_links = {
            "IMDb": f"https://www.imdb.com/title/{imdb_id.split(':')[0]}/" if imdb_id else None,
            "TMDB": f"https://www.themoviedb.org/{tmdb_kind}/{tmdb_id}" if tmdb_id else None,
        }
        # Replaced, not merged: a rating these details no longer carry (say
        # a card's TMDB score first taken for IMDb's) must not linger.
        from .home_hero import rating_text
        self._page_ratings = {k: v for k, v in (("imdb_rating", rating_text(imdb_rating)),
                                                ("tmdb_rating", rating_text(tmdb_rating))) if v}
        self._refresh_hero_facts(details)

        if details.get("logo"):
            self._set_title_logo(details.get("logo"))
            
        cat_name = details.get("catalog_name") or self.movie_stub.get("catalog_name")
        addon_name = details.get("addon_name") or self.movie_stub.get("addon_name")
        if not addon_name:
            m_url = details.get("manifest_url") or self.movie_stub.get("manifest_url")
            if m_url:
                for a in database.get_addons():
                    if a.get("manifest_url") == m_url:
                        addon_name = a.get("name")
                        break

        if hasattr(self, "catalog_source_label"):
            if addon_name and cat_name:
                self.catalog_source_label.set_text(_("📦 Catalog: {addon} · {catalog}").format(addon=addon_name, catalog=cat_name))
                self.catalog_source_label.set_visible(True)
            elif addon_name:
                self.catalog_source_label.set_text(_("📦 Addon: {addon}").format(addon=addon_name))
                self.catalog_source_label.set_visible(True)
            elif cat_name:
                self.catalog_source_label.set_text(_("📦 Catalog: {catalog}").format(catalog=cat_name))
                self.catalog_source_label.set_visible(True)
            else:
                self.catalog_source_label.set_visible(False)

        if self.ep_info_box.get_visible():
            for w in self._series_info_widgets:
                w.set_visible(False)

        new_desc = str(details.get("description") or details.get("overview") or "").strip()
        current_desc = self.desc_label.get_text().strip() if hasattr(self, "desc_label") and self.desc_label else ""
        if not current_desc or current_desc in (
                _("Loading..."), _("No synopsis available."), _("Synopsis temporarily unavailable."), "HD"):
            self.desc_label.set_text(i18n.known_name(new_desc))
        elif new_desc and (not current_desc or (len(current_desc) < 30 and len(new_desc) > len(current_desc))):
            self.desc_label.set_text(i18n.known_name(new_desc))
        
        cast_str = ", ".join(details.get("cast", []))
        if cast_str and not self.cast_section_box.get_visible():
            self.cast_label.set_text(_("Cast: {cast}").format(cast=cast_str))
            # Not in the layout: it appeared, then vanished when the cast row
            # loaded, shifting everything below it.
            self.cast_label.set_visible(False)
        else:
            self.cast_label.set_visible(False)

        self._queue_hero_fit()
        if details.get("credits_data"):
            self.render_cast_and_production(details["credits_data"])
            self._apply_tmdb_extras(details["credits_data"])
            
        if database.is_favorite(details):
            self.detail_fav_btn.set_icon_name("starred-symbolic")
            self.detail_fav_btn.set_tooltip_text(_("Remove from Favorites"))
        else:
            self.detail_fav_btn.set_icon_name("non-starred-symbolic")
            self.detail_fav_btn.set_tooltip_text(_("Add to Favorites"))
        self._fav_btn_hid = self.detail_fav_btn.connect("clicked", lambda x: self.toggle_favorite(details))

        if database.is_watched(details):
            self.detail_seen_btn.set_icon_name("eye-open-negative-filled-symbolic")
            self.detail_seen_btn.set_tooltip_text(_("Marked as Seen"))
        else:
            self.detail_seen_btn.set_icon_name("eye-closed-symbolic")
            self.detail_seen_btn.set_tooltip_text(_("Mark as Seen"))
        self._seen_btn_hid = self.detail_seen_btn.connect("clicked", lambda x: self.toggle_watched(details))

        self.update_continue_btn(details)

        from . import api
        trailer_url = api.extract_trailer_id(details) or (api.extract_trailer_id(self.movie_stub) if hasattr(self, "movie_stub") else None)
        if trailer_url and not self.is_channel:
            self._apply_trailer_url(trailer_url, self._details_fetch_id)
        elif not getattr(self, "trailer_url", None) or self.is_channel:
            self.trailer_url = None
            self.reset_trailer_btn_ui()
            self.trailer_btn.set_sensitive(False)
        if hasattr(self, 'trailer_btn'):
            self.trailer_btn.set_visible(not self.is_channel)

        if hasattr(self, 'play_next_check'):
            has_multiple_eps = self.media_type in ["series", "anime", "channel"] or self.is_channel or (bool(details.get("videos")) and len(details.get("videos", [])) > 1)
            self.play_next_check.set_visible(has_multiple_eps)
            if self.is_channel:
                self.play_next_check.set_label(_("Play Next Video"))
            elif self.media_type not in ["series", "anime"] and has_multiple_eps:
                self.play_next_check.set_label(_("Play Next Movie"))
            else:
                self.play_next_check.set_label(_("Play Next Ep"))
        
        if details.get("videos") and len(details.get("videos", [])) > 0:
            videos = details.get("videos")
            self.videos = videos
            has_multiple = len(videos) > 1 or self.media_type in ["series", "anime", "channel"] or self.is_channel or self.is_collection
            # A live TV channel has no videos of its own; api adds a
            # placeholder S1E1 for every "tv" item. Its card opens the
            # channel's links, like an episode, instead of auto-playing one.
            self._channel_card_opens_streams = self._is_placeholder_channel_video(videos, details)

            self.stream_back_btn.set_visible(has_multiple)
            if self.is_channel:
                self.stream_back_btn.set_tooltip_text(_("Back to videos"))
            elif self.media_type in ["series", "anime"]:
                self.stream_back_btn.set_tooltip_text(_("Back to episodes"))
            else:
                self.stream_back_btn.set_tooltip_text(_("Back to movies"))
            if has_multiple and not getattr(self, '_user_navigated_to_streams', False):
                self.sidebar_stack.set_visible_child_name("episodes")
            else:
                self.sidebar_stack.set_visible_child_name("streams")
            self.update_sidebar_visibility()

            if hasattr(self, 'ep_search_entry'):
                if self.is_channel:
                    self.ep_search_entry.set_placeholder_text(_("Search videos..."))
                elif self.media_type in ["series", "anime"]:
                    self.ep_search_entry.set_placeholder_text(_("search videos"))
                else:
                    self.ep_search_entry.set_placeholder_text(_("Search movies in collection..."))

            if hasattr(self, 'row2_box'):
                self.row2_box.set_visible(True)

            seasons = sorted(list(set([
                v.get("season") if v.get("season") is not None else 1
                for v in videos
            ])))
            if not seasons:
                seasons = [1]
            self.seasons = seasons

            is_episodic = not self.is_channel and (len(self.seasons) > 1 or self.media_type in ["series", "anime"])
            show_seasons = is_episodic and len(self.seasons) > 1
            if hasattr(self, 'season_download_btn'):
                self.season_download_btn.set_visible(
                    not self.is_channel and not self.is_collection
                    and self.media_type in ("series", "anime", "tv"))
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(show_seasons)
            if hasattr(self, 'season_single_label'):
                only = self.seasons[0] if self.seasons else 1
                self.season_single_label.set_text((_("Specials") if only == 0 else _("Season {n}").format(n=only)).upper())
                self.season_single_label.set_visible(is_episodic and not show_seasons)
            self.season_dropdown.set_model(Gtk.StringList.new([_("Specials") if s == 0 else _("Season {n}").format(n=s) for s in self.seasons]))
            self.season_dropdown.set_visible(show_seasons)
            
            self._ignore_dropdown_changes = False
            item_id = self.movie_stub.get("id")
            from . import database

            # Restore only a real playback position. `last_s_*` and
            # `last_ep_*` were historically updated by dropdown changes, so
            # those settings alone cannot distinguish playback from browsing.
            resume_ids = list(dict.fromkeys(
                str(value) for value in (
                    list(self.movie_stub.get("alias_ids") or [])
                    + [self.movie_stub.get("imdb_id"), item_id]
                ) if value
            ))
            explicit_s = self.movie_stub.get("season")
            explicit_ep = self.movie_stub.get("episode")
            if explicit_s is not None and explicit_ep is not None and not getattr(self, "_user_selected_episode", False):
                self.selected_season = explicit_s
                self.selected_episode = explicit_ep
                self._preferred_series_season = explicit_s
                self._preferred_series_episode = explicit_ep
                print(f"[SERIES DEBUG] restoring explicit season/episode S{explicit_s}E{explicit_ep} for {resume_ids[0] if resume_ids else item_id}")
            else:
                resume_item = (
                    None if getattr(self, "_user_selected_episode", False)
                    else database.get_continue_watching_item(resume_ids)
                )
                if resume_item:
                    resume_season = resume_item.get("season")
                    resume_episode = resume_item.get("episode")
                    resume_position = float(resume_item.get("position") or 0)
                    is_cw = any(
                        database._continue_watching_item_ids(cw).intersection(resume_ids)
                        for cw in database.get_continue_watching()
                    )
                    if resume_season is not None and resume_episode is not None and (
                        # Restore genuine playback position (> 5s) or explicit Continue Watching row (e.g. advanced next ep)
                        resume_position > 5.0 or is_cw
                    ):
                        self.selected_season = resume_season
                        self.selected_episode = resume_episode
                        self._preferred_series_season = resume_season
                        self._preferred_series_episode = resume_episode
                        print(f"[SERIES DEBUG] restoring playback position S{resume_season}E{resume_episode} for {resume_ids[0] if resume_ids else item_id}")
                    else:
                        print(f"[SERIES DEBUG] ignoring Continue Watching entry without playback evidence for {resume_ids[0] if resume_ids else item_id}")
            if not hasattr(self, "_preferred_series_season"):
                self._preferred_series_season = 1
                self._preferred_series_episode = None
            
            def on_episode_changed(dropdown, *args):
                if getattr(self, '_ignore_dropdown_changes', False): return
                idx = dropdown.get_selected()
                if idx == Gtk.INVALID_LIST_POSITION: return
                if hasattr(self, 'current_episodes') and idx < len(self.current_episodes):
                    self.selected_video = self.current_episodes[idx]
                    self.selected_episode = self.selected_video.get("episode")
                    self.movie_stub["episode"] = self.selected_episode
                    s_val = getattr(self, 'selected_season', 1)
                    self.movie_stub["season"] = s_val
                    if not getattr(self, "_building_series_dropdowns", False):
                        self._preferred_series_season = s_val
                        self._preferred_series_episode = self.selected_episode
                        self._user_selected_episode = True
                        self._user_explicitly_selected_stream = False
                    primary_id = (self.movie_stub.get("alias_ids") or [self.movie_stub.get("id") or self.movie_stub.get("imdb_id")])[0]
                    self.remembered_working_stream = database.get_working_stream(primary_id, getattr(self, 'selected_season', None), self.selected_episode)
                    if self.remembered_working_stream:
                        self.selected_torrent = self.remembered_working_stream
                    else:
                        self.selected_torrent = None
                    if hasattr(self, 'stream_ep_title_label'):
                        ep_title = self.selected_video.get("title") or self.selected_video.get("name") or (_("Video {n}").format(n=self.selected_episode) if self.is_channel else _("Episode {n}").format(n=self.selected_episode))
                        if self.is_channel:
                            self.stream_ep_title_label.set_text(f"▶ {ep_title}")
                        elif self.media_type in ["series", "anime", "tv"]:
                            self.stream_ep_title_label.set_text(f"S{s_val} E{self.selected_episode} · {ep_title}")
                        else:
                            self.stream_ep_title_label.set_text(f"▶ {ep_title}")
                        self.stream_ep_title_label.set_visible(True)
                    self.update_continue_btn()
                    if not getattr(self, "_suppress_stream_reload", False):
                        self._fetch_streams_after_episode_list()
                    self.render_episodes_list()
                
            self._on_episode_dropdown_changed = on_episode_changed
            self._ep_dropdown_hid = self.episode_dropdown.connect("notify::selected", on_episode_changed)
            
            def on_season_changed(dropdown, *args):
                if getattr(self, '_ignore_dropdown_changes', False): return
                idx = dropdown.get_selected()
                if idx == Gtk.INVALID_LIST_POSITION: return
                if idx >= len(self.seasons): return
                s = self.seasons[idx]
                if not getattr(self, "_building_series_dropdowns", False):
                    self._preferred_series_season = s
                    self._preferred_series_episode = None
                    self._user_selected_episode = True
                self.selected_season = s
                self.movie_stub["season"] = s
                eps = [v for v in self.videos if (v.get("season") if v.get("season") is not None else 1) == s]
                if self.is_channel:
                    unique_eps = []
                    seen_ids = set()
                    for ep_idx_val, e in enumerate(eps):
                        eid = e.get("id") or str(ep_idx_val)
                        if eid not in seen_ids:
                            seen_ids.add(eid)
                            unique_eps.append(e)
                    if any(e.get("released") or e.get("publishedAt") for e in unique_eps):
                        unique_eps.sort(key=lambda x: str(x.get("released") or x.get("publishedAt") or ""), reverse=True)
                    else:
                        unique_eps.reverse()
                    self.current_episodes = unique_eps
                else:
                    unique_eps = []
                    seen_eps = set()
                    for e in eps:
                        ep_num = e.get("episode") if e.get("episode") is not None else 0
                        if ep_num not in seen_eps:
                            seen_eps.add(ep_num)
                            unique_eps.append(e)
                    unique_eps.sort(key=lambda x: (x.get("episode") if x.get("episode") is not None else 0))
                    self.current_episodes = unique_eps
                
                if self.is_channel:
                    ep_strings = [e.get('title') or e.get('name') or _("Video {n}").format(n=idx+1) for idx, e in enumerate(unique_eps)]
                elif self.media_type in ["series", "anime", "tv"]:
                    ep_strings = [_("Ep {n}: {title}").format(n=e.get('episode') if e.get('episode') is not None else idx+1, title=i18n.episode_title(e.get('title') or e.get('name', ''))) for idx, e in enumerate(unique_eps)]
                else:
                    ep_strings = [f"{e.get('episode', idx+1)}. {e.get('title') or e.get('name', '')}" for idx, e in enumerate(unique_eps)]
                
                self._ignore_dropdown_changes = True
                try:
                    self.episode_dropdown.set_model(Gtk.StringList.new(ep_strings))
                    ep_nums = [e.get('episode') if e.get('episode') is not None else (idx + 1) for idx, e in enumerate(unique_eps)]
                    
                    if self.is_channel:
                        default_ep_idx = 0
                    else:
                        preferred_ep = (
                            getattr(self, "_preferred_series_episode", None)
                            if getattr(self, "_preferred_series_season", None) == s
                            else None
                        )
                        curr_ep = preferred_ep if preferred_ep is not None else getattr(self, "selected_episode", None)
                        if curr_ep is not None and curr_ep in ep_nums:
                            saved_ep = curr_ep
                        else:
                            saved_ep = None

                        if saved_ep in ep_nums:
                            default_ep_idx = ep_nums.index(saved_ep)
                        else:
                            default_ep_idx = ep_nums.index(1) if 1 in ep_nums else 0

                    chosen_ep = ep_nums[default_ep_idx] if default_ep_idx < len(ep_nums) else None
                    print(
                        f"[SERIES DEBUG] episode selection season={s} available={ep_nums!r} "
                        f"resume_episode={self.selected_episode!r} chosen={chosen_ep!r}"
                    )
                        
                    if default_ep_idx < len(ep_strings):
                        self.episode_dropdown.set_selected(default_ep_idx)
                finally:
                    self._ignore_dropdown_changes = False

                target_ep = ep_nums[default_ep_idx] if default_ep_idx < len(ep_nums) else None
                curr_ep_num = getattr(self, "selected_episode", None)
                if curr_ep_num is None or curr_ep_num != target_ep or getattr(self, 'selected_video', None) is None:
                    on_episode_changed(self.episode_dropdown)
                else:
                    if default_ep_idx < len(unique_eps):
                        self.selected_video = unique_eps[default_ep_idx]
                    self.update_continue_btn()
                    if not getattr(self, "_suppress_stream_reload", False):
                        self._fetch_streams_after_episode_list()
                    self.render_episodes_list()
                
            self._season_dropdown_hid = self.season_dropdown.connect("notify::selected", on_season_changed)
            
            if self.seasons:
                curr_s = getattr(self, "_preferred_series_season", None)
                if curr_s is not None and curr_s in self.seasons:
                    saved_s = curr_s
                else:
                    saved_s = None
                if saved_s in self.seasons:
                    default_s_idx = self.seasons.index(saved_s)
                else:
                    default_s_idx = self.seasons.index(1) if 1 in self.seasons else 0
                print(
                    f"[SERIES DEBUG] season selection available={self.seasons!r} "
                    f"resume_season={curr_s!r} chosen={self.seasons[default_s_idx]!r}"
                )
                self._ignore_dropdown_changes = True
                self.season_dropdown.set_selected(default_s_idx)
                self._ignore_dropdown_changes = False
                self._building_series_dropdowns = True
                try:
                    on_season_changed(self.season_dropdown)
                finally:
                    self._building_series_dropdowns = False
                # Play was clicked before the list existed: play now.
                self._play_pending_episode()
        elif self.media_type in ["series", "anime", "tv"] and not self.is_channel:
            self.sidebar_stack.set_visible_child_name("episodes")
            self.update_sidebar_visibility()
            self.stream_back_btn.set_visible(False)
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(False)
            if hasattr(self, 'row2_box'):
                self.row2_box.set_visible(False)
            while child := self.episodes_list_box.get_first_child():
                self.episodes_list_box.remove(child)
            loading_lbl = Gtk.Label(label=_("Loading episodes..."))
            loading_lbl.add_css_class("dim-label")
            loading_lbl.set_margin_top(24)
            self.episodes_list_box.append(loading_lbl)
        else:
            self.sidebar_stack.set_visible_child_name("streams")
            self.stream_back_btn.set_visible(False)
            if hasattr(self, 'season_nav_box'):
                self.season_nav_box.set_visible(False)
            if hasattr(self, 'row2_box'):
                self.row2_box.set_visible(False)
            self.update_sidebar_visibility()
            if self.sidebar_box.get_visible():
                self.fetch_torrents_async(force=False)

    # Width of the right panel (episodes / streams), including its margin.
    SIDEBAR_WIDTH = 454

    # --- fact lines under the title (home_hero.HeroFacts) -----------------------

    def destroy_page(self):
        self._destroyed = True
        self._cancel_stream_gate_timers()
        self._set_provider_spinner_active(False)
        if hasattr(self, 'page_abort_event') and self.page_abort_event:
            self.page_abort_event.set()
        if hasattr(self, 'stream_abort_event') and self.stream_abort_event:
            self.stream_abort_event.set()
        if hasattr(self, '_trailer_fast_abort') and self._trailer_fast_abort:
            self._trailer_fast_abort.set()
        if hasattr(self, '_live_check_abort_event') and self._live_check_abort_event:
            self._live_check_abort_event.set()


