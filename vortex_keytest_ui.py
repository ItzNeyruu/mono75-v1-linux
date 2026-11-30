#!/usr/bin/env python3
"""Interactive Key Test & Switch Diagnostics tab for VortexSeries Mono 75 v1.

Features:
  - Live 75% Mono 75 v1 procedural keyboard canvas with:
      * Bright orange highlight while a key is currently held
      * Muted green highlight once a key has been tested and released
      * Red chatter indicator dot if a switch triggers < 35ms double-tap
  - Diagnostic stats panel:
      * Last Key Pressed (label + HID / scan code)
      * Tested Progress (X / 82 keys tested + progress bar)
      * NKRO / Rollover Counter (live simultaneous keys held + max peak)
      * Chatter / Double-Tap Detector (< 35ms threshold on same key)
      * Rolling Key History strip (last 15 keys pressed)
      * Reset Test button
  - Dual clean input handling:
      * Cross-platform Qt keyPressEvent / keyReleaseEvent (ignoring isAutoRepeat())
      * Optional passive Linux /dev/hidraw0 + /dev/hidraw3 reader (6KRO + full NKRO)
        for hardware-accurate timestamps, rollover, and Wayland-intercepted keys
        without blocking normal OS use.
"""

from __future__ import annotations

import os
import select
import sys
import threading
import time
from collections import deque
from typing import Any

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from vortex_driver import (
    FN_KEY_CODE,
    KeyInfo,
    hid_key_name,
    parse_keyboard_layout,
)
from vortex_sysmon import find_readable_vortex_hidraw

CHATTER_THRESHOLD_MS = 35.0
HISTORY_MAX_ITEMS = 64

# Cross-platform Qt.Key -> USB HID Usage Page 0x07 keycode mapping
_QT_KEY_TO_HID: dict[int, int] = {
    # Letters A..Z
    **{int(getattr(Qt.Key, f"Key_{chr(ord('A') + i)}")): 0x04 + i for i in range(26)},
    # Top-row numbers 1..9, 0 (and their shifted symbols)
    int(Qt.Key.Key_1): 0x1E, int(Qt.Key.Key_Exclam): 0x1E,
    int(Qt.Key.Key_2): 0x1F, int(Qt.Key.Key_At): 0x1F,
    int(Qt.Key.Key_3): 0x20, int(Qt.Key.Key_NumberSign): 0x20,
    int(Qt.Key.Key_4): 0x21, int(Qt.Key.Key_Dollar): 0x21,
    int(Qt.Key.Key_5): 0x22, int(Qt.Key.Key_Percent): 0x22,
    int(Qt.Key.Key_6): 0x23, int(Qt.Key.Key_AsciiCircum): 0x23,
    int(Qt.Key.Key_7): 0x24, int(Qt.Key.Key_Ampersand): 0x24,
    int(Qt.Key.Key_8): 0x25, int(Qt.Key.Key_Asterisk): 0x25,
    int(Qt.Key.Key_9): 0x26, int(Qt.Key.Key_ParenLeft): 0x26,
    int(Qt.Key.Key_0): 0x27, int(Qt.Key.Key_ParenRight): 0x27,
    # Core control & editing
    int(Qt.Key.Key_Return): 0x28, int(Qt.Key.Key_Enter): 0x28,
    int(Qt.Key.Key_Escape): 0x29,
    int(Qt.Key.Key_Backspace): 0x2A,
    int(Qt.Key.Key_Tab): 0x2B, int(Qt.Key.Key_Backtab): 0x2B,
    int(Qt.Key.Key_Space): 0x2C,
    int(Qt.Key.Key_Minus): 0x2D, int(Qt.Key.Key_Underscore): 0x2D,
    int(Qt.Key.Key_Equal): 0x2E, int(Qt.Key.Key_Plus): 0x2E,
    int(Qt.Key.Key_BracketLeft): 0x2F, int(Qt.Key.Key_BraceLeft): 0x2F,
    int(Qt.Key.Key_BracketRight): 0x30, int(Qt.Key.Key_BraceRight): 0x30,
    int(Qt.Key.Key_Backslash): 0x31, int(Qt.Key.Key_Bar): 0x31,
    int(Qt.Key.Key_Semicolon): 0x33, int(Qt.Key.Key_Colon): 0x33,
    int(Qt.Key.Key_Apostrophe): 0x34, int(Qt.Key.Key_QuoteDbl): 0x34,
    int(Qt.Key.Key_QuoteLeft): 0x35, int(Qt.Key.Key_AsciiTilde): 0x35,
    int(Qt.Key.Key_Comma): 0x36, int(Qt.Key.Key_Less): 0x36,
    int(Qt.Key.Key_Period): 0x37, int(Qt.Key.Key_Greater): 0x37,
    int(Qt.Key.Key_Slash): 0x38, int(Qt.Key.Key_Question): 0x38,
    int(Qt.Key.Key_CapsLock): 0x39,
    # Function keys F1..F12
    **{int(getattr(Qt.Key, f"Key_F{i}")): 0x3A + (i - 1) for i in range(1, 13)},
    # Navigation & arrows
    int(Qt.Key.Key_Print): 0x46,
    int(Qt.Key.Key_ScrollLock): 0x47,
    int(Qt.Key.Key_Pause): 0x48,
    int(Qt.Key.Key_Insert): 0x49,
    int(Qt.Key.Key_Home): 0x4A,
    int(Qt.Key.Key_PageUp): 0x4B,
    int(Qt.Key.Key_Delete): 0x4C,
    int(Qt.Key.Key_End): 0x4D,
    int(Qt.Key.Key_PageDown): 0x4E,
    int(Qt.Key.Key_Right): 0x4F,
    int(Qt.Key.Key_Left): 0x50,
    int(Qt.Key.Key_Down): 0x51,
    int(Qt.Key.Key_Up): 0x52,
    int(Qt.Key.Key_Menu): 0x65,
    # Default modifier mappings (refined left/right via nativeScanCode / nativeVirtualKey)
    int(Qt.Key.Key_Control): 0xE0,
    int(Qt.Key.Key_Shift): 0xE1,
    int(Qt.Key.Key_Alt): 0xE2,
    int(Qt.Key.Key_AltGr): 0xE6,
    int(Qt.Key.Key_Meta): 0xE3,
    int(Qt.Key.Key_Super_L): 0xE3,
    int(Qt.Key.Key_Super_R): 0xE7,
}

