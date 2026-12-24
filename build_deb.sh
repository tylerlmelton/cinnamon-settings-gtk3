#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
PKG_NAME="cinnamon-settings-modern"
VERSION="1.1.0"
BUILD_ROOT="$PROJECT_DIR/build/deb/${PKG_NAME}_${VERSION}_all"
DIST_DIR="$PROJECT_DIR/dist"
OUT_DEB="$DIST_DIR/${PKG_NAME}_${VERSION}_all.deb"

rm -rf "$BUILD_ROOT"
mkdir -p \
  "$BUILD_ROOT/DEBIAN" \
  "$BUILD_ROOT/usr/bin" \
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

# Wrapper script installed at /usr/bin/cinnamon-settings
cat > "$BUILD_ROOT/usr/bin/cinnamon-settings" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "--classic" ]; then
    shift
    exec /usr/bin/cinnamon-settings.orig "$@"
fi
exec python3 /usr/share/cinnamon-settings-modern/main.py "$@"
EOF
chmod 755 "$BUILD_ROOT/usr/bin/cinnamon-settings"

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
 Uses dpkg-divert to safely replace /usr/bin/cinnamon-settings while preserving
 the original at /usr/bin/cinnamon-settings.orig (run with --classic to open).
EOF

# DEBIAN/preinst: divert /usr/bin/cinnamon-settings safely
cat > "$BUILD_ROOT/DEBIAN/preinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "install" ] || [ "$1" = "upgrade" ]; then
    dpkg-divert --package cinnamon-settings-modern --add --rename \
        --divert /usr/bin/cinnamon-settings.orig /usr/bin/cinnamon-settings
fi
EOF
chmod 755 "$BUILD_ROOT/DEBIAN/preinst"

# DEBIAN/postrm: restore original /usr/bin/cinnamon-settings on remove/purge
cat > "$BUILD_ROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "remove" ] || [ "$1" = "purge" ] || [ "$1" = "abort-install" ] || [ "$1" = "disappear" ]; then
    dpkg-divert --package cinnamon-settings-modern --remove --rename \
        --divert /usr/bin/cinnamon-settings.orig /usr/bin/cinnamon-settings
fi
EOF
chmod 755 "$BUILD_ROOT/DEBIAN" "$BUILD_ROOT/DEBIAN/preinst" "$BUILD_ROOT/DEBIAN/postrm"

dpkg-deb --build --root-owner-group "$BUILD_ROOT" "$OUT_DEB"
echo "Built: $OUT_DEB"
