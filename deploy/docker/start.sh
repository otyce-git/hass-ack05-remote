#!/usr/bin/env bash
# Entrypoint for the Docker container.
# The device is read by host_relay.py on the macOS host and forwarded to this
# container over TCP (ACK05_RELAY_HOST=host.docker.internal:6789).
set -euo pipefail

exec python -u /app/src/monitor.py "$@"
