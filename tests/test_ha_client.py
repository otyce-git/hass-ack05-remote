"""
Tests for ha_client.py — Home Assistant REST API client.

Tests cover: HTTPS fallback, rate limiting, volume cache sync,
connection pooling, and error handling.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from requests.exceptions import HTTPError

from ha_client import HomeAssistantClient, RateLimiter


class TestRateLimiter(unittest.TestCase):
    """Tests for the token-bucket rate limiter."""

    def test_initial_tokens_available(self) -> None:
        """Rate limiter should allow immediate first call."""
        rl = RateLimiter(max_calls=10, window=1.0)
        start = time.monotonic()
        rl.acquire()
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.1, "First acquire should be immediate")

    def test_throttles_after_burst(self) -> None:
        """Rate limiter should throttle after exceeding max_calls."""
        rl = RateLimiter(max_calls=5, window=1.0)
        # Exhaust tokens
        for _ in range(5):
            rl.acquire()
        # Next call should block
        start = time.monotonic()
        rl.acquire()
        elapsed = time.monotonic() - start
        self.assertGreater(elapsed, 0.1, "Should throttle after burst")


class TestHomeAssistantClient(unittest.TestCase):
    """Tests for HomeAssistantClient."""

    def setUp(self) -> None:
        self.client = HomeAssistantClient(
            host="192.168.1.100",
            port=8123,
            token="test-token",
            use_ssl=False,
        )

    def tearDown(self) -> None:
        self.client.close()

    def test_init_http_url(self) -> None:
        """Client should use HTTP URL when SSL is disabled."""
        self.assertEqual(self.client.base_url, "http://192.168.1.100:8123/api")

    def test_init_with_ssl_fallback(self) -> None:
        """Client should fall back to HTTP when HTTPS fails."""
        # Mock _resolve_base_url to simulate HTTPS failure → HTTP fallback
        with patch.object(HomeAssistantClient, "_resolve_base_url",
                          return_value="http://192.168.1.100:8123/api"):
            client = HomeAssistantClient(
                host="192.168.1.100",
                port=8123,
                token="test-token",
                use_ssl=True,
            )
            self.assertEqual(client.base_url, "http://192.168.1.100:8123/api")
            client.close()

    def test_init_with_ssl_success(self) -> None:
        """Client should use HTTPS when connection succeeds."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"message": "API running."}

        with patch("requests.get", return_value=mock_resp):
            client = HomeAssistantClient(
                host="192.168.1.100",
                port=8123,
                token="test-token",
                use_ssl=True,
            )
            self.assertEqual(client.base_url, "https://192.168.1.100:8123/api")
            client.close()

    def test_make_request_success(self) -> None:
        """_make_request should return JSON on success."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"state": "on"}'
        mock_resp.json.return_value = {"state": "on"}

        with patch.object(self.client._session, "request", return_value=mock_resp):
            result = self.client._make_request("GET", "/states/test.entity")
            self.assertEqual(result, {"state": "on"})

    def test_make_request_http_error(self) -> None:
        """_make_request should raise on HTTP errors."""
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Internal Server Error"
        mock_resp.raise_for_status.side_effect = HTTPError("500 Server Error")

        with patch.object(self.client._session, "request", return_value=mock_resp):
            with self.assertRaises(HTTPError):
                self.client._make_request("GET", "/states/test.entity")

    def test_volume_up_syncs_from_ha(self) -> None:
        """volume_up should fetch current volume from HA before adjusting."""
        mock_state_resp = MagicMock()
        mock_state_resp.status_code = 200
        mock_state_resp.text = '{"attributes": {"volume_level": 0.5}}'
        mock_state_resp.json.return_value = {"attributes": {"volume_level": 0.5}}

        mock_service_resp = MagicMock()
        mock_service_resp.status_code = 200
        mock_service_resp.text = "[]"
        mock_service_resp.json.return_value = []

        with patch.object(self.client._session, "request",
                          side_effect=[mock_state_resp, mock_service_resp]):
            self.client.volume_up("media_player.test")
            # Cache should be updated
            self.assertAlmostEqual(
                self.client._volume_cache.get("media_player.test", 0), 0.52
            )

    def test_volume_down_syncs_from_ha(self) -> None:
        """volume_down should fetch current volume from HA before adjusting."""
        mock_state_resp = MagicMock()
        mock_state_resp.status_code = 200
        mock_state_resp.text = '{"attributes": {"volume_level": 0.5}}'
        mock_state_resp.json.return_value = {"attributes": {"volume_level": 0.5}}

        mock_service_resp = MagicMock()
        mock_service_resp.status_code = 200
        mock_service_resp.text = "[]"
        mock_service_resp.json.return_value = []

        with patch.object(self.client._session, "request",
                          side_effect=[mock_state_resp, mock_service_resp]):
            self.client.volume_down("media_player.test")
            self.assertAlmostEqual(
                self.client._volume_cache.get("media_player.test", 0), 0.48
            )

    def test_volume_cache_invalidated_on_error(self) -> None:
        """Volume cache should be cleared on API error."""
        self.client._volume_cache["media_player.test"] = 0.75

        mock_state_resp = MagicMock()
        mock_state_resp.status_code = 200
        mock_state_resp.text = '{"attributes": {"volume_level": 0.5}}'
        mock_state_resp.json.return_value = {"attributes": {"volume_level": 0.5}}

        mock_service_resp = MagicMock()
        mock_service_resp.status_code = 500
        mock_service_resp.text = "Error"
        mock_service_resp.raise_for_status.side_effect = Exception("500")

        with patch.object(self.client._session, "request",
                          side_effect=[mock_state_resp, mock_service_resp]):
            self.client.volume_up("media_player.test")
            self.assertNotIn("media_player.test", self.client._volume_cache)

    def test_call_service_formats_correctly(self) -> None:
        """call_service should format domain/service correctly."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "[]"
        mock_resp.json.return_value = []

        with patch.object(self.client._session, "request", return_value=mock_resp) as mock_req:
            self.client.call_service("media_player.media_play_pause", "media_player.test")
            mock_req.assert_called_once()
            call_args = mock_req.call_args
            self.assertIn("/services/media_player/media_play_pause", str(call_args))

    def test_send_remote_command(self) -> None:
        """send_remote_command should call remote.send_command service."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "[]"
        mock_resp.json.return_value = []

        with patch.object(self.client._session, "request", return_value=mock_resp) as mock_req:
            self.client.send_remote_command("remote.tv", "KEY_UP")
            mock_req.assert_called_once()
            call_args = mock_req.call_args
            self.assertIn("/services/remote/send_command", str(call_args))


if __name__ == "__main__":
    unittest.main()
