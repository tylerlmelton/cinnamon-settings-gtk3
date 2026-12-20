# Cinnamon System Settings (Modern GTK3) — Session Summary & Handoff

## Project Overview
A modern, card-based System Settings application for Linux Mint / Cinnamon built in **Python + GTK3 (`PyGObject`)** with live two-way `Gio.Settings` bindings and native theme integration (`Mint-Y`, `Mint-L`, `Mint-X`, and community GTK3 themes).

## How to Run
```bash
python3 main.py
```

## Key Decisions & Progress from This Chat
1. **GTK4 → GTK3 Pivot**:
   - Started as a Pure GTK4 prototype, then discovered that `Mint-L` and `Mint-X` only ship `gtk-3.0` themes (no `gtk-4.0` themes), causing GTK4 apps to fall back to default styling.
   - Ported the entire modern UI (sidebar + search, card-style preference groups, visual Light/Mixed/Dark tiles, accent swatches, crossfading stack) to **GTK3** for 100% native Cinnamon theme compatibility.
2. **Appearance Tab**:
   - **Simplified Style & Accent Picker**: Loads Cinnamon's official `/usr/share/cinnamon/styles.d/*.styles` JSON files directly, exposing `Mint-Y` / `Mint-L` / `Mint-X`, `Light` / `Mixed` / `Dark` visual tiles, and exact accent color swatches.
   - **Mixed Mode Panel Indicators**: Sets `org.x.apps.portal` → `color-scheme` to `"prefer-dark"` in Mixed mode so indicator icons stay white on the dark panel while GTK3 windows stay light.
   - **Advanced Theme Settings (collapsible)**: Individual dropdowns for Applications (`gtk-theme`), Desktop (`org.cinnamon.theme` → `name`), Icons (`icon-theme`), and Mouse Pointer (`cursor-theme`).
   - **Backgrounds**: Live wallpaper preview, `Choose Image…` file picker, scrollable thumbnail grid (`/usr/share/backgrounds` & `~/Pictures`), Picture Aspect (`picture-options`), and Background Slideshow (`org.cinnamon.desktop.background.slideshow`).
   - **Font Selection & Rendering**: Default, Desktop, Document, Monospace, and Window Title fonts, plus Text Scaling Factor, Hinting, Antialiasing, and RGBA Order.
   - **Desktop & Window Effects**: Full `cs_effects.py` port (`desktop-effects-workspace`, dialog/menu/startup/scrollbox effects, window open/close/minimize/resize effects, and animation speed) with master-toggle sensitivity.
   - Removed the redundant GTK `enable-animations` toggle.
3. **Other Tabs Implemented**:
   - **Windows & Workspaces** (`org.cinnamon.muffin`, `org.cinnamon.desktop.wm.preferences`)
   - **Notifications** (`org.cinnamon.desktop.notifications`)
   - **Privacy** (`org.cinnamon.desktop.privacy`)
   - **Date & Clock** (`org.cinnamon.desktop.interface`)
   - **More Settings** (hybrid launcher for unported `cinnamon-settings <module>` panels)

## Files Included
- `main.py` — Main application window, sidebar, search, and CSS loader.
- `widgets.py` — Reusable GTK3 preference widgets (`SettingsPage`, `SettingsGroup`, `SwitchRow`, `SpinRow`, `ScaleRow`, `ComboRow`, `FontRow`, `ActionRow`).
- `pages.py` — Live Cinnamon settings pages.
- `style.css` — Modern card/sidebar/swatch styling using standard GTK3 theme variables.
- `transcript.jsonl` — Full raw conversation transcript.
