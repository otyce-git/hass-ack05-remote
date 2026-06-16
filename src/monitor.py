"""
Console monitor for the XP-Pen ACK05 Wireless Shortcut Remote.

Async event loop that reads HID events and dispatches actions to Home Assistant.
Uses a state machine for device lifecycle: DISCONNECTED → SCANNING → CONNECTED.

Supports per-device key/dial mappings with fallback to global mappings.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import time
from enum import Enum, auto
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from ha_client import HomeAssistantClient, CircuitBreakerOpenError
from hid_reader import ACK05Reader, DialEvent, DialPressEvent, KeyEvent

load_dotenv()

logging.basicConfig(
    stream=sys.stderr,
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("monitor")

RETRY_DELAY = 3.0
LONG_PRESS_THRESHOLD = 0.5
DIAL_DEBOUNCE_WINDOW = 0.1

_SOURCE_DISPLAY_NAMES: dict[str, str] = {
    "tv": "HDMI", "optical": "Optical", "analog": "Aux",
    "usb": "USB", "wifi": "WiFi", "bluetooth": "Bluetooth",
}


class DeviceState(Enum):
    DISCONNECTED = auto()
    SCANNING = auto()
    CONNECTED = auto()


def _ts(epoch: float) -> str:
    t = time.localtime(epoch)
    ms = int((epoch % 1) * 1000)
    return f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}.{ms:03d}"


class ACK05Monitor:
    """Async monitor for ACK05 events with state-machine lifecycle."""

    def __init__(self) -> None:
        self._last_key_pressed: int = 0
        self._current_device_index: int = 0
        self._media_players: list[dict[str, Any]] = []
        self._key_mapping: dict[str, Any] = {}
        self._dial_mapping: dict[str, Any] = {}
        self._ha_client: HomeAssistantClient | None = None
        self._current_app_index: dict[str, int] = {}
        self._state = DeviceState.DISCONNECTED

        # Dial debounce state
        self._dial_accumulator: float = 0.0
        self._dial_last_flush: float = 0.0
        self._dial_entity_id: str | None = None

        # Dispatch table
        self._dispatch: dict[str, Callable[..., Any]] = {
            "play_pause": self._do_play_pause,
            "next_track": self._do_next_track,
            "previous_track": self._do_previous_track,
            "toggle_mute": self._do_toggle_mute,
            "volume_up": self._do_volume_up,
            "volume_down": self._do_volume_down,
            "select_source": self._do_select_source,
            "cycle_apps": self._do_cycle_apps,
            "remote_command": self._do_remote_command,
            "reserved": self._do_reserved,
        }

    # ── Configuration ──────────────────────────────────────────────────────

    def load_config(self) -> bool:
        config_path = Path(__file__).parent / "ha_config.json"
        if not config_path.exists():
            log.error("Config file not found: %s", config_path)
            return False

        try:
            with open(config_path) as f:
                config = json.load(f)

            self._media_players = config.get("media_players", [])
            self._key_mapping = config.get("key_mapping", {})
            self._dial_mapping = config.get("dial_mapping", {})

            for i, device in enumerate(self._media_players):
                if "entity_id" not in device or "name" not in device:
                    log.error("Device %d missing required field: %s", i, device)
                    return False

            log.info("Loaded %d media player(s) from config", len(self._media_players))
            return True
        except Exception as e:
            log.error("Failed to load config: %s", e)
            return False

    # ── Device selection ───────────────────────────────────────────────────

    def _get_current_device(self) -> dict[str, Any] | None:
        if not self._media_players:
            return None
        return self._media_players[self._current_device_index % len(self._media_players)]

    async def _select_device(self, key_index: int) -> None:
        for i, device in enumerate(self._media_players):
            if device.get("key") == key_index:
                self._current_device_index = i
                log.info("Selected device: %s (%s)", device["name"], device["entity_id"])
                print(f"[{_ts(time.time())}]  DEVICE SELECTED: {device['name']}", flush=True)

                if device.get("turn_on_if_off") and self._ha_client:
                    try:
                        state = await self._ha_client.get_state(device["entity_id"])
                        if state.get("state") == "off":
                            log.info("%s is off, turning on...", device["name"])
                            await self._ha_client.turn_on(device["entity_id"])
                            print(f"[{_ts(time.time())}]  {device['name'].upper()} POWER: Turning on", flush=True)
                    except Exception as e:
                        log.warning("Could not check/turn on %s: %s", device["name"], e)
                return

        log.warning("No device mapped to KEY %d", key_index)

    # ── Mapping resolution ─────────────────────────────────────────────────

    def _get_key_config(self, key_index: int) -> dict[str, Any]:
        device = self._get_current_device()
        key_str = str(key_index)
        if device and "key_mapping" in device:
            if key_str in device["key_mapping"]:
                return device["key_mapping"][key_str]
        return self._key_mapping.get(key_str, {})

    def _get_dial_config(self, direction: str) -> dict[str, Any]:
        device = self._get_current_device()
        if device and "dial_mapping" in device:
            if direction in device["dial_mapping"]:
                return device["dial_mapping"][direction]
        return self._dial_mapping.get(direction, {})

    # ── Dispatch handlers ──────────────────────────────────────────────────

    async def _do_play_pause(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            await self._ha_client.play_pause(entity_id)

    async def _do_next_track(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            await self._ha_client.next_track(entity_id)

    async def _do_previous_track(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            await self._ha_client.previous_track(entity_id)

    async def _do_toggle_mute(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            await self._ha_client.toggle_mute(entity_id)

    async def _do_volume_up(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            await self._ha_client.volume_up(entity_id)

    async def _do_volume_down(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            await self._ha_client.volume_down(entity_id)

    async def _do_select_source(self, entity_id: str, config: dict[str, Any]) -> None:
        source = config.get("_source")
        if source and self._ha_client:
            await self._ha_client.select_source(entity_id, source)

    async def _do_cycle_apps(self, entity_id: str, _config: dict[str, Any]) -> None:
        device = self._get_current_device()
        if device:
            await self._cycle_apps(entity_id, device)

    async def _do_remote_command(self, entity_id: str, config: dict[str, Any]) -> None:
        device = self._get_current_device()
        remote_id = (device or {}).get("remote_entity_id",
                                        entity_id.replace("media_player.", "remote."))
        command = config.get("command")
        if command and self._ha_client:
            await self._ha_client.send_remote_command(remote_id, command)

    async def _do_reserved(self, _entity_id: str, _config: dict[str, Any]) -> None:
        log.debug("Reserved action")

    # ── App cycling ────────────────────────────────────────────────────────

    async def _cycle_apps(self, entity_id: str, device_config: dict[str, Any]) -> None:
        if not self._ha_client:
            return

        apps = device_config.get("apps", [])
        if not apps:
            log.warning("No apps configured for %s", entity_id)
            return

        try:
            state = await self._ha_client.get_state(entity_id)
            if state.get("state") == "off":
                log.info("Device is off, skipping app cycle")
                print(f"[{_ts(time.time())}]  APP CYCLE: Skipped (device off)", flush=True)
                return
        except Exception as e:
            log.warning("Could not check device state: %s", e)

        current_index = self._current_app_index.get(entity_id, -1)
        next_index = (current_index + 1) % len(apps)
        next_app = apps[next_index]
        self._current_app_index[entity_id] = next_index

        log.info("Cycling to app: %s (%d/%d)", next_app, next_index + 1, len(apps))
        print(f"[{_ts(time.time())}]  APP CYCLE: {next_app} ({next_index + 1}/{len(apps)})", flush=True)

        try:
            await self._ha_client.select_source(entity_id, next_app)
        except Exception as e:
            log.warning("select_source failed, trying remote command: %s", e)
            await self._launch_app_via_remote(entity_id, next_app)

    async def _launch_app_via_remote(self, entity_id: str, app_name: str) -> None:
        if not self._ha_client:
            return
        app_commands = {"Netflix": "KEY_NETFLIX", "Plex": "KEY_APPS", "Apple TV": "KEY_APPS"}
        if app_name in app_commands:
            try:
                remote_entity = entity_id.replace("media_player.", "remote.")
                await self._ha_client.send_remote_command(remote_entity, app_commands[app_name])
                log.info("Launched %s via remote command", app_name)
            except Exception as e:
                log.error("Failed to launch %s via remote: %s", app_name, e)
        else:
            log.warning("No remote command mapping for app: %s", app_name)

    # ── Dial debouncing ────────────────────────────────────────────────────

    async def _flush_dial_accumulator(self) -> None:
        """Flush accumulated dial delta using native HA volume_up/volume_down.

        Each call is a single atomic relative volume adjustment — no
        read-modify-write race condition.
        """
        if abs(self._dial_accumulator) < 1e-9 or not self._ha_client:
            self._dial_accumulator = 0.0
            return

        entity_id = self._dial_entity_id
        if not entity_id:
            self._dial_accumulator = 0.0
            return

        step = 0.02
        steps = int(round(self._dial_accumulator / step))
        try:
            if steps > 0:
                for _ in range(steps):
                    await self._ha_client.volume_up(entity_id)
            elif steps < 0:
                for _ in range(-steps):
                    await self._ha_client.volume_down(entity_id)
            log.info("Dial flush: %s applied %+d step(s) (Δ%+.3f)",
                      entity_id, steps, self._dial_accumulator)
        except CircuitBreakerOpenError:
            log.warning("Dial flush skipped — HA unreachable (circuit breaker open)")
        except Exception as e:
            log.error("Failed to flush dial accumulator: %s", e)

        self._dial_accumulator = 0.0

    # ── Event handlers ─────────────────────────────────────────────────────

    async def _handle_key_event(self, event: KeyEvent) -> None:
        if event.action == "pressed":
            self._last_key_pressed = event.index

            device_keys = [d.get("key") for d in self._media_players]
            if event.index in device_keys:
                await self._select_device(event.index)
                return

            current_device = self._get_current_device()
            if not current_device:
                log.warning("No device selected")
                print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  (no device)", flush=True)
                return

            key_config = self._get_key_config(event.index)
            action = key_config.get("action")
            if action:
                if key_config.get("require_device_on", False):
                    try:
                        state = await self._ha_client.get_state(current_device["entity_id"]) if self._ha_client else {}
                        if state.get("state") == "off":
                            log.info("Device is off, skipping action: %s", action)
                            print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  "
                                  f"({current_device['name']}: {action} - skipped, device off)", flush=True)
                            return
                    except Exception as e:
                        log.warning("Could not check device state: %s", e)
                        return

                print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  "
                      f"({current_device['name']}: {action})", flush=True)
                await self._dispatch_action(action, current_device["entity_id"], key_config)
            else:
                print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed", flush=True)

        else:  # released
            is_long_press = event.duration >= LONG_PRESS_THRESHOLD
            current_device = self._get_current_device()

            if is_long_press and current_device:
                key_config = self._get_key_config(event.index)
                action = key_config.get("action")
                if action == "select_source":
                    source = key_config.get("long_source")
                    if source:
                        source_name = _SOURCE_DISPLAY_NAMES.get(source, source)
                        print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released (long: {source_name})", flush=True)
                        if self._ha_client:
                            await self._ha_client.select_source(current_device["entity_id"], source)
                    else:
                        print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released (long: no action)", flush=True)
                    self._last_key_pressed = 0
                    return

            if current_device:
                key_config = self._get_key_config(event.index)
                action = key_config.get("action")
                if action == "select_source":
                    source = key_config.get("short_source")
                    if source:
                        source_name = _SOURCE_DISPLAY_NAMES.get(source, source)
                        print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released ({source_name})", flush=True)
                        if self._ha_client:
                            await self._ha_client.select_source(current_device["entity_id"], source)

            self._last_key_pressed = 0
            print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released", flush=True)

    async def _handle_dial_event(self, event: DialEvent) -> None:
        direction = "clockwise" if event.delta > 0 else "counter-clockwise"
        current_device = self._get_current_device()

        if not current_device:
            log.warning("No device selected")
            print(f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  (no device)", flush=True)
            return

        dial_config = self._get_dial_config(direction)
        action = dial_config.get("action")

        if not action:
            print(f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}", flush=True)
            return

        if action == "remote_command":
            print(f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  "
                  f"({current_device['name']}: {action})", flush=True)
            await self._dispatch_action(action, current_device["entity_id"], dial_config)
            return

        now = time.monotonic()
        entity_id = current_device["entity_id"]

        if self._dial_entity_id != entity_id or (now - self._dial_last_flush) > DIAL_DEBOUNCE_WINDOW:
            await self._flush_dial_accumulator()

        step = 0.02
        self._dial_accumulator += step if event.delta > 0 else -step
        self._dial_entity_id = entity_id
        self._dial_last_flush = now

        print(f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  "
              f"({current_device['name']}: {action}, acc={self._dial_accumulator:+.3f})", flush=True)

    async def _handle_dial_press_event(self, event: DialPressEvent) -> None:
        dial_config = self._get_dial_config("press")
        action = dial_config.get("action")
        if action and action != "reserved":
            current_device = self._get_current_device()
            if current_device:
                await self._dispatch_action(action, current_device["entity_id"], dial_config)
                print(f"[{_ts(event.timestamp)}]  DIAL   press  ({current_device['name']}: {action})", flush=True)
            else:
                print(f"[{_ts(event.timestamp)}]  DIAL   press  (no device)", flush=True)
        else:
            print(f"[{_ts(event.timestamp)}]  DIAL   press  {event.action}", flush=True)

    async def _handle_event(self, event: KeyEvent | DialEvent | DialPressEvent) -> None:
        if isinstance(event, KeyEvent):
            await self._handle_key_event(event)
        elif isinstance(event, DialEvent):
            await self._handle_dial_event(event)
        elif isinstance(event, DialPressEvent):
            await self._handle_dial_press_event(event)

    async def _dispatch_action(self, action: str, entity_id: str, config: dict[str, Any]) -> None:
        if not self._ha_client:
            log.warning("HA client not initialized, skipping action: %s", action)
            return

        handler = self._dispatch.get(action)
        if handler:
            try:
                await handler(entity_id, config)
            except CircuitBreakerOpenError:
                log.warning("Action '%s' skipped — HA unreachable (circuit breaker open)", action)
            except Exception as e:
                log.error("Action '%s' failed: %s", action, e)
        else:
            log.warning("Unknown action: %s", action)

    # ── State machine ──────────────────────────────────────────────────────

    async def _init_ha_client(self) -> None:
        """Lazy-init HA client on first use."""
        if self._ha_client is not None:
            return

        ha_host = os.getenv("HA_HOST")
        ha_port = os.getenv("HA_PORT", "8123")
        ha_token = os.getenv("HA_TOKEN")
        ha_ssl = os.getenv("HA_SSL", "false").lower() in ("true", "1", "yes")

        if not ha_host or not ha_token:
            log.warning("HA_HOST and HA_TOKEN not set. Home Assistant disabled.")
            return

        self._ha_client = HomeAssistantClient(
            host=ha_host, port=int(ha_port), token=ha_token, use_ssl=ha_ssl,
        )
        log.info("Home Assistant client initialized: %s:%s (SSL=%s)", ha_host, ha_port, ha_ssl)

    async def run(self) -> None:
        """Main event loop with state machine."""
        if not self.load_config():
            log.error("Failed to load configuration. Exiting.")
            return

        # HA client is lazy-initialized on first action, but we create the
        # object eagerly so the monitor knows HA is configured.
        ha_host = os.getenv("HA_HOST")
        ha_token = os.getenv("HA_TOKEN")
        if ha_host and ha_token:
            ha_port = os.getenv("HA_PORT", "8123")
            ha_ssl = os.getenv("HA_SSL", "false").lower() in ("true", "1", "yes")
            self._ha_client = HomeAssistantClient(
                host=ha_host, port=int(ha_port), token=ha_token, use_ssl=ha_ssl,
            )
            log.info("HA client ready (lazy connect): %s:%s", ha_host, ha_port)

        while True:
            # ── SCANNING ───────────────────────────────────────────────────
            self._state = DeviceState.SCANNING
            log.info("Scanning for XP-Pen ACK05 (VID 28BD / PID 0202)…")

            reader = ACK05Reader()
            count = await reader.start()

            if count == 0:
                # ── DISCONNECTED ───────────────────────────────────────────
                self._state = DeviceState.DISCONNECTED
                log.warning("Device not found. Retrying in %.0fs…", RETRY_DELAY)
                await reader.stop()
                await asyncio.sleep(RETRY_DELAY)
                continue

            # ── CONNECTED ──────────────────────────────────────────────────
            self._state = DeviceState.CONNECTED
            self._last_key_pressed = 0
            log.info("Listening on %d HID interface(s). Press Ctrl-C to exit.", count)

            try:
                while True:
                    try:
                        event = await asyncio.wait_for(reader.read(), timeout=0.2)
                    except asyncio.TimeoutError:
                        if not await reader.is_device_present():
                            log.warning("Device disconnected.")
                            break
                        # Flush dial accumulator periodically
                        now = time.monotonic()
                        if abs(self._dial_accumulator) >= 1e-9 and \
                           (now - self._dial_last_flush) > DIAL_DEBOUNCE_WINDOW:
                            await self._flush_dial_accumulator()
                        continue
                    await self._handle_event(event)
            finally:
                await self._flush_dial_accumulator()
                await reader.stop()

            self._state = DeviceState.DISCONNECTED
            log.info("Reconnecting in %.0fs…", RETRY_DELAY)
            await asyncio.sleep(RETRY_DELAY)

    async def cleanup(self) -> None:
        if self._ha_client:
            await self._ha_client.close()
            self._ha_client = None


async def main_async() -> None:
    monitor = ACK05Monitor()
    main_task = asyncio.create_task(monitor.run())

    def _handle() -> None:
        log.info("Shutting down…")
        main_task.cancel()

    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGINT, _handle)
    loop.add_signal_handler(signal.SIGTERM, _handle)

    try:
        await main_task
    except asyncio.CancelledError:
        pass
    finally:
        await monitor.cleanup()

    log.info("Monitor stopped.")


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
