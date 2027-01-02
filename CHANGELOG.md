# Changelog

## v1.4.1 (2027-01-02)
- **Display (Night Light)**: Changed **Color Temperature** to a slider (1700K–6500K) and added an **Always On** toggle (`night-light-schedule-mode = 'always'`).
- **Display (Scaling)**: Wired **User Interface Scale** and per-monitor **Scale** directly to Muffin's `org.cinnamon.Muffin.DisplayConfig` D-Bus API, bound **Enable Fractional Scaling Controls (Experimental)** to `org.cinnamon.muffin` → `experimental-features` (`x11-randr-fractional-scaling`), and replaced the legacy *Upscale Fractional Scaling* switch with **Fractional Scaling Mode** (`org.cinnamon.muffin.x11` → `fractional-scale-mode`).
- **Display (Refresh Rate & Modes)**: Read and apply Resolution, Refresh Rate, Rotation, and Primary display persistently via Muffin `DisplayConfig` with refresh rates sorted highest-first so the displayed refresh rate always matches the active mode and never fights fractional scaling.

## v1.4.0 (2027-01-01)
- **Appearance**: Added a **Frosted Glass** toggle row to enable/disable the **CinnaFrost** (`CinnaFrost@tylerlmelton`) extension directly from Appearance, along with a **Settings** button to launch its configuration dialog.
- **Preferences → Startup Apps**: Added an **Edit** button on existing `~/.config/autostart/*.desktop` entries to modify their Name, Command, Comment, and Startup Delay while preserving existing keys and comments.

## v1.3.1 (2027-01-01)
- **Spices**: Fixed multi-versioned Applets, Desklets, and Extensions (such as `RoundedCorners@klangman` storing `settings-schema.json` inside a `6.0/` version subdirectory) not showing the **Configure** button or resolving `external-configuration-app` inside the active version subdirectory.

## v1.3.0 (2026-12-30)
- **Taskbar Alignment** (*Preferences → Panel*):
  - Added a **Taskbar alignment** dropdown to switch between **Left (Classic)** and **Center (Windows 11)** panel layouts.
  - Supports saved presets from `~/.config/fluent-panel-settings/config.json` (with automatic dynamic fallback), placing `fluent-weather@tylerlmelton` on the left in the Windows 11 layout and automatically backing up/restoring its spice config and settings across switches.
  - Automatically syncs `eleven-menu@tylerlmelton`'s `menu-position` (`screen-center` ↔ `screen-left`).
  - Indexed in Home search (*"Taskbar Alignment"*).

## v1.2.0 (2026-12-25)
- **Global Themes** (*Appearance → Advanced Theme Settings → Themes*):
  - Save your complete desktop look (wallpaper, picture aspect, theme family, Light/Mixed/Dark mode, accent color, GTK theme, Cinnamon desktop theme, Icon theme, Mouse Pointer, and portal color-scheme) as a one-click **Global Theme** card.
  - Visual preview cards with rounded wallpaper thumbnails, accent color dots, **Edit (`✎`)** dialog (rename, change mode, pick wallpaper, or update snapshot to current desktop), and **Delete (`×`)** button.
  - Full **Cinnamon 6.6** background schema support: reads and writes both `picture-uri` and `picture-uri-list` (`aa{sv}`), guarded with `has_key()` for **LMDE 7** / older Cinnamon compatibility.
  - Indexed in Home search (*"Global Themes"*).

## v1.0.4 (2026-12-23)
- Silently pre-warms **Appearance** and its wallpaper thumbnail pool 150ms after the **Home** page paints for zero-lag opening.

## v1.0.3 (2026-12-22)
- Individual-settings live **dropdown search** on the Home page (locked to search box width, `Esc` closes and clears).
- Native interactive **Multi-Monitor Arrangement** canvas under *Hardware → Display* (drag-and-drop with edge snapping, **Extend**, **Mirror**, and **Apply Layout**).
- Fixed classic module fallback launching (`/usr/bin/cinnamon-settings.orig`) when installed via `.deb`.

## v1.0.2 (2026-12-22)
- Full-width **Home** tile grid with live search, header **Back (`←`)** and **Home (`⌂`)** buttons, and sidebar removed for instant startup.

## v1.0.1 (2026-12-22)
- Drop-in `cinnamon-settings <module>` CLI routing (including `nightlight`, `bluetooth`, `printers`, `sound`, `network`, etc.).
- Safe `dpkg-divert` Debian package builder (`build_deb.sh`), portable AppImage builder (`build_appimage.sh`) with pre-compiled `.pyc` bytecode, and `README.md`.
