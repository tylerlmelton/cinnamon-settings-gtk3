"""Spices hub for Cinnamon Settings (Actions, Applets, Desklets, Extensions)."""

from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

from widgets import SettingsGroup, SettingsPage, SpinRow, SwitchRow, has_key, safe_settings

URL_SPICES_HOME = "https://cinnamon-spices.linuxmint.com"
URL_MAP = {
    "action": f"{URL_SPICES_HOME}/json/actions.json",
    "applet": f"{URL_SPICES_HOME}/json/applets.json",
    "desklet": f"{URL_SPICES_HOME}/json/desklets.json",
    "extension": f"{URL_SPICES_HOME}/json/extensions.json",
    "theme": f"{URL_SPICES_HOME}/json/themes.json",
}

USER_ACTIONS_DIR = Path.home() / ".local/share/nemo/actions"
ACTION_CACHE_DIR = Path(GLib.get_user_cache_dir()) / "cinnamon/spices/action"
ACTION_CACHE_FILE = ACTION_CACHE_DIR / "index.json"

USER_APPLETS_DIR = Path.home() / ".local/share/cinnamon/applets"
SYS_APPLETS_DIR = Path("/usr/share/cinnamon/applets")
APPLET_CACHE_DIR = Path(GLib.get_user_cache_dir()) / "cinnamon/spices/applet"
APPLET_CACHE_FILE = APPLET_CACHE_DIR / "index.json"

USER_DESKLETS_DIR = Path.home() / ".local/share/cinnamon/desklets"
SYS_DESKLETS_DIR = Path("/usr/share/cinnamon/desklets")
DESKLET_CACHE_DIR = Path(GLib.get_user_cache_dir()) / "cinnamon/spices/desklet"
DESKLET_CACHE_FILE = DESKLET_CACHE_DIR / "index.json"

USER_EXTENSIONS_DIR = Path.home() / ".local/share/cinnamon/extensions"
SYS_EXTENSIONS_DIR = Path("/usr/share/cinnamon/extensions")
EXTENSION_CACHE_DIR = Path(GLib.get_user_cache_dir()) / "cinnamon/spices/extension"
EXTENSION_CACHE_FILE = EXTENSION_CACHE_DIR / "index.json"

USER_THEMES_DIRS = [Path.home() / ".themes", Path.home() / ".local/share/themes"]
PRIMARY_USER_THEMES_DIR = Path.home() / ".themes"
THEME_CACHE_DIR = Path(GLib.get_user_cache_dir()) / "cinnamon/spices/theme"
THEME_CACHE_FILE = THEME_CACHE_DIR / "index.json"
_THEME_THUMB_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=6)
_THEME_THUMB_INFLIGHT: set[str] = set()


def _launch_command(cmd: list[str]) -> None:
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileNotFoundError:
        pass


