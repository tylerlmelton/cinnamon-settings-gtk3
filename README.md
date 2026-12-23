# Cinnamon System Settings (Modern GTK3)

A modern, card-based **System Settings** replacement for **Linux Mint / Cinnamon**, written in Python + GTK3 (`PyGObject`) with native Cinnamon theme integration (`Mint-Y`, `Mint-L`, `Mint-X`, and community GTK3 themes), live two-way `Gio.Settings` bindings, and drop-in `cinnamon-settings <module>` CLI compatibility.

---

## Features

- **Appearance**
  - Simplified **Style & Accent** picker backed by Cinnamon's official `/usr/share/cinnamon/styles.d/*.styles` (`Mint-Y` / `Mint-L` / `Mint-X`, `Light` / `Mixed` / `Dark`, exact accent swatches, and **Auto Accent from Wallpaper** using perceptual OKLab color matching).
  - Dedicated **Advanced Theme Settings** sub-page with 2×2 preview cards (*Mouse Pointer*, *Applications*, *Icons*, *Desktop*), grouped 4-column thumbnail picker sub-pages, **Add/Remove** Cinnamon Spices theme manager, and theme settings (Dark Mode, icons in menus/buttons, scrollbar width override).
  - Unified **Background** picker with `+ Add Picture…`, user pictures at top + system wallpapers below, always-visible scrollbars, Picture Aspect, and Slideshow.
  - **Fonts & Rendering** (Default, Desktop, Document, Monospace, Window Title, Text Scaling, Hinting, Antialiasing, RGBA Order) and **Desktop & Window Effects**.
- **Preferences (Navigation Hub)**
  - **Desktop**, **General** (compositor, logout timer, memory limit), **Gestures** (Swipe / Pinch / Tap), **Language & Input**, **Notifications**, **Panel**, **Preferred Apps**, **Screensaver**, and **Startup Apps**.
- **Windows & Workspaces**
  - Window behavior, tiling, focus mode, virtual desktops, and a 2×2 **Hot Corners** grid.
- **Hardware (Navigation Hub)**
  - **Display** (per-monitor resolution, refresh rate, rotation, primary display, HiDPI/fractional scaling, and **Night Light**).
  - **Bluetooth** (native BlueZ D-Bus: power, discoverable, scan, paired & nearby devices, battery %, Trust/Trusted toggle, right-click menu, Device Info dialog, rename, and Blueman fallback).
  - **Color** (`colormgr` devices/profiles + recalibration reminders), **Disks** (`lsblk` drives/partitions/free space + GNOME Disks), **Graphics Tablet** (`xsetwacom`), **Keyboard** (sliders for repeat/blink + dedicated **Shortcuts**, **Layouts**, and **XKB Options** sub-pages), **Mouse & Touchpad**, **Network** (NetworkManager devices with toggles & settings buttons, Wi-Fi connect, proxy), **Power Management** (UPower **Batteries** & **Devices** discrete level bars, Power Mode, timers, lid/button actions, dimming), **Printers** (CUPS printers, default, pause/resume, test page, print queue), **Sound** (PipeWire/PulseAudio output/input, live **Input Level** meter, Balance/Fade/Subwoofer, **Test Sound** speaker dialog, per-app volumes, Sound Effects with file pickers & preview), and **Thunderbolt** (`boltctl`).
- **Spices**
  - Full Installed + Download manager for **Actions** (with embedded `NemoActionsOrganizer`), **Applets**, **Desklets**, and **Extensions**.
- **Accessibility**, **Privacy** (history, cleanup, NetworkManager connectivity check), **Date & Time** (interactive `TimezoneMap` + `timedated` D-Bus), **Administration** (dynamically detects installed Mint/system admin tools), and **System Information** (OS/Hardware/Storage overview, **Rename Device** via `hostnamed`, **Copy Info**, and `mintreport` launcher).
- **Navigation & Performance**
  - Browser-style **Mouse Back / Forward** (buttons 8 & 9) and `Alt+Left` / `Alt+Right` history across pages and sub-pages.
  - Lazy-loaded pages & Hardware sub-pages, progressive wallpaper batching, Pillow RGBA thumbnail caching (bypassing Glycin), and pre-compiled `.pyc` bytecode.

---

## Installation

### Option 1: Debian Package (`.deb`) — Drop-in Replacement
Download `cinnamon-settings-modern_1.0.1_all.deb` from [Releases](https://github.com/tylerlmelton/cinnamon-settings-gtk3/releases) and install:

```bash
sudo apt install ./cinnamon-settings-modern_1.0.1_all.deb
```

- Uses `dpkg-divert` to safely divert `/usr/bin/cinnamon-settings` → `/usr/bin/cinnamon-settings.orig` without breaking Cinnamon upgrades.
- Open the original settings app anytime with `cinnamon-settings --classic`.
- Uninstall cleanly to restore the original:
  ```bash
  sudo apt remove cinnamon-settings-modern
  ```

### Option 2: AppImage (Portable)
Download `CinnamonSettings-GTK3-1.0.1-x86_64.AppImage` from [Releases](https://github.com/tylerlmelton/cinnamon-settings-gtk3/releases):

```bash
chmod +x CinnamonSettings-GTK3-1.0.1-x86_64.AppImage
./CinnamonSettings-GTK3-1.0.1-x86_64.AppImage
```

### Option 3: Run from Source
```bash
git clone https://github.com/tylerlmelton/cinnamon-settings-gtk3.git
cd cinnamon-settings-gtk3
python3 main.py
```

---

## CLI Module Routing

Compatible with Cinnamon applets (Quick Settings, Sound, Network, Power, etc.):

```bash
cinnamon-settings sound
cinnamon-settings network
cinnamon-settings bluetooth
cinnamon-settings power
cinnamon-settings display
cinnamon-settings nightlight
cinnamon-settings printers
cinnamon-settings themes
cinnamon-settings panel
cinnamon-settings applets
```

---

## Building Packages

```bash
./build_deb.sh       # Outputs dist/cinnamon-settings-modern_1.0.1_all.deb
./build_appimage.sh  # Outputs dist/CinnamonSettings-GTK3-1.0.1-x86_64.AppImage
```
