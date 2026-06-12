from __future__ import annotations

"""
ACK05 Shortcut Remote monitor — macOS host script (uses python-hid / hidapi).

Run: python3 ack05_monitor.py
     .venv/bin/python3 ack05_monitor.py

VID 0x28BD / PID 0x0202  "Hanvon Ugee Shortcut Remote"
"""

import signal
import sys
import threading
import time
from datetime import datetime
from typing import Optional

import hid

# ── Device constants ─────────────────────────────────────────────────────────
VID: int = 0x28BD
PID: int = 0x0202
VENDOR_USAGE_PAGE: int = 0xFF0A   # interface 2 — shortcut keys + dial

READ_TIMEOUT_MS: int = 100        # milliseconds
READ_SIZE: int = 64               # max HID packet size


# ── Report decoders ──────────────────────────────────────────────────────────

def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def decode_vendor(data: list[int]) -> Optional[str]:
    """Decode a report from the vendor (0xFF0A) interface.

    Known report IDs for XP-Pen ACK05:
      0x02  shortcut key event  — data[1] = key index (1–10), data[2] = 1/0 press/release
      0x08  dial/wheel event    — data[1] = delta as signed byte (positive=CW, negative=CCW)

    Returns a human-readable string or None if the packet is idle (all zeros).
    """
    if not data or all(b == 0 for b in data):
        return None   # idle / keepalive — suppress

    report_id = data[0]

    if report_id == 0x02:
        if len(data) < 3:
            return f"KEY  (short packet)  raw: {data}"
        key_idx = data[1]
        pressed = data[2] != 0
        if key_idx == 0:
            return None   # key release padding — suppress
        action = "pressed " if pressed else "released"
        return f"KEY  #{key_idx:<2}  {action}"

    if report_id == 0x08:
        if len(data) < 2:
            return f"DIAL (short packet)  raw: {data}"
        # delta is a signed byte — 0x01..0x7F = CW, 0x80..0xFF = CCW
        raw_delta = data[1]
        delta = raw_delta if raw_delta < 128 else raw_delta - 256
        if delta == 0:
            return None   # zero delta — suppress noise
        direction = "clockwise     " if delta > 0 else "counter-clock "
        return f"DIAL  {direction}  Δ{delta:+d}"

    # Unknown report — dump raw hex so the user can map new events
    hex_str = " ".join(f"{b:02x}" for b in data[:16])
    return f"RAW  id=0x{report_id:02x}  {hex_str}"


def decode_mouse(data: list[int]) -> Optional[str]:
    """Decode standard mouse/pointer reports (usage_page=1, usage=2).

    Byte layout (5-byte boot mouse report):
      [0] buttons bitmask
      [1] x-delta
      [2] y-delta
      [3] wheel (signed)
      [4] pan (signed)
    """
    if not data or all(b == 0 for b in data):
        return None

    buttons = data[0] if len(data) > 0 else 0
    wheel   = data[3] if len(data) > 3 else 0
    if wheel >= 128:
        wheel -= 256

    parts: list[str] = []
    if buttons:
        parts.append(f"buttons=0x{buttons:02x}")
    if wheel:
        parts.append(f"wheel={wheel:+d}")
    if not parts:
        return None

    return f"MOUSE  {' '.join(parts)}"


def decode_keyboard(data: list[int]) -> Optional[str]:
    """Decode standard keyboard (boot) reports (usage_page=1, usage=6).

    Byte layout: [0]=modifiers [1]=reserved [2..7]=keycodes
    """
    if not data or all(b == 0 for b in data):
        return None

    mods     = data[0] if len(data) > 0 else 0
    keycodes = [b for b in data[2:8] if b != 0] if len(data) >= 8 else []

    parts: list[str] = []
    if mods:
        parts.append(f"mod=0x{mods:02x}")
    if keycodes:
        parts.append(f"keys={keycodes}")
    if not parts:
        return None

    return f"KBD   {' '.join(parts)}"


# ── Interface reader thread ───────────────────────────────────────────────────

def interface_reader(
    device_info: dict,
    stop_event: threading.Event,
    label: str,
    decoder,
) -> None:
    """Open one HID interface and print decoded events until stop_event is set."""
    path = device_info["path"]
    try:
        dev = hid.Device(path=path)
    except (OSError, hid.HIDException) as exc:
        print(f"[{_ts()}]  {label}  cannot open: {exc}")
        return

    dev.nonblocking = True
    print(f"[{_ts()}]  {label}  opened  (usage_page=0x{device_info['usage_page']:04x}  usage=0x{device_info['usage']:02x})")

    try:
        while not stop_event.is_set():
            try:
                data = dev.read(READ_SIZE, timeout=READ_TIMEOUT_MS)
            except (OSError, hid.HIDException) as exc:
                print(f"[{_ts()}]  {label}  read error: {exc}")
                break

            if not data:
                continue

            msg = decoder(list(data))
            if msg is not None:
                raw_hex = " ".join(f"{b:02x}" for b in data[:8])
                print(f"[{_ts()}]  {label}  {msg}   (raw: {raw_hex})")
    finally:
        try:
            dev.close()
        except Exception:
            pass


# ── Main ──────────────────────────────────────────────────────────────────────

def _choose_decoder(info: dict):
    up = info["usage_page"]
    usage = info["usage"]
    if up == VENDOR_USAGE_PAGE:
        return decode_vendor
    if up == 1 and usage == 2:
        return decode_mouse
    if up == 1 and usage == 6:
        return decode_keyboard
    # Fallback: raw hex dump
    return lambda data: (
        None if all(b == 0 for b in data)
        else "RAW  " + " ".join(f"{b:02x}" for b in data[:16])
    )


def main() -> None:
    devices = hid.enumerate(VID, PID)
    if not devices:
        print(f"Device not found (VID=0x{VID:04X} PID=0x{PID:04X}). Is the receiver plugged in?")
        sys.exit(1)

    print(f"Found {len(devices)} HID interface(s) for XP-Pen ACK05\n")

    stop_event = threading.Event()

    def _sigint(sig, frame):
        print("\nStopping…")
        stop_event.set()

    signal.signal(signal.SIGINT, _sigint)

    threads: list[threading.Thread] = []
    for i, info in enumerate(devices):
        label = f"iface{i}[up=0x{info['usage_page']:04x}]"
        decoder = _choose_decoder(info)
        t = threading.Thread(
            target=interface_reader,
            args=(info, stop_event, label, decoder),
            daemon=True,
        )
        t.start()
        threads.append(t)
        time.sleep(0.05)   # stagger opens slightly to avoid device contention

    # Wait until Ctrl-C
    try:
        while not stop_event.is_set():
            time.sleep(0.1)
    except KeyboardInterrupt:
        stop_event.set()

    for t in threads:
        t.join(timeout=1.0)


if __name__ == "__main__":
    main()