def _load_spice_cache(cache_file: Path) -> dict[str, dict[str, Any]]:
    if not cache_file.is_file():
        return {}
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _fetch_spice_catalog(collection_type: str, cache_dir: Path, cache_file: Path) -> dict[str, dict[str, Any]]:
    """Download Cinnamon Spices <type>.json and save to the official cache path."""
    req = urllib.request.Request(
        URL_MAP[collection_type],
        headers={"User-Agent": "cinnamon-settings-gtk3/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    if isinstance(data, dict):
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(raw, encoding="utf-8")
        return data
    return {}


def _load_action_cache() -> dict[str, dict[str, Any]]:
    return _load_spice_cache(ACTION_CACHE_FILE)


def _fetch_action_catalog() -> dict[str, dict[str, Any]]:
    return _fetch_spice_catalog("action", ACTION_CACHE_DIR, ACTION_CACHE_FILE)


def _discover_installed_actions() -> dict[str, dict[str, Any]]:
    """Discover installed Nemo actions from system data dirs and ~/.local/share/nemo/actions."""
    actions: dict[str, dict[str, Any]] = {}
    search_dirs: list[Path] = []
    for sys_dir in GLib.get_system_data_dirs():
        p = Path(sys_dir) / "nemo/actions"
        if p.is_dir() and p not in search_dirs:
            search_dirs.append(p)
    if USER_ACTIONS_DIR.is_dir():
        search_dirs.append(USER_ACTIONS_DIR)

    for base in search_dirs:
        is_user_dir = base.resolve() == USER_ACTIONS_DIR.resolve() if USER_ACTIONS_DIR.exists() else False
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue

        for entry in entries:
            # 1) Standalone .nemo_action files (system actions or custom user .nemo_action files)
            if entry.is_file() and entry.name.endswith(".nemo_action"):
                uuid = entry.name[: -len(".nemo_action")]
                # If a Spice directory with the same UUID exists here, skip standalone parse
                if (base / uuid / "metadata.json").is_file():
                    continue
                kf = GLib.KeyFile()
                try:
                    kf.load_from_file(str(entry), GLib.KeyFileFlags.NONE)
                except GLib.Error:
                    continue

                try:
                    if not kf.get_boolean("Nemo Action", "Active"):
                        continue
                except GLib.Error:
                    pass

                try:
                    name = kf.get_locale_string("Nemo Action", "Name").replace("_", "")
                except GLib.Error:
                    continue

                try:
                    desc = kf.get_locale_string("Nemo Action", "Comment")
                except GLib.Error:
                    desc = ""

                try:
                    icon_name = kf.get_string("Nemo Action", "Icon-Name")
                except GLib.Error:
                    icon_name = ""

                actions[uuid] = {
                    "uuid": uuid,
                    "name": name,
                    "description": desc,
                    "icon": icon_name,
                    "icon_path": None,
                    "path": str(entry),
                    "writable": is_user_dir and os.access(entry, os.W_OK),
                    "is_spice": False,
                    "last-edited": 0,
                }

            # 2) Spice actions installed as <uuid>/metadata.json
            elif entry.is_dir():
                meta_file = entry / "metadata.json"
                if not meta_file.is_file():
                    continue
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                uuid = meta.get("uuid") or entry.name
                icon_file = entry / "icon.png"
                actions[uuid] = {
                    "uuid": uuid,
                    "name": meta.get("name") or uuid,
                    "description": meta.get("description") or "",
                    "icon": meta.get("icon") or "",
                    "icon_path": str(icon_file) if icon_file.is_file() else None,
                    "path": str(entry),
                    "writable": os.access(entry, os.W_OK),
                    "is_spice": True,
                    "author": meta.get("author", ""),
                    "last-edited": int(meta.get("last-edited") or 0),
                }

    return actions


def _install_spice_action(uuid: str, catalog_entry: dict[str, Any], is_update: bool = False) -> None:
    """Download and install a Nemo action Spice into ~/.local/share/nemo/actions."""
    rel_file = catalog_entry.get("file", "")
    if not rel_file:
        raise ValueError(f"No download file listed for {uuid}")
    url = URL_SPICES_HOME + rel_file

    req = urllib.request.Request(url, headers={"User-Agent": "cinnamon-settings-gtk3/1.0"})
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / f"{uuid}.zip"
        with urllib.request.urlopen(req, timeout=30) as resp:
            zip_path.write_bytes(resp.read())

        extract_dir = Path(tmpdir) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                zf.extract(member, extract_dir)
                perms = member.external_attr >> 16
                if perms:
                    target = extract_dir / member.filename
                    if target.exists():
                        try:
                            os.chmod(target, perms)
                        except OSError:
                            pass

        USER_ACTIONS_DIR.mkdir(parents=True, exist_ok=True)
        dest_dir = USER_ACTIONS_DIR / uuid
        dest_action_file = USER_ACTIONS_DIR / f"{uuid}.nemo_action"
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        if dest_action_file.exists():
            dest_action_file.unlink()

        shutil.copytree(extract_dir, USER_ACTIONS_DIR, dirs_exist_ok=True)

        # Stamp last-edited in metadata.json just like official Cinnamon Spices
        meta_path = dest_dir / "metadata.json"
        if meta_path.is_file():
            try:
                md = json.loads(meta_path.read_text(encoding="utf-8"))
                md["last-edited"] = int(
                    catalog_entry.get("last_edited")
                    or datetime.datetime.now(datetime.timezone.utc).timestamp()
                )
                meta_path.write_text(json.dumps(md, indent=4), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass

        # Compile .po translations if present and msgfmt is installed
        po_dir = dest_dir / "po"
        msgfmt = shutil.which("msgfmt")
        if po_dir.is_dir() and msgfmt:
            locale_root = Path.home() / ".local/share/locale"
            for po_file in po_dir.glob("*.po"):
                lang = po_file.stem
                lc_dir = locale_root / lang / "LC_MESSAGES"
                lc_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [msgfmt, "-c", str(po_file), "-o", str(lc_dir / f"{uuid}.mo")],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )

        # Note: leave newly installed actions enabled by default so they work right away!
        if not is_update:
            nemo_plugins = safe_settings("org.nemo.plugins")
            if nemo_plugins:
                disabled = list(nemo_plugins.get_strv("disabled-actions"))
                action_id = f"{uuid}.nemo_action"
                if action_id in disabled:
                    disabled.remove(action_id)
                    nemo_plugins.set_strv("disabled-actions", disabled)


def _uninstall_spice_action(uuid: str) -> None:
    """Remove a user-installed Nemo action from ~/.local/share/nemo/actions."""
    dest_dir = USER_ACTIONS_DIR / uuid
    dest_action = USER_ACTIONS_DIR / f"{uuid}.nemo_action"
    if dest_dir.is_dir():
        shutil.rmtree(dest_dir, ignore_errors=True)
    if dest_action.is_file():
        try:
            dest_action.unlink()
        except OSError:
            pass

    nemo_plugins = safe_settings("org.nemo.plugins")
    if nemo_plugins:
        disabled = list(nemo_plugins.get_strv("disabled-actions"))
        action_id = f"{uuid}.nemo_action"
        if action_id in disabled:
            disabled.remove(action_id)
            nemo_plugins.set_strv("disabled-actions", disabled)


def _make_action_icon(icon_name: str, icon_path: str | None) -> Gtk.Image:
    if icon_path and Path(icon_path).is_file():
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(icon_path, 32, 32, True)
            img = Gtk.Image.new_from_pixbuf(pb)
            img.get_style_context().add_class("spice-icon")
            return img
        except Exception:
            pass

    if icon_name:
        if Path(icon_name).is_file():
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(icon_name, 32, 32, True)
                img = Gtk.Image.new_from_pixbuf(pb)
                img.get_style_context().add_class("spice-icon")
                return img
            except Exception:
                pass
        theme = Gtk.IconTheme.get_default()
        if theme and theme.has_icon(icon_name):
            img = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.DND)
            img.set_pixel_size(32)
            img.get_style_context().add_class("spice-icon")
            return img

    img = Gtk.Image.new_from_icon_name("system-run-symbolic", Gtk.IconSize.DND)
    img.set_pixel_size(32)
    img.get_style_context().add_class("spice-icon")
    return img


def _load_nemo_layout_editor_cls():
    """Locate and return NemoActionsOrganizer from nemo-action-layout-editor if installed."""
    if not shutil.which("nemo-action-layout-editor"):
        return None
    for sys_dir in GLib.get_system_data_dirs():
        le_dir = Path(sys_dir) / "nemo/layout-editor"
        if le_dir.is_dir():
            le_str = str(le_dir)
            if le_str not in sys.path:
                sys.path.append(le_str)
            try:
                import nemo_action_layout_editor  # type: ignore[import-not-found]
                return nemo_action_layout_editor.NemoActionsOrganizer
            except Exception:
                return None
    return None


def _build_actions_section() -> Gtk.Box:
    """Build the full Nemo Actions manager (Installed + Download + Layout)."""
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    nemo_plugins = safe_settings("org.nemo.plugins")
    layout_editor_cls = _load_nemo_layout_editor_cls()

    state: dict[str, Any] = {
        "installed": _discover_installed_actions(),
        "catalog": _load_action_cache(),
        "busy": set(),
        "catalog_loading": False,
        "catalog_error": "",
        "layout_editor": None,
    }

    # --- Top sub-toolbar: Installed / Download / Layout + Refresh ---
    toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(120)

    installed_tab_btn = Gtk.RadioButton.new_with_label(None, "Installed")
    installed_tab_btn.set_mode(False)
    installed_tab_btn.get_style_context().add_class("family-pill-btn")

    download_tab_btn = Gtk.RadioButton.new_with_label_from_widget(installed_tab_btn, "Download")
    download_tab_btn.set_mode(False)
    download_tab_btn.get_style_context().add_class("family-pill-btn")

    toolbar.pack_start(installed_tab_btn, False, False, 0)
    toolbar.pack_start(download_tab_btn, False, False, 0)

    layout_tab_btn: Gtk.RadioButton | None = None
    if layout_editor_cls is not None:
        layout_tab_btn = Gtk.RadioButton.new_with_label_from_widget(installed_tab_btn, "Layout")
        layout_tab_btn.set_mode(False)
        layout_tab_btn.get_style_context().add_class("family-pill-btn")
        toolbar.pack_start(layout_tab_btn, False, False, 0)

    # Right-side Refresh button (for Download catalog)
    refresh_btn = Gtk.Button()
    refresh_btn.get_style_context().add_class("group-header-btn")
    refresh_btn.set_tooltip_text("Refresh online Cinnamon Spices catalog")
    rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    rbox.pack_start(
        Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU),
        False,
        False,
        0,
    )
    rbox.pack_start(Gtk.Label(label="Refresh"), False, False, 0)
    refresh_btn.add(rbox)
    refresh_btn.set_no_show_all(True)
    rbox.show_all()
    refresh_btn.set_visible(False)
    toolbar.pack_end(refresh_btn, False, False, 0)

    root.pack_start(toolbar, False, False, 0)

    # =========================================================================
    # INSTALLED TAB
    # =========================================================================
    installed_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    inst_search = Gtk.SearchEntry()
    inst_search.set_placeholder_text("Filter installed actions…")
    installed_box.pack_start(inst_search, False, False, 0)

    inst_count_lbl = Gtk.Label()
    inst_count_lbl.set_xalign(0)
    inst_count_lbl.get_style_context().add_class("group-description")
    installed_box.pack_start(inst_count_lbl, False, False, 0)

    inst_list = Gtk.ListBox()
    inst_list.set_selection_mode(Gtk.SelectionMode.NONE)
    inst_list.get_style_context().add_class("settings-card")
    installed_box.pack_start(inst_list, False, False, 0)

    # =========================================================================
    # DOWNLOAD TAB
    # =========================================================================
    download_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    dl_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    dl_search = Gtk.SearchEntry()
    dl_search.set_placeholder_text("Search Cinnamon Spices actions…")
    dl_controls.pack_start(dl_search, True, True, 0)

    dl_sort = Gtk.ComboBoxText()
    dl_sort.append("score", "Most Popular")
    dl_sort.append("name", "Name (A–Z)")
    dl_sort.append("date", "Recently Updated")
    dl_sort.set_active_id("score")
    dl_controls.pack_end(dl_sort, False, False, 0)
    download_box.pack_start(dl_controls, False, False, 0)

    dl_status_lbl = Gtk.Label()
    dl_status_lbl.set_xalign(0)
    dl_status_lbl.get_style_context().add_class("group-description")
    download_box.pack_start(dl_status_lbl, False, False, 0)

    dl_list = Gtk.ListBox()
    dl_list.set_selection_mode(Gtk.SelectionMode.NONE)
    dl_list.get_style_context().add_class("settings-card")
    download_box.pack_start(dl_list, False, False, 0)

    # =========================================================================
    # LAYOUT TAB (embedded NemoActionsOrganizer)
    # =========================================================================
    layout_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    if layout_editor_cls is not None:
        layout_hint = Gtk.Label(
            label="Organize actions, create submenus, and customize icons in Nemo's right-click menu."
        )
        layout_hint.set_xalign(0)
        layout_hint.set_line_wrap(True)
        layout_hint.get_style_context().add_class("group-description")
        layout_box.pack_start(layout_hint, False, False, 0)

        layout_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        layout_card.get_style_context().add_class("spice-layout-card")
        layout_box.pack_start(layout_card, True, True, 0)
    else:
        layout_card = None

    sub_stack.add_named(installed_box, "installed")
    sub_stack.add_named(download_box, "download")
    if layout_editor_cls is not None:
        sub_stack.add_named(layout_box, "layout")
    root.pack_start(sub_stack, False, False, 0)

    # =========================================================================
    # HELPERS & LIVE SYNC
    # =========================================================================
    def _is_enabled(uuid: str) -> bool:
        if not nemo_plugins:
            return True
        disabled = nemo_plugins.get_strv("disabled-actions")
        return f"{uuid}.nemo_action" not in disabled

    def _set_enabled(uuid: str, enabled: bool) -> None:
        if not nemo_plugins:
            return
        disabled = list(nemo_plugins.get_strv("disabled-actions"))
        action_id = f"{uuid}.nemo_action"
        if enabled and action_id in disabled:
            disabled.remove(action_id)
            nemo_plugins.set_strv("disabled-actions", disabled)
        elif not enabled and action_id not in disabled:
            disabled.append(action_id)
            nemo_plugins.set_strv("disabled-actions", disabled)

    def _has_update(uuid: str) -> bool:
        inst = state["installed"].get(uuid)
        cat = state["catalog"].get(uuid)
        if not inst or not cat or not inst.get("is_spice"):
            return False
        try:
            return int(inst.get("last-edited") or 0) < int(cat.get("last_edited") or 0)
        except (TypeError, ValueError):
            return False

    def _start_install(uuid: str, is_update: bool = False) -> None:
        entry = state["catalog"].get(uuid)
        if not entry or uuid in state["busy"]:
            return
        state["busy"].add(uuid)
        _rebuild_installed()
        _rebuild_download()

        def worker() -> None:
            err = ""
            try:
                _install_spice_action(uuid, entry, is_update=is_update)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["busy"].discard(uuid)
                state["installed"] = _discover_installed_actions()
                if err:
                    state["catalog_error"] = f"Install failed for {uuid}: {err}"
                else:
                    state["catalog_error"] = ""
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _do_uninstall(uuid: str) -> None:
        _uninstall_spice_action(uuid)
        state["installed"] = _discover_installed_actions()
        _rebuild_installed()
        _rebuild_download()

    def _refresh_catalog() -> None:
        if state["catalog_loading"]:
            return
        state["catalog_loading"] = True
        state["catalog_error"] = ""
        refresh_btn.set_sensitive(False)
        _rebuild_download()

        def worker() -> None:
            err = ""
            data: dict[str, dict[str, Any]] | None = None
            try:
                data = _fetch_action_catalog()
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["catalog_loading"] = False
                refresh_btn.set_sensitive(True)
                if data is not None:
                    state["catalog"] = data
                    state["catalog_error"] = ""
                else:
                    state["catalog_error"] = f"Could not reach Cinnamon Spices: {err}"
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_installed() -> None:
        for child in inst_list.get_children():
            inst_list.remove(child)

        query = inst_search.get_text().strip().lower()
        items = sorted(
            state["installed"].values(),
            key=lambda a: (not a.get("is_spice", False), a.get("name", "").lower()),
        )
        shown = 0
        for act in items:
            uuid = act["uuid"]
            name = act.get("name", uuid)
            desc = act.get("description", "")
            if query and query not in name.lower() and query not in desc.lower() and query not in uuid.lower():
                continue
            shown += 1

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon(act.get("icon", ""), act.get("icon_path"))
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            badge_text = "Spice" if act.get("is_spice") else "System"
            badge = Gtk.Label(label=badge_text)
            badge.get_style_context().add_class("spice-badge")
            title_row.pack_start(badge, False, False, 0)

            if _has_update(uuid):
                upd_badge = Gtk.Label(label="Update")
                upd_badge.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(upd_badge, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            # Right controls: Update (if available), Uninstall (if writable), Enable switch
            ctrl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            ctrl_box.set_valign(Gtk.Align.CENTER)

            if _has_update(uuid):
                upd_btn = Gtk.Button(label="Updating…" if uuid in state["busy"] else "Update")
                upd_btn.get_style_context().add_class("pill-button")
                upd_btn.set_sensitive(uuid not in state["busy"])
                upd_btn.connect("clicked", lambda _b, u=uuid: _start_install(u, is_update=True))
                ctrl_box.pack_start(upd_btn, False, False, 0)

            if act.get("writable"):
                rm_btn = Gtk.Button()
                rm_btn.set_tooltip_text("Uninstall action")
                rm_btn.get_style_context().add_class("destructive-icon-btn")
                rm_btn.add(Gtk.Image.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.MENU))
                rm_btn.connect("clicked", lambda _b, u=uuid: _do_uninstall(u))
                ctrl_box.pack_start(rm_btn, False, False, 0)

            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(_is_enabled(uuid))
            sw.connect("notify::active", lambda s, _p, u=uuid: _set_enabled(u, s.get_active()))
            ctrl_box.pack_start(sw, False, False, 0)

            hbox.pack_end(ctrl_box, False, False, 0)
            row.add(hbox)
            inst_list.add(row)

        if shown == 0:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No matching actions found.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            inst_list.add(empty_row)

        total = len(state["installed"])
        enabled_count = sum(1 for u in state["installed"] if _is_enabled(u))
        inst_count_lbl.set_text(
            f"{enabled_count} of {total} actions enabled in Nemo's right-click menu"
            + (f"  •  Showing {shown}" if query else "")
        )
        inst_list.show_all()

    def _rebuild_download() -> None:
        for child in dl_list.get_children():
            dl_list.remove(child)

        if state["catalog_loading"]:
            dl_status_lbl.set_text("Fetching Cinnamon Spices actions catalog…")
        elif state["catalog_error"]:
            dl_status_lbl.set_text(state["catalog_error"])
        elif not state["catalog"]:
            dl_status_lbl.set_text("Click Refresh to load online Nemo actions from Cinnamon Spices.")
        else:
            dl_status_lbl.set_text(f"{len(state['catalog'])} actions available on Cinnamon Spices")

        if not state["catalog"]:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            msg = "Loading catalog…" if state["catalog_loading"] else "No cached catalog yet. Click Refresh above."
            lbl = Gtk.Label(label=msg)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)
            dl_list.show_all()
            return

        query = dl_search.get_text().strip().lower()
        sort_mode = dl_sort.get_active_id() or "score"

        entries = list(state["catalog"].items())
        if query:
            entries = [
                (u, e)
                for u, e in entries
                if query in str(e.get("name", "")).lower()
                or query in str(e.get("description", "")).lower()
                or query in str(e.get("author_user", "")).lower()
                or query in u.lower()
            ]

        if sort_mode == "name":
            entries.sort(key=lambda pair: str(pair[1].get("name", pair[0])).lower())
        elif sort_mode == "date":
            entries.sort(key=lambda pair: int(pair[1].get("last_edited") or 0), reverse=True)
        else:
            entries.sort(key=lambda pair: int(pair[1].get("score") or 0), reverse=True)

        # Render up to 60 items at once to keep the GTK3 list snappy
        for uuid, entry in entries[:60]:
            name = entry.get("name") or uuid
            desc = entry.get("description") or ""
            author = entry.get("author_user") or ""
            score = int(entry.get("score") or 0)
            is_inst = uuid in state["installed"]
            needs_upd = _has_update(uuid)
            is_busy = uuid in state["busy"]

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon("system-run-symbolic", None)
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            meta_parts = []
            if author:
                meta_parts.append(f"by {author}")
            if score:
                meta_parts.append(f"★ {score}")
            if meta_parts:
                meta_lbl = Gtk.Label(label="  ·  ".join(meta_parts))
                meta_lbl.get_style_context().add_class("spice-meta")
                title_row.pack_start(meta_lbl, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            if is_busy:
                btn = Gtk.Button(label="Installing…")
                btn.set_sensitive(False)
            elif is_inst and needs_upd:
                btn = Gtk.Button(label="Update")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u, is_update=True))
            elif is_inst:
                btn = Gtk.Button(label="Installed ✓")
                btn.set_sensitive(False)
            else:
                btn = Gtk.Button(label="Install")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u, is_update=False))

            btn.set_valign(Gtk.Align.CENTER)
            btn.get_style_context().add_class("pill-button")
            hbox.pack_end(btn, False, False, 0)

            row.add(hbox)
            dl_list.add(row)

        if not entries:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No actions match your search.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)

        dl_list.show_all()

    def _ensure_layout_editor() -> None:
        if state["layout_editor"] is not None or layout_editor_cls is None or layout_card is None:
            return
        toplevel = root.get_toplevel()
        parent_win = toplevel if isinstance(toplevel, Gtk.Window) else None
        try:
            editor = layout_editor_cls(parent_win)
            editor.set_size_request(-1, 480)
            layout_card.pack_start(editor, True, True, 0)
            layout_card.show_all()
            state["layout_editor"] = editor
            if parent_win is not None:
                def _on_win_delete(_w, _e) -> bool:
                    return not editor.quit()
                parent_win.connect("delete-event", _on_win_delete)
        except Exception as exc:
            err_lbl = Gtk.Label(label=f"Could not load Menu Layout editor: {exc}")
            err_lbl.set_line_wrap(True)
            err_lbl.get_style_context().add_class("row-subtitle")
            layout_card.pack_start(err_lbl, False, False, 0)
            layout_card.show_all()

    def _on_subtab_toggled(btn: Gtk.RadioButton, target: str) -> None:
        if not btn.get_active():
            return
        sub_stack.set_visible_child_name(target)
        refresh_btn.set_visible(target == "download")
        if target == "download" and not state["catalog"] and not state["catalog_loading"]:
            _refresh_catalog()
        elif target == "layout":
            _ensure_layout_editor()

    installed_tab_btn.connect("toggled", _on_subtab_toggled, "installed")
    download_tab_btn.connect("toggled", _on_subtab_toggled, "download")
    if layout_tab_btn is not None:
        layout_tab_btn.connect("toggled", _on_subtab_toggled, "layout")
    refresh_btn.connect("clicked", lambda _b: _refresh_catalog())
    inst_search.connect("search-changed", lambda _e: _rebuild_installed())
    dl_search.connect("search-changed", lambda _e: _rebuild_download())
    dl_sort.connect("changed", lambda _c: _rebuild_download())

    if nemo_plugins:
        nemo_plugins.connect("changed::disabled-actions", lambda *_a: _rebuild_installed())

    _rebuild_installed()
    _rebuild_download()
    return root


def _reload_cinnamon_xlet(uuid: str, xlet_type: str) -> None:
    """Ask Cinnamon over D-Bus to hot-reload a running applet/desklet/extension."""
    try:
        proxy = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.Cinnamon",
            "/org/Cinnamon",
            "org.Cinnamon",
            None,
        )
        proxy.call_sync(
            "ReloadXlet",
            GLib.Variant("(ss)", (uuid, xlet_type.upper())),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )
    except Exception:
        pass


_VERSION_SUBDIR_RE = re.compile(r"^[1-9][0-9]*\.[0-9]+(?:\.[0-9]+)?$")
_CINNAMON_VER_CACHE: tuple[int, ...] | None = None


def _get_cinnamon_version_tuple() -> tuple[int, ...]:
    """Return the running Cinnamon version as a tuple of ints, cached once."""
    global _CINNAMON_VER_CACHE
    if _CINNAMON_VER_CACHE is not None:
        return _CINNAMON_VER_CACHE
    ver_str = os.environ.get("CINNAMON_VERSION", "").strip()
    if not ver_str:
        try:
            out = subprocess.check_output(
                ["cinnamon", "--version"], text=True, stderr=subprocess.DEVNULL, timeout=2
            ).strip()
            m = re.search(r"([0-9]+(?:\.[0-9]+)+)", out)
            if m:
                ver_str = m.group(1)
        except Exception:
            ver_str = ""
    if ver_str:
        try:
            _CINNAMON_VER_CACHE = tuple(int(p) for p in ver_str.split("."))
            return _CINNAMON_VER_CACHE
        except ValueError:
            pass
    _CINNAMON_VER_CACHE = (999,)
    return _CINNAMON_VER_CACHE


