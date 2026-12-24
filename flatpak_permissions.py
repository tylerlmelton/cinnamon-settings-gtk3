"""Flatpak Permissions manager (full Flatseal feature parity) for Cinnamon Settings."""

from __future__ import annotations

import datetime
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from widgets import SettingsGroup

GLOBAL_APP_ID = "global"

# Context toggle definitions: (context_key, value, title, subtitle)
SHARE_PERMS: list[tuple[str, str, str, str]] = [
    ("shared", "network", "Network", "share=network"),
    ("shared", "ipc", "Inter-process communications", "share=ipc"),
]

SOCKET_PERMS: list[tuple[str, str, str, str]] = [
    ("sockets", "x11", "X11 windowing system", "socket=x11"),
    ("sockets", "wayland", "Wayland windowing system", "socket=wayland"),
    ("sockets", "fallback-x11", "Fallback to X11 windowing system", "socket=fallback-x11"),
    ("sockets", "pulseaudio", "PulseAudio sound server", "socket=pulseaudio"),
    ("sockets", "session-bus", "D-Bus session bus", "socket=session-bus"),
    ("sockets", "system-bus", "D-Bus system bus", "socket=system-bus"),
    ("sockets", "ssh-auth", "Secure Shell agent", "socket=ssh-auth"),
    ("sockets", "pcsc", "Smart cards", "socket=pcsc"),
    ("sockets", "cups", "Printing system", "socket=cups"),
    ("sockets", "gpg-agent", "GPG-Agent directories", "socket=gpg-agent"),
]

DEVICE_PERMS: list[tuple[str, str, str, str]] = [
    ("devices", "dri", "GPU acceleration", "device=dri"),
    ("devices", "input", "Input devices", "device=input"),
    ("devices", "kvm", "Virtualization", "device=kvm"),
    ("devices", "shm", "Shared memory", "device=shm"),
    ("devices", "all", "All devices (e.g. webcam)", "device=all"),
]

ALLOW_PERMS: list[tuple[str, str, str, str]] = [
    ("features", "devel", "Development syscalls (e.g. ptrace)", "allow=devel"),
    ("features", "multiarch", "Programs from other architectures", "allow=multiarch"),
    ("features", "bluetooth", "Bluetooth", "allow=bluetooth"),
    ("features", "canbus", "Controller Area Network bus", "allow=canbus"),
    ("features", "per-app-dev-shm", "Application shared memory", "allow=per-app-dev-shm"),
]

FILESYSTEM_TOGGLE_PERMS: list[tuple[str, str, str, str]] = [
    ("filesystems", "host", "All system files", "filesystem=host"),
    ("filesystems", "host-os", "All system libraries, executables and static data", "filesystem=host-os"),
    ("filesystems", "host-etc", "All system configurations", "filesystem=host-etc"),
    ("filesystems", "home", "All user files", "filesystem=home"),
]

FILESYSTEM_TOGGLE_VALUES = {v for _k, v, _t, _s in FILESYSTEM_TOGGLE_PERMS}

# Portal definitions: (table, perm_id, title, subtitle, allow_vals, deny_vals)
PORTAL_PERMS: list[tuple[str, str, str, str, list[str], list[str]]] = [
    ("background", "background", "Background", "Can run in the background", ["yes"], ["no"]),
    ("notifications", "notification", "Notifications", "Can send notifications", ["yes"], ["no"]),
    ("devices", "microphone", "Microphone", "Can use the microphone", ["yes"], ["no"]),
    ("devices", "speakers", "Speakers", "Can use the speakers", ["yes"], ["no"]),
    ("devices", "camera", "Camera", "Can use the camera", ["yes"], ["no"]),
    ("location", "location", "Location", "Can access your location", ["EXACT", "0"], ["NONE", "0"]),
]

_VALID_XDG_DIRS = {
    "xdg-desktop",
    "xdg-documents",
    "xdg-download",
    "xdg-music",
    "xdg-pictures",
    "xdg-public-share",
    "xdg-templates",
    "xdg-videos",
    "xdg-run",
    "xdg-config",
    "xdg-cache",
    "xdg-data",
    "home",
    "host",
    "host-os",
    "host-etc",
}

_RELEASE_VER_RE = re.compile(r'<release\b[^>]*\bversion=["\']([^"\']+)["\']')
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BUS_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+(\.\*)?$")


@dataclass
class FlatpakAppInfo:
    app_id: str
    name: str
    icon_name: str
    installation: str  # "system" | "user" | "global"
    active_dir: Path | None = None
    root_dir: Path | None = None
    # Lazily populated details
    _details_loaded: bool = False
    runtime: str = ""
    version: str = ""
    last_updated: str = ""


@dataclass
class KeyfileData:
    context: dict[str, list[str]] = field(default_factory=dict)
    environment: dict[str, str] = field(default_factory=dict)
    session_bus: dict[str, str] = field(default_factory=dict)
    system_bus: dict[str, str] = field(default_factory=dict)
    runtime: str = ""

    def is_empty(self) -> bool:
        return (
            not any(self.context.values())
            and not self.environment
            and not self.session_bus
            and not self.system_bus
        )


def _get_user_flatpak_dir() -> Path:
    env = os.environ.get("FLATPAK_USER_DIR")
    if env:
        return Path(env)
    return Path(GLib.get_user_data_dir()) / "flatpak"


def _get_system_flatpak_dirs() -> list[Path]:
    env = os.environ.get("FLATPAK_SYSTEM_DIR")
    dirs: list[Path] = [Path(env)] if env else [Path("/var/lib/flatpak")]
    extra_conf_dir = Path("/etc/flatpak/installations.d")
    if extra_conf_dir.is_dir():
        try:
            for entry in sorted(os.scandir(extra_conf_dir), key=lambda e: e.name):
                if not entry.name.endswith(".conf") or not entry.is_file():
                    continue
                kf = GLib.KeyFile()
                try:
                    kf.load_from_file(entry.path, GLib.KeyFileFlags.NONE)
                    for group in kf.get_groups()[0]:
                        try:
                            p = Path(kf.get_string(group, "Path"))
                            if p not in dirs and p.is_dir():
                                dirs.append(p)
                        except GLib.Error:
                            continue
                except GLib.Error:
                    continue
        except OSError:
            pass
    return dirs


def _get_overrides_dir() -> Path:
    return _get_user_flatpak_dir() / "overrides"


def _fast_parse_desktop_name_icon(desktop_path: Path) -> tuple[str, str]:
    """Read Name and Icon from a .desktop file without full KeyFile overhead."""
    name = ""
    icon = ""
    in_entry = False
    try:
        with desktop_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith("["):
                    if in_entry:
                        break
                    in_entry = s == "[Desktop Entry]"
                    continue
                if not in_entry:
                    continue
                if not name and s.startswith("Name="):
                    name = s[5:].strip()
                elif not icon and s.startswith("Icon="):
                    icon = s[5:].strip()
                if name and icon:
                    break
    except OSError:
        pass
    return name, icon


def discover_flatpak_apps() -> list[FlatpakAppInfo]:
    """Fast pure-filesystem discovery of installed Flatpak apps (zero subprocesses)."""
    apps_by_id: dict[str, FlatpakAppInfo] = {}

    roots: list[tuple[str, Path]] = []
    for sys_dir in _get_system_flatpak_dirs():
        roots.append(("system", sys_dir))
    roots.append(("user", _get_user_flatpak_dir()))

    # Scan system first, then user so user overrides system entry if duplicated
    for installation, root in roots:
        app_base = root / "app"
        if not app_base.is_dir():
            continue
        try:
            entries = list(os.scandir(app_base))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            app_id = entry.name
            active_dir = Path(entry.path) / "current" / "active"
            meta_file = active_dir / "metadata"
            if not meta_file.is_file():
                continue

            name = ""
            icon = app_id
            desktop_dir = active_dir / "export" / "share" / "applications"
            desktop_file = desktop_dir / f"{app_id}.desktop"
            if desktop_file.is_file():
                name, icon_found = _fast_parse_desktop_name_icon(desktop_file)
                if icon_found:
                    icon = icon_found
            elif desktop_dir.is_dir():
                try:
                    for de in os.scandir(desktop_dir):
                        if de.name.endswith(".desktop") and de.is_file():
                            name, icon_found = _fast_parse_desktop_name_icon(Path(de.path))
                            if icon_found:
                                icon = icon_found
                            break
                except OSError:
                    pass

            if not name:
                # Fallback: humanize last segment of app_id
                name = app_id.rsplit(".", 1)[-1]

            apps_by_id[app_id] = FlatpakAppInfo(
                app_id=app_id,
                name=name,
                icon_name=icon,
                installation=installation,
                active_dir=active_dir,
                root_dir=root,
            )

    apps = sorted(apps_by_id.values(), key=lambda a: a.name.lower())
    return apps


