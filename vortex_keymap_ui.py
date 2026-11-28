#!/usr/bin/env python3
"""Separated Keybinds & Macros UI pages + interactive keyboard picker for VortexSeries Mono 75 v1."""

from __future__ import annotations

import copy
import threading
from typing import Any

from PySide6.QtCore import QByteArray, QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vortex_driver import (
    DISABLE_KEY_CODE,
    FN_KEY_CODE,
    HID_KEY_OPTIONS,
    MACRO_PRESETS,
    MAX_KEY_REMAPS,
    MAX_MACRO_EVENTS,
    MAX_MACRO_SLOTS,
    KeyInfo,
    VortexController,
    VortexDeviceError,
    hid_key_name,
    parse_keyboard_layout,
    text_to_macro_events,
)


class FlashSignalBridge(QObject):
    """Marshals background flash upload / factory reset progress onto the Qt UI thread."""

    progress = Signal(int, int)
    finished = Signal(str, str)  # (action_name, endpoint)
    failed = Signal(str)


class FlashTaskRunner:
    """Runs paced onboard flash uploads or factory reset without blocking the UI thread."""

    def __init__(self, controller: VortexController, bridge: FlashSignalBridge) -> None:
        self._controller = controller
        self._bridge = bridge
        self._busy = False
        self._lock = threading.Lock()

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def start_upload(
        self,
        keybinds: dict[int, int],
        macros: list[dict[str, Any]],
        action_name: str = "upload",
    ) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy = True

        kb_copy = dict(keybinds)
        macros_copy = copy.deepcopy(macros)

        def _worker() -> None:
            try:
                endpoint = self._controller.upload_keybinds_and_macros(
                    kb_copy,
                    macros_copy,
                    on_progress=lambda sent, total: self._bridge.progress.emit(sent, total),
                )
                self._bridge.finished.emit(action_name, endpoint)
            except VortexDeviceError as exc:
                self._bridge.failed.emit(str(exc))
            except Exception as exc:  # pragma: no cover
                self._bridge.failed.emit(f"Unexpected upload error: {exc}")
            finally:
                with self._lock:
                    self._busy = False

        threading.Thread(target=_worker, name="vortex-flash-upload", daemon=True).start()
        return True

    def start_factory_reset(self) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy = True

        def _worker() -> None:
            try:
                endpoint = self._controller.factory_reset()
                self._bridge.finished.emit("factory_reset", endpoint)
            except VortexDeviceError as exc:
                self._bridge.failed.emit(str(exc))
            except Exception as exc:  # pragma: no cover
                self._bridge.failed.emit(f"Unexpected reset error: {exc}")
            finally:
                with self._lock:
                    self._busy = False

        threading.Thread(target=_worker, name="vortex-factory-reset", daemon=True).start()
        return True


def _short_key_label(name: str) -> str:
    if len(name) > 4:
        return {
            "Backspace": "Bksp",
            "L_Shift": "LShft",
            "R_Shift": "RShft",
            "L_Ctrl": "LCtrl",
            "R_Ctrl": "RCtrl",
            "L_Alt": "LAlt",
            "R_Alt": "RAlt",
            "L_Win": "Win",
            "R_Win": "RWin",
            "Space": "Space",
            "Enter": "Ent",
            "Disabled": "OFF",
        }.get(name, name[:4])
    if len(name) == 2 and name not in (
        "Fn", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "Up"
    ):
        return name[0]
    return name


