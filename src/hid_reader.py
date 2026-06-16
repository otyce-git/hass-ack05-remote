"""
ACK05 event reader — async with two modes:

  1. RELAY MODE (Docker / Linux):
     Connects to a TCP socket served by host_relay.py via asyncio streams.
     Activate by setting: ACK05_RELAY_HOST=host.docker.internal:6789

  2. DIRECT MODE (macOS host, no env var set):
     Reads HID interfaces via hidapi in a thread executor (hidapi is blocking C).

Uses asyncio.Queue for event delivery. Connection lifecycle managed by
an explicit state machine: DISCONNECTED → CONNECTING → CONNECTED.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from enum import Enum, auto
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
_RELAY_ADDR: Optional[str] = os.getenv("ACK05_RELAY_HOST")
_RELAY_SECRET: str = os.getenv("ACK05_RELAY_SECRET", "")
_MAX_EVENT_AGE = 2.0
_MAX_HANDSHAKE_BYTES = 4096
_MAX_LEFTOVER_BYTES = 65536
_EVENT_QUEUE_MAXSIZE = 256

_MIN_KEY_INDEX = 1
_MAX_KEY_INDEX = 10
_MAX_DIAL_DELTA = 10


# ── Event types ──────────────────────────────────────────────────────────────

@dataclass
class KeyEvent:
    index: int          # 1–10
    action: str         # "pressed" | "released"
    timestamp: float
    duration: float = 0.0


@dataclass
class DialEvent:
    delta: int      # positive = CW, negative = CCW
    timestamp: float


@dataclass
class DialPressEvent:
    action: str     # "pressed" | "released"
    timestamp: float


Event = KeyEvent | DialEvent | DialPressEvent


# ── Connection state machine ─────────────────────────────────────────────────

class ConnState(Enum):
    DISCONNECTED = auto()
    CONNECTING = auto()
    CONNECTED = auto()


# ── HID report decoding ──────────────────────────────────────────────────────

def _signed_byte(value: int) -> int:
    return value - 256 if value > 127 else value


def _decode_hid_report(data: List[int]) -> Optional[Event]:
    """Decode a raw HID report into a typed event.

    Direct mode (macOS) report layout:
      Report 0x06 — button event
        byte[0] = 0x06 (report ID)
        byte[1] = button index (1–10 = press, 0 = release)
      Report 0x08 — dial turn
        byte[1] = signed delta
    """
    if not data or data[0] == 0:
        return None
    ts = time.monotonic()
    report_id = data[0]

    if report_id == _REPORT_BUTTON and len(data) >= 2:
        button = data[1]
        if button == 0:
            return None  # Release indicator — handled by pressed_keys tracking
        return KeyEvent(index=button, action="pressed", timestamp=ts)

    if report_id == _REPORT_DIAL and len(data) >= 2:
        delta = _signed_byte(data[1])
        if delta == 0:
            return None
        return DialEvent(delta=delta, timestamp=ts)

    return None


# ── Relay event validators ───────────────────────────────────────────────────

def _validate_key_event(obj: dict) -> Optional[KeyEvent]:
    index = obj.get("index")
    action = obj.get("action")
    ts = obj.get("ts", time.monotonic())

    if not isinstance(index, int) or not isinstance(action, str):
        return None
    if not isinstance(ts, (int, float)):
        return None
    if index < _MIN_KEY_INDEX or index > _MAX_KEY_INDEX:
        return None
    if action not in ("pressed", "released"):
        return None

    return KeyEvent(index=index, action=action, timestamp=ts)


def _validate_dial_event(obj: dict) -> Optional[DialEvent]:
    delta = obj.get("delta")
    ts = obj.get("ts", time.monotonic())

    if not isinstance(delta, (int, float)):
        return None
    if not isinstance(ts, (int, float)):
        return None

    delta = int(delta)
    if abs(delta) > _MAX_DIAL_DELTA:
        return None

    return DialEvent(delta=delta, timestamp=ts)


def _validate_dial_press_event(obj: dict) -> Optional[DialPressEvent]:
    action = obj.get("action")
    ts = obj.get("ts", time.monotonic())

    if not isinstance(action, str):
        return None
    if not isinstance(ts, (int, float)):
        return None
    if action not in ("pressed", "released"):
        return None

    return DialPressEvent(action=action, timestamp=ts)


# ── Async reader ─────────────────────────────────────────────────────────────

class ACK05Reader:
    """Async ACK05 event reader with state-machine lifecycle.

    Usage:
        reader = ACK05Reader()
        async with reader:
            async for event in reader:
                handle(event)
    """

    def __init__(self) -> None:
        self._q: asyncio.Queue[Event] = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
        self._state = ConnState.DISCONNECTED
        self._use_relay = bool(_RELAY_ADDR)
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def state(self) -> ConnState:
        return self._state

    async def __aenter__(self) -> "ACK05Reader":
        await self.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.stop()

    async def start(self) -> int:
        """Start reading; return number of sources opened (≥1 means active).

        Idempotent — safe to call multiple times.
        """
        if self._state in (ConnState.CONNECTING, ConnState.CONNECTED):
            return len(self._tasks)

        self._state = ConnState.CONNECTING

        if self._use_relay:
            assert _RELAY_ADDR is not None
            parts = _RELAY_ADDR.rsplit(":", 1)
            host = parts[0]
            port = int(parts[1]) if len(parts) == 2 else 6789
            task = asyncio.create_task(self._relay_reader(host, port))
            self._tasks.append(task)
            self._state = ConnState.CONNECTED
            return 1

        # Direct HID mode — hidapi is blocking, run in thread executor
        import hid
        loop = asyncio.get_running_loop()
        interfaces = await loop.run_in_executor(None, hid.enumerate, XPPEN_VID, ACK05_PID)
        if not interfaces:
            self._state = ConnState.DISCONNECTED
            return 0

        for info in interfaces:
            path = info["path"]
            task = asyncio.create_task(self._hid_reader(path))
            self._tasks.append(task)

        self._state = ConnState.CONNECTED
        return len(self._tasks)

    async def stop(self) -> None:
        """Stop all reader tasks and clear the queue."""
        self._state = ConnState.DISCONNECTED
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def read(self) -> Event:
        """Wait for next event. Blocks until an event is available."""
        return await self._q.get()

    def __aiter__(self) -> "ACK05Reader":
        return self

    async def __anext__(self) -> Event:
        return await self._q.get()

    async def is_device_present(self) -> bool:
        if self._use_relay:
            return any(not t.done() for t in self._tasks)
        import hid
        loop = asyncio.get_running_loop()
        return bool(await loop.run_in_executor(None, hid.enumerate, XPPEN_VID, ACK05_PID))

    # ── Direct HID reader (runs in thread executor) ────────────────────────

    async def _hid_reader(self, path: bytes | str) -> None:
        """Read HID reports via hidapi in a thread executor."""
        import hid
        loop = asyncio.get_running_loop()

        try:
            dev = await loop.run_in_executor(None, lambda: _open_hid_device(path))
        except Exception as exc:
            log.warning("Failed to open HID device %s: %s", path, exc)
            return

        # Track pressed keys for release synthesis
        pressed_keys: dict[int, float] = {}

        try:
            while self._state != ConnState.DISCONNECTED:
                try:
                    data = await loop.run_in_executor(
                        None, dev.read, _READ_SIZE, _READ_TIMEOUT_MS
                    )
                except Exception:
                    break
                if not data or all(b == 0 for b in data):
                    await asyncio.sleep(0)
                    continue

                ev = _decode_hid_report(list(data))
                if ev is not None:
                    if isinstance(ev, KeyEvent) and ev.action == "pressed":
                        # If a different key was already pressed, synthesize release
                        if pressed_keys and ev.index not in pressed_keys:
                            for old_key, press_ts in list(pressed_keys.items()):
                                rel_ev = KeyEvent(
                                    index=old_key, action="released",
                                    timestamp=time.monotonic(),
                                    duration=time.monotonic() - press_ts,
                                )
                                await self._enqueue(rel_ev)
                            pressed_keys.clear()
                        pressed_keys[ev.index] = ev.timestamp
                    await self._enqueue(ev)
        finally:
            # Synthesize release for any still-pressed keys
            now = time.monotonic()
            for key_idx, press_ts in pressed_keys.items():
                rel_ev = KeyEvent(
                    index=key_idx, action="released",
                    timestamp=now, duration=now - press_ts,
                )
                await self._enqueue(rel_ev)
            try:
                await loop.run_in_executor(None, dev.close)
            except Exception:
                pass

    async def _enqueue(self, ev: Event) -> None:
        """Put an event on the queue, dropping if full."""
        try:
            self._q.put_nowait(ev)
        except asyncio.QueueFull:
            log.warning("Event queue full (%d), dropping event", _EVENT_QUEUE_MAXSIZE)

    # ── Relay reader (async TCP) ───────────────────────────────────────────

    async def _relay_reader(self, host: str, port: int) -> None:
        """Connect to relay via TCP and read JSON-line events."""
        while self._state != ConnState.DISCONNECTED:
            last_pressed: int = 0
            last_pressed_time: float = 0.0

            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=5.0
                )
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(2.0)
                continue

            try:
                # ── Handshake ──────────────────────────────────────────────
                handshake_data = await asyncio.wait_for(
                    reader.readline(), timeout=5.0
                )
                if len(handshake_data) > _MAX_HANDSHAKE_BYTES:
                    writer.close()
                    await writer.wait_closed()
                    await asyncio.sleep(2.0)
                    continue

                try:
                    handshake = json.loads(handshake_data.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    writer.close()
                    await writer.wait_closed()
                    await asyncio.sleep(2.0)
                    continue

                protocol_version = handshake.get("protocol", PROTOCOL_VERSION)
                auth_required = handshake.get("auth_required", False)

                if auth_required:
                    secret_line = (_RELAY_SECRET + "\n") if _RELAY_SECRET else "\n"
                    writer.write(secret_line.encode())
                    await writer.drain()

                    auth_data = await asyncio.wait_for(
                        reader.readline(), timeout=5.0
                    )
                    try:
                        auth_resp = json.loads(auth_data.decode("utf-8"))
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        auth_resp = {}

                    if auth_resp.get("auth") != "ok":
                        writer.close()
                        await writer.wait_closed()
                        await asyncio.sleep(2.0)
                        continue

                # ── Event reading loop ────────────────────────────────────
                leftover = b""
                while self._state != ConnState.DISCONNECTED:
                    try:
                        chunk = await asyncio.wait_for(
                            reader.read(4096), timeout=1.0
                        )
                    except asyncio.TimeoutError:
                        continue
                    if not chunk:
                        break  # EOF

                    leftover += chunk
                    if len(leftover) > _MAX_LEFTOVER_BYTES:
                        log.warning("Relay buffer overflow (%d bytes), resetting",
                                     len(leftover))
                        leftover = b""
                        continue

                    while b"\n" in leftover:
                        line_bytes, leftover = leftover.split(b"\n", 1)
                        try:
                            obj = json.loads(line_bytes.decode("utf-8"))
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            continue

                        ev_protocol = obj.get("protocol", 0)
                        if ev_protocol != 0 and ev_protocol != protocol_version:
                            continue

                        ts = obj.get("ts", time.monotonic())
                        if time.monotonic() - ts > _MAX_EVENT_AGE:
                            continue

                        ev_type = obj.get("type")
                        if ev_type == "key":
                            ev = _validate_key_event(obj)
                            if ev is None:
                                continue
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
                            await self._enqueue(ev)

                        elif ev_type == "dial":
                            ev = _validate_dial_event(obj)
                            if ev is not None:
                                await self._enqueue(ev)

                        elif ev_type == "dial_press":
                            ev = _validate_dial_press_event(obj)
                            if ev is not None:
                                await self._enqueue(ev)

            except (OSError, asyncio.TimeoutError, json.JSONDecodeError):
                pass
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

            await asyncio.sleep(2.0)


def _open_hid_device(path: bytes | str):
    """Open a HID device — called in thread executor (blocking)."""
    import hid
    dev = hid.Device(path=path.encode() if isinstance(path, str) else path)
    dev.nonblocking = True
    return dev
