#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${REPO_ROOT}/dist"
BUILD_DIR="${REPO_ROOT}/build"
APPDIR="${BUILD_DIR}/AppDir"
TOOLS_DIR="${BUILD_DIR}/tools"
OUT_DIR="${OUT_DIR:-${REPO_ROOT}/release-artifacts}"
APP_NAME="mono75-control"
RAW_VERSION="${1:-${VERSION:-1.0.1}}"
VERSION="${RAW_VERSION#v}"
OUTPUT_APPIMAGE="${OUT_DIR}/Mono75-v1-Linux-x86_64.AppImage"
PYTHON_BIN="${PYTHON_BIN:-python3}"

APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64"

# Ensure the PyInstaller standalone bundle exists
if [ ! -x "${DIST_DIR}/${APP_NAME}/${APP_NAME}" ]; then
    echo "==> PyInstaller bundle not found at ${DIST_DIR}/${APP_NAME}; building v${VERSION} first..."
    "${REPO_ROOT}/packaging/build.sh" "${VERSION}"
fi

echo "==> Assembling AppDir at ${APPDIR}..."
rm -rf "${APPDIR}"
mkdir -p \
    "${APPDIR}/opt/mono75-v1-linux" \
    "${APPDIR}/usr/bin" \
    "${APPDIR}/usr/share/applications" \
    "${APPDIR}/usr/share/icons/hicolor/scalable/apps" \
    "${APPDIR}/usr/share/icons/hicolor/256x256/apps"

# Copy PyInstaller --onedir bundle
cp -a "${DIST_DIR}/${APP_NAME}/." "${APPDIR}/opt/mono75-v1-linux/"
ln -sf "../../opt/mono75-v1-linux/${APP_NAME}" "${APPDIR}/usr/bin/${APP_NAME}"

# Install desktop entry (AppImage top-level + standard freedesktop path)
sed -e 's|^Exec=.*|Exec=mono75-control|' \
    -e 's|^Categories=.*|Categories=Utility;HardwareSettings;|' \
    "${REPO_ROOT}/packaging/vortex-mono75.desktop" \
    > "${APPDIR}/vortex-mono75.desktop"
cp -f "${APPDIR}/vortex-mono75.desktop" \
    "${APPDIR}/usr/share/applications/vortex-mono75.desktop"

# Install scalable SVG icon
cp -f "${REPO_ROOT}/vortex-mono75.svg" \
    "${APPDIR}/usr/share/icons/hicolor/scalable/apps/vortex-mono75.svg"

# Render 256x256 PNG icon for AppImage .DirIcon spec compliance
PNG_ICON="${APPDIR}/vortex-mono75.png"
if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 256 -h 256 "${REPO_ROOT}/vortex-mono75.svg" -o "${PNG_ICON}"
else
    QT_QPA_PLATFORM=offscreen "${PYTHON_BIN}" - "${REPO_ROOT}/vortex-mono75.svg" "${PNG_ICON}" <<'PYEOF'
import sys
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

app = QGuiApplication([])
renderer = QSvgRenderer(sys.argv[1])
img = QImage(256, 256, QImage.Format.Format_ARGB32_Premultiplied)
img.fill(Qt.GlobalColor.transparent)
painter = QPainter(img)
renderer.render(painter)
painter.end()
if not img.save(sys.argv[2], "PNG"):
    raise SystemExit("Failed to save 256x256 PNG icon")
PYEOF
fi
cp -f "${PNG_ICON}" "${APPDIR}/usr/share/icons/hicolor/256x256/apps/vortex-mono75.png"
ln -sf "vortex-mono75.png" "${APPDIR}/.DirIcon"

# Create executable AppRun entrypoint
cat > "${APPDIR}/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

HERE="$(dirname "$(readlink -f "${0}")")"
export APPDIR="${HERE}"

exec "${HERE}/opt/mono75-v1-linux/mono75-control" "$@"
EOF
chmod 755 "${APPDIR}/AppRun"

# Locate or download appimagetool and type2 runtime
mkdir -p "${TOOLS_DIR}"
APPIMAGETOOL_CMD=()
if command -v appimagetool >/dev/null 2>&1; then
    APPIMAGETOOL_CMD=("$(command -v appimagetool)")
else
    CACHED_TOOL="${TOOLS_DIR}/appimagetool-x86_64.AppImage"
    if [ ! -x "${CACHED_TOOL}" ]; then
        echo "==> Downloading appimagetool-x86_64.AppImage..."
        curl -fL --retry 3 -o "${CACHED_TOOL}" "${APPIMAGETOOL_URL}"
        chmod +x "${CACHED_TOOL}"
    fi
    # Use --appimage-extract-and-run so packaging works reliably even without FUSE
    APPIMAGETOOL_CMD=("${CACHED_TOOL}" "--appimage-extract-and-run")
fi

RUNTIME_FILE="${TOOLS_DIR}/runtime-x86_64"
if [ ! -f "${RUNTIME_FILE}" ]; then
    echo "==> Downloading AppImage type2 runtime-x86_64..."
    curl -fL --retry 3 -o "${RUNTIME_FILE}" "${RUNTIME_URL}"
fi

mkdir -p "${OUT_DIR}"
rm -f "${OUTPUT_APPIMAGE}"

echo "==> Building ${OUTPUT_APPIMAGE}..."
ARCH=x86_64 "${APPIMAGETOOL_CMD[@]}" \
    --no-appstream \
    --runtime-file "${RUNTIME_FILE}" \
    "${APPDIR}" \
    "${OUTPUT_APPIMAGE}"
chmod +x "${OUTPUT_APPIMAGE}"

echo "==> AppImage built successfully:"
ls -lh "${OUTPUT_APPIMAGE}"
