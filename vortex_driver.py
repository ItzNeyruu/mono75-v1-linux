#!/usr/bin/env python3
"""Shared HID protocol driver, layout parser & config persistence for VortexSeries Mono 75 v1.

Protocol (decoded from USB captures):
  - VID: 0x1A2C (China Resource Semico Co., Ltd)
  - PID: 0x6380
  - Transfer: HID SET_REPORT, wValue=0x0307 (Feature Report, Report ID 0x07),
              wIndex=1 (Interface 1), wLength=64, Usage Page 0xFF01
  - Standard Mode Payload:
              [0x07, 0xFF, 0xFF, mode, brightness, speed, 0x00 * 58]
  - Music Rhythm Stream Payload (~25 FPS / 40ms):
              [0x07, 0x23, 0x45, 0x67, 0x89, 0x01, even_level, 0x00 * 57]
              where even_level is an even integer in 0x00..0x64 (observed 0x00..0x4E).
"""

from __future__ import annotations

import errno
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

VID = 0x1A2C
PID = 0x6380
DEFAULT_INTERFACE = 1
TARGET_USAGE_PAGE = 0xFF01

REPORT_ID = 0x07
HEADER_B1 = 0xFF
HEADER_B2 = 0xFF
REPORT_LENGTH = 64

# Music Rhythm real-time streaming header (no separate enter handshake needed)
# Byte[5] selects firmware visualizer mode: 0x01 = Music mode 1 (uniform), 0x02 = Music mode 2 (equalizer)
MUSIC_MAGIC: tuple[int, ...] = (0x07, 0x23, 0x45, 0x67, 0x89)
MUSIC_SUBMODE_1 = 0x01
MUSIC_SUBMODE_2 = 0x02
MUSIC_SUBMODES: dict[int, str] = {
    MUSIC_SUBMODE_1: "Music mode 1",
    MUSIC_SUBMODE_2: "Music mode 2",
}
MUSIC_MIN_LEVEL = 0x00
MUSIC_MAX_LEVEL = 0x7E  # 126 (0..126 even-stepped hardware amplitude range)
MUSIC_STREAM_INTERVAL_SEC = 0.033  # ~30 FPS (33ms cadence matching official Vortex software)

# Virtual mode IDs in UI state (distinct from 0x00..0x13 hardware IDs)
MUSIC_MODE_ID = 0x100
SYSMON_MODE_ID = 0x101
UTILITIES_MODE_ID = 0x102

# HID Priority Arbiter levels (higher priority temporarily overrides lower):
#   Flash (30) > Overheat (25) > Volume/Brightness OSD (20) > Mic/Notif/Battery Flash (15)
#   > Auto-Dim Idle (10) > Active Mode / App-Aware (0)
PRIORITY_NORMAL = 0      # Standard modes, Music Rhythm, System Monitor, App-Aware
PRIORITY_IDLE_DIM = 10   # Auto-Dim Idle hold
PRIORITY_ALERT = 15      # Mic Mute Flasher, Notification Flasher, Charger & Low Battery Alert
PRIORITY_OSD = 20        # Physical Volume OSD, Screen Brightness OSD
PRIORITY_OVERLAY = PRIORITY_OSD  # Backward-compatible alias
PRIORITY_OVERHEAT = 25   # CPU Overheat blink alert (highest live visual priority)
PRIORITY_FLASH = 30      # Atomic onboard flash writes (Macros, Keybinds, Factory Reset)

# Hardware limits & protocol constants (hardware-verified for Mono 75 v1)
MAX_KEY_REMAPS = 12
MAX_MACRO_SLOTS = 12
MAX_MACRO_EVENTS = 30
MACRO_SLOT_BYTES = 64
MACRO_RAW_BYTES = MAX_MACRO_SLOTS * MACRO_SLOT_BYTES  # 768 bytes (0x300)
DISABLE_KEY_CODE = 0xA5             # USB HID Reserved (outside 0x00..0x9F NKRO & 0xE0..0xE7 mods -> true no-op)
FN_KEY_CODE = 0xFF                  # Hardware-only Fn key (non-customizable)
FLASH_PACKET_DELAY_SEC = 0.045      # Safe inter-packet flash pacing (> 32ms firmware floor)
FLASH_START_ERASE_DELAY_SEC = 0.080 # Extra settle time right after flash erase Start packet
FLASH_POST_COMMIT_SETTLE_SEC = 0.120 # Post-commit flash settle pause (> 100ms)
MIN_IO_COOLDOWN_SEC = 0.035         # Global min spacing between non-stream Feature Reports
MIN_STREAM_COOLDOWN_SEC = 0.020     # Min spacing for 30 FPS (33ms) Music/SysMon/OSD stream packets
_TRANSIENT_USB_ERRNOS: frozenset[int] = frozenset(
    e
    for e in (
        getattr(errno, "EAGAIN", 11),
        getattr(errno, "EBUSY", 16),
        getattr(errno, "EPIPE", 32),
        getattr(errno, "EPROTO", 71),
        getattr(errno, "ETIMEDOUT", 110),
    )
)
DISCONNECT_USB_ERRNOS: frozenset[int] = frozenset(
    e
    for e in (
        getattr(errno, "EIO", 5),
        getattr(errno, "ENXIO", 6),
        getattr(errno, "EBADF", 9),
        getattr(errno, "ENODEV", 19),
        getattr(errno, "ESHUTDOWN", 108),
    )
)
_USB_RETRY_BACKOFFS: tuple[float, ...] = (0.06, 0.12, 0.22)


def hotplug_log(message: str) -> None:
    """Emit a concise timestamped USB hotplug lifecycle log line to stderr."""
    now = time.time()
    ts = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int((now % 1) * 1000):03d}"
    print(f"[{ts}] [HOTPLUG] {message}", file=sys.stderr, flush=True)

# Standard USB HID Usage Page 0x07 keycodes
HID_KEY_OPTIONS: tuple[tuple[int, str], ...] = (
    # Letters
    (0x04, "A"), (0x05, "B"), (0x06, "C"), (0x07, "D"), (0x08, "E"), (0x09, "F"),
    (0x0A, "G"), (0x0B, "H"), (0x0C, "I"), (0x0D, "J"), (0x0E, "K"), (0x0F, "L"),
    (0x10, "M"), (0x11, "N"), (0x12, "O"), (0x13, "P"), (0x14, "Q"), (0x15, "R"),
    (0x16, "S"), (0x17, "T"), (0x18, "U"), (0x19, "V"), (0x1A, "W"), (0x1B, "X"),
    (0x1C, "Y"), (0x1D, "Z"),
    # Numbers
    (0x1E, "1!"), (0x1F, "2@"), (0x20, "3#"), (0x21, "4$"), (0x22, "5%"),
    (0x23, "6^"), (0x24, "7&"), (0x25, "8*"), (0x26, "9("), (0x27, "0)"),
    # Core control & editing
    (0x28, "Enter"), (0x29, "Esc"), (0x2A, "Backspace"), (0x2B, "Tab"), (0x2C, "Space"),
    (0x2D, "-_"), (0x2E, "=+"), (0x2F, "[{"), (0x30, "]}"), (0x31, "\\|"),
    (0x33, ";:"), (0x34, "'\""), (0x35, "`~"), (0x36, ",<"), (0x37, ".>"), (0x38, "/?"),
    (0x39, "Caps"),
    # Function keys
    (0x3A, "F1"), (0x3B, "F2"), (0x3C, "F3"), (0x3D, "F4"), (0x3E, "F5"), (0x3F, "F6"),
    (0x40, "F7"), (0x41, "F8"), (0x42, "F9"), (0x43, "F10"), (0x44, "F11"), (0x45, "F12"),
    # Navigation
    (0x46, "PrtSc"), (0x47, "ScrLk"), (0x48, "Pause"),
    (0x49, "Ins"), (0x4A, "Home"), (0x4B, "PgUp"),
    (0x4C, "Del"), (0x4D, "End"), (0x4E, "PgDn"),
    (0x4F, "Right"), (0x50, "Left"), (0x51, "Down"), (0x52, "Up"),
    # Numpad
    (0x53, "NumLock"), (0x54, "Num /"), (0x55, "Num *"), (0x56, "Num -"),
    (0x57, "Num +"), (0x58, "Num Enter"),
    (0x59, "Num 1"), (0x5A, "Num 2"), (0x5B, "Num 3"), (0x5C, "Num 4"),
    (0x5D, "Num 5"), (0x5E, "Num 6"), (0x5F, "Num 7"), (0x60, "Num 8"),
    (0x61, "Num 9"), (0x62, "Num 0"), (0x63, "Num ."),
    (0x65, "Menu"),
    # Modifiers
    (0xE0, "L_Ctrl"), (0xE1, "L_Shift"), (0xE2, "L_Alt"), (0xE3, "L_Win"),
    (0xE4, "R_Ctrl"), (0xE5, "R_Shift"), (0xE6, "R_Alt"), (0xE7, "R_Win"),
    # Media & System shortcuts (USB HID 0x7F..0x81 + Consumer/Semico codes)
    (0x7F, "Mute"), (0x80, "Vol+"), (0x81, "Vol-"),
    (0xE8, "Play/Pause"), (0xE9, "Stop"), (0xEA, "Prev"), (0xEB, "Next"),
    (0xEC, "Media"), (0xED, "Mail"), (0xEE, "Calc"), (0xEF, "My PC"),
    (0xF0, "Web Home"), (0xF1, "Web Refresh"), (0xF2, "Web Stop"), (0xF3, "Favorites"),
)

