# Alpine Linux LXC Deployment

Notes on running the ACK05 monitor in an Alpine Linux LXC container with OpenRC.

---

## Architecture

```
Proxmox host (Linux)                    Alpine LXC container
──────────────────────────────────────────────────────────────
src/host_relay.py                       src/hid_reader.py
  /dev/hidraw* → vendor/keyboard reports  TCP:6789 → JSON events  →  src/monitor.py
  systemd: ack05-relay.service                                    →  src/ha_client.py
                                                                       ↓
                                                                  HA REST API → speakers/TV
```

The relay runs on the Proxmox host (direct USB access).
The monitor runs in an Alpine LXC (TCP access only, no USB passthrough needed).

---

## Prerequisites

- Alpine Linux LXC container (3.18+)
- Network connectivity to Proxmox host (port 6789)
- Home Assistant running on the network
- Relay service running on Proxmox host

---

## Step 1: Install System Dependencies

```bash
apk update
apk add python3 py3-pip py3-virtualenv
```

---

## Step 2: Deploy Project Files

```bash
# Create directory
mkdir -p /opt/xppen
cd /opt/xppen

# Copy the repository (or clone from git)
# Copy: src/, scripts/, requirements.txt, .env.example
```

From your Mac:
```bash
scp -r src/ scripts/ requirements.txt .env.example root@<lxc-ip>:/opt/xppen/
```

---

## Step 3: Create Python Virtual Environment

```bash
cd /opt/xppen
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

---

## Step 4: Configure Environment

```bash
cp .env.example /etc/ack05-monitor.env
nano /etc/ack05-monitor.env
```

Edit `/etc/ack05-monitor.env`:
```bash
HA_HOST=192.168.1.100
HA_PORT=8123
HA_TOKEN=your_long_lived_access_token
ACK05_RELAY_HOST=192.168.1.1    # Proxmox host IP
ACK05_RELAY_PORT=6789
LOG_LEVEL=INFO
```

---

## Step 5: Install OpenRC Service

```bash
# Copy the init script
cp scripts/ack05-monitor.initd /etc/init.d/ack05-monitor

# Make it executable
chmod +x /etc/init.d/ack05-monitor

# Enable auto-start at boot
rc-update add ack05-monitor default
```

---

## Step 6: Start and Verify

```bash
# Start the service
rc-service ack05-monitor start

# Check status
rc-service ack05-monitor status

# View logs
tail -f /var/log/ack05-monitor.log
```

The monitor should log:
```
2026-06-14 12:00:00,123 [INFO] monitor: Loaded 3 media player(s) from config
2026-06-14 12:00:00,456 [INFO] monitor: Home Assistant client initialized: 192.168.1.100:8123
2026-06-14 12:00:00,789 [INFO] monitor: Scanning for XP-Pen ACK05 (VID 28BD / PID 0202)…
2026-06-14 12:00:01,012 [INFO] monitor: Listening on 1 HID interface(s). Press Ctrl-C to exit.
```

---

## Step 7: Test End-to-End

Press buttons on the ACK05 remote. You should see:

- **Relay logs** (on Proxmox host): `tail -f /var/log/ack05-relay.log` shows `KEY 1 pressed`, `DIAL clockwise Δ+1`, etc.
- **Monitor logs** (in Alpine LXC): `tail -f /var/log/ack05-monitor.log` shows device selection and HA actions
- **Home Assistant**: Your speakers/TV respond to the commands

---

## Service Management Commands

```bash
# Start/stop/restart
rc-service ack05-monitor start
rc-service ack05-monitor stop
rc-service ack05-monitor restart

# Status
rc-service ack05-monitor status

# Enable/disable auto-start
rc-update add ack05-monitor default
rc-update del ack05-monitor default

# View logs
tail -f /var/log/ack05-monitor.log
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Service won't start | Check `/etc/ack05-monitor.env` exists and has all required variables |
| No logs appear | Check `/var/log/ack05-monitor.log` permissions: `touch /var/log/ack05-monitor.log && chmod 644 /var/log/ack05-monitor.log` |
| Monitor logs "Device not found" | Check relay is running: `ssh <proxmox-host> systemctl status ack05-relay` |
| Monitor logs "Connection refused" | Check firewall: `ssh <proxmox-host> ufw allow 6789/tcp` |
| No HA actions | Validate `HA_TOKEN` with `scripts/diagnose_ha_sources.py` |
| "Environment file not found" | Ensure `/etc/ack05-monitor.env` exists and is readable |

---

## Quick Reference

| Component | Location | Service | Logs |
|---|---|---|---|
| Relay | Proxmox host | `ack05-relay.service` (systemd) | `tail -f /var/log/ack05-relay.log` |
| Monitor | Alpine LXC | `ack05-monitor` (OpenRC) | `tail -f /var/log/ack05-monitor.log` |
| Config | Alpine `/etc/ack05-monitor.env` | — | — |

---

## Key Differences from Debian Deployment

| Aspect | Debian (systemd) | Alpine (OpenRC) |
|--------|------------------|-----------------|
| Package manager | `apt` | `apk` |
| Python packages | `python3-venv python3-full` | `py3-virtualenv` |
| Init system | systemd | OpenRC |
| Service file | `.service` in `/etc/systemd/system/` | `.initd` in `/etc/init.d/` |
| Service commands | `systemctl` | `rc-service` / `rc-update` |
| Environment loading | `EnvironmentFile=` directive | `start_pre()` function with `.` sourcing |
| Logging | `StandardOutput=append:` | `output_log=` / `error_log=` variables |
| Auto-start | `systemctl enable` | `rc-update add` |
