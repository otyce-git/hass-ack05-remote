"""
ACK05 event reader — works in two modes:

  1. RELAY MODE (Docker / Linux):
     Connects to a TCP socket served by src/host_relay.py running on the
     macOS host. Receives JSON-line events. Activate by setting the env var:
         ACK05_RELAY_HOST=host.docker.internal:6789

     Supports shared-secret authentication via ACK05_RELAY_SECRET.

  2. DIRECT MODE (macOS host, no env var set):
     Opens every HID interface exposed by the ACK05 receiver directly via
     hidapi. VID 0x28BD / PID 0x0202.

     Observed report layout (macOS):
       Report 0x06  — button event
           byte[0] = 0x06 (report ID)
           byte[1] = button index  (1–20 = press,  0 = release)
           byte[2] = HID key code (programmed action, informational only)

       Report 0x08  — dial turn
           byte[0] = 0x08 (report ID)
           byte[1] = signed delta  (> 127 ⟹ CCW;  delta = value − 256)

Events are placed on a thread-safe queue.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import socket
import threading
import time
from dataclasses import dataclass
from typing import List, Optional

log = logging.getLogger("hid_reader")

XPPEN_VID = 0x28BD
ACK05_PID = 0x0202
PROTOCOL_VERSION = 1  # Must match host_relay.py

_REPORT_BUTTON = 0x06
_REPORT_DIAL   = 0x08

_READ_TIMEOUT_MS = 50
_READ_SIZE = 64

# Relay address: "host:port" or None for direct HID
_RELAY_ADDR: Optional[str] = os.getenv("ACK05_RELAY_HOST")  # e.g. "host.docker.internal:6789"
_RELAY_SECRET: str = os.getenv("ACK05_RELAY_SECRET", "")
_MAX_EVENT_AGE = 2.0  # seconds; discard relay events older than this (e.g. buffered during downtime)
_MAX_HANDSHAKE_BYTES = 4096  # max bytes for relay handshake/auth lines
_MAX_LEFTOVER_BYTES = 65536  # max bytes for unprocessed relay data buffer

# Input validation bounds
_MIN_KEY_INDEX = 1
_MAX_KEY_INDEX = 10
_MAX_DIAL_DELTA = 10  # sanity cap on dial delta magnitude


@dataclass
class KeyEvent:
    index: int          # 1–10
    action: str         # "pressed" | "released"
    timestamp: float
    duration: float = 0.0  # Only set on "released"; duration of press in seconds


@dataclass
class DialEvent:
    delta: int      # positive = CW, negative = CCW
    timestamp: float


@dataclass
class DialPressEvent:
    action: str     # "pressed" | "released"
    timestamp: float


Event = KeyEvent | DialEvent | DialPressEvent


def _signed_byte(value: int) -> int:
    return value - 256 if value > 127 else value


# ── Direct HID mode ────────────────────────────────────────────────────────────

def _decode_hid_report(data: List[int]) -> Optional[Event]:
    if not data or data[0] == 0:
        return None
    ts = time.time()
    report_id = data[0]

    if report_id == _REPORT_BUTTON and len(data) >= 2:
        button = data[1]
        if button == 0:
            return None  # Release indicator, not a valid press event
        action = "pressed"
        return KeyEvent(index=button, action=action, timestamp=ts)

    if report_id == _REPORT_DIAL and len(data) >= 2:
        delta = _signed_byte(data[1])
        if delta == 0:
            return None
        return DialEvent(delta=delta, timestamp=ts)

    return None


def _hid_reader_thread(path, out_q: "queue.Queue[Event]", stop: threading.Event,
                       generation: int = 0) -> None:
    import hid  # only imported in direct mode
    try:
        dev = hid.Device(path=path.encode() if isinstance(path, str) else path)
        dev.nonblocking = True
    except Exception:
        return

    # Track multiple simultaneously pressed keys: {key_index: press_timestamp}
    pressed_keys: dict[int, float] = {}
    while not stop.is_set():
        try:
            data = dev.read(_READ_SIZE, timeout=_READ_TIMEOUT_MS)
        except Exception:
            break
        if not data or all(b == 0 for b in data):
            continue
        ev = _decode_hid_report(list(data))
        if ev is not None:
            if isinstance(ev, KeyEvent):
                if ev.action == "pressed":
                    pressed_keys[ev.index] = ev.timestamp
            # Only enqueue if this is the current generation (stale threads skip)
            if getattr(out_q, '_reader_gen', generation) == generation:
                out_q.put(ev)

    try:
        dev.close()
    except Exception:
        pass


# ── Relay (socket) mode ────────────────────────────────────────────────────────

def _validate_key_event(obj: dict) -> Optional[KeyEvent]:
    """Validate and construct a KeyEvent from a relay JSON object.

    Returns None if the event fails validation.
    """
    index = obj.get("index")
    action = obj.get("action")
    ts = obj.get("ts", time.time())

    # Type validation
    if not isinstance(index, int) or not isinstance(action, str):
        return None
    if not isinstance(ts, (int, float)):
        return None

    # Range validation
    if index < _MIN_KEY_INDEX or index > _MAX_KEY_INDEX:
        return None

    # Action validation
    if action not in ("pressed", "released"):
        return None

    return KeyEvent(index=index, action=action, timestamp=ts)


def _validate_dial_event(obj: dict) -> Optional[DialEvent]:
    """Validate and construct a DialEvent from a relay JSON object."""
    delta = obj.get("delta")
    ts = obj.get("ts", time.time())

    if not isinstance(delta, (int, float)):
        return None
    if not isinstance(ts, (int, float)):
        return None

    delta = int(delta)
    if abs(delta) > _MAX_DIAL_DELTA:
        return None

    return DialEvent(delta=delta, timestamp=ts)


def _validate_dial_press_event(obj: dict) -> Optional[DialPressEvent]:
    """Validate and construct a DialPressEvent from a relay JSON object."""
    action = obj.get("action")
    ts = obj.get("ts", time.time())

    if not isinstance(action, str):
        return None
    if not isinstance(ts, (int, float)):
        return None

    if action not in ("pressed", "released"):
        return None

    return DialPressEvent(action=action, timestamp=ts)


def _relay_reader_thread(host: str, port: int,
                         out_q: "queue.Queue[Event]",
                         stop: threading.Event,
                         generation: int = 0) -> None:

    while not stop.is_set():
        # Reset press tracking on each connection attempt to avoid stale
        # cross-reconnection durations triggering false long-press detection.
        last_pressed: int = 0
        last_pressed_time: float = 0.0
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=5.0)
        except Exception:
            time.sleep(2.0)
            continue

        try:
            # ── Authentication handshake ──────────────────────────────────
            # Read the protocol handshake line from relay
            sock.settimeout(5.0)
            handshake_data = b""
            while b"\n" not in handshake_data and len(handshake_data) <= _MAX_HANDSHAKE_BYTES:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                handshake_data += chunk
            if len(handshake_data) > _MAX_HANDSHAKE_BYTES:
                sock.close()
                sock = None
                time.sleep(2.0)
                continue

            try:
                handshake = json.loads(handshake_data.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                # Malformed handshake — reject the connection
                sock.close()
                sock = None
                time.sleep(2.0)
                continue

            protocol_version = handshake.get("protocol", PROTOCOL_VERSION)
            auth_required = handshake.get("auth_required", False)

            if auth_required:
                if _RELAY_SECRET:
                    sock.sendall((_RELAY_SECRET + "\n").encode())
                else:
                    # Client has no secret but relay requires one
                    sock.sendall(b"\n")

                # Read auth response
                auth_data = b""
                while b"\n" not in auth_data and len(auth_data) <= _MAX_HANDSHAKE_BYTES:
                    chunk = sock.recv(1024)
                    if not chunk:
                        break
                    auth_data += chunk
                if len(auth_data) > _MAX_HANDSHAKE_BYTES:
                    sock.close()
                    sock = None
                    time.sleep(2.0)
                    continue

                try:
                    auth_resp = json.loads(auth_data.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    auth_resp = {}

                if auth_resp.get("auth") != "ok":
                    # Authentication failed — close and retry
                    sock.close()
                    sock = None
                    time.sleep(2.0)
                    continue

            # ── Event reading loop ────────────────────────────────────────
            leftover = b""
            while not stop.is_set():
                sock.settimeout(1.0)
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break  # EOF — server closed connection
                leftover += chunk
                if len(leftover) > _MAX_LEFTOVER_BYTES:
                    log.warning("Relay buffer overflow (%d bytes), resetting", len(leftover))
                    leftover = b""
                    continue
                while b"\n" in leftover:
                    line_bytes, leftover = leftover.split(b"\n", 1)
                    try:
                        obj = json.loads(line_bytes.decode("utf-8"))
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue

                    # Check protocol version
                    ev_protocol = obj.get("protocol", 0)
                    if ev_protocol != 0 and ev_protocol != protocol_version:
                        # Protocol mismatch — skip event
                        continue

                    ts = obj.get("ts", time.time())
                    # Discard stale events (e.g. queued during container downtime)
                    if time.time() - ts > _MAX_EVENT_AGE:
                        continue

                    ev_type = obj.get("type")
                    if ev_type == "key":
                        ev = _validate_key_event(obj)
                        if ev is None:
                            continue

                        # Track press/release for duration calculation
                        if ev.action == "pressed":
                            last_pressed = ev.index
                            last_pressed_time = ts
                            ev.duration = 0.0
                        elif last_pressed and ev.index == last_pressed:
                            ev.duration = ts - last_pressed_time if last_pressed else 0.0
                            last_pressed = 0
                            last_pressed_time = 0.0
                        else:
                            ev.duration = obj.get("duration", 0.0)

                        # Only enqueue if this is the current generation (stale threads skip)
                        if getattr(out_q, '_reader_gen', generation) == generation:
                            out_q.put(ev)

                    elif ev_type == "dial":
                        ev = _validate_dial_event(obj)
                        if ev is not None:
                            if getattr(out_q, '_reader_gen', generation) == generation:
                                out_q.put(ev)

                    elif ev_type == "dial_press":
                        ev = _validate_dial_press_event(obj)
                        if ev is not None:
                            if getattr(out_q, '_reader_gen', generation) == generation:
                                out_q.put(ev)

        except Exception:
            pass
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass
        time.sleep(2.0)  # brief pause before reconnect


# ── Public interface ──────────────────────────────────────────────────────────

class ACK05Reader:
    """Opens all ACK05 interfaces (direct or via relay) and feeds events into a queue."""

    def __init__(self) -> None:
        self._q: queue.Queue[Event] = queue.Queue()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._use_relay = bool(_RELAY_ADDR)
        self._generation: int = 0  # Incremented on each start(); old threads discard events

    def start(self) -> int:
        """Start reading; return number of sources opened (≥1 means active)."""
        self._stop.clear()
        self._generation += 1
        gen = self._generation
        self._q._reader_gen = gen  # Tag queue so old threads can detect they're stale

        if self._use_relay:
            assert _RELAY_ADDR is not None
            parts = _RELAY_ADDR.rsplit(":", 1)
            host = parts[0]
            port = int(parts[1]) if len(parts) == 2 else 6789
            t = threading.Thread(
                target=_relay_reader_thread,
                args=(host, port, self._q, self._stop, gen),
                daemon=True,
                name="relay-reader",
            )
            t.start()
            self._threads.append(t)
            return 1  # relay counts as one source

        # Direct HID mode
        import hid
        interfaces = hid.enumerate(XPPEN_VID, ACK05_PID)
        if not interfaces:
            return 0
        for info in interfaces:
            path = info["path"]
            t = threading.Thread(
                target=_hid_reader_thread,
                args=(path, self._q, self._stop, gen),
                daemon=True,
                name=f"hid-{path}",
            )
            t.start()
            self._threads.append(t)
        return len(self._threads)

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads.clear()

    def read(self, timeout: float = 0.1) -> Optional[Event]:
        """Return next event or None if timeout expires."""
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def is_device_present(self) -> bool:
        if self._use_relay:
            # Relay thread is running — assume device is present until events stop
            return any(t.is_alive() for t in self._threads)
        import hid
        return bool(hid.enumerate(XPPEN_VID, ACK05_PID))
