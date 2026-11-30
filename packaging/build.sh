#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${REPO_ROOT}/dist"
BUILD_DIR="${REPO_ROOT}/build"
APP_NAME="mono75-control"
PKG_NAME="mono75-v1-linux"
RAW_VERSION="${1:-${VERSION:-1.0.0}}"
VERSION="${RAW_VERSION#v}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "==> Building ${PKG_NAME} v${VERSION} (Linux x86_64)..."

rm -rf "${DIST_DIR}/${APP_NAME}" "${DIST_DIR}/${PKG_NAME}" "${DIST_DIR}/${PKG_NAME}-x86_64.tar.gz"
mkdir -p "${DIST_DIR}"

"${PYTHON_BIN}" -m PyInstaller \
    --noconfirm \
    --clean \
    --onedir \
    --windowed \
    --name "${APP_NAME}" \
    --distpath "${DIST_DIR}" \
    --workpath "${BUILD_DIR}/pyinstaller" \
    --specpath "${BUILD_DIR}" \
    --add-data "${REPO_ROOT}/vortex-mono75.svg:." \
    --hidden-import PySide6.QtSvg \
    --hidden-import PySide6.QtNetwork \
    --hidden-import PySide6.QtDBus \
    --hidden-import PySide6.QtXml \
    --hidden-import psutil \
    --hidden-import hid \
    --exclude-module PySide6.QtWebEngine \
    --exclude-module PySide6.QtWebEngineCore \
    --exclude-module PySide6.QtWebEngineWidgets \
    --exclude-module PySide6.QtQml \
    --exclude-module PySide6.QtQuick \
    --exclude-module PySide6.QtQuickWidgets \
    --exclude-module PySide6.Qt3DCore \
    --exclude-module PySide6.Qt3DRender \
    --exclude-module PySide6.QtMultimedia \
    --exclude-module PySide6.QtMultimediaWidgets \
    --exclude-module PySide6.QtSql \
    --exclude-module PySide6.QtTest \
    --exclude-module PySide6.QtCharts \
    --exclude-module PySide6.QtBluetooth \
    --exclude-module PySide6.QtPositioning \
    --exclude-module PySide6.QtSensors \
    --exclude-module PySide6.QtSerialPort \
    --exclude-module PySide6.QtVirtualKeyboard \
    --exclude-module tkinter \
    "${REPO_ROOT}/vortex_gui.py"

# Keep a copy of the SVG icon directly beside the executable as well
cp -f "${REPO_ROOT}/vortex-mono75.svg" "${DIST_DIR}/${APP_NAME}/vortex-mono75.svg"

# Assemble portable tarball staging directory
PORTABLE_DIR="${DIST_DIR}/${PKG_NAME}"
mkdir -p "${PORTABLE_DIR}"
cp -a "${DIST_DIR}/${APP_NAME}/." "${PORTABLE_DIR}/"
cp -f "${REPO_ROOT}/99-vortex-mono75.rules" "${PORTABLE_DIR}/99-vortex-mono75.rules"
cp -f "${REPO_ROOT}/packaging/vortex-mono75.desktop" "${PORTABLE_DIR}/vortex-mono75.desktop"
cp -f "${REPO_ROOT}/vortex-mono75.svg" "${PORTABLE_DIR}/vortex-mono75.svg"
cp -f "${REPO_ROOT}/LICENSE" "${PORTABLE_DIR}/LICENSE"

cat > "${PORTABLE_DIR}/install.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="/opt/mono75-v1-linux"
BIN_LINK="/usr/bin/mono75-control"
DESKTOP_DST="/usr/share/applications/vortex-mono75.desktop"
ICON_DST="/usr/share/icons/hicolor/scalable/apps/vortex-mono75.svg"
UDEV_DST="/etc/udev/rules.d/99-vortex-mono75.rules"

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
    SUDO="sudo"
fi

echo "==> Installing VortexSeries Mono 75 v1 Control Center to ${INSTALL_DIR}..."
$SUDO rm -rf "${INSTALL_DIR}"
$SUDO mkdir -p "${INSTALL_DIR}"
$SUDO cp -a "${SRC_DIR}/mono75-control" "${SRC_DIR}/_internal" "${SRC_DIR}/vortex-mono75.svg" "${INSTALL_DIR}/"
$SUDO ln -sf "${INSTALL_DIR}/mono75-control" "${BIN_LINK}"

$SUDO install -Dm644 "${SRC_DIR}/vortex-mono75.desktop" "${DESKTOP_DST}"
$SUDO install -Dm644 "${SRC_DIR}/vortex-mono75.svg" "${ICON_DST}"
$SUDO install -Dm644 "${SRC_DIR}/99-vortex-mono75.rules" "${UDEV_DST}"

if command -v udevadm >/dev/null 2>&1; then
    $SUDO udevadm control --reload-rules || true
    $SUDO udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=input || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    $SUDO update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    $SUDO gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi

echo "Done! Launch 'VortexSeries Mono 75 v1' from your application menu or run: mono75-control"
EOF
chmod 755 "${PORTABLE_DIR}/install.sh"

# Create portable .tar.gz archive
TARBALL="${DIST_DIR}/${PKG_NAME}-x86_64.tar.gz"
tar -C "${DIST_DIR}" -czf "${TARBALL}" "${PKG_NAME}"
rm -rf "${PORTABLE_DIR}"

echo "==> Build complete:"
echo "    Bundle:   ${DIST_DIR}/${APP_NAME}/"
echo "    Portable: ${TARBALL}"
