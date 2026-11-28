#!/usr/bin/env python3
"""Real-time System Monitor (CPU / RAM / Battery / Temp / WPM / Network) HID streamer.

Reuses the Music Mode 2 (0x02) HID Feature Report protocol:
    [0x07, 0x23, 0x45, 0x67, 0x89, 0x02, even_level, 0x00 * 57]
so the keyboard's 6 horizontal LED rows act as a smooth bottom-to-top bar graph
driven by live system metrics (0%..100%), or flash at 2 Hz when CPU temperature
reaches/exceeds the configured overheat alert limit.
"""

from __future__ import annotations

import os
import select
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

from vortex_driver import (
    MUSIC_MAX_LEVEL,
    MUSIC_STREAM_INTERVAL_SEC,
    MUSIC_SUBMODE_2,
    PRIORITY_NORMAL,
    PRIORITY_OVERHEAT,
    VortexController,
    VortexDeviceError,
    build_music_report,
    enumerate_hidraw,
)

SYSMON_METRICS: dict[str, str] = {
    "cpu": "CPU",
    "ram": "RAM",
    "battery": "Battery",
    "temp": "Temp",
    "wpm": "Typing",
    "net": "Net",
}

TEMP_BASELINE_C = 35.0
TEMP_LIMIT_MIN_C = 50
TEMP_LIMIT_MAX_C = 100
TEMP_LIMIT_DEFAULT_C = 80
OVERHEAT_BLINK_HALF_PERIOD_SEC = 0.25  # 250ms ON / 250ms OFF = 2 Hz blink

WPM_WINDOW_SEC = 5.0
WPM_TARGET_MIN = 30
WPM_TARGET_MAX = 200
WPM_TARGET_DEFAULT = 100

NET_MAX_MIN_MBPS = 5
NET_MAX_MAX_MBPS = 1000
NET_MAX_DEFAULT_MBPS = 50

SYSMON_FPS = 30
SYSMON_FRAME_INTERVAL_SEC = MUSIC_STREAM_INTERVAL_SEC  # 33ms (~30 FPS) matching official software
SYSMON_POLL_INTERVAL_SEC = 0.20  # Decoupled OS telemetry poll every 200ms; HID writer streams at 33ms
SYSMON_LERP_ALPHA = 0.14


@dataclass(frozen=True)
class MetricSample:
    metric: str
    available: bool
    percent: float  # Normalized 0..100% for the 6-row bar graph
    display_value: str  # Human readout, e.g. "42%", "62°C", "74 WPM", "14.2 Mbps"
    detail: str
    overheat: bool = False


# ---------------------------------------------------------------------------
# Cross-platform Global Keystroke Counter for Typing Speed (WPM)
# ---------------------------------------------------------------------------

def _is_linux_keyboard_event_node(event_name: str) -> bool:
    """Return True if /sys/class/input/<event_name> advertises standard QWERTY keys."""
    cap_file = Path(f"/sys/class/input/{event_name}/device/capabilities/key")
    if not cap_file.is_file():
        return False
    try:
        raw = cap_file.read_text(encoding="utf-8").strip().split()
        if not raw:
            return False
        # Lowest word (last hex chunk) holds keycodes 0..63; standard keyboards have bits 1..30 set
        low_word = int(raw[-1], 16)
        return (low_word & 0x7FFFFFFE) == 0x7FFFFFFE
    except (OSError, ValueError):
        return False


def find_readable_linux_keyboards() -> tuple[list[str], int]:
    """Return (readable_event_paths, total_keyboard_event_nodes)."""
    base = Path("/sys/class/input")
    if not base.is_dir():
        return [], 0
    readable: list[str] = []
    total = 0
    for entry in sorted(base.iterdir()):
        if not entry.name.startswith("event"):
            continue
        if not _is_linux_keyboard_event_node(entry.name):
            continue
        total += 1
        dev_path = f"/dev/input/{entry.name}"
        if os.access(dev_path, os.R_OK):
            readable.append(dev_path)
    return readable, total


