"""Reusable modern GTK3 preference widgets with live GSettings bindings."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, Gtk


def safe_settings(schema_id: str) -> Gio.Settings | None:
    """Return a Gio.Settings instance if the schema exists, else None."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None:
        return None
    schema = source.lookup(schema_id, True)
    if schema is None:
        return None
    return Gio.Settings.new(schema_id)


def has_key(settings: Gio.Settings | None, key: str) -> bool:
    if settings is None:
        return False
    schema = settings.get_property("settings-schema")
    return schema is not None and schema.has_key(key)


class SettingsPage(Gtk.ScrolledWindow):
    """A scrollable, centered settings page with header and preference groups."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        back_label: str = "",
        on_back=None,
        expand_content: bool = False,
    ) -> None:
        super().__init__()
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_hexpand(True)
        self.set_vexpand(True)

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_halign(Gtk.Align.FILL if expand_content else Gtk.Align.CENTER)
        outer.set_hexpand(True)

        self._container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._container.set_size_request(620, -1)
        self._container.set_margin_top(24)
        self._container.set_margin_bottom(32)
        self._container.set_margin_start(28)
        self._container.set_margin_end(28)
        outer.pack_start(self._container, expand_content, expand_content, 0)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        if back_label and on_back is not None:
            back_btn = Gtk.Button()
            back_btn.set_halign(Gtk.Align.START)
            back_btn.set_margin_bottom(6)
            back_btn.get_style_context().add_class("group-header-btn")
            bbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            bbox.pack_start(
                Gtk.Image.new_from_icon_name("go-previous-symbolic", Gtk.IconSize.MENU),
                False,
                False,
                0,
            )
            bbox.pack_start(Gtk.Label(label=back_label), False, False, 0)
            back_btn.add(bbox)
            back_btn.connect("clicked", lambda _b: on_back())
            header.pack_start(back_btn, False, False, 0)

        title_lbl = Gtk.Label(label=title)
        title_lbl.set_xalign(0)
        title_lbl.get_style_context().add_class("page-title")
        header.pack_start(title_lbl, False, False, 0)

        if subtitle:
            sub_lbl = Gtk.Label(label=subtitle)
            sub_lbl.set_xalign(0)
            sub_lbl.set_line_wrap(True)
            sub_lbl.get_style_context().add_class("page-subtitle")
            header.pack_start(sub_lbl, False, False, 0)

        self._container.pack_start(header, False, False, 0)
        self.add(outer)

    def add_group(self, group: Gtk.Widget) -> None:
        self._container.pack_start(group, False, False, 0)


class SettingsGroup(Gtk.Box):
    """A titled card containing preference rows."""

    def __init__(
        self,
        title: str = "",
        description: str = "",
        header_suffix: Gtk.Widget | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        if title or header_suffix is not None:
            header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            header_box.set_margin_bottom(6)
            if title:
                lbl = Gtk.Label(label=title)
                lbl.set_xalign(0)
                lbl.set_valign(Gtk.Align.CENTER)
                lbl.get_style_context().add_class("group-title")
                lbl.set_margin_bottom(0)
                header_box.pack_start(lbl, True, True, 0)
            if header_suffix is not None:
                header_suffix.set_valign(Gtk.Align.CENTER)
                header_box.pack_end(header_suffix, False, False, 0)
            self.pack_start(header_box, False, False, 0)

        if description:
            desc = Gtk.Label(label=description)
            desc.set_xalign(0)
            desc.set_line_wrap(True)
            desc.get_style_context().add_class("group-description")
            self.pack_start(desc, False, False, 0)

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self._listbox.get_style_context().add_class("settings-card")
        self.pack_start(self._listbox, False, False, 0)

    def add_row(self, row: Gtk.ListBoxRow) -> None:
        self._listbox.add(row)


class _BaseRow(Gtk.ListBoxRow):
    """Base preference row with title, optional subtitle, and trailing widget."""

    def __init__(self, title: str, subtitle: str = "") -> None:
        super().__init__()
        self.set_activatable(False)

        self._hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self._hbox.set_valign(Gtk.Align.CENTER)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_valign(Gtk.Align.CENTER)

        title_lbl = Gtk.Label(label=title)
        title_lbl.set_xalign(0)
        title_lbl.set_line_wrap(True)
        title_lbl.get_style_context().add_class("row-title")
        text_box.pack_start(title_lbl, False, False, 0)

        if subtitle:
            sub_lbl = Gtk.Label(label=subtitle)
            sub_lbl.set_xalign(0)
            sub_lbl.set_line_wrap(True)
            sub_lbl.get_style_context().add_class("row-subtitle")
            text_box.pack_start(sub_lbl, False, False, 0)

        self._hbox.pack_start(text_box, True, True, 0)
        self.add(self._hbox)

    def set_suffix(self, widget: Gtk.Widget) -> None:
        widget.set_valign(Gtk.Align.CENTER)
        self._hbox.pack_end(widget, False, False, 0)


class SwitchRow(_BaseRow):
    """Boolean toggle row bound to a GSettings key."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        settings: Gio.Settings | None = None,
        key: str | None = None,
    ) -> None:
        super().__init__(title, subtitle)
        self.switch = Gtk.Switch()
        self.set_suffix(self.switch)

        if settings and key and has_key(settings, key):
            settings.bind(key, self.switch, "active", Gio.SettingsBindFlags.DEFAULT)
        elif settings is not None:
            self.switch.set_sensitive(False)


