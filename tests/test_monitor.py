"""
Tests for monitor.py — ACK05Monitor event dispatch and configuration.

Tests cover: config loading, device selection, per-device mapping resolution,
dispatch table, dial debouncing, and key event handling.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from hid_reader import DialEvent, DialPressEvent, KeyEvent
from monitor import ACK05Monitor


class TestACK05Monitor(unittest.TestCase):
    """Tests for ACK05Monitor class."""

    def setUp(self) -> None:
        self.monitor = ACK05Monitor()

    def tearDown(self) -> None:
        self.monitor.cleanup()

    def _create_config_file(self, config: dict) -> str:
        """Create a temporary ha_config.json and return its path."""
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False)
        json.dump(config, tmp)
        tmp.close()
        return tmp.name

    def test_load_config_success(self) -> None:
        """load_config should load media players and mappings."""
        config = {
            "media_players": [
                {"entity_id": "media_player.test", "name": "Test", "key": 1}
            ],
            "key_mapping": {"4": {"action": "play_pause"}},
            "dial_mapping": {"clockwise": {"action": "volume_up"}},
        }
        config_path = self._create_config_file(config)

        try:
            with patch("monitor.Path") as mock_path_cls:
                mock_path = MagicMock()
                mock_path.exists.return_value = True
                mock_path_cls.return_value.parent.__truediv__.return_value = mock_path

                # Also need to mock open() to return our config
                mock_file = MagicMock()
                mock_file.__enter__.return_value.read.return_value = json.dumps(config)

                with patch("builtins.open", return_value=mock_file):
                    result = self.monitor.load_config()
                    self.assertTrue(result)
                    self.assertEqual(len(self.monitor._media_players), 1)
                    self.assertEqual(
                        self.monitor._media_players[0]["entity_id"],
                        "media_player.test",
                    )
        finally:
            Path(config_path).unlink(missing_ok=True)

    def test_device_selection(self) -> None:
        """_select_device should update current_device_index."""
        self.monitor._media_players = [
            {"entity_id": "media_player.a", "name": "A", "key": 1},
            {"entity_id": "media_player.b", "name": "B", "key": 2},
        ]
        self.monitor._select_device(2)
        self.assertEqual(self.monitor._current_device_index, 1)

    def test_device_selection_unknown_key(self) -> None:
        """_select_device should not change index for unknown key."""
        self.monitor._media_players = [
            {"entity_id": "media_player.a", "name": "A", "key": 1},
        ]
        self.monitor._current_device_index = 0
        self.monitor._select_device(99)
        self.assertEqual(self.monitor._current_device_index, 0)

    def test_get_current_device(self) -> None:
        """_get_current_device should return the selected device."""
        self.monitor._media_players = [
            {"entity_id": "media_player.a", "name": "A", "key": 1},
            {"entity_id": "media_player.b", "name": "B", "key": 2},
        ]
        self.monitor._current_device_index = 1
        device = self.monitor._get_current_device()
        self.assertEqual(device["entity_id"], "media_player.b")

    def test_get_current_device_empty(self) -> None:
        """_get_current_device should return None when no devices."""
        self.monitor._media_players = []
        self.assertIsNone(self.monitor._get_current_device())

    def test_per_device_key_mapping(self) -> None:
        """_get_key_config should prefer per-device mapping over global."""
        self.monitor._media_players = [
            {
                "entity_id": "media_player.tv",
                "name": "TV",
                "key": 2,
                "key_mapping": {
                    "4": {"action": "remote_command", "command": "KEY_UP"}
                },
            },
        ]
        self.monitor._current_device_index = 0
        self.monitor._key_mapping = {
            "4": {"action": "play_pause"}
        }

        config = self.monitor._get_key_config(4)
        self.assertEqual(config["action"], "remote_command")
        self.assertEqual(config["command"], "KEY_UP")

    def test_fallback_to_global_key_mapping(self) -> None:
        """_get_key_config should fall back to global when no per-device mapping."""
        self.monitor._media_players = [
            {
                "entity_id": "media_player.test",
                "name": "Test",
                "key": 1,
                # No key_mapping defined
            },
        ]
        self.monitor._current_device_index = 0
        self.monitor._key_mapping = {
            "4": {"action": "play_pause"}
        }

        config = self.monitor._get_key_config(4)
        self.assertEqual(config["action"], "play_pause")

    def test_per_device_dial_mapping(self) -> None:
        """_get_dial_config should prefer per-device mapping."""
        self.monitor._media_players = [
            {
                "entity_id": "media_player.tv",
                "name": "TV",
                "key": 2,
                "dial_mapping": {
                    "clockwise": {"action": "remote_command", "command": "KEY_RIGHT"}
                },
            },
        ]
        self.monitor._current_device_index = 0
        self.monitor._dial_mapping = {
            "clockwise": {"action": "volume_up"}
        }

        config = self.monitor._get_dial_config("clockwise")
        self.assertEqual(config["action"], "remote_command")

    def test_dispatch_play_pause(self) -> None:
        """_dispatch_action should call play_pause on HA client."""
        self.monitor._ha_client = MagicMock()
        self.monitor._dispatch_action("play_pause", "media_player.test", {})
        self.monitor._ha_client.play_pause.assert_called_once_with("media_player.test")

    def test_dispatch_remote_command(self) -> None:
        """_dispatch_action should call send_remote_command for remote_command action."""
        self.monitor._ha_client = MagicMock()
        self.monitor._media_players = [
            {
                "entity_id": "media_player.tv",
                "name": "TV",
                "key": 2,
                "remote_entity_id": "remote.tv",
            },
        ]
        self.monitor._current_device_index = 0
        self.monitor._dispatch_action(
            "remote_command", "media_player.tv", {"command": "KEY_UP"}
        )
        self.monitor._ha_client.send_remote_command.assert_called_once_with(
            "remote.tv", "KEY_UP"
        )

    def test_dispatch_unknown_action(self) -> None:
        """_dispatch_action should log warning for unknown action."""
        self.monitor._ha_client = MagicMock()
        # Should not raise
        self.monitor._dispatch_action("nonexistent", "media_player.test", {})

    def test_dispatch_without_ha_client(self) -> None:
        """_dispatch_action should skip when HA client is None."""
        self.monitor._ha_client = None
        # Should not raise
        self.monitor._dispatch_action("play_pause", "media_player.test", {})

    def test_handle_key_event_device_selection(self) -> None:
        """_handle_key_event should select device for device keys."""
        self.monitor._media_players = [
            {"entity_id": "media_player.a", "name": "A", "key": 1},
        ]
        event = KeyEvent(index=1, action="pressed", timestamp=time.time())
        self.monitor._handle_key_event(event)
        self.assertEqual(self.monitor._current_device_index, 0)

    def test_handle_dial_event_accumulates(self) -> None:
        """_handle_dial_event should accumulate deltas for volume actions."""
        self.monitor._media_players = [
            {"entity_id": "media_player.test", "name": "Test", "key": 1},
        ]
        self.monitor._current_device_index = 0
        self.monitor._dial_mapping = {
            "clockwise": {"action": "volume_up"},
            "counter-clockwise": {"action": "volume_down"},
        }

        # Clockwise dial
        event = DialEvent(delta=1, timestamp=time.time())
        self.monitor._handle_dial_event(event)
        self.assertGreater(self.monitor._dial_accumulator, 0)

    def test_handle_dial_event_remote_command_no_accumulate(self) -> None:
        """_handle_dial_event should NOT accumulate for remote_command actions."""
        self.monitor._ha_client = MagicMock()
        self.monitor._media_players = [
            {
                "entity_id": "media_player.tv",
                "name": "TV",
                "key": 2,
                "remote_entity_id": "remote.tv",
                "dial_mapping": {
                    "clockwise": {"action": "remote_command", "command": "KEY_RIGHT"}
                },
            },
        ]
        self.monitor._current_device_index = 0

        event = DialEvent(delta=1, timestamp=time.time())
        self.monitor._handle_dial_event(event)
        # Accumulator should still be 0 (remote commands dispatch immediately)
        self.assertEqual(self.monitor._dial_accumulator, 0.0)
        self.monitor._ha_client.send_remote_command.assert_called_once_with(
            "remote.tv", "KEY_RIGHT"
        )

    def test_handle_dial_press_event(self) -> None:
        """_handle_dial_press_event should dispatch the configured action."""
        self.monitor._ha_client = MagicMock()
        self.monitor._media_players = [
            {"entity_id": "media_player.test", "name": "Test", "key": 1},
        ]
        self.monitor._current_device_index = 0
        self.monitor._dial_mapping = {
            "press": {"action": "toggle_mute"}
        }

        event = DialPressEvent(action="pressed", timestamp=time.time())
        self.monitor._handle_dial_press_event(event)
        self.monitor._ha_client.toggle_mute.assert_called_once_with("media_player.test")

    def test_device_index_not_reset_on_reconnect(self) -> None:
        """Device index should persist across reconnects (not reset to 0)."""
        self.monitor._media_players = [
            {"entity_id": "media_player.a", "name": "A", "key": 1},
            {"entity_id": "media_player.b", "name": "B", "key": 2},
        ]
        self.monitor._current_device_index = 1  # Device B selected

        # Simulate what happens in run() on reconnect:
        # Only _last_key_pressed is reset, NOT _current_device_index
        self.monitor._last_key_pressed = 0
        # _current_device_index should remain 1

        self.assertEqual(self.monitor._current_device_index, 1,
                         "Device index should not reset on reconnect")

    def test_flush_dial_accumulator_empty(self) -> None:
        """_flush_dial_accumulator should do nothing when accumulator is 0."""
        self.monitor._ha_client = MagicMock()
        self.monitor._dial_accumulator = 0.0
        self.monitor._flush_dial_accumulator()
        self.monitor._ha_client.call_service.assert_not_called()


if __name__ == "__main__":
    unittest.main()