def load_app_details(app: FlatpakAppInfo) -> None:
    """Lazily populate runtime, version, and last-updated timestamp for a single app."""
    if app._details_loaded or app.active_dir is None:
        return
    app._details_loaded = True

    # Last updated timestamp from deploy file or active_dir
    try:
        deploy_file = app.active_dir / "deploy"
        st = deploy_file.stat() if deploy_file.exists() else app.active_dir.stat()
        dt = datetime.datetime.fromtimestamp(st.st_mtime)
        app.last_updated = dt.strftime("%Y-%m-%d")
    except OSError:
        app.last_updated = ""

    # Version from exported metainfo/appdata XML (read only first 8KB for speed)
    metainfo_dir = app.active_dir / "export" / "share" / "metainfo"
    if metainfo_dir.is_dir():
        candidates = [
            metainfo_dir / f"{app.app_id}.metainfo.xml",
            metainfo_dir / f"{app.app_id}.appdata.xml",
        ]
        for cand in candidates:
            if cand.is_file():
                try:
                    with cand.open("r", encoding="utf-8", errors="replace") as f:
                        chunk = f.read(16384)
                    m = _RELEASE_VER_RE.search(chunk)
                    if m:
                        app.version = m.group(1)
                        break
                except OSError:
                    pass


def read_keyfile(path: Path) -> KeyfileData:
    """Parse a Flatpak metadata or override keyfile via GLib.KeyFile."""
    data = KeyfileData()
    if not path.is_file():
        return data
    kf = GLib.KeyFile()
    try:
        kf.load_from_file(str(path), GLib.KeyFileFlags.NONE)
    except GLib.Error:
        return data

    if kf.has_group("Application"):
        try:
            data.runtime = kf.get_string("Application", "runtime")
        except GLib.Error:
            pass

    if kf.has_group("Context"):
        try:
            keys, _ = kf.get_keys("Context")
            for k in keys:
                try:
                    vals = [v for v in kf.get_string_list("Context", k) if v]
                    if vals:
                        data.context[k] = vals
                except GLib.Error:
                    pass
        except GLib.Error:
            pass

    if kf.has_group("Environment"):
        try:
            keys, _ = kf.get_keys("Environment")
            for k in keys:
                try:
                    data.environment[k] = kf.get_string("Environment", k)
                except GLib.Error:
                    pass
        except GLib.Error:
            pass

    if kf.has_group("Session Bus Policy"):
        try:
            keys, _ = kf.get_keys("Session Bus Policy")
            for k in keys:
                try:
                    data.session_bus[k] = kf.get_string("Session Bus Policy", k)
                except GLib.Error:
                    pass
        except GLib.Error:
            pass

    if kf.has_group("System Bus Policy"):
        try:
            keys, _ = kf.get_keys("System Bus Policy")
            for k in keys:
                try:
                    data.system_bus[k] = kf.get_string("System Bus Policy", k)
                except GLib.Error:
                    pass
        except GLib.Error:
            pass

    return data


def write_override_keyfile(path: Path, data: KeyfileData) -> None:
    """Atomically write an override keyfile, or delete it if empty."""
    if data.is_empty():
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return

    kf = GLib.KeyFile()
    for k, vals in data.context.items():
        clean = [v for v in vals if v]
        if clean:
            kf.set_string_list("Context", k, clean)
    for k, v in data.environment.items():
        if k:
            kf.set_string("Environment", k, v)
    for k, v in data.session_bus.items():
        if k and v:
            kf.set_string("Session Bus Policy", k, v)
    for k, v in data.system_bus.items():
        if k and v:
            kf.set_string("System Bus Policy", k, v)

    content, _length = kf.to_data()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".override-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _strip_fs_mode(entry: str) -> str:
    """Strip :ro / :rw / :create suffix from a filesystem path entry."""
    for suffix in (":ro", ":rw", ":create"):
        if entry.endswith(suffix):
            return entry[: -len(suffix)]
    return entry


def _is_standard_fs_toggle(entry: str) -> str | None:
    """Return the toggle name ('host', 'host-os', 'host-etc', 'home') if entry is a standard toggle."""
    raw = entry[1:] if entry.startswith("!") else entry
    if raw in FILESYSTEM_TOGGLE_VALUES:
        return raw
    if raw.endswith(":rw") and raw[:-3] in FILESYSTEM_TOGGLE_VALUES:
        return raw[:-3]
    return None


def validate_filesystem_entry(entry: str) -> tuple[bool, str]:
    """Validate Flatpak filesystem override syntax (matching Flatseal validation)."""
    s = entry.strip()
    if not s:
        return False, "Path cannot be empty"
    if ";" in s:
        return False, "Semicolons are not allowed"
    negated = s.startswith("!")
    body = s[1:] if negated else s
    if not body:
        return False, "Path cannot be empty"
    if ":" in body:
        parts = body.rsplit(":", 1)
        if parts[1] not in ("ro", "rw", "create"):
            return False, "Mode must be :ro, :rw, or :create"
        if negated:
            return False, "Negated paths (!path) should not specify :ro/:rw/:create"
        body = parts[0]
    if body.startswith("/") or body.startswith("~/") or body == "~":
        return True, ""
    head = body.split("/", 1)[0]
    if head in _VALID_XDG_DIRS:
        return True, ""
    return False, "Use an absolute path (/…), ~/…, or xdg-* directory"


def validate_persistent_entry(entry: str) -> tuple[bool, str]:
    s = entry.strip()
    if not s:
        return False, "Path cannot be empty"
    if ";" in s or s.startswith("/") or ".." in s.split("/"):
        return False, "Must be a relative path inside the home directory (e.g. .mozilla)"
    return True, ""


def validate_env_entry(entry: str) -> tuple[bool, str]:
    s = entry.strip()
    if "=" not in s:
        return False, "Use KEY=VALUE format"
    key, _val = s.split("=", 1)
    if not _ENV_KEY_RE.match(key):
        return False, "Variable name must be alphanumeric/underscore"
    return True, ""


def validate_bus_entry(entry: str) -> tuple[bool, str]:
    s = entry.strip()
    if not s or "." not in s or not _BUS_NAME_RE.match(s):
        return False, "Enter a valid D-Bus name (e.g. org.freedesktop.Notifications)"
    return True, ""