class SpinRow(_BaseRow):
    """Numeric spinner row bound to an integer GSettings key."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        min_val: float = 0,
        max_val: float = 100,
        step: float = 1,
        digits: int = 0,
        settings: Gio.Settings | None = None,
        key: str | None = None,
    ) -> None:
        super().__init__(title, subtitle)
        adj = Gtk.Adjustment(
            value=min_val,
            lower=min_val,
            upper=max_val,
            step_increment=step,
            page_increment=step * 5,
        )
        self.spin = Gtk.SpinButton(adjustment=adj, digits=digits)
        self.set_suffix(self.spin)

        if settings and key and has_key(settings, key):
            settings.bind(key, self.spin, "value", Gio.SettingsBindFlags.DEFAULT)
        elif settings is not None:
            self.spin.set_sensitive(False)


class ScaleRow(_BaseRow):
    """Slider row bound to a double GSettings key."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        min_val: float = 0.5,
        max_val: float = 2.0,
        step: float = 0.05,
        digits: int = 2,
        settings: Gio.Settings | None = None,
        key: str | None = None,
    ) -> None:
        super().__init__(title, subtitle)
        adj = Gtk.Adjustment(
            value=min_val,
            lower=min_val,
            upper=max_val,
            step_increment=step,
            page_increment=step * 2,
        )
        self.scale = Gtk.Scale(
            orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj
        )
        self.scale.set_size_request(170, -1)
        self.scale.set_digits(digits)
        self.scale.set_draw_value(True)
        self.scale.set_value_pos(Gtk.PositionType.LEFT)
        self.set_suffix(self.scale)

        if settings and key and has_key(settings, key):
            schema = settings.get_property("settings-schema")
            vtype = schema.get_key(key).get_value_type().dup_string() if schema else "d"

            def _read_val() -> float:
                if vtype == "i":
                    return float(settings.get_int(key))
                if vtype == "u":
                    return float(settings.get_uint(key))
                return settings.get_double(key)

            def _write_val(val: float) -> None:
                if vtype == "i":
                    iv = int(round(val))
                    if settings.get_int(key) != iv:
                        settings.set_int(key, iv)
                elif vtype == "u":
                    uv = max(0, int(round(val)))
                    if settings.get_uint(key) != uv:
                        settings.set_uint(key, uv)
                else:
                    dv = round(val, digits)
                    if abs(settings.get_double(key) - dv) > 1e-4:
                        settings.set_double(key, dv)

            adj.set_value(_read_val())

            def on_changed(a: Gtk.Adjustment) -> None:
                _write_val(a.get_value())

            def on_external(_s: Gio.Settings, _k: str) -> None:
                val = _read_val()
                if abs(adj.get_value() - val) > 1e-4:
                    adj.set_value(val)

            adj.connect("value-changed", on_changed)
            settings.connect(f"changed::{key}", on_external)
        elif settings is not None:
            self.scale.set_sensitive(False)


