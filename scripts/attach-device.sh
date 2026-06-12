#!/usr/bin/env bash
# Attach the XP-Pen ACK05 USB receiver into Docker Desktop's Linux VM via USB/IP.
#
# This script must run INSIDE the container (called by postStartCommand).
# It enters the Docker VM's mount namespace (where usbip tools live) and attaches
# the ACK05 by matching its VID:PID (28bd:0202).
#
# Pre-requisite: the jiegec/usbip host server must already be running on the
# macOS host. See scripts/host-setup.md.

set -euo pipefail

HOST="host.docker.internal"
VID_PID="28bd:0202"

echo "[attach-device] Querying USB/IP server at ${HOST}:3240 …"

# Enter the mount namespace of PID 1 (Docker Desktop's init process) where the
# Linux usbip kernel tools are pre-installed by Docker Desktop.
USBIP="nsenter --mount=/proc/1/ns/mnt -- usbip"

if ! ${USBIP} list -r "${HOST}" &>/dev/null; then
    echo "[attach-device] WARNING: USB/IP server not reachable at ${HOST}."
    echo "                Make sure jiegec/usbip host is running on the Mac."
    echo "                See scripts/host-setup.md for instructions."
    exit 0   # non-fatal — container still starts, monitor will retry
fi

# Find the bus ID for the ACK05 (VID:PID 28bd:0202)
BUS_ID=$(${USBIP} list -r "${HOST}" 2>/dev/null \
    | grep -i "${VID_PID}" \
    | awk -F: '{print $1}' \
    | tr -d ' ' \
    | head -1)

if [[ -z "${BUS_ID}" ]]; then
    echo "[attach-device] WARNING: ACK05 (${VID_PID}) not found in USB/IP export list."
    echo "                Is the USB receiver plugged into the Mac?"
    exit 0
fi

echo "[attach-device] Attaching bus ID ${BUS_ID} (${VID_PID}) …"
${USBIP} attach -r "${HOST}" -b "${BUS_ID}"
echo "[attach-device] Done. Device should now appear as /dev/hidraw* inside the container."
