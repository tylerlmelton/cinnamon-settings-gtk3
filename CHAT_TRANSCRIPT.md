# Cinnamon System Settings (Modern GTK3) — Session Summary & Handoff

## Project Overview
A modern, card-based System Settings application for Linux Mint / Cinnamon built in **Python + GTK3 (`PyGObject`)** with live two-way `Gio.Settings` bindings, native theme integration (`Mint-Y`, `Mint-L`, `Mint-X`, and community GTK3 themes), and full Cinnamon Spices support.

- **GitHub Repo (Private)**: https://github.com/tylerlmelton/cinnamon-settings-gtk3 (`main` branch)

## How to Run
```bash
python3 /home/tyler/Projects/cinnamon-settings-gtk3/main.py
```

## Current Feature Status

### 1. Appearance (`pages.py`, `spices.py`)
- **Style & Accent Picker**:
  - Reads official `/usr/share/cinnamon/styles.d/*.styles` JSON (`Mint-Y` / `Mint-L` / `Mint-X`, `Light` / `Mixed` / `Dark` visual tiles, exact accent swatches, Mixed-mode `org.x.apps.portal` → `prefer-dark`).
  - **Auto Accent from Wallpaper** toggle (persisted in `~/.config/cinnamon-settings-gtk3/prefs.json`): Extracts dominant vibrant color from the active wallpaper using perceptual **OKLab** color matching with chroma preservation (so vivid orange/amber/gold matches **Orange**, muted tan matches **Sand**, monochrome matches **Grey**). Live-updates on wallpaper/family/mode changes; manual swatch click turns auto-accent off.
- **Advanced Theme Settings (Dedicated Sub-Page)**:
  - Opened via a full-width `NavigationRow` button (`SLIDE_LEFT_RIGHT` transition, `← Appearance` back button).
  - **Themes tab**: Individual dropdowns for Applications (`gtk-theme`), Desktop (`org.cinnamon.theme` → `name`), Icons (`icon-theme`), and Mouse Pointer (`cursor-theme`), auto-refreshed when themes are installed/removed.
  - **Add/Remove tab**: Installed user themes (`~/.themes`, `~/.local/share/themes`) + Cinnamon Spices `themes.json` catalog with async cached `104×64` preview thumbnails, **More Info** button (opens Cinnamon Spices webpage), search, sort, **Apply**, **Install**, **Update**, and **Remove**.
  - **Settings tab** (ported from `cs_themes.py`): Dark Mode (`org.x.apps.portal`), Show Icons in Menus/Buttons (`xsettings`), Jump to Position When Clicking in a Trough (`~/.config/gtk-3.0/settings.ini`), Use Overlay Scrollbars, and Override Scrollbar Width (`2–40 px` in `~/.config/gtk-3.0/gtk.css` using Cinnamon's official markers).
- **Background (GNOME Settings style)**:
  - Header `+ Add Picture…` button copies selected image(s) into `~/.local/share/backgrounds/` (deduplicated).
  - Scrollable 3-column grid for **Added Pictures** (with top-right `×` remove buttons) + horizontal divider + scrollable 3-column grid for **System Wallpapers** (`/usr/share/backgrounds`), both sized for 3 rows (`368px`).
  - Cairo-clipped rounded center-cropped thumbnails (`168×104`) with active accent border and bottom-right checkmark (`✓`) badge.
  - Picture Aspect (`picture-options`) and Background Slideshow (`org.cinnamon.desktop.background.slideshow`).
- **Fonts & Rendering**: Default, Desktop, Document, Monospace, Window Title fonts, Text Scaling Factor, Hinting, Antialiasing, RGBA Order.
- **Desktop & Window Effects**: Full `cs_effects.py` port with master-toggle sensitivity.
- **Interface & Readability**: Overlay Scrollbars & High Contrast.

### 2. Windows & Workspaces (`pages.py`)
- Window focus mode, center new windows, attach modal dialogs, edge tiling, auto-maximize, raise on click, workspace count, dynamic workspaces, wrap-around.

### 3. Spices (`spices.py`)
All four Cinnamon Spices categories are implemented with Installed + Download tabs backed by Cinnamon Spices' official JSON catalogs and `~/.cache/cinnamon/spices/` caches:
- **Actions**: Installed system + user Nemo actions (`org.nemo.plugins` → `disabled-actions`), Download/Install/Update/Uninstall from `actions.json`, and an inline **Layout** tab embedding Nemo's native `NemoActionsOrganizer`.
- **Applets**: Installed system + user applets (`org.cinnamon` → `enabled-applets`, `next-applet-id`), Configure (`xlet-settings applet <uuid>`), multi-instance `+` / `×N` support, D-Bus `ReloadXlet` hot-reload on update, Download from `applets.json`.
- **Desklets**: Installed system + user desklets (`org.cinnamon` → `enabled-desklets`, `next-desklet-id`), Configure, multi-instance support, Download from `desklets.json`, plus **General Settings** tab (`desklet-decorations`, `desklet-snap`, `desklet-snap-interval`, `lock-desklets`).
- **Extensions**: Installed system + user extensions (`org.cinnamon` → `enabled-extensions`), Configure (`xlet-settings extension <uuid>`), D-Bus hot-reload, Download from `extensions.json`.

### 4. Notifications (`pages.py`)
- Display, bottom placement, fullscreen, fade on mouseover, duration (`org.cinnamon.desktop.notifications`).

### 5. Privacy (`pages.py`)
- Remember recently accessed files, automatic trash/temp cleanup (`org.cinnamon.desktop.privacy`), and **Internet Connectivity → Check Connectivity** via `NM.Client` (`libnm`).

### 6. Date & Clock (`pages.py`)
- 24-hour clock, show date, show seconds (`org.cinnamon.desktop.interface`).

### 7. More Settings (`pages.py`)
- Hybrid launcher for remaining unported hardware/system modules (`display`, `sound`, `network`, `bluetooth`, `power`).

## Files Included
- `main.py` — Main application window, sidebar, search, and CSS loader.
- `widgets.py` — Reusable GTK3 preference widgets (`SettingsPage` with sub-page back button, `SettingsGroup` with header suffix, `SwitchRow`, `SpinRow`, `ScaleRow`, `ComboRow`, `FontRow`, `ActionRow`, `NavigationRow`).
- `pages.py` — Appearance (with Advanced Theme Settings sub-page), Windows & Workspaces, Notifications, Privacy, Date & Clock, More Settings.
- `spices.py` — Spices hub (Actions, Applets, Desklets, Extensions) + Add/Remove Themes manager.
- `style.css` — Native GTK3 theme-variable styling.
- `.gitignore` — Ignores `__pycache__/`, `*.py[cod]`, `.venv/`, and `transcript.jsonl`.
- `CHAT_TRANSCRIPT.md` — This up-to-date handoff summary.
- `transcript.jsonl` — Full raw conversation transcript from this session.
