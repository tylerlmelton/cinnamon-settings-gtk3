Name:           cinnamon-settings-modern
Version:        1.4.1
Release:        1%{?dist}
Summary:        Modern GTK3 System Settings for Cinnamon

License:        GPL-3.0-or-later
URL:            https://github.com/tylerlmelton/cinnamon-settings-gtk3
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel

Requires:       cinnamon
Requires:       python3
Requires:       python3-gobject
Requires:       gtk3
Requires:       gdk-pixbuf2
Requires:       python3-cairo
Requires:       python3-pillow

%description
A modern, card-based GTK3 System Settings replacement for Cinnamon with
native Appearance (including Global Themes), Preferences (including
Windows 11 / Classic Taskbar Alignment), Windows & Workspaces, Hardware,
Spices, Flatpak Permissions, Accessibility, Privacy, Date & Time,
Administration, and System Information.

Cleanly replaces /usr/bin/cinnamon-settings via a post-install and
cinnamon-upgrade trigger while remaining upgrade-safe and fully reversible
on uninstall.

%prep
%autosetup

%build
# Pure Python application; bytecode is compiled automatically by RPM

%install
install -d %{buildroot}%{_datadir}/%{name}
install -d %{buildroot}%{_bindir}
install -d %{buildroot}%{_datadir}/applications

install -m 0644 main.py \
                pages.py \
                widgets.py \
                spices.py \
                flatpak_permissions.py \
                style.css \
                %{buildroot}%{_datadir}/%{name}/

cat > %{buildroot}%{_bindir}/%{name} <<'EOF'
#!/usr/bin/env bash
exec python3 /usr/share/cinnamon-settings-modern/main.py "$@"
EOF
chmod 0755 %{buildroot}%{_bindir}/%{name}

cat > %{buildroot}%{_datadir}/applications/cinnamon-settings-flatpak.desktop <<'EOF'
[Desktop Entry]
Name=Flatpak Permissions
Comment=Manage Flatpak application sandbox permissions and overrides
Exec=cinnamon-settings flatpak
Icon=security-medium-symbolic
Terminal=false
Type=Application
Categories=Settings;System;
OnlyShowIn=X-Cinnamon;
Keywords=Flatpak;Flatseal;Permissions;Sandbox;Overrides;Portals;
EOF
chmod 0644 %{buildroot}%{_datadir}/applications/cinnamon-settings-flatpak.desktop

%post
# Divert /usr/bin/cinnamon-settings -> symlink to cinnamon-settings-modern
if [ -e /usr/bin/cinnamon-settings ] && [ ! -L /usr/bin/cinnamon-settings ]; then
    mv -f /usr/bin/cinnamon-settings /usr/bin/cinnamon-settings.orig
fi
ln -sfn /usr/bin/%{name} /usr/bin/cinnamon-settings

# Hide redundant legacy cinnamon-settings-*.desktop sub-module entries
DIVERT_DIR="/usr/share/%{name}/diverted-desktops"
mkdir -p "$DIVERT_DIR"
for f in /usr/share/applications/cinnamon-settings-*.desktop; do
    [ -e "$f" ] || continue
    base="$(basename "$f")"
    case "$base" in
        cinnamon-settings-users.desktop|cinnamon-settings-flatpak.desktop)
            continue
            ;;
    esac
    mv -f "$f" "$DIVERT_DIR/$base"
done
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi

%triggerin -- cinnamon
# Re-apply drop-in replacement whenever Fedora upgrades the cinnamon package
if [ -e /usr/bin/cinnamon-settings ] && [ ! -L /usr/bin/cinnamon-settings ]; then
    mv -f /usr/bin/cinnamon-settings /usr/bin/cinnamon-settings.orig
fi
ln -sfn /usr/bin/%{name} /usr/bin/cinnamon-settings

DIVERT_DIR="/usr/share/%{name}/diverted-desktops"
mkdir -p "$DIVERT_DIR"
for f in /usr/share/applications/cinnamon-settings-*.desktop; do
    [ -e "$f" ] || continue
    base="$(basename "$f")"
    case "$base" in
        cinnamon-settings-users.desktop|cinnamon-settings-flatpak.desktop)
            continue
            ;;
    esac
    mv -f "$f" "$DIVERT_DIR/$base"
done
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi

%postun
if [ "$1" -eq 0 ]; then
    # Full uninstall: restore original cinnamon-settings and legacy .desktop files
    if [ -L /usr/bin/cinnamon-settings ]; then
        rm -f /usr/bin/cinnamon-settings
    fi
    if [ -e /usr/bin/cinnamon-settings.orig ]; then
        mv -f /usr/bin/cinnamon-settings.orig /usr/bin/cinnamon-settings
    fi

    DIVERT_DIR="/usr/share/%{name}/diverted-desktops"
    if [ -d "$DIVERT_DIR" ]; then
        for f in "$DIVERT_DIR"/cinnamon-settings-*.desktop; do
            [ -e "$f" ] || continue
            base="$(basename "$f")"
            mv -f "$f" "/usr/share/applications/$base"
        done
        rmdir --ignore-fail-on-non-empty "$DIVERT_DIR" 2>/dev/null || true
    fi

    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
    fi
fi

%files
%license README.md
%doc README.md CHANGELOG.md
%{_bindir}/%{name}
%{_datadir}/%{name}/
%{_datadir}/applications/cinnamon-settings-flatpak.desktop

%changelog
* Sat Jan 02 2027 Tyler Melton <tylerlmelton@users.noreply.github.com> - 1.4.1-1
- Display: Add Night Light Color Temperature slider and Always On toggle
- Display: Fix Scaling and Fractional Scaling Controls via Muffin DisplayConfig and experimental-features
- Display: Fix Refresh Rate consistency and persistence via Muffin DisplayConfig

* Fri Jan 01 2027 Tyler Melton <tylerlmelton@users.noreply.github.com> - 1.4.0-1
- Add Frosted Glass (CinnaFrost) toggle and settings launcher to Appearance page
- Add Edit button and dialog for existing autostart entries in Startup Apps

* Fri Jan 01 2027 Tyler Melton <tylerlmelton@users.noreply.github.com> - 1.3.1-1
- Fix multi-versioned Spices (e.g. RoundedCorners@klangman) missing Configure button

* Wed Dec 31 2026 Tyler Melton <tylerlmelton@users.noreply.github.com> - 1.3.0-1
- Initial Fedora COPR RPM package (v1.3.0) with drop-in cinnamon-settings trigger
