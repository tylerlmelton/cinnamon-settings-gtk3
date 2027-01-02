"""Live Cinnamon settings pages built with modern GTK3."""

from __future__ import annotations

import colorsys
import concurrent.futures
import datetime
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import urllib.parse
import zoneinfo
from pathlib import Path

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

from spices import build_themes_add_remove_section
from widgets import (
    ActionRow,
    ComboRow,
    FontRow,
    NavigationRow,
    ScaleRow,
    SettingsGroup,
    SettingsPage,
    SpinRow,
    SwitchRow,
    has_key,
    safe_settings,
)

ACCENT_COLORS = [
    ("", "Green", "swatch-green"),
    ("Aqua", "Aqua", "swatch-aqua"),
    ("Blue", "Blue", "swatch-blue"),
    ("Teal", "Teal", "swatch-teal"),
    ("Sand", "Sand", "swatch-sand"),
    ("Orange", "Orange", "swatch-orange"),
    ("Red", "Red", "swatch-red"),
    ("Pink", "Pink", "swatch-pink"),
    ("Purple", "Purple", "swatch-purple"),
    ("Grey", "Grey", "swatch-grey"),
    ("Brown", "Brown", "swatch-brown"),
]

THEME_FAMILIES = [
    ("Mint-Y", "Mint-Y"),
    ("Mint-L", "Mint-L"),
    ("Mint-X", "Mint-X"),
]


def _find_theme_dir(name: str, search_dirs: list[Path], subdir: str) -> Path | None:
    for base in search_dirs:
        candidate = base / name / subdir
        if candidate.is_dir():
            return candidate
    return None


def _load_theme_png_thumb(
    name: str,
    search_dirs: list[Path],
    subdir: str,
    width: int,
    height: int,
) -> GdkPixbuf.Pixbuf | None:
    d = _find_theme_dir(name, search_dirs, subdir)
    if d is None:
        return None
    for fname in ("thumbnail.png", "thumbnail-dark.png"):
        p = d / fname
        if p.is_file():
            try:
                return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(p), width, height, True)
            except Exception:
                pass
    return None


def _load_icon_theme_thumb(name: str, icon_size: int = 24) -> GdkPixbuf.Pixbuf | None:
    """Render a horizontal strip of 3 representative icons from the given icon theme."""
    try:
        it = Gtk.IconTheme()
        it.set_custom_theme(name)
        sample_names = [
            ("folder", "inode-directory"),
            ("text-x-generic", "document-open"),
            ("applications-system", "preferences-system"),
        ]
        pixbufs: list[GdkPixbuf.Pixbuf] = []
        for candidates in sample_names:
            pb = None
            for icon_name in candidates:
                info = it.lookup_icon(icon_name, icon_size, Gtk.IconLookupFlags.FORCE_SIZE)
                if info is not None:
                    try:
                        pb = info.load_icon()
                        break
                    except Exception:
                        pass
            if pb is not None:
                pixbufs.append(pb)
        if not pixbufs:
            return None

        gap = 4
        total_w = len(pixbufs) * icon_size + (len(pixbufs) - 1) * gap
        canvas = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, total_w, icon_size)
        canvas.fill(0x00000000)
        for idx, pb in enumerate(pixbufs):
            scaled = pb
            if pb.get_width() != icon_size or pb.get_height() != icon_size:
                scaled = pb.scale_simple(icon_size, icon_size, GdkPixbuf.InterpType.BILINEAR)
            if scaled is not None:
                scaled.composite(
                    canvas,
                    idx * (icon_size + gap),
                    0,
                    icon_size,
                    icon_size,
                    idx * (icon_size + gap),
                    0,
                    1.0,
                    1.0,
                    GdkPixbuf.InterpType.BILINEAR,
                    255,
                )
        return canvas
    except Exception:
        return None


def _load_xcursor_pixbuf(cursor_file: Path, target_size: int = 32) -> GdkPixbuf.Pixbuf | None:
    """Parse an Xcursor binary file and return a GdkPixbuf for the best-matching size."""
    try:
        data = cursor_file.read_bytes()
        if len(data) < 16 or data[:4] != b"Xcur":
            return None
        _magic, header_size, _version, ntoc = struct.unpack_from("<4sIII", data, 0)
        best_pos = None
        best_diff = 10**9
        offset = header_size
        for _ in range(ntoc):
            if offset + 12 > len(data):
                break
            ctype, subtype, pos = struct.unpack_from("<III", data, offset)
            offset += 12
            if ctype == 0xFFFD0002:  # XCURSOR_IMAGE_TYPE
                diff = abs(subtype - target_size)
                if diff < best_diff:
                    best_diff = diff
                    best_pos = pos
        if best_pos is None or best_pos + 36 > len(data):
            return None
        _chdr, _ct, _cs, _cv, w, h, _xh, _yh, _delay = struct.unpack_from("<9I", data, best_pos)
        pixel_start = best_pos + 36
        nbytes = w * h * 4
        if w <= 0 or h <= 0 or w > 512 or h > 512 or pixel_start + nbytes > len(data):
            return None
        raw = data[pixel_start : pixel_start + nbytes]
        rgba = bytearray(nbytes)
        for i in range(0, nbytes, 4):
            b, g, r, a = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
            if a and a < 255:
                r = min(255, (r * 255) // a)
                g = min(255, (g * 255) // a)
                b = min(255, (b * 255) // a)
            rgba[i] = r
            rgba[i + 1] = g
            rgba[i + 2] = b
            rgba[i + 3] = a
        pb = GdkPixbuf.Pixbuf.new_from_bytes(
            GLib.Bytes.new(bytes(rgba)),
            GdkPixbuf.Colorspace.RGB,
            True,
            8,
            w,
            h,
            w * 4,
        )
        if w != target_size or h != target_size:
            scale = min(target_size / w, target_size / h)
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            pb = pb.scale_simple(nw, nh, GdkPixbuf.InterpType.BILINEAR)
        return pb
    except Exception:
        return None


def _load_cursor_theme_thumb(name: str, size: int = 28) -> GdkPixbuf.Pixbuf | None:
    icon_dirs = [
        Path.home() / ".icons",
        Path.home() / ".local/share/icons",
        Path("/usr/share/icons"),
    ]
    for base in icon_dirs:
        cdir = base / name / "cursors"
        if not cdir.is_dir():
            continue
        for cname in ("left_ptr", "default", "arrow", "top_left_arrow"):
            cfile = cdir / cname
            if cfile.is_file():
                pb = _load_xcursor_pixbuf(cfile, size)
                if pb is not None:
                    return pb
    return None


def _group_theme_options(options: list[tuple[str, str]]) -> list[tuple[str, list[tuple[str, str]]]]:
    """Group themes by family prefix (e.g., Mint-Y, Mint-L, Mint-X) like Cinnamon."""
    by_prefix: dict[str, list[tuple[str, str]]] = {}
    for val, label in options:
        if val.startswith("Mint-Y"):
            prefix = "Mint-Y"
        elif val.startswith("Mint-L"):
            prefix = "Mint-L"
        elif val.startswith("Mint-X"):
            prefix = "Mint-X"
        elif "-" in val:
            prefix = val.split("-", 1)[0]
        else:
            prefix = ""
        by_prefix.setdefault(prefix, []).append((val, label))

    grouped: list[tuple[str, list[tuple[str, str]]]] = []
    singles: list[tuple[str, str]] = []
    for prefix in sorted(by_prefix.keys(), key=lambda s: (s == "", s.lower())):
        items = by_prefix[prefix]
        if prefix and len(items) >= 2:
            grouped.append((prefix, items))
        else:
            singles.extend(items)
    if singles:
        singles.sort(key=lambda pair: pair[1].lower())
        grouped.insert(0, ("General" if grouped else "Installed", singles))
    return grouped


class ThemeChooserCard(Gtk.Button):
    """Grid card with a large preview thumbnail that opens a theme picker sub-page."""

    def __init__(
        self,
        title: str,
        thumb_loader,
        card_thumb_size: tuple[int, int],
        settings,
        key: str,
        on_open,
        fallback_icon: str = "preferences-desktop-theme-symbolic",
    ) -> None:
        super().__init__()
        self._thumb_loader = thumb_loader
        self._card_thumb_size = card_thumb_size
        self._settings = settings
        self._key = key
        self._fallback_icon = fallback_icon

        self.set_hexpand(True)
        self.get_style_context().add_class("theme-grid-card")

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        vbox.set_halign(Gtk.Align.CENTER)
        vbox.set_valign(Gtk.Align.CENTER)

        title_lbl = Gtk.Label(label=title)
        title_lbl.get_style_context().add_class("theme-card-category")
        vbox.pack_start(title_lbl, False, False, 0)

        self._btn_img = Gtk.Image()
        self._btn_img.set_size_request(140, 84)
        vbox.pack_start(self._btn_img, False, False, 0)

        name_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        name_box.set_halign(Gtk.Align.CENTER)
        self._btn_lbl = Gtk.Label(label="")
        self._btn_lbl.set_ellipsize(3)
        self._btn_lbl.set_max_width_chars(24)
        self._btn_lbl.get_style_context().add_class("theme-card-active")
        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.MENU)
        name_box.pack_start(self._btn_lbl, False, False, 0)
        name_box.pack_start(arrow, False, False, 0)
        vbox.pack_start(name_box, False, False, 0)

        self.add(vbox)
        self.connect("clicked", lambda _b: on_open())

        if self._settings is not None:
            self._settings.connect(f"changed::{self._key}", lambda *_a: self.sync_button())
        self.sync_button()

    def sync_button(self) -> None:
        cur = self._settings.get_string(self._key) if self._settings is not None else ""
        self._btn_lbl.set_text(cur or "None")
        bw, bh = self._card_thumb_size
        pb = self._thumb_loader(cur, bw, bh) if cur else None
        if pb is not None:
            self._btn_img.set_from_pixbuf(pb)
        else:
            self._btn_img.set_from_icon_name(self._fallback_icon, Gtk.IconSize.DIALOG)


class ThemePickerSubPage(SettingsPage):
    """Full sub-page with grouped 4-column thumbnail grids and live search."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        options: list[tuple[str, str]],
        thumb_loader,
        grid_thumb_size: tuple[int, int],
        settings,
        key: str,
        on_back,
        fallback_icon: str = "preferences-desktop-theme-symbolic",
    ) -> None:
        super().__init__(
            title,
            subtitle,
            back_label="Advanced Theme Settings",
            on_back=on_back,
        )
        self._options = list(options)
        self._thumb_loader = thumb_loader
        self._grid_thumb_size = grid_thumb_size
        self._settings = settings
        self._key = key
        self._fallback_icon = fallback_icon
        self._built = False
        self._sections: list[tuple[Gtk.Box, Gtk.FlowBox, list[tuple[str, Gtk.RadioButton]]]] = []
        self._all_buttons: list[tuple[str, Gtk.RadioButton]] = []

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text(f"Search {title.lower()}…")
        self._search.connect("search-changed", self._on_filter_changed)
        self.add_group(self._search)

        self._sections_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.add_group(self._sections_box)

        if self._settings is not None:
            self._settings.connect(f"changed::{self._key}", lambda *_a: self._sync_active())

    def _current_value(self) -> str:
        return self._settings.get_string(self._key) if self._settings is not None else ""

    def _sync_active(self) -> None:
        cur = self._current_value()
        for val, btn in self._all_buttons:
            if val == cur and not btn.get_active():
                btn.set_active(True)

    def ensure_built(self) -> None:
        if not self._built:
            self._rebuild_grid()
        else:
            self._sync_active()

    def set_options(self, options: list[tuple[str, str]]) -> None:
        self._options = list(options)
        self._built = False

    def _rebuild_grid(self) -> None:
        for child in self._sections_box.get_children():
            self._sections_box.remove(child)
        self._sections.clear()
        self._all_buttons.clear()

        cur = self._current_value()
        gw, gh = self._grid_thumb_size
        first_rb: Gtk.RadioButton | None = None

        for group_name, items in _group_theme_options(self._options):
            sec_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            sec_lbl = Gtk.Label(label=group_name)
            sec_lbl.set_xalign(0)
            sec_lbl.get_style_context().add_class("group-title")
            sec_box.pack_start(sec_lbl, False, False, 0)

            flow = Gtk.FlowBox()
            flow.set_valign(Gtk.Align.START)
            flow.set_max_children_per_line(4)
            flow.set_min_children_per_line(2)
            flow.set_homogeneous(True)
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_row_spacing(8)
            flow.set_column_spacing(8)

            sec_buttons: list[tuple[str, Gtk.RadioButton]] = []
            for val, label in items:
                rb = Gtk.RadioButton.new_from_widget(first_rb)
                rb.set_mode(False)
                rb.get_style_context().add_class("theme-popover-tile")
                if first_rb is None:
                    first_rb = rb

                vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                vbox.set_halign(Gtk.Align.CENTER)

                pb = self._thumb_loader(val, gw, gh)
                if pb is not None:
                    img = Gtk.Image.new_from_pixbuf(pb)
                else:
                    img = Gtk.Image.new_from_icon_name(self._fallback_icon, Gtk.IconSize.DIALOG)
                    img.set_pixel_size(min(gw, gh))
                img.set_size_request(gw, gh)
                vbox.pack_start(img, False, False, 0)

                lbl = Gtk.Label(label=label)
                lbl.set_ellipsize(3)
                lbl.set_max_width_chars(18)
                lbl.get_style_context().add_class("theme-tile-label")
                vbox.pack_start(lbl, False, False, 0)

                rb.add(vbox)
                if val == cur:
                    rb.set_active(True)

                def _on_toggled(b: Gtk.RadioButton, v: str = val) -> None:
                    if b.get_active() and self._settings is not None:
                        if self._settings.get_string(self._key) != v:
                            self._settings.set_string(self._key, v)

                rb.connect("toggled", _on_toggled)
                sec_buttons.append((val, rb))
                self._all_buttons.append((val, rb))
                flow.add(rb)

            sec_box.pack_start(flow, False, False, 0)
            self._sections_box.pack_start(sec_box, False, False, 0)
            self._sections.append((sec_box, flow, sec_buttons))

        self._sections_box.show_all()
        self._built = True

    def _on_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        q = entry.get_text().strip().lower()
        for sec_box, flow, sec_buttons in self._sections:
            any_visible = False
            for child in flow.get_children():
                btn = child.get_child()
                matched = True
                for val, rb in sec_buttons:
                    if rb is btn:
                        matched = not q or q in val.lower()
                        break
                child.set_visible(matched)
                if matched:
                    any_visible = True
            sec_box.set_visible(any_visible)


def _discover_themes(subdir: str, search_dirs: list[Path]) -> list[tuple[str, str]]:
    found: set[str] = set()
    for base in search_dirs:
        if not base.is_dir():
            continue
        try:
            for entry in base.iterdir():
                if entry.is_dir() and (entry / subdir).is_dir():
                    found.add(entry.name)
        except OSError:
            continue
    return [(name, name) for name in sorted(found, key=str.lower)]


def _discover_icon_themes() -> list[tuple[str, str]]:
    search_dirs = [
        Path("/usr/share/icons"),
        Path.home() / ".icons",
        Path.home() / ".local/share/icons",
    ]
    found: set[str] = set()
    for base in search_dirs:
        if not base.is_dir():
            continue
        try:
            for entry in base.iterdir():
                if entry.is_dir() and (entry / "index.theme").is_file():
                    if not (entry / "cursors").is_dir() or (entry / "scalable").is_dir() or (entry / "48x48").is_dir():
                        found.add(entry.name)
        except OSError:
            continue
    return [(name, name) for name in sorted(found, key=str.lower)]


def _discover_cursor_themes() -> list[tuple[str, str]]:
    search_dirs = [
        Path("/usr/share/icons"),
        Path.home() / ".icons",
        Path.home() / ".local/share/icons",
    ]
    found: set[str] = set()
    for base in search_dirs:
        if not base.is_dir():
            continue
        try:
            for entry in base.iterdir():
                if entry.is_dir() and (entry / "cursors").is_dir():
                    found.add(entry.name)
        except OSError:
            continue
    return [(name, name) for name in sorted(found, key=str.lower)]


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
CUSTOM_BG_DIR = Path.home() / ".local/share/backgrounds"
PREFS_FILE = Path.home() / ".config/cinnamon-settings-gtk3/prefs.json"
CUSTOM_STYLES_FILE = Path.home() / ".config/cinnamon-settings-gtk3/custom-styles.json"
PREFERRED_ACCENT_NAMES = {
    "blue", "navy", "aqua", "teal", "green", "sand",
    "brown", "grey", "orange", "red", "pink", "purple",
}


GTK3_SETTINGS_INI = Path(GLib.get_user_config_dir()) / "gtk-3.0/settings.ini"
GTK3_USER_CSS = Path(GLib.get_user_config_dir()) / "gtk-3.0/gtk.css"
SCROLLBAR_CSS_MARKER = "/***** scrollbar slider - cinnamon-settings-generated - do not edit *****/"


def _get_gtk_ini_bool(key: str, default: bool = True) -> bool:
    if GTK3_SETTINGS_INI.is_file():
        kf = GLib.KeyFile()
        try:
            kf.load_from_file(str(GTK3_SETTINGS_INI), GLib.KeyFileFlags.NONE)
            return kf.get_boolean("Settings", key)
        except GLib.Error:
            pass
    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is not None:
        try:
            return bool(gtk_settings.get_property(key))
        except Exception:
            pass
    return default


def _set_gtk_ini_bool(key: str, value: bool) -> None:
    GTK3_SETTINGS_INI.parent.mkdir(parents=True, exist_ok=True)
    kf = GLib.KeyFile()
    if GTK3_SETTINGS_INI.is_file():
        try:
            kf.load_from_file(str(GTK3_SETTINGS_INI), GLib.KeyFileFlags.KEEP_COMMENTS)
        except GLib.Error:
            pass
    kf.set_boolean("Settings", key, value)
    try:
        kf.save_to_file(str(GTK3_SETTINGS_INI))
    except GLib.Error:
        pass
    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is not None:
        try:
            gtk_settings.set_property(key, value)
        except Exception:
            pass


def _read_scrollbar_width_override() -> tuple[bool, int]:
    """Return (is_overridden, width_px) from ~/.config/gtk-3.0/gtk.css."""
    if not GTK3_USER_CSS.is_file():
        return False, 10
    try:
        text = GTK3_USER_CSS.read_text(encoding="utf-8")
    except OSError:
        return False, 10
    pattern = re.escape(SCROLLBAR_CSS_MARKER) + r"(.*?)" + re.escape(SCROLLBAR_CSS_MARKER)
    m = re.search(pattern, text, flags=re.DOTALL)
    if not m:
        return False, 10
    block = m.group(1)
    wm = re.search(r"min-width\s*:\s*(\d+)px", block)
    width = int(wm.group(1)) if wm else 10
    return True, max(2, min(40, width))


def _write_scrollbar_width_override(enabled: bool, width_px: int = 10) -> None:
    """Write or remove Cinnamon's scrollbar slider width block in ~/.config/gtk-3.0/gtk.css."""
    GTK3_USER_CSS.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    if GTK3_USER_CSS.is_file():
        try:
            existing = GTK3_USER_CSS.read_text(encoding="utf-8")
        except OSError:
            existing = ""

    pattern = r"\n?" + re.escape(SCROLLBAR_CSS_MARKER) + r".*?" + re.escape(SCROLLBAR_CSS_MARKER) + r"\n?"
    cleaned = re.sub(pattern, "\n", existing, flags=re.DOTALL).strip()

    if enabled:
        w = max(2, min(40, int(width_px)))
        block = (
            f"{SCROLLBAR_CSS_MARKER}\n"
            f"scrollbar slider {{\n"
            f"    min-width: {w}px;\n"
            f"    min-height: {w}px;\n"
            f"}}\n"
            f"{SCROLLBAR_CSS_MARKER}"
        )
        new_text = f"{cleaned}\n\n{block}\n" if cleaned else f"{block}\n"
    else:
        new_text = f"{cleaned}\n" if cleaned else ""

    try:
        GTK3_USER_CSS.write_text(new_text, encoding="utf-8")
    except OSError:
        pass


def _load_prefs() -> dict:
    try:
        if PREFS_FILE.is_file():
            return json.loads(PREFS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_prefs(prefs: dict) -> None:
    try:
        PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        PREFS_FILE.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
    except OSError:
        pass


def _hex_to_rgb01(hex_str: str) -> tuple[float, float, float]:
    h = hex_str.lstrip("#")
    if len(h) != 6:
        return (0.2, 0.66, 0.33)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rgb_to_oklab(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert sRGB (0..1) to perceptual OKLab (L, a, b)."""
    rl = _srgb_to_linear(r)
    gl = _srgb_to_linear(g)
    bl = _srgb_to_linear(b)
    l_ = math.cbrt(max(0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl, 0.0))
    m_ = math.cbrt(max(0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl, 0.0))
    s_ = math.cbrt(max(0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl, 0.0))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    b_ = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return (L, a, b_)


def _pick_accent_from_wallpaper(
    wp_path: Path | None, variants: list[dict[str, str]]
) -> str | None:
    """Extract the dominant vibrant color from wp_path and match via perceptual OKLab."""
    if not wp_path or not wp_path.is_file() or not variants:
        return None
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(wp_path), 64, 36, False)
    except Exception:
        return None
    if pb is None:
        return None

    w = pb.get_width()
    h = pb.get_height()
    n_ch = pb.get_n_channels()
    rowstride = pb.get_rowstride()
    pixels = pb.get_pixels()
    if n_ch < 3 or w <= 0 or h <= 0:
        return None

    num_bins = 36
    bin_L = [0.0] * num_bins
    bin_a = [0.0] * num_bins
    bin_b = [0.0] * num_bins
    bin_w = [0.0] * num_bins
    total_px = w * h
    chroma_px = 0

    for y in range(h):
        row_start = y * rowstride
        for x in range(w):
            idx = row_start + x * n_ch
            r = pixels[idx] / 255.0
            g = pixels[idx + 1] / 255.0
            b = pixels[idx + 2] / 255.0
            hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
            if sat >= 0.20 and 0.14 <= val <= 0.96:
                chroma_px += 1
                # Strong saturation weighting prevents muted shadows from washing out vivid hues
                weight = (sat ** 2.2) * (0.25 + 0.75 * val)
                L, a, b_ = _rgb_to_oklab(r, g, b)
                b_idx = int(hue * num_bins) % num_bins
                bin_L[b_idx] += L * weight
                bin_a[b_idx] += a * weight
                bin_b[b_idx] += b_ * weight
                bin_w[b_idx] += weight

    # Mostly monochrome / grayscale wallpaper -> pick grey (or lowest-chroma variant)
    if chroma_px < total_px * 0.05 or max(bin_w) <= 0.0:
        for entry in variants:
            if entry.get("name", "").lower() == "grey":
                return entry.get("name")
        best_var = min(
            variants,
            key=lambda e: math.hypot(*_rgb_to_oklab(*_hex_to_rgb01(e.get("color", "#70737a")))[1:]),
        )
        return best_var.get("name")

    # Smooth bin weights slightly with adjacent hue bins to avoid boundary splits
    best_bin = max(
        range(num_bins),
        key=lambda i: bin_w[i] + 0.4 * (bin_w[(i - 1) % num_bins] + bin_w[(i + 1) % num_bins]),
    )
    dom_L = bin_L[best_bin] / bin_w[best_bin]
    dom_a = bin_a[best_bin] / bin_w[best_bin]
    dom_b = bin_b[best_bin] / bin_w[best_bin]
    dom_c = math.hypot(dom_a, dom_b)

    # Match against chromatic variants in OKLab perceptual space
    chromatic_variants = [
        e for e in variants
        if math.hypot(*_rgb_to_oklab(*_hex_to_rgb01(e.get("color", "#35a854")))[1:]) >= 0.04
    ]
    candidates = chromatic_variants or variants

    def _score(entry: dict[str, str]) -> float:
        vL, va, vb = _rgb_to_oklab(*_hex_to_rgb01(entry.get("color", "#35a854")))
        vc = math.hypot(va, vb)
        dL = (dom_L - vL) * 0.40
        da = (dom_a - va) * 1.15
        db = (dom_b - vb) * 1.15
        # Penalize muted swatches (like sand/brown) when the wallpaper's dominant tone is vivid
        chroma_pen = max(0.0, (dom_c - vc) * 1.15) if dom_c > 0.09 else 0.0
        tie_break = 0.0 if entry.get("name", "").lower() in PREFERRED_ACCENT_NAMES else 0.005
        return math.sqrt(dL * dL + da * da + db * db) + chroma_pen + tie_break

    best_entry = min(candidates, key=_score)
    return best_entry.get("name")


def _discover_custom_wallpapers() -> list[Path]:
    """Find user-added wallpapers in ~/.local/share/backgrounds, newest first."""
    if not CUSTOM_BG_DIR.is_dir():
        return []
    found: list[Path] = []
    try:
        for path in CUSTOM_BG_DIR.iterdir():
            if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                found.append(path)
    except OSError:
        return []
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found


def _discover_system_wallpapers(limit: int = 60) -> list[Path]:
    """Find system wallpapers from /usr/share/backgrounds."""
    found: list[Path] = []
    seen: set[Path] = set()
    search_dirs = [
        Path("/usr/share/backgrounds/linuxmint"),
        Path("/usr/share/backgrounds"),
    ]
    for base in search_dirs:
        if not base.is_dir():
            continue
        try:
            for path in sorted(base.rglob("*")):
                if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                    resolved = path.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append(path)
                        if len(found) >= limit:
                            return found
        except OSError:
            continue
    return found


def _copy_custom_wallpaper(src: Path) -> Path:
    """Copy an image into ~/.local/share/backgrounds, avoiding duplicates."""
    CUSTOM_BG_DIR.mkdir(parents=True, exist_ok=True)
    src_resolved = src.resolve()
    custom_resolved = CUSTOM_BG_DIR.resolve()
    if src_resolved.parent == custom_resolved:
        return src_resolved

    dest = CUSTOM_BG_DIR / src.name
    if dest.exists():
        try:
            if dest.stat().st_size == src.stat().st_size and dest.read_bytes() == src.read_bytes():
                return dest
        except OSError:
            pass
        stem, suffix = src.stem, src.suffix
        counter = 1
        while True:
            candidate = CUSTOM_BG_DIR / f"{stem}-{counter}{suffix}"
            if not candidate.exists():
                dest = candidate
                break
            counter += 1

    shutil.copy2(src, dest)
    return dest


def _get_active_wallpaper_uri(bg_settings) -> str:
    """Read active wallpaper URI from picture-uri or Cinnamon 6.6's picture-uri-list (aa{sv})."""
    if bg_settings is None:
        return ""
    uri = bg_settings.get_string("picture-uri") if has_key(bg_settings, "picture-uri") else ""
    if uri:
        return uri
    if has_key(bg_settings, "picture-uri-list"):
        try:
            entries = bg_settings.get_value("picture-uri-list").unpack()
            if isinstance(entries, list) and entries:
                first = entries[0]
                if isinstance(first, dict) and first.get("picture-uri"):
                    return str(first["picture-uri"])
        except Exception:
            pass
    return ""


def _set_active_wallpaper_uri(bg_settings, wp_uri: str, picture_options: str | None = None) -> None:
    """Write active wallpaper URI to both picture-uri and Cinnamon 6.6's picture-uri-list (aa{sv})."""
    if bg_settings is None or not wp_uri:
        return
    if not wp_uri.startswith("file://"):
        wp_uri = Path(wp_uri).as_uri()
    if has_key(bg_settings, "picture-uri"):
        bg_settings.set_string("picture-uri", wp_uri)
    if picture_options and has_key(bg_settings, "picture-options"):
        bg_settings.set_string("picture-options", picture_options)
    if has_key(bg_settings, "picture-uri-list"):
        try:
            raw_val = bg_settings.get_value("picture-uri-list")
            if raw_val.get_type_string() == "aa{sv}":
                entries = raw_val.unpack()
                if not entries:
                    entries = [
                        {
                            "picture-uri": wp_uri,
                            "picture-options": picture_options or bg_settings.get_string("picture-options") or "zoom",
                            "color-shading-type": "solid",
                            "primary-color": "#000000",
                            "secondary-color": "#000000",
                        }
                    ]
                else:
                    for entry in entries:
                        if isinstance(entry, dict):
                            entry["picture-uri"] = wp_uri
                            if picture_options:
                                entry["picture-options"] = picture_options
                packed = [
                    {k: GLib.Variant("s", str(v)) for k, v in entry.items()}
                    for entry in entries
                    if isinstance(entry, dict)
                ]
                bg_settings.set_value("picture-uri-list", GLib.Variant("aa{sv}", packed))
        except Exception:
            pass


def _uri_to_path(uri: str) -> Path | None:
    if not uri:
        return None
    if uri.startswith("file://"):
        return Path(urllib.parse.unquote(urllib.parse.urlparse(uri).path))
    return Path(uri)


def _norm_path(path: Path | None) -> Path | None:
    if path is None:
        return None
    try:
        return path.resolve()
    except OSError:
        return path


def _load_rounded_cover_pixbuf(
    path: Path, width: int, height: int, radius: float = 8.0
) -> GdkPixbuf.Pixbuf | None:
    """Load an image center-cropped to (width, height) with rounded corners."""
    try:
        fmt, orig_w, orig_h = GdkPixbuf.Pixbuf.get_file_info(str(path))
        if fmt is None or orig_w <= 0 or orig_h <= 0:
            return None
        scale = max(width / orig_w, height / orig_h)
        scaled_w = max(width, int(math.ceil(orig_w * scale)))
        scaled_h = max(height, int(math.ceil(orig_h * scale)))
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), scaled_w, scaled_h, False)
        if pb is None:
            return None

        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        ctx = cairo.Context(surface)

        # Rounded rectangle clip path
        r = min(radius, width / 2, height / 2)
        ctx.new_sub_path()
        ctx.arc(width - r, r, r, -math.pi / 2, 0)
        ctx.arc(width - r, height - r, r, 0, math.pi / 2)
        ctx.arc(r, height - r, r, math.pi / 2, math.pi)
        ctx.arc(r, r, r, math.pi, 3 * math.pi / 2)
        ctx.close_path()
        ctx.clip()

        offset_x = (width - pb.get_width()) / 2.0
        offset_y = (height - pb.get_height()) / 2.0
        Gdk.cairo_set_source_pixbuf(ctx, pb, offset_x, offset_y)
        ctx.paint()

        return Gdk.pixbuf_get_from_surface(surface, 0, 0, width, height)
    except Exception:
        return None


def _launch_cinnamon_module(module: str) -> None:
    binary = "/usr/bin/cinnamon-settings.orig" if Path("/usr/bin/cinnamon-settings.orig").is_file() else "cinnamon-settings"
    try:
        subprocess.Popen(
            [binary, module],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileNotFoundError:
        pass


_WP_THUMB_CACHE = Path(GLib.get_user_cache_dir()) / "cinnamon-settings-gtk3" / "wp-thumbs"
_WP_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=8)
try:
    from PIL import Image as _PILImage, ImageDraw as _PILImageDraw, ImageOps as _PILImageOps  # type: ignore[import-untyped]
    _HAS_PIL = True
except Exception:
    _PILImage = _PILImageDraw = _PILImageOps = None
    _HAS_PIL = False


def _pil_to_pixbuf(im) -> GdkPixbuf.Pixbuf:
    rgba = im.convert("RGBA")
    w, h = rgba.size
    return GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(rgba.tobytes()),
        GdkPixbuf.Colorspace.RGB,
        True,
        8,
        w,
        h,
        w * 4,
    )


def _load_cached_wallpaper_pixbuf(wp_path: Path, width: int = 168, height: int = 104, radius: float = 8.0) -> GdkPixbuf.Pixbuf | None:
    """Load rounded wallpaper thumbnail from disk cache or generate + cache it (bypassing Glycin via Pillow)."""
    try:
        st = wp_path.stat()
        key = hashlib.md5(f"{wp_path}:{st.st_mtime_ns}:{width}x{height}".encode()).hexdigest()
        cache_file = _WP_THUMB_CACHE / f"{key}.png"

        if _HAS_PIL:
            try:
                if cache_file.is_file():
                    with _PILImage.open(cache_file) as cim:
                        return _pil_to_pixbuf(cim)

                with _PILImage.open(wp_path) as im:
                    try:
                        im.draft("RGB", (width * 2, height * 2))
                    except Exception:
                        pass
                    im = im.convert("RGBA")
                    im = _PILImageOps.fit(im, (width, height), method=_PILImage.Resampling.BILINEAR)
                    mask = _PILImage.new("L", (width, height), 0)
                    draw = _PILImageDraw.Draw(mask)
                    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=int(radius), fill=255)
                    im.putalpha(mask)
                    _WP_THUMB_CACHE.mkdir(parents=True, exist_ok=True)
                    im.save(cache_file, "PNG", compress_level=1)
                    return _pil_to_pixbuf(im)
            except Exception:
                pass

        if cache_file.is_file():
            return GdkPixbuf.Pixbuf.new_from_file(str(cache_file))
        pb = _load_rounded_cover_pixbuf(wp_path, width, height, radius=radius)
        if pb is not None:
            _WP_THUMB_CACHE.mkdir(parents=True, exist_ok=True)
            pb.savev(str(cache_file), "png", [], [])
        return pb
    except Exception:
        return _load_rounded_cover_pixbuf(wp_path, width, height, radius=radius)


def _make_wallpaper_tile_image(wp_path: Path) -> Gtk.Image:
    """Return a Gtk.Image immediately and populate its thumbnail asynchronously."""
    img = Gtk.Image()
    img.set_size_request(168, 104)

    def _worker() -> None:
        pb = _load_cached_wallpaper_pixbuf(wp_path, 168, 104, radius=8.0)
        if pb is not None:
            GLib.idle_add(lambda p=pb: (img.set_from_pixbuf(p), False)[1])

    _WP_EXECUTOR.submit(_worker)
    return img


def _load_cinnamon_styles() -> dict[str, dict[str, list[dict[str, str]]]]:
    """Load official Cinnamon style definitions from /usr/share/cinnamon/styles.d/."""
    styles: dict[str, dict[str, list[dict[str, str]]]] = {}
    styles_dir = Path("/usr/share/cinnamon/styles.d")
    if not styles_dir.is_dir():
        return styles

    for path in sorted(styles_dir.glob("*.styles")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for style_obj in data.get("styles", []):
            name = style_obj.get("name")
            if not name:
                continue
            modes: dict[str, list[dict[str, str]]] = {}
            for mode_name in ("light", "mixed", "dark"):
                if mode_name in style_obj:
                    modes[mode_name] = style_obj[mode_name]
            if modes:
                styles[name] = modes
    return styles


def _resolve_variant(entry: dict[str, str]) -> dict[str, str]:
    """Resolve gtk, cinnamon, icons, and cursor theme names from a style variant."""
    base = entry.get("themes", "")
    return {
        "name": entry.get("name", ""),
        "color": entry.get("color", "#35a854"),
        "gtk": entry.get("gtk", base),
        "cinnamon": entry.get("cinnamon", base),
        "icons": entry.get("icons", base),
        "cursor": entry.get("cursor", ""),
    }


def _find_current_style(
    styles: dict[str, dict[str, list[dict[str, str]]]],
    cur_gtk: str,
    cur_cinn: str,
) -> tuple[str, str, str]:
    """Match current gtk/cinnamon themes to (family, mode, variant_name)."""
    for fam, modes in styles.items():
        for mode_name, variants in modes.items():
            for entry in variants:
                res = _resolve_variant(entry)
                if res["gtk"] == cur_gtk and res["cinnamon"] == cur_cinn:
                    return fam, mode_name, res["name"]

    # Fallback: match by family prefix
    for fam in ("Mint-Y", "Mint-L", "Mint-X"):
        if fam in styles and cur_gtk.startswith(fam):
            default_mode = "mixed" if "mixed" in styles[fam] else next(iter(styles[fam]))
            first_var = styles[fam][default_mode][0].get("name", "green")
            return fam, default_mode, first_var

    first_fam = next(iter(styles), "Mint-Y")
    first_mode = next(iter(styles.get(first_fam, {})), "mixed")
    first_var = styles.get(first_fam, {}).get(first_mode, [{}])[0].get("name", "green")
    return first_fam, first_mode, first_var


def build_appearance_page() -> Gtk.Widget:
    appearance_stack = Gtk.Stack()
    appearance_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
    appearance_stack.set_transition_duration(180)

    page = SettingsPage(
        "Appearance",
        "Choose a theme family, light/mixed/dark style, and accent color, or fine-tune individual themes.",
    )
    iface = safe_settings("org.cinnamon.desktop.interface")
    cinn_core = safe_settings("org.cinnamon")
    cinn_theme = safe_settings("org.cinnamon.theme")
    wm_prefs = safe_settings("org.cinnamon.desktop.wm.preferences")
    xapp_portal = safe_settings("org.x.apps.portal")
    xsettings = safe_settings("org.cinnamon.settings-daemon.plugins.xsettings")
    bg_settings = safe_settings("org.cinnamon.desktop.background")
    slideshow_settings = safe_settings("org.cinnamon.desktop.background.slideshow")

    theme_dirs = [
        Path("/usr/share/themes"),
        Path.home() / ".themes",
        Path.home() / ".local/share/themes",
    ]
    gtk_themes = _discover_themes("gtk-3.0", theme_dirs)
    cinn_themes = _discover_themes("cinnamon", theme_dirs)
    icon_themes = _discover_icon_themes()
    cursor_themes = _discover_cursor_themes()

    styles = _load_cinnamon_styles()

    # --- Simplified Theme Picker (backed by official Cinnamon styles.d JSON) ---
    if styles:
        cur_gtk = iface.get_string("gtk-theme") if iface else ""
        cur_cinn = cinn_theme.get_string("name") if cinn_theme else ""
        init_fam, init_mode, init_var = _find_current_style(styles, cur_gtk, cur_cinn)
        state = {"family": init_fam, "mode": init_mode, "variant": init_var}

        def apply_current_selection() -> None:
            fam_modes = styles.get(state["family"], {})
            if state["mode"] not in fam_modes:
                state["mode"] = next(iter(fam_modes), "light")
            variants = fam_modes.get(state["mode"], [])
            if not variants:
                return

            chosen = None
            for entry in variants:
                if entry.get("name") == state["variant"]:
                    chosen = _resolve_variant(entry)
                    break
            if chosen is None:
                chosen = _resolve_variant(variants[0])
                state["variant"] = chosen["name"]

            if iface and chosen["gtk"]:
                iface.set_string("gtk-theme", chosen["gtk"])
            if wm_prefs and chosen["gtk"]:
                wm_prefs.set_string("theme", chosen["gtk"])
            if cinn_theme and chosen["cinnamon"]:
                cinn_theme.set_string("name", chosen["cinnamon"])
            if iface and chosen["icons"]:
                iface.set_string("icon-theme", chosen["icons"])
            if iface and chosen["cursor"]:
                iface.set_string("cursor-theme", chosen["cursor"])
            if xapp_portal:
                portal_map = {"mixed": "prefer-dark", "dark": "prefer-dark", "light": "prefer-light"}
                xapp_portal.set_string("color-scheme", portal_map.get(state["mode"], "default"))

        simple_group = SettingsGroup("Style & Accent")
        card_row = Gtk.ListBoxRow()
        card_row.set_activatable(False)

        card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        card_box.get_style_context().add_class("theme-card-box")

        # Containers we'll dynamically refresh when family/mode changes
        style_buttons: dict[str, Gtk.RadioButton] = {}
        swatch_buttons: dict[str, Gtk.RadioButton] = {}
        swatch_flow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        swatch_flow.set_halign(Gtk.Align.CENTER)
        updating_ui = {"flag": False}

        prefs = _load_prefs()
        auto_accent_row = SwitchRow(
            "Auto Accent from Wallpaper",
            subtitle="Automatically match the accent color to your current background",
        )
        auto_accent_row.switch.set_active(bool(prefs.get("auto_accent", False)))

        def _apply_auto_accent_from_bg(always_apply: bool = False) -> None:
            if not auto_accent_row.switch.get_active() or not bg_settings:
                if always_apply:
                    apply_current_selection()
                return
            wp_path = _uri_to_path(bg_settings.get_string("picture-uri"))
            variants = styles.get(state["family"], {}).get(state["mode"], [])
            matched = _pick_accent_from_wallpaper(wp_path, variants)
            if matched:
                state["variant"] = matched
                updating_ui["flag"] = True
                btn = swatch_buttons.get(matched)
                if btn is not None:
                    btn.set_active(True)
                updating_ui["flag"] = False
                apply_current_selection()
            elif always_apply:
                apply_current_selection()

        def rebuild_swatches() -> None:
            updating_ui["flag"] = True
            swatch_buttons.clear()
            for child in swatch_flow.get_children():
                swatch_flow.remove(child)

            fam_modes = styles.get(state["family"], {})
            for mode_key, btn in style_buttons.items():
                supported = mode_key in fam_modes
                btn.set_sensitive(supported)
                if mode_key == state["mode"] and supported:
                    btn.set_active(True)

            variants = fam_modes.get(state["mode"], [])
            first_sw: Gtk.RadioButton | None = None
            for entry in variants:
                vname = entry.get("name", "")
                hex_color = entry.get("color", "#35a854")
                sw = Gtk.RadioButton.new_from_widget(first_sw)
                sw.set_mode(False)
                sw.set_tooltip_text(vname.capitalize())
                sw.get_style_context().add_class("swatch-btn")

                # Apply exact hex color from the official .styles file
                css = f"button.swatch-btn {{ background-color: {hex_color}; }}".encode()
                prov = Gtk.CssProvider()
                prov.load_from_data(css)
                sw.get_style_context().add_provider(prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

                if first_sw is None:
                    first_sw = sw
                if vname == state["variant"]:
                    sw.set_active(True)

                def on_sw_toggled(b: Gtk.RadioButton, vn: str = vname) -> None:
                    if updating_ui["flag"] or not b.get_active():
                        return
                    # Manual swatch pick turns off auto-accent so the user's choice sticks
                    if auto_accent_row.switch.get_active():
                        updating_ui["flag"] = True
                        auto_accent_row.switch.set_active(False)
                        updating_ui["flag"] = False
                        prefs["auto_accent"] = False
                        _save_prefs(prefs)
                    state["variant"] = vn
                    apply_current_selection()

                sw.connect("toggled", on_sw_toggled)
                swatch_buttons[vname] = sw
                swatch_flow.pack_start(sw, False, False, 0)

            swatch_flow.show_all()
            updating_ui["flag"] = False

        # Theme family selector (Mint-Y / Mint-L / Mint-X / etc.)
        family_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        family_box.set_halign(Gtk.Align.CENTER)

        ordered_families = [f for f in ("Mint-Y", "Mint-L", "Mint-X") if f in styles]
        for f in styles:
            if f not in ordered_families:
                ordered_families.append(f)

        first_family_btn: Gtk.RadioButton | None = None
        for fam_name in ordered_families:
            btn = Gtk.RadioButton.new_with_label_from_widget(first_family_btn, fam_name)
            btn.set_mode(False)
            btn.get_style_context().add_class("family-pill-btn")
            if first_family_btn is None:
                first_family_btn = btn
            if state["family"] == fam_name:
                btn.set_active(True)

            def on_family_toggled(b: Gtk.RadioButton, f: str = fam_name) -> None:
                if updating_ui["flag"] or not b.get_active():
                    return
                state["family"] = f
                if state["mode"] not in styles[f]:
                    state["mode"] = next(iter(styles[f]))
                rebuild_swatches()
                if auto_accent_row.switch.get_active():
                    _apply_auto_accent_from_bg(always_apply=True)
                else:
                    apply_current_selection()

            btn.connect("toggled", on_family_toggled)
            family_box.pack_start(btn, False, False, 0)

        card_box.pack_start(family_box, False, False, 0)

        # Style selector (Light / Mixed / Dark)
        style_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        style_box.set_halign(Gtk.Align.CENTER)

        first_style_btn: Gtk.RadioButton | None = None
        for key, label, preview_css in [
            ("light", "Light", "style-preview-light"),
            ("mixed", "Mixed", "style-preview-mixed"),
            ("dark", "Dark", "style-preview-dark"),
        ]:
            btn = Gtk.RadioButton.new_from_widget(first_style_btn)
            btn.set_mode(False)
            btn.get_style_context().add_class("style-option-btn")
            if first_style_btn is None:
                first_style_btn = btn

            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            inner.set_halign(Gtk.Align.CENTER)

            preview = Gtk.Box()
            preview.get_style_context().add_class("style-preview")
            preview.get_style_context().add_class(preview_css)
            inner.pack_start(preview, False, False, 0)

            lbl = Gtk.Label(label=label)
            lbl.get_style_context().add_class("row-title")
            inner.pack_start(lbl, False, False, 0)

            btn.add(inner)
            if state["mode"] == key:
                btn.set_active(True)

            def on_style_toggled(b: Gtk.RadioButton, k: str = key) -> None:
                if updating_ui["flag"] or not b.get_active():
                    return
                state["mode"] = k
                rebuild_swatches()
                if auto_accent_row.switch.get_active():
                    _apply_auto_accent_from_bg(always_apply=True)
                else:
                    apply_current_selection()

            btn.connect("toggled", on_style_toggled)
            style_buttons[key] = btn
            style_box.pack_start(btn, False, False, 0)

        card_box.pack_start(style_box, False, False, 0)

        # Accent color swatches
        swatch_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        swatch_lbl = Gtk.Label(label="Accent Color")
        swatch_lbl.get_style_context().add_class("row-subtitle")
        swatch_container.pack_start(swatch_lbl, False, False, 0)
        swatch_container.pack_start(swatch_flow, False, False, 0)
        card_box.pack_start(swatch_container, False, False, 0)

        rebuild_swatches()

        def _on_auto_accent_toggled(sw: Gtk.Switch, _pspec) -> None:
            if updating_ui["flag"]:
                return
            enabled = sw.get_active()
            prefs["auto_accent"] = enabled
            _save_prefs(prefs)
            if enabled:
                _apply_auto_accent_from_bg()

        auto_accent_row.switch.connect("notify::active", _on_auto_accent_toggled)
        if bg_settings:
            bg_settings.connect("changed::picture-uri", lambda *_a: _apply_auto_accent_from_bg())

        card_row.add(card_box)
        simple_group.add_row(card_row)
        simple_group.add_row(auto_accent_row)
        page.add_group(simple_group)

        # --- Saved Custom Styles (Presets / Constellations) ---
        def _load_saved_styles() -> list[dict]:
            if not CUSTOM_STYLES_FILE.is_file():
                return []
            try:
                data = json.loads(CUSTOM_STYLES_FILE.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except Exception:
                return []

        def _save_saved_styles(items: list[dict]) -> None:
            try:
                CUSTOM_STYLES_FILE.parent.mkdir(parents=True, exist_ok=True)
                CUSTOM_STYLES_FILE.write_text(json.dumps(items, indent=2), encoding="utf-8")
            except OSError:
                pass

        def _current_accent_hex() -> str:
            for entry in styles.get(state["family"], {}).get(state["mode"], []):
                if entry.get("name") == state["variant"]:
                    return entry.get("color", "#199ca8")
            return "#199ca8"

        save_style_btn = Gtk.Button(label="+ Save Global Theme…")
        save_style_btn.get_style_context().add_class("pill-button")

        saved_styles_group = SettingsGroup("Global Themes", header_suffix=save_style_btn)
        saved_styles_row = Gtk.ListBoxRow()
        saved_styles_row.set_activatable(False)
        saved_styles_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        saved_styles_row.add(saved_styles_box)
        saved_styles_group.add_row(saved_styles_row)

        def _apply_saved_style(preset: dict) -> None:
            # Turn off auto-accent so the Global Theme's exact accent & themes stick
            if auto_accent_row.switch.get_active():
                updating_ui["flag"] = True
                auto_accent_row.switch.set_active(False)
                updating_ui["flag"] = False
                prefs["auto_accent"] = False
                _save_prefs(prefs)

            # 1. Restore exact GTK, WM, Cinnamon, Icon, Cursor themes & portal color-scheme
            if iface and preset.get("gtk_theme"):
                iface.set_string("gtk-theme", preset["gtk_theme"])
            if wm_prefs and preset.get("gtk_theme"):
                wm_prefs.set_string("theme", preset["gtk_theme"])
            if cinn_theme and preset.get("cinnamon_theme"):
                cinn_theme.set_string("name", preset["cinnamon_theme"])
            if iface and preset.get("icon_theme"):
                iface.set_string("icon-theme", preset["icon_theme"])
            if iface and preset.get("cursor_theme"):
                iface.set_string("cursor-theme", preset["cursor_theme"])
            mode = preset.get("mode", "")
            if xapp_portal and mode:
                pmap = {"mixed": "prefer-dark", "dark": "prefer-dark", "light": "prefer-light"}
                xapp_portal.set_string("color-scheme", pmap.get(mode, "default"))

            # 2. Restore exact wallpaper & aspect (supports both picture-uri and Cinnamon 6.6 picture-uri-list)
            wp_uri = preset.get("wallpaper_uri", "")
            if slideshow_settings and wp_uri:
                if slideshow_settings.get_boolean("slideshow-enabled"):
                    slideshow_settings.set_boolean("slideshow-enabled", False)
            if bg_settings and wp_uri:
                _set_active_wallpaper_uri(bg_settings, wp_uri, preset.get("picture_options"))

            Gio.Settings.sync()

            # 3. Sync the Simplified picker UI without clobbering the exact restored themes
            fam = preset.get("family", "")
            var = preset.get("variant", "")
            if fam in styles and mode in styles[fam]:
                state["family"] = fam
                state["mode"] = mode
                state["variant"] = var
                rebuild_swatches()

        def _rebuild_saved_styles() -> None:
            for ch in saved_styles_box.get_children():
                saved_styles_box.remove(ch)

            items = _load_saved_styles()
            if not items:
                lbl = Gtk.Label(
                    label="No global themes saved yet. Configure your wallpaper, theme, icons, and accent color, then click '+ Save Global Theme…'."
                )
                lbl.set_xalign(0)
                lbl.set_line_wrap(True)
                lbl.get_style_context().add_class("row-subtitle")
                saved_styles_box.pack_start(lbl, False, False, 4)
                saved_styles_box.show_all()
                return

            sflow = Gtk.FlowBox()
            sflow.set_valign(Gtk.Align.START)
            sflow.set_min_children_per_line(3)
            sflow.set_max_children_per_line(3)
            sflow.set_homogeneous(True)
            sflow.set_selection_mode(Gtk.SelectionMode.NONE)
            sflow.set_row_spacing(10)
            sflow.set_column_spacing(10)

            for idx, preset in enumerate(items):
                overlay = Gtk.Overlay()
                btn = Gtk.Button()
                btn.get_style_context().add_class("saved-style-card")
                btn.connect("clicked", lambda _b, pr=preset: _apply_saved_style(pr))

                vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                wp_p = _uri_to_path(preset.get("wallpaper_uri", ""))
                if wp_p and wp_p.is_file():
                    thumb = _make_wallpaper_tile_image(wp_p)
                else:
                    thumb = Gtk.Image.new_from_icon_name("preferences-desktop-wallpaper-symbolic", Gtk.IconSize.DIALOG)
                    thumb.set_size_request(168, 104)
                vb.pack_start(thumb, False, False, 0)

                meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                meta_row.set_valign(Gtk.Align.CENTER)

                dot = Gtk.Box()
                dot.set_valign(Gtk.Align.CENTER)
                dot.get_style_context().add_class("saved-style-dot")
                hex_c = preset.get("accent_color", "#199ca8")
                dprov = Gtk.CssProvider()
                dprov.load_from_data(f".saved-style-dot {{ background-color: {hex_c}; }}".encode())
                dot.get_style_context().add_provider(dprov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
                meta_row.pack_start(dot, False, False, 0)

                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                nl = Gtk.Label(label=preset.get("name", "Custom Style"))
                nl.set_xalign(0)
                nl.set_ellipsize(3)
                nl.get_style_context().add_class("row-title")
                mode_lbl = str(preset.get("mode", "")).capitalize()
                fam_lbl = preset.get("family", "")
                sl = Gtk.Label(label=" • ".join(p for p in (fam_lbl, mode_lbl) if p))
                sl.set_xalign(0)
                sl.set_ellipsize(3)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(nl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                meta_row.pack_start(tbox, True, True, 0)
                vb.pack_start(meta_row, False, False, 0)

                btn.add(vb)
                overlay.add(btn)

                # Top-right overlay: Edit + Delete buttons
                ov_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                ov_btns.set_halign(Gtk.Align.END)
                ov_btns.set_valign(Gtk.Align.START)
                ov_btns.set_margin_end(10)
                ov_btns.set_margin_top(10)

                edit_btn = Gtk.Button()
                edit_btn.set_tooltip_text("Edit global theme")
                edit_btn.get_style_context().add_class("wallpaper-remove-btn")
                edit_ico = Gtk.Image.new_from_icon_name("document-edit-symbolic", Gtk.IconSize.MENU)
                edit_ico.set_pixel_size(12)
                edit_btn.add(edit_ico)

                def _edit_preset(_b: Gtk.Button, i: int = idx, pr: dict = preset) -> None:
                    parent = page.get_toplevel()
                    dlg = Gtk.Dialog(
                        title=f"Edit Global Theme — {pr.get('name', 'Theme')}",
                        transient_for=parent if isinstance(parent, Gtk.Window) else None,
                        modal=True,
                    )
                    dlg.add_buttons(
                        Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                        "Save", Gtk.ResponseType.OK,
                    )
                    dlg.set_default_size(420, -1)
                    area = dlg.get_content_area()
                    area.set_spacing(10)
                    area.set_margin_top(12)
                    area.set_margin_bottom(12)
                    area.set_margin_start(14)
                    area.set_margin_end(14)

                    name_ent = Gtk.Entry()
                    name_ent.set_text(pr.get("name", ""))
                    name_ent.set_activates_default(True)

                    wp_state = {"uri": pr.get("wallpaper_uri", "")}
                    wp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                    wp_lbl = Gtk.Label(
                        label=Path(_uri_to_path(wp_state["uri"])).name if _uri_to_path(wp_state["uri"]) else "No wallpaper"
                    )
                    wp_lbl.set_xalign(0)
                    wp_lbl.set_ellipsize(3)
                    wp_lbl.get_style_context().add_class("row-subtitle")
                    wp_pick_btn = Gtk.Button(label="Choose…")
                    wp_pick_btn.get_style_context().add_class("pill-button")

                    def _pick_wp(_btn: Gtk.Button) -> None:
                        fdlg = Gtk.FileChooserDialog(
                            title="Choose Wallpaper for Style",
                            parent=dlg,
                            action=Gtk.FileChooserAction.OPEN,
                        )
                        fdlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
                        flt = Gtk.FileFilter()
                        flt.set_name("Images")
                        for pat in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.bmp"):
                            flt.add_pattern(pat)
                        fdlg.add_filter(flt)
                        if fdlg.run() == Gtk.ResponseType.OK and fdlg.get_filename():
                            chosen_p = Path(fdlg.get_filename())
                            wp_state["uri"] = chosen_p.as_uri()
                            wp_lbl.set_text(chosen_p.name)
                        fdlg.destroy()

                    wp_pick_btn.connect("clicked", _pick_wp)
                    wp_row.pack_start(wp_lbl, True, True, 0)
                    wp_row.pack_end(wp_pick_btn, False, False, 0)

                    # Mode selector
                    mode_cb = Gtk.ComboBoxText()
                    for mk, ml in [("light", "Light"), ("mixed", "Mixed"), ("dark", "Dark")]:
                        mode_cb.append(mk, ml)
                    mode_cb.set_active_id(pr.get("mode", "dark"))

                    # Update snapshot checkbox
                    snap_chk = Gtk.CheckButton(label="Update theme & wallpaper to match current desktop")
                    snap_chk.set_active(False)

                    for lbl_txt, w in [
                        ("Style Name", name_ent),
                        ("Mode", mode_cb),
                        ("Wallpaper", wp_row),
                    ]:
                        l = Gtk.Label(label=lbl_txt)
                        l.set_xalign(0)
                        area.pack_start(l, False, False, 0)
                        area.pack_start(w, False, False, 0)
                    area.pack_start(snap_chk, False, False, 4)

                    dlg.set_default_response(Gtk.ResponseType.OK)
                    dlg.show_all()

                    if dlg.run() == Gtk.ResponseType.OK:
                        cur = _load_saved_styles()
                        if 0 <= i < len(cur):
                            new_name = name_ent.get_text().strip() or cur[i].get("name", "Custom Style")
                            if snap_chk.get_active():
                                cur[i].update(
                                    {
                                        "name": new_name,
                                        "family": state["family"],
                                        "mode": state["mode"],
                                        "variant": state["variant"],
                                        "accent_color": _current_accent_hex(),
                                        "wallpaper_uri": _get_active_wallpaper_uri(bg_settings) or wp_state["uri"],
                                        "gtk_theme": iface.get_string("gtk-theme") if iface else "",
                                        "cinnamon_theme": cinn_theme.get_string("name") if cinn_theme else "",
                                        "icon_theme": iface.get_string("icon-theme") if iface else "",
                                        "cursor_theme": iface.get_string("cursor-theme") if iface else "",
                                    }
                                )
                            else:
                                cur[i]["name"] = new_name
                                cur[i]["mode"] = mode_cb.get_active_id() or cur[i].get("mode", "dark")
                                cur[i]["wallpaper_uri"] = wp_state["uri"]
                            _save_saved_styles(cur)
                            _rebuild_saved_styles()
                    dlg.destroy()

                edit_btn.connect("clicked", _edit_preset)

                rm_btn = Gtk.Button()
                rm_btn.set_tooltip_text("Delete global theme")
                rm_btn.get_style_context().add_class("wallpaper-remove-btn")
                rm_ico = Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU)
                rm_ico.set_pixel_size(12)
                rm_btn.add(rm_ico)

                def _delete_preset(_b: Gtk.Button, i: int = idx) -> None:
                    cur = _load_saved_styles()
                    if 0 <= i < len(cur):
                        cur.pop(i)
                        _save_saved_styles(cur)
                        _rebuild_saved_styles()

                rm_btn.connect("clicked", _delete_preset)
                ov_btns.pack_start(edit_btn, False, False, 0)
                ov_btns.pack_start(rm_btn, False, False, 0)
                overlay.add_overlay(ov_btns)
                sflow.add(overlay)

            saved_styles_box.pack_start(sflow, False, False, 0)
            saved_styles_box.show_all()

        def _on_save_current_style(_b: Gtk.Button) -> None:
            parent = page.get_toplevel()
            dlg = Gtk.Dialog(
                title="Save Global Theme",
                transient_for=parent if isinstance(parent, Gtk.Window) else None,
                modal=True,
            )
            dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Save Theme", Gtk.ResponseType.OK)
            dlg.set_default_size(420, -1)
            area = dlg.get_content_area()
            area.set_spacing(10)
            area.set_margin_top(12)
            area.set_margin_bottom(12)
            area.set_margin_start(14)
            area.set_margin_end(14)

            summary = f"{state['family']} • {state['mode'].capitalize()} • {state['variant'].capitalize()}"
            info_lbl = Gtk.Label(label=f"Saves {summary} along with the selected wallpaper below.")
            info_lbl.set_xalign(0)
            info_lbl.set_line_wrap(True)
            info_lbl.get_style_context().add_class("row-subtitle")

            ent = Gtk.Entry()
            ent.set_placeholder_text("Style name (e.g. Sunset Dark)")
            ent.set_activates_default(True)

            cur_uri = _get_active_wallpaper_uri(bg_settings)
            wp_state = {"uri": cur_uri}
            cur_wp_path = _uri_to_path(cur_uri)

            wp_preview_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            wp_preview_box.set_valign(Gtk.Align.CENTER)
            wp_img_holder = Gtk.Box()
            wp_lbl = Gtk.Label(label=cur_wp_path.name if cur_wp_path else "No wallpaper selected")
            wp_lbl.set_xalign(0)
            wp_lbl.set_ellipsize(3)
            wp_lbl.get_style_context().add_class("row-subtitle")

            def _set_save_preview(uri: str) -> None:
                for c in wp_img_holder.get_children():
                    wp_img_holder.remove(c)
                p = _uri_to_path(uri)
                if p and p.is_file():
                    wp_img_holder.pack_start(_make_wallpaper_tile_image(p), False, False, 0)
                    wp_lbl.set_text(p.name)
                else:
                    ico = Gtk.Image.new_from_icon_name("preferences-desktop-wallpaper-symbolic", Gtk.IconSize.DIALOG)
                    ico.set_size_request(168, 104)
                    wp_img_holder.pack_start(ico, False, False, 0)
                    wp_lbl.set_text("No wallpaper selected")
                wp_img_holder.show_all()

            _set_save_preview(cur_uri)

            wp_choose_btn = Gtk.Button(label="Choose…")
            wp_choose_btn.set_valign(Gtk.Align.CENTER)
            wp_choose_btn.get_style_context().add_class("pill-button")

            def _pick_save_wp(_btn: Gtk.Button) -> None:
                fdlg = Gtk.FileChooserDialog(
                    title="Choose Wallpaper for Style",
                    parent=dlg,
                    action=Gtk.FileChooserAction.OPEN,
                )
                fdlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
                flt = Gtk.FileFilter()
                flt.set_name("Images")
                for pat in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.bmp"):
                    flt.add_pattern(pat)
                fdlg.add_filter(flt)
                if fdlg.run() == Gtk.ResponseType.OK and fdlg.get_filename():
                    wp_state["uri"] = Path(fdlg.get_filename()).as_uri()
                    _set_save_preview(wp_state["uri"])
                fdlg.destroy()

            wp_choose_btn.connect("clicked", _pick_save_wp)
            wp_preview_box.pack_start(wp_img_holder, False, False, 0)
            wp_meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            wp_meta.set_valign(Gtk.Align.CENTER)
            wp_meta.pack_start(wp_lbl, False, False, 0)
            wp_meta.pack_start(wp_choose_btn, False, False, 0)
            wp_preview_box.pack_start(wp_meta, True, True, 0)

            area.pack_start(info_lbl, False, False, 0)
            area.pack_start(Gtk.Label(label="Style Name", xalign=0), False, False, 0)
            area.pack_start(ent, False, False, 0)
            area.pack_start(Gtk.Label(label="Wallpaper", xalign=0), False, False, 0)
            area.pack_start(wp_preview_box, False, False, 0)
            dlg.set_default_response(Gtk.ResponseType.OK)
            dlg.show_all()

            if dlg.run() == Gtk.ResponseType.OK:
                sname = ent.get_text().strip()
                if sname:
                    cur = _load_saved_styles()
                    cur.insert(
                        0,
                        {
                            "name": sname,
                            "family": state["family"],
                            "mode": state["mode"],
                            "variant": state["variant"],
                            "accent_color": _current_accent_hex(),
                            "wallpaper_uri": wp_state["uri"],
                            "picture_options": bg_settings.get_string("picture-options") if bg_settings else "zoom",
                            "gtk_theme": iface.get_string("gtk-theme") if iface else "",
                            "cinnamon_theme": cinn_theme.get_string("name") if cinn_theme else "",
                            "icon_theme": iface.get_string("icon-theme") if iface else "",
                            "cursor_theme": iface.get_string("cursor-theme") if iface else "",
                        },
                    )
                    _save_saved_styles(cur)
                    _rebuild_saved_styles()
            dlg.destroy()

        save_style_btn.connect("clicked", _on_save_current_style)
        _rebuild_saved_styles()

    # --- Advanced Theme Settings (dedicated sub-page with Themes + Add/Remove) ---
    adv_page = SettingsPage(
        "Advanced Theme Settings",
        "Fine-tune individual GTK, Cinnamon desktop, icon, and mouse pointer themes, or add and remove desktop themes.",
        back_label="Appearance",
        on_back=lambda: appearance_stack.set_visible_child_name("main"),
    )

    adv_tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    adv_tabs.set_halign(Gtk.Align.START)

    adv_sub_stack = Gtk.Stack()
    adv_sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    adv_sub_stack.set_transition_duration(140)

    adv_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    adv_grid_lbl = Gtk.Label(label="Theme Components")
    adv_grid_lbl.set_xalign(0)
    adv_grid_lbl.get_style_context().add_class("group-title")
    adv_group.pack_start(adv_grid_lbl, False, False, 0)

    theme_grid = Gtk.Grid()
    theme_grid.set_row_spacing(12)
    theme_grid.set_column_spacing(12)
    theme_grid.set_column_homogeneous(True)
    theme_grid.set_row_homogeneous(True)

    gtk_picker_page: ThemePickerSubPage | None = None
    cinn_picker_page: ThemePickerSubPage | None = None
    gtk_chooser_card: ThemeChooserCard | None = None
    cinn_chooser_card: ThemeChooserCard | None = None

    def _add_theme_picker(
        page_name: str,
        title: str,
        subtitle: str,
        options: list[tuple[str, str]],
        thumb_loader,
        card_thumb_size: tuple[int, int],
        grid_thumb_size: tuple[int, int],
        settings,
        key: str,
        fallback_icon: str,
    ) -> tuple[ThemeChooserCard, ThemePickerSubPage]:
        sub_page = ThemePickerSubPage(
            title=title,
            subtitle=subtitle,
            options=options,
            thumb_loader=thumb_loader,
            grid_thumb_size=grid_thumb_size,
            settings=settings,
            key=key,
            on_back=lambda: appearance_stack.set_visible_child_name("advanced"),
            fallback_icon=fallback_icon,
        )
        appearance_stack.add_named(sub_page, page_name)

        def _open() -> None:
            sub_page.ensure_built()
            appearance_stack.set_visible_child_name(page_name)

        card = ThemeChooserCard(
            title=title,
            thumb_loader=thumb_loader,
            card_thumb_size=card_thumb_size,
            settings=settings,
            key=key,
            on_open=_open,
            fallback_icon=fallback_icon,
        )
        return card, sub_page

    cards: list[ThemeChooserCard] = []
    if cursor_themes:
        card, _sub = _add_theme_picker(
            "pick-cursor",
            "Mouse Pointer",
            "Choose a cursor theme used across the desktop.",
            cursor_themes,
            thumb_loader=lambda name, w, h: _load_cursor_theme_thumb(name, size=min(w, h)),
            card_thumb_size=(40, 40),
            grid_thumb_size=(40, 40),
            settings=iface,
            key="cursor-theme",
            fallback_icon="input-mouse-symbolic",
        )
        cards.append(card)
    if gtk_themes:
        gtk_chooser_card, gtk_picker_page = _add_theme_picker(
            "pick-gtk",
            "Applications",
            "Choose the GTK theme used by application windows.",
            gtk_themes,
            thumb_loader=lambda name, w, h: _load_theme_png_thumb(name, theme_dirs, "gtk-3.0", w, h),
            card_thumb_size=(140, 84),
            grid_thumb_size=(120, 72),
            settings=iface,
            key="gtk-theme",
            fallback_icon="preferences-desktop-theme-symbolic",
        )
        cards.append(gtk_chooser_card)
    if icon_themes:
        card, _sub = _add_theme_picker(
            "pick-icons",
            "Icons",
            "Choose the icon set for apps, folders, and the system tray.",
            icon_themes,
            thumb_loader=lambda name, w, h: _load_icon_theme_thumb(name, icon_size=32),
            card_thumb_size=(120, 36),
            grid_thumb_size=(104, 32),
            settings=iface,
            key="icon-theme",
            fallback_icon="folder-symbolic",
        )
        cards.append(card)
    if cinn_themes:
        cinn_chooser_card, cinn_picker_page = _add_theme_picker(
            "pick-cinnamon",
            "Desktop",
            "Choose the Cinnamon theme for panels, menus, and notifications.",
            cinn_themes,
            thumb_loader=lambda name, w, h: _load_theme_png_thumb(name, theme_dirs, "cinnamon", w, h),
            card_thumb_size=(140, 84),
            grid_thumb_size=(120, 72),
            settings=cinn_theme,
            key="name",
            fallback_icon="preferences-desktop-theme-symbolic",
        )
        cards.append(cinn_chooser_card)

    for idx, card in enumerate(cards):
        theme_grid.attach(card, idx % 2, idx // 2, 1, 1)

    adv_group.pack_start(theme_grid, False, False, 0)
    if styles:
        saved_styles_group.set_margin_top(12)
        adv_group.pack_start(saved_styles_group, False, False, 0)

    def _refresh_theme_dropdowns() -> None:
        if gtk_picker_page is not None:
            gtk_picker_page.set_options(_discover_themes("gtk-3.0", theme_dirs))
        if gtk_chooser_card is not None:
            gtk_chooser_card.sync_button()
        if cinn_picker_page is not None:
            cinn_picker_page.set_options(_discover_themes("cinnamon", theme_dirs))
        if cinn_chooser_card is not None:
            cinn_chooser_card.sync_button()

    add_remove_box = build_themes_add_remove_section(on_themes_changed=_refresh_theme_dropdowns)

    # --- Settings tab inside Advanced Theme Settings (from cs_themes.py) ---
    adv_options_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    misc_group = SettingsGroup("Miscellaneous Options")
    misc_group.add_row(
        ComboRow(
            "Dark Mode",
            [
                ("default", "Let applications decide"),
                ("prefer-dark", "Prefer dark mode"),
                ("prefer-light", "Prefer light mode"),
            ],
            subtitle="Only affects applications that support dark mode",
            settings=xapp_portal,
            key="color-scheme",
        )
    )
    misc_group.add_row(
        SwitchRow(
            "Show Icons in Menus",
            subtitle="Display icons next to items in application menus",
            settings=xsettings,
            key="menus-have-icons",
        )
    )
    misc_group.add_row(
        SwitchRow(
            "Show Icons on Buttons",
            subtitle="Display icons inside dialog and toolbar buttons",
            settings=xsettings,
            key="buttons-have-icons",
        )
    )
    adv_options_box.pack_start(misc_group, False, False, 0)

    sb_group = SettingsGroup(
        "Scrollbar Behavior",
        "Changes may not apply to already-running programs, and may not affect all applications.",
    )

    warp_row = SwitchRow(
        "Jump to Position When Clicking in a Trough",
        subtitle="Clicking in the scrollbar track jumps directly to that position instead of scrolling a page",
    )
    warp_row.switch.set_active(_get_gtk_ini_bool("gtk-primary-button-warps-slider", True))
    warp_row.switch.connect(
        "notify::active",
        lambda sw, _p: _set_gtk_ini_bool("gtk-primary-button-warps-slider", sw.get_active()),
    )
    sb_group.add_row(warp_row)

    sb_group.add_row(
        SwitchRow(
            "Use Overlay Scrollbars",
            subtitle="Hide scrollbars until you scroll or hover near them",
            settings=iface,
            key="gtk-overlay-scrollbars",
        )
    )

    sb_overridden, sb_width_init = _read_scrollbar_width_override()
    sb_override_row = SwitchRow(
        "Override Theme's Scrollbar Width",
        subtitle="Set a custom scrollbar slider thickness in ~/.config/gtk-3.0/gtk.css",
    )
    sb_override_row.switch.set_active(sb_overridden)

    sb_width_row = ScaleRow(
        "Scrollbar Width (px)",
        subtitle="Thickness of scrollbar sliders (2–40 px)",
        min_val=2,
        max_val=40,
        step=1,
        digits=0,
    )
    sb_width_row.scale.set_value(sb_width_init)
    sb_width_row.set_sensitive(sb_overridden)

    def _on_sb_override_toggled(sw: Gtk.Switch, _p) -> None:
        active = sw.get_active()
        sb_width_row.set_sensitive(active)
        _write_scrollbar_width_override(active, int(round(sb_width_row.scale.get_value())))

    def _on_sb_width_changed(sc: Gtk.Scale) -> None:
        if sb_override_row.switch.get_active():
            _write_scrollbar_width_override(True, int(round(sc.get_value())))

    sb_override_row.switch.connect("notify::active", _on_sb_override_toggled)
    sb_width_row.scale.connect("value-changed", _on_sb_width_changed)

    sb_group.add_row(sb_override_row)
    sb_group.add_row(sb_width_row)
    adv_options_box.pack_start(sb_group, False, False, 0)

    adv_sub_stack.add_named(adv_group, "themes")
    adv_sub_stack.add_named(add_remove_box, "add_remove")
    adv_sub_stack.add_named(adv_options_box, "settings")

    themes_tab_btn = Gtk.RadioButton.new_with_label(None, "Themes")
    themes_tab_btn.set_mode(False)
    themes_tab_btn.get_style_context().add_class("family-pill-btn")

    add_remove_tab_btn = Gtk.RadioButton.new_with_label_from_widget(themes_tab_btn, "Add/Remove")
    add_remove_tab_btn.set_mode(False)
    add_remove_tab_btn.get_style_context().add_class("family-pill-btn")

    settings_tab_btn = Gtk.RadioButton.new_with_label_from_widget(themes_tab_btn, "Settings")
    settings_tab_btn.set_mode(False)
    settings_tab_btn.get_style_context().add_class("family-pill-btn")

    def _on_adv_tab_toggled(btn: Gtk.RadioButton, target: str) -> None:
        if not btn.get_active():
            return
        adv_sub_stack.set_visible_child_name(target)
        if target == "add_remove" and hasattr(add_remove_box, "ensure_catalog"):
            add_remove_box.ensure_catalog()

    themes_tab_btn.connect("toggled", _on_adv_tab_toggled, "themes")
    add_remove_tab_btn.connect("toggled", _on_adv_tab_toggled, "add_remove")
    settings_tab_btn.connect("toggled", _on_adv_tab_toggled, "settings")

    adv_tabs.pack_start(themes_tab_btn, False, False, 0)
    adv_tabs.pack_start(add_remove_tab_btn, False, False, 0)
    adv_tabs.pack_start(settings_tab_btn, False, False, 0)

    adv_page.add_group(adv_tabs)
    adv_page.add_group(adv_sub_stack)

    adv_nav_group = SettingsGroup()
    adv_nav_group.add_row(
        NavigationRow(
            "Advanced Theme Settings",
            on_click=lambda: appearance_stack.set_visible_child_name("advanced"),
            subtitle="Customize individual themes or add and remove Cinnamon desktop themes",
        )
    )

    # --- Frosted Glass (CinnaFrost extension) ---
    cinnafrost_uuid = "CinnaFrost@tylerlmelton"
    cinnafrost_installed = any(
        (ext_dir / cinnafrost_uuid / "metadata.json").is_file()
        for ext_dir in (
            Path.home() / ".local/share/cinnamon/extensions",
            Path("/usr/share/cinnamon/extensions"),
        )
    )

    frosted_row = SwitchRow(
        "Frosted Glass",
        subtitle=(
            "Apply CinnaFrost blur and translucency effects to Cinnamon desktop components"
            if cinnafrost_installed
            else "CinnaFrost extension is not installed"
        ),
    )

    frosted_cfg_btn = Gtk.Button()
    frosted_cfg_btn.get_style_context().add_class("pill-button")
    frosted_cfg_btn.set_tooltip_text("Open CinnaFrost settings")
    frosted_cfg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    frosted_cfg_box.pack_start(
        Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.MENU),
        False,
        False,
        0,
    )
    frosted_cfg_box.pack_start(Gtk.Label(label="Settings"), False, False, 0)
    frosted_cfg_btn.add(frosted_cfg_box)

    def _open_cinnafrost_settings(_btn: Gtk.Button) -> None:
        try:
            subprocess.Popen(
                ["xlet-settings", "extension", cinnafrost_uuid],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass

    frosted_cfg_btn.connect("clicked", _open_cinnafrost_settings)
    frosted_row.set_suffix(frosted_cfg_btn)

    def _is_cinnafrost_enabled() -> bool:
        if not cinn_core or not has_key(cinn_core, "enabled-extensions"):
            return False
        return any(
            item.lstrip("!") == cinnafrost_uuid
            for item in cinn_core.get_strv("enabled-extensions")
        )

    frost_sync = {"busy": False}

    def _sync_frosted_switch(*_args) -> None:
        if frost_sync["busy"]:
            return
        frost_sync["busy"] = True
        try:
            frosted_row.switch.set_active(_is_cinnafrost_enabled())
        finally:
            frost_sync["busy"] = False

    def _on_frosted_toggled(sw: Gtk.Switch, _pspec) -> None:
        if frost_sync["busy"] or not cinn_core or not has_key(cinn_core, "enabled-extensions"):
            return
        frost_sync["busy"] = True
        try:
            current = list(cinn_core.get_strv("enabled-extensions"))
            if sw.get_active():
                if not any(item.lstrip("!") == cinnafrost_uuid for item in current):
                    current.append(cinnafrost_uuid)
                    cinn_core.set_strv("enabled-extensions", current)
            else:
                kept = [item for item in current if item.lstrip("!") != cinnafrost_uuid]
                if len(kept) != len(current):
                    cinn_core.set_strv("enabled-extensions", kept)
        finally:
            frost_sync["busy"] = False

    if cinnafrost_installed and cinn_core and has_key(cinn_core, "enabled-extensions"):
        _sync_frosted_switch()
        frosted_row.switch.connect("notify::active", _on_frosted_toggled)
        cinn_core.connect("changed::enabled-extensions", _sync_frosted_switch)
    else:
        frosted_row.switch.set_sensitive(False)
        frosted_cfg_btn.set_sensitive(False)

    adv_nav_group.add_row(frosted_row)
    page.add_group(adv_nav_group)

    # --- Background (GNOME Settings style) ---
    add_pic_btn = Gtk.Button()
    add_pic_btn.get_style_context().add_class("group-header-btn")
    add_pic_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    add_pic_icon = Gtk.Image.new_from_icon_name("list-add-symbolic", Gtk.IconSize.MENU)
    add_pic_lbl = Gtk.Label(label="Add Picture…")
    add_pic_box.pack_start(add_pic_icon, False, False, 0)
    add_pic_box.pack_start(add_pic_lbl, False, False, 0)
    add_pic_btn.add(add_pic_box)

    bg_group = SettingsGroup("Background", header_suffix=add_pic_btn)

    # Wallpaper picker card row (Custom pictures + divider + System wallpapers)
    wp_card_row = Gtk.ListBoxRow()
    wp_card_row.set_activatable(False)
    wp_card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    wp_card_box.get_style_context().add_class("wallpaper-section-box")

    # Track all tiles for live selection badge updates: list of (resolved_path, btn, check_badge)
    custom_tiles: list[tuple[Path, Gtk.Button, Gtk.Widget]] = []
    system_tiles: list[tuple[Path, Gtk.Button, Gtk.Widget]] = []
    system_wallpapers = _discover_system_wallpapers(limit=60)

    def _get_active_bg_path() -> Path | None:
        if not bg_settings:
            return None
        return _norm_path(_uri_to_path(bg_settings.get_string("picture-uri")))

    def _sync_wallpaper_selection() -> None:
        active_path = _get_active_bg_path()
        for tile_path, btn, badge in custom_tiles + system_tiles:
            is_sel = active_path is not None and tile_path == active_path
            ctx = btn.get_style_context()
            if is_sel:
                ctx.add_class("selected")
            else:
                ctx.remove_class("selected")
            badge.set_visible(is_sel)

    def _select_wallpaper(path: Path) -> None:
        if bg_settings:
            uri = path.as_uri()
            if bg_settings.get_string("picture-uri") != uri:
                bg_settings.set_string("picture-uri", uri)
            _sync_wallpaper_selection()

    def _make_wallpaper_tile(wp_path: Path, removable: bool) -> tuple[Gtk.Widget, Path, Gtk.Button, Gtk.Widget] | None:
        resolved = _norm_path(wp_path) or wp_path
        overlay = Gtk.Overlay()

        tile_btn = Gtk.Button()
        tile_btn.set_tooltip_text(wp_path.name)
        tile_btn.get_style_context().add_class("wallpaper-tile-btn")
        tile_btn.add(_make_wallpaper_tile_image(wp_path))
        tile_btn.connect("clicked", lambda _b, p=wp_path: _select_wallpaper(p))
        overlay.add(tile_btn)

        # Bottom-right checkmark badge (visible only when active)
        check_badge = Gtk.Box()
        check_badge.set_halign(Gtk.Align.END)
        check_badge.set_valign(Gtk.Align.END)
        check_badge.set_margin_end(8)
        check_badge.set_margin_bottom(8)
        check_badge.get_style_context().add_class("wallpaper-check-badge")
        check_icon = Gtk.Image.new_from_icon_name("object-select-symbolic", Gtk.IconSize.MENU)
        check_icon.set_pixel_size(14)
        check_icon.set_halign(Gtk.Align.CENTER)
        check_icon.set_valign(Gtk.Align.CENTER)
        check_badge.pack_start(check_icon, True, True, 0)
        check_icon.show()
        check_badge.set_no_show_all(True)
        overlay.add_overlay(check_badge)
        overlay.set_overlay_pass_through(check_badge, True)

        if removable:
            rm_btn = Gtk.Button()
            rm_btn.set_tooltip_text("Remove picture")
            rm_btn.set_halign(Gtk.Align.END)
            rm_btn.set_valign(Gtk.Align.START)
            rm_btn.set_margin_end(8)
            rm_btn.set_margin_top(8)
            rm_btn.get_style_context().add_class("wallpaper-remove-btn")
            rm_icon = Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU)
            rm_icon.set_pixel_size(12)
            rm_btn.add(rm_icon)
            rm_btn.connect("clicked", lambda _b, p=wp_path: _on_remove_custom(p))
            overlay.add_overlay(rm_btn)

        return overlay, resolved, tile_btn, check_badge

    # Unified scrollable 3-column wallpaper grid (user pictures first, system wallpapers at the bottom)
    wp_scroll = Gtk.ScrolledWindow()
    wp_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    wp_scroll.set_overlay_scrolling(False)
    wp_scroll.get_style_context().add_class("wallpaper-scroll")
    wp_scroll.set_min_content_height(368)
    wp_scroll.set_max_content_height(368)

    wp_flow = Gtk.FlowBox()
    wp_flow.set_valign(Gtk.Align.START)
    wp_flow.set_min_children_per_line(3)
    wp_flow.set_max_children_per_line(3)
    wp_flow.set_homogeneous(True)
    wp_flow.set_selection_mode(Gtk.SelectionMode.NONE)
    wp_flow.set_row_spacing(10)
    wp_flow.set_column_spacing(10)
    wp_scroll.add(wp_flow)
    wp_card_box.pack_start(wp_scroll, False, False, 0)

    wp_build_gen = {"id": 0}

    def _rebuild_wallpaper_grid() -> None:
        wp_build_gen["id"] += 1
        gen = wp_build_gen["id"]
        custom_tiles.clear()
        system_tiles.clear()
        for child in wp_flow.get_children():
            wp_flow.remove(child)

        # User-added pictures first (top), system wallpapers underneath (bottom)
        queue: list[tuple[Path, bool]] = [
            (p, True) for p in _discover_custom_wallpapers()
        ] + [
            (p, False) for p in system_wallpapers
        ]

        def _append_batch(start_idx: int, batch_size: int) -> None:
            for wp_path, removable in queue[start_idx : start_idx + batch_size]:
                res = _make_wallpaper_tile(wp_path, removable=removable)
                if res is None:
                    continue
                overlay, resolved, tile_btn, check_badge = res
                wp_flow.add(overlay)
                overlay.show_all()
                if removable:
                    custom_tiles.append((resolved, tile_btn, check_badge))
                else:
                    system_tiles.append((resolved, tile_btn, check_badge))
            _sync_wallpaper_selection()

        # Immediately populate the first 18 tiles (6 rows) so the window paints instantaneously
        initial = 18
        _append_batch(0, initial)

        # Progressively append remaining tiles in small batches after the window is interactive
        idx_box = {"pos": initial}

        def _pump_remaining() -> bool:
            if wp_build_gen["id"] != gen:
                return False
            pos = idx_box["pos"]
            if pos >= len(queue):
                return False
            _append_batch(pos, 12)
            idx_box["pos"] = pos + 12
            return idx_box["pos"] < len(queue)

        if len(queue) > initial:
            GLib.timeout_add(25, _pump_remaining)

    def _on_remove_custom(wp_path: Path) -> None:
        resolved = _norm_path(wp_path)
        active = _get_active_bg_path()
        try:
            # Safety check: only delete files inside ~/.local/share/backgrounds
            if resolved and resolved.parent == CUSTOM_BG_DIR.resolve():
                resolved.unlink(missing_ok=True)
        except OSError:
            pass

        remaining_custom = _discover_custom_wallpapers()
        if active is not None and resolved == active and bg_settings:
            fallback = remaining_custom[0] if remaining_custom else (system_wallpapers[0] if system_wallpapers else None)
            if fallback is not None:
                bg_settings.set_string("picture-uri", fallback.as_uri())

        _rebuild_wallpaper_grid()

    def _on_add_picture(_btn: Gtk.Button) -> None:
        parent = page.get_toplevel()
        dialog = Gtk.FileChooserDialog(
            title="Add Background Picture",
            parent=parent if isinstance(parent, Gtk.Window) else None,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.set_select_multiple(True)
        pics_dir = Path.home() / "Pictures"
        if pics_dir.is_dir():
            dialog.set_current_folder(str(pics_dir))
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        img_filter = Gtk.FileFilter()
        img_filter.set_name("Images")
        for pat in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.bmp"):
            img_filter.add_pattern(pat)
        dialog.add_filter(img_filter)

        added_paths: list[Path] = []
        if dialog.run() == Gtk.ResponseType.OK:
            for fname in dialog.get_filenames():
                try:
                    copied = _copy_custom_wallpaper(Path(fname))
                    added_paths.append(copied)
                except OSError:
                    continue
        dialog.destroy()

        if added_paths:
            if bg_settings:
                bg_settings.set_string("picture-uri", added_paths[0].as_uri())
            _rebuild_wallpaper_grid()

    add_pic_btn.connect("clicked", _on_add_picture)

    _rebuild_wallpaper_grid()
    if bg_settings:
        bg_settings.connect("changed::picture-uri", lambda *_a: _sync_wallpaper_selection())

    wp_card_row.add(wp_card_box)
    bg_group.add_row(wp_card_row)

    bg_group.add_row(
        ComboRow(
            "Picture Aspect",
            [
                ("zoom", "Zoom"),
                ("centered", "Centered"),
                ("scaled", "Scaled"),
                ("stretched", "Stretched"),
                ("spanned", "Spanned"),
                ("wallpaper", "Mosaic (Tiled)"),
                ("none", "No Picture"),
            ],
            subtitle="How the wallpaper is fitted to your screen",
            settings=bg_settings,
            key="picture-options",
        )
    )
    bg_group.add_row(
        SwitchRow(
            "Play Backgrounds as a Slideshow",
            subtitle="Automatically cycle through wallpapers in your background folder",
            settings=slideshow_settings,
            key="slideshow-enabled",
        )
    )
    bg_group.add_row(
        SpinRow(
            "Slideshow Delay (minutes)",
            subtitle="Time between background changes",
            min_val=1,
            max_val=1440,
            step=1,
            digits=0,
            settings=slideshow_settings,
            key="delay",
        )
    )
    bg_group.add_row(
        SwitchRow(
            "Random Order",
            subtitle="Shuffle slideshow images instead of playing sequentially",
            settings=slideshow_settings,
            key="random-order",
        )
    )
    page.add_group(bg_group)

    # --- Font Selection ---
    nemo_desktop = safe_settings("org.nemo.desktop")
    gnome_iface = safe_settings("org.gnome.desktop.interface")

    fonts_group = SettingsGroup("Fonts")
    fonts_group.add_row(
        FontRow(
            "Default Font",
            subtitle="Primary font used across the user interface",
            settings=iface,
            key="font-name",
        )
    )
    fonts_group.add_row(
        FontRow(
            "Desktop Font",
            subtitle="Font used for desktop icon labels",
            settings=nemo_desktop,
            key="font",
        )
    )
    fonts_group.add_row(
        FontRow(
            "Document Font",
            subtitle="Default font for reading documents",
            settings=gnome_iface,
            key="document-font-name",
        )
    )
    fonts_group.add_row(
        FontRow(
            "Monospace Font",
            subtitle="Fixed-width font for terminals and code",
            settings=gnome_iface,
            key="monospace-font-name",
        )
    )
    fonts_group.add_row(
        FontRow(
            "Window Title Font",
            subtitle="Font used in application window titlebars",
            settings=wm_prefs,
            key="titlebar-font",
        )
    )
    page.add_group(fonts_group)

    # --- Font Rendering & Scaling ---
    font_render_group = SettingsGroup("Font Rendering & Scaling")
    font_render_group.add_row(
        ScaleRow(
            "Text Scaling Factor",
            subtitle="Scale interface fonts across the desktop",
            min_val=0.75,
            max_val=2.0,
            step=0.05,
            digits=2,
            settings=iface,
            key="text-scaling-factor",
        )
    )
    font_render_group.add_row(
        ComboRow(
            "Hinting",
            [
                ("none", "None"),
                ("slight", "Slight"),
                ("medium", "Medium"),
                ("full", "Full"),
            ],
            subtitle="Aligns font outlines to the pixel grid for sharper text",
            settings=xsettings,
            key="hinting",
        )
    )
    font_render_group.add_row(
        ComboRow(
            "Antialiasing",
            [
                ("none", "None"),
                ("grayscale", "Grayscale"),
                ("rgba", "Subpixel (RGBA)"),
            ],
            subtitle="Smooths jagged font edges",
            settings=xsettings,
            key="antialiasing",
        )
    )
    font_render_group.add_row(
        ComboRow(
            "RGBA Order",
            [
                ("rgb", "RGB"),
                ("bgr", "BGR"),
                ("vrgb", "Vertical RGB"),
                ("vbgr", "Vertical BGR"),
            ],
            subtitle="Subpixel color order for LCD displays",
            settings=xsettings,
            key="rgba-order",
        )
    )
    page.add_group(font_render_group)

    # --- Desktop & Window Effects ---
    effects_group = SettingsGroup("Desktop & Window Effects")
    master_effects_row = SwitchRow(
        "Enable Desktop Effects",
        subtitle="Master toggle for Cinnamon workspace, menu, and window animations",
        settings=cinn_core,
        key="desktop-effects-workspace",
    )
    effects_group.add_row(master_effects_row)

    dialog_effects_row = SwitchRow(
        "Effects on Dialog Boxes",
        subtitle="Animate modal dialogs and pop-up windows",
        settings=cinn_core,
        key="desktop-effects-on-dialogs",
    )
    menu_effects_row = SwitchRow(
        "Effects on Menus",
        subtitle="Animate application and context menus",
        settings=cinn_core,
        key="desktop-effects-on-menus",
    )
    startup_anim_row = SwitchRow(
        "Session Startup Animation",
        subtitle="Play an animation when logging into Cinnamon",
        settings=cinn_core,
        key="startup-animation",
    )
    vfade_row = SwitchRow(
        "Fade Effect on Cinnamon Scrollboxes",
        subtitle="Softly fade the edges of scrollable lists such as the Menu",
        settings=cinn_core,
        key="enable-vfade",
    )
    win_effects_row = SwitchRow(
        "Window Effects",
        subtitle="Enable animations for opening, closing, minimizing, and tiling windows",
        settings=cinn_core,
        key="desktop-effects",
    )
    map_effect_row = ComboRow(
        "Opening & Unminimizing Windows",
        [
            ("none", "None"),
            ("traditional", "Traditional"),
            ("fly", "Fly"),
            ("move", "Move"),
        ],
        settings=cinn_core,
        key="desktop-effects-map",
    )
    close_effect_row = ComboRow(
        "Closing Windows",
        [
            ("none", "None"),
            ("traditional", "Traditional"),
            ("fly", "Fly"),
        ],
        settings=cinn_core,
        key="desktop-effects-close",
    )
    min_effect_row = ComboRow(
        "Minimizing Windows",
        [
            ("none", "None"),
            ("traditional", "Traditional"),
            ("fly", "Fly"),
            ("fade", "Fade"),
        ],
        settings=cinn_core,
        key="desktop-effects-minimize",
    )
    resize_effect_row = SwitchRow(
        "Resizing & Tiling Windows",
        subtitle="Animate windows when maximizing, unmaximizing, or snapping to edges",
        settings=cinn_core,
        key="desktop-effects-change-size",
    )
    speed_row = SpinRow(
        "Window Animation Speed",
        subtitle="0 = Slower, 1 = Normal, 2 = Faster",
        min_val=0,
        max_val=2,
        step=1,
        digits=0,
        settings=cinn_core,
        key="window-effect-speed",
    )

    desktop_dep_rows = [
        dialog_effects_row,
        menu_effects_row,
        startup_anim_row,
        vfade_row,
        win_effects_row,
    ]
    window_dep_rows = [
        map_effect_row,
        close_effect_row,
        min_effect_row,
        resize_effect_row,
        speed_row,
    ]

    for r in desktop_dep_rows + window_dep_rows:
        effects_group.add_row(r)

    def _sync_effects_sensitivity(*_args) -> None:
        desk_on = master_effects_row.switch.get_active()
        win_on = desk_on and win_effects_row.switch.get_active()
        for r in desktop_dep_rows:
            r.set_sensitive(desk_on)
        for r in window_dep_rows:
            r.set_sensitive(win_on)

    master_effects_row.switch.connect("notify::active", _sync_effects_sensitivity)
    win_effects_row.switch.connect("notify::active", _sync_effects_sensitivity)
    _sync_effects_sensitivity()

    page.add_group(effects_group)

    # Interface behavior group
    ui_group = SettingsGroup("Interface & Readability")
    ui_group.add_row(
        SwitchRow(
            "Overlay Scrollbars",
            subtitle="Hide scrollbars until you scroll or hover near them",
            settings=iface,
            key="gtk-overlay-scrollbars",
        )
    )
    ui_group.add_row(
        SwitchRow(
            "High Contrast",
            subtitle="Increase visual contrast for accessibility",
            settings=iface,
            key="high-contrast",
        )
    )
    page.add_group(ui_group)
    appearance_stack.add_named(page, "main")
    appearance_stack.add_named(adv_page, "advanced")
    return appearance_stack


def build_windows_page() -> SettingsPage:
    page = SettingsPage(
        "Windows & Workspaces",
        "Control window placement, tiling, focus behavior, and virtual desktops.",
    )
    wm = safe_settings("org.cinnamon.desktop.wm.preferences")
    muffin = safe_settings("org.cinnamon.muffin")

    behavior = SettingsGroup("Window Behavior")
    behavior.add_row(
        ComboRow(
            "Window Focus Mode",
            [
                ("click", "Click to Focus"),
                ("sloppy", "Sloppy (Follow Pointer)"),
                ("mouse", "Mouse (Strict Follow)"),
            ],
            subtitle="Choose how windows gain keyboard focus",
            settings=wm,
            key="focus-mode",
        )
    )
    behavior.add_row(
        ComboRow(
            "New Window Placement",
            [
                ("automatic", "Automatic"),
                ("center", "Center"),
                ("pointer", "Cursor"),
                ("manual", "Manual"),
            ],
            subtitle="Choose where newly launched windows appear on screen",
            settings=muffin,
            key="placement-mode",
        )
    )
    behavior.add_row(
        SwitchRow(
            "Attach Modal Dialogs",
            subtitle="Keep dialogs attached to their parent window",
            settings=muffin,
            key="attach-modal-dialogs",
        )
    )
    behavior.add_row(
        SwitchRow(
            "Edge Tiling",
            subtitle="Snap windows to screen edges and corners when dragged",
            settings=muffin,
            key="edge-tiling",
        )
    )
    behavior.add_row(
        SwitchRow(
            "Auto-Maximize Large Windows",
            subtitle="Automatically maximize windows that nearly fill the screen",
            settings=muffin,
            key="auto-maximize",
        )
    )
    behavior.add_row(
        SwitchRow(
            "Raise on Click",
            subtitle="Bring a window to the front when clicking inside it",
            settings=wm,
            key="raise-on-click",
        )
    )
    page.add_group(behavior)

    workspaces = SettingsGroup("Workspaces")
    workspaces.add_row(
        SpinRow(
            "Number of Workspaces",
            subtitle="Total virtual desktops available",
            min_val=1,
            max_val=12,
            step=1,
            settings=wm,
            key="num-workspaces",
        )
    )
    workspaces.add_row(
        SwitchRow(
            "Dynamic Workspaces",
            subtitle="Automatically add or remove workspaces as needed",
            settings=muffin,
            key="dynamic-workspaces",
        )
    )
    workspaces.add_row(
        SwitchRow(
            "Wrap Around Workspaces",
            subtitle="Cycle from the last workspace back to the first",
            settings=muffin,
            key="workspace-cycle",
        )
    )
    page.add_group(workspaces)

    # --- Hot Corners (org.cinnamon -> hotcorner-layout) ---
    cinn_core = safe_settings("org.cinnamon")
    hc_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    hc_lbl = Gtk.Label(label="Hot Corners")
    hc_lbl.set_xalign(0)
    hc_lbl.get_style_context().add_class("group-title")
    hc_section.pack_start(hc_lbl, False, False, 0)

    hc_desc = Gtk.Label(
        label="Trigger actions by moving your mouse pointer into a corner of the screen."
    )
    hc_desc.set_xalign(0)
    hc_desc.set_line_wrap(True)
    hc_desc.get_style_context().add_class("group-description")
    hc_section.pack_start(hc_desc, False, False, 0)

    hc_grid = Gtk.Grid()
    hc_grid.set_row_spacing(12)
    hc_grid.set_column_spacing(12)
    hc_grid.set_column_homogeneous(True)

    HC_ACTIONS = [
        ("expo", "Show all workspaces"),
        ("scale", "Show all windows"),
        ("desktop", "Show the desktop"),
        ("custom", "Run a command"),
    ]
    HC_CORNERS = [
        (0, "Top-Left", 0, 0),
        (1, "Top-Right", 1, 0),
        (2, "Bottom-Left", 0, 1),
        (3, "Bottom-Right", 1, 1),
    ]

    hc_updating = {"flag": False}
    hc_widgets: list[dict] = []

    def _read_hc_layout() -> list[tuple[str, bool, int]]:
        raw = list(cinn_core.get_strv("hotcorner-layout")) if cinn_core is not None else []
        while len(raw) < 4:
            raw.append("expo:false:0")
        parsed: list[tuple[str, bool, int]] = []
        for item in raw[:4]:
            parts = item.rsplit(":", 2)
            if len(parts) == 3:
                func, en, delay = parts
                try:
                    delay_int = int(delay)
                except ValueError:
                    delay_int = 0
                parsed.append((func, en == "true", delay_int))
            else:
                parsed.append(("expo", False, 0))
        return parsed

    def _write_hc_layout() -> None:
        if hc_updating["flag"] or cinn_core is None:
            return
        out: list[str] = []
        for w in hc_widgets:
            aid = w["combo"].get_active_id() or "expo"
            func = w["cmd"].get_text() if aid == "custom" else aid
            en = "true" if w["switch"].get_active() else "false"
            delay = str(int(w["delay"].get_value()))
            out.append(f"{func}:{en}:{delay}")
        cinn_core.set_strv("hotcorner-layout", out)

    def _sync_hc_ui(*_a) -> None:
        hc_updating["flag"] = True
        try:
            items = _read_hc_layout()
            for idx, w in enumerate(hc_widgets):
                func, enabled, delay = items[idx]
                w["switch"].set_active(enabled)
                if func in ("expo", "scale", "desktop"):
                    w["combo"].set_active_id(func)
                    w["cmd"].set_visible(False)
                else:
                    w["combo"].set_active_id("custom")
                    if w["cmd"].get_text() != func:
                        w["cmd"].set_text(func)
                    w["cmd"].set_visible(True)
                w["delay"].set_value(delay)
                w["combo"].set_sensitive(enabled)
                w["cmd"].set_sensitive(enabled)
                w["delay"].set_sensitive(enabled)
        finally:
            hc_updating["flag"] = False

    for idx, corner_name, col, row_idx in HC_CORNERS:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("theme-grid-card")

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        clbl = Gtk.Label(label=corner_name)
        clbl.set_xalign(0)
        clbl.get_style_context().add_class("row-title")
        sw = Gtk.Switch()
        sw.set_valign(Gtk.Align.CENTER)
        top_bar.pack_start(clbl, True, True, 0)
        top_bar.pack_end(sw, False, False, 0)
        card.pack_start(top_bar, False, False, 0)

        combo = Gtk.ComboBoxText()
        for aid, albl in HC_ACTIONS:
            combo.append(aid, albl)
        card.pack_start(combo, False, False, 0)

        cmd_entry = Gtk.Entry()
        cmd_entry.set_placeholder_text("Type a command…")
        cmd_entry.set_no_show_all(True)
        card.pack_start(cmd_entry, False, False, 0)

        delay_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dlbl = Gtk.Label(label="Hover delay (ms)")
        dlbl.set_xalign(0)
        dlbl.get_style_context().add_class("row-subtitle")
        delay_spin = Gtk.SpinButton(
            adjustment=Gtk.Adjustment(value=0, lower=0, upper=1000, step_increment=50),
            digits=0,
        )
        delay_box.pack_start(dlbl, True, True, 0)
        delay_box.pack_end(delay_spin, False, False, 0)
        card.pack_start(delay_box, False, False, 0)

        w_info = {"switch": sw, "combo": combo, "cmd": cmd_entry, "delay": delay_spin}
        hc_widgets.append(w_info)

        def _on_corner_changed(_widget, *_args, info=w_info) -> None:
            if hc_updating["flag"]:
                return
            en = info["switch"].get_active()
            is_custom = info["combo"].get_active_id() == "custom"
            info["cmd"].set_visible(is_custom)
            info["combo"].set_sensitive(en)
            info["cmd"].set_sensitive(en)
            info["delay"].set_sensitive(en)
            _write_hc_layout()

        sw.connect("notify::active", _on_corner_changed)
        combo.connect("changed", _on_corner_changed)
        cmd_entry.connect("changed", _on_corner_changed)
        delay_spin.connect("value-changed", _on_corner_changed)

        hc_grid.attach(card, col, row_idx, 1, 1)

    if cinn_core is not None:
        cinn_core.connect("changed::hotcorner-layout", _sync_hc_ui)
    _sync_hc_ui()

    hc_section.pack_start(hc_grid, False, False, 0)
    page.add_group(hc_section)
    return page


def build_notifications_page() -> SettingsPage:
    page = SettingsPage(
        "Notifications",
        "Manage how desktop alerts appear and behave.",
    )
    notif = safe_settings("org.cinnamon.desktop.notifications")

    group = SettingsGroup("Display & Behavior")
    group.add_row(
        SwitchRow(
            "Show Notifications",
            subtitle="Allow applications and the system to show pop-up alerts",
            settings=notif,
            key="display-notifications",
        )
    )
    group.add_row(
        SwitchRow(
            "Show at Bottom of Screen",
            subtitle="Display notification banners near the bottom edge",
            settings=notif,
            key="bottom-notifications",
        )
    )
    group.add_row(
        SwitchRow(
            "Show During Fullscreen",
            subtitle="Allow notifications to appear over fullscreen apps",
            settings=notif,
            key="fullscreen-notifications",
        )
    )
    group.add_row(
        SwitchRow(
            "Fade on Mouseover",
            subtitle="Make notifications semi-transparent when hovering over them",
            settings=notif,
            key="fade-on-mouseover",
        )
    )
    group.add_row(
        SpinRow(
            "Notification Duration (seconds)",
            subtitle="How long banners remain visible before dismissing",
            min_val=1,
            max_val=30,
            step=1,
            settings=notif,
            key="notification-duration",
        )
    )
    page.add_group(group)
    return page


def build_privacy_page() -> SettingsPage:
    page = SettingsPage(
        "Privacy",
        "Control recent file history and automatic cleanup of old files.",
    )
    privacy = safe_settings("org.cinnamon.desktop.privacy")

    history = SettingsGroup("File History")
    history.add_row(
        SwitchRow(
            "Remember Recently Accessed Files",
            subtitle="Track recently opened documents for quick access",
            settings=privacy,
            key="remember-recent-files",
        )
    )
    page.add_group(history)

    cleanup = SettingsGroup("Automatic Cleanup")
    cleanup.add_row(
        SwitchRow(
            "Automatically Delete Old Trash Files",
            subtitle="Remove items from the Trash after the configured age",
            settings=privacy,
            key="remove-old-trash-files",
        )
    )
    cleanup.add_row(
        SwitchRow(
            "Automatically Delete Temporary Files",
            subtitle="Clean up old temporary files automatically",
            settings=privacy,
            key="remove-old-temp-files",
        )
    )
    cleanup.add_row(
        SpinRow(
            "Delete Files Older Than (days)",
            subtitle="Age threshold for automatic trash and temp cleanup",
            min_val=1,
            max_val=365,
            step=1,
            settings=privacy,
            key="old-files-age",
        )
    )
    page.add_group(cleanup)

    # --- Internet Connectivity Check (via NetworkManager / libnm) ---
    nm_client = None
    try:
        gi.require_version("NM", "1.0")
        from gi.repository import NM  # type: ignore[attr-defined]

        client = NM.Client.new(None)
        if client is not None and hasattr(client, "connectivity_check_get_available"):
            if client.connectivity_check_get_available():
                nm_client = client
    except Exception:
        nm_client = None

    if nm_client is not None:
        conn_group = SettingsGroup("Internet Connectivity")
        conn_row = SwitchRow(
            "Check Connectivity",
            subtitle=(
                "Check that network connections can reach the Internet. "
                "This makes it possible to detect captive portals, but also generates periodic network traffic."
            ),
        )
        conn_updating = {"flag": False}
        conn_row.switch.set_active(bool(nm_client.connectivity_check_get_enabled()))

        def _on_conn_toggled(sw: Gtk.Switch, _p) -> None:
            if conn_updating["flag"]:
                return
            try:
                nm_client.connectivity_check_set_enabled(sw.get_active())
            except Exception:
                pass

        def _on_conn_external(client, _p) -> None:
            val = bool(client.connectivity_check_get_enabled())
            if conn_row.switch.get_active() != val:
                conn_updating["flag"] = True
                conn_row.switch.set_active(val)
                conn_updating["flag"] = False

        conn_row.switch.connect("notify::active", _on_conn_toggled)
        try:
            nm_client.connect("notify::connectivity-check-enabled", _on_conn_external)
        except Exception:
            pass

        # Keep nm_client alive for the lifetime of the page
        page._nm_client = nm_client  # type: ignore[attr-defined]
        conn_group.add_row(conn_row)
        page.add_group(conn_group)

    return page


def _build_timezone_index() -> dict[str, list[tuple[str, str]]]:
    """Return {region: [(tz_id, city_label), ...]} for standard IANA timezones."""
    skip_prefixes = {"Etc", "SystemV", "US", "Canada", "Mexico", "Brazil", "Chile", "posix", "right"}
    regions: dict[str, list[tuple[str, str]]] = {}
    for tz in sorted(zoneinfo.available_timezones()):
        if "/" not in tz:
            continue
        region, city = tz.split("/", 1)
        if region in skip_prefixes:
            continue
        regions.setdefault(region, []).append((tz, city.replace("_", " ")))
    return regions


def build_clock_page() -> SettingsPage:
    page = SettingsPage(
        "Date & Time",
        "Set your time zone, network time synchronization, date, time, and clock format.",
    )
    iface = safe_settings("org.cinnamon.desktop.interface")
    gnome_iface = safe_settings("org.gnome.desktop.interface")

    # Connect to systemd-timedated over system D-Bus
    timedate_proxy: Gio.DBusProxy | None = None
    try:
        timedate_proxy = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SYSTEM,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.freedesktop.timedate1",
            "/org/freedesktop/timedate1",
            "org.freedesktop.timedate1",
            None,
        )
    except Exception:
        timedate_proxy = None

    def _get_current_tz() -> str:
        if timedate_proxy is not None:
            prop = timedate_proxy.get_cached_property("Timezone")
            if prop is not None:
                return prop.get_string()
        return "UTC"

    def _get_ntp_state() -> tuple[bool, bool]:
        if timedate_proxy is not None:
            can_ntp = timedate_proxy.get_cached_property("CanNTP")
            ntp = timedate_proxy.get_cached_property("NTP")
            return (
                bool(can_ntp.get_boolean()) if can_ntp is not None else False,
                bool(ntp.get_boolean()) if ntp is not None else False,
            )
        return False, False

    def _set_timezone_async(tz_name: str) -> None:
        if timedate_proxy is None or not tz_name:
            return
        timedate_proxy.call(
            "SetTimezone",
            GLib.Variant("(sb)", (tz_name, True)),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )

    def _set_ntp_async(enabled: bool) -> None:
        if timedate_proxy is None:
            return
        timedate_proxy.call(
            "SetNTP",
            GLib.Variant("(bb)", (enabled, True)),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )

    def _set_time_async(epoch_seconds: int) -> None:
        if timedate_proxy is None:
            return
        timedate_proxy.call(
            "SetTime",
            GLib.Variant("(xbb)", (int(epoch_seconds) * 1_000_000, False, True)),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )

    # --- Time Zone section (Interactive Map + Region/City) ---
    tz_group = SettingsGroup("Time Zone")
    tz_regions = _build_timezone_index()
    updating_tz = {"flag": False}

    tz_map = None
    try:
        gi.require_version("TimezoneMap", "1.0")
        from gi.repository import TimezoneMap  # type: ignore[import-untyped]

        tz_map = TimezoneMap.TimezoneMap.new()
        tz_map.set_size_request(-1, 240)
        map_row = Gtk.ListBoxRow()
        map_row.set_activatable(False)
        map_row.add(tz_map)
        tz_group.add_row(map_row)
    except Exception:
        tz_map = None

    region_combo = Gtk.ComboBoxText()
    city_combo = Gtk.ComboBoxText()
    for reg in sorted(tz_regions.keys()):
        region_combo.append(reg, reg)

    def _populate_cities(region: str, select_tz: str | None = None) -> None:
        city_combo.remove_all()
        for tz_id, city_lbl in tz_regions.get(region, []):
            city_combo.append(tz_id, city_lbl)
        if select_tz:
            city_combo.set_active_id(select_tz)
        elif tz_regions.get(region):
            city_combo.set_active(0)

    def _sync_tz_ui(tz_name: str) -> None:
        updating_tz["flag"] = True
        try:
            if tz_map is not None and tz_name:
                tz_map.set_timezone(tz_name)
            if "/" in tz_name:
                reg = tz_name.split("/", 1)[0]
                if reg in tz_regions:
                    region_combo.set_active_id(reg)
                    _populate_cities(reg, select_tz=tz_name)
        finally:
            updating_tz["flag"] = False

    def _on_region_changed(cb: Gtk.ComboBoxText) -> None:
        if updating_tz["flag"]:
            return
        reg = cb.get_active_id()
        if not reg:
            return
        updating_tz["flag"] = True
        _populate_cities(reg)
        updating_tz["flag"] = False
        tz_id = city_combo.get_active_id()
        if tz_id:
            if tz_map is not None:
                tz_map.set_timezone(tz_id)
            _set_timezone_async(tz_id)

    def _on_city_changed(cb: Gtk.ComboBoxText) -> None:
        if updating_tz["flag"]:
            return
        tz_id = cb.get_active_id()
        if tz_id:
            if tz_map is not None:
                tz_map.set_timezone(tz_id)
            _set_timezone_async(tz_id)

    if tz_map is not None:
        def _on_map_location_changed(_m, location) -> None:
            if updating_tz["flag"] or location is None:
                return
            zone = location.get_property("zone")
            if zone:
                _sync_tz_ui(zone)
                _set_timezone_async(zone)

        tz_map.connect("location-changed", _on_map_location_changed)

    region_combo.connect("changed", _on_region_changed)
    city_combo.connect("changed", _on_city_changed)

    def _make_combo_row(title: str, subtitle: str, combo: Gtk.ComboBoxText) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hbox.set_valign(Gtk.Align.CENTER)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tl = Gtk.Label(label=title)
        tl.set_xalign(0)
        tl.get_style_context().add_class("row-title")
        sl = Gtk.Label(label=subtitle)
        sl.set_xalign(0)
        sl.get_style_context().add_class("row-subtitle")
        tbox.pack_start(tl, False, False, 0)
        tbox.pack_start(sl, False, False, 0)
        hbox.pack_start(tbox, True, True, 0)
        combo.set_valign(Gtk.Align.CENTER)
        hbox.pack_end(combo, False, False, 0)
        row.add(hbox)
        return row

    tz_group.add_row(_make_combo_row("Region", "Geographic region", region_combo))
    tz_group.add_row(_make_combo_row("City", "Closest city in your time zone", city_combo))
    _sync_tz_ui(_get_current_tz())
    page.add_group(tz_group)

    # --- Date & Time (Network Time + Manual Date/Time) ---
    dt_group = SettingsGroup("Date & Time")
    can_ntp, ntp_on = _get_ntp_state()
    updating_ntp = {"flag": False}

    ntp_row = Gtk.ListBoxRow()
    ntp_row.set_activatable(False)
    ntp_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    ntp_tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    ntp_tl = Gtk.Label(label="Network Time")
    ntp_tl.set_xalign(0)
    ntp_tl.get_style_context().add_class("row-title")
    ntp_sl = Gtk.Label(label="Automatically synchronize date and time over the internet")
    ntp_sl.set_xalign(0)
    ntp_sl.get_style_context().add_class("row-subtitle")
    ntp_tbox.pack_start(ntp_tl, False, False, 0)
    ntp_tbox.pack_start(ntp_sl, False, False, 0)
    ntp_hbox.pack_start(ntp_tbox, True, True, 0)
    ntp_switch = Gtk.Switch()
    ntp_switch.set_valign(Gtk.Align.CENTER)
    ntp_switch.set_active(ntp_on)
    ntp_switch.set_sensitive(can_ntp and timedate_proxy is not None)
    ntp_hbox.pack_end(ntp_switch, False, False, 0)
    ntp_row.add(ntp_hbox)
    dt_group.add_row(ntp_row)

    # Manual Date row with Calendar popover
    now = datetime.datetime.now()
    selected_date = {"year": now.year, "month": now.month, "day": now.day}

    date_row = Gtk.ListBoxRow()
    date_row.set_activatable(False)
    date_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    date_tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    date_tl = Gtk.Label(label="Date")
    date_tl.set_xalign(0)
    date_tl.get_style_context().add_class("row-title")
    date_sl = Gtk.Label(label="Set the system date manually when Network Time is off")
    date_sl.set_xalign(0)
    date_sl.get_style_context().add_class("row-subtitle")
    date_tbox.pack_start(date_tl, False, False, 0)
    date_tbox.pack_start(date_sl, False, False, 0)
    date_hbox.pack_start(date_tbox, True, True, 0)

    date_btn = Gtk.Button(label=now.strftime("%B %d, %Y"))
    date_btn.set_valign(Gtk.Align.CENTER)
    date_btn.get_style_context().add_class("pill-button")
    date_hbox.pack_end(date_btn, False, False, 0)
    date_row.add(date_hbox)
    dt_group.add_row(date_row)

    cal_popover = Gtk.Popover.new(date_btn)
    cal = Gtk.Calendar()
    cal.select_month(now.month - 1, now.year)
    cal.select_day(now.day)
    cal.set_margin_top(8)
    cal.set_margin_bottom(8)
    cal.set_margin_start(8)
    cal.set_margin_end(8)
    cal.show()
    cal_popover.add(cal)
    date_btn.connect("clicked", lambda _b: cal_popover.popup())

    # Manual Time row (Hour : Minute + Apply)
    time_row = Gtk.ListBoxRow()
    time_row.set_activatable(False)
    time_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    time_tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    time_tl = Gtk.Label(label="Time")
    time_tl.set_xalign(0)
    time_tl.get_style_context().add_class("row-title")
    time_sl = Gtk.Label(label="Set the system time manually when Network Time is off")
    time_sl.set_xalign(0)
    time_sl.get_style_context().add_class("row-subtitle")
    time_tbox.pack_start(time_tl, False, False, 0)
    time_tbox.pack_start(time_sl, False, False, 0)
    time_hbox.pack_start(time_tbox, True, True, 0)

    time_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    time_controls.set_valign(Gtk.Align.CENTER)
    hour_spin = Gtk.SpinButton(
        adjustment=Gtk.Adjustment(value=now.hour, lower=0, upper=23, step_increment=1),
        digits=0,
    )
    hour_spin.set_wrap(True)
    min_spin = Gtk.SpinButton(
        adjustment=Gtk.Adjustment(value=now.minute, lower=0, upper=59, step_increment=1),
        digits=0,
    )
    min_spin.set_wrap(True)
    apply_time_btn = Gtk.Button(label="Set")
    apply_time_btn.get_style_context().add_class("pill-button")
    time_controls.pack_start(hour_spin, False, False, 0)
    time_controls.pack_start(Gtk.Label(label=":"), False, False, 0)
    time_controls.pack_start(min_spin, False, False, 0)
    time_controls.pack_start(apply_time_btn, False, False, 4)
    time_hbox.pack_end(time_controls, False, False, 0)
    time_row.add(time_hbox)
    dt_group.add_row(time_row)

    def _apply_manual_datetime() -> None:
        try:
            dt = datetime.datetime(
                selected_date["year"],
                selected_date["month"],
                selected_date["day"],
                int(hour_spin.get_value()),
                int(min_spin.get_value()),
                0,
            )
            _set_time_async(int(dt.timestamp()))
        except ValueError:
            pass

    def _on_cal_day_selected(_c: Gtk.Calendar) -> None:
        y, m, d = cal.get_date()
        selected_date["year"] = y
        selected_date["month"] = m + 1
        selected_date["day"] = d
        try:
            date_btn.set_label(datetime.date(y, m + 1, d).strftime("%B %d, %Y"))
        except ValueError:
            pass
        if not ntp_switch.get_active():
            _apply_manual_datetime()

    cal.connect("day-selected-double-click", lambda _c: cal_popover.popdown())
    cal.connect("day-selected", _on_cal_day_selected)
    apply_time_btn.connect("clicked", lambda _b: _apply_manual_datetime())

    def _sync_manual_sensitivity() -> None:
        manual = not ntp_switch.get_active() and timedate_proxy is not None
        date_row.set_sensitive(manual)
        time_row.set_sensitive(manual)

    def _on_ntp_toggled(sw: Gtk.Switch, _pspec) -> None:
        if updating_ntp["flag"]:
            return
        _set_ntp_async(sw.get_active())
        _sync_manual_sensitivity()

    ntp_switch.connect("notify::active", _on_ntp_toggled)
    _sync_manual_sensitivity()

    if timedate_proxy is not None:
        def _on_timedate_props(_proxy, changed_props, _invalidated) -> None:
            unpacked = changed_props.unpack()
            if "Timezone" in unpacked:
                _sync_tz_ui(unpacked["Timezone"])
            if "NTP" in unpacked:
                updating_ntp["flag"] = True
                ntp_switch.set_active(bool(unpacked["NTP"]))
                updating_ntp["flag"] = False
                _sync_manual_sensitivity()

        timedate_proxy.connect("g-properties-changed", _on_timedate_props)

    page.add_group(dt_group)

    # --- Format section ---
    fmt_group = SettingsGroup("Format")
    use_24h_row = SwitchRow(
        "Use 24-Hour Clock",
        subtitle="Display time in 24-hour format instead of AM/PM",
        settings=iface,
        key="clock-use-24h",
    )
    fmt_group.add_row(use_24h_row)

    # Keep org.gnome.desktop.interface clock-format in sync just like cs_calendar.py
    if iface is not None and gnome_iface is not None:
        def _sync_gnome_24h(*_a) -> None:
            gnome_iface.set_string("clock-format", "24h" if iface.get_boolean("clock-use-24h") else "12h")

        iface.connect("changed::clock-use-24h", _sync_gnome_24h)

    fmt_group.add_row(
        SwitchRow(
            "Display the Date",
            subtitle="Include the date alongside the time in the panel",
            settings=iface,
            key="clock-show-date",
        )
    )
    fmt_group.add_row(
        SwitchRow(
            "Display Seconds",
            subtitle="Show seconds in the panel clock",
            settings=iface,
            key="clock-show-seconds",
        )
    )

    # First day of week (int GSettings key: 7=Locale default, 0=Sunday, 1=Monday)
    fdow_combo = Gtk.ComboBoxText()
    for val, lbl in [("7", "Use locale default"), ("0", "Sunday"), ("1", "Monday")]:
        fdow_combo.append(val, lbl)
    if iface is not None:
        fdow_combo.set_active_id(str(iface.get_int("first-day-of-week")))
        updating_fdow = {"flag": False}

        def _on_fdow_changed(cb: Gtk.ComboBoxText) -> None:
            if updating_fdow["flag"]:
                return
            v = cb.get_active_id()
            if v is not None:
                iface.set_int("first-day-of-week", int(v))

        def _on_fdow_external(s, k) -> None:
            updating_fdow["flag"] = True
            fdow_combo.set_active_id(str(s.get_int(k)))
            updating_fdow["flag"] = False

        fdow_combo.connect("changed", _on_fdow_changed)
        iface.connect("changed::first-day-of-week", _on_fdow_external)
    else:
        fdow_combo.set_sensitive(False)

    fmt_group.add_row(
        _make_combo_row(
            "First Day of Week",
            "Choose which day starts the week in the calendar",
            fdow_combo,
        )
    )
    page.add_group(fmt_group)
    return page


def build_accessibility_page() -> SettingsPage:
    page = SettingsPage(
        "Accessibility",
        "Configure visual aids, desktop zoom, on-screen keyboard, typing assistance, and pointer options.",
    )
    iface = safe_settings("org.cinnamon.desktop.interface")
    wm = safe_settings("org.cinnamon.desktop.wm.preferences")
    a11y_apps = safe_settings("org.cinnamon.desktop.a11y.applications")
    mag = safe_settings("org.cinnamon.desktop.a11y.magnifier")
    a11y_kbd = safe_settings("org.cinnamon.desktop.a11y.keyboard")
    a11y_mouse = safe_settings("org.cinnamon.desktop.a11y.mouse")
    cinn_kbd = safe_settings("org.cinnamon.keyboard")

    tabs_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    tabs_bar.set_halign(Gtk.Align.START)

    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(140)

    def _bind_sensitivity(master_switch: Gtk.Switch, dep_rows: list[Gtk.Widget]) -> None:
        def _sync(*_a) -> None:
            on = master_switch.get_active()
            for r in dep_rows:
                r.set_sensitive(on)

        master_switch.connect("notify::active", _sync)
        _sync()

    # --- 1. Visual tab ---
    visual_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    aids_group = SettingsGroup("Visual Aids")
    aids_group.add_row(
        SwitchRow(
            "High Contrast",
            subtitle="Increase visual contrast across the interface",
            settings=iface,
            key="high-contrast",
        )
    )
    aids_group.add_row(
        ScaleRow(
            "Text Scaling Factor",
            subtitle="Scale interface fonts for easier reading",
            min_val=0.75,
            max_val=2.0,
            step=0.05,
            digits=2,
            settings=iface,
            key="text-scaling-factor",
        )
    )
    aids_group.add_row(
        SwitchRow(
            "Screen Reader",
            subtitle="Read on-screen text and UI elements aloud (Orca)",
            settings=a11y_apps,
            key="screen-reader-enabled",
        )
    )
    visual_box.pack_start(aids_group, False, False, 0)

    zoom_group = SettingsGroup("Desktop Zoom")
    zoom_master = SwitchRow(
        "Enable Zoom",
        subtitle="Magnify the desktop screen",
        settings=a11y_apps,
        key="screen-magnifier-enabled",
    )
    zoom_group.add_row(zoom_master)
    zoom_deps = [
        SpinRow(
            "Magnification",
            subtitle="Zoom factor (1.0× to 15.0×)",
            min_val=1.0,
            max_val=15.0,
            step=0.5,
            digits=1,
            settings=mag,
            key="mag-factor",
        ),
        ComboRow(
            "Mouse Wheel Modifier",
            [
                ("", "Disabled"),
                ("<Alt>", "Alt"),
                ("<Super>", "Super"),
                ("<Control>", "Ctrl"),
            ],
            subtitle="Hold this key while scrolling to zoom in or out",
            settings=wm,
            key="mouse-button-zoom-modifier",
        ),
        SwitchRow(
            "Scroll at Screen Edges",
            subtitle="Pan the zoomed view when the pointer reaches screen edges",
            settings=mag,
            key="scroll-at-edges",
        ),
        ComboRow(
            "Mouse Tracking Mode",
            [
                ("centered", "Centered"),
                ("proportional", "Proportional"),
                ("push", "Push"),
                ("none", "None"),
            ],
            settings=mag,
            key="mouse-tracking",
        ),
        SwitchRow(
            "Lens Mode",
            subtitle="Show zoom in a floating lens around the pointer",
            settings=mag,
            key="lens-mode",
        ),
        ComboRow(
            "Lens Shape",
            [
                ("horizontal", "Horizontal"),
                ("vertical", "Vertical"),
                ("both", "Square"),
            ],
            settings=mag,
            key="lens-shape",
        ),
        ComboRow(
            "Screen Position",
            [
                ("full-screen", "Full Screen"),
                ("top-half", "Top Half"),
                ("bottom-half", "Bottom Half"),
                ("left-half", "Left Half"),
                ("right-half", "Right Half"),
            ],
            settings=mag,
            key="screen-position",
        ),
    ]
    for r in zoom_deps:
        zoom_group.add_row(r)
    _bind_sensitivity(zoom_master.switch, zoom_deps)
    visual_box.pack_start(zoom_group, False, False, 0)

    # --- 2. Keyboard tab ---
    kbd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    vkbd_group = SettingsGroup("Virtual Keyboard")
    vkbd_master = SwitchRow(
        "Enable On-Screen Keyboard",
        subtitle="Show a virtual keyboard for typing with a pointer or touchscreen",
        settings=a11y_apps,
        key="screen-keyboard-enabled",
    )
    vkbd_group.add_row(vkbd_master)
    vkbd_deps = [
        ComboRow(
            "Keyboard Position",
            [("top", "Top"), ("bottom", "Bottom")],
            settings=cinn_kbd,
            key="keyboard-position",
        ),
        ComboRow(
            "Activation Mode",
            [("accessible", "Accessible"), ("on-demand", "On Demand")],
            settings=cinn_kbd,
            key="activation-mode",
        ),
    ]
    for r in vkbd_deps:
        vkbd_group.add_row(r)
    _bind_sensitivity(vkbd_master.switch, vkbd_deps)
    kbd_box.pack_start(vkbd_group, False, False, 0)

    ind_group = SettingsGroup("Keyboard Indicators")
    ind_group.add_row(
        SwitchRow(
            "Visual Indicator for Caps and Num Lock",
            subtitle="Show an on-screen pop-up when Caps Lock or Num Lock changes",
            settings=a11y_kbd,
            key="togglekeys-enable-osd",
        )
    )
    ind_group.add_row(
        SwitchRow(
            "Audio Indicator for Caps and Num Lock",
            subtitle="Play a sound when Caps Lock or Num Lock is toggled",
            settings=a11y_kbd,
            key="togglekeys-enable-beep",
        )
    )
    kbd_box.pack_start(ind_group, False, False, 0)

    fb_group = SettingsGroup("Event Feedback")
    vis_bell = SwitchRow(
        "Enable Visual Alerts",
        subtitle="Flash the screen or window when an alert sound occurs",
        settings=wm,
        key="visual-bell",
    )
    vis_bell_type = ComboRow(
        "Visual Style",
        [
            ("fullscreen-flash", "Flash Entire Screen"),
            ("frame-flash", "Flash Active Window"),
        ],
        settings=wm,
        key="visual-bell-type",
    )
    fb_group.add_row(vis_bell)
    fb_group.add_row(vis_bell_type)
    _bind_sensitivity(vis_bell.switch, [vis_bell_type])
    fb_group.add_row(
        SwitchRow(
            "Enable Audio Alerts",
            subtitle="Play system alert sounds",
            settings=wm,
            key="audible-bell",
        )
    )
    kbd_box.pack_start(fb_group, False, False, 0)

    # --- 3. Typing Assistance tab ---
    typing_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    sticky_group = SettingsGroup("Sticky Keys")
    sticky_master = SwitchRow(
        "Enable Sticky Keys",
        subtitle="Treat a sequence of modifier keys as a key combination",
        settings=a11y_kbd,
        key="stickykeys-enable",
    )
    sticky_deps = [
        SwitchRow(
            "Disable When Two Modifiers Are Pressed Together",
            settings=a11y_kbd,
            key="stickykeys-two-key-off",
        ),
        SwitchRow(
            "Alert When a Modifier Key Is Pressed",
            settings=a11y_kbd,
            key="stickykeys-modifier-beep",
        ),
    ]
    sticky_group.add_row(sticky_master)
    for r in sticky_deps:
        sticky_group.add_row(r)
    _bind_sensitivity(sticky_master.switch, sticky_deps)
    typing_box.pack_start(sticky_group, False, False, 0)

    slow_group = SettingsGroup("Slow Keys")
    slow_master = SwitchRow(
        "Enable Slow Keys",
        subtitle="Put a delay between when a key is pressed and when it is accepted",
        settings=a11y_kbd,
        key="slowkeys-enable",
    )
    slow_deps = [
        SwitchRow("Alert When a Key Is Pressed", settings=a11y_kbd, key="slowkeys-beep-press"),
        SwitchRow("Alert When a Key Is Accepted", settings=a11y_kbd, key="slowkeys-beep-accept"),
        SwitchRow("Alert When a Key Is Rejected", settings=a11y_kbd, key="slowkeys-beep-reject"),
        SpinRow(
            "Acceptance Delay (ms)",
            min_val=0,
            max_val=500,
            step=25,
            settings=a11y_kbd,
            key="slowkeys-delay",
        ),
    ]
    slow_group.add_row(slow_master)
    for r in slow_deps:
        slow_group.add_row(r)
    _bind_sensitivity(slow_master.switch, slow_deps)
    typing_box.pack_start(slow_group, False, False, 0)

    bounce_group = SettingsGroup("Bounce Keys")
    bounce_master = SwitchRow(
        "Enable Bounce Keys",
        subtitle="Ignore fast duplicate keypresses",
        settings=a11y_kbd,
        key="bouncekeys-enable",
    )
    bounce_deps = [
        SwitchRow("Alert When a Key Is Rejected", settings=a11y_kbd, key="bouncekeys-beep-reject"),
        SpinRow(
            "Acceptance Delay (ms)",
            min_val=0,
            max_val=900,
            step=25,
            settings=a11y_kbd,
            key="bouncekeys-delay",
        ),
    ]
    bounce_group.add_row(bounce_master)
    for r in bounce_deps:
        bounce_group.add_row(r)
    _bind_sensitivity(bounce_master.switch, bounce_deps)
    typing_box.pack_start(bounce_group, False, False, 0)

    # --- 4. Mouse tab ---
    mouse_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    mkeys_group = SettingsGroup("Mouse Keys")
    mkeys_master = SwitchRow(
        "Control Pointer Using the Keypad",
        subtitle="Move the mouse pointer with the numeric keypad",
        settings=a11y_kbd,
        key="mousekeys-enable",
    )
    mkeys_deps = [
        SpinRow("Initial Delay (ms)", min_val=10, max_val=2000, step=50, settings=a11y_kbd, key="mousekeys-init-delay"),
        SpinRow("Acceleration Time (ms)", min_val=10, max_val=2000, step=50, settings=a11y_kbd, key="mousekeys-accel-time"),
        SpinRow("Maximum Speed", min_val=1, max_val=500, step=10, settings=a11y_kbd, key="mousekeys-max-speed"),
    ]
    mkeys_group.add_row(mkeys_master)
    for r in mkeys_deps:
        mkeys_group.add_row(r)
    _bind_sensitivity(mkeys_master.switch, mkeys_deps)
    mouse_box.pack_start(mkeys_group, False, False, 0)

    sec_group = SettingsGroup("Simulated Secondary Click")
    sec_master = SwitchRow(
        "Trigger Secondary Click by Holding Primary Button",
        subtitle="Press and hold the left mouse button to right-click",
        settings=a11y_mouse,
        key="secondary-click-enabled",
    )
    sec_delay = ScaleRow(
        "Acceptance Delay (seconds)",
        min_val=0.5,
        max_val=3.0,
        step=0.1,
        digits=1,
        settings=a11y_mouse,
        key="secondary-click-time",
    )
    sec_group.add_row(sec_master)
    sec_group.add_row(sec_delay)
    _bind_sensitivity(sec_master.switch, [sec_delay])
    mouse_box.pack_start(sec_group, False, False, 0)

    dwell_group = SettingsGroup("Hover Click")
    dwell_master = SwitchRow(
        "Trigger Click When Pointer Hovers",
        subtitle="Automatically click when the pointer stops moving",
        settings=a11y_mouse,
        key="dwell-click-enabled",
    )
    dwell_deps = [
        ScaleRow("Delay (seconds)", min_val=0.2, max_val=3.0, step=0.1, digits=1, settings=a11y_mouse, key="dwell-time"),
        SpinRow("Motion Threshold (px)", min_val=0, max_val=30, step=1, settings=a11y_mouse, key="dwell-threshold"),
    ]
    dwell_group.add_row(dwell_master)
    for r in dwell_deps:
        dwell_group.add_row(r)
    _bind_sensitivity(dwell_master.switch, dwell_deps)
    mouse_box.pack_start(dwell_group, False, False, 0)

    # Wire tabs
    tab_defs = [
        ("visual", "Visual", visual_box),
        ("keyboard", "Keyboard", kbd_box),
        ("typing", "Typing Assistance", typing_box),
        ("mouse", "Mouse", mouse_box),
    ]
    first_tab_btn: Gtk.RadioButton | None = None
    for tid, tlabel, twidget in tab_defs:
        sub_stack.add_named(twidget, tid)
        tbtn = Gtk.RadioButton.new_with_label_from_widget(first_tab_btn, tlabel)
        tbtn.set_mode(False)
        tbtn.get_style_context().add_class("family-pill-btn")
        if first_tab_btn is None:
            first_tab_btn = tbtn
            tbtn.set_active(True)
        tbtn.connect(
            "toggled",
            lambda b, name=tid: sub_stack.set_visible_child_name(name) if b.get_active() else None,
        )
        tabs_bar.pack_start(tbtn, False, False, 0)

    page.add_group(tabs_bar)
    page.add_group(sub_stack)
    return page


def build_preferences_page() -> Gtk.Stack:
    pref_stack = Gtk.Stack()
    pref_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
    pref_stack.set_transition_duration(180)

    page = SettingsPage(
        "Preferences",
        "Configure desktop behavior, panel, notifications, gestures, and startup apps.",
    )
    nemo_desktop = safe_settings("org.nemo.desktop")
    muffin = safe_settings("org.cinnamon.muffin")
    session_mgr = safe_settings("org.cinnamon.SessionManager")
    launcher = safe_settings("org.cinnamon.launcher")

    def _bind_sensitivity(master_switch: Gtk.Switch, dep_rows: list[Gtk.Widget]) -> None:
        def _sync(*_a) -> None:
            on = master_switch.get_active()
            for r in dep_rows:
                r.set_sensitive(on)

        master_switch.connect("notify::active", _sync)
        _sync()

    # --- 1. Desktop tab ---
    desktop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    layout_group = SettingsGroup("Desktop Layout")
    layout_group.add_row(
        ComboRow(
            "Monitor Layout",
            [
                ("false::false", "No desktop icons"),
                ("true::false", "Show desktop icons on primary monitor only"),
                ("false::true", "Show desktop icons on non-primary monitor(s) only"),
                ("true::true", "Show desktop icons on all monitors"),
            ],
            subtitle="Choose which monitors display desktop icons",
            settings=nemo_desktop,
            key="desktop-layout",
        )
    )
    layout_group.add_row(
        SwitchRow(
            "Show Icons from Missing Monitors",
            subtitle="Display orphaned desktop icons when a secondary monitor is disconnected",
            settings=nemo_desktop,
            key="show-orphaned-desktop-icons",
        )
    )
    desktop_box.pack_start(layout_group, False, False, 0)

    icons_group = SettingsGroup("Desktop Icons")
    icons_group.add_row(
        SwitchRow(
            "Computer",
            subtitle="Show the Computer icon on the desktop",
            settings=nemo_desktop,
            key="computer-icon-visible",
        )
    )
    icons_group.add_row(
        SwitchRow(
            "Home",
            subtitle="Show your Home folder on the desktop",
            settings=nemo_desktop,
            key="home-icon-visible",
        )
    )
    icons_group.add_row(
        SwitchRow(
            "Trash",
            subtitle="Show the Trash icon on the desktop",
            settings=nemo_desktop,
            key="trash-icon-visible",
        )
    )
    icons_group.add_row(
        SwitchRow(
            "Mounted Volumes",
            subtitle="Show connected drives and removable media on the desktop",
            settings=nemo_desktop,
            key="volumes-visible",
        )
    )
    icons_group.add_row(
        SwitchRow(
            "Network",
            subtitle="Show the Network icon on the desktop",
            settings=nemo_desktop,
            key="network-icon-visible",
        )
    )
    desktop_box.pack_start(icons_group, False, False, 0)

    # --- 2. General tab ---
    general_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    comp_group = SettingsGroup("Compositor Options")
    comp_group.add_row(
        SwitchRow(
            "Disable Compositing for Full-Screen Windows",
            subtitle="Bypass the compositor for fullscreen apps and games to reduce latency",
            settings=muffin,
            key="unredirect-fullscreen-windows",
        )
    )
    general_box.pack_start(comp_group, False, False, 0)

    misc_group = SettingsGroup("Miscellaneous Options")
    quit_timer_row = SwitchRow(
        "Enable Timer When Logging Out or Shutting Down",
        subtitle="Automatically complete logout or shutdown after a countdown",
        settings=session_mgr,
        key="quit-delay-toggle",
    )
    quit_delay_row = SpinRow(
        "Timer Delay (seconds)",
        subtitle="Seconds to wait before automatically logging out or shutting down",
        min_val=0,
        max_val=36000,
        step=5,
        settings=session_mgr,
        key="quit-time-delay",
    )
    misc_group.add_row(quit_timer_row)
    misc_group.add_row(quit_delay_row)
    _bind_sensitivity(quit_timer_row.switch, [quit_delay_row])
    general_box.pack_start(misc_group, False, False, 0)

    mem_group = SettingsGroup("Memory Limit")
    mem_master = SwitchRow(
        "Restart Cinnamon When It Uses Too Much Memory",
        subtitle="Automatically restart the Cinnamon shell if RAM usage exceeds the limit",
        settings=launcher,
        key="memory-limit-enabled",
    )
    mem_deps = [
        SpinRow(
            "Memory Limit (MB)",
            subtitle="Maximum memory before restarting Cinnamon",
            min_val=1024,
            max_val=36000,
            step=100,
            settings=launcher,
            key="memory-limit",
        ),
        SpinRow(
            "Check Frequency (seconds)",
            subtitle="How often to check Cinnamon's memory usage",
            min_val=1,
            max_val=86400,
            step=60,
            settings=launcher,
            key="check-frequency",
        ),
    ]
    mem_group.add_row(mem_master)
    for r in mem_deps:
        mem_group.add_row(r)
    _bind_sensitivity(mem_master.switch, mem_deps)
    general_box.pack_start(mem_group, False, False, 0)

    # --- 3. Gestures tab ---
    gestures = safe_settings("org.cinnamon.gestures")
    gestures_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    GESTURE_ACTIONS = [
        ("", "Disabled", False),
        ("WORKSPACE_NEXT", "Switch to right workspace", True),
        ("WORKSPACE_PREVIOUS", "Switch to left workspace", True),
        ("TOGGLE_EXPO", "(Expo) Show workspace selector", True),
        ("TOGGLE_OVERVIEW", "(Scale) Show window selector", True),
        ("SWITCH_WINDOWS", "Switch windows", True),
        ("MINIMIZE", "Minimize window", True),
        ("MAXIMIZE", "Maximize window", True),
        ("CLOSE", "Close window", False),
        ("WINDOW_WORKSPACE_NEXT", "Move window to right workspace", False),
        ("WINDOW_WORKSPACE_PREVIOUS", "Move window to left workspace", False),
        ("FULLSCREEN", "Make window fullscreen", False),
        ("UNFULLSCREEN", "Exit window fullscreen", False),
        ("PUSH_TILE_UP", "Push tile up", True),
        ("PUSH_TILE_DOWN", "Push tile down", True),
        ("PUSH_TILE_LEFT", "Push tile left", True),
        ("PUSH_TILE_RIGHT", "Push tile right", True),
        ("TOGGLE_DESKTOP", "Show desktop", False),
        ("VOLUME_UP", "Volume up", False),
        ("VOLUME_DOWN", "Volume down", False),
        ("TOGGLE_MUTE", "Volume mute", False),
        ("MEDIA_PLAY_PAUSE", "Toggle Play / Pause", False),
        ("MEDIA_NEXT", "Next track", False),
        ("MEDIA_PREVIOUS", "Previous track", False),
        ("ZOOM_IN", "Zoom desktop in", False),
        ("ZOOM_OUT", "Zoom desktop out", False),
        ("EXEC", "Run a command", False),
    ]
    _allow_follow = {aid for aid, _lbl, can_follow in GESTURE_ACTIONS if can_follow}

    def _parse_gesture_action(raw: str) -> str:
        if not raw:
            return ""
        return raw.split(":", 1)[0]

    def _format_gesture_value(action_id: str, is_tap: bool = False) -> str:
        if not action_id:
            return ""
        if action_id in ("ZOOM_IN", "ZOOM_OUT"):
            return f"{action_id}:50:end"
        phase = "follow" if (not is_tap and action_id in _allow_follow) else "end"
        return f"{action_id}::{phase}"

    def _make_gesture_row(title: str, key: str, is_tap: bool = False) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hbox.set_valign(Gtk.Align.CENTER)
        lbl = Gtk.Label(label=title)
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("row-title")
        hbox.pack_start(lbl, True, True, 0)

        combo = Gtk.ComboBoxText()
        for aid, albl, _cf in GESTURE_ACTIONS:
            if is_tap and aid in ("VOLUME_UP", "VOLUME_DOWN", "ZOOM_IN", "ZOOM_OUT"):
                continue
            combo.append(aid, albl)
        combo.set_valign(Gtk.Align.CENTER)

        if gestures is not None:
            cur_action = _parse_gesture_action(gestures.get_string(key))
            combo.set_active_id(cur_action)
            updating = {"flag": False}

            def _on_changed(cb: Gtk.ComboBoxText) -> None:
                if updating["flag"]:
                    return
                aid = cb.get_active_id()
                if aid is not None:
                    gestures.set_string(key, _format_gesture_value(aid, is_tap=is_tap))

            def _on_external(s, k) -> None:
                updating["flag"] = True
                combo.set_active_id(_parse_gesture_action(s.get_string(k)))
                updating["flag"] = False

            combo.connect("changed", _on_changed)
            gestures.connect(f"changed::{key}", _on_external)
        else:
            combo.set_sensitive(False)

        hbox.pack_end(combo, False, False, 0)
        row.add(hbox)
        return row

    gest_gen_group = SettingsGroup("Gestures")
    gest_master = SwitchRow(
        "Enable Gestures",
        subtitle="Enable touchpad and touchscreen multi-finger gestures",
        settings=gestures,
        key="enabled",
    )
    gest_swipe_thresh = SpinRow(
        "Swipe Activation Threshold (%)",
        subtitle="Distance required to trigger a swipe gesture",
        min_val=20,
        max_val=100,
        step=5,
        settings=gestures,
        key="swipe-percent-threshold",
    )
    gest_pinch_thresh = SpinRow(
        "Pinch Activation Threshold (%)",
        subtitle="Distance required to trigger a pinch gesture",
        min_val=20,
        max_val=100,
        step=5,
        settings=gestures,
        key="pinch-percent-threshold",
    )
    gest_gen_group.add_row(gest_master)
    gest_gen_group.add_row(gest_swipe_thresh)
    gest_gen_group.add_row(gest_pinch_thresh)
    gestures_box.pack_start(gest_gen_group, False, False, 0)

    gest_dep_widgets: list[Gtk.Widget] = [gest_swipe_thresh, gest_pinch_thresh]

    # Sub-tabs for Swipe / Pinch / Tap
    gest_sub_tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    gest_sub_tabs.set_halign(Gtk.Align.START)
    gest_sub_stack = Gtk.Stack()
    gest_sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    gest_sub_stack.set_transition_duration(120)

    # Swipe gestures (3, 4, 5 fingers)
    swipe_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    for fingers in (3, 4, 5):
        grp = SettingsGroup(f"Swipe with {fingers} Fingers")
        for direction, label in [("left", "Left"), ("right", "Right"), ("up", "Up"), ("down", "Down")]:
            grp.add_row(_make_gesture_row(f"Swipe {label}", f"swipe-{direction}-{fingers}"))
        swipe_box.pack_start(grp, False, False, 0)

    # Pinch gestures (2, 3, 4, 5 fingers)
    pinch_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    for fingers in (2, 3, 4, 5):
        grp = SettingsGroup(f"Pinch with {fingers} Fingers")
        grp.add_row(_make_gesture_row("Pinch In", f"pinch-in-{fingers}"))
        grp.add_row(_make_gesture_row("Pinch Out", f"pinch-out-{fingers}"))
        pinch_box.pack_start(grp, False, False, 0)

    # Tap gestures (2, 3, 4, 5 fingers)
    tap_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    tap_grp = SettingsGroup("Touchscreen Taps")
    for fingers in (2, 3, 4, 5):
        tap_grp.add_row(_make_gesture_row(f"Tap with {fingers} Fingers", f"tap-{fingers}", is_tap=True))
    tap_box.pack_start(tap_grp, False, False, 0)

    first_gest_tab: Gtk.RadioButton | None = None
    for gid, glabel, gwidget in [
        ("swipe", "Swipe", swipe_box),
        ("pinch", "Pinch", pinch_box),
        ("tap", "Tap", tap_box),
    ]:
        gest_sub_stack.add_named(gwidget, gid)
        gbtn = Gtk.RadioButton.new_with_label_from_widget(first_gest_tab, glabel)
        gbtn.set_mode(False)
        gbtn.get_style_context().add_class("family-pill-btn")
        if first_gest_tab is None:
            first_gest_tab = gbtn
            gbtn.set_active(True)
        gbtn.connect(
            "toggled",
            lambda b, name=gid: gest_sub_stack.set_visible_child_name(name) if b.get_active() else None,
        )
        gest_sub_tabs.pack_start(gbtn, False, False, 0)

    gest_dep_widgets.extend([gest_sub_tabs, gest_sub_stack])
    _bind_sensitivity(gest_master.switch, gest_dep_widgets)
    gestures_box.pack_start(gest_sub_tabs, False, False, 0)
    gestures_box.pack_start(gest_sub_stack, False, False, 0)

    # --- 4. Language & Input tab ---
    lang_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    iface_lang = safe_settings("org.cinnamon.desktop.interface")

    def _launch_cmd(cmd: list[str]) -> None:
        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _read_locale_summary() -> str:
        vals: dict[str, str] = {}
        locale_file = Path("/etc/default/locale")
        if locale_file.is_file():
            try:
                for line in locale_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        vals[k.strip()] = v.strip().strip('"').strip("'")
            except OSError:
                pass
        lang = vals.get("LANG", "System default")
        region = vals.get("LC_TIME") or vals.get("LC_NUMERIC") or lang
        return f"Language: {lang}  •  Region: {region}"

    lang_group = SettingsGroup("Languages")
    lang_group.add_row(
        ActionRow(
            "Language & Region",
            "Open",
            lambda: _launch_cmd(["mintlocale"]),
            subtitle=_read_locale_summary(),
        )
    )
    lang_box.pack_start(lang_group, False, False, 0)

    im_group = SettingsGroup("Input Method")
    im_group.add_row(
        ActionRow(
            "Input Method Manager",
            "Open",
            lambda: _launch_cmd(["mintlocale-im"]),
            subtitle="Configure Fcitx, IBus, or other input frameworks for non-Latin scripts",
        )
    )
    im_group.add_row(
        SwitchRow(
            "Show Input Method Menu",
            subtitle="Show the Input Methods submenu in text entry context menus",
            settings=iface_lang,
            key="show-input-method-menu",
        )
    )
    im_group.add_row(
        SwitchRow(
            "Show Unicode Control Characters Menu",
            subtitle="Show the Insert Unicode Control Character submenu in text entries",
            settings=iface_lang,
            key="show-unicode-menu",
        )
    )
    lang_box.pack_start(im_group, False, False, 0)

    # --- 5. Notifications tab ---
    notif = safe_settings("org.cinnamon.desktop.notifications")
    notif_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    notif_group = SettingsGroup("Display & Behavior")
    notif_group.add_row(
        SwitchRow(
            "Show Notifications",
            subtitle="Allow applications and the system to show pop-up alerts",
            settings=notif,
            key="display-notifications",
        )
    )
    notif_group.add_row(
        SwitchRow(
            "Show at Bottom of Screen",
            subtitle="Display notification banners near the bottom edge",
            settings=notif,
            key="bottom-notifications",
        )
    )
    notif_group.add_row(
        SwitchRow(
            "Show During Fullscreen",
            subtitle="Allow notifications to appear over fullscreen apps",
            settings=notif,
            key="fullscreen-notifications",
        )
    )
    notif_group.add_row(
        SwitchRow(
            "Fade on Mouseover",
            subtitle="Make notifications semi-transparent when hovering over them",
            settings=notif,
            key="fade-on-mouseover",
        )
    )
    notif_group.add_row(
        SpinRow(
            "Notification Duration (seconds)",
            subtitle="How long banners remain visible before dismissing",
            min_val=1,
            max_val=30,
            step=1,
            settings=notif,
            key="notification-duration",
        )
    )
    notif_box.pack_start(notif_group, False, False, 0)

    # --- 6. Panel tab (org.cinnamon) ---
    cinn_panel = safe_settings("org.cinnamon")
    panel_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    def _get_panel_val(key: str, panel_id: str, default: str) -> str:
        if cinn_panel is None:
            return default
        for item in cinn_panel.get_strv(key):
            if ":" in item:
                pid, val = item.split(":", 1)
                if pid == panel_id:
                    return val
        return default

    def _set_panel_val(key: str, panel_id: str, new_val: str) -> None:
        if cinn_panel is None:
            return
        items = list(cinn_panel.get_strv(key))
        updated = False
        for i, item in enumerate(items):
            if ":" in item and item.split(":", 1)[0] == panel_id:
                items[i] = f"{panel_id}:{new_val}"
                updated = True
                break
        if not updated:
            items.append(f"{panel_id}:{new_val}")
        cinn_panel.set_strv(key, items)

    # ---- Taskbar Alignment (Windows 11 Center vs. Left Classic) ----
    _TA_DEFAULT_TASKBAR_UUIDS = (
        "eleven-menu@tylerlmelton",
        "fluent-window-list@tylerlmelton",
        "menu@cinnamon.org",
        "cinnamenu@json",
        "Cinnamenu@json",
        "starkmenu@nilesh",
        "panel-launchers@cinnamon.org",
        "grouped-window-list@cinnamon.org",
        "window-list@cinnamon.org",
    )
    _TA_DEFAULT_WIN11_LEFT_UUIDS = ("fluent-weather@tylerlmelton",)
    _TA_ELEVEN_MENU_UUID = "eleven-menu@tylerlmelton"
    _TA_FLUENT_WEATHER_UUID = "fluent-weather@tylerlmelton"
    _TA_CONFIG_DIR = os.path.expanduser("~/.config/fluent-panel-settings")
    _TA_CONFIG_FILE = os.path.join(_TA_CONFIG_DIR, "config.json")
    _TA_BACKUP_DIR = os.path.join(_TA_CONFIG_DIR, "spice-backups")
    _TA_SPICES_CFG_ROOT = os.path.expanduser("~/.config/cinnamon/spices")

    def _ta_load_config() -> dict:
        if os.path.isfile(_TA_CONFIG_FILE):
            try:
                with open(_TA_CONFIG_FILE, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _ta_parse_specs(specs):
        out = []
        for spec in specs:
            parts = spec.split(":")
            if len(parts) == 5:
                panel, zone, order_s, uuid, inst = parts
            elif len(parts) == 4:
                panel, zone, order_s, uuid = parts
                inst = None
            else:
                continue
            try:
                order = int(order_s)
            except ValueError:
                order = 0
            out.append([panel, zone, order, uuid, inst])
        return out

    def _ta_to_spec(item) -> str:
        panel, zone, order, uuid, inst = item
        if inst is not None:
            return f"{panel}:{zone}:{order}:{uuid}:{inst}"
        return f"{panel}:{zone}:{order}:{uuid}"

    def _ta_reindex(items):
        grouped = {}
        key_order = []
        for it in items:
            k = (it[0], it[1])
            if k not in grouped:
                grouped[k] = []
                key_order.append(k)
            grouped[k].append(it)
        res = []
        for k in key_order:
            s = sorted(grouped[k], key=lambda x: x[2])
            for idx, it in enumerate(s):
                res.append([it[0], it[1], idx, it[3], it[4]])
        return res

    def _ta_compute_aligned(specs, alignment: str, panel: str, taskbar_uuids):
        target_set = set(taskbar_uuids)
        items = _ta_parse_specs(specs)
        moved, staying = [], []
        for it in items:
            if it[0] == panel and it[3] in target_set and it[1] in ("left", "center"):
                moved.append(it)
            else:
                staying.append(it)
        zrank = {"left": 0, "center": 1}
        moved.sort(key=lambda x: (zrank.get(x[1], 2), x[2]))
        updated_moved = [[it[0], alignment, idx, it[3], it[4]] for idx, it in enumerate(moved)]
        offset = len(updated_moved)
        shifted = []
        for it in staying:
            if it[0] == panel and it[1] == alignment:
                shifted.append([it[0], it[1], it[2] + offset, it[3], it[4]])
            else:
                shifted.append(it)
        return [_ta_to_spec(it) for it in _ta_reindex(updated_moved + shifted)]

    def _ta_next_inst_id(items) -> str:
        max_id = -1
        for it in items:
            if it[4] is None:
                continue
            try:
                v = int(it[4])
                if v > max_id:
                    max_id = v
            except ValueError:
                pass
        return str(max_id + 1)

    def _ta_build_win11(specs, panel: str, taskbar_uuids, left_uuids):
        centered = _ta_compute_aligned(specs, "center", panel, taskbar_uuids)
        items = _ta_parse_specs(centered)
        left_list = list(left_uuids)
        left_set = set(left_list)
        existing_by_uuid = {}
        others = []
        for it in items:
            if it[0] == panel and it[3] in left_set and it[3] not in existing_by_uuid:
                existing_by_uuid[it[3]] = it
            else:
                others.append(it)
        pinned = []
        all_for_id = list(items)
        for idx, uuid in enumerate(left_list):
            if uuid in existing_by_uuid:
                src = existing_by_uuid[uuid]
                pinned.append([panel, "left", idx, uuid, src[4]])
            else:
                nid = _ta_next_inst_id(all_for_id)
                created = [panel, "left", idx, uuid, nid]
                pinned.append(created)
                all_for_id.append(created)
        offset = len(pinned)
        shifted = []
        for it in others:
            if it[0] == panel and it[1] == "left":
                shifted.append([it[0], it[1], it[2] + offset, it[3], it[4]])
            else:
                shifted.append(it)
        return [_ta_to_spec(it) for it in _ta_reindex(pinned + shifted)]

    def _ta_build_left_classic(specs, panel: str, taskbar_uuids, win11_left_uuids):
        win11_only = set(win11_left_uuids)
        filtered = [
            _ta_to_spec(it)
            for it in _ta_parse_specs(specs)
            if not (it[0] == panel and it[3] in win11_only)
        ]
        return _ta_compute_aligned(filtered, "left", panel, taskbar_uuids)

    def _ta_find_spice_files(uuid: str, inst_id=None):
        cfg_dir = os.path.join(_TA_SPICES_CFG_ROOT, uuid)
        if not os.path.isdir(cfg_dir):
            return []
        cands = []
        if inst_id is not None:
            p = os.path.join(cfg_dir, f"{inst_id}.json")
            if os.path.isfile(p):
                cands.append(p)
        single = os.path.join(cfg_dir, f"{uuid}.json")
        if os.path.isfile(single) and single not in cands:
            cands.append(single)
        if not cands:
            for fn in sorted(os.listdir(cfg_dir)):
                if fn.endswith(".json"):
                    cands.append(os.path.join(cfg_dir, fn))
        return cands

    def _ta_apply_spice_settings(uuid: str, settings_map: dict, inst_id=None) -> None:
        if not settings_map:
            return
        for path in _ta_find_spice_files(uuid, inst_id):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            changed = False
            for k, v in settings_map.items():
                entry = data.get(k)
                if isinstance(entry, dict):
                    entry["value"] = v
                    changed = True
            if not changed:
                continue
            try:
                fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-", suffix=".json")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=4)
                os.replace(tmp, path)
            except Exception:
                try:
                    os.unlink(tmp)
                except Exception:
                    pass

    def _ta_backup_spice(uuid: str, inst_id=None) -> None:
        files = _ta_find_spice_files(uuid, inst_id)
        if not files:
            return
        try:
            os.makedirs(_TA_BACKUP_DIR, exist_ok=True)
            shutil.copy2(files[0], os.path.join(_TA_BACKUP_DIR, f"{uuid}.json"))
        except Exception:
            pass

    def _ta_restore_spice(uuid: str, inst_id=None) -> None:
        src = os.path.join(_TA_BACKUP_DIR, f"{uuid}.json")
        if not os.path.isfile(src):
            return
        cfg_dir = os.path.join(_TA_SPICES_CFG_ROOT, uuid)
        try:
            os.makedirs(cfg_dir, exist_ok=True)
            fname = f"{inst_id}.json" if inst_id is not None else f"{uuid}.json"
            shutil.copy2(src, os.path.join(cfg_dir, fname))
        except Exception:
            pass

    def _ta_inst_id_for(specs, uuid: str):
        for it in _ta_parse_specs(specs):
            if it[3] == uuid:
                return it[4]
        return None

    def _ta_detect_alignment() -> str:
        if cinn_panel is None:
            return "left"
        cfg = _ta_load_config()
        taskbar_uuids = set(cfg.get("taskbar_uuids") or _TA_DEFAULT_TASKBAR_UUIDS)
        specs = list(cinn_panel.get_strv("enabled-applets"))
        zones = {
            it[1]
            for it in _ta_parse_specs(specs)
            if it[0] == "panel1" and it[3] in taskbar_uuids and it[1] in ("left", "center")
        }
        if zones == {"left"}:
            return "left"
        if zones == {"center"}:
            return "center"
        return "custom"

    def _ta_apply_alignment(alignment: str) -> None:
        if cinn_panel is None or alignment not in ("left", "center"):
            return
        cfg = _ta_load_config()
        taskbar_uuids = cfg.get("taskbar_uuids") or _TA_DEFAULT_TASKBAR_UUIDS
        win11_left_uuids = cfg.get("windows11_left_uuids") or _TA_DEFAULT_WIN11_LEFT_UUIDS
        current_specs = list(cinn_panel.get_strv("enabled-applets"))

        if alignment == "center":
            preset = cfg.get("windows11_preset")
            if isinstance(preset, dict) and preset.get("enabled_applets"):
                target_specs = list(preset["enabled_applets"])
                target_exts = preset.get("enabled_extensions")
                spice_map = preset.get("spice_settings") or {}
            else:
                target_specs = _ta_build_win11(current_specs, "panel1", taskbar_uuids, win11_left_uuids)
                target_exts = None
                spice_map = {}

            weather_inst = _ta_inst_id_for(target_specs, _TA_FLUENT_WEATHER_UUID)
            if weather_inst is not None:
                _ta_restore_spice(_TA_FLUENT_WEATHER_UUID, weather_inst)
                w_settings = spice_map.get(_TA_FLUENT_WEATHER_UUID)
                if isinstance(w_settings, dict) and w_settings:
                    _ta_apply_spice_settings(_TA_FLUENT_WEATHER_UUID, w_settings, weather_inst)

            menu_inst = _ta_inst_id_for(target_specs, _TA_ELEVEN_MENU_UUID)
            _ta_apply_spice_settings(_TA_ELEVEN_MENU_UUID, {"menu-position": "screen-center"}, menu_inst)

            cinn_panel.set_strv("enabled-applets", target_specs)
            if isinstance(target_exts, list):
                cinn_panel.set_strv("enabled-extensions", target_exts)

            if weather_inst is not None:
                w_settings = spice_map.get(_TA_FLUENT_WEATHER_UUID)
                if isinstance(w_settings, dict) and w_settings:
                    GLib.timeout_add(
                        600,
                        lambda: (_ta_apply_spice_settings(_TA_FLUENT_WEATHER_UUID, w_settings, weather_inst), False)[1],
                    )
        else:
            cur_weather_inst = _ta_inst_id_for(current_specs, _TA_FLUENT_WEATHER_UUID)
            if cur_weather_inst is not None:
                _ta_backup_spice(_TA_FLUENT_WEATHER_UUID, cur_weather_inst)

            preset = cfg.get("left_classic_preset")
            if isinstance(preset, dict) and preset.get("enabled_applets"):
                target_specs = list(preset["enabled_applets"])
                target_exts = preset.get("enabled_extensions")
            else:
                target_specs = _ta_build_left_classic(current_specs, "panel1", taskbar_uuids, win11_left_uuids)
                target_exts = None

            menu_inst = _ta_inst_id_for(target_specs, _TA_ELEVEN_MENU_UUID)
            _ta_apply_spice_settings(_TA_ELEVEN_MENU_UUID, {"menu-position": "screen-left"}, menu_inst)

            cinn_panel.set_strv("enabled-applets", target_specs)
            if isinstance(target_exts, list):
                cinn_panel.set_strv("enabled-extensions", target_exts)

    panel_global = SettingsGroup("Panel Options")

    # Taskbar alignment row (Windows 11 Center / Left Classic)
    ta_combo = Gtk.ComboBoxText()
    ta_combo.append("left", "Left (Classic)")
    ta_combo.append("center", "Center (Windows 11)")
    _cur_align = _ta_detect_alignment()
    if _cur_align == "custom":
        ta_combo.append("custom", "Custom")
    ta_combo.set_active_id(_cur_align)
    _ta_suppress = [False]

    def _on_ta_changed(cb):
        if _ta_suppress[0]:
            return
        aid = cb.get_active_id()
        if aid in ("left", "center"):
            _ta_apply_alignment(aid)

    ta_combo.connect("changed", _on_ta_changed)
    if cinn_panel is not None:
        def _on_applets_external_change(_s, _k):
            _ta_suppress[0] = True
            try:
                detected = _ta_detect_alignment()
                if detected == "custom" and ta_combo.get_active_id() != "custom":
                    pass
                elif detected in ("left", "center"):
                    ta_combo.set_active_id(detected)
            finally:
                _ta_suppress[0] = False
        cinn_panel.connect("changed::enabled-applets", _on_applets_external_change)

    ta_row = Gtk.ListBoxRow()
    ta_row.set_activatable(False)
    ta_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    ta_lbl = Gtk.Label(label="Taskbar alignment")
    ta_lbl.set_xalign(0)
    ta_lbl.get_style_context().add_class("row-title")
    ta_hbox.pack_start(ta_lbl, True, True, 0)
    ta_combo.set_valign(Gtk.Align.CENTER)
    ta_hbox.pack_end(ta_combo, False, False, 0)
    ta_row.add(ta_hbox)
    panel_global.add_row(ta_row)
    panel_global.add_row(
        SwitchRow(
            "Panel Edit Mode",
            subtitle="Allow dragging and rearranging applets directly on the panel",
            settings=cinn_panel,
            key="panel-edit-mode",
        )
    )
    panel_global.add_row(
        SwitchRow(
            "Allow Pointer Through Panel Edges",
            subtitle="Remove mouse barrier along edges of adjacent panels on multi-monitor setups",
            settings=cinn_panel,
            key="no-adjacent-panel-barriers",
        )
    )
    panel_global.add_row(
        ActionRow(
            "Add or Remove Panels",
            "Manage Panels",
            lambda: _launch_cinnamon_module("panel"),
            subtitle="Create, move, or delete panels across monitors",
        )
    )
    panel_box.pack_start(panel_global, False, False, 0)

    enabled_panels = list(cinn_panel.get_strv("panels-enabled")) if cinn_panel is not None else []
    for p_entry in enabled_panels:
        parts = p_entry.split(":")
        if len(parts) < 3:
            continue
        pid, mon_idx, pos = parts[0], parts[1], parts[2]
        p_grp = SettingsGroup(f"Panel {pid} ({pos.capitalize()}, Monitor {int(mon_idx) + 1})")

        # Auto-hide combo
        ah_combo = Gtk.ComboBoxText()
        for aval, albl in [
            ("false", "Always show panel"),
            ("true", "Auto-hide panel"),
            ("intel", "Intelligently hide panel"),
        ]:
            ah_combo.append(aval, albl)
        ah_combo.set_active_id(_get_panel_val("panels-autohide", pid, "false"))
        ah_combo.connect(
            "changed",
            lambda cb, p=pid: _set_panel_val("panels-autohide", p, cb.get_active_id() or "false"),
        )
        ah_row = Gtk.ListBoxRow()
        ah_row.set_activatable(False)
        ahh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        ahl = Gtk.Label(label="Auto-Hide Panel")
        ahl.set_xalign(0)
        ahl.get_style_context().add_class("row-title")
        ahh.pack_start(ahl, True, True, 0)
        ah_combo.set_valign(Gtk.Align.CENTER)
        ahh.pack_end(ah_combo, False, False, 0)
        ah_row.add(ahh)
        p_grp.add_row(ah_row)

        # Panel height spinner
        try:
            cur_h = int(_get_panel_val("panels-height", pid, "40"))
        except ValueError:
            cur_h = 40
        h_spin = Gtk.SpinButton(
            adjustment=Gtk.Adjustment(value=cur_h, lower=20, upper=60, step_increment=2),
            digits=0,
        )
        h_spin.connect(
            "value-changed",
            lambda sp, p=pid: _set_panel_val("panels-height", p, str(int(sp.get_value()))),
        )
        h_row = Gtk.ListBoxRow()
        h_row.set_activatable(False)
        hh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hl = Gtk.Label(label="Panel Height (px)")
        hl.set_xalign(0)
        hl.get_style_context().add_class("row-title")
        hh.pack_start(hl, True, True, 0)
        h_spin.set_valign(Gtk.Align.CENTER)
        hh.pack_end(h_spin, False, False, 0)
        h_row.add(hh)
        p_grp.add_row(h_row)

        # Show & Hide delay spinners
        for d_title, d_key in [("Show Delay (ms)", "panels-show-delay"), ("Hide Delay (ms)", "panels-hide-delay")]:
            try:
                cur_d = int(_get_panel_val(d_key, pid, "0"))
            except ValueError:
                cur_d = 0
            d_spin = Gtk.SpinButton(
                adjustment=Gtk.Adjustment(value=cur_d, lower=0, upper=2000, step_increment=50),
                digits=0,
            )
            d_spin.connect(
                "value-changed",
                lambda sp, p=pid, k=d_key: _set_panel_val(k, p, str(int(sp.get_value()))),
            )
            d_row = Gtk.ListBoxRow()
            d_row.set_activatable(False)
            dh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            dl = Gtk.Label(label=d_title)
            dl.set_xalign(0)
            dl.get_style_context().add_class("row-title")
            dh.pack_start(dl, True, True, 0)
            d_spin.set_valign(Gtk.Align.CENTER)
            dh.pack_end(d_spin, False, False, 0)
            d_row.add(dh)
            p_grp.add_row(d_row)

        panel_box.pack_start(p_grp, False, False, 0)

    # --- 7. Preferred Applications tab ---
    pref_apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    apps_group = SettingsGroup("Default Applications")

    def _make_app_chooser_row(title: str, subtitle: str, content_type: str) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tl = Gtk.Label(label=title)
        tl.set_xalign(0)
        tl.get_style_context().add_class("row-title")
        sl = Gtk.Label(label=subtitle)
        sl.set_xalign(0)
        sl.get_style_context().add_class("row-subtitle")
        tbox.pack_start(tl, False, False, 0)
        tbox.pack_start(sl, False, False, 0)
        hbox.pack_start(tbox, True, True, 0)

        chooser = Gtk.AppChooserButton.new(content_type)
        chooser.set_show_dialog_item(True)
        chooser.set_valign(Gtk.Align.CENTER)

        def _on_app_changed(btn: Gtk.AppChooserButton, ctype: str = content_type) -> None:
            info = btn.get_app_info()
            if info is not None:
                try:
                    info.set_as_default_for_type(ctype)
                    if ctype == "x-scheme-handler/http":
                        info.set_as_default_for_type("x-scheme-handler/https")
                except Exception:
                    pass

        chooser.connect("changed", _on_app_changed)
        hbox.pack_end(chooser, False, False, 0)
        row.add(hbox)
        return row

    for app_title, app_sub, ctype in [
        ("Web", "Default web browser", "x-scheme-handler/http"),
        ("Mail", "Default email client", "x-scheme-handler/mailto"),
        ("Plain Text", "Default text editor", "text/plain"),
        ("Music", "Default audio player", "audio/x-vorbis+ogg"),
        ("Video", "Default video player", "video/x-ogm+ogg"),
        ("Photos", "Default image viewer", "image/jpeg"),
        ("Documents", "Default PDF viewer", "application/pdf"),
    ]:
        apps_group.add_row(_make_app_chooser_row(app_title, app_sub, ctype))

    pref_apps_box.pack_start(apps_group, False, False, 0)

    # --- 8. Screensaver tab ---
    ss = safe_settings("org.cinnamon.desktop.screensaver")
    sess = safe_settings("org.cinnamon.desktop.session")
    ss_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    ss_lock_group = SettingsGroup("Lock & Activation")

    # Idle delay combo (uint32 seconds)
    idle_combo = Gtk.ComboBoxText()
    idle_opts = [
        ("0", "Never"),
        ("60", "1 minute"),
        ("300", "5 minutes"),
        ("600", "10 minutes"),
        ("900", "15 minutes"),
        ("1800", "30 minutes"),
        ("3600", "1 hour"),
    ]
    for ival, ilbl in idle_opts:
        idle_combo.append(ival, ilbl)
    if sess is not None:
        cur_idle = str(sess.get_uint("idle-delay"))
        if cur_idle not in {v for v, _ in idle_opts}:
            idle_combo.append(cur_idle, f"{cur_idle} seconds")
        idle_combo.set_active_id(cur_idle)
        idle_combo.connect(
            "changed",
            lambda cb: sess.set_uint("idle-delay", int(cb.get_active_id() or "0")),
        )
    else:
        idle_combo.set_sensitive(False)

    idle_row = Gtk.ListBoxRow()
    idle_row.set_activatable(False)
    ih = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    itbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    itl = Gtk.Label(label="Delay Before Starting Screensaver")
    itl.set_xalign(0)
    itl.get_style_context().add_class("row-title")
    isl = Gtk.Label(label="Wait time of inactivity before activating the screensaver")
    isl.set_xalign(0)
    isl.get_style_context().add_class("row-subtitle")
    itbox.pack_start(itl, False, False, 0)
    itbox.pack_start(isl, False, False, 0)
    ih.pack_start(itbox, True, True, 0)
    idle_combo.set_valign(Gtk.Align.CENTER)
    ih.pack_end(idle_combo, False, False, 0)
    idle_row.add(ih)
    ss_lock_group.add_row(idle_row)

    ss_lock_master = SwitchRow(
        "Lock Computer When Screensaver Starts",
        subtitle="Require password to unlock after the screensaver activates",
        settings=ss,
        key="lock-enabled",
    )
    ss_lock_delay = SpinRow(
        "Lock Delay (seconds)",
        subtitle="Grace period after screensaver starts before locking",
        min_val=0,
        max_val=3600,
        step=15,
        settings=ss,
        key="lock-delay",
    )
    ss_lock_group.add_row(ss_lock_master)
    ss_lock_group.add_row(ss_lock_delay)
    _bind_sensitivity(ss_lock_master.switch, [ss_lock_delay])
    ss_box.pack_start(ss_lock_group, False, False, 0)

    ss_disp_group = SettingsGroup("Display & Controls")
    ss_disp_group.add_row(SwitchRow("Show Clock", settings=ss, key="show-clock"))
    ss_disp_group.add_row(SwitchRow("Show Info Panel", settings=ss, key="show-info-panel"))
    ss_disp_group.add_row(SwitchRow("Show Album Art", settings=ss, key="show-album-art"))
    ss_disp_group.add_row(SwitchRow("Show Notifications", settings=ss, key="show-notifications"))
    ss_disp_group.add_row(SwitchRow("Allow Media Control", settings=ss, key="allow-media-control"))
    ss_disp_group.add_row(SwitchRow("Allow Keyboard Shortcuts", settings=ss, key="allow-keyboard-shortcuts"))
    ss_disp_group.add_row(SwitchRow("Floating Widgets", settings=ss, key="floating-widgets"))
    ss_disp_group.add_row(
        SwitchRow(
            "Show Away Message",
            subtitle="Display a custom away message on the lock screen",
            settings=ss,
            key="status-message-enabled",
        )
    )
    ss_box.pack_start(ss_disp_group, False, False, 0)

    # --- 9. Startup Applications tab (~/.config/autostart) ---
    startup_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    autostart_dir = Path(GLib.get_user_config_dir()) / "autostart"
    startup_list_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

    def _rebuild_startup_list() -> None:
        for child in startup_list_container.get_children():
            startup_list_container.remove(child)

        add_btn = Gtk.Button(label="+ Add…")
        add_btn.get_style_context().add_class("pill-button")
        add_btn.connect("clicked", lambda _b: _open_startup_dialog())

        grp = SettingsGroup("Startup Applications", header_suffix=add_btn)
        entries: list[Path] = []
        if autostart_dir.is_dir():
            entries = sorted(autostart_dir.glob("*.desktop"), key=lambda p: p.name.lower())

        if not entries:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            el = Gtk.Label(label="No user startup applications configured in ~/.config/autostart.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            empty_row.add(el)
            grp.add_row(empty_row)
        else:
            for dfile in entries:
                kf = GLib.KeyFile()
                try:
                    kf.load_from_file(str(dfile), GLib.KeyFileFlags.NONE)
                except GLib.Error:
                    continue
                try:
                    name = kf.get_string("Desktop Entry", "Name")
                except GLib.Error:
                    name = dfile.stem
                try:
                    comment = kf.get_string("Desktop Entry", "Comment")
                except GLib.Error:
                    try:
                        comment = kf.get_string("Desktop Entry", "Exec")
                    except GLib.Error:
                        comment = ""
                enabled = True
                try:
                    enabled = kf.get_boolean("Desktop Entry", "X-GNOME-Autostart-enabled")
                except GLib.Error:
                    pass

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=name)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                tbox.pack_start(tl, False, False, 0)
                if comment:
                    sl = Gtk.Label(label=comment)
                    sl.set_xalign(0)
                    sl.set_ellipsize(3)
                    sl.get_style_context().add_class("row-subtitle")
                    tbox.pack_start(sl, False, False, 0)
                hbox.pack_start(tbox, True, True, 0)

                sw = Gtk.Switch()
                sw.set_valign(Gtk.Align.CENTER)
                sw.set_active(enabled)

                def _on_toggle(s: Gtk.Switch, path: Path = dfile) -> None:
                    k = GLib.KeyFile()
                    try:
                        k.load_from_file(str(path), GLib.KeyFileFlags.KEEP_COMMENTS | GLib.KeyFileFlags.KEEP_TRANSLATIONS)
                        k.set_boolean("Desktop Entry", "X-GNOME-Autostart-enabled", s.get_active())
                        k.save_to_file(str(path))
                    except GLib.Error:
                        pass

                sw.connect("notify::active", lambda s, _p, fn=_on_toggle: fn(s))

                edit_btn = Gtk.Button()
                edit_btn.set_valign(Gtk.Align.CENTER)
                edit_btn.set_tooltip_text("Edit startup entry")
                edit_btn.get_style_context().add_class("pill-button")
                edit_btn.add(Gtk.Image.new_from_icon_name("document-edit-symbolic", Gtk.IconSize.MENU))
                edit_btn.connect("clicked", lambda _b, path=dfile: _open_startup_dialog(path))

                rm_btn = Gtk.Button(label="×")
                rm_btn.set_valign(Gtk.Align.CENTER)
                rm_btn.set_tooltip_text("Remove startup entry")
                rm_btn.get_style_context().add_class("pill-button")

                def _on_remove(_b: Gtk.Button, path: Path = dfile) -> None:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    _rebuild_startup_list()

                rm_btn.connect("clicked", _on_remove)
                hbox.pack_end(rm_btn, False, False, 0)
                hbox.pack_end(edit_btn, False, False, 0)
                hbox.pack_end(sw, False, False, 0)
                row.add(hbox)
                grp.add_row(row)

        startup_list_container.pack_start(grp, False, False, 0)
        startup_list_container.show_all()

    def _open_startup_dialog(edit_path: Path | None = None) -> None:
        is_edit = edit_path is not None
        kf = GLib.KeyFile()
        if edit_path is not None:
            try:
                kf.load_from_file(
                    str(edit_path),
                    GLib.KeyFileFlags.KEEP_COMMENTS | GLib.KeyFileFlags.KEEP_TRANSLATIONS,
                )
            except GLib.Error:
                return

        parent = page.get_toplevel()
        dlg = Gtk.Dialog(
            title="Edit Startup Application" if is_edit else "Add Startup Application",
            transient_for=parent if isinstance(parent, Gtk.Window) else None,
            modal=True,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            "Save" if is_edit else Gtk.STOCK_ADD, Gtk.ResponseType.OK,
        )
        dlg.set_default_response(Gtk.ResponseType.OK)
        dlg.set_default_size(400, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_margin_top(12)
        area.set_margin_bottom(12)
        area.set_margin_start(14)
        area.set_margin_end(14)

        name_entry = Gtk.Entry()
        name_entry.set_placeholder_text("Application name")
        name_entry.set_activates_default(True)
        cmd_entry = Gtk.Entry()
        cmd_entry.set_placeholder_text("Command to run (e.g. /usr/bin/my-app)")
        cmd_entry.set_activates_default(True)
        comment_entry = Gtk.Entry()
        comment_entry.set_placeholder_text("Optional description")
        comment_entry.set_activates_default(True)
        delay_spin = Gtk.SpinButton(
            adjustment=Gtk.Adjustment(value=0, lower=0, upper=300, step_increment=1),
            digits=0,
        )

        if is_edit:
            try:
                name_entry.set_text(kf.get_string("Desktop Entry", "Name"))
            except GLib.Error:
                pass
            try:
                cmd_entry.set_text(kf.get_string("Desktop Entry", "Exec"))
            except GLib.Error:
                pass
            try:
                comment_entry.set_text(kf.get_string("Desktop Entry", "Comment"))
            except GLib.Error:
                pass
            try:
                delay_spin.set_value(kf.get_integer("Desktop Entry", "X-GNOME-Autostart-Delay"))
            except GLib.Error:
                pass

        for lbl_txt, w in [
            ("Name", name_entry),
            ("Command", cmd_entry),
            ("Comment", comment_entry),
            ("Startup Delay (seconds)", delay_spin),
        ]:
            lbl = Gtk.Label(label=lbl_txt)
            lbl.set_xalign(0)
            area.pack_start(lbl, False, False, 0)
            area.pack_start(w, False, False, 0)

        def _update_ok_sensitive(*_args) -> None:
            can_save = bool(name_entry.get_text().strip() and cmd_entry.get_text().strip())
            dlg.set_response_sensitive(Gtk.ResponseType.OK, can_save)

        name_entry.connect("changed", _update_ok_sensitive)
        cmd_entry.connect("changed", _update_ok_sensitive)
        _update_ok_sensitive()

        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            name_val = name_entry.get_text().strip()
            cmd_val = cmd_entry.get_text().strip()
            comment_val = comment_entry.get_text().strip()
            delay_val = int(delay_spin.get_value())
            if name_val and cmd_val:
                if edit_path is None:
                    autostart_dir.mkdir(parents=True, exist_ok=True)
                    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name_val).strip("-").lower() or "custom-app"
                    target = autostart_dir / f"{slug}.desktop"
                    kf.set_string("Desktop Entry", "Type", "Application")
                    kf.set_boolean("Desktop Entry", "X-GNOME-Autostart-enabled", True)
                else:
                    target = edit_path
                    try:
                        kf.get_string("Desktop Entry", "Type")
                    except GLib.Error:
                        kf.set_string("Desktop Entry", "Type", "Application")

                kf.set_string("Desktop Entry", "Name", name_val)
                kf.set_string("Desktop Entry", "Exec", cmd_val)
                if comment_val:
                    kf.set_string("Desktop Entry", "Comment", comment_val)
                else:
                    try:
                        kf.remove_key("Desktop Entry", "Comment")
                    except GLib.Error:
                        pass
                if delay_val > 0:
                    kf.set_integer("Desktop Entry", "X-GNOME-Autostart-Delay", delay_val)
                else:
                    try:
                        kf.remove_key("Desktop Entry", "X-GNOME-Autostart-Delay")
                    except GLib.Error:
                        pass
                try:
                    kf.save_to_file(str(target))
                except GLib.Error:
                    pass
                _rebuild_startup_list()
        dlg.destroy()

    _rebuild_startup_list()
    startup_box.pack_start(startup_list_container, False, False, 0)

    # Wire hub navigation rows -> dedicated slide-in sub-pages
    hub_items = [
        ("desktop", "Desktop", "Desktop icons and multi-monitor layout", "user-desktop-symbolic", desktop_box),
        ("general", "General", "Compositor, logout timer, and memory limits", "preferences-system-symbolic", general_box),
        ("gestures", "Gestures", "Touchpad and touchscreen multi-finger gestures", "input-touchpad-symbolic", gestures_box),
        ("language", "Language & Input", "System locale, region, and input methods", "preferences-desktop-locale-symbolic", lang_box),
        ("notifications", "Notifications", "Pop-up alerts, position, and duration", "preferences-system-notifications-symbolic", notif_box),
        ("panel", "Panel", "Auto-hide, panel height, and edit mode", "view-continuous-symbolic", panel_box),
        ("preferred", "Preferred Apps", "Default browser, mail, media, and document apps", "application-x-executable-symbolic", pref_apps_box),
        ("screensaver", "Screensaver", "Idle activation, lock delay, and lock screen display", "preferences-desktop-screensaver-symbolic", ss_box),
        ("startup", "Startup Apps", "Applications launched automatically at login", "system-run-symbolic", startup_box),
    ]

    hub_group = SettingsGroup()
    for tid, tlabel, tsub, ticon, twidget in hub_items:
        sub_page = SettingsPage(
            tlabel,
            tsub,
            back_label="Preferences",
            on_back=lambda: pref_stack.set_visible_child_name("main"),
        )
        sub_page.add_group(twidget)
        pref_stack.add_named(sub_page, tid)

        hub_group.add_row(
            NavigationRow(
                tlabel,
                lambda name=tid: pref_stack.set_visible_child_name(name),
                subtitle=tsub,
                icon_name=ticon,
            )
        )

    page.add_group(hub_group)
    pref_stack.add_named(page, "main")
    pref_stack.set_visible_child_name("main")
    return pref_stack


def _parse_xrandr_outputs() -> list[dict]:
    """Parse connected displays, modes, refresh rates, and rotation from `xrandr --query`."""
    try:
        out = subprocess.check_output(
            ["xrandr", "--query"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except Exception:
        return []

    outputs: list[dict] = []
    current: dict | None = None
    for line in out.splitlines():
        if " connected" in line:
            parts = line.split()
            name = parts[0]
            primary = "primary" in parts
            rotation = "normal"
            pos_x, pos_y, geom_w, geom_h = 0, 0, 1920, 1080
            for tok in parts:
                if tok in ("left", "right", "inverted"):
                    rotation = tok
                m_geom = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", tok)
                if m_geom:
                    geom_w, geom_h, pos_x, pos_y = (int(m_geom.group(i)) for i in range(1, 5))
            current = {
                "name": name,
                "primary": primary,
                "rotation": rotation,
                "x": pos_x,
                "y": pos_y,
                "w": geom_w,
                "h": geom_h,
                "active_mode": "",
                "active_rate": "",
                "modes": [],
                "rates_by_mode": {},
            }
            outputs.append(current)
        elif " disconnected" in line:
            current = None
        elif current is not None and line.startswith("   "):
            parts = line.split()
            if not parts:
                continue
            mode = parts[0]
            if "x" not in mode:
                continue
            if mode not in current["modes"]:
                current["modes"].append(mode)
            rates = current["rates_by_mode"].setdefault(mode, [])
            for tok in parts[1:]:
                is_active = "*" in tok
                clean = tok.replace("*", "").replace("+", "")
                try:
                    float(clean)
                except ValueError:
                    continue
                if clean not in rates:
                    rates.append(clean)
                if is_active:
                    current["active_mode"] = mode
                    current["active_rate"] = clean
    return outputs


def _build_bluetooth_box() -> Gtk.Box:
    """Native BlueZ D-Bus Bluetooth panel (power, discoverable, scan, paired & nearby devices)."""
    bt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except Exception:
        bus = None

    def _launch_blueman() -> None:
        try:
            subprocess.Popen(
                ["blueman-manager"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _get_managed_objects() -> dict:
        if bus is None:
            return {}
        try:
            res = bus.call_sync(
                "org.bluez",
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
                None,
                GLib.VariantType.new("(a{oa{sa{sv}}})"),
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            return res.unpack()[0]
        except Exception:
            return {}

    def _set_adapter_prop(adapter_path: str, prop: str, val: GLib.Variant) -> None:
        if bus is None:
            return
        bus.call(
            "org.bluez",
            adapter_path,
            "org.freedesktop.DBus.Properties",
            "Set",
            GLib.Variant("(ssv)", ("org.bluez.Adapter1", prop, val)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
            None,
        )

    def _call_bluez(obj_path: str, iface_name: str, method: str, params=None, on_done=None) -> None:
        if bus is None:
            return

        def _cb(conn, result, _user_data=None) -> None:
            try:
                conn.call_finish(result)
            except Exception:
                pass
            if on_done is not None:
                GLib.idle_add(on_done)

        bus.call(
            "org.bluez",
            obj_path,
            iface_name,
            method,
            params,
            None,
            Gio.DBusCallFlags.NONE,
            15000,
            None,
            _cb,
            None,
        )

    content_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    bt_box.pack_start(content_container, False, False, 0)

    def _refresh_bt() -> bool:
        for child in content_container.get_children():
            content_container.remove(child)

        objects = _get_managed_objects()
        adapter_path: str | None = None
        adapter_props: dict = {}
        devices: list[tuple[str, dict, int | None]] = []

        for path, ifaces in objects.items():
            if "org.bluez.Adapter1" in ifaces and adapter_path is None:
                adapter_path = path
                adapter_props = ifaces["org.bluez.Adapter1"]
            if "org.bluez.Device1" in ifaces:
                dev_props = ifaces["org.bluez.Device1"]
                batt = None
                if "org.bluez.Battery1" in ifaces:
                    batt = ifaces["org.bluez.Battery1"].get("Percentage")
                devices.append((path, dev_props, batt))

        blueman_btn = Gtk.Button(label="Open Blueman")
        blueman_btn.get_style_context().add_class("pill-button")
        blueman_btn.connect("clicked", lambda _b: _launch_blueman())

        if adapter_path is None:
            grp = SettingsGroup("Bluetooth", header_suffix=blueman_btn)
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            lbl = Gtk.Label(label="No Bluetooth adapter found or BlueZ service is not running.")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("row-subtitle")
            row.add(lbl)
            grp.add_row(row)
            content_container.pack_start(grp, False, False, 0)
            content_container.show_all()
            return False

        powered = bool(adapter_props.get("Powered", False))
        discoverable = bool(adapter_props.get("Discoverable", False))
        discovering = bool(adapter_props.get("Discovering", False))

        # Adapter controls group
        ctrl_group = SettingsGroup("Adapter", header_suffix=blueman_btn)

        def _make_bt_switch_row(title: str, subtitle: str, initial: bool, sensitive: bool, on_toggle) -> Gtk.ListBoxRow:
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tl = Gtk.Label(label=title)
            tl.set_xalign(0)
            tl.get_style_context().add_class("row-title")
            sl = Gtk.Label(label=subtitle)
            sl.set_xalign(0)
            sl.get_style_context().add_class("row-subtitle")
            tbox.pack_start(tl, False, False, 0)
            tbox.pack_start(sl, False, False, 0)
            hbox.pack_start(tbox, True, True, 0)
            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(initial)
            sw.set_sensitive(sensitive)
            sw.connect("notify::active", lambda s, _p: on_toggle(s.get_active()))
            hbox.pack_end(sw, False, False, 0)
            row.add(hbox)
            return row

        ctrl_group.add_row(
            _make_bt_switch_row(
                "Bluetooth",
                f"Adapter: {adapter_props.get('Alias', adapter_props.get('Name', 'Default'))}",
                powered,
                True,
                lambda on, ap=adapter_path: (
                    _set_adapter_prop(ap, "Powered", GLib.Variant("b", on)),
                    GLib.timeout_add(350, _refresh_bt),
                ),
            )
        )
        ctrl_group.add_row(
            _make_bt_switch_row(
                "Discoverable",
                "Allow nearby Bluetooth devices to find this computer",
                discoverable,
                powered,
                lambda on, ap=adapter_path: _set_adapter_prop(ap, "Discoverable", GLib.Variant("b", on)),
            )
        )

        scan_btn_label = "Stop Scanning" if discovering else "Scan for Devices"
        scan_row = ActionRow(
            "Device Discovery",
            scan_btn_label,
            lambda ap=adapter_path, disc=discovering: _call_bluez(
                ap,
                "org.bluez.Adapter1",
                "StopDiscovery" if disc else "StartDiscovery",
                on_done=_refresh_bt,
            ),
            subtitle="Scanning for nearby Bluetooth devices…" if discovering else "Search for new devices to pair",
        )
        scan_row.set_sensitive(powered)
        ctrl_group.add_row(scan_row)
        content_container.pack_start(ctrl_group, False, False, 0)

        # Split paired vs nearby
        paired_devs = [d for d in devices if d[1].get("Paired", False)]
        nearby_devs = [d for d in devices if not d[1].get("Paired", False) and (d[1].get("Alias") or d[1].get("Name"))]

        paired_devs.sort(key=lambda d: (not d[1].get("Connected", False), str(d[1].get("Alias", "")).lower()))
        nearby_devs.sort(key=lambda d: str(d[1].get("Alias", "")).lower())

        # Paired devices group
        UUID_NAMES = {
            "00001101": "Serial Port (SPP)",
            "00001105": "OBEX Object Push",
            "00001106": "OBEX File Transfer",
            "00001108": "Headset (HSP)",
            "0000110a": "Audio Source (A2DP)",
            "0000110b": "Audio Sink (A2DP)",
            "0000110c": "A/V Remote Control Target",
            "0000110e": "A/V Remote Control (AVRCP)",
            "00001112": "Headset Audio Gateway",
            "0000111e": "Hands-Free (HFP)",
            "00001124": "Human Interface Device (HID)",
            "00001200": "PnP Information",
            "00001800": "Generic Access",
            "00001801": "Generic Attribute",
            "0000180a": "Device Information",
            "0000180f": "Battery Service",
            "00001812": "HID over GATT (BLE)",
        }

        def _set_device_prop(dpath: str, prop: str, val: GLib.Variant) -> None:
            if bus is None:
                return
            bus.call(
                "org.bluez",
                dpath,
                "org.freedesktop.DBus.Properties",
                "Set",
                GLib.Variant("(ssv)", ("org.bluez.Device1", prop, val)),
                None,
                Gio.DBusCallFlags.NONE,
                3000,
                None,
                lambda *_a: GLib.idle_add(_refresh_bt),
            )

        def _open_device_info_dialog(dpath: str, dprops: dict, dbatt: int | None) -> None:
            parent = bt_box.get_toplevel()
            dname = dprops.get("Alias") or dprops.get("Name") or dprops.get("Address", "Device")
            dlg = Gtk.Dialog(
                title=f"Bluetooth Device — {dname}",
                transient_for=parent if isinstance(parent, Gtk.Window) else None,
                modal=True,
            )
            dlg.add_button("Close", Gtk.ResponseType.CLOSE)
            dlg.set_default_size(440, -1)
            area = dlg.get_content_area()
            area.set_spacing(12)
            area.set_margin_top(14)
            area.set_margin_bottom(14)
            area.set_margin_start(16)
            area.set_margin_end(16)

            addr = str(dprops.get("Address", "Unknown"))
            copy_btn = Gtk.Button(label="Copy Address")
            copy_btn.get_style_context().add_class("pill-button")
            copy_btn.connect(
                "clicked",
                lambda _b: (
                    Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(addr, -1),
                    copy_btn.set_label("Copied!"),
                ),
            )

            info_grp = SettingsGroup("Device Information", header_suffix=copy_btn)
            rows_data: list[tuple[str, str]] = [
                ("Name", str(dprops.get("Name", dname))),
                ("Alias", str(dprops.get("Alias", dname))),
                ("MAC Address", addr),
                ("Status", "Connected" if dprops.get("Connected") else "Disconnected"),
                ("Paired / Trusted", f"{'Yes' if dprops.get('Paired') else 'No'}  •  {'Trusted' if dprops.get('Trusted') else 'Not trusted'}"),
            ]
            if dbatt is not None:
                rows_data.append(("Battery", f"{dbatt}%"))
            if "RSSI" in dprops:
                rows_data.append(("Signal Strength (RSSI)", f"{dprops['RSSI']} dBm"))
            if dprops.get("Icon"):
                rows_data.append(("Device Type", str(dprops["Icon"])))
            if dprops.get("Modalias"):
                rows_data.append(("Hardware ID (Modalias)", str(dprops["Modalias"])))

            uuids = dprops.get("UUIDs") or []
            if uuids:
                friendly: list[str] = []
                for u in uuids:
                    prefix = str(u).lower()[:8]
                    label = UUID_NAMES.get(prefix)
                    if label and label not in friendly:
                        friendly.append(label)
                if friendly:
                    rows_data.append(("Supported Profiles", ", ".join(friendly)))

            for k, v in rows_data:
                r = Gtk.ListBoxRow()
                r.set_activatable(False)
                h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                kl = Gtk.Label(label=k)
                kl.set_xalign(0)
                kl.get_style_context().add_class("row-title")
                vl = Gtk.Label(label=v)
                vl.set_xalign(1.0)
                vl.set_line_wrap(True)
                vl.set_selectable(True)
                vl.get_style_context().add_class("row-subtitle")
                h.pack_start(kl, False, False, 0)
                h.pack_end(vl, True, True, 0)
                r.add(h)
                info_grp.add_row(r)

            area.pack_start(info_grp, False, False, 0)
            dlg.show_all()
            dlg.run()
            dlg.destroy()

        def _open_rename_bt_dialog(dpath: str, cur_alias: str) -> None:
            parent = bt_box.get_toplevel()
            dlg = Gtk.Dialog(
                title="Rename Bluetooth Device",
                transient_for=parent if isinstance(parent, Gtk.Window) else None,
                modal=True,
            )
            dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Rename", Gtk.ResponseType.OK)
            dlg.set_default_size(360, -1)
            area = dlg.get_content_area()
            area.set_spacing(10)
            area.set_margin_top(12)
            area.set_margin_bottom(12)
            area.set_margin_start(14)
            area.set_margin_end(14)
            ent = Gtk.Entry()
            ent.set_text(cur_alias)
            ent.set_activates_default(True)
            area.pack_start(Gtk.Label(label="Device Alias:", xalign=0), False, False, 0)
            area.pack_start(ent, False, False, 0)
            dlg.set_default_response(Gtk.ResponseType.OK)
            dlg.show_all()
            if dlg.run() == Gtk.ResponseType.OK:
                new_alias = ent.get_text().strip()
                if new_alias:
                    _set_device_prop(dpath, "Alias", GLib.Variant("s", new_alias))
            dlg.destroy()

        paired_grp = SettingsGroup("Paired Devices")
        if not paired_devs:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No paired Bluetooth devices.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            paired_grp.add_row(erow)
        else:
            for dev_path, props, batt in paired_devs:
                name = props.get("Alias") or props.get("Name") or props.get("Address", "Unknown")
                connected = bool(props.get("Connected", False))
                trusted = bool(props.get("Trusted", False))
                icon_name = props.get("Icon", "bluetooth-symbolic")
                status_parts = ["Connected" if connected else "Disconnected"]
                if batt is not None:
                    status_parts.append(f"Battery {batt}%")
                subtitle = "  •  ".join(status_parts)

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                ev_box = Gtk.EventBox()
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                ico = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
                ico.set_pixel_size(20)
                hbox.pack_start(ico, False, False, 0)

                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=name)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                sl = Gtk.Label(label=subtitle)
                sl.set_xalign(0)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(tl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                hbox.pack_start(tbox, True, True, 0)

                trust_btn = Gtk.ToggleButton(label="Trusted" if trusted else "Trust")
                trust_btn.set_valign(Gtk.Align.CENTER)
                trust_btn.set_active(trusted)
                trust_btn.set_tooltip_text("Mark or unmark device as trusted")
                trust_btn.get_style_context().add_class("family-pill-btn")
                trust_btn.connect(
                    "toggled",
                    lambda b, dp=dev_path: _set_device_prop(dp, "Trusted", GLib.Variant("b", b.get_active())),
                )

                info_btn = Gtk.Button()
                info_btn.set_valign(Gtk.Align.CENTER)
                info_btn.set_tooltip_text("Device information")
                info_btn.get_style_context().add_class("pill-button")
                info_btn.add(Gtk.Image.new_from_icon_name("dialog-information-symbolic", Gtk.IconSize.MENU))
                info_btn.connect(
                    "clicked",
                    lambda _b, dp=dev_path, pr=props, ba=batt: _open_device_info_dialog(dp, pr, ba),
                )

                conn_btn = Gtk.Button(label="Disconnect" if connected else "Connect")
                conn_btn.set_valign(Gtk.Align.CENTER)
                conn_btn.set_sensitive(powered)
                conn_btn.get_style_context().add_class("pill-button")
                conn_btn.connect(
                    "clicked",
                    lambda _b, dp=dev_path, c=connected: _call_bluez(
                        dp,
                        "org.bluez.Device1",
                        "Disconnect" if c else "Connect",
                        on_done=_refresh_bt,
                    ),
                )

                rm_btn = Gtk.Button(label="×")
                rm_btn.set_valign(Gtk.Align.CENTER)
                rm_btn.set_tooltip_text("Forget device")
                rm_btn.get_style_context().add_class("pill-button")
                rm_btn.connect(
                    "clicked",
                    lambda _b, ap=adapter_path, dp=dev_path: _call_bluez(
                        ap,
                        "org.bluez.Adapter1",
                        "RemoveDevice",
                        GLib.Variant("(o)", (dp,)),
                        on_done=_refresh_bt,
                    ),
                )

                # Right-click context menu (like Blueman)
                def _on_row_right_click(
                    _w,
                    ev: Gdk.EventButton,
                    dp: str = dev_path,
                    pr: dict = props,
                    ba: int | None = batt,
                    c: bool = connected,
                    tr: bool = trusted,
                    nm: str = name,
                    ap: str = adapter_path,
                ) -> bool:
                    if ev.button != 3:
                        return False
                    menu = Gtk.Menu()

                    mi_info = Gtk.MenuItem(label="Device Information…")
                    mi_info.connect("activate", lambda _m: _open_device_info_dialog(dp, pr, ba))
                    menu.append(mi_info)

                    mi_conn = Gtk.MenuItem(label="Disconnect" if c else "Connect")
                    mi_conn.set_sensitive(powered)
                    mi_conn.connect(
                        "activate",
                        lambda _m: _call_bluez(dp, "org.bluez.Device1", "Disconnect" if c else "Connect", on_done=_refresh_bt),
                    )
                    menu.append(mi_conn)

                    mi_trust = Gtk.CheckMenuItem(label="Trusted")
                    mi_trust.set_active(tr)
                    mi_trust.connect(
                        "toggled",
                        lambda m: _set_device_prop(dp, "Trusted", GLib.Variant("b", m.get_active())),
                    )
                    menu.append(mi_trust)

                    mi_rename = Gtk.MenuItem(label="Rename…")
                    mi_rename.connect("activate", lambda _m: _open_rename_bt_dialog(dp, nm))
                    menu.append(mi_rename)

                    menu.append(Gtk.SeparatorMenuItem())
                    mi_rm = Gtk.MenuItem(label="Forget Device")
                    mi_rm.connect(
                        "activate",
                        lambda _m: _call_bluez(ap, "org.bluez.Adapter1", "RemoveDevice", GLib.Variant("(o)", (dp,)), on_done=_refresh_bt),
                    )
                    menu.append(mi_rm)

                    menu.show_all()
                    menu.popup_at_pointer(ev)
                    return True

                ev_box.connect("button-press-event", _on_row_right_click)
                hbox.pack_end(rm_btn, False, False, 0)
                hbox.pack_end(info_btn, False, False, 0)
                hbox.pack_end(trust_btn, False, False, 0)
                hbox.pack_end(conn_btn, False, False, 0)
                ev_box.add(hbox)
                row.add(ev_box)
                paired_grp.add_row(row)
        content_container.pack_start(paired_grp, False, False, 0)

        # Nearby devices group (shown when scanning or when nearby devices exist)
        if nearby_devs:
            nearby_grp = SettingsGroup("Available Devices")
            for dev_path, props, _batt in nearby_devs[:15]:
                name = props.get("Alias") or props.get("Name") or props.get("Address", "Unknown")
                addr = props.get("Address", "")
                nearby_grp.add_row(
                    ActionRow(
                        name,
                        "Pair",
                        lambda dp=dev_path: _call_bluez(dp, "org.bluez.Device1", "Pair", on_done=_refresh_bt),
                        subtitle=addr,
                    )
                )
            content_container.pack_start(nearby_grp, False, False, 0)

        content_container.show_all()
        return False

    # Subscribe to live BlueZ device additions/removals
    if bus is not None:
        debounce = {"id": 0}

        def _schedule_refresh(*_args) -> None:
            if debounce["id"]:
                return

            def _run() -> bool:
                debounce["id"] = 0
                _refresh_bt()
                return False

            debounce["id"] = GLib.timeout_add(300, _run)

        for sig in ("InterfacesAdded", "InterfacesRemoved"):
            bus.signal_subscribe(
                "org.bluez",
                "org.freedesktop.DBus.ObjectManager",
                sig,
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                _schedule_refresh,
            )

    _refresh_bt()
    return bt_box


def _build_color_box() -> Gtk.Box:
    """Color management sub-page using colormgr + Cinnamon color settings."""
    color_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    color_settings = safe_settings("org.cinnamon.settings-daemon.plugins.color")
    devices_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    def _parse_colormgr_devices() -> list[dict[str, str]]:
        try:
            out = subprocess.check_output(
                ["colormgr", "get-devices"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
        except Exception:
            return []
        devices: list[dict[str, str]] = []
        cur: dict[str, str] = {}
        for raw_line in out.splitlines():
            line = raw_line.strip()
            if not line:
                if cur:
                    devices.append(cur)
                    cur = {}
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip()
                v = v.strip()
                if k in ("Object Path", "Type", "Model", "Vendor", "Enabled", "Device ID"):
                    cur[k] = v
                elif k == "Title" and "Profile" not in cur:
                    cur["Profile"] = v
        if cur:
            devices.append(cur)
        return devices

    def _rebuild_color_devices() -> None:
        for child in devices_container.get_children():
            devices_container.remove(child)

        header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_color_devices())
        adv_btn = Gtk.Button(label="Manage Profiles")
        adv_btn.get_style_context().add_class("pill-button")
        adv_btn.connect("clicked", lambda _b: _launch_cinnamon_module("color"))
        header_btns.pack_start(ref_btn, False, False, 0)
        header_btns.pack_start(adv_btn, False, False, 0)

        grp = SettingsGroup("Color-Managed Devices", header_suffix=header_btns)
        devs = _parse_colormgr_devices()
        if not devs:
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            lbl = Gtk.Label(label="No color-managed devices detected by colord.")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("row-subtitle")
            row.add(lbl)
            grp.add_row(row)
        else:
            for dev in devs:
                dtype = dev.get("Type", "device").capitalize()
                model = dev.get("Model") or dev.get("Device ID") or dtype
                profile = dev.get("Profile") or "Default / Automatic"
                enabled = dev.get("Enabled", "Yes")
                sub = f"{dtype}  •  Profile: {profile}  •  Enabled: {enabled}"

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=model)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                sl = Gtk.Label(label=sub)
                sl.set_xalign(0)
                sl.set_line_wrap(True)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(tl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                row.add(tbox)
                grp.add_row(row)

        devices_container.pack_start(grp, False, False, 0)
        devices_container.show_all()

    _rebuild_color_devices()
    color_box.pack_start(devices_container, False, False, 0)

    cal_group = SettingsGroup("Calibration Reminders")
    cal_group.add_row(
        SpinRow(
            "Display Recalibration Threshold (days)",
            subtitle="Days before warning that a display profile is outdated (0 = never)",
            min_val=0,
            max_val=365,
            step=15,
            settings=color_settings,
            key="recalibrate-display-threshold",
        )
    )
    cal_group.add_row(
        SpinRow(
            "Printer Recalibration Threshold (days)",
            subtitle="Days before warning that a printer profile is outdated (0 = never)",
            min_val=0,
            max_val=365,
            step=15,
            settings=color_settings,
            key="recalibrate-printer-threshold",
        )
    )
    color_box.pack_start(cal_group, False, False, 0)
    return color_box


def _build_disks_box() -> Gtk.Box:
    """Disks & Storage overview using lsblk + GNOME Disks launcher."""
    disks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    drives_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    def _launch_gnome_disks() -> None:
        try:
            subprocess.Popen(
                ["gnome-disks"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _fmt_bytes(n: int) -> str:
        val = float(n)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if val < 1024.0 or unit == "TB":
                return f"{val:.1f} {unit}"
            val /= 1024.0
        return f"{val:.1f} TB"

    def _rebuild_disks() -> None:
        for child in drives_container.get_children():
            drives_container.remove(child)

        header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_disks())
        gd_btn = Gtk.Button(label="Open GNOME Disks")
        gd_btn.get_style_context().add_class("pill-button")
        gd_btn.connect("clicked", lambda _b: _launch_gnome_disks())
        header_btns.pack_start(ref_btn, False, False, 0)
        header_btns.pack_start(gd_btn, False, False, 0)

        try:
            raw = subprocess.check_output(
                ["lsblk", "-J", "-o", "NAME,MODEL,SIZE,TRAN,ROTA,MOUNTPOINT,FSTYPE,LABEL,TYPE"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            blockdevs = json.loads(raw).get("blockdevices", [])
        except Exception:
            blockdevs = []

        disks = [d for d in blockdevs if d.get("type") == "disk"]
        if not disks:
            grp = SettingsGroup("Storage Drives", header_suffix=header_btns)
            grp.add_row(
                ActionRow(
                    "Disks Utility",
                    "Open GNOME Disks",
                    _launch_gnome_disks,
                    subtitle="Manage partitions, SMART data, and drive benchmarks",
                )
            )
            drives_container.pack_start(grp, False, False, 0)
        else:
            for idx, disk in enumerate(disks):
                model = (disk.get("model") or disk.get("name") or "Drive").strip()
                size = disk.get("size") or ""
                tran = (disk.get("tran") or "").upper()
                kind = "HDD" if disk.get("rota") else "SSD"
                meta = "  •  ".join(p for p in [size, tran, kind] if p)
                grp = SettingsGroup(
                    f"{model} ({meta})" if meta else model,
                    header_suffix=header_btns if idx == 0 else None,
                )

                parts: list[dict] = []
                def _collect_parts(node: dict) -> None:
                    for ch in node.get("children", []) or []:
                        if ch.get("type") in ("part", "crypt", "lvm"):
                            parts.append(ch)
                        _collect_parts(ch)
                _collect_parts(disk)

                if not parts:
                    row = Gtk.ListBoxRow()
                    row.set_activatable(False)
                    lbl = Gtk.Label(label=f"/dev/{disk.get('name', '')}  •  No partitions")
                    lbl.set_xalign(0)
                    lbl.get_style_context().add_class("row-subtitle")
                    row.add(lbl)
                    grp.add_row(row)
                else:
                    for part in parts:
                        pname = part.get("label") or f"/dev/{part.get('name', '')}"
                        psize = part.get("size") or ""
                        fstype = part.get("fstype") or "Unformatted"
                        mp = part.get("mountpoint") or ""
                        sub_bits = [psize, fstype]
                        if mp:
                            sub_bits.append(f"Mounted at {mp}")
                            try:
                                usage = shutil.disk_usage(mp)
                                pct = int(round((usage.used / usage.total) * 100)) if usage.total else 0
                                sub_bits.append(f"{_fmt_bytes(usage.free)} free ({pct}% used)")
                            except OSError:
                                pass
                        else:
                            sub_bits.append("Not mounted")

                        row = Gtk.ListBoxRow()
                        row.set_activatable(False)
                        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                        tl = Gtk.Label(label=pname)
                        tl.set_xalign(0)
                        tl.get_style_context().add_class("row-title")
                        sl = Gtk.Label(label="  •  ".join(b for b in sub_bits if b))
                        sl.set_xalign(0)
                        sl.set_line_wrap(True)
                        sl.get_style_context().add_class("row-subtitle")
                        tbox.pack_start(tl, False, False, 0)
                        tbox.pack_start(sl, False, False, 0)
                        row.add(tbox)
                        grp.add_row(row)

                drives_container.pack_start(grp, False, False, 0)

        drives_container.show_all()

    _rebuild_disks()
    disks_box.pack_start(drives_container, False, False, 0)
    return disks_box


def _build_tablet_box() -> Gtk.Box:
    """Graphics Tablet sub-page (Wacom/stylus detection + Cinnamon Wacom launcher)."""
    tablet_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    devs_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    def _detect_tablets() -> list[str]:
        try:
            out = subprocess.check_output(
                ["xsetwacom", "--list", "devices"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            return [line.strip() for line in out.splitlines() if line.strip()]
        except Exception:
            return []

    def _rebuild_tablets() -> None:
        for child in devs_container.get_children():
            devs_container.remove(child)

        header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_tablets())
        open_btn = Gtk.Button(label="Calibrate & Map Buttons")
        open_btn.get_style_context().add_class("pill-button")
        open_btn.connect("clicked", lambda _b: _launch_cinnamon_module("wacom"))
        header_btns.pack_start(ref_btn, False, False, 0)
        header_btns.pack_start(open_btn, False, False, 0)

        grp = SettingsGroup("Connected Tablets", header_suffix=header_btns)
        devs = _detect_tablets()
        if not devs:
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            lbl = Gtk.Label(
                label="No graphics tablet detected. Connect a Wacom or drawing tablet and click Refresh."
            )
            lbl.set_xalign(0)
            lbl.set_line_wrap(True)
            lbl.get_style_context().add_class("row-subtitle")
            row.add(lbl)
            grp.add_row(row)
        else:
            for dline in devs:
                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                lbl = Gtk.Label(label=dline)
                lbl.set_xalign(0)
                lbl.get_style_context().add_class("row-title")
                row.add(lbl)
                grp.add_row(row)

        devs_container.pack_start(grp, False, False, 0)
        devs_container.show_all()

    _rebuild_tablets()
    tablet_box.pack_start(devs_container, False, False, 0)
    return tablet_box


def _build_keyboard_box(on_open_shortcuts, on_open_layouts, on_open_xkb) -> Gtk.Box:
    """Keyboard settings sub-page (typing, repeat, cursor blink, and links to sub-pages)."""
    kbd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    kbd = safe_settings("org.cinnamon.desktop.peripherals.keyboard")
    iface = safe_settings("org.cinnamon.desktop.interface")

    typing_grp = SettingsGroup("Typing & Key Repeat")
    rep_master = SwitchRow(
        "Enable Key Repeat",
        subtitle="Repeat characters when a key is held down",
        settings=kbd,
        key="repeat",
    )
    rep_delay = ScaleRow(
        "Repeat Delay (ms)",
        subtitle="Time before a held key begins repeating",
        min_val=100,
        max_val=2000,
        step=50,
        digits=0,
        settings=kbd,
        key="delay",
    )
    rep_interval = ScaleRow(
        "Repeat Interval (ms)",
        subtitle="Delay between repeated keystrokes (lower is faster)",
        min_val=10,
        max_val=110,
        step=5,
        digits=0,
        settings=kbd,
        key="repeat-interval",
    )
    typing_grp.add_row(rep_master)
    typing_grp.add_row(rep_delay)
    typing_grp.add_row(rep_interval)

    def _sync_rep(*_a) -> None:
        on = rep_master.switch.get_active()
        rep_delay.set_sensitive(on)
        rep_interval.set_sensitive(on)

    rep_master.switch.connect("notify::active", _sync_rep)
    _sync_rep()

    typing_grp.add_row(
        SwitchRow(
            "Remember Num Lock State",
            subtitle="Restore your previous Num Lock state at login",
            settings=kbd,
            key="remember-numlock-state",
        )
    )
    blink_master = SwitchRow(
        "Cursor Blinks in Text Fields",
        settings=iface,
        key="cursor-blink",
    )
    blink_time = ScaleRow(
        "Cursor Blink Speed (ms)",
        min_val=100,
        max_val=2500,
        step=100,
        digits=0,
        settings=iface,
        key="cursor-blink-time",
    )
    typing_grp.add_row(blink_master)
    typing_grp.add_row(blink_time)

    def _sync_blink(*_a) -> None:
        blink_time.set_sensitive(blink_master.switch.get_active())

    blink_master.switch.connect("notify::active", _sync_blink)
    _sync_blink()
    kbd_box.pack_start(typing_grp, False, False, 0)

    nav_grp = SettingsGroup("Shortcuts, Layouts & Options")
    nav_grp.add_row(
        NavigationRow(
            "Keyboard Shortcuts",
            on_open_shortcuts,
            subtitle="View and modify all system shortcuts and add custom shortcuts",
            icon_name="preferences-desktop-keyboard-shortcuts-symbolic",
        )
    )
    nav_grp.add_row(
        NavigationRow(
            "Layouts",
            on_open_layouts,
            subtitle="Add, remove, reorder keyboard layouts and configure layout switching",
            icon_name="preferences-desktop-locale-symbolic",
        )
    )
    nav_grp.add_row(
        NavigationRow(
            "XKB Options",
            on_open_xkb,
            subtitle="Configure advanced XKB modifier, Caps Lock, Compose, and key behavior",
            icon_name="preferences-system-symbolic",
        )
    )
    kbd_box.pack_start(nav_grp, False, False, 0)
    return kbd_box


def _get_xkb_info():
    try:
        gi.require_version("GnomeDesktop", "3.0")
        from gi.repository import GnomeDesktop  # type: ignore[import-untyped]

        return GnomeDesktop.XkbInfo()
    except Exception:
        return None


def _build_keyboard_layouts_subpage(on_back) -> SettingsPage:
    """Dedicated Keyboard Layouts sub-page (org.cinnamon.desktop.input-sources -> sources)."""
    page = SettingsPage(
        "Keyboard Layouts",
        "Add, remove, and reorder keyboard layouts and configure how layouts switch.",
        back_label="Keyboard",
        on_back=on_back,
    )
    in_src = safe_settings("org.cinnamon.desktop.input-sources")
    iface = safe_settings("org.cinnamon.desktop.interface")
    xkb_info = _get_xkb_info()

    def _layout_display_name(layout_id: str) -> str:
        if xkb_info is not None:
            try:
                ok, display_name, _short, _xkb_layout, _xkb_var = xkb_info.get_layout_info(layout_id)
                if ok and display_name:
                    return display_name
            except Exception:
                pass
        return layout_id

    def _get_sources() -> list[tuple[str, str]]:
        if in_src is None:
            return []
        try:
            return list(in_src.get_value("sources").unpack())
        except Exception:
            return []

    def _set_sources(items: list[tuple[str, str]]) -> None:
        if in_src is None:
            return
        in_src.set_value("sources", GLib.Variant("a(ss)", items))

    list_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

    def _rebuild_layouts() -> None:
        for child in list_container.get_children():
            list_container.remove(child)

        add_btn = Gtk.Button(label="+ Add Layout…")
        add_btn.get_style_context().add_class("pill-button")
        add_btn.connect("clicked", lambda _b: _open_add_layout_dialog())

        grp = SettingsGroup("Active Layouts", header_suffix=add_btn)
        sources = _get_sources()

        if not sources:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="Using system default layout. Click '+ Add Layout…' to add custom layouts.")
            el.set_xalign(0)
            el.set_line_wrap(True)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            grp.add_row(erow)
        else:
            for idx, (stype, lid) in enumerate(sources):
                title = _layout_display_name(lid) if stype == "xkb" else f"{lid} ({stype})"
                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=title)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                sl = Gtk.Label(label=lid)
                sl.set_xalign(0)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(tl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                hbox.pack_start(tbox, True, True, 0)

                up_btn = Gtk.Button(label="↑")
                up_btn.set_valign(Gtk.Align.CENTER)
                up_btn.set_sensitive(idx > 0)
                up_btn.get_style_context().add_class("pill-button")

                down_btn = Gtk.Button(label="↓")
                down_btn.set_valign(Gtk.Align.CENTER)
                down_btn.set_sensitive(idx < len(sources) - 1)
                down_btn.get_style_context().add_class("pill-button")

                rm_btn = Gtk.Button(label="×")
                rm_btn.set_valign(Gtk.Align.CENTER)
                rm_btn.set_tooltip_text("Remove layout")
                rm_btn.get_style_context().add_class("pill-button")

                def _move(i: int, delta: int) -> None:
                    cur = _get_sources()
                    j = i + delta
                    if 0 <= i < len(cur) and 0 <= j < len(cur):
                        cur[i], cur[j] = cur[j], cur[i]
                        _set_sources(cur)
                        _rebuild_layouts()

                def _remove(i: int) -> None:
                    cur = _get_sources()
                    if 0 <= i < len(cur):
                        cur.pop(i)
                        _set_sources(cur)
                        _rebuild_layouts()

                up_btn.connect("clicked", lambda _b, i=idx: _move(i, -1))
                down_btn.connect("clicked", lambda _b, i=idx: _move(i, 1))
                rm_btn.connect("clicked", lambda _b, i=idx: _remove(i))

                hbox.pack_end(rm_btn, False, False, 0)
                hbox.pack_end(down_btn, False, False, 0)
                hbox.pack_end(up_btn, False, False, 0)
                row.add(hbox)
                grp.add_row(row)

        list_container.pack_start(grp, False, False, 0)
        list_container.show_all()

    def _open_add_layout_dialog() -> None:
        if xkb_info is None:
            return
        parent = page.get_toplevel()
        dlg = Gtk.Dialog(
            title="Add Keyboard Layout",
            transient_for=parent if isinstance(parent, Gtk.Window) else None,
            modal=True,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_ADD, Gtk.ResponseType.OK,
        )
        dlg.set_default_size(440, 460)
        area = dlg.get_content_area()
        area.set_spacing(8)
        area.set_margin_top(10)
        area.set_margin_bottom(10)
        area.set_margin_start(12)
        area.set_margin_end(12)

        search = Gtk.SearchEntry()
        search.set_placeholder_text("Search keyboard layouts…")
        area.pack_start(search, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        scroll.add(lb)
        area.pack_start(scroll, True, True, 0)

        all_layouts: list[tuple[str, str]] = []
        for lid in xkb_info.get_all_layouts():
            all_layouts.append((lid, _layout_display_name(lid)))
        all_layouts.sort(key=lambda pair: pair[1].lower())

        row_entries: list[tuple[Gtk.ListBoxRow, str, str]] = []
        for lid, dname in all_layouts:
            r = Gtk.ListBoxRow()
            r.layout_id = lid  # type: ignore[attr-defined]
            lbl = Gtk.Label(label=f"{dname}  ({lid})")
            lbl.set_xalign(0)
            lbl.set_margin_top(6)
            lbl.set_margin_bottom(6)
            lbl.set_margin_start(8)
            lbl.set_margin_end(8)
            r.add(lbl)
            lb.add(r)
            row_entries.append((r, dname.lower(), lid.lower()))

        def _filter_rows(entry: Gtk.SearchEntry) -> None:
            q = entry.get_text().strip().lower()
            for r, dn, lid_l in row_entries:
                r.set_visible(not q or q in dn or q in lid_l)

        search.connect("search-changed", _filter_rows)
        lb.connect("row-activated", lambda _lb, _r: dlg.response(Gtk.ResponseType.OK))
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            sel = lb.get_selected_row()
            if sel is not None:
                chosen_id = getattr(sel, "layout_id", None)
                if chosen_id:
                    cur = _get_sources()
                    pair = ("xkb", chosen_id)
                    if pair not in cur:
                        cur.append(pair)
                        _set_sources(cur)
                        _rebuild_layouts()
        dlg.destroy()

    if in_src is not None:
        in_src.connect("changed::sources", lambda *_a: _rebuild_layouts())
    _rebuild_layouts()
    page.add_group(list_container)

    opts_grp = SettingsGroup("Layout Options")
    opts_grp.add_row(
        SwitchRow(
            "Use Separate Layout Per Window",
            subtitle="Remember a different keyboard layout for each open window",
            settings=in_src,
            key="per-window",
        )
    )
    opts_grp.add_row(
        SwitchRow(
            "Show Country Flags for Layouts",
            subtitle="Display flags instead of text codes in the panel layout indicator",
            settings=iface,
            key="keyboard-layout-show-flags",
        )
    )
    opts_grp.add_row(
        SwitchRow(
            "Use Uppercase Layout Labels",
            settings=iface,
            key="keyboard-layout-use-upper",
        )
    )
    page.add_group(opts_grp)
    return page


def _build_xkb_options_subpage(on_back) -> SettingsPage:
    """Dedicated XKB Options sub-page (org.cinnamon.desktop.input-sources -> xkb-options)."""
    page = SettingsPage(
        "XKB Options",
        "Configure advanced XKB modifier keys, Caps Lock behavior, Compose key, and key combos.",
        back_label="Keyboard",
        on_back=on_back,
    )
    in_src = safe_settings("org.cinnamon.desktop.input-sources")
    xkb_info = _get_xkb_info()

    top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    search = Gtk.SearchEntry()
    search.set_placeholder_text("Search XKB options…")
    reset_btn = Gtk.Button(label="Reset All")
    reset_btn.get_style_context().add_class("pill-button")
    top_bar.pack_start(search, True, True, 0)
    top_bar.pack_end(reset_btn, False, False, 0)
    page.add_group(top_bar)

    if xkb_info is None:
        grp = SettingsGroup("XKB Options")
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        lbl = Gtk.Label(label="GnomeDesktop XkbInfo is not available on this system.")
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("row-subtitle")
        row.add(lbl)
        grp.add_row(row)
        page.add_group(grp)
        return page

    active_set = set(in_src.get_strv("xkb-options")) if in_src is not None else set()
    all_switches: dict[str, Gtk.Switch] = {}
    updating = {"flag": False}

    def _toggle_option(opt_id: str, enabled: bool) -> None:
        if updating["flag"] or in_src is None:
            return
        cur = list(in_src.get_strv("xkb-options"))
        if enabled and opt_id not in cur:
            cur.append(opt_id)
        elif not enabled and opt_id in cur:
            cur.remove(opt_id)
        in_src.set_strv("xkb-options", cur)

    def _on_reset_all(_b: Gtk.Button) -> None:
        if in_src is None:
            return
        in_src.set_strv("xkb-options", [])

    reset_btn.connect("clicked", _on_reset_all)

    group_expanders: list[tuple[Gtk.Expander, str, list[tuple[Gtk.ListBoxRow, str]]]] = []
    for gid in sorted(xkb_info.get_all_option_groups(), key=lambda g: (xkb_info.description_for_group(g) or g).lower()):
        gdesc = xkb_info.description_for_group(gid) or gid
        opt_ids = xkb_info.get_options_for_group(gid)
        if not opt_ids:
            continue

        exp = Gtk.Expander(label=gdesc)
        exp.get_style_context().add_class("advanced-expander")
        grp = SettingsGroup()
        rows_in_group: list[tuple[Gtk.ListBoxRow, str]] = []

        for oid in opt_ids:
            odesc = xkb_info.description_for_option(gid, oid) or oid
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            lbl = Gtk.Label(label=odesc)
            lbl.set_xalign(0)
            lbl.set_line_wrap(True)
            lbl.get_style_context().add_class("row-title")
            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(oid in active_set)
            sw.connect("notify::active", lambda s, _p, o=oid: _toggle_option(o, s.get_active()))
            all_switches[oid] = sw

            hbox.pack_start(lbl, True, True, 0)
            hbox.pack_end(sw, False, False, 0)
            row.add(hbox)
            grp.add_row(row)
            rows_in_group.append((row, f"{odesc} {oid}".lower()))

        exp.add(grp)
        page.add_group(exp)
        group_expanders.append((exp, gdesc.lower(), rows_in_group))

    if in_src is not None:
        def _sync_xkb_ext(*_a) -> None:
            updating["flag"] = True
            try:
                cur_set = set(in_src.get_strv("xkb-options"))
                for oid, sw in all_switches.items():
                    sw.set_active(oid in cur_set)
            finally:
                updating["flag"] = False

        in_src.connect("changed::xkb-options", _sync_xkb_ext)

    def _on_xkb_filter(entry: Gtk.SearchEntry) -> None:
        q = entry.get_text().strip().lower()
        for exp, gdesc_l, rows in group_expanders:
            g_match = q and q in gdesc_l
            any_vis = False
            for r, text in rows:
                vis = not q or g_match or q in text
                r.set_visible(vis)
                if vis:
                    any_vis = True
            exp.set_visible(any_vis)
            if q and any_vis:
                exp.set_expanded(True)
            elif not q:
                exp.set_expanded(False)

    search.connect("search-changed", _on_xkb_filter)
    return page


def _build_shortcuts_subpage(on_back) -> SettingsPage:
    """Dedicated Keyboard Shortcuts sub-page modeled after Cinnamon's category + bindings layout."""
    page = SettingsPage(
        "Keyboard Shortcuts",
        "Select a category, pick an action, and assign up to 3 keyboard bindings.",
        back_label="Keyboard",
        on_back=on_back,
    )

    def _fmt_accel(accel: str) -> str:
        if not accel:
            return "unassigned"
        keyval, mods = Gtk.accelerator_parse(accel)
        if keyval == 0:
            return accel
        label = Gtk.accelerator_get_label(keyval, mods)
        return label or accel

    def _humanize_key(key: str) -> str:
        return key.replace("-", " ").replace("_", " ").strip().title()

    def _capture_shortcut(title: str, on_result) -> None:
        parent = page.get_toplevel()
        dlg = Gtk.Dialog(
            title=f"Set Shortcut — {title}",
            transient_for=parent if isinstance(parent, Gtk.Window) else None,
            modal=True,
        )
        dlg.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dlg.add_button("Clear", Gtk.ResponseType.REJECT)
        dlg.set_default_size(380, 140)
        area = dlg.get_content_area()
        area.set_margin_top(18)
        area.set_margin_bottom(14)
        area.set_margin_start(18)
        area.set_margin_end(18)
        lbl = Gtk.Label(
            label="Pick an accelerator…\nPress Backspace to clear, or Escape to cancel."
        )
        lbl.set_justify(Gtk.Justification.CENTER)
        lbl.set_line_wrap(True)
        area.pack_start(lbl, True, True, 0)

        captured = {"accel": None}
        modifier_keys = {
            Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
            Gdk.KEY_Control_L, Gdk.KEY_Control_R,
            Gdk.KEY_Alt_L, Gdk.KEY_Alt_R,
            Gdk.KEY_Super_L, Gdk.KEY_Super_R,
            Gdk.KEY_Meta_L, Gdk.KEY_Meta_R,
            Gdk.KEY_ISO_Level3_Shift,
        }

        def _on_key(_d, ev: Gdk.EventKey) -> bool:
            if ev.keyval in modifier_keys:
                return True
            mods = ev.state & Gtk.accelerator_get_default_mod_mask()
            if ev.keyval == Gdk.KEY_Escape and mods == 0:
                dlg.response(Gtk.ResponseType.CANCEL)
                return True
            if ev.keyval == Gdk.KEY_BackSpace and mods == 0:
                dlg.response(Gtk.ResponseType.REJECT)
                return True
            accel = Gtk.accelerator_name(ev.keyval, mods)
            if accel:
                captured["accel"] = accel
                dlg.response(Gtk.ResponseType.OK)
            return True

        dlg.connect("key-press-event", _on_key)
        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()

        if resp == Gtk.ResponseType.OK and captured["accel"]:
            on_result(captured["accel"])
        elif resp == Gtk.ResponseType.REJECT:
            on_result("")

    # Build category data from Cinnamon's keybinding schemas
    kb_root = safe_settings("org.cinnamon.desktop.keybindings")

    def _custom_settings(cid: str) -> Gio.Settings:
        return Gio.Settings.new_with_path(
            "org.cinnamon.desktop.keybindings.custom-keybinding",
            f"/org/cinnamon/desktop/keybindings/custom-keybindings/{cid}/",
        )

    SCHEMA_CATS = [
        ("general", "General", "org.cinnamon.desktop.keybindings"),
        ("media", "System & Media", "org.cinnamon.desktop.keybindings.media-keys"),
        ("windows", "Windows & Workspaces", "org.cinnamon.desktop.keybindings.wm"),
        ("muffin", "Window Manager", "org.cinnamon.muffin.keybindings"),
    ]

    # Each entry: dict(cat_id, title, subtitle, get_bindings, set_bindings, custom_id=None)
    builtin_entries: list[dict] = []
    for cat_id, _cat_lbl, schema_id in SCHEMA_CATS:
        s_obj = safe_settings(schema_id)
        if s_obj is None:
            continue
        schema = s_obj.get_property("settings-schema")
        if schema is None:
            continue
        for key_name in sorted(schema.list_keys()):
            if key_name == "custom-list":
                continue
            skey = schema.get_key(key_name)
            if skey.get_value_type().dup_string() != "as":
                continue
            summary = skey.get_summary() or _humanize_key(key_name)
            title = summary if len(summary) <= 64 else _humanize_key(key_name)
            builtin_entries.append(
                {
                    "cat_id": cat_id,
                    "title": title,
                    "subtitle": key_name,
                    "get_bindings": lambda s=s_obj, k=key_name: list(s.get_strv(k)),
                    "set_bindings": lambda vals, s=s_obj, k=key_name: s.set_strv(k, vals),
                    "custom_id": None,
                }
            )

    def _load_custom_entries() -> list[dict]:
        entries: list[dict] = []
        if kb_root is None:
            return entries
        for cid in kb_root.get_strv("custom-list"):
            cs = _custom_settings(cid)
            cname = cs.get_string("name") or cid
            ccmd = cs.get_string("command") or ""
            entries.append(
                {
                    "cat_id": "custom",
                    "title": cname,
                    "subtitle": ccmd,
                    "get_bindings": lambda s=cs: list(s.get_strv("binding")),
                    "set_bindings": lambda vals, s=cs: s.set_strv("binding", vals),
                    "custom_id": cid,
                }
            )
        return entries

    # Top search bar
    sc_search = Gtk.SearchEntry()
    sc_search.set_placeholder_text("Search shortcuts across all categories…")
    page.add_group(sc_search)

    # Split pane: Categories (left) + Actions list (right)
    split_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)

    cat_scroll = Gtk.ScrolledWindow()
    cat_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    cat_scroll.set_size_request(190, 300)
    cat_list = Gtk.ListBox()
    cat_list.get_style_context().add_class("settings-card")
    cat_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
    cat_scroll.add(cat_list)
    split_box.pack_start(cat_scroll, False, False, 0)

    act_scroll = Gtk.ScrolledWindow()
    act_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    act_scroll.set_size_request(360, 300)
    act_list = Gtk.ListBox()
    act_list.get_style_context().add_class("settings-card")
    act_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
    act_scroll.add(act_list)
    split_box.pack_start(act_scroll, True, True, 0)

    page.add_group(split_box)

    # Bottom panel: 3-slot Keyboard Bindings for the selected action + Custom Shortcut buttons
    bindings_header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    add_custom_btn = Gtk.Button(label="+ Add Custom")
    add_custom_btn.get_style_context().add_class("pill-button")
    rm_custom_btn = Gtk.Button(label="Remove Custom")
    rm_custom_btn.get_style_context().add_class("pill-button")
    rm_custom_btn.set_sensitive(False)
    bindings_header_btns.pack_start(add_custom_btn, False, False, 0)
    bindings_header_btns.pack_start(rm_custom_btn, False, False, 0)

    bindings_grp = SettingsGroup("Keyboard Bindings (selected action)", header_suffix=bindings_header_btns)
    slot_buttons: list[Gtk.Button] = []
    for slot_idx in range(3):
        srow = Gtk.ListBoxRow()
        srow.set_activatable(False)
        sh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        sl = Gtk.Label(label=f"Binding {slot_idx + 1}")
        sl.set_xalign(0)
        sl.get_style_context().add_class("row-title")
        sbtn = Gtk.Button(label="unassigned")
        sbtn.set_valign(Gtk.Align.CENTER)
        sbtn.set_sensitive(False)
        sbtn.get_style_context().add_class("pill-button")
        sh.pack_start(sl, True, True, 0)
        sh.pack_end(sbtn, False, False, 0)
        srow.add(sh)
        bindings_grp.add_row(srow)
        slot_buttons.append(sbtn)

    page.add_group(bindings_grp)

    state: dict = {"cat_id": "general", "selected_entry": None, "selected_row_badge": None}

    def _refresh_binding_slots() -> None:
        entry = state["selected_entry"]
        if entry is None:
            for b in slot_buttons:
                b.set_label("unassigned")
                b.set_sensitive(False)
            rm_custom_btn.set_sensitive(False)
            return
        vals = entry["get_bindings"]()
        for i, b in enumerate(slot_buttons):
            acc = vals[i] if i < len(vals) else ""
            b.set_label(_fmt_accel(acc))
            b.set_sensitive(True)
        rm_custom_btn.set_sensitive(entry["custom_id"] is not None)

    for slot_idx, sbtn in enumerate(slot_buttons):
        def _on_slot_clicked(_b, idx: int = slot_idx) -> None:
            entry = state["selected_entry"]
            if entry is None:
                return

            def _apply(new_acc: str) -> None:
                vals = list(entry["get_bindings"]())
                if new_acc:
                    while len(vals) <= idx:
                        vals.append("")
                    vals[idx] = new_acc
                    vals = [v for v in vals if v]
                else:
                    if idx < len(vals):
                        vals.pop(idx)
                entry["set_bindings"](vals)
                _refresh_binding_slots()
                badge_lbl = state["selected_row_badge"]
                if badge_lbl is not None:
                    badge_lbl.set_text(_fmt_accel(vals[0]) if vals else "unassigned")

            _capture_shortcut(entry["title"], _apply)

        sbtn.connect("clicked", _on_slot_clicked)

    def _populate_actions() -> None:
        for ch in act_list.get_children():
            act_list.remove(ch)
        state["selected_entry"] = None
        state["selected_row_badge"] = None

        q = sc_search.get_text().strip().lower()
        all_entries = builtin_entries + _load_custom_entries()
        if q:
            filtered = [e for e in all_entries if q in e["title"].lower() or q in e["subtitle"].lower()]
        else:
            filtered = [e for e in all_entries if e["cat_id"] == state["cat_id"]]

        for entry in filtered:
            row = Gtk.ListBoxRow()
            row.entry_data = entry  # type: ignore[attr-defined]
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            lbl = Gtk.Label(label=entry["title"])
            lbl.set_xalign(0)
            lbl.set_ellipsize(3)
            lbl.get_style_context().add_class("row-title")
            vals = entry["get_bindings"]()
            badge = Gtk.Label(label=_fmt_accel(vals[0]) if vals else "unassigned")
            badge.get_style_context().add_class("row-subtitle")
            row.badge_lbl = badge  # type: ignore[attr-defined]
            hbox.pack_start(lbl, True, True, 0)
            hbox.pack_end(badge, False, False, 0)
            row.add(hbox)
            act_list.add(row)

        act_list.show_all()
        first = act_list.get_row_at_index(0)
        if first is not None:
            act_list.select_row(first)
        else:
            _refresh_binding_slots()

    def _on_action_selected(_lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            state["selected_entry"] = None
            state["selected_row_badge"] = None
        else:
            state["selected_entry"] = getattr(row, "entry_data", None)
            state["selected_row_badge"] = getattr(row, "badge_lbl", None)
        _refresh_binding_slots()

    act_list.connect("row-selected", _on_action_selected)

    def _on_add_custom(_b: Gtk.Button) -> None:
        if kb_root is None:
            return
        parent = page.get_toplevel()
        dlg = Gtk.Dialog(
            title="Add Custom Shortcut",
            transient_for=parent if isinstance(parent, Gtk.Window) else None,
            modal=True,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_ADD, Gtk.ResponseType.OK,
        )
        dlg.set_default_size(400, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_margin_top(12)
        area.set_margin_bottom(12)
        area.set_margin_start(14)
        area.set_margin_end(14)

        name_entry = Gtk.Entry()
        name_entry.set_placeholder_text("Shortcut name")
        cmd_entry = Gtk.Entry()
        cmd_entry.set_placeholder_text("Command (e.g. gnome-terminal)")
        for lbl_txt, w in [("Name", name_entry), ("Command", cmd_entry)]:
            lbl = Gtk.Label(label=lbl_txt)
            lbl.set_xalign(0)
            area.pack_start(lbl, False, False, 0)
            area.pack_start(w, False, False, 0)

        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            name_val = name_entry.get_text().strip()
            cmd_val = cmd_entry.get_text().strip()
            if name_val and cmd_val:
                existing = list(kb_root.get_strv("custom-list"))
                idx = 0
                while f"custom{idx}" in existing:
                    idx += 1
                new_id = f"custom{idx}"
                cs = _custom_settings(new_id)
                cs.set_string("name", name_val)
                cs.set_string("command", cmd_val)
                cs.set_strv("binding", [])
                existing.append(new_id)
                kb_root.set_strv("custom-list", existing)
                state["cat_id"] = "custom"
                _populate_actions()
        dlg.destroy()

    def _on_remove_custom(_b: Gtk.Button) -> None:
        entry = state["selected_entry"]
        if kb_root is None or entry is None or entry["custom_id"] is None:
            return
        cur_list = [x for x in kb_root.get_strv("custom-list") if x != entry["custom_id"]]
        kb_root.set_strv("custom-list", cur_list)
        _populate_actions()

    add_custom_btn.connect("clicked", _on_add_custom)
    rm_custom_btn.connect("clicked", _on_remove_custom)

    # Populate categories list
    for cid, clbl in [
        ("general", "General"),
        ("media", "System & Media"),
        ("windows", "Windows & Workspaces"),
        ("muffin", "Window Manager"),
        ("custom", "Custom Shortcuts"),
    ]:
        crow = Gtk.ListBoxRow()
        crow.cat_id = cid  # type: ignore[attr-defined]
        cl = Gtk.Label(label=clbl)
        cl.set_xalign(0)
        cl.get_style_context().add_class("row-title")
        crow.add(cl)
        cat_list.add(crow)

    def _on_cat_selected(_lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is not None:
            state["cat_id"] = getattr(row, "cat_id", "general")
            _populate_actions()

    cat_list.connect("row-selected", _on_cat_selected)
    sc_search.connect("search-changed", lambda _e: _populate_actions())

    first_cat = cat_list.get_row_at_index(0)
    if first_cat is not None:
        cat_list.select_row(first_cat)
    return page


def _build_mouse_touchpad_box() -> Gtk.Box:
    """Mouse and Touchpad sub-page with Mouse and Touchpad pill tabs."""
    mt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    mouse = safe_settings("org.cinnamon.desktop.peripherals.mouse")
    touchpad = safe_settings("org.cinnamon.desktop.peripherals.touchpad")
    iface = safe_settings("org.cinnamon.desktop.interface")

    tabs_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    tabs_bar.set_halign(Gtk.Align.START)
    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(140)

    # --- Mouse tab ---
    mouse_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    m_gen = SettingsGroup("General")
    m_gen.add_row(
        SwitchRow(
            "Left-Handed",
            subtitle="Swap primary and secondary mouse buttons",
            settings=mouse,
            key="left-handed",
        )
    )
    m_gen.add_row(
        SwitchRow(
            "Reverse Scrolling Direction",
            subtitle="Scroll content in the direction of finger movement (Natural Scrolling)",
            settings=mouse,
            key="natural-scroll",
        )
    )
    m_gen.add_row(
        SwitchRow(
            "Middle-Click Emulation",
            subtitle="Emulate middle click by pressing left and right buttons together",
            settings=mouse,
            key="middle-click-emulation",
        )
    )
    m_gen.add_row(
        SwitchRow(
            "Locate Pointer on Ctrl",
            subtitle="Highlight the mouse pointer when pressing the Control key",
            settings=mouse,
            key="locate-pointer",
        )
    )
    m_gen.add_row(
        ScaleRow(
            "Pointer Size (px)",
            subtitle="Adjust the size of the mouse cursor",
            min_val=16,
            max_val=64,
            step=4,
            digits=0,
            settings=iface,
            key="cursor-size",
        )
    )
    mouse_box.pack_start(m_gen, False, False, 0)

    m_spd = SettingsGroup("Pointer Speed & Sensitivity")
    m_spd.add_row(
        ScaleRow(
            "Pointer Speed",
            subtitle="Adjust mouse movement speed",
            min_val=-1.0,
            max_val=1.0,
            step=0.05,
            digits=2,
            settings=mouse,
            key="speed",
        )
    )
    m_spd.add_row(
        ComboRow(
            "Acceleration Profile",
            [
                ("default", "Device Default"),
                ("adaptive", "Adaptive"),
                ("flat", "Constant (Flat)"),
            ],
            subtitle="Choose how pointer acceleration behaves",
            settings=mouse,
            key="accel-profile",
        )
    )
    m_spd.add_row(
        ScaleRow(
            "Double-Click Timeout (ms)",
            subtitle="Maximum time between clicks for a double-click",
            min_val=100,
            max_val=1000,
            step=25,
            digits=0,
            settings=mouse,
            key="double-click",
        )
    )
    m_spd.add_row(
        ScaleRow(
            "Drag-and-Drop Threshold (px)",
            subtitle="Distance the pointer must move before starting a drag",
            min_val=1,
            max_val=32,
            step=1,
            digits=0,
            settings=mouse,
            key="drag-threshold",
        )
    )
    mouse_box.pack_start(m_spd, False, False, 0)

    # --- Touchpad tab ---
    tp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    tp_gen = SettingsGroup("General")
    tp_gen.add_row(
        ComboRow(
            "Touchpad",
            [
                ("enabled", "Enabled"),
                ("disabled", "Disabled"),
                ("disabled-on-external-mouse", "Disabled When Mouse Connected"),
            ],
            subtitle="Control when the touchpad is active",
            settings=touchpad,
            key="send-events",
        )
    )
    tp_gen.add_row(
        SwitchRow(
            "Disable Touchpad While Typing",
            subtitle="Prevent accidental cursor jumps while typing",
            settings=touchpad,
            key="disable-while-typing",
        )
    )
    tp_gen.add_row(
        SwitchRow(
            "Tap to Click",
            subtitle="Tap the touchpad to click instead of pressing down",
            settings=touchpad,
            key="tap-to-click",
        )
    )
    tp_gen.add_row(
        SwitchRow(
            "Tap and Drag",
            subtitle="Double-tap and hold to drag items",
            settings=touchpad,
            key="tap-and-drag",
        )
    )
    tp_gen.add_row(
        ComboRow(
            "Click Method",
            [
                ("default", "Device Default"),
                ("areas", "Emulate Right Click (Bottom-Right Area)"),
                ("fingers", "Multiple Fingers (Two-Finger Right Click)"),
                ("none", "None"),
            ],
            settings=touchpad,
            key="click-method",
        )
    )
    tp_gen.add_row(
        ComboRow(
            "Button Orientation",
            [
                ("mouse", "Same as Mouse"),
                ("right", "Right-Handed"),
                ("left", "Left-Handed"),
            ],
            settings=touchpad,
            key="left-handed",
        )
    )
    tp_box.pack_start(tp_gen, False, False, 0)

    tp_scr = SettingsGroup("Scrolling & Speed")
    tp_scr.add_row(
        SwitchRow(
            "Two-Finger Scrolling",
            subtitle="Scroll by dragging two fingers across the touchpad",
            settings=touchpad,
            key="two-finger-scrolling-enabled",
        )
    )
    tp_scr.add_row(
        SwitchRow(
            "Edge Scrolling",
            subtitle="Scroll by dragging a finger along the right edge",
            settings=touchpad,
            key="edge-scrolling-enabled",
        )
    )
    tp_scr.add_row(
        SwitchRow(
            "Reverse Scrolling Direction",
            subtitle="Scroll content in the direction of finger movement",
            settings=touchpad,
            key="natural-scroll",
        )
    )
    tp_scr.add_row(
        ScaleRow(
            "Touchpad Pointer Speed",
            min_val=-1.0,
            max_val=1.0,
            step=0.05,
            digits=2,
            settings=touchpad,
            key="speed",
        )
    )
    tp_box.pack_start(tp_scr, False, False, 0)

    first_btn: Gtk.RadioButton | None = None
    for tid, tlbl, twidget in [("mouse", "Mouse", mouse_box), ("touchpad", "Touchpad", tp_box)]:
        sub_stack.add_named(twidget, tid)
        tbtn = Gtk.RadioButton.new_with_label_from_widget(first_btn, tlbl)
        tbtn.set_mode(False)
        tbtn.get_style_context().add_class("family-pill-btn")
        if first_btn is None:
            first_btn = tbtn
            tbtn.set_active(True)
        tbtn.connect(
            "toggled",
            lambda b, name=tid: sub_stack.set_visible_child_name(name) if b.get_active() else None,
        )
        tabs_bar.pack_start(tbtn, False, False, 0)

    mt_box.pack_start(tabs_bar, False, False, 0)
    mt_box.pack_start(sub_stack, False, False, 0)
    return mt_box


def _build_network_box() -> Gtk.Box:
    """Native Network sub-page powered by NetworkManager (nmcli) + proxy settings."""
    net_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    proxy_settings = safe_settings("org.gnome.system.proxy")
    content_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    net_box.pack_start(content_container, False, False, 0)

    def _run_nmcli(args: list[str], timeout: int = 5) -> tuple[bool, str]:
        try:
            out = subprocess.check_output(
                ["nmcli", *args],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
            return True, out.strip()
        except Exception as exc:
            return False, str(exc)

    def _launch_nm_editor() -> None:
        try:
            subprocess.Popen(
                ["nm-connection-editor"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            _launch_cinnamon_module("network")

    def _connect_wifi(ssid: str, secured: bool) -> None:
        # First try connecting using a saved profile
        ok, _out = _run_nmcli(["dev", "wifi", "connect", ssid], timeout=12)
        if ok:
            _rebuild_network()
            return
        if not secured:
            _rebuild_network()
            return

        # Prompt for Wi-Fi password
        parent = net_box.get_toplevel()
        dlg = Gtk.Dialog(
            title=f"Connect to {ssid}",
            transient_for=parent if isinstance(parent, Gtk.Window) else None,
            modal=True,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            "Connect", Gtk.ResponseType.OK,
        )
        dlg.set_default_size(360, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_margin_top(12)
        area.set_margin_bottom(12)
        area.set_margin_start(14)
        area.set_margin_end(14)

        lbl = Gtk.Label(label=f"Enter password for \"{ssid}\":")
        lbl.set_xalign(0)
        pw_entry = Gtk.Entry()
        pw_entry.set_visibility(False)
        pw_entry.set_activates_default(True)
        show_chk = Gtk.CheckButton(label="Show password")
        show_chk.connect("toggled", lambda c: pw_entry.set_visibility(c.get_active()))

        area.pack_start(lbl, False, False, 0)
        area.pack_start(pw_entry, False, False, 0)
        area.pack_start(show_chk, False, False, 0)
        dlg.set_default_response(Gtk.ResponseType.OK)
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            pw = pw_entry.get_text()
            if pw:
                _run_nmcli(["dev", "wifi", "connect", ssid, "password", pw], timeout=15)
        dlg.destroy()
        _rebuild_network()

    def _rebuild_network() -> None:
        for child in content_container.get_children():
            content_container.remove(child)

        header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_network())
        ed_btn = Gtk.Button(label="Connection Editor")
        ed_btn.get_style_context().add_class("pill-button")
        ed_btn.connect("clicked", lambda _b: _launch_nm_editor())
        header_btns.pack_start(ref_btn, False, False, 0)
        header_btns.pack_start(ed_btn, False, False, 0)

        ok_net, net_state = _run_nmcli(["networking"])
        ok_wifi, wifi_state = _run_nmcli(["radio", "wifi"])
        net_on = ok_net and net_state.lower() == "enabled"
        wifi_on = ok_wifi and wifi_state.lower() == "enabled"

        # Status & Radio controls
        ctrl_grp = SettingsGroup("Networking", header_suffix=header_btns)

        def _make_toggle(title: str, subtitle: str, initial: bool, sensitive: bool, on_toggle) -> Gtk.ListBoxRow:
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tl = Gtk.Label(label=title)
            tl.set_xalign(0)
            tl.get_style_context().add_class("row-title")
            sl = Gtk.Label(label=subtitle)
            sl.set_xalign(0)
            sl.get_style_context().add_class("row-subtitle")
            tbox.pack_start(tl, False, False, 0)
            tbox.pack_start(sl, False, False, 0)
            hbox.pack_start(tbox, True, True, 0)
            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(initial)
            sw.set_sensitive(sensitive)
            sw.connect("notify::active", lambda s, _p: on_toggle(s.get_active()))
            hbox.pack_end(sw, False, False, 0)
            row.add(hbox)
            return row

        ctrl_grp.add_row(
            _make_toggle(
                "Enable Networking",
                "Master switch for all wired and wireless network connections",
                net_on,
                ok_net,
                lambda on: (_run_nmcli(["networking", "on" if on else "off"]), GLib.timeout_add(400, lambda: (_rebuild_network(), False)[1])),
            )
        )
        ctrl_grp.add_row(
            _make_toggle(
                "Wi-Fi",
                "Enable wireless networking",
                wifi_on,
                ok_wifi and net_on,
                lambda on: (_run_nmcli(["radio", "wifi", "on" if on else "off"]), GLib.timeout_add(500, lambda: (_rebuild_network(), False)[1])),
            )
        )
        content_container.pack_start(ctrl_grp, False, False, 0)

        # Network Devices (Wired, Wi-Fi, Wi-Fi P2P, Loopback, etc.)
        dev_grp = SettingsGroup("Network Devices")
        ok_dev, dev_out = _run_nmcli(["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev", "status"])
        dev_lines = [ln for ln in dev_out.splitlines() if ln.strip()] if ok_dev else []
        type_labels = {
            "ethernet": "Wired",
            "wifi": "Wi-Fi",
            "wifi-p2p": "Wi-Fi P2P",
            "loopback": "Loopback",
            "tun": "VPN / Tunnel",
            "wireguard": "WireGuard VPN",
            "bridge": "Bridge",
        }
        if not dev_lines:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No network devices detected by NetworkManager.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            dev_grp.add_row(erow)
        else:
            for ln in dev_lines:
                parts = ln.split(":")
                dname = parts[0] if len(parts) > 0 else ""
                dtype = parts[1] if len(parts) > 1 else ""
                dstate = parts[2] if len(parts) > 2 else ""
                dconn = parts[3] if len(parts) > 3 else ""
                pretty_type = type_labels.get(dtype, dtype.capitalize() or "Device")

                ip_str = ""
                if dname and dstate.startswith("connected"):
                    ok_ip, ip_out = _run_nmcli(["-t", "-f", "IP4.ADDRESS", "dev", "show", dname])
                    if ok_ip and ip_out:
                        first_ip = ip_out.splitlines()[0].split(":", 1)[-1].strip()
                        if first_ip:
                            ip_str = first_ip

                title = f"{pretty_type} ({dname})" if dname else pretty_type
                sub_bits = [dstate.capitalize()]
                if dconn and dconn != "--":
                    sub_bits.append(dconn)
                if ip_str:
                    sub_bits.append(ip_str)
                sub = "  •  ".join(b for b in sub_bits if b)

                is_connected = dstate.startswith("connected")
                can_toggle = dstate not in ("unavailable", "unmanaged") and bool(dname)

                # Look up connection UUID if active so the Settings button opens that profile directly
                conn_uuid = ""
                if dconn and dconn != "--":
                    ok_u, u_out = _run_nmcli(["-t", "-f", "UUID", "connection", "show", dconn])
                    if ok_u and u_out:
                        conn_uuid = u_out.splitlines()[0].strip()

                def _open_dev_settings(_b: Gtk.Button, uuid: str = conn_uuid) -> None:
                    cmd = ["nm-connection-editor", f"--edit={uuid}"] if uuid else ["nm-connection-editor"]
                    try:
                        subprocess.Popen(
                            cmd,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                    except FileNotFoundError:
                        _launch_cinnamon_module("network")

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=title)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                sl = Gtk.Label(label=sub)
                sl.set_xalign(0)
                sl.set_line_wrap(True)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(tl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                hbox.pack_start(tbox, True, True, 0)

                sw = Gtk.Switch()
                sw.set_valign(Gtk.Align.CENTER)
                sw.set_active(is_connected)
                sw.set_sensitive(can_toggle)

                def _on_dev_toggle(s: Gtk.Switch, _p, dev: str = dname, dt: str = dtype) -> None:
                    on = s.get_active()
                    if dt == "wifi":
                        _run_nmcli(["radio", "wifi", "on" if on else "off"])
                    else:
                        _run_nmcli(["dev", "connect" if on else "disconnect", dev], timeout=10)
                    GLib.timeout_add(450, lambda: (_rebuild_network(), False)[1])

                sw.connect("notify::active", _on_dev_toggle)

                cfg_btn = Gtk.Button()
                cfg_btn.set_valign(Gtk.Align.CENTER)
                cfg_btn.set_tooltip_text(f"Configure {pretty_type} settings")
                cfg_btn.get_style_context().add_class("pill-button")
                cfg_btn.add(Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.MENU))
                cfg_btn.connect("clicked", _open_dev_settings)

                hbox.pack_end(cfg_btn, False, False, 0)
                hbox.pack_end(sw, False, False, 0)
                row.add(hbox)
                dev_grp.add_row(row)
        content_container.pack_start(dev_grp, False, False, 0)

        # Active Connections
        active_grp = SettingsGroup("Active Connections")
        ok_act, act_out = _run_nmcli(["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"])
        act_lines = [ln for ln in act_out.splitlines() if ln.strip()] if ok_act else []
        if not act_lines:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No active network connections.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            active_grp.add_row(erow)
        else:
            for ln in act_lines:
                parts = ln.split(":")
                cname = parts[0] if len(parts) > 0 else "Connection"
                ctype = parts[1] if len(parts) > 1 else ""
                cdev = parts[2] if len(parts) > 2 else ""
                if ctype == "loopback":
                    continue
                ip_str = ""
                if cdev:
                    ok_ip, ip_out = _run_nmcli(["-t", "-f", "IP4.ADDRESS", "dev", "show", cdev])
                    if ok_ip and ip_out:
                        first_ip = ip_out.splitlines()[0].split(":", 1)[-1].strip()
                        if first_ip:
                            ip_str = first_ip
                sub = "  •  ".join(p for p in [ctype, cdev, ip_str] if p)
                active_grp.add_row(
                    ActionRow(
                        cname,
                        "Disconnect",
                        lambda n=cname: (_run_nmcli(["connection", "down", n]), _rebuild_network()),
                        subtitle=sub,
                    )
                )
        content_container.pack_start(active_grp, False, False, 0)

        # Wi-Fi Networks (if Wi-Fi is on)
        if wifi_on:
            wifi_grp = SettingsGroup("Wi-Fi Networks")
            ok_w, w_out = _run_nmcli(["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"])
            seen_ssids: set[str] = set()
            aps: list[tuple[bool, str, int, str]] = []
            if ok_w:
                for ln in w_out.splitlines():
                    parts = ln.split(":")
                    if len(parts) < 4:
                        continue
                    in_use = parts[0].strip() == "*"
                    ssid = parts[1].strip()
                    if not ssid or ssid in seen_ssids:
                        continue
                    seen_ssids.add(ssid)
                    try:
                        sig = int(parts[2].strip())
                    except ValueError:
                        sig = 0
                    sec = parts[3].strip() or "Open"
                    aps.append((in_use, ssid, sig, sec))
            aps.sort(key=lambda a: (not a[0], -a[2], a[1].lower()))

            if not aps:
                erow = Gtk.ListBoxRow()
                erow.set_activatable(False)
                el = Gtk.Label(label="No Wi-Fi networks found.")
                el.set_xalign(0)
                el.get_style_context().add_class("row-subtitle")
                erow.add(el)
                wifi_grp.add_row(erow)
            else:
                for in_use, ssid, sig, sec in aps[:12]:
                    sub = f"Connected  •  Signal {sig}%  •  {sec}" if in_use else f"Signal {sig}%  •  {sec}"
                    if in_use:
                        row = Gtk.ListBoxRow()
                        row.set_activatable(False)
                        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                        tl = Gtk.Label(label=ssid)
                        tl.set_xalign(0)
                        tl.get_style_context().add_class("row-title")
                        sl = Gtk.Label(label=sub)
                        sl.set_xalign(0)
                        sl.get_style_context().add_class("row-subtitle")
                        tbox.pack_start(tl, False, False, 0)
                        tbox.pack_start(sl, False, False, 0)
                        row.add(tbox)
                        wifi_grp.add_row(row)
                    else:
                        wifi_grp.add_row(
                            ActionRow(
                                ssid,
                                "Connect",
                                lambda s=ssid, is_sec=(sec != "Open"): _connect_wifi(s, is_sec),
                                subtitle=sub,
                            )
                        )
            content_container.pack_start(wifi_grp, False, False, 0)

        content_container.show_all()

    _rebuild_network()

    # Network Proxy group
    proxy_grp = SettingsGroup("Network Proxy")
    proxy_grp.add_row(
        ComboRow(
            "Proxy Mode",
            [
                ("none", "None (Direct Connection)"),
                ("manual", "Manual"),
                ("auto", "Automatic (PAC URL)"),
            ],
            subtitle="Configure system-wide HTTP/HTTPS/SOCKS proxy mode",
            settings=proxy_settings,
            key="mode",
        )
    )
    net_box.pack_start(proxy_grp, False, False, 0)
    return net_box


def _build_power_box() -> Gtk.Box:
    """Power Management sub-page (Batteries/Devices, Power Mode, sleep timers, lid/button, dimming)."""
    pwr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    pwr = safe_settings("org.cinnamon.settings-daemon.plugins.power")

    # --- Batteries & Devices (UPower D-Bus) ---
    upower_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    def _query_upower_devices() -> tuple[list[dict], list[dict]]:
        batteries: list[dict] = []
        peripherals: list[dict] = []
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            res = bus.call_sync(
                "org.freedesktop.UPower",
                "/org/freedesktop/UPower",
                "org.freedesktop.UPower",
                "EnumerateDevices",
                None,
                GLib.VariantType.new("(ao)"),
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            paths = res.unpack()[0]
        except Exception:
            return batteries, peripherals

        state_map = {
            1: "Charging",
            2: "Discharging",
            3: "Empty",
            4: "Fully charged",
            5: "Not charging",
            6: "Pending discharge",
        }
        icon_map = {
            2: "battery-good-symbolic",
            5: "input-mouse-symbolic",
            6: "input-keyboard-symbolic",
            17: "audio-headphones-symbolic",
            18: "audio-headset-symbolic",
        }

        for dpath in paths:
            try:
                p_res = bus.call_sync(
                    "org.freedesktop.UPower",
                    dpath,
                    "org.freedesktop.DBus.Properties",
                    "GetAll",
                    GLib.Variant("(s)", ("org.freedesktop.UPower.Device",)),
                    GLib.VariantType.new("(a{sv})"),
                    Gio.DBusCallFlags.NONE,
                    2000,
                    None,
                )
                props = p_res.unpack()[0]
            except Exception:
                continue

            dtype = int(props.get("Type", 0))
            if dtype == 1:  # Line Power (AC adapter)
                continue
            if not props.get("IsPresent", True):
                continue

            vendor = str(props.get("Vendor", "")).strip()
            model = str(props.get("Model", "")).strip()
            name = f"{vendor} {model}".strip() if vendor and model and vendor.lower() not in model.lower() else (model or vendor or "Battery")
            pct = float(props.get("Percentage", 0.0))
            state_txt = state_map.get(int(props.get("State", 0)), "")
            ico = icon_map.get(dtype, "battery-good-symbolic")

            item = {"name": name, "pct": pct, "state": state_txt, "icon": ico}
            if dtype == 2:
                batteries.append(item)
            else:
                peripherals.append(item)
        return batteries, peripherals

    def _make_battery_row(item: dict) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        outer.set_valign(Gtk.Align.CENTER)

        ico = Gtk.Image.new_from_icon_name(item["icon"], Gtk.IconSize.DND)
        ico.set_pixel_size(26)
        outer.pack_start(ico, False, False, 0)

        name_lbl = Gtk.Label(label=item["name"])
        name_lbl.set_xalign(0)
        name_lbl.set_ellipsize(3)
        name_lbl.set_size_request(180, -1)
        name_lbl.get_style_context().add_class("row-title")
        outer.pack_start(name_lbl, False, False, 0)

        pct_int = max(0, min(100, int(round(item["pct"]))))
        pct_lbl = Gtk.Label(label=f"{pct_int}%")
        pct_lbl.set_size_request(42, -1)
        pct_lbl.get_style_context().add_class("row-title")
        outer.pack_start(pct_lbl, False, False, 0)

        bar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        bar_box.set_valign(Gtk.Align.CENTER)
        level = Gtk.LevelBar.new_for_interval(0.0, 10.0)
        level.set_mode(Gtk.LevelBarMode.DISCRETE)
        level.set_value(round(pct_int / 10.0))
        level.set_hexpand(True)
        bar_box.pack_start(level, False, False, 0)

        if item["state"]:
            st_lbl = Gtk.Label(label=item["state"])
            st_lbl.set_xalign(1.0)
            st_lbl.get_style_context().add_class("row-subtitle")
            bar_box.pack_start(st_lbl, False, False, 0)

        outer.pack_start(bar_box, True, True, 0)
        row.add(outer)
        return row

    def _rebuild_upower() -> None:
        for ch in upower_container.get_children():
            upower_container.remove(ch)

        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_upower())

        batts, devs = _query_upower_devices()
        if batts:
            b_grp = SettingsGroup("Batteries", header_suffix=ref_btn)
            for b in batts:
                b_grp.add_row(_make_battery_row(b))
            upower_container.pack_start(b_grp, False, False, 0)
        if devs:
            d_grp = SettingsGroup("Devices", header_suffix=ref_btn if not batts else None)
            for d in devs:
                d_grp.add_row(_make_battery_row(d))
            upower_container.pack_start(d_grp, False, False, 0)
        upower_container.show_all()

    _rebuild_upower()
    pwr_box.pack_start(upower_container, False, False, 0)

    # Helper for int timeout combos (seconds)
    def _make_int_combo_row(
        title: str,
        subtitle: str,
        options: list[tuple[int, str]],
        key: str,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tl = Gtk.Label(label=title)
        tl.set_xalign(0)
        tl.get_style_context().add_class("row-title")
        tbox.pack_start(tl, False, False, 0)
        if subtitle:
            sl = Gtk.Label(label=subtitle)
            sl.set_xalign(0)
            sl.get_style_context().add_class("row-subtitle")
            tbox.pack_start(sl, False, False, 0)
        hbox.pack_start(tbox, True, True, 0)

        cb = Gtk.ComboBoxText()
        for val, lbl in options:
            cb.append(str(val), lbl)
        cb.set_valign(Gtk.Align.CENTER)

        if pwr is not None:
            cur = str(pwr.get_int(key))
            if cur not in {str(v) for v, _ in options}:
                cb.append(cur, f"{cur} seconds")
            cb.set_active_id(cur)
            upd = {"flag": False}

            def _on_ch(c: Gtk.ComboBoxText) -> None:
                if upd["flag"]:
                    return
                v = c.get_active_id()
                if v is not None:
                    pwr.set_int(key, int(v))

            def _on_ext(s, k) -> None:
                upd["flag"] = True
                cb.set_active_id(str(s.get_int(k)))
                upd["flag"] = False

            cb.connect("changed", _on_ch)
            pwr.connect(f"changed::{key}", _on_ext)
        else:
            cb.set_sensitive(False)

        hbox.pack_end(cb, False, False, 0)
        row.add(hbox)
        return row

    # --- Power Mode (powerprofilesctl) ---
    try:
        cur_prof = subprocess.check_output(
            ["powerprofilesctl", "get"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        ).strip()
        list_out = subprocess.check_output(
            ["powerprofilesctl", "list"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        avail_profs: list[str] = []
        for ln in list_out.splitlines():
            clean = ln.strip().lstrip("*").strip()
            if clean.endswith(":") and clean[:-1] in ("power-saver", "balanced", "performance"):
                avail_profs.append(clean[:-1])
    except Exception:
        cur_prof = ""
        avail_profs = []

    if avail_profs:
        prof_labels = {
            "power-saver": "Power Saver",
            "balanced": "Balanced",
            "performance": "Performance",
        }
        pm_grp = SettingsGroup("Power Mode")
        pm_row = Gtk.ListBoxRow()
        pm_row.set_activatable(False)
        pm_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pm_hbox.set_halign(Gtk.Align.CENTER)
        first_pm: Gtk.RadioButton | None = None
        for pid in avail_profs:
            btn = Gtk.RadioButton.new_with_label_from_widget(first_pm, prof_labels.get(pid, pid))
            btn.set_mode(False)
            btn.get_style_context().add_class("family-pill-btn")
            if first_pm is None:
                first_pm = btn
            if pid == cur_prof:
                btn.set_active(True)

            def _on_pm(b: Gtk.RadioButton, p: str = pid) -> None:
                if b.get_active():
                    try:
                        subprocess.Popen(
                            ["powerprofilesctl", "set", p],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                    except FileNotFoundError:
                        pass

            btn.connect("toggled", _on_pm)
            pm_hbox.pack_start(btn, False, False, 0)
        pm_row.add(pm_hbox)
        pm_grp.add_row(pm_row)
        pwr_box.pack_start(pm_grp, False, False, 0)

    # --- Sleep & Screen Timeouts ---
    TIMEOUT_OPTS = [
        (0, "Never"),
        (300, "5 minutes"),
        (600, "10 minutes"),
        (900, "15 minutes"),
        (1800, "30 minutes"),
        (2700, "45 minutes"),
        (3600, "1 hour"),
        (7200, "2 hours"),
    ]
    sleep_grp = SettingsGroup("Power & Sleep Timers")
    sleep_grp.add_row(
        _make_int_combo_row("Turn Off Screen When Inactive (Plugged In)", "", TIMEOUT_OPTS, "sleep-display-ac")
    )
    sleep_grp.add_row(
        _make_int_combo_row("Turn Off Screen When Inactive (On Battery)", "", TIMEOUT_OPTS, "sleep-display-battery")
    )
    sleep_grp.add_row(
        _make_int_combo_row("Suspend When Inactive (Plugged In)", "", TIMEOUT_OPTS, "sleep-inactive-ac-timeout")
    )
    sleep_grp.add_row(
        _make_int_combo_row("Suspend When Inactive (On Battery)", "", TIMEOUT_OPTS, "sleep-inactive-battery-timeout")
    )
    pwr_box.pack_start(sleep_grp, False, False, 0)

    # --- Buttons & Lid Actions ---
    act_grp = SettingsGroup("Buttons & Lid")
    act_grp.add_row(
        ComboRow(
            "When Power Button Is Pressed",
            [
                ("interactive", "Ask"),
                ("suspend", "Suspend"),
                ("hibernate", "Hibernate"),
                ("shutdown", "Shut Down Immediately"),
                ("nothing", "Do Nothing"),
            ],
            settings=pwr,
            key="button-power",
        )
    )
    lid_opts = [
        ("suspend", "Suspend"),
        ("hibernate", "Hibernate"),
        ("shutdown", "Shut Down"),
        ("blank", "Lock Screen"),
        ("nothing", "Do Nothing"),
    ]
    act_grp.add_row(
        ComboRow("When Lid Is Closed (Plugged In)", lid_opts, settings=pwr, key="lid-close-ac-action")
    )
    act_grp.add_row(
        ComboRow("When Lid Is Closed (On Battery)", lid_opts, settings=pwr, key="lid-close-battery-action")
    )
    act_grp.add_row(
        SwitchRow(
            "Perform Lid Action With External Monitor",
            subtitle="Still suspend or shut down when closing the lid with an external display attached",
            settings=pwr,
            key="lid-close-suspend-with-external-monitor",
        )
    )
    act_grp.add_row(
        SwitchRow(
            "Lock Screen on Suspend",
            subtitle="Require password when waking from suspend",
            settings=pwr,
            key="lock-on-suspend",
        )
    )
    act_grp.add_row(
        ComboRow(
            "When Battery Is Critically Low",
            [
                ("suspend", "Suspend"),
                ("hibernate", "Hibernate"),
                ("shutdown", "Shut Down"),
                ("nothing", "Do Nothing"),
            ],
            settings=pwr,
            key="critical-battery-action",
        )
    )
    pwr_box.pack_start(act_grp, False, False, 0)

    # --- Brightness & Dimming ---
    dim_grp = SettingsGroup("Screen Dimming")
    dim_grp.add_row(SwitchRow("Dim Screen When Inactive (Plugged In)", settings=pwr, key="idle-dim-ac"))
    dim_grp.add_row(SwitchRow("Dim Screen When Inactive (On Battery)", settings=pwr, key="idle-dim-battery"))
    dim_grp.add_row(
        ScaleRow(
            "Idle Brightness (%)",
            min_val=5,
            max_val=100,
            step=5,
            digits=0,
            settings=pwr,
            key="idle-brightness",
        )
    )
    dim_grp.add_row(
        SpinRow(
            "Idle Dim Delay (seconds)",
            min_val=10,
            max_val=600,
            step=10,
            settings=pwr,
            key="idle-dim-time",
        )
    )
    pwr_box.pack_start(dim_grp, False, False, 0)

    # --- Battery Notifications ---
    batt_notif = SettingsGroup("Device Battery Notifications")
    batt_notif.add_row(SwitchRow("Wireless Keyboard", settings=pwr, key="power-notifications-for-keyboard"))
    batt_notif.add_row(SwitchRow("Wireless Mouse", settings=pwr, key="power-notifications-for-mouse"))
    batt_notif.add_row(SwitchRow("Other Peripheral Devices", settings=pwr, key="power-notifications-for-other-devices"))
    pwr_box.pack_start(batt_notif, False, False, 0)
    return pwr_box


def _build_printers_box() -> Gtk.Box:
    """Native CUPS Printers sub-page (printers, default, pause/resume, test page, print queue)."""
    pr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    content_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    pr_box.pack_start(content_container, False, False, 0)

    def _run_cmd(cmd: list[str], timeout: int = 4) -> tuple[bool, str]:
        try:
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=timeout)
            return True, out.strip()
        except Exception as exc:
            return False, str(exc)

    def _launch_scp() -> None:
        try:
            subprocess.Popen(
                ["system-config-printer"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _parse_printers() -> tuple[str, list[dict]]:
        default_printer = ""
        ok_d, d_out = _run_cmd(["lpstat", "-d"])
        if ok_d and ":" in d_out:
            default_printer = d_out.split(":", 1)[1].strip()

        printers: list[dict] = []
        ok_p, p_out = _run_cmd(["lpstat", "-p"])
        if ok_p:
            for ln in p_out.splitlines():
                if not ln.startswith("printer "):
                    continue
                parts = ln.split()
                if len(parts) < 2:
                    continue
                name = parts[1]
                low = ln.lower()
                paused = "disabled" in low
                if paused:
                    status = "Paused"
                elif "now printing" in low:
                    status = "Printing"
                else:
                    status = "Idle"
                printers.append(
                    {
                        "name": name,
                        "status": status,
                        "paused": paused,
                        "is_default": name == default_printer,
                    }
                )
        return default_printer, printers

    def _parse_jobs() -> list[tuple[str, str]]:
        ok_j, j_out = _run_cmd(["lpstat", "-o"])
        if not ok_j or not j_out:
            return []
        jobs: list[tuple[str, str]] = []
        for ln in j_out.splitlines():
            parts = ln.split()
            if parts:
                jobs.append((parts[0], ln.strip()))
        return jobs

    def _print_test_page(printer_name: str) -> None:
        test_candidates = [
            Path("/usr/share/cups/data/testprint"),
            Path("/usr/share/cups/data/default-testpage.pdf"),
        ]
        for tp in test_candidates:
            if tp.is_file():
                _run_cmd(["lp", "-d", printer_name, str(tp)], timeout=6)
                break
        _rebuild_printers()

    def _rebuild_printers() -> None:
        for ch in content_container.get_children():
            content_container.remove(ch)

        header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_printers())
        add_btn = Gtk.Button(label="Add / Configure…")
        add_btn.get_style_context().add_class("pill-button")
        add_btn.connect("clicked", lambda _b: _launch_scp())
        header_btns.pack_start(ref_btn, False, False, 0)
        header_btns.pack_start(add_btn, False, False, 0)

        _def_name, printers = _parse_printers()
        p_grp = SettingsGroup("Printers", header_suffix=header_btns)
        if not printers:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No printers configured. Click 'Add / Configure…' to add a printer.")
            el.set_xalign(0)
            el.set_line_wrap(True)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            p_grp.add_row(erow)
        else:
            for pr in printers:
                pname = pr["name"]
                sub_bits = [pr["status"]]
                if pr["is_default"]:
                    sub_bits.append("Default")
                sub = "  •  ".join(sub_bits)

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                ico = Gtk.Image.new_from_icon_name("printer-symbolic", Gtk.IconSize.MENU)
                ico.set_pixel_size(20)
                hbox.pack_start(ico, False, False, 0)

                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=pname)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                sl = Gtk.Label(label=sub)
                sl.set_xalign(0)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(tl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                hbox.pack_start(tbox, True, True, 0)

                btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                btn_box.set_valign(Gtk.Align.CENTER)

                if not pr["is_default"]:
                    def_btn = Gtk.Button(label="Set Default")
                    def_btn.get_style_context().add_class("pill-button")
                    def_btn.connect("clicked", lambda _b, n=pname: (_run_cmd(["lpoptions", "-d", n]), _rebuild_printers()))
                    btn_box.pack_start(def_btn, False, False, 0)

                pause_btn = Gtk.Button(label="Resume" if pr["paused"] else "Pause")
                pause_btn.get_style_context().add_class("pill-button")
                pause_btn.connect(
                    "clicked",
                    lambda _b, n=pname, paused=pr["paused"]: (
                        _run_cmd(["cupsenable" if paused else "cupsdisable", n]),
                        _rebuild_printers(),
                    ),
                )
                btn_box.pack_start(pause_btn, False, False, 0)

                test_btn = Gtk.Button(label="Test Page")
                test_btn.get_style_context().add_class("pill-button")
                test_btn.connect("clicked", lambda _b, n=pname: _print_test_page(n))
                btn_box.pack_start(test_btn, False, False, 0)

                hbox.pack_end(btn_box, False, False, 0)
                row.add(hbox)
                p_grp.add_row(row)
        content_container.pack_start(p_grp, False, False, 0)

        # Print Queue
        jobs = _parse_jobs()
        q_grp = SettingsGroup("Print Queue")
        if not jobs:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No active print jobs.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            q_grp.add_row(erow)
        else:
            for job_id, desc in jobs:
                q_grp.add_row(
                    ActionRow(
                        job_id,
                        "Cancel",
                        lambda jid=job_id: (_run_cmd(["cancel", jid]), _rebuild_printers()),
                        subtitle=desc,
                    )
                )
        content_container.pack_start(q_grp, False, False, 0)
        content_container.show_all()

    _rebuild_printers()
    return pr_box


def _build_sound_box() -> Gtk.Box:
    """Native Sound sub-page powered by PulseAudio/PipeWire (pactl) + Cinnamon sound GSettings."""
    snd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    dsound = safe_settings("org.cinnamon.desktop.sound")
    csounds = safe_settings("org.cinnamon.sounds")

    tabs_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    tabs_bar.set_halign(Gtk.Align.START)
    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(140)

    def _pactl_json(kind: str) -> list[dict]:
        try:
            out = subprocess.check_output(
                ["pactl", "--format=json", "list", kind],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            return json.loads(out)
        except Exception:
            return []

    def _pactl_default(kind: str) -> str:
        try:
            return subprocess.check_output(
                ["pactl", f"get-default-{kind}"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            ).strip()
        except Exception:
            return ""

    def _pactl_run(args: list[str]) -> None:
        try:
            subprocess.Popen(
                ["pactl", *args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _extract_vol_pct(obj: dict) -> int:
        vol = obj.get("volume", {})
        if isinstance(vol, dict):
            for ch in vol.values():
                if isinstance(ch, dict) and "value_percent" in ch:
                    try:
                        return int(str(ch["value_percent"]).rstrip("%").strip())
                    except ValueError:
                        pass
        return 50

    # --- 1. Output & Input tab ---
    io_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    io_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    io_box.pack_start(io_container, False, False, 0)

    # --- 2. Applications tab ---
    apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    apps_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    apps_box.pack_start(apps_container, False, False, 0)

    def _rebuild_audio() -> None:
        for ch in io_container.get_children():
            io_container.remove(ch)
        for ch in apps_container.get_children():
            apps_container.remove(ch)

        amp_on = dsound.get_boolean("allow-amplified-volume") if dsound is not None else False
        max_vol = 150.0 if amp_on else 100.0

        def _open_test_sound_dialog(sink_channels: list[str]) -> None:
            parent = snd_box.get_toplevel()
            dlg = Gtk.Dialog(
                title="Test Sound",
                transient_for=parent if isinstance(parent, Gtk.Window) else None,
                modal=True,
            )
            dlg.add_button("Close", Gtk.ResponseType.CLOSE)
            dlg.set_default_size(380, 260)
            area = dlg.get_content_area()
            area.set_spacing(16)
            area.set_margin_top(20)
            area.set_margin_bottom(16)
            area.set_margin_start(20)
            area.set_margin_end(20)

            ch_info = {
                "front-left": ("Front Left", "audio-channel-front-left", 0, 0),
                "front-center": ("Front Center", "audio-channel-front-center", 1, 0),
                "front-right": ("Front Right", "audio-channel-front-right", 2, 0),
                "side-left": ("Side Left", "audio-channel-side-left", 0, 1),
                "lfe": ("Subwoofer", "audio-channel-lfe", 1, 1),
                "side-right": ("Side Right", "audio-channel-side-right", 2, 1),
                "rear-left": ("Rear Left", "audio-channel-rear-left", 0, 2),
                "rear-center": ("Rear Center", "audio-channel-rear-center", 1, 2),
                "rear-right": ("Rear Right", "audio-channel-rear-right", 2, 2),
            }

            def _play_channel(sound_id: str, ch_name: str) -> None:
                oga = Path(f"/usr/share/sounds/freedesktop/stereo/{sound_id}.oga")
                if oga.is_file():
                    try:
                        subprocess.Popen(
                            ["paplay", f"--channel-map={ch_name}", str(oga)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                        return
                    except FileNotFoundError:
                        pass
                try:
                    subprocess.Popen(
                        ["canberra-gtk-play", "-i", sound_id],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except FileNotFoundError:
                    pass

            grid = Gtk.Grid()
            grid.set_row_spacing(16)
            grid.set_column_spacing(16)
            grid.set_halign(Gtk.Align.CENTER)
            grid.set_valign(Gtk.Align.CENTER)
            grid.set_vexpand(True)

            active_chs = [c for c in sink_channels if c in ch_info]
            if not active_chs:
                active_chs = ["front-left", "front-right"]

            for ch in active_chs:
                lbl_txt, sid, col, row_idx = ch_info[ch]
                btn = Gtk.Button()
                btn.get_style_context().add_class("theme-grid-card")
                vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
                vb.set_halign(Gtk.Align.CENTER)
                ico = Gtk.Image.new_from_icon_name("audio-speakers-symbolic", Gtk.IconSize.DIALOG)
                ico.set_pixel_size(36)
                lbl = Gtk.Label(label=lbl_txt)
                lbl.get_style_context().add_class("row-title")
                vb.pack_start(ico, False, False, 0)
                vb.pack_start(lbl, False, False, 0)
                btn.add(vb)
                btn.connect("clicked", lambda _b, s=sid, c=ch: _play_channel(s, c))
                grid.attach(btn, col, row_idx, 1, 1)

            area.pack_start(grid, True, True, 0)
            dlg.show_all()
            dlg.run()
            dlg.destroy()

        sinks = _pactl_json("sinks")
        def_sink = _pactl_default("sink")
        active_sink_channels: list[str] = ["front-left", "front-right"]
        if sinks:
            sel_s = next((s for s in sinks if s.get("name") == def_sink), sinks[0])
            active_sink_channels = [
                c.strip() for c in str(sel_s.get("channel_map", "front-left,front-right")).split(",") if c.strip()
            ]

        header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_audio())
        test_btn = Gtk.Button(label="Test Sound")
        test_btn.get_style_context().add_class("pill-button")
        test_btn.connect("clicked", lambda _b, chs=active_sink_channels: _open_test_sound_dialog(chs))
        header_btns.pack_start(ref_btn, False, False, 0)
        header_btns.pack_start(test_btn, False, False, 0)

        # Output group
        out_grp = SettingsGroup("Output", header_suffix=header_btns)

        if sinks:
            sink_combo = Gtk.ComboBoxText()
            active_sink_obj = sinks[0]
            for s in sinks:
                sname = s.get("name", "")
                sdesc = s.get("description") or sname
                sink_combo.append(sname, sdesc)
                if sname == def_sink:
                    active_sink_obj = s
            sink_combo.set_active_id(active_sink_obj.get("name", ""))
            sink_combo.connect(
                "changed",
                lambda cb: (
                    _pactl_run(["set-default-sink", cb.get_active_id()]) if cb.get_active_id() else None,
                    GLib.timeout_add(250, lambda: (_rebuild_audio(), False)[1]),
                ),
            )

            srow = Gtk.ListBoxRow()
            srow.set_activatable(False)
            sh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            sl = Gtk.Label(label="Output Device")
            sl.set_xalign(0)
            sl.get_style_context().add_class("row-title")
            sh.pack_start(sl, True, True, 0)
            sink_combo.set_valign(Gtk.Align.CENTER)
            sh.pack_end(sink_combo, False, False, 0)
            srow.add(sh)
            out_grp.add_row(srow)

            # Output volume slider + Balance / Fade / Subwoofer + Mute switch
            channels = [c.strip() for c in str(active_sink_obj.get("channel_map", "front-left,front-right")).split(",") if c.strip()]
            has_left = any("left" in c for c in channels)
            has_right = any("right" in c for c in channels)
            has_rear = any("rear" in c or "side" in c for c in channels)
            has_lfe = any(c == "lfe" for c in channels)

            cur_out_vol = min(max_vol, float(_extract_vol_pct(active_sink_obj)))
            out_adj = Gtk.Adjustment(value=cur_out_vol, lower=0, upper=max_vol, step_increment=2, page_increment=5)
            bal_adj = Gtk.Adjustment(value=0.0, lower=-1.0, upper=1.0, step_increment=0.1, page_increment=0.2)
            fade_adj = Gtk.Adjustment(value=0.0, lower=-1.0, upper=1.0, step_increment=0.1, page_increment=0.2)
            lfe_adj = Gtk.Adjustment(value=cur_out_vol, lower=0, upper=max_vol, step_increment=2, page_increment=5)

            def _apply_sink_channels(*_a) -> None:
                base = out_adj.get_value()
                bal = bal_adj.get_value()   # -1 left, +1 right
                fade = fade_adj.get_value() # -1 rear, +1 front
                lfe_v = lfe_adj.get_value()
                if not channels:
                    _pactl_run(["set-sink-volume", "@DEFAULT_SINK@", f"{int(round(base))}%"])
                    return
                ch_vols: list[str] = []
                for ch in channels:
                    if ch == "lfe":
                        ch_vols.append(f"{int(round(lfe_v))}%")
                        continue
                    v = base
                    if bal > 0 and "left" in ch:
                        v *= max(0.0, 1.0 - bal)
                    elif bal < 0 and "right" in ch:
                        v *= max(0.0, 1.0 + bal)
                    if fade > 0 and ("rear" in ch or "side" in ch):
                        v *= max(0.0, 1.0 - fade)
                    elif fade < 0 and "front" in ch:
                        v *= max(0.0, 1.0 + fade)
                    ch_vols.append(f"{int(round(v))}%")
                _pactl_run(["set-sink-volume", "@DEFAULT_SINK@", *ch_vols])

            def _make_out_scale_row(label: str, adj: Gtk.Adjustment, digits: int, sensitive: bool = True, sub: str = "") -> Gtk.ListBoxRow:
                sc = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
                sc.set_size_request(200, -1)
                sc.set_digits(digits)
                sc.set_draw_value(True)
                sc.set_value_pos(Gtk.PositionType.LEFT)
                sc.set_valign(Gtk.Align.CENTER)
                sc.connect("value-changed", _apply_sink_channels)

                r = Gtk.ListBoxRow()
                r.set_activatable(False)
                h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
                tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=label)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                tb.pack_start(tl, False, False, 0)
                if sub:
                    sl = Gtk.Label(label=sub)
                    sl.set_xalign(0)
                    sl.get_style_context().add_class("row-subtitle")
                    tb.pack_start(sl, False, False, 0)
                h.pack_start(tb, True, True, 0)
                h.pack_end(sc, False, False, 0)
                r.add(h)
                r.set_sensitive(sensitive)
                return r

            out_grp.add_row(_make_out_scale_row("Output Volume (%)", out_adj, 0, True))
            out_grp.add_row(
                _make_out_scale_row(
                    "Balance",
                    bal_adj,
                    2,
                    has_left and has_right,
                    sub="-1.0 Left  •  0.0 Center  •  +1.0 Right",
                )
            )
            out_grp.add_row(
                _make_out_scale_row(
                    "Fade",
                    fade_adj,
                    2,
                    has_rear,
                    sub="Front / Rear balance (surround outputs only)" if not has_rear else "-1.0 Rear  •  0.0 Center  •  +1.0 Front",
                )
            )
            out_grp.add_row(
                _make_out_scale_row(
                    "Subwoofer (%)",
                    lfe_adj,
                    0,
                    has_lfe,
                    sub="LFE channel (surround outputs only)" if not has_lfe else "Subwoofer (LFE) output level",
                )
            )

            mute_row = Gtk.ListBoxRow()
            mute_row.set_activatable(False)
            mh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            ml = Gtk.Label(label="Mute Output")
            ml.set_xalign(0)
            ml.get_style_context().add_class("row-title")
            msw = Gtk.Switch()
            msw.set_valign(Gtk.Align.CENTER)
            msw.set_active(bool(active_sink_obj.get("mute", False)))
            msw.connect("notify::active", lambda sw, _p: _pactl_run(["set-sink-mute", "@DEFAULT_SINK@", "1" if sw.get_active() else "0"]))
            mh.pack_start(ml, True, True, 0)
            mh.pack_end(msw, False, False, 0)
            mute_row.add(mh)
            out_grp.add_row(mute_row)
        else:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No audio output devices found.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            out_grp.add_row(erow)

        out_grp.add_row(
            SwitchRow(
                "Allow Amplified Volume (Over-Amplification)",
                subtitle="Allow raising output volume above 100% (up to 150%)",
                settings=dsound,
                key="allow-amplified-volume",
            )
        )
        io_container.pack_start(out_grp, False, False, 0)

        # Input group
        sources = [s for s in _pactl_json("sources") if not str(s.get("name", "")).endswith(".monitor")]
        def_source = _pactl_default("source")
        in_grp = SettingsGroup("Input")
        if sources:
            src_combo = Gtk.ComboBoxText()
            active_src_obj = sources[0]
            for s in sources:
                sname = s.get("name", "")
                sdesc = s.get("description") or sname
                src_combo.append(sname, sdesc)
                if sname == def_source:
                    active_src_obj = s
            src_combo.set_active_id(active_src_obj.get("name", ""))
            src_combo.connect(
                "changed",
                lambda cb: (
                    _pactl_run(["set-default-source", cb.get_active_id()]) if cb.get_active_id() else None,
                    GLib.timeout_add(250, lambda: (_rebuild_audio(), False)[1]),
                ),
            )
            irow = Gtk.ListBoxRow()
            irow.set_activatable(False)
            ih = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            il = Gtk.Label(label="Input Device")
            il.set_xalign(0)
            il.get_style_context().add_class("row-title")
            ih.pack_start(il, True, True, 0)
            src_combo.set_valign(Gtk.Align.CENTER)
            ih.pack_end(src_combo, False, False, 0)
            irow.add(ih)
            in_grp.add_row(irow)

            in_adj = Gtk.Adjustment(value=min(100.0, float(_extract_vol_pct(active_src_obj))), lower=0, upper=100, step_increment=2, page_increment=5)
            in_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=in_adj)
            in_scale.set_size_request(200, -1)
            in_scale.set_digits(0)
            in_scale.set_draw_value(True)
            in_scale.set_value_pos(Gtk.PositionType.LEFT)
            in_scale.connect(
                "value-changed",
                lambda sc: _pactl_run(["set-source-volume", "@DEFAULT_SOURCE@", f"{int(sc.get_value())}%"]),
            )
            ivrow = Gtk.ListBoxRow()
            ivrow.set_activatable(False)
            ivh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            ivl = Gtk.Label(label="Input Volume (%)")
            ivl.set_xalign(0)
            ivl.get_style_context().add_class("row-title")
            ivh.pack_start(ivl, True, True, 0)
            in_scale.set_valign(Gtk.Align.CENTER)
            ivh.pack_end(in_scale, False, False, 0)
            ivrow.add(ivh)
            in_grp.add_row(ivrow)

            imute_row = Gtk.ListBoxRow()
            imute_row.set_activatable(False)
            imh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            iml = Gtk.Label(label="Mute Microphone")
            iml.set_xalign(0)
            iml.get_style_context().add_class("row-title")
            imsw = Gtk.Switch()
            imsw.set_valign(Gtk.Align.CENTER)
            imsw.set_active(bool(active_src_obj.get("mute", False)))
            imsw.connect("notify::active", lambda sw, _p: _pactl_run(["set-source-mute", "@DEFAULT_SOURCE@", "1" if sw.get_active() else "0"]))
            imh.pack_start(iml, True, True, 0)
            imh.pack_end(imsw, False, False, 0)
            imute_row.add(imh)
            in_grp.add_row(imute_row)

            # Live Input Level meter (parec background reader, active only while mapped)
            lvl_row = Gtk.ListBoxRow()
            lvl_row.set_activatable(False)
            lh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            ll = Gtk.Label(label="Input Level")
            ll.set_xalign(0)
            ll.get_style_context().add_class("row-title")
            in_level = Gtk.LevelBar.new_for_interval(0.0, 20.0)
            in_level.set_mode(Gtk.LevelBarMode.DISCRETE)
            in_level.set_size_request(200, -1)
            in_level.set_valign(Gtk.Align.CENTER)
            lh.pack_start(ll, True, True, 0)
            lh.pack_end(in_level, False, False, 0)
            lvl_row.add(lh)
            in_grp.add_row(lvl_row)

            meter_state: dict = {"proc": None, "stop": False}

            def _stop_meter(*_a) -> None:
                meter_state["stop"] = True
                proc = meter_state.get("proc")
                if proc is not None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    meter_state["proc"] = None

            def _start_meter(*_a) -> None:
                _stop_meter()
                meter_state["stop"] = False

                def _worker() -> None:
                    try:
                        proc = subprocess.Popen(
                            [
                                "parec",
                                "--device=@DEFAULT_SOURCE@",
                                "--format=s16le",
                                "--channels=1",
                                "--rate=8000",
                                "--latency-msec=60",
                            ],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                        )
                        meter_state["proc"] = proc
                    except Exception:
                        return
                    chunk_bytes = 800  # 400 int16 samples (~50ms)
                    while not meter_state["stop"] and proc.poll() is None:
                        data = proc.stdout.read(chunk_bytes) if proc.stdout else b""
                        if not data or len(data) < 2:
                            break
                        n = len(data) // 2
                        samples = struct.unpack(f"<{n}h", data[: n * 2])
                        peak = max(abs(s) for s in samples) / 32768.0
                        # Slight perceptual boost so normal speech fills the meter nicely
                        level_val = min(20.0, (peak ** 0.65) * 20.0)
                        GLib.idle_add(lambda v=level_val: (in_level.set_value(v), False)[1])
                    try:
                        proc.terminate()
                    except Exception:
                        pass

                threading.Thread(target=_worker, daemon=True).start()

            lvl_row.connect("map", _start_meter)
            lvl_row.connect("unmap", _stop_meter)
            lvl_row.connect("destroy", _stop_meter)
        else:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No audio input devices found.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            in_grp.add_row(erow)
        io_container.pack_start(in_grp, False, False, 0)

        # Applications tab (sink-inputs)
        app_ref = Gtk.Button(label="Refresh")
        app_ref.get_style_context().add_class("pill-button")
        app_ref.connect("clicked", lambda _b: _rebuild_audio())
        app_grp = SettingsGroup("Playing Applications", header_suffix=app_ref)
        sink_inputs = _pactl_json("sink-inputs")
        if not sink_inputs:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No applications are currently playing audio.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            app_grp.add_row(erow)
        else:
            for si in sink_inputs:
                idx_str = str(si.get("index", ""))
                props = si.get("properties", {}) or {}
                app_name = props.get("application.name") or props.get("media.name") or f"Stream {idx_str}"
                cur_v = min(100.0, float(_extract_vol_pct(si)))

                arow = Gtk.ListBoxRow()
                arow.set_activatable(False)
                ah = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                al = Gtk.Label(label=app_name)
                al.set_xalign(0)
                al.set_ellipsize(3)
                al.get_style_context().add_class("row-title")
                ah.pack_start(al, True, True, 0)

                adj = Gtk.Adjustment(value=cur_v, lower=0, upper=100, step_increment=2, page_increment=5)
                sc = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj)
                sc.set_size_request(160, -1)
                sc.set_digits(0)
                sc.set_draw_value(True)
                sc.set_value_pos(Gtk.PositionType.LEFT)
                sc.connect("value-changed", lambda s, i=idx_str: _pactl_run(["set-sink-input-volume", i, f"{int(s.get_value())}%"]))

                msw = Gtk.Switch()
                msw.set_valign(Gtk.Align.CENTER)
                msw.set_active(bool(si.get("mute", False)))
                msw.set_tooltip_text("Mute application")
                msw.connect("notify::active", lambda sw, _p, i=idx_str: _pactl_run(["set-sink-input-mute", i, "1" if sw.get_active() else "0"]))

                ah.pack_end(msw, False, False, 0)
                ah.pack_end(sc, False, False, 0)
                arow.add(ah)
                app_grp.add_row(arow)
        apps_container.pack_start(app_grp, False, False, 0)

        io_container.show_all()
        apps_container.show_all()

    _rebuild_audio()

    # --- 3. Sound Effects tab ---
    fx_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    def _play_sound_file(path_str: str) -> None:
        if not path_str or not Path(path_str).is_file():
            return
        for cmd in (["paplay", path_str], ["aplay", path_str]):
            try:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            except FileNotFoundError:
                continue

    def _make_sound_effect_row(
        title: str,
        settings_obj,
        enabled_key: str,
        file_key: str,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hbox.set_valign(Gtk.Align.CENTER)

        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tl = Gtk.Label(label=title)
        tl.set_xalign(0)
        tl.get_style_context().add_class("row-title")
        cur_file = settings_obj.get_string(file_key) if settings_obj is not None else ""
        sl = Gtk.Label(label=Path(cur_file).name if cur_file else "Default sound")
        sl.set_xalign(0)
        sl.set_ellipsize(3)
        sl.get_style_context().add_class("row-subtitle")
        tbox.pack_start(tl, False, False, 0)
        tbox.pack_start(sl, False, False, 0)
        hbox.pack_start(tbox, True, True, 0)

        play_btn = Gtk.Button()
        play_btn.set_valign(Gtk.Align.CENTER)
        play_btn.set_tooltip_text("Preview sound")
        play_btn.get_style_context().add_class("pill-button")
        play_btn.add(Gtk.Image.new_from_icon_name("media-playback-start-symbolic", Gtk.IconSize.MENU))
        play_btn.connect(
            "clicked",
            lambda _b, s=settings_obj, fk=file_key: _play_sound_file(s.get_string(fk)) if s is not None else None,
        )

        choose_btn = Gtk.Button(label="Choose…")
        choose_btn.set_valign(Gtk.Align.CENTER)
        choose_btn.get_style_context().add_class("pill-button")

        def _on_choose(_b: Gtk.Button, s=settings_obj, fk=file_key, lbl=sl) -> None:
            if s is None:
                return
            parent = snd_box.get_toplevel()
            dlg = Gtk.FileChooserDialog(
                title=f"Choose Sound — {title}",
                parent=parent if isinstance(parent, Gtk.Window) else None,
                action=Gtk.FileChooserAction.OPEN,
            )
            dlg.add_buttons(
                Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
            )
            for start_dir in (Path("/usr/share/mint-artwork/sounds"), Path("/usr/share/sounds")):
                if start_dir.is_dir():
                    dlg.set_current_folder(str(start_dir))
                    break
            flt = Gtk.FileFilter()
            flt.set_name("Sound Files")
            for pat in ("*.oga", "*.ogg", "*.wav", "*.mp3", "*.flac"):
                flt.add_pattern(pat)
            dlg.add_filter(flt)
            if dlg.run() == Gtk.ResponseType.OK:
                chosen = dlg.get_filename()
                if chosen:
                    s.set_string(fk, chosen)
                    lbl.set_text(Path(chosen).name)
            dlg.destroy()

        choose_btn.connect("clicked", _on_choose)

        sw = Gtk.Switch()
        sw.set_valign(Gtk.Align.CENTER)
        if settings_obj is not None:
            settings_obj.bind(enabled_key, sw, "active", Gio.SettingsBindFlags.DEFAULT)
            settings_obj.connect(
                f"changed::{file_key}",
                lambda s, k, lbl=sl: lbl.set_text(Path(s.get_string(k)).name if s.get_string(k) else "Default sound"),
            )
        else:
            sw.set_sensitive(False)
            choose_btn.set_sensitive(False)
            play_btn.set_sensitive(False)

        hbox.pack_end(sw, False, False, 0)
        hbox.pack_end(choose_btn, False, False, 0)
        hbox.pack_end(play_btn, False, False, 0)
        row.add(hbox)
        return row

    fx_gen = SettingsGroup("General Sound Effects")

    # Sound Effects Volume slider (controls PulseAudio/PipeWire sink-input / event volume)
    fx_vol_adj = Gtk.Adjustment(value=100, lower=0, upper=100, step_increment=5, page_increment=10)
    fx_vol_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=fx_vol_adj)
    fx_vol_scale.set_size_request(190, -1)
    fx_vol_scale.set_digits(0)
    fx_vol_scale.set_draw_value(True)
    fx_vol_scale.set_value_pos(Gtk.PositionType.LEFT)

    def _on_fx_vol_changed(sc: Gtk.Scale) -> None:
        pct = int(sc.get_value())
        # Apply to any active event-role stream if present, and set default event volume via pactl
        for si in _pactl_json("sink-inputs"):
            props = si.get("properties", {}) or {}
            if props.get("media.role") == "event":
                _pactl_run(["set-sink-input-volume", str(si.get("index", "")), f"{pct}%"])

    fx_vol_scale.connect("value-changed", _on_fx_vol_changed)
    fx_vol_row = Gtk.ListBoxRow()
    fx_vol_row.set_activatable(False)
    fvh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    fvl = Gtk.Label(label="Sound Effects Volume (%)")
    fvl.set_xalign(0)
    fvl.get_style_context().add_class("row-title")
    fvh.pack_start(fvl, True, True, 0)
    fx_vol_scale.set_valign(Gtk.Align.CENTER)
    fvh.pack_end(fx_vol_scale, False, False, 0)
    fx_vol_row.add(fvh)
    fx_gen.add_row(fx_vol_row)

    fx_gen.add_row(SwitchRow("Enable Event Sounds", settings=dsound, key="event-sounds"))
    fx_gen.add_row(SwitchRow("Input Feedback Sounds", settings=dsound, key="input-feedback-sounds"))
    fx_gen.add_row(
        _make_sound_effect_row("Changing the Volume", dsound, "volume-sound-enabled", "volume-sound-file")
    )
    fx_box.pack_start(fx_gen, False, False, 0)

    fx_cinn = SettingsGroup("Desktop Sounds")
    for lbl, en_key, f_key in [
        ("Starting Cinnamon (Login)", "login-enabled", "login-file"),
        ("Leaving Cinnamon (Logout)", "logout-enabled", "logout-file"),
        ("Notifications", "notification-enabled", "notification-file"),
        ("Inserting a Device", "plug-enabled", "plug-file"),
        ("Removing a Device", "unplug-enabled", "unplug-file"),
        ("Switching Workspace", "switch-enabled", "switch-file"),
        ("Opening a Window", "map-enabled", "map-file"),
        ("Closing a Window", "close-enabled", "close-file"),
        ("Minimizing a Window", "minimize-enabled", "minimize-file"),
        ("Maximizing a Window", "maximize-enabled", "maximize-file"),
        ("Tiling / Snapping a Window", "tile-enabled", "tile-file"),
    ]:
        fx_cinn.add_row(_make_sound_effect_row(lbl, csounds, en_key, f_key))
    fx_box.pack_start(fx_cinn, False, False, 0)

    first_btn: Gtk.RadioButton | None = None
    for tid, tlbl, twidget in [
        ("io", "Output & Input", io_box),
        ("apps", "Applications", apps_box),
        ("effects", "Sound Effects", fx_box),
    ]:
        sub_stack.add_named(twidget, tid)
        tbtn = Gtk.RadioButton.new_with_label_from_widget(first_btn, tlbl)
        tbtn.set_mode(False)
        tbtn.get_style_context().add_class("family-pill-btn")
        if first_btn is None:
            first_btn = tbtn
            tbtn.set_active(True)
        tbtn.connect(
            "toggled",
            lambda b, name=tid: sub_stack.set_visible_child_name(name) if b.get_active() else None,
        )
        tabs_bar.pack_start(tbtn, False, False, 0)

    snd_box.pack_start(tabs_bar, False, False, 0)
    snd_box.pack_start(sub_stack, False, False, 0)
    return snd_box


def _build_thunderbolt_box() -> Gtk.Box:
    """Native Thunderbolt sub-page powered by boltd (org.freedesktop.bolt / boltctl)."""
    tb_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    content_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    tb_box.pack_start(content_container, False, False, 0)

    def _run_boltctl(args: list[str], timeout: int = 4) -> tuple[bool, str]:
        try:
            out = subprocess.check_output(
                ["boltctl", *args],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
            return True, out.strip()
        except Exception as exc:
            return False, str(exc)

    def _parse_bolt_devices() -> list[dict[str, str]]:
        ok, out = _run_boltctl(["list"])
        if not ok or not out:
            return []
        devices: list[dict[str, str]] = []
        cur: dict[str, str] = {}
        for raw in out.splitlines():
            line = raw.strip()
            if not line:
                continue
            if raw.startswith(" ● ") or raw.startswith(" ○ ") or raw.startswith("● ") or raw.startswith("○ "):
                if cur:
                    devices.append(cur)
                cur = {"name": line.lstrip("●○ ").strip()}
            elif ":" in line and cur is not None:
                k, v = line.split(":", 1)
                k = k.lstrip("├─└│ ").strip().lower()
                cur[k] = v.strip()
        if cur:
            devices.append(cur)
        return devices

    def _rebuild_tb() -> None:
        for ch in content_container.get_children():
            content_container.remove(ch)

        ref_btn = Gtk.Button(label="Refresh")
        ref_btn.get_style_context().add_class("pill-button")
        ref_btn.connect("clicked", lambda _b: _rebuild_tb())

        ok_dom, dom_out = _run_boltctl(["domains"])
        has_controller = ok_dom and bool(dom_out.strip())

        sec_level = "Unknown"
        if has_controller:
            for ln in dom_out.splitlines():
                if "security:" in ln.lower():
                    sec_level = ln.split(":", 1)[1].strip()
                    break

        ctrl_grp = SettingsGroup("Thunderbolt Controller", header_suffix=ref_btn)
        if not has_controller:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(
                label="No Thunderbolt controller detected on this system."
            )
            el.set_xalign(0)
            el.set_line_wrap(True)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            ctrl_grp.add_row(erow)
        else:
            srow = Gtk.ListBoxRow()
            srow.set_activatable(False)
            sh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            sl = Gtk.Label(label="Security Level")
            sl.set_xalign(0)
            sl.get_style_context().add_class("row-title")
            sv = Gtk.Label(label=sec_level)
            sv.get_style_context().add_class("row-subtitle")
            sh.pack_start(sl, True, True, 0)
            sh.pack_end(sv, False, False, 0)
            srow.add(sh)
            ctrl_grp.add_row(srow)
        content_container.pack_start(ctrl_grp, False, False, 0)

        dev_grp = SettingsGroup("Devices")
        devs = _parse_bolt_devices()
        if not devs:
            erow = Gtk.ListBoxRow()
            erow.set_activatable(False)
            el = Gtk.Label(label="No Thunderbolt devices connected or enrolled.")
            el.set_xalign(0)
            el.get_style_context().add_class("row-subtitle")
            erow.add(el)
            dev_grp.add_row(erow)
        else:
            for dev in devs:
                name = dev.get("name", "Thunderbolt Device")
                uuid = dev.get("uuid", "")
                status = dev.get("status", "unknown")
                dtype = dev.get("type", "")
                sub = "  •  ".join(p for p in [dtype.capitalize(), status.capitalize(), uuid] if p)

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tl = Gtk.Label(label=name)
                tl.set_xalign(0)
                tl.get_style_context().add_class("row-title")
                sl = Gtk.Label(label=sub)
                sl.set_xalign(0)
                sl.set_ellipsize(3)
                sl.get_style_context().add_class("row-subtitle")
                tbox.pack_start(tl, False, False, 0)
                tbox.pack_start(sl, False, False, 0)
                hbox.pack_start(tbox, True, True, 0)

                if uuid:
                    if status.lower() != "authorized":
                        auth_btn = Gtk.Button(label="Authorize")
                        auth_btn.set_valign(Gtk.Align.CENTER)
                        auth_btn.get_style_context().add_class("pill-button")
                        auth_btn.connect(
                            "clicked",
                            lambda _b, u=uuid: (_run_boltctl(["enroll", u], timeout=10), _rebuild_tb()),
                        )
                        hbox.pack_end(auth_btn, False, False, 0)
                    else:
                        fg_btn = Gtk.Button(label="Forget")
                        fg_btn.set_valign(Gtk.Align.CENTER)
                        fg_btn.get_style_context().add_class("pill-button")
                        fg_btn.connect(
                            "clicked",
                            lambda _b, u=uuid: (_run_boltctl(["forget", u], timeout=10), _rebuild_tb()),
                        )
                        hbox.pack_end(fg_btn, False, False, 0)

                row.add(hbox)
                dev_grp.add_row(row)
        content_container.pack_start(dev_grp, False, False, 0)
        content_container.show_all()

    _rebuild_tb()
    return tb_box


def build_hardware_page() -> Gtk.Stack:
    hw_stack = Gtk.Stack()
    hw_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
    hw_stack.set_transition_duration(180)

    page = SettingsPage(
        "Hardware",
        "Configure displays, Bluetooth devices, and connected hardware.",
    )
    iface = safe_settings("org.cinnamon.desktop.interface")
    disp_cc = safe_settings("org.cinnamon.control-center.display")
    color_settings = safe_settings("org.cinnamon.settings-daemon.plugins.color")

    # --- 1. Display sub-page ---
    display_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)

    monitors_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    muffin_proxy_box: dict[str, Gio.DBusProxy | None] = {"proxy": None, "tried": False}

    def _get_muffin_display_proxy() -> Gio.DBusProxy | None:
        if muffin_proxy_box["tried"]:
            return muffin_proxy_box["proxy"]
        muffin_proxy_box["tried"] = True
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            muffin_proxy_box["proxy"] = Gio.DBusProxy.new_sync(
                bus,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.cinnamon.Muffin.DisplayConfig",
                "/org/cinnamon/Muffin/DisplayConfig",
                "org.cinnamon.Muffin.DisplayConfig",
                None,
            )
        except Exception:
            muffin_proxy_box["proxy"] = None
        return muffin_proxy_box["proxy"]

    def _muffin_get_state():
        proxy = _get_muffin_display_proxy()
        if proxy is None:
            return None
        try:
            res = proxy.call_sync("GetCurrentState", None, Gio.DBusCallFlags.NONE, 3000, None)
            return res.unpack()
        except Exception:
            return None

    def _muffin_scale_info(state) -> tuple[dict[str, dict], bool]:
        """Return ({connector: {scale, supported_scales, primary, display_name}}, global_required)."""
        if state is None:
            return {}, False
        _serial, monitors, logical_monitors, props = state
        global_req = bool(props.get("global-scale-required", False))
        info: dict[str, dict] = {}
        for spec, modes, mprops in monitors:
            conn = spec[0]
            sup_scales: list[float] = []
            for md in modes:
                if md[6].get("is-current"):
                    sup_scales = sorted({round(float(s), 4) for s in md[5]})
                    break
            if not sup_scales:
                sup_scales = [1.0, 2.0]
            info[conn] = {
                "scale": 1.0,
                "supported_scales": sup_scales,
                "primary": False,
                "display_name": str(mprops.get("display-name") or ""),
            }
        for _x, _y, sc, _tr, prim, mlist, _lprops in logical_monitors:
            for m in mlist:
                conn = m[0]
                if conn in info:
                    info[conn]["scale"] = round(float(sc), 4)
                    info[conn]["primary"] = bool(prim)
        return info, global_req

    _TRANSFORM_TO_ROT = {0: "normal", 1: "left", 2: "inverted", 3: "right"}
    _ROT_TO_TRANSFORM = {"normal": 0, "left": 1, "inverted": 2, "right": 3}

    def _muffin_parse_outputs(state) -> list[dict]:
        """Build monitor list from Muffin DisplayConfig GetCurrentState (consistent modes & refresh rates)."""
        if state is None:
            return []
        _serial, monitors, logical_monitors, _props = state
        lm_by_conn: dict[str, tuple[int, int, float, int, bool]] = {}
        for x, y, sc, tr, prim, mlist, _lprops in logical_monitors:
            for m in mlist:
                lm_by_conn[m[0]] = (int(x), int(y), round(float(sc), 4), int(tr), bool(prim))

        outputs: list[dict] = []
        for spec, modes, mprops in monitors:
            conn = spec[0]
            if conn not in lm_by_conn:
                continue
            lx, ly, lsc, ltr, lprim = lm_by_conn[conn]
            rot = _TRANSFORM_TO_ROT.get(ltr, "normal")

            modes_by_res: dict[str, list[tuple[str, float, bool]]] = {}
            res_dims: dict[str, tuple[int, int]] = {}
            active_res = ""
            active_mode_id = ""
            active_w, active_h = 1920, 1080

            for md in modes:
                mid, mw, mh, mrate = str(md[0]), int(md[1]), int(md[2]), float(md[3])
                is_cur = bool(md[6].get("is-current"))
                res_key = f"{mw}x{mh}"
                res_dims[res_key] = (mw, mh)
                modes_by_res.setdefault(res_key, []).append((mid, mrate, is_cur))
                if is_cur:
                    active_res = res_key
                    active_mode_id = mid
                    active_w, active_h = (mh, mw) if ltr in (1, 3, 5, 7) else (mw, mh)

            sorted_res = sorted(res_dims.keys(), key=lambda r: (res_dims[r][0] * res_dims[r][1], res_dims[r][0]), reverse=True)
            rates_by_mode: dict[str, list[tuple[str, str]]] = {}
            for res_key in sorted_res:
                entries = sorted(modes_by_res[res_key], key=lambda it: it[1], reverse=True)
                rates_by_mode[res_key] = [(mid, f"{mrate:.2f} Hz") for mid, mrate, _cur in entries]

            outputs.append(
                {
                    "name": conn,
                    "display_name": str(mprops.get("display-name") or ""),
                    "primary": lprim,
                    "rotation": rot,
                    "x": lx,
                    "y": ly,
                    "w": active_w,
                    "h": active_h,
                    "active_mode": active_res,
                    "active_rate": active_mode_id,
                    "modes": sorted_res,
                    "rates_by_mode": rates_by_mode,
                    "is_muffin": True,
                }
            )
        return outputs

    def _muffin_apply_monitor_change(
        target_connector: str | None,
        *,
        mode_id: str | None = None,
        transform: int | None = None,
        scale: float | None = None,
        primary: bool = False,
    ) -> bool:
        proxy = _get_muffin_display_proxy()
        state = _muffin_get_state()
        if proxy is None or state is None:
            return False
        serial, monitors, logical_monitors, props = state
        global_req = bool(props.get("global-scale-required", False))

        cur_mode_by_conn: dict[str, tuple[str, int, int, list[float]]] = {}
        all_modes_by_conn: dict[str, dict[str, tuple[int, int, list[float]]]] = {}
        for spec, modes, _mprops in monitors:
            conn = spec[0]
            cmap: dict[str, tuple[int, int, list[float]]] = {}
            for md in modes:
                mid = str(md[0])
                sup = [round(float(s), 4) for s in md[5]] or [1.0, 2.0]
                cmap[mid] = (int(md[1]), int(md[2]), sup)
                if md[6].get("is-current"):
                    cur_mode_by_conn[conn] = (mid, int(md[1]), int(md[2]), sup)
            all_modes_by_conn[conn] = cmap

        lm_arg = []
        for x, y, sc, tr, prim, mlist, _lprops in logical_monitors:
            conns = [m[0] for m in mlist if m[0] in cur_mode_by_conn]
            if not conns:
                continue
            is_target = target_connector is not None and target_connector in conns
            use_tr = int(transform) if (transform is not None and is_target) else int(tr)
            if primary and target_connector is not None:
                use_prim = is_target
            else:
                use_prim = bool(prim)

            m_entries = []
            target_sup_scales: list[float] | None = None
            for c in conns:
                if mode_id is not None and c == target_connector and mode_id in all_modes_by_conn.get(c, {}):
                    use_mid = mode_id
                    target_sup_scales = all_modes_by_conn[c][mode_id][2]
                else:
                    use_mid = cur_mode_by_conn[c][0]
                m_entries.append((c, use_mid, {}))

            if scale is not None and (target_connector is None or global_req or is_target):
                use_scale = float(scale)
            else:
                use_scale = float(sc)

            if target_sup_scales and not any(abs(use_scale - s) < 0.01 for s in target_sup_scales):
                use_scale = min(target_sup_scales, key=lambda s: abs(s - use_scale))

            lm_arg.append((int(x), int(y), use_scale, use_tr, use_prim, m_entries))

        if not lm_arg:
            return False

        try:
            params = GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 2, lm_arg, {}))
            proxy.call_sync("ApplyMonitorsConfig", params, Gio.DBusCallFlags.NONE, 3000, None)
            return True
        except Exception:
            # If multi-monitor logical coordinates no longer touch after scaling/resizing, repack left-to-right
            repacked = []
            x_cur = 0
            for _x, _y, sc, tr, prim, m_entries in sorted(lm_arg, key=lambda it: (it[0], it[1])):
                first_conn, first_mid, _ = m_entries[0]
                mw, mh, _sup = all_modes_by_conn[first_conn][first_mid]
                if tr in (1, 3, 5, 7):
                    mw, mh = mh, mw
                repacked.append((x_cur, 0, sc, tr, prim, m_entries))
                x_cur += max(1, int(round(mw / sc)))
            try:
                params = GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 2, repacked, {}))
                proxy.call_sync("ApplyMonitorsConfig", params, Gio.DBusCallFlags.NONE, 3000, None)
                return True
            except Exception:
                return False

    def _muffin_apply_scale(target_connector: str | None, new_scale: float) -> bool:
        return _muffin_apply_monitor_change(target_connector, scale=new_scale)

    def _run_xrandr(args: list[str]) -> None:
        try:
            subprocess.Popen(
                ["xrandr", *args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _rebuild_monitors() -> None:
        for child in monitors_container.get_children():
            monitors_container.remove(child)

        refresh_btn = Gtk.Button(label="Refresh")
        refresh_btn.get_style_context().add_class("pill-button")
        refresh_btn.connect("clicked", lambda _b: _rebuild_monitors())

        muffin_state = _muffin_get_state()
        muffin_info, muffin_global_scale = _muffin_scale_info(muffin_state)
        outputs = _muffin_parse_outputs(muffin_state) if muffin_state is not None else []
        if not outputs:
            xrandr_outputs = _parse_xrandr_outputs()
            for xo in xrandr_outputs:
                xo["rates_by_mode"] = {
                    m: [(r, f"{r} Hz") for r in sorted(rs, key=lambda v: float(v), reverse=True)]
                    for m, rs in xo["rates_by_mode"].items()
                }
                xo["is_muffin"] = False
            outputs = xrandr_outputs
        if not outputs:
            grp = SettingsGroup("Displays", header_suffix=refresh_btn)
            grp.add_row(
                ActionRow(
                    "Display Layout",
                    "Open Classic Display",
                    lambda: _launch_cinnamon_module("display"),
                    subtitle="Could not query XRandR outputs directly — open Cinnamon Display settings",
                )
            )
            monitors_container.pack_start(grp, False, False, 0)
        else:
            for idx, mon in enumerate(outputs):
                name = mon["name"]
                title = f"{name} (Primary)" if mon["primary"] else name
                grp = SettingsGroup(
                    title,
                    header_suffix=refresh_btn if idx == 0 else None,
                )

                # Resolution + Refresh Rate rows
                res_combo = Gtk.ComboBoxText()
                rate_combo = Gtk.ComboBoxText()
                rates_by_mode: dict[str, list[tuple[str, str]]] = mon["rates_by_mode"]
                use_muffin = bool(mon.get("is_muffin"))
                updating_mode = {"flag": False}

                for m in mon["modes"]:
                    res_combo.append(m, m)
                if mon["active_mode"]:
                    res_combo.set_active_id(mon["active_mode"])

                def _populate_rates(
                    mode_key: str,
                    select_rate: str = "",
                    rc: Gtk.ComboBoxText = rate_combo,
                    rbm: dict[str, list[tuple[str, str]]] = rates_by_mode,
                    upd: dict[str, bool] = updating_mode,
                ) -> None:
                    upd["flag"] = True
                    try:
                        rc.remove_all()
                        mode_rates = rbm.get(mode_key, [])
                        for rid, rlbl in mode_rates:
                            rc.append(rid, rlbl)
                        if select_rate and any(rid == select_rate for rid, _ in mode_rates):
                            rc.set_active_id(select_rate)
                        elif mode_rates:
                            rc.set_active(0)
                    finally:
                        upd["flag"] = False

                _populate_rates(mon["active_mode"], mon["active_rate"])

                def _on_res_changed(
                    cb: Gtk.ComboBoxText,
                    out_name: str = name,
                    rc: Gtk.ComboBoxText = rate_combo,
                    rbm: dict[str, list[tuple[str, str]]] = rates_by_mode,
                    upd: dict[str, bool] = updating_mode,
                    is_muf: bool = use_muffin,
                ) -> None:
                    if upd["flag"]:
                        return
                    mode = cb.get_active_id()
                    if not mode:
                        return
                    _populate_rates(mode, "", rc=rc, rbm=rbm, upd=upd)
                    rate = rc.get_active_id()
                    if is_muf and rate:
                        _muffin_apply_monitor_change(out_name, mode_id=rate)
                    elif rate:
                        _run_xrandr(["--output", out_name, "--mode", mode, "--rate", rate])
                    else:
                        _run_xrandr(["--output", out_name, "--mode", mode])

                def _on_rate_changed(
                    cb: Gtk.ComboBoxText,
                    out_name: str = name,
                    resc: Gtk.ComboBoxText = res_combo,
                    upd: dict[str, bool] = updating_mode,
                    is_muf: bool = use_muffin,
                ) -> None:
                    if upd["flag"]:
                        return
                    mode = resc.get_active_id()
                    rate = cb.get_active_id()
                    if not (mode and rate):
                        return
                    if is_muf:
                        _muffin_apply_monitor_change(out_name, mode_id=rate)
                    else:
                        _run_xrandr(["--output", out_name, "--mode", mode, "--rate", rate])

                res_combo.connect("changed", _on_res_changed)
                rate_combo.connect("changed", _on_rate_changed)

                res_row = Gtk.ListBoxRow()
                res_row.set_activatable(False)
                rh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
                rt = Gtk.Label(label="Resolution")
                rt.set_xalign(0)
                rt.get_style_context().add_class("row-title")
                rh.pack_start(rt, True, True, 0)
                res_combo.set_valign(Gtk.Align.CENTER)
                rh.pack_end(res_combo, False, False, 0)
                res_row.add(rh)
                grp.add_row(res_row)

                rate_row = Gtk.ListBoxRow()
                rate_row.set_activatable(False)
                rth = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
                rtt = Gtk.Label(label="Refresh Rate")
                rtt.set_xalign(0)
                rtt.get_style_context().add_class("row-title")
                rth.pack_start(rtt, True, True, 0)
                rate_combo.set_valign(Gtk.Align.CENTER)
                rth.pack_end(rate_combo, False, False, 0)
                rate_row.add(rth)
                grp.add_row(rate_row)

                # Rotation row
                rot_combo = Gtk.ComboBoxText()
                for rval, rlbl in [
                    ("normal", "Normal"),
                    ("left", "Counter-Clockwise (90°)"),
                    ("right", "Clockwise (270°)"),
                    ("inverted", "Flipped (180°)"),
                ]:
                    rot_combo.append(rval, rlbl)
                rot_combo.set_active_id(mon["rotation"])

                def _on_rot_changed(
                    cb: Gtk.ComboBoxText,
                    out_name: str = name,
                    is_muf: bool = use_muffin,
                ) -> None:
                    rot = cb.get_active_id()
                    if not rot:
                        return
                    if is_muf:
                        _muffin_apply_monitor_change(out_name, transform=_ROT_TO_TRANSFORM.get(rot, 0))
                    else:
                        _run_xrandr(["--output", out_name, "--rotate", rot])

                rot_combo.connect("changed", _on_rot_changed)

                rot_row = Gtk.ListBoxRow()
                rot_row.set_activatable(False)
                roth = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
                rott = Gtk.Label(label="Rotation")
                rott.set_xalign(0)
                rott.get_style_context().add_class("row-title")
                roth.pack_start(rott, True, True, 0)
                rot_combo.set_valign(Gtk.Align.CENTER)
                roth.pack_end(rot_combo, False, False, 0)
                rot_row.add(roth)
                grp.add_row(rot_row)

                # Per-monitor Scale row (backed by Muffin DisplayConfig)
                mon_scale_info = muffin_info.get(name)
                if mon_scale_info is not None:
                    mon_scale_combo = Gtk.ComboBoxText()
                    sup_scales = mon_scale_info["supported_scales"]
                    cur_sc = mon_scale_info["scale"]
                    for sc in sup_scales:
                        mon_scale_combo.append(f"{sc:.4f}", f"{int(round(sc * 100))}%")
                    best_sc = min(sup_scales, key=lambda s: abs(s - cur_sc))
                    mon_scale_combo.set_active_id(f"{best_sc:.4f}")

                    def _on_mon_scale_changed(
                        cb: Gtk.ComboBoxText,
                        out_name: str = name,
                    ) -> None:
                        val = cb.get_active_id()
                        if val:
                            _muffin_apply_scale(out_name, float(val))

                    mon_scale_combo.connect("changed", _on_mon_scale_changed)

                    ms_row = Gtk.ListBoxRow()
                    ms_row.set_activatable(False)
                    msh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
                    mst = Gtk.Label(label="Scale")
                    mst.set_xalign(0)
                    mst.get_style_context().add_class("row-title")
                    msh.pack_start(mst, True, True, 0)
                    mon_scale_combo.set_valign(Gtk.Align.CENTER)
                    msh.pack_end(mon_scale_combo, False, False, 0)
                    ms_row.add(msh)
                    grp.add_row(ms_row)

                if not mon["primary"] and len(outputs) > 1:
                    def _on_set_primary(out_name: str = name, is_muf: bool = use_muffin) -> None:
                        if is_muf:
                            _muffin_apply_monitor_change(out_name, primary=True)
                        else:
                            _run_xrandr(["--output", out_name, "--primary"])
                            GLib.timeout_add(300, lambda: (_rebuild_monitors(), False)[1])

                    grp.add_row(
                        ActionRow(
                            "Primary Display",
                            "Set as Primary",
                            _on_set_primary,
                            subtitle="Make this monitor the primary screen for panels and notifications",
                        )
                    )

                monitors_container.pack_start(grp, False, False, 0)

            # Interactive Multi-Monitor Arrangement canvas
            layout_items = [
                {
                    "name": m["name"],
                    "x": m["x"],
                    "y": m["y"],
                    "w": m["w"],
                    "h": m["h"],
                    "primary": m["primary"],
                }
                for m in outputs
            ]
            drag_state: dict = {"idx": -1, "off_x": 0.0, "off_y": 0.0, "scale": 0.08, "ox": 20.0, "oy": 20.0}

            canvas = Gtk.DrawingArea()
            canvas.set_size_request(-1, 190)
            canvas.add_events(
                Gdk.EventMask.BUTTON_PRESS_MASK
                | Gdk.EventMask.BUTTON_RELEASE_MASK
                | Gdk.EventMask.POINTER_MOTION_MASK
            )

            def _compute_transform(alloc_w: int, alloc_h: int) -> tuple[float, float, float]:
                if not layout_items:
                    return 0.08, 20.0, 20.0
                min_x = min(it["x"] for it in layout_items)
                min_y = min(it["y"] for it in layout_items)
                max_x = max(it["x"] + it["w"] for it in layout_items)
                max_y = max(it["y"] + it["h"] for it in layout_items)
                span_w = max(1, max_x - min_x)
                span_h = max(1, max_y - min_y)
                pad = 24.0
                sc = min((alloc_w - 2 * pad) / span_w, (alloc_h - 2 * pad) / span_h, 0.12)
                ox = (alloc_w - span_w * sc) / 2.0 - min_x * sc
                oy = (alloc_h - span_h * sc) / 2.0 - min_y * sc
                return sc, ox, oy

            def _on_draw_layout(widget: Gtk.DrawingArea, cr: cairo.Context) -> bool:
                alloc = widget.get_allocation()
                sc, ox, oy = _compute_transform(alloc.width, alloc.height)
                drag_state["scale"], drag_state["ox"], drag_state["oy"] = sc, ox, oy

                # Subtle canvas background
                cr.set_source_rgba(0.5, 0.5, 0.5, 0.08)
                cr.rectangle(0, 0, alloc.width, alloc.height)
                cr.fill()

                for i, it in enumerate(layout_items):
                    rx = ox + it["x"] * sc
                    ry = oy + it["y"] * sc
                    rw = max(48.0, it["w"] * sc)
                    rh = max(32.0, it["h"] * sc)

                    # Monitor fill
                    if it["primary"]:
                        cr.set_source_rgba(0.10, 0.61, 0.66, 0.28)
                    else:
                        cr.set_source_rgba(0.5, 0.5, 0.5, 0.22)
                    cr.rectangle(rx, ry, rw, rh)
                    cr.fill_preserve()

                    # Monitor border
                    if i == drag_state["idx"]:
                        cr.set_source_rgba(0.10, 0.61, 0.66, 1.0)
                        cr.set_line_width(2.5)
                    elif it["primary"]:
                        cr.set_source_rgba(0.10, 0.61, 0.66, 0.85)
                        cr.set_line_width(2.0)
                    else:
                        cr.set_source_rgba(0.7, 0.7, 0.7, 0.65)
                        cr.set_line_width(1.5)
                    cr.stroke()

                    # Label
                    cr.set_source_rgba(0.95, 0.95, 0.95, 0.95)
                    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                    cr.set_font_size(12)
                    label_txt = f"{it['name']} ★" if it["primary"] else it["name"]
                    ext = cr.text_extents(label_txt)
                    cr.move_to(rx + (rw - ext.width) / 2.0, ry + rh / 2.0)
                    cr.show_text(label_txt)

                    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
                    cr.set_font_size(10)
                    res_txt = f"{it['w']}×{it['h']}"
                    rext = cr.text_extents(res_txt)
                    cr.move_to(rx + (rw - rext.width) / 2.0, ry + rh / 2.0 + 14)
                    cr.show_text(res_txt)
                return False

            def _on_press_layout(_w, ev: Gdk.EventButton) -> bool:
                if ev.button != 1:
                    return False
                sc, ox, oy = drag_state["scale"], drag_state["ox"], drag_state["oy"]
                for i in range(len(layout_items) - 1, -1, -1):
                    it = layout_items[i]
                    rx = ox + it["x"] * sc
                    ry = oy + it["y"] * sc
                    rw = max(48.0, it["w"] * sc)
                    rh = max(32.0, it["h"] * sc)
                    if rx <= ev.x <= rx + rw and ry <= ev.y <= ry + rh:
                        drag_state["idx"] = i
                        drag_state["off_x"] = (ev.x - rx) / sc
                        drag_state["off_y"] = (ev.y - ry) / sc
                        canvas.queue_draw()
                        return True
                return False

            def _on_motion_layout(_w, ev: Gdk.EventMotion) -> bool:
                idx = drag_state["idx"]
                if idx < 0:
                    return False
                sc, ox, oy = drag_state["scale"], drag_state["ox"], drag_state["oy"]
                nx = int(round((ev.x - ox) / sc - drag_state["off_x"]))
                ny = int(round((ev.y - oy) / sc - drag_state["off_y"]))
                # Snap to nearby monitor edges within 120px
                cur = layout_items[idx]
                for j, other in enumerate(layout_items):
                    if j == idx:
                        continue
                    for sx in (other["x"] + other["w"], other["x"] - cur["w"], other["x"]):
                        if abs(nx - sx) < 120:
                            nx = sx
                    for sy in (other["y"], other["y"] + other["h"], other["y"] - cur["h"]):
                        if abs(ny - sy) < 120:
                            ny = sy
                cur["x"], cur["y"] = nx, ny
                canvas.queue_draw()
                return True

            def _on_release_layout(_w, _ev: Gdk.EventButton) -> bool:
                if drag_state["idx"] >= 0:
                    drag_state["idx"] = -1
                    canvas.queue_draw()
                return False

            canvas.connect("draw", _on_draw_layout)
            canvas.connect("button-press-event", _on_press_layout)
            canvas.connect("motion-notify-event", _on_motion_layout)
            canvas.connect("button-release-event", _on_release_layout)

            def _apply_arranged_layout() -> None:
                if not layout_items:
                    return
                min_x = min(it["x"] for it in layout_items)
                min_y = min(it["y"] for it in layout_items)
                args: list[str] = []
                for it in layout_items:
                    px = it["x"] - min_x
                    py = it["y"] - min_y
                    args.extend(["--output", it["name"], "--pos", f"{px}x{py}"])
                _run_xrandr(args)
                GLib.timeout_add(350, lambda: (_rebuild_monitors(), False)[1])

            def _mirror_displays() -> None:
                if len(layout_items) < 2:
                    return
                primary_item = next((it for it in layout_items if it["primary"]), layout_items[0])
                base = primary_item["name"]
                args: list[str] = ["--output", base, "--pos", "0x0"]
                for it in layout_items:
                    if it["name"] != base:
                        args.extend(["--output", it["name"], "--same-as", base])
                _run_xrandr(args)
                GLib.timeout_add(350, lambda: (_rebuild_monitors(), False)[1])

            def _extend_displays() -> None:
                if len(layout_items) < 2:
                    return
                # Place primary monitor at 0x0 and extend remaining monitors to its right
                ordered = sorted(layout_items, key=lambda it: (not it["primary"], it["x"]))
                x_cursor = 0
                args: list[str] = []
                for it in ordered:
                    args.extend(["--output", it["name"], "--pos", f"{x_cursor}x0"])
                    x_cursor += it["w"]
                _run_xrandr(args)
                GLib.timeout_add(350, lambda: (_rebuild_monitors(), False)[1])

            layout_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            if len(layout_items) > 1:
                ext_btn = Gtk.Button(label="Extend")
                ext_btn.get_style_context().add_class("pill-button")
                ext_btn.connect("clicked", lambda _b: _extend_displays())
                layout_btns.pack_start(ext_btn, False, False, 0)

                mir_btn = Gtk.Button(label="Mirror")
                mir_btn.get_style_context().add_class("pill-button")
                mir_btn.connect("clicked", lambda _b: _mirror_displays())
                layout_btns.pack_start(mir_btn, False, False, 0)
            apply_lay_btn = Gtk.Button(label="Apply Layout")
            apply_lay_btn.get_style_context().add_class("pill-button")
            apply_lay_btn.set_sensitive(len(layout_items) > 1)
            apply_lay_btn.connect("clicked", lambda _b: _apply_arranged_layout())
            layout_btns.pack_start(apply_lay_btn, False, False, 0)

            layout_grp = SettingsGroup(
                "Multi-Monitor Arrangement",
                description="Drag displays to reposition them (edges snap automatically), then click Apply Layout.",
                header_suffix=layout_btns,
            )
            c_row = Gtk.ListBoxRow()
            c_row.set_activatable(False)
            c_row.add(canvas)
            layout_grp.add_row(c_row)
            monitors_container.pack_start(layout_grp, False, False, 0)

        monitors_container.show_all()

    _rebuild_monitors()
    display_box.pack_start(monitors_container, False, False, 0)

    # Scaling group
    muffin_settings = safe_settings("org.cinnamon.muffin")
    muffin_x11_settings = safe_settings("org.cinnamon.muffin.x11")
    X11_FRACTIONAL_FEATURE = "x11-randr-fractional-scaling"

    scale_group = SettingsGroup("Scaling")
    scale_combo = Gtk.ComboBoxText()
    updating_scale = {"flag": False, "use_muffin": False}

    def _refresh_ui_scale_combo() -> None:
        updating_scale["flag"] = True
        try:
            scale_combo.remove_all()
            st = _muffin_get_state()
            minfo, _greq = _muffin_scale_info(st)
            if minfo:
                updating_scale["use_muffin"] = True
                primary_info = next((v for v in minfo.values() if v["primary"]), next(iter(minfo.values())))
                sup = primary_info["supported_scales"]
                cur = primary_info["scale"]
                for sc in sup:
                    scale_combo.append(f"{sc:.4f}", f"{int(round(sc * 100))}%")
                best = min(sup, key=lambda s: abs(s - cur))
                scale_combo.set_active_id(f"{best:.4f}")
                scale_combo.set_sensitive(True)
            elif iface is not None:
                updating_scale["use_muffin"] = False
                for sval, slbl in [("0", "Auto"), ("1", "100% (Normal)"), ("2", "200% (HiDPI)")]:
                    scale_combo.append(sval, slbl)
                scale_combo.set_active_id(str(iface.get_uint("scaling-factor")))
                scale_combo.set_sensitive(True)
            else:
                updating_scale["use_muffin"] = False
                scale_combo.set_sensitive(False)
        finally:
            updating_scale["flag"] = False

    def _on_scale_changed(cb: Gtk.ComboBoxText) -> None:
        if updating_scale["flag"]:
            return
        v = cb.get_active_id()
        if v is None:
            return
        if updating_scale["use_muffin"]:
            _muffin_apply_scale(None, float(v))
        elif iface is not None:
            iface.set_uint("scaling-factor", int(v))

    _refresh_ui_scale_combo()
    scale_combo.connect("changed", _on_scale_changed)
    if iface is not None:
        iface.connect(
            "changed::scaling-factor",
            lambda _s, _k: None if updating_scale["use_muffin"] else _refresh_ui_scale_combo(),
        )

    scale_row = Gtk.ListBoxRow()
    scale_row.set_activatable(False)
    sh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    stbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    stl = Gtk.Label(label="User Interface Scale")
    stl.set_xalign(0)
    stl.get_style_context().add_class("row-title")
    ssl = Gtk.Label(label="Adjust display scaling for HiDPI screens")
    ssl.set_xalign(0)
    ssl.get_style_context().add_class("row-subtitle")
    stbox.pack_start(stl, False, False, 0)
    stbox.pack_start(ssl, False, False, 0)
    sh.pack_start(stbox, True, True, 0)
    scale_combo.set_valign(Gtk.Align.CENTER)
    sh.pack_end(scale_combo, False, False, 0)
    scale_row.add(sh)
    scale_group.add_row(scale_row)

    is_wayland = os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    if not is_wayland:
        frac_row = SwitchRow(
            "Enable Fractional Scaling Controls (Experimental)",
            subtitle="Unlock fractional scale steps (125%, 150%, 175%) and per-monitor scaling",
        )
        frac_mode_row = ComboRow(
            "Fractional Scaling Mode",
            [
                ("scale-up", "Scale content up"),
                ("scale-ui-down", "Scale content down"),
            ],
            subtitle="Choose whether fractional scaling renders higher and scales down or scales content up",
            settings=muffin_x11_settings,
            key="fractional-scale-mode",
        )
        scale_group.add_row(frac_row)
        scale_group.add_row(frac_mode_row)
        frac_mode_row.show_all()
        frac_mode_row.set_no_show_all(True)

        frac_sync = {"busy": False}

        def _sync_frac_from_muffin(*_a) -> None:
            if frac_sync["busy"] or not muffin_settings or not has_key(muffin_settings, "experimental-features"):
                return
            frac_sync["busy"] = True
            try:
                feats = muffin_settings.get_strv("experimental-features")
                active = X11_FRACTIONAL_FEATURE in feats
                frac_row.switch.set_active(active)
                frac_mode_row.set_visible(active)
            finally:
                frac_sync["busy"] = False

        def _on_frac_toggled(sw: Gtk.Switch, _pspec) -> None:
            if frac_sync["busy"] or not muffin_settings or not has_key(muffin_settings, "experimental-features"):
                return
            frac_sync["busy"] = True
            try:
                feats = [f for f in muffin_settings.get_strv("experimental-features") if f != X11_FRACTIONAL_FEATURE]
                active = sw.get_active()
                if active:
                    feats.append(X11_FRACTIONAL_FEATURE)
                muffin_settings.set_strv("experimental-features", feats)
                frac_mode_row.set_visible(active)
            finally:
                frac_sync["busy"] = False
            # Muffin updates supported_scales asynchronously after experimental-features changes
            GLib.timeout_add(300, lambda: (_rebuild_monitors(), _refresh_ui_scale_combo(), False)[2])

        if muffin_settings and has_key(muffin_settings, "experimental-features"):
            _sync_frac_from_muffin()
            frac_row.switch.connect("notify::active", _on_frac_toggled)
            muffin_settings.connect(
                "changed::experimental-features",
                lambda *_a: (_sync_frac_from_muffin(), GLib.timeout_add(300, lambda: (_rebuild_monitors(), _refresh_ui_scale_combo(), False)[2])),
            )
        else:
            frac_row.switch.set_sensitive(False)
            frac_mode_row.set_visible(False)

    # Keep Display page in sync when Muffin reports monitor/scale changes
    _muffin_reload_timer: dict[str, int] = {"id": 0}

    def _schedule_display_refresh() -> None:
        if _muffin_reload_timer["id"]:
            GLib.source_remove(_muffin_reload_timer["id"])

        def _do_refresh() -> bool:
            _muffin_reload_timer["id"] = 0
            _rebuild_monitors()
            _refresh_ui_scale_combo()
            return False

        _muffin_reload_timer["id"] = GLib.timeout_add(150, _do_refresh)

    _mp = _get_muffin_display_proxy()
    if _mp is not None:
        _mp.connect(
            "g-signal",
            lambda _p, _sender, sig, _params: _schedule_display_refresh() if sig == "MonitorsChanged" else None,
        )

    display_box.pack_start(scale_group, False, False, 0)

    # Night Light group
    nl_group = SettingsGroup("Night Light")
    nl_master = SwitchRow(
        "Enable Night Light",
        subtitle="Shift screen colors warmer at night to reduce eye strain",
        settings=color_settings,
        key="night-light-enabled",
    )
    nl_always = SwitchRow(
        "Always On",
        subtitle="Keep Night Light active all the time instead of using a schedule",
    )
    nl_temp = ScaleRow(
        "Color Temperature",
        subtitle="Lower values are warmer (1700K–6500K)",
        min_val=1700,
        max_val=6500,
        step=100,
        digits=0,
        settings=color_settings,
        key="night-light-temperature",
    )
    nl_temp.scale.connect("format-value", lambda _s, v: f"{int(round(v))} K")
    nl_mode = ComboRow(
        "Schedule",
        [
            ("auto", "Sunset to Sunrise"),
            ("manual", "Manual Schedule"),
        ],
        subtitle="Choose when Night Light turns on automatically",
    )
    nl_from = ScaleRow(
        "Start Time (24h)",
        min_val=0.0,
        max_val=23.5,
        step=0.5,
        digits=1,
        settings=color_settings,
        key="night-light-schedule-from",
    )
    nl_to = ScaleRow(
        "End Time (24h)",
        min_val=0.0,
        max_val=23.5,
        step=0.5,
        digits=1,
        settings=color_settings,
        key="night-light-schedule-to",
    )
    nl_group.add_row(nl_master)
    nl_group.add_row(nl_always)
    nl_group.add_row(nl_temp)
    nl_group.add_row(nl_mode)
    nl_group.add_row(nl_from)
    nl_group.add_row(nl_to)

    nl_sync = {"busy": False}

    def _sync_nl_sensitivity(*_a) -> None:
        on = nl_master.switch.get_active()
        always = on and nl_always.switch.get_active()
        sched_on = on and not always
        manual = sched_on and (nl_mode.combo.get_active_id() == "manual")
        nl_always.set_sensitive(on)
        nl_temp.set_sensitive(on)
        nl_mode.set_sensitive(sched_on)
        nl_from.set_sensitive(manual)
        nl_to.set_sensitive(manual)

    def _sync_nl_mode_from_settings(*_a) -> None:
        if nl_sync["busy"] or not color_settings or not has_key(color_settings, "night-light-schedule-mode"):
            return
        nl_sync["busy"] = True
        try:
            mode = color_settings.get_string("night-light-schedule-mode")
            if mode == "always":
                nl_always.switch.set_active(True)
                if not nl_mode.combo.get_active_id():
                    nl_mode.combo.set_active_id("auto")
            else:
                nl_always.switch.set_active(False)
                nl_mode.combo.set_active_id(mode if mode in ("auto", "manual") else "auto")
        finally:
            nl_sync["busy"] = False
        _sync_nl_sensitivity()

    def _on_nl_always_toggled(sw: Gtk.Switch, _pspec) -> None:
        if nl_sync["busy"] or not color_settings or not has_key(color_settings, "night-light-schedule-mode"):
            return
        nl_sync["busy"] = True
        try:
            if sw.get_active():
                color_settings.set_string("night-light-schedule-mode", "always")
            else:
                sched = nl_mode.combo.get_active_id() or "auto"
                color_settings.set_string("night-light-schedule-mode", sched)
        finally:
            nl_sync["busy"] = False
        _sync_nl_sensitivity()

    def _on_nl_mode_changed(cb: Gtk.ComboBoxText) -> None:
        if nl_sync["busy"] or not color_settings or not has_key(color_settings, "night-light-schedule-mode"):
            return
        sched = cb.get_active_id()
        if sched and not nl_always.switch.get_active():
            nl_sync["busy"] = True
            try:
                color_settings.set_string("night-light-schedule-mode", sched)
            finally:
                nl_sync["busy"] = False
        _sync_nl_sensitivity()

    if color_settings and has_key(color_settings, "night-light-schedule-mode"):
        _sync_nl_mode_from_settings()
        nl_always.switch.connect("notify::active", _on_nl_always_toggled)
        nl_mode.combo.connect("changed", _on_nl_mode_changed)
        color_settings.connect("changed::night-light-schedule-mode", _sync_nl_mode_from_settings)
    else:
        nl_always.switch.set_sensitive(False)
        nl_mode.combo.set_sensitive(False)

    nl_master.switch.connect("notify::active", _sync_nl_sensitivity)
    _sync_nl_sensitivity()
    display_box.pack_start(nl_group, False, False, 0)
    display_box.nightlight_widget = nl_group  # type: ignore[attr-defined]

    # --- Lazy sub-page builders for Hardware (instant Hardware hub opening) ---
    def _build_display_box() -> Gtk.Box:
        return display_box

    hw_built: set[str] = set()

    def _open_hw_subpage(tid: str, tlabel: str, tsub: str, builder_fn) -> None:
        if tid not in hw_built:
            hw_built.add(tid)
            if tid == "keyboard":
                shortcuts_subpage = _build_shortcuts_subpage(
                    on_back=lambda: hw_stack.set_visible_child_name("keyboard")
                )
                hw_stack.add_named(shortcuts_subpage, "keyboard-shortcuts")
                layouts_subpage = _build_keyboard_layouts_subpage(
                    on_back=lambda: hw_stack.set_visible_child_name("keyboard")
                )
                hw_stack.add_named(layouts_subpage, "keyboard-layouts")
                xkb_subpage = _build_xkb_options_subpage(
                    on_back=lambda: hw_stack.set_visible_child_name("keyboard")
                )
                hw_stack.add_named(xkb_subpage, "keyboard-xkb")
                shortcuts_subpage.show_all()
                layouts_subpage.show_all()
                xkb_subpage.show_all()
            sub_page = SettingsPage(
                tlabel,
                tsub,
                back_label="Hardware",
                on_back=lambda: hw_stack.set_visible_child_name("main"),
            )
            sub_page.add_group(builder_fn())
            sub_page.show_all()
            hw_stack.add_named(sub_page, tid)
        hw_stack.set_visible_child_name(tid)

    # Wire Hardware hub -> lazy slide-in sub-pages
    hw_items = [
        ("display", "Display", "Resolution, refresh rate, rotation, scaling, and Night Light", "video-display-symbolic", _build_display_box),
        ("bluetooth", "Bluetooth", "Pair, connect, and manage Bluetooth devices", "bluetooth-active-symbolic", _build_bluetooth_box),
        ("color", "Color", "Color-managed devices, ICC profiles, and calibration reminders", "preferences-color-symbolic", _build_color_box),
        ("disks", "Disks", "Storage drives, partitions, free space, and GNOME Disks", "drive-harddisk-symbolic", _build_disks_box),
        ("tablet", "Graphics Tablet", "Wacom and drawing tablet stylus, pressure, and button mapping", "input-tablet-symbolic", _build_tablet_box),
        (
            "keyboard",
            "Keyboard",
            "Key repeat, cursor blink, layouts, and keyboard shortcuts",
            "input-keyboard-symbolic",
            lambda: _build_keyboard_box(
                on_open_shortcuts=lambda: hw_stack.set_visible_child_name("keyboard-shortcuts"),
                on_open_layouts=lambda: hw_stack.set_visible_child_name("keyboard-layouts"),
                on_open_xkb=lambda: hw_stack.set_visible_child_name("keyboard-xkb"),
            ),
        ),
        ("mouse", "Mouse & Touchpad", "Pointer speed, acceleration, scrolling, tap-to-click, and gestures", "input-mouse-symbolic", _build_mouse_touchpad_box),
        ("network", "Network", "Wi-Fi, wired connections, VPN, and network proxy", "network-wireless-symbolic", _build_network_box),
        ("power", "Power Management", "Power mode, sleep timers, lid actions, and screen dimming", "battery-good-symbolic", _build_power_box),
        ("printers", "Printers", "Manage CUPS printers, default printer, test pages, and print queue", "printer-symbolic", _build_printers_box),
        ("sound", "Sound", "Output and input devices, app volumes, and desktop sound effects", "audio-volume-high-symbolic", _build_sound_box),
        ("thunderbolt", "Thunderbolt", "Authorize and manage Thunderbolt controllers and devices", "thunderbolt-symbolic", _build_thunderbolt_box),
    ]
    hw_hub = SettingsGroup()
    hw_by_id: dict[str, tuple[str, str, callable]] = {}
    for tid, tlabel, tsub, ticon, builder_fn in hw_items:
        hw_by_id[tid] = (tlabel, tsub, builder_fn)
        hw_hub.add_row(
            NavigationRow(
                tlabel,
                lambda name=tid, lbl=tlabel, sub=tsub, fn=builder_fn: _open_hw_subpage(name, lbl, sub, fn),
                subtitle=tsub,
                icon_name=ticon,
            )
        )

    def _open_by_id(sub_id: str) -> None:
        if sub_id == "nightlight":
            lbl, sub, fn = hw_by_id["display"]
            _open_hw_subpage("display", lbl, sub, fn)
            disp_page = hw_stack.get_child_by_name("display")
            if isinstance(disp_page, Gtk.ScrolledWindow):
                def _scroll_to_nl() -> bool:
                    vadj = disp_page.get_vadjustment()
                    vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size()))
                    return False

                GLib.idle_add(_scroll_to_nl)
            return
        if sub_id in ("keyboard-shortcuts", "keyboard-layouts", "keyboard-xkb"):
            lbl, sub, fn = hw_by_id["keyboard"]
            _open_hw_subpage("keyboard", lbl, sub, fn)
            hw_stack.set_visible_child_name(sub_id)
            return
        if sub_id in hw_by_id:
            lbl, sub, fn = hw_by_id[sub_id]
            _open_hw_subpage(sub_id, lbl, sub, fn)
        elif hw_stack.get_child_by_name(sub_id) is not None:
            hw_stack.set_visible_child_name(sub_id)

    hw_stack.open_subpage = _open_by_id  # type: ignore[attr-defined]

    page.add_group(hw_hub)
    hw_stack.add_named(page, "main")
    hw_stack.set_visible_child_name("main")
    return hw_stack


def build_system_info_page() -> SettingsPage:
    """System Information main page (OS/Hardware summary + Rename + Copy + mintreport launcher)."""
    page = SettingsPage(
        "System Information",
        "Overview of your operating system, desktop environment, and hardware.",
    )

    def _launch_mintreport() -> None:
        try:
            subprocess.Popen(
                ["mintreport"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _cmd_out(cmd: list[str]) -> str:
        try:
            return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=3).strip()
        except Exception:
            return ""

    # Gather OS & Hardware info
    os_name = "Linux"
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        for ln in os_release.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("PRETTY_NAME="):
                os_name = ln.split("=", 1)[1].strip().strip('"')
                break

    hostname = _cmd_out(["hostname"]) or "Unknown"
    kernel = _cmd_out(["uname", "-r"]) or "Unknown"
    arch = _cmd_out(["uname", "-m"]) or ""
    cinn_ver = _cmd_out(["cinnamon", "--version"]) or "Cinnamon"
    session_type = (
        subprocess.os.environ.get("XDG_SESSION_TYPE", "x11").upper()
        if hasattr(subprocess, "os")
        else "X11"
    )

    cpu_model = "Unknown"
    cpu_cores = 0
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for ln in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("model name") and cpu_model == "Unknown":
                cpu_model = ln.split(":", 1)[1].strip()
            elif ln.startswith("processor"):
                cpu_cores += 1
    if cpu_cores:
        cpu_str = f"{cpu_model} ({cpu_cores} threads)"
    else:
        cpu_str = cpu_model

    mem_str = "Unknown"
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for ln in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("MemTotal:"):
                try:
                    kb = int(ln.split()[1])
                    mem_str = f"{kb / (1024 * 1024):.1f} GiB"
                except (ValueError, IndexError):
                    pass
                break

    gpu_str = "Unknown"
    lspci_out = _cmd_out(["lspci"])
    if lspci_out:
        gpus = [
            ln.split(":", 2)[-1].strip()
            for ln in lspci_out.splitlines()
            if any(tag in ln for tag in ("VGA compatible controller", "3D controller", "Display controller"))
        ]
        if gpus:
            gpu_str = " / ".join(gpus)

    summary_lines = [
        f"Device Name: {hostname}",
        f"OS: {os_name} ({arch})",
        f"Desktop: {cinn_ver} ({session_type})",
        f"Kernel: {kernel}",
        f"Processor: {cpu_str}",
        f"Memory: {mem_str}",
        f"Graphics: {gpu_str}",
    ]

    header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    copy_btn = Gtk.Button(label="Copy Info")
    copy_btn.get_style_context().add_class("pill-button")

    def _on_copy(_b: Gtk.Button) -> None:
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text("\n".join(summary_lines), -1)
        copy_btn.set_label("Copied!")
        GLib.timeout_add(1500, lambda: (copy_btn.set_label("Copy Info"), False)[1])

    copy_btn.connect("clicked", _on_copy)
    header_btns.pack_start(copy_btn, False, False, 0)

    def _make_info_row(label: str, value: str) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        ll = Gtk.Label(label=label)
        ll.set_xalign(0)
        ll.get_style_context().add_class("row-title")
        vl = Gtk.Label(label=value)
        vl.set_xalign(1.0)
        vl.set_line_wrap(True)
        vl.set_selectable(True)
        vl.get_style_context().add_class("row-subtitle")
        hbox.pack_start(ll, False, False, 0)
        hbox.pack_end(vl, True, True, 0)
        row.add(hbox)
        return row

    sys_grp = SettingsGroup("System Overview", header_suffix=header_btns)

    # Editable Device Name row (via org.freedesktop.hostname1 D-Bus + Polkit)
    dev_name_row = Gtk.ListBoxRow()
    dev_name_row.set_activatable(False)
    dnh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    dnl = Gtk.Label(label="Device Name")
    dnl.set_xalign(0)
    dnl.get_style_context().add_class("row-title")
    dnv = Gtk.Label(label=hostname)
    dnv.set_xalign(1.0)
    dnv.set_selectable(True)
    dnv.get_style_context().add_class("row-subtitle")
    rename_btn = Gtk.Button(label="Rename")
    rename_btn.set_valign(Gtk.Align.CENTER)
    rename_btn.get_style_context().add_class("pill-button")

    def _on_rename_device(_b: Gtk.Button) -> None:
        parent = page.get_toplevel()
        dlg = Gtk.Dialog(
            title="Rename Device",
            transient_for=parent if isinstance(parent, Gtk.Window) else None,
            modal=True,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            "Rename", Gtk.ResponseType.OK,
        )
        dlg.set_default_size(380, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_margin_top(12)
        area.set_margin_bottom(12)
        area.set_margin_start(14)
        area.set_margin_end(14)

        lbl = Gtk.Label(label="Enter a new device name (hostname):")
        lbl.set_xalign(0)
        entry = Gtk.Entry()
        entry.set_text(dnv.get_text())
        entry.set_activates_default(True)
        area.pack_start(lbl, False, False, 0)
        area.pack_start(entry, False, False, 0)
        dlg.set_default_response(Gtk.ResponseType.OK)
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            new_pretty = entry.get_text().strip()
            new_static = re.sub(r"[^a-zA-Z0-9-]+", "-", new_pretty).strip("-").lower()
            if new_static:
                try:
                    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                    bus.call_sync(
                        "org.freedesktop.hostname1",
                        "/org/freedesktop/hostname1",
                        "org.freedesktop.hostname1",
                        "SetPrettyHostname",
                        GLib.Variant("(sb)", (new_pretty, True)),
                        None,
                        Gio.DBusCallFlags.NONE,
                        -1,
                        None,
                    )
                    bus.call_sync(
                        "org.freedesktop.hostname1",
                        "/org/freedesktop/hostname1",
                        "org.freedesktop.hostname1",
                        "SetStaticHostname",
                        GLib.Variant("(sb)", (new_static, True)),
                        None,
                        Gio.DBusCallFlags.NONE,
                        -1,
                        None,
                    )
                    dnv.set_text(new_pretty)
                    summary_lines[0] = f"Device Name: {new_pretty}"
                except Exception:
                    pass
        dlg.destroy()

    rename_btn.connect("clicked", _on_rename_device)
    dnh.pack_start(dnl, False, False, 0)
    dnh.pack_end(rename_btn, False, False, 0)
    dnh.pack_end(dnv, True, True, 0)
    dev_name_row.add(dnh)
    sys_grp.add_row(dev_name_row)

    for k, v in [
        ("Operating System", f"{os_name} ({arch})" if arch else os_name),
        ("Desktop Environment", f"{cinn_ver} ({session_type})"),
        ("Kernel", kernel),
    ]:
        sys_grp.add_row(_make_info_row(k, v))
    page.add_group(sys_grp)

    hw_grp = SettingsGroup("Hardware")
    for k, v in [
        ("Processor", cpu_str),
        ("Memory", mem_str),
        ("Graphics", gpu_str),
    ]:
        hw_grp.add_row(_make_info_row(k, v))

    # Storage row with live disk usage + Open Disks (gnome-disks) button
    try:
        du = shutil.disk_usage("/")
        tot_gb = du.total / (1024 ** 3)
        free_gb = du.free / (1024 ** 3)
        storage_str = f"{tot_gb:.1f} GiB total  •  {free_gb:.1f} GiB free"
    except OSError:
        storage_str = "Unknown"

    def _launch_gnome_disks() -> None:
        try:
            subprocess.Popen(
                ["gnome-disks"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    st_row = Gtk.ListBoxRow()
    st_row.set_activatable(False)
    sth = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    stl = Gtk.Label(label="Storage")
    stl.set_xalign(0)
    stl.get_style_context().add_class("row-title")
    stv = Gtk.Label(label=storage_str)
    stv.set_xalign(1.0)
    stv.set_selectable(True)
    stv.get_style_context().add_class("row-subtitle")
    disks_btn = Gtk.Button(label="Open Disks")
    disks_btn.set_valign(Gtk.Align.CENTER)
    disks_btn.get_style_context().add_class("pill-button")
    disks_btn.connect("clicked", lambda _b: _launch_gnome_disks())
    sth.pack_start(stl, False, False, 0)
    sth.pack_end(disks_btn, False, False, 0)
    sth.pack_end(stv, True, True, 0)
    st_row.add(sth)
    hw_grp.add_row(st_row)
    page.add_group(hw_grp)

    rep_grp = SettingsGroup("Diagnostics & Reports")
    rep_grp.add_row(
        ActionRow(
            "System Reports (mintreport)",
            "Open",
            _launch_mintreport,
            subtitle="View crash reports, BIOS/GPU/PCI/USB details, and full system diagnostics",
        )
    )
    page.add_group(rep_grp)
    return page


def build_administration_page() -> SettingsPage:
    """Administration top-level page dynamically exposing installed Cinnamon/Mint admin tools."""
    page = SettingsPage(
        "Administration",
        "Manage users, login screen, firewall, drivers, software sources, and system administration.",
    )

    def _launch_admin(cmd: list[str]) -> None:
        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            pass

    def _first_available(candidates: list[tuple[str, list[str]]]) -> list[str] | None:
        for binary, cmd in candidates:
            if shutil.which(binary):
                return cmd
        return None

    def _make_admin_row(title: str, subtitle: str, icon_name: str, cmd: list[str]) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        ico = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
        ico.set_pixel_size(20)
        hbox.pack_start(ico, False, False, 0)

        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tl = Gtk.Label(label=title)
        tl.set_xalign(0)
        tl.get_style_context().add_class("row-title")
        sl = Gtk.Label(label=subtitle)
        sl.set_xalign(0)
        sl.set_line_wrap(True)
        sl.get_style_context().add_class("row-subtitle")
        tbox.pack_start(tl, False, False, 0)
        tbox.pack_start(sl, False, False, 0)
        hbox.pack_start(tbox, True, True, 0)

        btn = Gtk.Button(label="Open")
        btn.set_valign(Gtk.Align.CENTER)
        btn.get_style_context().add_class("pill-button")
        btn.connect("clicked", lambda _b, c=cmd: _launch_admin(c))
        hbox.pack_end(btn, False, False, 0)
        row.add(hbox)
        return row

    sec_items = [
        (
            "Users and Groups",
            "Add or remove user accounts, passwords, and group memberships",
            "system-users-symbolic",
            [
                ("cinnamon-settings-users", ["cinnamon-settings-users"]),
                ("mintsysadm", ["mintsysadm", "--user"]),
            ],
        ),
        (
            "Login Window",
            "Configure login screen appearance, auto-login, and greeter options",
            "system-lock-screen-symbolic",
            [
                ("lightdm-settings", ["pkexec", "lightdm-settings"]),
                ("lightdm-gtk-greeter-settings-pkexec", ["lightdm-gtk-greeter-settings-pkexec"]),
                ("gdm-settings", ["gdm-settings"]),
            ],
        ),
        (
            "Fingerprints",
            "Enroll and manage fingerprint authentication",
            "auth-fingerprint-symbolic",
            [("fingwit", ["fingwit"])],
        ),
        (
            "Firewall",
            "Configure firewall rules and filter incoming/outgoing network traffic",
            "security-high-symbolic",
            [
                ("gufw", ["gufw"]),
                ("firewall-config", ["firewall-config"]),
            ],
        ),
    ]

    sec_grp = SettingsGroup("Security & Access")
    sec_count = 0
    for title, sub, icon, cands in sec_items:
        cmd = _first_available(cands)
        if cmd is not None:
            sec_grp.add_row(_make_admin_row(title, sub, icon, cmd))
            sec_count += 1
    if sec_count:
        page.add_group(sec_grp)

    sys_items = [
        (
            "Driver Manager",
            "Install and switch proprietary hardware drivers (GPU, Wi-Fi, etc.)",
            "application-x-firmware-symbolic",
            [
                ("cinnamon-driver-manager", ["cinnamon-driver-manager"]),
                ("mintdrivers", ["mintdrivers"]),
            ],
        ),
        (
            "Software Sources",
            "Manage APT mirrors, PPAs, additional repositories, and authentication keys",
            "system-software-install-symbolic",
            [
                ("mintsources", ["pkexec", "mintsources"]),
                ("software-properties-gtk", ["software-properties-gtk"]),
            ],
        ),
        (
            "System Administration",
            "Configure GRUB boot menu and system-wide administration options",
            "preferences-system-symbolic",
            [("mintsysadm", ["pkexec", "mintsysadm"])],
        ),
        (
            "Package Management",
            "Install, upgrade, and remove system packages",
            "package-x-generic-symbolic",
            [
                ("synaptic", ["pkexec", "synaptic"]),
                ("pamac-manager", ["pamac-manager"]),
                ("dnfdragora", ["dnfdragora"]),
            ],
        ),
        (
            "NVIDIA Settings",
            "Configure NVIDIA GPU display, OpenGL, and Prime profiles",
            "video-display-symbolic",
            [("nvidia-settings", ["nvidia-settings"])],
        ),
        (
            "Manage Services and Units",
            "Inspect and control systemd services and units",
            "system-run-symbolic",
            [("systemd-manager-pkexec", ["systemd-manager-pkexec"])],
        ),
    ]

    sys_grp = SettingsGroup("System & Software")
    sys_count = 0
    for title, sub, icon, cands in sys_items:
        cmd = _first_available(cands)
        if cmd is not None:
            sys_grp.add_row(_make_admin_row(title, sub, icon, cmd))
            sys_count += 1
    if sys_count:
        page.add_group(sys_grp)

    return page


def build_more_page() -> SettingsPage:
    page = SettingsPage(
        "More Settings",
        "Launch additional Cinnamon modules that haven't been ported yet.",
    )

    hardware = SettingsGroup("Hardware & System")
    for title, desc, mod in [
        ("Sound", "Output devices, input volume, and sound effects", "sound"),
    ]:
        hardware.add_row(
            ActionRow(
                title,
                "Open",
                lambda m=mod: _launch_cinnamon_module(m),
                subtitle=desc,
            )
        )
    page.add_group(hardware)
    return page
