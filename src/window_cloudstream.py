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
from gettext import gettext as _, ngettext

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk

from .utils import logger


def _heading(text):
    label = Gtk.Label(label=text, xalign=0, hexpand=True)
    label.add_css_class("heading")
    label.add_css_class("dim-label")
    return label


def _icon_button(icon, tooltip, callback):
    btn = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tooltip)
    btn.add_css_class("flat")
    btn.add_css_class("circular")
    btn.connect("clicked", callback)
    return btn


def _pill(text, *classes):
    label = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
    for c in classes or ("plugin-pill-badge",):
        label.add_css_class(c)
    return label


class CloudStreamMixin:
    """Plugins > CloudStream page (built in code, added to plugins_sub_stack)."""

    def _setup_cloudstream_page(self):
        stack = getattr(self, "plugins_sub_stack", None)
        if stack is None or getattr(self, "cs_page_box", None) is not None:
            return
        from . import cloudstream
        from . import database
        if cloudstream.get_installed() and not database._is_testing():
            # Load the plugins in the background so the first Discover rows do not wait for Java.
            GLib.timeout_add_seconds(3, lambda: (threading.Thread(
                target=cloudstream.prewarm, daemon=True, name="CloudStreamPrewarm").start(), False)[1])

        scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=860, tightening_threshold=600,
                          margin_top=18, margin_bottom=32, margin_start=16, margin_end=16)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        clamp.set_child(box)
        scroller.set_child(clamp)
        self.cs_page_box = box
        self._cs_syncing = False

        # OVERVIEW
        overview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        head = Gtk.Box(spacing=8)
        head.append(_heading(_("OVERVIEW")))
        self.cs_badge_providers = _pill("0 providers")
        self.cs_badge_plugins = _pill("0 plugins")
        self.cs_badge_status = _pill("", "plugin-pill-badge", "plugin-enabled")
        for w in (self.cs_badge_providers, self.cs_badge_plugins, self.cs_badge_status):
            head.append(w)
        overview.append(head)

        group = Adw.PreferencesGroup()
        self.cs_enable_row = Adw.SwitchRow(
            title=_("Enable CloudStream plugins"),
            subtitle=_("Use CloudStream (.cs3) plugins for catalogs, search and streams."))
        self.cs_auto_update_row = Adw.SwitchRow(
            title=_("Update plugins automatically"),
            subtitle=_("Repositories are checked every 6 hours; newer versions of installed plugins are installed."))
        self.cs_title_match_row = Adw.SwitchRow(
            title=_("Match titles without an IMDb ID"),
            subtitle=_("For titles from other catalogs, also use a provider's page whose title and year match "
                       "exactly when the page names no IMDb/TMDB ID. Finds more streams, but can pick the "
                       "wrong title."))
        self.cs_runtime_row = Adw.ActionRow(title=_("CloudStream runtime"))
        self.cs_runtime_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        for row in (self.cs_enable_row, self.cs_auto_update_row, self.cs_title_match_row, self.cs_runtime_row):
            group.add(row)
        overview.append(group)

        notice = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                         margin_start=14, margin_end=14, margin_top=14, margin_bottom=14)
        title = Gtk.Label(label=_("Security Notice"), xalign=0)
        title.add_css_class("heading")
        notice.append(title)
        body = Gtk.Label(xalign=0, wrap=True, label=_(
            "CloudStream plugins are code written by third parties. PopcornBox runs them in a separate "
            "Java process; in the Flatpak that process sees only its own CloudStream folder, not your files. "
            "PopcornBox ships no plugins and no content: what a plugin opens is up to its author and you. "
            "Only add repositories you trust."))
        body.add_css_class("dim-label")
        body.add_css_class("caption")
        notice.append(body)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=4)
        card.add_css_class("card")
        card.append(notice)
        overview.append(card)
        box.append(overview)

        # REPOSITORIES
        repos = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        head = Gtk.Box(spacing=8)
        head.append(_heading(_("REPOSITORIES")))
        self.cs_check_btn = _icon_button("view-refresh-symbolic", _("Check repositories for updates"),
                                         self._on_cs_check_all_clicked)
        head.append(self.cs_check_btn)
        repos.append(head)
        hint = Gtk.Label(xalign=0, wrap=True, label=_(
            "Paste a CloudStream repository: a GitHub address (https://github.com/user/repo), a repo.json "
            "or plugins.json URL, a cloudstreamrepo:// link or a short code. Then pick its plugins."))
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        repos.append(hint)
        self.cs_repo_listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.cs_repo_listbox.add_css_class("boxed-list")
        self.cs_repo_entry = Adw.EntryRow(title=_("Add repository"), show_apply_button=True)
        self.cs_repo_entry.set_input_purpose(Gtk.InputPurpose.URL)
        self.cs_repo_entry.connect("apply", self._on_cs_repo_add_apply)
        self.cs_repo_listbox.append(self.cs_repo_entry)
        self._cs_repo_rows = []
        repos.append(self.cs_repo_listbox)
        box.append(repos)

        # PROVIDERS
        prov = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        head = Gtk.Box(spacing=8)
        head.append(_heading(_("INSTALLED PROVIDERS")))
        self.cs_search_entry = Gtk.SearchEntry(placeholder_text=_("Filter providers..."), width_request=220)
        head.append(self.cs_search_entry)
        head.append(_icon_button("view-refresh-symbolic", _("Reload plugins"), self._on_cs_reload_clicked))
        prov.append(head)
        self.cs_provider_listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.cs_provider_listbox.add_css_class("boxed-list")
        self.cs_provider_listbox.set_filter_func(self._cs_filter_func)
        self.cs_search_entry.connect("search-changed", lambda *a: self.cs_provider_listbox.invalidate_filter())
        prov.append(self.cs_provider_listbox)
        box.append(prov)

        stack.add_titled_with_icon(scroller, "cloudstream", _("CloudStream"), "application-x-executable-symbolic")
        # Tabs follow the order pages were added in: Custom comes last.
        custom = stack.get_child_by_name("custom")
        if custom is not None:
            page = stack.get_page(custom)
            title, icon = page.get_title(), page.get_icon_name()
            stack.remove(custom)
            stack.add_titled_with_icon(custom, "custom", title, icon)

        self._cs_syncing = True
        try:
            self.cs_enable_row.set_active(cloudstream.is_enabled())
            self.cs_auto_update_row.set_active(cloudstream.is_auto_update_enabled())
            self.cs_title_match_row.set_active(cloudstream.is_title_match_enabled())
        finally:
            self._cs_syncing = False
        self.cs_enable_row.connect("notify::active", self._on_cs_enable_toggled)
        self.cs_auto_update_row.connect("notify::active", self._on_cs_auto_update_toggled)
        self.cs_title_match_row.connect("notify::active", self._on_cs_title_match_toggled)
        cloudstream.add_providers_listener(lambda: GLib.idle_add(self._on_cs_providers_changed))
        cloudstream.add_rows_listener(lambda: GLib.idle_add(self._on_cs_rows_changed))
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

    def _on_cs_providers_changed(self):
        """The bridge loaded a new plugin set: catalogs and streams changed."""
        self._refresh_cloudstream_page_if_built()
        self._on_stream_sources_changed()
        return False

    def _populate_cloudstream_page(self):
        if getattr(self, "cs_page_box", None) is None:
            return
        from . import cloudstream
        self._cs_populated = True
        enabled = cloudstream.is_enabled()
        installed = cloudstream.get_installed()
        rows = cloudstream.provider_rows()
        self.cs_badge_providers.set_label(ngettext("{n} provider", "{n} providers", len(rows)).format(n=len(rows)))
        self.cs_badge_plugins.set_label(ngettext("{n} plugin", "{n} plugins", len(installed)).format(n=len(installed)))
        self.cs_badge_status.set_label(_("CloudStream enabled") if enabled else _("CloudStream disabled"))
        self.cs_badge_status.remove_css_class("plugin-enabled" if not enabled else "plugin-disabled")
        self.cs_badge_status.add_css_class("plugin-enabled" if enabled else "plugin-disabled")
        ok, message = cloudstream.runtime_status()
        self.cs_runtime_row.set_visible(not ok)
        self.cs_runtime_row.set_subtitle(GLib.markup_escape_text(
            _("{problem}. Build cloudstream-bridge (see readme.txt) or use the Flatpak.").format(problem=message)))
        self._populate_cs_repos()
        self._populate_cs_providers(rows)

    def _populate_cs_repos(self):
        from . import cloudstream
        for row in self._cs_repo_rows:
            self.cs_repo_listbox.remove(row)
        self._cs_repo_rows = []
        offered = cloudstream.repository_plugins()
        for repo in cloudstream.get_repositories():
            url = repo["url"]
            plugins = [p for p in offered if p["repo_url"] == url]
            n_inst = sum(1 for p in plugins if p["installed"])
            n_upd = sum(1 for p in plugins if p["update_available"])
            bits = [_("{count} plugins").format(count=len(plugins)),
                    _("{count} installed").format(count=n_inst)]
            if n_upd:
                bits.append(_("{count} update(s)").format(count=n_upd))
            if repo.get("error"):
                bits.append(_("error: {error}").format(error=str(repo["error"])[:120]))
            fetched = repo.get("fetched_at")
            if fetched:
                bits.append(_("checked {when}").format(when=time.strftime("%Y-%m-%d %H:%M", time.localtime(fetched))))
            row = Adw.ActionRow(title=GLib.markup_escape_text(repo.get("name") or url),
                                subtitle=GLib.markup_escape_text(" · ".join(bits) + "\n" + url))
            row.set_subtitle_lines(3)
            icon = Gtk.Image.new_from_icon_name("folder-download-symbolic")
            icon.add_css_class("accent")
            row.add_prefix(icon)
            browse = Gtk.Button(label=_("Plugins…"), valign=Gtk.Align.CENTER)
            browse.add_css_class("pill")
            if n_upd:
                browse.add_css_class("suggested-action")
            browse.connect("clicked", lambda _b, u=url: self._open_cs_plugin_picker(u))
            row.add_suffix(browse)
            row.add_suffix(self._copy_repo_url_button(url))
            row.add_suffix(_icon_button("view-refresh-symbolic", _("Check for updates"),
                                        lambda b, u=url: self._on_cs_repo_refresh_clicked(u, b)))
            row.add_suffix(_icon_button("user-trash-symbolic", _("Remove repository and its plugins"),
                                        lambda _b, r=repo: self._on_cs_repo_remove_clicked(r)))
            self.cs_repo_listbox.append(row)
            self._cs_repo_rows.append(row)

    def _populate_cs_providers(self, rows):
        from . import cloudstream
        lb = self.cs_provider_listbox
        while lb.get_first_child() is not None:
            lb.remove(lb.get_first_child())
        for err in cloudstream.load_errors():
            row = Adw.ActionRow(title=GLib.markup_escape_text(_("Could not load {file}").format(file=err.get("file", ""))),
                                subtitle=GLib.markup_escape_text(str(err.get("error", ""))[:300]))
            row.add_prefix(Gtk.Image.new_from_icon_name("dialog-error-symbolic"))
            row._filter_text = str(err.get("file", "")).lower()
            lb.append(row)
        if not rows:
            empty = Adw.ActionRow(
                title=_("No CloudStream plugins installed"),
                subtitle=_("Add a repository above, then press Plugins… to choose what to install."))
            empty.set_sensitive(False)
            empty._filter_text = ""
            lb.append(empty)
            return
        for info in rows:
            lb.append(self._cs_provider_row(info))

    def _cs_provider_row(self, info):
        pid = info["id"]
        row = Adw.ActionRow(use_markup=True)
        row.set_title(f"<b>{GLib.markup_escape_text(info['name'])}</b>")
        bits = [b for b in (info.get("description"), info.get("plugin") and _("plugin {name}").format(name=info["plugin"]),
                            info.get("repo_name"), info.get("language")) if b]
        subtitle = GLib.markup_escape_text(" · ".join(bits))
        if info.get("missing"):
            note = _("Some features may not work here: {names}").format(names=info["missing"])
            subtitle += ("\n" if subtitle else "") + f"<small>{GLib.markup_escape_text(note)}</small>"
        row.set_subtitle(subtitle)
        row.set_subtitle_lines(3 if info.get("missing") else 2)
        row._filter_text = " ".join(str(x) for x in (info["name"], *bits, *info.get("media_types", []))).lower()
        icon = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        icon.add_css_class("accent")
        row.add_prefix(icon)

        sfx = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        types = " | ".join(info.get("media_types") or [])
        if info.get("nsfw"):
            types = (types + " | 18+").strip(" |")
        if types:
            sfx.append(_pill(types, "plugin-tag-label"))
        if info.get("version"):
            ver = _pill(f"v{info['version']}", "dim-label", "caption")
            sfx.append(ver)
        test = Gtk.Button(label=_("Test"), valign=Gtk.Align.CENTER)
        test.add_css_class("flat")
        test.add_css_class("pill")
        test.connect("clicked", lambda b, i=pid, n=info["name"]: self._on_cs_test_clicked(i, n, b))
        sfx.append(test)

        switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=bool(info.get("enabled", True)))
        caps = Gtk.Box(valign=Gtk.Align.CENTER)
        caps.add_css_class("linked")
        ctl = {"switch": switch, "cap_box": caps, "pills": {}, "syncing": False}
        for cap, label, tip in (("stream", _("Stream"), _("Use this provider to find playable streams")),
                                ("catalog", _("Catalog"), _("Show this provider's home rows and search it"))):
            tb = Gtk.ToggleButton(label=label, valign=Gtk.Align.CENTER, tooltip_text=tip,
                                  active=bool(info.get(f"{cap}_enabled", True)))
            tb.add_css_class("caption")
            tb.connect("toggled", lambda b, s=pid, c=cap, x=ctl: self._on_custom_scraper_capability_toggled(b, s, c, x))
            ctl["pills"][cap] = tb
            caps.append(tb)
        caps.set_sensitive(switch.get_active())
        sfx.append(caps)
        switch.connect("notify::active", lambda s, _p, i=pid, x=ctl: self._on_custom_scraper_switch_toggled(s, i, x))
        sfx.append(switch)
        if info.get("plugin_key"):
            sfx.append(_icon_button("user-trash-symbolic", _("Uninstall plugin"),
                                    lambda b, k=info["plugin_key"], n=info.get("plugin") or info["name"]:
                                    self._on_cs_uninstall_clicked(k, n, b)))
        row.add_suffix(sfx)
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

    def _on_cs_enable_toggled(self, row, _pspec):
        if self._cs_syncing:
            return
        from . import cloudstream
        cloudstream.set_enabled(row.get_active())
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

    def _on_cs_repo_add_apply(self, row, *_args):
        url = row.get_text().strip()
        if not url:
            self._show_toast(_("Paste a CloudStream repository URL"))
            return
        row.set_sensitive(False)
        from . import cloudstream

        def done(repo, error):
            row.set_sensitive(True)
            if error:
                self._show_toast(_("Could not add the repository: {error}").format(error=error))
                return
            row.set_text("")
            self._populate_cloudstream_page()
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

        self._cs_run("Reload", cloudstream.reload_plugins, done)

    def _on_cs_test_clicked(self, scraper_id, name, button):
        button.set_sensitive(False)
        button.set_label(_("Testing..."))
        from . import cloudstream
        started = time.time()

        def done(result, error):
            button.set_sensitive(True)
            button.set_label(_("Test"))
            ok, msg = result if result else (False, error)
            ms = int((time.time() - started) * 1000)
            self._show_toast(("✓ " if ok else "✗ ") + f"{name}: {msg} ({ms} ms)")

        self._cs_run("Test", lambda: cloudstream.test_provider(scraper_id), done)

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
        checks = []
        for p in plugins:
            state = (_("update {old} → {new}").format(old=p["installed_version"], new=p["version"])
                     if p["update_available"] else _("installed") if p["installed"] else f"v{p['version']}")
            bits = [b for b in (p.get("description"), ", ".join(p.get("tv_types") or []), p.get("language"), state) if b]
            if p.get("status") == 0:
                bits.append(_("marked as down by its author"))
            row = Adw.ActionRow(title=GLib.markup_escape_text(p["name"]),
                                subtitle=GLib.markup_escape_text(" · ".join(bits)))
            row.set_subtitle_lines(2)
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            check.set_active(p["update_available"])
            check.set_sensitive(not p["installed"] or p["update_available"])
            row.add_prefix(check)
            row.set_activatable_widget(check)
            if p["installed"]:
                row.add_suffix(_icon_button("user-trash-symbolic", _("Uninstall"),
                                            lambda b, key=p["key"], r=row: self._cs_uninstall_from_picker(key, r, b)))
            row._filter_text = " ".join((p["name"], p.get("description") or "", p.get("language") or "",
                                         *(p.get("tv_types") or []))).lower()
            listbox.append(row)
            checks.append((check, p))
        if not plugins:
            listbox.append(Adw.ActionRow(title=_("This repository offers no plugins")))
        listbox.set_filter_func(lambda r: not search.get_text().strip()
                                or search.get_text().strip().lower() in getattr(r, "_filter_text", ""))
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
