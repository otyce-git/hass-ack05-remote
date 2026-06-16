"""
ACK05 host relay — runs on the USB host (macOS or Proxmox), not in Docker.

Reads HID reports from the XP-Pen ACK05 (VID 0x28BD / PID 0x0202) and
forwards decoded events as JSON lines over a TCP socket so Docker containers
can receive them without needing direct USB/hidraw access.

Usage:
    python3 src/host_relay.py          # listens on 127.0.0.1:6789 by default
    ACK05_RELAY_PORT=6789 python3 src/host_relay.py
    ACK05_RELAY_BIND=0.0.0.0 python3 src/host_relay.py  # allow remote clients

Security:
    Set ACK05_RELAY_SECRET to require clients to authenticate with a shared
    secret. The relay sends a protocol version line on connect, then expects
    the client to send the secret. Without a secret, any client on the network
    can connect and receive/inject events.

Clients (the container's hid_reader.py) connect and receive one JSON line
per event:
    {"protocol":1,"type":"key","index":1,"action":"pressed","ts":1234567890.123}
    {"protocol":1,"type":"key","index":1,"action":"released","ts":1234567890.456}
    {"protocol":1,"type":"dial","delta":1,"ts":1234567890.789}
    {"protocol":1,"type":"dial_press","action":"pressed","ts":1234567890.100}
    {"protocol":1,"type":"dial_press","action":"released","ts":1234567890.200}
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import queue
import signal
import socket
import sys
import threading
import time
from typing import Optional

import hid

logging.basicConfig(
    stream=sys.stderr,
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] host_relay: %(message)s",
)
log = logging.getLogger("host_relay")

VID = 0x28BD
PID = 0x0202
RELAY_PORT = int(os.getenv("ACK05_RELAY_PORT", "6789"))
RELAY_BIND = os.getenv("ACK05_RELAY_BIND", "127.0.0.1")
RELAY_SECRET = os.getenv("ACK05_RELAY_SECRET", "")  # empty = no auth
RECONNECT_DELAY = 3.0
DEVICE_POLL_INTERVAL = 5.0  # seconds between hid.enumerate() calls to check connectivity

# Protocol version — increment when event format changes
PROTOCOL_VERSION = 1

# Platform detection: macOS uses IOKit (vendor-only), Linux uses hidraw (vendor + keyboard fallback)
_IS_LINUX = sys.platform == "linux"

# Report IDs and vendor interface constants
# Source: Linux kernel drivers/hid/bpf/progs/XPPen__ACK05.bpf.c
_REPORT_KBD         = 0x06    # Standard keyboard report: buttons + wheel
_REPORT_VENDOR      = 0x02    # Vendor interface outer report ID

_VENDOR_USAGE_PAGE  = 0xFF0A  # usage_page of the vendor HID interface

# Vendor sub-types (data[1] when report ID is 0x02)
_VENDOR_SUB_RAW       = 0xf0  # Raw button/dial data (enabled by raw mode init)
_VENDOR_SUB_BATTERY   = 0xf2  # Battery: data[2]=level%, data[3]=charging bool
_VENDOR_SUB_RECONNECT = 0xf8  # Device reconnected — must re-send raw mode init

# Magic command to switch device into raw reporting mode (enables dial press)
# Format: report ID 0x02, sub-command 0xb0, param 0x04, rest zeros — padded to 32 bytes
_RAW_MODE_CMD = bytes([0x02, 0xb0, 0x04, 0x00, 0x00] + [0x00] * 27)

# Raw mode report 0x02 / sub 0xf0 layout:
#   data[2]       = buttons 1–8 bitmask (bit 0 = btn 1)
#   data[3] bit 0 = button 9
#   data[3] bit 1 = button 10
#   data[3] bit 2 = dial center press
#   data[7]       = dial delta: 0x01=CW, 0x02=CCW (BPF maps 0x02→0xff=-1)

# Report 0x06 is a standard HID keyboard report:
#   data[0] = 0x06 (report ID)
#   data[1] = modifier bitmask  (0x01=LCtrl, 0x02=LShift, 0x04=LAlt)
#   data[2] = keycode 1 (USB HID keycode, 0x00 = no key)
#   data[3..7] = keycodes 2-6 (additional simultaneous keys)
#
# Mapping sourced directly from XPPen__ACK05.bpf.c comment block:
#   Button 1:  06 01 12 -> LCtrl + o
#   Button 2:  06 01 11 -> LCtrl + n
#   Button 3:  06 00 3e -> F5
#   Button 4:  06 02 00 -> LShift (modifier only)
#   Button 5:  06 01 00 -> LCtrl  (modifier only)
#   Button 6:  06 04 00 -> LAlt   (modifier only)
#   Button 7:  06 01 16 -> LCtrl + s
#   Button 8:  06 01 1d -> LCtrl + z
#   Button 9:  06 00 2c -> Space
#   Button 10: 06 03 1d -> LCtrl + LShift + z
#   Wheel CW:  06 01 57 -> LCtrl + Keypad+
#   Wheel CCW: 06 01 56 -> LCtrl + Keypad-
#
# Key: (modifier_byte, first_nonzero_keycode)
_BUTTON_MAP: dict[tuple[int, int], int] = {
    (0x01, 0x12): 1,
    (0x01, 0x11): 2,
    (0x00, 0x3e): 3,
    (0x02, 0x00): 4,
    (0x01, 0x00): 5,
    (0x04, 0x00): 6,
    (0x01, 0x16): 7,
    (0x01, 0x1d): 8,
    (0x00, 0x2c): 9,
    (0x03, 0x1d): 10,
}
_WHEEL_CW  = (0x01, 0x57)  # LCtrl + Keypad+
_WHEEL_CCW = (0x01, 0x56)  # LCtrl + Keypad-

_event_queue: "queue.Queue[dict]" = queue.Queue(maxsize=1000)
_EVENT_QUEUE_MAXSIZE = 1000
_clients_lock = threading.Lock()
_clients: list[socket.socket] = []


def _make_event(event_type: str, **kwargs) -> dict:
    """Create a protocol-versioned event dict."""
    return {"protocol": PROTOCOL_VERSION, "type": event_type, **kwargs}


def _enqueue_event(event: dict) -> None:
    """Put an event on the queue, dropping if full (non-blocking)."""
    try:
        _event_queue.put_nowait(event)
    except queue.Full:
        log.warning("Event queue full (%d), dropping event: %s",
                     _EVENT_QUEUE_MAXSIZE, event.get("type"))


def _decode_kbd_report(data: list[int], last_pressed: int) -> tuple[Optional[dict], Optional[dict], int]:
    """
    Decode a report 0x06 keyboard report into up to two events.
    Returns (press_event_or_None, release_event_or_None, new_last_pressed).
    """
    modifier = data[1] if len(data) > 1 else 0
    # First non-zero keycode from bytes 2-7
    keycode = next((data[i] for i in range(2, min(8, len(data))) if data[i] != 0), 0)
    ts = time.time()

    if modifier == 0 and keycode == 0:
        # All-zero = release
        if last_pressed:
            return None, _make_event("key", index=last_pressed, action="released", ts=ts), 0
        return None, None, 0

    combo = (modifier, keycode)

    if combo == _WHEEL_CW:
        return _make_event("dial", delta=1, ts=ts), None, last_pressed

    if combo == _WHEEL_CCW:
        return _make_event("dial", delta=-1, ts=ts), None, last_pressed

    btn = _BUTTON_MAP.get(combo)
    if btn is None:
        log.debug("Unknown combo modifier=0x%02x keycode=0x%02x — raw: %s",
                  modifier, keycode, " ".join(f"{b:02x}" for b in data[:8]))
        return None, None, last_pressed

    if btn == last_pressed:
        return None, None, last_pressed  # repeat, already pressed

    # Different button pressed — release previous, press new
    release = None
    if last_pressed:
        release = _make_event("key", index=last_pressed, action="released", ts=ts)
    press = _make_event("key", index=btn, action="pressed", ts=ts)
    return press, release, btn


def _read_interface(path: bytes, stop: threading.Event) -> None:
    """
    Read one HID interface via report 0x06 (keyboard mode).
    
    On macOS: NOT used — the vendor interface (0xFF0A usage_page) is the only
    accessible interface due to IOKit exclusive access claims.
    
    On Linux: Used as fallback when the kernel BPF HID driver (6.3+) intercepts
    the vendor interface and translates events to standard keyboard reports.
    """
    try:
        dev = hid.Device(path=path)
        dev.nonblocking = True
        log.debug("Opened HID path %s (legacy keyboard interface)", path)
    except Exception as exc:
        log.warning("Cannot open HID path %s: %s", path, exc)
        return

    last_pressed: int = 0
    try:
        while not stop.is_set():
            try:
                data = dev.read(64, timeout=100)
            except Exception as exc:
                log.error("Fatal read error in keyboard interface: %s", exc)
                break  # Let supervisor detect dead thread and respawn
            if not data or all(b == 0 for b in data):
                continue

            report_id = data[0]

            if report_id == _REPORT_KBD and len(data) >= 3:
                press_ev, rel_ev, last_pressed = _decode_kbd_report(data, last_pressed)
                # Emit release before press so consumers see correct ordering
                if rel_ev:
                    _enqueue_event(rel_ev)
                if press_ev:
                    _enqueue_event(press_ev)

            else:
                log.debug("Unhandled report 0x%02x: %s",
                          report_id, " ".join(f"{b:02x}" for b in data[:8]))
    finally:
        try:
            dev.close()
        except Exception:
            pass


def _read_vendor_interface(path: bytes, stop: threading.Event) -> None:
    """
    Vendor interface reader (usage_page 0xFF0A).

    Sends raw-mode init; then decodes ALL input from 0xf0 reports:
      data[2]       = buttons 1-8 bitmask (bit N-1 = button N)
      data[3] bit 0 = button 9
      data[3] bit 1 = button 10
      data[3] bit 2 = dial center press
      data[7]       = dial delta: 0x01 = CW (+1), anything else non-zero = CCW (-1)

    Using the vendor interface for everything avoids the macOS IOKit exclusive-
    access clash on the keyboard/mouse HID interface.
    """
    try:
        dev = hid.Device(path=path)
        dev.nonblocking = True
        log.info("Opened vendor HID path %s", path)
    except Exception as exc:
        log.warning("Cannot open vendor HID path %s: %s", path, exc)
        return

    def _send_init() -> None:
        try:
            dev.write(_RAW_MODE_CMD)
            log.info("Raw mode init sent — full raw decoding active")
        except Exception as exc:
            log.warning("Failed to send raw mode init: %s", exc)

    _send_init()

    # Previous state for edge-detection
    prev_buttons: int = 0  # 10-bit bitmask: bit 0=btn1 … bit 9=btn10
    prev_dial_pressed: bool = False

    def _buttons_from_raw(d2: int, d3: int) -> int:
        """Pack data[2] (bits 0-7) and data[3] bits 0-1 into a 10-bit mask."""
        return (d2 & 0xFF) | ((d3 & 0x03) << 8)

    try:
        while not stop.is_set():
            try:
                data = dev.read(64, timeout=100)
            except Exception as exc:
                log.error("Fatal read error in vendor interface: %s", exc)
                break  # Let supervisor detect dead thread and respawn
            if not data or all(b == 0 for b in data):
                continue
            if len(data) < 8:
                continue
            if data[0] != _REPORT_VENDOR:
                continue

            sub = data[1]
            ts  = time.time()

            if sub == _VENDOR_SUB_RAW:
                # ── Buttons 1-10 ──────────────────────────────────────────────
                cur_buttons = _buttons_from_raw(data[2], data[3])
                changed = cur_buttons ^ prev_buttons
                for bit in range(10):
                    if changed & (1 << bit):
                        btn_idx = bit + 1
                        action  = "pressed" if (cur_buttons & (1 << bit)) else "released"
                        _enqueue_event(_make_event("key", index=btn_idx,
                                                    action=action, ts=ts))
                        log.info("KEY %d %s", btn_idx, action)
                prev_buttons = cur_buttons

                # ── Dial rotation ─────────────────────────────────────────────
                delta_raw = data[7]
                if delta_raw == 0x01:
                    _enqueue_event(_make_event("dial", delta=1, ts=ts))
                    log.info("DIAL clockwise Δ+1")
                elif delta_raw != 0x00:
                    _enqueue_event(_make_event("dial", delta=-1, ts=ts))
                    log.info("DIAL counter-clockwise Δ-1")

                # ── Dial center press ─────────────────────────────────────────
                dial_pressed_now = bool(data[3] & 0x04)
                if dial_pressed_now and not prev_dial_pressed:
                    _enqueue_event(_make_event("dial_press", action="pressed", ts=ts))
                    log.info("DIAL press")
                elif not dial_pressed_now and prev_dial_pressed:
                    _enqueue_event(_make_event("dial_press", action="released", ts=ts))
                    log.info("DIAL release")
                prev_dial_pressed = dial_pressed_now

            elif sub == _VENDOR_SUB_BATTERY:
                level    = data[2] if len(data) > 2 else 0
                charging = bool(data[3]) if len(data) > 3 else False
                log.debug("Battery: %d%% charging=%s", level, charging)

            elif (sub == _VENDOR_SUB_RECONNECT
                  and len(data) >= 4
                  and data[2] == 0x02
                  and data[3] == 0x01):
                log.info("Device reconnected, re-sending raw mode init")
                prev_buttons      = 0
                prev_dial_pressed = False
                _send_init()

            else:
                log.debug("Vendor unhandled sub=0x%02x: %s",
                          sub, " ".join(f"{b:02x}" for b in data[:8]))
    finally:
        try:
            dev.close()
        except Exception:
            pass



def _hid_reader_loop(stop: threading.Event) -> None:
    """Continuously scan for device and spawn per-interface reader threads."""
    while not stop.is_set():
        interfaces = hid.enumerate(VID, PID)
        if not interfaces:
            log.warning("Device not found (VID=%04X PID=%04X). Retrying…", VID, PID)
            time.sleep(RECONNECT_DELAY)
            continue

        log.info("Found %d HID interface(s). Listening for button events.", len(interfaces))
        threads = []
        iface_stop = threading.Event()
        seen_paths: set[bytes] = set()
        for info in interfaces:
            path       = info["path"]
            usage_page = info.get("usage_page", 0)
            usage      = info.get("usage", 0)
            is_vendor  = usage_page == _VENDOR_USAGE_PAGE
            is_keyboard = usage_page == 1 and usage == 6

            # Skip duplicate paths
            if path in seen_paths:
                continue

            # Platform-specific interface selection:
            # - macOS: vendor-only (IOKit holds exclusive access on keyboard/mouse)
            # - Linux: vendor first, keyboard as fallback (BPF driver may consume vendor)
            if _IS_LINUX:
                # On Linux, try vendor interface first; if not available, use keyboard
                # Note: hidapi on Linux may report usage_page=0, so also check for keyboard usage
                if not is_vendor and not is_keyboard:
                    continue
                # Prefer vendor interface; skip keyboard if vendor is available
                if is_keyboard and any(
                    i.get("usage_page") == _VENDOR_USAGE_PAGE
                    for i in interfaces
                    if i["path"] != path
                ):
                    continue
            else:
                # macOS: vendor-only
                if not is_vendor:
                    continue

            seen_paths.add(path)

            if is_vendor:
                log.info("  path=%-30s  usage_page=0x%04x  -> vendor (all events)",
                         path.decode(errors="replace"), usage_page)
                t = threading.Thread(
                    target=_read_vendor_interface,
                    args=(path, iface_stop),
                    daemon=True,
                )
            else:
                log.info("  path=%-30s  usage_page=0x%04x  -> keyboard (fallback)",
                         path.decode(errors="replace"), usage_page)
                t = threading.Thread(
                    target=_read_interface,
                    args=(path, iface_stop),
                    daemon=True,
                )
            t.start()
            threads.append(t)

        # Wait until device disappears, a reader thread dies, or stop requested
        while not stop.is_set():
            if not hid.enumerate(VID, PID):
                log.warning("Device disconnected.")
                break
            if not all(t.is_alive() for t in threads):
                log.warning("Reader thread died — respawning interfaces.")
                break
            time.sleep(DEVICE_POLL_INTERVAL)

        iface_stop.set()
        for t in threads:
            t.join(timeout=2.0)

        if not stop.is_set():
            time.sleep(RECONNECT_DELAY)


def _broadcast_loop(stop: threading.Event) -> None:
    """Pop events from the queue and send to all connected clients."""
    while not stop.is_set():
        try:
            event = _event_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        try:
            line = (json.dumps(event) + "\n").encode()
        except (TypeError, ValueError) as e:
            log.error("Event not JSON-serializable: %s, skipping", e)
            continue

        # Snapshot the client list under the lock so we don't hold it during
        # blocking sendall() calls. A slow/stalled client can no longer freeze
        # the accept loop or delay delivery to other clients.
        with _clients_lock:
            clients_snapshot = list(_clients)

        dead = []
        for sock in clients_snapshot:
            try:
                sock.sendall(line)
            except Exception:
                dead.append(sock)

        if dead:
            with _clients_lock:
                for sock in dead:
                    if sock in _clients:
                        _clients.remove(sock)
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except Exception:
                        pass
                    try:
                        sock.close()
                    except Exception as e:
                        log.warning("Failed to close dead client socket: %s", e)
            log.info("%d client(s) removed (disconnected).", len(dead))


def _authenticate_client(conn: socket.socket) -> bool:
    """Authenticate a client using shared secret.

    Protocol:
      1. Relay sends: {"protocol": N, "auth_required": true/false}\n
      2. If auth_required, client sends: secret\n
      3. Relay responds: {"auth": "ok"}\n or {"auth": "denied"}\n and closes

    Returns True if client is authenticated (or auth not required).
    """
    secret = RELAY_SECRET

    # Set a send timeout immediately to prevent a slow client from blocking
    # the accept loop via a stalled handshake send.
    conn.settimeout(5.0)

    # Send protocol handshake
    handshake = json.dumps({
        "protocol": PROTOCOL_VERSION,
        "auth_required": bool(secret),
    }) + "\n"
    try:
        conn.sendall(handshake.encode())
    except Exception:
        return False

    if not secret:
        return True  # No auth required

    # Read secret from client (one line, timeout 5s, max 4096 bytes)
    max_secret_bytes = 4096
    try:
        data = b""
        while b"\n" not in data and len(data) <= max_secret_bytes:
            chunk = conn.recv(1024)
            if not chunk:
                break
            data += chunk
        if len(data) > max_secret_bytes:
            # Client sent too much data without newline — reject
            client_secret = ""
        else:
            client_secret = data.decode("utf-8").strip()
    except Exception:
        client_secret = ""

    if hmac.compare_digest(client_secret, secret):
        try:
            conn.sendall(b'{"auth":"ok"}\n')
        except Exception:
            return False
        return True
    else:
        try:
            conn.sendall(b'{"auth":"denied"}\n')
        except Exception:
            pass
        return False


def _accept_loop(server_sock: socket.socket, stop: threading.Event) -> None:
    """Accept incoming TCP connections from relay clients."""
    server_sock.settimeout(1.0)
    while not stop.is_set():
        try:
            conn, addr = server_sock.accept()
        except socket.timeout:
            continue
        except Exception:
            break

        log.info("Client connected from %s:%d", addr[0], addr[1])

        # Authenticate client
        if not _authenticate_client(conn):
            log.warning("Client authentication failed from %s:%d", addr[0], addr[1])
            try:
                conn.close()
            except Exception:
                pass
            continue

        log.info("Client authenticated from %s:%d", addr[0], addr[1])

        # Enforce a send timeout so a stalled client cannot block the broadcast
        # loop indefinitely. A send that exceeds this will raise socket.timeout,
        # which is caught and treated as a dead client.
        conn.settimeout(1.0)

        # Stale-event filtering is handled client-side via _MAX_EVENT_AGE.
        # We do NOT drain the queue here — doing so would reverse event ordering
        # when re-queuing the first recent event.

        with _clients_lock:
            _clients.append(conn)


def main() -> None:
    stop = threading.Event()

    def _sigint(sig, frame):
        log.info("Shutting down…")
        stop.set()

    signal.signal(signal.SIGINT, _sigint)
    signal.signal(signal.SIGTERM, _sigint)

    if RELAY_SECRET:
        log.info("Relay authentication enabled (shared secret configured)")
    else:
        log.warning("No ACK05_RELAY_SECRET set — relay has NO authentication. "
                     "Anyone on the network can connect and receive/inject events.")

    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind((RELAY_BIND, RELAY_PORT))
    server_sock.listen(8)
    log.info("Relay listening on %s:%d. Waiting for clients…", RELAY_BIND, RELAY_PORT)

    threads = [
        threading.Thread(target=_hid_reader_loop, args=(stop,), daemon=True, name="hid-reader"),
        threading.Thread(target=_broadcast_loop,  args=(stop,), daemon=True, name="broadcast"),
        threading.Thread(target=_accept_loop,     args=(server_sock, stop), daemon=True, name="accept"),
    ]
    for t in threads:
        t.start()

    try:
        while not stop.is_set():
            time.sleep(0.1)
    except KeyboardInterrupt:
        stop.set()

    try:
        server_sock.close()
    except Exception as e:
        log.warning("Failed to close server socket: %s", e)
    for t in threads:
        t.join(timeout=2.0)
    log.info("Relay stopped.")


if __name__ == "__main__":
    main()
