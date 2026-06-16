"""
ACK05 host relay — runs on the USB host (macOS or Proxmox), not in Docker.

Reads HID reports from the XP-Pen ACK05 (VID 0x28BD / PID 0x0202) and
forwards decoded events as JSON lines over TCP.

Async implementation using asyncio with structured concurrency (TaskGroup).
HID reads and enumeration run in a thread executor since hidapi is blocking C.

Usage:
    python3 src/host_relay.py
    ACK05_RELAY_PORT=6789 python3 src/host_relay.py
    ACK05_RELAY_BIND=0.0.0.0 python3 src/host_relay.py
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import signal
import sys
import time
from typing import Optional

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
RELAY_SECRET = os.getenv("ACK05_RELAY_SECRET", "")
RECONNECT_DELAY = 3.0
DEVICE_POLL_INTERVAL = 5.0

PROTOCOL_VERSION = 1
_IS_LINUX = sys.platform == "linux"

_REPORT_KBD    = 0x06
_REPORT_VENDOR = 0x02
_VENDOR_USAGE_PAGE = 0xFF0A
_VENDOR_SUB_RAW       = 0xf0
_VENDOR_SUB_BATTERY   = 0xf2
_VENDOR_SUB_RECONNECT = 0xf8
_RAW_MODE_CMD = bytes([0x02, 0xb0, 0x04, 0x00, 0x00] + [0x00] * 27)

_BUTTON_MAP: dict[tuple[int, int], int] = {
    (0x01, 0x12): 1, (0x01, 0x11): 2, (0x00, 0x3e): 3,
    (0x02, 0x00): 4, (0x01, 0x00): 5, (0x04, 0x00): 6,
    (0x01, 0x16): 7, (0x01, 0x1d): 8, (0x00, 0x2c): 9,
    (0x03, 0x1d): 10,
}
_WHEEL_CW  = (0x01, 0x57)
_WHEEL_CCW = (0x01, 0x56)

_EVENT_QUEUE_MAXSIZE = 1000


def _make_event(event_type: str, **kwargs) -> dict:
    return {"protocol": PROTOCOL_VERSION, "type": event_type, **kwargs}


def _decode_kbd_report(data: list[int], last_pressed: int) -> tuple[Optional[dict], Optional[dict], int]:
    modifier = data[1] if len(data) > 1 else 0
    keycode = next((data[i] for i in range(2, min(8, len(data))) if data[i] != 0), 0)
    ts = time.time()

    if modifier == 0 and keycode == 0:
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
        log.debug("Unknown combo modifier=0x%02x keycode=0x%02x", modifier, keycode)
        return None, None, last_pressed
    if btn == last_pressed:
        return None, None, last_pressed

    release = None
    if last_pressed:
        release = _make_event("key", index=last_pressed, action="released", ts=ts)
    press = _make_event("key", index=btn, action="pressed", ts=ts)
    return press, release, btn


# ── HID reader tasks ─────────────────────────────────────────────────────────

async def _read_interface(path: bytes, queue: asyncio.Queue[dict]) -> None:
    """Read keyboard-mode HID interface (Linux fallback)."""
    import hid
    loop = asyncio.get_running_loop()

    try:
        dev = await loop.run_in_executor(None, lambda: _open_hid(path))
    except Exception as exc:
        log.warning("Cannot open HID path %s: %s", path, exc)
        return

    last_pressed: int = 0
    try:
        while True:
            try:
                data = await loop.run_in_executor(None, dev.read, 64, 100)
            except Exception as exc:
                log.error("Fatal read error in keyboard interface: %s", exc)
                break
            if not data or all(b == 0 for b in data):
                await asyncio.sleep(0)
                continue

            if data[0] == _REPORT_KBD and len(data) >= 3:
                press_ev, rel_ev, last_pressed = _decode_kbd_report(data, last_pressed)
                if rel_ev:
                    await _enqueue(queue, rel_ev)
                if press_ev:
                    await _enqueue(queue, press_ev)
    finally:
        try:
            await loop.run_in_executor(None, dev.close)
        except Exception:
            pass


async def _read_vendor_interface(path: bytes, queue: asyncio.Queue[dict]) -> None:
    """Read vendor-mode HID interface (primary path on macOS and Linux)."""
    import hid
    loop = asyncio.get_running_loop()

    try:
        dev = await loop.run_in_executor(None, lambda: _open_hid(path))
    except Exception as exc:
        log.warning("Cannot open vendor HID path %s: %s", path, exc)
        return

    async def _send_init() -> None:
        try:
            await loop.run_in_executor(None, dev.write, _RAW_MODE_CMD)
            log.info("Raw mode init sent")
        except Exception as exc:
            log.warning("Failed to send raw mode init: %s", exc)

    await _send_init()

    prev_buttons: int = 0
    prev_dial_pressed: bool = False

    def _buttons_from_raw(d2: int, d3: int) -> int:
        return (d2 & 0xFF) | ((d3 & 0x03) << 8)

    try:
        while True:
            try:
                data = await loop.run_in_executor(None, dev.read, 64, 100)
            except Exception as exc:
                log.error("Fatal read error in vendor interface: %s", exc)
                break
            if not data or all(b == 0 for b in data):
                await asyncio.sleep(0)
                continue
            if len(data) < 8 or data[0] != _REPORT_VENDOR:
                continue

            sub = data[1]
            ts  = time.time()

            if sub == _VENDOR_SUB_RAW:
                cur_buttons = _buttons_from_raw(data[2], data[3])
                changed = cur_buttons ^ prev_buttons
                for bit in range(10):
                    if changed & (1 << bit):
                        btn_idx = bit + 1
                        action  = "pressed" if (cur_buttons & (1 << bit)) else "released"
                        await _enqueue(queue, _make_event("key", index=btn_idx, action=action, ts=ts))
                        log.info("KEY %d %s", btn_idx, action)
                prev_buttons = cur_buttons

                delta_raw = data[7]
                if delta_raw == 0x01:
                    await _enqueue(queue, _make_event("dial", delta=1, ts=ts))
                    log.info("DIAL clockwise Δ+1")
                elif delta_raw != 0x00:
                    await _enqueue(queue, _make_event("dial", delta=-1, ts=ts))
                    log.info("DIAL counter-clockwise Δ-1")

                dial_pressed_now = bool(data[3] & 0x04)
                if dial_pressed_now and not prev_dial_pressed:
                    await _enqueue(queue, _make_event("dial_press", action="pressed", ts=ts))
                    log.info("DIAL press")
                elif not dial_pressed_now and prev_dial_pressed:
                    await _enqueue(queue, _make_event("dial_press", action="released", ts=ts))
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
                await _send_init()
    finally:
        try:
            await loop.run_in_executor(None, dev.close)
        except Exception:
            pass


def _open_hid(path: bytes):
    """Open a HID device — called in thread executor (blocking)."""
    import hid
    dev = hid.Device(path=path)
    dev.nonblocking = True
    return dev


async def _enqueue(queue: asyncio.Queue[dict], event: dict) -> None:
    """Put an event on the queue, dropping if full (non-blocking)."""
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        log.warning("Event queue full (%d), dropping event: %s",
                     _EVENT_QUEUE_MAXSIZE, event.get("type"))


# ── HID supervisor ───────────────────────────────────────────────────────────

async def _hid_supervisor(queue: asyncio.Queue[dict]) -> None:
    """Continuously scan for device and spawn per-interface reader tasks.

    Uses TaskGroup for structured concurrency: if any reader task dies,
    all sibling readers are cancelled and the group restarts.
    """
    import hid
    loop = asyncio.get_running_loop()

    while True:
        interfaces = await loop.run_in_executor(None, hid.enumerate, VID, PID)
        if not interfaces:
            log.warning("Device not found (VID=%04X PID=%04X). Retrying…", VID, PID)
            await asyncio.sleep(RECONNECT_DELAY)
            continue

        log.info("Found %d HID interface(s). Listening for button events.", len(interfaces))
        seen_paths: set[bytes] = set()
        reader_tasks: list[asyncio.Task[None]] = []

        for info in interfaces:
            path       = info["path"]
            usage_page = info.get("usage_page", 0)
            usage      = info.get("usage", 0)
            is_vendor  = usage_page == _VENDOR_USAGE_PAGE
            is_keyboard = usage_page == 1 and usage == 6

            if path in seen_paths:
                continue

            if _IS_LINUX:
                if not is_vendor and not is_keyboard:
                    continue
                if is_keyboard and any(
                    i.get("usage_page") == _VENDOR_USAGE_PAGE
                    for i in interfaces if i["path"] != path
                ):
                    continue
            else:
                if not is_vendor:
                    continue

            seen_paths.add(path)

            if is_vendor:
                log.info("  path=%-30s  usage_page=0x%04x  -> vendor",
                         path.decode(errors="replace"), usage_page)
                task = asyncio.create_task(_read_vendor_interface(path, queue))
            else:
                log.info("  path=%-30s  usage_page=0x%04x  -> keyboard",
                         path.decode(errors="replace"), usage_page)
                task = asyncio.create_task(_read_interface(path, queue))
            reader_tasks.append(task)

        # Wait until device disappears or a reader task dies
        async def _poll_device() -> None:
            while True:
                if not await loop.run_in_executor(None, hid.enumerate, VID, PID):
                    log.warning("Device disconnected.")
                    return
                await asyncio.sleep(DEVICE_POLL_INTERVAL)

        poll_task = asyncio.create_task(_poll_device())

        # Wait for first completion (device gone or reader died)
        all_tasks = [poll_task] + reader_tasks
        done, _ = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)

        # Cancel everything
        for task in all_tasks:
            task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)

        await asyncio.sleep(RECONNECT_DELAY)


# ── Broadcast ────────────────────────────────────────────────────────────────

async def _broadcast(queue: asyncio.Queue[dict], clients: list[asyncio.StreamWriter]) -> None:
    """Pop events from the queue and send to all connected clients.

    Writes to all clients in parallel so one slow client doesn't block others.
    """
    while True:
        event = await queue.get()

        try:
            line = (json.dumps(event) + "\n").encode()
        except (TypeError, ValueError) as e:
            log.error("Event not JSON-serializable: %s, skipping", e)
            continue

        # Snapshot client list to avoid mutation-during-iteration issues
        writers = list(clients)
        if not writers:
            continue

        # Write to all clients first (non-blocking), then drain in parallel
        drain_tasks = []
        for writer in writers:
            try:
                writer.write(line)
                drain_tasks.append(writer)
            except Exception:
                _remove_client(clients, writer)

        if drain_tasks:
            results = await asyncio.gather(
                *(w.drain() for w in drain_tasks),
                return_exceptions=True,
            )
            for writer, result in zip(drain_tasks, results):
                if isinstance(result, Exception):
                    _remove_client(clients, writer)


def _remove_client(clients: list[asyncio.StreamWriter], writer: asyncio.StreamWriter) -> None:
    """Remove and close a client writer."""
    if writer in clients:
        clients.remove(writer)
    try:
        writer.close()
    except Exception:
        pass


# ── Client handler ───────────────────────────────────────────────────────────

async def _authenticate_client(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> bool:
    """Authenticate a client using shared secret."""
    secret = RELAY_SECRET

    handshake = json.dumps({
        "protocol": PROTOCOL_VERSION,
        "auth_required": bool(secret),
    }) + "\n"
    try:
        writer.write(handshake.encode())
        await writer.drain()
    except Exception:
        return False

    if not secret:
        return True

    try:
        client_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
    except (asyncio.TimeoutError, OSError):
        return False

    max_secret_bytes = 4096
    if len(client_line) > max_secret_bytes:
        client_secret = ""
    else:
        try:
            client_secret = client_line.decode("utf-8").strip()
        except UnicodeDecodeError:
            client_secret = ""

    if hmac.compare_digest(client_secret, secret):
        try:
            writer.write(b'{"auth":"ok"}\n')
            await writer.drain()
        except Exception:
            return False
        return True
    else:
        try:
            writer.write(b'{"auth":"denied"}\n')
            await writer.drain()
        except Exception:
            pass
        return False


async def _handle_client(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    clients: list[asyncio.StreamWriter],
) -> None:
    """Handle a single client connection."""
    addr = writer.get_extra_info("peername")
    log.info("Client connected from %s:%d", addr[0], addr[1])

    if not await _authenticate_client(reader, writer):
        log.warning("Client authentication failed from %s:%d", addr[0], addr[1])
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        return

    log.info("Client authenticated from %s:%d", addr[0], addr[1])
    clients.append(writer)

    # Keep connection alive (read side) until client disconnects
    try:
        while True:
            data = await reader.read(1024)
            if not data:
                break
    except Exception:
        pass
    finally:
        _remove_client(clients, writer)
        try:
            await writer.wait_closed()
        except Exception:
            pass


# ── Main ─────────────────────────────────────────────────────────────────────

async def main_async() -> None:
    if RELAY_SECRET:
        log.info("Relay authentication enabled (shared secret configured)")
    else:
        log.warning("No ACK05_RELAY_SECRET set — relay has NO authentication.")

    loop = asyncio.get_running_loop()

    def _sigint() -> None:
        log.info("Shutting down…")

    loop.add_signal_handler(signal.SIGINT, _sigint)
    loop.add_signal_handler(signal.SIGTERM, _sigint)

    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
    clients: list[asyncio.StreamWriter] = []

    server = await asyncio.start_server(
        lambda r, w: _handle_client(r, w, clients),
        host=RELAY_BIND, port=RELAY_PORT,
    )
    log.info("Relay listening on %s:%d. Waiting for clients…", RELAY_BIND, RELAY_PORT)

    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_hid_supervisor(queue))
            tg.create_task(_broadcast(queue, clients))
            # Wait for signal
            await asyncio.Event().wait()
    except asyncio.CancelledError:
        pass

    # Shutdown: close all clients, then the server
    for writer in list(clients):
        _remove_client(clients, writer)
    server.close()
    await server.wait_closed()
    log.info("Relay stopped.")


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
