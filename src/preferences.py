# preferences.py
#
# Copyright 2025 Diego Povliuk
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

import os
import shutil
import time
import threading
from datetime import datetime
import gi
from gettext import gettext as _

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, Gtk, GLib
from .utils import logger, CONFIG_DIR, display, has_host_permission, is_flatpak, LAST_PLAYLIST_FILE
from . import database
from .preferences_defaults import PreferencesDefaultsMixin
from .preferences_appearance import PreferencesAppearanceMixin

settings = Gio.Settings.new("io.github.fastrizwaan.PopcornBox")


def sync_mpv_with_settings(window):
    """Apply settings values to the mpv instance"""
    from . import api
    mpv = window.mpv
    mpv["sub-color"] = settings.get_string("subtitle-color")
    mpv["sub-scale"] = settings.get_double("subtitle-scale")
    mpv["sub-font"] = settings.get_string("subtitle-font")
    mpv["slang"] = api.expand_language_codes_for_mpv(settings.get_string("subtitle-languages"))
    mpv["alang"] = api.expand_language_codes_for_mpv(settings.get_string("audio-languages"))
    mpv["volume"] = settings.get_int("volume")
    mpv["save-position-on-quit"] = settings.get_boolean("save-video-position")
    hwdec_enabled = settings.get_boolean("hwdec")
    norm_enabled = settings.get_boolean("normalize-volume")

    sub_bg = settings.get_boolean("subtitle-bg")
    mpv["sub-border-style"] = "background-box" if sub_bg else "outline-and-shadow"
    mpv["sub-shadow-offset"] = 8 if sub_bg else 0.6
    mpv["sub-back-color"] = (
        settings.get_string("subtitle-bg-color") if sub_bg else "#97000000"
    )
    mpv["sub-border-color"] = mpv["sub-back-color"]

    if hwdec_enabled:
        mpv.command_async("vf", "remove", "@hflip")
        mpv.command_async("vf", "remove", "@vflip")
        mpv["hwdec"] = window.conf_hwdec + ["auto"]
    else:
        mpv["hwdec"] = "no"

    if norm_enabled:
        mpv.command("af", "add", "@popcornbox_loudnorm:lavfi=[loudnorm=I=-20]")


class StremioLoginDialog(Adw.Dialog):
    """Dialog for authenticating with Stremio via Email/Password or AuthKey."""

    def __init__(self, window, on_success=None, **kwargs):
        super().__init__(**kwargs)
        self.window = window
        self.on_success = on_success

        self.set_title(_("Log In to Stremio"))
        self.set_content_width(440)
        self.set_content_height(480)

        toolbar_view = Adw.ToolbarView()
        self.set_child(toolbar_view)

        header_bar = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda *a: self.close())
        header_bar.pack_start(cancel_btn)

        self.login_btn = Gtk.Button(label=_("Log In"))
        self.login_btn.add_css_class("suggested-action")
        self.login_btn.connect("clicked", self._on_login_clicked)
        header_bar.pack_end(self.login_btn)

        toolbar_view.add_top_bar(header_bar)

        page = Adw.PreferencesPage()

        # Credentials Group
        group = Adw.PreferencesGroup()
        group.set_title(_("Stremio Account"))
        group.set_description(
            _("Log in to sync your library, watchlist, and continue watching with Stremio and Nuvio.")
        )

        self.email_row = Adw.EntryRow()
        self.email_row.set_title(_("Email"))
        self.email_row.connect("entry-activated", lambda *a: self.password_row.grab_focus())
        group.add(self.email_row)

        self.password_row = Adw.PasswordEntryRow()
        self.password_row.set_title(_("Password"))
        self.password_row.connect("entry-activated", lambda *a: self._on_login_clicked(None))
        group.add(self.password_row)

        # Advanced AuthKey Expander Group
        adv_group = Adw.PreferencesGroup()
        self.auth_expander = Adw.ExpanderRow()
        self.auth_expander.set_title(_("Or Log In with AuthKey"))
        self.auth_expander.set_subtitle(_("Useful for Google, Facebook or web logins"))

        self.auth_key_row = Adw.EntryRow()
        self.auth_key_row.set_title(_("Stremio AuthKey"))
        self.auth_key_row.connect("entry-activated", lambda *a: self._on_login_clicked(None))
        self.auth_expander.add_row(self.auth_key_row)
        adv_group.add(self.auth_expander)

        # Status & Error Box
        status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        status_box.set_margin_top(12)
        status_box.set_margin_bottom(12)
        status_box.set_margin_start(16)
        status_box.set_margin_end(16)

        self.spinner = Gtk.Spinner()
        self.spinner.set_size_request(24, 24)
        self.spinner.set_visible(False)
        status_box.append(self.spinner)

        self.error_label = Gtk.Label()
        self.error_label.set_wrap(True)
        self.error_label.set_justify(Gtk.Justification.CENTER)
        self.error_label.add_css_class("error")
        self.error_label.set_visible(False)
        status_box.append(self.error_label)

        status_group = Adw.PreferencesGroup()
        status_group.add(status_box)

        page.add(group)
        page.add(adv_group)
        page.add(status_group)

        toolbar_view.set_content(page)

    def _on_login_clicked(self, _btn):
        from . import stremio_sync

        email = self.email_row.get_text().strip()
        password = self.password_row.get_text()
        auth_key = self.auth_key_row.get_text().strip()

        use_auth_key = bool(auth_key and (self.auth_expander.get_expanded() or not email))

        if not use_auth_key and (not email or not password):
            self.error_label.set_text(_("Please enter your email and password, or provide an AuthKey."))
            self.error_label.set_visible(True)
            return

        self.login_btn.set_sensitive(False)
        self.error_label.set_visible(False)
        self.spinner.set_visible(True)
        self.spinner.start()

        def _auth_worker():
            try:
                if use_auth_key:
                    info = stremio_sync.login_with_auth_key(auth_key)
                else:
                    info = stremio_sync.login(email, password)
                GLib.idle_add(self._on_auth_success, info)
            except Exception as e:
                GLib.idle_add(self._on_auth_failed, str(e))

        threading.Thread(target=_auth_worker, daemon=True, name="StremioLoginWorker").start()

    def _on_auth_success(self, info):
        self.spinner.stop()
        self.spinner.set_visible(False)
        if self.on_success:
            self.on_success(info)
        self.close()

    def _on_auth_failed(self, error_message):
        self.spinner.stop()
        self.spinner.set_visible(False)
        self.login_btn.set_sensitive(True)
        self.error_label.set_text(error_message or _("Login failed"))
        self.error_label.set_visible(True)