def find_readable_vortex_hidraw() -> list[tuple[str, int]]:
    """Return accessible (path, interface_number) hidraw nodes for the Mono 75 v1 keyboard."""
    if not sys.platform.startswith("linux"):
        return []
    out: list[tuple[str, int]] = []
    for dev in enumerate_hidraw():
        path = str(dev.get("path", ""))
        iface = int(dev.get("interface_number", -1))
        if path and os.access(path, os.R_OK):
            out.append((path, iface))
    return out


class TypingSpeedTracker:
    """Tracks global keypresses in a rolling 5s window to compute live WPM.

    Backends:
      - Linux (Wayland/X11): native `/dev/input/event*` reader (zero extra deps; also
        compatible with `evdev` permissions). Falls back to `pynput` on X11 if installed.
      - Windows / macOS: `pynput.keyboard.Listener`.
    """

    def __init__(self, window_sec: float = WPM_WINDOW_SEC) -> None:
        self._window_sec = window_sec
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()
        self._last_key_time: float = 0.0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._pynput_listener = None
        self._available = False
        self._status = "Not started"

    @property
    def available(self) -> bool:
        return self._available

    @property
    def status(self) -> str:
        return self._status

    def _record_key(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._timestamps.append(now)
            self._last_key_time = now

    def start(self) -> None:
        if self._thread is not None or self._pynput_listener is not None:
            return
        self._stop_event.clear()

        if sys.platform.startswith("linux"):
            readable, total = find_readable_linux_keyboards()
            if readable:
                self._available = True
                self._status = f"evdev ({len(readable)} keyboard{'s' if len(readable) != 1 else ''})"
                self._thread = threading.Thread(
                    target=self._linux_evdev_loop,
                    args=(readable,),
                    name="VortexWpmEvdev",
                    daemon=True,
                )
                self._thread.start()
                return

            # Passive hidraw tap on Mono 75 v1 (works on Wayland with existing hidraw udev rule!)
            hidraw_devs = find_readable_vortex_hidraw()
            if hidraw_devs:
                self._available = True
                self._status = "hidraw (Mono 75 v1)"
                self._thread = threading.Thread(
                    target=self._linux_hidraw_loop,
                    args=(hidraw_devs,),
                    name="VortexWpmHidraw",
                    daemon=True,
                )
                self._thread.start()
                return

            # Try pynput fallback (works on X11)
            if self._try_start_pynput():
                return

            self._available = False
            if total > 0:
                self._status = (
                    "No /dev/input or hidraw read access — install 99-vortex-mono75.rules or "
                    "run: sudo usermod -aG input $USER"
                )
            else:
                self._status = "No keyboard input device found"
            return

        # Windows / macOS
        if self._try_start_pynput():
            return
        self._available = False
        self._status = "Install `pynput` (`pip install pynput`) for global WPM"

    def _try_start_pynput(self) -> bool:
        try:
            from pynput import keyboard  # type: ignore

            listener = keyboard.Listener(on_press=lambda _k: self._record_key())
            listener.daemon = True
            listener.start()
            self._pynput_listener = listener
            self._available = True
            self._status = "pynput global listener"
            return True
        except Exception:
            return False

    def _linux_hidraw_loop(self, devices: list[tuple[str, int]]) -> None:
        """Passively read raw HID Input Reports from Mono 75 v1 hidraw nodes (6KRO + NKRO)."""
        fd_to_iface: dict[int, int] = {}
        for path, iface in devices:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                fd_to_iface[fd] = iface
            except OSError:
                pass
        if not fd_to_iface:
            self._available = False
            self._status = "Permission denied opening Mono 75 v1 hidraw"
            return

        # Track previous pressed state per fd so we count only key-down transitions
        prev_6kro_mod: dict[int, int] = {}
        prev_6kro_keys: dict[int, set[int]] = {}
        prev_nkro: dict[tuple[int, int], bytes] = {}
        fds = list(fd_to_iface.keys())

        try:
            while not self._stop_event.is_set() and fds:
                try:
                    ready, _, _ = select.select(fds, [], [], 0.15)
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
                        dead_fds.append(fd)
                        continue

                    iface = fd_to_iface[fd]
                    if iface == 0 and len(data) == 8:
                        # Standard 8-byte USB HID Boot Keyboard report: [mod, 0, k0..k5]
                        mod = data[0]
                        prev_m = prev_6kro_mod.get(fd, 0)
                        new_mods = (mod & ~prev_m).bit_count()
                        prev_6kro_mod[fd] = mod

                        curr_keys = {k for k in data[2:8] if k >= 0x04}
                        prev_k = prev_6kro_keys.get(fd, set())
                        new_keys = len(curr_keys - prev_k)
                        prev_6kro_keys[fd] = curr_keys

                        for _ in range(new_mods + new_keys):
                            self._record_key()
                    elif len(data) >= 8 and data[0] in (0x04, 0x05, 0x06):
                        # Interface 1 NKRO bitmap reports:
                        #   0x04: [0x04, mod_byte, bm(0x00..0x2F)]
                        #   0x05: [0x05, bm(0x30..0x67)]
                        #   0x06: [0x06, bm(0x68..0x9F)]
                        rid = data[0]
                        curr_bytes = bytearray(data[1:8])
                        if rid == 0x04:
                            # Mask out reserved usages 0x00..0x03 in first bitmap byte
                            curr_bytes[1] &= 0xF0
                        key = (fd, rid)
                        prev_bytes = prev_nkro.get(key, b"\x00" * len(curr_bytes))
                        pressed = 0
                        for cur_b, prev_b in zip(curr_bytes, prev_bytes):
                            pressed += (cur_b & ~prev_b).bit_count()
                        prev_nkro[key] = bytes(curr_bytes)
                        for _ in range(pressed):
                            self._record_key()
                for dead_fd in dead_fds:
                    if dead_fd in fds:
                        fds.remove(dead_fd)
                    fd_to_iface.pop(dead_fd, None)
                    try:
                        os.close(dead_fd)
                    except OSError:
                        pass
        finally:
            self._available = False
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _linux_evdev_loop(self, dev_paths: list[str]) -> None:
        # struct input_event on Linux: (timeval sec, usec, u16 type, u16 code, s32 value)
        ev_fmt = "<qqHHi" if struct.calcsize("l") == 8 else "<iiHHi"
        ev_size = struct.calcsize(ev_fmt)
        ev_key = 1

        fds: list[int] = []
        for path in dev_paths:
            try:
                fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
            except OSError:
                pass
        if not fds:
            self._available = False
            self._status = "Permission denied opening /dev/input/event*"
            return

        try:
            while not self._stop_event.is_set():
                try:
                    ready, _, _ = select.select(fds, [], [], 0.15)
                except (OSError, ValueError):
                    break
                for fd in ready:
                    try:
                        chunk = os.read(fd, ev_size * 32)
                    except BlockingIOError:
                        continue
                    except OSError:
                        continue
                    usable = len(chunk) - (len(chunk) % ev_size)
                    for offset in range(0, usable, ev_size):
                        _, _, ev_type, _code, value = struct.unpack_from(ev_fmt, chunk, offset)
                        if ev_type == ev_key and value == 1:  # Key down (ignore release=0, repeat=2)
                            self._record_key()
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def get_wpm(self) -> float:
        """Compute live rolling-window WPM (5 chars = 1 word) with idle decay."""
        now = time.monotonic()
        cutoff = now - self._window_sec
        with self._lock:
            while self._timestamps and self._timestamps[0] < cutoff:
                self._timestamps.popleft()
            count = len(self._timestamps)
            idle = (now - self._last_key_time) if self._last_key_time > 0 else 999.0

        if count == 0:
            return 0.0
        raw_wpm = (count / 5.0) * (60.0 / self._window_sec)
        # Smoothly taper down after 1.5s of no keystrokes so meter falls cleanly
        if idle > 1.5:
            decay = max(0.0, 1.0 - ((idle - 1.5) / max(1.0, self._window_sec - 1.5)))
            raw_wpm *= decay
        return raw_wpm

    def stop(self) -> None:
        self._stop_event.set()
        if self._pynput_listener is not None:
            try:
                self._pynput_listener.stop()
            except Exception:
                pass
            self._pynput_listener = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.6)
        self._thread = None