HID_KEY_NAMES: dict[int, str] = {
    DISABLE_KEY_CODE: "Disabled",
    **{code: name for code, name in HID_KEY_OPTIONS},
}

# Built-in shortcut presets for quick macro creation
MACRO_PRESETS: tuple[tuple[str, list[dict[str, Any]]], ...] = (
    ("Copy (Ctrl+C)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x06, "action": "down", "delay_ms": 10},
        {"code": 0x06, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Paste (Ctrl+V)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x19, "action": "down", "delay_ms": 10},
        {"code": 0x19, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Cut (Ctrl+X)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x1B, "action": "down", "delay_ms": 10},
        {"code": 0x1B, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Select All (Ctrl+A)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x04, "action": "down", "delay_ms": 10},
        {"code": 0x04, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Undo (Ctrl+Z)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x1D, "action": "down", "delay_ms": 10},
        {"code": 0x1D, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Save (Ctrl+S)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x16, "action": "down", "delay_ms": 10},
        {"code": 0x16, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Close Tab (Ctrl+W)", [
        {"code": 0xE0, "action": "down", "delay_ms": 10},
        {"code": 0x1A, "action": "down", "delay_ms": 10},
        {"code": 0x1A, "action": "up", "delay_ms": 10},
        {"code": 0xE0, "action": "up", "delay_ms": 10},
    ]),
    ("Switch Window (Alt+Tab)", [
        {"code": 0xE2, "action": "down", "delay_ms": 10},
        {"code": 0x2B, "action": "down", "delay_ms": 10},
        {"code": 0x2B, "action": "up", "delay_ms": 10},
        {"code": 0xE2, "action": "up", "delay_ms": 10},
    ]),
    ("Close App (Alt+F4)", [
        {"code": 0xE2, "action": "down", "delay_ms": 10},
        {"code": 0x3D, "action": "down", "delay_ms": 10},
        {"code": 0x3D, "action": "up", "delay_ms": 10},
        {"code": 0xE2, "action": "up", "delay_ms": 10},
    ]),
    ("Show Desktop (Win+D)", [
        {"code": 0xE3, "action": "down", "delay_ms": 10},
        {"code": 0x07, "action": "down", "delay_ms": 10},
        {"code": 0x07, "action": "up", "delay_ms": 10},
        {"code": 0xE3, "action": "up", "delay_ms": 10},
    ]),
    ("Lock Screen (Win+L)", [
        {"code": 0xE3, "action": "down", "delay_ms": 10},
        {"code": 0x0F, "action": "down", "delay_ms": 10},
        {"code": 0x0F, "action": "up", "delay_ms": 10},
        {"code": 0xE3, "action": "up", "delay_ms": 10},
    ]),
    ("File Explorer (Win+E)", [
        {"code": 0xE3, "action": "down", "delay_ms": 10},
        {"code": 0x08, "action": "down", "delay_ms": 10},
        {"code": 0x08, "action": "up", "delay_ms": 10},
        {"code": 0xE3, "action": "up", "delay_ms": 10},
    ]),
)

MIN_MODE = 0x00
MAX_MODE = 0x13
MIN_BRIGHTNESS = 0
MAX_BRIGHTNESS = 4
MIN_SPEED = 0
MAX_SPEED = 4

MODE_ORDER: tuple[int, ...] = (
    0x00,
    0x02,
    0x03,
    0x04,
    0x05,
    0x06,
    0x07,
    0x08,
    0x09,
    0x0A,
    0x0B,
    0x0C,
    0x0D,
    0x0E,
    0x0F,
    0x10,
    0x11,
    0x12,
    0x13,
)

ALL_UI_MODES: tuple[int, ...] = (*MODE_ORDER, MUSIC_MODE_ID, SYSMON_MODE_ID)

DEFAULT_MODE_NAMES: dict[int, str] = {
    0x00: "Steady",
    0x02: "Breathing",
    0x03: "Windmill",
    0x04: "Neon Stream",
    0x05: "Streamer",
    0x06: "Flowing Light",
    0x07: "Dripping Ripples",
    0x08: "Brilliant Point",
    0x09: "Flash Away",
    0x0A: "Shadow Disappear",
    0x0B: "Ripples Shining",
    0x0C: "Rich and Honored",
    0x0D: "Marquee Effect",
    0x0E: "Rotating Storm",
    0x0F: "Serpentine Horse",
    0x10: "Stars Twinkle",
    0x11: "Retro Snake",
    0x12: "Diagonal Transform",
    0x13: "Sine Wave",
    MUSIC_MODE_ID: "Music",
    SYSMON_MODE_ID: "System Monitor",
    UTILITIES_MODE_ID: "Smart Utilities",
}


class VortexDeviceError(RuntimeError):
    """Raised when the keyboard cannot be found, opened, or written to."""


@dataclass
class DeviceStatus:
    connected: bool
    accessible: bool
    backend: str
    path: str = ""
    product: str = ""
    interface: int = DEFAULT_INTERFACE
    usage_page: int = 0
    error: str = ""


@dataclass(frozen=True)
class KeyInfo:
    name: str
    x: float
    y: float
    w: float
    h: float
    row: int
    col: int
    light_index: int
    code: int = 0


def build_report(mode: int, brightness: int, speed: int) -> bytes:
    """Build the 64-byte HID Feature Report payload for standard lighting modes."""
    if not (0x00 <= mode <= 0xFF):
        raise ValueError(f"Mode must be 0..255 (0x00..0xFF), got {mode}")
    if not (MIN_BRIGHTNESS <= brightness <= MAX_BRIGHTNESS):
        raise ValueError(
            f"Brightness must be {MIN_BRIGHTNESS}..{MAX_BRIGHTNESS}, got {brightness}"
        )
    if not (MIN_SPEED <= speed <= MAX_SPEED):
        raise ValueError(f"Speed must be {MIN_SPEED}..{MAX_SPEED}, got {speed}")

    buf = bytearray(REPORT_LENGTH)
    buf[0] = REPORT_ID
    buf[1] = HEADER_B1
    buf[2] = HEADER_B2
    buf[3] = mode
    buf[4] = brightness
    buf[5] = speed
    return bytes(buf)


def build_music_report(level: int, submode: int = MUSIC_SUBMODE_1) -> bytes:
    """Build the 64-byte HID Feature Report payload for Music Rhythm streaming.

    Byte[5] selects Music Mode 1 (0x01, uniform pulse) or Music Mode 2 (0x02, equalizer).
    Byte[6] is quantized to an even integer in [0x00, 0x7E] matching the official
    Windows driver's strictly-even stream values.
    """
    if submode not in MUSIC_SUBMODES:
        raise ValueError(f"Music submode must be 1 or 2, got {submode}")
    clamped = max(MUSIC_MIN_LEVEL, min(MUSIC_MAX_LEVEL, int(level)))
    even_level = clamped & ~1

    buf = bytearray(REPORT_LENGTH)
    buf[0:5] = bytes(MUSIC_MAGIC)
    buf[5] = submode
    buf[6] = even_level
    return bytes(buf)


def hid_key_name(code: int) -> str:
    """Human-readable label for a USB HID Usage Page 0x07 keycode."""
    return HID_KEY_NAMES.get(code, f"0x{code:02X}")


def encode_macro_delay(is_release: bool, delay_ms: int) -> int:
    """Encode (is_release, delay_ms) into the 1-byte firmware macro event timing byte.

    Onboard macro wire format:
      bit 7     : 0 = Key Down, 1 = Key Up
      bits 6..5 : 00 = x10ms, 01 = x50ms, 11 = x1000ms
      bits 4..0 : tick count 1..31
    """
    ms = max(10, min(31000, int(delay_ms)))
    if ms <= 310:
        scale = 0b00
        ticks = max(1, min(31, round(ms / 10)))
    elif ms <= 1550:
        scale = 0b01
        ticks = max(1, min(31, round(ms / 50)))
    else:
        scale = 0b11
        ticks = max(1, min(31, round(ms / 1000)))
    val = ((1 if is_release else 0) << 7) | (scale << 5) | (ticks & 0x1F)
    return 1 if val <= 1 else val