class InteractiveKeyboardWidget(QWidget):
    """Flat 2D procedural 75% Mono 75 v1 keyboard layout.

    Highlights selected keys (orange accent), remapped keys (steel cyan), disabled keys (muted red),
    and macro-bound keys (amber).
    """

    key_clicked = Signal(int, str)

    def __init__(
        self,
        highlight_mode: str = "keybinds",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._highlight_mode = highlight_mode
        self._canvas_w, self._canvas_h, self._keys = parse_keyboard_layout()
        self._selected_code: int = 0
        self._hovered_idx: int = -1
        self._keybinds: dict[int, int] = {}
        self._macro_triggers: dict[int, str] = {}
        self._key_rects: list[tuple[QRectF, KeyInfo]] = []

        if self._keys:
            self._min_x = min(k.x for k in self._keys)
            self._max_x = max(k.x + k.w for k in self._keys)
            self._min_y = min(k.y for k in self._keys)
            self._max_y = max(k.y + k.h for k in self._keys)
        else:
            self._min_x, self._max_x = 0.0, self._canvas_w
            self._min_y, self._max_y = 0.0, self._canvas_h

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(195 if highlight_mode == "macros" else 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    @property
    def keys(self) -> list[KeyInfo]:
        return self._keys

    def set_bindings(
        self,
        keybinds: dict[int, int],
        macro_triggers: dict[int, str],
        selected_code: int | None = None,
    ) -> None:
        self._keybinds = dict(keybinds)
        self._macro_triggers = dict(macro_triggers)
        if selected_code is not None:
            self._selected_code = selected_code
        self.update()

    def set_selected_code(self, code: int) -> None:
        self._selected_code = code
        self.update()

    def _compute_rects(self) -> list[tuple[QRectF, KeyInfo]]:
        bounds = QRectF(self.rect())
        bezel = 14.0
        avail_w = max(10.0, bounds.width() - (bezel + 4.0) * 2)
        avail_h = max(10.0, bounds.height() - (bezel + 4.0) * 2)

        content_w = max(1.0, self._max_x - self._min_x)
        content_h = max(1.0, self._max_y - self._min_y)
        scale = min(avail_w / content_w, avail_h / content_h, 1.65)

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
        return rects

    def mouseMoveEvent(self, event: Any) -> None:
        pos = event.position()
        hit = -1
        for idx, (rect, key) in enumerate(self._key_rects):
            if rect.contains(pos):
                hit = idx
                if key.code == FN_KEY_CODE:
                    self.setToolTip("Fn — hardware modifier (cannot be customized)")
                else:
                    parts = [f"{key.name} (0x{key.code:02X})"]
                    if key.code in self._keybinds:
                        dst = self._keybinds[key.code]
                        parts.append(
                            "Disabled" if dst == DISABLE_KEY_CODE else f"Remapped → {hid_key_name(dst)}"
                        )
                    if key.code in self._macro_triggers:
                        parts.append(f"Macro: {self._macro_triggers[key.code]}")
                    self.setToolTip("  ·  ".join(parts))
                break
        if hit != self._hovered_idx:
            self._hovered_idx = hit
            self.update()

    def leaveEvent(self, _event: Any) -> None:
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.update()

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        for rect, key in self._key_rects:
            if rect.contains(pos):
                if key.code == FN_KEY_CODE:
                    return
                self._selected_code = key.code
                self.update()
                self.key_clicked.emit(key.code, key.name)
                return

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        bounds = QRectF(self.rect())
        if not self._keys:
            painter.setPen(QColor("#737373"))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "Keyboard layout unavailable")
            painter.end()
            return

        self._key_rects = self._compute_rects()

        # Compact dark matte chassis hugging the 75% key matrix tightly
        min_rx = min(r.left() for r, _ in self._key_rects)
        max_rx = max(r.right() for r, _ in self._key_rects)
        min_ry = min(r.top() for r, _ in self._key_rects)
        max_ry = max(r.bottom() for r, _ in self._key_rects)
        plate = QRectF(min_rx - 5.0, min_ry - 5.0, (max_rx - min_rx) + 10.0, (max_ry - min_ry) + 10.0)
        chassis = plate.adjusted(-10.0, -10.0, 10.0, 10.0)
        painter.setPen(QPen(QColor("#2f2f2f"), 1.0))
        painter.setBrush(QColor("#181818"))
        painter.drawRoundedRect(chassis, 8.0, 8.0)

        painter.setPen(QPen(QColor("#222222"), 1.0))
        painter.setBrush(QColor("#0f0f0f"))
        painter.drawRoundedRect(plate, 4.0, 4.0)

        avg_h = sum(r.height() for r, _ in self._key_rects) / max(1, len(self._key_rects))
        base_pt = max(6.5, min(11.0, avg_h * 0.24))
        sub_pt = max(5.4, min(8.8, avg_h * 0.19))
        inset_x = max(2.0, min(3.2, avg_h * 0.065))
        inset_top = max(1.3, min(2.2, avg_h * 0.045))
        inset_bot = max(2.8, min(5.0, avg_h * 0.115))
        dot_radius = max(2.2, min(3.2, avg_h * 0.065))
        dot_inset = dot_radius + 3.0

        main_font = self.font()
        main_font.setPointSizeF(base_pt)
        main_font.setWeight(QFont.Weight.DemiBold)

        sub_font = self.font()
        sub_font.setPointSizeF(sub_pt)
        sub_font.setWeight(QFont.Weight.Bold)

        for idx, (krect, key) in enumerate(self._key_rects):
            is_fn = key.code == FN_KEY_CODE
            is_selected = not is_fn and key.code == self._selected_code
            is_hovered = not is_fn and idx == self._hovered_idx
            is_remapped = not is_fn and key.code in self._keybinds
            is_disabled = is_remapped and self._keybinds[key.code] == DISABLE_KEY_CODE
            is_macro = not is_fn and key.code in self._macro_triggers

            if is_fn:
                base_fill = QColor("#141414")
                top_fill = QColor("#1a1a1a")
                border = QColor("#252525")
                text_color = QColor("#555555")
            elif is_macro and (self._highlight_mode == "macros" or not is_remapped):
                base_fill = QColor("#261a11" if is_hovered else "#1f150e")
                top_fill = QColor("#3a2619" if is_hovered else "#2f1f14")
                border = QColor("#e06c28")
                text_color = QColor("#f5d5be")
            elif is_disabled:
                base_fill = QColor("#291414" if is_hovered else "#211111")
                top_fill = QColor("#3a1d1d" if is_hovered else "#2e1818")
                border = QColor("#e5534b")
                text_color = QColor("#f5b8b4")
            elif is_remapped:
                base_fill = QColor("#141f25" if is_hovered else "#111a1f")
                top_fill = QColor("#1f3039" if is_hovered else "#19262d")
                border = QColor("#5da3c4")
                text_color = QColor("#d9effa")
            else:
                base_fill = QColor("#1e1e1e" if is_hovered else "#171717")
                top_fill = QColor("#2d2d2d" if is_hovered else "#232323")
                border = QColor("#454545" if is_hovered else "#2d2d2d")
                text_color = QColor("#f2f2f2" if is_hovered else "#bdbdbd")

            if is_selected:
                painter.setPen(QPen(QColor("#e06c28"), 1.6))
                if not (is_remapped or is_macro):
                    base_fill = QColor("#241b15")
                    top_fill = QColor("#33251b")
                    text_color = QColor("#ffffff")
            else:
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

            short_lbl = _short_key_label(key.name)
            if is_remapped and self._highlight_mode == "keybinds":
                dst = self._keybinds[key.code]
                sub_lbl = "OFF" if dst == DISABLE_KEY_CODE else _short_key_label(hid_key_name(dst))
                top_r = QRectF(text_rect.left(), text_rect.top(), text_rect.width(), text_rect.height() * 0.48)
                bot_r = QRectF(
                    text_rect.left(), text_rect.top() + text_rect.height() * 0.46, text_rect.width(), text_rect.height() * 0.54
                )
                painter.setFont(sub_font)
                painter.setPen(QColor("#8a8a8a"))
                painter.drawText(top_r, Qt.AlignmentFlag.AlignCenter, short_lbl)
                painter.setPen(QColor("#f5b8b4" if is_disabled else "#8fd0ee"))
                painter.drawText(bot_r, Qt.AlignmentFlag.AlignCenter, sub_lbl)
            else:
                painter.setFont(main_font)
                painter.setPen(text_color)
                painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, short_lbl)

            if is_macro:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#e06c28"))
                painter.drawEllipse(QPointF(krect.right() - dot_inset, krect.top() + dot_inset), dot_radius, dot_radius)
            elif is_remapped and self._highlight_mode == "macros":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#e5534b" if is_disabled else "#5da3c4"))
                painter.drawEllipse(QPointF(krect.right() - dot_inset, krect.top() + dot_inset), dot_radius, dot_radius)

        painter.end()


