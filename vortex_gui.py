#!/usr/bin/env python3
"""Modern dark-mode PySide6 GUI for VortexSeries Mono 75 v1 backlight control.

Layout:
  - Left sidebar: Vertical radio-style list of all 20 modes
    (19 hardware modes Steady..Sine Wave + real-time Music Rhythm mode).
  - Right panel:
      * Standard modes: Large circular backlit ON/OFF orb + Brightness slider
        (+ Speed slider on animated modes, hidden on Steady).
      * Music mode: Live 82-key Mono 75 v1 preview canvas,
        Start/Stop streaming toggle, Amplitude & Frequency Rate sliders.
"""

from __future__ import annotations

import argparse
import math
import sys
from typing import Any

try:
    from PySide6.QtCore import QByteArray, QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
    from PySide6.QtGui import (
        QAction,
        QColor,
        QDesktopServices,
        QFont,
        QIcon,
        QKeySequence,
        QPainter,
        QPen,
        QPixmap,
        QRadialGradient,
        QShortcut,
    )
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QFrame,
        QGridLayout,
        QHBoxLayout,
        QInputDialog,
        QLabel,
        QLineEdit,
        QMainWindow,
        QMenu,
        QMessageBox,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QSlider,
        QSpinBox,
        QStackedWidget,
        QSystemTrayIcon,
        QVBoxLayout,
        QWidget,
    )
except ImportError:
    print(
        "Error: PySide6 is required for the GUI.\n"
        "  - Arch / CachyOS (recommended): sudo pacman -S pyside6\n"
        "    (then run with system python3, or create venv with --system-site-packages)\n"
        "  - pip (venv):                   pip install PySide6",
        file=sys.stderr,
    )
    raise SystemExit(1)

from vortex_audio import MAX_HID_VAL, MusicRhythmWorker
from vortex_desktop import (
    APP_DESKTOP_ID,
    APP_VERSION,
    SingleInstanceGuard,
    get_svg_icon_path,
    install_linux_desktop_launcher,
    is_autostart_enabled,
    is_linux_launcher_installed,
    set_autostart_enabled,
)
from vortex_driver import (
    ALL_UI_MODES,
    DEFAULT_MODE_NAMES,
    MAX_BRIGHTNESS,
    MAX_SPEED,
    MIN_BRIGHTNESS,
    MIN_SPEED,
    MODE_ORDER,
    MUSIC_AUDIO_MAX_INTERVAL_MS,
    MUSIC_AUDIO_MIN_INTERVAL_MS,
    MUSIC_MAX_LEVEL,
    MUSIC_MODE_ID,
    MUSIC_SUBMODE_1,
    MUSIC_SUBMODE_2,
    MUSIC_SUBMODES,
    PID,
    PRIORITY_FLASH,
    SYSMON_MODE_ID,
    VID,
    VortexController,
    VortexDeviceError,
    build_music_report,
    build_report,
    get_config_path,
    hotplug_log,
    load_config,
    make_default_profile,
    parse_keyboard_layout,
    save_config,
)
from vortex_keymap_ui import (
    FlashSignalBridge,
    FlashTaskRunner,
    KeybindsPage,
    MacrosPage,
)
from vortex_keytest_ui import KeyTestPage
from vortex_overlays import SmartOverlayManager
from vortex_sysmon import (
    NET_MAX_MAX_MBPS,
    NET_MAX_MIN_MBPS,
    SYSMON_METRICS,
    TEMP_BASELINE_C,
    TEMP_LIMIT_MAX_C,
    TEMP_LIMIT_MIN_C,
    WPM_TARGET_MAX,
    WPM_TARGET_MIN,
    SystemMonitorWorker,
    read_metric,
)

DARK_STYLESHEET = """
QMainWindow, QWidget#Root {
    background-color: #111111;
    color: #ededed;
    font-family: "Inter", "Noto Sans", "Segoe UI", sans-serif;
    font-size: 13px;
}

QFrame#AppSidebar {
    background-color: #171717;
    border-right: 1px solid #2a2a2a;
}

QFrame#Sidebar {
    background-color: #141414;
    border-right: 1px solid #2a2a2a;
}

QLabel#SidebarBrand {
    font-size: 14px;
    font-weight: 700;
    color: #f0f0f0;
    letter-spacing: 0.2px;
}

QLabel#SidebarSub {
    font-size: 10px;
    color: #737373;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
}

QPushButton#NavTab {
    background-color: transparent;
    color: #9a9a9a;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 4px;
    padding: 7px 10px;
    text-align: left;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#NavTab:hover {
    background-color: #202020;
    color: #ededed;
}

QPushButton#NavTab:checked {
    background-color: #222222;
    color: #ffffff;
    border-left: 3px solid #e06c28;
}

QScrollArea#ModeScroll {
    background: transparent;
    border: none;
}

QScrollArea#ModeScroll > QWidget > QWidget {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 4px 2px 4px 0px;
}

QScrollBar::handle:vertical {
    background: #303030;
    border-radius: 3px;
    min-height: 28px;
}

QScrollBar::handle:vertical:hover {
    background: #484848;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QLabel#SidebarTitle {
    font-size: 10px;
    font-weight: 700;
    color: #737373;
    text-transform: uppercase;
    letter-spacing: 1.0px;
}

QLabel#ModeNameHero {
    font-size: 17px;
    font-weight: 700;
    color: #f2f2f2;
    letter-spacing: 0.1px;
}

QLabel#ModeNameAlert {
    font-size: 17px;
    font-weight: 700;
    color: #e5534b;
    letter-spacing: 0.1px;
}

QLabel#ModeMetaHero {
    font-size: 11px;
    color: #858585;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
}

QLabel#ControlLabel {
    font-size: 11px;
    font-weight: 700;
    color: #9e9e9e;
    text-transform: uppercase;
    letter-spacing: 0.8px;
}

QLabel#ControlHint {
    font-size: 11px;
    color: #737373;
}

QLabel#ValueBadge {
    background-color: #202020;
    color: #ededed;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 2px 8px;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
    font-weight: 600;
    font-size: 11px;
}

QFrame#ControlCard {
    background-color: #171717;
    border: 1px solid #2a2a2a;
    border-radius: 6px;
}

QLabel#StatusText {
    color: #e2e2e2;
    font-size: 12px;
    font-weight: 600;
    background: transparent;
    border: none;
}

QLabel#StatusDeviceSub {
    color: #737373;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
    font-size: 10px;
    background: transparent;
    border: none;
}

QPushButton#CreditLink {
    background: transparent;
    border: none;
    color: #737373;
    font-size: 11px;
    font-weight: 500;
    padding: 0px;
    text-align: left;
}

QPushButton#CreditLink:hover {
    color: #e06c28;
}

QPushButton#SidebarCreditLink {
    background: transparent;
    border: none;
    color: #666666;
    font-size: 10px;
    padding: 2px 6px;
    text-align: left;
}

QPushButton#SidebarCreditLink:hover {
    color: #e06c28;
}

QPushButton#IconButton {
    background-color: #202020;
    color: #d4d4d4;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 5px 10px;
    font-weight: 600;
    font-size: 12px;
}

QPushButton#IconButton:hover {
    background-color: #292929;
    border-color: #444444;
    color: #ffffff;
}

QPushButton#IconButton:checked {
    background-color: #2c2017;
    border-color: #e06c28;
    color: #ffffff;
}

QPushButton#DangerButton {
    background-color: #261818;
    color: #f08a85;
    border: 1px solid #4d2927;
    border-radius: 4px;
    padding: 6px 12px;
    font-weight: 600;
    font-size: 12px;
}

QPushButton#DangerButton:hover {
    background-color: #361e1d;
    border-color: #e5534b;
    color: #ffffff;
}

QLineEdit#DarkInput {
    background-color: #202020;
    color: #ededed;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 5px 9px;
    font-size: 12px;
    font-weight: 600;
}

QLineEdit#DarkInput:focus {
    border-color: #e06c28;
}

QListWidget#ItemList {
    background-color: #141414;
    color: #dcdcdc;
    border: 1px solid #2a2a2a;
    border-radius: 4px;
    padding: 3px;
    outline: 0;
}

QListWidget#ItemList::item {
    padding: 5px 8px;
    border-radius: 4px;
}

QListWidget#ItemList::item:hover {
    background-color: #202020;
}

QListWidget#ItemList::item:selected {
    background-color: #2b2019;
    border-left: 2px solid #e06c28;
    color: #ffffff;
}

QTableWidget#MacroTable {
    background-color: #141414;
    color: #dcdcdc;
    border: 1px solid #2a2a2a;
    border-radius: 4px;
    gridline-color: #222222;
    outline: 0;
}

QTableWidget#MacroTable::item:selected {
    background-color: rgba(224, 108, 40, 0.28);
    color: #ffffff;
}

QHeaderView::section {
    background-color: #1a1a1a;
    color: #8c8c8c;
    border: none;
    border-bottom: 1px solid #2a2a2a;
    padding: 5px 8px;
    font-size: 11px;
    font-weight: 700;
}

QPushButton#MusicToggleButton {
    background-color: #ededed;
    color: #111111;
    border: 1px solid #ffffff;
    border-radius: 4px;
    padding: 6px 14px;
    font-weight: 700;
    font-size: 12px;
}

QPushButton#MusicToggleButton:hover {
    background-color: #ffffff;
}

QPushButton#MusicToggleButton:checked {
    background-color: #e06c28;
    color: #ffffff;
    border: 1px solid #ea7c3a;
}

QPushButton#MusicToggleButton:checked:hover {
    background-color: #ea7c3a;
}

QPushButton#StepButton {
    background-color: #202020;
    color: #a3a3a3;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 4px 0px;
    min-height: 24px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#StepButton:hover {
    background-color: #292929;
    color: #ffffff;
    border-color: #444444;
}

QPushButton#StepButton:checked {
    background-color: #2b2019;
    color: #ffffff;
    border: 1px solid #e06c28;
}

QSlider::groove:horizontal {
    height: 4px;
    background: #2a2a2a;
    border-radius: 2px;
}

QSlider::sub-page:horizontal {
    background: #e06c28;
    border-radius: 2px;
}

QSlider::handle:horizontal {
    background: #ededed;
    border: 1px solid #111111;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 3px;
}

QSlider::handle:horizontal:hover {
    background: #ffffff;
    border: 1px solid #e06c28;
}

QComboBox#MetricCombo {
    background-color: #202020;
    color: #ededed;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
    min-height: 22px;
}

QComboBox#MetricCombo:hover {
    background-color: #282828;
    border-color: #444444;
}

QComboBox#MetricCombo::drop-down {
    border: none;
    width: 24px;
}

QComboBox#MetricCombo QAbstractItemView {
    background-color: #1c1c1c;
    color: #ededed;
    border: 1px solid #333333;
    selection-background-color: #e06c28;
    selection-color: #ffffff;
    outline: 0;
    padding: 3px;
}

QLabel#OverlayPill {
    background-color: #2a1d14;
    color: #e06c28;
    border: 1px solid #59361d;
    border-radius: 4px;
    padding: 4px 8px;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
    font-size: 10px;
    font-weight: 700;
}

QCheckBox#UtilCheck {
    color: #ededed;
    font-size: 12px;
    font-weight: 600;
    spacing: 9px;
}

QCheckBox#UtilCheck::indicator {
    width: 16px;
    height: 16px;
    border-radius: 3px;
    border: 1px solid #444444;
    background-color: #141414;
}

QCheckBox#UtilCheck::indicator:hover {
    border-color: #737373;
}

QCheckBox#UtilCheck::indicator:checked {
    background-color: #e06c28;
    border-color: #ea7c3a;
}

QSpinBox#IdleSpin,
QDoubleSpinBox#IdleSpin {
    background-color: #202020;
    color: #ededed;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 4px 8px;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
    font-size: 12px;
    font-weight: 600;
    min-width: 72px;
}

QSpinBox#IdleSpin:hover,
QDoubleSpinBox#IdleSpin:hover {
    border-color: #484848;
}

QFrame#FooterBar {
    background-color: #141414;
    border-top: 1px solid #2a2a2a;
}

QLabel#FooterStatus {
    color: #7d7d7d;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
    font-size: 11px;
    background: transparent;
    border: none;
}

QLabel#FooterError {
    color: #e5534b;
    font-family: "JetBrains Mono", "Fira Code", "Cascadia Code", monospace;
    font-size: 11px;
    background: transparent;
    border: none;
}

QMenu {
    background-color: #181818;
    color: #ededed;
    border: 1px solid #2f2f2f;
    border-radius: 4px;
    padding: 4px;
}

QMenu::item {
    padding: 5px 22px 5px 12px;
    border-radius: 3px;
}

QMenu::item:selected {
    background-color: #262626;
    color: #ffffff;
}

QMenu::separator {
    height: 1px;
    background: #2a2a2a;
    margin: 4px 6px;
}
"""

CREATOR_GITHUB_URL = "https://github.com/ItzNeyruu"

BRIGHTNESS_LABELS = {
    0: "Off",
    1: "25%",
    2: "50%",
    3: "75%",
    4: "100%",
}

SPEED_LABELS = {
    0: "1",
    1: "2",
    2: "3",
    3: "4",
    4: "5",
}

AMPLITUDE_PRESETS: tuple[tuple[str, int], ...] = (
    ("25%", 25),
    ("50%", 50),
    ("75%", 75),
    ("100%", 100),
)

FREQ_RATE_PRESETS: tuple[tuple[str, int], ...] = (
    ("33ms", 33),
    ("50ms", 50),
    ("66ms", 66),
    ("100ms", 100),
)

TEMP_LIMIT_PRESETS: tuple[tuple[str, int], ...] = (
    ("65°C", 65),
    ("75°C", 75),
    ("80°C", 80),
    ("90°C", 90),
)

WPM_TARGET_PRESETS: tuple[tuple[str, int], ...] = (
    ("60 WPM", 60),
    ("100 WPM", 100),
    ("130 WPM", 130),
    ("160 WPM", 160),
)

NET_MAX_PRESETS: tuple[tuple[str, int], ...] = (
    ("25 Mbps", 25),
    ("50 Mbps", 50),
    ("100 Mbps", 100),
    ("250 Mbps", 250),
)


class MusicSignalBridge(QObject):
    """Marshals background audio-worker callbacks safely onto the Qt UI thread."""

    frame_ready = Signal(int, object, str, str)
    error_occurred = Signal(str)
    stream_stopped = Signal()


class SysMonSignalBridge(QObject):
    """Marshals background system-monitor callbacks safely onto the Qt UI thread."""

    frame_ready = Signal(str, str, int, str, str, bool, bool)
    error_occurred = Signal(str)
    stream_stopped = Signal()


class OverlaySignalBridge(QObject):
    """Marshals background Smart Utility overlay callbacks onto the Qt UI thread."""

    frame_ready = Signal(str, int, int, str, str, bool, bool)
    restore_needed = Signal()
    status_updated = Signal(str, str)
    app_rule_changed = Signal(object, str)
    usb_disconnect_detected = Signal(str)


# ---------------------------------------------------------------------------
# Minimalist Embedded Monochrome Sidebar SVG Icons (16x16, 1.5px stroke)
# ---------------------------------------------------------------------------

_SIDEBAR_SVG_TEMPLATES: dict[str, str] = {
    # Keyboard / switch matrix icon
    "keytest": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="1.5" y="3.25" width="13" height="9.5" rx="1.75"/>'
        '<path d="M4.25 6.25h.01M7 6.25h.01M9.75 6.25h.01M11.75 6.25h.01"/>'
        '<path d="M4.25 8.5h.01M7 8.5h.01M9.75 8.5h.01M11.75 8.5h.01"/>'
        '<path d="M5 10.5h6"/>'
        "</svg>"
    ),
    # Sun / LED illumination icon
    "lighting": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="8" cy="8" r="2.6"/>'
        '<path d="M8 1.6v1.4M8 13v1.4M1.6 8H3M13 8h1.4'
        'M3.5 3.5l1 1M11.5 11.5l1 1M12.5 3.5l-1 1M4.5 11.5l-1 1"/>'
        "</svg>"
    ),
    # Key remap swap arrows icon
    "keybinds": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M2.5 5.25h10.5M10.25 2.75L13 5.25l-2.75 2.5"/>'
        '<path d="M13.5 10.75H3M5.75 8.25L3 10.75l2.75 2.5"/>'
        "</svg>"
    ),
    # Terminal / macro sequence icon
    "macros": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="1.75" y="2.75" width="12.5" height="10.5" rx="1.75"/>'
        '<path d="M4.5 6.25L7 8.25l-2.5 2"/>'
        '<path d="M8.5 10.25h3"/>'
        "</svg>"
    ),
    # Hardware sliders utility icon (no sparkles)
    "utilities": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M2 4h3.5M9.5 4H14"/>'
        '<circle cx="7.5" cy="4" r="1.5"/>'
        '<path d="M2 8h7.5M13.5 8H14"/>'
        '<circle cx="11.5" cy="8" r="1.5"/>'
        '<path d="M2 12h1.5M7.5 12H14"/>'
        '<circle cx="5.5" cy="12" r="1.5"/>'
        "</svg>"
    ),
    # Gear / cog icon
    "settings": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="8" cy="8" r="2.2"/>'
        '<path d="M8 2.1v1.4M8 12.5v1.4M2.1 8h1.4M12.5 8h1.4'
        'M3.8 3.8l1 1M11.2 11.2l1 1M12.2 3.8l-1 1M4.8 11.2l-1 1"/>'
        '<circle cx="8" cy="8" r="4.6"/>'
        "</svg>"
    ),
}


def render_svg_icon(svg_markup: str, size: int = 16) -> QIcon:
    """Render an inline SVG string into a crisp HiDPI QIcon via QSvgRenderer."""
    pix = QPixmap(size * 2, size * 2)
    pix.setDevicePixelRatio(2.0)
    pix.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg_markup.encode("utf-8")))
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pix)


class SidebarNavButton(QPushButton):
    """Left sidebar navigation item with embedded 16x16 monochrome SVG icon and state colors."""

    def __init__(self, label: str, icon_key: str, parent: QWidget | None = None) -> None:
        super().__init__(label, parent)
        self._icon_key = icon_key
        self._hovered = False
        tmpl = _SIDEBAR_SVG_TEMPLATES[icon_key]
        self._renderers: dict[str, QSvgRenderer] = {
            "inactive": QSvgRenderer(QByteArray(tmpl.format(color="#8a8a8a").encode("utf-8"))),
            "hover": QSvgRenderer(QByteArray(tmpl.format(color="#ffffff").encode("utf-8"))),
            "active": QSvgRenderer(QByteArray(tmpl.format(color="#e06c28").encode("utf-8"))),
        }
        self.setObjectName("NavTab")
        self.setCheckable(True)
        self.setFixedHeight(32)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIcon(render_svg_icon(tmpl.format(color="#8a8a8a"), 16))
        self.setIconSize(QSize(16, 16))

    def enterEvent(self, event: Any) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect())
        checked = self.isChecked()
        hovered = self._hovered

        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#222222"))
            painter.drawRoundedRect(rect, 4.0, 4.0)
            painter.setBrush(QColor("#e06c28"))
            painter.drawRoundedRect(QRectF(rect.left(), rect.top() + 5.0, 3.0, rect.height() - 10.0), 1.5, 1.5)
            renderer = self._renderers["active"]
            text_color = QColor("#ffffff")
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#202020"))
            painter.drawRoundedRect(rect, 4.0, 4.0)
            renderer = self._renderers["hover"]
            text_color = QColor("#ededed")
        else:
            renderer = self._renderers["inactive"]
            text_color = QColor("#9a9a9a")

        # 16x16 crisp vector SVG icon on left, vertically centered
        icon_size = 16.0
        icon_x = rect.left() + 11.0
        icon_y = rect.top() + (rect.height() - icon_size) * 0.5
        renderer.render(painter, QRectF(icon_x, icon_y, icon_size, icon_size))

        # Label with 10px spacing from icon
        text_x = icon_x + icon_size + 10.0
        text_rect = QRectF(text_x, rect.top(), max(0.0, rect.right() - text_x - 6.0), rect.height())
        font = self.font()
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(text_color)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )
        painter.end()


class ModeListRow(QPushButton):
    """Radio-style sidebar row matching the official VortexSeries mode selector."""

    def __init__(self, mode_id: int, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode_id = mode_id
        self._label = label
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(27)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(4, 1, -4, -1)

        checked = self.isChecked()
        hovered = self.underMouse()

        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#222222"))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setBrush(QColor("#e06c28"))
            painter.drawRect(QRectF(rect.left(), rect.top() + 4, 2.5, rect.height() - 8))
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#1c1c1c"))
            painter.drawRoundedRect(rect, 4, 4)

        # Clean flat dot indicator
        cx = rect.left() + 15
        cy = rect.center().y() + 0.5
        radius = 4.2
        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e06c28"))
            painter.drawEllipse(QPointF(cx, cy), radius, radius)
        else:
            pen = QPen(QColor("#858585" if hovered else "#555555"), 1.3)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), radius, radius)

        text_rect = QRectF(rect.left() + 28, rect.top(), rect.width() - 34, rect.height())
        font = self.font()
        font.setPointSize(9)
        font.setWeight(QFont.Weight.DemiBold if checked else QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff" if (checked or hovered) else "#b3b3b3"))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._label,
        )
        painter.end()


