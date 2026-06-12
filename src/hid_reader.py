"""
ACK05 event reader — works in two modes:

  1. RELAY MODE (Docker / Linux):
     Connects to a TCP socket served by src/host_relay.py running on the
     macOS host. Receives JSON-line events. Activate by setting the env var:
         ACK05_RELAY_HOST=host.docker.internal:6789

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
import os
import queue
import socket
import threading
import time
from dataclasses import dataclass
from typing import List, Optional

XPPEN_VID = 0x28BD
ACK05_PID = 0x0202

_REPORT_BUTTON = 0x06
_REPORT_DIAL   = 0x08

_READ_TIMEOUT_MS = 50
_READ_SIZE = 64

# Relay address: "host:port" or None for direct HID
_RELAY_ADDR: Optional[str] = os.getenv("ACK05_RELAY_HOST")  # e.g. "host.docker.internal:6789"
_MAX_EVENT_AGE = 2.0  # seconds; discard relay events older than this (e.g. buffered during downtime)


@dataclass
class KeyEvent:
    index: int          # 1–20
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
        action = "released" if button == 0 else "pressed"
        return KeyEvent(index=button, action=action, timestamp=ts)

    if report_id == _REPORT_DIAL and len(data) >= 2:
        delta = _signed_byte(data[1])
        if delta == 0:
            return None
        return DialEvent(delta=delta, timestamp=ts)

    return None


def _hid_reader_thread(path, out_q: "queue.Queue[Event]", stop: threading.Event) -> None:
    import hid  # only imported in direct mode
    try:
        dev = hid.Device(path=path.encode() if isinstance(path, str) else path)
        dev.nonblocking = True
    except Exception:
        return

    last_pressed: int = 0
    last_pressed_time: float = 0.0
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
                    last_pressed = ev.index
                    last_pressed_time = ev.timestamp
                elif ev.index == 0:
                    # Release event: map to last pressed key if known, otherwise skip
                    if last_pressed:
                        duration = ev.timestamp - last_pressed_time
                        ev = KeyEvent(index=last_pressed, action="released",
                                      timestamp=ev.timestamp, duration=duration)
                        last_pressed = 0
                        last_pressed_time = 0.0
                    else:
                        # No prior press recorded; discard orphaned release
                        continue
            out_q.put(ev)

    try:
        dev.close()
    except Exception:
        pass


# ── Relay (socket) mode ────────────────────────────────────────────────────────

def _relay_reader_thread(host: str, port: int,
                         out_q: "queue.Queue[Event]",
                         stop: threading.Event) -> None:
    last_pressed: int = 0
    last_pressed_time: float = 0.0
    
    while not stop.is_set():
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=5.0)
        except Exception:
            time.sleep(2.0)
            continue

        # Use direct recv() so EOF is detected reliably (TextIOWrapper buffers
        # and misses CLOSE_WAIT transitions on macOS).
        leftover = b""
        try:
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
                while b"\n" in leftover:
                    line_bytes, leftover = leftover.split(b"\n", 1)
                    try:
                        obj = json.loads(line_bytes.decode("utf-8"))
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    ts = obj.get("ts", time.time())
                    # Discard stale events (e.g. queued during container downtime)
                    if time.time() - ts > _MAX_EVENT_AGE:
                        continue
                    if obj.get("type") == "key":
                        # Validate required fields before accessing
                        if "index" not in obj or "action" not in obj:
                            continue
                        
                        # Track press/release for duration calculation
                        if obj["action"] == "pressed":
                            last_pressed = obj["index"]
                            last_pressed_time = ts
                            duration = 0.0
                        elif obj["index"] == 0 or (last_pressed and obj["index"] == last_pressed):
                            # Release event
                            duration = ts - last_pressed_time if last_pressed else 0.0
                            last_pressed = 0
                            last_pressed_time = 0.0
                        else:
                            duration = obj.get("duration", 0.0)
                        
                        out_q.put(KeyEvent(index=obj["index"],
                                           action=obj["action"],
                                           timestamp=ts,
                                           duration=duration))
                    elif obj.get("type") == "dial":
                        # Validate required fields before accessing
                        if "delta" not in obj:
                            continue
                        out_q.put(DialEvent(delta=obj["delta"], timestamp=ts))
                    elif obj.get("type") == "dial_press":
                        # Validate required fields before accessing
                        if "action" not in obj:
                            continue
                        out_q.put(DialPressEvent(action=obj["action"], timestamp=ts))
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

    def start(self) -> int:
        """Start reading; return number of sources opened (≥1 means active)."""
        self._stop.clear()

        if self._use_relay:
            assert _RELAY_ADDR is not None
            parts = _RELAY_ADDR.rsplit(":", 1)
            host = parts[0]
            port = int(parts[1]) if len(parts) == 2 else 6789
            t = threading.Thread(
                target=_relay_reader_thread,
                args=(host, port, self._q, self._stop),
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
                args=(path, self._q, self._stop),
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