class VisualKeyPickerWidget(QWidget):
    """Full visual target key picker matching the official Vortex/QMK layout:
      - Top row: 15 vector-drawn Media & System shortcut keys
      - Bottom 6 rows: Full 104-key ANSI layout (Main + Nav/Arrows + Full Numpad)
    """

    target_clicked = Signal(int)

    # (x_u, y_u, w_u, h_u, hid_code, label, icon_kind)
    _MEDIA_ROW: tuple[tuple[int, str, str], ...] = (
        (0xEF, "My PC", "pc"),
        (0xEE, "Calculator", "calc"),
        (0xED, "Email", "mail"),
        (0xEC, "Media Player", "music"),
        (0xE8, "Play/Pause", "play_pause"),
        (0xE9, "Stop", "stop"),
        (0xEA, "Prev Track", "prev"),
        (0xEB, "Next Track", "next"),
        (0x81, "Volume Down", "vol_down"),
        (0x80, "Volume Up", "vol_up"),
        (0x7F, "Mute", "mute"),
        (0xF0, "Browser Home", "home"),
        (0xF1, "Browser Refresh", "refresh"),
        (0xF2, "Browser Stop", "close"),
        (0xF3, "Favorites", "star"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._keys: list[tuple[float, float, float, float, int, str, str]] = self._build_layout()
        self._key_rects: list[tuple[QRectF, int, str, str]] = []
        self._active_target_code: int = 0
        self._hovered_idx: int = -1
        self._enabled_pick: bool = False

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(235)
        self.setMaximumHeight(370)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:
        return QSize(920, 275)

    @classmethod
    def _build_layout(cls) -> list[tuple[float, float, float, float, int, str, str]]:
        keys: list[tuple[float, float, float, float, int, str, str]] = []

        # Row 0: 15 Media & System shortcut icon tiles (aligned across left+nav width)
        mx = 0.0
        for code, lbl, icon in cls._MEDIA_ROW:
            keys.append((mx, 0.0, 1.08, 0.90, code, lbl, icon))
            mx += 1.15

        # Row 1: Esc + F1..F12 + Print/Scroll/Pause
        y1 = 1.20
        keys.append((0.0, y1, 1.0, 0.92, 0x29, "Esc", ""))
        fx = 1.95
        for i, code in enumerate(range(0x3A, 0x3E)):
            keys.append((fx + i * 1.0, y1, 1.0, 0.92, code, f"F{i + 1}", ""))
        fx = 6.50
        for i, code in enumerate(range(0x3E, 0x42)):
            keys.append((fx + i * 1.0, y1, 1.0, 0.92, code, f"F{i + 5}", ""))
        fx = 11.05
        for i, code in enumerate(range(0x42, 0x46)):
            keys.append((fx + i * 1.0, y1, 1.0, 0.92, code, f"F{i + 9}", ""))

        nav_x = 15.50
        keys.append((nav_x + 0.0, y1, 1.0, 0.92, 0x46, "Print", ""))
        keys.append((nav_x + 1.0, y1, 1.0, 0.92, 0x47, "Scroll", ""))
        keys.append((nav_x + 2.0, y1, 1.0, 0.92, 0x48, "Pause", ""))

        # Row 2: Number row + Nav (Ins/Home/PgUp) + Numpad (NumL / * -)
        y2 = 2.32
        row2 = [
            (0x35, "`"), (0x1E, "1"), (0x1F, "2"), (0x20, "3"), (0x21, "4"),
            (0x22, "5"), (0x23, "6"), (0x24, "7"), (0x25, "8"), (0x26, "9"),
            (0x27, "0"), (0x2D, "-"), (0x2E, "="),
        ]
        x = 0.0
        for code, lbl in row2:
            keys.append((x, y2, 1.0, 1.0, code, lbl, ""))
            x += 1.0
        keys.append((x, y2, 2.05, 1.0, 0x2A, "Backspace", ""))

        keys.append((nav_x + 0.0, y2, 1.0, 1.0, 0x49, "Ins", ""))
        keys.append((nav_x + 1.0, y2, 1.0, 1.0, 0x4A, "Home", ""))
        keys.append((nav_x + 2.0, y2, 1.0, 1.0, 0x4B, "PgUp", ""))

        num_x = 18.95
        keys.append((num_x + 0.0, y2, 1.0, 1.0, 0x53, "NumL", ""))
        keys.append((num_x + 1.0, y2, 1.0, 1.0, 0x54, "/", ""))
        keys.append((num_x + 2.0, y2, 1.0, 1.0, 0x55, "*", ""))
        keys.append((num_x + 3.0, y2, 1.0, 1.0, 0x56, "-", ""))

        # Row 3: QWERTY + Nav (Del/End/PgDn) + Numpad 7 8 9 + (2u tall)
        y3 = 3.32
        keys.append((0.0, y3, 1.50, 1.0, 0x2B, "Tab", ""))
        row3 = [
            (0x14, "Q"), (0x1A, "W"), (0x08, "E"), (0x15, "R"), (0x17, "T"),
            (0x1C, "Y"), (0x18, "U"), (0x0C, "I"), (0x12, "O"), (0x13, "P"),
            (0x2F, "["), (0x30, "]"),
        ]
        x = 1.50
        for code, lbl in row3:
            keys.append((x, y3, 1.0, 1.0, code, lbl, ""))
            x += 1.0
        keys.append((x, y3, 1.55, 1.0, 0x31, "\\", ""))

        keys.append((nav_x + 0.0, y3, 1.0, 1.0, 0x4C, "Del", ""))
        keys.append((nav_x + 1.0, y3, 1.0, 1.0, 0x4D, "End", ""))
        keys.append((nav_x + 2.0, y3, 1.0, 1.0, 0x4E, "PgDn", ""))

        keys.append((num_x + 0.0, y3, 1.0, 1.0, 0x5F, "7", ""))
        keys.append((num_x + 1.0, y3, 1.0, 1.0, 0x60, "8", ""))
        keys.append((num_x + 2.0, y3, 1.0, 1.0, 0x61, "9", ""))
        keys.append((num_x + 3.0, y3, 1.0, 2.0, 0x57, "+", ""))

        # Row 4: ASDF + Numpad 4 5 6
        y4 = 4.32
        keys.append((0.0, y4, 1.75, 1.0, 0x39, "Caps", ""))
        row4 = [
            (0x04, "A"), (0x16, "S"), (0x07, "D"), (0x09, "F"), (0x0A, "G"),
            (0x0B, "H"), (0x0D, "J"), (0x0E, "K"), (0x0F, "L"), (0x33, ";"),
            (0x34, "'"),
        ]
        x = 1.75
        for code, lbl in row4:
            keys.append((x, y4, 1.0, 1.0, code, lbl, ""))
            x += 1.0
        keys.append((x, y4, 2.30, 1.0, 0x28, "Enter", ""))

        keys.append((num_x + 0.0, y4, 1.0, 1.0, 0x5C, "4", ""))
        keys.append((num_x + 1.0, y4, 1.0, 1.0, 0x5D, "5", ""))
        keys.append((num_x + 2.0, y4, 1.0, 1.0, 0x5E, "6", ""))

        # Row 5: ZXCV + Up arrow + Numpad 1 2 3 Enter (2u tall)
        y5 = 5.32
        keys.append((0.0, y5, 2.25, 1.0, 0xE1, "L_Shift", ""))
        row5 = [
            (0x1D, "Z"), (0x1B, "X"), (0x06, "C"), (0x19, "V"), (0x05, "B"),
            (0x11, "N"), (0x10, "M"), (0x36, ",<"), (0x37, ".>"), (0x38, "/?"),
        ]
        x = 2.25
        for code, lbl in row5:
            keys.append((x, y5, 1.0, 1.0, code, lbl, ""))
            x += 1.0
        keys.append((x, y5, 2.80, 1.0, 0xE5, "R_Shift", ""))

        keys.append((nav_x + 1.0, y5, 1.0, 1.0, 0x52, "Up", ""))

        keys.append((num_x + 0.0, y5, 1.0, 1.0, 0x59, "1", ""))
        keys.append((num_x + 1.0, y5, 1.0, 1.0, 0x5A, "2", ""))
        keys.append((num_x + 2.0, y5, 1.0, 1.0, 0x5B, "3", ""))
        keys.append((num_x + 3.0, y5, 1.0, 2.0, 0x58, "Enter", ""))

        # Row 6: Bottom Modifiers + Left/Down/Right + Numpad 0 (2u) .
        y6 = 6.32
        row6 = [
            (0xE0, "L_Ctrl", 1.30),
            (0xE3, "Win", 1.25),
            (0xE2, "L_Alt", 1.30),
            (0x2C, "Space", 6.95),
            (0xE6, "Alt", 1.25),
            (0x65, "App", 1.35),
            (0xE4, "R_Ctrl", 1.65),
        ]
        x = 0.0
        for code, lbl, w in row6:
            keys.append((x, y6, w, 1.0, code, lbl, ""))
            x += w

        keys.append((nav_x + 0.0, y6, 1.0, 1.0, 0x50, "Left", ""))
        keys.append((nav_x + 1.0, y6, 1.0, 1.0, 0x51, "Down", ""))
        keys.append((nav_x + 2.0, y6, 1.0, 1.0, 0x4F, "Right", ""))

        keys.append((num_x + 0.0, y6, 2.0, 1.0, 0x62, "0", ""))
        keys.append((num_x + 2.0, y6, 1.0, 1.0, 0x63, ".", ""))

        return keys

    def set_state(self, active_target_code: int, enabled: bool) -> None:
        self._active_target_code = active_target_code
        self._enabled_pick = enabled
        self.update()

    def _compute_rects(self) -> list[tuple[QRectF, int, str, str]]:
        outer = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        pad_x = 14.0
        pad_y = 12.0
        avail_w = max(10.0, outer.width() - pad_x * 2)
        avail_h = max(10.0, outer.height() - pad_y * 2)

        total_w = 22.95
        total_h = 7.32
        unit = min(avail_w / total_w, avail_h / total_h)
        ox = outer.left() + (outer.width() - total_w * unit) * 0.5
        oy = outer.top() + (outer.height() - total_h * unit) * 0.5
        gap = max(1.4, unit * 0.065)

        rects: list[tuple[QRectF, int, str, str]] = []
        for x, y, w, h, code, lbl, icon in self._keys:
            r = QRectF(
                ox + x * unit + gap,
                oy + y * unit + gap,
                max(4.0, w * unit - gap * 2),
                max(4.0, h * unit - gap * 2),
            )
            rects.append((r, code, lbl, icon))
        return rects

    def mouseMoveEvent(self, event: Any) -> None:
        pos = event.position()
        hit = -1
        for idx, (rect, code, lbl, _icon) in enumerate(self._key_rects):
            if rect.contains(pos):
                hit = idx
                self.setToolTip(f"{lbl} (0x{code:02X}) — click to bind")
                break
        if hit != self._hovered_idx:
            self._hovered_idx = hit
            self.update()

    def leaveEvent(self, _event: Any) -> None:
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.update()

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self._enabled_pick:
            return
        pos = event.position()
        for rect, code, _lbl, _icon in self._key_rects:
            if rect.contains(pos):
                self.target_clicked.emit(code)
                return

    # Built-in minimalist 16x16 monochrome SVG icons (1.5px stroke, self-contained)
    _MEDIA_SVG_TEMPLATES: dict[str, str] = {
        "pc": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<rect x="1.75" y="2.5" width="12.5" height="8.5" rx="1.5"/>'
            '<path d="M8 11v2.5M5 13.5h6"/>'
            "</svg>"
        ),
        "calc": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<rect x="3" y="1.75" width="10" height="12.5" rx="1.5"/>'
            '<rect x="5" y="3.75" width="6" height="2.75" rx="0.5"/>'
            '<path d="M5.5 9h.01M8 9h.01M10.5 9h.01M5.5 11.5h.01M8 11.5h.01M10.5 11.5h.01"/>'
            "</svg>"
        ),
        "mail": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<rect x="1.75" y="3.25" width="12.5" height="9.5" rx="1.5"/>'
            '<path d="M2.25 4.25L8 8.75l5.75-4.5"/>'
            "</svg>"
        ),
        "music": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M6 11.5V3.75l7-1.5V10"/>'
            '<circle cx="4.5" cy="11.75" r="1.75"/>'
            '<circle cx="11.5" cy="10.25" r="1.75"/>'
            "</svg>"
        ),
        "play_pause": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M2.25 4.25L7.5 8l-5.25 3.75V4.25zM10.25 4.25v7.5M13.25 4.25v7.5"/>'
            "</svg>"
        ),
        "stop": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<rect x="4" y="4" width="8" height="8" rx="1.4"/>'
            "</svg>"
        ),
        "prev": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M3 4v8M12.5 4.25L6.25 8l6.25 3.75V4.25z"/>'
            "</svg>"
        ),
        "next": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M3.5 4.25L9.75 8l-6.25 3.75V4.25zM13 4v8"/>'
            "</svg>"
        ),
        "vol_down": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M2 6h2.75L8.25 3v10L4.75 10H2V6zM10.75 8h3.5"/>'
            "</svg>"
        ),
        "vol_up": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M2 6h2.75L8.25 3v10L4.75 10H2V6zM10.5 8h4M12.5 6v4"/>'
            "</svg>"
        ),
        "mute": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M2 6h2.75L8.25 3v10L4.75 10H2V6zM10.75 6l3.5 4M14.25 6l-3.5 4"/>'
            "</svg>"
        ),
        "home": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M2.25 7.5L8 2.5l5.75 5M4 6.5v6.25a.75.75 0 0 0 .75.75h6.5a.75.75 0 0 0 .75-.75V6.5"/>'
            "</svg>"
        ),
        "refresh": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M13 8a5 5 0 1 1-1.35-3.42L13 6M13 2.75V6H9.75"/>'
            "</svg>"
        ),
        "close": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M4 4l8 8M12 4l-8 8"/>'
            "</svg>"
        ),
        "star": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M8 2.25l1.75 3.55 3.92.57-2.84 2.76.67 3.9L8 11.18l-3.5 1.85.67-3.9-2.84-2.76 3.92-.57L8 2.25z"/>'
            "</svg>"
        ),
    }

    _svg_renderer_cache: dict[tuple[str, str], QSvgRenderer] = {}

    @classmethod
    def _get_media_svg_renderer(cls, icon: str, color_hex: str) -> QSvgRenderer | None:
        key = (icon, color_hex)
        renderer = cls._svg_renderer_cache.get(key)
        if renderer is not None:
            return renderer
        tmpl = cls._MEDIA_SVG_TEMPLATES.get(icon)
        if tmpl is None:
            return None
        svg_bytes = QByteArray(tmpl.format(color=color_hex).encode("utf-8"))
        renderer = QSvgRenderer(svg_bytes)
        cls._svg_renderer_cache[key] = renderer
        return renderer

    @classmethod
    def _draw_media_icon(cls, painter: QPainter, rect: QRectF, icon: str, color: QColor) -> None:
        renderer = cls._get_media_svg_renderer(icon, color.name())
        if renderer is None or not renderer.isValid():
            return
        side = max(12.0, min(rect.width(), rect.height()) * 0.62)
        target = QRectF(
            rect.center().x() - side * 0.5,
            rect.center().y() - side * 0.5,
            side,
            side,
        )
        renderer.render(painter, target)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor("#2a2a2a"), 1.0))
        painter.setBrush(QColor("#161616"))
        painter.drawRoundedRect(outer, 6.0, 6.0)

        self._key_rects = self._compute_rects()
        if not self._key_rects:
            painter.end()
            return

        avg_h = sum(r.height() for r, _, _, _ in self._key_rects[:30]) / 30.0
        font_pt = max(6.4, min(10.0, avg_h * 0.29))
        key_rad = 4.0

        font = self.font()
        font.setPointSizeF(font_pt)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)

        for idx, (krect, code, lbl, icon) in enumerate(self._key_rects):
            is_active = self._enabled_pick and code == self._active_target_code
            is_hovered = self._enabled_pick and idx == self._hovered_idx

            if is_active:
                fill = QColor("#e06c28")
                border = QColor("#f3965e")
                fg = QColor("#ffffff")
                pen_w = 1.4
            elif is_hovered:
                fill = QColor("#2a2a2a")
                border = QColor("#e06c28")
                fg = QColor("#ffffff")
                pen_w = 1.2
            elif not self._enabled_pick:
                fill = QColor("#191919")
                border = QColor("#252525")
                fg = QColor("#555555")
                pen_w = 1.0
            else:
                fill = QColor("#202020")
                border = QColor("#2f2f2f")
                fg = QColor("#c8c8c8")
                pen_w = 1.0

            painter.setPen(QPen(border, pen_w))
            painter.setBrush(fill)
            painter.drawRoundedRect(krect, key_rad, key_rad)

            if icon:
                self._draw_media_icon(painter, krect, icon, fg)
            else:
                painter.setPen(fg)
                painter.drawText(krect, Qt.AlignmentFlag.AlignCenter, lbl)

        painter.end()