# ---------------------------------------------------------------------------
# Network Throughput Tracker (psutil.net_io_counters)
# ---------------------------------------------------------------------------

class NetworkSpeedTracker:
    """Computes live combined network throughput in Mbps using psutil."""

    def __init__(self) -> None:
        self._prev_bytes: int | None = None
        self._prev_time: float | None = None

    def reset(self) -> None:
        self._prev_bytes = None
        self._prev_time = None

    def sample_mbps(self) -> tuple[float | None, str]:
        if psutil is None:
            return None, "psutil not installed"
        try:
            counters = psutil.net_io_counters()
        except Exception as exc:
            return None, f"net_io_counters error: {exc}"
        if counters is None:
            return None, "No network interfaces found"

        now = time.monotonic()
        total_bytes = int(counters.bytes_recv) + int(counters.bytes_sent)
        if self._prev_bytes is None or self._prev_time is None:
            self._prev_bytes = total_bytes
            self._prev_time = now
            return 0.0, "Combined Tx+Rx"

        dt = max(0.05, now - self._prev_time)
        delta_bytes = max(0, total_bytes - self._prev_bytes)
        self._prev_bytes = total_bytes
        self._prev_time = now

        mbps = (delta_bytes * 8.0) / (dt * 1_000_000.0)
        return mbps, "Combined Tx+Rx"


