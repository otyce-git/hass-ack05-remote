# Deployment Guide

This project supports multiple deployment platforms to fit different environments and use cases.

## Architecture Overview

The system consists of two components:

1. **Relay** (`src/host_relay.py`) - Runs on a machine with direct USB access to the ACK05 receiver
2. **Monitor** (`src/monitor.py`) - Connects to the relay via TCP and dispatches events to Home Assistant

```
USB Device → Relay (TCP:6789) → Monitor → Home Assistant
```

## Security

### Relay Authentication

The relay supports shared-secret authentication. Set `ACK05_RELAY_SECRET` on both the relay and monitor to enable it. Without a secret, anyone on the network can connect and receive/inject events.

### Relay Bind Address

By default, the relay binds to `127.0.0.1` (localhost only). Set `ACK05_RELAY_BIND=0.0.0.0` only if the monitor runs on a different machine. **Warning**: binding to `0.0.0.0` without a shared secret exposes the relay to the entire network.

### Non-Root Operation

All services now run as a dedicated `ack05` user instead of root. For the relay (which needs HID access), you must set up a udev rule:

```bash
# /etc/udev/rules.d/99-ack05.rules
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="28bd", ATTRS{idProduct}=="0202", GROUP="ack05", MODE="0660"
```

Then reload udev: `sudo udevadm control --reload-rules && sudo udevadm trigger`

### HTTPS Support

Set `HA_SSL=true` to use HTTPS for Home Assistant connections. Certificate validation is disabled (self-signed certs are accepted). If HTTPS fails, the client falls back to HTTP automatically.

### Docker Security

The Docker deployment no longer uses `--privileged`. Instead, specific devices are passed through. Adjust the device paths in `docker-compose.yml` to match your system.

## Platform Comparison

| Platform | Use Case | Complexity | Init System | Recommended For |
|----------|----------|------------|-------------|-----------------|
| [macOS](macos/README.md) | Development | Low | Manual | Local testing and development |
| [Proxmox Host](proxmox-host/README.md) | Production relay | Medium | systemd | USB device access on Proxmox |
| [Debian LXC](debian-lxc/README.md) | Production monitor | Medium | systemd | Standard Linux container |
| [Alpine LXC](alpine-lxc/README.md) | Production monitor | Medium | OpenRC | Minimal footprint container |
| [Docker](docker/README.md) | Containerized | Low | Docker | Isolated deployment |

## Choosing a Platform

### For Development
Use **macOS** for local development and testing. Run both relay and monitor manually.

### For Production
**Recommended setup:**
- **Proxmox Host** for the relay (direct USB access)
- **Debian LXC** or **Alpine LXC** for the monitor (isolated, lightweight)

**Alternative:**
- **Docker** for the monitor if you prefer container isolation

### Platform-Specific Considerations

**macOS:**
- ✅ Easy setup, no system configuration needed
- ❌ Not suitable for 24/7 operation
- ❌ Requires manual process management

**Proxmox Host:**
- ✅ Direct USB access (no passthrough needed)
- ✅ Native Linux HID support
- ✅ Systemd service management
- ⚠️ Requires Proxmox VE 8.x
- ⚠️ Requires udev rule for non-root HID access

**Debian LXC:**
- ✅ Standard Linux environment
- ✅ Systemd service management
- ✅ Well-documented, familiar tools
- ⚠️ Requires network connectivity to relay

**Alpine LXC:**
- ✅ Minimal footprint (~50MB)
- ✅ Fast boot times
- ✅ Security-focused
- ⚠️ OpenRC instead of systemd
- ⚠️ musl libc (rarely an issue for Python)

**Docker:**
- ✅ Isolated environment
- ✅ Easy to deploy and update
- ✅ Portable across systems
- ⚠️ Requires Docker installation
- ⚠️ Network configuration needed

## Common Requirements

All platforms require:

1. **Home Assistant** running and accessible
2. **Long-lived access token** from Home Assistant
3. **Network connectivity** between relay and monitor (if separate)
4. **ACK05 USB receiver** plugged into the relay host

## Getting Started

1. Choose your platform from the table above
2. Follow the platform-specific README in `deploy/<platform>/README.md`
3. Configure environment variables (see `.env.example`)
4. Test the deployment using the platform's testing section

## Environment Variables

All platforms use the same environment variables:

| Variable | Required | Description |
|----------|----------|-------------|
| `HA_HOST` | Yes | Home Assistant IP or hostname |
| `HA_PORT` | No | Home Assistant port (default: 8123) |
| `HA_SSL` | No | Use HTTPS (true/false, default: false). Falls back to HTTP on failure. |
| `HA_TOKEN` | Yes | Long-lived access token |
| `ACK05_RELAY_HOST` | Monitor only | Relay host IP (default: localhost) |
| `ACK05_RELAY_PORT` | No | Relay port (default: 6789) |
| `ACK05_RELAY_SECRET` | No | Shared secret for relay authentication |
| `ACK05_RELAY_BIND` | Relay only | Bind address (default: 127.0.0.1) |
| `LOG_LEVEL` | No | Logging level (default: INFO) |

## Troubleshooting

See the troubleshooting section in your platform-specific README, or check:

- [Key layout documentation](../docs/key-layout.md) for button mappings
- `scripts/diagnose_ha_sources.py` for Home Assistant connectivity issues

## Adding a New Platform

See [TEMPLATE.md](TEMPLATE.md) for guidelines on adding support for new platforms.