class KeybindsPage(QWidget):
    """Dedicated Keybinds tab matching the visual Mono 75 v1 + full target keyboard picker."""

    data_changed = Signal()
    upload_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._keybinds: dict[int, int] = {}
        self._macro_triggers: dict[int, str] = {}
        self._selected_code: int = 0x49  # Default to Ins (just like reference layout)
        self._selected_name: str = "Ins"
        self._updating_ui = False

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Top Flat 2D Procedural Mono 75 v1 Keyboard Selector
        self.kb_widget = InteractiveKeyboardWidget(highlight_mode="keybinds")
        self.kb_widget.setMaximumHeight(360)
        self.kb_widget.key_clicked.connect(self._on_key_clicked)
        layout.addWidget(self.kb_widget, 5)

        # Slim Middle Action Strip (Selected Key status + Disable/Reset/Clear + Upload)
        bar = QFrame()
        bar.setObjectName("ControlCard")
        bar.setFixedHeight(44)
        bar_row = QHBoxLayout(bar)
        bar_row.setContentsMargins(12, 4, 12, 4)
        bar_row.setSpacing(8)

        self.sel_key_badge = QLabel("Ins (0x49)")
        self.sel_key_badge.setObjectName("ValueBadge")

        self.subtitle_lbl = QLabel("Click any key below to remap Ins")
        self.subtitle_lbl.setObjectName("ControlHint")

        self.slots_badge = QLabel(f"0 / {MAX_KEY_REMAPS}")
        self.slots_badge.setObjectName("ValueBadge")

        self.disable_key_btn = QPushButton("Disable Key")
        self.disable_key_btn.setObjectName("IconButton")
        self.disable_key_btn.setCheckable(True)
        self.disable_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.disable_key_btn.clicked.connect(self._on_disable_key_clicked)

        self.restore_key_btn = QPushButton("Reset Key")
        self.restore_key_btn.setObjectName("IconButton")
        self.restore_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.restore_key_btn.clicked.connect(self._restore_selected_key)

        self.clear_all_btn = QPushButton("Clear All")
        self.clear_all_btn.setObjectName("IconButton")
        self.clear_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_all_btn.clicked.connect(self._clear_all_keybinds)

        self.upload_btn = QPushButton("Upload to Keyboard")
        self.upload_btn.setObjectName("MusicToggleButton")
        self.upload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.upload_btn.clicked.connect(self.upload_requested.emit)

        bar_row.addWidget(self.sel_key_badge)
        bar_row.addWidget(self.subtitle_lbl, 1)
        bar_row.addWidget(self.slots_badge)
        bar_row.addWidget(self.disable_key_btn)
        bar_row.addWidget(self.restore_key_btn)
        bar_row.addWidget(self.clear_all_btn)
        bar_row.addWidget(self.upload_btn)
        layout.addWidget(bar, 0)

        # Bottom Full Visual Target Picker (15 Media Icons + 104-Key ANSI + Nav + Numpad)
        self.picker_widget = VisualKeyPickerWidget()
        self.picker_widget.target_clicked.connect(self._on_picker_target_clicked)
        layout.addWidget(self.picker_widget, 5)
        layout.addStretch(1)

        self._refresh_views()

    def set_busy(self, busy: bool) -> None:
        self.upload_btn.setEnabled(not busy)
        self.upload_btn.setText("Uploading…" if busy else "Upload to Keyboard")

    def set_state(self, keybinds: dict[int, int], macro_triggers: dict[int, str]) -> None:
        self._keybinds = dict(keybinds)
        self._macro_triggers = dict(macro_triggers)
        self._refresh_views()

    def get_keybinds(self) -> dict[int, int]:
        return dict(self._keybinds)

    def _on_key_clicked(self, code: int, name: str) -> None:
        self._selected_code = code
        self._selected_name = name
        self._refresh_views()

    def _on_picker_target_clicked(self, dst_code: int) -> None:
        if self._selected_code == 0:
            return
        src = self._selected_code
        if dst_code == src:
            self._keybinds.pop(src, None)
        else:
            if src not in self._keybinds and len(self._keybinds) >= MAX_KEY_REMAPS:
                QMessageBox.warning(
                    self,
                    "Remap Limit Reached",
                    f"The Mono 75 v1 firmware supports up to {MAX_KEY_REMAPS} key remaps/disables.",
                )
                return
            self._keybinds[src] = dst_code

        self._refresh_views()
        self.data_changed.emit()

    def _on_disable_key_clicked(self) -> None:
        if self._selected_code == 0:
            return
        src = self._selected_code
        if self._keybinds.get(src) == DISABLE_KEY_CODE:
            self._keybinds.pop(src, None)
        else:
            if src not in self._keybinds and len(self._keybinds) >= MAX_KEY_REMAPS:
                QMessageBox.warning(
                    self,
                    "Remap Limit Reached",
                    f"The Mono 75 v1 firmware supports up to {MAX_KEY_REMAPS} key remaps/disables.",
                )
                self._refresh_views()
                return
            self._keybinds[src] = DISABLE_KEY_CODE
        self._refresh_views()
        self.data_changed.emit()

    def _restore_selected_key(self) -> None:
        if self._selected_code == 0:
            return
        if self._selected_code in self._keybinds:
            self._keybinds.pop(self._selected_code, None)
            self._refresh_views()
            self.data_changed.emit()

    def _clear_all_keybinds(self) -> None:
        if not self._keybinds:
            return
        self._keybinds.clear()
        self._refresh_views()
        self.data_changed.emit()

    def _refresh_views(self) -> None:
        self._updating_ui = True
        try:
            self.slots_badge.setText(f"{len(self._keybinds)} / {MAX_KEY_REMAPS} Remaps")
            self.kb_widget.set_bindings(self._keybinds, self._macro_triggers, self._selected_code)

            has_key = self._selected_code != 0
            self.disable_key_btn.setEnabled(has_key)
            self.restore_key_btn.setEnabled(has_key and self._selected_code in self._keybinds)
            self.clear_all_btn.setEnabled(bool(self._keybinds))

            if has_key:
                name = self._selected_name or hid_key_name(self._selected_code)
                self.sel_key_badge.setText(f"{name} (0x{self._selected_code:02X})")
                dst = self._keybinds.get(self._selected_code, 0)
                is_disabled = dst == DISABLE_KEY_CODE
                self.disable_key_btn.setChecked(is_disabled)
                if is_disabled:
                    info = "Disabled (no-op) · click any key below to remap or Reset Key"
                elif dst:
                    info = f"→ {hid_key_name(dst)} (0x{dst:02X}) · click another key below to change"
                elif self._selected_code in self._macro_triggers:
                    m_name = self._macro_triggers[self._selected_code]
                    info = f"Macro '{m_name}' bound · click a key below to replace with a keybind"
                else:
                    info = "Default · click any key or media icon below to remap"
                self.subtitle_lbl.setText(info)
                active_picker_code = 0 if is_disabled else (dst if dst else self._selected_code)
                self.picker_widget.set_state(active_picker_code, enabled=True)
            else:
                self.sel_key_badge.setText("None")
                self.subtitle_lbl.setText("Click any key on the Mono 75 v1 above to remap it")
                self.disable_key_btn.setChecked(False)
                self.picker_widget.set_state(0, enabled=False)
        finally:
            self._updating_ui = False