def _find_spice_version_subdir(entry: Path) -> Path:
    """Resolve the active version subdirectory for multi-versioned Spices."""
    cinn_ver = _get_cinnamon_version_tuple()
    best_ver: tuple[int, ...] | None = None
    best_dir: Path | None = None
    try:
        for child in entry.iterdir():
            if not child.is_dir() or not _VERSION_SUBDIR_RE.match(child.name):
                continue
            try:
                ver = tuple(int(p) for p in child.name.split("."))
            except ValueError:
                continue
            if ver <= cinn_ver and (best_ver is None or ver > best_ver):
                best_ver = ver
                best_dir = child
    except OSError:
        pass
    return best_dir if best_dir is not None else entry


def _resolve_spice_settings(entry: Path, ext_cfg: str) -> tuple[bool, Path]:
    """Return (has_settings, active_dir) supporting multi-versioned Spices."""
    active_dir = _find_spice_version_subdir(entry)
    has_settings = (
        (active_dir / "settings-schema.json").is_file()
        or (entry / "settings-schema.json").is_file()
        or bool(ext_cfg)
    )
    return has_settings, active_dir


def _resolve_ext_cfg_cmd(item: dict[str, Any], ext_cfg: str) -> list[str]:
    """Resolve an external-configuration-app command in active version subdir or root."""
    for base_key in ("active_path", "path"):
        base = item.get(base_key)
        if base:
            cfg_path = Path(base) / ext_cfg
            if cfg_path.is_file():
                return [str(cfg_path)]
    return [ext_cfg]


def _discover_installed_applets() -> dict[str, dict[str, Any]]:
    """Discover installed Cinnamon applets from system and user directories."""
    applets: dict[str, dict[str, Any]] = {}
    for base, is_user in [(SYS_APPLETS_DIR, False), (USER_APPLETS_DIR, True)]:
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            meta_file = entry / "metadata.json"
            if not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            uuid = meta.get("uuid") or entry.name
            icon_file = entry / "icon.png"
            try:
                max_inst = int(meta.get("max-instances", 1))
            except (TypeError, ValueError):
                max_inst = 1
            ext_cfg = meta.get("external-configuration-app") or ""
            has_settings, active_dir = _resolve_spice_settings(entry, ext_cfg)
            applets[uuid] = {
                "uuid": uuid,
                "name": meta.get("name") or uuid,
                "description": meta.get("description") or "",
                "icon": meta.get("icon") or "",
                "icon_path": str(icon_file) if icon_file.is_file() else None,
                "path": str(entry),
                "active_path": str(active_dir),
                "writable": is_user and os.access(entry, os.W_OK),
                "is_spice": is_user,
                "max_instances": max_inst,
                "has_settings": has_settings,
                "external_config": ext_cfg,
                "last-edited": int(meta.get("last-edited") or 0),
            }
    return applets


def _get_applet_instance_count(cinn_settings: Gio.Settings | None, uuid: str) -> int:
    if not cinn_settings:
        return 0
    count = 0
    for item in cinn_settings.get_strv("enabled-applets"):
        parts = item.split(":")
        if len(parts) >= 4 and parts[3].lstrip("!") == uuid:
            count += 1
    return count


def _enable_applet(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    """Add an applet instance to panel1:right:0 (matching official Cinnamon Spices)."""
    if not cinn_settings:
        return
    applet_id = cinn_settings.get_int("next-applet-id")
    cinn_settings.set_int("next-applet-id", applet_id + 1)

    updated: list[str] = []
    for entry in cinn_settings.get_strv("enabled-applets"):
        parts = entry.split(":")
        if len(parts) >= 4 and parts[0] == "panel1" and parts[1] == "right":
            try:
                pos = int(parts[2])
                parts[2] = str(pos + 1)
                updated.append(":".join(parts))
                continue
            except ValueError:
                pass
        updated.append(entry)

    updated.append(f"panel1:right:0:{uuid}:{applet_id}")
    cinn_settings.set_strv("enabled-applets", updated)


def _disable_applet(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    """Remove all active instances of uuid from enabled-applets."""
    if not cinn_settings:
        return
    kept = []
    for entry in cinn_settings.get_strv("enabled-applets"):
        parts = entry.split(":")
        entry_uuid = parts[3].lstrip("!") if len(parts) >= 4 else ""
        if entry_uuid != uuid:
            kept.append(entry)
    cinn_settings.set_strv("enabled-applets", kept)


def _open_applet_settings(applet: dict[str, Any]) -> None:
    ext_cfg = applet.get("external_config") or ""
    if ext_cfg:
        cmd = _resolve_ext_cfg_cmd(applet, ext_cfg)
        _launch_command(cmd)
    else:
        _launch_command(["xlet-settings", "applet", applet["uuid"]])


def _install_spice_applet(uuid: str, catalog_entry: dict[str, Any]) -> None:
    """Download and install a Cinnamon Applet Spice into ~/.local/share/cinnamon/applets."""
    rel_file = catalog_entry.get("file", "")
    if not rel_file:
        raise ValueError(f"No download file listed for {uuid}")
    url = URL_SPICES_HOME + rel_file

    req = urllib.request.Request(url, headers={"User-Agent": "cinnamon-settings-gtk3/1.0"})
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / f"{uuid}.zip"
        with urllib.request.urlopen(req, timeout=30) as resp:
            zip_path.write_bytes(resp.read())

        extract_dir = Path(tmpdir) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                zf.extract(member, extract_dir)
                perms = member.external_attr >> 16
                if perms:
                    target = extract_dir / member.filename
                    if target.exists():
                        try:
                            os.chmod(target, perms)
                        except OSError:
                            pass

        src_dir = extract_dir / uuid
        if not src_dir.is_dir():
            src_dir = extract_dir

        USER_APPLETS_DIR.mkdir(parents=True, exist_ok=True)
        dest_dir = USER_APPLETS_DIR / uuid
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(src_dir, dest_dir)

        meta_path = dest_dir / "metadata.json"
        if meta_path.is_file():
            try:
                md = json.loads(meta_path.read_text(encoding="utf-8"))
                md["last-edited"] = int(
                    catalog_entry.get("last_edited")
                    or datetime.datetime.now(datetime.timezone.utc).timestamp()
                )
                meta_path.write_text(json.dumps(md, indent=4), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass

        po_dir = dest_dir / "po"
        msgfmt = shutil.which("msgfmt")
        if po_dir.is_dir() and msgfmt:
            locale_root = Path.home() / ".local/share/locale"
            for po_file in po_dir.glob("*.po"):
                lang = po_file.stem
                lc_dir = locale_root / lang / "LC_MESSAGES"
                lc_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [msgfmt, "-c", str(po_file), "-o", str(lc_dir / f"{uuid}.mo")],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )


def _uninstall_spice_applet(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    _disable_applet(cinn_settings, uuid)
    dest_dir = USER_APPLETS_DIR / uuid
    if dest_dir.is_dir():
        shutil.rmtree(dest_dir, ignore_errors=True)


def _build_applets_section() -> Gtk.Box:
    """Build the full Cinnamon Applets manager (Installed + Download)."""
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    cinn_settings = safe_settings("org.cinnamon")

    state: dict[str, Any] = {
        "installed": _discover_installed_applets(),
        "catalog": _load_spice_cache(APPLET_CACHE_FILE),
        "busy": set(),
        "catalog_loading": False,
        "catalog_error": "",
    }

    # --- Top sub-toolbar: Installed / Download + Refresh ---
    toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(120)

    installed_tab_btn = Gtk.RadioButton.new_with_label(None, "Installed")
    installed_tab_btn.set_mode(False)
    installed_tab_btn.get_style_context().add_class("family-pill-btn")

    download_tab_btn = Gtk.RadioButton.new_with_label_from_widget(installed_tab_btn, "Download")
    download_tab_btn.set_mode(False)
    download_tab_btn.get_style_context().add_class("family-pill-btn")

    toolbar.pack_start(installed_tab_btn, False, False, 0)
    toolbar.pack_start(download_tab_btn, False, False, 0)

    refresh_btn = Gtk.Button()
    refresh_btn.get_style_context().add_class("group-header-btn")
    refresh_btn.set_tooltip_text("Refresh online Cinnamon Spices applets catalog")
    rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    rbox.pack_start(
        Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU),
        False,
        False,
        0,
    )
    rbox.pack_start(Gtk.Label(label="Refresh"), False, False, 0)
    refresh_btn.add(rbox)
    refresh_btn.set_no_show_all(True)
    rbox.show_all()
    refresh_btn.set_visible(False)
    toolbar.pack_end(refresh_btn, False, False, 0)

    root.pack_start(toolbar, False, False, 0)

    # =========================================================================
    # INSTALLED TAB
    # =========================================================================
    installed_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    inst_search = Gtk.SearchEntry()
    inst_search.set_placeholder_text("Filter installed applets…")
    installed_box.pack_start(inst_search, False, False, 0)

    inst_count_lbl = Gtk.Label()
    inst_count_lbl.set_xalign(0)
    inst_count_lbl.get_style_context().add_class("group-description")
    installed_box.pack_start(inst_count_lbl, False, False, 0)

    inst_list = Gtk.ListBox()
    inst_list.set_selection_mode(Gtk.SelectionMode.NONE)
    inst_list.get_style_context().add_class("settings-card")
    installed_box.pack_start(inst_list, False, False, 0)

    # =========================================================================
    # DOWNLOAD TAB
    # =========================================================================
    download_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    dl_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    dl_search = Gtk.SearchEntry()
    dl_search.set_placeholder_text("Search Cinnamon Spices applets…")
    dl_controls.pack_start(dl_search, True, True, 0)

    dl_sort = Gtk.ComboBoxText()
    dl_sort.append("score", "Most Popular")
    dl_sort.append("name", "Name (A–Z)")
    dl_sort.append("date", "Recently Updated")
    dl_sort.set_active_id("score")
    dl_controls.pack_end(dl_sort, False, False, 0)
    download_box.pack_start(dl_controls, False, False, 0)

    dl_status_lbl = Gtk.Label()
    dl_status_lbl.set_xalign(0)
    dl_status_lbl.get_style_context().add_class("group-description")
    download_box.pack_start(dl_status_lbl, False, False, 0)

    dl_list = Gtk.ListBox()
    dl_list.set_selection_mode(Gtk.SelectionMode.NONE)
    dl_list.get_style_context().add_class("settings-card")
    download_box.pack_start(dl_list, False, False, 0)

    sub_stack.add_named(installed_box, "installed")
    sub_stack.add_named(download_box, "download")
    root.pack_start(sub_stack, False, False, 0)

    # =========================================================================
    # HELPERS & LIVE SYNC
    # =========================================================================
    def _has_update(uuid: str) -> bool:
        inst = state["installed"].get(uuid)
        cat = state["catalog"].get(uuid)
        if not inst or not cat or not inst.get("is_spice"):
            return False
        try:
            return int(inst.get("last-edited") or 0) < int(cat.get("last_edited") or 0)
        except (TypeError, ValueError):
            return False

    def _start_install(uuid: str) -> None:
        entry = state["catalog"].get(uuid)
        if not entry or uuid in state["busy"]:
            return
        state["busy"].add(uuid)
        _rebuild_installed()
        _rebuild_download()

        def worker() -> None:
            err = ""
            try:
                _install_spice_applet(uuid, entry)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["busy"].discard(uuid)
                state["installed"] = _discover_installed_applets()
                if err:
                    state["catalog_error"] = f"Install failed for {uuid}: {err}"
                else:
                    state["catalog_error"] = ""
                    if _get_applet_instance_count(cinn_settings, uuid) > 0:
                        _reload_cinnamon_xlet(uuid, "APPLET")
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _do_uninstall(uuid: str) -> None:
        _uninstall_spice_applet(cinn_settings, uuid)
        state["installed"] = _discover_installed_applets()
        _rebuild_installed()
        _rebuild_download()

    def _refresh_catalog() -> None:
        if state["catalog_loading"]:
            return
        state["catalog_loading"] = True
        state["catalog_error"] = ""
        refresh_btn.set_sensitive(False)
        _rebuild_download()

        def worker() -> None:
            err = ""
            data: dict[str, dict[str, Any]] | None = None
            try:
                data = _fetch_spice_catalog("applet", APPLET_CACHE_DIR, APPLET_CACHE_FILE)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["catalog_loading"] = False
                refresh_btn.set_sensitive(True)
                if data is not None:
                    state["catalog"] = data
                    state["catalog_error"] = ""
                else:
                    state["catalog_error"] = f"Could not reach Cinnamon Spices: {err}"
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_installed() -> None:
        for child in inst_list.get_children():
            inst_list.remove(child)

        query = inst_search.get_text().strip().lower()
        items = sorted(
            state["installed"].values(),
            key=lambda a: (
                _get_applet_instance_count(cinn_settings, a["uuid"]) == 0,
                not a.get("is_spice", False),
                a.get("name", "").lower(),
            ),
        )
        shown = 0
        for app in items:
            uuid = app["uuid"]
            name = app.get("name", uuid)
            desc = app.get("description", "")
            if query and query not in name.lower() and query not in desc.lower() and query not in uuid.lower():
                continue
            shown += 1

            inst_count = _get_applet_instance_count(cinn_settings, uuid)
            is_active = inst_count > 0
            max_inst = app.get("max_instances", 1)
            can_add_more = is_active and (max_inst == -1 or inst_count < max_inst)

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon(app.get("icon", ""), app.get("icon_path"))
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            badge = Gtk.Label(label="Spice" if app.get("is_spice") else "System")
            badge.get_style_context().add_class("spice-badge")
            title_row.pack_start(badge, False, False, 0)

            if inst_count > 1:
                cnt_badge = Gtk.Label(label=f"×{inst_count}")
                cnt_badge.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(cnt_badge, False, False, 0)

            if _has_update(uuid):
                upd_badge = Gtk.Label(label="Update")
                upd_badge.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(upd_badge, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            ctrl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ctrl_box.set_valign(Gtk.Align.CENTER)

            if app.get("has_settings"):
                cfg_btn = Gtk.Button()
                cfg_btn.set_tooltip_text("Configure applet" if is_active else "Enable applet to configure")
                cfg_btn.set_sensitive(is_active)
                cfg_btn.get_style_context().add_class("spice-icon-btn")
                cfg_btn.add(Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.MENU))
                cfg_btn.connect("clicked", lambda _b, a=app: _open_applet_settings(a))
                ctrl_box.pack_start(cfg_btn, False, False, 0)

            if can_add_more:
                add_btn = Gtk.Button()
                add_btn.set_tooltip_text("Add another instance to panel")
                add_btn.get_style_context().add_class("spice-icon-btn")
                add_btn.add(Gtk.Image.new_from_icon_name("list-add-symbolic", Gtk.IconSize.MENU))
                add_btn.connect("clicked", lambda _b, u=uuid: _enable_applet(cinn_settings, u))
                ctrl_box.pack_start(add_btn, False, False, 0)

            if _has_update(uuid):
                upd_btn = Gtk.Button(label="Updating…" if uuid in state["busy"] else "Update")
                upd_btn.get_style_context().add_class("pill-button")
                upd_btn.set_sensitive(uuid not in state["busy"])
                upd_btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
                ctrl_box.pack_start(upd_btn, False, False, 0)

            if app.get("writable"):
                rm_btn = Gtk.Button()
                rm_btn.set_tooltip_text("Uninstall applet")
                rm_btn.get_style_context().add_class("destructive-icon-btn")
                rm_btn.add(Gtk.Image.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.MENU))
                rm_btn.connect("clicked", lambda _b, u=uuid: _do_uninstall(u))
                ctrl_box.pack_start(rm_btn, False, False, 0)

            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(is_active)

            def _on_toggle(s: Gtk.Switch, _p, u: str = uuid) -> None:
                if s.get_active():
                    if _get_applet_instance_count(cinn_settings, u) == 0:
                        _enable_applet(cinn_settings, u)
                else:
                    if _get_applet_instance_count(cinn_settings, u) > 0:
                        _disable_applet(cinn_settings, u)

            sw.connect("notify::active", _on_toggle)
            ctrl_box.pack_start(sw, False, False, 0)

            hbox.pack_end(ctrl_box, False, False, 0)
            row.add(hbox)
            inst_list.add(row)

        if shown == 0:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No matching applets found.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            inst_list.add(empty_row)

        total = len(state["installed"])
        active_total = sum(1 for u in state["installed"] if _get_applet_instance_count(cinn_settings, u) > 0)
        inst_count_lbl.set_text(
            f"{active_total} active on panel  •  {total} installed"
            + (f"  •  Showing {shown}" if query else "")
        )
        inst_list.show_all()

    def _rebuild_download() -> None:
        for child in dl_list.get_children():
            dl_list.remove(child)

        if state["catalog_loading"]:
            dl_status_lbl.set_text("Fetching Cinnamon Spices applets catalog…")
        elif state["catalog_error"]:
            dl_status_lbl.set_text(state["catalog_error"])
        elif not state["catalog"]:
            dl_status_lbl.set_text("Click Refresh to load online applets from Cinnamon Spices.")
        else:
            dl_status_lbl.set_text(f"{len(state['catalog'])} applets available on Cinnamon Spices")

        if not state["catalog"]:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            msg = "Loading catalog…" if state["catalog_loading"] else "No cached catalog yet. Click Refresh above."
            lbl = Gtk.Label(label=msg)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)
            dl_list.show_all()
            return

        query = dl_search.get_text().strip().lower()
        sort_mode = dl_sort.get_active_id() or "score"

        entries = list(state["catalog"].items())
        if query:
            entries = [
                (u, e)
                for u, e in entries
                if query in str(e.get("name", "")).lower()
                or query in str(e.get("description", "")).lower()
                or query in str(e.get("author_user", "")).lower()
                or query in u.lower()
            ]

        if sort_mode == "name":
            entries.sort(key=lambda pair: str(pair[1].get("name", pair[0])).lower())
        elif sort_mode == "date":
            entries.sort(key=lambda pair: int(pair[1].get("last_edited") or 0), reverse=True)
        else:
            entries.sort(key=lambda pair: int(pair[1].get("score") or 0), reverse=True)

        for uuid, entry in entries[:60]:
            name = entry.get("name") or uuid
            desc = entry.get("description") or ""
            author = entry.get("author_user") or ""
            score = int(entry.get("score") or 0)
            is_inst = uuid in state["installed"]
            needs_upd = _has_update(uuid)
            is_busy = uuid in state["busy"]

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon("application-x-addon-symbolic", None)
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            meta_parts = []
            if author:
                meta_parts.append(f"by {author}")
            if score:
                meta_parts.append(f"★ {score}")
            if meta_parts:
                meta_lbl = Gtk.Label(label="  ·  ".join(meta_parts))
                meta_lbl.get_style_context().add_class("spice-meta")
                title_row.pack_start(meta_lbl, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            if is_busy:
                btn = Gtk.Button(label="Installing…")
                btn.set_sensitive(False)
            elif is_inst and needs_upd:
                btn = Gtk.Button(label="Update")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
            elif is_inst:
                btn = Gtk.Button(label="Installed ✓")
                btn.set_sensitive(False)
            else:
                btn = Gtk.Button(label="Install")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))

            btn.set_valign(Gtk.Align.CENTER)
            btn.get_style_context().add_class("pill-button")
            hbox.pack_end(btn, False, False, 0)

            row.add(hbox)
            dl_list.add(row)

        if not entries:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No applets match your search.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)

        dl_list.show_all()

    def _on_subtab_toggled(btn: Gtk.RadioButton, target: str) -> None:
        if not btn.get_active():
            return
        sub_stack.set_visible_child_name(target)
        refresh_btn.set_visible(target == "download")
        if target == "download" and not state["catalog"] and not state["catalog_loading"]:
            _refresh_catalog()

    installed_tab_btn.connect("toggled", _on_subtab_toggled, "installed")
    download_tab_btn.connect("toggled", _on_subtab_toggled, "download")
    refresh_btn.connect("clicked", lambda _b: _refresh_catalog())
    inst_search.connect("search-changed", lambda _e: _rebuild_installed())
    dl_search.connect("search-changed", lambda _e: _rebuild_download())
    dl_sort.connect("changed", lambda _c: _rebuild_download())

    if cinn_settings:
        cinn_settings.connect("changed::enabled-applets", lambda *_a: _rebuild_installed())

    _rebuild_installed()
    _rebuild_download()
    return root


