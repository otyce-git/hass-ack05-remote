"""
Tests for relay protocol — event validation, protocol versioning,
and input sanitization in hid_reader.py.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from hid_reader import (
    _validate_key_event,
    _validate_dial_event,
    _validate_dial_press_event,
    _MAX_KEY_INDEX,
    _MIN_KEY_INDEX,
    _MAX_DIAL_DELTA,
)


class TestKeyEventValidation(unittest.TestCase):
    """Tests for _validate_key_event input validation."""

    def test_valid_key_press(self) -> None:
        """Valid key press should pass validation."""
        ev = _validate_key_event({
            "type": "key",
            "index": 5,
            "action": "pressed",
            "ts": 1234567890.123,
        })
        self.assertIsNotNone(ev)
        self.assertEqual(ev.index, 5)
        self.assertEqual(ev.action, "pressed")

    def test_valid_key_release(self) -> None:
        """Valid key release should pass validation."""
        ev = _validate_key_event({
            "type": "key",
            "index": 10,
            "action": "released",
            "ts": 1234567890.456,
        })
        self.assertIsNotNone(ev)
        self.assertEqual(ev.index, 10)
        self.assertEqual(ev.action, "released")

    def test_key_index_below_min(self) -> None:
        """Key index below minimum should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "index": _MIN_KEY_INDEX - 1,
            "action": "pressed",
        })
        self.assertIsNone(ev)

    def test_key_index_above_max(self) -> None:
        """Key index above maximum should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "index": _MAX_KEY_INDEX + 1,
            "action": "pressed",
        })
        self.assertIsNone(ev)

    def test_key_index_zero(self) -> None:
        """Key index 0 should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "index": 0,
            "action": "pressed",
        })
        self.assertIsNone(ev)

    def test_key_index_not_int(self) -> None:
        """Non-integer key index should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "index": "5",
            "action": "pressed",
        })
        self.assertIsNone(ev)

    def test_key_action_invalid(self) -> None:
        """Invalid action should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "index": 5,
            "action": "held",
        })
        self.assertIsNone(ev)

    def test_key_missing_index(self) -> None:
        """Missing index should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "action": "pressed",
        })
        self.assertIsNone(ev)

    def test_key_missing_action(self) -> None:
        """Missing action should be rejected."""
        ev = _validate_key_event({
            "type": "key",
            "index": 5,
        })
        self.assertIsNone(ev)


class TestDialEventValidation(unittest.TestCase):
    """Tests for _validate_dial_event input validation."""

    def test_valid_dial_cw(self) -> None:
        """Valid clockwise dial should pass validation."""
        ev = _validate_dial_event({
            "type": "dial",
            "delta": 1,
            "ts": 1234567890.789,
        })
        self.assertIsNotNone(ev)
        self.assertEqual(ev.delta, 1)

    def test_valid_dial_ccw(self) -> None:
        """Valid counter-clockwise dial should pass validation."""
        ev = _validate_dial_event({
            "type": "dial",
            "delta": -1,
            "ts": 1234567890.789,
        })
        self.assertIsNotNone(ev)
        self.assertEqual(ev.delta, -1)

    def test_dial_delta_exceeds_max(self) -> None:
        """Dial delta exceeding max should be rejected."""
        ev = _validate_dial_event({
            "type": "dial",
            "delta": _MAX_DIAL_DELTA + 1,
        })
        self.assertIsNone(ev)

    def test_dial_delta_below_negative_max(self) -> None:
        """Dial delta below negative max should be rejected."""
        ev = _validate_dial_event({
            "type": "dial",
            "delta": -(_MAX_DIAL_DELTA + 1),
        })
        self.assertIsNone(ev)

    def test_dial_delta_not_numeric(self) -> None:
        """Non-numeric delta should be rejected."""
        ev = _validate_dial_event({
            "type": "dial",
            "delta": "clockwise",
        })
        self.assertIsNone(ev)

    def test_dial_missing_delta(self) -> None:
        """Missing delta should be rejected."""
        ev = _validate_dial_event({
            "type": "dial",
        })
        self.assertIsNone(ev)


class TestDialPressEventValidation(unittest.TestCase):
    """Tests for _validate_dial_press_event input validation."""

    def test_valid_dial_press(self) -> None:
        """Valid dial press should pass validation."""
        ev = _validate_dial_press_event({
            "type": "dial_press",
            "action": "pressed",
            "ts": 1234567890.100,
        })
        self.assertIsNotNone(ev)
        self.assertEqual(ev.action, "pressed")

    def test_valid_dial_release(self) -> None:
        """Valid dial release should pass validation."""
        ev = _validate_dial_press_event({
            "type": "dial_press",
            "action": "released",
        })
        self.assertIsNotNone(ev)
        self.assertEqual(ev.action, "released")

    def test_dial_press_invalid_action(self) -> None:
        """Invalid action should be rejected."""
        ev = _validate_dial_press_event({
            "type": "dial_press",
            "action": "clicked",
        })
        self.assertIsNone(ev)

    def test_dial_press_missing_action(self) -> None:
        """Missing action should be rejected."""
        ev = _validate_dial_press_event({
            "type": "dial_press",
        })
        self.assertIsNone(ev)

    def test_dial_press_action_not_string(self) -> None:
        """Non-string action should be rejected."""
        ev = _validate_dial_press_event({
            "type": "dial_press",
            "action": 1,
        })
        self.assertIsNone(ev)


if __name__ == "__main__":
    unittest.main()
