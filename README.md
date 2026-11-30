<h1 align="center">VortexSeries Mono 75 v1 Control Center</h1>

<p align="center">
  <img src="vortex-mono75.svg" width="128" alt="VortexSeries Mono 75 v1 Logo" />
</p>

<p align="center">
  An open-source Linux desktop control utility and HID driver for the <strong>VortexSeries Mono 75 v1</strong> mechanical keyboard (<code>0x1a2c:0x6380</code>), built with Python and PySide6.
</p>

![Home / Key Test](screenshot/home.png)

<details>
<summary>More screenshots (Lighting, Keybinds, Macros, Smart Utilities, Settings)</summary>

<br />

**Lighting & Music Rhythm Visualizer**
![Lighting](screenshot/lighting.png)

**Visual Keybinds & Media Picker**
![Keybinds](screenshot/keybinds.png)

**Onboard Macros**
![Macros](screenshot/macros.png)

**Smart Utilities**
![Smart Utilities](screenshot/utilities.png)

**Settings**
![Settings](screenshot/settings.png)

</details>

## Features

- **Home / Key Test:** Procedural 75% ANSI key matrix with live held/tested highlighting, NKRO simultaneous key and peak counter, switch chatter detection (`< 35ms`), and dynamic key history strip. Reads directly from the Mono 75 v1 Linux `hidraw` nodes so an internal laptop keyboard does not interfere.
- **Lighting & Live Visualizers:** All 19 onboard backlight modes with brightness and speed controls, plus real-time **Music Mode 1** (uniform pulse), **Music Mode 2** (bottom-to-top row meter at 30 FPS), and **System Monitor** (CPU, RAM, Battery, CPU Temp with overheat blink alert, Typing Speed WPM, and Network throughput).
- **Keybinds:** Visual 75% source selector and full target key/media picker with up to 12 onboard remaps, key disable (`0xA5`), and flash upload.
- **Macros:** Onboard macro editor (up to 12 slots, 30 events per slot) with shortcut presets, text-to-macro builder, trigger key assignment, and flash upload.
- **Smart Utilities:** Priority-arbitrated background overlays including Volume OSD, Screen Brightness OSD, Desktop Notification Flash (D-Bus), Charger / Low Battery Alert, Microphone Mute Flash, Auto-Dim Idle (with post-reconnect grace period), and App-Aware Auto-Switch (including native KDE Plasma Wayland KWin scripting support).
- **System Tray, Hotplug & Autostart:** Minimize-to-tray on close, quick tray controls for lighting modes and Smart Utilities, single-instance guard (`QLocalServer`), `--minimized` startup flag, configurable USB reconnect boot grace delay, and login autostart support.
- **CLI Tool:** Scriptable command-line control via `vortex_cli.py`.

## Installation (Pre-built Packages)

Download the latest release package for your distro from the **Releases** page. Pre-built packages automatically install the standalone binary (`/usr/bin/mono75-control`), desktop entry, SVG icon, and `udev` rules (`/etc/udev/rules.d/99-vortex-mono75.rules`).

**Debian / Ubuntu / Linux Mint (`.deb`):**

```bash
sudo apt install ./mono75-v1-linux_*.deb
```

**Fedora / RHEL / openSUSE (`.rpm`):**

```bash
sudo dnf install ./mono75-v1-linux-*.rpm
```

**Arch / CachyOS / Manjaro (`.pkg.tar.zst`):**

```bash
sudo pacman -U ./mono75-v1-linux-*.pkg.tar.zst
```

**Portable Archive (`.tar.gz`):**

```bash
tar -xzf mono75-v1-linux-x86_64.tar.gz
cd mono75-v1-linux
./install.sh
```

**Universal AppImage (`.AppImage`):**

```bash
chmod +x Mono75-v1-Linux-x86_64.AppImage
./Mono75-v1-Linux-x86_64.AppImage
```

> **Note for AppImage users:** Because AppImages do not run root post-install scripts, install [`99-vortex-mono75.rules`](99-vortex-mono75.rules) once so your user can access the keyboard without `sudo`:
>
> ```bash
> sudo cp 99-vortex-mono75.rules /etc/udev/rules.d/
> sudo udevadm control --reload-rules
> sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=input
> ```

After installation, launch **VortexSeries Mono 75 v1** from your application menu or run `mono75-control` (`mono75-control --minimized` to start in the system tray).

## Installation (From Source)

### 1. Install `udev` Rules

Grant non-root access to the keyboard's `hidraw`, `usb`, and `input` devices:

```bash
sudo cp 99-vortex-mono75.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=input
```

Unplug and replug the keyboard once if permissions do not apply immediately.

### 2. Install Python Dependencies

On Arch / CachyOS (using system packages is recommended for KDE Wayland integration):

```bash
sudo pacman -S pyside6 python-psutil python-hidapi
```

Or install via `pip` in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Run the Application

```bash
python3 vortex_gui.py
```

To start hidden in the system tray:

```bash
python3 vortex_gui.py --minimized
```

### 4. Install the Desktop Launcher (KDE / GNOME)

Run the helper script to install the `.desktop` entry and SVG icon into `~/.local/share/`:

```bash
./install_desktop.sh
```

You can also install the launcher and toggle **Start Automatically on Login** directly from the **Settings** tab inside the app.

## Disclaimer

This is an unofficial, independent community project and is not affiliated with, endorsed by, or supported by VortexSeries. All HID protocol details were documented independently from hardware observation. Features that write to the keyboard's onboard flash memory—such as **Key Remapping**, **Macros**, and **Factory Reset**—are used entirely at your own risk.

## Author

Created by [ItzNeyruu](https://github.com/ItzNeyruu).

## License

Licensed under the [MIT License](LICENSE).
