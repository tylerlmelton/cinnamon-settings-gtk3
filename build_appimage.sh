#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPDIR="$PROJECT_DIR/build/AppDir"
DIST_DIR="$PROJECT_DIR/dist"
VERSION="1.2.0"
OUT_APPIMAGE="$DIST_DIR/CinnamonSettings-GTK3-${VERSION}-x86_64.AppImage"
TOOL="/tmp/appimagetool-x86_64.AppImage"

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/share/cinnamon-settings-gtk3" "$DIST_DIR"

# Copy application files and pre-compile bytecode so read-only AppImage launches faster
cp "$PROJECT_DIR/main.py" \
   "$PROJECT_DIR/pages.py" \
   "$PROJECT_DIR/widgets.py" \
   "$PROJECT_DIR/spices.py" \
   "$PROJECT_DIR/flatpak_permissions.py" \
   "$PROJECT_DIR/style.css" \
   "$APPDIR/usr/share/cinnamon-settings-gtk3/"
python3 -m compileall -q "$APPDIR/usr/share/cinnamon-settings-gtk3"

# Create AppRun
cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
HERE="$(dirname "$(readlink -f "$0")")"
exec python3 "$HERE/usr/share/cinnamon-settings-gtk3/main.py" "$@"
EOF
chmod +x "$APPDIR/AppRun"

# Create .desktop file
cat > "$APPDIR/cinnamon-settings-gtk3.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=System Settings (Modern GTK3)
Comment=Modern GTK3 System Settings for Cinnamon
Exec=AppRun
Icon=cinnamon-settings-gtk3
Categories=Settings;DesktopSettings;GTK;
Terminal=false
EOF

# Create a crisp 256x256 PNG icon using cairo
python3 - "$APPDIR/cinnamon-settings-gtk3.png" <<'PYEOF'
import math, sys, cairo
out = sys.argv[1]
s = cairo.ImageSurface(cairo.FORMAT_ARGB32, 256, 256)
cr = cairo.Context(s)
# Rounded teal background
r, w, h = 56, 256, 256
cr.new_sub_path()
cr.arc(w - r, r, r, -math.pi / 2, 0)
cr.arc(w - r, h - r, r, 0, math.pi / 2)
cr.arc(r, h - r, r, math.pi / 2, math.pi)
cr.arc(r, r, r, math.pi, 3 * math.pi / 2)
cr.close_path()
cr.set_source_rgb(0.098, 0.612, 0.659)
cr.fill()
# White gear ring + center dot
cr.set_source_rgb(1, 1, 1)
cr.set_line_width(22)
cr.arc(128, 128, 64, 0, 2 * math.pi)
cr.stroke()
cr.arc(128, 128, 22, 0, 2 * math.pi)
cr.fill()
s.write_to_png(out)
PYEOF

# Build the AppImage
if [ ! -x "$TOOL" ]; then
  echo "appimagetool not found at $TOOL" >&2
  exit 1
fi

RUNTIME="/tmp/runtime-x86_64"
ARCH=x86_64 "$TOOL" --appimage-extract-and-run --runtime-file "$RUNTIME" "$APPDIR" "$OUT_APPIMAGE"
chmod +x "$OUT_APPIMAGE"
echo "Built: $OUT_APPIMAGE"