class FlatpakPermissionsStore:
    """Manages reading, merging, and updating Flatpak metadata and user overrides."""

    def __init__(self) -> None:
        self.overrides_dir = _get_overrides_dir()
        self._metadata_cache: dict[str, KeyfileData] = {}
        self._override_cache: dict[str, KeyfileData] = {}

    def invalidate_cache(self) -> None:
        self._metadata_cache.clear()
        self._override_cache.clear()

    def override_path(self, app_id: str) -> Path:
        return self.overrides_dir / app_id

    def has_override(self, app_id: str) -> bool:
        p = self.override_path(app_id)
        if not p.is_file():
            return False
        ovr = self.get_override(app_id)
        return not ovr.is_empty()

    def get_metadata(self, app: FlatpakAppInfo) -> KeyfileData:
        if app.app_id == GLOBAL_APP_ID or app.active_dir is None:
            return KeyfileData()
        cached = self._metadata_cache.get(app.app_id)
        if cached is not None:
            return cached
        data = read_keyfile(app.active_dir / "metadata")
        self._metadata_cache[app.app_id] = data
        return data

    def get_override(self, app_id: str) -> KeyfileData:
        cached = self._override_cache.get(app_id)
        if cached is not None:
            return cached
        data = read_keyfile(self.override_path(app_id))
        self._override_cache[app_id] = data
        return data

    def _save_override(self, app_id: str, data: KeyfileData) -> None:
        write_override_keyfile(self.override_path(app_id), data)
        self._override_cache[app_id] = data

    def reset_app(self, app_id: str) -> None:
        empty = KeyfileData()
        self._save_override(app_id, empty)

    # --- Context toggle helpers ---

    @staticmethod
    def _eval_context_toggle(items: list[str], value: str, is_fs: bool = False) -> bool | None:
        """Return True if enabled, False if negated, None if not mentioned."""
        result: bool | None = None
        for item in items:
            if is_fs:
                t = _is_standard_fs_toggle(item)
                if t == value:
                    result = not item.startswith("!")
            else:
                if item == value:
                    result = True
                elif item == f"!{value}":
                    result = False
        return result

    def get_toggle_state(
        self, app: FlatpakAppInfo, ctx_key: str, value: str
    ) -> tuple[bool, bool, bool]:
        """Return (effective_active, overridden_by_this, inherited_from_global)."""
        is_fs = ctx_key == "filesystems"
        if app.app_id == GLOBAL_APP_ID:
            g_ovr = self.get_override(GLOBAL_APP_ID)
            g_val = self._eval_context_toggle(g_ovr.context.get(ctx_key, []), value, is_fs)
            return (bool(g_val), g_val is not None, False)

        meta = self.get_metadata(app)
        g_ovr = self.get_override(GLOBAL_APP_ID)
        a_ovr = self.get_override(app.app_id)

        default_state = self._eval_context_toggle(meta.context.get(ctx_key, []), value, is_fs)
        global_state = self._eval_context_toggle(g_ovr.context.get(ctx_key, []), value, is_fs)
        app_state = self._eval_context_toggle(a_ovr.context.get(ctx_key, []), value, is_fs)

        base = default_state if default_state is not None else False
        inherited = False
        if global_state is not None:
            base = global_state
            inherited = True

        if app_state is not None:
            return (app_state, True, False)
        return (base, False, inherited)

    def set_toggle_state(self, app: FlatpakAppInfo, ctx_key: str, value: str, active: bool) -> None:
        is_fs = ctx_key == "filesystems"
        ovr = self.get_override(app.app_id)
        items = list(ovr.context.get(ctx_key, []))

        # Remove any existing mention of this toggle in current override
        if is_fs:
            items = [it for it in items if _is_standard_fs_toggle(it) != value]
        else:
            items = [it for it in items if it not in (value, f"!{value}")]

        if app.app_id == GLOBAL_APP_ID:
            # In global overrides, turning ON writes value; turning OFF removes it
            # (or if user explicitly wants to deny globally, we only write value when ON;
            # wait: Flatseal writes `value` when ON and removes when OFF in global)
            if active:
                items.append(value)
        else:
            meta = self.get_metadata(app)
            g_ovr = self.get_override(GLOBAL_APP_ID)
            default_state = self._eval_context_toggle(meta.context.get(ctx_key, []), value, is_fs)
            global_state = self._eval_context_toggle(g_ovr.context.get(ctx_key, []), value, is_fs)
            base = default_state if default_state is not None else False
            if global_state is not None:
                base = global_state

            if active != base:
                items.append(value if active else f"!{value}")

        if items:
            ovr.context[ctx_key] = items
        else:
            ovr.context.pop(ctx_key, None)
        self._save_override(app.app_id, ovr)

    # --- Custom Filesystems ("Other files") ---

    def get_custom_filesystems(self, app: FlatpakAppInfo) -> list[tuple[str, bool]]:
        """Return list of (entry, is_overridden) for non-standard filesystem entries."""
        def _collect(kf: KeyfileData) -> list[str]:
            return [
                it for it in kf.context.get("filesystems", [])
                if _is_standard_fs_toggle(it) is None
            ]

        if app.app_id == GLOBAL_APP_ID:
            return [(it, True) for it in _collect(self.get_override(GLOBAL_APP_ID))]

        meta_items = _collect(self.get_metadata(app))
        global_items = _collect(self.get_override(GLOBAL_APP_ID))
        app_items = _collect(self.get_override(app.app_id))

        # Apply base (meta + global), then app overrides
        merged: list[tuple[str, bool]] = []
        by_base: dict[str, int] = {}

        def _apply(entries: list[str], overridden: bool) -> None:
            for it in entries:
                if it.startswith("!"):
                    target = _strip_fs_mode(it[1:])
                    if target in by_base:
                        idx = by_base.pop(target)
                        merged[idx] = ("", False)
                    elif overridden:
                        # Explicit negation for something not in base (keep visible)
                        by_base[it] = len(merged)
                        merged.append((it, True))
                else:
                    target = _strip_fs_mode(it)
                    if target in by_base:
                        idx = by_base[target]
                        merged[idx] = (it, overridden)
                    else:
                        by_base[target] = len(merged)
                        merged.append((it, overridden))

        _apply(meta_items, False)
        _apply(global_items, True)
        _apply(app_items, True)
        return [(entry, ovr) for entry, ovr in merged if entry]

    def set_custom_filesystems(self, app: FlatpakAppInfo, new_entries: list[str]) -> None:
        """Persist the full list of custom filesystem entries into app overrides."""
        ovr = self.get_override(app.app_id)
        # Preserve standard filesystem toggles in ovr
        std_items = [
            it for it in ovr.context.get("filesystems", [])
            if _is_standard_fs_toggle(it) is not None
        ]
        clean_new = [e.strip() for e in new_entries if e.strip()]

        if app.app_id == GLOBAL_APP_ID:
            combined = std_items + clean_new
        else:
            # Compute base custom entries (meta + global)
            base_entries: dict[str, str] = {}
            for src in (self.get_metadata(app), self.get_override(GLOBAL_APP_ID)):
                for it in src.context.get("filesystems", []):
                    if _is_standard_fs_toggle(it) is not None:
                        continue
                    if it.startswith("!"):
                        base_entries.pop(_strip_fs_mode(it[1:]), None)
                    else:
                        base_entries[_strip_fs_mode(it)] = it

            new_by_base: dict[str, str] = {}
            extra_negations: list[str] = []
            for it in clean_new:
                if it.startswith("!"):
                    extra_negations.append(it)
                else:
                    new_by_base[_strip_fs_mode(it)] = it

            diff_items: list[str] = []
            # Any base entry missing from new_by_base needs negation
            for bpath in base_entries:
                if bpath not in new_by_base:
                    diff_items.append(f"!{bpath}")
            # Any entry added or modified compared to base
            for bpath, full in new_by_base.items():
                if base_entries.get(bpath) != full:
                    diff_items.append(full)
            diff_items.extend(extra_negations)
            combined = std_items + diff_items

        if combined:
            ovr.context["filesystems"] = combined
        else:
            ovr.context.pop("filesystems", None)
        self._save_override(app.app_id, ovr)

    # --- Persistent paths ---

    def get_persistent(self, app: FlatpakAppInfo) -> list[tuple[str, bool]]:
        if app.app_id == GLOBAL_APP_ID:
            return []
        meta_items = list(self.get_metadata(app).context.get("persistent", []))
        app_items = list(self.get_override(app.app_id).context.get("persistent", []))
        result: list[tuple[str, bool]] = []
        seen: set[str] = set()
        for it in meta_items:
            if it not in seen:
                seen.add(it)
                result.append((it, False))
        for it in app_items:
            if it not in seen:
                seen.add(it)
                result.append((it, True))
        return result

    def set_persistent(self, app: FlatpakAppInfo, new_entries: list[str]) -> None:
        if app.app_id == GLOBAL_APP_ID:
            return
        meta_set = set(self.get_metadata(app).context.get("persistent", []))
        ovr = self.get_override(app.app_id)
        added = [e.strip() for e in new_entries if e.strip() and e.strip() not in meta_set]
        if added:
            ovr.context["persistent"] = added
        else:
            ovr.context.pop("persistent", None)
        self._save_override(app.app_id, ovr)

    # --- Environment variables ---

    def get_environment(self, app: FlatpakAppInfo) -> list[tuple[str, bool]]:
        """Return list of ('KEY=VALUE', is_overridden)."""
        if app.app_id == GLOBAL_APP_ID:
            env = self.get_override(GLOBAL_APP_ID).environment
            return [(f"{k}={v}", True) for k, v in env.items()]

        meta = self.get_metadata(app)
        g_ovr = self.get_override(GLOBAL_APP_ID)
        a_ovr = self.get_override(app.app_id)

        merged: dict[str, tuple[str, bool]] = {}
        for k, v in meta.environment.items():
            merged[k] = (v, False)
        for k in g_ovr.context.get("unset-environment", []):
            merged.pop(k, None)
        for k, v in g_ovr.environment.items():
            merged[k] = (v, True)
        for k in a_ovr.context.get("unset-environment", []):
            merged.pop(k, None)
        for k, v in a_ovr.environment.items():
            merged[k] = (v, True)
        return [(f"{k}={v}", is_ovr) for k, (v, is_ovr) in merged.items()]

    def set_environment(self, app: FlatpakAppInfo, new_entries: list[str]) -> None:
        parsed: dict[str, str] = {}
        for entry in new_entries:
            s = entry.strip()
            if "=" in s:
                k, v = s.split("=", 1)
                if k:
                    parsed[k] = v

        ovr = self.get_override(app.app_id)
        if app.app_id == GLOBAL_APP_ID:
            ovr.environment = parsed
            ovr.context.pop("unset-environment", None)
        else:
            base: dict[str, str] = dict(self.get_metadata(app).environment)
            g_ovr = self.get_override(GLOBAL_APP_ID)
            for k in g_ovr.context.get("unset-environment", []):
                base.pop(k, None)
            base.update(g_ovr.environment)

            unset = [k for k in base if k not in parsed]
            diff_env = {k: v for k, v in parsed.items() if base.get(k) != v}
            ovr.environment = diff_env
            if unset:
                ovr.context["unset-environment"] = unset
            else:
                ovr.context.pop("unset-environment", None)
        self._save_override(app.app_id, ovr)

    # --- Session / System Bus Policies ---

    def get_bus_names(
        self, app: FlatpakAppInfo, bus_type: str, policy: str
    ) -> list[tuple[str, bool]]:
        """bus_type: 'session' | 'system'; policy: 'talk' | 'own'."""
        attr = "session_bus" if bus_type == "session" else "system_bus"
        if app.app_id == GLOBAL_APP_ID:
            d = getattr(self.get_override(GLOBAL_APP_ID), attr)
            return [(k, True) for k, v in d.items() if v == policy]

        merged: dict[str, tuple[str, bool]] = {}
        for k, v in getattr(self.get_metadata(app), attr).items():
            merged[k] = (v, False)
        for k, v in getattr(self.get_override(GLOBAL_APP_ID), attr).items():
            merged[k] = (v, True)
        for k, v in getattr(self.get_override(app.app_id), attr).items():
            merged[k] = (v, True)
        return [(k, is_ovr) for k, (v, is_ovr) in merged.items() if v == policy]

    def set_bus_names(
        self, app: FlatpakAppInfo, bus_type: str, policy: str, new_names: list[str]
    ) -> None:
        attr = "session_bus" if bus_type == "session" else "system_bus"
        clean_new = [n.strip() for n in new_names if n.strip()]
        new_set = set(clean_new)
        ovr = self.get_override(app.app_id)
        ovr_map: dict[str, str] = dict(getattr(ovr, attr))

        if app.app_id == GLOBAL_APP_ID:
            # Remove old entries of this policy, add new ones
            for k in [k for k, v in ovr_map.items() if v == policy]:
                ovr_map.pop(k, None)
            for name in clean_new:
                ovr_map[name] = policy
        else:
            base: dict[str, str] = dict(getattr(self.get_metadata(app), attr))
            base.update(getattr(self.get_override(GLOBAL_APP_ID), attr))

            # Clear previous overrides that were setting this policy or negating base entries of this policy
            for k in list(ovr_map.keys()):
                if ovr_map[k] == policy or (ovr_map[k] == "none" and base.get(k) == policy):
                    ovr_map.pop(k, None)

            # Any base entry with this policy removed by user -> set to 'none'
            for k, v in base.items():
                if v == policy and k not in new_set:
                    ovr_map[k] = "none"

            # Any new entry not already having this policy in base -> set to policy
            for name in clean_new:
                if base.get(name) != policy:
                    ovr_map[name] = policy

        setattr(ovr, attr, ovr_map)
        self._save_override(app.app_id, ovr)