def _pack_64b_chunks(raw: bytes, tag_byte: int) -> list[bytes]:
    """Pack raw bytes (multiple of 48) into 64-byte packets of 8x [0x07, tag_byte, 6B]."""
    if len(raw) % 48 != 0:
        raise ValueError(f"Raw payload length must be a multiple of 48, got {len(raw)}")
    packets: list[bytes] = []
    for pkt_idx in range(len(raw) // 48):
        pkt = bytearray(REPORT_LENGTH)
        for chunk in range(8):
            src_off = pkt_idx * 48 + chunk * 6
            dst_off = chunk * 8
            pkt[dst_off] = REPORT_ID
            pkt[dst_off + 1] = tag_byte
            pkt[dst_off + 2 : dst_off + 8] = raw[src_off : src_off + 6]
        packets.append(bytes(pkt))
    return packets


def _pad_report(prefix: bytes) -> bytes:
    buf = bytearray(REPORT_LENGTH)
    buf[: len(prefix)] = prefix
    return bytes(buf)


def build_macro_packets(macros: list[dict[str, Any]]) -> list[bytes]:
    """Build the 18-packet (Start + 16x Data + Commit) Macro HID transfer sequence.

    Only macros with a valid non-zero trigger_key and at least one event are packed,
    up to MAX_MACRO_SLOTS (12) slots of 64 bytes each (max 30 events per macro).
    """
    raw = bytearray(MACRO_RAW_BYTES)
    slot_idx = 0
    seen_triggers: set[int] = set()

    for macro in macros:
        if slot_idx >= MAX_MACRO_SLOTS:
            break
        trigger = int(macro.get("trigger_key", 0) or 0) & 0xFF
        events = macro.get("events", [])
        if trigger in (0, DISABLE_KEY_CODE) or trigger in seen_triggers or not events:
            continue
        seen_triggers.add(trigger)

        repeat = max(1, min(255, int(macro.get("repeat", 1) or 1)))
        base = slot_idx * MACRO_SLOT_BYTES
        raw[base + 0] = 0x00
        raw[base + 1] = 0x00
        raw[base + 2] = trigger
        raw[base + 3] = repeat

        ev_count = 0
        for ev in events:
            if ev_count >= MAX_MACRO_EVENTS:
                break
            code = int(ev.get("code", 0) or 0) & 0xFF
            if code == 0:
                continue
            is_release = str(ev.get("action", "down")).lower() == "up"
            delay_ms = int(ev.get("delay_ms", 20) or 20)
            off = base + 4 + ev_count * 2
            raw[off] = code
            raw[off + 1] = encode_macro_delay(is_release, delay_ms)
            ev_count += 1

        if ev_count > 0:
            slot_idx += 1

    start_pkt = _pad_report(bytes((0x07, 0x01, 0x23, 0x45, 0x67)))
    data_pkts = _pack_64b_chunks(bytes(raw), 0x88)
    commit_pkt = _pad_report(bytes((0x07, 0xAB, 0xCD, 0xEF, 0x00)))
    return [start_pkt, *data_pkts, commit_pkt]


def build_keymap_packets(keybinds: dict[int, int]) -> list[bytes]:
    """Build the 3-packet (Start + 1x Data + Commit) Key Remapping HID transfer sequence.

    Accepts a mapping of {source_hid_code: target_hid_code} (target=0x01 disables key).
    Up to MAX_KEY_REMAPS (12) remapped keys are packed into the 48-byte staging buffer.
    """
    raw = bytearray(48)
    idx = 0
    for src_code, dst_code in keybinds.items():
        if idx >= MAX_KEY_REMAPS:
            break
        src = int(src_code) & 0xFF
        dst = int(dst_code) & 0xFF
        if src == 0 or dst == 0 or src == dst:
            continue
        raw[idx] = src
        raw[12 + idx] = dst
        idx += 1

    start_pkt = _pad_report(bytes((0x07, 0x76, 0x54, 0x32, 0x10)))
    data_pkt = _pack_64b_chunks(bytes(raw), 0x99)[0]
    commit_pkt = _pad_report(bytes((0x07, 0xFE, 0xDC, 0xBA, 0x00)))
    return [start_pkt, data_pkt, commit_pkt]


def build_factory_reset_report() -> bytes:
    """Build the 64-byte Factory Reset Feature Report (07 f0 aa 00 ...)."""
    return _pad_report(bytes((0x07, 0xF0, 0xAA, 0x00, 0x00, 0x00)))


_ASCII_TO_HID: dict[str, tuple[int, bool]] = {
    **{chr(ord("a") + i): (0x04 + i, False) for i in range(26)},
    **{chr(ord("A") + i): (0x04 + i, True) for i in range(26)},
    "1": (0x1E, False), "!": (0x1E, True),
    "2": (0x1F, False), "@": (0x1F, True),
    "3": (0x20, False), "#": (0x20, True),
    "4": (0x21, False), "$": (0x21, True),
    "5": (0x22, False), "%": (0x22, True),
    "6": (0x23, False), "^": (0x23, True),
    "7": (0x24, False), "&": (0x24, True),
    "8": (0x25, False), "*": (0x25, True),
    "9": (0x26, False), "(": (0x26, True),
    "0": (0x27, False), ")": (0x27, True),
    "\n": (0x28, False), "\t": (0x2B, False), " ": (0x2C, False),
    "-": (0x2D, False), "_": (0x2D, True),
    "=": (0x2E, False), "+": (0x2E, True),
    "[": (0x2F, False), "{": (0x2F, True),
    "]": (0x30, False), "}": (0x30, True),
    "\\": (0x31, False), "|": (0x31, True),
    ";": (0x33, False), ":": (0x33, True),
    "'": (0x34, False), "\"": (0x34, True),
    "`": (0x35, False), "~": (0x35, True),
    ",": (0x36, False), "<": (0x36, True),
    ".": (0x37, False), ">": (0x37, True),
    "/": (0x38, False), "?": (0x38, True),
}


def text_to_macro_events(text: str, delay_ms: int = 20) -> tuple[list[dict[str, Any]], bool]:
    """Convert an ASCII string into HID key-down/key-up macro events (max 30 events).

    Returns (events, truncated).
    """
    events: list[dict[str, Any]] = []
    truncated = False
    for ch in text:
        mapping = _ASCII_TO_HID.get(ch)
        if mapping is None:
            continue
        code, need_shift = mapping
        needed = 4 if need_shift else 2
        if len(events) + needed > MAX_MACRO_EVENTS:
            truncated = True
            break
        if need_shift:
            events.append({"code": 0xE1, "action": "down", "delay_ms": delay_ms})
        events.append({"code": code, "action": "down", "delay_ms": delay_ms})
        events.append({"code": code, "action": "up", "delay_ms": delay_ms})
        if need_shift:
            events.append({"code": 0xE1, "action": "up", "delay_ms": delay_ms})
    return events, truncated


def format_hex(data: bytes, preview_len: int = 16) -> str:
    head = " ".join(f"{b:02x}" for b in data[:preview_len])
    if len(data) > preview_len:
        rest_zero = all(b == 0 for b in data[preview_len:])
        suffix = f" ... (+{len(data) - preview_len} zero bytes)" if rest_zero else " ..."
        return f"{head}{suffix}"
    return head


# Built-in 83-key ANSI 75% geometry for VortexSeries Mono 75 v1 (600 x 291 reference grid)
_MONO75_LAYOUT: tuple[tuple[str, float, float, float, float, int, int, int, int], ...] = (
    ("Esc", 23.0, 30.0, 34.0, 34.0, 0, 0, 0, 0x29),
    ("F1", 65.0, 30.0, 34.0, 34.0, 0, 2, 12, 0x3A),
    ("F2", 98.0, 30.0, 34.0, 34.0, 0, 3, 18, 0x3B),
    ("F3", 131.0, 30.0, 34.0, 34.0, 0, 4, 24, 0x3C),
    ("F4", 164.0, 30.0, 34.0, 34.0, 0, 5, 30, 0x3D),
    ("F5", 207.0, 30.0, 34.0, 34.0, 0, 6, 36, 0x3E),
    ("F6", 240.0, 30.0, 34.0, 34.0, 0, 7, 42, 0x3F),
    ("F7", 274.0, 30.0, 34.0, 34.0, 0, 8, 48, 0x40),
    ("F8", 307.0, 30.0, 34.0, 34.0, 0, 9, 54, 0x41),
    ("F9", 348.0, 30.0, 34.0, 34.0, 0, 10, 60, 0x42),
    ("F10", 381.0, 30.0, 34.0, 34.0, 0, 11, 66, 0x43),
    ("F11", 415.0, 30.0, 34.0, 34.0, 0, 12, 72, 0x44),
    ("F12", 449.0, 30.0, 34.0, 34.0, 0, 13, 78, 0x45),
    ("Del", 490.0, 30.0, 34.0, 34.0, 2, 14, 92, 0x4C),
    ("Ins", 537.0, 30.0, 34.0, 34.0, 1, 14, 91, 0x49),
    ("`~", 23.0, 72.0, 34.0, 34.0, 1, 0, 1, 0x35),
    ("1!", 56.0, 72.0, 34.0, 34.0, 1, 1, 7, 0x1E),
    ("2@", 89.0, 72.0, 34.0, 34.0, 1, 2, 13, 0x1F),
    ("3#", 123.0, 72.0, 34.0, 34.0, 1, 3, 19, 0x20),
    ("4$", 157.0, 72.0, 34.0, 34.0, 1, 4, 25, 0x21),
    ("5%", 189.0, 72.0, 34.0, 34.0, 1, 5, 31, 0x22),
    ("6^", 222.0, 72.0, 34.0, 34.0, 1, 6, 37, 0x23),
    ("7&", 256.0, 72.0, 34.0, 34.0, 1, 7, 43, 0x24),
    ("8*", 289.0, 72.0, 34.0, 34.0, 1, 8, 49, 0x25),
    ("9(", 322.0, 72.0, 34.0, 34.0, 1, 9, 55, 0x26),
    ("0)", 356.0, 72.0, 34.0, 34.0, 1, 10, 61, 0x27),
    ("-_", 389.0, 72.0, 34.0, 34.0, 1, 11, 67, 0x2D),
    ("=+", 423.0, 72.0, 34.0, 34.0, 1, 12, 73, 0x2E),
    ("Backspace", 456.0, 72.0, 67.0, 34.0, 1, 13, 79, 0x2A),
    ("Home", 538.0, 72.0, 34.0, 34.0, 1, 15, 91, 0x4A),
    ("Tab", 23.0, 105.0, 51.0, 34.0, 2, 0, 2, 0x2B),
    ("Q", 73.0, 105.0, 34.0, 34.0, 2, 1, 8, 0x14),
    ("W", 106.0, 105.0, 34.0, 34.0, 2, 2, 14, 0x1A),
    ("E", 140.0, 105.0, 34.0, 34.0, 2, 3, 20, 0x08),
    ("R", 173.0, 105.0, 34.0, 34.0, 2, 4, 26, 0x15),
    ("T", 206.0, 105.0, 34.0, 34.0, 2, 5, 32, 0x17),
    ("Y", 239.0, 105.0, 34.0, 34.0, 2, 6, 38, 0x1C),
    ("U", 272.0, 105.0, 34.0, 34.0, 2, 7, 44, 0x18),
    ("I", 306.0, 105.0, 34.0, 34.0, 2, 8, 50, 0x0C),
    ("O", 340.0, 105.0, 34.0, 34.0, 2, 9, 56, 0x12),
    ("P", 373.0, 105.0, 34.0, 34.0, 2, 10, 62, 0x13),
    ("[{", 406.0, 105.0, 34.0, 34.0, 2, 11, 68, 0x2F),
    ("]}", 440.0, 105.0, 34.0, 34.0, 2, 12, 74, 0x30),
    ("\\|", 473.0, 105.0, 50.0, 34.0, 2, 13, 80, 0x31),
    ("PgUp", 538.0, 105.0, 34.0, 34.0, 1, 16, 97, 0x4B),
    ("Caps", 23.0, 138.0, 58.0, 34.0, 3, 0, 3, 0x39),
    ("A", 81.0, 138.0, 34.0, 34.0, 3, 1, 9, 0x04),
    ("S", 115.0, 138.0, 34.0, 34.0, 3, 2, 15, 0x16),
    ("D", 148.0, 138.0, 34.0, 34.0, 3, 3, 21, 0x07),
    ("F", 181.0, 138.0, 34.0, 34.0, 3, 4, 27, 0x09),
    ("G", 215.0, 138.0, 34.0, 34.0, 3, 5, 33, 0x0A),
    ("H", 248.0, 138.0, 34.0, 34.0, 3, 6, 39, 0x0B),
    ("J", 282.0, 138.0, 34.0, 34.0, 3, 7, 45, 0x0D),
    ("K", 315.0, 138.0, 34.0, 34.0, 3, 8, 51, 0x0E),
    ("L", 349.0, 138.0, 34.0, 34.0, 3, 0, 57, 0x0F),
    (";:", 381.0, 138.0, 34.0, 34.0, 3, 10, 63, 0x33),
    ("'\"", 414.0, 138.0, 34.0, 34.0, 3, 11, 69, 0x34),
    ("Enter", 447.0, 138.0, 74.0, 34.0, 3, 12, 81, 0x28),
    ("PgDn", 538.0, 138.0, 34.0, 34.0, 2, 16, 92, 0x4E),
    ("L_Shift", 23.0, 172.0, 74.0, 34.0, 4, 0, 4, 0xE1),
    ("Z", 98.0, 172.0, 34.0, 34.0, 4, 2, 10, 0x1D),
    ("X", 131.0, 172.0, 34.0, 34.0, 4, 3, 16, 0x1B),
    ("C", 165.0, 172.0, 34.0, 34.0, 4, 4, 22, 0x06),
    ("V", 198.0, 172.0, 34.0, 34.0, 4, 5, 28, 0x19),
    ("B", 231.0, 172.0, 34.0, 34.0, 4, 6, 34, 0x05),
    ("N", 265.0, 172.0, 34.0, 34.0, 4, 7, 40, 0x11),
    ("M", 298.0, 172.0, 34.0, 34.0, 4, 8, 46, 0x10),
    (",<", 331.0, 172.0, 34.0, 34.0, 4, 9, 52, 0x36),
    (".>", 365.0, 172.0, 34.0, 34.0, 4, 10, 58, 0x37),
    ("/?", 398.0, 172.0, 34.0, 34.0, 4, 11, 64, 0x38),
    ("R_Shift", 431.0, 172.0, 58.0, 34.0, 4, 13, 82, 0xE5),
    ("↑", 497.0, 179.0, 34.0, 34.0, 4, 14, 94, 0x52),
    ("End", 538.0, 172.0, 34.0, 34.0, 2, 15, 92, 0x4D),
    ("L_Ctrl", 24.0, 206.0, 42.0, 34.0, 5, 0, 5, 0xE0),
    ("Win", 65.0, 206.0, 42.0, 34.0, 5, 2, 11, 0xE3),
    ("Alt", 107.0, 206.0, 42.0, 34.0, 5, 3, 17, 0xE2),
    ("Space", 148.0, 206.0, 208.0, 34.0, 5, 5, 35, 0x2C),
    ("Alt", 356.0, 206.0, 34.0, 34.0, 5, 8, 53, 0xE6),
    ("Fn", 390.0, 206.0, 34.0, 34.0, 5, 1, 59, 0xFF),
    ("R_Ctrl", 423.0, 206.0, 34.0, 34.0, 5, 12, 83, 0xE4),
    ("←", 463.0, 212.0, 34.0, 34.0, 5, 13, 89, 0x50),
    ("↓", 497.0, 212.0, 34.0, 34.0, 5, 14, 95, 0x51),
    ("→", 530.0, 212.0, 34.0, 34.0, 5, 15, 101, 0x4F),
)


def parse_keyboard_layout(_layout_path: Path | None = None) -> tuple[float, float, list[KeyInfo]]:
    """Return the built-in 83-key ANSI 75% Mono 75 v1 layout geometry (width, height, keys)."""
    return 600.0, 291.0, [KeyInfo(*row) for row in _MONO75_LAYOUT]


# ---------------------------------------------------------------------------
# Linux native hidraw backend (HIDIOCSFEATURE)
# ---------------------------------------------------------------------------

def _hidiocsfeature(length: int) -> int:
    # _IOC(_IOC_WRITE | _IOC_READ, 'H', 0x06, len) from <linux/hidraw.h>
    return (3 << 30) | (length << 16) | (ord("H") << 8) | 0x06


def _parse_uevent(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                result[k.strip()] = v.strip()
    except OSError:
        pass
    return result


def _hidraw_interface_number(hidraw_sys: Path) -> int:
    """Resolve USB bInterfaceNumber for a /sys/class/hidraw/hidrawN entry."""
    try:
        dev_real = (hidraw_sys / "device").resolve()
    except OSError:
        return -1

    for parent in (dev_real, *dev_real.parents):
        iface_file = parent / "bInterfaceNumber"
        if iface_file.is_file():
            try:
                return int(iface_file.read_text(encoding="utf-8").strip(), 16)
            except (OSError, ValueError):
                return -1
    return -1


def enumerate_hidraw() -> list[dict[str, Any]]:
    """Enumerate matching /dev/hidraw* nodes via sysfs on Linux."""
    base = Path("/sys/class/hidraw")
    if not base.is_dir():
        return []

    target_vid_pid = f":{VID:08X}:{PID:08X}"
    found: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir()):
        uevent = _parse_uevent(entry / "device" / "uevent")
        hid_id = uevent.get("HID_ID", "").upper()
        if not hid_id.endswith(target_vid_pid):
            continue

        dev_path = f"/dev/{entry.name}"
        found.append(
            {
                "path": dev_path,
                "interface_number": _hidraw_interface_number(entry),
                "product_string": uevent.get("HID_NAME", "").strip(),
                "hid_phys": uevent.get("HID_PHYS", ""),
                "accessible": os.access(dev_path, os.R_OK | os.W_OK),
            }
        )
    return found


def _send_report_hidraw_ex(
    payload: bytes, interface: int = DEFAULT_INTERFACE
) -> tuple[str, int, int]:
    """Send 64-byte Feature Report via Linux hidraw strictly on `interface`.

    Returns ``(dev_path, interface_number, ioctl_rc)``.
    """
    import fcntl

    devices = enumerate_hidraw()
    if not devices:
        raise VortexDeviceError(f"Keyboard {VID:04x}:{PID:04x} not found in /dev/hidraw*.")

    candidates = [d for d in devices if d["interface_number"] == interface]
    if not candidates:
        avail = ", ".join(f"{d['path']}(iface={d['interface_number']})" for d in devices)
        err = VortexDeviceError(
            f"Control interface (iface {interface}) not found for {VID:04x}:{PID:04x} "
            f"(available: {avail})."
        )
        err.interface_number = interface  # type: ignore[attr-defined]
        raise err

    ioctl_req = _hidiocsfeature(len(payload))
    errors: list[str] = []
    saw_perm_error = False
    saw_proto_error = False
    last_errno: int | None = None
    last_iface: int = interface

    for dev in candidates:
        dev_path = dev["path"]
        last_iface = dev["interface_number"]
        last_exc: OSError | None = None
        for attempt in range(len(_USB_RETRY_BACKOFFS) + 1):
            try:
                fd = os.open(dev_path, os.O_RDWR)
                try:
                    buf = bytearray(payload)
                    rc = int(fcntl.ioctl(fd, ioctl_req, buf))
                finally:
                    os.close(fd)
                return dev_path, last_iface, rc
            except OSError as exc:
                last_exc = exc
                last_errno = exc.errno
                if exc.errno in (errno.EACCES, errno.EPERM):
                    saw_perm_error = True
                    break
                if exc.errno in DISCONNECT_USB_ERRNOS:
                    break
                if exc.errno in _TRANSIENT_USB_ERRNOS:
                    saw_proto_error = True
                    if attempt < len(_USB_RETRY_BACKOFFS):
                        # Abort retries immediately if control interface vanished during unplug
                        if not any(
                            d["interface_number"] == interface for d in enumerate_hidraw()
                        ):
                            break
                        time.sleep(_USB_RETRY_BACKOFFS[attempt])
                        continue
                break
        if last_exc is not None:
            errors.append(f"iface={dev['interface_number']} ({dev_path}): {last_exc}")

    detail = "; ".join(errors)
    if saw_perm_error:
        hint = "Check that 99-vortex-mono75.rules is installed in /etc/udev/rules.d/."
    elif saw_proto_error:
        hint = "USB HID bus stalled/busy after retries — if it persists, briefly replug the keyboard."
    else:
        hint = "Check that the keyboard is connected."
    err = VortexDeviceError(f"Failed to send Feature Report via hidraw ({detail}). {hint}")
    err.os_errno = last_errno  # type: ignore[attr-defined]
    err.interface_number = last_iface  # type: ignore[attr-defined]
    raise err


def send_report_hidraw(payload: bytes, interface: int = DEFAULT_INTERFACE) -> str:
    """Send 64-byte Feature Report via Linux hidraw strictly on `interface`."""
    dev_path, _, _ = _send_report_hidraw_ex(payload, interface=interface)
    return dev_path


# ---------------------------------------------------------------------------
# Cross-platform hidapi backend (Windows / macOS / Linux)
# ---------------------------------------------------------------------------

def import_hid() -> Any:
    try:
        import hid  # type: ignore
    except ImportError as exc:
        raise VortexDeviceError(
            "Python `hid` module not found. Install `python-hidapi` (Arch) or `pip install hidapi`."
        ) from exc
    return hid


def decode_path(path: Any) -> str:
    if isinstance(path, bytes):
        return path.decode("utf-8", errors="replace")
    return str(path)


def select_hidapi_candidates(
    devices: list[dict[str, Any]],
    interface: int = DEFAULT_INTERFACE,
    usage_page: int | None = None,
) -> list[dict[str, Any]]:
    """Strictly match HID endpoints for `interface` (default Interface 1, Usage Page 0xFF01).

    Never falls back to Interface 0 (the boot keyboard interface).
    """
    exact_iface = [d for d in devices if d.get("interface_number", -1) == interface]
    if exact_iface:
        filtered = exact_iface
    elif devices and all(d.get("interface_number", -1) == -1 for d in devices):
        # Backend does not populate interface_number (e.g. macOS IOKit); match vendor usage page strictly.
        target_up = usage_page if usage_page is not None else TARGET_USAGE_PAGE
        filtered = [d for d in devices if d.get("usage_page") == target_up]
    else:
        return []

    if usage_page is not None:
        filtered = [d for d in filtered if d.get("usage_page") == usage_page]

    def sort_key(d: dict[str, Any]) -> tuple[int, int, int, int]:
        iface_match = 0 if d.get("interface_number") == interface else 1
        up = d.get("usage_page", 0)
        exact_target = 0 if up == TARGET_USAGE_PAGE else 1
        is_vendor = 0 if up >= 0xFF00 else 1
        return (iface_match, exact_target, is_vendor, up)

    return sorted(filtered, key=sort_key)


def _send_feature_report_to_path(hid_mod: Any, path: Any, payload: bytes) -> int:
    if hasattr(hid_mod, "device"):
        dev = hid_mod.device()
        dev.open_path(path)
        try:
            written = dev.send_feature_report(payload)
            if written < 0:
                raise OSError(f"send_feature_report returned {written}")
            return int(written)
        finally:
            dev.close()

    if hasattr(hid_mod, "Device"):
        with hid_mod.Device(path=path) as dev:
            written = dev.send_feature_report(payload)
            return int(written) if written is not None else len(payload)

    raise VortexDeviceError(
        "Unsupported `hid` module API (expected `hid.device` or `hid.Device`)."
    )


def _send_report_hidapi_ex(
    payload: bytes,
    interface: int = DEFAULT_INTERFACE,
    usage_page: int | None = None,
) -> tuple[str, int, int, int]:
    """Send 64-byte Feature Report via hidapi strictly on `interface`.

    Returns ``(path_str, usage_page, interface_number, bytes_written)``.
    """
    hid_mod = import_hid()
    devices = list(hid_mod.enumerate(VID, PID))
    if not devices:
        raise VortexDeviceError(f"Keyboard {VID:04x}:{PID:04x} not found via hidapi.")

    candidates = select_hidapi_candidates(devices, interface=interface, usage_page=usage_page)
    if not candidates:
        err = VortexDeviceError(
            f"No matching HID endpoint on interface {interface}"
            + (f" with usage_page 0x{usage_page:04x}" if usage_page is not None else "")
        )
        err.interface_number = interface  # type: ignore[attr-defined]
        raise err

    errors: list[str] = []
    last_errno: int | None = None
    last_iface: int = interface
    for dev in candidates:
        path = dev["path"]
        up = dev.get("usage_page", 0)
        iface = dev.get("interface_number", -1)
        last_iface = iface
        try:
            written = _send_feature_report_to_path(hid_mod, path, payload)
            return decode_path(path), up, iface, written
        except OSError as exc:
            last_errno = exc.errno
            errors.append(f"iface={iface} usage_page=0x{up:04x} ({decode_path(path)}): {exc}")

    err = VortexDeviceError("Failed to send Feature Report via hidapi: " + "; ".join(errors))
    err.os_errno = last_errno  # type: ignore[attr-defined]
    err.interface_number = last_iface  # type: ignore[attr-defined]
    raise err


def send_report_hidapi(
    payload: bytes,
    interface: int = DEFAULT_INTERFACE,
    usage_page: int | None = None,
) -> tuple[str, int]:
    """Send 64-byte Feature Report via hidapi. Returns (path_str, usage_page)."""
    dev_path, up, _, _ = _send_report_hidapi_ex(
        payload, interface=interface, usage_page=usage_page
    )
    return dev_path, up


# ---------------------------------------------------------------------------
# Persistent HID stream session (low-overhead 25 FPS streaming)
# ---------------------------------------------------------------------------

class VortexStreamSession:
    """Keeps the HID endpoint open for smooth 25 FPS Music Rhythm streaming."""

    def __init__(self, controller: VortexController) -> None:
        self._controller = controller
        self._fd: int | None = None
        self._hid_dev: Any = None
        self._endpoint: str = ""
        self._interface: int = -1

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def open(self, probe: bool = True) -> None:
        self.close()
        if self._controller.uses_hidraw:
            if not sys.platform.startswith("linux"):
                raise VortexDeviceError("hidraw backend is only supported on Linux.")
            devices = enumerate_hidraw()
            if not devices:
                raise VortexDeviceError(
                    f"Keyboard {VID:04x}:{PID:04x} not found in /dev/hidraw*."
                )
            candidates = [
                d for d in devices if d["interface_number"] == self._controller.interface
            ]
            if not candidates:
                avail = ", ".join(
                    f"{d['path']}(iface={d['interface_number']})" for d in devices
                )
                raise VortexDeviceError(
                    f"Control interface (iface {self._controller.interface}) not found for "
                    f"streaming (available: {avail})."
                )
            errors: list[str] = []
            for dev in candidates:
                dev_path = dev["path"]
                try:
                    self._fd = os.open(dev_path, os.O_RDWR)
                    self._interface = dev["interface_number"]
                    self._endpoint = f"hidraw:{dev_path}"
                    self._controller._register_session(self)
                    if self._controller.is_in_reconnect_trace():
                        hotplug_log(
                            f"HID opened ({dev_path}, iface={self._interface}, stream session)"
                        )
                    return
                except OSError as exc:
                    errors.append(f"{dev_path}: {exc}")
            raise VortexDeviceError(
                "Failed to open hidraw device for streaming: " + "; ".join(errors)
            )

        hid_mod = import_hid()
        devices = list(hid_mod.enumerate(VID, PID))
        if not devices:
            raise VortexDeviceError(f"Keyboard {VID:04x}:{PID:04x} not found via hidapi.")
        candidates = select_hidapi_candidates(
            devices,
            interface=self._controller.interface,
            usage_page=self._controller.usage_page,
        )
        if not candidates:
            raise VortexDeviceError(
                f"No matching HID endpoint on interface {self._controller.interface} for streaming."
            )

        errors = []
        probe_payload = build_music_report(0)
        for dev_info in candidates:
            path = dev_info["path"]
            up = dev_info.get("usage_page", 0)
            iface = dev_info.get("interface_number", -1)
            dev_obj = None
            try:
                if hasattr(hid_mod, "device"):
                    dev_obj = hid_mod.device()
                    dev_obj.open_path(path)
                    if probe:
                        written = dev_obj.send_feature_report(probe_payload)
                        if written < 0:
                            raise OSError(f"send_feature_report returned {written}")
                elif hasattr(hid_mod, "Device"):
                    dev_obj = hid_mod.Device(path=path)
                    if probe:
                        dev_obj.send_feature_report(probe_payload)
                else:
                    raise VortexDeviceError("Unsupported `hid` module API.")
                self._hid_dev = dev_obj
                self._interface = iface
                self._endpoint = f"hidapi:{decode_path(path)} (usage_page=0x{up:04x})"
                self._controller._register_session(self)
                if self._controller.is_in_reconnect_trace():
                    hotplug_log(
                        f"HID opened ({self._endpoint}, iface={self._interface}, stream session)"
                    )
                return
            except OSError as exc:
                if dev_obj is not None:
                    try:
                        dev_obj.close()
                    except Exception:
                        pass
                errors.append(f"iface={iface} usage_page=0x{up:04x}: {exc}")
        raise VortexDeviceError(
            "Failed to open hidapi endpoint for streaming: " + "; ".join(errors)
        )

    def send(self, payload: bytes, priority: int = PRIORITY_NORMAL) -> bool:
        """Send a 64-byte report under the controller's thread-safe priority lock.

        Enforces global inter-packet cooldown and retries transient USB EP0 errors (EPROTO/ETIMEDOUT).
        Returns False (without writing) if a higher-priority overlay currently owns HID output.
        """
        is_music_stream = payload[:5] == bytes(MUSIC_MAGIC)
        cooldown = MIN_STREAM_COOLDOWN_SEC if is_music_stream else MIN_IO_COOLDOWN_SEC

        disconnected_reason: str | None = None
        try:
            with self._controller._io_lock:
                if not self._controller.can_write(priority):
                    return False

                if self._fd is not None:
                    import fcntl

                    for attempt in range(len(_USB_RETRY_BACKOFFS) + 1):
                        self._controller._wait_io_cooldown(cooldown)
                        buf = bytearray(payload)
                        try:
                            rc = int(fcntl.ioctl(self._fd, _hidiocsfeature(len(payload)), buf))
                            self._controller._mark_io_done()
                            self._controller._log_tx_if_tracing(
                                "stream.send",
                                payload,
                                priority,
                                self._endpoint,
                                interface=self._interface,
                                rc=rc,
                            )
                            return True
                        except OSError as exc:
                            self._controller._mark_io_done()
                            self._controller._log_tx_error_if_tracing(
                                "stream.send",
                                payload,
                                priority,
                                self._endpoint,
                                interface=self._interface,
                                err_no=exc.errno,
                                error=str(exc),
                            )
                            if exc.errno in DISCONNECT_USB_ERRNOS or not any(
                                d["interface_number"] == self._controller.interface
                                for d in enumerate_hidraw()
                            ):
                                disconnected_reason = f"stream ioctl failed: {exc}"
                                self.close()
                                raise VortexDeviceError(f"HID stream write failed: {exc}") from exc
                            if exc.errno in _TRANSIENT_USB_ERRNOS and attempt < len(_USB_RETRY_BACKOFFS):
                                time.sleep(_USB_RETRY_BACKOFFS[attempt])
                                try:
                                    self.open(probe=False)
                                except VortexDeviceError:
                                    disconnected_reason = f"stream reopen failed: {exc}"
                                    self.close()
                                    raise VortexDeviceError(f"HID stream write failed: {exc}") from exc
                                continue
                            self.close()
                            raise VortexDeviceError(f"HID stream write failed: {exc}") from exc

                if self._hid_dev is not None:
                    for attempt in range(len(_USB_RETRY_BACKOFFS) + 1):
                        self._controller._wait_io_cooldown(cooldown)
                        try:
                            res = self._hid_dev.send_feature_report(payload)
                            if isinstance(res, int) and res < 0:
                                raise OSError(f"send_feature_report returned {res}")
                            rc = int(res) if isinstance(res, int) else len(payload)
                            self._controller._mark_io_done()
                            self._controller._log_tx_if_tracing(
                                "stream.send",
                                payload,
                                priority,
                                self._endpoint,
                                interface=self._interface,
                                rc=rc,
                            )
                            return True
                        except OSError as exc:
                            self._controller._mark_io_done()
                            self._controller._log_tx_error_if_tracing(
                                "stream.send",
                                payload,
                                priority,
                                self._endpoint,
                                interface=self._interface,
                                err_no=exc.errno,
                                error=str(exc),
                            )
                            if exc.errno in DISCONNECT_USB_ERRNOS:
                                disconnected_reason = f"hidapi stream failed: {exc}"
                                self.close()
                                raise VortexDeviceError(f"HID stream write failed: {exc}") from exc
                            if attempt < len(_USB_RETRY_BACKOFFS):
                                time.sleep(_USB_RETRY_BACKOFFS[attempt])
                                continue
                            self.close()
                            raise VortexDeviceError(f"HID stream write failed: {exc}") from exc

                raise VortexDeviceError("HID stream session is not open.")
        finally:
            if disconnected_reason is not None:
                self._controller.notify_disconnect(disconnected_reason)

    def close(self) -> None:
        self._controller._unregister_session(self)
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        if self._hid_dev is not None:
            try:
                self._hid_dev.close()
            except Exception:
                pass
            self._hid_dev = None

    def __enter__(self) -> VortexStreamSession:
        self.open()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()


# ---------------------------------------------------------------------------
# High-level controller facade
# ---------------------------------------------------------------------------

class VortexController:
    """High-level backlight controller for VortexSeries Mono 75 v1."""

    def __init__(
        self,
        backend: str = "auto",
        interface: int = DEFAULT_INTERFACE,
        usage_page: int | None = None,
    ) -> None:
        self.backend = backend
        self.interface = interface
        self.usage_page = usage_page
        self._io_lock = threading.RLock()
        self._leases: dict[str, int] = {}
        self._last_io_mono: float = 0.0
        self._active_sessions: set[VortexStreamSession] = set()
        self._on_disconnect: Callable[[str], None] | None = None
        self._reconnect_trace_start: float = 0.0
        self._reconnect_trace_until: float = 0.0

    def set_on_disconnect(self, callback: Callable[[str], None] | None) -> None:
        """Register a callback fired immediately whenever a HID read/write hits a disconnect error."""
        self._on_disconnect = callback

    def notify_disconnect(self, reason: str) -> None:
        cb = self._on_disconnect
        if cb is not None:
            try:
                cb(reason)
            except Exception:
                pass

    def _register_session(self, session: VortexStreamSession) -> None:
        with self._io_lock:
            self._active_sessions.add(session)

    def _unregister_session(self, session: VortexStreamSession) -> None:
        with self._io_lock:
            self._active_sessions.discard(session)

    def close_all_sessions(self) -> int:
        """Explicitly close every open control/stream HID handle immediately (e.g. on unplug)."""
        with self._io_lock:
            sessions = list(self._active_sessions)
            self._active_sessions.clear()
        closed = 0
        for sess in sessions:
            try:
                sess.close()
                closed += 1
            except Exception:
                pass
        return closed

    def mark_reconnected(self, trace_seconds: float = 5.0) -> None:
        """Start tracing all HID packets sent during the first `trace_seconds` after reconnect."""
        now = time.monotonic()
        self._reconnect_trace_start = now
        self._reconnect_trace_until = now + max(0.0, float(trace_seconds))

    def is_in_reconnect_trace(self) -> bool:
        return time.monotonic() < self._reconnect_trace_until

    def _log_tx_if_tracing(
        self,
        source: str,
        payload: bytes,
        priority: int,
        endpoint: str,
        interface: int | None = None,
        rc: int | None = None,
    ) -> None:
        now = time.monotonic()
        if now < self._reconnect_trace_until:
            dt = now - self._reconnect_trace_start
            pkt_hex = " ".join(f"{b:02x}" for b in payload[:8])
            iface_str = str(interface) if interface is not None else "?"
            rc_str = f"{rc}B" if rc is not None else "ok"
            hotplug_log(
                f"HID TX (+{dt:.3f}s) src={source} iface={iface_str} rc={rc_str} "
                f"prio={priority} ep={endpoint} pkt={pkt_hex}"
            )

    def _log_tx_error_if_tracing(
        self,
        source: str,
        payload: bytes,
        priority: int,
        endpoint: str,
        interface: int | None = None,
        err_no: int | None = None,
        error: str = "",
    ) -> None:
        now = time.monotonic()
        if now < self._reconnect_trace_until:
            dt = now - self._reconnect_trace_start
            pkt_hex = " ".join(f"{b:02x}" for b in payload[:8])
            iface_str = str(interface) if interface is not None else "?"
            if err_no is not None:
                err_name = errno.errorcode.get(err_no, "UNKNOWN")
                status_str = f"errno={err_no}({err_name})"
            else:
                status_str = "err"
            hotplug_log(
                f"HID TX FAIL (+{dt:.3f}s) src={source} iface={iface_str} {status_str} "
                f"prio={priority} ep={endpoint} pkt={pkt_hex} msg={error}"
            )

    def _wait_io_cooldown(self, min_gap: float = MIN_IO_COOLDOWN_SEC) -> None:
        """Ensure at least `min_gap` seconds elapsed since the previous HID Feature Report."""
        if self._last_io_mono > 0.0:
            elapsed = time.monotonic() - self._last_io_mono
            if elapsed < min_gap:
                time.sleep(min_gap - elapsed)

    def _mark_io_done(self) -> None:
        self._last_io_mono = time.monotonic()

    def acquire_priority(self, owner: str, priority: int) -> None:
        """Register an active priority lease (e.g. Volume OSD, Notification Flash, Idle Dim)."""
        with self._io_lock:
            self._leases[owner] = priority

    def release_priority(self, owner: str) -> None:
        """Release a priority lease when an overlay finishes."""
        with self._io_lock:
            self._leases.pop(owner, None)

    @property
    def active_priority(self) -> int:
        with self._io_lock:
            return max(self._leases.values(), default=PRIORITY_NORMAL)

    def can_write(self, priority: int) -> bool:
        with self._io_lock:
            return priority >= self.active_priority

    @property
    def uses_hidraw(self) -> bool:
        return self.backend == "hidraw" or (
            self.backend == "auto" and sys.platform.startswith("linux")
        )

    def detect_device(self) -> DeviceStatus:
        if self.uses_hidraw:
            devices = enumerate_hidraw()
            if not devices:
                return DeviceStatus(
                    connected=False,
                    accessible=False,
                    backend="hidraw",
                    error="Keyboard not detected",
                )
            matches = [d for d in devices if d["interface_number"] == self.interface]
            if not matches:
                ifaces = [d["interface_number"] for d in devices]
                return DeviceStatus(
                    connected=False,
                    accessible=False,
                    backend="hidraw",
                    error=(
                        f"Waiting for control interface (iface {self.interface}; "
                        f"only found {ifaces})"
                    ),
                )
            target = matches[0]
            accessible = bool(target.get("accessible", False))
            return DeviceStatus(
                connected=True,
                accessible=accessible,
                backend="hidraw",
                path=target["path"],
                product=target.get("product_string", "") or "VortexSeries Mono 75 v1",
                interface=target["interface_number"],
                error="" if accessible else "No write permission (install 99-vortex-mono75.rules)",
            )

        try:
            hid_mod = import_hid()
        except VortexDeviceError as exc:
            return DeviceStatus(
                connected=False,
                accessible=False,
                backend="hidapi",
                error=str(exc),
            )

        devices = list(hid_mod.enumerate(VID, PID))
        if not devices:
            return DeviceStatus(
                connected=False,
                accessible=False,
                backend="hidapi",
                error="Keyboard not detected",
            )
        candidates = select_hidapi_candidates(
            devices, interface=self.interface, usage_page=self.usage_page
        )
        if not candidates:
            ifaces = [d.get("interface_number", -1) for d in devices]
            return DeviceStatus(
                connected=False,
                accessible=False,
                backend="hidapi",
                error=(
                    f"Waiting for control interface (iface {self.interface}; "
                    f"only found {ifaces})"
                ),
            )
        target = candidates[0]
        return DeviceStatus(
            connected=True,
            accessible=True,
            backend="hidapi",
            path=decode_path(target.get("path", b"")),
            product=target.get("product_string") or "VortexSeries Mono 75 v1",
            interface=target.get("interface_number", self.interface),
            usage_page=target.get("usage_page", 0),
        )

    def send_raw_report(
        self, payload: bytes, priority: int = PRIORITY_NORMAL, force: bool = False
    ) -> str:
        """Send an arbitrary 64-byte HID Feature Report under the thread-safe priority lock."""
        is_music_stream = payload[:5] == bytes(MUSIC_MAGIC)
        cooldown = MIN_STREAM_COOLDOWN_SEC if is_music_stream else MIN_IO_COOLDOWN_SEC

        disconnected_reason: str | None = None
        try:
            with self._io_lock:
                if not force and not self.can_write(priority):
                    return "deferred (overlay active)"
                self._wait_io_cooldown(cooldown)
                try:
                    if self.uses_hidraw:
                        if not sys.platform.startswith("linux"):
                            raise VortexDeviceError("hidraw backend is only supported on Linux.")
                        dev_path, iface, rc = _send_report_hidraw_ex(
                            payload, interface=self.interface
                        )
                        ep = f"hidraw:{dev_path}"
                        self._log_tx_if_tracing(
                            "send_raw_report",
                            payload,
                            priority,
                            ep,
                            interface=iface,
                            rc=rc,
                        )
                        return ep

                    dev_path, up, iface, rc = _send_report_hidapi_ex(
                        payload, interface=self.interface, usage_page=self.usage_page
                    )
                    ep = f"hidapi:{dev_path} (usage_page=0x{up:04x})"
                    self._log_tx_if_tracing(
                        "send_raw_report",
                        payload,
                        priority,
                        ep,
                        interface=iface,
                        rc=rc,
                    )
                    return ep
                except VortexDeviceError as exc:
                    self._log_tx_error_if_tracing(
                        "send_raw_report",
                        payload,
                        priority,
                        "hidraw" if self.uses_hidraw else "hidapi",
                        interface=getattr(exc, "interface_number", self.interface),
                        err_no=getattr(exc, "os_errno", None),
                        error=str(exc),
                    )
                    msg = str(exc).lower()
                    if (
                        "not found" in msg
                        or "no such device" in msg
                        or "input/output error" in msg
                        or (
                            self.uses_hidraw
                            and not any(
                                d["interface_number"] == self.interface
                                for d in enumerate_hidraw()
                            )
                        )
                    ):
                        disconnected_reason = str(exc)
                    raise
                finally:
                    self._mark_io_done()
        finally:
            if disconnected_reason is not None:
                self.notify_disconnect(disconnected_reason)

    def apply(self, mode: int, brightness: int, speed: int) -> tuple[bytes, str]:
        """Build and send a standard backlight report. Returns (payload, endpoint_description)."""
        payload = build_report(mode=mode, brightness=brightness, speed=speed)
        endpoint = self.send_raw_report(payload)
        return payload, endpoint

    def apply_music_level(
        self, level: int, submode: int = MUSIC_SUBMODE_1
    ) -> tuple[bytes, str]:
        """Build and send a single Music Rhythm amplitude packet."""
        payload = build_music_report(level, submode=submode)
        endpoint = self.send_raw_report(payload)
        return payload, endpoint

    def open_stream(self) -> VortexStreamSession:
        """Create a persistent HID stream session for 25 FPS Music Rhythm mode."""
        return VortexStreamSession(self)

    def upload_keybinds_and_macros(
        self,
        keybinds: dict[int, int],
        macros: list[dict[str, Any]],
        on_progress: Callable[[int, int], None] | None = None,
    ) -> str:
        """Atomically upload Macros + Keybinds to keyboard flash with mandatory MCU pacing.

        Onboard flash write sequence:
          1. Macro upload (07 01 23 45 67 -> 16x 07 88 -> 07 ab cd ef 00)
          2. 50ms settle pause
          3. Keymap upload (07 76 54 32 10 -> 1x 07 99 -> 07 fe dc ba 00)
        Acquires PRIORITY_FLASH so live streams/overlays cannot interleave packets.
        """
        macro_pkts = build_macro_packets(macros)
        keymap_pkts = build_keymap_packets(keybinds)
        total = len(macro_pkts) + len(keymap_pkts)
        sent = 0

        self.acquire_priority("flash_upload", PRIORITY_FLASH)
        try:
            with self._io_lock:
                session = VortexStreamSession(self)
                session.open(probe=False)
                try:
                    endpoint = session.endpoint
                    for idx, pkt in enumerate(macro_pkts):
                        time.sleep(FLASH_START_ERASE_DELAY_SEC if idx == 1 else FLASH_PACKET_DELAY_SEC)
                        session.send(pkt, priority=PRIORITY_FLASH)
                        sent += 1
                        if on_progress is not None:
                            on_progress(sent, total)

                    time.sleep(0.080)

                    for idx, pkt in enumerate(keymap_pkts):
                        time.sleep(FLASH_START_ERASE_DELAY_SEC if idx == 1 else FLASH_PACKET_DELAY_SEC)
                        session.send(pkt, priority=PRIORITY_FLASH)
                        sent += 1
                        if on_progress is not None:
                            on_progress(sent, total)

                    # Mandatory post-commit flash settle pause (> 100ms)
                    time.sleep(FLASH_POST_COMMIT_SETTLE_SEC)
                    self._mark_io_done()
                    return endpoint
                finally:
                    session.close()
        finally:
            self.release_priority("flash_upload")

    def factory_reset(self) -> str:
        """Send Factory Reset (07 f0 aa 00 ...) and wait 100ms for firmware reset."""
        payload = build_factory_reset_report()
        self.acquire_priority("factory_reset", PRIORITY_FLASH)
        try:
            with self._io_lock:
                time.sleep(FLASH_PACKET_DELAY_SEC)
                endpoint = self.send_raw_report(payload, priority=PRIORITY_FLASH, force=True)
                time.sleep(0.100)
                return endpoint
        finally:
            self.release_priority("factory_reset")


# ---------------------------------------------------------------------------
# User config persistence
# ---------------------------------------------------------------------------

def get_config_path() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "vortexmono" / "config.json"


def _sanitize_keybinds(raw_kb: Any) -> dict[str, int]:
    """Normalize keybinds dict into {str(src_hid_code): dst_hid_code} (max 12)."""
    clean: dict[str, int] = {}
    if not isinstance(raw_kb, dict):
        return clean
    for k, v in raw_kb.items():
        if len(clean) >= MAX_KEY_REMAPS:
            break
        try:
            src = int(k, 0) if isinstance(k, str) else int(k)
            dst = int(v, 0) if isinstance(v, str) else int(v)
        except (ValueError, TypeError):
            continue
        if 1 <= src <= 0xFE and 1 <= dst <= 0xFE and src != dst:
            # Migrate legacy 0x01 disable sentinel to 0xA5 (true no-op on Mono 75 v1)
            if dst == 0x01:
                dst = DISABLE_KEY_CODE
            clean[str(src)] = dst
    return clean


def _sanitize_macros(raw_macros: Any) -> list[dict[str, Any]]:
    """Normalize saved macros list."""
    clean: list[dict[str, Any]] = []
    if not isinstance(raw_macros, list):
        return clean
    for idx, item in enumerate(raw_macros):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", f"Macro {idx + 1}")).strip() or f"Macro {idx + 1}"
        try:
            trigger = int(item.get("trigger_key", 0) or 0) & 0xFF
        except (ValueError, TypeError):
            trigger = 0
        try:
            repeat = max(1, min(255, int(item.get("repeat", 1) or 1)))
        except (ValueError, TypeError):
            repeat = 1
        events: list[dict[str, Any]] = []
        raw_evs = item.get("events", [])
        if isinstance(raw_evs, list):
            for ev in raw_evs[:MAX_MACRO_EVENTS]:
                if not isinstance(ev, dict):
                    continue
                try:
                    code = int(ev.get("code", 0) or 0) & 0xFF
                    delay = max(10, min(31000, int(ev.get("delay_ms", 20) or 20)))
                except (ValueError, TypeError):
                    continue
                if code == 0:
                    continue
                action = "up" if str(ev.get("action", "down")).lower() == "up" else "down"
                events.append({"code": code, "action": action, "delay_ms": delay})
        clean.append(
            {
                "name": name,
                "trigger_key": trigger,
                "repeat": repeat,
                "events": events,
            }
        )
    return clean


def _sanitize_app_rules(raw_rules: Any) -> list[dict[str, Any]]:
    """Normalize App-Aware Auto-Switch rules list."""
    clean: list[dict[str, Any]] = []
    if not isinstance(raw_rules, list):
        return clean
    seen_keywords: set[str] = set()
    for item in raw_rules[:32]:
        if not isinstance(item, dict):
            continue
        keyword = str(item.get("keyword", "")).strip()
        if not keyword:
            continue
        kw_low = keyword.lower()
        if kw_low in seen_keywords:
            continue
        target = str(item.get("target", "mode:0")).strip()
        if not (
            target.startswith("mode:")
            or target.startswith("music:")
            or target.startswith("sysmon:")
        ):
            target = "mode:0"
        profile = str(item.get("profile", "")).strip()
        seen_keywords.add(kw_low)
        clean.append(
            {
                "keyword": keyword,
                "target": target,
                "profile": profile,
            }
        )
    return clean


def make_default_profile(
    mode: int = 0,
    brightness: int = 4,
    speed: int = 2,
    power_on: bool = True,
) -> dict[str, Any]:
    return {
        "mode": mode if mode in MODE_ORDER else 0,
        "brightness": max(MIN_BRIGHTNESS, min(MAX_BRIGHTNESS, int(brightness))),
        "speed": max(MIN_SPEED, min(MAX_SPEED, int(speed))),
        "power_on": bool(power_on),
        "keybinds": {},
        "macros": [],
    }


def load_config() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "mode": 0,
        "brightness": 4,
        "speed": 2,
        "power_on": True,
        "music_submode": MUSIC_SUBMODE_1,
        "music_amplitude": 55,
        "music_frequency_rate": 65,
        "sysmon_metric": "cpu",
        "sysmon_temp_limit": 80,
        "sysmon_wpm_target": 100,
        "sysmon_net_max_mbps": 50,
        "util_volume_osd": False,
        "util_brightness_osd": False,
        "util_notif_flash": False,
        "util_battery_alert": False,
        "util_low_battery_threshold": 15,
        "util_mic_mute_flash": False,
        "util_auto_dim": False,
        "util_idle_minutes": 5,
        "util_app_aware": False,
        "util_app_rules": [],
        "usb_reconnect_boot_delay": 5.0,
        "minimize_to_tray": True,
        "active_profile": "Default",
        "profiles": {"Default": make_default_profile()},
    }
    cfg_path = get_config_path()
    if not cfg_path.is_file():
        return defaults

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            mode = int(raw.get("mode", 0))
            defaults["mode"] = mode if mode in MODE_ORDER else 0
            defaults["brightness"] = max(
                MIN_BRIGHTNESS, min(MAX_BRIGHTNESS, int(raw.get("brightness", 4)))
            )
            defaults["speed"] = max(MIN_SPEED, min(MAX_SPEED, int(raw.get("speed", 2))))
            defaults["power_on"] = bool(raw.get("power_on", True))
            submode = int(raw.get("music_submode", MUSIC_SUBMODE_1))
            defaults["music_submode"] = (
                submode if submode in MUSIC_SUBMODES else MUSIC_SUBMODE_1
            )
            defaults["music_amplitude"] = max(
                10, min(100, int(raw.get("music_amplitude", 55)))
            )
            defaults["music_frequency_rate"] = max(
                10, min(100, int(raw.get("music_frequency_rate", 65)))
            )
            metric = str(raw.get("sysmon_metric", "cpu")).lower()
            defaults["sysmon_metric"] = (
                metric
                if metric in ("cpu", "ram", "battery", "temp", "wpm", "net")
                else "cpu"
            )
            defaults["sysmon_temp_limit"] = max(
                50, min(100, int(raw.get("sysmon_temp_limit", 80)))
            )
            defaults["sysmon_wpm_target"] = max(
                30, min(200, int(raw.get("sysmon_wpm_target", 100)))
            )
            defaults["sysmon_net_max_mbps"] = max(
                5, min(1000, int(raw.get("sysmon_net_max_mbps", 50)))
            )
            defaults["util_volume_osd"] = bool(raw.get("util_volume_osd", False))
            defaults["util_brightness_osd"] = bool(raw.get("util_brightness_osd", False))
            defaults["util_notif_flash"] = bool(raw.get("util_notif_flash", False))
            defaults["util_battery_alert"] = bool(raw.get("util_battery_alert", False))
            defaults["util_low_battery_threshold"] = max(
                5, min(50, int(raw.get("util_low_battery_threshold", 15)))
            )
            defaults["util_mic_mute_flash"] = bool(raw.get("util_mic_mute_flash", False))
            defaults["util_auto_dim"] = bool(raw.get("util_auto_dim", False))
            defaults["util_idle_minutes"] = max(
                1, min(60, int(raw.get("util_idle_minutes", 5)))
            )
            defaults["util_app_aware"] = bool(raw.get("util_app_aware", False))
            defaults["util_app_rules"] = _sanitize_app_rules(raw.get("util_app_rules"))
            boot_delay = round(float(raw.get("usb_reconnect_boot_delay", 5.0)), 1)
            defaults["usb_reconnect_boot_delay"] = max(1.0, min(10.0, boot_delay))
            defaults["minimize_to_tray"] = bool(raw.get("minimize_to_tray", True))

            # Profiles (software-side profiles holding lighting + keybinds + macros)
            raw_profiles = raw.get("profiles")
            profiles: dict[str, dict[str, Any]] = {}
            if isinstance(raw_profiles, dict):
                for pname, pdata in raw_profiles.items():
                    clean_name = str(pname).strip()
                    if not clean_name or not isinstance(pdata, dict):
                        continue
                    pmode = int(pdata.get("mode", defaults["mode"]))
                    profiles[clean_name] = {
                        "mode": pmode if pmode in MODE_ORDER else 0,
                        "brightness": max(
                            MIN_BRIGHTNESS,
                            min(MAX_BRIGHTNESS, int(pdata.get("brightness", defaults["brightness"]))),
                        ),
                        "speed": max(
                            MIN_SPEED,
                            min(MAX_SPEED, int(pdata.get("speed", defaults["speed"]))),
                        ),
                        "power_on": bool(pdata.get("power_on", defaults["power_on"])),
                        "keybinds": _sanitize_keybinds(pdata.get("keybinds")),
                        "macros": _sanitize_macros(pdata.get("macros")),
                    }
            if not profiles:
                profiles["Default"] = make_default_profile(
                    mode=defaults["mode"],
                    brightness=defaults["brightness"],
                    speed=defaults["speed"],
                    power_on=defaults["power_on"],
                )
            active_profile = str(raw.get("active_profile", "Default")).strip()
            if active_profile not in profiles:
                active_profile = next(iter(profiles))
            defaults["profiles"] = profiles
            defaults["active_profile"] = active_profile
    except (OSError, ValueError, TypeError):
        pass
    return defaults


def save_config(config: dict[str, Any]) -> None:
    cfg_path = get_config_path()
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
