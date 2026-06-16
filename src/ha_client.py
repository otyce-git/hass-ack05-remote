"""
Home Assistant REST API client for controlling media players.

Async (aiohttp) client with circuit breaker, rate limiting via semaphore,
lazy session initialization, and native HA relative volume services.

Example:
    ha = HomeAssistantClient(host="192.168.1.100", port=8123, token="...")
    await ha.play_pause("media_player.bedroom")
"""

from __future__ import annotations

import asyncio
import logging
import ssl
import time
from typing import Any

import aiohttp

log = logging.getLogger("ha_client")

# Rate limiting: max concurrent calls to Home Assistant API
_MAX_CONCURRENT_CALLS = 10


class CircuitBreaker:
    """Prevents cascading timeouts when HA is unreachable.

    After `failure_threshold` consecutive failures, the breaker opens and
    all calls fail immediately (no network wait). After `cooldown` seconds,
    it half-opens — allowing exactly one probe to test connectivity.
    """

    def __init__(self, failure_threshold: int = 3, cooldown: float = 30.0) -> None:
        self._threshold = failure_threshold
        self._cooldown = cooldown
        self._failures = 0
        self._last_failure: float = 0.0
        self._half_open = False

    def check_open(self) -> bool:
        """Return True if the breaker is open (requests should be rejected).

        Side-effect free — does not mutate state. Call `record_*` to
        transition between states.
        """
        if self._half_open:
            return False  # Allow one probe
        if self._failures < self._threshold:
            return False
        if time.monotonic() - self._last_failure > self._cooldown:
            self._half_open = True  # Transition to half-open
            return False
        return True

    def record_success(self) -> None:
        self._failures = 0
        self._half_open = False

    def record_failure(self) -> None:
        self._failures += 1
        self._last_failure = time.monotonic()
        self._half_open = False  # Re-open immediately on failure


