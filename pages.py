"""Live Cinnamon settings pages built with modern GTK3."""

from __future__ import annotations

import colorsys
import json
import math
import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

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
    try:
        subprocess.Popen(
            ["cinnamon-settings", module],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileNotFoundError:
        pass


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

        def _apply_auto_accent_from_bg() -> None:
            if not auto_accent_row.switch.get_active() or not bg_settings:
                return
            wp_path = _uri_to_path(bg_settings.get_string("picture-uri"))
            variants = styles.get(state["family"], {}).get(state["mode"], [])
            matched = _pick_accent_from_wallpaper(wp_path, variants)
            if not matched:
                return
            state["variant"] = matched
            updating_ui["flag"] = True
            btn = swatch_buttons.get(matched)
            if btn is not None:
                btn.set_active(True)
            updating_ui["flag"] = False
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
                    _apply_auto_accent_from_bg()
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
                    _apply_auto_accent_from_bg()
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

    adv_group = SettingsGroup("Theme Components")
    gtk_combo_row: ComboRow | None = None
    cinn_combo_row: ComboRow | None = None

    if gtk_themes:
        gtk_combo_row = ComboRow(
            "Applications",
            gtk_themes,
            subtitle="GTK theme used by application windows",
            settings=iface,
            key="gtk-theme",
        )
        adv_group.add_row(gtk_combo_row)
    if cinn_themes:
        cinn_combo_row = ComboRow(
            "Desktop",
            cinn_themes,
            subtitle="Panel, menu, and notification styling",
            settings=cinn_theme,
            key="name",
        )
        adv_group.add_row(cinn_combo_row)
    if icon_themes:
        adv_group.add_row(
            ComboRow(
                "Icons",
                icon_themes,
                subtitle="Icon set for apps, folders, and system tray",
                settings=iface,
                key="icon-theme",
            )
        )
    if cursor_themes:
        adv_group.add_row(
            ComboRow(
                "Mouse Pointer",
                cursor_themes,
                subtitle="Cursor theme used across the desktop",
                settings=iface,
                key="cursor-theme",
            )
        )

    def _refresh_theme_dropdowns() -> None:
        if gtk_combo_row is not None and iface:
            cur = iface.get_string("gtk-theme")
            gtk_combo_row._updating = True
            gtk_combo_row.combo.remove_all()
            for val, lbl in _discover_themes("gtk-3.0", theme_dirs):
                gtk_combo_row.combo.append(val, lbl)
            gtk_combo_row.combo.set_active_id(cur)
            gtk_combo_row._updating = False
        if cinn_combo_row is not None and cinn_theme:
            cur = cinn_theme.get_string("name")
            cinn_combo_row._updating = True
            cinn_combo_row.combo.remove_all()
            for val, lbl in _discover_themes("cinnamon", theme_dirs):
                cinn_combo_row.combo.append(val, lbl)
            cinn_combo_row.combo.set_active_id(cur)
            cinn_combo_row._updating = False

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
        pb = _load_rounded_cover_pixbuf(wp_path, 168, 104, radius=8.0)
        if pb is None:
            return None

        resolved = _norm_path(wp_path) or wp_path
        overlay = Gtk.Overlay()

        tile_btn = Gtk.Button()
        tile_btn.set_tooltip_text(wp_path.name)
        tile_btn.get_style_context().add_class("wallpaper-tile-btn")
        tile_btn.add(Gtk.Image.new_from_pixbuf(pb))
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

    # Custom pictures section (shown only when user has added pictures)
    custom_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    custom_section.set_no_show_all(True)

    custom_scroll = Gtk.ScrolledWindow()
    custom_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    custom_scroll.set_propagate_natural_height(True)
    custom_scroll.set_max_content_height(368)

    custom_flow = Gtk.FlowBox()
    custom_flow.set_valign(Gtk.Align.START)
    custom_flow.set_min_children_per_line(3)
    custom_flow.set_max_children_per_line(3)
    custom_flow.set_homogeneous(True)
    custom_flow.set_selection_mode(Gtk.SelectionMode.NONE)
    custom_flow.set_row_spacing(10)
    custom_flow.set_column_spacing(10)
    custom_scroll.add(custom_flow)
    custom_section.pack_start(custom_scroll, False, False, 0)

    custom_divider = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
    custom_divider.get_style_context().add_class("wallpaper-divider")
    custom_section.pack_start(custom_divider, False, False, 0)
    wp_card_box.pack_start(custom_section, False, False, 0)

    def _rebuild_custom_grid() -> None:
        custom_tiles.clear()
        for child in custom_flow.get_children():
            custom_flow.remove(child)

        custom_wps = _discover_custom_wallpapers()
        for wp_path in custom_wps:
            res = _make_wallpaper_tile(wp_path, removable=True)
            if res is None:
                continue
            overlay, resolved, tile_btn, check_badge = res
            custom_flow.add(overlay)
            custom_tiles.append((resolved, tile_btn, check_badge))

        has_custom = bool(custom_tiles)
        if has_custom:
            rows = min(3, math.ceil(len(custom_tiles) / 3))
            custom_scroll.set_min_content_height(rows * 116 + max(0, rows - 1) * 10)
            custom_scroll.show_all()
            custom_divider.set_visible(bool(system_wallpapers))
        custom_section.set_visible(has_custom)
        _sync_wallpaper_selection()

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

        _rebuild_custom_grid()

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
            _rebuild_custom_grid()

    add_pic_btn.connect("clicked", _on_add_picture)

    # System wallpapers scrollable 3-column grid
    if system_wallpapers:
        sys_scroll = Gtk.ScrolledWindow()
        sys_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sys_scroll.set_min_content_height(368)
        sys_scroll.set_max_content_height(368)

        sys_flow = Gtk.FlowBox()
        sys_flow.set_valign(Gtk.Align.START)
        sys_flow.set_min_children_per_line(3)
        sys_flow.set_max_children_per_line(3)
        sys_flow.set_homogeneous(True)
        sys_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        sys_flow.set_row_spacing(10)
        sys_flow.set_column_spacing(10)

        for wp_path in system_wallpapers:
            res = _make_wallpaper_tile(wp_path, removable=False)
            if res is None:
                continue
            overlay, resolved, tile_btn, check_badge = res
            sys_flow.add(overlay)
            system_tiles.append((resolved, tile_btn, check_badge))

        sys_scroll.add(sys_flow)
        wp_card_box.pack_start(sys_scroll, False, False, 0)

    _rebuild_custom_grid()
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
    cinn_core = safe_settings("org.cinnamon")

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
        SwitchRow(
            "Center New Windows",
            subtitle="Open newly launched windows in the center of the screen",
            settings=muffin,
            key="center-new-windows",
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


def build_clock_page() -> SettingsPage:
    page = SettingsPage(
        "Date & Clock",
        "Configure how the date and time are displayed across Cinnamon.",
    )
    iface = safe_settings("org.cinnamon.desktop.interface")

    group = SettingsGroup("Clock Format")
    group.add_row(
        SwitchRow(
            "Use 24-Hour Clock",
            subtitle="Display time in 24-hour format instead of AM/PM",
            settings=iface,
            key="clock-use-24h",
        )
    )
    group.add_row(
        SwitchRow(
            "Show Date",
            subtitle="Include the date alongside the time",
            settings=iface,
            key="clock-show-date",
        )
    )
    group.add_row(
        SwitchRow(
            "Show Seconds",
            subtitle="Display seconds in the panel clock",
            settings=iface,
            key="clock-show-seconds",
        )
    )
    page.add_group(group)
    return page


def build_more_page() -> SettingsPage:
    page = SettingsPage(
        "More Settings",
        "Launch additional Cinnamon modules that haven't been ported yet.",
    )

    hardware = SettingsGroup("Hardware & System")
    for title, desc, mod in [
        ("Display", "Resolution, refresh rate, and multi-monitor layout", "display"),
        ("Sound", "Output devices, input volume, and sound effects", "sound"),
        ("Network", "Wi-Fi, Ethernet, VPN, and proxy settings", "network"),
        ("Bluetooth", "Pair and manage Bluetooth devices", "bluetooth"),
        ("Power Management", "Sleep timers, lid actions, and battery options", "power"),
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
