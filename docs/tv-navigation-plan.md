# Plan: Per-Device Key Mapping + TV Navigation

## Status: 📋 PENDING IMPLEMENTATION

Enable context-aware key mapping so keys 4-10 and the dial behave differently
depending on which device is selected (key 1 = LSX II, key 2 = Samsung TV, key 3 = Kitchen).

---

## Goal

- **Key 1 selected**: Keys 4-10 + dial → KEF LSX II controls (current behaviour)
- **Key 2 selected**: Keys 4-10 + dial → Samsung TV navigation (new)
- **Key 3 selected**: Keys 4-10 + dial → Kitchen player generic controls

---

## Proposed TV Key Layout (key 2 selected)

| Input | Action | HA call |
|-------|--------|---------|
| Key 4 | Play/Pause | `media_player.media_play_pause` on `media_player.tv` |
| Key 5 | Volume Up | `remote.send_command KEY_VOLUMEUP` on `remote.tv` |
| Key 6 | Volume Down | `remote.send_command KEY_VOLUMEDOWN` on `remote.tv` |
| Key 7 | Launch Netflix | `remote.send_command KEY_NETFLIX` on `remote.tv` |
| Key 8 | Navigate Up | `remote.send_command KEY_UP` on `remote.tv` |
| Key 9 | Navigate Down | `remote.send_command KEY_DOWN` on `remote.tv` |
| Key 10 | Select/Enter | `remote.send_command KEY_ENTER` on `remote.tv` |
| Dial CW | Navigate Right | `remote.send_command KEY_RIGHT` on `remote.tv` |
| Dial CCW | Navigate Left | `remote.send_command KEY_LEFT` on `remote.tv` |
| Dial press | Back | `remote.send_command KEY_BACK` on `remote.tv` |

---

## Implementation

### 1. `src/ha_client.py` — add `remote_command()`

```python
def remote_command(self, remote_entity_id: str, command: str) -> None:
    """Send a remote control key command.

    Args:
        remote_entity_id: Remote entity (e.g. 'remote.tv')
        command: Samsung key code (e.g. 'KEY_NETFLIX', 'KEY_UP')
    """
    try:
        self.call_service("remote.send_command", remote_entity_id, command=command)
        log.info(f"Remote command {command} → {remote_entity_id}")
    except Exception as e:
        log.error(f"Failed to send remote command {command} to {remote_entity_id}: {e}")
```

### 2. `src/ha_config.json` — per-device mappings

Move key/dial mappings inside each device entry. The global `key_mapping` and
`dial_mapping` remain as a fallback.

```json
{
  "media_players": [
    {
      "entity_id": "media_player.lsxii",
      "name": "LSX II",
      "key": 1,
      "key_mapping": {
        "4": {"action": "play_pause", "description": "Play/Pause"},
        "5": {"action": "next_track", "description": "Next Track"},
        "6": {"action": "previous_track", "description": "Previous Track"},
        "7": {"action": "reserved", "description": "Reserved"},
        "8": {"action": "select_source", "short_source": "tv", "long_source": "optical", "description": "HDMI/Optical"},
        "9": {"action": "select_source", "short_source": "analog", "long_source": "bluetooth", "description": "Aux/BT"},
        "10": {"action": "select_source", "short_source": "usb", "long_source": "wifi", "description": "USB/WiFi"}
      },
      "dial_mapping": {
        "clockwise": {"action": "volume_up", "description": "Volume Up"},
        "counter-clockwise": {"action": "volume_down", "description": "Volume Down"},
        "press": {"action": "toggle_mute", "description": "Mute/Unmute"}
      }
    },
    {
      "entity_id": "media_player.tv",
      "remote_entity_id": "remote.tv",
      "name": "TV",
      "key": 2,
      "key_mapping": {
        "4": {"action": "play_pause", "description": "Play/Pause"},
        "5": {"action": "remote_command", "command": "KEY_VOLUMEUP", "description": "TV Vol+"},
        "6": {"action": "remote_command", "command": "KEY_VOLUMEDOWN", "description": "TV Vol−"},
        "7": {"action": "remote_command", "command": "KEY_NETFLIX", "description": "Netflix"},
        "8": {"action": "remote_command", "command": "KEY_UP", "description": "Navigate Up"},
        "9": {"action": "remote_command", "command": "KEY_DOWN", "description": "Navigate Down"},
        "10": {"action": "remote_command", "command": "KEY_ENTER", "description": "Select"}
      },
      "dial_mapping": {
        "clockwise": {"action": "remote_command", "command": "KEY_RIGHT", "description": "Navigate Right"},
        "counter-clockwise": {"action": "remote_command", "command": "KEY_LEFT", "description": "Navigate Left"},
        "press": {"action": "remote_command", "command": "KEY_BACK", "description": "Back"}
      }
    },
    {
      "entity_id": "media_player.kitchen",
      "name": "Kitchen",
      "key": 3
    }
  ],
  "key_mapping": { ... },
  "dial_mapping": { ... }
}
```

### 3. `src/monitor.py` — per-device lookup + `remote_command` dispatch

**`_dispatch_action`**: add `remote_command` case:
```python
elif action == "remote_command":
    remote_id = current_device.get("remote_entity_id")
    command = key_config.get("command")
    if remote_id and command:
        _ha_client.remote_command(remote_id, command)
```

**`_handle_key_event` + `_handle_dial_event`**: resolve mapping:
```python
device = _get_current_device()
key_config = (device or {}).get("key_mapping", _key_mapping).get(str(event.index), {})
```

### 4. Docker rebuild

After code changes:
```bash
docker compose build && docker compose down && docker compose up -d
```

---

## Prerequisites

- Samsung TV added to HA via built-in **Samsung Smart TV** integration (Settings → Integrations)
- The `remote.tv` entity appears automatically alongside `media_player.tv`
- TV must be on the same network/VLAN as HA

---

## Risk: 🟡 Medium

- Core dispatch logic changes; existing LSX II behaviour must be preserved
- `remote.tv` entity must exist in HA before testing
- Samsung TV WebSocket connection must be approved on first add (popup on TV screen)