# Linux X11/Wayland (evdev + 8) nativeScanCode -> left/right modifier HID keycode
_LINUX_SCAN_TO_MOD_HID: dict[int, int] = {
    37: 0xE0,   # KEY_LEFTCTRL (29 + 8)
    105: 0xE4,  # KEY_RIGHTCTRL (97 + 8)
    50: 0xE1,   # KEY_LEFTSHIFT (42 + 8)
    62: 0xE5,   # KEY_RIGHTSHIFT (54 + 8)
    64: 0xE2,   # KEY_LEFTALT (56 + 8)
    108: 0xE6,  # KEY_RIGHTALT (100 + 8)
    133: 0xE3,  # KEY_LEFTMETA (125 + 8)
    134: 0xE7,  # KEY_RIGHTMETA (126 + 8)
}

# Windows virtual-key / scancode refinement for left/right modifiers
_WIN_VK_TO_MOD_HID: dict[int, int] = {
    0xA2: 0xE0,  # VK_LCONTROL
    0xA3: 0xE4,  # VK_RCONTROL
    0xA0: 0xE1,  # VK_LSHIFT
    0xA1: 0xE5,  # VK_RSHIFT
    0xA4: 0xE2,  # VK_LMENU
    0xA5: 0xE6,  # VK_RMENU
    0x5B: 0xE3,  # VK_LWIN
    0x5C: 0xE7,  # VK_RWIN
}


def qt_event_to_hid_code(event: Any) -> int:
    """Resolve a Qt QKeyEvent into a Mono 75 v1 USB HID Usage Page 0x07 keycode."""
    scan = int(event.nativeScanCode() or 0)
    vk = int(event.nativeVirtualKey() or 0)
    qt_key = int(event.key())

    if sys.platform.startswith("linux") and scan in _LINUX_SCAN_TO_MOD_HID:
        return _LINUX_SCAN_TO_MOD_HID[scan]
    if sys.platform.startswith("win"):
        if vk in _WIN_VK_TO_MOD_HID:
            return _WIN_VK_TO_MOD_HID[vk]
        # Extended scancode check for Right Shift (0x36) / Right Ctrl / Right Alt
        if qt_key == int(Qt.Key.Key_Shift) and scan == 0x36:
            return 0xE5
        if qt_key == int(Qt.Key.Key_Control) and scan == 0x11D:
            return 0xE4
        if qt_key == int(Qt.Key.Key_Alt) and scan == 0x138:
            return 0xE6

    return _QT_KEY_TO_HID.get(qt_key, 0)


# ---------------------------------------------------------------------------
# Passive Linux hidraw Key Tap (6KRO + NKRO, non-blocking, active only on tab)
# ---------------------------------------------------------------------------

class _HidrawKeySignalBridge(QObject):
    """Marshals raw hidraw key transitions cleanly onto the Qt UI thread."""

    key_event = Signal(int, bool, float)  # (hid_code, is_down, monotonic_ts)
    status_changed = Signal(str)


