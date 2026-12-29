# preferences_defaults.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Preferences rows for the behaviour defaults registered in ``app_prefs``.

``PreferencesDefaultsMixin`` is mixed into the ``Preferences`` dialog. It adds
generated rows to the groups declared in ``preferences.blp``, the reorderable
quality / addon / catalog lists, cache maintenance rows and a "Reset to
Defaults" button per page.
"""

import os
import re
import shutil
import threading
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk

from . import app_prefs
from .utils import logger

# Blueprint group id -> registry keys shown in it, in display order.
GROUP_KEYS = {
    "playback_group": ["resume_min_position_seconds", "player_content_advisory"],
    "streams_ranking_group": [
        "streams_disable_torrents",
        "stream_prefer_direct",
        "stream_healthy_seed_threshold",
        "stream_preferred_max_size_gb",
        "stream_sort_by_addon_priority",
    ],
    "streams_timeouts_group": [
        "streams_search_addon_catalogs",
        "streams_direct_for_torrent_catalogs",
        "stream_search_delay_seconds",
        "stream_tier_size",
        "stream_preferred_target",
        "stream_first_round_id_sets",
        "stream_first_round_catalog_sets",
        "stream_tier_mix_catalog",
        "stream_loading_timeout_seconds",
        "torrent_loading_timeout_seconds",
        "torrent_metadata_timeout_seconds",
        "torrent_buffer_stall_timeout_seconds",
    ],
    "subtitles_download_group": [
        "subtitles_enabled",
        "subtitles_auto_download",
        "subtitles_prefer_embedded",
        "subtitles_autosync",
        "subtitles_autosync_listen",
        "subtitles_download_count",
    ],
    "downloads_exit_group": [
        "torrent_exit_cleanup",
        "torrent_keep_days",
        "torrent_storage_limit",
        "torrent_storage_limit_percent",
        "torrent_storage_limit_gb",
        "torrent_keep_free_gb",
    ],
    "downloads_speed_group": [
        "streaming_download_limit_kbps",
        "season_parallel_downloads",
        "torrent_download_limit_kbps",
        "torrent_upload_limit_kbps",
        "torrent_background_limit_kbps",
    ],
    "downloads_network_group": [
        "torrent_connections_limit",
        "torrent_enable_dht",
        "torrent_enable_lsd",
        "torrent_enable_port_mapping",
    ],
    "downloads_startup_group": [
        "torrent_max_resumed_downloads",
        "torrent_max_seeding",
    ],
    "content_library_group": ["tmdb_watch_region", "history_limit", "discover_custom_plugin_catalogs"],
    "storage_cache_group": ["disk_cache_max_mb"],
}

# Page id -> (registry page, player/UI settings reset with it).
# Appearance keys that restyle existing cards in place vs. rebuild Home rows.
CARD_STYLE_KEYS = (
    "poster_card_auto", "poster_card_width",
    "poster_landscape", "continue_watching_landscape", "live_tv_landscape",
    "poster_hide_labels", "poster_hover_play", "poster_live_play", "poster_card_tooltips",
    "poster_title_image", "poster_text_title", "poster_title_only",
    "poster_labels_movie", "poster_labels_series", "poster_labels_anime", "poster_labels_live",
)
HOME_STRUCTURE_KEYS = ("home_show_catalog_type", "home_show_hero", "home_catalog_rows")
# Only Continue Watching changes: it is updated in place, no rebuild.
CONTINUE_WATCHING_KEYS = ("home_cw_rows", "home_cw_other_sources")
LIVE_HOME_KEYS = HOME_STRUCTURE_KEYS + CONTINUE_WATCHING_KEYS + CARD_STYLE_KEYS

PAGE_RESETS = {
    "general_page": ("general", [
        "open-new-windows", "save-video-position",
        "left-click", "right-click",
        "show-movies-button", "show-series-button", "show-anime-button",
    ]),
    "playback_page": ("playback", [
        "auto-play-next", "show-skip-segments", "thumbnail-preview",
        "normalize-volume", "volume-normalization", "stereo-effect", "hwdec",
    ]),
    "streams_page": ("streams", [
        "audio-languages", "stream-provider-timeout", "stream-provider-retries", "custom-plugin-timeout",
    ]),
    "subtitles_page": ("subtitles", [
        "subtitle-languages", "subtitle-color", "subtitle-font",
        "subtitle-scale", "subtitle-bg", "subtitle-bg-color",
    ]),
    "downloads_page": ("downloads", []),
    "appearance_page": ("appearance", []),
    "content_page": ("content", ["hide-adult-content", "hide-restricted-content", "kids-safe-mode", "adults-only-r", "adults-only-content", "adults-only-18"]),
    "addons_page": ("addons", []),
    "storage_page": ("storage", []),
}

QUALITY_LABELS = {
    "1080p": _("1080p (Full HD)"),
    "720p": _("720p (HD)"),
    "4K": _("4K (2160p)"),
    "More": _("Other (480p, SD, CAM…)"),
}

_REGION_RE = re.compile(r"^[A-Za-z]{2}$")


def _dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _empty_dir(path):
    if not path or not os.path.isdir(path):
        return
    for name in os.listdir(path):
        item = os.path.join(path, name)
        try:
            if os.path.isdir(item) and not os.path.islink(item):
                shutil.rmtree(item, ignore_errors=True)
            else:
                os.remove(item)
        except OSError:
            pass


def _move_buttons(on_up, on_down):
    box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
    up = Gtk.Button(icon_name="go-up-symbolic", tooltip_text=_("Move Up"), valign=Gtk.Align.CENTER)
    down = Gtk.Button(icon_name="go-down-symbolic", tooltip_text=_("Move Down"), valign=Gtk.Align.CENTER)
    for b in (up, down):
        b.add_css_class("flat")
        b.add_css_class("circular")
        box.append(b)
    up.connect("clicked", lambda *_a: on_up())
    down.connect("clicked", lambda *_a: on_down())
    return box, up, down


class _ReorderList:
    """A boxed Gtk.ListBox of rows with up/down buttons.

    ``items`` are ``(key, row)`` pairs; ``on_changed(keys)`` receives the new
    order after every move.
    """

    def __init__(self, on_changed):
        self.on_changed = on_changed
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("boxed-list")
        self.entries = []  # [(key, row, up_btn, down_btn)]

    def set_items(self, items):
        while (child := self.listbox.get_first_child()) is not None:
            self.listbox.remove(child)
        self.entries = []
        for key, row in items:
            entry = {"key": key, "row": row}
            box, up, down = _move_buttons(lambda e=entry: self._move(e, -1),
                                          lambda e=entry: self._move(e, 1))
            number = Gtk.Label(width_chars=3, xalign=1)
            number.add_css_class("dim-label")
            number.add_css_class("numeric")
            row.add_prefix(number)
            row.add_suffix(box)
            entry.update(up=up, down=down, number=number)
            self.entries.append(entry)
            self.listbox.append(row)
        self._update_buttons()

    def keys(self):
        return [e["key"] for e in self.entries]

    def _move(self, entry, delta):
        i = self.entries.index(entry)
        j = i + delta
        if not 0 <= j < len(self.entries):
            return
        self.entries[i], self.entries[j] = self.entries[j], self.entries[i]
        self.listbox.remove(entry["row"])
        self.listbox.insert(entry["row"], j)
        self._update_buttons()
        # Keep keyboard focus on the moved row's button, or its twin at an edge.
        btn = entry["up"] if delta < 0 else entry["down"]
        (btn if btn.get_sensitive() else (entry["down"] if delta < 0 else entry["up"])).grab_focus()
        self.on_changed(self.keys())

    def _update_buttons(self):
        last = len(self.entries) - 1
        for i, e in enumerate(self.entries):
            e["up"].set_sensitive(i > 0)
            e["down"].set_sensitive(i < last)
            e["number"].set_label(f"{i + 1}.")


class PreferencesDefaultsMixin:
    """Adds registry-driven rows to the Preferences dialog."""

    def _setup_defaults_prefs(self):
        # The Appearance page may already have registered rows and flags.
        self._pref_refreshers = getattr(self, "_pref_refreshers", {})
        self._pref_rows = getattr(self, "_pref_rows", {})
        self._pref_updating = False
        self._discover_dirty = getattr(self, "_discover_dirty", False)
        self._catalog_cache_dirty = getattr(self, "_catalog_cache_dirty", False)

        for group_id, keys in GROUP_KEYS.items():
            group = getattr(self, group_id, None)
            if group is None:
                continue
            for key in keys:
                row = self._make_pref_row(key)
                if row is not None:
                    group.add(row)
                    self._pref_rows[key] = row
        self._sync_dependent_pref_rows()

        self._build_quality_list()
        self.addon_priority_row.connect("activated", lambda *_a: self._open_addon_priority_page())
        self._add_provider_priority_row()
        self.catalog_order_row.connect("activated", lambda *_a: self._open_catalog_order_page())
        self._setup_cache_rows()

        for page_id, (page_name, gsettings_keys) in PAGE_RESETS.items():
            page = getattr(self, page_id, None)
            if page is None:
                continue
            group = Adw.PreferencesGroup()
            button = Adw.ButtonRow(title=_("Reset to Defaults"))
            button.add_css_class("destructive-action")
            button.connect("activated", lambda _b, p=page, n=page_name, g=gsettings_keys:
                           self._confirm_page_reset(p, n, g))
            group.add(button)
            page.add(group)

        self.connect("closed", self._on_defaults_dialog_closed)

    # --- generated rows ------------------------------------------------------

    def _make_pref_row(self, key):
        pref = app_prefs.PREFS[key]
        value = app_prefs.get(key)
        title_markup = GLib.markup_escape_text(pref.title or "")
        subtitle_markup = GLib.markup_escape_text(pref.subtitle or "") if pref.subtitle else ""

        if pref.kind == "bool":
            row = Adw.SwitchRow(title=title_markup, subtitle=subtitle_markup)
            row.set_active(value)
            row.connect("notify::active", lambda r, _p: self._on_pref_widget_changed(key, r.get_active()))
            self._pref_refreshers[key] = lambda v, r=row: r.set_active(v)
            return row

        if pref.kind in ("int", "float"):
            row = Adw.SpinRow.new_with_range(pref.minimum, pref.maximum, pref.step)
            row.set_title(title_markup)
            if subtitle_markup:
                row.set_subtitle(subtitle_markup)
            row.set_digits(pref.digits)
            row.set_value(value)
            cast = int if pref.kind == "int" else float
            row.connect("notify::value", lambda r, _p: self._on_pref_widget_changed(key, cast(round(r.get_value(), pref.digits))))
            self._pref_refreshers[key] = lambda v, r=row: r.set_value(v)
            return row

        if pref.kind == "choice":
            values = [c[0] for c in pref.choices]
            row = Adw.ComboRow(title=title_markup, subtitle=subtitle_markup)
            row.set_model(Gtk.StringList.new([c[1] for c in pref.choices]))
            row.set_selected(values.index(value) if value in values else 0)
            row.connect("notify::selected", lambda r, _p: self._on_pref_widget_changed(key, values[r.get_selected()]))
            self._pref_refreshers[key] = lambda v, r=row: r.set_selected(values.index(v) if v in values else 0)
            return row

        if pref.kind == "str":
            row = Adw.EntryRow(title=title_markup)
            if pref.subtitle:
                row.set_tooltip_text(pref.subtitle)
            row.set_show_apply_button(True)
            row.set_text(value)
            row.connect("apply", lambda r: self._on_str_pref_applied(key, r))
            self._pref_refreshers[key] = lambda v, r=row: r.set_text(v)
            return row

        return None

    def _on_str_pref_applied(self, key, row):
        text = row.get_text().strip()
        if key == "tmdb_watch_region":
            if not _REGION_RE.match(text):
                row.add_css_class("error")
                return
            text = text.upper()
            row.set_text(text)
        row.remove_css_class("error")
        self._on_pref_widget_changed(key, text)

    def _on_pref_widget_changed(self, key, value):
        if self._pref_updating or app_prefs.get(key) == value:
            return
        app_prefs.set(key, value)
        self._apply_pref_side_effects(key)

    def _sync_dependent_pref_rows(self):
        """Rows that only matter for another setting's current value."""
        rows = getattr(self, "_pref_rows", {})
        mode = app_prefs.get("torrent_storage_limit")
        if "torrent_storage_limit_percent" in rows:
            rows["torrent_storage_limit_percent"].set_visible(mode == app_prefs.STORAGE_LIMIT_PERCENT)
        if "torrent_storage_limit_gb" in rows:
            rows["torrent_storage_limit_gb"].set_visible(mode == app_prefs.STORAGE_LIMIT_SIZE)
        subtitles_on = bool(app_prefs.get("subtitles_enabled"))
        for key in ("subtitles_auto_download", "subtitles_prefer_embedded", "subtitles_autosync",
                    "subtitles_autosync_listen", "subtitles_download_count"):
            if key in rows:
                rows[key].set_sensitive(subtitles_on)

    def _apply_pref_side_effects(self, key):
        if key in ("torrent_storage_limit", "subtitles_enabled"):
            self._sync_dependent_pref_rows()
        if key == "disk_cache_max_mb":
            try:
                from . import api
                api.apply_disk_cache_limit()
            except Exception as e:
                logger.warning(f"Could not apply disk cache limit: {e}")
        elif key in ("tmdb_watch_region", "discover_custom_plugin_catalogs"):
            self._catalog_cache_dirty = True
            self._discover_dirty = True
        elif key in CARD_STYLE_KEYS:
            # Restyle all existing cards across Home/Discover/Library tabs in place.
            self._queue_live_card_restyle()
        elif key in CONTINUE_WATCHING_KEYS:
            self._continue_watching_dirty = True
            win = getattr(self, "win", None)
            if win is not None and self._is_win_discover_visible(win):
                self._refresh_continue_watching_now()
        elif key in HOME_STRUCTURE_KEYS:
            win = getattr(self, "win", None)
            if win is not None and self._is_win_discover_visible(win):
                self._queue_live_home_refresh()
            else:
                self._discover_dirty = True
        elif key in ("addon_priority_order", "catalog_order", "hidden_catalogs"):
            # Catalog order and visibility apply on close.
            self._discover_dirty = True
        elif key == "home_hide_watched":
            # Watched titles are dropped when cards are built; rebuild Home.
            self._discover_dirty = True
        elif key == "home_hide_unreleased":
            # Saved catalogs were filtered when fetched; refetch them.
            self._catalog_cache_dirty = True
            self._discover_dirty = True

    def _refresh_pref_widgets(self, keys):
        self._pref_updating = True
        try:
            for key in keys:
                refresh = self._pref_refreshers.get(key)
                if refresh:
                    refresh(app_prefs.get(key))
        finally:
            self._pref_updating = False
        self._sync_dependent_pref_rows()
        if "stream_quality_order" in keys:
            self._build_quality_list()
        if hasattr(self, "_refresh_appearance_widgets"):
            self._refresh_appearance_widgets()

    # --- quality order ---------------------------------------------------------

    def _build_quality_list(self):
        if not hasattr(self, "_quality_list"):
            self._quality_list = _ReorderList(lambda keys: app_prefs.set("stream_quality_order", keys))
            self.quality_group.add(self._quality_list.listbox)
        self._quality_list.set_items([
            (q, Adw.ActionRow(title=QUALITY_LABELS.get(q, q)))
            for q in app_prefs.quality_order()
        ])

    # --- addon priority subpage ---------------------------------------------

    def _open_addon_priority_page(self):
        from . import database, tmdb_languages
        addons = [a for a in database.get_addons() if a.get("manifest_url")]
        ranks = app_prefs.addon_rank_map()
        # Ranked addons first (best rank first), then the rest in install order.
        ordered = sorted(enumerate(addons), key=lambda ia: (-ranks.get(ia[1]["manifest_url"], 0), ia[0]))

        reorder = _ReorderList(lambda keys: self._on_order_changed("addon_priority_order", keys))
        items = []
        for _i, addon in ordered:
            parts = []
            if addon.get("catalogs"):
                parts.append(_("Catalogs"))
            resources = addon.get("resources") or []
            if any((r == "stream") or (isinstance(r, dict) and r.get("name") == "stream") for r in resources):
                parts.append(_("Streams"))
            if not addon.get("enabled", True):
                parts.append(_("Disabled"))
            name = addon.get("name") or addon["manifest_url"]
            if addon.get("id") == tmdb_languages.SECONDARY_ADDON_ID:
                name = tmdb_languages.secondary_addon_name()
            row = Adw.ActionRow(title=GLib.markup_escape_text(name),
                                subtitle=" · ".join(parts))
            items.append((addon["manifest_url"], row))
        reorder.set_items(items)

        group = Adw.PreferencesGroup(
            title=_("Addon Priority"),
            description=_("Higher addons show their Home and Discover rows first. "
                          "Turn on “Rank Streams by Addon Priority” on the Streams page "
                          "to apply this order to stream lists too."),
        )
        reset = Gtk.Button(label=_("Reset"), valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        group.set_header_suffix(reset)

        def _reset(*_a):
            app_prefs.reset(["addon_priority_order"])
            self._discover_dirty = True
            self.pop_subpage()
        reset.connect("clicked", _reset)

        if items:
            group.add(reorder.listbox)
        else:
            group.add(Adw.ActionRow(title=_("No addons installed")))
        self._push_list_subpage(_("Addon Priority"), group)

    # --- provider priority subpage ---------------------------------------------

    def _add_provider_priority_row(self):
        group = getattr(self, "streams_ranking_group", None)
        if group is None:
            return
        pref = app_prefs.PREFS["stream_provider_priority"]
        self.provider_priority_row = Adw.ActionRow(title=pref.title, activatable=True)
        self.provider_priority_row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        self.provider_priority_row.connect("activated", lambda *_a: self._open_provider_priority_page())
        self._refresh_provider_priority_subtitle()
        self._pref_refreshers["stream_provider_priority"] = lambda _v: self._refresh_provider_priority_subtitle()
        group.add(self.provider_priority_row)

    def _refresh_provider_priority_subtitle(self):
        order = app_prefs.provider_priority()
        if order:
            text = ", ".join(order[:3]) + (" …" if len(order) > 3 else "")
        else:
            text = _("Default: ID-based search, catalog-provided titles, then title search")
        self.provider_priority_row.set_subtitle(GLib.markup_escape_text(text))

    def _open_provider_priority_page(self):
        page = Adw.PreferencesPage()
        chosen_group = Adw.PreferencesGroup(
            title=_("Provider Priority"),
            description=_("Streams from providers higher in this list are tried first; only "
                          "the audio language ranks above it, and within your audio languages "
                          "also the resolution. By default providers that look "
                          "titles up by IMDb/TMDB ID come first, then providers that find the "
                          "title in their own catalog, then ones that search by title. "
                          "Providers not listed follow in that default order."),
        )
        reset = Gtk.Button(label=_("Reset"), valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        chosen_group.set_header_suffix(reset)
        other_group = Adw.PreferencesGroup(title=_("Add Providers"))
        page.add(chosen_group)
        page.add(other_group)
        known = app_prefs.known_stream_providers()
        kinds = {n.lower(): k for n, k in known}
        kind_labels = {
            app_prefs.PROVIDER_ID: _("ID-based search"),
            app_prefs.PROVIDER_CATALOG: _("Catalog-provided title"),
            app_prefs.PROVIDER_TITLE: _("Title search"),
        }
        rows = {"chosen": [], "other": []}

        def _kind(name):
            return kind_labels.get(kinds.get(name.lower()), "")

        def _current():
            # Without a hand-made order the page shows the default one.
            return app_prefs.provider_priority() or [n for n, _k in known]

        def _set(order):
            app_prefs.set("stream_provider_priority", list(order))
            self._refresh_provider_priority_subtitle()

        def _rebuild():
            for grp, key in ((chosen_group, "chosen"), (other_group, "other")):
                for row in rows[key]:
                    grp.remove(row)
                rows[key] = []
            order = _current()
            if order:
                reorder = _ReorderList(_set)
                items = []
                for name in order:
                    row = Adw.ActionRow(title=GLib.markup_escape_text(name),
                                        subtitle=GLib.markup_escape_text(_kind(name)))
                    remove = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER,
                                        tooltip_text=_("Remove"))
                    remove.add_css_class("flat")
                    remove.connect("clicked", lambda _b, n=name: (
                        _set([x for x in _current() if x != n]), _rebuild()))
                    row.add_suffix(remove)
                    items.append((name, row))
                reorder.set_items(items)
                chosen_group.add(reorder.listbox)
                rows["chosen"].append(reorder.listbox)
            else:
                empty = Adw.ActionRow(title=_("No stream providers"),
                                      subtitle=_("Install a stream addon or plugin first"))
                chosen_group.add(empty)
                rows["chosen"].append(empty)
            chosen = {n.lower() for n in order}
            for name, _k in known:
                if name.lower() in chosen:
                    continue
                row = Adw.ActionRow(title=GLib.markup_escape_text(name),
                                    subtitle=GLib.markup_escape_text(_kind(name)))
                add = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text=_("Add to Provider Priority"))
                add.add_css_class("flat")
                add.connect("clicked", lambda _b, n=name: (
                    _set(_current() + [n]), _rebuild()))
                row.add_suffix(add)
                other_group.add(row)
                rows["other"].append(row)

        def _reset(*_a):
            app_prefs.reset(["stream_provider_priority"])
            self._refresh_provider_priority_subtitle()
            _rebuild()
        reset.connect("clicked", _reset)

        _rebuild()
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.set_content(page)
        self.push_subpage(Adw.NavigationPage(title=_("Provider Priority"), child=toolbar))

    # --- catalog order subpage ------------------------------------------------

    def _collect_catalogs(self):
        """(key, title, subtitle) for every browsable catalog, in current display order."""
        from . import api, database, tmdb_helper
        entries = []
        seen = set()

        def add(m_url, c_id, c_type, title, subtitle):
            key = app_prefs.catalog_row_key(m_url, c_id, c_type)
            if key in seen:
                return
            seen.add(key)
            entries.append((key, title, subtitle))

        addons = database.get_addons()
        builtin = next((a for a in addons if a.get("manifest_url") == tmdb_helper.TMDB_BUILTIN_MANIFEST_URL), None)
        if builtin is not None and builtin.get("enabled", True) and builtin.get("catalogs_enabled", True):
            for cat in tmdb_helper.get_default_tmdb_catalogs("all"):
                add(cat["manifest_url"], cat["catalog_id"], cat["media_type"],
                    cat.get("display_name") or cat["catalog_name"], cat.get("addon_name") or "")
        if tmdb_helper.builtin_catalogs_enabled(addons, tmdb_helper.TMDB_HINDI_ADDON_ID, tmdb_helper.TMDB_HINDI_MANIFEST_URL):
            for cat in tmdb_helper.get_hindi_tmdb_catalogs("all"):
                add(cat["manifest_url"], cat["catalog_id"], cat["media_type"],
                    cat.get("display_name") or cat["catalog_name"], cat.get("addon_name") or "")

        ranks = app_prefs.addon_rank_map()
        enabled = [a for a in addons if a.get("enabled", True) and a.get("catalogs_enabled", True)]
        for addon in sorted(enabled, key=lambda a: -ranks.get(a.get("manifest_url") or "", 0)):
            m_url = addon.get("manifest_url") or ""
            if not m_url or m_url.startswith("builtin:"):
                continue
            try:
                catalogs = api.get_addon_catalogs(addon, cache_only=True) or []
            except Exception:
                catalogs = []
            for cat in catalogs:
                if not api.is_catalog_browsable(cat):
                    continue
                c_type = cat.get("type") or "movie"
                add(m_url, cat.get("id"), c_type, cat.get("name") or cat.get("id") or _("Catalog"),
                    f"{addon.get('name') or ''} · {str(c_type).title()}")

        order = {k: i for i, k in enumerate(app_prefs.get("catalog_order"))}
        if order:
            entries = [e for _i, e in sorted(enumerate(entries), key=lambda ie: (order.get(ie[1][0], len(order)), ie[0]))]
        return entries

    def _open_catalog_order_page(self):
        entries = self._collect_catalogs()
        hidden = set(app_prefs.get("hidden_catalogs"))

        reorder = _ReorderList(lambda keys: self._on_order_changed("catalog_order", keys))
        items = []
        for key, title, subtitle in entries:
            row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
            switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=key not in hidden,
                                tooltip_text=_("Show on Home and Discover"))
            switch.connect("notify::active", lambda s, _p, k=key: self._on_catalog_visibility(k, s.get_active()))
            row.add_prefix(switch)
            items.append((key, row))
        reorder.set_items(items)

        group = Adw.PreferencesGroup(
            title=_("Home &amp; Discover Catalogs"),
            description=_("Rows are shown top to bottom in this order. Hidden catalogs stay "
                          "available when you pick their addon in Discover."),
        )
        reset = Gtk.Button(label=_("Reset"), valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        group.set_header_suffix(reset)

        def _reset(*_a):
            app_prefs.reset(["catalog_order", "hidden_catalogs"])
            self._discover_dirty = True
            self.pop_subpage()
        reset.connect("clicked", _reset)

        if items:
            group.add(reorder.listbox)
        else:
            group.add(Adw.ActionRow(title=_("No catalogs found"),
                                    subtitle=_("Install an addon with catalogs, or open Home once to load them")))
        self._push_list_subpage(_("Catalogs"), group)

    def _on_catalog_visibility(self, key, visible):
        hidden = [k for k in app_prefs.get("hidden_catalogs") if k != key]
        if not visible:
            hidden.append(key)
        app_prefs.set("hidden_catalogs", hidden)
        self._discover_dirty = True

    def _on_order_changed(self, key, keys):
        app_prefs.set(key, keys)
        self._apply_pref_side_effects(key)

    def _push_list_subpage(self, title, group):
        page = Adw.PreferencesPage()
        page.add(group)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.set_content(page)
        self.push_subpage(Adw.NavigationPage(title=title, child=toolbar))

    # --- cache rows --------------------------------------------------------------

    def _setup_cache_rows(self):
        self.image_cache_clear_btn.connect("clicked", lambda *_a: self._clear_cache("images"))
        self.api_cache_clear_btn.connect("clicked", lambda *_a: self._clear_cache("api"))
        self.catalog_cache_clear_btn.connect("clicked", lambda *_a: self._clear_cache("catalogs"))
        self._refresh_cache_sizes()

    def _cache_dirs(self):
        from . import api, movie_widget
        return {"images": movie_widget.IMAGE_CACHE_DIR, "api": api.CACHE_DIR}

    def _refresh_cache_sizes(self):
        dirs = self._cache_dirs()

        def worker():
            sizes = {name: _dir_size(path) for name, path in dirs.items()}

            def apply():
                self.image_cache_row.set_subtitle(GLib.format_size(sizes["images"]))
                self.api_cache_row.set_subtitle(GLib.format_size(sizes["api"]))
                return False
            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="CacheSizeWorker").start()

    def _clear_cache(self, which):
        dirs = self._cache_dirs()
        if which == "catalogs":
            self._discover_dirty = True

        def worker():
            try:
                if which in dirs:
                    _empty_dir(dirs[which])
                if which in ("api", "catalogs"):
                    from . import api, database
                    api.invalidate_catalogs_cache()
                    if which == "catalogs":
                        database.clear_all_cached_catalogs()
            except Exception as e:
                logger.warning(f"Clearing {which} cache failed: {e}")

            def done():
                if hasattr(self.win, "_show_toast"):
                    self.win._show_toast(_("Cache cleared"))
                self._refresh_cache_sizes()
                return False
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True, name="CacheClearWorker").start()

    # --- per-page reset -----------------------------------------------------------

    def _confirm_page_reset(self, page, page_name, gsettings_keys):
        dialog = Adw.AlertDialog(
            heading=_("Reset “{page}” to Defaults?").format(page=page.get_title()),
            body=_("Every setting on this page returns to its default value."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("reset", _("Reset"))
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, resp: resp == "reset" and self._reset_page(page_name, gsettings_keys))
        dialog.present(self._dialog_parent())

    def _reset_page(self, page_name, gsettings_keys):
        from .preferences import settings
        from . import database

        keys = app_prefs.keys_for_page(page_name)
        app_prefs.reset(keys)
        for key in keys:
            self._apply_pref_side_effects(key)
        self._refresh_pref_widgets(keys)

        for gkey in gsettings_keys:
            if gkey == "audio-languages":
                # The default follows the system language: "ru, en".
                from .media_languages import default_audio_languages
                settings.set_string(gkey, default_audio_languages())
            else:
                settings.reset(gkey)

        if page_name == "subtitles":
            self.sub_color.parse(settings.get_string("subtitle-color"))
            self.sub_color_btn.set_rgba(self.sub_color)
            self.font_label.set_label(settings.get_string("subtitle-font"))
            self.sub_bg_color = self._subtitle_bg_rgba()
            self.sub_bg_color_btn.set_rgba(self.sub_bg_color)
        if page_name == "storage" and not self.doh_switch_row.get_active():
            self.doh_switch_row.set_active(True)  # default; the handler applies it

        if hasattr(self.win, "_show_toast"):
            self.win._show_toast(_("Defaults restored"))

    # --- apply live / on close ----------------------------------------------------------

    LIVE_REFRESH_DELAY_MS = 400
    LIVE_RESTYLE_DELAY_MS = 60

    @staticmethod
    def _is_win_discover_visible(win):
        ms = getattr(win, "main_stack", None)
        if ms is not None and hasattr(ms, "get_visible_child_name"):
            name = ms.get_visible_child_name()
            if isinstance(name, str) and name != "library":
                return False
        ls = getattr(win, "library_stack", None)
        if ls is not None and hasattr(ls, "get_visible_child_name"):
            name = ls.get_visible_child_name()
            if isinstance(name, str) and name != "discover":
                return False
        return True

    def _queue_live_card_restyle(self):
        """Restyle existing cards shortly after an appearance setting changes."""
        timer = getattr(self, "_live_card_timer", 0)
        if timer:
            GLib.source_remove(timer)

        def run():
            self._live_card_timer = 0
            self._apply_live_card_restyle()
            return False

        self._live_card_timer = GLib.timeout_add(self.LIVE_RESTYLE_DELAY_MS, run)

    def _apply_live_card_restyle(self):
        try:
            from . import appearance
            appearance.apply()
        except Exception as e:
            logger.warning(f"Appearance CSS apply failed: {e}")

        win = getattr(self, "win", None)
        targets = [win] if win is not None else []
        try:
            from gi.repository import Gio
            app = Gio.Application.get_default()
            if app is not None and hasattr(app, "get_windows"):
                for w in app.get_windows():
                    if w is not win and w not in targets:
                        targets.append(w)
        except Exception:
            pass
        for target in targets:
            if hasattr(target, "_sync_visible_cards_to_appearance"):
                try:
                    target._sync_visible_cards_to_appearance(restyle=True)
                except TypeError:
                    target._sync_visible_cards_to_appearance()
                except Exception as e:
                    logger.warning(f"Card restyle after preferences failed: {e}")

    def _queue_live_home_refresh(self):
        """Rebuild Home shortly after a card/layout change; quick successive
        changes (clicking through width presets) collapse into one rebuild."""
        timer = getattr(self, "_live_home_timer", 0)
        if timer:
            GLib.source_remove(timer)

        def run():
            self._live_home_timer = 0
            self._refresh_home_now(clear_catalogs=False)
            return False

        self._live_home_timer = GLib.timeout_add(self.LIVE_REFRESH_DELAY_MS, run)

    def _on_defaults_dialog_closed(self, *_a):
        card_timer = getattr(self, "_live_card_timer", 0)
        if card_timer:
            GLib.source_remove(card_timer)
            self._live_card_timer = 0
            self._apply_live_card_restyle()
        timer = getattr(self, "_live_home_timer", 0)
        if timer:
            # A live rebuild still pending: do it now, together with anything else.
            GLib.source_remove(timer)
            self._live_home_timer = 0
            self._discover_dirty = True
        if not (self._discover_dirty or self._catalog_cache_dirty):
            self._refresh_continue_watching_now()
            return
        self._continue_watching_dirty = False  # part of the rebuild
        self._refresh_home_now(clear_catalogs=self._catalog_cache_dirty)
        self._discover_dirty = False
        self._catalog_cache_dirty = False

    def _refresh_continue_watching_now(self):
        """Show, hide or restack Continue Watching on Home; the banner then
        refits itself to the row now under it. Elsewhere than on Home nothing
        happens: Home updates the section whenever it is opened."""
        if not getattr(self, "_continue_watching_dirty", False):
            return
        self._continue_watching_dirty = False
        win = getattr(self, "win", None)
        if not hasattr(win, "_update_continue_watching_section"):
            return

        def refresh():
            try:
                win._update_continue_watching_section()
            except Exception as e:
                logger.warning(f"Continue Watching refresh after preferences failed: {e}")
            return False

        GLib.idle_add(refresh)

    def _refresh_home_now(self, clear_catalogs=False):
        win = getattr(self, "win", None)
        if not win:
            return

        def refresh():
            cache = getattr(win, "_discover_catalog_list_cache", None)
            if isinstance(cache, dict):
                cache.clear()
            views = getattr(win, "_discover_views", None)
            if self._is_win_discover_visible(win):
                # Other remembered Home/Discover views were built with the old
                # settings; drop them so they rebuild when next opened.
                if isinstance(views, dict):
                    active = getattr(win, "_active_discover_view_key", None)
                    for view_key in [k for k in views if k != active]:
                        views.pop(view_key, None)
                    try:
                        win._refresh_discover_page(
                            filter_media_type=getattr(win, "_current_discover_type", None),
                            filter_addon_url=getattr(win, "_current_discover_addon", None),
                            force_refresh=True,
                        )
                    except Exception as e:
                        logger.warning(f"Discover refresh after preferences failed: {e}")
                if hasattr(win, "_update_continue_watching_section"):
                    try:
                        win._update_continue_watching_section()
                    except Exception as e:
                        logger.warning(f"Continue Watching refresh after preferences failed: {e}")
            else:
                # Discover is hidden (e.g. returning to Content/Favorites/Details):
                # drop cached Discover views so the next visit rebuilds fresh
                # instead of leaving an aborted empty box.
                if isinstance(views, dict):
                    views.clear()
                if hasattr(win, "_active_discover_view_key"):
                    win._active_discover_view_key = None
            self._apply_live_card_restyle()
            return False

        if not clear_catalogs:
            GLib.idle_add(refresh)
            return

        def worker():
            try:
                from . import api, database
                database.clear_all_cached_catalogs()
                api.invalidate_catalogs_cache()
            except Exception as e:
                logger.warning(f"Catalog cache clear failed: {e}")
            GLib.idle_add(refresh)

        threading.Thread(target=worker, daemon=True, name="PrefsCatalogRefresh").start()