class PortalPermissionsClient:
    """Async D-Bus client for org.freedesktop.impl.portal.PermissionStore."""

    BUS_NAME = "org.freedesktop.impl.portal.PermissionStore"
    OBJ_PATH = "/org/freedesktop/impl/portal/PermissionStore"
    IFACE = "org.freedesktop.impl.portal.PermissionStore"

    def __init__(self, on_ready: Callable[[], None]) -> None:
        self._proxy: Gio.DBusProxy | None = None
        self._ready = False
        self._available = False
        self._on_ready = on_ready
        # (table, perm_id) -> dict[app_id, list[str]]
        self._tables: dict[tuple[str, str], dict[str, list[str]]] = {}
        self._pending_lookups = 0

        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES | Gio.DBusProxyFlags.DO_NOT_CONNECT_SIGNALS,
            None,
            self.BUS_NAME,
            self.OBJ_PATH,
            self.IFACE,
            None,
            self._on_proxy_ready,
        )

    @property
    def available(self) -> bool:
        return self._available

    def _on_proxy_ready(self, _source, result) -> None:
        try:
            proxy = Gio.DBusProxy.new_for_bus_finish(result)
            if proxy.get_name_owner() is None:
                self._available = False
                self._ready = True
                self._on_ready()
                return
            self._proxy = proxy
            self._available = True
            self.refresh(self._on_ready)
        except GLib.Error:
            self._available = False
            self._ready = True
            self._on_ready()

    def refresh(self, callback: Callable[[], None] | None = None) -> None:
        if not self._available or self._proxy is None:
            if callback:
                callback()
            return
        self._tables.clear()
        self._pending_lookups = len(PORTAL_PERMS)
        for table, pid, _t, _s, _a, _d in PORTAL_PERMS:
            self._proxy.call(
                "Lookup",
                GLib.Variant("(ss)", (table, pid)),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
                self._on_lookup_done,
                (table, pid, callback),
            )

    def _on_lookup_done(self, proxy: Gio.DBusProxy, result, user_data) -> None:
        table, pid, callback = user_data
        try:
            res = proxy.call_finish(result)
            perms_dict = res.unpack()[0]  # dict[str, list[str]]
            self._tables[(table, pid)] = {k: list(v) for k, v in perms_dict.items()}
        except GLib.Error:
            self._tables[(table, pid)] = {}
        self._pending_lookups -= 1
        if self._pending_lookups <= 0:
            self._ready = True
            if callback:
                callback()

    def get_state(self, app_id: str, table: str, pid: str) -> tuple[bool, bool]:
        """Return (is_set, is_allowed)."""
        entries = self._tables.get((table, pid), {})
        if app_id not in entries:
            return (False, False)
        vals = entries[app_id]
        if not vals:
            return (True, False)
        if table == "location":
            return (True, vals[0].upper() != "NONE")
        return (True, vals[0].lower() == "yes")

    def has_any_for_app(self, app_id: str) -> bool:
        return any(app_id in entries for entries in self._tables.values())

    def set_state(
        self,
        app_id: str,
        table: str,
        pid: str,
        allowed: bool,
        allow_vals: list[str],
        deny_vals: list[str],
        on_done: Callable[[], None] | None = None,
    ) -> None:
        if not self._available or self._proxy is None:
            return
        vals = allow_vals if allowed else deny_vals
        self._tables.setdefault((table, pid), {})[app_id] = list(vals)

        def _cb(proxy: Gio.DBusProxy, res) -> None:
            try:
                proxy.call_finish(res)
            except GLib.Error:
                pass
            if on_done:
                on_done()

        self._proxy.call(
            "SetPermission",
            GLib.Variant("(sbssas)", (table, True, pid, app_id, vals)),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
            _cb,
        )

    def reset_app(self, app_id: str, on_done: Callable[[], None] | None = None) -> None:
        if not self._available or self._proxy is None:
            if on_done:
                on_done()
            return
        targets = [
            (table, pid)
            for (table, pid), entries in self._tables.items()
            if app_id in entries
        ]
        if not targets:
            if on_done:
                on_done()
            return
        remaining = [len(targets)]

        def _cb(proxy: Gio.DBusProxy, res, key) -> None:
            try:
                proxy.call_finish(res)
            except GLib.Error:
                pass
            self._tables.get(key, {}).pop(app_id, None)
            remaining[0] -= 1
            if remaining[0] <= 0 and on_done:
                on_done()

        for table, pid in targets:
            self._proxy.call(
                "DeletePermission",
                GLib.Variant("(sss)", (table, pid, app_id)),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
                _cb,
                (table, pid),
            )