class MacrosPage(QWidget):
    """Dedicated Macros tab: create, edit, bind trigger keys, and reset macros (max 12 slots, 30 events)."""

    data_changed = Signal()
    upload_requested = Signal()
    reset_macros_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._macros: list[dict[str, Any]] = []
        self._keybinds: dict[int, int] = {}
        self._current_idx: int = -1
        self._updating_ui = False

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Top Interactive 75% Keyboard Trigger Map (proportioned cleanly when maximized)
        self.kb_widget = InteractiveKeyboardWidget(highlight_mode="macros")
        self.kb_widget.setMaximumHeight(320)
        self.kb_widget.key_clicked.connect(self._on_kb_key_clicked)
        layout.addWidget(self.kb_widget, 3)

        # Header + Slots Counter + Upload / Reset Buttons
        head_row = QHBoxLayout()
        head_row.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("Macros")
        title_lbl.setObjectName("ModeNameHero")
        self.subtitle_lbl = QLabel("Click any key above to bind the selected macro · Max 30 events/macro")
        self.subtitle_lbl.setObjectName("ModeMetaHero")
        title_col.addWidget(title_lbl)
        title_col.addWidget(self.subtitle_lbl)

        self.slots_badge = QLabel(f"0 / {MAX_MACRO_SLOTS} Bound")
        self.slots_badge.setObjectName("ValueBadge")

        self.upload_btn = QPushButton("Upload to Keyboard")
        self.upload_btn.setObjectName("MusicToggleButton")
        self.upload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.upload_btn.clicked.connect(self.upload_requested.emit)

        self.reset_macros_btn = QPushButton("Reset Macros")
        self.reset_macros_btn.setObjectName("IconButton")
        self.reset_macros_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_macros_btn.setToolTip("Clear all macros and upload an empty macro table to the keyboard")
        self.reset_macros_btn.clicked.connect(self.reset_macros_requested.emit)

        head_row.addLayout(title_col, 1)
        head_row.addWidget(self.slots_badge)
        head_row.addWidget(self.upload_btn)
        head_row.addWidget(self.reset_macros_btn)
        layout.addLayout(head_row)

        # Bottom Split: Left = Saved Macros Library, Right = Macro Sequence Editor
        split = QHBoxLayout()
        split.setSpacing(12)

        # --- Left Card: Macro List & Presets ---
        lib_card = QFrame()
        lib_card.setObjectName("ControlCard")
        lib_card.setMinimumWidth(250)
        lib_card.setMaximumWidth(360)
        lib_layout = QVBoxLayout(lib_card)
        lib_layout.setContentsMargins(14, 14, 14, 14)
        lib_layout.setSpacing(8)

        lib_head = QHBoxLayout()
        lib_title = QLabel("Macro Library")
        lib_title.setObjectName("ControlLabel")
        lib_head.addWidget(lib_title)
        lib_head.addStretch(1)
        lib_layout.addLayout(lib_head)

        self.macro_list = QListWidget()
        self.macro_list.setObjectName("ItemList")
        self.macro_list.currentRowChanged.connect(self._on_macro_selected)
        lib_layout.addWidget(self.macro_list, 1)

        lib_btns = QHBoxLayout()
        lib_btns.setSpacing(6)
        self.new_macro_btn = QPushButton("+ New")
        self.dup_macro_btn = QPushButton("Copy")
        self.del_macro_btn = QPushButton("Delete")
        for b in (self.new_macro_btn, self.dup_macro_btn, self.del_macro_btn):
            b.setObjectName("IconButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            lib_btns.addWidget(b)
        self.new_macro_btn.clicked.connect(self._new_macro)
        self.dup_macro_btn.clicked.connect(self._duplicate_macro)
        self.del_macro_btn.clicked.connect(self._delete_macro)
        lib_layout.addLayout(lib_btns)

        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: #2a2a2a;")
        lib_layout.addWidget(div)

        preset_lbl = QLabel("Quick Shortcut Preset")
        preset_lbl.setObjectName("ControlHint")
        lib_layout.addWidget(preset_lbl)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self.preset_combo = QComboBox()
        self.preset_combo.setObjectName("MetricCombo")
        for pname, _ in MACRO_PRESETS:
            self.preset_combo.addItem(pname)
        add_preset_btn = QPushButton("+")
        add_preset_btn.setObjectName("IconButton")
        add_preset_btn.setFixedWidth(32)
        add_preset_btn.setToolTip("Create a new macro from this shortcut preset")
        add_preset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_preset_btn.clicked.connect(self._add_preset_macro)
        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(add_preset_btn)
        lib_layout.addLayout(preset_row)

        split.addWidget(lib_card)

        # --- Right Card: Selected Macro Editor ---
        ed_card = QFrame()
        ed_card.setObjectName("ControlCard")
        ed_layout = QVBoxLayout(ed_card)
        ed_layout.setContentsMargins(16, 14, 16, 14)
        ed_layout.setSpacing(10)

        # Row 1: Name, Trigger Key, Repeat
        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)

        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("DarkInput")
        self.name_edit.setPlaceholderText("Macro name…")
        self.name_edit.textEdited.connect(self._on_macro_meta_changed)

        trig_lbl = QLabel("Trigger:")
        trig_lbl.setObjectName("ControlHint")
        self.trigger_combo = QComboBox()
        self.trigger_combo.setObjectName("MetricCombo")
        self.trigger_combo.addItem("Unbound", 0)
        seen_codes: set[int] = set()
        for k in self.kb_widget.keys:
            if k.code and k.code != FN_KEY_CODE and k.code not in seen_codes:
                seen_codes.add(k.code)
                self.trigger_combo.addItem(f"{k.name} (0x{k.code:02X})", k.code)
        self.trigger_combo.currentIndexChanged.connect(self._on_trigger_combo_changed)

        rep_lbl = QLabel("Repeat:")
        rep_lbl.setObjectName("ControlHint")
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setObjectName("IdleSpin")
        self.repeat_spin.setRange(1, 255)
        self.repeat_spin.setSuffix("×")
        self.repeat_spin.valueChanged.connect(self._on_macro_meta_changed)

        meta_row.addWidget(self.name_edit, 2)
        meta_row.addWidget(trig_lbl)
        meta_row.addWidget(self.trigger_combo, 2)
        meta_row.addWidget(rep_lbl)
        meta_row.addWidget(self.repeat_spin)
        ed_layout.addLayout(meta_row)

        # Row 2: Quick Event Insert Toolbar
        ins_row = QHBoxLayout()
        ins_row.setSpacing(6)

        self.ev_key_combo = QComboBox()
        self.ev_key_combo.setObjectName("MetricCombo")
        for code, name in HID_KEY_OPTIONS:
            self.ev_key_combo.addItem(f"{name} (0x{code:02X})", code)

        self.ev_delay_spin = QSpinBox()
        self.ev_delay_spin.setObjectName("IdleSpin")
        self.ev_delay_spin.setRange(10, 31000)
        self.ev_delay_spin.setSingleStep(10)
        self.ev_delay_spin.setValue(20)
        self.ev_delay_spin.setSuffix(" ms")

        self.add_tap_btn = QPushButton("+ Tap")
        self.add_down_btn = QPushButton("+ Down")
        self.add_up_btn = QPushButton("+ Up")
        self.type_text_btn = QPushButton("Type Text…")
        for b in (self.add_tap_btn, self.add_down_btn, self.add_up_btn, self.type_text_btn):
            b.setObjectName("IconButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_tap_btn.setToolTip("Insert Key Down + Key Up pair")
        self.add_tap_btn.clicked.connect(self._insert_tap)
        self.add_down_btn.clicked.connect(lambda: self._insert_single("down"))
        self.add_up_btn.clicked.connect(lambda: self._insert_single("up"))
        self.type_text_btn.clicked.connect(self._insert_text_prompt)

        ins_row.addWidget(self.ev_key_combo, 2)
        ins_row.addWidget(self.ev_delay_spin)
        ins_row.addWidget(self.add_tap_btn)
        ins_row.addWidget(self.add_down_btn)
        ins_row.addWidget(self.add_up_btn)
        ins_row.addWidget(self.type_text_btn)
        ed_layout.addLayout(ins_row)

        # Row 3: Event Sequence Table
        self.events_table = QTableWidget(0, 4)
        self.events_table.setObjectName("MacroTable")
        self.events_table.setHorizontalHeaderLabels(["#", "Key", "Action", "Delay (ms)"])
        self.events_table.verticalHeader().setVisible(False)
        self.events_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.events_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.events_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.events_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        ed_layout.addWidget(self.events_table, 1)

        # Row 4: Sequence Manipulation Controls + Event Count
        seq_row = QHBoxLayout()
        seq_row.setSpacing(6)
        self.ev_count_lbl = QLabel(f"0 / {MAX_MACRO_EVENTS} events")
        self.ev_count_lbl.setObjectName("ControlHint")

        self.ev_up_btn = QPushButton("↑")
        self.ev_down_btn = QPushButton("↓")
        self.ev_toggle_btn = QPushButton("Flip Dn/Up")
        self.ev_del_btn = QPushButton("Remove")
        self.ev_clear_btn = QPushButton("Clear")
        for b in (self.ev_up_btn, self.ev_down_btn, self.ev_toggle_btn, self.ev_del_btn, self.ev_clear_btn):
            b.setObjectName("IconButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ev_up_btn.setFixedWidth(30)
        self.ev_down_btn.setFixedWidth(30)
        self.ev_up_btn.clicked.connect(lambda: self._move_event(-1))
        self.ev_down_btn.clicked.connect(lambda: self._move_event(1))
        self.ev_toggle_btn.clicked.connect(self._flip_selected_event)
        self.ev_del_btn.clicked.connect(self._delete_selected_event)
        self.ev_clear_btn.clicked.connect(self._clear_events)

        seq_row.addWidget(self.ev_count_lbl)
        seq_row.addStretch(1)
        seq_row.addWidget(self.ev_up_btn)
        seq_row.addWidget(self.ev_down_btn)
        seq_row.addWidget(self.ev_toggle_btn)
        seq_row.addWidget(self.ev_del_btn)
        seq_row.addWidget(self.ev_clear_btn)
        ed_layout.addLayout(seq_row)

        split.addWidget(ed_card, 3)
        layout.addLayout(split, 5)

        self._sync_editor()

    def set_busy(self, busy: bool) -> None:
        self.upload_btn.setEnabled(not busy)
        self.reset_macros_btn.setEnabled(not busy)
        self.upload_btn.setText("Uploading…" if busy else "Upload to Keyboard")

    def set_state(self, macros: list[dict[str, Any]], keybinds: dict[int, int]) -> None:
        self._macros = copy.deepcopy(macros)
        self._keybinds = dict(keybinds)
        if self._current_idx >= len(self._macros):
            self._current_idx = len(self._macros) - 1
        elif self._current_idx < 0 and self._macros:
            self._current_idx = 0
        self._refresh_all()

    def get_macros(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._macros)

    def _macro_trigger_map(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for m in self._macros:
            trig = int(m.get("trigger_key", 0) or 0)
            if trig and m.get("events"):
                out[trig] = str(m.get("name", "Macro"))
        return out

    def _bound_count(self) -> int:
        return sum(1 for m in self._macros if int(m.get("trigger_key", 0) or 0) != 0 and m.get("events"))

    def _current_macro(self) -> dict[str, Any] | None:
        if 0 <= self._current_idx < len(self._macros):
            return self._macros[self._current_idx]
        return None

    def _on_kb_key_clicked(self, code: int, _name: str) -> None:
        # If a macro is already bound to this key, select it; otherwise bind current macro to it
        for idx, m in enumerate(self._macros):
            if int(m.get("trigger_key", 0) or 0) == code:
                self._current_idx = idx
                self._refresh_all()
                return

        macro = self._current_macro()
        if macro is None:
            # Auto-create a new macro bound to the clicked key!
            self._macros.append(
                {
                    "name": f"Macro ({hid_key_name(code)})",
                    "trigger_key": code,
                    "repeat": 1,
                    "events": [],
                }
            )
            self._current_idx = len(self._macros) - 1
            self._refresh_all()
            self.data_changed.emit()
            return

        if int(macro.get("trigger_key", 0) or 0) == 0 and self._bound_count() >= MAX_MACRO_SLOTS:
            QMessageBox.warning(
                self,
                "Macro Slot Limit Reached",
                f"The Mono 75 v1 firmware supports up to {MAX_MACRO_SLOTS} bound macro keys.",
            )
            return

        macro["trigger_key"] = code
        self._refresh_all()
        self.data_changed.emit()

    def _on_macro_selected(self, row: int) -> None:
        if self._updating_ui:
            return
        self._current_idx = row if 0 <= row < len(self._macros) else -1
        self._sync_editor()

    def _new_macro(self) -> None:
        n = len(self._macros) + 1
        self._macros.append(
            {
                "name": f"Macro {n}",
                "trigger_key": 0,
                "repeat": 1,
                "events": [],
            }
        )
        self._current_idx = len(self._macros) - 1
        self._refresh_all()
        self.data_changed.emit()

    def _duplicate_macro(self) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        dup = copy.deepcopy(cur)
        dup["name"] = f"{dup['name']} (Copy)"
        dup["trigger_key"] = 0  # Avoid colliding trigger key
        self._macros.append(dup)
        self._current_idx = len(self._macros) - 1
        self._refresh_all()
        self.data_changed.emit()

    def _delete_macro(self) -> None:
        if not (0 <= self._current_idx < len(self._macros)):
            return
        self._macros.pop(self._current_idx)
        self._current_idx = min(self._current_idx, len(self._macros) - 1)
        self._refresh_all()
        self.data_changed.emit()

    def _add_preset_macro(self) -> None:
        idx = self.preset_combo.currentIndex()
        if not (0 <= idx < len(MACRO_PRESETS)):
            return
        pname, events = MACRO_PRESETS[idx]
        self._macros.append(
            {
                "name": pname,
                "trigger_key": 0,
                "repeat": 1,
                "events": copy.deepcopy(events),
            }
        )
        self._current_idx = len(self._macros) - 1
        self._refresh_all()
        self.data_changed.emit()

    def _on_macro_meta_changed(self) -> None:
        if self._updating_ui:
            return
        cur = self._current_macro()
        if cur is None:
            return
        cur["name"] = self.name_edit.text().strip() or "Untitled Macro"
        cur["repeat"] = self.repeat_spin.value()
        self._refresh_list_and_kb()
        self.data_changed.emit()

    def _on_trigger_combo_changed(self, _index: int) -> None:
        if self._updating_ui:
            return
        cur = self._current_macro()
        if cur is None:
            return
        new_trig = int(self.trigger_combo.currentData() or 0)
        old_trig = int(cur.get("trigger_key", 0) or 0)
        if new_trig == old_trig:
            return
        if new_trig != 0:
            # Unbind any other macro using this same trigger key
            for idx, m in enumerate(self._macros):
                if idx != self._current_idx and int(m.get("trigger_key", 0) or 0) == new_trig:
                    m["trigger_key"] = 0
            if old_trig == 0 and cur.get("events") and self._bound_count() >= MAX_MACRO_SLOTS:
                QMessageBox.warning(
                    self,
                    "Macro Slot Limit Reached",
                    f"The Mono 75 v1 firmware supports up to {MAX_MACRO_SLOTS} bound macro keys.",
                )
                self._sync_editor()
                return
        cur["trigger_key"] = new_trig
        self._refresh_list_and_kb()
        self.data_changed.emit()

    def _insert_tap(self) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        events: list[dict[str, Any]] = cur["events"]
        if len(events) + 2 > MAX_MACRO_EVENTS:
            QMessageBox.warning(
                self,
                "Event Limit Reached",
                f"Each macro can hold at most {MAX_MACRO_EVENTS} key events.",
            )
            return
        code = int(self.ev_key_combo.currentData() or 0)
        delay = self.ev_delay_spin.value()
        events.append({"code": code, "action": "down", "delay_ms": delay})
        events.append({"code": code, "action": "up", "delay_ms": delay})
        self._refresh_all()
        self.data_changed.emit()

    def _insert_single(self, action: str) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        events: list[dict[str, Any]] = cur["events"]
        if len(events) + 1 > MAX_MACRO_EVENTS:
            QMessageBox.warning(
                self,
                "Event Limit Reached",
                f"Each macro can hold at most {MAX_MACRO_EVENTS} key events.",
            )
            return
        code = int(self.ev_key_combo.currentData() or 0)
        delay = self.ev_delay_spin.value()
        events.append({"code": code, "action": action, "delay_ms": delay})
        self._refresh_all()
        self.data_changed.emit()

    def _insert_text_prompt(self) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        text, ok = QInputDialog.getText(
            self,
            "Type Text Macro",
            "Enter short ASCII text to append (up to ~15 characters / 30 key events):",
        )
        if not ok or not text:
            return
        new_evs, truncated = text_to_macro_events(text, delay_ms=self.ev_delay_spin.value())
        remaining = MAX_MACRO_EVENTS - len(cur["events"])
        if len(new_evs) > remaining:
            new_evs = new_evs[:remaining]
            truncated = True
        cur["events"].extend(new_evs)
        if truncated:
            QMessageBox.information(
                self,
                "Truncated to Firmware Limit",
                f"Trimmed to the firmware maximum of {MAX_MACRO_EVENTS} key events.",
            )
        self._refresh_all()
        self.data_changed.emit()

    def _move_event(self, delta: int) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        row = self.events_table.currentRow()
        evs = cur["events"]
        new_row = row + delta
        if 0 <= row < len(evs) and 0 <= new_row < len(evs):
            evs[row], evs[new_row] = evs[new_row], evs[row]
            self._sync_editor()
            self.events_table.selectRow(new_row)
            self.data_changed.emit()

    def _flip_selected_event(self) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        row = self.events_table.currentRow()
        evs = cur["events"]
        if 0 <= row < len(evs):
            evs[row]["action"] = "up" if evs[row]["action"] == "down" else "down"
            self._sync_editor()
            self.events_table.selectRow(row)
            self.data_changed.emit()

    def _delete_selected_event(self) -> None:
        cur = self._current_macro()
        if cur is None:
            return
        row = self.events_table.currentRow()
        evs = cur["events"]
        if 0 <= row < len(evs):
            evs.pop(row)
            self._refresh_all()
            if evs:
                self.events_table.selectRow(min(row, len(evs) - 1))
            self.data_changed.emit()

    def _clear_events(self) -> None:
        cur = self._current_macro()
        if cur is None or not cur["events"]:
            return
        cur["events"].clear()
        self._refresh_all()
        self.data_changed.emit()

    def _refresh_list_and_kb(self) -> None:
        self._updating_ui = True
        try:
            self.macro_list.clear()
            for m in self._macros:
                trig = int(m.get("trigger_key", 0) or 0)
                badge = f"[{hid_key_name(trig)}]" if trig else "[Unbound]"
                ev_n = len(m.get("events", []))
                self.macro_list.addItem(f"{m['name']}  {badge} ({ev_n})")
            if 0 <= self._current_idx < len(self._macros):
                self.macro_list.setCurrentRow(self._current_idx)

            cur = self._current_macro()
            sel_code = int(cur.get("trigger_key", 0) or 0) if cur else 0
            trig_map = self._macro_trigger_map()
            self.slots_badge.setText(f"{len(trig_map)} / {MAX_MACRO_SLOTS} Bound")
            self.kb_widget.set_bindings(self._keybinds, trig_map, sel_code)
        finally:
            self._updating_ui = False

    def _sync_editor(self) -> None:
        self._updating_ui = True
        try:
            cur = self._current_macro()
            has_macro = cur is not None
            for w in (
                self.name_edit,
                self.trigger_combo,
                self.repeat_spin,
                self.ev_key_combo,
                self.ev_delay_spin,
                self.add_tap_btn,
                self.add_down_btn,
                self.add_up_btn,
                self.type_text_btn,
                self.ev_up_btn,
                self.ev_down_btn,
                self.ev_toggle_btn,
                self.ev_del_btn,
                self.ev_clear_btn,
                self.dup_macro_btn,
                self.del_macro_btn,
            ):
                w.setEnabled(has_macro)

            if not has_macro:
                self.name_edit.setText("")
                self.trigger_combo.setCurrentIndex(0)
                self.repeat_spin.setValue(1)
                self.events_table.setRowCount(0)
                self.ev_count_lbl.setText(f"0 / {MAX_MACRO_EVENTS} events · Create or pick a macro on the left")
                return

            assert cur is not None
            self.name_edit.setText(str(cur.get("name", "")))
            trig = int(cur.get("trigger_key", 0) or 0)
            t_idx = self.trigger_combo.findData(trig)
            self.trigger_combo.setCurrentIndex(t_idx if t_idx >= 0 else 0)
            self.repeat_spin.setValue(max(1, min(255, int(cur.get("repeat", 1) or 1))))

            evs = cur.get("events", [])
            self.events_table.setRowCount(len(evs))
            for r, ev in enumerate(evs):
                code = int(ev.get("code", 0) or 0)
                action = "Release (Up)" if ev.get("action") == "up" else "Press (Down)"
                delay = int(ev.get("delay_ms", 20) or 20)
                self.events_table.setItem(r, 0, QTableWidgetItem(str(r + 1)))
                self.events_table.setItem(r, 1, QTableWidgetItem(f"{hid_key_name(code)} (0x{code:02X})"))
                act_item = QTableWidgetItem(action)
                act_item.setForeground(QColor("#e06c28" if ev.get("action") == "down" else "#8fd0ee"))
                self.events_table.setItem(r, 2, act_item)
                self.events_table.setItem(r, 3, QTableWidgetItem(f"{delay} ms"))

            self.ev_count_lbl.setText(f"{len(evs)} / {MAX_MACRO_EVENTS} events")
            self.kb_widget.set_selected_code(trig)
        finally:
            self._updating_ui = False

    def _refresh_all(self) -> None:
        self._refresh_list_and_kb()
        self._sync_editor()
