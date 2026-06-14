"""
Home Assistant REST API client for controlling media players.

Provides a simple wrapper around the Home Assistant REST API with
long-lived access token authentication and error handling.

Example:
    ha = HomeAssistantClient(host="192.168.1.100", port=8123, token="...")
    ha.play_pause("media_player.bedroom")
    ha.set_volume_level("media_player.bedroom", 0.5)
"""

import logging
from typing import Any

import requests
from requests.exceptions import ConnectionError, Timeout

log = logging.getLogger("ha_client")


class HomeAssistantClient:
    """Client for Home Assistant REST API."""

    def __init__(self, host: str, port: int, token: str) -> None:
        """Initialize Home Assistant client.

        Args:
            host: Home Assistant hostname or IP address
            port: Home Assistant port (typically 8123)
            token: Long-lived access token
        """
        self.host = host
        self.port = port
        self.token = token
        self.base_url = f"http://{host}:{port}/api"
        self.timeout = 5.0  # seconds
        self._volume_cache: dict[str, float] = {}  # optimistic local volume tracking

    def _make_request(
        self, method: str, endpoint: str, data: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Make a request to Home Assistant API.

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
        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

        try:
            response = requests.request(
                method=method,
                url=url,
                headers=headers,
                json=data,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json() if response.text else {}

        except ConnectionError as e:
            log.error(f"Connection error: {e}")
            raise

        except Timeout as e:
            log.error(f"Request timeout: {e}")
            raise

        except requests.exceptions.HTTPError as e:
            log.error(f"API error: {response.status_code} - {response.text}")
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

    def volume_up(self, entity_id: str, step: float = 0.02) -> None:
        """Increase volume by step (default 2%).

        Args:
            entity_id: Target media player entity ID
            step: Volume increment (0.0-1.0, default 0.02 = 2%)
        """
        try:
            if entity_id in self._volume_cache:
                current_volume = self._volume_cache[entity_id]
            else:
                state = self.get_state(entity_id)
                current_volume = state.get("attributes", {}).get("volume_level", 0.5)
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
            if entity_id in self._volume_cache:
                current_volume = self._volume_cache[entity_id]
            else:
                state = self.get_state(entity_id)
                current_volume = state.get("attributes", {}).get("volume_level", 0.5)
            new_volume = round(max(0.0, current_volume - step), 3)
            self.call_service("media_player.volume_set", entity_id, volume_level=new_volume)
            self._volume_cache[entity_id] = new_volume
            log.info(f"Volume down: {entity_id} ({current_volume:.0%} → {new_volume:.0%})")
        except Exception as e:
            self._volume_cache.pop(entity_id, None)  # invalidate cache on error
            log.error(f"Failed to decrease volume on {entity_id}: {e}")

    def toggle_mute(self, entity_id: str) -> None:
        """Toggle mute state.

        Args:
            entity_id: Target media player entity ID
        """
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