class CenterBacklightOrb(QWidget):
    """Large circular centerpiece icon (clickable ON/OFF toggle with live LED glow)."""

    toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._power_on = True
        self._brightness = MAX_BRIGHTNESS
        self._hovered = False
        self.setFixedSize(164, 164)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to toggle backlight ON / OFF (Ctrl+P)")

    def set_state(self, power_on: bool, brightness: int) -> None:
        self._power_on = power_on
        self._brightness = brightness
        self.update()

    def enterEvent(self, _event: Any) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _event: Any) -> None:
        self._hovered = False
        self.update()

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.toggled.emit(not self._power_on)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        intensity = (self._brightness / MAX_BRIGHTNESS) if self._power_on else 0.0

        if intensity > 0:
            glow_r = 74.0
            glow = QRadialGradient(cx, cy, glow_r)
            glow.setColorAt(0.45, QColor(245, 245, 245, int(24 + 48 * intensity)))
            glow.setColorAt(0.78, QColor(230, 230, 230, int(8 + 18 * intensity)))
            glow.setColorAt(1.0, QColor(230, 230, 230, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

        orb_r = 56.0
        bg_grad = QRadialGradient(cx, cy - 12, orb_r * 1.2)
        if self._power_on:
            bg_grad.setColorAt(0.0, QColor("#2a2a2a" if self._hovered else "#222222"))
            bg_grad.setColorAt(1.0, QColor("#161616"))
        else:
            bg_grad.setColorAt(0.0, QColor("#202020" if self._hovered else "#1a1a1a"))
            bg_grad.setColorAt(1.0, QColor("#131313"))

        ring_color = (
            QColor(235, 235, 235, int(115 + 140 * intensity))
            if self._power_on
            else QColor("#444444" if self._hovered else "#2f2f2f")
        )
        painter.setPen(QPen(ring_color, 1.8))
        painter.setBrush(bg_grad)
        painter.drawEllipse(QPointF(cx, cy), orb_r, orb_r)

        icon_color = (
            QColor(255, 255, 255, int(145 + 110 * intensity))
            if self._power_on
            else QColor("#666666")
        )
        painter.setPen(QPen(icon_color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        core_r = 12.0
        painter.drawEllipse(QPointF(cx, cy - 2), core_r, core_r)
        if self._power_on:
            painter.setBrush(QColor(255, 255, 255, int(60 + 165 * intensity)))
            painter.drawEllipse(QPointF(cx, cy - 2), core_r - 3.5, core_r - 3.5)
            painter.setBrush(Qt.BrushStyle.NoBrush)

        ray_inner = 18.0
        ray_outer = 25.0 if self._power_on else 22.0
        for i in range(8):
            angle = math.radians(i * 45.0)
            x1 = cx + math.cos(angle) * ray_inner
            y1 = (cy - 2) + math.sin(angle) * ray_inner
            x2 = cx + math.cos(angle) * ray_outer
            y2 = (cy - 2) + math.sin(angle) * ray_outer
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        font = self.font()
        font.setPointSize(8)
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor("#ededed") if self._power_on else QColor("#737373"))
        painter.drawText(
            QRectF(cx - 32, cy + 28, 64, 16),
            Qt.AlignmentFlag.AlignCenter,
            "ON" if self._power_on else "OFF",
        )
        painter.end()


class KeyboardVisualizerCanvas(QWidget):
    """Live Mono 75 v1 75% visualizer synced to Music Mode 1 & 2."""

    # Physical Y anchors for the 6 horizontal key rows (row 0 top .. row 5 bottom)
    _ROW_Y_ANCHORS: tuple[float, ...] = (30.0, 72.0, 105.0, 138.0, 172.0, 206.0)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._canvas_w, self._canvas_h, self._keys = parse_keyboard_layout()
        self._submode: int = MUSIC_SUBMODE_1
        self._level_norm: float = 0.0
        self._active: bool = False
        self._alert: bool = False

        # Compute bounding box of actual keys for snug, crisp scaling
        if self._keys:
            self._min_x = min(k.x for k in self._keys)
            self._max_x = max(k.x + k.w for k in self._keys)
            self._min_y = min(k.y for k in self._keys)
            self._max_y = max(k.y + k.h for k in self._keys)
        else:
            self._min_x, self._max_x = 0.0, self._canvas_w
            self._min_y, self._max_y = 0.0, self._canvas_h

        # Map every key to its exact visual horizontal row (0=top .. 5=bottom)
        self._key_visual_row: dict[int, int] = {
            idx: min(
                range(len(self._ROW_Y_ANCHORS)),
                key=lambda r: abs(k.y - self._ROW_Y_ANCHORS[r]),
            )
            for idx, k in enumerate(self._keys)
        }

        self.setMinimumHeight(185)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:
        return QSize(680, 310)

    def set_music_submode(self, submode: int) -> None:
        self._submode = submode if submode in MUSIC_SUBMODES else MUSIC_SUBMODE_1
        self.update()

    def set_frame(
        self, level: int, _bands: list[float], active: bool, alert: bool = False
    ) -> None:
        # Driven directly by the exact HID Byte[6] amplitude level being streamed
        self._level_norm = max(0.0, min(1.0, level / max(1, MUSIC_MAX_LEVEL)))
        self._active = active
        self._alert = alert
        self.update()

    def clear_frame(self) -> None:
        self._level_norm = 0.0
        self._active = False
        self._alert = False
        self.update()

    def _key_intensity(self, key_idx: int) -> float:
        if not self._active or self._level_norm <= 0.005:
            return 0.0

        # Music Mode 1 (0x01): all keys light up and pulse/dim uniformly together
        if self._submode == MUSIC_SUBMODE_1:
            return self._level_norm

        # Music Mode 2 (0x02): uniform horizontal rows lighting bottom (row 5) -> top (row 0)
        num_rows = len(self._ROW_Y_ANCHORS)
        visual_row = self._key_visual_row.get(key_idx, num_rows - 1)
        row_from_bottom = (num_rows - 1) - visual_row  # 0 (bottom) .. 5 (top)
        fill_rows = self._level_norm * num_rows
        return max(0.0, min(1.0, fill_rows - row_from_bottom))

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        bounds = QRectF(self.rect())
        if not self._keys:
            painter.setPen(QColor("#737373"))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "Keyboard layout unavailable")
            painter.end()
            return

        # Strict 1:1 keycap ratio inside a tight chassis frame (no empty outer wrapper box)
        bezel = 14.0
        avail_w = max(10.0, bounds.width() - (bezel + 4.0) * 2)
        avail_h = max(10.0, bounds.height() - (bezel + 4.0) * 2)

        content_w = max(1.0, self._max_x - self._min_x)
        content_h = max(1.0, self._max_y - self._min_y)
        scale = min(avail_w / content_w, avail_h / content_h, 1.55)

        offset_x = bounds.left() + (bounds.width() - content_w * scale) * 0.5 - self._min_x * scale
        offset_y = bounds.top() + (bounds.height() - content_h * scale) * 0.5 - self._min_y * scale

        gap = max(2.2, 3.0 * scale)
        rects: list[tuple[QRectF, KeyInfo]] = []
        for key in self._keys:
            kx = key.x * scale + offset_x + gap * 0.5
            ky = key.y * scale + offset_y + gap * 0.5
            kw = max(4.0, key.w * scale - gap)
            kh = max(4.0, key.h * scale - gap)
            rects.append((QRectF(kx, ky, kw, kh), key))

        min_rx = min(r.left() for r, _ in rects)
        max_rx = max(r.right() for r, _ in rects)
        min_ry = min(r.top() for r, _ in rects)
        max_ry = max(r.bottom() for r, _ in rects)
        plate = QRectF(min_rx - 5.0, min_ry - 5.0, (max_rx - min_rx) + 10.0, (max_ry - min_ry) + 10.0)
        chassis = plate.adjusted(-10.0, -10.0, 10.0, 10.0)

        if self._alert:
            border_color = QColor("#e5534b") if self._level_norm > 0.01 else QColor("#6b2522")
            painter.setPen(QPen(border_color, 1.4))
        else:
            painter.setPen(QPen(QColor("#2f2f2f"), 1.0))
        painter.setBrush(QColor("#181818"))
        painter.drawRoundedRect(chassis, 8.0, 8.0)

        uniform_glow = (
            self._level_norm
            if (self._active and self._submode == MUSIC_SUBMODE_1)
            else 0.0
        )
        if uniform_glow > 0.01:
            g = int(15 + 32 * uniform_glow)
            painter.setPen(QPen(QColor(235, 235, 235, int(24 + 75 * uniform_glow)), 1.0))
            painter.setBrush(QColor(g, g, g))
        else:
            painter.setPen(QPen(QColor("#222222"), 1.0))
            painter.setBrush(QColor("#0f0f0f"))
        painter.drawRoundedRect(plate, 4.0, 4.0)

        avg_h = sum(r.height() for r, _ in rects) / max(1, len(rects))
        label_font = self.font()
        label_font.setPointSizeF(max(6.2, min(11.0, avg_h * 0.24)))
        label_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(label_font)
        inset_x = max(2.0, min(3.2, avg_h * 0.065))
        inset_top = max(1.3, min(2.2, avg_h * 0.045))
        inset_bot = max(2.8, min(5.0, avg_h * 0.115))

        for idx, (krect, key) in enumerate(rects):
            intensity = self._key_intensity(idx)
            if intensity > 0.01:
                if self._alert:
                    base_fill = QColor(int(36 + 150 * intensity), int(16 + 38 * intensity), int(16 + 38 * intensity))
                    top_fill = QColor(int(48 + 185 * intensity), int(22 + 52 * intensity), int(22 + 52 * intensity))
                    border = QColor(229, 83, 75, int(140 + 115 * intensity))
                    text_color = QColor("#ffffff")
                else:
                    v_top = int(35 + 210 * intensity)
                    v_base = int(24 + 175 * intensity)
                    base_fill = QColor(v_base, v_base, v_base)
                    top_fill = QColor(v_top, v_top, v_top)
                    border = QColor(255, 255, 255, int(100 + 155 * intensity))
                    text_color = QColor("#111111") if intensity > 0.55 else QColor("#ededed")
            else:
                base_fill = QColor("#171717")
                top_fill = QColor("#232323")
                border = QColor("#2d2d2d")
                text_color = QColor("#858585")

            painter.setPen(QPen(border, 1.0))
            painter.setBrush(base_fill)
            painter.drawRoundedRect(krect, 4.0, 4.0)

            top_rect = krect.adjusted(inset_x, inset_top, -inset_x, -inset_bot)
            if top_rect.width() > 4.0 and top_rect.height() > 4.0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(top_fill)
                painter.drawRoundedRect(top_rect, 2.8, 2.8)
                text_rect = top_rect
            else:
                text_rect = krect

            short_lbl = key.name
            if len(short_lbl) > 4:
                short_lbl = {
                    "Backspace": "Bksp",
                    "L_Shift": "Shift",
                    "R_Shift": "Shift",
                    "L_Ctrl": "Ctrl",
                    "R_Ctrl": "Ctrl",
                    "Space": "",
                    "Enter": "Ent",
                }.get(short_lbl, short_lbl[:4])
            elif len(short_lbl) == 2 and short_lbl not in ("Fn", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9"):
                short_lbl = short_lbl[0]

            if short_lbl:
                painter.setPen(text_color)
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, short_lbl)

        painter.end()


class LevelMeterBar(QWidget):
    """Thin flat horizontal meter showing the live HID amplitude byte (0x00..0x7E)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self._alert = False
        self.setFixedHeight(6)

    def set_level(self, level: int, alert: bool = False) -> None:
        self._value = max(0.0, min(1.0, level / max(1, MUSIC_MAX_LEVEL)))
        self._alert = alert
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#262626"))
        painter.drawRoundedRect(rect, 3, 3)

        if self._value > 0.005:
            fill_w = max(6.0, rect.width() * self._value)
            fill = QRectF(rect.left(), rect.top(), fill_w, rect.height())
            painter.setBrush(QColor("#e5534b") if self._alert else QColor("#e06c28"))
            painter.drawRoundedRect(fill, 3, 3)
        painter.end()


def make_app_icon() -> QIcon:
    svg_path = get_svg_icon_path()
    if svg_path.is_file():
        icon = QIcon(str(svg_path))
        if not icon.isNull():
            return icon

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#3a3a3a"), 2.0))
    painter.setBrush(QColor("#181818"))
    painter.drawRoundedRect(4, 13, 56, 38, 6, 6)
    painter.setPen(Qt.PenStyle.NoPen)
    for row in range(3):
        for col in range(5):
            x = 12 + col * 8.5
            y = 20 + row * 9
            w = 6.5 if not (row == 2 and col == 2) else 15
            if row == 2 and col == 3:
                continue
            painter.setBrush(QColor("#e06c28") if (row == 0 and col == 0) else QColor("#e5e5e5"))
            painter.drawRoundedRect(int(x), int(y), int(w), 6, 2, 2)
    painter.end()
    return QIcon(pix)


class VortexBacklightWindow(QMainWindow):
    def __init__(
        self,
        controller: VortexController,
        instance_guard: SingleInstanceGuard | None = None,
    ) -> None:
        super().__init__()
        self.controller = controller
        self._instance_guard = instance_guard
        self.config = load_config()
        self.minimize_to_tray: bool = bool(self.config.get("minimize_to_tray", True))
        self._force_quit: bool = False
        self._utilities_paused_from_tray: bool = False
        self._tray_icon: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_toggle_win_action: QAction | None = None
        self._tray_mode_actions: dict[str, QAction] = {}
        self._tray_utils_action: QAction | None = None

        self.active_tab: int = 0  # 0 = Key Test (Home), 1 = Lighting, 2 = Keybinds, 3 = Macros, 4 = Smart Utilities, 5 = Settings
        self.profiles: dict[str, dict[str, Any]] = self.config["profiles"]
        self.active_profile: str = self.config["active_profile"]
        cur_prof = self.profiles.get(self.active_profile) or make_default_profile()
        self.profiles[self.active_profile] = cur_prof

        self.current_mode: int = cur_prof["mode"]
        self.last_hw_mode: int = self.current_mode if self.current_mode in MODE_ORDER else 0
        self.current_brightness: int = max(1, cur_prof["brightness"])
        self.current_speed: int = cur_prof["speed"]
        self.power_on: bool = cur_prof["power_on"] and cur_prof["brightness"] > 0

        # Background onboard flash upload / factory reset runner
        self._flash_bridge = FlashSignalBridge(self)
        self._flash_bridge.progress.connect(self._on_flash_progress)
        self._flash_bridge.finished.connect(self._on_flash_finished)
        self._flash_bridge.failed.connect(self._on_flash_failed)
        self._flash_runner = FlashTaskRunner(self.controller, self._flash_bridge)

        self.music_submode: int = self.config["music_submode"]
        self.music_amplitude: int = self.config["music_amplitude"]
        self.music_frequency_rate: int = self.config["music_frequency_rate"]
        self._music_worker: MusicRhythmWorker | None = None
        self._music_running: bool = False
        self._music_bridge = MusicSignalBridge(self)
        self._music_bridge.frame_ready.connect(self._on_music_frame)
        self._music_bridge.error_occurred.connect(self._on_music_error)
        self._music_bridge.stream_stopped.connect(self._on_music_stopped)

        self.sysmon_metric: str = self.config["sysmon_metric"]
        self.sysmon_temp_limit: int = self.config["sysmon_temp_limit"]
        self.sysmon_wpm_target: int = self.config["sysmon_wpm_target"]
        self.sysmon_net_max_mbps: int = self.config["sysmon_net_max_mbps"]
        self._sysmon_worker: SystemMonitorWorker | None = None
        self._sysmon_running: bool = False
        self._sysmon_bridge = SysMonSignalBridge(self)
        self._sysmon_bridge.frame_ready.connect(self._on_sysmon_frame)
        self._sysmon_bridge.error_occurred.connect(self._on_sysmon_error)
        self._sysmon_bridge.stream_stopped.connect(self._on_sysmon_stopped)

        # Smart Utilities (background overlays & App-Aware automation)
        self.util_volume_osd: bool = self.config["util_volume_osd"]
        self.util_brightness_osd: bool = self.config["util_brightness_osd"]
        self.util_notif_flash: bool = self.config["util_notif_flash"]
        self.util_battery_alert: bool = self.config["util_battery_alert"]
        self.util_low_battery_threshold: int = self.config["util_low_battery_threshold"]
        self.util_mic_mute_flash: bool = self.config["util_mic_mute_flash"]
        self.util_auto_dim: bool = self.config["util_auto_dim"]
        self.util_idle_minutes: int = self.config["util_idle_minutes"]
        self.util_app_aware: bool = self.config["util_app_aware"]
        self.util_app_rules: list[dict[str, Any]] = [
            dict(r) for r in self.config.get("util_app_rules", [])
        ]
        self._app_aware_baseline: dict[str, Any] | None = None
        self._app_aware_active_rule: dict[str, Any] | None = None
        self._applying_app_rule: bool = False
        self._active_overlay_owner: str = ""
        self._overlay_bridge = OverlaySignalBridge(self)
        self._overlay_bridge.frame_ready.connect(self._on_overlay_frame)
        self._overlay_bridge.restore_needed.connect(self._on_overlay_restore)
        self._overlay_bridge.status_updated.connect(self._on_overlay_status)
        self._overlay_bridge.app_rule_changed.connect(self._on_app_rule_changed)
        self._overlay_bridge.usb_disconnect_detected.connect(self._on_controller_disconnect)
        self.controller.set_on_disconnect(
            lambda reason: self._overlay_bridge.usb_disconnect_detected.emit(reason)
        )
        self._overlay_manager = SmartOverlayManager(
            controller=self.controller,
            on_frame=lambda ow, sm, lvl, lbl, hx, act, al: self._overlay_bridge.frame_ready.emit(
                ow, sm, lvl, lbl, hx, act, al
            ),
            on_restore=lambda: self._overlay_bridge.restore_needed.emit(),
            on_status=lambda ow, st: self._overlay_bridge.status_updated.emit(ow, st),
            on_app_rule=lambda rule, app: self._overlay_bridge.app_rule_changed.emit(rule, app),
        )

        self._updating_ui = False

        # Debounce rapid slider drags (~35ms) for standard modes
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(35)
        self._apply_timer.timeout.connect(self._send_current_state)

        # USB hotplug / reconnect state machine ("init" | "disconnected" | "booting" | "connected")
        self._usb_state: str = "init"
        self._last_device_path: str = ""
        self._boot_target_path: str = ""
        self._resume_stream_after_boot: str | None = None
        self._reconnecting: bool = False
        self.usb_reconnect_boot_delay: float = max(
            1.0,
            min(10.0, round(float(self.config.get("usb_reconnect_boot_delay", 5.0)), 1)),
        )

        # Non-blocking MCU boot grace timer on USB replug (default 5.0s, configurable 1.0–10.0s)
        self._boot_timer = QTimer(self)
        self._boot_timer.setSingleShot(True)
        self._boot_timer.setInterval(int(round(self.usb_reconnect_boot_delay * 1000)))
        self._boot_timer.timeout.connect(self._on_boot_grace_complete)

        # Safe +1.0s verification retry timer after restore in case power-on LED init swallowed it
        self._restore_verify_timer = QTimer(self)
        self._restore_verify_timer.setSingleShot(True)
        self._restore_verify_timer.setInterval(1000)
        self._restore_verify_timer.timeout.connect(self._on_restore_verify_timeout)

        # Fast 250ms watchdog during Booting... to cancel immediately on rapid unplug
        self._boot_watch_timer = QTimer(self)
        self._boot_watch_timer.setInterval(250)
        self._boot_watch_timer.timeout.connect(self._on_boot_watchdog_tick)

        # Non-blocking 3.0s post-connect grace timer so Auto-Dim never arms/fires right after USB hotplug
        self._autodim_grace_timer = QTimer(self)
        self._autodim_grace_timer.setSingleShot(True)
        self._autodim_grace_timer.setInterval(3000)
        self._autodim_grace_timer.timeout.connect(self._on_autodim_grace_complete)

        # Periodic connection status check (1.0s for responsive hotplug detection)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1000)
        self._poll_timer.timeout.connect(self.refresh_device_status)

        self.setWindowTitle("VortexSeries Mono 75 v1 — Control Center")
        self.setWindowIcon(make_app_icon())
        self.setMinimumSize(960, 660)
        self.resize(1300, 710)

        self._build_ui()
        self._load_active_profile_into_pages()
        self._bind_shortcuts()
        self._sync_ui_from_state()
        self._setup_system_tray()
        self.refresh_device_status()
        self.keytest_page.set_active(self.active_tab == 0)
        self._poll_timer.start()

        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.installEventFilter(self)

        # Start any enabled background Smart Utilities overlays
        self._overlay_manager.set_volume_osd(self.util_volume_osd)
        self._overlay_manager.set_brightness_osd(self.util_brightness_osd)
        self._overlay_manager.set_notif_flash(self.util_notif_flash)
        self._overlay_manager.set_battery_alert(
            self.util_battery_alert, self.util_low_battery_threshold
        )
        self._overlay_manager.set_mic_mute_flash(self.util_mic_mute_flash)
        if self.util_auto_dim:
            if self._usb_state == "connected":
                self._schedule_autodim_grace()
            else:
                self._overlay_manager.pause_auto_dim()
                self.auto_dim_status.setText("Paused (waiting for keyboard connection)")
        else:
            self._overlay_manager.set_auto_dim(False, self.util_idle_minutes)
        self._overlay_manager.set_app_aware(self.util_app_aware, self.util_app_rules)

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("Root")
        self.setCentralWidget(root)

        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ===================================================================
        # LEFT NAVIGATION SIDEBAR — Compact fixed ~184px hardware utility rail
        # ===================================================================
        app_sidebar = QFrame()
        app_sidebar.setObjectName("AppSidebar")
        app_sidebar.setFixedWidth(196)
        nav_col = QVBoxLayout(app_sidebar)
        nav_col.setContentsMargins(10, 14, 10, 12)
        nav_col.setSpacing(4)

        # Brand header (crisp SVG logo + app title)
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(6, 0, 6, 8)
        brand_row.setSpacing(9)

        logo_lbl = QLabel()
        logo_lbl.setFixedSize(28, 28)
        logo_lbl.setStyleSheet("background: transparent; border: none;")
        logo_lbl.setPixmap(self.windowIcon().pixmap(QSize(28, 28)))

        brand_box = QVBoxLayout()
        brand_box.setContentsMargins(0, 0, 0, 0)
        brand_box.setSpacing(1)
        brand_lbl = QLabel("Mono 75 v1")
        brand_lbl.setObjectName("SidebarBrand")
        brand_sub = QLabel(f"USB {VID:04X}:{PID:04X}")
        brand_sub.setObjectName("SidebarSub")
        brand_box.addWidget(brand_lbl)
        brand_box.addWidget(brand_sub)

        brand_row.addWidget(logo_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_row.addLayout(brand_box, 1)
        nav_col.addLayout(brand_row)

        top_sep = QFrame()
        top_sep.setFixedHeight(1)
        top_sep.setStyleSheet("background-color: #2a2a2a; border: none;")
        nav_col.addWidget(top_sep)
        nav_col.addSpacing(6)

        self.nav_keytest_btn = SidebarNavButton("Home / Key Test", "keytest")
        self.nav_lighting_btn = SidebarNavButton("Lighting", "lighting")
        self.nav_keybinds_btn = SidebarNavButton("Keybinds", "keybinds")
        self.nav_macros_btn = SidebarNavButton("Macros", "macros")
        self.nav_utilities_btn = SidebarNavButton("Smart Utilities", "utilities")
        self.nav_settings_btn = SidebarNavButton("Settings", "settings")
        for idx, btn in enumerate(
            (
                self.nav_keytest_btn,
                self.nav_lighting_btn,
                self.nav_keybinds_btn,
                self.nav_macros_btn,
                self.nav_utilities_btn,
                self.nav_settings_btn,
            )
        ):
            btn.clicked.connect(lambda _checked=False, t=idx: self._switch_tab(t))
            nav_col.addWidget(btn)

        nav_col.addStretch(1)

        sidebar_credit = QPushButton("by ItzNeyruu")
        sidebar_credit.setObjectName("SidebarCreditLink")
        sidebar_credit.setCursor(Qt.CursorShape.PointingHandCursor)
        sidebar_credit.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sidebar_credit.setToolTip(CREATOR_GITHUB_URL)
        sidebar_credit.clicked.connect(
            lambda _checked=False: QDesktopServices.openUrl(QUrl(CREATOR_GITHUB_URL))
        )
        nav_col.addWidget(sidebar_credit)

        bot_sep = QFrame()
        bot_sep.setFixedHeight(1)
        bot_sep.setStyleSheet("background-color: #2a2a2a; border: none;")
        nav_col.addWidget(bot_sep)
        nav_col.addSpacing(6)

        self.overlay_pill = QLabel("")
        self.overlay_pill.setObjectName("OverlayPill")
        self.overlay_pill.setWordWrap(True)
        self.overlay_pill.setVisible(False)
        nav_col.addWidget(self.overlay_pill)

        # Native borderless hardware connection indicator (8px status dot + text + device path)
        status_wrap = QWidget()
        status_wrap.setStyleSheet("background: transparent;")
        status_v = QVBoxLayout(status_wrap)
        status_v.setContentsMargins(6, 4, 6, 2)
        status_v.setSpacing(2)

        status_top = QHBoxLayout()
        status_top.setContentsMargins(0, 0, 0, 0)
        status_top.setSpacing(7)

        self.status_dot = QFrame()
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setStyleSheet("background-color: #e09f3e; border-radius: 4px; border: none;")

        self.status_pill = QLabel("Checking…")
        self.status_pill.setObjectName("StatusText")

        status_top.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        status_top.addWidget(self.status_pill, 1, Qt.AlignmentFlag.AlignVCenter)
        status_v.addLayout(status_top)

        self.status_device_sub = QLabel("")
        self.status_device_sub.setObjectName("StatusDeviceSub")
        self.status_device_sub.setContentsMargins(15, 0, 0, 0)
        status_v.addWidget(self.status_device_sub)

        nav_col.addWidget(status_wrap)

        root_layout.addWidget(app_sidebar)

        # ===================================================================
        # RIGHT CONTENT COLUMN — Full-width workspace + compact status bar
        # ===================================================================
        workspace_col = QVBoxLayout()
        workspace_col.setContentsMargins(0, 0, 0, 0)
        workspace_col.setSpacing(0)

        # MAIN STACK — 0: Home/Key Test | 1: Lighting | 2: Keybinds | 3: Macros | 4: Smart Utilities | 5: Settings
        self.main_stack = QStackedWidget()

        # --- Page 0: Home / Key Test (Full-width procedural keyboard + telemetry strip) ---
        keytest_wrapper = QWidget()
        kt_outer = QVBoxLayout(keytest_wrapper)
        kt_outer.setContentsMargins(20, 16, 20, 14)
        kt_outer.setSpacing(0)
        self.keytest_page = KeyTestPage()
        kt_outer.addWidget(self.keytest_page, 1)
        self.main_stack.addWidget(keytest_wrapper)

        # --- Page 1: Lighting (Mode List + Full-width Controls) ---
        lighting_page = QWidget()
        lighting_outer = QHBoxLayout(lighting_page)
        lighting_outer.setContentsMargins(0, 0, 0, 0)
        lighting_outer.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(206)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(4, 12, 4, 10)
        sidebar_layout.setSpacing(6)

        sb_header = QHBoxLayout()
        sb_header.setContentsMargins(8, 0, 8, 2)
        sb_title = QLabel("Lighting Modes")
        sb_title.setObjectName("SidebarTitle")
        sb_count = QLabel(f"{len(ALL_UI_MODES)}")
        sb_count.setObjectName("ControlHint")
        sb_header.addWidget(sb_title)
        sb_header.addStretch(1)
        sb_header.addWidget(sb_count)
        sidebar_layout.addLayout(sb_header)

        scroll = QScrollArea()
        scroll.setObjectName("ModeScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        list_container = QWidget()
        list_layout = QVBoxLayout(list_container)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(1)

        self.mode_rows: dict[int, ModeListRow] = {}
        for mode_id in ALL_UI_MODES:
            row = ModeListRow(mode_id, DEFAULT_MODE_NAMES[mode_id])
            row.clicked.connect(lambda _checked=False, m=mode_id: self._select_mode(m))
            self.mode_rows[mode_id] = row
            list_layout.addWidget(row)

        list_layout.addStretch(1)
        scroll.setWidget(list_container)
        sidebar_layout.addWidget(scroll, 1)
        lighting_outer.addWidget(sidebar)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(20, 16, 20, 14)
        right_layout.setSpacing(12)

        # Stacked Right Content (0: Standard, 1: Music Rhythm, 2: System Monitor)
        self.right_stack = QStackedWidget()
        self.right_stack.addWidget(self._build_standard_page())
        self.right_stack.addWidget(self._build_music_page())
        self.right_stack.addWidget(self._build_sysmon_page())
        right_layout.addWidget(self.right_stack, 1)

        lighting_outer.addWidget(right_panel, 1)
        self.main_stack.addWidget(lighting_page)

        # --- Page 2: Keybinds (Full-width) ---
        keybinds_wrapper = QWidget()
        kb_outer = QVBoxLayout(keybinds_wrapper)
        kb_outer.setContentsMargins(20, 14, 20, 12)
        kb_outer.setSpacing(0)
        self.keybinds_page = KeybindsPage()
        self.keybinds_page.data_changed.connect(self._on_keybinds_changed)
        self.keybinds_page.upload_requested.connect(self._on_upload_flash_requested)
        kb_outer.addWidget(self.keybinds_page, 1)
        self.main_stack.addWidget(keybinds_wrapper)

        # --- Page 3: Macros (Full-width) ---
        macros_wrapper = QWidget()
        mac_outer = QVBoxLayout(macros_wrapper)
        mac_outer.setContentsMargins(20, 14, 20, 12)
        mac_outer.setSpacing(0)
        self.macros_page = MacrosPage()
        self.macros_page.data_changed.connect(self._on_macros_changed)
        self.macros_page.upload_requested.connect(self._on_upload_flash_requested)
        self.macros_page.reset_macros_requested.connect(self._on_reset_macros_requested)
        mac_outer.addWidget(self.macros_page, 1)
        self.main_stack.addWidget(macros_wrapper)

        # --- Page 4: Smart Utilities (Full-width) ---
        utilities_wrapper = QWidget()
        util_outer = QVBoxLayout(utilities_wrapper)
        util_outer.setContentsMargins(20, 16, 20, 14)
        util_outer.setSpacing(0)
        util_page = self._build_utilities_page()
        util_outer.addWidget(util_page, 1)
        self.main_stack.addWidget(utilities_wrapper)

        # --- Page 5: Settings (Full-width) ---
        settings_wrapper = QWidget()
        set_outer = QVBoxLayout(settings_wrapper)
        set_outer.setContentsMargins(20, 16, 20, 14)
        set_outer.setSpacing(0)
        settings_page = self._build_settings_page()
        set_outer.addWidget(settings_page, 1)
        self.main_stack.addWidget(settings_wrapper)

        workspace_col.addWidget(self.main_stack, 1)

        # Shared Bottom Status Bar
        footer_bar = QFrame()
        footer_bar.setObjectName("FooterBar")
        footer_row = QHBoxLayout(footer_bar)
        footer_row.setContentsMargins(16, 6, 16, 6)
        self.footer_label = QLabel("Ready")
        self.footer_label.setObjectName("FooterStatus")
        self.reapply_btn = QPushButton("Apply")
        self.reapply_btn.setObjectName("IconButton")
        self.reapply_btn.setToolTip("Re-send active state to the keyboard")
        self.reapply_btn.clicked.connect(self._send_current_state)
        footer_row.addWidget(self.footer_label, 1)
        footer_row.addWidget(self.reapply_btn)
        workspace_col.addWidget(footer_bar)

        root_layout.addLayout(workspace_col, 1)

    def _build_standard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        hero_box = QVBoxLayout()
        hero_box.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hero_box.setSpacing(8)

        self.orb = CenterBacklightOrb()
        self.orb.toggled.connect(self._on_power_toggled)

        self.mode_hero_label = QLabel("Steady")
        self.mode_hero_label.setObjectName("ModeNameHero")
        self.mode_hero_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.mode_meta_label = QLabel("Mode 0x00   07 ff ff 00 04 02")
        self.mode_meta_label.setObjectName("ModeMetaHero")
        self.mode_meta_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        hero_box.addWidget(self.orb, 0, Qt.AlignmentFlag.AlignHCenter)
        hero_box.addWidget(self.mode_hero_label)
        hero_box.addWidget(self.mode_meta_label)

        layout.addStretch(1)
        layout.addLayout(hero_box)
        layout.addStretch(1)

        # Brightness & Speed Controls Card
        controls_card = QFrame()
        controls_card.setObjectName("ControlCard")
        controls_layout = QVBoxLayout(controls_card)
        controls_layout.setContentsMargins(20, 18, 20, 18)
        controls_layout.setSpacing(16)

        # Brightness
        b_block = QVBoxLayout()
        b_block.setSpacing(10)

        b_head = QHBoxLayout()
        b_lbl = QLabel("Brightness")
        b_lbl.setObjectName("ControlLabel")
        self.brightness_badge = QLabel("100%")
        self.brightness_badge.setObjectName("ValueBadge")
        b_head.addWidget(b_lbl)
        b_head.addStretch(1)
        b_head.addWidget(self.brightness_badge)
        b_block.addLayout(b_head)

        self.brightness_slider = QSlider(Qt.Orientation.Horizontal)
        self.brightness_slider.setRange(MIN_BRIGHTNESS, MAX_BRIGHTNESS)
        self.brightness_slider.setSingleStep(1)
        self.brightness_slider.setPageStep(1)
        self.brightness_slider.valueChanged.connect(self._on_brightness_changed)
        b_block.addWidget(self.brightness_slider)

        b_steps = QHBoxLayout()
        b_steps.setSpacing(8)
        self.brightness_buttons: dict[int, QPushButton] = {}
        for lvl in range(MIN_BRIGHTNESS, MAX_BRIGHTNESS + 1):
            btn = QPushButton(BRIGHTNESS_LABELS[lvl])
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=lvl: self._set_brightness(v))
            self.brightness_buttons[lvl] = btn
            b_steps.addWidget(btn)
        b_block.addLayout(b_steps)
        controls_layout.addLayout(b_block)

        # Speed (hidden on Steady / 0x00)
        self.speed_section = QWidget()
        speed_section_layout = QVBoxLayout(self.speed_section)
        speed_section_layout.setContentsMargins(0, 0, 0, 0)
        speed_section_layout.setSpacing(16)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background-color: #2a2a2a;")
        speed_section_layout.addWidget(divider)

        s_block = QVBoxLayout()
        s_block.setSpacing(10)

        s_head = QHBoxLayout()
        s_lbl = QLabel("Speed")
        s_lbl.setObjectName("ControlLabel")
        self.speed_badge = QLabel("3 / 5")
        self.speed_badge.setObjectName("ValueBadge")
        s_head.addWidget(s_lbl)
        s_head.addStretch(1)
        s_head.addWidget(self.speed_badge)
        s_block.addLayout(s_head)

        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(MIN_SPEED, MAX_SPEED)
        self.speed_slider.setSingleStep(1)
        self.speed_slider.setPageStep(1)
        self.speed_slider.valueChanged.connect(self._on_speed_changed)
        s_block.addWidget(self.speed_slider)

        s_steps = QHBoxLayout()
        s_steps.setSpacing(8)
        self.speed_buttons: dict[int, QPushButton] = {}
        for lvl in range(MIN_SPEED, MAX_SPEED + 1):
            btn = QPushButton(SPEED_LABELS[lvl])
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=lvl: self._set_speed(v))
            self.speed_buttons[lvl] = btn
            s_steps.addWidget(btn)
        s_block.addLayout(s_steps)
        speed_section_layout.addLayout(s_block)

        controls_layout.addWidget(self.speed_section)
        layout.addWidget(controls_card)
        return page

    def _build_music_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Interactive Mono 75 v1 Keyboard Live Visualizer Canvas
        self.kb_canvas = KeyboardVisualizerCanvas()
        self.kb_canvas.setMinimumHeight(230)
        self.kb_canvas.setMaximumHeight(360)
        self.kb_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.kb_canvas, 0)

        # Header + Start/Stop + Live Telemetry Row (fixed height so it never stretches on maximize)
        status_row = QHBoxLayout()
        status_row.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        m_title = QLabel("Music Rhythm")
        m_title.setObjectName("ModeNameHero")
        m_title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.music_meta_label = QLabel("Idle  (07 23 45 67 89 01 00)")
        self.music_meta_label.setObjectName("ModeMetaHero")
        self.music_meta_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title_col.addWidget(m_title)
        title_col.addWidget(self.music_meta_label)

        self.music_toggle_btn = QPushButton("Start Visualizer")
        self.music_toggle_btn.setObjectName("MusicToggleButton")
        self.music_toggle_btn.setCheckable(True)
        self.music_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.music_toggle_btn.clicked.connect(self._on_music_toggle_clicked)

        status_row.addLayout(title_col, 1)
        status_row.addWidget(self.music_toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(status_row, 0)

        # Live HID Level Meter Bar
        self.music_level_bar = LevelMeterBar()
        layout.addWidget(self.music_level_bar)

        # Music Controls Card (Mode 1/2 Selector + Amplitude + Frequency Rate)
        card = QFrame()
        card.setObjectName("ControlCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 14, 20, 14)
        card_layout.setSpacing(12)

        # --- Music Mode 1 / Music Mode 2 Segmented Selector ---
        sub_block = QVBoxLayout()
        sub_block.setSpacing(8)

        sub_head = QHBoxLayout()
        sub_lbl = QLabel("Visualizer Style")
        sub_lbl.setObjectName("ControlLabel")
        self.music_submode_hint = QLabel("All keys pulse uniformly")
        self.music_submode_hint.setObjectName("ControlHint")
        sub_head.addWidget(sub_lbl)
        sub_head.addSpacing(8)
        sub_head.addWidget(self.music_submode_hint)
        sub_head.addStretch(1)
        sub_block.addLayout(sub_head)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(8)
        self.music_submode_buttons: dict[int, QPushButton] = {}
        for sub_id, sub_label in MUSIC_SUBMODES.items():
            btn = QPushButton(sub_label)
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, s=sub_id: self._set_music_submode(s))
            self.music_submode_buttons[sub_id] = btn
            sub_row.addWidget(btn)
        sub_block.addLayout(sub_row)
        card_layout.addLayout(sub_block)

        divider_top = QFrame()
        divider_top.setFixedHeight(1)
        divider_top.setStyleSheet("background-color: #2a2a2a;")
        card_layout.addWidget(divider_top)

        # --- Amplitude (Sensitivity / Gain) ---
        a_block = QVBoxLayout()
        a_block.setSpacing(8)

        a_head = QHBoxLayout()
        a_lbl = QLabel("Amplitude")
        a_lbl.setObjectName("ControlLabel")
        a_hint = QLabel("Sensitivity / Gain")
        a_hint.setObjectName("ControlHint")
        self.amplitude_badge = QLabel("55%")
        self.amplitude_badge.setObjectName("ValueBadge")
        a_head.addWidget(a_lbl)
        a_head.addSpacing(8)
        a_head.addWidget(a_hint)
        a_head.addStretch(1)
        a_head.addWidget(self.amplitude_badge)
        a_block.addLayout(a_head)

        self.amplitude_slider = QSlider(Qt.Orientation.Horizontal)
        self.amplitude_slider.setRange(0, 100)
        self.amplitude_slider.setSingleStep(5)
        self.amplitude_slider.setPageStep(10)
        self.amplitude_slider.valueChanged.connect(self._on_amplitude_changed)
        a_block.addWidget(self.amplitude_slider)

        a_steps = QHBoxLayout()
        a_steps.setSpacing(8)
        self.amplitude_buttons: dict[int, QPushButton] = {}
        for label, val in AMPLITUDE_PRESETS:
            btn = QPushButton(label)
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=val: self._set_amplitude(v))
            self.amplitude_buttons[val] = btn
            a_steps.addWidget(btn)
        a_block.addLayout(a_steps)
        card_layout.addLayout(a_block)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background-color: #2a2a2a;")
        card_layout.addWidget(divider)

        # --- Frequency Rate (HID Update Interval in ms) ---
        f_block = QVBoxLayout()
        f_block.setSpacing(8)

        f_head = QHBoxLayout()
        f_lbl = QLabel("Frequency Rate")
        f_lbl.setObjectName("ControlLabel")
        f_hint = QLabel("HID Update Interval (ms)")
        f_hint.setObjectName("ControlHint")
        self.freq_rate_badge = QLabel("66 ms")
        self.freq_rate_badge.setObjectName("ValueBadge")
        f_head.addWidget(f_lbl)
        f_head.addSpacing(8)
        f_head.addWidget(f_hint)
        f_head.addStretch(1)
        f_head.addWidget(self.freq_rate_badge)
        f_block.addLayout(f_head)

        self.freq_rate_slider = QSlider(Qt.Orientation.Horizontal)
        self.freq_rate_slider.setRange(MUSIC_AUDIO_MIN_INTERVAL_MS, MUSIC_AUDIO_MAX_INTERVAL_MS)
        self.freq_rate_slider.setSingleStep(1)
        self.freq_rate_slider.setPageStep(10)
        self.freq_rate_slider.valueChanged.connect(self._on_freq_rate_changed)
        f_block.addWidget(self.freq_rate_slider)

        f_steps = QHBoxLayout()
        f_steps.setSpacing(8)
        self.freq_rate_buttons: dict[int, QPushButton] = {}
        for label, val in FREQ_RATE_PRESETS:
            btn = QPushButton(label)
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=val: self._set_freq_rate(v))
            self.freq_rate_buttons[val] = btn
            f_steps.addWidget(btn)
        f_block.addLayout(f_steps)
        card_layout.addLayout(f_block)

        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(card, 0)
        layout.addStretch(1)
        return page

    def _build_sysmon_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Live 75% Keyboard Preview Canvas (uniform bottom-to-top row meter = Music Mode 2)
        self.sysmon_kb_canvas = KeyboardVisualizerCanvas()
        self.sysmon_kb_canvas.set_music_submode(MUSIC_SUBMODE_2)
        self.sysmon_kb_canvas.setMinimumHeight(230)
        self.sysmon_kb_canvas.setMaximumHeight(360)
        self.sysmon_kb_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.sysmon_kb_canvas, 0)

        # Header + Live Percentage Readout + Start/Stop Toggle (fixed height so it never stretches)
        status_row = QHBoxLayout()
        status_row.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.sysmon_readout_label = QLabel("CPU: 0%")
        self.sysmon_readout_label.setObjectName("ModeNameHero")
        self.sysmon_readout_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.sysmon_meta_label = QLabel("Idle  (07 23 45 67 89 02 00)")
        self.sysmon_meta_label.setObjectName("ModeMetaHero")
        self.sysmon_meta_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title_col.addWidget(self.sysmon_readout_label)
        title_col.addWidget(self.sysmon_meta_label)

        self.sysmon_toggle_btn = QPushButton("Start Monitor")
        self.sysmon_toggle_btn.setObjectName("MusicToggleButton")
        self.sysmon_toggle_btn.setCheckable(True)
        self.sysmon_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sysmon_toggle_btn.clicked.connect(self._on_sysmon_toggle_clicked)

        status_row.addLayout(title_col, 1)
        status_row.addWidget(self.sysmon_toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(status_row, 0)

        # Live Level Meter Bar
        self.sysmon_level_bar = LevelMeterBar()
        layout.addWidget(self.sysmon_level_bar)

        # System Monitor Controls Card
        card = QFrame()
        card.setObjectName("ControlCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 18, 20, 18)
        card_layout.setSpacing(14)

        m_head = QHBoxLayout()
        m_lbl = QLabel("Metric Source")
        m_lbl.setObjectName("ControlLabel")
        self.sysmon_detail_badge = QLabel("15 FPS · Music Mode 2")
        self.sysmon_detail_badge.setObjectName("ValueBadge")
        m_head.addWidget(m_lbl)
        m_head.addStretch(1)
        m_head.addWidget(self.sysmon_detail_badge)
        card_layout.addLayout(m_head)

        self.sysmon_metric_combo = QComboBox()
        self.sysmon_metric_combo.setObjectName("MetricCombo")
        self.sysmon_metric_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sysmon_metric_combo.addItem("CPU Usage (%)", "cpu")
        self.sysmon_metric_combo.addItem("RAM Usage (%)", "ram")
        self.sysmon_metric_combo.addItem("Battery Level (%)", "battery")
        self.sysmon_metric_combo.addItem("CPU Temperature (°C)", "temp")
        self.sysmon_metric_combo.addItem("Typing Speed (WPM)", "wpm")
        self.sysmon_metric_combo.addItem("Network Speed (Mbps)", "net")
        self.sysmon_metric_combo.currentIndexChanged.connect(self._on_sysmon_metric_changed)
        card_layout.addWidget(self.sysmon_metric_combo)

        # --- Temp Alert Limit (visible only when CPU Temperature is selected) ---
        self.sysmon_temp_limit_section = QWidget()
        t_sec_layout = QVBoxLayout(self.sysmon_temp_limit_section)
        t_sec_layout.setContentsMargins(0, 0, 0, 0)
        t_sec_layout.setSpacing(10)

        t_div = QFrame()
        t_div.setFixedHeight(1)
        t_div.setStyleSheet("background-color: #2a2a2a;")
        t_sec_layout.addWidget(t_div)

        t_head = QHBoxLayout()
        t_lbl = QLabel("Temp Limit (°C)")
        t_lbl.setObjectName("ControlLabel")
        t_hint = QLabel(f"Scale {int(TEMP_BASELINE_C)}°C → limit · ≥ limit flashes 2 Hz")
        t_hint.setObjectName("ControlHint")
        self.temp_limit_badge = QLabel("80°C")
        self.temp_limit_badge.setObjectName("ValueBadge")
        t_head.addWidget(t_lbl)
        t_head.addSpacing(8)
        t_head.addWidget(t_hint)
        t_head.addStretch(1)
        t_head.addWidget(self.temp_limit_badge)
        t_sec_layout.addLayout(t_head)

        self.temp_limit_slider = QSlider(Qt.Orientation.Horizontal)
        self.temp_limit_slider.setRange(TEMP_LIMIT_MIN_C, TEMP_LIMIT_MAX_C)
        self.temp_limit_slider.setSingleStep(1)
        self.temp_limit_slider.setPageStep(5)
        self.temp_limit_slider.valueChanged.connect(self._on_temp_limit_changed)
        t_sec_layout.addWidget(self.temp_limit_slider)

        t_steps = QHBoxLayout()
        t_steps.setSpacing(8)
        self.temp_limit_buttons: dict[int, QPushButton] = {}
        for label, val in TEMP_LIMIT_PRESETS:
            btn = QPushButton(label)
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=val: self._set_temp_limit(v))
            self.temp_limit_buttons[val] = btn
            t_steps.addWidget(btn)
        t_sec_layout.addLayout(t_steps)

        card_layout.addWidget(self.sysmon_temp_limit_section)

        # --- Target WPM (visible only when Typing Speed is selected) ---
        self.sysmon_wpm_section = QWidget()
        w_sec_layout = QVBoxLayout(self.sysmon_wpm_section)
        w_sec_layout.setContentsMargins(0, 0, 0, 0)
        w_sec_layout.setSpacing(10)

        w_div = QFrame()
        w_div.setFixedHeight(1)
        w_div.setStyleSheet("background-color: #2a2a2a;")
        w_sec_layout.addWidget(w_div)

        w_head = QHBoxLayout()
        w_lbl = QLabel("Target Speed (100%)")
        w_lbl.setObjectName("ControlLabel")
        w_hint = QLabel("Rolling 5s window · smooth decay")
        w_hint.setObjectName("ControlHint")
        self.wpm_target_badge = QLabel("100 WPM")
        self.wpm_target_badge.setObjectName("ValueBadge")
        w_head.addWidget(w_lbl)
        w_head.addSpacing(8)
        w_head.addWidget(w_hint)
        w_head.addStretch(1)
        w_head.addWidget(self.wpm_target_badge)
        w_sec_layout.addLayout(w_head)

        self.wpm_target_slider = QSlider(Qt.Orientation.Horizontal)
        self.wpm_target_slider.setRange(WPM_TARGET_MIN, WPM_TARGET_MAX)
        self.wpm_target_slider.setSingleStep(5)
        self.wpm_target_slider.setPageStep(10)
        self.wpm_target_slider.valueChanged.connect(self._on_wpm_target_changed)
        w_sec_layout.addWidget(self.wpm_target_slider)

        w_steps = QHBoxLayout()
        w_steps.setSpacing(8)
        self.wpm_target_buttons: dict[int, QPushButton] = {}
        for label, val in WPM_TARGET_PRESETS:
            btn = QPushButton(label)
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=val: self._set_wpm_target(v))
            self.wpm_target_buttons[val] = btn
            w_steps.addWidget(btn)
        w_sec_layout.addLayout(w_steps)
        card_layout.addWidget(self.sysmon_wpm_section)

        # --- Max Network Scale (visible only when Network Speed is selected) ---
        self.sysmon_net_section = QWidget()
        n_sec_layout = QVBoxLayout(self.sysmon_net_section)
        n_sec_layout.setContentsMargins(0, 0, 0, 0)
        n_sec_layout.setSpacing(10)

        n_div = QFrame()
        n_div.setFixedHeight(1)
        n_div.setStyleSheet("background-color: #2a2a2a;")
        n_sec_layout.addWidget(n_div)

        n_head = QHBoxLayout()
        n_lbl = QLabel("Max Scale (100%)")
        n_lbl.setObjectName("ControlLabel")
        n_hint = QLabel("Combined upload + download")
        n_hint.setObjectName("ControlHint")
        self.net_max_badge = QLabel("50 Mbps")
        self.net_max_badge.setObjectName("ValueBadge")
        n_head.addWidget(n_lbl)
        n_head.addSpacing(8)
        n_head.addWidget(n_hint)
        n_head.addStretch(1)
        n_head.addWidget(self.net_max_badge)
        n_sec_layout.addLayout(n_head)

        self.net_max_slider = QSlider(Qt.Orientation.Horizontal)
        self.net_max_slider.setRange(NET_MAX_MIN_MBPS, min(500, NET_MAX_MAX_MBPS))
        self.net_max_slider.setSingleStep(5)
        self.net_max_slider.setPageStep(25)
        self.net_max_slider.valueChanged.connect(self._on_net_max_changed)
        n_sec_layout.addWidget(self.net_max_slider)

        n_steps = QHBoxLayout()
        n_steps.setSpacing(8)
        self.net_max_buttons: dict[int, QPushButton] = {}
        for label, val in NET_MAX_PRESETS:
            btn = QPushButton(label)
            btn.setObjectName("StepButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=val: self._set_net_max_mbps(v))
            self.net_max_buttons[val] = btn
            n_steps.addWidget(btn)
        n_sec_layout.addLayout(n_steps)
        card_layout.addWidget(self.sysmon_net_section)

        self.sysmon_hint_label = QLabel(
            "Streams live system percentage (0%–100%) to the keyboard using Music Mode 2 "
            "(bottom row 5 → top row 0) with smooth row transitions."
        )
        self.sysmon_hint_label.setObjectName("ControlHint")
        self.sysmon_hint_label.setWordWrap(True)
        card_layout.addWidget(self.sysmon_hint_label)

        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(card, 0)
        layout.addStretch(1)
        return page

    @staticmethod
    def _app_rule_target_options() -> list[tuple[str, str]]:
        """Ordered list of (target_id, display_label) options for App-Aware Auto-Switch."""
        opts: list[tuple[str, str]] = [
            (f"mode:{m_id}", f"Lighting: {DEFAULT_MODE_NAMES[m_id]}")
            for m_id in MODE_ORDER
        ]
        opts.extend(
            [
                ("music:1", "Music Mode 1 (Pulse)"),
                ("music:2", "Music Mode 2 (Row Meter)"),
                ("sysmon:cpu", "Meter: CPU Usage"),
                ("sysmon:ram", "Meter: RAM Usage"),
                ("sysmon:battery", "Meter: Battery Level"),
                ("sysmon:temp", "Meter: Temp Monitor"),
                ("sysmon:wpm", "Meter: Typing WPM"),
                ("sysmon:net", "Meter: Network Traffic"),
            ]
        )
        return opts

    @classmethod
    def _app_rule_target_label(cls, target: str) -> str:
        for tid, lbl in cls._app_rule_target_options():
            if tid == target:
                return lbl
        return target

    @staticmethod
    def _make_util_divider() -> QFrame:
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: #2a2a2a;")
        return div

    def _build_utilities_page(self) -> QWidget:
        page = QWidget()
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Live 75% Keyboard Preview synced to whichever overlay fires
        self.util_kb_canvas = KeyboardVisualizerCanvas()
        self.util_kb_canvas.set_music_submode(MUSIC_SUBMODE_2)
        self.util_kb_canvas.setMinimumHeight(250)
        self.util_kb_canvas.setMaximumHeight(360)
        layout.addWidget(self.util_kb_canvas, 2)

        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        u_title = QLabel("Smart Utilities")
        u_title.setObjectName("ModeNameHero")
        self.util_meta_label = QLabel(
            "Priority: Overheat > Vol/Brightness OSD > Mic/Notif/Battery > Auto-Dim > Active/App-Aware"
        )
        self.util_meta_label.setObjectName("ModeMetaHero")
        title_col.addWidget(u_title)
        title_col.addWidget(self.util_meta_label)

        self.util_restore_badge = QLabel("Active: Steady")
        self.util_restore_badge.setObjectName("ValueBadge")
        header_row.addLayout(title_col, 1)
        header_row.addWidget(self.util_restore_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header_row)

        # Scrollable container for all 7 background utilities + App Rules
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll_host = QWidget()
        scroll_host.setStyleSheet("background: transparent;")
        scroll_layout = QVBoxLayout(scroll_host)
        scroll_layout.setContentsMargins(0, 0, 6, 8)
        scroll_layout.setSpacing(12)

        card = QFrame()
        card.setObjectName("ControlCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 16, 20, 16)
        card_layout.setSpacing(12)

        # 1. Physical Volume OSD
        vol_block = QVBoxLayout()
        vol_block.setSpacing(4)
        vol_top = QHBoxLayout()
        self.vol_osd_check = QCheckBox("Physical Volume OSD")
        self.vol_osd_check.setObjectName("UtilCheck")
        self.vol_osd_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vol_osd_check.toggled.connect(self._on_vol_osd_toggled)
        self.vol_osd_status = QLabel("Disabled")
        self.vol_osd_status.setObjectName("ControlHint")
        vol_top.addWidget(self.vol_osd_check)
        vol_top.addStretch(1)
        vol_top.addWidget(self.vol_osd_status)
        vol_sub = QLabel("Shows 0%–100% volume on the 6 rows (Music Mode 2) for 2s on change.")
        vol_sub.setObjectName("ControlHint")
        vol_block.addLayout(vol_top)
        vol_block.addWidget(vol_sub)
        card_layout.addLayout(vol_block)

        card_layout.addWidget(self._make_util_divider())

        # 2. Screen Brightness OSD
        bri_block = QVBoxLayout()
        bri_block.setSpacing(4)
        bri_top = QHBoxLayout()
        self.bri_osd_check = QCheckBox("Screen Brightness OSD")
        self.bri_osd_check.setObjectName("UtilCheck")
        self.bri_osd_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bri_osd_check.toggled.connect(self._on_bri_osd_toggled)
        self.bri_osd_status = QLabel("Disabled")
        self.bri_osd_status.setObjectName("ControlHint")
        bri_top.addWidget(self.bri_osd_check)
        bri_top.addStretch(1)
        bri_top.addWidget(self.bri_osd_status)
        bri_sub = QLabel("Shows 0%–100% display brightness on the 6 rows (Music Mode 2) for 2s on change.")
        bri_sub.setObjectName("ControlHint")
        bri_block.addLayout(bri_top)
        bri_block.addWidget(bri_sub)
        card_layout.addLayout(bri_block)

        card_layout.addWidget(self._make_util_divider())

        # 3. Notification Flasher
        notif_block = QVBoxLayout()
        notif_block.setSpacing(4)
        notif_top = QHBoxLayout()
        self.notif_flash_check = QCheckBox("Notification Flasher")
        self.notif_flash_check.setObjectName("UtilCheck")
        self.notif_flash_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.notif_flash_check.toggled.connect(self._on_notif_flash_toggled)
        self.notif_status = QLabel("Disabled")
        self.notif_status.setObjectName("ControlHint")
        test_flash_btn = QPushButton("Test Breath")
        test_flash_btn.setObjectName("IconButton")
        test_flash_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_flash_btn.clicked.connect(self._on_test_flash_clicked)
        notif_top.addWidget(self.notif_flash_check)
        notif_top.addStretch(1)
        notif_top.addWidget(self.notif_status)
        notif_top.addSpacing(8)
        notif_top.addWidget(test_flash_btn)
        notif_sub = QLabel("Short smooth slow breath (~2.8s, 1:1 synced) on desktop notifications, then auto-restores.")
        notif_sub.setObjectName("ControlHint")
        notif_block.addLayout(notif_top)
        notif_block.addWidget(notif_sub)
        card_layout.addLayout(notif_block)

        card_layout.addWidget(self._make_util_divider())

        # 4. Charger & Low Battery Alert
        batt_block = QVBoxLayout()
        batt_block.setSpacing(4)
        batt_top = QHBoxLayout()
        self.battery_alert_check = QCheckBox("Charger && Low Battery Alert")
        self.battery_alert_check.setObjectName("UtilCheck")
        self.battery_alert_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.battery_alert_check.toggled.connect(self._on_battery_alert_toggled)
        self.battery_alert_status = QLabel("Disabled")
        self.battery_alert_status.setObjectName("ControlHint")
        low_lbl = QLabel("Low ≤")
        low_lbl.setObjectName("ControlHint")
        self.low_battery_spin = QSpinBox()
        self.low_battery_spin.setObjectName("IdleSpin")
        self.low_battery_spin.setRange(5, 50)
        self.low_battery_spin.setSuffix("%")
        self.low_battery_spin.valueChanged.connect(self._on_low_battery_changed)
        batt_top.addWidget(self.battery_alert_check)
        batt_top.addStretch(1)
        batt_top.addWidget(self.battery_alert_status)
        batt_top.addSpacing(8)
        batt_top.addWidget(low_lbl)
        batt_top.addWidget(self.low_battery_spin)
        batt_sub = QLabel(
            "Rising 0%→100% sweep (~1.5s, Mode 2) when plugged in; 2 slow blinks (Mode 1) every 3 min when low & unplugged."
        )
        batt_sub.setObjectName("ControlHint")
        batt_sub.setWordWrap(True)
        batt_block.addLayout(batt_top)
        batt_block.addWidget(batt_sub)
        card_layout.addLayout(batt_block)

        card_layout.addWidget(self._make_util_divider())

        # 5. Mic Mute Flasher
        mic_block = QVBoxLayout()
        mic_block.setSpacing(4)
        mic_top = QHBoxLayout()
        self.mic_mute_check = QCheckBox("Mic Mute Flasher")
        self.mic_mute_check.setObjectName("UtilCheck")
        self.mic_mute_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_mute_check.toggled.connect(self._on_mic_mute_toggled)
        self.mic_mute_status = QLabel("Disabled")
        self.mic_mute_status.setObjectName("ControlHint")
        mic_top.addWidget(self.mic_mute_check)
        mic_top.addStretch(1)
        mic_top.addWidget(self.mic_mute_status)
        mic_sub = QLabel(
            "Flashes 2 quick blinks (150ms) when mic is muted and 1 quick blink when unmuted (Music Mode 1)."
        )
        mic_sub.setObjectName("ControlHint")
        mic_block.addLayout(mic_top)
        mic_block.addWidget(mic_sub)
        card_layout.addLayout(mic_block)

        card_layout.addWidget(self._make_util_divider())

        # 6. Auto-Dim Idle
        idle_block = QVBoxLayout()
        idle_block.setSpacing(4)
        idle_top = QHBoxLayout()
        self.auto_dim_check = QCheckBox("Auto-Dim Idle")
        self.auto_dim_check.setObjectName("UtilCheck")
        self.auto_dim_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto_dim_check.toggled.connect(self._on_auto_dim_toggled)
        idle_lbl = QLabel("Timeout:")
        idle_lbl.setObjectName("ControlHint")
        self.idle_minutes_spin = QSpinBox()
        self.idle_minutes_spin.setObjectName("IdleSpin")
        self.idle_minutes_spin.setRange(1, 60)
        self.idle_minutes_spin.setSuffix(" min")
        self.idle_minutes_spin.valueChanged.connect(self._on_idle_minutes_changed)
        idle_top.addWidget(self.auto_dim_check)
        idle_top.addStretch(1)
        idle_top.addWidget(idle_lbl)
        idle_top.addWidget(self.idle_minutes_spin)
        self.auto_dim_status = QLabel("Disabled · 1 slow dim breath every 10s when idle, wakes instantly on any key.")
        self.auto_dim_status.setObjectName("ControlHint")
        idle_block.addLayout(idle_top)
        idle_block.addWidget(self.auto_dim_status)
        card_layout.addLayout(idle_block)

        card_layout.addWidget(self._make_util_divider())

        # 7. App-Aware Auto-Switch (Active Window Rules)
        app_block = QVBoxLayout()
        app_block.setSpacing(8)
        app_top = QHBoxLayout()
        self.app_aware_check = QCheckBox("App-Aware Auto-Switch")
        self.app_aware_check.setObjectName("UtilCheck")
        self.app_aware_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.app_aware_check.toggled.connect(self._on_app_aware_toggled)
        self.app_aware_status = QLabel("Disabled")
        self.app_aware_status.setObjectName("ControlHint")
        app_top.addWidget(self.app_aware_check)
        app_top.addStretch(1)
        app_top.addWidget(self.app_aware_status)
        app_sub = QLabel(
            "Automatically switch lighting mode / active meter / profile when a matching app is focused, and restore when leaving."
        )
        app_sub.setObjectName("ControlHint")
        app_sub.setWordWrap(True)
        app_block.addLayout(app_top)
        app_block.addWidget(app_sub)

        # Compact inline Add Rule bar
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.app_rule_kw_input = QLineEdit()
        self.app_rule_kw_input.setObjectName("DarkInput")
        self.app_rule_kw_input.setPlaceholderText("App keyword (e.g. spotify, code, minecraft)")
        self.app_rule_kw_input.returnPressed.connect(self._on_add_app_rule_clicked)

        self.app_rule_target_combo = QComboBox()
        self.app_rule_target_combo.setObjectName("DarkCombo")
        self.app_rule_target_combo.setMinimumWidth(180)
        for tid, lbl in self._app_rule_target_options():
            self.app_rule_target_combo.addItem(lbl, tid)

        self.app_rule_profile_combo = QComboBox()
        self.app_rule_profile_combo.setObjectName("DarkCombo")
        self.app_rule_profile_combo.setMinimumWidth(145)

        add_rule_btn = QPushButton("+ Add Rule")
        add_rule_btn.setObjectName("IconButton")
        add_rule_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_rule_btn.clicked.connect(self._on_add_app_rule_clicked)

        add_row.addWidget(self.app_rule_kw_input, 2)
        add_row.addWidget(self.app_rule_target_combo, 2)
        add_row.addWidget(self.app_rule_profile_combo, 1)
        add_row.addWidget(add_rule_btn, 0)
        app_block.addLayout(add_row)

        # Compact list of saved App Rules
        self.app_rules_list_container = QWidget()
        self.app_rules_list_layout = QVBoxLayout(self.app_rules_list_container)
        self.app_rules_list_layout.setContentsMargins(0, 2, 0, 0)
        self.app_rules_list_layout.setSpacing(6)
        app_block.addWidget(self.app_rules_list_container)

        card_layout.addLayout(app_block)

        scroll_layout.addWidget(card)
        scroll_layout.addStretch(1)
        scroll.setWidget(scroll_host)
        layout.addWidget(scroll, 3)
        return page

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        outer_lay = QVBoxLayout(page)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(12)

        # Header
        s_title = QLabel("Settings")
        s_title.setObjectName("ModeNameHero")
        outer_lay.addWidget(s_title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        scroll_host = QWidget()
        scroll_host.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(scroll_host)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(14)

        # 1. Device & Storage Info Card
        dev_card = QFrame()
        dev_card.setObjectName("ControlCard")
        dev_layout = QVBoxLayout(dev_card)
        dev_layout.setContentsMargins(20, 16, 20, 16)
        dev_layout.setSpacing(12)

        dev_head = QHBoxLayout()
        dev_lbl = QLabel("Device & Configuration")
        dev_lbl.setObjectName("ControlLabel")
        dev_refresh_btn = QPushButton("Refresh Connection")
        dev_refresh_btn.setObjectName("IconButton")
        dev_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        dev_refresh_btn.clicked.connect(self.refresh_device_status)
        dev_head.addWidget(dev_lbl)
        dev_head.addStretch(1)
        dev_head.addWidget(dev_refresh_btn)
        dev_layout.addLayout(dev_head)

        self.settings_device_label = QLabel("Checking keyboard connection…")
        self.settings_device_label.setObjectName("ModeMetaHero")
        self.settings_device_label.setWordWrap(True)
        dev_layout.addWidget(self.settings_device_label)

        cfg_lbl = QLabel(f"Config file: {get_config_path()}")
        cfg_lbl.setObjectName("ControlHint")
        cfg_lbl.setWordWrap(True)
        dev_layout.addWidget(cfg_lbl)

        # USB Reconnect Boot Delay control (default 5.0s, range 1.0s–10.0s)
        boot_row = QHBoxLayout()
        boot_row.setSpacing(12)
        boot_col = QVBoxLayout()
        boot_col.setSpacing(2)
        boot_lbl = QLabel("USB Reconnect Boot Delay")
        boot_lbl.setObjectName("ControlLabel")
        boot_hint = QLabel(
            "Wait time after USB replug before sending HID restore commands "
            "(Mono 75 v1 firmware needs ~5.0s to finish power-on initialization)."
        )
        boot_hint.setObjectName("ControlHint")
        boot_hint.setWordWrap(True)
        boot_col.addWidget(boot_lbl)
        boot_col.addWidget(boot_hint)

        self.boot_delay_spin = QDoubleSpinBox()
        self.boot_delay_spin.setObjectName("IdleSpin")
        self.boot_delay_spin.setRange(1.0, 10.0)
        self.boot_delay_spin.setSingleStep(0.5)
        self.boot_delay_spin.setDecimals(1)
        self.boot_delay_spin.setSuffix(" s")
        self.boot_delay_spin.setValue(self.usb_reconnect_boot_delay)
        self.boot_delay_spin.setToolTip("MCU boot grace period on USB hotplug (1.0s – 10.0s)")
        self.boot_delay_spin.valueChanged.connect(self._on_boot_delay_changed)

        boot_row.addLayout(boot_col, 1)
        boot_row.addWidget(self.boot_delay_spin, 0, Qt.AlignmentFlag.AlignVCenter)
        dev_layout.addLayout(boot_row)

        layout.addWidget(dev_card)

        # 2. Desktop & System Tray Card
        desk_card = QFrame()
        desk_card.setObjectName("ControlCard")
        desk_layout = QVBoxLayout(desk_card)
        desk_layout.setContentsMargins(20, 16, 20, 16)
        desk_layout.setSpacing(12)

        desk_lbl = QLabel("Desktop & System Tray")
        desk_lbl.setObjectName("ControlLabel")
        desk_layout.addWidget(desk_lbl)

        self.minimize_tray_check = QCheckBox("Minimize to System Tray on Close")
        self.minimize_tray_check.setObjectName("UtilCheck")
        self.minimize_tray_check.setChecked(self.minimize_to_tray)
        self.minimize_tray_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.minimize_tray_check.toggled.connect(self._on_minimize_tray_toggled)
        desk_layout.addWidget(self.minimize_tray_check)

        tray_hint = QLabel(
            "Closing the window hides it to the system tray so Smart Utilities stay active."
        )
        tray_hint.setObjectName("ControlHint")
        tray_hint.setWordWrap(True)
        desk_layout.addWidget(tray_hint)

        tray_div = QFrame()
        tray_div.setFixedHeight(1)
        tray_div.setStyleSheet("background-color: #2a2a2a;")
        desk_layout.addWidget(tray_div)

        self.autostart_check = QCheckBox("Start Automatically on Login")
        self.autostart_check.setObjectName("UtilCheck")
        self.autostart_check.setChecked(is_autostart_enabled())
        self.autostart_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.autostart_check.toggled.connect(self._on_autostart_toggled)
        desk_layout.addWidget(self.autostart_check)

        autostart_hint = QLabel(
            "Launches minimized in the system tray when you log in (--minimized)."
        )
        autostart_hint.setObjectName("ControlHint")
        autostart_hint.setWordWrap(True)
        desk_layout.addWidget(autostart_hint)

        launch_div = QFrame()
        launch_div.setFixedHeight(1)
        launch_div.setStyleSheet("background-color: #2a2a2a;")
        desk_layout.addWidget(launch_div)

        launch_row = QHBoxLayout()
        launch_row.setSpacing(12)
        launch_col = QVBoxLayout()
        launch_col.setSpacing(2)
        launch_lbl = QLabel("Application Launcher (.desktop)")
        launch_lbl.setObjectName("ControlLabel")
        self.launcher_status_lbl = QLabel(
            "Installed in ~/.local/share/applications/vortex-mono75.desktop"
            if is_linux_launcher_installed()
            else "Install desktop entry & SVG icon for KDE Plasma / application menu."
        )
        self.launcher_status_lbl.setObjectName("ControlHint")
        self.launcher_status_lbl.setWordWrap(True)
        launch_col.addWidget(launch_lbl)
        launch_col.addWidget(self.launcher_status_lbl)

        self.install_launcher_btn = QPushButton(
            "Reinstall Launcher" if is_linux_launcher_installed() else "Install Launcher"
        )
        self.install_launcher_btn.setObjectName("IconButton")
        self.install_launcher_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.install_launcher_btn.clicked.connect(self._on_install_launcher_clicked)

        launch_row.addLayout(launch_col, 1)
        launch_row.addWidget(self.install_launcher_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        desk_layout.addLayout(launch_row)

        layout.addWidget(desk_card)

        # 3. Active Profile Management Card
        prof_card = QFrame()
        prof_card.setObjectName("ControlCard")
        prof_layout = QVBoxLayout(prof_card)
        prof_layout.setContentsMargins(20, 16, 20, 16)
        prof_layout.setSpacing(12)

        p_head = QHBoxLayout()
        p_lbl = QLabel("Active Profile")
        p_lbl.setObjectName("ControlLabel")
        self.settings_profile_badge = QLabel("Default")
        self.settings_profile_badge.setObjectName("ValueBadge")
        p_head.addWidget(p_lbl)
        p_head.addStretch(1)
        p_head.addWidget(self.settings_profile_badge)
        prof_layout.addLayout(p_head)

        # Profile selector + New / Delete buttons (moved here from top menu bar)
        p_sel_row = QHBoxLayout()
        p_sel_row.setSpacing(8)
        self.profile_combo = QComboBox()
        self.profile_combo.setObjectName("MetricCombo")
        self.profile_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.profile_combo.currentTextChanged.connect(self._on_profile_changed)

        self.add_profile_btn = QPushButton("+ New Profile")
        self.add_profile_btn.setObjectName("IconButton")
        self.add_profile_btn.setToolTip("Create new profile")
        self.add_profile_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_profile_btn.clicked.connect(self._on_add_profile)

        self.del_profile_btn = QPushButton("Delete Profile")
        self.del_profile_btn.setObjectName("IconButton")
        self.del_profile_btn.setToolTip("Delete current profile")
        self.del_profile_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_profile_btn.clicked.connect(self._on_delete_profile)

        p_sel_row.addWidget(self.profile_combo, 1)
        p_sel_row.addWidget(self.add_profile_btn)
        p_sel_row.addWidget(self.del_profile_btn)
        prof_layout.addLayout(p_sel_row)

        self.settings_profile_meta = QLabel("0 keybinds · 0 macros")
        self.settings_profile_meta.setObjectName("ControlHint")
        prof_layout.addWidget(self.settings_profile_meta)

        layout.addWidget(prof_card)

        # 3. Danger Zone — Factory Reset Card
        danger_card = QFrame()
        danger_card.setObjectName("ControlCard")
        danger_layout = QVBoxLayout(danger_card)
        danger_layout.setContentsMargins(20, 18, 20, 18)
        danger_layout.setSpacing(12)

        dz_top = QHBoxLayout()
        dz_col = QVBoxLayout()
        dz_col.setSpacing(4)
        dz_title = QLabel("Factory Reset Keyboard")
        dz_title.setObjectName("ControlLabel")
        dz_desc = QLabel(
            "Sends the firmware Factory Reset command (07 f0 aa 00) to wipe all onboard "
            "key remaps, macros, and restore default keyboard lighting."
        )
        dz_desc.setObjectName("ControlHint")
        dz_desc.setWordWrap(True)
        dz_col.addWidget(dz_title)
        dz_col.addWidget(dz_desc)

        self.settings_factory_reset_btn = QPushButton("Factory Reset")
        self.settings_factory_reset_btn.setObjectName("DangerButton")
        self.settings_factory_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_factory_reset_btn.setToolTip("Send 07 f0 aa 00 to restore keyboard firmware defaults")
        self.settings_factory_reset_btn.clicked.connect(self._on_factory_reset_requested)

        dz_top.addLayout(dz_col, 1)
        dz_top.addSpacing(16)
        dz_top.addWidget(self.settings_factory_reset_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        danger_layout.addLayout(dz_top)

        layout.addWidget(danger_card)

        # 5. About & Creator Credit Card
        about_card = QFrame()
        about_card.setObjectName("ControlCard")
        about_layout = QHBoxLayout(about_card)
        about_layout.setContentsMargins(20, 14, 20, 14)
        about_layout.setSpacing(12)

        about_col = QVBoxLayout()
        about_col.setSpacing(2)
        about_title = QLabel("About")
        about_title.setObjectName("ControlLabel")
        about_sub = QLabel(
            f"VortexSeries Mono 75 v1 Control Center · v{APP_VERSION} · MIT License"
        )
        about_sub.setObjectName("ControlHint")
        about_col.addWidget(about_title)
        about_col.addWidget(about_sub)

        self.creator_credit_btn = QPushButton("Created by ItzNeyruu")
        self.creator_credit_btn.setObjectName("CreditLink")
        self.creator_credit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.creator_credit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.creator_credit_btn.setToolTip(CREATOR_GITHUB_URL)
        self.creator_credit_btn.clicked.connect(
            lambda _checked=False: QDesktopServices.openUrl(QUrl(CREATOR_GITHUB_URL))
        )

        about_layout.addLayout(about_col, 1)
        about_layout.addWidget(self.creator_credit_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(about_card)

        layout.addStretch(1)
        scroll.setWidget(scroll_host)
        outer_lay.addWidget(scroll, 1)
        return page

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("["), self, activated=lambda: self._step_mode(-1))
        QShortcut(QKeySequence("]"), self, activated=lambda: self._step_mode(1))
        QShortcut(QKeySequence("Up"), self, activated=lambda: self._step_mode(-1))
        QShortcut(QKeySequence("Down"), self, activated=lambda: self._step_mode(1))
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self._switch_tab(0))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self._switch_tab(1))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self._switch_tab(2))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self._switch_tab(3))
        QShortcut(QKeySequence("Ctrl+5"), self, activated=lambda: self._switch_tab(4))
        QShortcut(QKeySequence("Ctrl+6"), self, activated=lambda: self._switch_tab(5))
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self._toggle_active_power)

    def _switch_tab(self, tab_index: int) -> None:
        self.active_tab = max(0, min(5, int(tab_index)))
        self.keytest_page.set_active(self.active_tab == 0)
        self._sync_ui_from_state()

    def eventFilter(self, watched: Any, event: Any) -> bool:
        if (
            self.active_tab == 0
            and event.type()
            in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride)
            and self.isVisible()
        ):
            # Capture special keys (Tab, Esc, Space, Enter, Arrows, Modifiers) cleanly on Key Test
            if self.keytest_page.handle_qt_key_event(event):
                return True
        return super().eventFilter(watched, event)

    def _current_profile_dict(self) -> dict[str, Any]:
        prof = self.profiles.get(self.active_profile)
        if prof is None:
            prof = make_default_profile()
            self.profiles[self.active_profile] = prof
        return prof

    def _profile_keybinds_int(self, prof: dict[str, Any] | None = None) -> dict[int, int]:
        src = prof if prof is not None else self._current_profile_dict()
        out: dict[int, int] = {}
        for k, v in src.get("keybinds", {}).items():
            try:
                out[int(k)] = int(v)
            except (ValueError, TypeError):
                pass
        return out

    def _profile_macro_triggers(self, prof: dict[str, Any] | None = None) -> dict[int, str]:
        src = prof if prof is not None else self._current_profile_dict()
        out: dict[int, str] = {}
        for m in src.get("macros", []):
            trig = int(m.get("trigger_key", 0) or 0)
            if trig and m.get("events"):
                out[trig] = str(m.get("name", "Macro"))
        return out

    def _load_active_profile_into_pages(self) -> None:
        prof = self._current_profile_dict()
        kb = self._profile_keybinds_int(prof)
        macros = prof.get("macros", [])
        trigs = self._profile_macro_triggers(prof)
        self.keybinds_page.set_state(kb, trigs)
        self.macros_page.set_state(macros, kb)

    def _on_keybinds_changed(self) -> None:
        prof = self._current_profile_dict()
        kb = self.keybinds_page.get_keybinds()
        prof["keybinds"] = {str(k): int(v) for k, v in kb.items()}
        # Keep Macro triggers mutually exclusive with remapped keys
        for m in prof.get("macros", []):
            trig = int(m.get("trigger_key", 0) or 0)
            if trig in kb:
                m["trigger_key"] = 0
        self._load_active_profile_into_pages()
        self._sync_ui_from_state()
        self._persist_state()
        self._set_footer("Keybinds updated locally — click 'Upload to Keyboard' to flash.")

    def _on_macros_changed(self) -> None:
        prof = self._current_profile_dict()
        macros = self.macros_page.get_macros()
        prof["macros"] = macros
        # Keep Keybinds mutually exclusive with active macro triggers
        bound_trigs = {
            int(m.get("trigger_key", 0) or 0)
            for m in macros
            if int(m.get("trigger_key", 0) or 0) != 0 and m.get("events")
        }
        kb = self._profile_keybinds_int(prof)
        for trig in bound_trigs:
            kb.pop(trig, None)
        prof["keybinds"] = {str(k): int(v) for k, v in kb.items()}
        self.keybinds_page.set_state(kb, self._profile_macro_triggers(prof))
        self._sync_ui_from_state()
        self._persist_state()

    def _on_upload_flash_requested(self, action_name: str = "upload") -> None:
        if self._flash_runner.busy:
            return
        prof = self._current_profile_dict()
        kb = self._profile_keybinds_int(prof)
        macros = prof.get("macros", [])
        self._set_flash_busy(True)
        self._set_footer("Flashing Macros & Keybinds to keyboard (0/21)…")
        if not self._flash_runner.start_upload(kb, macros, action_name=action_name):
            self._set_flash_busy(False)

    def _on_reset_macros_requested(self) -> None:
        if self._flash_runner.busy:
            return
        reply = QMessageBox.question(
            self,
            "Reset Macros",
            f"Clear all macros in profile '{self.active_profile}' and wipe onboard macro slots?\n"
            "(Your single-key Keybinds will be kept.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        prof = self._current_profile_dict()
        prof["macros"] = []
        self._load_active_profile_into_pages()
        self._sync_ui_from_state()
        self._persist_state()
        self._on_upload_flash_requested(action_name="reset_macros")

    def _on_factory_reset_requested(self) -> None:
        if self._flash_runner.busy:
            return
        reply = QMessageBox.warning(
            self,
            "Factory Reset Keyboard",
            "Send Factory Reset (07 f0 aa 00) to the keyboard?\n\n"
            "This clears all onboard key remaps, macros, and resets lighting to factory defaults.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._set_flash_busy(True)
        self._set_footer("Sending Factory Reset (07 f0 aa 00)…")
        if not self._flash_runner.start_factory_reset():
            self._set_flash_busy(False)

    def _set_flash_busy(self, busy: bool) -> None:
        self.keybinds_page.set_busy(busy)
        self.macros_page.set_busy(busy)
        self.settings_factory_reset_btn.setEnabled(not busy)
        self.profile_combo.setEnabled(not busy)
        self.add_profile_btn.setEnabled(not busy)
        self.del_profile_btn.setEnabled(not busy and len(self.profiles) > 1)

    def _on_flash_progress(self, sent: int, total: int) -> None:
        self._set_footer(f"Flashing keyboard onboard memory… {sent}/{total} packets")

    def _on_flash_finished(self, action_name: str, endpoint: str) -> None:
        self._set_flash_busy(False)
        if action_name == "factory_reset":
            prof = self._current_profile_dict()
            prof["keybinds"] = {}
            prof["macros"] = []
            prof["mode"] = 0
            prof["brightness"] = MAX_BRIGHTNESS
            prof["speed"] = 2
            prof["power_on"] = True
            self.current_mode = 0
            self.last_hw_mode = 0
            self.current_brightness = MAX_BRIGHTNESS
            self.current_speed = 2
            self.power_on = True
            self._load_active_profile_into_pages()
            self._sync_ui_from_state()
            self._persist_state()
            self._set_footer(f"Factory Reset complete · {endpoint}")
        elif action_name == "reset_macros":
            self._set_footer(f"All onboard macros cleared & reset · {endpoint}")
        elif action_name == "profile_switch":
            self._send_current_state()
            self._set_footer(f"Profile '{self.active_profile}' applied to keyboard · {endpoint}")
        else:
            prof = self._current_profile_dict()
            n_kb = len(prof.get("keybinds", {}))
            n_mac = len(self._profile_macro_triggers(prof))
            self._set_footer(f"Flashed {n_kb} keybind(s) & {n_mac} macro(s) · {endpoint}")

    def _on_flash_failed(self, message: str) -> None:
        self._set_flash_busy(False)
        self._set_footer(message, is_error=True)
        self.refresh_device_status()

    def _on_profile_changed(self, name: str) -> None:
        if self._updating_ui or not name or name == self.active_profile:
            return
        if name not in self.profiles:
            return
        # Save current profile lighting state first
        self._save_lighting_to_active_profile()
        self.active_profile = name
        prof = self._current_profile_dict()

        if self._music_running or self._music_worker is not None:
            self._stop_music_stream(send_idle_frame=False)
        if self._sysmon_running or self._sysmon_worker is not None:
            self._stop_sysmon_stream(send_idle_frame=False)

        self.current_mode = prof["mode"]
        self.last_hw_mode = prof["mode"]
        self.current_brightness = max(1, prof["brightness"])
        self.current_speed = prof["speed"]
        self.power_on = prof["power_on"] and prof["brightness"] > 0

        self._load_active_profile_into_pages()
        self._sync_ui_from_state()
        self._persist_state()
        # Upload profile keybinds & macros first; lighting is applied cleanly right after commit
        self._on_upload_flash_requested(action_name="profile_switch")

    def _on_add_profile(self) -> None:
        name, ok = QInputDialog.getText(self, "New Profile", "Profile name:")
        if not ok:
            return
        clean = name.strip()
        if not clean:
            return
        if clean in self.profiles:
            QMessageBox.warning(self, "Duplicate Profile", f"Profile '{clean}' already exists.")
            return
        self._save_lighting_to_active_profile()
        self.profiles[clean] = make_default_profile(
            mode=self.last_hw_mode,
            brightness=self.current_brightness,
            speed=self.current_speed,
            power_on=self.power_on,
        )
        self.active_profile = clean
        self._load_active_profile_into_pages()
        self._sync_ui_from_state()
        self._persist_state()
        self._set_footer(f"Created profile '{clean}'")

    def _on_delete_profile(self) -> None:
        if len(self.profiles) <= 1:
            return
        reply = QMessageBox.question(
            self,
            "Delete Profile",
            f"Delete profile '{self.active_profile}' and all its saved keybinds & macros?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.profiles.pop(self.active_profile, None)
        self.active_profile = next(iter(self.profiles))
        prof = self._current_profile_dict()
        self.current_mode = prof["mode"]
        self.last_hw_mode = prof["mode"]
        self.current_brightness = max(1, prof["brightness"])
        self.current_speed = prof["speed"]
        self.power_on = prof["power_on"] and prof["brightness"] > 0
        self._load_active_profile_into_pages()
        self._sync_ui_from_state()
        self._persist_state()
        self._set_footer(f"Switched to profile '{self.active_profile}'")

    def _save_lighting_to_active_profile(self) -> None:
        prof = self._current_profile_dict()
        prof["mode"] = self.last_hw_mode
        prof["brightness"] = self.current_brightness
        prof["speed"] = self.current_speed
        prof["power_on"] = self.power_on

    def _toggle_active_power(self) -> None:
        if self.current_mode == MUSIC_MODE_ID:
            if self._music_running:
                self._stop_music_stream(send_idle_frame=True)
            else:
                self._start_music_stream()
        elif self.current_mode == SYSMON_MODE_ID:
            if self._sysmon_running:
                self._stop_sysmon_stream(send_idle_frame=True)
            else:
                self._start_sysmon_stream()
        else:
            self._on_power_toggled(not self.power_on)

    def _effective_brightness(self) -> int:
        return self.current_brightness if self.power_on else 0

    def _sync_ui_from_state(self) -> None:
        self._updating_ui = True
        try:
            is_music = self.current_mode == MUSIC_MODE_ID
            is_sysmon = self.current_mode == SYSMON_MODE_ID
            is_stream_mode = is_music or is_sysmon

            # Top navigation tabs
            self.main_stack.setCurrentIndex(self.active_tab)
            self.nav_keytest_btn.setChecked(self.active_tab == 0)
            self.nav_lighting_btn.setChecked(self.active_tab == 1)
            self.nav_keybinds_btn.setChecked(self.active_tab == 2)
            self.nav_macros_btn.setChecked(self.active_tab == 3)
            self.nav_utilities_btn.setChecked(self.active_tab == 4)
            self.nav_settings_btn.setChecked(self.active_tab == 5)

            prof = self._current_profile_dict()
            n_kb = len(prof.get("keybinds", {}))
            n_mac = len(self._profile_macro_triggers(prof))
            self.nav_keybinds_btn.setText(f"Keybinds ({n_kb})" if n_kb > 0 else "Keybinds")
            self.nav_macros_btn.setText(f"Macros ({n_mac})" if n_mac > 0 else "Macros")
            self.settings_profile_badge.setText(self.active_profile)
            self.settings_profile_meta.setText(
                f"{n_kb} keybind{'s' if n_kb != 1 else ''} · "
                f"{n_mac} bound macro{'s' if n_mac != 1 else ''} · "
                f"Lighting: {DEFAULT_MODE_NAMES[self.last_hw_mode]}"
            )

            enabled_utils = (
                int(self.util_volume_osd)
                + int(self.util_brightness_osd)
                + int(self.util_notif_flash)
                + int(self.util_battery_alert)
                + int(self.util_mic_mute_flash)
                + int(self.util_auto_dim)
                + int(self.util_app_aware)
            )
            self.nav_utilities_btn.setText(
                f"Smart Utilities ({enabled_utils})" if enabled_utils > 0 else "Smart Utilities"
            )

            # Sync profile selector dropdown
            existing_names = [self.profile_combo.itemText(i) for i in range(self.profile_combo.count())]
            desired_names = list(self.profiles.keys())
            if existing_names != desired_names:
                self.profile_combo.clear()
                self.profile_combo.addItems(desired_names)
            p_idx = self.profile_combo.findText(self.active_profile)
            if p_idx >= 0:
                self.profile_combo.setCurrentIndex(p_idx)
            self.del_profile_btn.setEnabled(not self._flash_runner.busy and len(self.profiles) > 1)

            if is_music:
                self.right_stack.setCurrentIndex(1)
            elif is_sysmon:
                self.right_stack.setCurrentIndex(2)
            else:
                self.right_stack.setCurrentIndex(0)
            self.reapply_btn.setVisible(self.active_tab == 1 and not is_stream_mode)

            for m_id, row in self.mode_rows.items():
                row.setChecked(m_id == self.current_mode)

            # Standard mode widgets
            hw_mode = self.last_hw_mode if is_stream_mode else self.current_mode
            eff_b = self._effective_brightness()
            mode_name = DEFAULT_MODE_NAMES[hw_mode]

            self.orb.set_state(self.power_on, eff_b)
            self.mode_hero_label.setText(mode_name)

            payload = build_report(
                mode=hw_mode,
                brightness=eff_b,
                speed=self.current_speed,
            )
            hex_preview = " ".join(f"{b:02x}" for b in payload[:6])
            self.mode_meta_label.setText(f"Mode 0x{hw_mode:02X}   {hex_preview}")

            self.brightness_slider.setValue(eff_b)
            self.brightness_badge.setText(BRIGHTNESS_LABELS[eff_b])
            for lvl, btn in self.brightness_buttons.items():
                btn.setChecked(lvl == eff_b)

            self.speed_slider.setValue(self.current_speed)
            self.speed_badge.setText(f"{SPEED_LABELS[self.current_speed]} / 5")
            for lvl, btn in self.speed_buttons.items():
                btn.setChecked(lvl == self.current_speed)

            self.speed_section.setVisible(hw_mode != 0x00)

            # Music mode widgets
            self.kb_canvas.set_music_submode(self.music_submode)
            for sub_id, btn in self.music_submode_buttons.items():
                btn.setChecked(sub_id == self.music_submode)
            self.music_submode_hint.setText(
                "Uniform all-key pulse (0x01)"
                if self.music_submode == MUSIC_SUBMODE_1
                else "Bottom-to-top row meter (0x02)"
            )
            if not self._music_running:
                idle_hex = " ".join(
                    f"{b:02x}" for b in build_music_report(0, submode=self.music_submode)[:7]
                )
                self.music_meta_label.setText(f"Idle  ({idle_hex})")

            self.music_toggle_btn.setChecked(self._music_running)
            self.music_toggle_btn.setText(
                "Stop Visualizer" if self._music_running else "Start Visualizer"
            )
            self.amplitude_slider.setValue(self.music_amplitude)
            self.amplitude_badge.setText(f"{self.music_amplitude}%")
            for val, btn in self.amplitude_buttons.items():
                btn.setChecked(val == self.music_amplitude)

            self.freq_rate_slider.setValue(self.music_frequency_rate)
            self.freq_rate_badge.setText(f"{self.music_frequency_rate} ms")
            for val, btn in self.freq_rate_buttons.items():
                btn.setChecked(val == self.music_frequency_rate)

            # System Monitor widgets
            combo_idx = self.sysmon_metric_combo.findData(self.sysmon_metric)
            if combo_idx >= 0:
                self.sysmon_metric_combo.setCurrentIndex(combo_idx)

            is_temp = self.sysmon_metric == "temp"
            is_wpm = self.sysmon_metric == "wpm"
            is_net = self.sysmon_metric == "net"
            self.sysmon_temp_limit_section.setVisible(is_temp)
            self.sysmon_wpm_section.setVisible(is_wpm)
            self.sysmon_net_section.setVisible(is_net)
            self.sysmon_hint_label.setVisible(not (is_temp or is_wpm or is_net))

            self.temp_limit_slider.setValue(self.sysmon_temp_limit)
            self.temp_limit_badge.setText(f"{self.sysmon_temp_limit}°C")
            for val, btn in self.temp_limit_buttons.items():
                btn.setChecked(val == self.sysmon_temp_limit)

            self.wpm_target_slider.setValue(self.sysmon_wpm_target)
            self.wpm_target_badge.setText(f"{self.sysmon_wpm_target} WPM")
            for val, btn in self.wpm_target_buttons.items():
                btn.setChecked(val == self.sysmon_wpm_target)

            self.net_max_slider.setValue(min(500, self.sysmon_net_max_mbps))
            self.net_max_badge.setText(f"{self.sysmon_net_max_mbps} Mbps")
            for val, btn in self.net_max_buttons.items():
                btn.setChecked(val == self.sysmon_net_max_mbps)

            self.sysmon_toggle_btn.setChecked(self._sysmon_running)
            self.sysmon_toggle_btn.setText(
                "Stop Monitor" if self._sysmon_running else "Start Monitor"
            )
            if not self._sysmon_running:
                sample = read_metric(
                    self.sysmon_metric,
                    temp_limit_c=self.sysmon_temp_limit,
                    wpm_target=self.sysmon_wpm_target,
                    net_max_mbps=self.sysmon_net_max_mbps,
                )
                metric_lbl = SYSMON_METRICS.get(self.sysmon_metric, "CPU")
                self._set_sysmon_readout_alert(False)
                self.sysmon_readout_label.setText(f"{metric_lbl}: {sample.display_value}")
                self.sysmon_detail_badge.setText(sample.detail)
                self.sysmon_meta_label.setText("Idle  (07 23 45 67 89 02 00)")

            # Smart Utilities widgets
            self.vol_osd_check.setChecked(self.util_volume_osd)
            self.bri_osd_check.setChecked(self.util_brightness_osd)
            self.notif_flash_check.setChecked(self.util_notif_flash)
            self.battery_alert_check.setChecked(self.util_battery_alert)
            self.low_battery_spin.setValue(self.util_low_battery_threshold)
            self.mic_mute_check.setChecked(self.util_mic_mute_flash)
            self.auto_dim_check.setChecked(self.util_auto_dim)
            self.idle_minutes_spin.setValue(self.util_idle_minutes)
            self.app_aware_check.setChecked(self.util_app_aware)
            self.boot_delay_spin.setValue(self.usb_reconnect_boot_delay)
            self.minimize_tray_check.setChecked(self.minimize_to_tray)

            # Sync optional Profile dropdown for App Rules
            prev_prof_data = self.app_rule_profile_combo.currentData()
            desired_prof_items: list[tuple[str, str]] = [("", "Profile: Keep")]
            for idx, pname in enumerate(self.profiles.keys(), start=1):
                desired_prof_items.append((pname, f"Profile {idx}: {pname}"))
            cur_prof_items = [
                (self.app_rule_profile_combo.itemData(i), self.app_rule_profile_combo.itemText(i))
                for i in range(self.app_rule_profile_combo.count())
            ]
            if cur_prof_items != desired_prof_items:
                self.app_rule_profile_combo.clear()
                for pval, plbl in desired_prof_items:
                    self.app_rule_profile_combo.addItem(plbl, pval)
                restored_idx = self.app_rule_profile_combo.findData(prev_prof_data)
                self.app_rule_profile_combo.setCurrentIndex(restored_idx if restored_idx >= 0 else 0)
            self._rebuild_app_rules_list()

            if self._music_running:
                active_desc = "Active: Music Rhythm"
            elif self._sysmon_running:
                active_desc = f"Active: {SYSMON_METRICS.get(self.sysmon_metric, 'SysMon')}"
            else:
                active_desc = f"Active: {DEFAULT_MODE_NAMES[self.last_hw_mode]}"
            self.util_restore_badge.setText(active_desc)
        finally:
            self._updating_ui = False

    def _persist_state(self) -> None:
        if self._applying_app_rule:
            return
        self._save_lighting_to_active_profile()
        save_config(
            {
                "mode": self.last_hw_mode,
                "brightness": self.current_brightness,
                "speed": self.current_speed,
                "power_on": self.power_on,
                "music_submode": self.music_submode,
                "music_amplitude": self.music_amplitude,
                "music_frequency_rate": self.music_frequency_rate,
                "sysmon_metric": self.sysmon_metric,
                "sysmon_temp_limit": self.sysmon_temp_limit,
                "sysmon_wpm_target": self.sysmon_wpm_target,
                "sysmon_net_max_mbps": self.sysmon_net_max_mbps,
                "util_volume_osd": self.util_volume_osd,
                "util_brightness_osd": self.util_brightness_osd,
                "util_notif_flash": self.util_notif_flash,
                "util_battery_alert": self.util_battery_alert,
                "util_low_battery_threshold": self.util_low_battery_threshold,
                "util_mic_mute_flash": self.util_mic_mute_flash,
                "util_auto_dim": self.util_auto_dim,
                "util_idle_minutes": self.util_idle_minutes,
                "util_app_aware": self.util_app_aware,
                "util_app_rules": self.util_app_rules,
                "usb_reconnect_boot_delay": round(self.usb_reconnect_boot_delay, 1),
                "minimize_to_tray": self.minimize_to_tray,
                "active_profile": self.active_profile,
                "profiles": self.profiles,
            }
        )

    def _on_boot_delay_changed(self, value: float) -> None:
        if self._updating_ui:
            return
        self.usb_reconnect_boot_delay = max(1.0, min(10.0, round(float(value), 1)))
        self._boot_timer.setInterval(int(round(self.usb_reconnect_boot_delay * 1000)))
        self._persist_state()
        self._set_footer(
            f"USB reconnect boot delay saved: {self.usb_reconnect_boot_delay:.1f}s"
        )

    def _on_minimize_tray_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.minimize_to_tray = bool(checked)
        self._persist_state()
        self._set_footer(
            "Close button will hide to system tray"
            if self.minimize_to_tray
            else "Close button will quit application"
        )

    def _on_autostart_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        ok, msg = set_autostart_enabled(bool(checked))
        if not ok:
            self._updating_ui = True
            try:
                self.autostart_check.setChecked(is_autostart_enabled())
            finally:
                self._updating_ui = False
        self._set_footer(msg, is_error=not ok)

    def _on_install_launcher_clicked(self) -> None:
        ok, msg = install_linux_desktop_launcher()
        if ok and hasattr(self, "launcher_status_lbl"):
            self.launcher_status_lbl.setText(
                "Installed in ~/.local/share/applications/vortex-mono75.desktop"
            )
            self.install_launcher_btn.setText("Reinstall Launcher")
        self._set_footer(msg, is_error=not ok)

    def _schedule_apply(self) -> None:
        self._sync_ui_from_state()
        self._persist_state()
        if self.current_mode not in (MUSIC_MODE_ID, SYSMON_MODE_ID):
            self._apply_timer.start()

    def _on_power_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.power_on = checked
        if checked and self.current_brightness == 0:
            self.current_brightness = MAX_BRIGHTNESS
        self._schedule_apply()

    def _on_brightness_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_brightness(value)

    def _set_brightness(self, value: int) -> None:
        if value == 0:
            self.power_on = False
        else:
            self.power_on = True
            self.current_brightness = value
        self._schedule_apply()

    def _on_speed_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_speed(value)

    def _set_speed(self, value: int) -> None:
        self.current_speed = value
        self._schedule_apply()

    # --- Music Rhythm controls ---

    def _set_music_submode(self, submode: int) -> None:
        if submode not in MUSIC_SUBMODES:
            return
        self.music_submode = submode
        self.kb_canvas.set_music_submode(submode)
        if self._music_worker is not None:
            self._music_worker.set_submode(submode)
        elif self.current_mode == MUSIC_MODE_ID:
            try:
                self.controller.send_raw_report(build_music_report(0, submode=submode))
            except VortexDeviceError:
                pass
        self._sync_ui_from_state()
        self._persist_state()

    def _on_amplitude_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_amplitude(value)

    def _set_amplitude(self, value: int) -> None:
        self.music_amplitude = max(0, min(100, int(value)))
        if self._music_worker is not None:
            self._music_worker.set_amplitude(self.music_amplitude)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_freq_rate_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_freq_rate(value)

    def _set_freq_rate(self, value: int) -> None:
        self.music_frequency_rate = max(
            MUSIC_AUDIO_MIN_INTERVAL_MS,
            min(MUSIC_AUDIO_MAX_INTERVAL_MS, int(value)),
        )
        if self._music_worker is not None:
            self._music_worker.set_frequency_rate(self.music_frequency_rate)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_music_toggle_clicked(self, checked: bool) -> None:
        if self._updating_ui:
            return
        if checked:
            self._start_music_stream()
        else:
            self._stop_music_stream(send_idle_frame=True)

    def _start_music_stream(self) -> None:
        if self._music_running:
            return
        self._apply_timer.stop()
        if self._sysmon_running or self._sysmon_worker is not None:
            self._stop_sysmon_stream(send_idle_frame=False)

        worker = MusicRhythmWorker(
            controller=self.controller,
            submode=self.music_submode,
            amplitude=self.music_amplitude,
            frequency_rate=self.music_frequency_rate,
            on_frame=lambda lvl, bands, hx, backend: self._music_bridge.frame_ready.emit(
                lvl, bands, hx, backend
            ),
            on_error=lambda msg: self._music_bridge.error_occurred.emit(msg),
            on_stopped=lambda: self._music_bridge.stream_stopped.emit(),
        )
        self._music_worker = worker
        self._music_running = True
        self._sync_ui_from_state()
        self._set_footer("Starting system audio loopback…")
        worker.start()

    def _stop_music_stream(self, send_idle_frame: bool = False) -> None:
        worker = self._music_worker
        self._music_worker = None
        self._music_running = False
        if worker is not None:
            worker.stop(timeout=1.5)

        self.kb_canvas.clear_frame()
        self.music_level_bar.set_level(0)

        if send_idle_frame:
            try:
                self.controller.send_raw_report(
                    build_music_report(0, submode=self.music_submode)
                )
            except VortexDeviceError:
                pass
            self._set_footer("Music Rhythm stopped")

        self._sync_ui_from_state()

    def _on_music_frame(
        self, level: int, bands: list[float], hex_preview: str, backend_name: str
    ) -> None:
        if not self._music_running:
            return
        self.kb_canvas.set_frame(level, bands, active=True)
        self.music_level_bar.set_level(level)
        pct = int(round((level / max(1, MAX_HID_VAL)) * 100))
        sub_name = MUSIC_SUBMODES[self.music_submode]
        self.music_meta_label.setText(f"{sub_name}  {pct:3d}%  ({hex_preview})")
        self._set_footer(f"Streaming {sub_name} via {backend_name}")

    def _on_music_error(self, message: str) -> None:
        self._music_running = False
        self._music_worker = None
        self.kb_canvas.clear_frame()
        self.music_level_bar.set_level(0)
        self.music_meta_label.setText("Stream Stopped  ·  07 23 45 67 89 01 00")
        self._set_footer(message, is_error=True)
        self._sync_ui_from_state()
        self.refresh_device_status()

    def _on_music_stopped(self) -> None:
        if self._music_running:
            self._music_running = False
            self._music_worker = None
            self.kb_canvas.clear_frame()
            self.music_level_bar.set_level(0)
            self._sync_ui_from_state()

    # --- System Monitor controls ---

    def _set_sysmon_readout_alert(self, is_alert: bool) -> None:
        target = "ModeNameAlert" if is_alert else "ModeNameHero"
        if self.sysmon_readout_label.objectName() != target:
            self.sysmon_readout_label.setObjectName(target)
            self.sysmon_readout_label.style().unpolish(self.sysmon_readout_label)
            self.sysmon_readout_label.style().polish(self.sysmon_readout_label)

    def _on_temp_limit_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_temp_limit(value)

    def _set_temp_limit(self, value: int) -> None:
        self.sysmon_temp_limit = max(TEMP_LIMIT_MIN_C, min(TEMP_LIMIT_MAX_C, int(value)))
        if self._sysmon_worker is not None:
            self._sysmon_worker.set_temp_limit(self.sysmon_temp_limit)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_wpm_target_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_wpm_target(value)

    def _set_wpm_target(self, value: int) -> None:
        self.sysmon_wpm_target = max(WPM_TARGET_MIN, min(WPM_TARGET_MAX, int(value)))
        if self._sysmon_worker is not None:
            self._sysmon_worker.set_wpm_target(self.sysmon_wpm_target)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_net_max_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self._set_net_max_mbps(value)

    def _set_net_max_mbps(self, value: int) -> None:
        self.sysmon_net_max_mbps = max(NET_MAX_MIN_MBPS, min(NET_MAX_MAX_MBPS, int(value)))
        if self._sysmon_worker is not None:
            self._sysmon_worker.set_net_max_mbps(self.sysmon_net_max_mbps)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_sysmon_metric_changed(self, index: int) -> None:
        if self._updating_ui:
            return
        metric = self.sysmon_metric_combo.itemData(index)
        if not isinstance(metric, str) or metric not in SYSMON_METRICS:
            return
        self.sysmon_metric = metric
        if self._sysmon_worker is not None:
            self._sysmon_worker.set_metric(metric)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_sysmon_toggle_clicked(self, checked: bool) -> None:
        if self._updating_ui:
            return
        if checked:
            self._start_sysmon_stream()
        else:
            self._stop_sysmon_stream(send_idle_frame=True)

    def _start_sysmon_stream(self) -> None:
        if self._sysmon_running:
            return
        self._apply_timer.stop()
        if self._music_running or self._music_worker is not None:
            self._stop_music_stream(send_idle_frame=False)

        worker = SystemMonitorWorker(
            controller=self.controller,
            metric=self.sysmon_metric,
            temp_limit_c=self.sysmon_temp_limit,
            wpm_target=self.sysmon_wpm_target,
            net_max_mbps=self.sysmon_net_max_mbps,
            on_frame=lambda m, disp, lvl, hx, det, avail, overheat: self._sysmon_bridge.frame_ready.emit(
                m, disp, lvl, hx, det, avail, overheat
            ),
            on_error=lambda msg: self._sysmon_bridge.error_occurred.emit(msg),
            on_stopped=lambda: self._sysmon_bridge.stream_stopped.emit(),
        )
        self._sysmon_worker = worker
        self._sysmon_running = True
        self._sync_ui_from_state()
        self._set_footer(f"Starting System Monitor ({SYSMON_METRICS[self.sysmon_metric]})…")
        worker.start()

    def _stop_sysmon_stream(self, send_idle_frame: bool = False) -> None:
        worker = self._sysmon_worker
        self._sysmon_worker = None
        self._sysmon_running = False
        if worker is not None:
            worker.stop(timeout=1.5)

        self.sysmon_kb_canvas.clear_frame()
        self.sysmon_level_bar.set_level(0, alert=False)
        self._set_sysmon_readout_alert(False)

        if send_idle_frame:
            try:
                self.controller.send_raw_report(
                    build_music_report(0, submode=MUSIC_SUBMODE_2)
                )
            except VortexDeviceError:
                pass
            self._set_footer("System Monitor stopped")

        self._sync_ui_from_state()

    def _on_sysmon_frame(
        self,
        metric: str,
        display_value: str,
        level: int,
        hex_preview: str,
        detail: str,
        available: bool,
        overheat: bool,
    ) -> None:
        if not self._sysmon_running:
            return
        self.sysmon_kb_canvas.set_frame(level, [], active=available, alert=overheat)
        self.sysmon_level_bar.set_level(level if available else 0, alert=overheat)
        self._set_sysmon_readout_alert(overheat)
        metric_lbl = SYSMON_METRICS.get(metric, metric.upper())
        if available:
            if overheat:
                self.sysmon_readout_label.setText(f"{metric_lbl}: {display_value}  ·  OVERHEAT!")
                self.sysmon_detail_badge.setText(f"≥ {self.sysmon_temp_limit}°C · {detail}")
                self.sysmon_meta_label.setText(f"2 Hz BLINK ALERT  ·  {hex_preview}")
                self._set_footer(
                    f"OVERHEAT ALERT: CPU {display_value} ≥ {self.sysmon_temp_limit}°C ({detail})",
                    is_error=True,
                )
            else:
                self.sysmon_readout_label.setText(f"{metric_lbl}: {display_value}")
                self.sysmon_detail_badge.setText(detail)
                self.sysmon_meta_label.setText(f"30 FPS  ·  {hex_preview}")
                self._set_footer(f"System Monitor ({metric_lbl}: {display_value}) via Music Mode 2")
        else:
            self.sysmon_readout_label.setText(f"{metric_lbl}: N/A")
            self.sysmon_detail_badge.setText(detail)
            self.sysmon_meta_label.setText(f"{detail}  ·  {hex_preview}")
            self._set_footer(f"System Monitor: {detail}", is_error=True)

    def _on_sysmon_error(self, message: str) -> None:
        self._sysmon_running = False
        self._sysmon_worker = None
        self.sysmon_kb_canvas.clear_frame()
        self.sysmon_level_bar.set_level(0, alert=False)
        self._set_sysmon_readout_alert(False)
        self.sysmon_meta_label.setText("Monitor Stopped  ·  07 23 45 67 89 02 00")
        self._set_footer(message, is_error=True)
        self._sync_ui_from_state()
        self.refresh_device_status()

    def _on_sysmon_stopped(self) -> None:
        if self._sysmon_running:
            self._sysmon_running = False
            self._sysmon_worker = None
            self.sysmon_kb_canvas.clear_frame()
            self.sysmon_level_bar.set_level(0, alert=False)
            self._set_sysmon_readout_alert(False)
            self._sync_ui_from_state()

    # --- Smart Utilities overlay controls & preview sync ---

    def _on_vol_osd_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_volume_osd = checked
        if not checked:
            self.vol_osd_status.setText("Disabled")
        else:
            self.vol_osd_status.setText("Starting…")
        self._overlay_manager.set_volume_osd(checked)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_bri_osd_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_brightness_osd = checked
        if not checked:
            self.bri_osd_status.setText("Disabled")
        else:
            self.bri_osd_status.setText("Starting…")
        self._overlay_manager.set_brightness_osd(checked)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_notif_flash_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_notif_flash = checked
        if not checked:
            self.notif_status.setText("Disabled")
        else:
            self.notif_status.setText("Starting…")
        self._overlay_manager.set_notif_flash(checked)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_test_flash_clicked(self) -> None:
        self._overlay_manager.test_notification_flash()

    def _on_battery_alert_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_battery_alert = checked
        if not checked:
            self.battery_alert_status.setText("Disabled")
        else:
            self.battery_alert_status.setText("Monitoring battery…")
        self._overlay_manager.set_battery_alert(checked, self.util_low_battery_threshold)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_low_battery_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self.util_low_battery_threshold = max(5, min(50, int(value)))
        self._overlay_manager.set_low_battery_threshold(self.util_low_battery_threshold)
        self._persist_state()

    def _on_mic_mute_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_mic_mute_flash = checked
        if not checked:
            self.mic_mute_status.setText("Disabled")
        else:
            self.mic_mute_status.setText("Monitoring mic…")
        self._overlay_manager.set_mic_mute_flash(checked)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_auto_dim_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_auto_dim = checked
        if not checked:
            self._cancel_autodim_grace()
            self._overlay_manager.set_auto_dim(False, self.util_idle_minutes)
            self.auto_dim_status.setText(
                "Disabled · 1 slow dim breath every 10s when idle, wakes instantly on any key."
            )
        else:
            if self._usb_state != "connected":
                self._cancel_autodim_grace()
                self._overlay_manager.pause_auto_dim()
                self.auto_dim_status.setText("Paused (waiting for keyboard connection)")
            elif self._autodim_grace_timer.isActive():
                self.auto_dim_status.setText("Waiting 3.0s post-connect grace before arming…")
            else:
                self.auto_dim_status.setText("Monitoring keyboard idle time…")
                self._overlay_manager.set_auto_dim(True, self.util_idle_minutes)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_idle_minutes_changed(self, value: int) -> None:
        if self._updating_ui:
            return
        self.util_idle_minutes = max(1, min(60, int(value)))
        self._overlay_manager.set_idle_minutes(self.util_idle_minutes)
        self._persist_state()

    def _on_app_aware_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        self.util_app_aware = checked
        if not checked:
            self.app_aware_status.setText("Disabled")
        else:
            self.app_aware_status.setText("Watching active window…")
        self._overlay_manager.set_app_aware(checked, self.util_app_rules)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_add_app_rule_clicked(self) -> None:
        keyword = self.app_rule_kw_input.text().strip()
        if not keyword:
            return
        target = str(self.app_rule_target_combo.currentData() or "mode:0")
        profile = str(self.app_rule_profile_combo.currentData() or "")
        kw_low = keyword.lower()
        updated = False
        for rule in self.util_app_rules:
            if str(rule.get("keyword", "")).lower() == kw_low:
                rule["keyword"] = keyword
                rule["target"] = target
                rule["profile"] = profile
                updated = True
                break
        if not updated:
            self.util_app_rules.append({"keyword": keyword, "target": target, "profile": profile})
        self.app_rule_kw_input.clear()
        self._overlay_manager.set_app_rules(self.util_app_rules)
        self._sync_ui_from_state()
        self._persist_state()

    def _on_remove_app_rule_clicked(self, index: int) -> None:
        if 0 <= index < len(self.util_app_rules):
            self.util_app_rules.pop(index)
            self._overlay_manager.set_app_rules(self.util_app_rules)
            self._sync_ui_from_state()
            self._persist_state()

    def _rebuild_app_rules_list(self) -> None:
        while self.app_rules_list_layout.count():
            item = self.app_rules_list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if not self.util_app_rules:
            empty_lbl = QLabel(
                "No app rules yet — add a keyword (e.g. spotify, code, minecraft) above."
            )
            empty_lbl.setObjectName("ControlHint")
            self.app_rules_list_layout.addWidget(empty_lbl)
            return

        for idx, rule in enumerate(self.util_app_rules):
            row_frame = QFrame()
            row_frame.setStyleSheet(
                "QFrame { background-color: #141414; border: 1px solid #2a2a2a; border-radius: 4px; }"
            )
            row_layout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(10, 5, 8, 5)
            row_layout.setSpacing(8)

            kw_lbl = QLabel(str(rule.get("keyword", "")))
            kw_lbl.setStyleSheet("color: #ededed; font-weight: 600; border: none; background: transparent;")

            arrow_lbl = QLabel("→")
            arrow_lbl.setStyleSheet("color: #737373; border: none; background: transparent;")

            target_lbl = QLabel(self._app_rule_target_label(str(rule.get("target", "mode:0"))))
            target_lbl.setStyleSheet("color: #e06c28; font-size: 12px; border: none; background: transparent;")

            row_layout.addWidget(kw_lbl)
            row_layout.addWidget(arrow_lbl)
            row_layout.addWidget(target_lbl)

            prof_name = str(rule.get("profile", "")).strip()
            if prof_name:
                prof_badge = QLabel(f"Profile: {prof_name}")
                prof_badge.setStyleSheet(
                    "color: #d4d4d4; background-color: #202020; "
                    "border: 1px solid #333333; border-radius: 4px; "
                    "padding: 1px 6px; font-size: 11px;"
                )
                row_layout.addWidget(prof_badge)

            row_layout.addStretch(1)

            del_btn = QPushButton("×")
            del_btn.setObjectName("IconButton")
            del_btn.setFixedSize(24, 24)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Remove rule")
            del_btn.clicked.connect(lambda _checked=False, i=idx: self._on_remove_app_rule_clicked(i))
            row_layout.addWidget(del_btn)

            self.app_rules_list_layout.addWidget(row_frame)

    def _apply_app_rule_target(self, target: str, profile_name: str = "") -> None:
        """Apply an App-Aware rule target (Lighting mode / Music / SysMon) and optional profile."""
        if profile_name and profile_name in self.profiles and profile_name != self.active_profile:
            self.active_profile = profile_name
            self._load_active_profile_into_pages()
            if not self._flash_runner.busy:
                prof = self._current_profile_dict()
                self._set_flash_busy(True)
                if not self._flash_runner.start_upload(
                    self._profile_keybinds_int(prof),
                    prof.get("macros", []),
                    action_name="profile_switch",
                ):
                    self._set_flash_busy(False)

        if target.startswith("music:"):
            sub = MUSIC_SUBMODE_2 if target.endswith(":2") else MUSIC_SUBMODE_1
            self.music_submode = sub
            self.kb_canvas.set_music_submode(sub)
            if self._music_worker is not None:
                self._music_worker.set_submode(sub)
            self._select_mode(MUSIC_MODE_ID)
        elif target.startswith("sysmon:"):
            metric = target.split(":", 1)[1].strip().lower()
            if metric in SYSMON_METRICS:
                self.sysmon_metric = metric
                if self._sysmon_worker is not None:
                    self._sysmon_worker.set_metric(metric)
                self._select_mode(SYSMON_MODE_ID)
        elif target.startswith("mode:"):
            try:
                mode_id = int(target.split(":", 1)[1])
            except ValueError:
                mode_id = 0
            if mode_id in MODE_ORDER:
                self._select_mode(mode_id)

    def _on_app_rule_changed(self, rule: Any, active_app: str) -> None:
        """Handle active-window rule matches and restore baseline on unmatched apps."""
        self._applying_app_rule = True
        try:
            if isinstance(rule, dict):
                if self._app_aware_baseline is None:
                    self._app_aware_baseline = {
                        "mode": self.current_mode,
                        "last_hw_mode": self.last_hw_mode,
                        "music_submode": self.music_submode,
                        "music_running": self._music_running,
                        "sysmon_metric": self.sysmon_metric,
                        "sysmon_running": self._sysmon_running,
                        "profile": self.active_profile,
                    }
                self._app_aware_active_rule = dict(rule)
                target = str(rule.get("target", "mode:0"))
                profile = str(rule.get("profile", ""))
                self._apply_app_rule_target(target, profile)
                self._set_footer(
                    f"App-Aware: '{rule.get('keyword', '')}' → {self._app_rule_target_label(target)}"
                )
            elif self._app_aware_baseline is not None:
                base = self._app_aware_baseline
                self._app_aware_baseline = None
                self._app_aware_active_rule = None

                base_prof = str(base.get("profile", ""))
                if base_prof and base_prof in self.profiles and base_prof != self.active_profile:
                    self.active_profile = base_prof
                    self._load_active_profile_into_pages()
                    if not self._flash_runner.busy:
                        prof = self._current_profile_dict()
                        self._set_flash_busy(True)
                        if not self._flash_runner.start_upload(
                            self._profile_keybinds_int(prof),
                            prof.get("macros", []),
                            action_name="profile_switch",
                        ):
                            self._set_flash_busy(False)

                if base.get("music_running"):
                    self.music_submode = int(base.get("music_submode", MUSIC_SUBMODE_1))
                    self._select_mode(MUSIC_MODE_ID)
                elif base.get("sysmon_running"):
                    self.sysmon_metric = str(base.get("sysmon_metric", "cpu"))
                    self._select_mode(SYSMON_MODE_ID)
                else:
                    hw_mode = int(base.get("last_hw_mode", 0))
                    self._select_mode(hw_mode if hw_mode in MODE_ORDER else 0)
                self._set_footer("App-Aware: restored default lighting mode")
        finally:
            self._applying_app_rule = False

    def _on_overlay_status(self, owner: str, status: str) -> None:
        if owner == "volume_osd" and self.util_volume_osd:
            self.vol_osd_status.setText(status)
        elif owner == "brightness_osd" and self.util_brightness_osd:
            self.bri_osd_status.setText(status)
        elif owner == "notif_flash" and self.util_notif_flash:
            self.notif_status.setText(status)
        elif owner == "battery_alert" and self.util_battery_alert:
            self.battery_alert_status.setText(status)
        elif owner == "mic_mute" and self.util_mic_mute_flash:
            self.mic_mute_status.setText(status)
        elif owner == "auto_dim" and self.util_auto_dim:
            self.auto_dim_status.setText(status)
        elif owner == "app_aware" and self.util_app_aware:
            self.app_aware_status.setText(status)

    def _on_overlay_frame(
        self,
        owner: str,
        submode: int,
        level: int,
        label: str,
        hex_preview: str,
        active: bool,
        alert: bool,
    ) -> None:
        if active:
            self._active_overlay_owner = owner
            self.overlay_pill.setText(f"Overlay · {label}")
            self.overlay_pill.setVisible(True)

            # Sync the Smart Utilities preview canvas + any currently visible live canvas
            self.util_kb_canvas.set_music_submode(submode)
            self.util_kb_canvas.set_frame(level, [], active=True, alert=alert)
            self.util_meta_label.setText(f"{label}  ·  {hex_preview}")

            if self.current_mode == MUSIC_MODE_ID:
                self.kb_canvas.set_music_submode(submode)
                self.kb_canvas.set_frame(level, [], active=True, alert=alert)
            elif self.current_mode == SYSMON_MODE_ID:
                self.sysmon_kb_canvas.set_music_submode(submode)
                self.sysmon_kb_canvas.set_frame(level, [], active=True, alert=alert)
            self._set_footer(f"Overlay active: {label}  ·  {hex_preview}")
        else:
            if self._active_overlay_owner == owner:
                self._active_overlay_owner = ""
                self.overlay_pill.setVisible(False)
            self.util_kb_canvas.clear_frame()
            self.util_meta_label.setText("Background overlays · Pause active mode & auto-restore")
            # Restore canvas submode defaults for Music / SysMon
            self.kb_canvas.set_music_submode(self.music_submode)
            self.sysmon_kb_canvas.set_music_submode(MUSIC_SUBMODE_2)

    def _on_overlay_restore(self) -> None:
        """Restore the previously active lighting mode after a background overlay ends."""
        if self.controller.active_priority > 0:
            # Another lower-priority overlay (e.g. Idle Dim) is still active
            return
        if self._music_running or self._sysmon_running:
            # Streaming workers resume writing automatically on their very next tick
            return
        # Re-send the active standard lighting mode & brightness
        try:
            self.controller.apply(
                mode=self.last_hw_mode,
                brightness=self._effective_brightness(),
                speed=self.current_speed,
            )
            mode_name = DEFAULT_MODE_NAMES[self.last_hw_mode]
            self._set_footer(f"Restored {mode_name} (0x{self.last_hw_mode:02X})")
        except VortexDeviceError as exc:
            self._set_footer(str(exc), is_error=True)

    # --- Mode selection & clean handoff ---

    def _select_mode(self, mode_id: int) -> None:
        self._restore_verify_timer.stop()
        if mode_id == MUSIC_MODE_ID:
            self._apply_timer.stop()
            if self._sysmon_running or self._sysmon_worker is not None:
                self._stop_sysmon_stream(send_idle_frame=False)
            self.current_mode = MUSIC_MODE_ID
            self._sync_ui_from_state()
            if not self._music_running:
                self._start_music_stream()
            return

        if mode_id == SYSMON_MODE_ID:
            self._apply_timer.stop()
            if self._music_running or self._music_worker is not None:
                self._stop_music_stream(send_idle_frame=False)
            self.current_mode = SYSMON_MODE_ID
            self._sync_ui_from_state()
            if not self._sysmon_running:
                self._start_sysmon_stream()
            return

        # Clean handoff: stop any active streaming worker before sending normal mode packet
        if self._music_running or self._music_worker is not None:
            self._stop_music_stream(send_idle_frame=False)
        if self._sysmon_running or self._sysmon_worker is not None:
            self._stop_sysmon_stream(send_idle_frame=False)

        self.current_mode = mode_id
        self.last_hw_mode = mode_id
        if not self.power_on:
            self.power_on = True
        self._schedule_apply()

    def _step_mode(self, delta: int) -> None:
        if self.active_tab != 1:
            return
        idx = ALL_UI_MODES.index(self.current_mode) if self.current_mode in ALL_UI_MODES else 0
        next_mode = ALL_UI_MODES[(idx + delta) % len(ALL_UI_MODES)]
        self._select_mode(next_mode)

    def _set_footer(self, text: str, is_error: bool = False) -> None:
        self.footer_label.setText(text)
        target_name = "FooterError" if is_error else "FooterStatus"
        if self.footer_label.objectName() != target_name:
            self.footer_label.setObjectName(target_name)
            self.footer_label.style().unpolish(self.footer_label)
            self.footer_label.style().polish(self.footer_label)

    def _set_status_pill(self, text: str, obj_name: str) -> None:
        dot_colors = {
            "StatusPillConnected": "#3fb950",
            "StatusPillWarning": "#e09f3e",
            "StatusPillDisconnected": "#e5534b",
        }
        dot_color = dot_colors.get(obj_name, "#737373")
        self.status_dot.setStyleSheet(
            f"background-color: {dot_color}; border-radius: 4px; border: none;"
        )
        if " · " in text:
            state_lbl, dev_path = text.split(" · ", 1)
            self.status_pill.setText(state_lbl.strip())
            self.status_device_sub.setText(dev_path.strip())
            self.status_device_sub.setVisible(True)
        else:
            self.status_pill.setText(text)
            self.status_device_sub.setText("No device" if obj_name == "StatusPillDisconnected" else "")
            self.status_device_sub.setVisible(obj_name == "StatusPillDisconnected")
        self.status_pill.setToolTip(text)

    def _cancel_boot_grace(self) -> None:
        self._boot_timer.stop()
        self._boot_watch_timer.stop()
        self._restore_verify_timer.stop()
        self._boot_target_path = ""
        self.controller.release_priority("usb_boot_grace")

    def _cancel_autodim_grace(self) -> None:
        self._autodim_grace_timer.stop()

    def _schedule_autodim_grace(self) -> None:
        """Suppress Auto-Dim for 3.0s after USB connect/reconnect and reset idle state."""
        self._cancel_autodim_grace()
        self._overlay_manager.pause_auto_dim()
        if self.util_auto_dim:
            self.auto_dim_status.setText("Waiting 3.0s post-connect grace before arming…")
            self._autodim_grace_timer.start(3000)

    def _on_autodim_grace_complete(self) -> None:
        """Re-arm Auto-Dim after the 3.0s post-connect grace delay if still connected."""
        if not self.util_auto_dim or self._usb_state != "connected":
            return
        status = self.controller.detect_device()
        if not (status.connected and status.accessible):
            self._handle_usb_disconnected(status)
            return
        self._overlay_manager.auto_dim.reset_activity()
        self._overlay_manager.set_auto_dim(True, self.util_idle_minutes)
        self.auto_dim_status.setText("Monitoring keyboard idle time…")

    def _on_controller_disconnect(self, reason: str) -> None:
        """Immediate disconnect trigger from HID write/read error (ENODEV/EIO/EOF)."""
        if self._usb_state == "disconnected":
            return
        status = self.controller.detect_device()
        self._handle_usb_disconnected(status, reason=reason)

    def _enter_boot_grace(self, status: Any) -> None:
        """Start a non-blocking MCU boot grace countdown before opening/restoring HID."""
        if self._reconnecting:
            return
        if self._usb_state == "booting" and status.path == self._boot_target_path:
            return
        delay_sec = max(1.0, min(10.0, round(float(self.usb_reconnect_boot_delay), 1)))
        delay_ms = int(round(delay_sec * 1000))
        self._cancel_autodim_grace()
        self._restore_verify_timer.stop()
        self._overlay_manager.pause_all_for_disconnect()
        if self.util_auto_dim:
            self.auto_dim_status.setText("Paused during firmware boot…")
        self._usb_state = "booting"
        self._boot_target_path = status.path
        hotplug_log(
            f"REPLUG detected ({status.path}, iface={status.interface}) — "
            f"starting {delay_sec:.1f}s MCU boot grace"
        )
        # Hold highest priority so no background overlay/stream touches HID during firmware boot
        self.controller.acquire_priority("usb_boot_grace", PRIORITY_FLASH)
        self._set_status_pill("Booting...", "StatusPillWarning")
        self.settings_device_label.setText(
            f"Detected ({status.path}, iface {status.interface}) — "
            f"waiting {delay_sec:.1f}s for keyboard firmware boot…"
        )
        self._set_footer(f"Keyboard detected — waiting {delay_sec:.1f}s for firmware boot…")
        self._boot_timer.start(delay_ms)
        self._boot_watch_timer.start(250)

    def _handle_usb_disconnected(self, status: Any, reason: str = "USB device disappeared") -> None:
        already_disconnected = self._usb_state == "disconnected"
        was_booting = self._usb_state == "booting"
        self._cancel_boot_grace()
        self._cancel_autodim_grace()

        if not already_disconnected:
            hotplug_log(f"DISCONNECT detected ({reason})")

        self._usb_state = "disconnected"
        self._last_device_path = ""
        self._reconnecting = False

        # 1. Explicitly close all open controller stream FDs and stop all background HID writers/listeners
        sessions_closed = self.controller.close_all_sessions()
        paused_workers = self._overlay_manager.pause_all_for_disconnect()
        self.keytest_page.refresh_device_binding(connected=False)

        # Pause any live streaming worker so it cleanly restarts after reconnect boot
        if self._music_running or self._music_worker is not None:
            self._resume_stream_after_boot = "music"
            self._stop_music_stream(send_idle_frame=False)
            paused_workers.append("music")
        elif self._sysmon_running or self._sysmon_worker is not None:
            self._resume_stream_after_boot = "sysmon"
            self._stop_sysmon_stream(send_idle_frame=False)
            paused_workers.append("sysmon")

        if not already_disconnected:
            hotplug_log(
                f"FDs closed & workers paused (sessions_closed={sessions_closed}, "
                f"workers={paused_workers or ['none']})"
            )

        if self.util_auto_dim:
            self.auto_dim_status.setText("Paused (keyboard disconnected)")

        if status.connected and not status.accessible:
            self._set_status_pill("No Permission", "StatusPillWarning")
            self._set_footer(status.error, is_error=True)
            self.settings_device_label.setText(f"Detected ({status.path}) — {status.error}")
        else:
            self._set_status_pill("Disconnected", "StatusPillDisconnected")
            self.settings_device_label.setText(
                f"Not connected ({status.error or 'check USB cable'})"
            )
            if was_booting:
                self._set_footer("Keyboard unplugged during boot — reconnect cancelled")

    def _resume_overlays_after_reconnect(self) -> None:
        """Resume enabled background overlays cleanly after single state-restore succeeds."""
        if self._utilities_paused_from_tray:
            return
        self._overlay_manager.set_volume_osd(self.util_volume_osd)
        self._overlay_manager.set_brightness_osd(self.util_brightness_osd)
        self._overlay_manager.set_notif_flash(self.util_notif_flash)
        self._overlay_manager.set_battery_alert(
            self.util_battery_alert, self.util_low_battery_threshold
        )
        self._overlay_manager.set_mic_mute_flash(self.util_mic_mute_flash)
        self._overlay_manager.set_app_aware(self.util_app_aware, self.util_app_rules)
        # Auto-Dim waits its 3.0s post-connect grace before arming
        self._schedule_autodim_grace()

    def _on_boot_watchdog_tick(self) -> None:
        """Rapidly detect unplug (or node change) during the 3.0s Booting... countdown."""
        if self._usb_state != "booting":
            self._boot_watch_timer.stop()
            return
        status = self.controller.detect_device()
        if not (status.connected and status.accessible):
            self._handle_usb_disconnected(status, reason="unplugged during boot grace")
        elif status.path != self._boot_target_path:
            # Rapid unplug + replug to a new hidraw node -> restart full 3.0s boot countdown
            self._enter_boot_grace(status)

    def _on_restore_verify_timeout(self) -> None:
        """Safe +1.0s verification retry (at ~4.0s post-replug) in case power-on LED init swallowed restore."""
        if (
            self._usb_state != "connected"
            or self._reconnecting
            or self.current_mode in (MUSIC_MODE_ID, SYSMON_MODE_ID)
            or self.controller.active_priority > 0
        ):
            return
        status = self.controller.detect_device()
        if not (status.connected and status.accessible):
            self._handle_usb_disconnected(status, reason="lost before verify restore")
            return
        try:
            self.controller.apply(
                mode=self.last_hw_mode,
                brightness=self._effective_brightness(),
                speed=self.current_speed,
            )
            hotplug_log(
                f"Verification restore sent ({status.path}, iface={status.interface})"
            )
        except VortexDeviceError as exc:
            hotplug_log(f"Verification restore failed: {exc}")

    def _on_boot_grace_complete(self) -> None:
        """Single-owner idempotent reconnect: fresh Interface-1 rescan, restore, verify retry, then resume."""
        self._boot_watch_timer.stop()
        if self._reconnecting or self._usb_state != "booting":
            self.controller.release_priority("usb_boot_grace")
            return

        self._reconnecting = True
        try:
            # Always rescan dynamically — strictly matching control Interface 1
            status = self.controller.detect_device()
            if not (status.connected and status.accessible):
                self._handle_usb_disconnected(status, reason="missing after boot grace")
                return

            # Release boot guard and enable 6.0s post-reconnect HID TX logging (covers 3.0s + 4.0s retry)
            self.controller.release_priority("usb_boot_grace")
            self._boot_target_path = ""
            self.controller.mark_reconnected(trace_seconds=6.0)
            hotplug_log(
                f"HID opened ({status.path}, iface={status.interface}) — sending state-restore"
            )

            resume_stream = self._resume_stream_after_boot
            self._resume_stream_after_boot = None

            restore_ok = True
            schedule_verify = False
            try:
                if resume_stream == "music" or self.current_mode == MUSIC_MODE_ID:
                    self._start_music_stream()
                elif resume_stream == "sysmon" or self.current_mode == SYSMON_MODE_ID:
                    self._start_sysmon_stream()
                else:
                    # Send lighting state-restore at 3.0s and schedule one verification retry at +1.0s
                    self.controller.apply(
                        mode=self.last_hw_mode,
                        brightness=self._effective_brightness(),
                        speed=self.current_speed,
                    )
                    schedule_verify = True
            except VortexDeviceError as exc:
                restore_ok = False
                self._set_footer(f"Reconnect restore failed: {exc}", is_error=True)

            # Re-verify device is still connected before flipping badge to green Connected
            final_status = self.controller.detect_device()
            if not (final_status.connected and final_status.accessible):
                self._handle_usb_disconnected(final_status, reason="lost during restore")
                return

            self._usb_state = "connected"
            self._last_device_path = final_status.path
            self.keytest_page.refresh_device_binding(connected=True)
            self._resume_overlays_after_reconnect()
            if schedule_verify:
                self._restore_verify_timer.start(1000)
            self._set_status_pill(f"Connected · {final_status.path}", "StatusPillConnected")
            self.settings_device_label.setText(
                f"{final_status.product}  ({final_status.backend}, "
                f"{final_status.path}, iface {final_status.interface})"
            )
            if restore_ok:
                mode_name = DEFAULT_MODE_NAMES.get(self.current_mode, "Lighting")
                self._set_footer(f"Reconnected: restored {mode_name} ({final_status.path})")
        finally:
            self._reconnecting = False

    def refresh_device_status(self) -> None:
        status = self.controller.detect_device()

        if status.connected and status.accessible:
            if self._usb_state == "init":
                # Already connected and booted when GUI launched
                self._usb_state = "connected"
                self._last_device_path = status.path
                self._set_status_pill(f"Connected · {status.path}", "StatusPillConnected")
                self.settings_device_label.setText(
                    f"{status.product}  ({status.backend}, "
                    f"{status.path}, iface {status.interface})"
                )
            elif self._usb_state == "disconnected":
                # Newly plugged in -> wait 3.0s for firmware boot before opening HID
                self._enter_boot_grace(status)
            elif self._usb_state == "booting":
                if status.path != self._boot_target_path:
                    self._enter_boot_grace(status)
            elif self._usb_state == "connected":
                if self._last_device_path and status.path != self._last_device_path:
                    # Re-enumerated on a new hidraw node between polls -> treat as replug
                    self._enter_boot_grace(status)
                else:
                    self._last_device_path = status.path
                    self._set_status_pill(f"Connected · {status.path}", "StatusPillConnected")
                    self.settings_device_label.setText(
                        f"{status.product}  ·  Backend: {status.backend}  ·  "
                        f"Endpoint: {status.path} (iface {status.interface})"
                    )
        else:
            self._handle_usb_disconnected(status)

    def _send_current_state(self) -> None:
        self._restore_verify_timer.stop()
        if self.current_mode in (MUSIC_MODE_ID, SYSMON_MODE_ID):
            return
        if self._usb_state == "booting":
            return
        eff_b = self._effective_brightness()
        try:
            _, endpoint = self.controller.apply(
                mode=self.current_mode,
                brightness=eff_b,
                speed=self.current_speed,
            )
            mode_name = DEFAULT_MODE_NAMES[self.current_mode]
            if eff_b == 0:
                self._set_footer(f"Backlight OFF ({endpoint})")
            elif self.current_mode == 0x00:
                self._set_footer(
                    f"Applied {mode_name} (0x{self.current_mode:02X}, "
                    f"{BRIGHTNESS_LABELS[eff_b]}) — {endpoint}"
                )
            else:
                self._set_footer(
                    f"Applied {mode_name} (0x{self.current_mode:02X}, "
                    f"{BRIGHTNESS_LABELS[eff_b]}, Speed {SPEED_LABELS[self.current_speed]}/5) — {endpoint}"
                )
        except VortexDeviceError as exc:
            self._set_footer(str(exc), is_error=True)
            self.refresh_device_status()

    # ===================================================================
    # SYSTEM TRAY & WINDOW LIFECYCLE
    # ===================================================================

    @property
    def has_system_tray(self) -> bool:
        return self._tray_icon is not None and self._tray_icon.isVisible()

    def _setup_system_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_icon = None
            return

        tray = QSystemTrayIcon(self.windowIcon(), self)
        tray.setToolTip("VortexSeries Mono 75 v1")

        menu = QMenu(self)
        menu.aboutToShow.connect(self._update_tray_menu)

        self._tray_toggle_win_action = menu.addAction("Show / Hide Control Center")
        self._tray_toggle_win_action.triggered.connect(self.toggle_window_visibility)

        menu.addSeparator()

        mode_menu = menu.addMenu("Lighting Mode")
        for key, label in (
            ("steady", "Steady"),
            ("breath", "Breathing"),
            ("music2", "Music Mode 2"),
            ("off", "Off"),
        ):
            act = mode_menu.addAction(label)
            act.setCheckable(True)
            act.triggered.connect(lambda _checked=False, k=key: self._tray_select_mode(k))
            self._tray_mode_actions[key] = act

        self._tray_utils_action = menu.addAction("Pause Smart Utilities")
        self._tray_utils_action.triggered.connect(self._tray_toggle_utilities)

        menu.addSeparator()

        quit_act = menu.addAction("Quit")
        quit_act.triggered.connect(self.quit_application)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()

        self._tray_menu = menu
        self._tray_icon = tray
        self._update_tray_menu()

    def _update_tray_menu(self) -> None:
        if self._tray_toggle_win_action is not None:
            self._tray_toggle_win_action.setText(
                "Hide Control Center" if self.isVisible() else "Show Control Center"
            )
        if self._tray_mode_actions:
            is_off = (not self.power_on) and self.current_mode not in (MUSIC_MODE_ID, SYSMON_MODE_ID)
            is_music2 = self.current_mode == MUSIC_MODE_ID and self.music_submode == MUSIC_SUBMODE_2
            self._tray_mode_actions["steady"].setChecked(not is_off and self.current_mode == 0x00)
            self._tray_mode_actions["breath"].setChecked(not is_off and self.current_mode == 0x01)
            self._tray_mode_actions["music2"].setChecked(is_music2)
            self._tray_mode_actions["off"].setChecked(is_off)
        if self._tray_utils_action is not None:
            self._tray_utils_action.setText(
                "Resume Smart Utilities"
                if self._utilities_paused_from_tray
                else "Pause Smart Utilities"
            )

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_window_visibility()

    def show_and_raise(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self.keytest_page.set_active(self.active_tab == 0)
        self._update_tray_menu()

    def toggle_window_visibility(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
            self.keytest_page.set_active(False)
            self._update_tray_menu()
        else:
            self.show_and_raise()

    def _tray_select_mode(self, mode_key: str) -> None:
        if mode_key == "steady":
            self.power_on = True
            self._select_mode(0x00)
        elif mode_key == "breath":
            self.power_on = True
            self._select_mode(0x01)
        elif mode_key == "music2":
            self.music_submode = MUSIC_SUBMODE_2
            self._select_mode(MUSIC_MODE_ID)
        elif mode_key == "off":
            if self._music_running or self._music_worker is not None:
                self._stop_music_stream(send_idle_frame=False)
            if self._sysmon_running or self._sysmon_worker is not None:
                self._stop_sysmon_stream(send_idle_frame=False)
            self.current_mode = self.last_hw_mode
            self.power_on = False
            self._schedule_apply()
        self._update_tray_menu()

    def _tray_toggle_utilities(self) -> None:
        if self._utilities_paused_from_tray:
            self._utilities_paused_from_tray = False
            if self._usb_state == "connected":
                self._resume_overlays_after_reconnect()
            self._set_footer("Smart Utilities resumed")
        else:
            self._utilities_paused_from_tray = True
            self._cancel_autodim_grace()
            self._overlay_manager.pause_all_for_disconnect()
            self._set_footer("Smart Utilities paused from system tray")
        self._update_tray_menu()

    def quit_application(self) -> None:
        """Perform a full clean shutdown (stopping all background threads and closing HID FDs)."""
        self._force_quit = True
        self.close()
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.quit()

    def closeEvent(self, event: Any) -> None:
        if (
            not self._force_quit
            and self.minimize_to_tray
            and self._tray_icon is not None
            and self._tray_icon.isVisible()
        ):
            event.ignore()
            self.hide()
            self.keytest_page.set_active(False)
            self._update_tray_menu()
            return

        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.removeEventFilter(self)
        if self._instance_guard is not None:
            self._instance_guard.stop()
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.controller.set_on_disconnect(None)
        self.keytest_page.stop()
        self._cancel_autodim_grace()
        self._cancel_boot_grace()
        self.controller.close_all_sessions()
        was_streaming = (
            self._music_running
            or self._music_worker is not None
            or self._sysmon_running
            or self._sysmon_worker is not None
            or self.controller.active_priority > 0
        )
        self._overlay_manager.stop_all()
        if self._music_running or self._music_worker is not None:
            self._stop_music_stream(send_idle_frame=False)
        if self._sysmon_running or self._sysmon_worker is not None:
            self._stop_sysmon_stream(send_idle_frame=False)
        if was_streaming:
            # Cleanly restore last hardware mode so keyboard isn't left dark after app closes
            try:
                self.controller.apply(
                    mode=self.last_hw_mode,
                    brightness=self._effective_brightness(),
                    speed=self.current_speed,
                )
            except VortexDeviceError:
                pass
        super().closeEvent(event)
        if app_inst is not None:
            app_inst.quit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vortex-mono75",
        description="VortexSeries Mono 75 v1 Control Center",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start hidden in the system tray without showing the main window.",
    )
    raw_argv = sys.argv if argv is None else argv
    args, qt_args = parser.parse_known_args(raw_argv[1:])

    app = QApplication([raw_argv[0], *qt_args])
    app.setApplicationName("VortexSeries Mono 75 v1")
    app.setApplicationVersion(APP_VERSION)
    app.setDesktopFileName(APP_DESKTOP_ID)
    app.setWindowIcon(make_app_icon())
    app.setStyleSheet(DARK_STYLESHEET)

    if QSystemTrayIcon.isSystemTrayAvailable():
        app.setQuitOnLastWindowClosed(False)

    # Single-instance guard: if already running in tray, bring existing window to front and exit
    instance_guard = SingleInstanceGuard()
    if instance_guard.try_activate_existing():
        return 0

    font = QFont()
    font.setPointSize(10)
    app.setFont(font)

    controller = VortexController(backend="auto")
    window = VortexBacklightWindow(controller, instance_guard=instance_guard)
    instance_guard.start_server(window.show_and_raise)

    if args.minimized and window.has_system_tray:
        window.keytest_page.set_active(False)
        window._update_tray_menu()
    else:
        window.show()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
