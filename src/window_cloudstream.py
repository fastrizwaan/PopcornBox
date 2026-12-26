# window_cloudstream.py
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

"""Plugins > CloudStream: repositories, plugin picker and installed providers."""

import threading
import time
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk

from . import drag_move
from .utils import logger


def _cs_language(code):
    """A plugin's language code ("en", "hi") as its name, in the app's language."""
    code = str(code or "").strip()
    if not code or code.lower() in ("all", "multi", "mul", "none"):
        return ""
    from . import i18n, tmdb_languages
    english = tmdb_languages.TMDB_LANGUAGES.get(code.lower().split("-")[0])
    return i18n.language_name(english) if english else code


class CloudStreamMixin:
    """Plugins > CloudStream page (built in code, added to plugins_sub_stack)."""


    def _setup_cloudstream_page(self):
        stack = getattr(self, "plugins_sub_stack", None)
        if stack is None or getattr(self, "cs_page_box", None) is not None:
            return
        from . import cloudstream
        from . import database
        from . import plugin_page_parts as parts
        if cloudstream.get_installed() and not database._is_testing():
            # Load the plugins in the background so the first Discover rows do not wait for Java.
            GLib.timeout_add_seconds(3, lambda: (threading.Thread(
                target=cloudstream.prewarm, daemon=True, name="CloudStreamPrewarm").start(), False)[1])
        self._cs_syncing = False

        self.cs_enable_switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=cloudstream.is_enabled(),
                                           tooltip_text=_("Enable CloudStream plugins"))
        page = parts.PluginPage("application-x-executable-symbolic", _("CloudStream"),
                                _("Use CloudStream (.cs3) plugins for catalogs, search and streams."),
                                self.cs_enable_switch)
        self.cs_page_box = page.box
        self.cs_runtime_banner = Adw.Banner(revealed=False, visible=False)
        page.box.insert_child_after(self.cs_runtime_banner, page.box.get_first_child())

        self.cs_add_bar = parts.AddBar(_("Paste a repository link"), self._on_cs_repo_add_apply)
        self.cs_repo_entry = self.cs_add_bar.entry
        self.cs_repo_entry.set_tooltip_text(_(
            "Paste a CloudStream repository: a GitHub address (https://github.com/user/repo), a repo.json "
            "or plugins.json URL, a cloudstreamrepo:// link or a short code. Then pick its plugins."))
        page.add_bar(self.cs_add_bar, _("Plugins are made by third parties. Only add sources you trust."))

        self.cs_provider_listbox = parts.list_box(
            _("No CloudStream plugins installed"),
            _("Add a repository above, then press Plugins… to choose what to install."),
            "application-x-executable-symbolic")
        self.cs_search_entry = parts.search_entry(self.cs_provider_listbox, self._cs_filter_func)
        reload_btn = parts.icon_button("view-refresh-symbolic", _("Reload plugins"), self._on_cs_reload_clicked)
        self._cs_providers_block, self.cs_providers_count = page.section(
            _("Providers"), self.cs_provider_listbox, self.cs_search_entry, reload_btn)
        # Those that do not answer are kept apart, to be tested again or uninstalled.
        self.cs_offline_listbox = parts.list_box()
        self.cs_search_entry.connect("search-changed", parts.filter_list(
            self.cs_offline_listbox, self._cs_filter_func, lambda: bool(self.cs_search_entry.get_text().strip())))
        self._cs_offline_block, self.cs_offline_count = page.section(_("Offline"), self.cs_offline_listbox)

        self.cs_repo_listbox = parts.list_box(
            _("No CloudStream repositories added"), _("Paste a repository link above to get started."),
            "folder-download-symbolic")
        self.cs_check_btn = parts.icon_button("view-refresh-symbolic", _("Check repositories for updates"),
                                              self._on_cs_check_all_clicked)
        _block, self.cs_repos_count = page.section(_("Repositories"), self.cs_repo_listbox, self.cs_check_btn)

        options = Adw.PreferencesGroup(title=_("Options"))
        self.cs_auto_update_row = Adw.SwitchRow(
            title=_("Update plugins automatically"),
            subtitle=_("Repositories are checked every 6 hours; newer versions of installed plugins are installed."))
        self.cs_title_match_row = Adw.SwitchRow(
            title=_("Match titles without an IMDb ID"),
            subtitle=_("For titles from other catalogs, also use a provider's page whose title and year match "
                       "exactly when the page names no IMDb/TMDB ID. Finds more streams, but can pick the "
                       "wrong title."))
        options.add(self.cs_auto_update_row)
        options.add(self.cs_title_match_row)
        page.append(options)
        page.security_note(_(
            "CloudStream plugins are code written by third parties. PopcornBox runs them in a separate "
            "Java process; in the Flatpak that process sees only its own CloudStream folder, not your files. "
            "PopcornBox ships no plugins and no content: what a plugin opens is up to its author and you. "
            "Only add repositories you trust."))

        stack.add_titled_with_icon(page, "cloudstream", _("CloudStream"), "application-x-executable-symbolic")
        # Tabs follow the order pages were added in: Custom comes last.
        custom = stack.get_child_by_name("custom")
        if custom is not None:
            page_info = stack.get_page(custom)
            title, icon = page_info.get_title(), page_info.get_icon_name()
            stack.remove(custom)
            stack.add_titled_with_icon(custom, "custom", title, icon)

        self._cs_syncing = True
        try:
            self.cs_auto_update_row.set_active(cloudstream.is_auto_update_enabled())
            self.cs_title_match_row.set_active(cloudstream.is_title_match_enabled())
        finally:
            self._cs_syncing = False
        self.cs_enable_switch.connect("notify::active", self._on_cs_enable_toggled)
        self.cs_auto_update_row.connect("notify::active", self._on_cs_auto_update_toggled)
        self.cs_title_match_row.connect("notify::active", self._on_cs_title_match_toggled)
        cloudstream.add_providers_listener(lambda: GLib.idle_add(self._on_cs_providers_changed))
        cloudstream.add_rows_listener(lambda: GLib.idle_add(self._on_cs_rows_changed))
        cloudstream.cloudstream_health.add_listener(
            lambda hidden_changed: GLib.idle_add(self._on_cs_health_changed, hidden_changed))
        stack.connect("notify::visible-child-name", self._on_cs_stack_page_changed)
        self._cs_populated = False

    # --- refresh --------------------------------------------------------

    def _on_cs_stack_page_changed(self, stack, _pspec):
        if stack.get_visible_child_name() == "cloudstream":
            self._populate_cloudstream_page()

    def _refresh_cloudstream_page_if_built(self):
        if getattr(self, "cs_page_box", None) is not None and getattr(self, "_cs_populated", False):
            self._populate_cloudstream_page()
        return False

    def _on_cs_rows_changed(self):
        """A provider's home section has several rows: list them (once, for a burst)."""
        if getattr(self, "_cs_rows_refresh_id", 0):
            return False

        def refresh():
            self._cs_rows_refresh_id = 0
            refresh_views = getattr(self, "_refresh_nuvio_catalog_views", None)
            if callable(refresh_views):
                refresh_views()
            return False

        self._cs_rows_refresh_id = GLib.timeout_add_seconds(2, refresh)
        return False

    def _on_cs_health_changed(self, hidden_changed):
        """Providers were found to answer, or not to: list them so, and drop or add their catalogs."""
        self._refresh_cloudstream_page_if_built()
        if hidden_changed:
            self._on_cs_rows_changed()
        return False

    @staticmethod
    def _check_cloudstream_providers(force=False):
        """See which providers answer: those not asked for some hours, or all of them."""
        def worker():
            from . import cloudstream_health
            try:
                cloudstream_health.check_due(force)
            except Exception as e:
                logger.debug(f"CloudStream provider check failed: {e}")

        threading.Thread(target=worker, daemon=True, name="CloudStreamHealth").start()

    def _on_cs_providers_changed(self):
        """The bridge loaded a new plugin set: catalogs and streams changed."""
        self._refresh_cloudstream_page_if_built()
        self._on_stream_sources_changed()
        self._check_cloudstream_providers()
        return False


    def _populate_cloudstream_page(self):
        if getattr(self, "cs_page_box", None) is None:
            return
        from . import cloudstream
        from . import plugin_page_parts as parts
        self._cs_populated = True
        enabled = cloudstream.is_enabled()
        self._cs_syncing = True
        try:
            self.cs_enable_switch.set_active(enabled)
        finally:
            self._cs_syncing = False
        parts.set_used(self._cs_providers_block, enabled)
        ok, message = cloudstream.runtime_status()
        from . import custom_plugins
        if custom_plugins.sandbox_blocked():
            title = _("CloudStream plugins are off: this system doesn't allow the sandbox they run in "
                      "(bubblewrap). The Flatpak runs them.")
        else:
            title = _("{problem}. Build cloudstream-bridge (see readme.txt) or use the Flatpak.").format(problem=message)
        self.cs_runtime_banner.set_title(GLib.markup_escape_text(title))
        self.cs_runtime_banner.set_visible(not ok)
        self.cs_runtime_banner.set_revealed(not ok)
        self._populate_cs_repos()
        self._populate_cs_providers(cloudstream.provider_rows())


    def _populate_cs_repos(self):
        from . import cloudstream
        from . import plugin_page_parts as parts
        parts.clear(self.cs_repo_listbox)
        offered = cloudstream.repository_plugins()
        repos = cloudstream.get_repositories()
        self.cs_repos_count.set_label(str(len(repos)) if repos else "")
        for repo in repos:
            url = repo["url"]
            plugins = [p for p in offered if p["repo_url"] == url]
            n_inst = sum(1 for p in plugins if p["installed"])
            n_upd = sum(1 for p in plugins if p["update_available"])
            has_list = bool(repo.get("repository_list"))
            facts = [] if has_list else [_("{count} plugins").format(count=len(plugins)),
                                         _("{count} installed").format(count=n_inst)]
            if n_upd:
                facts.append(_("{count} update(s)").format(count=n_upd))
            if repo.get("error"):
                facts.append(_("error: {error}").format(error=str(repo["error"])[:120]))
            fetched = repo.get("fetched_at")
            if fetched:
                facts.append(_("checked {when}").format(when=time.strftime("%Y-%m-%d %H:%M", time.localtime(fetched))))
            browse = Gtk.Button(label=_("Repositories") if has_list else _("Plugins…"), valign=Gtk.Align.CENTER)
            if n_upd:
                browse.add_css_class("suggested-action")
            if has_list:
                browse.connect("clicked", lambda _b, r=repo: self._open_cs_repo_picker(r))
            else:
                browse.connect("clicked", lambda _b, u=url: self._open_cs_plugin_picker(u))

            def items(u=url, r=repo):
                return [(_("Check for updates"), lambda w: self._on_cs_repo_refresh_clicked(u, w)),
                        (_("Copy repository URL"), lambda _w: self._copy_to_clipboard(u, _("Copied repository URL to clipboard"))),
                        None,
                        (_("Remove repository and its plugins"), lambda _w: self._on_cs_repo_remove_clicked(r),
                         "destructive")]

            row = parts.row(repo.get("name") or url, parts.summary(repo.get("description"), *facts), browse,
                            parts.MenuButton(items), icon_name="folder-download-symbolic")
            row.set_tooltip_text(url)
            self.cs_repo_listbox.append(row)
        parts.finish(self.cs_repo_listbox)

    def _populate_cs_providers(self, rows):
        from . import cloudstream
        from . import plugin_page_parts as parts
        lb = self.cs_provider_listbox
        parts.clear(lb)
        offline_lb = self.cs_offline_listbox
        parts.clear(offline_lb)
        self.cs_search_entry.set_visible(len(rows) > 5)
        errors = cloudstream.load_errors()
        offline = [info for info in rows if (info.get("health") or {}).get("status") in ("offline", "setup")]
        shown = [info for info in rows if info not in offline]
        for info in shown:
            lb.append(self._cs_provider_row(info))
        for info in offline:
            offline_lb.append(self._cs_provider_row(info))
        for err in errors:
            offline_lb.append(self._cs_load_error_row(err))
        self.cs_providers_count.set_label(str(len(shown)) if shown else "")
        self.cs_offline_count.set_label(str(len(offline) + len(errors)))
        self._cs_offline_block.set_visible(bool(offline or errors))
        lb.set_visible(bool(shown or not (offline or errors)))
        parts.finish(lb)

    def _cs_load_error_row(self, err):
        from . import cloudstream
        from . import plugin_page_parts as parts
        file = str(err.get("file", ""))
        key = cloudstream._key_of_file(file)
        name = (cloudstream.get_installed().get(key) or {}).get("name") or file
        menu = parts.MenuButton(lambda: [(_("Uninstall plugin"), lambda w: self._on_cs_uninstall_clicked(
            key, name, w), "destructive")]) if key else None
        row = parts.row(file, parts.summary(str(err.get("error", ""))[:300]), menu, icon_name="dialog-error-symbolic")
        row.set_title(GLib.markup_escape_text(_("Could not load {file}").format(file=file)))
        row.add_css_class("plugin-row-error")
        row._filter_text = file.lower()
        return row

    @staticmethod
    def _cs_health_chip(health):
        from . import plugin_page_parts as parts
        status = health.get("status")
        if status == "online":
            return parts.chip(_("Online"), "success")
        if status == "setup":
            return parts.chip(_("Needs setup"), "warning")
        return parts.chip(_("Offline"), "error") if status == "offline" else None

    def _cs_provider_row(self, info):
        from . import plugin_page_parts as parts
        pid = info["id"]
        switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=bool(info.get("enabled", True)))
        ctl = {"switch": switch, "pills": {}, "syncing": False, "caps": ["stream", "catalog"],
               "refresh_subtitle": lambda: GLib.idle_add(self._refresh_cloudstream_page_if_built)}
        types = parts.media_types_text([*(info.get("content_types") or info.get("media_types") or []),
                                        *(["NSFW"] if info.get("nsfw") else [])])
        health = info.get("health") or {}
        reason = _("marked as down by its author") if health.get("by_author") else str(health.get("error") or "")[:120]
        language = _cs_language(info.get("language"))
        plugin = info.get("plugin") if info.get("plugin") and info.get("plugin") != info["name"] else ""
        row = parts.row(info["name"], parts.summary(info.get("description"), types, language,
                                                    self._capability_note(pid, ctl["caps"]),
                                                    plugin or info.get("repo_name"), reason),
                        self._cs_health_chip(health), switch)
        if info.get("missing"):
            row.set_tooltip_text(_("Some features may not work here: {names}").format(names=info["missing"]))

        def items():
            out = self._plugin_capability_items(pid, ctl) + [
                None, (_("Test"), lambda w: self._on_cs_test_clicked(pid, info["name"], w))]
            if info.get("main_url"):
                out.append((_("Copy URL"), lambda _w: self._copy_to_clipboard(info["main_url"], _("Copied URL to clipboard"))))
            if info.get("plugin_key"):
                out += [None, (_("Uninstall plugin"), lambda w: self._on_cs_uninstall_clicked(
                    info["plugin_key"], info.get("plugin") or info["name"], w), "destructive")]
            return out

        row.add_suffix(parts.MenuButton(items))
        ctl["row"] = row
        row._filter_text = " ".join(str(x) for x in (info["name"], info.get("description"), info.get("plugin"),
                                                      info.get("repo_name"), info.get("language"), language,
                                                      types, *(info.get("content_types") or []),
                                                      *info.get("media_types", [])) if x).lower()
        switch.connect("notify::active", lambda s, _p, i=pid, x=ctl: self._on_custom_scraper_switch_toggled(s, i, x))
        return row

    def _on_cs_uninstall_clicked(self, key, name, button):
        from . import cloudstream
        dlg = Adw.MessageDialog(heading=_("Uninstall {name}?").format(name=name),
                                body=_("Every provider of this plugin is removed."), transient_for=self)
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("remove", _("Uninstall"))
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, response):
            if response != "remove":
                return
            button.set_sensitive(False)
            self._cs_run("Uninstall", lambda: cloudstream.uninstall_plugins([key]),
                         lambda _r, err: (self._populate_cloudstream_page(), self._on_stream_sources_changed(),
                                          self._show_toast(err or _("{name} uninstalled").format(name=name))))

        dlg.connect("response", on_response)
        dlg.present()

    def _cs_filter_func(self, row):
        text = self.cs_search_entry.get_text().strip().lower() if hasattr(self, "cs_search_entry") else ""
        return not text or text in getattr(row, "_filter_text", "")

    # --- switches -------------------------------------------------------


    def _on_cs_enable_toggled(self, switch, _pspec):
        if self._cs_syncing:
            return
        from . import cloudstream
        cloudstream.set_enabled(switch.get_active())
        self._populate_cloudstream_page()
        self._on_stream_sources_changed()

    def _on_cs_auto_update_toggled(self, row, _pspec):
        if not self._cs_syncing:
            from . import cloudstream
            cloudstream.set_auto_update_enabled(row.get_active())

    def _on_cs_title_match_toggled(self, row, _pspec):
        if not self._cs_syncing:
            from . import cloudstream
            cloudstream.set_title_match_enabled(row.get_active())
            self._on_stream_sources_changed()

    # --- background work -------------------------------------------------

    def _cs_run(self, name, work, done):
        """Run work() on a thread, then done(result, error) on the GTK thread."""
        def worker():
            try:
                result, error = work(), None
            except Exception as e:
                logger.warning(f"CloudStream {name} failed: {e}")
                result, error = None, str(e)
            GLib.idle_add(lambda: (done(result, error), False)[1])

        threading.Thread(target=worker, daemon=True, name=f"CloudStream{name}").start()


    def _on_cs_repo_add_apply(self, entry, *_args):
        url = entry.get_text().strip()
        if not url:
            self._show_toast(_("Paste a CloudStream repository URL"))
            return
        entry.set_sensitive(False)
        from . import cloudstream

        def done(repo, error):
            entry.set_sensitive(True)
            if error:
                self._show_toast(_("Could not add the repository: {error}").format(error=error))
                return
            entry.set_text("")
            self._populate_cloudstream_page()
            if repo.get("repository_list"):
                self._open_cs_repo_picker(repo)
                return
            self._show_toast(_("{name}: {count} plugins").format(name=repo["name"], count=len(repo["plugins"])))
            self._open_cs_plugin_picker(repo["url"])

        self._cs_run("RepoAdd", lambda: cloudstream.add_repository(url), done)

    def _on_cs_repo_refresh_clicked(self, url, button):
        button.set_sensitive(False)
        from . import cloudstream

        def done(result, error):
            button.set_sensitive(True)
            ok, msg = result if result else (False, error)
            self._populate_cloudstream_page()
            self._show_toast(msg)

        self._cs_run("RepoRefresh", lambda: cloudstream.refresh_repository(url), done)

    def _on_cs_check_all_clicked(self, button):
        from . import cloudstream
        repos = cloudstream.get_repositories()
        if not repos:
            self._show_toast(_("No CloudStream repositories added"))
            return
        button.set_sensitive(False)

        def work():
            for repo in repos:
                cloudstream.refresh_repository(repo["url"])
            return len(cloudstream.available_updates())

        def done(count, error):
            button.set_sensitive(True)
            self._populate_cloudstream_page()
            self._show_toast(error or (_("{count} plugin update(s) available").format(count=count) if count
                                       else _("All CloudStream plugins are up to date")))

        self._cs_run("CheckAll", work, done)

    def _on_cs_repo_remove_clicked(self, repo):
        from . import cloudstream
        count = sum(1 for v in cloudstream.get_installed().values() if v.get("repo_url") == repo["url"])
        dlg = Adw.MessageDialog(
            heading=_("Remove Repository?"),
            body=_("{name} and its {count} installed plugin(s) will be removed.").format(
                name=repo.get("name") or repo["url"], count=count),
            transient_for=self)
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("remove", _("Remove"))
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, response):
            if response != "remove":
                return
            self._cs_run("RepoRemove", lambda: cloudstream.remove_repository(repo["url"]),
                         lambda _r, err: (self._populate_cloudstream_page(),
                                          self._show_toast(err or _("Repository removed"))))

        dlg.connect("response", on_response)
        dlg.present()

    def _on_cs_reload_clicked(self, *_args):
        from . import cloudstream
        self._show_toast(_("Reloading CloudStream plugins…"))

        def done(providers, error):
            self._populate_cloudstream_page()
            self._show_toast(error or _("{count} CloudStream providers loaded").format(count=len(providers or [])))
            if not error:
                self._check_cloudstream_providers(force=True)

        self._cs_run("Reload", cloudstream.reload_plugins, done)


    def _on_cs_test_clicked(self, scraper_id, name, _widget=None):
        from . import cloudstream
        self._show_toast(_("Testing {name}…").format(name=name))
        started = time.time()

        def done(result, error):
            ok, msg = result if result else (False, error)
            ms = int((time.time() - started) * 1000)
            self._show_toast(("✓ " if ok else "✗ ") + f"{name}: {msg} ({ms} ms)")

        self._cs_run("Test", lambda: cloudstream.test_provider(scraper_id), done)

    # --- repository picker -----------------------------------------------

    def _open_cs_repo_picker(self, repo):
        """Choose which repositories of a repository's list to add."""
        from . import cloudstream
        from . import plugin_page_parts as parts
        win = Adw.Window(transient_for=self, modal=True, default_width=640, default_height=720,
                         title=repo.get("name") or _("Repositories"))
        drag_move.allow(win)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        add_btn = Gtk.Button(label=_("Add"), sensitive=False)
        add_btn.add_css_class("suggested-action")
        header.pack_end(add_btn)
        toolbar.add_top_bar(header)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                          margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        controls = Gtk.Box(spacing=8)
        search = Gtk.SearchEntry(placeholder_text=_("Search"), hexpand=True)
        select_all = Gtk.Button(label=_("Select all"), sensitive=False)
        controls.append(search)
        controls.append(select_all)
        content.append(controls)
        note = Gtk.Label(label=_("Plugins are made by third parties. Only add sources you trust."), xalign=0, wrap=True)
        note.add_css_class("dim-label")
        note.add_css_class("caption")
        content.append(note)
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START)
        listbox.add_css_class("boxed-list")
        listbox.add_css_class("plugin-list")
        listbox.append(Adw.ActionRow(title=_("Loading...")))
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_child(listbox)
        content.append(scroller)
        toolbar.set_content(content)
        win.set_content(toolbar)
        checks = []

        def filter_func(row):
            return search.get_text().strip().lower() in getattr(row, "_filter_text", "")

        def sync_add(*_args):
            add_btn.set_sensitive(any(c.get_active() and c.get_sensitive() for c, _r in checks))

        def on_select_all(_b):
            for check, _r in checks:
                if check.get_sensitive() and filter_func(check.get_ancestor(Gtk.ListBoxRow)):
                    check.set_active(True)

        def on_read(repos, error):
            parts.clear(listbox)
            if error:
                row = Adw.ActionRow()
                row.set_title(GLib.markup_escape_text(_("error: {error}").format(error=error)))
                listbox.append(row)
                return
            added = {r["url"] for r in cloudstream.get_repositories()}
            # Those that could not be read go last.
            for r in sorted(repos, key=lambda r: not (r["plugins"] or r.get("repository_list"))):
                usable = bool(r["plugins"] or r.get("repository_list"))
                facts = ([_("{count} plugins").format(count=len(r["plugins"]))] if usable
                         else [_("error: {error}").format(error=str(r["error"])[:120])] if r.get("error") else [])
                languages = sorted({_cs_language(p.get("language")) for p in r["plugins"]} - {""})
                facts.append(", ".join(languages[:6]))
                row = parts.row(r["name"], parts.summary(r.get("description"), *facts),
                                parts.chip(_("installed")) if r["url"] in added else None, logo=r.get("icon_url"))
                row.set_tooltip_text(r["url"])
                check = Gtk.CheckButton(valign=Gtk.Align.CENTER, sensitive=usable and r["url"] not in added)
                check.connect("toggled", sync_add)
                row.add_prefix(check)
                row.set_activatable_widget(check)
                row._filter_text = " ".join((r["name"], r["url"], r.get("description") or "", *languages)).lower()
                listbox.append(row)
                checks.append((check, r))
            listbox.set_filter_func(filter_func)
            select_all.set_sensitive(True)

        def on_add(_b):
            cloudstream.add_fetched_repositories([r for c, r in checks if c.get_active() and c.get_sensitive()])
            self._populate_cloudstream_page()
            win.close()

        search.connect("search-changed", lambda *_a: listbox.invalidate_filter())
        select_all.connect("clicked", on_select_all)
        add_btn.connect("clicked", on_add)
        win.present()
        self._cs_run("RepoList", lambda: cloudstream.listed_repositories(repo["url"]), on_read)

    # --- plugin picker ---------------------------------------------------

    def _open_cs_plugin_picker(self, repo_url):
        from . import cloudstream
        plugins = cloudstream.repository_plugins(repo_url)
        repo = next((r for r in cloudstream.get_repositories() if r["url"] == repo_url), {})
        hide_adult = False
        try:
            from . import database
            hide_adult = database.is_adult_content_hidden()
        except Exception:
            pass
        if hide_adult:
            plugins = [p for p in plugins if not p["nsfw"]]

        win = Adw.Window(transient_for=self, modal=True, default_width=640, default_height=720,
                         title=repo.get("name") or _("CloudStream Plugins"))
        drag_move.allow(win)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        install_btn = Gtk.Button(label=_("Install"))
        install_btn.add_css_class("suggested-action")
        header.pack_end(install_btn)
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                          margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        controls = Gtk.Box(spacing=8)
        search = Gtk.SearchEntry(placeholder_text=_("Filter plugins..."), hexpand=True)
        controls.append(search)
        select_all = Gtk.Button(label=_("Select all"))
        controls.append(select_all)
        content.append(controls)
        if repo.get("description"):
            desc = Gtk.Label(label=repo["description"], xalign=0, wrap=True)
            desc.add_css_class("dim-label")
            desc.add_css_class("caption")
            content.append(desc)

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        listbox.add_css_class("plugin-list")
        checks = []
        from . import plugin_page_parts as parts
        for p in plugins:
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, active=p["update_available"],
                                    sensitive=not p["installed"] or p["update_available"])
            if p["update_available"]:
                state = parts.chip(_("update {old} → {new}").format(old=p["installed_version"], new=p["version"]), "accent")
            elif p["installed"]:
                state = parts.chip(_("installed"))
            else:
                state = None
            types = parts.media_types_text(p.get("tv_types"))
            facts = [types, _cs_language(p.get("language")), f"v{p['version']}"]
            if p.get("status") == 0:
                facts.append(_("marked as down by its author"))
            uninstall = None
            if p["installed"]:
                uninstall = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=_("Uninstall"),
                                       valign=Gtk.Align.CENTER)
                uninstall.add_css_class("flat")
                uninstall.add_css_class("circular")
            row = parts.row(p["name"], parts.summary(p.get("description"), *facts), state, uninstall,
                            logo=p.get("icon_url") or p.get("iconUrl"))
            row.add_prefix(check)
            row.set_activatable_widget(check)
            if uninstall is not None:
                uninstall.connect("clicked", lambda b, key=p["key"], r=row: self._cs_uninstall_from_picker(key, r, b))
            row._filter_text = " ".join((p["name"], p.get("description") or "", p.get("language") or "",
                                         types, *(p.get("tv_types") or []))).lower()
            # Down at its author's word: not offered, unless asked for or installed.
            row._is_down = p.get("status") == 0 and not p["installed"]
            listbox.append(row)
            checks.append((check, p))
        if not plugins:
            listbox.append(Adw.ActionRow(title=_("This repository offers no plugins")))
        down = sum(1 for p in plugins if p.get("status") == 0 and not p["installed"])
        show_down = Gtk.CheckButton(label=_("Show plugins marked as down ({count})").format(count=down),
                                    visible=down > 0)
        content.append(show_down)
        listbox.set_filter_func(lambda r: (show_down.get_active() or not getattr(r, "_is_down", False))
                                and search.get_text().strip().lower() in getattr(r, "_filter_text", ""))
        show_down.connect("toggled", lambda *_a: listbox.invalidate_filter())
        search.connect("search-changed", lambda *a: listbox.invalidate_filter())

        def on_select_all(_b):
            # Only what the filter shows.
            for check, _p in checks:
                row = check.get_ancestor(Gtk.ListBoxRow)
                if check.get_sensitive() and (row is None or row.get_child_visible()):
                    check.set_active(True)

        select_all.connect("clicked", on_select_all)

        status = Gtk.Label(xalign=0, wrap=True)
        status.add_css_class("dim-label")
        status.add_css_class("caption")
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_child(listbox)
        content.append(scroller)
        content.append(status)
        toolbar.set_content(content)
        win.set_content(toolbar)

        def on_install(_b):
            chosen = [p for check, p in checks if check.get_active() and check.get_sensitive()]
            if not chosen:
                self._show_toast(_("Select the plugins to install"))
                return
            install_btn.set_sensitive(False)
            listbox.set_sensitive(False)

            def progress(i, total, name):
                GLib.idle_add(lambda: (status.set_label(
                    _("Installing {name} ({n} of {total})…").format(name=name, n=i + 1, total=total)), False)[1])

            def done(result, error):
                install_btn.set_sensitive(True)
                listbox.set_sensitive(True)
                if error:
                    status.set_label(error)
                    return
                ok, failed = result
                lines = []
                if ok:
                    lines.append(_("Installed: {names}").format(names=", ".join(ok)))
                for name, err in failed.items():
                    lines.append(f"✗ {name}: {err}")
                status.set_label("\n".join(lines))
                self._populate_cloudstream_page()
                self._on_stream_sources_changed()
                if not failed:
                    win.close()
                    self._show_toast(_("{count} CloudStream plugin(s) installed").format(count=len(ok)))

            self._cs_run("Install", lambda: cloudstream.install_plugins(chosen, progress=progress), done)

        install_btn.connect("clicked", on_install)
        win.present()

    def _cs_uninstall_from_picker(self, key, row, button):
        from . import cloudstream
        button.set_sensitive(False)

        def done(_r, error):
            self._populate_cloudstream_page()
            self._on_stream_sources_changed()
            if error:
                button.set_sensitive(True)
                self._show_toast(error)
                return
            row.set_subtitle(GLib.markup_escape_text(_("uninstalled")))
            self._show_toast(_("Plugin uninstalled"))

        self._cs_run("Uninstall", lambda: cloudstream.uninstall_plugins([key]), done)