class _IconResolver:
    """Fast cached icon loader for Flatpak apps."""

    def __init__(self) -> None:
        self._theme = Gtk.IconTheme.get_default()
        self._pixbuf_cache: dict[tuple[str, int], GdkPixbuf.Pixbuf | None] = {}

    def make_image(self, app: FlatpakAppInfo, size: int) -> Gtk.Image:
        if app.app_id == GLOBAL_APP_ID:
            img = Gtk.Image.new_from_icon_name("preferences-system-symbolic", Gtk.IconSize.DIALOG)
            img.set_pixel_size(size)
            return img

        # 1. Fast path: system icon theme already knows it
        if self._theme is not None and self._theme.has_icon(app.icon_name):
            img = Gtk.Image.new_from_icon_name(app.icon_name, Gtk.IconSize.DIALOG)
            img.set_pixel_size(size)
            return img

        # 2. Cached pixbuf lookup in Flatpak export dirs
        cache_key = (app.app_id, size)
        if cache_key in self._pixbuf_cache:
            pb = self._pixbuf_cache[cache_key]
            if pb is not None:
                return Gtk.Image.new_from_pixbuf(pb)
        else:
            pb = self._load_exported_pixbuf(app, size)
            self._pixbuf_cache[cache_key] = pb
            if pb is not None:
                return Gtk.Image.new_from_pixbuf(pb)

        img = Gtk.Image.new_from_icon_name("application-x-executable", Gtk.IconSize.DIALOG)
        img.set_pixel_size(size)
        return img

    def _load_exported_pixbuf(self, app: FlatpakAppInfo, size: int) -> GdkPixbuf.Pixbuf | None:
        search_roots: list[Path] = []
        if app.active_dir is not None:
            search_roots.append(app.active_dir / "export" / "share" / "icons" / "hicolor")
        if app.root_dir is not None:
            search_roots.append(app.root_dir / "exports" / "share" / "icons" / "hicolor")

        names = [app.icon_name]
        if app.app_id != app.icon_name:
            names.append(app.app_id)

        subdirs = ("scalable/apps", "128x128/apps", "64x64/apps", "48x48/apps", "256x256/apps")
        exts = (".svg", ".png")

        for root in search_roots:
            if not root.is_dir():
                continue
            for sd in subdirs:
                folder = root / sd
                if not folder.is_dir():
                    continue
                for n in names:
                    for ext in exts:
                        p = folder / f"{n}{ext}"
                        if p.is_file():
                            try:
                                return GdkPixbuf.Pixbuf.new_from_file_at_scale(
                                    str(p), size, size, True
                                )
                            except GLib.Error:
                                continue
        return None


