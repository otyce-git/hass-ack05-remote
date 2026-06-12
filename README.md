# XP-Pen ACK05 Home Automation Controller

Controls **KEF LSX II** speakers and a **Samsung TV** via Home Assistant using the
**XP-Pen ACK05 Wireless Shortcut Remote** (10 buttons + scroll dial).

```
[14:23:01.412]  DEVICE SELECTED: LSX II
[14:23:04.100]  DIAL   clockwise             Δ+1   (LSX II: volume_up)
[14:23:06.200]  KEY 8  released (HDMI)             (LSX II: select_source → tv)
[14:23:09.000]  DEVICE SELECTED: TV
[14:23:09.500]  KEY 7  pressed  (TV: remote_command → KEY_NETFLIX)
```

---

## Current Key Layout

Keys 1–3 select the active device. Keys 4–10 and the dial then act on that device.

### Key 1 selected — KEF LSX II

| Input | Action |
|-------|--------|
| Key 4 | Play/Pause |
| Key 5 | Next Track |
| Key 6 | Previous Track |
| Key 7 | *(reserved)* |
| Key 8 short | Source → HDMI ARC |
| Key 8 long | Source → Optical |
| Key 9 short | Source → Aux (3.5mm) |
| Key 9 long | Source → Bluetooth |
| Key 10 short | Source → USB |
| Key 10 long | Source → WiFi/AirPlay |
| Dial CW | Volume +2% |
| Dial CCW | Volume −2% |
| Dial press | Toggle Mute |

### Key 2 selected — Samsung TV *(planned)*

| Input | Action |
|-------|--------|
| Key 4 | Play/Pause |
| Key 5 | Volume Up |
| Key 6 | Volume Down |
| Key 7 | Launch Netflix |
| Key 8 | Navigate Up |
| Key 9 | Navigate Down |
| Key 10 | Select/Enter |
| Dial CW | Navigate Right |
| Dial CCW | Navigate Left |
| Dial press | Back |

---

## Architecture

The ACK05 USB receiver cannot be read inside Docker Desktop on macOS (IOKit
exclusive access). A **host-side relay** reads the HID device and forwards
events over TCP to the container:

```
macOS host                          Docker container
──────────────────────────────────────────────────────────────
src/host_relay.py                   src/hid_reader.py
  hid library → 0xf0 reports   →   TCP:6789 → JSON events  →  src/monitor.py
  broadcast JSON lines              KeyEvent/DialEvent               ↓
                                                              src/ha_client.py
                                                              HA REST API → speakers/TV
```

### File roles

| File | Runs on | Purpose |
|---|---|---|
| `src/host_relay.py` | macOS host | Reads HID, decodes reports, broadcasts JSON over TCP:6789 |
| `src/hid_reader.py` | Container | TCP client; parses JSON into typed events |
| `src/monitor.py` | Container | Dispatches events to HA actions |
| `src/ha_client.py` | Container | Home Assistant REST API wrapper |
| `src/ha_config.json` | Container | Key/dial mappings and entity IDs |

---

## Quick Start (macOS + Docker Desktop)

### Prerequisites

- Docker Desktop with [USB/IP support](https://docs.docker.com/desktop/features/usbip/) enabled
- Home Assistant running on the local network
- KEF LSX II added to HA via [hass-kef-connector](https://github.com/N0ciple/hass-kef-connector) (HACS)
- Samsung TV added to HA via the built-in Samsung Smart TV integration *(for TV control)*

### 1. Copy and populate the environment file

```bash
cp .env.example .env
# Edit .env: set HA_HOST, HA_TOKEN
```

### 2. Build and start the container

```bash
docker compose build
docker compose up -d
```

### 3. Start the host relay on macOS

```bash
python3 src/host_relay.py
```

> The relay must run on the macOS host (not inside Docker) because it reads the
> HID device directly via the `hid` library.

### 4. Attach the USB receiver

Use Docker Desktop → USB/IP to attach the ACK05 wireless USB receiver to the
running container, or leave it on the Mac (the relay handles it).

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `HA_HOST` | — | Home Assistant IP or hostname (e.g. `192.168.1.105`) |
| `HA_PORT` | `8123` | Home Assistant port |
| `HA_TOKEN` | — | Long-lived access token (from HA → Profile → Security) |
| `ACK05_RELAY_HOST` | — | `host:port` of the relay (`host.docker.internal:6789`) |
| `ACK05_RELAY_PORT` | `6789` | Port the relay listens on |
| `LOG_LEVEL` | `INFO` | Python logging level |

---

## Home Assistant Entities

| Entity | Integration | Purpose |
|--------|-------------|---------|
| `media_player.lsxii` | hass-kef-connector | KEF LSX II (sources, volume) |
| `media_player.tv` | Samsung Smart TV (built-in) | TV media player |
| `remote.tv` | Samsung Smart TV (built-in) | TV remote commands |

---

## Linux / Proxmox Deployment

See [`docs/proxmox-lxc-deployment.md`](docs/proxmox-lxc-deployment.md) for running
`host_relay.py` on a Proxmox host with the container in an LXC.

```bash
docker compose up -d
```