def format_net_speed(mbps: float) -> str:
    if mbps < 0.01:
        return "0.0 Mbps"
    if mbps < 1.0:
        return f"{int(round(mbps * 1000.0))} kbps"
    if mbps < 100.0:
        return f"{mbps:.1f} Mbps"
    return f"{int(round(mbps))} Mbps"


# ---------------------------------------------------------------------------
# Temperature + Standard Metric Readers
# ---------------------------------------------------------------------------

def read_cpu_temperature() -> tuple[float | None, str]:
    """Read CPU temperature in Celsius cross-platform."""
    if sys.platform.startswith("linux") and psutil is not None and hasattr(psutil, "sensors_temperatures"):
        try:
            temps = psutil.sensors_temperatures()
        except Exception:
            temps = {}

        if temps:
            for chip in ("k10temp", "zenpower"):
                entries = temps.get(chip)
                if entries:
                    preferred = ("tctl", "tdie", "tccd1", "tccd")
                    for pref in preferred:
                        for e in entries:
                            if pref in (e.label or "").lower() and e.current is not None:
                                return float(e.current), f"{chip} · {e.label or 'CPU'}"
                    valid = [e for e in entries if e.current is not None]
                    if valid:
                        return float(valid[0].current), f"{chip} · {valid[0].label or 'CPU'}"

            coretemp = temps.get("coretemp")
            if coretemp:
                for e in coretemp:
                    if "package" in (e.label or "").lower() and e.current is not None:
                        return float(e.current), f"coretemp · {e.label}"
                valid = [e for e in coretemp if e.current is not None]
                if valid:
                    hottest = max(valid, key=lambda x: float(x.current))
                    return float(hottest.current), f"coretemp · {hottest.label or 'Core'}"

            for chip in ("cpu_thermal", "soc_thermal", "acpitz"):
                entries = temps.get(chip)
                if entries:
                    valid = [e for e in entries if e.current is not None and 0.0 < float(e.current) < 150.0]
                    if valid:
                        return float(valid[0].current), f"{chip} · {valid[0].label or 'Zone 0'}"

            ignore_prefixes = ("nvme", "iwlwifi", "mt79", "ath", "spd")
            for chip, entries in temps.items():
                if chip.lower().startswith(ignore_prefixes):
                    continue
                valid = [e for e in entries if e.current is not None and 0.0 < float(e.current) < 150.0]
                if valid:
                    return float(valid[0].current), f"{chip} · {valid[0].label or 'Sensor'}"

        return None, "No CPU temperature sensor found"

    if sys.platform.startswith("win"):
        try:
            import wmi  # type: ignore

            w = wmi.WMI(namespace=r"root\wmi")
            zones = w.MSAcpi_ThermalZoneTemperature()
            readings = []
            for z in zones:
                raw_dk = getattr(z, "CurrentTemperature", None)
                if raw_dk is not None:
                    celsius = (float(raw_dk) / 10.0) - 273.15
                    if 0.0 < celsius < 150.0:
                        readings.append(celsius)
            if readings:
                return max(readings), "WMI ThermalZone"
        except Exception:
            pass
        return None, "Windows thermal sensor unavailable (needs WMI/admin)"

    return None, "Temperature sensors unsupported on this OS"


