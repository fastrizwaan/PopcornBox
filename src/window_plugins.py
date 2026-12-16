# window_plugins.py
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

"""The Plugins pages: Nuvio repositories and scrapers, scraper settings and custom Python plugins."""

import os
import gi
from gettext import gettext as _
import time
from .loading_spinner import LoadingSpinner
from .utils import (
    logger,
)
import threading
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, GLib, Gtk


class PluginsMixin:
    """The Plugins pages: Nuvio repositories and scrapers, scraper settings and custom Python plugins."""

    def _setup_plugins_page(self):
        if not hasattr(self, "plugin_repos_listbox") or not self.plugin_repos_listbox:
            return

        from . import plugins

        self._syncing_plugin_switches = True
        try:
            self.plugin_enable_globally_row.set_active(plugins.is_plugins_enabled())
            self.plugin_group_by_repo_row.set_active(plugins.is_group_by_repository())
        finally:
            self._syncing_plugin_switches = False

        self.plugin_enable_globally_row.connect("notify::active", self._on_plugin_enable_globally_toggled)
        self.plugin_group_by_repo_row.connect("notify::active", self._on_plugin_group_by_repo_toggled)

        self.plugin_provider_search_entry.connect("search-changed", lambda *a: self.plugin_providers_listbox.invalidate_filter())
        self.plugin_provider_search_entry.connect("activate", lambda *a: self.plugin_providers_listbox.invalidate_filter())

        self.plugin_repo_url_entry.connect("activate", lambda *a: self._on_install_plugin_repo_clicked())

        self.plugin_providers_listbox.set_filter_func(self._plugin_provider_filter_func)
        self._setup_custom_plugins_page()

    def _populate_plugins(self):
        from . import plugins

        repos = plugins.get_installed_repositories()
        scrapers = plugins.get_all_scrapers()

        repo_count = len(repos)
        scraper_count = len(scrapers)
        self.plugin_badge_repos.set_label(f"{repo_count} repo{'s' if repo_count != 1 else ''}")
        self.plugin_badge_providers.set_label(f"{scraper_count} provider{'s' if scraper_count != 1 else ''}")

        enabled = plugins.is_plugins_enabled()
        if enabled:
            self.plugin_badge_status.set_label(_("Plugins enabled"))
            self.plugin_badge_status.remove_css_class("plugin-disabled")
            self.plugin_badge_status.add_css_class("plugin-enabled")
        else:
            self.plugin_badge_status.set_label(_("Plugins disabled"))
            self.plugin_badge_status.remove_css_class("plugin-enabled")
            self.plugin_badge_status.add_css_class("plugin-disabled")

        self._syncing_plugin_switches = True
        try:
            self.plugin_enable_globally_row.set_active(enabled)
            self.plugin_group_by_repo_row.set_active(plugins.is_group_by_repository())
        finally:
            self._syncing_plugin_switches = False

        while self.plugin_repos_listbox.get_first_child() is not None:
            self.plugin_repos_listbox.remove(self.plugin_repos_listbox.get_first_child())

        if not repos:
            empty_row = Adw.ActionRow(
                title=_("No repositories installed"),
                subtitle=_("Add a repository manifest URL above to install plugin providers.")
            )
            empty_row.set_sensitive(False)
            self.plugin_repos_listbox.append(empty_row)
        else:
            for repo in repos:
                manifest_url = repo.get("manifest_url", "")
                repo_name = repo.get("name", "Unknown") or "Unknown"
                repo_desc = repo.get("description") or manifest_url
                count = repo.get("scraper_count", 0)

                row = Adw.ActionRow(
                    title=GLib.markup_escape_text(repo_name),
                    subtitle=GLib.markup_escape_text(repo_desc)
                )

                icon = Gtk.Image.new_from_icon_name("software-properties-symbolic")
                icon.set_pixel_size(18)
                row.add_prefix(icon)

                suffix_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)

                count_label = Gtk.Label(label=f"{count} provider{'s' if count != 1 else ''}", valign=Gtk.Align.CENTER)
                count_label.add_css_class("dim-label")
                count_label.add_css_class("caption")
                suffix_box.append(count_label)

                if manifest_url:
                    suffix_box.append(self._copy_repo_url_button(manifest_url))

                ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Refresh repository"), valign=Gtk.Align.CENTER)
                ref_btn.add_css_class("flat")
                ref_btn.add_css_class("circular")
                ref_btn.connect("clicked", lambda b, u=manifest_url: self._on_refresh_single_plugin_repo(u))
                suffix_box.append(ref_btn)

                del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=_("Remove repository"), valign=Gtk.Align.CENTER)
                del_btn.add_css_class("flat")
                del_btn.add_css_class("circular")
                del_btn.connect("clicked", lambda b, u=manifest_url, n=repo_name: self._on_remove_plugin_repo(u, n))
                suffix_box.append(del_btn)

                row.add_suffix(suffix_box)
                self.plugin_repos_listbox.append(row)

        self._populate_plugin_providers_list(scrapers)

    def _populate_plugin_providers_list(self, scrapers=None):
        from . import plugins

        while self.plugin_providers_listbox.get_first_child() is not None:
            self.plugin_providers_listbox.remove(self.plugin_providers_listbox.get_first_child())

        if scrapers is None:
            scrapers = plugins.get_all_scrapers()

        if not scrapers:
            empty_row = Adw.ActionRow(
                title=_("No providers available"),
                subtitle=_("Install a plugin repository above to load providers.")
            )
            empty_row.set_sensitive(False)
            self.plugin_providers_listbox.append(empty_row)
            return

        repo_names = {r.get("manifest_url"): r.get("name", "Plugin Repo") for r in plugins.get_installed_repositories()}

        for scraper in scrapers:
            s_id = scraper.get("id")
            s_name = scraper.get("name") or scraper.get("raw_id") or "Provider"
            s_desc = scraper.get("description") or ""
            repo_name = repo_names.get(scraper.get("repository_url"), "Plugin Repo")
            supported_types = scraper.get("supported_types") or ["movie", "tv"]
            types_str = " | ".join(supported_types)
            version = scraper.get("version", "1.0.0")

            escaped_repo = GLib.markup_escape_text(f"[{repo_name}]")
            escaped_name = GLib.markup_escape_text(s_name)
            escaped_desc = GLib.markup_escape_text(s_desc)

            row = Adw.ActionRow()
            row.set_use_markup(True)
            row.set_title(f"<span foreground='#3584e4' font_weight='bold'>{escaped_repo}</span>  <b>{escaped_name}</b>")
            if escaped_desc:
                row.set_subtitle(escaped_desc)

            row._provider_name = s_name.lower()
            row._provider_desc = s_desc.lower()
            row._repo_name = repo_name.lower()
            row._supported_types = [t.lower() for t in supported_types]

            pfx = Gtk.Image.new_from_icon_name("application-x-addon-symbolic")
            pfx.set_pixel_size(18)
            pfx.add_css_class("accent")
            row.add_prefix(pfx)

            sfx = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)

            if types_str:
                type_badge = Gtk.Label(label=types_str, valign=Gtk.Align.CENTER)
                type_badge.add_css_class("plugin-tag-label")
                sfx.append(type_badge)

            ver_badge = Gtk.Label(label=f"v{version}", valign=Gtk.Align.CENTER)
            ver_badge.add_css_class("dim-label")
            ver_badge.add_css_class("caption")
            sfx.append(ver_badge)

            if plugins.scraper_has_settings(scraper):
                cfg_btn = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
                cfg_btn.set_valign(Gtk.Align.CENTER)
                cfg_btn.add_css_class("flat")
                cfg_btn.add_css_class("circular")
                cfg_btn.set_tooltip_text(_("Provider Settings"))
                cfg_btn.connect("clicked", lambda b, sid=s_id, sn=s_name: self._on_plugin_settings_clicked(sid, sn))
                sfx.append(cfg_btn)

            if scraper.get("repository_url"):
                sfx.append(self._copy_repo_url_button(scraper["repository_url"]))

            test_btn = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER)
            test_btn.add_css_class("flat")
            test_btn.add_css_class("pill")
            test_btn.connect("clicked", lambda b, sid=s_id, sn=s_name: self._on_test_scraper_clicked(sid, sn, b))
            sfx.append(test_btn)

            sw = Gtk.Switch(valign=Gtk.Align.CENTER)
            sw.set_active(bool(scraper.get("enabled", True)))
            sw.connect("notify::active", lambda s, p, sid=s_id: self._on_scraper_switch_toggled(s, sid))
            sfx.append(sw)

            row.add_suffix(sfx)
            self.plugin_providers_listbox.append(row)

    def _plugin_provider_filter_func(self, row):
        if not hasattr(self, "plugin_provider_search_entry") or not self.plugin_provider_search_entry:
            return True
        text = self.plugin_provider_search_entry.get_text().strip().lower()
        if not text:
            return True
        p_name = getattr(row, "_provider_name", "")
        p_desc = getattr(row, "_provider_desc", "")
        r_name = getattr(row, "_repo_name", "")
        types = getattr(row, "_supported_types", [])
        if text in p_name or text in p_desc or text in r_name or any(text in t for t in types):
            return True
        return False

    def _copy_repo_url_button(self, url):
        """A button copying a plugin repository's URL, to share it or add it
        on another device."""
        btn = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER)
        btn.add_css_class("flat")
        btn.add_css_class("circular")
        btn.set_tooltip_text(_("Copy repository URL"))

        def on_copy(_b, u=url):
            self.get_clipboard().set(u)
            self._show_toast(_("Copied repository URL to clipboard"))

        btn.connect("clicked", on_copy)
        return btn

    def _on_install_plugin_repo_clicked(self, *args):
        url = self.plugin_repo_url_entry.get_text().strip()
        if not url:
            self._show_toast(_("Please enter a repository URL"))
            return

        self.plugin_install_status_label.set_text(_("Installing plugin repository..."))
        self.plugin_install_status_label.set_visible(True)
        self.plugin_install_repo_btn.set_sensitive(False)

        def worker():
            from . import plugins
            success, msg, _info = plugins.install_repository(url)

            def apply_result():
                self.plugin_install_repo_btn.set_sensitive(True)
                if success:
                    self.plugin_repo_url_entry.set_text("")
                    self.plugin_install_status_label.set_visible(False)
                    self._populate_plugins()
                    self._on_stream_sources_changed()
                    self._show_toast(msg)
                else:
                    self.plugin_install_status_label.set_text(msg)
                    self.plugin_install_status_label.set_visible(True)
                    self._show_toast(msg)
                return False

            GLib.idle_add(apply_result)

        threading.Thread(target=worker, daemon=True, name="PluginRepoInstall").start()

    def _on_refresh_single_plugin_repo(self, manifest_url):
        self._show_toast(_("Refreshing repository..."))

        def worker():
            from . import plugins
            success, msg, _info = plugins.refresh_repository(manifest_url)

            def apply_result():
                self._populate_plugins()
                self._on_stream_sources_changed()
                self._show_toast(msg)
                return False

            GLib.idle_add(apply_result)

        threading.Thread(target=worker, daemon=True, name="PluginRepoRefresh").start()

    def _on_refresh_all_plugin_repos_clicked(self, *args):
        self._show_toast(_("Refreshing all plugin repositories..."))

        def worker():
            from . import plugins
            repos = plugins.get_installed_repositories()
            count = 0
            for r in repos:
                u = r.get("manifest_url")
                if u:
                    ok, _msg, _info = plugins.refresh_repository(u)
                    if ok:
                        count += 1

            def apply_result():
                self._populate_plugins()
                self._on_stream_sources_changed()
                self._show_toast(_("Refreshed %s repository(s)") % count)
                return False

            GLib.idle_add(apply_result)

        threading.Thread(target=worker, daemon=True, name="PluginRepoRefreshAll").start()

    def _on_remove_plugin_repo(self, manifest_url, repo_name):
        from . import plugins
        plugins.remove_repository(manifest_url)
        self._populate_plugins()
        self._on_stream_sources_changed()
        self._show_toast(_("Removed '%s'") % repo_name)

    def _on_custom_plugins_loaded(self):
        """Rebuild the Discover catalog dropdown after a background plugin load,
        keeping the catalog the user had selected if it still exists."""
        try:
            prev_items = list(getattr(self, "_discover_catalog_items", None) or [])
            dropdown = getattr(self, "catalog_dropdown", None)
            sel = dropdown.get_selected() if dropdown is not None else 0
            prev_url = prev_items[sel].get("manifest_url") if 0 <= sel < len(prev_items) else None
            self._refresh_nuvio_catalog_views()
            new_items = list(getattr(self, "_discover_catalog_items", None) or [])
            if dropdown is not None and prev_url:
                idx = next((i for i, it in enumerate(new_items) if it.get("manifest_url") == prev_url), None)
                if idx:
                    prior_sync = getattr(self, "_syncing_discover_toolbar", False)
                    self._syncing_discover_toolbar = True
                    try:
                        dropdown.set_selected(idx)
                    finally:
                        self._syncing_discover_toolbar = prior_sync
        except Exception as e:
            logger.debug(f"Refreshing catalogs after plugin load failed: {e}")
        return False

    def _refresh_nuvio_catalog_views(self):
        self._addons_dirty = True
        if hasattr(self, "_discover_catalog_list_cache") and isinstance(self._discover_catalog_list_cache, dict):
            self._discover_catalog_list_cache.clear()
        if hasattr(self, "_populate_discover_catalog_dropdown"):
            filter_type = getattr(self, "_current_discover_type", "all")
            self._populate_discover_catalog_dropdown(filter_type)
        if hasattr(self, "_update_supported_media_types"):
            self._update_supported_media_types()

    def _on_stream_sources_changed(self):
        """Plugins were switched, added or removed: stream lists already
        fetched (cached or shown on a details page) came from the old set."""
        from . import settings_sync
        self._refresh_nuvio_catalog_views()
        settings_sync.stream_sources_changed()

    def _on_test_scraper_clicked(self, scraper_id, scraper_name, test_btn):
        test_btn.set_sensitive(False)
        test_btn.set_label(_("Testing..."))

        def worker():
            from . import plugins
            started = time.time()
            success, count, err = plugins.test_scraper(scraper_id)
            elapsed_ms = int((time.time() - started) * 1000)

            def apply_result():
                test_btn.set_sensitive(True)
                test_btn.set_label(_("Test"))
                if success:
                    if count > 0:
                        self._show_toast(_(f"✓ {scraper_name}: {count} stream(s) found ({elapsed_ms}ms)"))
                    else:
                        self._show_toast(_(f"⚠ {scraper_name}: 0 streams found ({elapsed_ms}ms)"))
                else:
                    self._show_toast(_(f"✗ {scraper_name} test failed: {err}"))
                return False

            GLib.idle_add(apply_result)

        threading.Thread(target=worker, daemon=True, name="PluginScraperTest").start()

    def _on_plugin_settings_clicked(self, scraper_id, scraper_name):
        from . import plugins

        dialog = Adw.Dialog(
            title=_("%s Settings") % scraper_name,
            content_width=480,
            content_height=460,
        )
        toolbar_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _b: dialog.close())
        save_btn = Gtk.Button(label=_("Save"))
        save_btn.add_css_class("suggested-action")
        save_btn.set_sensitive(False)
        header.pack_start(cancel_btn)
        header.pack_end(save_btn)
        toolbar_view.add_top_bar(header)

        loading_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            vexpand=True,
        )
        spinner = LoadingSpinner(spinning=True)
        spinner.set_size_request(28, 28)
        loading_lbl = Gtk.Label(label=_("Loading provider settings..."))
        loading_lbl.add_css_class("dim-label")
        loading_box.append(spinner)
        loading_box.append(loading_lbl)
        toolbar_view.set_content(loading_box)
        dialog.set_child(toolbar_view)

        state = {"open": True, "extractors": []}
        dialog.connect("closed", lambda _d: state.__setitem__("open", False))

        def _on_save_clicked(_btn):
            new_settings = dict(plugins.get_scraper_settings(scraper_id) or {})
            for extractor in state["extractors"]:
                extractor(new_settings)
            plugins.save_scraper_settings(scraper_id, new_settings)
            plugins.clear_scraper_cooldown(scraper_id)
            dialog.close()
            self._show_toast(_("Saved settings for %s") % scraper_name)

        save_btn.connect("clicked", _on_save_clicked)
        dialog.present(self)

        def worker():
            fields = plugins.get_scraper_on_settings(scraper_id)
            current = dict(plugins.get_scraper_settings(scraper_id) or {})

            def build_form():
                if not state["open"]:
                    return False

                page = Adw.PreferencesPage()
                group = Adw.PreferencesGroup(title=_("Provider Configuration"))
                has_plugin_fields = False

                for field in fields or []:
                    if not isinstance(field, dict):
                        continue
                    f_type = str(field.get("type") or "text").strip().lower()
                    f_key = str(field.get("key") or field.get("id") or field.get("name") or "").strip()
                    f_label = str(field.get("label") or field.get("title") or f_key or "").strip()
                    f_desc = str(field.get("description") or field.get("subtitle") or "").strip()

                    if f_type in ("header", "info", "label", "description") or not f_key:
                        if f_label or f_desc:
                            info_row = Adw.ActionRow(title=f_label or f_desc)
                            if f_label and f_desc:
                                info_row.set_subtitle(f_desc)
                            group.add(info_row)
                            has_plugin_fields = True
                        continue

                    if f_key in current:
                        val = current[f_key]
                    elif "default" in field:
                        val = field.get("default")
                    else:
                        val = field.get("defaultValue")
                    options = field.get("options") if isinstance(field.get("options"), list) else []

                    if options or f_type in ("select", "dropdown", "enum", "choice"):
                        labels = []
                        values = []
                        for opt in options:
                            if isinstance(opt, dict):
                                labels.append(str(opt.get("label") or opt.get("name") or opt.get("value") or ""))
                                values.append(opt.get("value") if "value" in opt else opt.get("label"))
                            else:
                                labels.append(str(opt))
                                values.append(opt)
                        if labels:
                            combo = Adw.ComboRow(title=f_label)
                            if f_desc:
                                combo.set_subtitle(f_desc)
                            combo.set_model(Gtk.StringList.new(labels))
                            try:
                                sel_idx = values.index(val)
                            except ValueError:
                                sel_idx = 0
                            combo.set_selected(sel_idx)
                            group.add(combo)
                            has_plugin_fields = True
                            state["extractors"].append(
                                lambda out, k=f_key, c=combo, vs=values: out.__setitem__(
                                    k, vs[c.get_selected()] if 0 <= c.get_selected() < len(vs) else vs[0]
                                )
                            )
                            continue

                    if f_type in ("toggle", "switch", "boolean", "bool", "checkbox") or isinstance(val, bool):
                        sw_row = Adw.SwitchRow(title=f_label)
                        if f_desc:
                            sw_row.set_subtitle(f_desc)
                        sw_row.set_active(bool(val))
                        group.add(sw_row)
                        has_plugin_fields = True
                        state["extractors"].append(
                            lambda out, k=f_key, r=sw_row: out.__setitem__(k, bool(r.get_active()))
                        )
                        continue

                    is_secret = (
                        f_type in ("password", "secret", "token")
                        or any(tok in f_key.lower() for tok in ("password", "secret", "token", "cookie", "key"))
                    )
                    entry_row = Adw.PasswordEntryRow(title=f_label) if is_secret else Adw.EntryRow(title=f_label)
                    if val is not None:
                        entry_row.set_text(str(val))
                    group.add(entry_row)
                    has_plugin_fields = True
                    if f_type == "number":
                        def _extract_num(out, k=f_key, r=entry_row):
                            txt = r.get_text().strip()
                            try:
                                out[k] = float(txt) if "." in txt else int(txt)
                            except ValueError:
                                out[k] = txt
                        state["extractors"].append(_extract_num)
                    else:
                        state["extractors"].append(
                            lambda out, k=f_key, r=entry_row: out.__setitem__(k, r.get_text().strip())
                        )

                if not has_plugin_fields:
                    empty_row = Adw.ActionRow(
                        title=_("No custom fields exposed"),
                        subtitle=_("This provider does not define editable settings fields."),
                    )
                    group.add(empty_row)
                page.add(group)

                net_group = Adw.PreferencesGroup(
                    title=_("Network Permissions"),
                    description=_("Optional comma-separated hostnames added to the Deno network allowlist."),
                )
                hosts_val = current.get("allowed_hosts") or ""
                if isinstance(hosts_val, (list, tuple)):
                    hosts_val = ", ".join(str(h) for h in hosts_val if h)
                hosts_row = Adw.EntryRow(title=_("Allowed Hosts"))
                hosts_row.set_text(str(hosts_val))
                net_group.add(hosts_row)

                def _extract_hosts(out, r=hosts_row):
                    raw_h = r.get_text().strip()
                    parsed_h = [h.strip().lower() for h in raw_h.split(",") if h.strip()]
                    if parsed_h:
                        out["allowed_hosts"] = parsed_h
                    else:
                        out.pop("allowed_hosts", None)

                state["extractors"].append(_extract_hosts)
                page.add(net_group)

                toolbar_view.set_content(page)
                save_btn.set_sensitive(True)
                return False

            GLib.idle_add(build_form)

        threading.Thread(target=worker, daemon=True, name="PluginSettingsLoad").start()

    def _on_scraper_switch_toggled(self, switch, scraper_id):
        from . import plugins
        plugins.toggle_scraper(scraper_id, switch.get_active())
        self._on_stream_sources_changed()

    def _on_plugin_enable_globally_toggled(self, row, _pspec):
        if getattr(self, "_syncing_plugin_switches", False):
            return
        active = row.get_active()
        from . import plugins
        plugins.set_plugins_enabled(active)
        self._on_stream_sources_changed()
        if active:
            self.plugin_badge_status.set_label(_("Plugins enabled"))
            self.plugin_badge_status.remove_css_class("plugin-disabled")
            self.plugin_badge_status.add_css_class("plugin-enabled")
        else:
            self.plugin_badge_status.set_label(_("Plugins disabled"))
            self.plugin_badge_status.remove_css_class("plugin-enabled")
            self.plugin_badge_status.add_css_class("plugin-disabled")

    def _on_plugin_group_by_repo_toggled(self, row, _pspec):
        if getattr(self, "_syncing_plugin_switches", False):
            return
        active = row.get_active()
        from . import plugins
        plugins.set_group_by_repository(active)
        self._on_stream_sources_changed()

    # --- Custom Drop-in Plugins UI Support ---

    def _setup_custom_plugins_page(self):
        if not hasattr(self, "custom_plugin_listbox") or not self.custom_plugin_listbox:
            return

        from . import custom_plugins

        self._syncing_custom_plugin_switches = True
        try:
            self.custom_plugin_enable_globally_row.set_active(custom_plugins.is_custom_plugins_enabled())
        finally:
            self._syncing_custom_plugin_switches = False

        self.custom_plugin_enable_globally_row.connect("notify::active", self._on_custom_plugin_enable_globally_toggled)
        self.custom_plugin_open_folder_row.connect("activated", lambda *a: custom_plugins.open_plugins_directory(self))
        self.custom_plugin_import_row.connect("activated", self._on_custom_plugin_import_clicked)
        self.custom_plugin_url_row.connect("apply", self._on_custom_plugin_url_apply)
        self.custom_plugin_refresh_btn.connect("clicked", self._on_custom_plugin_refresh_clicked)
        # Same filter as the Plugins page's provider list.
        search = getattr(self, "custom_plugin_search_entry", None)
        if search is not None:
            search.connect("search-changed", lambda *a: self.custom_plugin_listbox.invalidate_filter())
            search.connect("activate", lambda *a: self.custom_plugin_listbox.invalidate_filter())
            self.custom_plugin_listbox.set_filter_func(self._custom_plugin_filter_func)
        # Plugins load in the background at startup; rebuild catalog lists once they are ready.
        custom_plugins.add_load_listener(lambda _scrapers: GLib.idle_add(self._on_custom_plugins_loaded))
        self._build_custom_plugin_repos_section()

    # --- Custom plugin repositories (manifest.json) ---

    def _build_custom_plugin_repos_section(self):
        """A REPOSITORIES section above the plugin list: add a repository by its
        manifest URL, check it for updates, update or remove it."""
        local_box = self.custom_plugin_listbox.get_parent()
        container = local_box.get_parent() if local_box is not None else None
        if container is None or getattr(self, "custom_plugin_repo_listbox", None) is not None:
            return

        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header = Gtk.Box(spacing=8)
        title = Gtk.Label(label=_("REPOSITORIES"), xalign=0, hexpand=True)
        title.add_css_class("heading")
        title.add_css_class("dim-label")
        header.append(title)
        check_btn = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER)
        check_btn.add_css_class("flat")
        check_btn.add_css_class("circular")
        check_btn.set_tooltip_text(_("Check repositories for updates"))
        check_btn.connect("clicked", self._on_custom_repo_check_all_clicked)
        header.append(check_btn)
        section.append(header)

        hint = Gtk.Label(
            label=_("Install plugins from a repository's manifest.json. PopcornBox checks for new "
                    "versions and lists them here; nothing is updated until you press Update."),
            xalign=0, wrap=True,
        )
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        section.append(hint)

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        entry = Adw.EntryRow(title=_("Add repository (manifest.json URL)"), show_apply_button=True)
        entry.set_input_purpose(Gtk.InputPurpose.URL)
        entry.connect("apply", self._on_custom_repo_add_apply)
        listbox.append(entry)
        section.append(listbox)

        container.insert_child_after(section, local_box.get_prev_sibling())
        self.custom_plugin_repo_listbox = listbox
        self.custom_plugin_repo_entry = entry
        self.custom_plugin_repo_check_btn = check_btn
        self._custom_repo_rows = []
        self._refresh_custom_plugin_repos_ui()

    def _refresh_custom_plugin_repos_ui(self):
        listbox = getattr(self, "custom_plugin_repo_listbox", None)
        if listbox is None:
            return
        from . import custom_plugin_repos
        for row in getattr(self, "_custom_repo_rows", []):
            listbox.remove(row)
        self._custom_repo_rows = []

        for repo in custom_plugin_repos.get_repositories():
            url = repo["url"]
            installed = repo.get("installed") or {}
            updates = repo.get("updates") or []
            row = Adw.ExpanderRow()
            row.set_title(GLib.markup_escape_text(repo.get("name") or url))
            bits = [f"{len(installed)} plugin{'s' if len(installed) != 1 else ''}"]
            if repo.get("version"):
                bits.append(f"v{repo['version']}")
            if repo.get("error"):
                bits.append(_("check failed: {error}").format(error=repo["error"]))
            elif updates:
                bits.append(_("{count} update(s) available").format(count=len(updates)))
            bits.append(url)
            row.set_subtitle(GLib.markup_escape_text(" · ".join(bits)))
            row.set_subtitle_lines(2)

            icon = Gtk.Image.new_from_icon_name("folder-download-symbolic")
            icon.set_pixel_size(18)
            icon.add_css_class("accent")
            row.add_prefix(icon)

            if updates:
                upd = Gtk.Button(label=_("Update"), valign=Gtk.Align.CENTER)
                upd.add_css_class("suggested-action")
                upd.add_css_class("pill")
                upd.connect("clicked", lambda b, u=url: self._on_custom_repo_update_clicked(u, b))
                row.add_suffix(upd)
            row.add_suffix(self._copy_repo_url_button(url))
            chk = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER)
            chk.add_css_class("flat")
            chk.add_css_class("circular")
            chk.set_tooltip_text(_("Check for updates"))
            chk.connect("clicked", lambda b, u=url: self._on_custom_repo_check_clicked(u, b))
            row.add_suffix(chk)
            rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER)
            rm.add_css_class("flat")
            rm.add_css_class("circular")
            rm.set_tooltip_text(_("Remove repository and its plugins"))
            rm.connect("clicked", lambda b, r=repo: self._on_custom_repo_remove_clicked(r))
            row.add_suffix(rm)

            kinds = {"new": _("new"), "update": _("update"), "removed": _("removed"), "missing": _("missing file")}
            for change in updates:
                arrow = " → ".join(v for v in (change.get("from"), change.get("to")) if v)
                child = Adw.ActionRow(
                    title=GLib.markup_escape_text(change.get("name") or change.get("id")),
                    subtitle=GLib.markup_escape_text(f"{kinds.get(change.get('kind'), change.get('kind'))}"
                                                     + (f" · {arrow}" if arrow else "")),
                )
                row.add_row(child)
            for pid, info in sorted(installed.items(), key=lambda kv: str(kv[1].get("name") or kv[0]).lower()):
                child = Adw.ActionRow(
                    title=GLib.markup_escape_text(info.get("name") or pid),
                    subtitle=GLib.markup_escape_text(f"v{info.get('version', '')} · {info.get('filename', '')}"),
                )
                row.add_row(child)

            listbox.append(row)
            self._custom_repo_rows.append(row)

    def _after_custom_repo_change(self, ok, msg):
        self._refresh_custom_plugin_repos_ui()
        self._populate_custom_plugins()
        if ok:
            self._on_stream_sources_changed()
        self._show_toast(msg)
        return False

    def _on_custom_repo_add_apply(self, row, *args):
        url = row.get_text().strip()
        if not url:
            self._show_toast(_("Enter the URL of a repository's manifest.json"))
            return
        row.set_sensitive(False)

        def worker():
            from . import custom_plugin_repos
            try:
                manifest = custom_plugin_repos.fetch_manifest(url)
                error = None
            except Exception as e:
                manifest, error = None, str(e)
            GLib.idle_add(lambda: (self._confirm_custom_repo_install(row, manifest, error), False)[1])

        threading.Thread(target=worker, daemon=True, name="CustomRepoManifest").start()

    def _confirm_custom_repo_install(self, row, manifest, error):
        row.set_sensitive(True)
        if error:
            self._show_toast(error)
            return
        from . import custom_plugins
        names = ", ".join(p["name"] for p in manifest["plugins"][:12])
        if len(manifest["plugins"]) > 12:
            names += ", …"
        if custom_plugins.is_sandbox_available():
            safety = _("Plugins run in a sandbox with network access but no access to your files.")
        else:
            safety = _("Plugins are Python scripts that run with your user account's permissions.")
        body = _("{name}{author}\n{url}\n\n{count} plugin(s): {names}\n\n{safety}\n\n"
                 "Only add repositories from authors you trust.").format(
            name=manifest["name"],
            author=_(" by {author}").format(author=manifest["author"]) if manifest.get("author") else "",
            url=manifest["url"], count=len(manifest["plugins"]), names=names, safety=safety,
        )
        if manifest.get("skipped"):
            body += "\n\n" + _("Not compatible, skipped: {list}").format(list=", ".join(manifest["skipped"]))
        dlg = Adw.MessageDialog(heading=_("Add Plugin Repository?"), body=body, transient_for=self)
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("install", _("Install"))
        dlg.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_d, response):
            if response != "install":
                return
            row.set_sensitive(False)
            self._show_toast(_("Installing {name}…").format(name=manifest["name"]))

            def worker():
                from . import custom_plugin_repos
                ok, msg = custom_plugin_repos.install_repository(manifest["url"])

                def apply():
                    row.set_sensitive(True)
                    if ok:
                        row.set_text("")
                    return self._after_custom_repo_change(ok, msg)

                GLib.idle_add(apply)

            threading.Thread(target=worker, daemon=True, name="CustomRepoInstall").start()

        dlg.connect("response", on_response)
        dlg.present()

    def _on_custom_repo_check_clicked(self, url, button):
        button.set_sensitive(False)

        def worker():
            from . import custom_plugin_repos
            ok, result = custom_plugin_repos.check_repository(url)
            if ok:
                msg = (_("{count} update(s) available").format(count=len(result)) if result
                       else _("Repository is up to date"))
            else:
                msg = result

            def apply():
                self._refresh_custom_plugin_repos_ui()
                self._show_toast(msg)
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="CustomRepoCheck").start()

    def _on_custom_repo_check_all_clicked(self, button):
        from . import custom_plugin_repos
        repos = custom_plugin_repos.get_repositories()
        if not repos:
            self._show_toast(_("No plugin repositories added"))
            return
        button.set_sensitive(False)

        def worker():
            total = 0
            for repo in repos:
                ok, result = custom_plugin_repos.check_repository(repo["url"])
                if ok:
                    total += len(result)

            def apply():
                button.set_sensitive(True)
                self._refresh_custom_plugin_repos_ui()
                self._show_toast(_("{count} update(s) available").format(count=total) if total
                                 else _("All repositories are up to date"))
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True, name="CustomRepoCheckAll").start()

    def _on_custom_repo_update_clicked(self, url, button):
        button.set_sensitive(False)
        self._show_toast(_("Updating plugins…"))

        def worker():
            from . import custom_plugin_repos
            ok, msg = custom_plugin_repos.update_repository(url)
            GLib.idle_add(self._after_custom_repo_change, ok, msg)

        threading.Thread(target=worker, daemon=True, name="CustomRepoUpdate").start()

    def _on_custom_repo_remove_clicked(self, repo):
        count = len(repo.get("installed") or {})
        dlg = Adw.MessageDialog(
            heading=_("Remove Repository?"),
            body=_("{name} and its {count} plugin(s) will be removed.").format(
                name=repo.get("name") or repo["url"], count=count),
            transient_for=self,
        )
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("remove", _("Remove"))
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, response):
            if response != "remove":
                return

            def worker():
                from . import custom_plugin_repos
                ok, msg = custom_plugin_repos.remove_repository(repo["url"])
                GLib.idle_add(self._after_custom_repo_change, ok, msg)

            threading.Thread(target=worker, daemon=True, name="CustomRepoRemove").start()

        dlg.connect("response", on_response)
        dlg.present()

    def _populate_custom_plugins(self):
        if not hasattr(self, "custom_plugin_listbox") or not self.custom_plugin_listbox:
            return

        from . import custom_plugins

        scrapers = custom_plugins.get_all_custom_scrapers()
        installed_count = len(scrapers)
        active_count = len([s for s in scrapers if s.get("enabled")])

        self.custom_plugin_badge_installed.set_label(f"{installed_count} installed")
        self.custom_plugin_badge_active.set_label(f"{active_count} active")

        enabled = custom_plugins.is_custom_plugins_enabled()
        if enabled:
            self.custom_plugin_badge_status.set_label(_("Custom plugins enabled"))
            self.custom_plugin_badge_status.remove_css_class("plugin-disabled")
            self.custom_plugin_badge_status.add_css_class("plugin-enabled")
        else:
            self.custom_plugin_badge_status.set_label(_("Custom plugins disabled"))
            self.custom_plugin_badge_status.remove_css_class("plugin-enabled")
            self.custom_plugin_badge_status.add_css_class("plugin-disabled")

        self._syncing_custom_plugin_switches = True
        try:
            self.custom_plugin_enable_globally_row.set_active(enabled)
        finally:
            self._syncing_custom_plugin_switches = False

        while self.custom_plugin_listbox.get_first_child() is not None:
            self.custom_plugin_listbox.remove(self.custom_plugin_listbox.get_first_child())

        if not scrapers:
            empty_row = Adw.ActionRow(
                title=_("No custom plugins installed"),
                subtitle=_("Click 'Open Plugins Folder' above to add .py plugins, or click 'Import Plugins' to add a .py or .zip.")
            )
            empty_row.set_sensitive(False)
            self.custom_plugin_listbox.append(empty_row)
            return

        for scraper in scrapers:
            s_id = scraper.get("id")
            s_name = scraper.get("name") or s_id
            s_desc = scraper.get("description") or ""
            filename = scraper.get("filename") or ""
            version = scraper.get("version", "1.0.0")
            media_types = scraper.get("media_types") or ["movie"]
            types_str = " | ".join(media_types)

            repo_name = scraper.get("repo_name") or scraper.get("repo_url")
            origin = _("{file}, from {repo}").format(file=filename, repo=repo_name) if repo_name else filename
            escaped_name = GLib.markup_escape_text(s_name)
            escaped_desc = GLib.markup_escape_text(f"{s_desc} ({origin})" if s_desc else origin)

            row = Adw.ActionRow()
            row.set_use_markup(True)
            row.set_title(f"<b>{escaped_name}</b>")
            if escaped_desc:
                row.set_subtitle(escaped_desc)
            # Matched by the "Filter providers..." entry.
            row._filter_text = " ".join(
                str(x) for x in (s_name, s_desc, filename, s_id, repo_name, *media_types,
                                 *(scraper.get("capabilities") or [])) if x
            ).lower()

            pfx = Gtk.Image.new_from_icon_name("text-x-script-symbolic")
            pfx.set_pixel_size(18)
            pfx.add_css_class("accent")
            row.add_prefix(pfx)

            sfx = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)

            if types_str:
                type_badge = Gtk.Label(label=types_str, valign=Gtk.Align.CENTER)
                type_badge.add_css_class("plugin-tag-label")
                sfx.append(type_badge)

            ver_badge = Gtk.Label(label=f"v{version}", valign=Gtk.Align.CENTER)
            ver_badge.add_css_class("dim-label")
            ver_badge.add_css_class("caption")
            sfx.append(ver_badge)

            if scraper.get("repo_url"):
                sfx.append(self._copy_repo_url_button(scraper["repo_url"]))

            test_btn = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER)
            test_btn.add_css_class("flat")
            test_btn.add_css_class("pill")
            test_btn.connect("clicked", lambda b, sid=s_id, sn=s_name: self._on_test_custom_scraper_clicked(sid, sn, b))
            sfx.append(test_btn)

            # Repository plugins go away with their repository (REPOSITORIES above).
            if not repo_name:
                del_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER)
                del_btn.add_css_class("flat")
                del_btn.add_css_class("circular")
                del_btn.set_tooltip_text(_("Delete plugin"))
                del_btn.connect("clicked", lambda b, fn=filename, sid=s_id: self._on_delete_custom_scraper_clicked(fn or sid))
                sfx.append(del_btn)

            caps = scraper.get("capabilities") or []
            cap_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, valign=Gtk.Align.CENTER)
            cap_box.add_css_class("linked")
            cap_labels = {"stream": _("Stream"), "catalog": _("Catalog")}
            cap_tips = {
                "stream": _("Use this plugin to find playable streams"),
                "catalog": _("Show this plugin's catalogs for browsing"),
            }
            sw = Gtk.Switch(valign=Gtk.Align.CENTER)
            sw.set_active(bool(scraper.get("enabled", True)))
            row_ctl = {"switch": sw, "cap_box": cap_box, "pills": {}, "syncing": False}
            for cap in ("stream", "catalog"):
                if cap not in caps:
                    continue
                tb = Gtk.ToggleButton(label=cap_labels[cap], valign=Gtk.Align.CENTER)
                tb.add_css_class("caption")
                tb.set_tooltip_text(cap_tips[cap])
                tb.set_active(bool(scraper.get(f"{cap}_enabled", True)))
                tb.connect("toggled", lambda b, sid=s_id, c=cap, ctl=row_ctl: self._on_custom_scraper_capability_toggled(b, sid, c, ctl))
                row_ctl["pills"][cap] = tb
                cap_box.append(tb)
            if row_ctl["pills"]:
                cap_box.set_sensitive(sw.get_active())
                sfx.append(cap_box)

            sw.connect("notify::active", lambda s, p, sid=s_id, ctl=row_ctl: self._on_custom_scraper_switch_toggled(s, sid, ctl))
            sfx.append(sw)

            row.add_suffix(sfx)
            self.custom_plugin_listbox.append(row)

    def _custom_plugin_filter_func(self, row):
        """Rows whose name, description, file, media types or capabilities
        contain every word typed in the filter (empty filter: all rows)."""
        entry = getattr(self, "custom_plugin_search_entry", None)
        text = entry.get_text().strip().lower() if entry is not None else ""
        if not text:
            return True
        haystack = getattr(row, "_filter_text", None)
        if haystack is None:
            return True  # the "no plugins" placeholder
        return all(word in haystack for word in text.split())

    def _on_custom_plugin_enable_globally_toggled(self, row, _pspec):
        if getattr(self, "_syncing_custom_plugin_switches", False):
            return
        active = row.get_active()
        from . import custom_plugins
        custom_plugins.set_custom_plugins_enabled(active)
        self._on_stream_sources_changed()
        if active:
            self.custom_plugin_badge_status.set_label(_("Custom plugins enabled"))
            self.custom_plugin_badge_status.remove_css_class("plugin-disabled")
            self.custom_plugin_badge_status.add_css_class("plugin-enabled")
        else:
            self.custom_plugin_badge_status.set_label(_("Custom plugins disabled"))
            self.custom_plugin_badge_status.remove_css_class("plugin-enabled")
            self.custom_plugin_badge_status.add_css_class("plugin-disabled")

    def _on_custom_plugin_refresh_clicked(self, *args):
        self._show_toast(_("Reloading custom plugins…"))
        self._trigger_custom_plugin_reload(show_toast=True)

    def _on_custom_plugin_import_clicked(self, *args):
        dialog = Gtk.FileDialog(title=_("Import Plugins"))
        filter_all = Gtk.FileFilter()
        filter_all.set_name(_("Plugins (*.py, *.zip)"))
        filter_all.add_pattern("*.py")
        filter_all.add_pattern("*.zip")
        filter_py = Gtk.FileFilter()
        filter_py.set_name(_("Python Files (*.py)"))
        filter_py.add_pattern("*.py")
        filter_zip = Gtk.FileFilter()
        filter_zip.set_name(_("Zip Archives (*.zip)"))
        filter_zip.add_pattern("*.zip")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        for f in (filter_all, filter_py, filter_zip):
            filters.append(f)
        dialog.set_filters(filters)

        def on_open_response(d, result):
            try:
                file = d.open_finish(result)
                if not file:
                    return
                path = file.get_path()
                if not path:
                    return

                from . import custom_plugins
                fname = os.path.basename(path)

                def do_import():
                    self._show_toast(_("Importing plugins…"))

                    def worker():
                        ok, msg = custom_plugins.import_plugin_file(path)

                        def apply():
                            self._populate_custom_plugins()
                            if ok:
                                self._on_stream_sources_changed()
                            self._show_toast(msg)
                            return False

                        GLib.idle_add(apply)

                    threading.Thread(target=worker, daemon=True, name="CustomPluginImport").start()

                if fname.lower().endswith(".zip"):
                    body = _(
                        "'{name}' contains Python scripts. They run sandboxed in the Flatpak, but can still reach the network.\n\n"
                        "Only import plugins from authors and sources you trust."
                    )
                else:
                    body = _(
                        "'{name}' is a Python script. It runs sandboxed in the Flatpak, but can still reach the network.\n\n"
                        "Only import plugins from authors and sources you trust."
                    )
                confirm_dlg = Adw.MessageDialog(
                    heading=_("Import Custom Plugins?"),
                    body=body.format(name=fname),
                    transient_for=self,
                )
                confirm_dlg.add_response("cancel", _("Cancel"))
                confirm_dlg.add_response("import", _("Import"))
                confirm_dlg.set_response_appearance("import", Adw.ResponseAppearance.SUGGESTED)

                def on_confirm(dlg, response):
                    if response == "import":
                        do_import()

                confirm_dlg.connect("response", on_confirm)
                confirm_dlg.present()
            except Exception as e:
                logger.error(f"Failed to import plugin: {e}")

        dialog.open(self, None, on_open_response)

    def _on_custom_plugin_url_apply(self, row, *args):
        url = row.get_text().strip()
        if not url:
            self._show_toast(_("Enter a link to a .zip or .py plugin"))
            return

        def do_install():
            row.set_sensitive(False)
            self._show_toast(_("Downloading plugins…"))

            def worker():
                from . import custom_plugins
                ok, msg = custom_plugins.import_plugin_url(url)

                def apply():
                    row.set_sensitive(True)
                    if ok:
                        row.set_text("")
                        self._on_stream_sources_changed()
                    self._populate_custom_plugins()
                    self._show_toast(msg)
                    return False

                GLib.idle_add(apply)

            threading.Thread(target=worker, daemon=True, name="CustomPluginUrlImport").start()

        confirm_dlg = Adw.MessageDialog(
            heading=_("Install Plugins from URL?"),
            body=_(
                "Plugins from this link are Python scripts. They run sandboxed in the Flatpak, but can still reach the network.\n\n"
                "Only install plugins from authors and sources you trust.\n\n{url}"
            ).format(url=url),
            transient_for=self,
        )
        confirm_dlg.add_response("cancel", _("Cancel"))
        confirm_dlg.add_response("install", _("Install"))
        confirm_dlg.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)
        confirm_dlg.connect("response", lambda d, r: do_install() if r == "install" else None)
        confirm_dlg.present()

    def _on_custom_scraper_switch_toggled(self, switch, scraper_id, row_ctl=None):
        if row_ctl and row_ctl.get("syncing"):
            return
        from . import custom_plugins
        custom_plugins.toggle_scraper(scraper_id, switch.get_active())
        if row_ctl:
            self._sync_custom_scraper_row(scraper_id, row_ctl)
        self._after_custom_plugin_toggle()

    def _sync_custom_scraper_row(self, scraper_id, row_ctl):
        """Reflect the stored plugin/capability state in one plugin row's widgets."""
        from . import custom_plugins
        enabled = custom_plugins.is_scraper_enabled(scraper_id)
        row_ctl["syncing"] = True
        try:
            row_ctl["switch"].set_active(enabled)
            for cap, pill in row_ctl["pills"].items():
                pill.set_active(custom_plugins.is_capability_enabled(scraper_id, cap))
            row_ctl["cap_box"].set_sensitive(enabled)
        finally:
            row_ctl["syncing"] = False

    def _after_custom_plugin_toggle(self):
        from . import custom_plugins
        scrapers = custom_plugins.get_all_custom_scrapers()
        active_count = len([s for s in scrapers if s.get("enabled")])
        self.custom_plugin_badge_active.set_label(f"{active_count} active")
        self._on_stream_sources_changed()

    def _on_custom_scraper_capability_toggled(self, button, scraper_id, capability, row_ctl):
        if row_ctl.get("syncing"):
            return
        from . import custom_plugins
        still_enabled = custom_plugins.toggle_capability(scraper_id, capability, button.get_active())
        self._sync_custom_scraper_row(scraper_id, row_ctl)
        if not still_enabled:
            self._show_toast(_("Stream and catalog are both off, so the plugin was disabled"))
        self._after_custom_plugin_toggle()

    def _on_delete_custom_scraper_clicked(self, filename_or_id):
        from . import custom_plugins
        ok, msg = custom_plugins.delete_plugin_file(filename_or_id)
        self._populate_custom_plugins()
        if ok:
            self._on_stream_sources_changed()
        self._show_toast(msg)

    def _on_test_custom_scraper_clicked(self, scraper_id, scraper_name, btn):
        btn.set_sensitive(False)
        btn.set_label(_("Testing..."))

        def worker():
            from . import custom_plugins
            started = time.time()
            success, count, msg = custom_plugins.test_custom_scraper(scraper_id)
            elapsed_ms = int((time.time() - started) * 1000)

            def apply_result():
                btn.set_sensitive(True)
                btn.set_label(_("Test"))
                if success:
                    if count > 0:
                        self._show_toast(_(f"✓ {scraper_name}: {count} stream(s) found ({elapsed_ms}ms)"))
                    else:
                        self._show_toast(_(f"⚠ {scraper_name}: 0 streams found ({elapsed_ms}ms)"))
                else:
                    self._show_toast(_(f"✗ {scraper_name} test failed: {msg}"))
                return False

            GLib.idle_add(apply_result)

        threading.Thread(target=worker, daemon=True, name="CustomScraperTest").start()
