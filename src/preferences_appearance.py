# preferences_appearance.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Appearance page of the Preferences dialog.

Theme colour swatches, AMOLED black, Home layout switches and the poster card
style (width, corner radius, landscape, labels, depth and hover effects). Values are
stored in ``app_prefs``; ``appearance`` restyles open windows as they change.
"""

from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gtk

from . import app_prefs, appearance

_POSTER_KEYS = (
    "poster_card_auto",
    "poster_card_width",
    "poster_card_radius",
    "poster_landscape",
    "continue_watching_landscape",
    "live_tv_landscape",
    "poster_hide_labels",
    "poster_title_only",
    "poster_labels_movie",
    "poster_labels_series",
    "poster_labels_anime",
    "poster_labels_live",
    "poster_title_image",
    "poster_text_title",
    "poster_hover_play",
    "poster_live_play",
    "poster_card_tooltips",
)

_swatch_provider = None


def _swatch_css():
    rules = [
        ".theme-swatch { min-width: 44px; min-height: 44px; padding: 0; border-radius: 9999px;"
        " border: none; box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.12); }",
        ".theme-swatch:hover { filter: brightness(1.1); }",
        ".theme-swatch-label { font-size: 12px; letter-spacing: 0.5px; opacity: 0.75; }",
        ".theme-swatch-label.selected { font-weight: bold; opacity: 1; }",
        ".theme-swatch-grid { padding: 18px 6px; }",
        ".poster-style-preview { background-color: rgba(255, 255, 255, 0.05);"
        " border: 1px solid rgba(255, 255, 255, 0.25); }",
        ".poster-style-row { padding: 12px; }",
    ]
    for theme_id, _label, _hex, _fg in appearance.THEMES:
        color = appearance.swatch_color(theme_id)
        if theme_id == "default":
            bg = "linear-gradient(135deg, #E5E5E5 50%, #3584E4 50%)"
            fg = "#111111"
        else:
            bg = color
            fg = appearance._readable_fg(color)
        rules.append(f".theme-swatch-{theme_id} {{ background: {bg}; color: {fg}; }}")
        rules.append(
            f".theme-swatch-{theme_id}.selected {{ box-shadow: 0 0 0 3px @window_bg_color,"
            f" 0 0 0 5px {color}; }}"
        )
    return "\n".join(rules)


def _refresh_swatch_css():
    global _swatch_provider
    display = Gdk.Display.get_default()
    if display is None:
        return
    if _swatch_provider is None:
        _swatch_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            display, _swatch_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2
        )
    css = _swatch_css()
    try:
        _swatch_provider.load_from_string(css)
    except AttributeError:
        _swatch_provider.load_from_data(css, -1)


def _preset_row(title, presets, current, on_selected):
    """A row with a title above a toggle group of presets.

    Returns ``(row, set_value)``; ``set_value(px)`` selects the matching preset
    without calling ``on_selected``.
    """
    row = Adw.PreferencesRow(activatable=False, focusable=False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.add_css_class("poster-style-row")
    label = Gtk.Label(xalign=0)
    label.add_css_class("heading")
    box.append(label)

    group = Adw.ToggleGroup(hexpand=True)
    group.add_css_class("round")
    for name, value in presets:
        group.add(Adw.Toggle(name=str(value), label=name))
    box.append(group)
    row.set_child(box)

    state = {"updating": False, "title": title, "value": current}
    names = dict((str(v), n) for n, v in presets)

    def _update_title(value):
        state["value"] = value
        name = names.get(str(value))
        t = state["title"]
        label.set_label(f"{t} ({name})" if name else f"{t} ({value}px)")

    def set_title(new_title):
        state["title"] = new_title
        _update_title(state["value"])

    def set_value(value):
        state["updating"] = True
        try:
            if str(value) in names:
                group.set_active_name(str(value))
            else:
                # A value without a preset (e.g. edited by hand) selects nothing.
                group.set_active(Gtk.INVALID_LIST_POSITION)
        finally:
            state["updating"] = False
        _update_title(value)

    def _on_active(*_a):
        if state["updating"]:
            return
        name = group.get_active_name()
        if name:
            _update_title(int(name))
            on_selected(int(name))

    group.connect("notify::active-name", _on_active)
    set_value(current)
    row._set_preset_title = set_title
    return row, set_value


class PreferencesAppearanceMixin:
    """Builds the Appearance page declared empty in ``preferences.blp``."""

    def _setup_appearance_prefs(self):
        self._pref_refreshers = getattr(self, "_pref_refreshers", {})
        self._pref_rows = getattr(self, "_pref_rows", {})
        self._pref_updating = False
        self._discover_dirty = getattr(self, "_discover_dirty", False)
        self._catalog_cache_dirty = getattr(self, "_catalog_cache_dirty", False)
        self._swatches = {}
        _refresh_swatch_css()

        page = self.appearance_page
        page.add(self._build_theme_group())
        page.add(self._build_display_group())
        page.add(self._build_home_layout_group())
        page.add(self._build_poster_style_group())
        page.add(self._build_depth_group())

    # --- theme --------------------------------------------------------------------

    def _build_theme_group(self):
        group = Adw.PreferencesGroup(title=_("Theme"))
        grid = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
            min_children_per_line=3,
            max_children_per_line=5,
            row_spacing=18,
            column_spacing=6,
        )
        grid.add_css_class("theme-swatch-grid")

        for theme_id, label, _hex, _fg in appearance.THEMES:
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER)
            button = Gtk.Button(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            button.add_css_class("theme-swatch")
            button.add_css_class(f"theme-swatch-{theme_id}")
            button.set_tooltip_text(label)
            icon = Gtk.Image()
            button.set_child(icon)
            name = Gtk.Label(label=label)
            name.add_css_class("theme-swatch-label")
            cell.append(button)
            cell.append(name)
            button.connect("clicked", lambda _b, t=theme_id: self._on_theme_swatch_clicked(t))
            child = Gtk.FlowBoxChild(child=cell, focusable=False)
            grid.append(child)
            self._swatches[theme_id] = (button, icon, name)

        frame = Gtk.Box()
        frame.add_css_class("card")
        frame.append(grid)
        grid.set_hexpand(True)
        group.add(frame)

        self._pref_refreshers["appearance_theme"] = lambda _v: self._update_swatches()
        self._pref_refreshers["appearance_custom_color"] = lambda _v: (
            _refresh_swatch_css(), self._update_swatches())
        self._update_swatches()
        return group

    def _update_swatches(self):
        current = app_prefs.get("appearance_theme")
        for theme_id, (button, icon, name) in self._swatches.items():
            selected = theme_id == current
            if selected:
                button.add_css_class("selected")
                name.add_css_class("selected")
            else:
                button.remove_css_class("selected")
                name.remove_css_class("selected")
            if theme_id == "custom":
                icon.set_from_icon_name("document-edit-symbolic")
            else:
                icon.set_from_icon_name("object-select-symbolic" if selected else None)

    def _on_theme_swatch_clicked(self, theme_id):
        if theme_id == "custom":
            self._choose_custom_color()
            return
        app_prefs.set("appearance_theme", theme_id)
        self._update_swatches()

    def _choose_custom_color(self):
        dialog = Gtk.ColorDialog(title=_("Custom Theme Color"), with_alpha=False)
        rgba = Gdk.RGBA()
        rgba.parse(appearance.swatch_color("custom"))

        def _done(dlg, result):
            try:
                color = dlg.choose_rgba_finish(result)
            except Exception:
                return  # cancelled
            if color is None:
                return
            hex_color = "#{:02X}{:02X}{:02X}".format(
                round(color.red * 255), round(color.green * 255), round(color.blue * 255))
            app_prefs.set("appearance_custom_color", hex_color)
            app_prefs.set("appearance_theme", "custom")
            _refresh_swatch_css()
            self._update_swatches()

        parent = self._dialog_parent() if hasattr(self, "_dialog_parent") else self
        root = parent.get_root() if hasattr(parent, "get_root") else None
        dialog.choose_rgba(root if isinstance(root, Gtk.Window) else None, rgba, None, _done)

    # --- display ----------------------------------------------------------------

    def _build_display_group(self):
        group = Adw.PreferencesGroup(title=_("Display"))
        group.add(self._make_pref_row("appearance_amoled"))
        blur_row = self._make_pref_row("appearance_blur")
        radius_row = self._make_pref_row("appearance_blur_radius")
        radius_row.set_sensitive(bool(app_prefs.get("appearance_blur")))
        blur_row.connect("notify::active", lambda r, _p: radius_row.set_sensitive(r.get_active()))
        group.add(blur_row)
        group.add(radius_row)
        return group

    # --- home layout --------------------------------------------------------------

    def _build_home_layout_group(self):
        group = Adw.PreferencesGroup(
            title=_("Home Layout"),
            description=_("Changes apply to Home and Discover when this dialog closes"),
        )
        group.add(self._make_pref_row("home_show_hero"))
        group.add(self._make_pref_row("home_show_catalog_type"))
        group.add(self._make_pref_row("home_hide_unreleased"))
        group.add(self._make_pref_row("home_hide_watched"))
        group.add(self._make_pref_row("home_cw_rows"))
        group.add(self._make_pref_row("home_cw_other_sources"))
        group.add(self._make_pref_row("home_catalog_rows"))

        catalogs = Adw.ActionRow(
            title=_("Catalogs"),
            subtitle=_("Reorder catalog rows and choose which ones are shown"),
            activatable=True,
        )
        catalogs.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        catalogs.connect("activated", lambda *_a: self._open_catalog_order_page())
        group.add(catalogs)
        return group

    # --- poster card style ----------------------------------------------------------

    def _build_poster_style_group(self):
        group = Adw.PreferencesGroup(
            title=_("Poster Card Style"),
            description=_("Tune card width and corner radius"),
        )
        reset = Gtk.Button(label=_("Reset"), valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        reset.connect("clicked", lambda *_a: self._reset_poster_style())
        group.set_header_suffix(reset)

        group.add(self._build_poster_preview())

        auto_row = self._make_pref_row("poster_card_auto")
        self._pref_rows["poster_card_auto"] = auto_row
        width_row, set_width = _preset_row(
            _("Target Width") if app_prefs.get("poster_card_auto") else _("Width"),
            appearance.WIDTH_PRESETS, app_prefs.get("poster_card_width"),
            lambda v: self._set_appearance_pref("poster_card_width", v))
        self._width_preset_row = width_row

        def _on_auto_toggled(*_a):
            self._sync_auto_width_title()
            self._update_poster_preview()

        auto_row.connect("notify::active", _on_auto_toggled)

        radius_row, set_radius = _preset_row(
            _("Corner Radius"), appearance.RADIUS_PRESETS, app_prefs.get("poster_card_radius"),
            lambda v: self._set_appearance_pref("poster_card_radius", v))
        group.add(auto_row)
        group.add(width_row)
        group.add(radius_row)
        self._pref_refreshers["poster_card_width"] = lambda v: (set_width(v), self._update_poster_preview())
        self._pref_refreshers["poster_card_radius"] = lambda v: (set_radius(v), self._update_poster_preview())

        for key in (
            "poster_landscape",
            "continue_watching_landscape",
            "live_tv_landscape",
        ):
            row = self._make_pref_row(key)
            row.connect("notify::active", lambda *_a: self._update_poster_preview())
            group.add(row)
        for key in app_prefs.CARD_LABEL_KEYS.values():
            row = self._make_pref_row(key)
            row.connect("notify::selected", lambda *_a: self._update_poster_preview())
            group.add(row)
        group.add(self._make_pref_row("poster_title_image"))
        group.add(self._make_pref_row("poster_text_title"))
        group.add(self._make_pref_row("poster_hover_play"))
        group.add(self._make_pref_row("poster_live_play"))
        group.add(self._make_pref_row("poster_card_tooltips"))
        self._update_poster_preview()
        return group

    def _build_poster_preview(self):
        row = Adw.PreferencesRow(activatable=False, focusable=False)
        box = Gtk.Box(spacing=24)
        box.add_css_class("poster-style-row")

        # Fixed-size slot so the dialog does not jump while the preview resizes.
        slot = Gtk.Box(valign=Gtk.Align.START, halign=Gtk.Align.START)
        widest = max(max(px for _name, px in appearance.WIDTH_PRESETS), appearance.AUTO_MAX_WIDTH)
        slot.set_size_request(int(widest * appearance.LANDSCAPE_WIDTH_SCALE) + 2, 0)
        self._poster_preview = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.START)
        self._poster_preview.add_css_class("pt-card-poster")
        self._poster_preview.add_css_class("poster-style-preview")
        self._poster_preview.set_overflow(Gtk.Overflow.HIDDEN)
        # The depth styles draw on this layer, as on the cards' sheen.
        sheen = Gtk.Box(hexpand=True, vexpand=True)
        sheen.add_css_class("pt-card-sheen")
        self._poster_preview.append(sheen)
        slot.append(self._poster_preview)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.START)
        title = Gtk.Label(label=_("Live Preview"), xalign=0)
        title.add_css_class("heading")
        self._poster_preview_size = Gtk.Label(xalign=0)
        self._poster_preview_radius = Gtk.Label(xalign=0)
        self._poster_preview_height = Gtk.Label(xalign=0)
        self._poster_preview_height.add_css_class("dim-label")
        self._poster_preview_height.add_css_class("caption")
        for w in (title, self._poster_preview_size, self._poster_preview_radius, self._poster_preview_height):
            info.append(w)

        box.append(slot)
        box.append(info)
        row.set_child(box)
        return row

    def _sync_auto_width_title(self):
        row = getattr(self, "_width_preset_row", None)
        if row is not None and hasattr(row, "_set_preset_title"):
            row._set_preset_title(
                _("Target Width") if app_prefs.get("poster_card_auto") else _("Width")
            )

    def _update_poster_preview(self):
        if not hasattr(self, "_poster_preview"):
            return
        width, poster_h, _card_h, landscape, _labels = appearance.card_metrics()
        self._poster_preview.set_size_request(width, poster_h)
        radius = app_prefs.get("poster_card_radius")
        size_fmt = _("Width: {px}px (Auto)") if app_prefs.get("poster_card_auto") else _("Width: {px}px")
        self._poster_preview_size.set_label(size_fmt.format(px=width))
        self._poster_preview_radius.set_label(_("Corner radius: {px}px").format(px=radius))
        self._poster_preview_height.set_label(
            (_("Height: {px}px (landscape)") if landscape else _("Height: {px}px")).format(px=poster_h))

    def _set_appearance_pref(self, key, value):
        self._on_pref_widget_changed(key, value)
        self._update_poster_preview()

    def _reset_poster_style(self):
        app_prefs.reset(_POSTER_KEYS)
        for key in _POSTER_KEYS:
            self._apply_pref_side_effects(key)
        self._refresh_pref_widgets(list(_POSTER_KEYS))

    def _refresh_appearance_widgets(self):
        _refresh_swatch_css()
        self._update_swatches()
        self._sync_auto_width_title()
        self._update_poster_preview()

    # --- depth --------------------------------------------------------------------

    def _build_depth_group(self):
        group = Adw.PreferencesGroup(
            title=_("Card Effects"),
            description=_("The live preview above shows the depth style"),
        )
        for key in ("poster_depth_effect", "poster_hover_effect"):
            group.add(self._make_pref_row(key))
        return group
