#!/usr/bin/env python3
"""CLI backlight controller for VortexSeries Mono 75 v1 (VID 0x1a2c, PID 0x6380)."""

from __future__ import annotations

import argparse
import sys

from vortex_driver import (
    DEFAULT_INTERFACE,
    MAX_BRIGHTNESS,
    MAX_MODE,
    MAX_SPEED,
    MIN_BRIGHTNESS,
    MIN_MODE,
    MIN_SPEED,
    PID,
    REPORT_ID,
    TARGET_USAGE_PAGE,
    VID,
    VortexController,
    VortexDeviceError,
    build_music_report,
    build_report,
    decode_path,
    enumerate_hidraw,
    format_hex,
    import_hid,
)


def parse_int(value: str) -> int:
    """Parse decimal or 0x-prefixed hex integer."""
    return int(value, 0)


def list_all_devices(backend: str) -> None:
    if sys.platform.startswith("linux") and backend in ("auto", "hidraw"):
        raw_devs = enumerate_hidraw()
        print(f"[hidraw] Found {len(raw_devs)} endpoint(s) for {VID:04x}:{PID:04x}:")
        for idx, dev in enumerate(raw_devs):
            perm = "rw" if dev["accessible"] else "NO ACCESS (check 99-vortex-mono75.rules)"
            print(
                f"  [{idx}] iface={dev['interface_number']} path={dev['path']} "
                f"perm={perm} product={dev['product_string']!r}"
            )

    if backend in ("auto", "hidapi"):
        try:
            hid_mod = import_hid()
        except VortexDeviceError as exc:
            if backend == "hidapi":
                print(f"Error: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
            return
        devices = list(hid_mod.enumerate(VID, PID))
        print(f"[hidapi] Found {len(devices)} endpoint(s) for {VID:04x}:{PID:04x}:")
        for idx, dev in enumerate(devices):
            iface = dev.get("interface_number", -1)
            up = dev.get("usage_page", 0)
            usage = dev.get("usage", 0)
            prod = dev.get("product_string") or ""
            path = decode_path(dev.get("path", b""))
            tag = " [target]" if up == TARGET_USAGE_PAGE else (" [vendor]" if up >= 0xFF00 else "")
            print(
                f"  [{idx}] iface={iface} usage_page=0x{up:04x}{tag} "
                f"usage=0x{usage:04x} product={prod!r} path={path}"
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Control backlight on VortexSeries Mono 75 v1 (1a2c:6380).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--mode",
        type=parse_int,
        default=0,
        help="Backlight mode ID (decimal or hex, e.g. 0, 2, 0x13; range 0x00..0x13).",
    )
    parser.add_argument(
        "--brightness",
        type=int,
        default=4,
        choices=range(MIN_BRIGHTNESS, MAX_BRIGHTNESS + 1),
        help="Brightness level (0=off, 1..4=min..max).",
    )
    parser.add_argument(
        "--speed",
        type=int,
        default=2,
        choices=range(MIN_SPEED, MAX_SPEED + 1),
        help="Animation speed level (0..4, default 2).",
    )
    parser.add_argument(
        "--off",
        action="store_true",
        help="Turn backlight off (shortcut for --mode 0 --brightness 0).",
    )
    parser.add_argument(
        "--music-level",
        type=int,
        default=None,
        help="Send a single Music Rhythm amplitude packet (0..126, quantized even) instead of standard mode.",
    )
    parser.add_argument(
        "--music-mode",
        type=int,
        choices=(1, 2),
        default=1,
        help="Music Rhythm firmware submode for --music-level (1=Uniform pulse, 2=Equalizer bars).",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "hidraw", "hidapi"),
        default="auto",
        help="Transport backend ('auto' uses native hidraw on Linux and hidapi on Windows/macOS).",
    )
    parser.add_argument(
        "--interface",
        type=int,
        default=DEFAULT_INTERFACE,
        help="USB HID interface number (wIndex).",
    )
    parser.add_argument(
        "--usage-page",
        type=parse_int,
        default=None,
        help="Optional HID usage page filter for hidapi (hex or decimal, target is 0xff01).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all detected HID endpoints for 1a2c:6380 and exit.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and print the 64-byte Feature Report without opening the HID device.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print detailed report bytes and target HID endpoint info.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list:
        list_all_devices(args.backend)
        return 0

    if args.music_level is not None:
        payload = build_music_report(args.music_level, submode=args.music_mode)
        if args.dry_run or args.verbose:
            print(
                f"Music Feature Report (wValue=0x03{REPORT_ID:02x}, wIndex={args.interface}, "
                f"len={len(payload)}): music_mode={args.music_mode}, level=0x{payload[6]:02x} ({payload[6]})"
            )
            print(f"Payload: {format_hex(payload)}")
        if args.dry_run:
            return 0
        controller = VortexController(
            backend=args.backend,
            interface=args.interface,
            usage_page=args.usage_page,
        )
        try:
            endpoint = controller.send_raw_report(payload)
        except VortexDeviceError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if args.verbose:
            print(f"Sent {len(payload)} bytes via {endpoint}")
        else:
            print(f"OK: Sent Music mode {args.music_mode} level 0x{payload[6]:02x} ({payload[6]}).")
        return 0

    mode = 0 if args.off else args.mode
    brightness = 0 if args.off else args.brightness
    speed = args.speed

    if not (MIN_MODE <= mode <= MAX_MODE):
        print(
            f"Warning: mode 0x{mode:02x} ({mode}) is outside observed range "
            f"0x{MIN_MODE:02x}..0x{MAX_MODE:02x}; sending anyway.",
            file=sys.stderr,
        )

    payload = build_report(mode=mode, brightness=brightness, speed=speed)

    if args.dry_run or args.verbose:
        print(
            f"Feature Report (wValue=0x03{REPORT_ID:02x}, wIndex={args.interface}, "
            f"len={len(payload)}): mode=0x{mode:02x} ({mode}), "
            f"brightness={brightness}, speed={speed}"
        )
        print(f"Payload: {format_hex(payload)}")

    if args.dry_run:
        return 0

    controller = VortexController(
        backend=args.backend,
        interface=args.interface,
        usage_page=args.usage_page,
    )
    try:
        _, endpoint = controller.apply(mode=mode, brightness=brightness, speed=speed)
    except VortexDeviceError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.verbose:
        print(f"Sent {len(payload)} bytes via {endpoint}")
    else:
        state = (
            "OFF"
            if brightness == 0
            else f"mode=0x{mode:02x} ({mode}), brightness={brightness}, speed={speed}"
        )
        print(f"OK: Applied backlight setting ({state}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
