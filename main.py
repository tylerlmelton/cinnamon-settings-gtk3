#!/usr/bin/env python3
"""Modern GTK3 System Settings prototype for Cinnamon."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from pages import (
    build_accessibility_page,
    build_administration_page,
    build_appearance_page,
    build_clock_page,
    build_hardware_page,
    build_more_page,
    build_preferences_page,
    build_privacy_page,
    build_system_info_page,
    build_windows_page,
)
from spices import build_spices_page

HOME_TILES = [
    ("appearance", "Appearance", "applications-graphics-symbolic", "Themes, backgrounds, fonts, effects"),
    ("preferences", "Preferences", "preferences-system-symbolic", "Desktop, panel, notifications, gestures, startup"),
    ("windows", "Windows & Workspaces", "view-grid-symbolic", "Window behavior, tiling, workspaces, hot corners"),
    ("hardware", "Hardware", "video-display-symbolic", "Display, Bluetooth, network, sound, power, printers"),
    ("spices", "Spices", "application-x-addon-symbolic", "Actions, applets, desklets, extensions"),
    ("accessibility", "Accessibility", "preferences-desktop-accessibility-symbolic", "Zoom, screen reader, typing & mouse aids"),
    ("privacy", "Privacy", "preferences-system-privacy-symbolic", "Recent files, cleanup, connectivity"),
    ("clock", "Date & Time", "preferences-system-time-symbolic", "Time zone, network time, clock format"),
    ("administration", "Administration", "security-high-symbolic", "Users, login window, firewall, drivers, sources"),
    ("system-info", "System Information", "dialog-information-symbolic", "Device name, OS, hardware, storage, reports"),
]

NAV_ITEMS = [
    ("home", "Home", "go-home-symbolic", None, "home overview start"),
    ("appearance", "Appearance", "applications-graphics-symbolic", build_appearance_page, "theme icon font cursor pointer wallpaper background slideshow scale animation effects contrast mint-y mint-l mint-x"),
    ("preferences", "Preferences", "preferences-system-symbolic", build_preferences_page, "preferences desktop icons computer home trash volumes network general compositor fullscreen timer logout shutdown memory limit gestures swipe pinch tap touchpad language locale region input method fcitx ibus unicode notifications alert banner popup panel autohide height preferred default applications browser mail music video photos screensaver lock screen idle delay startup autostart boot"),
    ("windows", "Windows & Workspaces", "view-grid-symbolic", build_windows_page, "focus tile maximize workspace virtual desktop hotcorner corner expo scale overview"),
    ("hardware", "Hardware", "video-display-symbolic", build_hardware_page, "hardware display monitor resolution refresh rotation scaling hidpi fractional night light bluetooth pair wireless headphones color icc profile calibration disks storage drive ssd nvme partition wacom tablet stylus keyboard typing repeat shortcuts layouts numlock mouse touchpad pointer speed scroll tap click network wifi ethernet vpn proxy power battery sleep suspend hibernate lid brightness dimming printer cups queue print sound audio volume microphone speakers mute thunderbolt bolt dock"),
    ("spices", "Spices", "application-x-addon-symbolic", build_spices_page, "spices actions applets desklets extensions nemo context menu plugins download install"),
    ("accessibility", "Accessibility", "preferences-desktop-accessibility-symbolic", build_accessibility_page, "accessibility universal access zoom magnifier screen reader orca keyboard sticky slow bounce keys mouse hover dwell click"),
    ("privacy", "Privacy", "preferences-system-privacy-symbolic", build_privacy_page, "recent files trash temp cleanup history internet connectivity check portal"),
    ("clock", "Date & Time", "preferences-system-time-symbolic", build_clock_page, "date time clock timezone ntp 24h seconds calendar week"),
    ("administration", "Administration", "security-high-symbolic", build_administration_page, "administration admin users groups login window lightdm firewall gufw fingerprint driver manager software sources ppa synaptic grub boot"),
    ("system-info", "System Information", "dialog-information-symbolic", build_system_info_page, "system information info about mintreport os kernel cpu memory ram gpu graphics hardware report storage disks"),
]

# Drop-in CLI routing for `cinnamon-settings <module>` compatibility
MODULE_ROUTES: dict[str, tuple[str, str | None]] = {
    # Appearance
    "appearance": ("appearance", "main"),
    "themes": ("appearance", "main"),
    "backgrounds": ("appearance", "main"),
    "fonts": ("appearance", "main"),
    "effects": ("appearance", "main"),
    # Preferences
    "preferences": ("preferences", "main"),
    "desktop": ("preferences", "desktop"),
    "general": ("preferences", "general"),
    "gestures": ("preferences", "gestures"),
    "notifications": ("preferences", "notifications"),
    "panel": ("preferences", "panel"),
    "default": ("preferences", "preferred"),
    "screensaver": ("preferences", "screensaver"),
    "startup": ("preferences", "startup"),
    # Windows & Workspaces
    "windows": ("windows", None),
    "workspaces": ("windows", None),
    "hotcorner": ("windows", None),
    "tiling": ("windows", None),
    # Hardware
    "hardware": ("hardware", "main"),
    "display": ("hardware", "display"),
    "nightlight": ("hardware", "nightlight"),
    "night-light": ("hardware", "nightlight"),
    "bluetooth": ("hardware", "bluetooth"),
    "color": ("hardware", "color"),
    "disks": ("hardware", "disks"),
    "wacom": ("hardware", "tablet"),
    "tablet": ("hardware", "tablet"),
    "keyboard": ("hardware", "keyboard"),
    "mouse": ("hardware", "mouse"),
    "network": ("hardware", "network"),
    "power": ("hardware", "power"),
    "printers": ("hardware", "printers"),
    "sound": ("hardware", "sound"),
    "thunderbolt": ("hardware", "thunderbolt"),
    # Spices
    "spices": ("spices", None),
    "actions": ("spices", None),
    "applets": ("spices", None),
    "desklets": ("spices", None),
    "extensions": ("spices", None),
    # Other top-level pages
    "accessibility": ("accessibility", None),
    "universal-access": ("accessibility", None),
    "privacy": ("privacy", None),
    "calendar": ("clock", None),
    "datetime": ("clock", None),
    "admin": ("administration", None),
    "administration": ("administration", None),
    "info": ("system-info", None),
    "system-info": ("system-info", None),
}


class CinnamonSettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="System Settings")
        self.set_default_size(980, 680)
        self.set_icon_name("preferences-system")
        self.get_style_context().add_class("cinnamon-settings-window")

        # Header bar with Home + Back buttons (shown when not on Home)
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        title_lbl = Gtk.Label(label="System Settings")
        title_lbl.get_style_context().add_class("sidebar-title")
        header.set_custom_title(title_lbl)

        nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._back_btn = Gtk.Button()
        self._back_btn.set_tooltip_text("Back (Alt+Left)")
        self._back_btn.add(Gtk.Image.new_from_icon_name("go-previous-symbolic", Gtk.IconSize.MENU))
        self._back_btn.connect("clicked", lambda _b: self._go_back())

        self._home_btn = Gtk.Button()
        self._home_btn.set_tooltip_text("Home")
        self._home_btn.add(Gtk.Image.new_from_icon_name("go-home-symbolic", Gtk.IconSize.MENU))
        self._home_btn.connect("clicked", lambda _b: self.open_route("home", None))

        nav_box.pack_start(self._back_btn, False, False, 0)
        nav_box.pack_start(self._home_btn, False, False, 0)
        header.pack_start(nav_box)
        self.set_titlebar(header)

        # Full-width content stack (no sidebar)
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(140)
        self.add(self._stack)

        # Register lazy page builders
        self._builders: dict[str, callable] = {}
        self._page_widgets: dict[str, Gtk.Widget] = {}
        self._history: list[tuple[str, str | None]] = []
        self._history_idx: int = -1
        self._navigating_history: bool = False

        for page_id, _label, _icon_name, builder, _keywords in NAV_ITEMS:
            if page_id == "home":
                self._builders[page_id] = self._build_home_page
            else:
                self._builders[page_id] = builder

        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("button-press-event", self._on_button_press)
        self.connect("key-press-event", self._on_key_press)

        self.show_all()
        self.open_route("home", None)

    def _sync_header_nav(self) -> None:
        on_home = self._stack.get_visible_child_name() == "home"
        self._home_btn.set_sensitive(not on_home)
        self._back_btn.set_sensitive(self._history_idx > 0)

    def _build_home_page(self) -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        outer.set_halign(Gtk.Align.CENTER)
        outer.set_margin_top(34)
        outer.set_margin_bottom(36)
        outer.set_margin_start(32)
        outer.set_margin_end(32)

        title = Gtk.Label(label="System Settings")
        title.get_style_context().add_class("home-title")
        outer.pack_start(title, False, False, 0)

        home_search = Gtk.SearchEntry()
        home_search.set_placeholder_text("Find a setting…")
        home_search.set_size_request(380, -1)
        home_search.set_halign(Gtk.Align.CENTER)
        home_search.get_style_context().add_class("home-search")
        outer.pack_start(home_search, False, False, 4)

        flow = Gtk.FlowBox()
        flow.set_valign(Gtk.Align.START)
        flow.set_halign(Gtk.Align.CENTER)
        flow.set_min_children_per_line(3)
        flow.set_max_children_per_line(5)
        flow.set_homogeneous(True)
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_row_spacing(12)
        flow.set_column_spacing(12)

        kw_by_id = {pid: kw.lower() for pid, _l, _i, _b, kw in NAV_ITEMS}
        tile_entries: list[tuple[Gtk.FlowBoxChild, str, str]] = []

        for pid, tlabel, ticon, tdesc in HOME_TILES:
            btn = Gtk.Button()
            btn.set_size_request(175, 128)
            btn.get_style_context().add_class("home-tile-btn")

            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            vb.set_halign(Gtk.Align.CENTER)
            vb.set_valign(Gtk.Align.CENTER)

            ico = Gtk.Image.new_from_icon_name(ticon, Gtk.IconSize.DIALOG)
            ico.set_pixel_size(36)
            ico.get_style_context().add_class("home-tile-icon")
            vb.pack_start(ico, False, False, 0)

            tl = Gtk.Label(label=tlabel)
            tl.set_justify(Gtk.Justification.CENTER)
            tl.get_style_context().add_class("home-tile-title")
            vb.pack_start(tl, False, False, 0)

            dl = Gtk.Label(label=tdesc)
            dl.set_justify(Gtk.Justification.CENTER)
            dl.set_line_wrap(True)
            dl.set_max_width_chars(22)
            dl.get_style_context().add_class("home-tile-desc")
            vb.pack_start(dl, False, False, 0)

            btn.add(vb)
            btn.connect("clicked", lambda _b, p=pid: self.open_route(p, "main"))
            flow.add(btn)
            child = btn.get_parent()
            if isinstance(child, Gtk.FlowBoxChild):
                tile_entries.append((child, pid, f"{tlabel} {tdesc} {kw_by_id.get(pid, '')}".lower()))

        def _on_home_search(entry: Gtk.SearchEntry) -> None:
            q = entry.get_text().strip().lower()
            for child, _pid, hay in tile_entries:
                child.set_visible(not q or q in hay)

        def _on_home_activate(entry: Gtk.SearchEntry) -> None:
            q = entry.get_text().strip().lower()
            if not q:
                return
            for child, pid, _hay in tile_entries:
                if child.get_visible():
                    self.open_route(pid, "main")
                    break

        home_search.connect("search-changed", _on_home_search)
        home_search.connect("activate", _on_home_activate)

        outer.pack_start(flow, True, True, 8)
        scroll.add(outer)
        return scroll

    def _ensure_page(self, page_id: str) -> Gtk.Widget | None:
        widget = self._page_widgets.get(page_id)
        if widget is not None:
            return widget
        builder = self._builders.get(page_id)
        if builder is None:
            return None
        widget = builder()
        self._stack.add_named(widget, page_id)
        self._page_widgets[page_id] = widget
        widget.show_all()
        if isinstance(widget, Gtk.Stack):
            if widget.get_child_by_name("main") is not None:
                widget.set_visible_child_name("main")
            widget.connect(
                "notify::visible-child-name",
                self._on_subpage_changed,
                page_id,
            )
        return widget

    def _record_history(self, page_id: str, sub_name: str | None) -> None:
        if self._navigating_history:
            return
        entry = (page_id, sub_name)
        if 0 <= self._history_idx < len(self._history) and self._history[self._history_idx] == entry:
            self._sync_header_nav()
            return
        # Truncate forward history when branching
        del self._history[self._history_idx + 1 :]
        self._history.append(entry)
        self._history_idx = len(self._history) - 1
        self._sync_header_nav()

    def _navigate_to_entry(self, page_id: str, sub_name: str | None) -> None:
        self._navigating_history = True
        try:
            widget = self._ensure_page(page_id)
            self._stack.set_visible_child_name(page_id)
            if sub_name and isinstance(widget, Gtk.Stack):
                child = widget.get_child_by_name(sub_name)
                if child is not None and hasattr(child, "ensure_built"):
                    child.ensure_built()
                widget.set_visible_child_name(sub_name)
        finally:
            self._navigating_history = False
        self._sync_header_nav()

    def _go_back(self) -> bool:
        if self._history_idx > 0:
            self._history_idx -= 1
            page_id, sub_name = self._history[self._history_idx]
            self._navigate_to_entry(page_id, sub_name)
            return True
        return False

    def _go_forward(self) -> bool:
        if self._history_idx + 1 < len(self._history):
            self._history_idx += 1
            page_id, sub_name = self._history[self._history_idx]
            self._navigate_to_entry(page_id, sub_name)
            return True
        return False

    def _on_button_press(self, _win: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 8:  # Mouse Back
            return self._go_back()
        if event.button == 9:  # Mouse Forward
            return self._go_forward()
        return False

    def _on_key_press(self, _win: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if event.state & Gdk.ModifierType.MOD1_MASK:
            if event.keyval == Gdk.KEY_Left:
                return self._go_back()
            if event.keyval == Gdk.KEY_Right:
                return self._go_forward()
        return False

    def _on_subpage_changed(self, stack: Gtk.Stack, _pspec, page_id: str) -> None:
        if self._stack.get_visible_child_name() == page_id:
            self._record_history(page_id, stack.get_visible_child_name())

    def open_route(self, page_id: str, sub_name: str | None = None) -> None:
        """Jump directly to a page or sub-page (used by Home tiles and CLI routing)."""
        widget = self._ensure_page(page_id)
        self._stack.set_visible_child_name(page_id)
        if sub_name and widget is not None:
            if hasattr(widget, "open_subpage"):
                widget.open_subpage(sub_name)
            elif isinstance(widget, Gtk.Stack) and widget.get_child_by_name(sub_name) is not None:
                widget.set_visible_child_name(sub_name)
        actual_sub = widget.get_visible_child_name() if isinstance(widget, Gtk.Stack) else None
        self._record_history(page_id, actual_sub)


class CinnamonSettingsApp(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id="org.cinnamon.SettingsGtk3Prototype",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )

    def do_activate(self) -> None:
        self._load_css()
        win = self.props.active_window
        if not win:
            win = CinnamonSettingsWindow(self)
        win.present()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        self.activate()
        args = command_line.get_arguments()[1:]
        if args:
            mod = args[0].strip().lower()
            route = MODULE_ROUTES.get(mod)
            if route is not None:
                win = self.props.active_window
                if isinstance(win, CinnamonSettingsWindow):
                    win.open_route(route[0], route[1])
        return 0

    def _load_css(self) -> None:
        css_path = Path(__file__).parent / "style.css"
        if not css_path.is_file():
            return
        provider = Gtk.CssProvider()
        provider.load_from_path(str(css_path))
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )


def main() -> int:
    app = CinnamonSettingsApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