class ComboRow(_BaseRow):
    """Dropdown row bound to a string GSettings key."""

    def __init__(
        self,
        title: str,
        options: list[tuple[str, str]],
        subtitle: str = "",
        settings: Gio.Settings | None = None,
        key: str | None = None,
    ) -> None:
        super().__init__(title, subtitle)
        self.combo = Gtk.ComboBoxText()
        for value, label in options:
            self.combo.append(value, label)
        self.set_suffix(self.combo)

        if settings and key and has_key(settings, key):
            current = settings.get_string(key)
            self.combo.set_active_id(current)

            self._updating = False

            def on_changed(cb: Gtk.ComboBoxText) -> None:
                if self._updating:
                    return
                val = cb.get_active_id()
                if val is not None and settings.get_string(key) != val:
                    settings.set_string(key, val)

            def on_external(s: Gio.Settings, k: str) -> None:
                val = s.get_string(k)
                self._updating = True
                self.combo.set_active_id(val)
                self._updating = False

            self.combo.connect("changed", on_changed)
            settings.connect(f"changed::{key}", on_external)
        elif settings is not None:
            self.combo.set_sensitive(False)


class FontRow(_BaseRow):
    """Font chooser button row bound to a string GSettings key."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        settings: Gio.Settings | None = None,
        key: str | None = None,
    ) -> None:
        super().__init__(title, subtitle)
        self.font_btn = Gtk.FontButton()
        self.font_btn.set_use_font(True)
        self.font_btn.set_use_size(False)
        self.set_suffix(self.font_btn)

        if settings and key and has_key(settings, key):
            current = settings.get_string(key)
            if current:
                self.font_btn.set_font(current)

            self._updating = False

            def on_font_set(btn: Gtk.FontButton) -> None:
                if self._updating:
                    return
                val = btn.get_font()
                if val and settings.get_string(key) != val:
                    settings.set_string(key, val)

            def on_external(s: Gio.Settings, k: str) -> None:
                val = s.get_string(k)
                if val:
                    self._updating = True
                    self.font_btn.set_font(val)
                    self._updating = False

            self.font_btn.connect("font-set", on_font_set)
            settings.connect(f"changed::{key}", on_external)
        elif settings is not None:
            self.font_btn.set_sensitive(False)


class ActionRow(_BaseRow):
    """Row with a button on the right (e.g., for launching legacy modules)."""

    def __init__(
        self,
        title: str,
        button_label: str,
        on_click,
        subtitle: str = "",
    ) -> None:
        super().__init__(title, subtitle)
        btn = Gtk.Button(label=button_label)
        btn.get_style_context().add_class("pill-button")
        btn.connect("clicked", lambda _b: on_click())
        self.set_suffix(btn)


class NavigationRow(Gtk.ListBoxRow):
    """Full-width clickable button row with optional icon and chevron that opens a sub-page."""

    def __init__(
        self,
        title: str,
        on_click,
        subtitle: str = "",
        icon_name: str = "",
    ) -> None:
        super().__init__()
        self.set_activatable(False)
        self.get_style_context().add_class("nav-row")

        btn = Gtk.Button()
        btn.get_style_context().add_class("nav-row-btn")
        btn.connect("clicked", lambda _b: on_click())

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        hbox.set_valign(Gtk.Align.CENTER)

        if icon_name:
            icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
            icon.set_pixel_size(20)
            icon.set_valign(Gtk.Align.CENTER)
            hbox.pack_start(icon, False, False, 0)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_valign(Gtk.Align.CENTER)

        title_lbl = Gtk.Label(label=title)
        title_lbl.set_xalign(0)
        title_lbl.set_line_wrap(True)
        title_lbl.get_style_context().add_class("row-title")
        text_box.pack_start(title_lbl, False, False, 0)

        if subtitle:
            sub_lbl = Gtk.Label(label=subtitle)
            sub_lbl.set_xalign(0)
            sub_lbl.set_line_wrap(True)
            sub_lbl.get_style_context().add_class("row-subtitle")
            text_box.pack_start(sub_lbl, False, False, 0)

        hbox.pack_start(text_box, True, True, 0)

        chevron = Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.MENU)
        chevron.set_valign(Gtk.Align.CENTER)
        chevron.get_style_context().add_class("nav-row-chevron")
        hbox.pack_end(chevron, False, False, 0)

        btn.add(hbox)
        self.add(btn)