def temp_to_percent(temp_c: float, temp_limit_c: int = TEMP_LIMIT_DEFAULT_C) -> float:
    """Scale CPU temperature from TEMP_BASELINE_C (0%) up to temp_limit_c (100%)."""
    span = max(5.0, float(temp_limit_c) - TEMP_BASELINE_C)
    pct = ((float(temp_c) - TEMP_BASELINE_C) / span) * 100.0
    return max(0.0, min(100.0, pct))


def read_metric(
    metric: str,
    temp_limit_c: int = TEMP_LIMIT_DEFAULT_C,
    wpm_target: int = WPM_TARGET_DEFAULT,
    net_max_mbps: int = NET_MAX_DEFAULT_MBPS,
    wpm_tracker: TypingSpeedTracker | None = None,
    net_tracker: NetworkSpeedTracker | None = None,
) -> MetricSample:
    """Read the requested system metric."""
    if metric == "temp":
        temp_c, sensor_name = read_cpu_temperature()
        if temp_c is None:
            return MetricSample("temp", False, 0.0, "N/A", sensor_name, overheat=False)
        pct = temp_to_percent(temp_c, temp_limit_c=temp_limit_c)
        return MetricSample(
            metric="temp",
            available=True,
            percent=pct,
            display_value=f"{int(round(temp_c))}°C",
            detail=sensor_name,
            overheat=temp_c >= float(temp_limit_c),
        )

    if metric == "wpm":
        if wpm_tracker is None:
            # Idle preview probe without spawning background thread
            if sys.platform.startswith("linux"):
                readable, total = find_readable_linux_keyboards()
                if readable:
                    return MetricSample("wpm", True, 0.0, "0 WPM", f"evdev · Target {wpm_target} WPM")
                if find_readable_vortex_hidraw():
                    return MetricSample("wpm", True, 0.0, "0 WPM", f"hidraw · Target {wpm_target} WPM")
                if total > 0:
                    return MetricSample(
                        "wpm",
                        False,
                        0.0,
                        "N/A",
                        "No /dev/input or hidraw access — install 99-vortex-mono75.rules",
                    )
            return MetricSample("wpm", True, 0.0, "0 WPM", f"Target {wpm_target} WPM")

        if not wpm_tracker.available:
            return MetricSample("wpm", False, 0.0, "N/A", wpm_tracker.status)
        wpm = wpm_tracker.get_wpm()
        pct = max(0.0, min(100.0, (wpm / max(10.0, float(wpm_target))) * 100.0))
        return MetricSample(
            metric="wpm",
            available=True,
            percent=pct,
            display_value=f"{int(round(wpm))} WPM",
            detail=f"{wpm_tracker.status} · max {wpm_target} WPM",
        )

    if metric == "net":
        if net_tracker is None:
            return MetricSample("net", psutil is not None, 0.0, "0.0 Mbps", f"Scale {net_max_mbps} Mbps")
        mbps, detail = net_tracker.sample_mbps()
        if mbps is None:
            return MetricSample("net", False, 0.0, "N/A", detail)
        pct = max(0.0, min(100.0, (mbps / max(1.0, float(net_max_mbps))) * 100.0))
        return MetricSample(
            metric="net",
            available=True,
            percent=pct,
            display_value=format_net_speed(mbps),
            detail=f"{detail} · max {net_max_mbps} Mbps",
        )

    if psutil is None:
        return MetricSample(
            metric,
            False,
            0.0,
            "N/A",
            "psutil not installed (install `python-psutil` or `pip install psutil`)",
        )

    if metric == "cpu":
        pct = max(0.0, min(100.0, float(psutil.cpu_percent(interval=None))))
        cores = psutil.cpu_count(logical=True) or 0
        return MetricSample(
            "cpu", True, pct, f"{int(round(pct))}%", f"{cores} threads" if cores else "System CPU"
        )

    if metric == "ram":
        vm = psutil.virtual_memory()
        pct = max(0.0, min(100.0, float(vm.percent)))
        used_gb = vm.used / (1024 ** 3)
        total_gb = vm.total / (1024 ** 3)
        return MetricSample("ram", True, pct, f"{int(round(pct))}%", f"{used_gb:.1f} / {total_gb:.1f} GB")

    if metric == "battery":
        bat = psutil.sensors_battery()
        if bat is None:
            return MetricSample("battery", False, 0.0, "N/A", "No battery detected")
        pct = max(0.0, min(100.0, float(bat.percent)))
        state = ("Plugged in" if pct >= 99.5 else "Charging") if bat.power_plugged else "Discharging"
        return MetricSample("battery", True, pct, f"{int(round(pct))}%", state)

    return MetricSample(metric, False, 0.0, "N/A", f"Unknown metric: {metric}")