class HomeAssistantClient:
    """Async client for Home Assistant REST API."""

    def __init__(self, host: str, port: int, token: str,
                 use_ssl: bool = False, verify_ssl: bool | str = False) -> None:
        """Initialize Home Assistant client.

        Args:
            host: Home Assistant hostname or IP address
            port: Home Assistant port (typically 8123)
            token: Long-lived access token
            use_ssl: If True, try HTTPS first, fall back to HTTP on connection failure.
            verify_ssl: TLS certificate verification. False to disable (default),
                        True to use system CA bundle, or a path to a custom CA bundle.
        """
        self.host = host
        self.port = port
        self.token = token
        self.use_ssl = use_ssl
        self.verify_ssl = verify_ssl
        self.timeout = aiohttp.ClientTimeout(total=5.0)

        # Lazy-initialized on first use
        self._session: aiohttp.ClientSession | None = None
        self._session_lock = asyncio.Lock()
        self.base_url: str = ""

        # Rate limiting via semaphore (replaces token-bucket RateLimiter)
        self._semaphore = asyncio.Semaphore(_MAX_CONCURRENT_CALLS)

        # Circuit breaker for HA availability
        self._breaker = CircuitBreaker()

    # ── Lazy initialization ────────────────────────────────────────────────

    async def _ensure_session(self) -> None:
        """Create session and resolve base URL on first use (lazy init).

        Thread-safe via asyncio.Lock — only one session is ever created.
        """
        if self._session is not None:
            return

        async with self._session_lock:
            if self._session is not None:
                return  # Double-check after acquiring lock

            ssl_context: ssl.SSLContext | bool = False
            if self.use_ssl:
                if self.verify_ssl is True:
                    ssl_context = True  # aiohttp uses True for default SSL
                elif isinstance(self.verify_ssl, str):
                    ssl_context = ssl.create_default_context(cafile=self.verify_ssl)
                else:
                    # verify_ssl=False: use TLS but skip certificate verification
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    ssl_context = ctx

            connector = aiohttp.TCPConnector(ssl=ssl_context if self.use_ssl else False)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=self.timeout,
            )
            self.base_url = await self._resolve_base_url()

    async def _resolve_base_url(self) -> str:
        """Determine the working base URL, trying HTTPS first if enabled."""
        assert self._session is not None

        if self.use_ssl:
            https_url = f"https://{self.host}:{self.port}/api"
            try:
                async with self._session.get(
                    https_url + "/",
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=aiohttp.ClientTimeout(total=3.0),
                ) as resp:
                    log.info("HTTPS connection successful: %s", https_url)
                    return https_url
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("HTTPS connection failed (%s), falling back to HTTP", e)

        http_url = f"http://{self.host}:{self.port}/api"
        log.warning("Using HTTP (untested): %s", http_url)
        return http_url

    async def close(self) -> None:
        """Close the underlying HTTP session."""
        if self._session:
            await self._session.close()
            self._session = None

    # ── Request helpers ────────────────────────────────────────────────────

    async def _make_request(
        self, method: str, endpoint: str, data: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Make a rate-limited, circuit-breaker-protected request to HA.

        Raises:
            CircuitBreakerOpen: If HA is unreachable and breaker is open.
            aiohttp.ClientError: On connection/HTTP errors.
        """
        if self._breaker.check_open():
            raise CircuitBreakerOpenError(
                f"Home Assistant unreachable (circuit breaker open "
                f"after {self._breaker._failures} failures)"
            )

        await self._ensure_session()
        assert self._session is not None

        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

        async with self._semaphore:
            try:
                async with self._session.request(
                    method=method, url=url, headers=headers, json=data,
                ) as response:
                    response.raise_for_status()
                    try:
                        result: dict[str, Any] = await response.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        result = {}
                    self._breaker.record_success()
                    return result
            except aiohttp.ClientResponseError as e:
                self._breaker.record_failure()
                body = ""
                if e.response is not None:
                    try:
                        body = await e.response.text()
                    except Exception:
                        body = "(body unavailable)"
                log.error("API error: %s %s — %s", e.status, e.message, body)
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                self._breaker.record_failure()
                log.error("Request failed: %s", e)
                raise

    async def get_state(self, entity_id: str) -> dict[str, Any]:
        """Get the current state of an entity."""
        return await self._make_request("GET", f"/states/{entity_id}")

    async def call_service(
        self, service: str, target_entity: str, **kwargs: Any
    ) -> dict[str, Any]:
        """Call a service on an entity."""
        domain, service_name = service.rsplit(".", 1)
        data = {"entity_id": target_entity, **kwargs}
        return await self._make_request(
            "POST", f"/services/{domain}/{service_name}", data=data
        )

    # ── Media player actions ───────────────────────────────────────────────

    async def play_pause(self, entity_id: str) -> None:
        try:
            await self.call_service("media_player.media_play_pause", entity_id)
            log.info("Play/pause toggled: %s", entity_id)
        except Exception as e:
            log.error("Failed to toggle play/pause on %s: %s", entity_id, e)

    async def next_track(self, entity_id: str) -> None:
        try:
            await self.call_service("media_player.media_next_track", entity_id)
            log.info("Next track: %s", entity_id)
        except Exception as e:
            log.error("Failed to skip to next track on %s: %s", entity_id, e)

    async def previous_track(self, entity_id: str) -> None:
        try:
            await self.call_service("media_player.media_previous_track", entity_id)
            log.info("Previous track: %s", entity_id)
        except Exception as e:
            log.error("Failed to skip to previous track on %s: %s", entity_id, e)

    async def volume_mute(self, entity_id: str, mute: bool) -> None:
        try:
            await self.call_service(
                "media_player.volume_mute", entity_id, is_volume_muted=mute
            )
            action = "muted" if mute else "unmuted"
            log.info("Volume %s: %s", action, entity_id)
        except Exception as e:
            log.error("Failed to mute/unmute %s: %s", entity_id, e)

    async def volume_up(self, entity_id: str) -> None:
        """Increase volume using HA's native relative volume_up service.

        Uses media_player.volume_up which is atomic and relative —
        no read-modify-write race condition.
        """
        try:
            await self.call_service("media_player.volume_up", entity_id)
            log.info("Volume up: %s", entity_id)
        except Exception as e:
            log.error("Failed to increase volume on %s: %s", entity_id, e)

    async def volume_down(self, entity_id: str) -> None:
        """Decrease volume using HA's native relative volume_down service.

        Uses media_player.volume_down which is atomic and relative —
        no read-modify-write race condition.
        """
        try:
            await self.call_service("media_player.volume_down", entity_id)
            log.info("Volume down: %s", entity_id)
        except Exception as e:
            log.error("Failed to decrease volume on %s: %s", entity_id, e)

    async def toggle_mute(self, entity_id: str) -> None:
        """Toggle mute state.

        Note: This reads state then writes — not atomic. Rapid toggles
        may race with other HA clients. The 300ms debounce in the caller
        mitigates this.
        """
        try:
            state = await self.get_state(entity_id)
            is_muted = state.get("attributes", {}).get("is_volume_muted", False)
            await self.volume_mute(entity_id, not is_muted)
        except Exception as e:
            log.error("Failed to toggle mute on %s: %s", entity_id, e)

    async def select_source(self, entity_id: str, source: str) -> None:
        """Select an input source for a media player."""
        try:
            await self.call_service("media_player.select_source", entity_id, source=source)
            log.info("Selected source on %s: %s", entity_id, source)
        except Exception as e:
            log.error("Failed to select source '%s' on %s: %s", source, entity_id, e)

    async def turn_on(self, entity_id: str) -> None:
        """Turn on media player."""
        try:
            await self.call_service("media_player.turn_on", entity_id)
            log.info("Turned on: %s", entity_id)
        except Exception as e:
            log.error("Failed to turn on %s: %s", entity_id, e)

    async def send_remote_command(self, entity_id: str, command: str) -> None:
        """Send remote command to TV."""
        try:
            await self.call_service("remote.send_command", entity_id, command=command)
            log.info("Sent remote command: %s to %s", command, entity_id)
        except Exception as e:
            log.error("Failed to send remote command to %s: %s", entity_id, e)


class CircuitBreakerOpenError(Exception):
    """Raised when a request is rejected because the circuit breaker is open."""
    pass
