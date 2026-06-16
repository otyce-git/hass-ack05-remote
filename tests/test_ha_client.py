"""
Tests for ha_client.py — async Home Assistant REST API client.

Tests cover: circuit breaker, rate limiting via semaphore,
lazy initialization, and error handling.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from ha_client import CircuitBreaker, CircuitBreakerOpenError, HomeAssistantClient


class TestCircuitBreaker(unittest.TestCase):
    """Tests for the circuit breaker."""

    def test_starts_closed(self) -> None:
        cb = CircuitBreaker(failure_threshold=3, cooldown=30.0)
        self.assertFalse(cb.check_open())

    def test_opens_after_threshold(self) -> None:
        cb = CircuitBreaker(failure_threshold=2, cooldown=30.0)
        cb.record_failure()
        self.assertFalse(cb.check_open())
        cb.record_failure()
        self.assertTrue(cb.check_open())

    def test_resets_on_success(self) -> None:
        cb = CircuitBreaker(failure_threshold=2, cooldown=30.0)
        cb.record_failure()
        cb.record_success()
        cb.record_failure()
        self.assertFalse(cb.check_open())

    def test_half_opens_after_cooldown(self) -> None:
        import time
        cb = CircuitBreaker(failure_threshold=2, cooldown=0.01)
        cb.record_failure()
        cb.record_failure()
        self.assertTrue(cb.check_open())
        time.sleep(0.02)
        self.assertFalse(cb.check_open())  # Half-open


class TestHomeAssistantClient(unittest.IsolatedAsyncioTestCase):
    """Tests for async HomeAssistantClient."""

    async def asyncSetUp(self) -> None:
        self.client = HomeAssistantClient(
            host="192.168.1.100", port=8123, token="test-token", use_ssl=False,
        )

    async def asyncTearDown(self) -> None:
        if self.client._session is not None and not isinstance(self.client._session, MagicMock):
            await self.client.close()
        else:
            self.client._session = None

    async def test_init_http_url(self) -> None:
        """Client should use HTTP URL when SSL is disabled."""
        await self.client._ensure_session()
        self.assertEqual(self.client.base_url, "http://192.168.1.100:8123/api")

    async def test_circuit_breaker_blocks_when_open(self) -> None:
        """Circuit breaker should raise when open."""
        self.client._breaker.record_failure()
        self.client._breaker.record_failure()
        self.client._breaker.record_failure()
        with self.assertRaises(CircuitBreakerOpenError):
            await self.client._make_request("GET", "/states/test.entity")

    async def test_make_request_success(self) -> None:
        """_make_request should return JSON on success."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.content_length = 1
        mock_resp.json = AsyncMock(return_value={"state": "on"})
        mock_resp.raise_for_status = MagicMock()
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.request = MagicMock(return_value=mock_resp)

        self.client._session = mock_session
        self.client.base_url = "http://192.168.1.100:8123/api"

        result = await self.client._make_request("GET", "/states/test.entity")
        self.assertEqual(result, {"state": "on"})

    async def test_call_service_formats_correctly(self) -> None:
        """call_service should format domain/service correctly."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.content_length = 1
        mock_resp.json = AsyncMock(return_value=[])
        mock_resp.raise_for_status = MagicMock()
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.request = MagicMock(return_value=mock_resp)

        self.client._session = mock_session
        self.client.base_url = "http://192.168.1.100:8123/api"

        await self.client.call_service("media_player.media_play_pause", "media_player.test")
        mock_session.request.assert_called_once()
        call_kwargs = mock_session.request.call_args
        self.assertIn("/services/media_player/media_play_pause", str(call_kwargs))

    async def test_volume_up_uses_native_service(self) -> None:
        """volume_up should call media_player.volume_up (relative, atomic)."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.content_length = 1
        mock_resp.json = AsyncMock(return_value=[])
        mock_resp.raise_for_status = MagicMock()
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.request = MagicMock(return_value=mock_resp)

        self.client._session = mock_session
        self.client.base_url = "http://192.168.1.100:8123/api"

        await self.client.volume_up("media_player.test")
        call_kwargs = mock_session.request.call_args
        self.assertIn("/services/media_player/volume_up", str(call_kwargs))

    async def test_send_remote_command(self) -> None:
        """send_remote_command should call remote.send_command service."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.content_length = 1
        mock_resp.json = AsyncMock(return_value=[])
        mock_resp.raise_for_status = MagicMock()
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.request = MagicMock(return_value=mock_resp)

        self.client._session = mock_session
        self.client.base_url = "http://192.168.1.100:8123/api"

        await self.client.send_remote_command("remote.tv", "KEY_UP")
        call_kwargs = mock_session.request.call_args
        self.assertIn("/services/remote/send_command", str(call_kwargs))


if __name__ == "__main__":
    unittest.main()