def percent_to_hid_level(percent: float) -> int:
    """Map 0.0..100.0% to Music Mode 2's strictly-even HID Byte[6] range [0x00..0x7E]."""
    clamped = max(0.0, min(100.0, float(percent)))
    if clamped < 0.5:
        return 0
    raw = int(round((clamped / 100.0) * MUSIC_MAX_LEVEL))
    return max(0, min(MUSIC_MAX_LEVEL, raw)) & ~1


class SystemMonitorWorker:
    """Background worker polling CPU/RAM/Battery/Temp/WPM/Net and streaming Music Mode 2."""

    def __init__(
        self,
        controller: VortexController,
        metric: str = "cpu",
        temp_limit_c: int = TEMP_LIMIT_DEFAULT_C,
        wpm_target: int = WPM_TARGET_DEFAULT,
        net_max_mbps: int = NET_MAX_DEFAULT_MBPS,
        on_frame: Callable[[str, str, int, str, str, bool, bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_stopped: Callable[[], None] | None = None,
    ) -> None:
        self._controller = controller
        self._metric = metric if metric in SYSMON_METRICS else "cpu"
        self._temp_limit_c = max(TEMP_LIMIT_MIN_C, min(TEMP_LIMIT_MAX_C, int(temp_limit_c)))
        self._wpm_target = max(WPM_TARGET_MIN, min(WPM_TARGET_MAX, int(wpm_target)))
        self._net_max_mbps = max(NET_MAX_MIN_MBPS, min(NET_MAX_MAX_MBPS, int(net_max_mbps)))
        self._on_frame = on_frame
        self._on_error = on_error
        self._on_stopped = on_stopped

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._force_poll = True

    @property
    def is_running(self) -> bool:
        return (
            self._thread is not None
            and self._thread.is_alive()
            and not self._stop_event.is_set()
        )

    def set_metric(self, metric: str) -> None:
        if metric in SYSMON_METRICS:
            with self._lock:
                if self._metric != metric:
                    self._metric = metric
                    self._force_poll = True

    def set_temp_limit(self, limit_c: int) -> None:
        clamped = max(TEMP_LIMIT_MIN_C, min(TEMP_LIMIT_MAX_C, int(limit_c)))
        with self._lock:
            if self._temp_limit_c != clamped:
                self._temp_limit_c = clamped
                self._force_poll = True

    def set_wpm_target(self, target: int) -> None:
        clamped = max(WPM_TARGET_MIN, min(WPM_TARGET_MAX, int(target)))
        with self._lock:
            if self._wpm_target != clamped:
                self._wpm_target = clamped
                self._force_poll = True

    def set_net_max_mbps(self, max_mbps: int) -> None:
        clamped = max(NET_MAX_MIN_MBPS, min(NET_MAX_MAX_MBPS, int(max_mbps)))
        with self._lock:
            if self._net_max_mbps != clamped:
                self._net_max_mbps = clamped
                self._force_poll = True

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        with self._lock:
            self._force_poll = True

        self._thread = threading.Thread(
            target=self._run,
            name="VortexSysMonStream",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 1.5) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)
        self._thread = None

    def _run(self) -> None:
        session = None
        wpm_tracker: TypingSpeedTracker | None = None
        net_tracker = NetworkSpeedTracker()
        try:
            if psutil is not None:
                psutil.cpu_percent(interval=None)

            session = self._controller.open_stream()
            session.open()

            smoothed_pct = 0.0
            last_poll = 0.0
            blink_origin: float | None = None
            current_sample = MetricSample("cpu", True, 0.0, "0%", "")
            next_tick = time.perf_counter()

            while not self._stop_event.is_set():
                now = time.perf_counter()
                with self._lock:
                    metric = self._metric
                    temp_limit_c = self._temp_limit_c
                    wpm_target = self._wpm_target
                    net_max_mbps = self._net_max_mbps
                    force_poll = self._force_poll
                    self._force_poll = False

                # Lazily start/stop global keystroke listener only while WPM metric is active
                if metric == "wpm" and wpm_tracker is None:
                    wpm_tracker = TypingSpeedTracker()
                    wpm_tracker.start()
                    force_poll = True
                elif metric != "wpm" and wpm_tracker is not None:
                    wpm_tracker.stop()
                    wpm_tracker = None

                if force_poll and metric == "net":
                    net_tracker.reset()

                # Poll WPM every frame (super cheap in-memory deque), other metrics every 250ms
                poll_due = force_poll or metric == "wpm" or (now - last_poll) >= SYSMON_POLL_INTERVAL_SEC
                if poll_due:
                    current_sample = read_metric(
                        metric,
                        temp_limit_c=temp_limit_c,
                        wpm_target=wpm_target,
                        net_max_mbps=net_max_mbps,
                        wpm_tracker=wpm_tracker,
                        net_tracker=net_tracker,
                    )
                    last_poll = now
                    if force_poll and current_sample.available:
                        smoothed_pct += 0.5 * (current_sample.percent - smoothed_pct)

                if current_sample.overheat:
                    if blink_origin is None:
                        blink_origin = now
                        self._controller.acquire_priority("sysmon_overheat", PRIORITY_OVERHEAT)
                    phase_on = (int((now - blink_origin) / OVERHEAT_BLINK_HALF_PERIOD_SEC) % 2) == 0
                    hid_level = MUSIC_MAX_LEVEL if phase_on else 0
                    smoothed_pct = 100.0
                    send_prio = PRIORITY_OVERHEAT
                else:
                    if blink_origin is not None:
                        blink_origin = None
                        self._controller.release_priority("sysmon_overheat")
                    target_pct = current_sample.percent if current_sample.available else 0.0
                    alpha = 0.30 if metric == "wpm" else SYSMON_LERP_ALPHA
                    smoothed_pct += alpha * (target_pct - smoothed_pct)
                    if abs(target_pct - smoothed_pct) < 0.25:
                        smoothed_pct = target_pct
                    hid_level = percent_to_hid_level(smoothed_pct)
                    send_prio = PRIORITY_NORMAL

                payload = build_music_report(hid_level, submode=MUSIC_SUBMODE_2)
                sent = session.send(payload, priority=send_prio)

                if sent and self._on_frame is not None:
                    hex_str = " ".join(f"{b:02x}" for b in payload[:7])
                    self._on_frame(
                        metric,
                        current_sample.display_value,
                        hid_level,
                        hex_str,
                        current_sample.detail,
                        current_sample.available,
                        current_sample.overheat,
                    )

                next_tick += SYSMON_FRAME_INTERVAL_SEC
                sleep_s = next_tick - time.perf_counter()
                if sleep_s > 0:
                    self._stop_event.wait(sleep_s)
                else:
                    next_tick = time.perf_counter()

        except (VortexDeviceError, OSError) as exc:
            if not self._stop_event.is_set() and self._on_error is not None:
                self._on_error(str(exc))
        finally:
            self._stop_event.set()
            self._controller.release_priority("sysmon_overheat")
            if wpm_tracker is not None:
                wpm_tracker.stop()
            if session is not None:
                session.close()
            if self._on_stopped is not None:
                self._on_stopped()
