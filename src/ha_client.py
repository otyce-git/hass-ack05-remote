"""
Home Assistant REST API client for controlling media players.

Provides a simple wrapper around the Home Assistant REST API with
long-lived access token authentication and error handling.

Supports both HTTP and HTTPS (with certificate validation disabled).
Falls back to HTTP if HTTPS connection fails.

Example:
    ha = HomeAssistantClient(host="192.168.1.100", port=8123, token="...")
    ha.play_pause("media_player.bedroom")
    ha.set_volume_level("media_player.bedroom", 0.5)
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from requests.exceptions import ConnectionError, SSLError, Timeout
from urllib3.util.retry import Retry

log = logging.getLogger("ha_client")

# Rate limiting: max calls per second to Home Assistant API
_MAX_CALLS_PER_SECOND = 10
_CALL_WINDOW = 1.0  # seconds


class RateLimiter:
    """Simple token-bucket rate limiter for HA API calls."""

    def __init__(self, max_calls: int = _MAX_CALLS_PER_SECOND, window: float = _CALL_WINDOW) -> None:
        self._max_calls = max_calls
        self._window = window
        self._tokens = float(max_calls)
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Block until a token is available."""
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(float(self._max_calls), self._tokens + elapsed * (self._max_calls / self._window))
            self._last_refill = now

            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return

            wait = (1.0 - self._tokens) * (self._window / self._max_calls)

        # Sleep outside the lock so other threads can refill tokens concurrently
        time.sleep(wait)
        with self._lock:
            # Re-refill tokens after sleep — other threads may have refilled during our wait
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(float(self._max_calls), self._tokens + elapsed * (self._max_calls / self._window))
            self._last_refill = now
            self._tokens = max(0.0, self._tokens - 1.0)


