#!/usr/bin/env python3
"""Modern GTK3 System Settings prototype for Cinnamon."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, Gtk

from pages import (
    build_appearance_page,
    build_clock_page,
    build_more_page,
    build_notifications_page,
    build_privacy_page,
    build_windows_page,
)
from spices import build_spices_page

NAV_ITEMS = [
    ("appearance", "Appearance", "preferences-desktop-theme-symbolic", build_appearance_page, "theme icon font cursor pointer wallpaper background slideshow scale animation effects contrast mint-y mint-l mint-x"),
    ("windows", "Windows & Workspaces", "preferences-system-windows-symbolic", build_windows_page, "focus tile maximize workspace virtual desktop"),
    ("spices", "Spices", "application-x-addon-symbolic", build_spices_page, "spices actions applets desklets extensions nemo context menu plugins download install"),
    ("notifications", "Notifications", "preferences-system-notifications-symbolic", build_notifications_page, "alert banner popup fullscreen"),
    ("privacy", "Privacy", "preferences-system-privacy-symbolic", build_privacy_page, "recent files trash temp cleanup history internet connectivity check portal"),
    ("clock", "Date & Clock", "preferences-system-time-symbolic", build_clock_page, "time 24h seconds date"),
    ("more", "More Settings", "view-more-symbolic", build_more_page, "display sound network bluetooth power panel"),
]


class CinnamonSettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="System Settings")
        self.set_default_size(980, 680)
        self.get_style_context().add_class("cinnamon-settings-window")

        # Header bar
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_lbl = Gtk.Label(label="System Settings")
        title_lbl.get_style_context().add_class("sidebar-title")
        badge = Gtk.Label(label="GTK3")
        badge.get_style_context().add_class("status-badge")
        title_box.pack_start(title_lbl, False, False, 0)
        title_box.pack_start(badge, False, False, 0)
        header.set_custom_title(title_box)

        legacy_btn = Gtk.Button(label="Classic Settings")
        legacy_btn.set_tooltip_text("Open original cinnamon-settings")
        legacy_btn.connect("clicked", self._on_open_classic)
        header.pack_end(legacy_btn)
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

        # Populate pages and sidebar rows
        self._rows: list[tuple[Gtk.ListBoxRow, str, str]] = []
        for page_id, label, icon_name, builder, keywords in NAV_ITEMS:
            page_widget = builder()
            self._stack.add_named(page_widget, page_id)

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

        self.show_all()

        # Select first item
        first_row = self._listbox.get_row_at_index(0)
        if first_row is not None:
            self._listbox.select_row(first_row)

    def _on_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is not None:
            page_id = getattr(row, "page_id", None)
            if page_id:
                self._stack.set_visible_child_name(page_id)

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
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )

    def do_activate(self) -> None:
        self._load_css()
        win = self.props.active_window
        if not win:
            win = CinnamonSettingsWindow(self)
        win.present()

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
