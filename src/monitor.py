"""
Console monitor for the XP-Pen ACK05 Wireless Shortcut Remote.

Prints human-readable key and dial events to stdout and sends commands to
Home Assistant media players based on key presses:

    [14:23:01.412]  KEY 1 pressed    → Select device (Bedroom)
    [14:23:01.850]  KEY 4 pressed    → Play/Pause on selected device
    [14:23:04.100]  DIAL clockwise   → Volume up on selected device

Supports per-device key/dial mappings: each device in ha_config.json can
define its own key_mapping and dial_mapping. Falls back to global mappings.

Retries automatically when the device is disconnected (wireless sleep/dropout).
Exit cleanly with Ctrl-C.

Environment variables:
    LOG_LEVEL     Python logging level (default: INFO)
    HA_HOST       Home Assistant hostname or IP (e.g., 192.168.1.100)
    HA_PORT       Home Assistant port (default: 8123)
    HA_SSL        Use HTTPS (true/false, default: false). Falls back to HTTP.
    HA_TOKEN      Long-lived access token (from Home Assistant UI)
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from ha_client import HomeAssistantClient
from hid_reader import ACK05Reader, DialEvent, DialPressEvent, KeyEvent

load_dotenv()

logging.basicConfig(
    stream=sys.stderr,
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("monitor")

RETRY_DELAY = 3.0   # seconds between reconnect attempts
LONG_PRESS_THRESHOLD = 0.5  # seconds; presses >= this duration are "long presses"

# Dial debouncing: accumulate deltas over this window (seconds) before dispatching
DIAL_DEBOUNCE_WINDOW = 0.1

# Source name display mapping
_SOURCE_DISPLAY_NAMES: dict[str, str] = {
    "tv": "HDMI",
    "optical": "Optical",
    "analog": "Aux",
    "usb": "USB",
    "wifi": "WiFi",
    "bluetooth": "Bluetooth",
}


def _ts(epoch: float) -> str:
    t = time.localtime(epoch)
    ms = int((epoch % 1) * 1000)
    return f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}.{ms:03d}"


class ACK05Monitor:
    """Monitors ACK05 events and dispatches actions to Home Assistant.

    Encapsulates all state that was previously module-level globals,
    making the class testable and the state lifecycle explicit.
    """

    def __init__(self) -> None:
        self._last_key_pressed: int = 0
        self._current_device_index: int = 0
        self._media_players: list[dict[str, Any]] = []
        self._key_mapping: dict[str, Any] = {}
        self._dial_mapping: dict[str, Any] = {}
        self._ha_client: HomeAssistantClient | None = None
        self._current_app_index: dict[str, int] = {}

        # Dial debounce state
        self._dial_accumulator: float = 0.0
        self._dial_last_flush: float = 0.0
        self._dial_entity_id: str | None = None

        # Dispatch table: maps action names to handler methods
        self._dispatch: dict[str, Callable[[str, dict[str, Any]], None]] = {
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
        """Load Home Assistant configuration from ha_config.json.

        Returns:
            True if successful, False otherwise
        """
        config_path = Path(__file__).parent / "ha_config.json"

        if not config_path.exists():
            log.error(f"Config file not found: {config_path}")
            return False

        try:
            with open(config_path) as f:
                config = json.load(f)

            self._media_players = config.get("media_players", [])
            self._key_mapping = config.get("key_mapping", {})
            self._dial_mapping = config.get("dial_mapping", {})

            # Validate required fields on each device
            for i, device in enumerate(self._media_players):
                if "entity_id" not in device or "name" not in device:
                    log.error("Device %d missing required field (entity_id or name): %s", i, device)
                    return False

            log.info(f"Loaded {len(self._media_players)} media player(s) from config")
            return True

        except Exception as e:
            log.error(f"Failed to load config: {e}")
            return False

    def init_ha_client(self) -> bool:
        """Initialize Home Assistant client from environment variables.

        Returns:
            True if successful, False otherwise
        """
        ha_host = os.getenv("HA_HOST")
        ha_port = os.getenv("HA_PORT", "8123")
        ha_token = os.getenv("HA_TOKEN")
        ha_ssl = os.getenv("HA_SSL", "false").lower() in ("true", "1", "yes")

        if not ha_host or not ha_token:
            log.warning("HA_HOST and HA_TOKEN not set. Home Assistant disabled.")
            return False

        try:
            self._ha_client = HomeAssistantClient(
                host=ha_host,
                port=int(ha_port),
                token=ha_token,
                use_ssl=ha_ssl,
            )
            log.info(f"Home Assistant client initialized: {ha_host}:{ha_port} (SSL={ha_ssl})")
            return True
        except Exception as e:
            log.error(f"Failed to initialize HA client: {e}")
            return False

    # ── Device selection ───────────────────────────────────────────────────

    def _get_current_device(self) -> dict[str, Any] | None:
        """Get the current selected media player device."""
        if not self._media_players:
            return None
        return self._media_players[self._current_device_index % len(self._media_players)]

    def _select_device(self, key_index: int) -> None:
        """Select a media player device by key.

        Args:
            key_index: Key number (1-10)
        """
        for i, device in enumerate(self._media_players):
            if device.get("key") == key_index:
                self._current_device_index = i
                log.info(f"Selected device: {device['name']} ({device['entity_id']})")
                print(
                    f"[{_ts(time.time())}]  DEVICE SELECTED: {device['name']}",
                    flush=True,
                )

                # Turn on device if configured to auto-power-on
                if device.get("turn_on_if_off") and self._ha_client:
                    try:
                        state = self._ha_client.get_state(device["entity_id"])
                        if state.get("state") == "off":
                            log.info("%s is off, turning on...", device["name"])
                            self._ha_client.turn_on(device["entity_id"])
                            print(
                                f"[{_ts(time.time())}]  {device['name'].upper()} POWER: Turning on",
                                flush=True,
                            )
                    except Exception as e:
                        log.warning(f"Could not check/turn on {device['name']}: {e}")

                return

        log.warning(f"No device mapped to KEY {key_index}")

    # ── Per-device mapping resolution ──────────────────────────────────────

    def _get_key_config(self, key_index: int) -> dict[str, Any]:
        """Resolve key config, preferring per-device mapping over global."""
        device = self._get_current_device()
        key_str = str(key_index)

        # Try per-device mapping first
        if device and "key_mapping" in device:
            device_mapping = device["key_mapping"]
            if key_str in device_mapping:
                return device_mapping[key_str]

        # Fall back to global mapping
        return self._key_mapping.get(key_str, {})

    def _get_dial_config(self, direction: str) -> dict[str, Any]:
        """Resolve dial config, preferring per-device mapping over global."""
        device = self._get_current_device()

        # Try per-device mapping first
        if device and "dial_mapping" in device:
            device_mapping = device["dial_mapping"]
            if direction in device_mapping:
                return device_mapping[direction]

        # Fall back to global mapping
        return self._dial_mapping.get(direction, {})

    # ── Dispatch table handlers ────────────────────────────────────────────

    def _do_play_pause(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            self._ha_client.play_pause(entity_id)

    def _do_next_track(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            self._ha_client.next_track(entity_id)

    def _do_previous_track(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            self._ha_client.previous_track(entity_id)

    def _do_toggle_mute(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            self._ha_client.toggle_mute(entity_id)

    def _do_volume_up(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            self._ha_client.volume_up(entity_id)

    def _do_volume_down(self, entity_id: str, _config: dict[str, Any]) -> None:
        if self._ha_client:
            self._ha_client.volume_down(entity_id)

    def _do_select_source(self, entity_id: str, config: dict[str, Any]) -> None:
        """Select source. The source is passed via config (set by caller)."""
        source = config.get("_source")
        if source and self._ha_client:
            self._ha_client.select_source(entity_id, source)

    def _do_cycle_apps(self, entity_id: str, _config: dict[str, Any]) -> None:
        """Cycle through configured apps for a device."""
        device = self._get_current_device()
        if not device:
            return
        self._cycle_apps(entity_id, device)

    def _do_remote_command(self, entity_id: str, config: dict[str, Any]) -> None:
        """Send a remote command (e.g., KEY_UP, KEY_NETFLIX)."""
        device = self._get_current_device()
        remote_id = (device or {}).get("remote_entity_id", entity_id.replace("media_player.", "remote."))
        command = config.get("command")
        if command and self._ha_client:
            self._ha_client.send_remote_command(remote_id, command)

    def _do_reserved(self, _entity_id: str, _config: dict[str, Any]) -> None:
        log.debug("Reserved action")

    # ── App cycling ────────────────────────────────────────────────────────

    def _cycle_apps(self, entity_id: str, device_config: dict[str, Any]) -> None:
        """Cycle through configured apps for a device."""
        if not self._ha_client:
            log.warning("HA client not initialized, skipping app cycle")
            return

        apps = device_config.get("apps", [])
        if not apps:
            log.warning(f"No apps configured for {entity_id}")
            return

        # Check if device is on
        try:
            state = self._ha_client.get_state(entity_id)
            if state.get("state") == "off":
                log.info("Device is off, skipping app cycle")
                print(
                    f"[{_ts(time.time())}]  APP CYCLE: Skipped (device off)",
                    flush=True,
                )
                return
        except Exception as e:
            log.warning(f"Could not check device state: {e}")

        # Get current app index for this device.
        # Start at -1 so the first cycle selects apps[0] (the first configured app).
        # Subsequent cycles advance normally through the list.
        current_index = self._current_app_index.get(entity_id, -1)

        # Cycle to next app
        next_index = (current_index + 1) % len(apps)
        next_app = apps[next_index]

        # Update tracking
        self._current_app_index[entity_id] = next_index

        log.info(f"Cycling to app: {next_app} ({next_index + 1}/{len(apps)})")
        print(
            f"[{_ts(time.time())}]  APP CYCLE: {next_app} ({next_index + 1}/{len(apps)})",
            flush=True,
        )

        # Try select_source first, fall back to remote command if needed
        try:
            self._ha_client.select_source(entity_id, next_app)
        except Exception as e:
            log.warning(f"select_source failed, trying remote command: {e}")
            self._launch_app_via_remote(entity_id, next_app)

    def _launch_app_via_remote(self, entity_id: str, app_name: str) -> None:
        """Launch app using remote.send_command as fallback."""
        if not self._ha_client:
            return

        app_commands = {
            "Netflix": "KEY_NETFLIX",
            "Plex": "KEY_APPS",
            "Apple TV": "KEY_APPS",
        }

        if app_name in app_commands:
            try:
                remote_entity = entity_id.replace("media_player.", "remote.")
                self._ha_client.send_remote_command(remote_entity, app_commands[app_name])
                log.info(f"Launched {app_name} via remote command")
            except Exception as e:
                log.error(f"Failed to launch {app_name} via remote: {e}")
        else:
            log.warning(f"No remote command mapping for app: {app_name}")

    # ── Dial debouncing ────────────────────────────────────────────────────

    def _flush_dial_accumulator(self) -> None:
        """Flush accumulated dial delta using discrete volume_up/volume_down calls.

        Note: volume_up/volume_down internally sync from HA (read-modify-write),
        so rapid concurrent volume changes from other clients may still race.
        Each step is 2% (0.02), matching the default step in ha_client.py.
        """
        if abs(self._dial_accumulator) < 1e-9 or not self._ha_client:
            self._dial_accumulator = 0.0
            return

        entity_id = self._dial_entity_id
        if not entity_id:
            self._dial_accumulator = 0.0
            return

        # Convert accumulated delta to discrete volume_up/volume_down calls
        # Each step is 2% (0.02), matching the default step in ha_client.py
        step = 0.02
        steps = int(round(self._dial_accumulator / step))
        try:
            if steps > 0:
                for _ in range(steps):
                    self._ha_client.volume_up(entity_id, step=step)
            elif steps < 0:
                for _ in range(-steps):
                    self._ha_client.volume_down(entity_id, step=step)
            log.info(f"Dial flush: {entity_id} applied {steps:+d} step(s) (Δ{self._dial_accumulator:+.3f})")
        except Exception as e:
            log.error(f"Failed to flush dial accumulator: {e}")

        self._dial_accumulator = 0.0

    # ── Event handlers ─────────────────────────────────────────────────────

    def _handle_key_event(self, event: KeyEvent) -> None:
        """Handle a key press/release event."""
        if event.action == "pressed":
            self._last_key_pressed = event.index

            # Check if this is a device selection key
            device_keys = [d.get("key") for d in self._media_players]
            if event.index in device_keys:
                self._select_device(event.index)
                return

            # Otherwise, dispatch action on currently selected device
            current_device = self._get_current_device()
            if not current_device:
                log.warning("No device selected")
                print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  (no device)", flush=True)
                return

            key_config = self._get_key_config(event.index)
            action = key_config.get("action")
            if action:
                # Check if action requires device to be on
                if key_config.get("require_device_on", False):
                    try:
                        state = self._ha_client.get_state(current_device["entity_id"])
                        if state.get("state") == "off":
                            log.info(f"Device is off, skipping action: {action}")
                            print(
                                f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  "
                                f"({current_device['name']}: {action} - skipped, device off)",
                                flush=True,
                            )
                            return
                    except Exception as e:
                        log.warning(f"Could not check device state: {e}")
                        return  # Fail closed — skip action when state is unknown

                print(
                    f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  "
                    f"({current_device['name']}: {action})",
                    flush=True,
                )
                self._dispatch_action(action, current_device["entity_id"], key_config)
            else:
                print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed", flush=True)

        else:  # released
            # Detect long press and handle source selection
            is_long_press = event.duration >= LONG_PRESS_THRESHOLD
            current_device = self._get_current_device()

            if is_long_press and current_device:
                key_config = self._get_key_config(event.index)
                action = key_config.get("action")

                if action == "select_source":
                    source = key_config.get("long_source")
                    if source:
                        source_name = _SOURCE_DISPLAY_NAMES.get(source, source)
                        print(
                            f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released (long: {source_name})",
                            flush=True,
                        )
                        if self._ha_client:
                            self._ha_client.select_source(current_device["entity_id"], source)
                    else:
                        print(
                            f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released (long: no action)",
                            flush=True,
                        )
                    self._last_key_pressed = 0
                    return

            # Short press handling
            if current_device:
                key_config = self._get_key_config(event.index)
                action = key_config.get("action")

                if action == "select_source":
                    source = key_config.get("short_source")
                    if source:
                        source_name = _SOURCE_DISPLAY_NAMES.get(source, source)
                        print(
                            f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released ({source_name})",
                            flush=True,
                        )
                        if self._ha_client:
                            self._ha_client.select_source(current_device["entity_id"], source)

            self._last_key_pressed = 0
            print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released", flush=True)

    def _handle_dial_event(self, event: DialEvent) -> None:
        """Handle a dial rotation event with debouncing."""
        direction = "clockwise" if event.delta > 0 else "counter-clockwise"
        current_device = self._get_current_device()

        if not current_device:
            log.warning("No device selected")
            print(
                f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  (no device)",
                flush=True,
            )
            return

        dial_config = self._get_dial_config(direction)
        action = dial_config.get("action")

        if not action:
            print(
                f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}",
                flush=True,
            )
            return

        # For remote_command actions, dispatch immediately (no debounce needed)
        if action == "remote_command":
            print(
                f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  "
                f"({current_device['name']}: {action})",
                flush=True,
            )
            self._dispatch_action(action, current_device["entity_id"], dial_config)
            return

        # For volume actions, use debounced accumulator
        now = time.monotonic()
        entity_id = current_device["entity_id"]

        # Flush if entity changed or window expired
        if self._dial_entity_id != entity_id or (now - self._dial_last_flush) > DIAL_DEBOUNCE_WINDOW:
            self._flush_dial_accumulator()

        step = 0.02  # 2% per tick
        self._dial_accumulator += step if event.delta > 0 else -step
        self._dial_entity_id = entity_id
        self._dial_last_flush = now

        print(
            f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  "
            f"({current_device['name']}: {action}, acc={self._dial_accumulator:+.3f})",
            flush=True,
        )

    def _handle_dial_press_event(self, event: DialPressEvent) -> None:
        """Handle a dial center press event."""
        dial_config = self._get_dial_config("press")
        action = dial_config.get("action")
        if action and action != "reserved":
            current_device = self._get_current_device()
            if current_device:
                self._dispatch_action(action, current_device["entity_id"], dial_config)
                print(
                    f"[{_ts(event.timestamp)}]  DIAL   press  "
                    f"({current_device['name']}: {action})",
                    flush=True,
                )
            else:
                print(f"[{_ts(event.timestamp)}]  DIAL   press  (no device)", flush=True)
        else:
            print(f"[{_ts(event.timestamp)}]  DIAL   press  {event.action}", flush=True)

    def _handle_event(self, event: KeyEvent | DialEvent | DialPressEvent) -> None:
        """Dispatch event to appropriate handler."""
        if isinstance(event, KeyEvent):
            self._handle_key_event(event)
        elif isinstance(event, DialEvent):
            self._handle_dial_event(event)
        elif isinstance(event, DialPressEvent):
            self._handle_dial_press_event(event)

    def _dispatch_action(self, action: str, entity_id: str, config: dict[str, Any]) -> None:
        """Dispatch an action using the dispatch table.

        Args:
            action: Action name (e.g., "play_pause", "volume_up")
            entity_id: Target media player entity ID
            config: Key/dial configuration dict
        """
        if not self._ha_client:
            log.warning(f"HA client not initialized, skipping action: {action}")
            return

        handler = self._dispatch.get(action)
        if handler:
            handler(entity_id, config)
        else:
            log.warning(f"Unknown action: {action}")

    # ── Main loop ──────────────────────────────────────────────────────────

    def run(self, shutdown: list[bool]) -> None:
        """Main event loop. Reads HID events and dispatches to HA.

        Args:
            shutdown: Mutable flag for graceful shutdown via signal handler.
        """
        reader = ACK05Reader()

        # Load configuration
        if not self.load_config():
            log.error("Failed to load configuration. Exiting.")
            return

        # Initialize Home Assistant client
        self.init_ha_client()

        while not shutdown[0]:
            log.info("Scanning for XP-Pen ACK05 (VID 28BD / PID 0202)…")
            count = reader.start()

            if count == 0:
                log.warning(
                    "Device not found. Is the USB receiver plugged in (and attached via "
                    "USB/IP if running in a container)? Retrying in %.0fs…",
                    RETRY_DELAY,
                )
                reader.stop()  # Clean up threads from the failed start()
                time.sleep(RETRY_DELAY)
                continue

            # Reset key tracking state for new session (but NOT device selection)
            self._last_key_pressed = 0

            log.info("Listening on %d HID interface(s). Press Ctrl-C to exit.", count)

            try:
                while not shutdown[0]:
                    event = reader.read(timeout=0.2)
                    if event is None:
                        # Check that device is still connected
                        if not reader.is_device_present():
                            log.warning("Device disconnected.")
                            break
                        # Flush dial accumulator periodically
                        now = time.monotonic()
                        if abs(self._dial_accumulator) >= 1e-9 and (now - self._dial_last_flush) > DIAL_DEBOUNCE_WINDOW:
                            self._flush_dial_accumulator()
                        continue
                    self._handle_event(event)
            finally:
                # Flush any remaining dial accumulator before stopping
                self._flush_dial_accumulator()
                reader.stop()

            if not shutdown[0]:
                log.info("Reconnecting in %.0fs…", RETRY_DELAY)
                time.sleep(RETRY_DELAY)

    def cleanup(self) -> None:
        """Clean up resources (close HA client session)."""
        if self._ha_client:
            self._ha_client.close()


def main() -> None:
    monitor = ACK05Monitor()
    shutdown: list[bool] = [False]

    def _handle(_sig: int, _frame: Any) -> None:
        log.info("Shutting down…")
        shutdown[0] = True

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)

    try:
        monitor.run(shutdown)
    finally:
        monitor.cleanup()

    log.info("Monitor stopped.")


if __name__ == "__main__":
    main()
