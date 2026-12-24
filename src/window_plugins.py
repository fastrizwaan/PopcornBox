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
from gettext import gettext as _, ngettext
import time
from . import drag_move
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
        stack = getattr(self, "plugins_sub_stack", None)
        if stack is None or getattr(self, "plugin_repos_listbox", None) is not None:
            return
        from . import plugins
        from . import plugin_page_parts as parts

        self.plugin_enable_switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=plugins.is_plugins_enabled(),
                                               tooltip_text=_("Enable plugin providers globally"))
        page = parts.PluginPage("system-run-symbolic", _("Nuvio Plugins"),
                                _("Providers from Nuvio repositories that find more streams."),
                                self.plugin_enable_switch)
        self.plugin_add_bar = parts.AddBar(_("Paste a repository link"),
                                           lambda _e: self._on_install_plugin_repo_clicked(), _("Install"))
        self.plugin_repo_url_entry = self.plugin_add_bar.entry
        page.add_bar(self.plugin_add_bar, _("Plugins are made by third parties. Only add sources you trust."))

        self.plugin_providers_listbox = parts.list_box(
            _("No providers available"), _("Paste a repository link above to get started."))
        self.plugin_provider_search_entry = parts.search_entry(
            self.plugin_providers_listbox, self._plugin_provider_filter_func)
        self._plugin_providers_block, self.plugin_providers_count = page.section(
            _("Providers"), self.plugin_providers_listbox, self.plugin_provider_search_entry)

        self.plugin_repos_listbox = parts.list_box(
            _("No repositories installed"), _("Paste a repository link above to get started."),
            "folder-download-symbolic")
        self.plugin_refresh_all_btn = parts.icon_button(
            "view-refresh-symbolic", _("Refresh all repositories"), self._on_refresh_all_plugin_repos_clicked)
        _block, self.plugin_repos_count = page.section(_("Repositories"), self.plugin_repos_listbox,
                                                       self.plugin_refresh_all_btn)

        options = Adw.PreferencesGroup(title=_("Options"))
        self.plugin_group_by_repo_row = Adw.SwitchRow(
            title=_("Group plugin providers by repository"),
            subtitle=_("In Streams, show one provider per repository instead of one per source."),
            active=plugins.is_group_by_repository())
        options.add(self.plugin_group_by_repo_row)
        page.append(options)

        self._syncing_plugin_switches = False
        self.plugin_enable_switch.connect("notify::active", self._on_plugin_enable_globally_toggled)
        self.plugin_group_by_repo_row.connect("notify::active", self._on_plugin_group_by_repo_toggled)
        stack.add_titled_with_icon(page, "nuvio", _("Nuvio Plugins"), "system-run-symbolic")
        self._setup_custom_plugins_page()


    def _populate_plugins(self):
        if getattr(self, "plugin_repos_listbox", None) is None:
            return
        from . import plugins
        from . import plugin_page_parts as parts

        repos = plugins.get_installed_repositories()
        scrapers = plugins.get_all_scrapers()
        enabled = plugins.is_plugins_enabled()
        self._syncing_plugin_switches = True
        try:
            self.plugin_enable_switch.set_active(enabled)
            self.plugin_group_by_repo_row.set_active(plugins.is_group_by_repository())
        finally:
            self._syncing_plugin_switches = False
        parts.set_used(self._plugin_providers_block, enabled)
        self.plugin_repos_count.set_label(str(len(repos)) if repos else "")

        parts.clear(self.plugin_repos_listbox)
        for repo in repos:
            url = repo.get("manifest_url", "")
            name = repo.get("name") or _("Plugin Repo")
            count = int(repo.get("scraper_count") or 0)
            description = repo.get("description") if repo.get("description") != url else ""

            def items(u=url, n=name):
                return [(_("Refresh repository"), lambda _w: self._on_refresh_single_plugin_repo(u)),
                        (_("Copy repository URL"), lambda _w: self._copy_to_clipboard(u, _("Copied repository URL to clipboard"))),
                        None,
                        (_("Remove repository"), lambda _w: self._on_remove_plugin_repo(u, n), "destructive")]

            self.plugin_repos_listbox.append(parts.row(
                name, parts.summary(description, ngettext("{n} provider", "{n} providers", count).format(n=count), url),
                parts.MenuButton(items), icon_name="folder-download-symbolic"))
        parts.finish(self.plugin_repos_listbox)
        self._populate_plugin_providers_list(scrapers)

    def _populate_plugin_providers_list(self, scrapers=None):
        from . import plugins
        from . import plugin_page_parts as parts

        parts.clear(self.plugin_providers_listbox)
        if scrapers is None:
            scrapers = plugins.get_all_scrapers()
        self.plugin_providers_count.set_label(str(len(scrapers)) if scrapers else "")
        self.plugin_provider_search_entry.set_visible(len(scrapers) > 5)
        repo_names = {r.get("manifest_url"): r.get("name", _("Plugin Repo")) for r in plugins.get_installed_repositories()}

        for scraper in scrapers:
            s_id = scraper.get("id")
            s_name = scraper.get("name") or scraper.get("raw_id") or _("Provider")
            s_desc = scraper.get("description") or ""
            repo_name = repo_names.get(scraper.get("repository_url"), _("Plugin Repo"))
            types = scraper.get("supported_types") or ["movie", "tv"]

            def items(sid=s_id, sn=s_name, scraper=scraper):
                out = [(_("Test"), lambda w: self._on_test_scraper_clicked(sid, sn, w))]
                if plugins.scraper_has_settings(scraper):
                    out.append((_("Provider Settings"), lambda _w: self._on_plugin_settings_clicked(sid, sn)))
                if scraper.get("repository_url"):
                    out.append((_("Copy repository URL"), lambda _w, u=scraper["repository_url"]:
                                self._copy_to_clipboard(u, _("Copied repository URL to clipboard"))))
                return out

            switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=bool(scraper.get("enabled", True)))
            switch.connect("notify::active", lambda s, _p, sid=s_id: self._on_scraper_switch_toggled(s, sid))
            row = parts.row(s_name, parts.summary(s_desc, parts.media_types_text(types), repo_name),
                            switch, parts.MenuButton(items))
            row.set_tooltip_text(f"{s_name} v{scraper.get('version') or '1.0.0'}")
            row._provider_name = s_name.lower()
            row._provider_desc = s_desc.lower()
            row._repo_name = repo_name.lower()
            row._supported_types = [str(t).lower() for t in types]
            self.plugin_providers_listbox.append(row)
        parts.finish(self.plugin_providers_listbox)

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


    def _copy_to_clipboard(self, text, message):
        self.get_clipboard().set(text)
        self._show_toast(message)


    def _on_install_plugin_repo_clicked(self, *args):
        entry = self.plugin_repo_url_entry
        url = entry.get_text().strip()
        if not url:
            self._show_toast(_("Please enter a repository URL"))
            return
        entry.set_sensitive(False)

        def worker():
            from . import plugins
            success, msg, _info = plugins.install_repository(url)

            def apply_result():
                entry.set_sensitive(True)
                if success:
                    entry.set_text("")
                    self._populate_plugins()
                    self._on_stream_sources_changed()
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
            self._refresh_nuvio_catalog_views()
        except Exception as e:
            logger.debug(f"Refreshing catalogs after plugin load failed: {e}")
        return False

    def _refresh_nuvio_catalog_views(self):
        self._addons_dirty = True
        if hasattr(self, "_discover_catalog_list_cache") and isinstance(self._discover_catalog_list_cache, dict):
            self._discover_catalog_list_cache.clear()
        if hasattr(self, "_populate_discover_catalog_dropdown"):
            filter_type = getattr(self, "_current_discover_type", "all")
            from .window_discover_dropdowns import rebuild_catalog_dropdown
            rebuild_catalog_dropdown(self, filter_type)
        if hasattr(self, "_update_supported_media_types"):
            self._update_supported_media_types()

    def _on_stream_sources_changed(self):
        """Plugins were switched, added or removed: stream lists already
        fetched (cached or shown on a details page) came from the old set."""
        from . import settings_sync
        self._refresh_nuvio_catalog_views()
        settings_sync.stream_sources_changed()


    def _on_test_scraper_clicked(self, scraper_id, scraper_name, _widget=None):
        self._show_toast(_("Testing {name}…").format(name=scraper_name))

        def worker():
            from . import plugins
            started = time.time()
            success, count, err = plugins.test_scraper(scraper_id)
            elapsed_ms = int((time.time() - started) * 1000)
            GLib.idle_add(lambda: (self._show_test_result(scraper_name, success, count, err, elapsed_ms), False)[1])

        threading.Thread(target=worker, daemon=True, name="PluginScraperTest").start()

    def _show_test_result(self, name, success, count, error, elapsed_ms):
        if not success:
            self._show_toast(_("✗ {name} test failed: {error}").format(name=name, error=error))
        elif count > 0:
            self._show_toast(ngettext("✓ {name}: {n} stream found ({ms} ms)", "✓ {name}: {n} streams found ({ms} ms)",
                                      count).format(name=name, n=count, ms=elapsed_ms))
        else:
            self._show_toast(_("⚠ {name}: no streams found ({ms} ms)").format(name=name, ms=elapsed_ms))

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


    def _on_plugin_enable_globally_toggled(self, switch, _pspec):
        if getattr(self, "_syncing_plugin_switches", False):
            return
        from . import plugins
        from . import plugin_page_parts as parts
        plugins.set_plugins_enabled(switch.get_active())
        parts.set_used(self._plugin_providers_block, switch.get_active())
        self._on_stream_sources_changed()

    def _on_plugin_group_by_repo_toggled(self, row, _pspec):
        if getattr(self, "_syncing_plugin_switches", False):
            return
        active = row.get_active()
        from . import plugins
        plugins.set_group_by_repository(active)
        self._on_stream_sources_changed()

    # --- Custom Drop-in Plugins UI Support ---


    def _setup_custom_plugins_page(self):
        stack = getattr(self, "plugins_sub_stack", None)
        if stack is None or getattr(self, "custom_plugin_listbox", None) is not None:
            return
        from . import custom_plugins
        from . import plugin_page_parts as parts

        self.custom_plugin_enable_switch = Gtk.Switch(
            valign=Gtk.Align.CENTER, active=custom_plugins.is_custom_plugins_enabled(),
            tooltip_text=_("Enable custom scrapers globally"))
        more = parts.MenuButton(lambda: [
            (_("Import Plugins"), self._on_custom_plugin_import_clicked),
            (_("Open Plugins Folder"), lambda _w: custom_plugins.open_plugins_directory(self)),
            None,
            (_("Refresh Plugins"), self._on_custom_plugin_refresh_clicked),
            (_("Check repositories for updates"), self._on_custom_repo_check_all_clicked),
        ])
        page = parts.PluginPage("text-x-script-symbolic", _("Custom Plugins"),
                                _("Your own Python plugins, for streams and catalogs."),
                                self.custom_plugin_enable_switch, more)
        self.custom_plugin_add_bar = parts.AddBar(_("Paste a plugin or repository link"),
                                                  self._on_custom_plugin_link_added, _("Install"))
        self.custom_plugin_url_entry = self.custom_plugin_add_bar.entry
        page.add_bar(self.custom_plugin_add_bar,
                     _("Plugins are made by third parties. Only add sources you trust."))

        self.custom_plugin_listbox = parts.list_box(
            _("No custom plugins installed"), _("Paste a link above, import a file or open the plugins folder."),
            "text-x-script-symbolic")
        self.custom_plugin_search_entry = parts.search_entry(self.custom_plugin_listbox,
                                                             self._custom_plugin_filter_func)
        self._custom_plugins_block, self.custom_plugin_count = page.section(
            _("Installed"), self.custom_plugin_listbox, self.custom_plugin_search_entry)

        self.custom_plugin_repo_listbox = parts.list_box()
        self.custom_plugin_repo_check_btn = parts.icon_button(
            "view-refresh-symbolic", _("Check repositories for updates"), self._on_custom_repo_check_all_clicked)
        self._custom_repos_block, _count = page.section(_("Repositories"), self.custom_plugin_repo_listbox,
                                                        self.custom_plugin_repo_check_btn)
        page.security_note(_("Custom plugins are Python (.py) scripts. In the Flatpak they run in a sandbox with "
                             "network access but no access to your files; run from source, they have your user "
                             "account permissions. Only install plugins from authors and sources you trust."))

        self._syncing_custom_plugin_switches = False
        self.custom_plugin_enable_switch.connect("notify::active", self._on_custom_plugin_enable_globally_toggled)
        stack.add_titled_with_icon(page, "custom", _("Custom"), "text-x-script-symbolic")
        # Plugins load in the background at startup; rebuild catalog lists once they are ready.
        custom_plugins.add_load_listener(lambda _scrapers: GLib.idle_add(self._on_custom_plugins_loaded))
        self._custom_repo_rows = []
        self._refresh_custom_plugin_repos_ui()

    def _on_custom_plugin_link_added(self, entry):
        """A .py or .zip link installs plugins; anything else is a repository."""
        url = entry.get_text().strip()
        path = url.split("?", 1)[0].split("#", 1)[0].lower()
        if path.endswith((".py", ".zip")):
            self._on_custom_plugin_url_apply(entry)
        else:
            self._on_custom_repo_add_apply(entry)

    def _refresh_custom_plugin_repos_ui(self):
        listbox = getattr(self, "custom_plugin_repo_listbox", None)
        if listbox is None:
            return
        from . import custom_plugin_repos
        from . import plugin_page_parts as parts
        parts.clear(listbox)
        repos = custom_plugin_repos.get_repositories()
        self._custom_repos_block.set_visible(bool(repos))
        kinds = {"new": _("new"), "update": _("update"), "removed": _("removed"), "missing": _("missing file")}

        for repo in repos:
            url = repo["url"]
            installed = repo.get("installed") or {}
            updates = repo.get("updates") or []
            facts = [ngettext("{n} plugin", "{n} plugins", len(installed)).format(n=len(installed))]
            if repo.get("version"):
                facts.append(f"v{repo['version']}")
            if repo.get("error"):
                facts.append(_("check failed: {error}").format(error=repo["error"]))
            facts.append(url)
            update = None
            if updates:
                update = Gtk.Button(label=_("Update"), valign=Gtk.Align.CENTER)
                update.add_css_class("suggested-action")
                update.set_tooltip_text("\n".join(
                    f"{c.get('name') or c.get('id')}: {kinds.get(c.get('kind'), c.get('kind'))}"
                    + (" " + " → ".join(v for v in (c.get("from"), c.get("to")) if v) if c.get("from") or c.get("to") else "")
                    for c in updates))
                update.connect("clicked", lambda b, u=url: self._on_custom_repo_update_clicked(u, b))

            def items(u=url, r=repo):
                return [(_("Choose plugins…"), lambda _w: self._on_custom_repo_choose_clicked(u)),
                        (_("Check for updates"), lambda w: self._on_custom_repo_check_clicked(u, w)),
                        (_("Copy repository URL"), lambda _w: self._copy_to_clipboard(u, _("Copied repository URL to clipboard"))),
                        None,
                        (_("Remove repository and its plugins"), lambda _w: self._on_custom_repo_remove_clicked(r),
                         "destructive")]

            listbox.append(parts.row(repo.get("name") or url, parts.summary("", *facts), update,
                                     parts.MenuButton(items), icon_name="folder-download-symbolic"))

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
        self._open_custom_repo_picker(manifest, entry=row)

    def _open_custom_repo_picker(self, manifest, entry=None, record=None):
        """Tick the plugins to install from a repository. ``entry`` is the add
        field of a new repository, ``record`` an installed one: there the
        ticks are its installed plugins, and unticking one removes it."""
        from . import custom_plugins
        from . import plugin_page_parts as parts
        installed = (record or {}).get("installed") or {}

        win = Adw.Window(transient_for=self, modal=True, default_width=640, default_height=720,
                         title=_("Choose Plugins") if record else _("Add Plugin Repository?"))
        drag_move.allow(win)
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _b: win.close())
        header.pack_start(cancel)
        apply_btn = Gtk.Button(label=_("Apply") if record else _("Install"))
        apply_btn.add_css_class("suggested-action")
        header.pack_end(apply_btn)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        escape = Gtk.ShortcutController()
        escape.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("Escape"),
                                         action=Gtk.CallbackAction.new(lambda *_a: (win.close(), True)[1])))
        win.add_controller(escape)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                          margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        name = Gtk.Label(xalign=0, wrap=True, label=manifest["name"] + (
            _(" by {author}").format(author=manifest["author"]) if manifest.get("author") else ""))
        name.add_css_class("title-4")
        content.append(name)
        content.append(parts.caption(manifest["url"]))
        if not record:
            if custom_plugins.sandbox_blocked():
                safety = _("Plugins are off: this system doesn't allow the sandbox they run in "
                           "(bubblewrap). The Flatpak runs them.")
            elif custom_plugins.is_sandbox_available():
                safety = _("Plugins run in a sandbox with network access but no access to your files.")
            else:
                safety = _("Plugins are Python scripts that run with your user account's permissions.")
            content.append(parts.caption(safety + " " + _("Only add repositories from authors you trust.")))
        if manifest.get("skipped"):
            content.append(parts.caption(
                _("Not compatible, skipped: {list}").format(list=", ".join(manifest["skipped"]))))

        controls = Gtk.Box(spacing=8)
        search = Gtk.SearchEntry(placeholder_text=_("Filter plugins..."), hexpand=True)
        controls.append(search)
        toggle_all = Gtk.Button()
        controls.append(toggle_all)
        content.append(controls)

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START)
        listbox.add_css_class("boxed-list")
        listbox.add_css_class("plugin-list")
        checks = []  # (check, plugin, text the filter looks in)
        for p in manifest["plugins"]:
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, active=not record or p["id"] in installed)
            row = parts.row(p["name"], parts.summary(p["description"], parts.media_types_text(p["media_types"]),
                                                     f"v{p['version']}"),
                            parts.chip(_("installed")) if p["id"] in installed else None)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            row._filter_text = " ".join((p["name"], p["description"], *p["media_types"])).lower()
            listbox.append(row)
            checks.append((check, p, row._filter_text))

        def query():
            return search.get_text().strip().lower()

        def shown():
            return [check for check, _p, text in checks if query() in text]

        def chosen():
            return [p["id"] for check, p, _text in checks if check.get_active()]

        count = parts.caption("")

        def refresh(*_args):
            visible = shown()
            toggle_all.set_label(_("Select none") if visible and all(c.get_active() for c in visible)
                                 else _("Select all"))
            toggle_all.set_sensitive(bool(visible))
            ids = chosen()
            count.set_label(_("{n} of {total} selected").format(n=len(ids), total=len(checks)))
            apply_btn.set_sensitive(bool(ids) and (not record or set(ids) != set(installed)))

        def on_toggle_all(_b):
            # Only what the filter shows.
            visible = shown()
            on = not all(c.get_active() for c in visible)
            for check in visible:
                check.set_active(on)

        for check, _p, _text in checks:
            check.connect("toggled", refresh)
        toggle_all.connect("clicked", on_toggle_all)
        search.connect("search-changed", parts.filter_list(
            listbox, lambda r: query() in r._filter_text, lambda: bool(query())))
        search.connect("search-changed", refresh)
        refresh()

        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_child(listbox)
        content.append(scroller)
        content.append(count)
        toolbar.set_content(content)
        win.set_content(toolbar)

        def on_apply(_b):
            ids = chosen()
            win.close()
            if entry is not None:
                entry.set_sensitive(False)
            self._show_toast(_("Updating plugins…") if record
                             else _("Installing {name}…").format(name=manifest["name"]))

            def worker():
                from . import custom_plugin_repos
                change = custom_plugin_repos.update_repository if record else custom_plugin_repos.install_repository
                ok, msg = change(manifest["url"], ids)

                def done():
                    if entry is not None:
                        entry.set_sensitive(True)
                        if ok:
                            entry.set_text("")
                    return self._after_custom_repo_change(ok, msg)

                GLib.idle_add(done)

            threading.Thread(target=worker, daemon=True, name="CustomRepoInstall").start()

        apply_btn.connect("clicked", on_apply)
        win.present()

    def _on_custom_repo_choose_clicked(self, url):
        def worker():
            from . import custom_plugin_repos
            try:
                manifest, error = custom_plugin_repos.fetch_manifest(url), None
            except Exception as e:
                manifest, error = None, str(e)

            def show():
                record = custom_plugin_repos.get_repository(url)
                if error:
                    self._show_toast(error)
                elif record:
                    self._open_custom_repo_picker(manifest, record=record)
                return False

            GLib.idle_add(show)

        threading.Thread(target=worker, daemon=True, name="CustomRepoManifest").start()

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
        if getattr(self, "custom_plugin_listbox", None) is None:
            return
        from . import custom_plugins
        from . import plugin_page_parts as parts

        scrapers = custom_plugins.get_all_custom_scrapers()
        enabled = custom_plugins.is_custom_plugins_enabled()
        self._syncing_custom_plugin_switches = True
        try:
            self.custom_plugin_enable_switch.set_active(enabled)
        finally:
            self._syncing_custom_plugin_switches = False
        parts.set_used(self._custom_plugins_block, enabled)
        self.custom_plugin_count.set_label(str(len(scrapers)) if scrapers else "")
        self.custom_plugin_search_entry.set_visible(len(scrapers) > 5)
        parts.clear(self.custom_plugin_listbox)

        for scraper in scrapers:
            s_id = scraper.get("id")
            s_name = scraper.get("name") or s_id
            s_desc = scraper.get("description") or ""
            filename = scraper.get("filename") or ""
            media_types = scraper.get("media_types") or ["movie"]
            repo_name = scraper.get("repo_name") or scraper.get("repo_url")
            caps = [c for c in ("stream", "catalog") if c in (scraper.get("capabilities") or [])]
            switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=bool(scraper.get("enabled", True)))
            row_ctl = {"switch": switch, "pills": {}, "syncing": False, "caps": caps}
            off = self._capability_note(s_id, caps)

            def items(sid=s_id, sn=s_name, fn=filename, repo=repo_name, scraper=scraper, ctl=row_ctl):
                return self._plugin_capability_items(sid, ctl) + [
                    None,
                    (_("Test"), lambda w: self._on_test_custom_scraper_clicked(sid, sn, w)),
                    *([(_("Copy repository URL"), lambda _w: self._copy_to_clipboard(
                        scraper["repo_url"], _("Copied repository URL to clipboard")))] if scraper.get("repo_url") else []),
                    # Repository plugins go away with their repository.
                    *([] if repo else [None, (_("Delete plugin"),
                                              lambda _w: self._on_delete_custom_scraper_clicked(fn or sid), "destructive")]),
                ]

            origin = _("{file}, from {repo}").format(file=filename, repo=repo_name) if repo_name else filename
            row = parts.row(s_name, parts.summary(s_desc, parts.media_types_text(media_types), off, origin),
                            switch, parts.MenuButton(items))
            row.set_tooltip_text(f"{s_name} v{scraper.get('version') or '1.0.0'}")
            row_ctl["row"] = row
            row._filter_text = " ".join(str(x) for x in (s_name, s_desc, filename, s_id, repo_name, *media_types,
                                                          *(scraper.get("capabilities") or [])) if x).lower()
            switch.connect("notify::active", lambda s, _p, sid=s_id, ctl=row_ctl:
                           self._on_custom_scraper_switch_toggled(s, sid, ctl))
            self.custom_plugin_listbox.append(row)
        parts.finish(self.custom_plugin_listbox)

    def _capability_note(self, scraper_id, caps):
        """"Catalogs disabled" / "Media disabled" while one of two is off."""
        from . import custom_plugins
        if len(caps) < 2 or not custom_plugins.is_scraper_enabled(scraper_id):
            return ""
        if not custom_plugins.is_capability_enabled(scraper_id, "catalog"):
            return _("Catalogs disabled")
        if not custom_plugins.is_capability_enabled(scraper_id, "stream"):
            return _("Media disabled")
        return ""

    def _plugin_capability_items(self, scraper_id, ctl):
        """Menu checkboxes for what a plugin with streams and catalogs is used for."""
        from . import custom_plugins
        if len(ctl.get("caps") or ()) < 2 or not custom_plugins.is_scraper_enabled(scraper_id):
            return []
        labels = {"stream": _("Enable Media / Streams"), "catalog": _("Enable Catalogs")}
        return [(labels[cap], lambda w, c=cap: self._on_custom_scraper_capability_toggled(w, scraper_id, c, ctl),
                 custom_plugins.is_capability_enabled(scraper_id, cap)) for cap in ctl["caps"]]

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


    def _on_custom_plugin_enable_globally_toggled(self, switch, _pspec):
        if getattr(self, "_syncing_custom_plugin_switches", False):
            return
        from . import custom_plugins
        from . import plugin_page_parts as parts
        custom_plugins.set_custom_plugins_enabled(switch.get_active())
        parts.set_used(self._custom_plugins_block, switch.get_active())
        self._on_stream_sources_changed()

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
        """Reflect the stored plugin/capability state in one plugin row."""
        from . import custom_plugins
        row_ctl["syncing"] = True
        try:
            row_ctl["switch"].set_active(custom_plugins.is_scraper_enabled(scraper_id))
        finally:
            row_ctl["syncing"] = False
        row = row_ctl.get("row")
        refresh = row_ctl.get("refresh_subtitle")
        if callable(refresh):
            refresh()
        elif row is not None and getattr(self, "custom_plugin_listbox", None) is not None \
                and row.get_parent() is self.custom_plugin_listbox:
            GLib.idle_add(lambda: (self._populate_custom_plugins(), False)[1])


    def _after_custom_plugin_toggle(self):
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


    def _on_test_custom_scraper_clicked(self, scraper_id, scraper_name, _widget=None):
        self._show_toast(_("Testing {name}…").format(name=scraper_name))

        def worker():
            from . import custom_plugins
            started = time.time()
            success, count, msg = custom_plugins.test_custom_scraper(scraper_id)
            elapsed_ms = int((time.time() - started) * 1000)
            GLib.idle_add(lambda: (self._show_test_result(scraper_name, success, count, msg, elapsed_ms), False)[1])

        threading.Thread(target=worker, daemon=True, name="CustomScraperTest").start()

