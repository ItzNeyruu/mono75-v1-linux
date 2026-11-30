#!/usr/bin/env python3
"""Smart Background Overlays for VortexSeries Mono 75 v1.

Uses VortexController's thread-safe HID priority arbiter so overlays temporarily
override any active mode (Steady, Animated, Music Rhythm, or System Monitor) and
cleanly restore the previous state afterward:
  1. Physical Volume OSD  (Music Mode 2, 2s hold on volume change)
  2. Notification Flasher (Music Mode 1, 3x 150ms blinks on incoming D-Bus Notify)
  3. Auto-Dim Idle        (Music Mode 1 smooth dim to 0%, instant wake restore)
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

from vortex_driver import (
    MUSIC_MAX_LEVEL,
    MUSIC_STREAM_INTERVAL_SEC,
    MUSIC_SUBMODE_1,
    MUSIC_SUBMODE_2,
    PRIORITY_ALERT,
    PRIORITY_IDLE_DIM,
    PRIORITY_OSD,
    PRIORITY_OVERLAY,
    VortexController,
    VortexDeviceError,
    build_music_report,
    build_report,
)
from vortex_sysmon import (
    find_readable_linux_keyboards,
    find_readable_vortex_hidraw,
    percent_to_hid_level,
)

# Overlay callback signatures:
#   on_frame:      (owner, submode, level, label, hex_str, active, alert)
#   on_status:     (owner, status_text)
#   on_app_rule:   (matched_rule_or_none, active_app_name)
OverlayFrameCallback = Callable[[str, int, int, str, str, bool, bool], None]
OverlayStatusCallback = Callable[[str, str], None]
AppRuleCallback = Callable[[dict[str, Any] | None, str], None]


# ---------------------------------------------------------------------------
# System Volume Reader (Linux PipeWire wpctl / pactl; Windows pycaw)
# ---------------------------------------------------------------------------

_WPCTL_VOL_RE = re.compile(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)")
_PACTL_VOL_RE = re.compile(r"(\d+)%")


def read_system_volume() -> tuple[int | None, bool, str]:
    """Return (volume_percent [0..100], muted, backend_label)."""
    if sys.platform.startswith("linux"):
        wpctl = shutil.which("wpctl")
        if wpctl:
            try:
                out = subprocess.check_output(
                    [wpctl, "get-volume", "@DEFAULT_AUDIO_SINK@"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                ).strip()
                m = _WPCTL_VOL_RE.search(out)
                if m:
                    pct = int(round(max(0.0, min(1.0, float(m.group(1)))) * 100.0))
                    muted = "[MUTED]" in out.upper()
                    return pct, muted, "PipeWire (wpctl)"
            except Exception:
                pass

        pactl = shutil.which("pactl")
        if pactl:
            try:
                vol_out = subprocess.check_output(
                    [pactl, "get-sink-volume", "@DEFAULT_SINK@"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                )
                mute_out = subprocess.check_output(
                    [pactl, "get-sink-mute", "@DEFAULT_SINK@"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                )
                m = _PACTL_VOL_RE.search(vol_out)
                if m:
                    pct = max(0, min(100, int(m.group(1))))
                    muted = "yes" in mute_out.lower()
                    return pct, muted, "PulseAudio (pactl)"
            except Exception:
                pass

        return None, False, "No PipeWire/PulseAudio volume tool (wpctl/pactl)"

    if sys.platform.startswith("win"):
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL  # type: ignore
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore

            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            pct = int(round(max(0.0, min(1.0, float(volume.GetMasterVolumeLevelScalar()))) * 100.0))
            muted = bool(volume.GetMute())
            return pct, muted, "Windows (pycaw)"
        except Exception:
            return None, False, "Install `pycaw` (`pip install pycaw`) on Windows"

    return None, False, "Volume monitor unsupported on this OS"


# ---------------------------------------------------------------------------
# OS Idle Time Reader (Linux Wayland/KDE/GNOME/X11; Windows GetLastInputInfo)
# ---------------------------------------------------------------------------

_UINT_RE = re.compile(r"(\d+)")


def read_os_idle_seconds() -> tuple[float | None, str]:
    """Return (idle_seconds, backend_label)."""
    if sys.platform.startswith("linux"):
        # 1. KDE Plasma / Freedesktop ScreenSaver D-Bus (works natively on Wayland!)
        qdbus6 = shutil.which("qdbus6") or shutil.which("qdbus")
        if qdbus6:
            try:
                out = subprocess.check_output(
                    [
                        qdbus6,
                        "org.freedesktop.ScreenSaver",
                        "/ScreenSaver",
                        "org.freedesktop.ScreenSaver.GetSessionIdleTime",
                    ],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.6,
                ).strip()
                if out.isdigit():
                    return int(out) / 1000.0, "Wayland ScreenSaver D-Bus"
            except Exception:
                pass

        gdbus = shutil.which("gdbus")
        if gdbus:
            for dest, obj, method, label in (
                (
                    "org.freedesktop.ScreenSaver",
                    "/ScreenSaver",
                    "org.freedesktop.ScreenSaver.GetSessionIdleTime",
                    "ScreenSaver D-Bus",
                ),
                (
                    "org.gnome.Mutter.IdleMonitor",
                    "/org/gnome/Mutter/IdleMonitor/Core",
                    "org.gnome.Mutter.IdleMonitor.GetIdletime",
                    "GNOME Mutter IdleMonitor",
                ),
            ):
                try:
                    out = subprocess.check_output(
                        [
                            gdbus,
                            "call",
                            "--session",
                            "--dest",
                            dest,
                            "--object-path",
                            obj,
                            "--method",
                            method,
                        ],
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=0.6,
                    )
                    m = _UINT_RE.search(out)
                    if m:
                        return int(m.group(1)) / 1000.0, label
                except Exception:
                    pass

        xprintidle = shutil.which("xprintidle")
        if xprintidle:
            try:
                out = subprocess.check_output(
                    [xprintidle], stderr=subprocess.DEVNULL, text=True, timeout=0.5
                ).strip()
                if out.isdigit():
                    return int(out) / 1000.0, "X11 (xprintidle)"
            except Exception:
                pass

        return None, "No OS idle provider (D-Bus ScreenSaver / xprintidle)"

    if sys.platform.startswith("win"):
        try:
            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

            lii = LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                tick = ctypes.windll.kernel32.GetTickCount()
                elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
                return elapsed_ms / 1000.0, "Win32 GetLastInputInfo"
        except Exception:
            pass
        return None, "Win32 idle query failed"

    return None, "Idle detection unsupported on this OS"


# ---------------------------------------------------------------------------
# Overlay 1: Physical Volume OSD (Music Mode 2, 2s hold)
# ---------------------------------------------------------------------------

class VolumeOsdWatcher:
    OWNER = "volume_osd"
    HOLD_SECONDS = 2.0
    POLL_INTERVAL_SEC = 0.12                     # Decoupled OS volume poll (~8 Hz, low CPU)
    STREAM_INTERVAL_SEC = MUSIC_STREAM_INTERVAL_SEC  # 33ms (~30 Hz) steady HID stream

    def __init__(
        self,
        controller: VortexController,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._controller = controller
        self._on_frame = on_frame
        self._on_restore = on_restore
        self._on_status = on_status
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._hold_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._stream_thread: threading.Thread | None = None
        self._active_until: float = 0.0
        self._current_level: int = 0
        self._current_label: str = "Volume"

    @property
    def is_running(self) -> bool:
        return (
            self._poll_thread is not None
            and self._poll_thread.is_alive()
            and not self._stop_event.is_set()
        )

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._hold_event.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="VortexVolumePoll", daemon=True
        )
        self._stream_thread = threading.Thread(
            target=self._stream_loop, name="VortexVolumeStream", daemon=True
        )
        self._poll_thread.start()
        self._stream_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._hold_event.set()
        if self._poll_thread is not None and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)
        if self._stream_thread is not None and self._stream_thread.is_alive():
            self._stream_thread.join(timeout=1.0)
        self._poll_thread = None
        self._stream_thread = None
        self._controller.release_priority(self.OWNER)

    def _poll_loop(self) -> None:
        prev_state: tuple[int, bool] | None = None
        last_status = ""

        while not self._stop_event.is_set():
            vol_pct, muted, backend = read_system_volume()
            if backend != last_status:
                last_status = backend
                if self._on_status is not None:
                    self._on_status(self.OWNER, backend)

            if vol_pct is not None:
                state = (vol_pct, muted)
                if prev_state is None:
                    prev_state = state
                elif state != prev_state:
                    prev_state = state
                    eff_pct = 0 if muted else vol_pct
                    level = percent_to_hid_level(eff_pct)
                    label = "Volume: Muted" if muted else f"Volume: {vol_pct}%"
                    with self._lock:
                        self._current_level = level
                        self._current_label = label
                        self._active_until = time.monotonic() + self.HOLD_SECONDS
                    self._hold_event.set()
                self._stop_event.wait(self.POLL_INTERVAL_SEC)
            else:
                self._stop_event.wait(1.0)

    def _stream_loop(self) -> None:
        holding = False
        session = None
        try:
            while not self._stop_event.is_set():
                if not holding:
                    self._hold_event.wait(0.25)
                    self._hold_event.clear()
                    if self._stop_event.is_set():
                        break
                    with self._lock:
                        if time.monotonic() >= self._active_until:
                            continue
                    holding = True
                    self._controller.acquire_priority(self.OWNER, PRIORITY_OSD)
                    try:
                        session = self._controller.open_stream()
                        session.open(probe=False)
                    except VortexDeviceError:
                        session = None
                    next_tick = time.perf_counter()

                now_mono = time.monotonic()
                with self._lock:
                    until = self._active_until
                    level = self._current_level
                    label = self._current_label

                if now_mono < until:
                    payload = build_music_report(level, submode=MUSIC_SUBMODE_2)
                    try:
                        if session is not None:
                            session.send(payload, priority=PRIORITY_OSD)
                        else:
                            self._controller.send_raw_report(payload, priority=PRIORITY_OSD)
                    except VortexDeviceError:
                        if session is not None:
                            session.close()
                            session = None
                    if self._on_frame is not None:
                        hx = " ".join(f"{b:02x}" for b in payload[:7])
                        self._on_frame(
                            self.OWNER,
                            MUSIC_SUBMODE_2,
                            level,
                            label,
                            hx,
                            True,
                            False,
                        )
                    next_tick += self.STREAM_INTERVAL_SEC
                    sleep_s = next_tick - time.perf_counter()
                    if sleep_s > 0:
                        self._stop_event.wait(sleep_s)
                    else:
                        next_tick = time.perf_counter()
                else:
                    holding = False
                    if session is not None:
                        session.close()
                        session = None
                    self._controller.release_priority(self.OWNER)
                    if self._on_frame is not None:
                        self._on_frame(self.OWNER, MUSIC_SUBMODE_2, 0, "", "", False, False)
                    if self._on_restore is not None:
                        self._on_restore()
        finally:
            if session is not None:
                session.close()
            if holding:
                self._controller.release_priority(self.OWNER)
                if self._on_frame is not None:
                    self._on_frame(self.OWNER, MUSIC_SUBMODE_2, 0, "", "", False, False)
                if self._on_restore is not None:
                    self._on_restore()


# ---------------------------------------------------------------------------
# Overlay 2: Notification Flasher (Music Mode 1, 3x 150ms blinks)
# ---------------------------------------------------------------------------

class NotificationFlasher:
    OWNER = "notif_flash"
    BREATH_DURATION_SEC = 2.8   # Short 2-3s smooth slow breath (0% -> 100% -> 0%)
    BREATH_FRAME_SEC = MUSIC_STREAM_INTERVAL_SEC  # 33ms (~30 FPS) Music Mode 1 cosine wave

    def __init__(
        self,
        controller: VortexController,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._controller = controller
        self._on_frame = on_frame
        self._on_restore = on_restore
        self._on_status = on_status

        self._stop_event = threading.Event()
        self._cancel_event = threading.Event()
        self._listener_thread: threading.Thread | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._flash_lock = threading.Lock()
        self._last_trigger = 0.0

    @property
    def is_running(self) -> bool:
        return (
            self._listener_thread is not None
            and self._listener_thread.is_alive()
            and not self._stop_event.is_set()
        )

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._listener_thread = threading.Thread(
            target=self._listen_loop, name="VortexNotifMonitor", daemon=True
        )
        self._listener_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._cancel_event.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._proc = None
        if self._listener_thread is not None and self._listener_thread.is_alive():
            self._listener_thread.join(timeout=1.0)
        self._listener_thread = None
        self._controller.release_priority(self.OWNER)

    def trigger_flash(self, label: str = "Notification Alert") -> None:
        """Trigger a short (~2.8s) smooth Music Mode 1 breath alert in a background thread."""
        now = time.monotonic()
        if (now - self._last_trigger) < 0.55:
            return
        self._last_trigger = now
        self._cancel_event.clear()
        t = threading.Thread(
            target=self._run_flash_sequence,
            args=(label,),
            name="VortexNotifBreath",
            daemon=True,
        )
        t.start()

    def _run_flash_sequence(self, label: str) -> None:
        if not self._flash_lock.acquire(blocking=False):
            return
        try:
            self._controller.acquire_priority(self.OWNER, PRIORITY_ALERT)
            start_t = time.monotonic()
            end_t = start_t + self.BREATH_DURATION_SEC
            last_lvl = -1

            while not self._cancel_event.is_set():
                now = time.monotonic()
                if now >= end_t:
                    break
                frac = min(1.0, (now - start_t) / self.BREATH_DURATION_SEC)
                # Single smooth cosine breath: 0% -> 100% -> 0% (1:1 synced hardware & GUI)
                wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * frac)
                lvl = int(round(wave * MUSIC_MAX_LEVEL)) & ~1
                payload = build_music_report(lvl, submode=MUSIC_SUBMODE_1)
                if lvl != last_lvl:
                    last_lvl = lvl
                    try:
                        self._controller.send_raw_report(payload, priority=PRIORITY_ALERT)
                    except VortexDeviceError:
                        pass

                rem = max(1, int(math.ceil(end_t - now)))
                if self._on_frame is not None:
                    hx = " ".join(f"{b:02x}" for b in payload[:7])
                    self._on_frame(
                        self.OWNER,
                        MUSIC_SUBMODE_1,
                        lvl,
                        f"{label} ({rem}s)",
                        hx,
                        True,
                        False,
                    )
                self._cancel_event.wait(self.BREATH_FRAME_SEC)
        finally:
            self._controller.release_priority(self.OWNER)
            if self._on_frame is not None:
                self._on_frame(self.OWNER, MUSIC_SUBMODE_1, 0, "", "", False, False)
            self._flash_lock.release()
            if self._on_restore is not None:
                self._on_restore()

    def _listen_loop(self) -> None:
        if not sys.platform.startswith("linux"):
            if self._on_status is not None:
                self._on_status(self.OWNER, "Use Test Flash (D-Bus listener is Linux-only)")
            return

        dbus_monitor = shutil.which("dbus-monitor")
        if not dbus_monitor:
            if self._on_status is not None:
                self._on_status(self.OWNER, "`dbus-monitor` not found (Test Flash still works)")
            return

        cmd = [
            dbus_monitor,
            "--session",
            "type='method_call',interface='org.freedesktop.Notifications',member='Notify'",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            self._proc = proc
        except OSError as exc:
            if self._on_status is not None:
                self._on_status(self.OWNER, f"dbus-monitor failed: {exc}")
            return

        if self._on_status is not None:
            self._on_status(self.OWNER, "Listening on D-Bus Notifications")

        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if self._stop_event.is_set():
                    break
                if "member=Notify" in line and "org.freedesktop.Notifications" in line:
                    self.trigger_flash("Notification Alert")
        except Exception:
            pass
        finally:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            if not self._stop_event.is_set() and self._on_status is not None:
                self._on_status(self.OWNER, "D-Bus session unavailable (Test Flash works)")


# ---------------------------------------------------------------------------
# Overlay 3: Auto-Dim Idle (Smooth fade to 0%, instant wake restore)
# ---------------------------------------------------------------------------

class _HidActivityWatcher:
    """Passively monitors Mono 75 v1 hidraw (and readable evdev) for instant keyboard idle/wake.

    Works out-of-the-box on KDE Plasma 6 Wayland and other Wayland compositors where
    D-Bus ScreenSaver.GetSessionIdleTime is unavailable, with zero extra permissions.
    """

    def __init__(self, on_disconnect: Callable[[str], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._last_activity: float = time.monotonic()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._backend: str = ""
        self._available: bool = False
        self._on_disconnect = on_disconnect

    @property
    def available(self) -> bool:
        return self._available

    @property
    def backend(self) -> str:
        return self._backend

    def idle_seconds(self) -> float:
        with self._lock:
            return max(0.0, time.monotonic() - self._last_activity)

    def reset_activity(self) -> None:
        with self._lock:
            self._last_activity = time.monotonic()

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._available
        self._stop_event.clear()
        with self._lock:
            self._last_activity = time.monotonic()

        paths: list[str] = []
        evdev_paths, _ = find_readable_linux_keyboards()
        if evdev_paths:
            paths = list(evdev_paths)
            self._backend = "Keyboard evdev"
        else:
            hidraw_devs = find_readable_vortex_hidraw()
            if hidraw_devs:
                paths = [p for p, _ in hidraw_devs]
                self._backend = "Keyboard hidraw"

        if not paths:
            self._available = False
            self._backend = ""
            return False

        self._available = True
        self._thread = threading.Thread(
            target=self._loop,
            args=(paths,),
            name="VortexIdleHidTap",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.6)
        self._thread = None
        self._available = False

    def _loop(self, paths: list[str]) -> None:
        fds: list[int] = []
        for path in paths:
            try:
                fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
            except OSError:
                pass
        if not fds:
            self._available = False
            return

        disconnected_reason: str | None = None
        try:
            while not self._stop_event.is_set() and fds:
                try:
                    ready, _, _ = select.select(fds, [], [], 0.15)
                except (OSError, ValueError):
                    break
                got_event = False
                dead_fds: list[int] = []
                for fd in ready:
                    try:
                        data = os.read(fd, 256)
                        if data:
                            got_event = True
                        else:
                            # EOF on hidraw -> USB device unplugged
                            dead_fds.append(fd)
                            disconnected_reason = "Auto-Dim hidraw EOF"
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        dead_fds.append(fd)
                        disconnected_reason = f"Auto-Dim hidraw read error: {exc}"
                for dead_fd in dead_fds:
                    if dead_fd in fds:
                        fds.remove(dead_fd)
                    try:
                        os.close(dead_fd)
                    except OSError:
                        pass
                if got_event:
                    with self._lock:
                        self._last_activity = time.monotonic()
        finally:
            self._available = False
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if disconnected_reason is not None and not self._stop_event.is_set():
                cb = self._on_disconnect
                if cb is not None:
                    try:
                        cb(disconnected_reason)
                    except Exception:
                        pass


class AutoDimWatcher:
    OWNER = "auto_dim"
    DIM_BREATH_PEAK_LEVEL = 0x3C  # ~48% max level for soft, calm dim breath (even byte)
    DIM_BREATH_PULSE_SEC = 4.0    # Exact 1x slow smooth dim breath (0% -> dim peak -> 0%)
    DIM_BREATH_PAUSE_SEC = 10.0   # 10-second completely dark OFF pause between standby breaths
    DIM_BREATH_FRAME_SEC = MUSIC_STREAM_INTERVAL_SEC  # 33ms (~30 FPS) Music Mode 1 cosine wave

    def __init__(
        self,
        controller: VortexController,
        timeout_minutes: int = 5,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._controller = controller
        self._timeout_minutes = max(1, min(60, int(timeout_minutes)))
        self._on_frame = on_frame
        self._on_restore = on_restore
        self._on_status = on_status

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hid_activity = _HidActivityWatcher(
            on_disconnect=lambda reason: self._controller.notify_disconnect(reason)
        )
        self._dimmed = False

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    @property
    def is_dimmed(self) -> bool:
        return self._dimmed

    def reset_activity(self) -> None:
        """Reset last activity timestamp to now and clear any stale dimmed state."""
        self._dimmed = False
        self._hid_activity.reset_activity()

    def set_timeout_minutes(self, minutes: int) -> None:
        with self._lock:
            self._timeout_minutes = max(1, min(60, int(minutes)))

    def start(self) -> None:
        if self.is_running:
            return
        self._dimmed = False
        self._hid_activity.reset_activity()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="VortexAutoDim", daemon=True
        )
        self._thread.start()

    def stop(self, restore: bool = True) -> None:
        was_dimmed = self._dimmed
        self._stop_event.set()
        self._hid_activity.stop()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._dimmed = False
        self._hid_activity.reset_activity()
        self._controller.release_priority(self.OWNER)
        if was_dimmed:
            if self._on_frame is not None:
                self._on_frame(self.OWNER, MUSIC_SUBMODE_1, 0, "", "", False, False)
            if restore and self._on_restore is not None:
                self._on_restore()

    def _send_dim_level(self, level: int) -> str:
        """Send one Music Mode 1 uniform brightness step (exact 1:1 with GUI preview)."""
        payload = build_music_report(level, submode=MUSIC_SUBMODE_1)
        try:
            self._controller.send_raw_report(payload, priority=PRIORITY_IDLE_DIM)
        except VortexDeviceError:
            pass
        return " ".join(f"{b:02x}" for b in payload[:7])

    def _send_dim_off(self) -> str:
        """Turn LEDs cleanly OFF during the 10s standby pause (07 ff ff 00 00 02, zero blink)."""
        payload = build_report(mode=0x00, brightness=0, speed=2)
        try:
            self._controller.send_raw_report(payload, priority=PRIORITY_IDLE_DIM)
        except VortexDeviceError:
            pass
        return " ".join(f"{b:02x}" for b in payload[:6])

    def _run(self) -> None:
        last_status = ""
        dim_phase = "pause"        # "breath" (4.0s exact 1x cosine) <-> "pause" (10s hardware OFF)
        phase_started_t = 0.0
        last_sent_lvl = -1
        dim_hex = "07 ff ff 00 00 02"
        was_preempted = False
        use_os_idle = False

        is_wayland = sys.platform.startswith("linux") and (
            os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
            or bool(os.environ.get("WAYLAND_DISPLAY"))
        )

        # On Wayland (e.g. KDE Plasma 6), D-Bus ScreenSaver.GetSessionIdleTime is often
        # unavailable or stuck at 0, so prefer the direct Mono 75 v1 hidraw/evdev tap first.
        if is_wayland and self._hid_activity.start():
            use_os_idle = False
        else:
            os_idle, _os_backend = read_os_idle_seconds()
            if os_idle is not None:
                use_os_idle = True
            elif sys.platform.startswith("linux"):
                self._hid_activity.start()

        try:
            while not self._stop_event.is_set():
                if use_os_idle:
                    idle_sec, backend = read_os_idle_seconds()
                    if idle_sec is None and sys.platform.startswith("linux"):
                        use_os_idle = False
                        self._hid_activity.start()
                        continue
                elif self._hid_activity.available:
                    idle_sec = self._hid_activity.idle_seconds()
                    backend = self._hid_activity.backend
                else:
                    if sys.platform.startswith("linux") and self._hid_activity.start():
                        idle_sec = self._hid_activity.idle_seconds()
                        backend = self._hid_activity.backend
                    else:
                        idle_sec, backend = read_os_idle_seconds()
                        if idle_sec is not None:
                            use_os_idle = True

                with self._lock:
                    timeout_sec = self._timeout_minutes * 60.0

                if idle_sec is None:
                    status = backend
                    if status != last_status:
                        last_status = status
                        if self._on_status is not None:
                            self._on_status(self.OWNER, status)
                    self._stop_event.wait(2.0)
                    continue

                if not self._dimmed:
                    idle_int = int(idle_sec)
                    idle_str = (
                        f"{idle_int // 60}m {idle_int % 60:02d}s"
                        if idle_int >= 60
                        else f"{idle_int}s"
                    )
                    status = f"{backend} · idle {idle_str} / {int(timeout_sec // 60)}m"
                    if status != last_status:
                        last_status = status
                        if self._on_status is not None:
                            self._on_status(self.OWNER, status)

                    if idle_sec >= timeout_sec:
                        self._dimmed = True
                        was_preempted = False
                        dim_phase = "breath"
                        phase_started_t = time.monotonic()
                        last_sent_lvl = -1
                        self._controller.acquire_priority(self.OWNER, PRIORITY_IDLE_DIM)
                        if self._on_status is not None:
                            self._on_status(
                                self.OWNER,
                                f"Dim Standby (1 slow breath every {int(self.DIM_BREATH_PAUSE_SEC)}s · press any key)",
                            )
                else:
                    if idle_sec < 1.0:
                        # Activity resumed -> immediately restore previous mode & brightness
                        self._dimmed = False
                        was_preempted = False
                        last_sent_lvl = -1
                        self._controller.release_priority(self.OWNER)
                        if self._on_frame is not None:
                            self._on_frame(self.OWNER, MUSIC_SUBMODE_1, 0, "", "", False, False)
                        if self._on_restore is not None:
                            self._on_restore()
                    else:
                        now = time.monotonic()
                        # Pause dimmed state updates while a higher-priority overlay owns HID
                        if self._controller.active_priority > PRIORITY_IDLE_DIM:
                            was_preempted = True
                        elif was_preempted:
                            was_preempted = False
                            phase_started_t = now
                            last_sent_lvl = -1
                            if dim_phase == "pause":
                                dim_hex = self._send_dim_off()

                        if not was_preempted:
                            elapsed = now - phase_started_t
                            if dim_phase == "breath" and elapsed >= self.DIM_BREATH_PULSE_SEC:
                                dim_phase = "pause"
                                phase_started_t = now
                                elapsed = 0.0
                                last_sent_lvl = -1
                                dim_hex = self._send_dim_off()
                            elif dim_phase == "pause" and elapsed >= self.DIM_BREATH_PAUSE_SEC:
                                dim_phase = "breath"
                                phase_started_t = now
                                elapsed = 0.0
                                last_sent_lvl = -1

                            if dim_phase == "breath":
                                frac = min(1.0, elapsed / self.DIM_BREATH_PULSE_SEC)
                                wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * frac)
                                lvl = int(round(wave * self.DIM_BREATH_PEAK_LEVEL)) & ~1
                                if lvl != last_sent_lvl:
                                    last_sent_lvl = lvl
                                    dim_hex = self._send_dim_level(lvl)
                                if self._on_frame is not None:
                                    self._on_frame(
                                        self.OWNER,
                                        MUSIC_SUBMODE_1,
                                        lvl,
                                        "Idle Dim Breath",
                                        dim_hex,
                                        True,
                                        False,
                                    )
                            else:
                                rem = max(1, int(math.ceil(self.DIM_BREATH_PAUSE_SEC - elapsed)))
                                if self._on_frame is not None:
                                    self._on_frame(
                                        self.OWNER,
                                        MUSIC_SUBMODE_1,
                                        0,
                                        f"Idle Dim (next breath in {rem}s)",
                                        dim_hex,
                                        True,
                                        False,
                                    )

                self._stop_event.wait(
                    self.DIM_BREATH_FRAME_SEC
                    if (self._dimmed and dim_phase == "breath")
                    else (0.15 if self._dimmed else 0.35)
                )
        finally:
            self._hid_activity.stop()
            if self._dimmed:
                self._dimmed = False
                self._controller.release_priority(self.OWNER)
                if self._on_frame is not None:
                    self._on_frame(self.OWNER, MUSIC_SUBMODE_1, 0, "", "", False, False)


# ---------------------------------------------------------------------------
# Overlay 4: Screen Brightness OSD (Music Mode 2, 2s hold on change)
# ---------------------------------------------------------------------------

_BRIGHTNESSCTL_PCT_RE = re.compile(r"(\d+)%")


def read_screen_brightness() -> tuple[int | None, str]:
    """Return (brightness_percent [0..100], backend_label)."""
    if sys.platform.startswith("linux"):
        bl_root = Path("/sys/class/backlight")
        if bl_root.is_dir():
            try:
                entries = sorted(bl_root.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                try:
                    max_val = int((entry / "max_brightness").read_text(encoding="utf-8").strip())
                    if max_val <= 0:
                        continue
                    cur_path = entry / "actual_brightness"
                    if not cur_path.is_file():
                        cur_path = entry / "brightness"
                    cur_val = int(cur_path.read_text(encoding="utf-8").strip())
                    pct = int(round(max(0.0, min(1.0, cur_val / max_val)) * 100.0))
                    return pct, f"sysfs ({entry.name})"
                except (OSError, ValueError):
                    continue

        bctl = shutil.which("brightnessctl")
        if bctl:
            try:
                out = subprocess.check_output(
                    [bctl, "-m"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                ).strip()
                m = _BRIGHTNESSCTL_PCT_RE.search(out)
                if m:
                    return max(0, min(100, int(m.group(1)))), "brightnessctl"
            except Exception:
                pass

        return None, "No display backlight (/sys/class/backlight or brightnessctl)"

    if sys.platform.startswith("win"):
        try:
            import screen_brightness_control as sbc  # type: ignore

            vals = sbc.get_brightness()
            val = vals[0] if isinstance(vals, list) and vals else vals
            if isinstance(val, (int, float)):
                return max(0, min(100, int(round(val)))), "Windows (sbc)"
        except Exception:
            pass

        try:
            import wmi  # type: ignore

            c = wmi.WMI(namespace="wmi")
            monitors = c.WmiMonitorBrightness()
            if monitors:
                val = int(monitors[0].CurrentBrightness)
                return max(0, min(100, val)), "Windows (WMI)"
        except Exception:
            pass

        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness).CurrentBrightness",
                ],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.2,
            ).strip()
            first = out.splitlines()[0].strip() if out else ""
            if first.isdigit():
                return max(0, min(100, int(first))), "Windows (PowerShell WMI)"
        except Exception:
            pass

        return None, "Install `screen-brightness-control` or `wmi` on Windows"

    return None, "Brightness OSD unsupported on this OS"


class BrightnessOsdWatcher:
    OWNER = "brightness_osd"
    HOLD_SECONDS = 2.0
    POLL_INTERVAL_SEC = 0.10                     # Decoupled OS brightness poll (~10 Hz, low CPU)
    STREAM_INTERVAL_SEC = MUSIC_STREAM_INTERVAL_SEC  # 33ms (~30 Hz) steady HID stream

    def __init__(
        self,
        controller: VortexController,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._controller = controller
        self._on_frame = on_frame
        self._on_restore = on_restore
        self._on_status = on_status
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._hold_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._stream_thread: threading.Thread | None = None
        self._active_until: float = 0.0
        self._current_level: int = 0
        self._current_label: str = "Brightness"

    @property
    def is_running(self) -> bool:
        return (
            self._poll_thread is not None
            and self._poll_thread.is_alive()
            and not self._stop_event.is_set()
        )

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._hold_event.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="VortexBrightnessPoll", daemon=True
        )
        self._stream_thread = threading.Thread(
            target=self._stream_loop, name="VortexBrightnessStream", daemon=True
        )
        self._poll_thread.start()
        self._stream_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._hold_event.set()
        if self._poll_thread is not None and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)
        if self._stream_thread is not None and self._stream_thread.is_alive():
            self._stream_thread.join(timeout=1.0)
        self._poll_thread = None
        self._stream_thread = None
        self._controller.release_priority(self.OWNER)

    def _poll_loop(self) -> None:
        prev_pct: int | None = None
        last_status = ""

        while not self._stop_event.is_set():
            pct, backend = read_screen_brightness()
            status = f"{backend} · {pct}%" if pct is not None else backend
            if status != last_status:
                last_status = status
                if self._on_status is not None:
                    self._on_status(self.OWNER, status)

            if pct is not None:
                if prev_pct is None:
                    prev_pct = pct
                elif pct != prev_pct:
                    prev_pct = pct
                    level = percent_to_hid_level(pct)
                    label = f"Brightness: {pct}%"
                    with self._lock:
                        self._current_level = level
                        self._current_label = label
                        self._active_until = time.monotonic() + self.HOLD_SECONDS
                    self._hold_event.set()

            wait_s = (
                self.POLL_INTERVAL_SEC
                if (pct is not None and "PowerShell" not in backend)
                else 1.0
            )
            self._stop_event.wait(wait_s)

    def _stream_loop(self) -> None:
        holding = False
        session = None
        try:
            while not self._stop_event.is_set():
                if not holding:
                    self._hold_event.wait(0.25)
                    self._hold_event.clear()
                    if self._stop_event.is_set():
                        break
                    with self._lock:
                        if time.monotonic() >= self._active_until:
                            continue
                    holding = True
                    self._controller.acquire_priority(self.OWNER, PRIORITY_OSD)
                    try:
                        session = self._controller.open_stream()
                        session.open(probe=False)
                    except VortexDeviceError:
                        session = None
                    next_tick = time.perf_counter()

                now_mono = time.monotonic()
                with self._lock:
                    until = self._active_until
                    level = self._current_level
                    label = self._current_label

                if now_mono < until:
                    payload = build_music_report(level, submode=MUSIC_SUBMODE_2)
                    try:
                        if session is not None:
                            session.send(payload, priority=PRIORITY_OSD)
                        else:
                            self._controller.send_raw_report(payload, priority=PRIORITY_OSD)
                    except VortexDeviceError:
                        if session is not None:
                            session.close()
                            session = None
                    if self._on_frame is not None:
                        hx = " ".join(f"{b:02x}" for b in payload[:7])
                        self._on_frame(
                            self.OWNER,
                            MUSIC_SUBMODE_2,
                            level,
                            label,
                            hx,
                            True,
                            False,
                        )
                    next_tick += self.STREAM_INTERVAL_SEC
                    sleep_s = next_tick - time.perf_counter()
                    if sleep_s > 0:
                        self._stop_event.wait(sleep_s)
                    else:
                        next_tick = time.perf_counter()
                else:
                    holding = False
                    if session is not None:
                        session.close()
                        session = None
                    self._controller.release_priority(self.OWNER)
                    if self._on_frame is not None:
                        self._on_frame(self.OWNER, MUSIC_SUBMODE_2, 0, "", "", False, False)
                    if self._on_restore is not None:
                        self._on_restore()
        finally:
            if session is not None:
                session.close()
            if holding:
                self._controller.release_priority(self.OWNER)
                if self._on_frame is not None:
                    self._on_frame(self.OWNER, MUSIC_SUBMODE_2, 0, "", "", False, False)
                if self._on_restore is not None:
                    self._on_restore()


# ---------------------------------------------------------------------------
# Overlay 5: Charger & Low Battery Alert (Music Mode 2 sweep + Mode 1 blinks)
# ---------------------------------------------------------------------------

def read_battery_state() -> tuple[float | None, bool | None, str]:
    """Return (percent [0..100], power_plugged, detail_label).

    Uses psutil.sensors_battery() and falls back to Linux /sys/class/power_supply
    when psutil reports power_plugged=None (common on non-AC* adapter names like ADP1).
    """
    if psutil is None:
        return None, None, "`psutil` not installed"
    try:
        batt = psutil.sensors_battery()
    except Exception:
        batt = None
    if batt is None:
        return None, None, "No battery detected"

    pct = max(0.0, min(100.0, float(batt.percent)))
    plugged: bool | None = batt.power_plugged

    if plugged is None and sys.platform.startswith("linux"):
        ps_root = Path("/sys/class/power_supply")
        if ps_root.is_dir():
            try:
                for entry in sorted(ps_root.iterdir()):
                    try:
                        ptype = (entry / "type").read_text(encoding="utf-8").strip().lower()
                    except OSError:
                        continue
                    if ptype in ("mains", "usb", "usb_pd", "usb_c"):
                        try:
                            online = (entry / "online").read_text(encoding="utf-8").strip()
                            if online in ("0", "1"):
                                plugged = online == "1"
                                if plugged:
                                    break
                        except OSError:
                            pass
                    elif ptype == "battery" and plugged is None:
                        try:
                            st = (entry / "status").read_text(encoding="utf-8").strip().lower()
                            if st in ("charging", "full", "not charging"):
                                plugged = True
                            elif st == "discharging":
                                plugged = False
                        except OSError:
                            pass
            except OSError:
                pass

    state_lbl = "Plugged" if plugged is True else ("On Battery" if plugged is False else "Unknown AC")
    return pct, plugged, f"{int(round(pct))}% · {state_lbl}"


class BatteryAlertWatcher:
    OWNER = "battery_alert"
    SWEEP_DURATION_SEC = 1.5
    SWEEP_FRAME_SEC = MUSIC_STREAM_INTERVAL_SEC  # 33ms (~30 FPS) smooth rising sweep
    LOW_BATT_BLINKS = 2
    LOW_BATT_ON_SEC = 0.45
    LOW_BATT_OFF_SEC = 0.35
    LOW_BATT_INTERVAL_SEC = 180.0  # Repeat every 3 minutes while low & unplugged

    def __init__(
        self,
        controller: VortexController,
        low_threshold: int = 15,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._controller = controller
        self._low_threshold = max(5, min(50, int(low_threshold)))
        self._on_frame = on_frame
        self._on_restore = on_restore
        self._on_status = on_status

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    def set_low_threshold(self, pct: int) -> None:
        with self._lock:
            self._low_threshold = max(5, min(50, int(pct)))

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="VortexBatteryAlert", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._controller.release_priority(self.OWNER)

    def _play_charger_sweep(self) -> None:
        """Smooth bottom-to-top 0% -> 100% rising sweep over ~1.5s using Music Mode 2."""
        self._controller.acquire_priority(self.OWNER, PRIORITY_ALERT)
        try:
            start_t = time.monotonic()
            end_t = start_t + self.SWEEP_DURATION_SEC
            last_lvl = -1
            while not self._stop_event.is_set():
                now = time.monotonic()
                frac = min(1.0, (now - start_t) / self.SWEEP_DURATION_SEC)
                lvl = percent_to_hid_level(frac * 100.0)
                payload = build_music_report(lvl, submode=MUSIC_SUBMODE_2)
                if lvl != last_lvl:
                    last_lvl = lvl
                    try:
                        self._controller.send_raw_report(payload, priority=PRIORITY_ALERT)
                    except VortexDeviceError:
                        pass
                if self._on_frame is not None:
                    hx = " ".join(f"{b:02x}" for b in payload[:7])
                    self._on_frame(
                        self.OWNER,
                        MUSIC_SUBMODE_2,
                        lvl,
                        "Charger Connected",
                        hx,
                        True,
                        False,
                    )
                if now >= end_t:
                    break
                self._stop_event.wait(self.SWEEP_FRAME_SEC)
        finally:
            self._controller.release_priority(self.OWNER)
            if self._on_frame is not None:
                self._on_frame(self.OWNER, MUSIC_SUBMODE_2, 0, "", "", False, False)
            if self._on_restore is not None:
                self._on_restore()

    def _play_low_battery_blinks(self, pct: int) -> None:
        """Flash 2 slow warning blinks using Music Mode 1, then restore."""
        self._controller.acquire_priority(self.OWNER, PRIORITY_ALERT)
        try:
            for _ in range(self.LOW_BATT_BLINKS):
                if self._stop_event.is_set():
                    break
                for lvl, dur in (
                    (MUSIC_MAX_LEVEL, self.LOW_BATT_ON_SEC),
                    (0, self.LOW_BATT_OFF_SEC),
                ):
                    if self._stop_event.is_set():
                        break
                    payload = build_music_report(lvl, submode=MUSIC_SUBMODE_1)
                    try:
                        self._controller.send_raw_report(payload, priority=PRIORITY_ALERT)
                    except VortexDeviceError:
                        pass
                    if self._on_frame is not None:
                        hx = " ".join(f"{b:02x}" for b in payload[:7])
                        self._on_frame(
                            self.OWNER,
                            MUSIC_SUBMODE_1,
                            lvl,
                            f"Low Battery ({pct}%)",
                            hx,
                            True,
                            True,
                        )
                    self._stop_event.wait(dur)
        finally:
            self._controller.release_priority(self.OWNER)
            if self._on_frame is not None:
                self._on_frame(self.OWNER, MUSIC_SUBMODE_1, 0, "", "", False, False)
            if self._on_restore is not None:
                self._on_restore()

    def _run(self) -> None:
        prev_plugged: bool | None = None
        last_low_alert_t: float = 0.0
        last_status = ""

        try:
            while not self._stop_event.is_set():
                pct, plugged, detail = read_battery_state()
                with self._lock:
                    threshold = self._low_threshold

                if pct is None:
                    status = detail
                elif plugged is False and pct <= threshold:
                    status = f"{detail} · LOW (≤ {threshold}%)"
                else:
                    status = detail

                if status != last_status:
                    last_status = status
                    if self._on_status is not None:
                        self._on_status(self.OWNER, status)

                if pct is None:
                    self._stop_event.wait(5.0)
                    continue

                # 1. Detect Unplugged -> Plugged transition
                if plugged is not None:
                    if prev_plugged is False and plugged is True:
                        last_low_alert_t = 0.0
                        self._play_charger_sweep()
                    prev_plugged = plugged

                # 2. Low Battery warning when unplugged & <= threshold (every 3 min)
                if plugged is False and pct <= threshold:
                    now = time.monotonic()
                    if last_low_alert_t == 0.0 or (now - last_low_alert_t) >= self.LOW_BATT_INTERVAL_SEC:
                        last_low_alert_t = now
                        self._play_low_battery_blinks(int(round(pct)))
                else:
                    last_low_alert_t = 0.0

                self._stop_event.wait(1.5)
        finally:
            self._controller.release_priority(self.OWNER)


# ---------------------------------------------------------------------------
# Overlay 6: Mic Mute Flasher (Music Mode 1, 2x muted / 1x unmuted blinks)
# ---------------------------------------------------------------------------

def read_mic_mute() -> tuple[bool | None, str]:
    """Return (is_muted, backend_label)."""
    if sys.platform.startswith("linux"):
        wpctl = shutil.which("wpctl")
        if wpctl:
            try:
                out = subprocess.check_output(
                    [wpctl, "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                ).strip()
                if "Volume:" in out:
                    return "[MUTED]" in out.upper(), "PipeWire (wpctl)"
            except Exception:
                pass

        pactl = shutil.which("pactl")
        if pactl:
            try:
                out = subprocess.check_output(
                    [pactl, "get-source-mute", "@DEFAULT_SOURCE@"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                ).strip()
                if "mute" in out.lower():
                    return "yes" in out.lower(), "PulseAudio (pactl)"
            except Exception:
                pass

        return None, "No PipeWire/PulseAudio mic source (wpctl/pactl)"

    if sys.platform.startswith("win"):
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL  # type: ignore
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore

            mic = AudioUtilities.GetMicrophone()
            if mic is not None:
                interface = mic.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))
                return bool(volume.GetMute()), "Windows (pycaw)"
        except Exception:
            pass
        return None, "Install `pycaw` on Windows for mic mute detection"

    return None, "Mic mute detection unsupported on this OS"


class MicMuteWatcher:
    OWNER = "mic_mute"
    BLINK_ON_SEC = 0.15
    BLINK_OFF_SEC = 0.15

    def __init__(
        self,
        controller: VortexController,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._controller = controller
        self._on_frame = on_frame
        self._on_restore = on_restore
        self._on_status = on_status
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="VortexMicMute", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._controller.release_priority(self.OWNER)

    def _flash_blinks(self, muted: bool) -> None:
        blinks = 2 if muted else 1
        label = "Mic Muted" if muted else "Mic Unmuted"
        self._controller.acquire_priority(self.OWNER, PRIORITY_ALERT)
        try:
            for _ in range(blinks):
                if self._stop_event.is_set():
                    break
                for lvl, dur in (
                    (MUSIC_MAX_LEVEL, self.BLINK_ON_SEC),
                    (0, self.BLINK_OFF_SEC),
                ):
                    if self._stop_event.is_set():
                        break
                    payload = build_music_report(lvl, submode=MUSIC_SUBMODE_1)
                    try:
                        self._controller.send_raw_report(payload, priority=PRIORITY_ALERT)
                    except VortexDeviceError:
                        pass
                    if self._on_frame is not None:
                        hx = " ".join(f"{b:02x}" for b in payload[:7])
                        self._on_frame(
                            self.OWNER,
                            MUSIC_SUBMODE_1,
                            lvl,
                            label,
                            hx,
                            True,
                            muted,
                        )
                    self._stop_event.wait(dur)
        finally:
            self._controller.release_priority(self.OWNER)
            if self._on_frame is not None:
                self._on_frame(self.OWNER, MUSIC_SUBMODE_1, 0, "", "", False, False)
            if self._on_restore is not None:
                self._on_restore()

    def _run(self) -> None:
        prev_muted: bool | None = None
        last_status = ""

        try:
            while not self._stop_event.is_set():
                muted, backend = read_mic_mute()
                if muted is None:
                    status = backend
                else:
                    status = f"{backend} · {'Muted' if muted else 'Live'}"
                if status != last_status:
                    last_status = status
                    if self._on_status is not None:
                        self._on_status(self.OWNER, status)

                if muted is not None:
                    if prev_muted is None:
                        prev_muted = muted
                    elif muted != prev_muted:
                        prev_muted = muted
                        self._flash_blinks(muted)
                    self._stop_event.wait(0.22)
                else:
                    self._stop_event.wait(1.5)
        finally:
            self._controller.release_priority(self.OWNER)


# ---------------------------------------------------------------------------
# Overlay 7: App-Aware Auto-Switch (Active Window Rules, PRIORITY_NORMAL)
# ---------------------------------------------------------------------------

_XPROP_ACTIVE_RE = re.compile(r"window id #\s*(0x[0-9a-fA-F]+)")
_XPROP_STR_RE = re.compile(r'"([^"]+)"')


def read_active_window() -> tuple[str | None, str]:
    """Return (window_class_and_title, backend_label) for the currently focused app."""
    if sys.platform.startswith("linux"):
        # 1. KDE Plasma Wayland native via kdotool
        kdotool = shutil.which("kdotool")
        if kdotool:
            try:
                wid = subprocess.check_output(
                    [kdotool, "getactivewindow"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.5,
                ).strip()
                if wid:
                    parts: list[str] = []
                    for sub in ("getwindowclassname", "getwindowname"):
                        try:
                            val = subprocess.check_output(
                                [kdotool, sub, wid],
                                stderr=subprocess.DEVNULL,
                                text=True,
                                timeout=0.4,
                            ).strip()
                            if val:
                                parts.append(val)
                        except Exception:
                            pass
                    if parts:
                        return " — ".join(parts), "KDE Wayland (kdotool)"
            except Exception:
                pass

        # 2. Hyprland Wayland
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            hyprctl = shutil.which("hyprctl")
            if hyprctl:
                try:
                    out = subprocess.check_output(
                        [hyprctl, "activewindow", "-j"],
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=0.4,
                    )
                    data = json.loads(out)
                    cls = str(data.get("class") or data.get("initialClass") or "").strip()
                    title = str(data.get("title") or "").strip()
                    comb = " — ".join(p for p in (cls, title) if p)
                    if comb:
                        return comb, "Hyprland (hyprctl)"
                except Exception:
                    pass

        # 3. X11 / XWayland via xdotool
        xdotool = shutil.which("xdotool")
        if xdotool and os.environ.get("DISPLAY"):
            try:
                wid = subprocess.check_output(
                    [xdotool, "getactivewindow"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.4,
                ).strip()
                if wid:
                    parts = []
                    for sub in ("getwindowclassname", "getwindowname"):
                        try:
                            val = subprocess.check_output(
                                [xdotool, sub, wid],
                                stderr=subprocess.DEVNULL,
                                text=True,
                                timeout=0.4,
                            ).strip()
                            if val:
                                parts.append(val)
                        except Exception:
                            pass
                    if parts:
                        return " — ".join(parts), "X11 (xdotool)"
            except Exception:
                pass

        # 4. X11 / XWayland via xprop
        xprop = shutil.which("xprop")
        if xprop and os.environ.get("DISPLAY"):
            try:
                root_out = subprocess.check_output(
                    [xprop, "-root", "_NET_ACTIVE_WINDOW"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=0.4,
                )
                m = _XPROP_ACTIVE_RE.search(root_out)
                if m and m.group(1).lower() != "0x0":
                    wid = m.group(1)
                    info = subprocess.check_output(
                        [xprop, "-id", wid, "WM_CLASS", "_NET_WM_NAME", "WM_NAME"],
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=0.4,
                    )
                    vals = [v.strip() for v in _XPROP_STR_RE.findall(info) if v.strip()]
                    if vals:
                        # Deduplicate preserving order
                        seen: list[str] = []
                        for v in vals:
                            if v.lower() not in {s.lower() for s in seen}:
                                seen.append(v)
                        return " — ".join(seen[:3]), "X11 (xprop)"
            except Exception:
                pass

        is_wayland = (
            os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
            or bool(os.environ.get("WAYLAND_DISPLAY"))
        )
        if is_wayland:
            return None, "Wayland: install `kdotool` (KDE) for native window detection"
        return None, "Install `xdotool` or `xprop` for active window detection"

    if sys.platform.startswith("win"):
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if hwnd:
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                proc_name = ""
                if pid.value and psutil is not None:
                    try:
                        proc_name = psutil.Process(pid.value).name()
                    except Exception:
                        pass
                length = user32.GetWindowTextLengthW(hwnd)
                title = ""
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value.strip()
                comb = " — ".join(p for p in (proc_name, title) if p)
                if comb:
                    return comb, "Windows (Win32)"
        except Exception:
            pass
        return None, "Windows active window detection unavailable"

    return None, "App-Aware unsupported on this OS"


# ---------------------------------------------------------------------------
# Native KDE Plasma Wayland KWin Scripting D-Bus Bridge (no kdotool needed)
# ---------------------------------------------------------------------------

_KWIN_DBUS_IFACE = "org.vortexmono.AppAware"
_KWIN_DBUS_PATH = "/ActiveWindow"
_KWIN_PLUGIN_PREFIX = "vortexmono_app_aware"


def _build_kwin_active_window_js(service_name: str) -> str:
    """Return lightweight KWin JS script (Plasma 6 + Plasma 5) emitting focus changes via D-Bus."""
    return f"""(function() {{
    var service = {json.dumps(service_name)};
    var path = {json.dumps(_KWIN_DBUS_PATH)};
    var iface = {json.dumps(_KWIN_DBUS_IFACE)};

    function emitWindow(win) {{
        if (!win) {{
            callDBus(service, path, iface, "WindowChanged", "", "");
            return;
        }}
        var cls = "";
        var cap = "";
        try {{ cls = String(win.resourceClass || win.resourceName || ""); }} catch (e) {{}}
        try {{ cap = String(win.caption || ""); }} catch (e) {{}}
        callDBus(service, path, iface, "WindowChanged", cls, cap);
    }}

    if (typeof workspace.windowActivated !== "undefined") {{
        // KDE Plasma 6 KWin Scripting API
        workspace.windowActivated.connect(emitWindow);
        try {{ emitWindow(workspace.activeWindow); }} catch (e) {{}}
    }} else if (typeof workspace.clientActivated !== "undefined") {{
        // KDE Plasma 5 KWin Scripting API
        workspace.clientActivated.connect(emitWindow);
        try {{ emitWindow(workspace.activeClient); }} catch (e) {{}}
    }}
}})();
"""


class _KWinActiveWindowBridge:
    """Loads a temporary KWin script over D-Bus and receives focus events in-process.

    Uses PySide6.QtDBus (already bundled with the GUI) on a dedicated QThread so
    focus changes arrive instantaneously with zero polling and no `kdotool` dependency.
    Cleanly unloads the KWin script and deletes the temporary JS file on stop().
    """

    def __init__(self, on_window_changed: Callable[[str, str], None]) -> None:
        self._on_window_changed = on_window_changed
        self._service_name = f"org.vortexmono.AppAware_{os.getpid()}_{id(self) & 0xFFFF:x}"
        self._plugin_name = f"{_KWIN_PLUGIN_PREFIX}_{os.getpid()}"
        self._conn_name = f"vortexmono_kwin_{os.getpid()}_{id(self) & 0xFFFF:x}"
        self._script_path: str | None = None
        self._qthread: Any = None
        self._ready_event = threading.Event()
        self._started_ok = False
        self._error = ""

    @property
    def active(self) -> bool:
        return self._started_ok and self._qthread is not None

    @property
    def error(self) -> str:
        return self._error

    def start(self, timeout: float = 2.0) -> bool:
        if not sys.platform.startswith("linux"):
            self._error = "Linux-only"
            return False
        if self._qthread is not None:
            return self._started_ok

        try:
            from PySide6.QtCore import ClassInfo, QObject, QThread, Slot
            from PySide6.QtDBus import QDBusAbstractAdaptor, QDBusConnection, QDBusMessage
        except Exception as exc:
            self._error = f"PySide6.QtDBus unavailable: {exc}"
            return False

        self._ready_event.clear()
        self._started_ok = False
        self._error = ""

        on_cb = self._on_window_changed
        bridge = self

        @ClassInfo({"D-Bus Interface": _KWIN_DBUS_IFACE})
        class _Adaptor(QDBusAbstractAdaptor):
            @Slot(str, str)
            def WindowChanged(self, resource_class: str, caption: str) -> None:
                try:
                    on_cb(str(resource_class or ""), str(caption or ""))
                except Exception:
                    pass

        class _WorkerThread(QThread):
            def run(self) -> None:
                conn = QDBusConnection.connectToBus(
                    QDBusConnection.BusType.SessionBus,
                    bridge._conn_name,
                )
                receiver: QObject | None = None
                adaptor: Any = None
                loaded = False

                try:
                    if not conn.isConnected():
                        bridge._error = "Session D-Bus not connected"
                        bridge._ready_event.set()
                        return

                    # Check if KWin is running on this session bus
                    probe_msg = QDBusMessage.createMethodCall(
                        "org.kde.KWin",
                        "/Scripting",
                        "org.kde.kwin.Scripting",
                        "isScriptLoaded",
                    )
                    probe_msg.setArguments([bridge._plugin_name])
                    probe_reply = conn.call(probe_msg)
                    if probe_reply.type() == QDBusMessage.MessageType.ErrorMessage:
                        bridge._error = probe_reply.errorMessage() or "org.kde.KWin /Scripting unavailable"
                        bridge._ready_event.set()
                        return

                    # Register our D-Bus receiver object BEFORE starting KWin script
                    receiver = QObject()
                    adaptor = _Adaptor(receiver)
                    if not conn.registerService(bridge._service_name):
                        bridge._error = f"Failed to register D-Bus service {bridge._service_name}"
                        bridge._ready_event.set()
                        return
                    if not conn.registerObject(
                        _KWIN_DBUS_PATH,
                        receiver,
                        QDBusConnection.RegisterOption.ExportAdaptors,
                    ):
                        bridge._error = f"Failed to export D-Bus object {_KWIN_DBUS_PATH}"
                        bridge._ready_event.set()
                        return

                    # Unload any stale script with the same plugin name
                    unload_msg = QDBusMessage.createMethodCall(
                        "org.kde.KWin",
                        "/Scripting",
                        "org.kde.kwin.Scripting",
                        "unloadScript",
                    )
                    unload_msg.setArguments([bridge._plugin_name])
                    conn.call(unload_msg)

                    # Write lightweight temporary KWin JS script
                    fd, tmp_path = tempfile.mkstemp(
                        prefix="vortexmono_kwin_", suffix=".js"
                    )
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(_build_kwin_active_window_js(bridge._service_name))
                    try:
                        os.chmod(tmp_path, 0o644)
                    except OSError:
                        pass
                    bridge._script_path = tmp_path

                    # Load script into KWin
                    load_msg = QDBusMessage.createMethodCall(
                        "org.kde.KWin",
                        "/Scripting",
                        "org.kde.kwin.Scripting",
                        "loadScript",
                    )
                    load_msg.setArguments([tmp_path, bridge._plugin_name])
                    load_reply = conn.call(load_msg)
                    if (
                        load_reply.type() == QDBusMessage.MessageType.ErrorMessage
                        or not load_reply.arguments()
                    ):
                        bridge._error = (
                            load_reply.errorMessage() or "KWin Scripting.loadScript failed"
                        )
                        bridge._ready_event.set()
                        return

                    script_id = int(load_reply.arguments()[0])
                    if script_id < 0:
                        bridge._error = f"KWin loadScript returned {script_id}"
                        bridge._ready_event.set()
                        return
                    loaded = True

                    # Run script: Plasma 6 uses /Scripting/Script<id>, Plasma 5 uses /<id>
                    ran = False
                    for obj_path in (f"/Scripting/Script{script_id}", f"/{script_id}"):
                        run_msg = QDBusMessage.createMethodCall(
                            "org.kde.KWin",
                            obj_path,
                            "org.kde.kwin.Script",
                            "run",
                        )
                        run_reply = conn.call(run_msg)
                        if run_reply.type() != QDBusMessage.MessageType.ErrorMessage:
                            ran = True
                            break

                    if not ran:
                        bridge._error = "KWin Script.run failed"
                        bridge._ready_event.set()
                        return

                    bridge._started_ok = True
                    bridge._ready_event.set()
                    # Process incoming WindowChanged D-Bus calls until quit() is requested
                    self.exec()
                except Exception as exc:
                    bridge._error = str(exc)
                    bridge._ready_event.set()
                finally:
                    if loaded and conn.isConnected():
                        try:
                            u_msg = QDBusMessage.createMethodCall(
                                "org.kde.KWin",
                                "/Scripting",
                                "org.kde.kwin.Scripting",
                                "unloadScript",
                            )
                            u_msg.setArguments([bridge._plugin_name])
                            conn.call(u_msg)
                        except Exception:
                            pass
                    try:
                        conn.unregisterObject(_KWIN_DBUS_PATH)
                        conn.unregisterService(bridge._service_name)
                    except Exception:
                        pass
                    try:
                        QDBusConnection.disconnectFromBus(bridge._conn_name)
                    except Exception:
                        pass
                    # Keep adaptor referenced until after unregister
                    _ = adaptor
                    if bridge._script_path:
                        try:
                            os.unlink(bridge._script_path)
                        except OSError:
                            pass
                        bridge._script_path = None

        qt_thread = _WorkerThread()
        self._qthread = qt_thread
        qt_thread.start()
        self._ready_event.wait(timeout)
        if not self._started_ok:
            self.stop()
            return False
        return True

    def stop(self) -> None:
        qt_thread = self._qthread
        self._qthread = None
        self._started_ok = False
        if qt_thread is not None:
            try:
                qt_thread.quit()
                qt_thread.wait(1200)
            except Exception:
                pass
        if self._script_path:
            try:
                os.unlink(self._script_path)
            except OSError:
                pass
            self._script_path = None


class AppAwareWatcher:
    OWNER = "app_aware"

    def __init__(
        self,
        rules: list[dict[str, Any]] | None = None,
        on_rule_change: AppRuleCallback | None = None,
        on_status: OverlayStatusCallback | None = None,
    ) -> None:
        self._rules: list[dict[str, Any]] = list(rules or [])
        self._on_rule_change = on_rule_change
        self._on_status = on_status

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._kwin_event = threading.Event()
        self._kwin_window: str = ""
        self._kwin_bridge: _KWinActiveWindowBridge | None = None
        self._thread: threading.Thread | None = None
        self._last_rule_key: tuple[str, str, str] | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    def set_rules(self, rules: list[dict[str, Any]]) -> None:
        with self._lock:
            self._rules = [dict(r) for r in rules]
        self._kwin_event.set()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._kwin_event.clear()
        self._last_rule_key = None
        self._thread = threading.Thread(
            target=self._run, name="VortexAppAware", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        was_matched = self._last_rule_key is not None
        self._stop_event.set()
        self._kwin_event.set()
        if self._kwin_bridge is not None:
            self._kwin_bridge.stop()
            self._kwin_bridge = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._last_rule_key = None
        if was_matched and self._on_rule_change is not None:
            self._on_rule_change(None, "")

    def _on_kwin_window(self, resource_class: str, caption: str) -> None:
        comb = " — ".join(p for p in (resource_class.strip(), caption.strip()) if p)
        with self._lock:
            self._kwin_window = comb
        self._kwin_event.set()

    def _match_rule(self, active_app: str) -> dict[str, Any] | None:
        haystack = active_app.lower()
        with self._lock:
            rules = list(self._rules)
        for rule in rules:
            kw = str(rule.get("keyword", "")).strip().lower()
            if kw and kw in haystack:
                return rule
        return None

    def _process_active_window(self, active_app: str, backend: str, last_status: str) -> str:
        matched = self._match_rule(active_app)
        short_app = active_app if len(active_app) <= 34 else active_app[:31] + "…"
        if matched is not None:
            status = f"{backend} · Matched '{matched['keyword']}' ({short_app})"
            rule_key: tuple[str, str, str] | None = (
                str(matched.get("keyword", "")),
                str(matched.get("target", "")),
                str(matched.get("profile", "")),
            )
        else:
            status = f"{backend} · Focus: {short_app or 'Desktop'}"
            rule_key = None

        if status != last_status:
            last_status = status
            if self._on_status is not None:
                self._on_status(self.OWNER, status)

        if rule_key != self._last_rule_key:
            self._last_rule_key = rule_key
            if self._on_rule_change is not None:
                self._on_rule_change(dict(matched) if matched else None, active_app)
        return last_status

    def _run(self) -> None:
        last_status = ""
        use_kwin = False

        # Prefer native KDE KWin D-Bus scripting bridge on Linux (works on Plasma Wayland without kdotool)
        if sys.platform.startswith("linux"):
            bridge = _KWinActiveWindowBridge(self._on_kwin_window)
            if bridge.start():
                self._kwin_bridge = bridge
                use_kwin = True
                last_status = "KDE Wayland (KWin D-Bus) · Listening"
                if self._on_status is not None:
                    self._on_status(self.OWNER, last_status)

        try:
            while not self._stop_event.is_set():
                if use_kwin:
                    self._kwin_event.wait(0.5)
                    self._kwin_event.clear()
                    if self._stop_event.is_set():
                        break
                    with self._lock:
                        cur_win = self._kwin_window
                    if cur_win or self._last_rule_key is not None:
                        last_status = self._process_active_window(
                            cur_win, "KDE Wayland (KWin D-Bus)", last_status
                        )
                    continue

                active_app, backend = read_active_window()
                if active_app is None:
                    status = backend
                    if status != last_status:
                        last_status = status
                        if self._on_status is not None:
                            self._on_status(self.OWNER, status)
                    self._stop_event.wait(1.5)
                    continue

                last_status = self._process_active_window(active_app, backend, last_status)
                self._stop_event.wait(0.75)
        finally:
            if self._kwin_bridge is not None:
                self._kwin_bridge.stop()
                self._kwin_bridge = None


# ---------------------------------------------------------------------------
# Unified Smart Utilities Coordinator
# ---------------------------------------------------------------------------

class SmartOverlayManager:
    """Manages all Smart Utilities overlays cleanly with strict priority ordering."""

    def __init__(
        self,
        controller: VortexController,
        on_frame: OverlayFrameCallback | None = None,
        on_restore: Callable[[], None] | None = None,
        on_status: OverlayStatusCallback | None = None,
        on_app_rule: AppRuleCallback | None = None,
    ) -> None:
        self.volume = VolumeOsdWatcher(controller, on_frame, on_restore, on_status)
        self.brightness = BrightnessOsdWatcher(controller, on_frame, on_restore, on_status)
        self.notif = NotificationFlasher(controller, on_frame, on_restore, on_status)
        self.battery = BatteryAlertWatcher(controller, 15, on_frame, on_restore, on_status)
        self.mic_mute = MicMuteWatcher(controller, on_frame, on_restore, on_status)
        self.auto_dim = AutoDimWatcher(controller, 5, on_frame, on_restore, on_status)
        self.app_aware = AppAwareWatcher([], on_app_rule, on_status)

    def set_volume_osd(self, enabled: bool) -> None:
        if enabled:
            self.volume.start()
        else:
            self.volume.stop()

    def set_brightness_osd(self, enabled: bool) -> None:
        if enabled:
            self.brightness.start()
        else:
            self.brightness.stop()

    def set_notif_flash(self, enabled: bool) -> None:
        if enabled:
            self.notif.start()
        else:
            self.notif.stop()

    def set_battery_alert(self, enabled: bool, low_threshold: int = 15) -> None:
        self.battery.set_low_threshold(low_threshold)
        if enabled:
            self.battery.start()
        else:
            self.battery.stop()

    def set_low_battery_threshold(self, pct: int) -> None:
        self.battery.set_low_threshold(pct)

    def set_mic_mute_flash(self, enabled: bool) -> None:
        if enabled:
            self.mic_mute.start()
        else:
            self.mic_mute.stop()

    def set_auto_dim(self, enabled: bool, timeout_minutes: int = 5) -> None:
        self.auto_dim.set_timeout_minutes(timeout_minutes)
        if enabled:
            self.auto_dim.start()
        else:
            self.auto_dim.stop()

    def pause_auto_dim(self) -> None:
        """Suppress Auto-Dim on USB disconnect/reconnect without writing HID restore packets."""
        self.auto_dim.stop(restore=False)
        self.auto_dim.reset_activity()

    def pause_all_for_disconnect(self) -> list[str]:
        """Stop all background HID overlay writers/readers cleanly on USB unplug."""
        paused: list[str] = []
        if self.volume.is_running:
            self.volume.stop()
            paused.append("volume_osd")
        if self.brightness.is_running:
            self.brightness.stop()
            paused.append("brightness_osd")
        if self.notif.is_running:
            self.notif.stop()
            paused.append("notif_flash")
        if self.battery.is_running:
            self.battery.stop()
            paused.append("battery_alert")
        if self.mic_mute.is_running:
            self.mic_mute.stop()
            paused.append("mic_mute")
        if self.auto_dim.is_running or self.auto_dim.is_dimmed:
            self.auto_dim.stop(restore=False)
            self.auto_dim.reset_activity()
            paused.append("auto_dim")
        else:
            self.auto_dim.reset_activity()
        if self.app_aware.is_running:
            self.app_aware.stop()
            paused.append("app_aware")
        return paused

    def set_idle_minutes(self, minutes: int) -> None:
        self.auto_dim.set_timeout_minutes(minutes)

    def set_app_aware(self, enabled: bool, rules: list[dict[str, Any]] | None = None) -> None:
        if rules is not None:
            self.app_aware.set_rules(rules)
        if enabled:
            self.app_aware.start()
        else:
            self.app_aware.stop()

    def set_app_rules(self, rules: list[dict[str, Any]]) -> None:
        self.app_aware.set_rules(rules)

    def test_notification_flash(self) -> None:
        self.notif.trigger_flash("Test Notification Flash")

    def stop_all(self) -> None:
        self.volume.stop()
        self.brightness.stop()
        self.notif.stop()
        self.battery.stop()
        self.mic_mute.stop()
        self.auto_dim.stop()
        self.app_aware.stop()