class HomeAssistantClient:
    """Client for Home Assistant REST API."""

    def __init__(self, host: str, port: int, token: str, use_ssl: bool = False,
                 verify_ssl: bool | str = False) -> None:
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
        self.timeout = 5.0  # seconds
        self._volume_cache: dict[str, float] = {}  # optimistic local volume tracking
        self._rate_limiter = RateLimiter()

        # Use a Session for connection pooling
        self._session = requests.Session()

        # Configure retry with backoff for transient failures
        retry_strategy = Retry(
            total=2,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"],  # POST is not idempotent — retrying would duplicate actions
        )
        adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=2, pool_maxsize=4)
        self._session.mount("http://", adapter)
        self._session.mount("https://", adapter)

        # Determine the working base URL
        self.base_url = self._resolve_base_url()

    def _resolve_base_url(self) -> str:
        """Determine the working base URL, trying HTTPS first if enabled, falling back to HTTP."""
        if self.use_ssl:
            https_url = f"https://{self.host}:{self.port}/api"
            try:
                with requests.get(
                    https_url + "/",
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=3.0,
                    verify=self.verify_ssl,
                ) as resp:
                    # Any response (even 401) means the server is reachable via HTTPS
                    log.info("HTTPS connection successful: %s", https_url)
                    return https_url
            except (ConnectionError, SSLError, Timeout) as e:
                log.warning("HTTPS connection failed (%s), falling back to HTTP", e)
            except requests.exceptions.RequestException as e:
                log.warning("HTTPS connection failed (%s), falling back to HTTP", e)

        http_url = f"http://{self.host}:{self.port}/api"
        log.info("Using HTTP: %s", http_url)
        return http_url

    def close(self) -> None:
        """Close the underlying HTTP session."""
        self._session.close()

    def _make_request(
        self, method: str, endpoint: str, data: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Make a rate-limited request to Home Assistant API.

        Args:
            method: HTTP method (GET, POST, etc.)
            endpoint: API endpoint (without base URL)
            data: Optional request body

        Returns:
            Response JSON as dict

        Raises:
            ConnectionError: If unable to connect to Home Assistant
            Timeout: If request times out
            Exception: If API returns error response
        """
        self._rate_limiter.acquire()

        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

        try:
            response = self._session.request(
                method=method,
                url=url,
                headers=headers,
                json=data,
                timeout=self.timeout,
                verify=self.verify_ssl,
            )
            response.raise_for_status()
            result = response.json() if response.text else {}
            return result

        except ConnectionError as e:
            log.error(f"Connection error: {e}")
            raise

        except Timeout as e:
            log.error(f"Request timeout: {e}")
            raise

        except requests.exceptions.HTTPError as e:
            try:
                text = response.text
            except Exception:
                text = "<unreadable>"
            log.error(f"API error: {response.status_code} - {text}")
            raise

    def get_state(self, entity_id: str) -> dict[str, Any]:
        """Get the current state of an entity.

        Args:
            entity_id: Entity ID (e.g., "media_player.bedroom")

        Returns:
            State object with state, attributes, etc.
        """
        return self._make_request("GET", f"/states/{entity_id}")

    def call_service(
        self, service: str, target_entity: str, **kwargs: Any
    ) -> dict[str, Any]:
        """Call a service on an entity.

        Args:
            service: Service name (e.g., "media_player.media_play_pause")
            target_entity: Target entity ID
            **kwargs: Additional service data

        Returns:
            Response from service call
        """
        domain, service_name = service.rsplit(".", 1)
        data = {"entity_id": target_entity, **kwargs}

        return self._make_request(
            "POST", f"/services/{domain}/{service_name}", data=data
        )

    def play_pause(self, entity_id: str) -> None:
        """Toggle play/pause on media player.

        Args:
            entity_id: Target media player entity ID
        """
        try:
            self.call_service("media_player.media_play_pause", entity_id)
            log.info(f"Play/pause toggled: {entity_id}")
        except Exception as e:
            log.error(f"Failed to toggle play/pause on {entity_id}: {e}")

    def next_track(self, entity_id: str) -> None:
        """Skip to next track.

        Args:
            entity_id: Target media player entity ID
        """
        try:
            self.call_service("media_player.media_next_track", entity_id)
            log.info(f"Next track: {entity_id}")
        except Exception as e:
            log.error(f"Failed to skip to next track on {entity_id}: {e}")

    def previous_track(self, entity_id: str) -> None:
        """Skip to previous track.

        Args:
            entity_id: Target media player entity ID
        """
        try:
            self.call_service("media_player.media_previous_track", entity_id)
            log.info(f"Previous track: {entity_id}")
        except Exception as e:
            log.error(f"Failed to skip to previous track on {entity_id}: {e}")

    def volume_mute(self, entity_id: str, mute: bool) -> None:
        """Mute or unmute media player.

        Args:
            entity_id: Target media player entity ID
            mute: True to mute, False to unmute
        """
        try:
            self.call_service(
                "media_player.volume_mute", entity_id, is_volume_muted=mute
            )
            action = "muted" if mute else "unmuted"
            log.info(f"Volume {action}: {entity_id}")
        except Exception as e:
            log.error(f"Failed to mute/unmute {entity_id}: {e}")

    def _sync_volume(self, entity_id: str) -> float:
        """Fetch current volume from HA and update cache.

        Returns:
            Current volume level (0.0-1.0), defaults to 0.5 on error.
        """
        try:
            state = self.get_state(entity_id)
            current_volume = state.get("attributes", {}).get("volume_level", 0.5)
            self._volume_cache[entity_id] = current_volume
            return current_volume
        except Exception:
            return self._volume_cache.get(entity_id, 0.5)

    def volume_up(self, entity_id: str, step: float = 0.02) -> None:
        """Increase volume by step (default 2%).

        Args:
            entity_id: Target media player entity ID
            step: Volume increment (0.0-1.0, default 0.02 = 2%)
        """
        try:
            # Always sync from HA to avoid cache drift
            current_volume = self._sync_volume(entity_id)
            new_volume = round(min(1.0, current_volume + step), 3)
            self.call_service("media_player.volume_set", entity_id, volume_level=new_volume)
            self._volume_cache[entity_id] = new_volume
            log.info(f"Volume up: {entity_id} ({current_volume:.0%} → {new_volume:.0%})")
        except Exception as e:
            self._volume_cache.pop(entity_id, None)  # invalidate cache on error
            log.error(f"Failed to increase volume on {entity_id}: {e}")

    def volume_down(self, entity_id: str, step: float = 0.02) -> None:
        """Decrease volume by step (default 2%).

        Args:
            entity_id: Target media player entity ID
            step: Volume decrement (0.0-1.0, default 0.02 = 2%)
        """
        try:
            # Always sync from HA to avoid cache drift
            current_volume = self._sync_volume(entity_id)
            new_volume = round(max(0.0, current_volume - step), 3)
            self.call_service("media_player.volume_set", entity_id, volume_level=new_volume)
            self._volume_cache[entity_id] = new_volume
            log.info(f"Volume down: {entity_id} ({current_volume:.0%} → {new_volume:.0%})")
        except Exception as e:
            self._volume_cache.pop(entity_id, None)  # invalidate cache on error
            log.error(f"Failed to decrease volume on {entity_id}: {e}")

    def toggle_mute(self, entity_id: str) -> None:
        """Toggle mute state.

        Note: This is not atomic — rapid toggles may race with other HA clients.
        A short debounce window coalesces rapid calls to mitigate TOCTOU issues.

        Args:
            entity_id: Target media player entity ID
        """
        # Debounce: coalesce rapid toggle calls within a short window.
        # Uses the rate limiter lock for thread-safe debounce state.
        now = time.monotonic()
        debounce_attr = f"_mute_debounce_{entity_id}"
        with self._rate_limiter._lock:
            last = getattr(self, debounce_attr, 0.0)
            if now - last < 0.3:  # 300ms debounce window
                return
            setattr(self, debounce_attr, now)

        try:
            state = self.get_state(entity_id)
            is_muted = state.get("attributes", {}).get("is_volume_muted", False)
            self.volume_mute(entity_id, not is_muted)
        except Exception as e:
            log.error(f"Failed to toggle mute on {entity_id}: {e}")

    def select_source(self, entity_id: str, source: str) -> None:
        """Select an input source for a media player.

        Args:
            entity_id: Target media player entity ID
            source: Source name (e.g., 'tv', 'optic', 'analog', 'coaxial', 'wifi', 'bluetooth')
        """
        try:
            # Log entity state before attempting source change
            try:
                state = self.get_state(entity_id)
                available_sources = state.get("attributes", {}).get("source_list", [])
                current_source = state.get("attributes", {}).get("source", "unknown")
                log.debug(f"Entity state: {entity_id} current_source={current_source}, available={available_sources}")

                # Check if source exists
                if available_sources and source not in available_sources:
                    log.error(f"Source '{source}' not available for {entity_id}. Available: {available_sources}")
            except Exception as e:
                log.debug(f"Could not get entity state: {e}")

            # Attempt service call
            self.call_service("media_player.select_source", entity_id, source=source)
            log.info(f"Selected source on {entity_id}: {source}")
        except Exception as e:
            log.error(f"Failed to select source '{source}' on {entity_id}: {e}")

    def turn_on(self, entity_id: str) -> None:
        """Turn on media player.

        Args:
            entity_id: Target media player entity ID
        """
        try:
            self.call_service("media_player.turn_on", entity_id)
            log.info(f"Turned on: {entity_id}")
        except Exception as e:
            log.error(f"Failed to turn on {entity_id}: {e}")

    def send_remote_command(self, entity_id: str, command: str) -> None:
        """Send remote command to TV.

        Args:
            entity_id: Target remote entity ID (e.g., 'remote.tv')
            command: Remote command to send (e.g., 'KEY_NETFLIX')
        """
        try:
            self.call_service("remote.send_command", entity_id, command=command)
            log.info(f"Sent remote command: {command} to {entity_id}")
        except Exception as e:
            log.error(f"Failed to send remote command to {entity_id}: {e}")