class _PermissionToggleRow(Gtk.ListBoxRow):
    """Reusable toggle row with modified indicator dot and live rebinding."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        on_toggle: Callable[[bool], None],
    ) -> None:
        super().__init__()
        self.set_activatable(False)
        self._on_toggle = on_toggle
        self._binding = False

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hbox.set_valign(Gtk.Align.CENTER)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._title_lbl = Gtk.Label(label=title)
        self._title_lbl.set_xalign(0)
        self._title_lbl.set_line_wrap(True)
        self._title_lbl.get_style_context().add_class("row-title")
        title_row.pack_start(self._title_lbl, False, False, 0)

        self._mod_dot = Gtk.Box()
        self._mod_dot.set_size_request(7, 7)
        self._mod_dot.set_valign(Gtk.Align.CENTER)
        self._mod_dot.get_style_context().add_class("flatpak-modified-dot")
        self._mod_dot.set_no_show_all(True)
        self._mod_dot.set_visible(False)
        title_row.pack_start(self._mod_dot, False, False, 0)

        self._global_badge = Gtk.Label(label="Global")
        self._global_badge.set_valign(Gtk.Align.CENTER)
        self._global_badge.get_style_context().add_class("spice-badge")
        self._global_badge.set_no_show_all(True)
        self._global_badge.set_visible(False)
        title_row.pack_start(self._global_badge, False, False, 0)

        text_box.pack_start(title_row, False, False, 0)

        self._default_subtitle = subtitle
        self._sub_lbl = Gtk.Label(label=subtitle)
        self._sub_lbl.set_xalign(0)
        self._sub_lbl.set_line_wrap(True)
        self._sub_lbl.get_style_context().add_class("row-subtitle")
        text_box.pack_start(self._sub_lbl, False, False, 0)

        hbox.pack_start(text_box, True, True, 0)

        self.switch = Gtk.Switch()
        self.switch.set_valign(Gtk.Align.CENTER)
        self.switch.connect("notify::active", self._handle_active)
        hbox.pack_end(self.switch, False, False, 0)

        self.add(hbox)

    def _handle_active(self, sw: Gtk.Switch, _pspec) -> None:
        if self._binding:
            return
        self._on_toggle(sw.get_active())

    def bind(
        self,
        active: bool,
        overridden: bool = False,
        inherited_global: bool = False,
        sensitive: bool = True,
        subtitle_override: str | None = None,
    ) -> None:
        self._binding = True
        try:
            self.switch.set_active(active)
            self.switch.set_sensitive(sensitive)
            self._mod_dot.set_visible(overridden)
            self._mod_dot.set_tooltip_text("Modified from default" if overridden else "")
            self._global_badge.set_visible(inherited_global and not overridden)
            self._global_badge.set_tooltip_text(
                "Inherited from All Applications" if inherited_global else ""
            )
            self._sub_lbl.set_text(
                subtitle_override if subtitle_override is not None else self._default_subtitle
            )
        finally:
            self._binding = False


class _EditableListGroup(Gtk.Box):
    """Editable list section (Other files, Persistent, Environment, Bus Talks/Owns)."""

    def __init__(
        self,
        title: str,
        placeholder: str,
        validator: Callable[[str], tuple[bool, str]],
        on_change: Callable[[list[str]], None],
        description: str = "",
        allow_folder_picker: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._placeholder = placeholder
        self._validator = validator
        self._on_change = on_change
        self._allow_folder_picker = allow_folder_picker
        self._entries: list[tuple[Gtk.ListBoxRow, Gtk.Entry, Gtk.Image]] = []
        self._binding = False
        self._enabled = True

        self._add_btn = Gtk.Button()
        self._add_btn.get_style_context().add_class("group-header-btn")
        self._add_btn.set_tooltip_text(f"Add {title.lower()} entry")
        ab = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ab.pack_start(Gtk.Image.new_from_icon_name("list-add-symbolic", Gtk.IconSize.MENU), False, False, 0)
        ab.pack_start(Gtk.Label(label="Add"), False, False, 0)
        self._add_btn.add(ab)
        self._add_btn.connect("clicked", lambda _b: self._add_row("", overridden=True, focus=True))

        self._group = SettingsGroup(
            title=title,
            description=description,
            header_suffix=self._add_btn,
        )
        self.pack_start(self._group, False, False, 0)

        self._empty_row = Gtk.ListBoxRow()
        self._empty_row.set_activatable(False)
        self._empty_lbl = Gtk.Label(label="None configured")
        self._empty_lbl.set_xalign(0)
        self._empty_lbl.get_style_context().add_class("row-subtitle")
        self._empty_row.add(self._empty_lbl)
        self._group.add_row(self._empty_row)

    def bind(
        self,
        items: list[tuple[str, bool]],
        sensitive: bool = True,
        empty_text: str = "None configured",
    ) -> None:
        self._binding = True
        try:
            self._enabled = sensitive
            self._add_btn.set_sensitive(sensitive)
            self._empty_lbl.set_text(empty_text)
            for row, _ent, _warn in self._entries:
                self._group._listbox.remove(row)
            self._entries.clear()

            for text, overridden in items:
                self._add_row(text, overridden=overridden, focus=False, sensitive=sensitive)

            self._sync_empty_state()
        finally:
            self._binding = False

    def _sync_empty_state(self) -> None:
        self._empty_row.set_visible(len(self._entries) == 0)

    def _add_row(
        self,
        text: str,
        overridden: bool = False,
        focus: bool = False,
        sensitive: bool | None = None,
    ) -> None:
        if sensitive is None:
            sensitive = self._enabled
        row = Gtk.ListBoxRow()
        row.set_activatable(False)

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hbox.set_valign(Gtk.Align.CENTER)

        dot = Gtk.Box()
        dot.set_size_request(7, 7)
        dot.set_valign(Gtk.Align.CENTER)
        dot.get_style_context().add_class("flatpak-modified-dot")
        dot.set_no_show_all(True)
        dot.set_visible(overridden)
        hbox.pack_start(dot, False, False, 0)

        entry = Gtk.Entry()
        entry.set_text(text)
        entry.set_placeholder_text(self._placeholder)
        entry.set_hexpand(True)
        entry.set_sensitive(sensitive)
        hbox.pack_start(entry, True, True, 0)

        warn_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic", Gtk.IconSize.MENU)
        warn_icon.get_style_context().add_class("flatpak-warn-icon")
        warn_icon.set_no_show_all(True)
        warn_icon.set_visible(False)
        hbox.pack_start(warn_icon, False, False, 0)

        if self._allow_folder_picker:
            pick_btn = Gtk.Button()
            pick_btn.set_tooltip_text("Choose folder…")
            pick_btn.get_style_context().add_class("spice-icon-btn")
            pick_btn.add(Gtk.Image.new_from_icon_name("folder-open-symbolic", Gtk.IconSize.MENU))
            pick_btn.set_sensitive(sensitive)
            pick_btn.connect("clicked", lambda _b, e=entry: self._pick_folder(e))
            hbox.pack_start(pick_btn, False, False, 0)

        rm_btn = Gtk.Button()
        rm_btn.set_tooltip_text("Remove")
        rm_btn.get_style_context().add_class("destructive-icon-btn")
        rm_btn.add(Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.MENU))
        rm_btn.set_sensitive(sensitive)
        rm_btn.connect("clicked", lambda _b, r=row: self._remove_row(r))
        hbox.pack_start(rm_btn, False, False, 0)

        entry.connect("changed", lambda e, w=warn_icon, d=dot: self._on_entry_changed(e, w, d))

        row.add(hbox)
        row.show_all()
        self._group.add_row(row)
        self._entries.append((row, entry, warn_icon))
        self._sync_empty_state()

        if text:
            self._validate_widget(entry, warn_icon)
        if focus:
            entry.grab_focus()

    def _pick_folder(self, entry: Gtk.Entry) -> None:
        toplevel = self.get_toplevel()
        parent = toplevel if isinstance(toplevel, Gtk.Window) else None
        dialog = Gtk.FileChooserDialog(
            title="Select Folder",
            parent=parent,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL,
            Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN,
            Gtk.ResponseType.OK,
        )
        if dialog.run() == Gtk.ResponseType.OK:
            folder = dialog.get_filename()
            if folder:
                entry.set_text(folder)
        dialog.destroy()

    def _validate_widget(self, entry: Gtk.Entry, warn_icon: Gtk.Image) -> bool:
        txt = entry.get_text().strip()
        if not txt:
            entry.get_style_context().remove_class("flatpak-entry-error")
            warn_icon.set_visible(False)
            return False
        ok, reason = self._validator(txt)
        if ok:
            entry.get_style_context().remove_class("flatpak-entry-error")
            warn_icon.set_visible(False)
            return True
        entry.get_style_context().add_class("flatpak-entry-error")
        warn_icon.set_tooltip_text(reason)
        warn_icon.set_visible(True)
        return False

    def _on_entry_changed(self, entry: Gtk.Entry, warn_icon: Gtk.Image, dot: Gtk.Box) -> None:
        if self._binding:
            return
        dot.set_visible(True)
        self._validate_widget(entry, warn_icon)
        self._emit_valid_values()

    def _remove_row(self, row: Gtk.ListBoxRow) -> None:
        self._entries = [t for t in self._entries if t[0] is not row]
        self._group._listbox.remove(row)
        self._sync_empty_state()
        if not self._binding:
            self._emit_valid_values()

    def _emit_valid_values(self) -> None:
        vals: list[str] = []
        for _row, entry, _warn in self._entries:
            txt = entry.get_text().strip()
            if txt and self._validator(txt)[0]:
                vals.append(txt)
        self._on_change(vals)


class FlatpakPermissionsPage(Gtk.Box):
    """Top-level Flatpak Permissions page with full Flatseal parity and instant app switching."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.set_hexpand(True)
        self.set_vexpand(True)

        self._store = FlatpakPermissionsStore()
        self._icons = _IconResolver()
        self._apps: list[FlatpakAppInfo] = []
        self._global_app = FlatpakAppInfo(
            app_id=GLOBAL_APP_ID,
            name="All Applications",
            icon_name="preferences-system-symbolic",
            installation="global",
        )
        self._current_app: FlatpakAppInfo = self._global_app
        self._app_rows: dict[str, tuple[Gtk.ListBoxRow, Gtk.Box]] = {}
        self._toggle_rows: dict[tuple[str, str], _PermissionToggleRow] = {}
        self._portal_rows: dict[tuple[str, str], _PermissionToggleRow] = {}

        # Async D-Bus Portal client (non-blocking)
        self._portals = PortalPermissionsClient(on_ready=self._refresh_portal_rows)

        self._build_sidebar()
        self._build_detail_pane()

        # Populate app list immediately (pure filesystem scan, ~5-15ms)
        self._populate_apps(select_first_real=False)

    def _build_sidebar(self) -> None:
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        sidebar.set_size_request(268, -1)
        sidebar.get_style_context().add_class("flatpak-sidebar")

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        top_bar.set_margin_top(12)
        top_bar.set_margin_bottom(10)
        top_bar.set_margin_start(12)
        top_bar.set_margin_end(10)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("Filter applications…")
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("search-changed", self._on_filter_changed)
        top_bar.pack_start(self._search_entry, True, True, 0)

        refresh_btn = Gtk.Button()
        refresh_btn.set_tooltip_text("Refresh Flatpak applications")
        refresh_btn.get_style_context().add_class("spice-icon-btn")
        refresh_btn.add(Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU))
        refresh_btn.connect("clicked", lambda _b: self._reload_all())
        top_bar.pack_end(refresh_btn, False, False, 0)

        sidebar.pack_start(top_bar, False, False, 0)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sidebar.pack_start(sep, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        self._app_listbox = Gtk.ListBox()
        self._app_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._app_listbox.set_activate_on_single_click(True)
        self._app_listbox.get_style_context().add_class("flatpak-app-list")
        self._app_listbox.connect("row-selected", self._on_app_row_selected)
        scroll.add(self._app_listbox)

        sidebar.pack_start(scroll, True, True, 0)
        self.pack_start(sidebar, False, False, 0)

    def _build_detail_pane(self) -> None:
        self._detail_scroll = Gtk.ScrolledWindow()
        self._detail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._detail_scroll.set_hexpand(True)
        self._detail_scroll.set_vexpand(True)

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_halign(Gtk.Align.CENTER)
        outer.set_hexpand(True)

        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self._content.set_size_request(580, -1)
        self._content.set_margin_top(22)
        self._content.set_margin_bottom(32)
        self._content.set_margin_start(24)
        self._content.set_margin_end(24)
        outer.pack_start(self._content, False, False, 0)

        # --- App Header Card ---
        header_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        header_card.get_style_context().add_class("flatpak-header-card")

        self._header_icon_box = Gtk.Box()
        self._header_icon_box.set_size_request(48, 48)
        self._header_icon_box.set_valign(Gtk.Align.CENTER)
        header_card.pack_start(self._header_icon_box, False, False, 0)

        header_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        header_text.set_valign(Gtk.Align.CENTER)

        title_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._header_title = Gtk.Label(label="All Applications")
        self._header_title.set_xalign(0)
        self._header_title.set_ellipsize(Pango.EllipsizeMode.END)
        self._header_title.get_style_context().add_class("page-title")
        title_line.pack_start(self._header_title, False, False, 0)

        self._header_mod_badge = Gtk.Label(label="Modified")
        self._header_mod_badge.set_valign(Gtk.Align.CENTER)
        self._header_mod_badge.get_style_context().add_class("status-badge")
        self._header_mod_badge.set_no_show_all(True)
        self._header_mod_badge.set_visible(False)
        title_line.pack_start(self._header_mod_badge, False, False, 0)
        header_text.pack_start(title_line, False, False, 0)

        self._header_id = Gtk.Label(label="")
        self._header_id.set_xalign(0)
        self._header_id.set_selectable(True)
        self._header_id.set_ellipsize(Pango.EllipsizeMode.END)
        self._header_id.get_style_context().add_class("row-subtitle")
        header_text.pack_start(self._header_id, False, False, 0)

        self._header_meta = Gtk.Label(label="")
        self._header_meta.set_xalign(0)
        self._header_meta.set_line_wrap(True)
        self._header_meta.get_style_context().add_class("spice-meta")
        header_text.pack_start(self._header_meta, False, False, 0)

        header_card.pack_start(header_text, True, True, 0)

        self._reset_btn = Gtk.Button(label="Reset")
        self._reset_btn.set_valign(Gtk.Align.CENTER)
        self._reset_btn.set_tooltip_text("Reset all permission overrides for this application")
        self._reset_btn.get_style_context().add_class("pill-button")
        self._reset_btn.get_style_context().add_class("flatpak-reset-btn")
        self._reset_btn.connect("clicked", lambda _b: self._on_reset_clicked())
        header_card.pack_end(self._reset_btn, False, False, 0)

        self._content.pack_start(header_card, False, False, 0)

        # --- Empty / Flatpak not installed banner (hidden unless needed) ---
        self._empty_banner = Gtk.Label(
            label="No Flatpak applications found. Install Flatpak apps to manage their permissions here."
        )
        self._empty_banner.set_xalign(0)
        self._empty_banner.set_line_wrap(True)
        self._empty_banner.get_style_context().add_class("row-subtitle")
        self._empty_banner.set_no_show_all(True)
        self._empty_banner.set_visible(False)
        self._content.pack_start(self._empty_banner, False, False, 0)

        # --- Permission Sections (built once, rebound on app switch) ---
        self._add_toggle_group(
            "Share",
            "List of subsystems shared with the host system",
            SHARE_PERMS,
        )
        self._add_toggle_group(
            "Socket",
            "List of well-known sockets available in the sandbox",
            SOCKET_PERMS,
        )
        self._add_toggle_group(
            "Device",
            "List of devices available in the sandbox",
            DEVICE_PERMS,
        )
        self._add_toggle_group(
            "Allow",
            "List of features available to the application",
            ALLOW_PERMS,
        )

        # Filesystem toggles + Other files editable list
        self._add_toggle_group(
            "Filesystem",
            "List of filesystem subsets available to the application",
            FILESYSTEM_TOGGLE_PERMS,
        )
        self._other_files_group = _EditableListGroup(
            title="Other files",
            description="Custom paths (e.g. /mnt/data:ro, ~/Games:rw, xdg-download, !xdg-documents)",
            placeholder="e.g. ~/Documents:ro or /mnt/drive",
            validator=validate_filesystem_entry,
            on_change=self._on_other_files_changed,
            allow_folder_picker=True,
        )
        self._content.pack_start(self._other_files_group, False, False, 0)

        # Persistent
        self._persistent_group = _EditableListGroup(
            title="Persistent",
            description="Relative home-directory paths preserved across sandbox sessions",
            placeholder="e.g. .mozilla",
            validator=validate_persistent_entry,
            on_change=self._on_persistent_changed,
        )
        self._content.pack_start(self._persistent_group, False, False, 0)

        # Environment
        self._env_group = _EditableListGroup(
            title="Environment",
            description="Custom environment variables exported to the application",
            placeholder="e.g. GTK_THEME=Mint-Y-Dark",
            validator=validate_env_entry,
            on_change=self._on_env_changed,
        )
        self._content.pack_start(self._env_group, False, False, 0)

        # Session Bus (Talks & Owns)
        self._session_talks_group = _EditableListGroup(
            title="Session Bus — Talks",
            description="Well-known D-Bus session names the application can talk to",
            placeholder="e.g. org.freedesktop.Notifications",
            validator=validate_bus_entry,
            on_change=lambda vals: self._on_bus_changed("session", "talk", vals),
        )
        self._content.pack_start(self._session_talks_group, False, False, 0)

        self._session_owns_group = _EditableListGroup(
            title="Session Bus — Owns",
            description="Well-known D-Bus session names the application can own",
            placeholder="e.g. org.example.Service",
            validator=validate_bus_entry,
            on_change=lambda vals: self._on_bus_changed("session", "own", vals),
        )
        self._content.pack_start(self._session_owns_group, False, False, 0)

        # System Bus (Talks & Owns)
        self._system_talks_group = _EditableListGroup(
            title="System Bus — Talks",
            description="Well-known D-Bus system names the application can talk to",
            placeholder="e.g. org.freedesktop.Avahi",
            validator=validate_bus_entry,
            on_change=lambda vals: self._on_bus_changed("system", "talk", vals),
        )
        self._content.pack_start(self._system_talks_group, False, False, 0)

        self._system_owns_group = _EditableListGroup(
            title="System Bus — Owns",
            description="Well-known D-Bus system names the application can own",
            placeholder="e.g. org.example.SystemService",
            validator=validate_bus_entry,
            on_change=lambda vals: self._on_bus_changed("system", "own", vals),
        )
        self._content.pack_start(self._system_owns_group, False, False, 0)

        # Portals
        portal_group = SettingsGroup(
            title="Portals",
            description="Dynamic permissions managed by xdg-desktop-portal",
        )
        for table, pid, title, subtitle, allow_vals, deny_vals in PORTAL_PERMS:
            row = _PermissionToggleRow(
                title=title,
                subtitle=subtitle,
                on_toggle=lambda active, t=table, p=pid, av=allow_vals, dv=deny_vals: (
                    self._on_portal_toggled(t, p, active, av, dv)
                ),
            )
            portal_group.add_row(row)
            self._portal_rows[(table, pid)] = row
        self._content.pack_start(portal_group, False, False, 0)

        self._detail_scroll.add(outer)
        self.pack_start(self._detail_scroll, True, True, 0)

    def _add_toggle_group(
        self,
        title: str,
        description: str,
        perms: list[tuple[str, str, str, str]],
    ) -> None:
        group = SettingsGroup(title=title, description=description)
        for ctx_key, val, row_title, row_sub in perms:
            row = _PermissionToggleRow(
                title=row_title,
                subtitle=row_sub,
                on_toggle=lambda active, k=ctx_key, v=val: self._on_context_toggled(k, v, active),
            )
            group.add_row(row)
            self._toggle_rows[(ctx_key, val)] = row
        self._content.pack_start(group, False, False, 0)

    def _make_sidebar_row(self, app: FlatpakAppInfo) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.get_style_context().add_class("flatpak-app-row")
        row._app_info = app  # type: ignore[attr-defined]

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hbox.set_valign(Gtk.Align.CENTER)

        icon = self._icons.make_image(app, 28)
        icon.set_valign(Gtk.Align.CENTER)
        hbox.pack_start(icon, False, False, 0)

        tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        tb.set_valign(Gtk.Align.CENTER)

        name_lbl = Gtk.Label(label=app.name)
        name_lbl.set_xalign(0)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        name_lbl.get_style_context().add_class("row-title")
        tb.pack_start(name_lbl, False, False, 0)

        sub_txt = "Global overrides" if app.app_id == GLOBAL_APP_ID else app.app_id
        sub_lbl = Gtk.Label(label=sub_txt)
        sub_lbl.set_xalign(0)
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        sub_lbl.get_style_context().add_class("spice-meta")
        tb.pack_start(sub_lbl, False, False, 0)

        hbox.pack_start(tb, True, True, 0)

        dot = Gtk.Box()
        dot.set_size_request(7, 7)
        dot.set_valign(Gtk.Align.CENTER)
        dot.get_style_context().add_class("flatpak-modified-dot")
        dot.set_no_show_all(True)
        dot.set_visible(self._store.has_override(app.app_id))
        hbox.pack_end(dot, False, False, 0)

        row.add(hbox)
        self._app_rows[app.app_id] = (row, dot)
        return row

    def _populate_apps(self, select_first_real: bool = False) -> None:
        for ch in self._app_listbox.get_children():
            self._app_listbox.remove(ch)
        self._app_rows.clear()

        self._apps = discover_flatpak_apps()

        # Global row always pinned at top
        global_row = self._make_sidebar_row(self._global_app)
        self._app_listbox.add(global_row)

        first_app_row: Gtk.ListBoxRow | None = None
        for app in self._apps:
            r = self._make_sidebar_row(app)
            self._app_listbox.add(r)
            if first_app_row is None:
                first_app_row = r

        self._app_listbox.show_all()

        # Restore dot visibility after show_all (no_show_all handles it, but keep in sync)
        self._sync_sidebar_dot(GLOBAL_APP_ID)
        for app in self._apps:
            self._sync_sidebar_dot(app.app_id)

        self._empty_banner.set_visible(len(self._apps) == 0 and shutil.which("flatpak") is None)

        if select_first_real and first_app_row is not None:
            self._app_listbox.select_row(first_app_row)
        else:
            # Keep previous selection if still present, else select first app or global
            prev_id = self._current_app.app_id
            if prev_id in self._app_rows:
                self._app_listbox.select_row(self._app_rows[prev_id][0])
            elif first_app_row is not None:
                self._app_listbox.select_row(first_app_row)
            else:
                self._app_listbox.select_row(global_row)

    def _reload_all(self) -> None:
        self._store.invalidate_cache()
        self._populate_apps(select_first_real=False)
        self._portals.refresh(self._refresh_portal_rows)

    def _on_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        q = entry.get_text().strip().lower()
        for app_id, (row, _dot) in self._app_rows.items():
            if not q or app_id == GLOBAL_APP_ID:
                row.set_visible(True)
                continue
            app: FlatpakAppInfo = row._app_info  # type: ignore[attr-defined]
            match = q in app.name.lower() or q in app.app_id.lower()
            row.set_visible(match)

    def _on_app_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        app: FlatpakAppInfo = row._app_info  # type: ignore[attr-defined]
        self._bind_app(app)

    def _bind_app(self, app: FlatpakAppInfo) -> None:
        """Bind all right-pane widgets to the selected app (zero widget recreation)."""
        self._current_app = app
        is_global = app.app_id == GLOBAL_APP_ID

        # Scroll detail pane back to top when switching apps
        vadj = self._detail_scroll.get_vadjustment()
        if vadj is not None:
            vadj.set_value(0)

        # Header icon
        for ch in self._header_icon_box.get_children():
            self._header_icon_box.remove(ch)
        ico = self._icons.make_image(app, 48)
        ico.show()
        self._header_icon_box.pack_start(ico, False, False, 0)

        self._header_title.set_text(app.name)
        if is_global:
            self._header_id.set_text("~/.local/share/flatpak/overrides/global")
            self._header_meta.set_text("Changes here apply as defaults to all Flatpak applications.")
        else:
            load_app_details(app)
            meta = self._store.get_metadata(app)
            self._header_id.set_text(app.app_id)
            parts: list[str] = []
            if app.version:
                parts.append(f"Version {app.version}")
            parts.append(f"Installation: {app.installation.capitalize()}")
            if meta.runtime:
                parts.append(f"Runtime: {meta.runtime}")
            if app.last_updated:
                parts.append(f"Updated: {app.last_updated}")
            self._header_meta.set_text("  •  ".join(parts))

        # Bind all context toggle rows
        for (ctx_key, val), row in self._toggle_rows.items():
            active, overridden, inherited = self._store.get_toggle_state(app, ctx_key, val)
            row.bind(active=active, overridden=overridden, inherited_global=inherited, sensitive=True)

        # Bind editable lists
        self._other_files_group.bind(self._store.get_custom_filesystems(app), sensitive=True)
        self._persistent_group.bind(
            self._store.get_persistent(app),
            sensitive=not is_global,
            empty_text="Not applicable to All Applications" if is_global else "None configured",
        )
        self._env_group.bind(self._store.get_environment(app), sensitive=True)
        self._session_talks_group.bind(
            self._store.get_bus_names(app, "session", "talk"), sensitive=True
        )
        self._session_owns_group.bind(
            self._store.get_bus_names(app, "session", "own"), sensitive=True
        )
        self._system_talks_group.bind(
            self._store.get_bus_names(app, "system", "talk"), sensitive=True
        )
        self._system_owns_group.bind(
            self._store.get_bus_names(app, "system", "own"), sensitive=True
        )

        # Bind Portals
        self._refresh_portal_rows()
        self._sync_modified_ui()

    def _refresh_portal_rows(self) -> None:
        app = self._current_app
        is_global = app.app_id == GLOBAL_APP_ID
        avail = self._portals.available

        for table, pid, _title, subtitle, _av, _dv in PORTAL_PERMS:
            row = self._portal_rows[(table, pid)]
            if is_global:
                row.bind(
                    active=False,
                    overridden=False,
                    sensitive=False,
                    subtitle_override="Not applicable to All Applications",
                )
            elif not avail:
                row.bind(
                    active=False,
                    overridden=False,
                    sensitive=False,
                    subtitle_override="Portal service unavailable",
                )
            else:
                is_set, allowed = self._portals.get_state(app.app_id, table, pid)
                sub = subtitle if is_set else f"{subtitle} (not set)"
                row.bind(
                    active=allowed,
                    overridden=is_set,
                    sensitive=True,
                    subtitle_override=sub,
                )
        self._sync_modified_ui()

    def _sync_sidebar_dot(self, app_id: str) -> None:
        pair = self._app_rows.get(app_id)
        if pair is None:
            return
        _row, dot = pair
        modified = self._store.has_override(app_id)
        if not modified and app_id != GLOBAL_APP_ID and self._portals.available:
            modified = self._portals.has_any_for_app(app_id)
        dot.set_visible(modified)

    def _sync_modified_ui(self) -> None:
        app_id = self._current_app.app_id
        has_ovr = self._store.has_override(app_id)
        has_portal = (
            app_id != GLOBAL_APP_ID
            and self._portals.available
            and self._portals.has_any_for_app(app_id)
        )
        modified = has_ovr or has_portal
        self._reset_btn.set_sensitive(modified)
        self._header_mod_badge.set_visible(modified)
        self._sync_sidebar_dot(app_id)

    # --- Handlers ---

    def _on_context_toggled(self, ctx_key: str, value: str, active: bool) -> None:
        self._store.set_toggle_state(self._current_app, ctx_key, value, active)
        eff, overridden, inherited = self._store.get_toggle_state(self._current_app, ctx_key, value)
        self._toggle_rows[(ctx_key, value)].bind(
            active=eff, overridden=overridden, inherited_global=inherited, sensitive=True
        )
        self._sync_modified_ui()

    def _on_other_files_changed(self, values: list[str]) -> None:
        self._store.set_custom_filesystems(self._current_app, values)
        self._sync_modified_ui()

    def _on_persistent_changed(self, values: list[str]) -> None:
        self._store.set_persistent(self._current_app, values)
        self._sync_modified_ui()

    def _on_env_changed(self, values: list[str]) -> None:
        self._store.set_environment(self._current_app, values)
        self._sync_modified_ui()

    def _on_bus_changed(self, bus_type: str, policy: str, values: list[str]) -> None:
        self._store.set_bus_names(self._current_app, bus_type, policy, values)
        self._sync_modified_ui()

    def _on_portal_toggled(
        self,
        table: str,
        pid: str,
        active: bool,
        allow_vals: list[str],
        deny_vals: list[str],
    ) -> None:
        app_id = self._current_app.app_id
        if app_id == GLOBAL_APP_ID:
            return
        self._portals.set_state(
            app_id,
            table,
            pid,
            active,
            allow_vals,
            deny_vals,
            on_done=self._refresh_portal_rows,
        )
        self._refresh_portal_rows()

    def _on_reset_clicked(self) -> None:
        app = self._current_app
        self._store.reset_app(app.app_id)
        if app.app_id != GLOBAL_APP_ID and self._portals.available:
            self._portals.reset_app(app.app_id, on_done=self._refresh_portal_rows)
        self._bind_app(app)


def build_flatpak_permissions_page() -> Gtk.Widget:
    """Entry point used by main.py to lazily build the Flatpak Permissions page."""
    return FlatpakPermissionsPage()