def _discover_installed_desklets() -> dict[str, dict[str, Any]]:
    """Discover installed Cinnamon desklets from system and user directories."""
    desklets: dict[str, dict[str, Any]] = {}
    for base, is_user in [(SYS_DESKLETS_DIR, False), (USER_DESKLETS_DIR, True)]:
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            meta_file = entry / "metadata.json"
            if not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            uuid = meta.get("uuid") or entry.name
            icon_file = entry / "icon.png"
            try:
                max_inst = int(meta.get("max-instances", 1))
            except (TypeError, ValueError):
                max_inst = 1
            ext_cfg = meta.get("external-configuration-app") or ""
            has_settings, active_dir = _resolve_spice_settings(entry, ext_cfg)
            desklets[uuid] = {
                "uuid": uuid,
                "name": meta.get("name") or uuid,
                "description": meta.get("description") or "",
                "icon": meta.get("icon") or "",
                "icon_path": str(icon_file) if icon_file.is_file() else None,
                "path": str(entry),
                "active_path": str(active_dir),
                "writable": is_user and os.access(entry, os.W_OK),
                "is_spice": is_user,
                "max_instances": max_inst,
                "has_settings": has_settings,
                "external_config": ext_cfg,
                "last-edited": int(meta.get("last-edited") or 0),
            }
    return desklets


def _get_desklet_instance_count(cinn_settings: Gio.Settings | None, uuid: str) -> int:
    if not cinn_settings:
        return 0
    count = 0
    for item in cinn_settings.get_strv("enabled-desklets"):
        parts = item.split(":")
        if parts and parts[0].lstrip("!") == uuid:
            count += 1
    return count


