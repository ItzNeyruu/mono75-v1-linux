#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="$(command -v python3)"
APP_ID="vortex-mono75"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS_DIR="$DATA_HOME/applications"
ICONS_DIR="$DATA_HOME/icons/hicolor/scalable/apps"

mkdir -p "$APPS_DIR" "$ICONS_DIR"

# Install vector SVG icon
cp -f "$SCRIPT_DIR/${APP_ID}.svg" "$ICONS_DIR/${APP_ID}.svg"

# Generate and install .desktop launcher pointing to this checkout
cat > "$APPS_DIR/${APP_ID}.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=VortexSeries Mono 75 v1
GenericName=Keyboard Control Center
Comment=Control Center for VortexSeries Mono 75 v1 mechanical keyboard
Exec=${PYTHON_BIN} ${SCRIPT_DIR}/vortex_gui.py
Path=${SCRIPT_DIR}
Icon=${APP_ID}
Terminal=false
Categories=Utility;HardwareSettings;Settings;
Keywords=keyboard;vortex;mono75;backlight;hid;macros;keybinds;
StartupWMClass=${APP_ID}
StartupNotify=false
EOF
chmod 755 "$APPS_DIR/${APP_ID}.desktop"

# Refresh desktop & icon caches if available
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "Installed desktop launcher: $APPS_DIR/${APP_ID}.desktop"
echo "Installed icon:             $ICONS_DIR/${APP_ID}.svg"