class _PassiveHidrawKeyTap:
    """Passively decodes 6KRO (/dev/hidraw0) and NKRO (/dev/hidraw3) press/release events."""

    def __init__(self, bridge: _HidrawKeySignalBridge) -> None:
        self._bridge = bridge
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False

    @property
    def active(self) -> bool:
        return self._active and self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        if self.active:
            return True
        devices = find_readable_vortex_hidraw()
        if not devices:
            self._active = False
            return False

        self._stop_event.clear()
        self._active = True
        self._thread = threading.Thread(
            target=self._loop,
            args=(devices,),
            name="VortexKeyTestHidraw",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._active = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.6)
        self._thread = None

    @staticmethod
    def _decode_mod_byte(mod_byte: int) -> set[int]:
        return {0xE0 + bit for bit in range(8) if (mod_byte & (1 << bit))}

    @staticmethod
    def _decode_nkro_report(rid: int, data: bytes) -> set[int]:
        codes: set[int] = set()
        if rid == 0x04 and len(data) >= 8:
            codes |= _PassiveHidrawKeyTap._decode_mod_byte(data[1])
            for bi in range(6):
                b = data[2 + bi]
                if bi == 0:
                    b &= 0xF0  # Skip reserved 0x00..0x03
                if b:
                    base = bi * 8
                    for bit in range(8):
                        if b & (1 << bit):
                            codes.add(base + bit)
        elif rid == 0x05 and len(data) >= 8:
            for bi in range(7):
                b = data[1 + bi]
                if b:
                    base = 0x30 + bi * 8
                    for bit in range(8):
                        if b & (1 << bit):
                            codes.add(base + bit)
        elif rid == 0x06 and len(data) >= 8:
            for bi in range(7):
                b = data[1 + bi]
                if b:
                    base = 0x68 + bi * 8
                    for bit in range(8):
                        if b & (1 << bit):
                            codes.add(base + bit)
        return codes

    def _loop(self, devices: list[tuple[str, int]]) -> None:
        fd_to_iface: dict[int, int] = {}
        for path, iface in devices:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                fd_to_iface[fd] = iface
            except OSError:
                pass
        if not fd_to_iface:
            self._active = False
            self._bridge.status_changed.emit("Disconnected")
            return

        self._bridge.status_changed.emit("HID Raw")
        fds = list(fd_to_iface.keys())
        # Maintain active key set per report channel so releases are exact
        channel_keys: dict[tuple[int, int], set[int]] = {}

        try:
            while not self._stop_event.is_set() and fds:
                try:
                    ready, _, _ = select.select(fds, [], [], 0.12)
                except (OSError, ValueError):
                    break
                dead_fds: list[int] = []
                for fd in ready:
                    try:
                        data = os.read(fd, 64)
                    except BlockingIOError:
                        continue
                    except OSError:
                        dead_fds.append(fd)
                        continue
                    if not data:
                        # EOF on hidraw -> USB keyboard unplugged, close dead FD immediately
                        dead_fds.append(fd)
                        continue

                    ts = time.monotonic()
                    iface = fd_to_iface[fd]
                    if iface == 0 and len(data) == 8:
                        chan = (fd, 0)
                        curr = self._decode_mod_byte(data[0]) | {
                            k for k in data[2:8] if k >= 0x04
                        }
                    elif len(data) >= 8 and data[0] in (0x04, 0x05, 0x06):
                        rid = data[0]
                        chan = (fd, rid)
                        curr = self._decode_nkro_report(rid, data)
                    else:
                        continue

                    prev = channel_keys.get(chan, set())
                    pressed = curr - prev
                    released = prev - curr
                    channel_keys[chan] = curr

                    for code in sorted(pressed):
                        self._bridge.key_event.emit(code, True, ts)
                    for code in sorted(released):
                        self._bridge.key_event.emit(code, False, ts)

                for dead_fd in dead_fds:
                    if dead_fd in fds:
                        fds.remove(dead_fd)
                    fd_to_iface.pop(dead_fd, None)
                    try:
                        os.close(dead_fd)
                    except OSError:
                        pass
        finally:
            self._active = False
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Key Test 75% Keyboard Canvas
# ---------------------------------------------------------------------------