def _enable_desklet(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    """Add a desklet instance onto the primary monitor (matching official Cinnamon Spices)."""
    if not cinn_settings:
        return
    desklet_id = cinn_settings.get_int("next-desklet-id")
    cinn_settings.set_int("next-desklet-id", desklet_id + 1)

    x, y = 100, 100
    screen = Gdk.Screen.get_default()
    if screen is not None:
        try:
            primary = screen.get_primary_monitor()
            rect = screen.get_monitor_geometry(primary)
            x, y = rect.x + 100, rect.y + 100
        except Exception:
            pass

    enabled = list(cinn_settings.get_strv("enabled-desklets"))
    enabled.append(f"{uuid}:{desklet_id}:{x}:{y}")
    cinn_settings.set_strv("enabled-desklets", enabled)


def _disable_desklet(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    """Remove all active instances of uuid from enabled-desklets."""
    if not cinn_settings:
        return
    kept = [
        entry
        for entry in cinn_settings.get_strv("enabled-desklets")
        if entry.split(":")[0].lstrip("!") != uuid
    ]
    cinn_settings.set_strv("enabled-desklets", kept)


def _open_desklet_settings(desklet: dict[str, Any]) -> None:
    ext_cfg = desklet.get("external_config") or ""
    if ext_cfg:
        cmd = _resolve_ext_cfg_cmd(desklet, ext_cfg)
        _launch_command(cmd)
    else:
        _launch_command(["xlet-settings", "desklet", desklet["uuid"]])


def _install_spice_desklet(uuid: str, catalog_entry: dict[str, Any]) -> None:
    """Download and install a Cinnamon Desklet Spice into ~/.local/share/cinnamon/desklets."""
    rel_file = catalog_entry.get("file", "")
    if not rel_file:
        raise ValueError(f"No download file listed for {uuid}")
    url = URL_SPICES_HOME + rel_file

    req = urllib.request.Request(url, headers={"User-Agent": "cinnamon-settings-gtk3/1.0"})
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / f"{uuid}.zip"
        with urllib.request.urlopen(req, timeout=30) as resp:
            zip_path.write_bytes(resp.read())

        extract_dir = Path(tmpdir) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                zf.extract(member, extract_dir)
                perms = member.external_attr >> 16
                if perms:
                    target = extract_dir / member.filename
                    if target.exists():
                        try:
                            os.chmod(target, perms)
                        except OSError:
                            pass

        src_dir = extract_dir / uuid
        if not src_dir.is_dir():
            src_dir = extract_dir

        USER_DESKLETS_DIR.mkdir(parents=True, exist_ok=True)
        dest_dir = USER_DESKLETS_DIR / uuid
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(src_dir, dest_dir)

        meta_path = dest_dir / "metadata.json"
        if meta_path.is_file():
            try:
                md = json.loads(meta_path.read_text(encoding="utf-8"))
                md["last-edited"] = int(
                    catalog_entry.get("last_edited")
                    or datetime.datetime.now(datetime.timezone.utc).timestamp()
                )
                meta_path.write_text(json.dumps(md, indent=4), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass

        po_dir = dest_dir / "po"
        msgfmt = shutil.which("msgfmt")
        if po_dir.is_dir() and msgfmt:
            locale_root = Path.home() / ".local/share/locale"
            for po_file in po_dir.glob("*.po"):
                lang = po_file.stem
                lc_dir = locale_root / lang / "LC_MESSAGES"
                lc_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [msgfmt, "-c", str(po_file), "-o", str(lc_dir / f"{uuid}.mo")],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )


def _uninstall_spice_desklet(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    _disable_desklet(cinn_settings, uuid)
    dest_dir = USER_DESKLETS_DIR / uuid
    if dest_dir.is_dir():
        shutil.rmtree(dest_dir, ignore_errors=True)


def _build_desklets_section() -> Gtk.Box:
    """Build the full Cinnamon Desklets manager (Installed + Download + General Settings)."""
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    cinn_settings = safe_settings("org.cinnamon")

    state: dict[str, Any] = {
        "installed": _discover_installed_desklets(),
        "catalog": _load_spice_cache(DESKLET_CACHE_FILE),
        "busy": set(),
        "catalog_loading": False,
        "catalog_error": "",
    }

    # --- Top sub-toolbar: Installed / Download / General + Refresh ---
    toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(120)

    installed_tab_btn = Gtk.RadioButton.new_with_label(None, "Installed")
    installed_tab_btn.set_mode(False)
    installed_tab_btn.get_style_context().add_class("family-pill-btn")

    download_tab_btn = Gtk.RadioButton.new_with_label_from_widget(installed_tab_btn, "Download")
    download_tab_btn.set_mode(False)
    download_tab_btn.get_style_context().add_class("family-pill-btn")

    general_tab_btn = Gtk.RadioButton.new_with_label_from_widget(installed_tab_btn, "General Settings")
    general_tab_btn.set_mode(False)
    general_tab_btn.get_style_context().add_class("family-pill-btn")

    toolbar.pack_start(installed_tab_btn, False, False, 0)
    toolbar.pack_start(download_tab_btn, False, False, 0)
    toolbar.pack_start(general_tab_btn, False, False, 0)

    refresh_btn = Gtk.Button()
    refresh_btn.get_style_context().add_class("group-header-btn")
    refresh_btn.set_tooltip_text("Refresh online Cinnamon Spices desklets catalog")
    rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    rbox.pack_start(
        Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU),
        False,
        False,
        0,
    )
    rbox.pack_start(Gtk.Label(label="Refresh"), False, False, 0)
    refresh_btn.add(rbox)
    refresh_btn.set_no_show_all(True)
    rbox.show_all()
    refresh_btn.set_visible(False)
    toolbar.pack_end(refresh_btn, False, False, 0)

    root.pack_start(toolbar, False, False, 0)

    # =========================================================================
    # INSTALLED TAB
    # =========================================================================
    installed_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    inst_search = Gtk.SearchEntry()
    inst_search.set_placeholder_text("Filter installed desklets…")
    installed_box.pack_start(inst_search, False, False, 0)

    inst_count_lbl = Gtk.Label()
    inst_count_lbl.set_xalign(0)
    inst_count_lbl.get_style_context().add_class("group-description")
    installed_box.pack_start(inst_count_lbl, False, False, 0)

    inst_list = Gtk.ListBox()
    inst_list.set_selection_mode(Gtk.SelectionMode.NONE)
    inst_list.get_style_context().add_class("settings-card")
    installed_box.pack_start(inst_list, False, False, 0)

    # =========================================================================
    # DOWNLOAD TAB
    # =========================================================================
    download_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    dl_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    dl_search = Gtk.SearchEntry()
    dl_search.set_placeholder_text("Search Cinnamon Spices desklets…")
    dl_controls.pack_start(dl_search, True, True, 0)

    dl_sort = Gtk.ComboBoxText()
    dl_sort.append("score", "Most Popular")
    dl_sort.append("name", "Name (A–Z)")
    dl_sort.append("date", "Recently Updated")
    dl_sort.set_active_id("score")
    dl_controls.pack_end(dl_sort, False, False, 0)
    download_box.pack_start(dl_controls, False, False, 0)

    dl_status_lbl = Gtk.Label()
    dl_status_lbl.set_xalign(0)
    dl_status_lbl.get_style_context().add_class("group-description")
    download_box.pack_start(dl_status_lbl, False, False, 0)

    dl_list = Gtk.ListBox()
    dl_list.set_selection_mode(Gtk.SelectionMode.NONE)
    dl_list.get_style_context().add_class("settings-card")
    download_box.pack_start(dl_list, False, False, 0)

    # =========================================================================
    # GENERAL SETTINGS TAB (from official cs_desklets.py)
    # =========================================================================
    general_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    gen_group = SettingsGroup(
        "General Desklets Settings",
        "Note: Some desklets require borders or headers and may override the decoration setting.",
    )

    # Decoration of desklets (int GSettings key: 0, 1, 2)
    dec_row = Gtk.ListBoxRow()
    dec_row.set_activatable(False)
    dec_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    dec_hbox.set_valign(Gtk.Align.CENTER)
    dec_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    dec_title = Gtk.Label(label="Decoration of Desklets")
    dec_title.set_xalign(0)
    dec_title.get_style_context().add_class("row-title")
    dec_sub = Gtk.Label(label="Choose whether desklets display a border or header bar")
    dec_sub.set_xalign(0)
    dec_sub.set_line_wrap(True)
    dec_sub.get_style_context().add_class("row-subtitle")
    dec_text.pack_start(dec_title, False, False, 0)
    dec_text.pack_start(dec_sub, False, False, 0)
    dec_hbox.pack_start(dec_text, True, True, 0)

    dec_combo = Gtk.ComboBoxText()
    for val, lbl in [("0", "No decoration"), ("1", "Border only"), ("2", "Border and header")]:
        dec_combo.append(val, lbl)
    dec_combo.set_valign(Gtk.Align.CENTER)
    dec_hbox.pack_end(dec_combo, False, False, 0)
    dec_row.add(dec_hbox)

    if cinn_settings and has_key(cinn_settings, "desklet-decorations"):
        dec_updating = {"flag": False}
        dec_combo.set_active_id(str(cinn_settings.get_int("desklet-decorations")))

        def _on_dec_changed(cb: Gtk.ComboBoxText) -> None:
            if dec_updating["flag"]:
                return
            aid = cb.get_active_id()
            if aid is not None and cinn_settings.get_int("desklet-decorations") != int(aid):
                cinn_settings.set_int("desklet-decorations", int(aid))

        def _on_dec_external(s: Gio.Settings, k: str) -> None:
            dec_updating["flag"] = True
            dec_combo.set_active_id(str(s.get_int(k)))
            dec_updating["flag"] = False

        dec_combo.connect("changed", _on_dec_changed)
        cinn_settings.connect("changed::desklet-decorations", _on_dec_external)
    else:
        dec_combo.set_sensitive(False)

    gen_group.add_row(dec_row)

    snap_row = SwitchRow(
        "Snap Desklets to Grid",
        subtitle="Align desklets to an invisible grid when dragging them on the desktop",
        settings=cinn_settings,
        key="desklet-snap",
    )
    snap_interval_row = SpinRow(
        "Width of Desklet Snap Grid",
        subtitle="Grid cell size in pixels",
        min_val=0,
        max_val=100,
        step=1,
        digits=0,
        settings=cinn_settings,
        key="desklet-snap-interval",
    )

    def _sync_snap_sensitivity(*_a) -> None:
        snap_interval_row.set_sensitive(snap_row.switch.get_active())

    snap_row.switch.connect("notify::active", _sync_snap_sensitivity)
    _sync_snap_sensitivity()

    gen_group.add_row(snap_row)
    gen_group.add_row(snap_interval_row)
    gen_group.add_row(
        SwitchRow(
            "Lock Desklets in Current Position",
            subtitle="Prevent accidentally moving desklets on your desktop",
            settings=cinn_settings,
            key="lock-desklets",
        )
    )
    general_box.pack_start(gen_group, False, False, 0)

    sub_stack.add_named(installed_box, "installed")
    sub_stack.add_named(download_box, "download")
    sub_stack.add_named(general_box, "general")
    root.pack_start(sub_stack, False, False, 0)

    # =========================================================================
    # HELPERS & LIVE SYNC
    # =========================================================================
    def _has_update(uuid: str) -> bool:
        inst = state["installed"].get(uuid)
        cat = state["catalog"].get(uuid)
        if not inst or not cat or not inst.get("is_spice"):
            return False
        try:
            return int(inst.get("last-edited") or 0) < int(cat.get("last_edited") or 0)
        except (TypeError, ValueError):
            return False

    def _start_install(uuid: str) -> None:
        entry = state["catalog"].get(uuid)
        if not entry or uuid in state["busy"]:
            return
        state["busy"].add(uuid)
        _rebuild_installed()
        _rebuild_download()

        def worker() -> None:
            err = ""
            try:
                _install_spice_desklet(uuid, entry)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["busy"].discard(uuid)
                state["installed"] = _discover_installed_desklets()
                if err:
                    state["catalog_error"] = f"Install failed for {uuid}: {err}"
                else:
                    state["catalog_error"] = ""
                    if _get_desklet_instance_count(cinn_settings, uuid) > 0:
                        _reload_cinnamon_xlet(uuid, "DESKLET")
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _do_uninstall(uuid: str) -> None:
        _uninstall_spice_desklet(cinn_settings, uuid)
        state["installed"] = _discover_installed_desklets()
        _rebuild_installed()
        _rebuild_download()

    def _refresh_catalog() -> None:
        if state["catalog_loading"]:
            return
        state["catalog_loading"] = True
        state["catalog_error"] = ""
        refresh_btn.set_sensitive(False)
        _rebuild_download()

        def worker() -> None:
            err = ""
            data: dict[str, dict[str, Any]] | None = None
            try:
                data = _fetch_spice_catalog("desklet", DESKLET_CACHE_DIR, DESKLET_CACHE_FILE)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["catalog_loading"] = False
                refresh_btn.set_sensitive(True)
                if data is not None:
                    state["catalog"] = data
                    state["catalog_error"] = ""
                else:
                    state["catalog_error"] = f"Could not reach Cinnamon Spices: {err}"
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_installed() -> None:
        for child in inst_list.get_children():
            inst_list.remove(child)

        query = inst_search.get_text().strip().lower()
        items = sorted(
            state["installed"].values(),
            key=lambda d: (
                _get_desklet_instance_count(cinn_settings, d["uuid"]) == 0,
                not d.get("is_spice", False),
                d.get("name", "").lower(),
            ),
        )
        shown = 0
        for dsk in items:
            uuid = dsk["uuid"]
            name = dsk.get("name", uuid)
            desc = dsk.get("description", "")
            if query and query not in name.lower() and query not in desc.lower() and query not in uuid.lower():
                continue
            shown += 1

            inst_count = _get_desklet_instance_count(cinn_settings, uuid)
            is_active = inst_count > 0
            max_inst = dsk.get("max_instances", 1)
            can_add_more = is_active and (max_inst == -1 or inst_count < max_inst)

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon(dsk.get("icon", ""), dsk.get("icon_path"))
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            badge = Gtk.Label(label="Spice" if dsk.get("is_spice") else "System")
            badge.get_style_context().add_class("spice-badge")
            title_row.pack_start(badge, False, False, 0)

            if inst_count > 1:
                cnt_badge = Gtk.Label(label=f"×{inst_count}")
                cnt_badge.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(cnt_badge, False, False, 0)

            if _has_update(uuid):
                upd_badge = Gtk.Label(label="Update")
                upd_badge.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(upd_badge, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            ctrl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ctrl_box.set_valign(Gtk.Align.CENTER)

            if dsk.get("has_settings"):
                cfg_btn = Gtk.Button()
                cfg_btn.set_tooltip_text("Configure desklet" if is_active else "Enable desklet to configure")
                cfg_btn.set_sensitive(is_active)
                cfg_btn.get_style_context().add_class("spice-icon-btn")
                cfg_btn.add(Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.MENU))
                cfg_btn.connect("clicked", lambda _b, d=dsk: _open_desklet_settings(d))
                ctrl_box.pack_start(cfg_btn, False, False, 0)

            if can_add_more:
                add_btn = Gtk.Button()
                add_btn.set_tooltip_text("Add another instance to desktop")
                add_btn.get_style_context().add_class("spice-icon-btn")
                add_btn.add(Gtk.Image.new_from_icon_name("list-add-symbolic", Gtk.IconSize.MENU))
                add_btn.connect("clicked", lambda _b, u=uuid: _enable_desklet(cinn_settings, u))
                ctrl_box.pack_start(add_btn, False, False, 0)

            if _has_update(uuid):
                upd_btn = Gtk.Button(label="Updating…" if uuid in state["busy"] else "Update")
                upd_btn.get_style_context().add_class("pill-button")
                upd_btn.set_sensitive(uuid not in state["busy"])
                upd_btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
                ctrl_box.pack_start(upd_btn, False, False, 0)

            if dsk.get("writable"):
                rm_btn = Gtk.Button()
                rm_btn.set_tooltip_text("Uninstall desklet")
                rm_btn.get_style_context().add_class("destructive-icon-btn")
                rm_btn.add(Gtk.Image.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.MENU))
                rm_btn.connect("clicked", lambda _b, u=uuid: _do_uninstall(u))
                ctrl_box.pack_start(rm_btn, False, False, 0)

            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(is_active)

            def _on_toggle(s: Gtk.Switch, _p, u: str = uuid) -> None:
                if s.get_active():
                    if _get_desklet_instance_count(cinn_settings, u) == 0:
                        _enable_desklet(cinn_settings, u)
                else:
                    if _get_desklet_instance_count(cinn_settings, u) > 0:
                        _disable_desklet(cinn_settings, u)

            sw.connect("notify::active", _on_toggle)
            ctrl_box.pack_start(sw, False, False, 0)

            hbox.pack_end(ctrl_box, False, False, 0)
            row.add(hbox)
            inst_list.add(row)

        if shown == 0:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No matching desklets found.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            inst_list.add(empty_row)

        total = len(state["installed"])
        active_total = sum(1 for u in state["installed"] if _get_desklet_instance_count(cinn_settings, u) > 0)
        inst_count_lbl.set_text(
            f"{active_total} active on desktop  •  {total} installed"
            + (f"  •  Showing {shown}" if query else "")
        )
        inst_list.show_all()

    def _rebuild_download() -> None:
        for child in dl_list.get_children():
            dl_list.remove(child)

        if state["catalog_loading"]:
            dl_status_lbl.set_text("Fetching Cinnamon Spices desklets catalog…")
        elif state["catalog_error"]:
            dl_status_lbl.set_text(state["catalog_error"])
        elif not state["catalog"]:
            dl_status_lbl.set_text("Click Refresh to load online desklets from Cinnamon Spices.")
        else:
            dl_status_lbl.set_text(f"{len(state['catalog'])} desklets available on Cinnamon Spices")

        if not state["catalog"]:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            msg = "Loading catalog…" if state["catalog_loading"] else "No cached catalog yet. Click Refresh above."
            lbl = Gtk.Label(label=msg)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)
            dl_list.show_all()
            return

        query = dl_search.get_text().strip().lower()
        sort_mode = dl_sort.get_active_id() or "score"

        entries = list(state["catalog"].items())
        if query:
            entries = [
                (u, e)
                for u, e in entries
                if query in str(e.get("name", "")).lower()
                or query in str(e.get("description", "")).lower()
                or query in str(e.get("author_user", "")).lower()
                or query in u.lower()
            ]

        if sort_mode == "name":
            entries.sort(key=lambda pair: str(pair[1].get("name", pair[0])).lower())
        elif sort_mode == "date":
            entries.sort(key=lambda pair: int(pair[1].get("last_edited") or 0), reverse=True)
        else:
            entries.sort(key=lambda pair: int(pair[1].get("score") or 0), reverse=True)

        for uuid, entry in entries[:60]:
            name = entry.get("name") or uuid
            desc = entry.get("description") or ""
            author = entry.get("author_user") or ""
            score = int(entry.get("score") or 0)
            is_inst = uuid in state["installed"]
            needs_upd = _has_update(uuid)
            is_busy = uuid in state["busy"]

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon("preferences-desktop-display-symbolic", None)
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            meta_parts = []
            if author:
                meta_parts.append(f"by {author}")
            if score:
                meta_parts.append(f"★ {score}")
            if meta_parts:
                meta_lbl = Gtk.Label(label="  ·  ".join(meta_parts))
                meta_lbl.get_style_context().add_class("spice-meta")
                title_row.pack_start(meta_lbl, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            if is_busy:
                btn = Gtk.Button(label="Installing…")
                btn.set_sensitive(False)
            elif is_inst and needs_upd:
                btn = Gtk.Button(label="Update")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
            elif is_inst:
                btn = Gtk.Button(label="Installed ✓")
                btn.set_sensitive(False)
            else:
                btn = Gtk.Button(label="Install")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))

            btn.set_valign(Gtk.Align.CENTER)
            btn.get_style_context().add_class("pill-button")
            hbox.pack_end(btn, False, False, 0)

            row.add(hbox)
            dl_list.add(row)

        if not entries:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No desklets match your search.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)

        dl_list.show_all()

    def _on_subtab_toggled(btn: Gtk.RadioButton, target: str) -> None:
        if not btn.get_active():
            return
        sub_stack.set_visible_child_name(target)
        refresh_btn.set_visible(target == "download")
        if target == "download" and not state["catalog"] and not state["catalog_loading"]:
            _refresh_catalog()

    installed_tab_btn.connect("toggled", _on_subtab_toggled, "installed")
    download_tab_btn.connect("toggled", _on_subtab_toggled, "download")
    general_tab_btn.connect("toggled", _on_subtab_toggled, "general")
    refresh_btn.connect("clicked", lambda _b: _refresh_catalog())
    inst_search.connect("search-changed", lambda _e: _rebuild_installed())
    dl_search.connect("search-changed", lambda _e: _rebuild_download())
    dl_sort.connect("changed", lambda _c: _rebuild_download())

    if cinn_settings:
        cinn_settings.connect("changed::enabled-desklets", lambda *_a: _rebuild_installed())

    _rebuild_installed()
    _rebuild_download()
    return root


