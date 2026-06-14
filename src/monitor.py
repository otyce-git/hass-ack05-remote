"""
Console monitor for the XP-Pen ACK05 Wireless Shortcut Remote.

Prints human-readable key and dial events to stdout and sends commands to
Home Assistant media players based on key presses:

    [14:23:01.412]  KEY 1 pressed    → Select device (Bedroom)
    [14:23:01.850]  KEY 4 pressed    → Play/Pause on selected device
    [14:23:04.100]  DIAL clockwise   → Volume up on selected device

Retries automatically when the device is disconnected (wireless sleep/dropout).
Exit cleanly with Ctrl-C.

Environment variables:
    LOG_LEVEL     Python logging level (default: INFO)
    HA_HOST       Home Assistant hostname or IP (e.g., 192.168.1.100)
    HA_PORT       Home Assistant port (default: 8123)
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
_last_key_pressed: int = 0
_current_device_index: int = 0
_media_players: list[dict] = []
_key_mapping: dict = {}
_dial_mapping: dict = {}
_ha_client: HomeAssistantClient | None = None
_current_app_index: dict[str, int] = {}  # Track current app per device


def _ts(epoch: float) -> str:
    t = time.localtime(epoch)
    ms = int((epoch % 1) * 1000)
    return f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}.{ms:03d}"


def _load_config() -> bool:
    """Load Home Assistant configuration from ha_config.json.

    Returns:
        True if successful, False otherwise
    """
    global _media_players, _key_mapping, _dial_mapping

    config_path = Path(__file__).parent / "ha_config.json"

    if not config_path.exists():
        log.error(f"Config file not found: {config_path}")
        return False

    try:
        with open(config_path) as f:
            config = json.load(f)

        _media_players = config.get("media_players", [])
        _key_mapping = config.get("key_mapping", {})
        _dial_mapping = config.get("dial_mapping", {})

        log.info(f"Loaded {len(_media_players)} media player(s) from config")
        return True

    except Exception as e:
        log.error(f"Failed to load config: {e}")
        return False


def _init_ha_client() -> bool:
    """Initialize Home Assistant client from environment variables.

    Returns:
        True if successful, False otherwise
    """
    global _ha_client

    ha_host = os.getenv("HA_HOST")
    ha_port = os.getenv("HA_PORT", "8123")
    ha_token = os.getenv("HA_TOKEN")

    if not ha_host or not ha_token:
        log.warning("HA_HOST and HA_TOKEN not set. Home Assistant disabled.")
        return False

    try:
        _ha_client = HomeAssistantClient(host=ha_host, port=int(ha_port), token=ha_token)
        log.info(f"Home Assistant client initialized: {ha_host}:{ha_port}")
        return True
    except Exception as e:
        log.error(f"Failed to initialize HA client: {e}")
        return False


def _get_current_device() -> dict | None:
    """Get the current selected media player device.

    Returns:
        Media player dict or None if no devices available
    """
    if not _media_players:
        return None
    return _media_players[_current_device_index % len(_media_players)]


def _select_device(key_index: int) -> None:
    """Select a media player device by key.

    Args:
        key_index: Key number (1-10)
    """
    global _current_device_index

    # Find device by key number
    for i, device in enumerate(_media_players):
        if device.get("key") == key_index:
            _current_device_index = i
            log.info(f"Selected device: {device['name']} ({device['entity_id']})")
            print(
                f"[{_ts(time.time())}]  DEVICE SELECTED: {device['name']}",
                flush=True,
            )
            
            # Turn on TV if it's off (only for key 2)
            if key_index == 2 and _ha_client:
                try:
                    state = _ha_client.get_state(device["entity_id"])
                    if state.get("state") == "off":
                        log.info(f"TV is off, turning on...")
                        _ha_client.turn_on(device["entity_id"])
                        print(
                            f"[{_ts(time.time())}]  TV POWER: Turning on",
                            flush=True,
                        )
                except Exception as e:
                    log.warning(f"Could not check/turn on TV: {e}")
            
            return

    log.warning(f"No device mapped to KEY {key_index}")


def _cycle_apps(entity_id: str, device_config: dict) -> None:
    """Cycle through configured apps for a device.

    Args:
        entity_id: Target media player entity ID
        device_config: Device configuration with apps list
    """
    if not _ha_client:
        log.warning("HA client not initialized, skipping app cycle")
        return

    apps = device_config.get("apps", [])
    if not apps:
        log.warning(f"No apps configured for {entity_id}")
        return

    # Check if device is on
    try:
        state = _ha_client.get_state(entity_id)
        if state.get("state") == "off":
            log.info(f"Device is off, skipping app cycle")
            print(
                f"[{_ts(time.time())}]  APP CYCLE: Skipped (device off)",
                flush=True,
            )
            return
    except Exception as e:
        log.warning(f"Could not check device state: {e}")

    # Get current app index for this device
    current_index = _current_app_index.get(entity_id, -1)

    # Cycle to next app
    next_index = (current_index + 1) % len(apps)
    next_app = apps[next_index]

    # Update tracking
    _current_app_index[entity_id] = next_index

    # Select the app
    log.info(f"Cycling to app: {next_app} ({next_index + 1}/{len(apps)})")
    print(
        f"[{_ts(time.time())}]  APP CYCLE: {next_app} ({next_index + 1}/{len(apps)})",
        flush=True,
    )

    # Try select_source first, fall back to remote command if needed
    try:
        _ha_client.select_source(entity_id, next_app)
    except Exception as e:
        log.warning(f"select_source failed, trying remote command: {e}")
        # Fallback to remote command
        _launch_app_via_remote(entity_id, next_app)


def _launch_app_via_remote(entity_id: str, app_name: str) -> None:
    """Launch app using remote.send_command as fallback.

    Args:
        entity_id: Target media player entity ID
        app_name: Name of the app to launch
    """
    if not _ha_client:
        log.warning("HA client not initialized, cannot launch app via remote")
        return

    # Map app names to remote commands
    # These are common Samsung TV remote keys for apps
    app_commands = {
        'Netflix': 'KEY_NETFLIX',
        'Plex': 'KEY_APPS',  # Opens app launcher, user needs to navigate
        'Apple TV': 'KEY_APPS'  # Opens app launcher, user needs to navigate
    }

    if app_name in app_commands:
        try:
            # Try to use remote.tv entity
            remote_entity = entity_id.replace('media_player.', 'remote.')
            _ha_client.send_remote_command(remote_entity, app_commands[app_name])
            log.info(f"Launched {app_name} via remote command")
        except Exception as e:
            log.error(f"Failed to launch {app_name} via remote: {e}")
    else:
        log.warning(f"No remote command mapping for app: {app_name}")


def _dispatch_action(action: str, entity_id: str, press_type: str = "short", device_config: dict = None) -> None:
    """Dispatch an action to Home Assistant.

    Args:
        action: Action name (e.g., "play_pause", "volume_up", "select_source")
        entity_id: Target media player entity ID
        press_type: "short" or "long" (for select_source with short_source/long_source)
        device_config: Device configuration dict (required for cycle_apps)
    """
    if not _ha_client:
        log.warning(f"HA client not initialized, skipping action: {action}")
        return

    if action == "play_pause":
        _ha_client.play_pause(entity_id)
    elif action == "next_track":
        _ha_client.next_track(entity_id)
    elif action == "previous_track":
        _ha_client.previous_track(entity_id)
    elif action == "toggle_mute":
        _ha_client.toggle_mute(entity_id)
    elif action == "volume_up":
        _ha_client.volume_up(entity_id)
    elif action == "volume_down":
        _ha_client.volume_down(entity_id)
    elif action == "select_source":
        # Note: caller should pass source via the mapping
        log.debug(f"select_source action without source source specified")
    elif action == "cycle_apps":
        if device_config:
            _cycle_apps(entity_id, device_config)
        else:
            log.warning("cycle_apps action requires device_config")
    elif action == "reserved":
        log.debug(f"Reserved action: {action}")
    else:
        log.warning(f"Unknown action: {action}")


def _handle_key_event(event: KeyEvent) -> None:
    """Handle a key press/release event.

    Args:
        event: KeyEvent instance
    """
    global _last_key_pressed

    if event.action == "pressed":
        _last_key_pressed = event.index

        # Check if this is a device selection key
        device_keys = [d.get("key") for d in _media_players]
        if event.index in device_keys:
            _select_device(event.index)
            return

        # Otherwise, dispatch action on currently selected device
        current_device = _get_current_device()
        if not current_device:
            log.warning("No device selected")
            print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  (no device)", flush=True)
            return

        action = _key_mapping.get(str(event.index), {}).get("action")
        if action:
            # Check if action requires device to be on
            action_config = _key_mapping.get(str(event.index), {})
            if action_config.get("require_device_on", False):
                try:
                    state = _ha_client.get_state(current_device["entity_id"])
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
            
            print(
                f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed  "
                f"({current_device['name']}: {action})",
                flush=True,
            )
            _dispatch_action(action, current_device["entity_id"], device_config=current_device)
        else:
            print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  pressed", flush=True)

    else:  # released
        # Detect long press and handle source selection
        is_long_press = event.duration >= LONG_PRESS_THRESHOLD
        current_device = _get_current_device()
        
        if is_long_press and current_device:
            key_config = _key_mapping.get(str(event.index), {})
            action = key_config.get("action")
            
            if action == "select_source":
                source = key_config.get("long_source")
                if source:
                    source_name = {
                        "tv": "HDMI",
                        "optical": "Optical",
                        "analog": "Aux",
                        "usb": "USB",
                        "wifi": "WiFi",
                        "bluetooth": "Bluetooth"
                    }.get(source, source)
                    print(
                        f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released (long: {source_name})",
                        flush=True,
                    )
                    if _ha_client:
                        _ha_client.select_source(current_device["entity_id"], source)
                else:
                    # Long press on a source key with no long_source configured: do nothing.
                    print(
                        f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released (long: no action)",
                        flush=True,
                    )
                _last_key_pressed = 0
                return
        
        # Short press handling
        if current_device:
            key_config = _key_mapping.get(str(event.index), {})
            action = key_config.get("action")
            
            if action == "select_source":
                source = key_config.get("short_source")
                if source:
                    source_name = {
                        "tv": "HDMI",
                        "optical": "Optical",
                        "analog": "Aux",
                        "usb": "USB",
                        "wifi": "WiFi",
                        "bluetooth": "Bluetooth"
                    }.get(source, source)
                    print(
                        f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released ({source_name})",
                        flush=True,
                    )
                    if _ha_client:
                        _ha_client.select_source(current_device["entity_id"], source)
        
        _last_key_pressed = 0
        print(f"[{_ts(event.timestamp)}]  KEY {event.index:<3}  released", flush=True)


def _handle_dial_event(event: DialEvent) -> None:
    """Handle a dial rotation event.

    Args:
        event: DialEvent instance
    """
    direction = "clockwise" if event.delta > 0 else "counter-clockwise"
    current_device = _get_current_device()

    if not current_device:
        log.warning("No device selected")
        print(
            f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  (no device)",
            flush=True,
        )
        return

    action = _dial_mapping.get(direction, {}).get("action")
    if action:
        print(
            f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}  "
            f"({current_device['name']}: {action})",
            flush=True,
        )
        _dispatch_action(action, current_device["entity_id"])
    else:
        print(
            f"[{_ts(event.timestamp)}]  DIAL   {direction:<20}  Δ{event.delta:+d}",
            flush=True,
        )


def _handle_dial_press_event(event: DialPressEvent) -> None:
    """Handle a dial center press event.

    Args:
        event: DialPressEvent instance
    """
    action = _dial_mapping.get("press", {}).get("action")
    if action and action != "reserved":
        current_device = _get_current_device()
        if current_device:
            _dispatch_action(action, current_device["entity_id"])
            print(
                f"[{_ts(event.timestamp)}]  DIAL   press  "
                f"({current_device['name']}: {action})",
                flush=True,
            )
        else:
            print(f"[{_ts(event.timestamp)}]  DIAL   press  (no device)", flush=True)
    else:
        print(f"[{_ts(event.timestamp)}]  DIAL   press  {event.action}", flush=True)


def _handle_event(event: KeyEvent | DialEvent | DialPressEvent) -> None:
    """Dispatch event to appropriate handler.

    Args:
        event: Event instance
    """
    if isinstance(event, KeyEvent):
        _handle_key_event(event)
    elif isinstance(event, DialEvent):
        _handle_dial_event(event)
    elif isinstance(event, DialPressEvent):
        _handle_dial_press_event(event)


def run(shutdown: list[bool]) -> None:
    global _last_key_pressed, _current_device_index
    reader = ACK05Reader()

    # Load configuration
    if not _load_config():
        log.error("Failed to load configuration. Exiting.")
        return

    # Initialize Home Assistant client
    _init_ha_client()

    while not shutdown[0]:
        log.info("Scanning for XP-Pen ACK05 (VID 28BD / PID 0202)…")
        count = reader.start()

        if count == 0:
            log.warning(
                "Device not found. Is the USB receiver plugged in (and attached via "
                "USB/IP if running in a container)? Retrying in %.0fs…",
                RETRY_DELAY,
            )
            time.sleep(RETRY_DELAY)
            continue

        # Reset key tracking state for new session
        _last_key_pressed = 0
        _current_device_index = 0

        log.info("Listening on %d HID interface(s). Press Ctrl-C to exit.", count)

        try:
            while not shutdown[0]:
                event = reader.read(timeout=0.2)
                if event is None:
                    # Check that device is still connected
                    if not reader.is_device_present():
                        log.warning("Device disconnected.")
                        break
                    continue
                _handle_event(event)
        finally:
            reader.stop()

        if not shutdown[0]:
            log.info("Reconnecting in %.0fs…", RETRY_DELAY)
            time.sleep(RETRY_DELAY)


def main() -> None:
    shutdown: list[bool] = [False]

    def _handle(_sig, _frame):
        log.info("Shutting down…")
        shutdown[0] = True

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)

    run(shutdown)
    log.info("Monitor stopped.")


if __name__ == "__main__":
    main()
