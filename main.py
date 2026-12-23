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

NAV_ITEMS = [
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

        # Header bar
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        title_lbl = Gtk.Label(label="System Settings")
        title_lbl.get_style_context().add_class("sidebar-title")
        header.set_custom_title(title_lbl)
        self.set_titlebar(header)

        # Main horizontal layout: sidebar + stack
        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.add(root)

        # Sidebar
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sidebar.set_size_request(250, -1)
        sidebar.get_style_context().add_class("settings-sidebar")

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text("Search settings…")
        self._search.get_style_context().add_class("sidebar-search")
        self._search.connect("search-changed", self._on_search_changed)
        sidebar.pack_start(self._search, False, False, 0)

        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._listbox = Gtk.ListBox()
        self._listbox.get_style_context().add_class("sidebar-list")
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.connect("row-selected", self._on_row_selected)
        sidebar_scroll.add(self._listbox)
        sidebar.pack_start(sidebar_scroll, True, True, 0)

        root.pack_start(sidebar, False, False, 0)

        # Content stack
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(140)
        root.pack_start(self._stack, True, True, 0)

        # Populate sidebar rows (pages are lazy-loaded on first visit for fast startup)
        self._rows: list[tuple[Gtk.ListBoxRow, str, str]] = []
        self._row_by_id: dict[str, Gtk.ListBoxRow] = {}
        self._builders: dict[str, callable] = {}
        self._page_widgets: dict[str, Gtk.Widget] = {}
        self._history: list[tuple[str, str | None]] = []
        self._history_idx: int = -1
        self._navigating_history: bool = False

        for page_id, label, icon_name, builder, keywords in NAV_ITEMS:
            self._builders[page_id] = builder

            row = Gtk.ListBoxRow()
            row.page_id = page_id  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
            icon.set_pixel_size(18)
            lbl = Gtk.Label(label=label)
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("sidebar-row-label")
            box.pack_start(icon, False, False, 0)
            box.pack_start(lbl, True, True, 0)
            row.add(box)

            self._listbox.add(row)
            self._rows.append((row, label.lower(), keywords.lower()))
            self._row_by_id[page_id] = row

        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("button-press-event", self._on_button_press)
        self.connect("key-press-event", self._on_key_press)

        self.show_all()

        # Select first item (Appearance) and start scrolled to the very top
        first_row = self._listbox.get_row_at_index(0)
        if first_row is not None:
            self._listbox.select_row(first_row)
            first_row.grab_focus()

        def _scroll_initial_to_top() -> bool:
            widget = self._page_widgets.get("appearance")
            if isinstance(widget, Gtk.Stack):
                widget.set_visible_child_name("main")
                main_page = widget.get_child_by_name("main")
                if isinstance(main_page, Gtk.ScrolledWindow):
                    main_page.get_vadjustment().set_value(0)
            elif isinstance(widget, Gtk.ScrolledWindow):
                widget.get_vadjustment().set_value(0)
            return False

        GLib.idle_add(_scroll_initial_to_top)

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
            return
        # Truncate forward history when branching
        del self._history[self._history_idx + 1 :]
        self._history.append(entry)
        self._history_idx = len(self._history) - 1

    def _navigate_to_entry(self, page_id: str, sub_name: str | None) -> None:
        self._navigating_history = True
        try:
            widget = self._ensure_page(page_id)
            row = self._row_by_id.get(page_id)
            if row is not None:
                if not row.get_visible():
                    self._search.set_text("")
                self._listbox.select_row(row)
            self._stack.set_visible_child_name(page_id)
            if sub_name and isinstance(widget, Gtk.Stack):
                child = widget.get_child_by_name(sub_name)
                if child is not None and hasattr(child, "ensure_built"):
                    child.ensure_built()
                widget.set_visible_child_name(sub_name)
        finally:
            self._navigating_history = False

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

    def _on_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is not None:
            page_id = getattr(row, "page_id", None)
            if page_id:
                widget = self._ensure_page(page_id)
                if (
                    not self._navigating_history
                    and isinstance(widget, Gtk.Stack)
                    and widget.get_child_by_name("main") is not None
                ):
                    self._navigating_history = True
                    try:
                        widget.set_visible_child_name("main")
                    finally:
                        self._navigating_history = False
                self._stack.set_visible_child_name(page_id)
                sub_name = widget.get_visible_child_name() if isinstance(widget, Gtk.Stack) else None
                self._record_history(page_id, sub_name)

    def open_route(self, page_id: str, sub_name: str | None = None) -> None:
        """Jump directly to a page or sub-page (used by CLI module routing)."""
        widget = self._ensure_page(page_id)
        row = self._row_by_id.get(page_id)
        if row is not None:
            if not row.get_visible():
                self._search.set_text("")
            self._navigating_history = True
            try:
                self._listbox.select_row(row)
            finally:
                self._navigating_history = False
        self._stack.set_visible_child_name(page_id)
        if sub_name and widget is not None:
            if hasattr(widget, "open_subpage"):
                widget.open_subpage(sub_name)
            elif isinstance(widget, Gtk.Stack) and widget.get_child_by_name(sub_name) is not None:
                widget.set_visible_child_name(sub_name)
        actual_sub = widget.get_visible_child_name() if isinstance(widget, Gtk.Stack) else None
        self._record_history(page_id, actual_sub)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text().strip().lower()
        first_visible: Gtk.ListBoxRow | None = None
        for row, label, keywords in self._rows:
            matches = not query or query in label or query in keywords
            row.set_visible(matches)
            if matches and first_visible is None:
                first_visible = row
        selected = self._listbox.get_selected_row()
        if (selected is None or not selected.get_visible()) and first_visible is not None:
            self._listbox.select_row(first_visible)

    def _on_open_classic(self, _btn: Gtk.Button) -> None:
        try:
            subprocess.Popen(
                ["cinnamon-settings"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass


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