def _discover_installed_extensions() -> dict[str, dict[str, Any]]:
    """Discover installed Cinnamon extensions from system and user directories."""
    extensions: dict[str, dict[str, Any]] = {}
    for base, is_user in [(SYS_EXTENSIONS_DIR, False), (USER_EXTENSIONS_DIR, True)]:
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            meta_file = entry / "metadata.json"
            if not meta_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            uuid = meta.get("uuid") or entry.name
            icon_file = entry / "icon.png"
            ext_cfg = meta.get("external-configuration-app") or ""
            has_settings, active_dir = _resolve_spice_settings(entry, ext_cfg)
            extensions[uuid] = {
                "uuid": uuid,
                "name": meta.get("name") or uuid,
                "description": meta.get("description") or "",
                "icon": meta.get("icon") or "",
                "icon_path": str(icon_file) if icon_file.is_file() else None,
                "path": str(entry),
                "active_path": str(active_dir),
                "writable": is_user and os.access(entry, os.W_OK),
                "is_spice": is_user,
                "has_settings": has_settings,
                "external_config": ext_cfg,
                "last-edited": int(meta.get("last-edited") or 0),
            }
    return extensions


def _is_extension_enabled(cinn_settings: Gio.Settings | None, uuid: str) -> bool:
    if not cinn_settings:
        return False
    return any(item.lstrip("!") == uuid for item in cinn_settings.get_strv("enabled-extensions"))


def _set_extension_enabled(cinn_settings: Gio.Settings | None, uuid: str, enabled: bool) -> None:
    if not cinn_settings:
        return
    current = list(cinn_settings.get_strv("enabled-extensions"))
    if enabled:
        if not any(item.lstrip("!") == uuid for item in current):
            current.append(uuid)
            cinn_settings.set_strv("enabled-extensions", current)
    else:
        kept = [item for item in current if item.lstrip("!") != uuid]
        if len(kept) != len(current):
            cinn_settings.set_strv("enabled-extensions", kept)


def _open_extension_settings(ext: dict[str, Any]) -> None:
    ext_cfg = ext.get("external_config") or ""
    if ext_cfg:
        cmd = _resolve_ext_cfg_cmd(ext, ext_cfg)
        _launch_command(cmd)
    else:
        _launch_command(["xlet-settings", "extension", ext["uuid"]])


def _install_spice_extension(uuid: str, catalog_entry: dict[str, Any]) -> None:
    """Download and install a Cinnamon Extension Spice into ~/.local/share/cinnamon/extensions."""
    rel_file = catalog_entry.get("file", "")
    if not rel_file:
        raise ValueError(f"No download file listed for {uuid}")
    url = URL_SPICES_HOME + rel_file

    req = urllib.request.Request(url, headers={"User-Agent": "cinnamon-settings-gtk3/1.0"})
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / f"{uuid}.zip"
        with urllib.request.urlopen(req, timeout=30) as resp:
            zip_path.write_bytes(resp.read())

        extract_dir = Path(tmpdir) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                zf.extract(member, extract_dir)
                perms = member.external_attr >> 16
                if perms:
                    target = extract_dir / member.filename
                    if target.exists():
                        try:
                            os.chmod(target, perms)
                        except OSError:
                            pass

        src_dir = extract_dir / uuid
        if not src_dir.is_dir():
            src_dir = extract_dir

        USER_EXTENSIONS_DIR.mkdir(parents=True, exist_ok=True)
        dest_dir = USER_EXTENSIONS_DIR / uuid
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(src_dir, dest_dir)

        meta_path = dest_dir / "metadata.json"
        if meta_path.is_file():
            try:
                md = json.loads(meta_path.read_text(encoding="utf-8"))
                md["last-edited"] = int(
                    catalog_entry.get("last_edited")
                    or datetime.datetime.now(datetime.timezone.utc).timestamp()
                )
                meta_path.write_text(json.dumps(md, indent=4), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass

        po_dir = dest_dir / "po"
        msgfmt = shutil.which("msgfmt")
        if po_dir.is_dir() and msgfmt:
            locale_root = Path.home() / ".local/share/locale"
            for po_file in po_dir.glob("*.po"):
                lang = po_file.stem
                lc_dir = locale_root / lang / "LC_MESSAGES"
                lc_dir.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [msgfmt, "-c", str(po_file), "-o", str(lc_dir / f"{uuid}.mo")],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )


def _uninstall_spice_extension(cinn_settings: Gio.Settings | None, uuid: str) -> None:
    _set_extension_enabled(cinn_settings, uuid, False)
    dest_dir = USER_EXTENSIONS_DIR / uuid
    if dest_dir.is_dir():
        shutil.rmtree(dest_dir, ignore_errors=True)


def _build_extensions_section() -> Gtk.Box:
    """Build the full Cinnamon Extensions manager (Installed + Download)."""
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    cinn_settings = safe_settings("org.cinnamon")

    state: dict[str, Any] = {
        "installed": _discover_installed_extensions(),
        "catalog": _load_spice_cache(EXTENSION_CACHE_FILE),
        "busy": set(),
        "catalog_loading": False,
        "catalog_error": "",
    }

    # --- Top sub-toolbar: Installed / Download + Refresh ---
    toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

    sub_stack = Gtk.Stack()
    sub_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    sub_stack.set_transition_duration(120)

    installed_tab_btn = Gtk.RadioButton.new_with_label(None, "Installed")
    installed_tab_btn.set_mode(False)
    installed_tab_btn.get_style_context().add_class("family-pill-btn")

    download_tab_btn = Gtk.RadioButton.new_with_label_from_widget(installed_tab_btn, "Download")
    download_tab_btn.set_mode(False)
    download_tab_btn.get_style_context().add_class("family-pill-btn")

    toolbar.pack_start(installed_tab_btn, False, False, 0)
    toolbar.pack_start(download_tab_btn, False, False, 0)

    refresh_btn = Gtk.Button()
    refresh_btn.get_style_context().add_class("group-header-btn")
    refresh_btn.set_tooltip_text("Refresh online Cinnamon Spices extensions catalog")
    rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    rbox.pack_start(
        Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU),
        False,
        False,
        0,
    )
    rbox.pack_start(Gtk.Label(label="Refresh"), False, False, 0)
    refresh_btn.add(rbox)
    refresh_btn.set_no_show_all(True)
    rbox.show_all()
    refresh_btn.set_visible(False)
    toolbar.pack_end(refresh_btn, False, False, 0)

    root.pack_start(toolbar, False, False, 0)

    # =========================================================================
    # INSTALLED TAB
    # =========================================================================
    installed_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    inst_search = Gtk.SearchEntry()
    inst_search.set_placeholder_text("Filter installed extensions…")
    installed_box.pack_start(inst_search, False, False, 0)

    inst_count_lbl = Gtk.Label()
    inst_count_lbl.set_xalign(0)
    inst_count_lbl.get_style_context().add_class("group-description")
    installed_box.pack_start(inst_count_lbl, False, False, 0)

    inst_list = Gtk.ListBox()
    inst_list.set_selection_mode(Gtk.SelectionMode.NONE)
    inst_list.get_style_context().add_class("settings-card")
    installed_box.pack_start(inst_list, False, False, 0)

    # =========================================================================
    # DOWNLOAD TAB
    # =========================================================================
    download_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    dl_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    dl_search = Gtk.SearchEntry()
    dl_search.set_placeholder_text("Search Cinnamon Spices extensions…")
    dl_controls.pack_start(dl_search, True, True, 0)

    dl_sort = Gtk.ComboBoxText()
    dl_sort.append("score", "Most Popular")
    dl_sort.append("name", "Name (A–Z)")
    dl_sort.append("date", "Recently Updated")
    dl_sort.set_active_id("score")
    dl_controls.pack_end(dl_sort, False, False, 0)
    download_box.pack_start(dl_controls, False, False, 0)

    dl_status_lbl = Gtk.Label()
    dl_status_lbl.set_xalign(0)
    dl_status_lbl.get_style_context().add_class("group-description")
    download_box.pack_start(dl_status_lbl, False, False, 0)

    dl_list = Gtk.ListBox()
    dl_list.set_selection_mode(Gtk.SelectionMode.NONE)
    dl_list.get_style_context().add_class("settings-card")
    download_box.pack_start(dl_list, False, False, 0)

    sub_stack.add_named(installed_box, "installed")
    sub_stack.add_named(download_box, "download")
    root.pack_start(sub_stack, False, False, 0)

    # =========================================================================
    # HELPERS & LIVE SYNC
    # =========================================================================
    def _has_update(uuid: str) -> bool:
        inst = state["installed"].get(uuid)
        cat = state["catalog"].get(uuid)
        if not inst or not cat or not inst.get("is_spice"):
            return False
        try:
            return int(inst.get("last-edited") or 0) < int(cat.get("last_edited") or 0)
        except (TypeError, ValueError):
            return False

    def _start_install(uuid: str) -> None:
        entry = state["catalog"].get(uuid)
        if not entry or uuid in state["busy"]:
            return
        state["busy"].add(uuid)
        _rebuild_installed()
        _rebuild_download()

        def worker() -> None:
            err = ""
            try:
                _install_spice_extension(uuid, entry)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["busy"].discard(uuid)
                state["installed"] = _discover_installed_extensions()
                if err:
                    state["catalog_error"] = f"Install failed for {uuid}: {err}"
                else:
                    state["catalog_error"] = ""
                    if _is_extension_enabled(cinn_settings, uuid):
                        _reload_cinnamon_xlet(uuid, "EXTENSION")
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _do_uninstall(uuid: str) -> None:
        _uninstall_spice_extension(cinn_settings, uuid)
        state["installed"] = _discover_installed_extensions()
        _rebuild_installed()
        _rebuild_download()

    def _refresh_catalog() -> None:
        if state["catalog_loading"]:
            return
        state["catalog_loading"] = True
        state["catalog_error"] = ""
        refresh_btn.set_sensitive(False)
        _rebuild_download()

        def worker() -> None:
            err = ""
            data: dict[str, dict[str, Any]] | None = None
            try:
                data = _fetch_spice_catalog("extension", EXTENSION_CACHE_DIR, EXTENSION_CACHE_FILE)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["catalog_loading"] = False
                refresh_btn.set_sensitive(True)
                if data is not None:
                    state["catalog"] = data
                    state["catalog_error"] = ""
                else:
                    state["catalog_error"] = f"Could not reach Cinnamon Spices: {err}"
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_installed() -> None:
        for child in inst_list.get_children():
            inst_list.remove(child)

        query = inst_search.get_text().strip().lower()
        items = sorted(
            state["installed"].values(),
            key=lambda e: (
                not _is_extension_enabled(cinn_settings, e["uuid"]),
                not e.get("is_spice", False),
                e.get("name", "").lower(),
            ),
        )
        shown = 0
        for ext in items:
            uuid = ext["uuid"]
            name = ext.get("name", uuid)
            desc = ext.get("description", "")
            if query and query not in name.lower() and query not in desc.lower() and query not in uuid.lower():
                continue
            shown += 1

            is_active = _is_extension_enabled(cinn_settings, uuid)

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon(ext.get("icon", ""), ext.get("icon_path"))
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            badge = Gtk.Label(label="Spice" if ext.get("is_spice") else "System")
            badge.get_style_context().add_class("spice-badge")
            title_row.pack_start(badge, False, False, 0)

            if _has_update(uuid):
                upd_badge = Gtk.Label(label="Update")
                upd_badge.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(upd_badge, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            ctrl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ctrl_box.set_valign(Gtk.Align.CENTER)

            if ext.get("has_settings"):
                cfg_btn = Gtk.Button()
                cfg_btn.set_tooltip_text("Configure extension" if is_active else "Enable extension to configure")
                cfg_btn.set_sensitive(is_active)
                cfg_btn.get_style_context().add_class("spice-icon-btn")
                cfg_btn.add(Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.MENU))
                cfg_btn.connect("clicked", lambda _b, e=ext: _open_extension_settings(e))
                ctrl_box.pack_start(cfg_btn, False, False, 0)

            if _has_update(uuid):
                upd_btn = Gtk.Button(label="Updating…" if uuid in state["busy"] else "Update")
                upd_btn.get_style_context().add_class("pill-button")
                upd_btn.set_sensitive(uuid not in state["busy"])
                upd_btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
                ctrl_box.pack_start(upd_btn, False, False, 0)

            if ext.get("writable"):
                rm_btn = Gtk.Button()
                rm_btn.set_tooltip_text("Uninstall extension")
                rm_btn.get_style_context().add_class("destructive-icon-btn")
                rm_btn.add(Gtk.Image.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.MENU))
                rm_btn.connect("clicked", lambda _b, u=uuid: _do_uninstall(u))
                ctrl_box.pack_start(rm_btn, False, False, 0)

            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_active(is_active)
            sw.connect(
                "notify::active",
                lambda s, _p, u=uuid: _set_extension_enabled(cinn_settings, u, s.get_active()),
            )
            ctrl_box.pack_start(sw, False, False, 0)

            hbox.pack_end(ctrl_box, False, False, 0)
            row.add(hbox)
            inst_list.add(row)

        if shown == 0:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            msg = (
                "No extensions installed yet. Switch to Download to browse Cinnamon Spices."
                if not state["installed"]
                else "No matching extensions found."
            )
            lbl = Gtk.Label(label=msg)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            inst_list.add(empty_row)

        total = len(state["installed"])
        active_total = sum(1 for u in state["installed"] if _is_extension_enabled(cinn_settings, u))
        inst_count_lbl.set_text(
            f"{active_total} enabled  •  {total} installed"
            + (f"  •  Showing {shown}" if query else "")
        )
        inst_list.show_all()

    def _rebuild_download() -> None:
        for child in dl_list.get_children():
            dl_list.remove(child)

        if state["catalog_loading"]:
            dl_status_lbl.set_text("Fetching Cinnamon Spices extensions catalog…")
        elif state["catalog_error"]:
            dl_status_lbl.set_text(state["catalog_error"])
        elif not state["catalog"]:
            dl_status_lbl.set_text("Click Refresh to load online extensions from Cinnamon Spices.")
        else:
            dl_status_lbl.set_text(f"{len(state['catalog'])} extensions available on Cinnamon Spices")

        if not state["catalog"]:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            msg = "Loading catalog…" if state["catalog_loading"] else "No cached catalog yet. Click Refresh above."
            lbl = Gtk.Label(label=msg)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)
            dl_list.show_all()
            return

        query = dl_search.get_text().strip().lower()
        sort_mode = dl_sort.get_active_id() or "score"

        entries = list(state["catalog"].items())
        if query:
            entries = [
                (u, e)
                for u, e in entries
                if query in str(e.get("name", "")).lower()
                or query in str(e.get("description", "")).lower()
                or query in str(e.get("author_user", "")).lower()
                or query in u.lower()
            ]

        if sort_mode == "name":
            entries.sort(key=lambda pair: str(pair[1].get("name", pair[0])).lower())
        elif sort_mode == "date":
            entries.sort(key=lambda pair: int(pair[1].get("last_edited") or 0), reverse=True)
        else:
            entries.sort(key=lambda pair: int(pair[1].get("score") or 0), reverse=True)

        for uuid, entry in entries[:60]:
            name = entry.get("name") or uuid
            desc = entry.get("description") or ""
            author = entry.get("author_user") or ""
            score = int(entry.get("score") or 0)
            is_inst = uuid in state["installed"]
            needs_upd = _has_update(uuid)
            is_busy = uuid in state["busy"]

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            icon = _make_action_icon("application-x-addon-symbolic", None)
            hbox.pack_start(icon, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            meta_parts = []
            if author:
                meta_parts.append(f"by {author}")
            if score:
                meta_parts.append(f"★ {score}")
            if meta_parts:
                meta_lbl = Gtk.Label(label="  ·  ".join(meta_parts))
                meta_lbl.get_style_context().add_class("spice-meta")
                title_row.pack_start(meta_lbl, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            if is_busy:
                btn = Gtk.Button(label="Installing…")
                btn.set_sensitive(False)
            elif is_inst and needs_upd:
                btn = Gtk.Button(label="Update")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
            elif is_inst:
                btn = Gtk.Button(label="Installed ✓")
                btn.set_sensitive(False)
            else:
                btn = Gtk.Button(label="Install")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))

            btn.set_valign(Gtk.Align.CENTER)
            btn.get_style_context().add_class("pill-button")
            hbox.pack_end(btn, False, False, 0)

            row.add(hbox)
            dl_list.add(row)

        if not entries:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No extensions match your search.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)

        dl_list.show_all()

    def _on_subtab_toggled(btn: Gtk.RadioButton, target: str) -> None:
        if not btn.get_active():
            return
        sub_stack.set_visible_child_name(target)
        refresh_btn.set_visible(target == "download")
        if target == "download" and not state["catalog"] and not state["catalog_loading"]:
            _refresh_catalog()

    installed_tab_btn.connect("toggled", _on_subtab_toggled, "installed")
    download_tab_btn.connect("toggled", _on_subtab_toggled, "download")
    refresh_btn.connect("clicked", lambda _b: _refresh_catalog())
    inst_search.connect("search-changed", lambda _e: _rebuild_installed())
    dl_search.connect("search-changed", lambda _e: _rebuild_download())
    dl_sort.connect("changed", lambda _c: _rebuild_download())

    if cinn_settings:
        cinn_settings.connect("changed::enabled-extensions", lambda *_a: _rebuild_installed())

    _rebuild_installed()
    _rebuild_download()
    return root


