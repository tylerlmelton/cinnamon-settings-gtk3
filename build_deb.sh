#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
PKG_NAME="cinnamon-settings-modern"
VERSION="1.2.0"
BUILD_ROOT="$PROJECT_DIR/build/deb/${PKG_NAME}_${VERSION}_all"
DIST_DIR="$PROJECT_DIR/dist"
OUT_DEB="$DIST_DIR/${PKG_NAME}_${VERSION}_all.deb"

rm -rf "$BUILD_ROOT"
mkdir -p \
  "$BUILD_ROOT/DEBIAN" \
  "$BUILD_ROOT/usr/bin" \
  "$BUILD_ROOT/usr/share/applications" \
  "$BUILD_ROOT/usr/share/$PKG_NAME" \
  "$DIST_DIR"

# Copy application files & pre-compile Python bytecode
cp "$PROJECT_DIR/main.py" \
   "$PROJECT_DIR/pages.py" \
   "$PROJECT_DIR/widgets.py" \
   "$PROJECT_DIR/spices.py" \
   "$PROJECT_DIR/flatpak_permissions.py" \
   "$PROJECT_DIR/style.css" \
   "$BUILD_ROOT/usr/share/$PKG_NAME/"
python3 -m compileall -q "$BUILD_ROOT/usr/share/$PKG_NAME"

# Wrapper script installed at /usr/bin/cinnamon-settings (no --classic fallback)
cat > "$BUILD_ROOT/usr/bin/cinnamon-settings" <<'EOF'
#!/usr/bin/env bash
exec python3 /usr/share/cinnamon-settings-modern/main.py "$@"
EOF
chmod 755 "$BUILD_ROOT/usr/bin/cinnamon-settings"

# Dedicated menu shortcut for Flatpak Permissions
cat > "$BUILD_ROOT/usr/share/applications/cinnamon-settings-flatpak.desktop" <<'EOF'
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
chmod 644 "$BUILD_ROOT/usr/share/applications/cinnamon-settings-flatpak.desktop"

# DEBIAN/control
cat > "$BUILD_ROOT/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: x11
Priority: optional
Architecture: all
Depends: python3, python3-gi, gir1.2-gtk-3.0, gir1.2-gdkpixbuf-2.0, python3-cairo, python3-pil
Maintainer: Tyler Melton <tyler@localhost>
Description: Modern GTK3 System Settings for Cinnamon
 A modern, card-based GTK3 System Settings replacement for Cinnamon with
 native Appearance, Preferences, Windows & Workspaces, Hardware, Spices,
 Flatpak Permissions, Accessibility, Privacy, Date & Time, Administration,
 and System Information.
 .
 Uses dpkg-divert to cleanly replace /usr/bin/cinnamon-settings and hide
 redundant legacy sub-module menu entries while remaining upgrade-safe and
 fully reversible on uninstall.
EOF

# DEBIAN/preinst: divert /usr/bin/cinnamon-settings and legacy sub-module .desktop files
cat > "$BUILD_ROOT/DEBIAN/preinst" <<'EOF'
#!/bin/sh
set -e
DIVERT_DIR="/usr/share/cinnamon-settings-modern/diverted-desktops"
if [ "$1" = "install" ] || [ "$1" = "upgrade" ]; then
    dpkg-divert --package cinnamon-settings-modern --add --rename \
        --divert /usr/bin/cinnamon-settings.orig /usr/bin/cinnamon-settings

    mkdir -p "$DIVERT_DIR"
    for f in /usr/share/applications/cinnamon-settings-*.desktop; do
        [ -e "$f" ] || continue
        base="$(basename "$f")"
        case "$base" in
            cinnamon-settings-users.desktop|cinnamon-settings-flatpak.desktop)
                continue
                ;;
        esac
        dpkg-divert --package cinnamon-settings-modern --add --rename \
            --divert "$DIVERT_DIR/$base" "$f"
    done
fi
EOF
chmod 755 "$BUILD_ROOT/DEBIAN/preinst"

# DEBIAN/postinst: refresh desktop entry cache
cat > "$BUILD_ROOT/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
    fi
fi
EOF
chmod 755 "$BUILD_ROOT/DEBIAN/postinst"

# DEBIAN/postrm: restore original /usr/bin/cinnamon-settings and diverted .desktop files
cat > "$BUILD_ROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
DIVERT_DIR="/usr/share/cinnamon-settings-modern/diverted-desktops"
if [ "$1" = "remove" ] || [ "$1" = "purge" ] || [ "$1" = "abort-install" ] || [ "$1" = "disappear" ]; then
    dpkg-divert --package cinnamon-settings-modern --remove --rename \
        --divert /usr/bin/cinnamon-settings.orig /usr/bin/cinnamon-settings

    if [ -d "$DIVERT_DIR" ]; then
        for f in "$DIVERT_DIR"/cinnamon-settings-*.desktop; do
            [ -e "$f" ] || continue
            base="$(basename "$f")"
            dpkg-divert --package cinnamon-settings-modern --remove --rename \
                --divert "$DIVERT_DIR/$base" "/usr/share/applications/$base"
        done
        rmdir --ignore-fail-on-non-empty "$DIVERT_DIR" 2>/dev/null || true
    fi

    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
    fi
fi
EOF
chmod 755 "$BUILD_ROOT/DEBIAN" "$BUILD_ROOT/DEBIAN/preinst" "$BUILD_ROOT/DEBIAN/postinst" "$BUILD_ROOT/DEBIAN/postrm"

dpkg-deb --build --root-owner-group "$BUILD_ROOT" "$OUT_DEB"
echo "Built: $OUT_DEB"