class KeyTestKeyboardCanvas(QWidget):
    """Flat 2D procedural 75% Mono 75 v1 switch diagnostic canvas.

    States:
      - Unpressed: Flat dark keycap (#202020, 1px #2f2f2f border, 4px radius)
      - Hover:     Subtle elevation (#282828, 1px #444444 border)
      - Held:      Accent orange (#e06c28, #f3965e border, crisp white legend)
      - Tested:    Muted emerald tint (#1b291f, #3fb950 border)
      - Chatter:   Crisp red indicator dot (#e5534b) in top-right corner
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._canvas_w, self._canvas_h, self._keys = parse_keyboard_layout()
        self._held_codes: set[int] = set()
        self._tested_codes: set[int] = set()
        self._chatter_codes: set[int] = set()
        self._hovered_idx: int = -1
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
        self.setMinimumHeight(250)
        self.setMaximumHeight(410)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:
        return QSize(900, 355)

    @property
    def testable_codes(self) -> set[int]:
        """All HID codes present on the Mono 75 v1 layout (excluding hardware-only Fn)."""
        return {k.code for k in self._keys if k.code not in (0, FN_KEY_CODE)}

    def key_label_for_code(self, code: int) -> str:
        for k in self._keys:
            if k.code == code:
                return k.name
        return hid_key_name(code)

    def set_key_states(
        self,
        held_codes: set[int],
        tested_codes: set[int],
        chatter_codes: set[int],
    ) -> None:
        self._held_codes = set(held_codes)
        self._tested_codes = set(tested_codes)
        self._chatter_codes = set(chatter_codes)
        self.update()

    def mouseMoveEvent(self, event: Any) -> None:
        pos = event.position()
        hit = -1
        for idx, (rect, key) in enumerate(self._key_rects):
            if rect.contains(pos):
                hit = idx
                if key.code == FN_KEY_CODE:
                    self.setToolTip("Fn — hardware modifier")
                else:
                    state = (
                        "Held"
                        if key.code in self._held_codes
                        else ("Chatter flagged" if key.code in self._chatter_codes else ("Tested" if key.code in self._tested_codes else "Untested"))
                    )
                    self.setToolTip(f"{key.name} (0x{key.code:02X}) · {state}")
                break
        if hit != self._hovered_idx:
            self._hovered_idx = hit
            self.update()

    def leaveEvent(self, _event: Any) -> None:
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.update()

    @staticmethod
    def _short_label(name: str) -> str:
        overrides = {
            "Backspace": "Bksp",
            "L_Shift": "Shift",
            "R_Shift": "Shift",
            "L_Ctrl": "Ctrl",
            "R_Ctrl": "Ctrl",
            "Space": "Space",
            "Enter": "Enter",
            "Caps": "Caps",
        }
        if name in overrides:
            return overrides[name]
        if len(name) == 2 and name not in (
            "Fn", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9"
        ):
            return name[0]
        return name[:5]

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        bounds = QRectF(self.rect())
        if not self._keys:
            painter.setPen(QColor("#737373"))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "Keyboard layout unavailable")
            painter.end()
            return

        # Strict 1:1 keycap aspect ratio inside a tight, realistic keyboard chassis (no oversized wrapper box)
        bezel = 14.0
        avail_w = max(10.0, bounds.width() - (bezel + 4.0) * 2)
        avail_h = max(10.0, bounds.height() - (bezel + 4.0) * 2)
        content_w = max(1.0, self._max_x - self._min_x)
        content_h = max(1.0, self._max_y - self._min_y)
        scale = min(avail_w / content_w, avail_h / content_h, 1.72)

        offset_x = bounds.left() + (bounds.width() - content_w * scale) * 0.5 - self._min_x * scale
        offset_y = bounds.top() + (bounds.height() - content_h * scale) * 0.5 - self._min_y * scale

        gap = max(2.2, 3.0 * scale)
        rects: list[tuple[QRectF, KeyInfo]] = []
        for key in self._keys:
            kx = key.x * scale + offset_x + gap * 0.5
            ky = key.y * scale + offset_y + gap * 0.5
            # Subtract identical gap on both axes -> every 34x34 1u keycap is an exact 1:1 square
            kw = max(4.0, key.w * scale - gap)
            kh = max(4.0, key.h * scale - gap)
            rects.append((QRectF(kx, ky, kw, kh), key))
        self._key_rects = rects

        min_rx = min(r.left() for r, _ in rects)
        max_rx = max(r.right() for r, _ in rects)
        min_ry = min(r.top() for r, _ in rects)
        max_ry = max(r.bottom() for r, _ in rects)

        # Compact dark matte chassis hugging the layout tightly
        plate = QRectF(min_rx - 5.0, min_ry - 5.0, (max_rx - min_rx) + 10.0, (max_ry - min_ry) + 10.0)
        chassis = plate.adjusted(-10.0, -10.0, 10.0, 10.0)
        painter.setPen(QPen(QColor("#2f2f2f"), 1.0))
        painter.setBrush(QColor("#181818"))
        painter.drawRoundedRect(chassis, 8.0, 8.0)

        painter.setPen(QPen(QColor("#222222"), 1.0))
        painter.setBrush(QColor("#0f0f0f"))
        painter.drawRoundedRect(plate, 4.0, 4.0)

        avg_h = sum(r.height() for r, _ in rects) / max(1, len(rects))
        base_pt = max(7.0, min(11.5, avg_h * 0.24))
        inset_x = max(2.0, min(3.5, avg_h * 0.065))
        inset_top = max(1.4, min(2.4, avg_h * 0.045))
        inset_bot = max(3.0, min(5.5, avg_h * 0.115))

        font = QFont(self.font())
        font.setPointSizeF(base_pt)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)

        for idx, (krect, key) in enumerate(rects):
            code = key.code
            is_fn = code == FN_KEY_CODE
            is_held = code in self._held_codes
            is_tested = code in self._tested_codes
            is_chatter = code in self._chatter_codes
            is_hovered = not is_fn and idx == self._hovered_idx

            if is_fn:
                base_fill = QColor("#141414")
                top_fill = QColor("#1a1a1a")
                border = QColor("#252525")
                text_color = QColor("#555555")
                pen_w = 1.0
            elif is_held:
                base_fill = QColor("#9e4614")
                top_fill = QColor("#e06c28")
                border = QColor("#f3965e")
                text_color = QColor("#ffffff")
                pen_w = 1.2
            elif is_tested:
                base_fill = QColor("#16261a" if is_hovered else "#121f15")
                top_fill = QColor("#243b29" if is_hovered else "#1c2e20")
                border = QColor("#56d364" if is_hovered else "#389e48")
                text_color = QColor("#d2f4d8")
                pen_w = 1.1
            else:
                base_fill = QColor("#1e1e1e" if is_hovered else "#171717")
                top_fill = QColor("#2d2d2d" if is_hovered else "#232323")
                border = QColor("#454545" if is_hovered else "#2d2d2d")
                text_color = QColor("#f2f2f2" if is_hovered else "#bdbdbd")
                pen_w = 1.0

            # Outer keycap base (skirt)
            painter.setPen(QPen(border, pen_w))
            painter.setBrush(base_fill)
            painter.drawRoundedRect(krect, 4.0, 4.0)

            # Inner flat-top face shifted slightly up for subtle VIA-style keycap depth
            top_rect = krect.adjusted(inset_x, inset_top, -inset_x, -inset_bot)
            if top_rect.width() > 4.0 and top_rect.height() > 4.0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(top_fill)
                painter.drawRoundedRect(top_rect, 2.8, 2.8)
                text_rect = top_rect
            else:
                text_rect = krect

            painter.setPen(text_color)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, self._short_label(key.name))

            # Crisp red indicator dot on any switch flagged for chatter (< 35ms)
            if is_chatter:
                dot_d = max(4.5, min(6.0, avg_h * 0.14))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#e5534b"))
                painter.drawEllipse(
                    QRectF(
                        krect.right() - dot_d - 2.8,
                        krect.top() + 2.8,
                        dot_d,
                        dot_d,
                    )
                )

        painter.end()


# ---------------------------------------------------------------------------
# Thin Progress Bar for Tested Switch Coverage
# ---------------------------------------------------------------------------

class _TestedProgressBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio = 0.0
        self.setFixedHeight(4)

    def set_ratio(self, ratio: float) -> None:
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#262626"))
        painter.drawRoundedRect(rect, 2, 2)
        if self._ratio > 0.001:
            fill_w = max(4.0, rect.width() * self._ratio)
            painter.setBrush(QColor("#3fb950"))
            painter.drawRoundedRect(QRectF(rect.left(), rect.top(), fill_w, rect.height()), 2, 2)
        painter.end()


# ---------------------------------------------------------------------------
# Full Key Test Diagnostic Page
# ---------------------------------------------------------------------------

class KeyTestPage(QWidget):
    """Dedicated Key Test tab with switch highlighting, NKRO counter, chatter detector & history."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # Diagnostic state
        self._held_codes: set[int] = set()
        self._tested_codes: set[int] = set()
        self._chatter_codes: set[int] = set()
        self._last_press_ts: dict[int, float] = {}
        self._last_hidraw_ts: dict[int, float] = {}
        self._peak_nkro: int = 0
        self._total_presses: int = 0
        self._chatter_events: list[tuple[str, float]] = []
        self._history: deque[tuple[str, bool]] = deque(maxlen=HISTORY_MAX_ITEMS)
        self._last_key_label: str = "—"
        self._last_key_detail: str = "Press any key to start testing"
        self._last_interval_text: str = "No repeats yet (< 35ms flags chatter)"
        self._tab_active: bool = False

        # Optional passive Linux hidraw listener (active only while on Key Test tab)
        self._hidraw_bridge = _HidrawKeySignalBridge(self)
        self._hidraw_bridge.key_event.connect(self._on_hidraw_key_event)
        self._hidraw_bridge.status_changed.connect(self._on_input_source_changed)
        self._hidraw_tap = _PassiveHidrawKeyTap(self._hidraw_bridge)

        self._build_ui()
        self._total_testable = max(1, len(self.kb_canvas.testable_codes))
        self._refresh_stats()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # 1. Clean Single-Line Header (Title + quiet status + inline legend + Reset)
        header_row = QHBoxLayout()
        header_row.setSpacing(12)
        title_lbl = QLabel("Key Test")
        title_lbl.setObjectName("ModeNameHero")
        title_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self.subtitle_label = QLabel("HID Raw")
        self.subtitle_label.setObjectName("ControlHint")
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        legend_row = QHBoxLayout()
        legend_row.setSpacing(12)
        for dot_color, txt in (("#e06c28", "Held"), ("#3fb950", "Tested"), ("#e5534b", "Chatter")):
            item_row = QHBoxLayout()
            item_row.setSpacing(5)
            dot = QLabel("■")
            dot.setStyleSheet(
                f"color: {dot_color}; font-size: 9px; background: transparent; border: none;"
            )
            lbl = QLabel(txt)
            lbl.setStyleSheet(
                "color: #9a9a9a; font-size: 11px; font-weight: 600; background: transparent; border: none;"
            )
            item_row.addWidget(dot)
            item_row.addWidget(lbl)
            legend_row.addLayout(item_row)

        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setObjectName("IconButton")
        self.reset_btn.setFixedHeight(26)
        self.reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_btn.clicked.connect(self.reset_test)

        header_row.addWidget(title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        header_row.addWidget(self.subtitle_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header_row.addLayout(legend_row)
        header_row.addSpacing(4)
        header_row.addWidget(self.reset_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header_row)

        # 2. Compact 1:1 Procedural 75% Keyboard Canvas (no oversized outer wrapper box)
        self.kb_canvas = KeyTestKeyboardCanvas()
        layout.addWidget(self.kb_canvas, 0)

        # 3. Native Flat Technical Toolbar (inline Label: Value pairs + compact History row)
        telemetry_panel = QFrame()
        telemetry_panel.setObjectName("ControlCard")
        telemetry_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tel_outer = QVBoxLayout(telemetry_panel)
        tel_outer.setContentsMargins(0, 0, 0, 0)
        tel_outer.setSpacing(0)

        lbl_style = "color: #808080; font-size: 12px; background: transparent; border: none;"
        val_style = (
            "color: #ededed; font-family: 'JetBrains Mono', 'Fira Code', 'Cascadia Code', monospace; "
            "font-size: 12px; font-weight: 600; background: transparent; border: none;"
        )
        muted_mono = (
            "color: #737373; font-family: 'JetBrains Mono', 'Fira Code', 'Cascadia Code', monospace; "
            "font-size: 11px; background: transparent; border: none;"
        )

        # Top row: flat inline Label: Value toolbar separated by vertical hairlines
        bar_row = QHBoxLayout()
        bar_row.setContentsMargins(14, 7, 14, 7)
        bar_row.setSpacing(14)

        # Key: L_Shift (0xE1)
        key_pair = QHBoxLayout()
        key_pair.setSpacing(6)
        k_lbl = QLabel("Key:")
        k_lbl.setStyleSheet(lbl_style)
        self.last_key_value = QLabel("—")
        self.last_key_value.setStyleSheet(val_style)
        key_pair.addWidget(k_lbl)
        key_pair.addWidget(self.last_key_value)
        bar_row.addLayout(key_pair)
        bar_row.addWidget(self._make_v_divider())

        # Tested: 0/82 + compact inline bar
        prog_pair = QHBoxLayout()
        prog_pair.setSpacing(8)
        p_lbl = QLabel("Tested:")
        p_lbl.setStyleSheet(lbl_style)
        self.progress_value = QLabel("0/82")
        self.progress_value.setStyleSheet(val_style)
        self.progress_bar = _TestedProgressBar()
        self.progress_bar.setFixedWidth(68)
        prog_pair.addWidget(p_lbl)
        prog_pair.addWidget(self.progress_value)
        prog_pair.addWidget(self.progress_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        bar_row.addLayout(prog_pair)
        bar_row.addWidget(self._make_v_divider())

        # NKRO: 0 (Peak 0)
        nkro_pair = QHBoxLayout()
        nkro_pair.setSpacing(6)
        n_lbl = QLabel("NKRO:")
        n_lbl.setStyleSheet(lbl_style)
        self.nkro_value = QLabel("0 (Peak 0)")
        self.nkro_value.setStyleSheet(val_style)
        nkro_pair.addWidget(n_lbl)
        nkro_pair.addWidget(self.nkro_value)
        bar_row.addLayout(nkro_pair)
        bar_row.addWidget(self._make_v_divider())

        # Chatter: 0
        chat_pair = QHBoxLayout()
        chat_pair.setSpacing(6)
        c_lbl = QLabel("Chatter:")
        c_lbl.setStyleSheet(lbl_style)
        self.chatter_value = QLabel("0")
        self.chatter_value.setStyleSheet(val_style)
        chat_pair.addWidget(c_lbl)
        chat_pair.addWidget(self.chatter_value)
        bar_row.addLayout(chat_pair)

        bar_row.addStretch(1)
        self.total_presses_lbl = QLabel("Total: 0")
        self.total_presses_lbl.setStyleSheet(muted_mono)
        bar_row.addWidget(self.total_presses_lbl)
        tel_outer.addLayout(bar_row)

        # Hairline horizontal divider
        h_div = QFrame()
        h_div.setFixedHeight(1)
        h_div.setStyleSheet("background-color: #2a2a2a; border: none;")
        tel_outer.addWidget(h_div)

        # Compact Key History Row directly beneath
        hist_row = QHBoxLayout()
        hist_row.setContentsMargins(14, 7, 14, 7)
        hist_row.setSpacing(10)

        h_lbl = QLabel("History:")
        h_lbl.setStyleSheet(lbl_style)

        self.history_strip = QWidget()
        self.history_strip.setFixedHeight(28)
        self.history_strip.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.history_strip.setStyleSheet("background: transparent;")
        self.history_layout = QHBoxLayout(self.history_strip)
        self.history_layout.setContentsMargins(0, 0, 0, 0)
        self.history_layout.setSpacing(6)

        hist_row.addWidget(h_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        hist_row.addWidget(self.history_strip, 1)
        tel_outer.addLayout(hist_row)

        layout.addWidget(telemetry_panel, 0)
        layout.addStretch(1)

    @staticmethod
    def _make_v_divider() -> QFrame:
        div = QFrame()
        div.setFixedWidth(1)
        div.setFixedHeight(16)
        div.setStyleSheet("background-color: #2a2a2a; border: none;")
        return div

    # --- Lifecycle & input source activation ---

    def set_active(self, active: bool) -> None:
        """Start/stop passive Mono 75 v1 hidraw tap when entering/leaving the Key Test tab."""
        self._tab_active = active
        if active:
            self.refresh_device_binding()
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self._hidraw_tap.stop()
            # Clear any stuck held keys on tab switch (keep tested progress!)
            if self._held_codes:
                self._held_codes.clear()
                self.kb_canvas.set_key_states(
                    self._held_codes, self._tested_codes, self._chatter_codes
                )
                self._refresh_stats()

    def refresh_device_binding(self, connected: bool | None = None) -> None:
        """Bind or unbind the Mono 75 v1 hidraw listener on USB connect/disconnect."""
        if not self._tab_active:
            return
        if connected is False:
            self._hidraw_tap.stop()
            if self._held_codes:
                self._held_codes.clear()
                self.kb_canvas.set_key_states(
                    self._held_codes, self._tested_codes, self._chatter_codes
                )
                self._refresh_stats()
            if sys.platform.startswith("linux"):
                self._on_input_source_changed("Disconnected")
            return

        if sys.platform.startswith("linux"):
            if self._hidraw_tap.active:
                return
            if not self._hidraw_tap.start():
                self._on_input_source_changed("Disconnected")
        else:
            self._on_input_source_changed("Qt Input")

    def stop(self) -> None:
        self._hidraw_tap.stop()

    def _on_input_source_changed(self, source: str) -> None:
        self.subtitle_label.setText(source)

    # --- Event ingestion (Mono 75 v1 hidraw-only on Linux; Qt fallback on Windows) ---

    def handle_qt_key_event(self, event: Any) -> bool:
        """Swallow special keys while testing Mono 75 v1 so UI focus doesn't jump.

        On Linux, key presses/releases are recorded strictly from Mono 75 v1's USB hidraw
        nodes (VID 0x1A2C, PID 0x6380) so the laptop's internal keyboard is completely ignored.
        """
        if not self._tab_active:
            return False

        etype = event.type()
        if etype == QEvent.Type.ShortcutOverride:
            mods = event.modifiers()
            qt_k = int(event.key())
            if (mods & Qt.KeyboardModifier.ControlModifier) and (
                int(Qt.Key.Key_1) <= qt_k <= int(Qt.Key.Key_6)
            ):
                return False
            if self._hidraw_tap.active or not sys.platform.startswith("linux"):
                event.accept()
                return True
            return False

        if etype not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False

        # Allow Ctrl+1..6 tab navigation shortcuts cleanly
        mods = event.modifiers()
        qt_k = int(event.key())
        if (
            etype == QEvent.Type.KeyPress
            and (mods & Qt.KeyboardModifier.ControlModifier)
            and (int(Qt.Key.Key_1) <= qt_k <= int(Qt.Key.Key_6))
        ):
            return False

        # On Linux: NEVER record Qt events (prevents internal laptop keyboard from triggering Key Test).
        # Still consume the event while Mono 75 v1 is connected so Tab/Esc/Space/Enter/Arrows
        # pressed on the Mono 75 v1 don't shift Qt widget focus or activate buttons.
        if sys.platform.startswith("linux"):
            return self._hidraw_tap.active

        # Non-Linux fallback (Windows / macOS): ignore OS auto-repeat and record Qt events
        if event.isAutoRepeat():
            return True

        hid_code = qt_event_to_hid_code(event)
        scan = int(event.nativeScanCode() or 0)
        now = time.monotonic()

        if hid_code != 0:
            if etype == QEvent.Type.KeyPress:
                self.record_key_down(hid_code, ts=now, scan_code=scan, source="Qt")
            else:
                self.record_key_up(hid_code)
        elif etype == QEvent.Type.KeyPress:
            key_text = event.text().strip() or f"QtKey 0x{qt_k:X}"
            self._last_key_label = key_text
            self._last_key_detail = f"Qt 0x{qt_k:X} · Scan {scan}"
            self._total_presses += 1
            self._history.append((key_text[:8], False))
            self._refresh_stats()

        return True

    def _on_hidraw_key_event(self, hid_code: int, is_down: bool, ts: float) -> None:
        if not self._tab_active:
            return
        self._last_hidraw_ts[hid_code] = ts
        if is_down:
            self.record_key_down(hid_code, ts=ts, scan_code=None, source="HID")
        else:
            self.record_key_up(hid_code)

    # --- Core diagnostic state machine (also directly unit-testable) ---

    def record_key_down(
        self,
        hid_code: int,
        ts: float | None = None,
        scan_code: int | None = None,
        source: str = "Qt",
    ) -> bool:
        """Record a non-repeat key press. Returns True if flagged as switch chatter (< 35ms)."""
        if hid_code in (0, FN_KEY_CODE):
            return False
        if hid_code in self._held_codes:
            return False

        now = time.monotonic() if ts is None else ts
        self._held_codes.add(hid_code)
        self._tested_codes.add(hid_code)
        self._total_presses += 1

        if len(self._held_codes) > self._peak_nkro:
            self._peak_nkro = len(self._held_codes)

        label = self.kb_canvas.key_label_for_code(hid_code)
        chattered = False
        prev_ts = self._last_press_ts.get(hid_code)
        self._last_press_ts[hid_code] = now
        if prev_ts is not None:
            dt_ms = (now - prev_ts) * 1000.0
            if dt_ms < CHATTER_THRESHOLD_MS:
                chattered = True
                self._chatter_codes.add(hid_code)
                self._chatter_events.append((label, dt_ms))
                self._last_interval_text = f"⚠ {label}: {dt_ms:.1f}ms (< {int(CHATTER_THRESHOLD_MS)}ms)"
            else:
                self._last_interval_text = f"Last same-key ({label}): {dt_ms:.0f}ms"

        self._last_key_label = label
        self._last_key_detail = f"0x{hid_code:02X}"

        self._history.append((label, chattered))
        self.kb_canvas.set_key_states(self._held_codes, self._tested_codes, self._chatter_codes)
        self._refresh_stats()
        return chattered

    def record_key_up(self, hid_code: int) -> None:
        if hid_code not in self._held_codes:
            return
        self._held_codes.discard(hid_code)
        self._tested_codes.add(hid_code)
        self.kb_canvas.set_key_states(self._held_codes, self._tested_codes, self._chatter_codes)
        self._refresh_stats()

    def reset_test(self) -> None:
        """Clear all tested highlights, NKRO peak, chatter flags, and key history."""
        self._held_codes.clear()
        self._tested_codes.clear()
        self._chatter_codes.clear()
        self._last_press_ts.clear()
        self._last_hidraw_ts.clear()
        self._peak_nkro = 0
        self._total_presses = 0
        self._chatter_events.clear()
        self._history.clear()
        self._last_key_label = "—"
        self._last_key_detail = ""
        self._last_interval_text = ""
        self.kb_canvas.set_key_states(self._held_codes, self._tested_codes, self._chatter_codes)
        self._refresh_stats()

    def _refresh_stats(self) -> None:
        # 1. Last key (inline: "L_Shift (0xE1)" or "—")
        if self._last_key_label != "—" and self._last_key_detail:
            self.last_key_value.setText(f"{self._last_key_label} ({self._last_key_detail})")
        else:
            self.last_key_value.setText(self._last_key_label)

        # 2. Tested progress (inline: "43/82")
        testable = self.kb_canvas.testable_codes
        tested_on_board = len(self._tested_codes & testable)
        total = max(1, len(testable))
        self.progress_value.setText(f"{tested_on_board}/{total}")
        self.progress_bar.set_ratio(tested_on_board / total)

        # 3. NKRO (inline: "2 (Peak 23)")
        held_n = len(self._held_codes)
        self.nkro_value.setText(f"{held_n} (Peak {self._peak_nkro})")

        # 4. Chatter (inline: "0" or "1 (D 15.0ms)")
        n_chat = len(self._chatter_events)
        if n_chat > 0:
            latest_lbl, latest_ms = self._chatter_events[-1]
            self.chatter_value.setText(f"{n_chat} ({latest_lbl} {latest_ms:.1f}ms)")
            self.chatter_value.setStyleSheet(
                "color: #e5534b; font-family: 'JetBrains Mono', 'Fira Code', 'Cascadia Code', monospace; "
                "font-size: 12px; font-weight: 700; background: transparent; border: none;"
            )
        else:
            self.chatter_value.setText("0")
            self.chatter_value.setStyleSheet(
                "color: #ededed; font-family: 'JetBrains Mono', 'Fira Code', 'Cascadia Code', monospace; "
                "font-size: 12px; font-weight: 600; background: transparent; border: none;"
            )

        # 5. Rolling key history strip (dynamically fills available width)
        self.total_presses_lbl.setText(f"Total: {self._total_presses}")
        self._rebuild_history_strip()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if hasattr(self, "history_strip"):
            self._rebuild_history_strip()

    def _rebuild_history_strip(self) -> None:
        while self.history_layout.count():
            item = self.history_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not self._history:
            empty = QLabel("Press keys on your Mono 75 v1 to log switch events…")
            empty.setObjectName("ControlHint")
            self.history_layout.addWidget(empty)
            self.history_layout.addStretch(1)
            return

        # Measure how many most-recent chips fit cleanly in the current strip width
        avail_w = self.history_strip.width()
        if avail_w < 80:
            avail_w = max(480, self.width() - 180)
        chip_font = QFont("JetBrains Mono")
        chip_font.setPixelSize(11)
        chip_font.setWeight(QFont.Weight.Bold)
        fm = QFontMetrics(chip_font)
        spacing = self.history_layout.spacing()

        visible: list[tuple[str, bool]] = []
        used_w = 0
        for lbl, is_chat in reversed(self._history):
            chip_w = max(28, fm.horizontalAdvance(lbl) + 20)
            needed = chip_w + (spacing if visible else 0)
            if visible and (used_w + needed) > (avail_w - 4):
                break
            visible.append((lbl, is_chat))
            used_w += needed
        visible.reverse()

        for idx, (lbl, is_chat) in enumerate(visible):
            is_newest = idx == (len(visible) - 1)
            chip = QLabel(lbl)
            chip.setFixedHeight(26)
            chip.setMinimumWidth(26)
            chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if is_chat:
                style = (
                    "color: #ffb4b0; background-color: #2a1818; "
                    "border: 1px solid #e5534b; border-radius: 4px; padding: 0px 8px; "
                    "font-family: 'JetBrains Mono', 'Fira Code', monospace; "
                    "font-size: 11px; font-weight: 700;"
                )
            elif is_newest:
                style = (
                    "color: #ffffff; background-color: #2a1d15; "
                    "border: 1px solid #e06c28; border-radius: 4px; padding: 0px 8px; "
                    "font-family: 'JetBrains Mono', 'Fira Code', monospace; "
                    "font-size: 11px; font-weight: 700;"
                )
            else:
                style = (
                    "color: #d4d4d4; background-color: #202020; "
                    "border: 1px solid #303030; border-radius: 4px; padding: 0px 8px; "
                    "font-family: 'JetBrains Mono', 'Fira Code', monospace; "
                    "font-size: 11px; font-weight: 600;"
                )
            chip.setStyleSheet(style)
            self.history_layout.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.history_layout.addStretch(1)