def _open_spice_webpage(collection_type: str, spices_id: Any) -> None:
    """Open the official Cinnamon Spices webpage for a spice."""
    if not spices_id:
        return
    url = f"{URL_SPICES_HOME}/{collection_type}s/view/{spices_id}"
    _launch_command(["xdg-open", url])


def _sanitize_thumb_name(basename: str) -> str:
    return basename.replace("jpg", "png").replace("JPG", "png").replace("PNG", "png")


def _get_theme_thumb_info(entry: dict[str, Any]) -> tuple[Path | None, str, str]:
    """Return (cache_path, primary_thumb_url, fallback_url) for a theme catalog entry."""
    screenshot = str(entry.get("screenshot") or "")
    if not screenshot:
        return None, "", ""
    raw_base = os.path.basename(screenshot)
    thumb_name = _sanitize_thumb_name(raw_base)
    cache_path = THEME_CACHE_DIR / thumb_name
    primary_url = f"{URL_SPICES_HOME}/uploads/themes/thumbs/{thumb_name}"
    fallback_url = f"{URL_SPICES_HOME}{screenshot}" if screenshot.startswith("/") else screenshot
    return cache_path, primary_url, fallback_url


def _load_theme_thumb_pixbuf(path: Path, width: int = 104, height: int = 64) -> GdkPixbuf.Pixbuf | None:
    try:
        return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, height, False)
    except Exception:
        return None


def _make_theme_thumb_widget(
    entry: dict[str, Any] | None = None,
    local_dir: str | None = None,
) -> Gtk.Widget:
    """Create a 104x64 thumbnail widget for a theme, downloading asynchronously if needed."""
    frame = Gtk.Box()
    frame.set_size_request(104, 64)
    frame.set_valign(Gtk.Align.CENTER)
    frame.get_style_context().add_class("theme-thumb-frame")

    img = Gtk.Image.new_from_icon_name("preferences-desktop-theme-symbolic", Gtk.IconSize.DND)
    img.set_pixel_size(28)
    img.set_halign(Gtk.Align.CENTER)
    img.set_valign(Gtk.Align.CENTER)
    frame.pack_start(img, True, True, 0)

    # 1) Check local theme thumbnail first (e.g., ~/.themes/<uuid>/cinnamon/thumbnail.png)
    if local_dir:
        for rel in ("cinnamon/thumbnail.png", "thumbnail.png", "screenshot.png"):
            cand = Path(local_dir) / rel
            if cand.is_file():
                pb = _load_theme_thumb_pixbuf(cand)
                if pb is not None:
                    img.set_from_pixbuf(pb)
                    return frame

    if not entry:
        return frame

    cache_path, primary_url, fallback_url = _get_theme_thumb_info(entry)
    if cache_path is None:
        return frame

    # 2) Already cached on disk
    if cache_path.is_file():
        pb = _load_theme_thumb_pixbuf(cache_path)
        if pb is not None:
            img.set_from_pixbuf(pb)
            return frame

    # 3) Download asynchronously into ~/.cache/cinnamon/spices/theme/
    key = str(cache_path)
    if key in _THEME_THUMB_INFLIGHT:
        return frame
    _THEME_THUMB_INFLIGHT.add(key)

    def _download_worker() -> None:
        pb_loaded: GdkPixbuf.Pixbuf | None = None
        try:
            THEME_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            data: bytes | None = None
            for url in (primary_url, fallback_url):
                if not url:
                    continue
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "cinnamon-settings-gtk3/1.0"})
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        data = resp.read()
                    if data:
                        break
                except Exception:
                    continue
            if data:
                cache_path.write_bytes(data)
                pb_loaded = _load_theme_thumb_pixbuf(cache_path)
        finally:
            _THEME_THUMB_INFLIGHT.discard(key)

        if pb_loaded is not None:
            def _apply_pb() -> bool:
                if img.get_parent() is not None:
                    img.set_from_pixbuf(pb_loaded)
                return False

            GLib.idle_add(_apply_pb)

    _THEME_THUMB_POOL.submit(_download_worker)
    return frame


def _discover_user_themes() -> dict[str, dict[str, Any]]:
    """Discover user-installed Cinnamon themes in ~/.themes and ~/.local/share/themes."""
    themes: dict[str, dict[str, Any]] = {}
    for base in USER_THEMES_DIRS:
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            has_cinn = (entry / "cinnamon").is_dir()
            has_gtk = (entry / "gtk-3.0").is_dir()
            if not has_cinn and not has_gtk:
                continue
            uuid = entry.name
            meta: dict[str, Any] = {}
            meta_file = entry / "metadata.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    pass
            themes[uuid] = {
                "uuid": uuid,
                "name": meta.get("name") or uuid,
                "description": meta.get("description") or "",
                "path": str(entry),
                "has_cinnamon": has_cinn,
                "has_gtk": has_gtk,
                "writable": os.access(entry, os.W_OK),
                "last-edited": int(meta.get("last-edited") or 0),
            }
    return themes


def _install_spice_theme(uuid: str, catalog_entry: dict[str, Any]) -> None:
    """Download and install a Cinnamon Theme Spice into ~/.themes/<uuid>."""
    rel_file = catalog_entry.get("file", "")
    if not rel_file:
        raise ValueError(f"No download file listed for {uuid}")
    url = URL_SPICES_HOME + rel_file

    req = urllib.request.Request(url, headers={"User-Agent": "cinnamon-settings-gtk3/1.0"})
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / f"{uuid}.zip"
        with urllib.request.urlopen(req, timeout=30) as resp:
            zip_path.write_bytes(resp.read())

        extract_dir = Path(tmpdir) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.infolist():
                zf.extract(member, extract_dir)
                perms = member.external_attr >> 16
                if perms:
                    target = extract_dir / member.filename
                    if target.exists():
                        try:
                            os.chmod(target, perms)
                        except OSError:
                            pass

        src_dir = extract_dir / uuid
        if not src_dir.is_dir():
            # Some theme zips have a single top-level folder with slightly different casing
            subdirs = [p for p in extract_dir.iterdir() if p.is_dir()]
            src_dir = subdirs[0] if len(subdirs) == 1 else extract_dir

        PRIMARY_USER_THEMES_DIR.mkdir(parents=True, exist_ok=True)
        dest_dir = PRIMARY_USER_THEMES_DIR / uuid
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(src_dir, dest_dir)

        meta_path = dest_dir / "metadata.json"
        md: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                md = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                md = {}
        md["last-edited"] = int(
            catalog_entry.get("last_edited")
            or datetime.datetime.now(datetime.timezone.utc).timestamp()
        )
        try:
            meta_path.write_text(json.dumps(md, indent=4), encoding="utf-8")
        except OSError:
            pass


def _uninstall_user_theme(cinn_theme: Gio.Settings | None, uuid: str, theme_path: str) -> None:
    if cinn_theme and cinn_theme.get_string("name") == uuid:
        cinn_theme.set_string("name", "Mint-Y-Dark")
    p = Path(theme_path)
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)


