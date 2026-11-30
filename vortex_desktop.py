#!/usr/bin/env python3
"""Desktop integration helpers for VortexSeries Mono 75 v1 Control Center.

Provides:
  - Bundled SVG icon resolution (vortex-mono75.svg)
  - Cross-platform Auto-Start management:
      * Linux:   ~/.config/autostart/vortex-mono75.desktop (--minimized)
      * Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run (--minimized)
  - Linux Application Launcher installation:
      * ~/.local/share/applications/vortex-mono75.desktop
      * ~/.local/share/icons/hicolor/scalable/apps/vortex-mono75.svg
  - Single-instance IPC guard via QLocalServer / QLocalSocket
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

APP_DESKTOP_ID = "vortex-mono75"
APP_DISPLAY_NAME = "VortexSeries Mono 75 v1"
APP_COMMENT = "Control Center for VortexSeries Mono 75 v1 mechanical keyboard"
SINGLE_INSTANCE_KEY = "vortex_mono75_control_center_ipc_v1"
WINDOWS_RUN_VALUE_NAME = "VortexMono75ControlCenter"


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_svg_icon_path() -> Path:
    filename = f"{APP_DESKTOP_ID}.svg"
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / filename)
    candidates.append(project_root() / filename)
    if sys.platform.startswith("linux"):
        candidates.append(Path("/usr/share/icons/hicolor/scalable/apps") / filename)
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def build_exec_command(minimized: bool = False) -> list[str]:
    """Return the exact command list to launch the GUI (supports frozen or script execution)."""
    if getattr(sys, "frozen", False):
        sys_bin = Path("/usr/bin/mono75-control")
        exe_real = Path(sys.executable).resolve()
        if sys.platform.startswith("linux") and sys_bin.exists() and sys_bin.resolve() == exe_real:
            cmd = [str(sys_bin)]
        else:
            cmd = [str(exe_real)]
    else:
        gui_script = project_root() / "vortex_gui.py"
        cmd = [str(Path(sys.executable).resolve()), str(gui_script)]
    if minimized:
        cmd.append("--minimized")
    return cmd


def _format_desktop_exec(cmd: list[str]) -> str:
    return " ".join(shlex.quote(part) for part in cmd)


def render_desktop_entry(
    minimized: bool = False,
    icon_value: str | None = None,
    autostart: bool = False,
) -> str:
    """Render a freedesktop.org .desktop file for either launcher or autostart."""
    icon = icon_value or APP_DESKTOP_ID
    exec_line = _format_desktop_exec(build_exec_command(minimized=minimized))
    work_dir = str(project_root())

    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        f"Name={APP_DISPLAY_NAME}",
        "GenericName=Keyboard Control Center",
        f"Comment={APP_COMMENT}",
        f"Exec={exec_line}",
        f"Path={work_dir}",
        f"Icon={icon}",
        "Terminal=false",
        "Categories=Utility;HardwareSettings;Settings;",
        "Keywords=keyboard;vortex;mono75;backlight;hid;macros;keybinds;",
        f"StartupWMClass={APP_DESKTOP_ID}",
        "StartupNotify=false",
    ]
    if autostart:
        lines.append("X-GNOME-Autostart-enabled=true")
        lines.append("X-KDE-autostart-after=panel")
    return "\n".join(lines) + "\n"


def get_linux_autostart_path() -> Path:
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return xdg_cfg / "autostart" / f"{APP_DESKTOP_ID}.desktop"


def get_linux_applications_path() -> Path:
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return xdg_data / "applications" / f"{APP_DESKTOP_ID}.desktop"


def get_linux_icon_install_path() -> Path:
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return xdg_data / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_DESKTOP_ID}.svg"


def is_linux_launcher_installed() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    return (
        get_linux_applications_path().is_file()
        or Path(f"/usr/share/applications/{APP_DESKTOP_ID}.desktop").is_file()
    )


def install_linux_desktop_launcher() -> tuple[bool, str]:
    """Install the .desktop launcher and SVG icon into ~/.local/share/ for KDE/GNOME."""
    if not sys.platform.startswith("linux"):
        return False, "Desktop launcher installation is only needed on Linux."

    try:
        src_svg = get_svg_icon_path()
        dst_svg = get_linux_icon_install_path()
        if src_svg.is_file():
            dst_svg.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_svg, dst_svg)
            icon_val = APP_DESKTOP_ID
        else:
            icon_val = "input-keyboard"

        dst_desktop = get_linux_applications_path()
        dst_desktop.parent.mkdir(parents=True, exist_ok=True)
        dst_desktop.write_text(
            render_desktop_entry(minimized=False, icon_value=icon_val, autostart=False),
            encoding="utf-8",
        )
        try:
            dst_desktop.chmod(0o755)
        except OSError:
            pass

        # Best-effort cache refresh so KDE Plasma picks up the icon immediately
        for cmd in (
            ["update-desktop-database", str(dst_desktop.parent)],
            ["gtk-update-icon-cache", "-f", "-t", str(dst_svg.parents[2])],
        ):
            if shutil.which(cmd[0]):
                try:
                    subprocess.run(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                        check=False,
                    )
                except Exception:
                    pass

        return True, f"Installed launcher to {dst_desktop}"
    except OSError as exc:
        return False, f"Failed to install launcher: {exc}"


def is_autostart_enabled() -> bool:
    """Check whether login auto-start is currently enabled on Linux or Windows."""
    if sys.platform.startswith("linux"):
        return get_linux_autostart_path().is_file()

    if sys.platform.startswith("win"):
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_READ,
            ) as key:
                winreg.QueryValueEx(key, WINDOWS_RUN_VALUE_NAME)
                return True
        except OSError:
            return False

    return False


def set_autostart_enabled(enabled: bool) -> tuple[bool, str]:
    """Enable or disable automatic launch on login (--minimized)."""
    if sys.platform.startswith("linux"):
        autostart_path = get_linux_autostart_path()
        try:
            if enabled:
                autostart_path.parent.mkdir(parents=True, exist_ok=True)
                # Ensure icon is available if already installed; otherwise point directly to SVG
                dst_svg = get_linux_icon_install_path()
                src_svg = get_svg_icon_path()
                icon_val = APP_DESKTOP_ID if dst_svg.is_file() else (
                    str(src_svg) if src_svg.is_file() else "input-keyboard"
                )
                autostart_path.write_text(
                    render_desktop_entry(minimized=True, icon_value=icon_val, autostart=True),
                    encoding="utf-8",
                )
                return True, f"Auto-start enabled ({autostart_path})"

            if autostart_path.exists():
                autostart_path.unlink()
            return True, "Auto-start disabled"
        except OSError as exc:
            return False, f"Failed to update auto-start: {exc}"

    if sys.platform.startswith("win"):
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                if enabled:
                    cmd_parts = build_exec_command(minimized=True)
                    cmd_str = " ".join(f'"{p}"' if " " in p else p for p in cmd_parts)
                    winreg.SetValueEx(key, WINDOWS_RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd_str)
                    return True, "Auto-start enabled (Windows Run registry)"
                try:
                    winreg.DeleteValue(key, WINDOWS_RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
                return True, "Auto-start disabled"
        except OSError as exc:
            return False, f"Failed to update Windows auto-start: {exc}"

    return False, f"Auto-start is not supported on {sys.platform}"


class SingleInstanceGuard(QObject):
    """Prevents duplicate GUI instances using QLocalServer / QLocalSocket.

    If an existing instance is running (e.g. hidden in the system tray), a new launch
    sends a 'SHOW' message over the local socket and exits cleanly while bringing the
    existing window to the front.
    """

    def __init__(
        self,
        server_name: str = SINGLE_INSTANCE_KEY,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._server_name = server_name
        self._server: QLocalServer | None = None
        self._on_activate: Callable[[], None] | None = None

    def try_activate_existing(self, timeout_ms: int = 350) -> bool:
        """Return True if another instance is already running and was signaled to show."""
        sock = QLocalSocket()
        sock.connectToServer(self._server_name)
        if not sock.waitForConnected(timeout_ms):
            return False
        try:
            sock.write(b"SHOW\n")
            sock.flush()
            sock.waitForBytesWritten(timeout_ms)
        finally:
            sock.disconnectFromServer()
        return True

    def start_server(self, on_activate: Callable[[], None]) -> bool:
        """Start listening for activation signals from secondary launches."""
        self.stop()
        self._on_activate = on_activate
        # Clean up any stale socket left behind by an unclean crash/SIGKILL
        QLocalServer.removeServer(self._server_name)
        server = QLocalServer(self)
        if not server.listen(self._server_name):
            return False
        server.newConnection.connect(self._handle_connection)
        self._server = server
        return True

    def _handle_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            client = self._server.nextPendingConnection()
            if client is None:
                continue
            try:
                client.waitForReadyRead(200)
                data = bytes(client.readAll()).decode("utf-8", errors="ignore").strip().upper()
            except Exception:
                data = "SHOW"
            finally:
                client.disconnectFromServer()
                client.deleteLater()
            if (not data or "SHOW" in data) and self._on_activate is not None:
                self._on_activate()

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            self._server.deleteLater()
            self._server = None
        try:
            QLocalServer.removeServer(self._server_name)
        except Exception:
            pass