@Gtk.Template(resource_path="/io/github/fastrizwaan/PopcornBox/preferences.ui")
class Preferences(PreferencesAppearanceMixin, PreferencesDefaultsMixin, Adw.PreferencesDialog):
    __gtype_name__ = "Preferences"

    warning_header_btn: Gtk.Button = Gtk.Template.Child()
    about_permissions_label: Gtk.Label = Gtk.Template.Child()
    cmd_label: Gtk.Label = Gtk.Template.Child()
    copy_cmd_button: Gtk.Button = Gtk.Template.Child()
    open_new_row: Adw.SwitchRow = Gtk.Template.Child()
    hide_adult_content_row: Adw.SwitchRow = Gtk.Template.Child()
    kids_mode_row: Adw.SwitchRow = Gtk.Template.Child()
    auto_play_next_row: Adw.SwitchRow = Gtk.Template.Child()
    skip_segments_row: Adw.SwitchRow = Gtk.Template.Child()
    thumb_preview_row: Adw.SwitchRow = Gtk.Template.Child()
    hwdec_row: Adw.SwitchRow = Gtk.Template.Child()
    normalize_volume_row: Adw.SwitchRow = Gtk.Template.Child()
    save_session_switch: Gtk.Switch = Gtk.Template.Child()
    clear_session_btn: Gtk.Button = Gtk.Template.Child()
    save_position_switch: Gtk.Switch = Gtk.Template.Child()
    sub_color_row: Adw.ActionRow = Gtk.Template.Child()
    reset_sub_color: Gtk.Button = Gtk.Template.Child()
    reset_sub_font: Gtk.Button = Gtk.Template.Child()
    font_row: Adw.ActionRow = Gtk.Template.Child()
    font_label: Gtk.Label = Gtk.Template.Child()
    subtitle_scale_row: Adw.SpinRow = Gtk.Template.Child()
    sub_color_btn: Gtk.ColorDialogButton = Gtk.Template.Child()
    sub_bg_color_btn: Gtk.ColorDialogButton = Gtk.Template.Child()
    primary_click_row: Adw.ComboRow = Gtk.Template.Child()
    secondary_click_row: Adw.ComboRow = Gtk.Template.Child()
    subtitle_bg_switch: Gtk.Switch = Gtk.Template.Child()
    subtitle_lang_row: Adw.EntryRow = Gtk.Template.Child()
    audio_lang_row: Adw.EntryRow = Gtk.Template.Child()
    show_movies_button_row: Adw.SwitchRow = Gtk.Template.Child()
    show_series_button_row: Adw.SwitchRow = Gtk.Template.Child()
    show_anime_button_row: Adw.SwitchRow = Gtk.Template.Child()
    stream_provider_timeout_row: Adw.SpinRow = Gtk.Template.Child()
    stream_provider_retries_row: Adw.SpinRow = Gtk.Template.Child()
    prefs_nuvio_plugins_row: Adw.ActionRow = Gtk.Template.Child()
    prefs_custom_plugins_row: Adw.ActionRow = Gtk.Template.Child()
    stremio_account_row: Adw.ActionRow = Gtk.Template.Child()
    stremio_login_btn: Gtk.Button = Gtk.Template.Child()
    stremio_logout_btn: Gtk.Button = Gtk.Template.Child()
    stremio_sync_switch_row: Adw.SwitchRow = Gtk.Template.Child()
    stremio_sync_addons_switch_row: Adw.SwitchRow = Gtk.Template.Child()
    backup_config_row: Adw.ActionRow = Gtk.Template.Child()
    backup_config_btn: Gtk.Button = Gtk.Template.Child()
    restore_config_row: Adw.ActionRow = Gtk.Template.Child()
    restore_config_btn: Gtk.Button = Gtk.Template.Child()
    stremio_sync_now_row: Adw.ActionRow = Gtk.Template.Child()
    stremio_sync_now_btn: Gtk.Button = Gtk.Template.Child()
    doh_switch_row: Adw.SwitchRow = Gtk.Template.Child()
    permissions_row: Adw.ActionRow = Gtk.Template.Child()
    # Pages (per-page "Reset to Defaults") and groups filled from app_prefs.
    general_page: Adw.PreferencesPage = Gtk.Template.Child()
    appearance_page: Adw.PreferencesPage = Gtk.Template.Child()
    playback_page: Adw.PreferencesPage = Gtk.Template.Child()
    streams_page: Adw.PreferencesPage = Gtk.Template.Child()
    subtitles_page: Adw.PreferencesPage = Gtk.Template.Child()
    downloads_page: Adw.PreferencesPage = Gtk.Template.Child()
    content_page: Adw.PreferencesPage = Gtk.Template.Child()
    addons_page: Adw.PreferencesPage = Gtk.Template.Child()
    storage_page: Adw.PreferencesPage = Gtk.Template.Child()
    account_page: Adw.PreferencesPage = Gtk.Template.Child()
    playback_group: Adw.PreferencesGroup = Gtk.Template.Child()
    quality_group: Adw.PreferencesGroup = Gtk.Template.Child()
    streams_ranking_group: Adw.PreferencesGroup = Gtk.Template.Child()
    streams_timeouts_group: Adw.PreferencesGroup = Gtk.Template.Child()
    subtitles_download_group: Adw.PreferencesGroup = Gtk.Template.Child()
    downloads_exit_group: Adw.PreferencesGroup = Gtk.Template.Child()
    downloads_speed_group: Adw.PreferencesGroup = Gtk.Template.Child()
    downloads_network_group: Adw.PreferencesGroup = Gtk.Template.Child()
    downloads_startup_group: Adw.PreferencesGroup = Gtk.Template.Child()
    content_library_group: Adw.PreferencesGroup = Gtk.Template.Child()
    storage_cache_group: Adw.PreferencesGroup = Gtk.Template.Child()
    addon_priority_row: Adw.ActionRow = Gtk.Template.Child()
    catalog_order_row: Adw.ActionRow = Gtk.Template.Child()
    image_cache_row: Adw.ActionRow = Gtk.Template.Child()
    image_cache_clear_btn: Gtk.Button = Gtk.Template.Child()
    api_cache_row: Adw.ActionRow = Gtk.Template.Child()
    api_cache_clear_btn: Gtk.Button = Gtk.Template.Child()
    catalog_cache_row: Adw.ActionRow = Gtk.Template.Child()
    catalog_cache_clear_btn: Gtk.Button = Gtk.Template.Child()

    def __init__(self, window, **kwargs):
        super().__init__(**kwargs)
        self.win = window
        self.mpv = window.mpv

        self._bind_ui()
        self._setup_mpv_updates()
        try:
            database.set_kids_safe_mode(settings.get_boolean("kids-safe-mode"))
        except Exception:
            pass
        
        self.clear_session_btn.connect("clicked", self._on_clear_session_clicked)

        font = settings.get_string("subtitle-font")
        self.font_label.set_label(font)

        self.sub_color_btn.connect("notify::rgba", self._on_sub_color_selected)
        self.reset_sub_color.connect("clicked", self._on_sub_color_reset)
        self.font_row.connect("activated", self._on_font_activated)
        self.reset_sub_font.connect("clicked", self._on_font_reset)

        self.sub_color = Gdk.RGBA()
        self.sub_color.parse(settings.get_string("subtitle-color"))
        self.sub_color_btn.set_dialog(
            Gtk.ColorDialog(title=_("Subtitle Color"), modal=True, with_alpha=False)
        )
        self.sub_color_btn.set_rgba(self.sub_color)

        self.sub_bg_color_btn.connect("notify::rgba", self._on_sub_bg_color_selected)

        bg_hex = settings.get_string("subtitle-bg-color").lstrip("#")
        self.sub_bg_color = Gdk.RGBA()
        if len(bg_hex) >= 8:
            self.sub_bg_color.alpha = int(bg_hex[0:2], 16) / 255
            self.sub_bg_color.red = int(bg_hex[2:4], 16) / 255
            self.sub_bg_color.green = int(bg_hex[4:6], 16) / 255
            self.sub_bg_color.blue = int(bg_hex[6:8], 16) / 255
        elif len(bg_hex) >= 6:
            self.sub_bg_color.alpha = 1.0
            self.sub_bg_color.red = int(bg_hex[0:2], 16) / 255
            self.sub_bg_color.green = int(bg_hex[2:4], 16) / 255
            self.sub_bg_color.blue = int(bg_hex[4:6], 16) / 255
        else:
            self.sub_bg_color.alpha = 0.6
            self.sub_bg_color.red = 0.0
            self.sub_bg_color.green = 0.0
            self.sub_bg_color.blue = 0.0

        self.sub_bg_color_btn.set_dialog(
            Gtk.ColorDialog(title=_("Subtitle Background"), modal=True, with_alpha=True)
        )
        self.sub_bg_color_btn.set_rgba(self.sub_bg_color)

        self.stremio_login_btn.connect("clicked", self._on_stremio_login_clicked)
        self.stremio_logout_btn.connect("clicked", self._on_stremio_logout_clicked)
        self.stremio_sync_switch_row.connect("notify::active", self._on_stremio_sync_toggled)
        self.stremio_sync_addons_switch_row.connect("notify::active", self._on_stremio_sync_addons_toggled)
        self.stremio_sync_now_btn.connect("clicked", self._on_stremio_sync_now_clicked)
        self.stremio_sync_now_row.connect("activated", self._on_stremio_sync_now_clicked)
        self._syncing_stremio_switch = False
        self._update_stremio_ui()

        if hasattr(self, "prefs_nuvio_plugins_row") and self.prefs_nuvio_plugins_row:
            self.prefs_nuvio_plugins_row.connect("activated", self._on_nuvio_plugins_activated)

        if hasattr(self, "prefs_custom_plugins_row") and self.prefs_custom_plugins_row:
            self.prefs_custom_plugins_row.connect("activated", self._on_custom_plugins_activated)

        if hasattr(self, "doh_switch_row") and self.doh_switch_row:
            doh_active = bool(database.get_setting("doh_enabled", True))
            self.doh_switch_row.set_active(doh_active)
            self.doh_switch_row.connect("notify::active", self._on_doh_toggled)

        self.permissions_row.set_visible(is_flatpak)
        self._setup_appearance_prefs()
        self._setup_defaults_prefs()

        self.connect("closed", self._disconnect_settings)

    def _dialog_parent(self):
        """Where dialogs opened from Preferences are shown: the main window
        when Preferences is a page of it (preferences_page), else this dialog."""
        return self.win if getattr(self, "_hosted_view", None) is not None else self

    def _on_doh_toggled(self, row, _pspec):
        from . import doh
        active = bool(row.get_active())
        database.set_setting("doh_enabled", active)
        doh.enable_global_doh(active)
        if hasattr(self, "win") and hasattr(self.win, "mpv") and self.win.mpv:
            try:
                proxy_url = doh.get_doh_proxy_url() if active else ""
                self.win.mpv["http-proxy"] = proxy_url or ""
            except Exception:
                pass

    def _open_plugins_page(self, initial_tab=None):
        # As a page of the window, Preferences stays in the Back history:
        # opening Plugins pushes it, and Back returns here. Closing it first
        # would pop it (going Back) before Plugins opens. Only the dialog
        # form closes itself.
        if getattr(self, "_hosted_view", None) is None:
            self.close()
        if hasattr(self.win, "_open_plugins"):
            self.win._open_plugins(initial_tab=initial_tab)

    def _on_nuvio_plugins_activated(self, _row):
        self._open_plugins_page()

    def _on_custom_plugins_activated(self, _row):
        self._open_plugins_page(initial_tab="custom")

    def _bind_ui(self):
        bindings = [
            ("open-new-windows", self.open_new_row, "active"),
            ("hide-adult-content", self.hide_adult_content_row, "active"),
            ("kids-safe-mode", self.kids_mode_row, "active"),
            ("auto-play-next", self.auto_play_next_row, "active"),
            ("show-skip-segments", self.skip_segments_row, "active"),
            ("thumbnail-preview", self.thumb_preview_row, "active"),
            ("normalize-volume", self.normalize_volume_row, "active"),
            ("hwdec", self.hwdec_row, "active"),
            ("save-session", self.save_session_switch, "active"),
            ("save-video-position", self.save_position_switch, "active"),
            ("subtitle-scale", self.subtitle_scale_row, "value"),
            ("subtitle-bg", self.subtitle_bg_switch, "active"),
            ("left-click", self.primary_click_row, "selected"),
            ("right-click", self.secondary_click_row, "selected"),
            ("subtitle-languages", self.subtitle_lang_row, "text"),
            ("audio-languages", self.audio_lang_row, "text"),
            ("show-movies-button", self.show_movies_button_row, "active"),
            ("show-series-button", self.show_series_button_row, "active"),
            ("show-anime-button", self.show_anime_button_row, "active"),
            ("stream-provider-timeout", self.stream_provider_timeout_row, "value"),
            ("stream-provider-retries", self.stream_provider_retries_row, "value"),
        ]

        schema = settings.props.settings_schema
        for key, widget, property in bindings:
            if schema is not None and not schema.has_key(key):
                logger.warning(f"Setting {key} missing from installed schema; skipping binding")
                widget.set_visible(False)
                continue
            try:
                settings.bind(key, widget, property, Gio.SettingsBindFlags.DEFAULT)
            except Exception as e:
                logger.warning(f"Failed to bind setting {key}: {e}")
                if key == "kids-safe-mode":
                    self.kids_mode_row.set_active(database.is_kids_safe_mode())
                    self.kids_mode_row.connect("notify::active", lambda w, *_: self._apply_kids_safe_mode(w.get_active()))

    def _setup_mpv_updates(self):
        handlers = {
            "hide-adult-content": self._on_hide_adult_content_changed,
            "kids-safe-mode": self._on_kids_safe_mode_changed,
            "subtitle-color": self._on_sub_color_changed,
            "subtitle-scale": self._on_sub_scale_changed,
            "subtitle-font": self._on_sub_font_changed,
            "subtitle-languages": self._on_slang_changed,
            "subtitle-bg-color": self._on_sub_bg_color_changed,
            "subtitle-bg": self._on_sub_bg_changed,
            "audio-languages": self._on_alang_changed,
            "thumbnail-preview": self._on_thumb_preview_changed,
            "hwdec": self._on_hwdec_changed,
            "normalize-volume": self._on_norm_volume_changed,
            "save-video-position": self._on_save_pos_changed,
        }

        self._setting_ids = []
        for key, callback in handlers.items():
            try:
                cid = settings.connect(f"changed::{key}", callback)
                self._setting_ids.append(cid)
            except Exception as e:
                logger.warning(f"Failed to connect changed::{key}: {e}")

    def _disconnect_settings(self, *a):
        for connection_id in self._setting_ids:
            settings.disconnect(connection_id)

    def _on_hide_adult_content_changed(self, settings, key):
        val = settings.get_boolean(key)
        from . import database, api
        database.set_adult_content_hidden(val)
        if not val and database.is_kids_safe_mode():
            try:
                settings.set_boolean("kids-safe-mode", False)
            except Exception:
                pass
            database.set_kids_safe_mode(False)
            if hasattr(self, "kids_mode_row"):
                self.kids_mode_row.set_active(False)
        database.clear_all_cached_catalogs()
        api.invalidate_catalogs_cache()
        if hasattr(self, "win") and self.win:
            if hasattr(self.win, "_discover_catalog_list_cache") and isinstance(self.win._discover_catalog_list_cache, dict):
                self.win._discover_catalog_list_cache.clear()
            if hasattr(self.win, "_on_addons_changed"):
                self.win._on_addons_changed()
            if hasattr(self.win, "_refresh_discover_page"):
                self.win._refresh_discover_page(force_refresh=True)
            if hasattr(self.win, "_is_unique_mode_active") and self.win._is_unique_mode_active() is True:
                if hasattr(self.win, "_refresh_unique_combined_view"):
                    self.win._refresh_unique_combined_view()
            if hasattr(self.win, "_update_continue_watching_section"):
                self.win._update_continue_watching_section()
            if hasattr(self.win, "_reload_details_page_for_content_filter"):
                self.win._reload_details_page_for_content_filter()

    def _on_kids_safe_mode_changed(self, settings, key):
        try:
            val = settings.get_boolean(key)
        except Exception:
            val = False
        self._apply_kids_safe_mode(val)

    def _apply_kids_safe_mode(self, val: bool):
        from . import database, api
        database.set_kids_safe_mode(val)
        if val:
            try:
                settings.set_boolean("hide-adult-content", True)
            except Exception:
                pass
            database.set_adult_content_hidden(True)
            if hasattr(self, "hide_adult_content_row"):
                self.hide_adult_content_row.set_active(True)
        database.clear_all_cached_catalogs()
        database.clear_all_cached_streams_async()
        api.invalidate_catalogs_cache()
        if hasattr(self, "win") and self.win:
            if hasattr(self.win, "_discover_catalog_list_cache") and isinstance(self.win._discover_catalog_list_cache, dict):
                self.win._discover_catalog_list_cache.clear()
            if hasattr(self.win, "_on_addons_changed"):
                self.win._on_addons_changed()
            if hasattr(self.win, "_refresh_discover_page"):
                self.win._refresh_discover_page(force_refresh=True)
            if hasattr(self.win, "_is_unique_mode_active") and self.win._is_unique_mode_active() is True:
                if hasattr(self.win, "_refresh_unique_combined_view"):
                    self.win._refresh_unique_combined_view()
            if hasattr(self.win, "_update_continue_watching_section"):
                self.win._update_continue_watching_section()
            if hasattr(self.win, "_reload_details_page_for_content_filter"):
                self.win._reload_details_page_for_content_filter()

    def _on_sub_color_changed(self, settings, key):
        self.mpv["sub-color"] = settings.get_string(key)

    def _on_sub_bg_color_changed(self, _settings, key):
        if settings.get_boolean("subtitle-bg"):
            self.mpv["sub-back-color"] = settings.get_string(key)
            self.mpv["sub-border-color"] = settings.get_string(key)

    def _on_sub_scale_changed(self, settings, key):
        self.mpv["sub-scale"] = settings.get_double(key)

    def _on_sub_font_changed(self, settings, key):
        self.mpv["sub-font"] = settings.get_string(key)

    def _on_sub_bg_changed(self, settings, key):
        sub_bg = settings.get_boolean(key)
        if sub_bg:
            self.mpv["sub-shadow-offset"] = 8
            self.mpv["sub-border-style"] = "background-box"
            self.mpv["sub-back-color"] = settings.get_string("subtitle-bg-color")
            self.mpv["sub-border-color"] = settings.get_string("subtitle-bg-color")
        else:
            self.mpv["sub-shadow-offset"] = 0.6
            self.mpv["sub-border-style"] = "outline-and-shadow"
            self.mpv["sub-shadow-color"] = "#97000000"

    def _on_slang_changed(self, settings, key):
        from . import api
        self.mpv["slang"] = api.expand_language_codes_for_mpv(settings.get_string(key))

    def _on_alang_changed(self, settings, key):
        from . import api
        self.mpv["alang"] = api.expand_language_codes_for_mpv(settings.get_string(key))

    def _on_thumb_preview_changed(self, settings, key):
        if not settings.get_boolean(key) and self.win.preview_player:
            self.win.preview_player.terminate()
            self.win.preview_player = None
            self.win.thumb_preview.props.visible = False
        elif not self.mpv.idle_active:
            self.win.thumb_preview.props.visible = True
            self.win.setup_preview_player()

    def _on_hwdec_changed(self, settings, key):
        hwdec_enabled = settings.get_boolean(key)
        if hwdec_enabled:
            self.mpv.command_async("vf", "remove", "@hflip")
            self.mpv.command_async("vf", "remove", "@vflip")
            self.mpv["hwdec"] = self.win.conf_hwdec + ["auto"]
        else:
            self.mpv["hwdec"] = "no"

    def _on_save_pos_changed(self, settings, _key):
        self.mpv["save-position-on-quit"] = settings.get_boolean("save-video-position")

    def _on_clear_session_clicked(self, btn):
        from .utils import LAST_PLAYLIST_FILE, CONFIG_DIR
        import os
        import shutil
        try:
            if os.path.exists(LAST_PLAYLIST_FILE):
                os.remove(LAST_PLAYLIST_FILE)
            
            watch_later_dir = os.path.join(CONFIG_DIR, "watch_later")
            if os.path.exists(watch_later_dir):
                shutil.rmtree(watch_later_dir)
                
            self.win._show_toast(_("Saved session cleared"))
        except Exception as e:
            logger.error(f"Error clearing session: {e}")

    def _on_norm_volume_changed(self, settings, key):
        norm_enabled = settings.get_boolean(key)
        if norm_enabled:
            self.mpv.command("af", "add", "@popcornbox_loudnorm:lavfi=[loudnorm=I=-20]")
        else:
            self.mpv.command("af", "remove", "@popcornbox_loudnorm")

    def _on_sub_color_selected(self, color_btn, *arg):
        rgba = color_btn.get_rgba()
        hex_color = "#{:02x}{:02x}{:02x}".format(
            int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255)
        )
        settings.set_string("subtitle-color", hex_color)

    def _on_sub_bg_color_selected(self, color_btn, *arg):
        rgba = color_btn.get_rgba()
        # sub-back-color is #AARRGGBB
        hex_color = "#{:02x}{:02x}{:02x}{:02x}".format(
            int(rgba.alpha * 255),
            int(rgba.red * 255),
            int(rgba.green * 255),
            int(rgba.blue * 255),
        )
        settings.set_string("subtitle-bg-color", hex_color)

    def _on_sub_color_reset(self, _button):
        default_color = "#ebebeb"
        self.sub_color.parse(default_color)
        self.sub_color_btn.set_rgba(self.sub_color)

    def _on_font_activated(self, _row):
        dialog = Gtk.FontDialog()

        def callback(dialog, result):
            try:
                face = dialog.choose_face_finish(result)

                family_obj = face.get_family()
                family_name = family_obj.get_name()
                style_name = face.get_face_name()

                ignored_styles = [
                    "Regular",
                    "Normal",
                    "Roman",
                    "Book",
                    "Standard",
                    "Plain",
                    "Text",
                    "Semi",
                    "Semi-Bold",
                    "Demi",
                    "Demi-Bold",
                    "Upright",
                    "Alt",
                ]

                if any(s == style_name for s in ignored_styles):
                    font_full = family_name
                else:
                    # prevents "Font Bold Bold"
                    if style_name.lower() in family_name.lower():
                        font_full = family_name
                    else:
                        font_full = f"{family_name} {style_name}"

                font_full = " ".join(font_full.split())

                settings.set_string("subtitle-font", font_full)
                self.font_label.set_label(font_full)

            except Exception as e:
                logger.warning(f"Features selection error: {e}")

        dialog.choose_face(self.win, None, None, callback)

    def _on_font_reset(self, _button):
        default_font = "Adwaita Sans SemiBold"
        settings.set_string("subtitle-font", default_font)
        self.font_label.set_label(default_font)

    @Gtk.Template.Callback()
    def _on_backup_config_clicked(self, *args):
        from . import backup
        dialog = Gtk.FileDialog(
            title=_("Backup Configuration"),
            initial_name=backup.get_default_backup_filename()
        )

        def on_save_response(dialog, result):
            try:
                file = dialog.save_finish(result)
                if not file:
                    return
                path = file.get_path()

                def _worker():
                    success, msg, summary = backup.create_backup(path)
                    def _done():
                        toast_msg = msg if success else _("Backup failed")
                        if hasattr(self.win, "_show_toast"):
                            self.win._show_toast(toast_msg)
                        return False
                    GLib.idle_add(_done)

                threading.Thread(target=_worker, daemon=True, name="BackupWorker").start()
            except Exception as e:
                logger.error(f"Failed to start backup: {e}")
                if hasattr(self.win, "_show_toast"):
                    self.win._show_toast(_("Backup failed"))

        dialog.save(self.win or self, None, on_save_response)

    @Gtk.Template.Callback()
    def _on_restore_config_clicked(self, *args):
        from . import backup
        dialog = Gtk.FileDialog(title=_("Restore Configuration"))

        filter_all = Gtk.FileFilter()
        filter_all.set_name(_("PopcornBox Backups (*.zip, *.json)"))
        filter_all.add_pattern("*.zip")
        filter_all.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filter_all)
        dialog.set_filters(filters)

        def on_open_response(dialog, result):
            try:
                file = dialog.open_finish(result)
                if not file:
                    return
                path = file.get_path()

                def _worker():
                    success, msg, summary = backup.restore_backup(path)
                    def _done():
                        toast_msg = msg if success else _("Restore failed")
                        if hasattr(self.win, "_show_toast"):
                            self.win._show_toast(toast_msg)
                        if success:
                            if hasattr(self.win, "_populate_addons"):
                                self.win._populate_addons()
                            if hasattr(self.win, "_populate_plugins"):
                                self.win._populate_plugins()
                            if hasattr(self.win, "_populate_custom_plugins"):
                                self.win._populate_custom_plugins()
                            if hasattr(self.win, "_on_addons_changed"):
                                self.win._on_addons_changed()
                            if hasattr(self.win, "_ensure_all_menus_built"):
                                self.win._ensure_all_menus_built()
                            if hasattr(self.win, "_update_continue_watching_section"):
                                self.win._update_continue_watching_section()
                            if hasattr(self.win, "main_stack"):
                                curr_page = self.win.main_stack.get_visible_child_name()
                                if curr_page in ("continue_watching", "favorites", "history") and hasattr(self.win, "_populate_local_db_page"):
                                    self.win._populate_local_db_page(curr_page)
                            if hasattr(self.win, "_refresh_active_library_view"):
                                self.win._refresh_active_library_view()
                            if hasattr(self.win, "update_category_buttons_visibility"):
                                self.win.update_category_buttons_visibility()
                            if hasattr(self, "doh_switch_row"):
                                self.doh_switch_row.set_active(database.get_setting("doh_enabled", False))
                            self._update_stremio_ui()
                        return False
                    GLib.idle_add(_done)

                threading.Thread(target=_worker, daemon=True, name="RestoreWorker").start()
            except Exception as e:
                logger.error(f"Failed to start restore: {e}")
                if hasattr(self.win, "_show_toast"):
                    self.win._show_toast(_("Restore failed"))

        dialog.open(self.win or self, None, on_open_response)

    @Gtk.Template.Callback()
    def _on_open_config_dir(self, _button):
        def on_launch_finished(launcher, task, *args):
            try:
                launcher.launch_finish(task)
            except Exception as e:
                logger.warning(f"Failed to open folder: {e}")

        f_launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(CONFIG_DIR))
        f_launcher.launch(self.win, None, on_launch_finished, None)

    @Gtk.Template.Callback()
    def _on_btn_warning_map(self, button):
        button.set_visible(not has_host_permission)

    @Gtk.Template.Callback()
    def _on_warning_header_btn_map(self, button):
        if is_flatpak:
            l1 = _("Some features require extra permission to work properly:") + "\n\n"
            l2 = "• " + _("Auto load subtitle file") + "\n"
            l3 = "• " + _("Auto add files from the same folder to playlist") + "\n"
            l4 = "• " + _("Save Playlist").capitalize() + "\n"
            l5 = "• " + _("Restore Saved Session").capitalize() + "\n"
            l6 = "• " + _("Save Video Position on Close").capitalize() + "\n"
            l7 = "• " + _("Watch History").capitalize() + "\n\n"

            if not has_host_permission:
                l8 = _(
                    "If you wish to use those features, install Flatseal for granular folder control, or run this command to grant access to all folders in the system:"
                ).replace(
                    "Flatseal",
                    '<a href="https://flathub.org/apps/com.github.tchx84.Flatseal">Flatseal</a>',
                )
            else:
                l8 = _("Extra permission enabled.")
                self.warning_header_btn.remove_css_class("warning-header-btn")
                self.about_permissions_label.set_margin_bottom(10)
                self.cmd_label.set_visible(False)
                self.copy_cmd_button.set_visible(False)

            self.about_permissions_label.set_markup(
                l1 + l2 + l3 + l4 + l5 + l6 + l7 + l8
            )

        button.set_visible(is_flatpak)

    @Gtk.Template.Callback()
    def _on_copy_cmd_btn_clicked(self, button: Gtk.Button):
        if display and (clipboard := display.get_clipboard()):
            button.remove_css_class("suggested-action")
            button.set_label(_("Copied"))
            clipboard.set(self.cmd_label.get_text())

    @Gtk.Template.Callback()
    def _on_warning_popover_closed(self, _popover):
        self.copy_cmd_button.add_css_class("suggested-action")
        self.copy_cmd_button.set_label(_("Copy"))

    def _update_stremio_ui(self):
        auth_key = database.get_setting("stremio_auth_key")
        user_email = database.get_setting("stremio_user_email")
        sync_enabled = database.get_setting("stremio_sync_enabled", True)
        sync_addons_enabled = database.get_setting("stremio_sync_addons_enabled", True)
        last_synced = database.get_setting("stremio_last_synced")

        if auth_key:
            display_email = user_email or _("Connected")
            self.stremio_account_row.set_subtitle(_("Logged in as {email}").format(email=display_email))
            self.stremio_login_btn.set_visible(False)
            self.stremio_logout_btn.set_visible(True)
            self.stremio_sync_switch_row.set_sensitive(True)
            self.stremio_sync_addons_switch_row.set_sensitive(True)
            self._syncing_stremio_switch = True
            try:
                self.stremio_sync_switch_row.set_active(bool(sync_enabled))
                self.stremio_sync_addons_switch_row.set_active(bool(sync_addons_enabled))
            finally:
                self._syncing_stremio_switch = False
            self.stremio_sync_now_row.set_sensitive(bool(sync_enabled or sync_addons_enabled))

            if last_synced:
                diff = time.time() - float(last_synced)
                if diff < 60:
                    time_str = _("Just now")
                elif diff < 3600:
                    mins = max(1, int(diff / 60))
                    time_str = _("{mins}m ago").format(mins=mins)
                elif diff < 86400:
                    hours = int(diff / 3600)
                    time_str = _("{hours}h ago").format(hours=hours)
                else:
                    time_str = datetime.fromtimestamp(float(last_synced)).strftime("%b %d, %H:%M")
                self.stremio_sync_now_row.set_subtitle(f"{_('Last synced')}: {time_str}")
            else:
                self.stremio_sync_now_row.set_subtitle(_("Last synced: Never"))
        else:
            self.stremio_account_row.set_subtitle(_("Not connected"))
            self.stremio_login_btn.set_visible(True)
            self.stremio_logout_btn.set_visible(False)
            self.stremio_sync_switch_row.set_sensitive(False)
            self.stremio_sync_addons_switch_row.set_sensitive(False)
            self._syncing_stremio_switch = True
            try:
                self.stremio_sync_switch_row.set_active(False)
                self.stremio_sync_addons_switch_row.set_active(False)
            finally:
                self._syncing_stremio_switch = False
            self.stremio_sync_now_row.set_sensitive(False)
            self.stremio_sync_now_row.set_subtitle(_("Last synced: Never"))

    def _on_stremio_login_clicked(self, _button):
        dialog = StremioLoginDialog(self.win, on_success=self._on_stremio_login_success)
        dialog.present(self._dialog_parent())

    def _on_stremio_login_success(self, user_info):
        self._update_stremio_ui()
        from . import stremio_sync
        self.stremio_sync_now_row.set_subtitle(_("Syncing with Stremio..."))
        self.stremio_sync_now_btn.set_sensitive(False)
        stremio_sync.sync_in_background(callback=self._on_sync_finished)

    def _on_stremio_logout_clicked(self, _button):
        from . import stremio_sync
        stremio_sync.logout()
        self._update_stremio_ui()

    def _on_stremio_sync_toggled(self, row, _pspec):
        if getattr(self, "_syncing_stremio_switch", False):
            return
        active = row.get_active()
        database.set_setting("stremio_sync_enabled", active)
        addons_enabled = database.get_setting("stremio_sync_addons_enabled", True)
        self.stremio_sync_now_row.set_sensitive(bool(active or addons_enabled))
        if active:
            from . import stremio_sync
            self.stremio_sync_now_row.set_subtitle(_("Syncing with Stremio..."))
            self.stremio_sync_now_btn.set_sensitive(False)
            stremio_sync.sync_in_background(callback=self._on_sync_finished)

    def _on_stremio_sync_addons_toggled(self, row, _pspec):
        if getattr(self, "_syncing_stremio_switch", False):
            return
        active = row.get_active()
        database.set_setting("stremio_sync_addons_enabled", active)
        lib_enabled = database.get_setting("stremio_sync_enabled", True)
        self.stremio_sync_now_row.set_sensitive(bool(active or lib_enabled))
        if active:
            from . import stremio_sync
            self.stremio_sync_now_row.set_subtitle(_("Syncing with Stremio..."))
            self.stremio_sync_now_btn.set_sensitive(False)
            stremio_sync.sync_in_background(callback=self._on_sync_finished)

    def _on_stremio_sync_now_clicked(self, *args):
        from . import stremio_sync
        self.stremio_sync_now_btn.set_sensitive(False)
        self.stremio_sync_now_row.set_subtitle(_("Syncing with Stremio..."))
        stremio_sync.sync_in_background(callback=self._on_sync_finished, force=True)

    def _on_sync_finished(self, result, error):
        self.stremio_sync_now_btn.set_sensitive(True)
        self._update_stremio_ui()
        if hasattr(self.win, "_update_continue_watching_section"):
            self.win._update_continue_watching_section()
        if hasattr(self.win, "main_stack"):
            curr_page = self.win.main_stack.get_visible_child_name()
            if curr_page in ("continue_watching", "favorites", "history") and hasattr(self.win, "_populate_local_db_page"):
                self.win._populate_local_db_page(curr_page)
        if hasattr(self.win, "_populate_addons"):
            self.win._populate_addons()
        if hasattr(self.win, "_ensure_all_menus_built"):
            self.win._ensure_all_menus_built()