def build_themes_add_remove_section(on_themes_changed=None) -> Gtk.Box:
    """Build the Add/Remove Themes manager for Advanced Theme Settings."""
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    cinn_theme = safe_settings("org.cinnamon.theme")

    state: dict[str, Any] = {
        "installed": _discover_user_themes(),
        "catalog": _load_spice_cache(THEME_CACHE_FILE),
        "busy": set(),
        "catalog_loading": False,
        "catalog_error": "",
    }

    # --- Installed User Themes ---
    inst_group_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    inst_title = Gtk.Label(label="Installed User Themes")
    inst_title.set_xalign(0)
    inst_title.get_style_context().add_class("group-title")
    inst_group_box.pack_start(inst_title, False, False, 0)

    inst_list = Gtk.ListBox()
    inst_list.set_selection_mode(Gtk.SelectionMode.NONE)
    inst_list.get_style_context().add_class("settings-card")
    inst_group_box.pack_start(inst_list, False, False, 0)
    root.pack_start(inst_group_box, False, False, 0)

    # --- Download Desktop Themes (Cinnamon Spices) ---
    dl_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    dl_title = Gtk.Label(label="Download Desktop Themes")
    dl_title.set_xalign(0)
    dl_title.set_valign(Gtk.Align.CENTER)
    dl_title.get_style_context().add_class("group-title")
    dl_title.set_margin_bottom(0)
    dl_header.pack_start(dl_title, True, True, 0)

    refresh_btn = Gtk.Button()
    refresh_btn.get_style_context().add_class("group-header-btn")
    refresh_btn.set_tooltip_text("Refresh online Cinnamon Spices themes catalog")
    rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    rbox.pack_start(
        Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU),
        False,
        False,
        0,
    )
    rbox.pack_start(Gtk.Label(label="Refresh"), False, False, 0)
    refresh_btn.add(rbox)
    dl_header.pack_end(refresh_btn, False, False, 0)

    dl_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    dl_section.pack_start(dl_header, False, False, 0)

    dl_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    dl_search = Gtk.SearchEntry()
    dl_search.set_placeholder_text("Search Cinnamon Spices themes…")
    dl_controls.pack_start(dl_search, True, True, 0)

    dl_sort = Gtk.ComboBoxText()
    dl_sort.append("score", "Most Popular")
    dl_sort.append("name", "Name (A–Z)")
    dl_sort.append("date", "Recently Updated")
    dl_sort.set_active_id("score")
    dl_controls.pack_end(dl_sort, False, False, 0)
    dl_section.pack_start(dl_controls, False, False, 0)

    dl_status_lbl = Gtk.Label()
    dl_status_lbl.set_xalign(0)
    dl_status_lbl.get_style_context().add_class("group-description")
    dl_section.pack_start(dl_status_lbl, False, False, 0)

    dl_list = Gtk.ListBox()
    dl_list.set_selection_mode(Gtk.SelectionMode.NONE)
    dl_list.get_style_context().add_class("settings-card")
    dl_section.pack_start(dl_list, False, False, 0)
    root.pack_start(dl_section, False, False, 0)

    def _has_update(uuid: str) -> bool:
        inst = state["installed"].get(uuid)
        cat = state["catalog"].get(uuid)
        if not inst or not cat:
            return False
        try:
            return int(inst.get("last-edited") or 0) < int(cat.get("last_edited") or 0)
        except (TypeError, ValueError):
            return False

    def _start_install(uuid: str) -> None:
        entry = state["catalog"].get(uuid)
        if not entry or uuid in state["busy"]:
            return
        state["busy"].add(uuid)
        _rebuild_installed()
        _rebuild_download()

        def worker() -> None:
            err = ""
            try:
                _install_spice_theme(uuid, entry)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["busy"].discard(uuid)
                state["installed"] = _discover_user_themes()
                if err:
                    state["catalog_error"] = f"Install failed for {uuid}: {err}"
                else:
                    state["catalog_error"] = ""
                    if on_themes_changed is not None:
                        on_themes_changed()
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _do_uninstall(uuid: str, path: str) -> None:
        _uninstall_user_theme(cinn_theme, uuid, path)
        state["installed"] = _discover_user_themes()
        if on_themes_changed is not None:
            on_themes_changed()
        _rebuild_installed()
        _rebuild_download()

    def _refresh_catalog() -> None:
        if state["catalog_loading"]:
            return
        state["catalog_loading"] = True
        state["catalog_error"] = ""
        refresh_btn.set_sensitive(False)
        _rebuild_download()

        def worker() -> None:
            err = ""
            data: dict[str, dict[str, Any]] | None = None
            try:
                data = _fetch_spice_catalog("theme", THEME_CACHE_DIR, THEME_CACHE_FILE)
            except Exception as exc:
                err = str(exc)

            def finish() -> bool:
                state["catalog_loading"] = False
                refresh_btn.set_sensitive(True)
                if data is not None:
                    state["catalog"] = data
                    state["catalog_error"] = ""
                else:
                    state["catalog_error"] = f"Could not reach Cinnamon Spices: {err}"
                _rebuild_installed()
                _rebuild_download()
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _rebuild_installed() -> None:
        for child in inst_list.get_children():
            inst_list.remove(child)

        active_name = cinn_theme.get_string("name") if cinn_theme else ""
        items = sorted(state["installed"].values(), key=lambda t: t["name"].lower())

        if not items:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(
                label="No user themes installed in ~/.themes yet. Install one below."
            )
            lbl.set_xalign(0)
            lbl.set_line_wrap(True)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            inst_list.add(empty_row)
            inst_list.show_all()
            return

        for th in items:
            uuid = th["uuid"]
            is_active = active_name == uuid

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            thumb = _make_theme_thumb_widget(
                entry=state["catalog"].get(uuid),
                local_dir=th["path"],
            )
            hbox.pack_start(thumb, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=th["name"])
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            parts = []
            if th["has_cinnamon"]:
                parts.append("Desktop")
            if th["has_gtk"]:
                parts.append("GTK")
            if parts:
                b = Gtk.Label(label=" + ".join(parts))
                b.get_style_context().add_class("spice-badge")
                title_row.pack_start(b, False, False, 0)

            if is_active:
                act_b = Gtk.Label(label="Active")
                act_b.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(act_b, False, False, 0)

            if _has_update(uuid):
                upd_b = Gtk.Label(label="Update")
                upd_b.get_style_context().add_class("spice-badge-update")
                title_row.pack_start(upd_b, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if th["description"]:
                desc_lbl = Gtk.Label(label=th["description"])
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            ctrl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ctrl_box.set_valign(Gtk.Align.CENTER)

            cat_entry = state["catalog"].get(uuid)
            spices_id = cat_entry.get("spices-id") if cat_entry else None
            if spices_id:
                info_btn = Gtk.Button()
                info_btn.set_tooltip_text("More info (open Cinnamon Spices webpage)")
                info_btn.get_style_context().add_class("spice-icon-btn")
                info_btn.add(Gtk.Image.new_from_icon_name("dialog-information-symbolic", Gtk.IconSize.MENU))
                info_btn.connect("clicked", lambda _b, sid=spices_id: _open_spice_webpage("theme", sid))
                ctrl_box.pack_start(info_btn, False, False, 0)

            if th["has_cinnamon"] and cinn_theme and not is_active:
                apply_btn = Gtk.Button(label="Apply")
                apply_btn.get_style_context().add_class("pill-button")
                apply_btn.connect("clicked", lambda _b, u=uuid: cinn_theme.set_string("name", u))
                ctrl_box.pack_start(apply_btn, False, False, 0)

            if _has_update(uuid):
                upd_btn = Gtk.Button(label="Updating…" if uuid in state["busy"] else "Update")
                upd_btn.get_style_context().add_class("pill-button")
                upd_btn.set_sensitive(uuid not in state["busy"])
                upd_btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
                ctrl_box.pack_start(upd_btn, False, False, 0)

            if th["writable"]:
                rm_btn = Gtk.Button()
                rm_btn.set_tooltip_text("Remove theme")
                rm_btn.get_style_context().add_class("destructive-icon-btn")
                rm_btn.add(Gtk.Image.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.MENU))
                rm_btn.connect("clicked", lambda _b, u=uuid, p=th["path"]: _do_uninstall(u, p))
                ctrl_box.pack_start(rm_btn, False, False, 0)

            hbox.pack_end(ctrl_box, False, False, 0)
            row.add(hbox)
            inst_list.add(row)

        inst_list.show_all()

    def _rebuild_download() -> None:
        for child in dl_list.get_children():
            dl_list.remove(child)

        if state["catalog_loading"]:
            dl_status_lbl.set_text("Fetching Cinnamon Spices themes catalog…")
        elif state["catalog_error"]:
            dl_status_lbl.set_text(state["catalog_error"])
        elif not state["catalog"]:
            dl_status_lbl.set_text("Click Refresh to browse desktop themes from Cinnamon Spices.")
        else:
            dl_status_lbl.set_text(f"{len(state['catalog'])} themes available on Cinnamon Spices")

        if not state["catalog"]:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            msg = "Loading catalog…" if state["catalog_loading"] else "No cached catalog yet. Click Refresh above."
            lbl = Gtk.Label(label=msg)
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)
            dl_list.show_all()
            return

        query = dl_search.get_text().strip().lower()
        sort_mode = dl_sort.get_active_id() or "score"

        entries = list(state["catalog"].items())
        if query:
            entries = [
                (u, e)
                for u, e in entries
                if query in str(e.get("name", "")).lower()
                or query in str(e.get("description", "")).lower()
                or query in str(e.get("author_user", "")).lower()
                or query in u.lower()
            ]

        if sort_mode == "name":
            entries.sort(key=lambda pair: str(pair[1].get("name", pair[0])).lower())
        elif sort_mode == "date":
            entries.sort(key=lambda pair: int(pair[1].get("last_edited") or 0), reverse=True)
        else:
            entries.sort(key=lambda pair: int(pair[1].get("score") or 0), reverse=True)

        for uuid, entry in entries[:60]:
            name = entry.get("name") or uuid
            desc = entry.get("description") or ""
            author = entry.get("author_user") or ""
            score = int(entry.get("score") or 0)
            is_inst = uuid in state["installed"]
            needs_upd = _has_update(uuid)
            is_busy = uuid in state["busy"]

            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            hbox.set_valign(Gtk.Align.CENTER)

            thumb = _make_theme_thumb_widget(entry=entry)
            hbox.pack_start(thumb, False, False, 0)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_valign(Gtk.Align.CENTER)

            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = Gtk.Label(label=name)
            title_lbl.set_xalign(0)
            title_lbl.set_line_wrap(True)
            title_lbl.get_style_context().add_class("row-title")
            title_row.pack_start(title_lbl, False, False, 0)

            meta_parts = []
            if author:
                meta_parts.append(f"by {author}")
            if score:
                meta_parts.append(f"★ {score}")
            if meta_parts:
                meta_lbl = Gtk.Label(label="  ·  ".join(meta_parts))
                meta_lbl.get_style_context().add_class("spice-meta")
                title_row.pack_start(meta_lbl, False, False, 0)

            text_box.pack_start(title_row, False, False, 0)

            if desc:
                desc_lbl = Gtk.Label(label=desc)
                desc_lbl.set_xalign(0)
                desc_lbl.set_line_wrap(True)
                desc_lbl.get_style_context().add_class("row-subtitle")
                text_box.pack_start(desc_lbl, False, False, 0)

            hbox.pack_start(text_box, True, True, 0)

            ctrl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ctrl_box.set_valign(Gtk.Align.CENTER)

            spices_id = entry.get("spices-id")
            if spices_id:
                info_btn = Gtk.Button()
                info_btn.set_tooltip_text("More info (open Cinnamon Spices webpage)")
                info_btn.get_style_context().add_class("spice-icon-btn")
                info_btn.add(Gtk.Image.new_from_icon_name("dialog-information-symbolic", Gtk.IconSize.MENU))
                info_btn.connect("clicked", lambda _b, sid=spices_id: _open_spice_webpage("theme", sid))
                ctrl_box.pack_start(info_btn, False, False, 0)

            if is_busy:
                btn = Gtk.Button(label="Installing…")
                btn.set_sensitive(False)
            elif is_inst and needs_upd:
                btn = Gtk.Button(label="Update")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))
            elif is_inst:
                btn = Gtk.Button(label="Installed ✓")
                btn.set_sensitive(False)
            else:
                btn = Gtk.Button(label="Install")
                btn.connect("clicked", lambda _b, u=uuid: _start_install(u))

            btn.set_valign(Gtk.Align.CENTER)
            btn.get_style_context().add_class("pill-button")
            ctrl_box.pack_start(btn, False, False, 0)
            hbox.pack_end(ctrl_box, False, False, 0)

            row.add(hbox)
            dl_list.add(row)

        if not entries:
            empty_row = Gtk.ListBoxRow()
            empty_row.set_activatable(False)
            lbl = Gtk.Label(label="No themes match your search.")
            lbl.get_style_context().add_class("row-subtitle")
            empty_row.add(lbl)
            dl_list.add(empty_row)

        dl_list.show_all()

    refresh_btn.connect("clicked", lambda _b: _refresh_catalog())
    dl_search.connect("search-changed", lambda _e: _rebuild_download())
    dl_sort.connect("changed", lambda _c: _rebuild_download())
    if cinn_theme:
        cinn_theme.connect("changed::name", lambda *_a: _rebuild_installed())

    root.ensure_catalog = lambda: _refresh_catalog() if not state["catalog"] and not state["catalog_loading"] else None  # type: ignore[attr-defined]

    _rebuild_installed()
    _rebuild_download()
    return root


def build_spices_page() -> SettingsPage:
    page = SettingsPage(
        "Spices",
        "Manage Nemo actions, panel applets, desktop desklets, and Cinnamon extensions.",
    )

    # Top category switcher (Actions / Applets / Desklets / Extensions)
    cat_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    cat_bar.set_halign(Gtk.Align.START)

    cat_stack = Gtk.Stack()
    cat_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    cat_stack.set_transition_duration(140)

    categories = [
        ("actions", "Actions", _build_actions_section()),
        ("applets", "Applets", _build_applets_section()),
        ("desklets", "Desklets", _build_desklets_section()),
        ("extensions", "Extensions", _build_extensions_section()),
    ]

    first_cat_btn: Gtk.RadioButton | None = None
    for cat_id, label, widget in categories:
        cat_stack.add_named(widget, cat_id)
        btn = Gtk.RadioButton.new_with_label_from_widget(first_cat_btn, label)
        btn.set_mode(False)
        btn.get_style_context().add_class("family-pill-btn")
        if first_cat_btn is None:
            first_cat_btn = btn
        btn.connect(
            "toggled",
            lambda b, cid=cat_id: cat_stack.set_visible_child_name(cid) if b.get_active() else None,
        )
        cat_bar.pack_start(btn, False, False, 0)

    page.add_group(cat_bar)
    page.add_group(cat_stack)
    return page
