# Proxmox LXC Deployment

Notes on running the ACK05 monitor stack on Proxmox with the USB receiver
plugged into the Proxmox host and the monitor running in an LXC container.

---

## Architecture

```
Proxmox host (Linux)                    LXC container
──────────────────────────────────────────────────────────────
src/host_relay.py                       src/hid_reader.py
  /dev/hidraw* → vendor/keyboard reports  TCP:6789 → JSON events  →  src/monitor.py
  systemd: ack05-relay.service                                    →  src/ha_client.py
                                                                       ↓
                                                                  HA REST API → speakers/TV
```

The relay runs on the Proxmox host (direct USB access).
The monitor runs in an LXC (TCP access only, no USB passthrough needed).

---

## Prerequisites

- Proxmox VE 8.x or 9.x (kernel 6.8+)
- USB receiver plugged into Proxmox host
- LXC container created (Debian 12 or Ubuntu 22.04+)
- Home Assistant running on the network

---

## Step 1: Install dependencies on Proxmox host

```bash
# Install Python, venv support, and HID library
apt update
apt install -y python3 python3-venv python3-full libhidapi-hidraw0
```

---

## Step 2: Deploy code to Proxmox host

```bash
# Create directory
mkdir -p /opt/xppen
cd /opt/xppen

# Copy the repository (or clone from git)
# Copy: src/, scripts/, requirements-host.txt

# Create virtual environment and install dependencies
python3 -m venv venv
venv/bin/pip install -r requirements-host.txt

# Verify the device is detected
venv/bin/python3 -c "import hid; print(hid.enumerate(0x28BD, 0x0202))"
```

You should see a list of HID interfaces. If empty, check the USB connection.

---

## Step 3: Install and start the relay service

```bash
# Copy the systemd service file
cp scripts/ack05-relay.service /etc/systemd/system/

# Reload systemd
systemctl daemon-reload

# Enable and start
systemctl enable --now ack05-relay.service

# Check status
systemctl status ack05-relay.service

# View logs
journalctl -u ack05-relay.service -f
```

The relay should log: `Relay listening on port 6789. Waiting for container clients…`

---

## Step 4: Install dependencies in LXC

```bash
# Inside the LXC container
apt update
apt install -y python3 python3-venv python3-full
```

---

## Step 5: Deploy code to LXC

```bash
# Create directory
mkdir -p /opt/xppen
cd /opt/xppen

# Copy the repository (or clone from git)
# Copy: src/, scripts/, requirements.txt, .env.example

# Create virtual environment and install dependencies
python3 -m venv venv
venv/bin/pip install -r requirements.txt

# Create environment file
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

## Step 6: Install and start the monitor service

```bash
# Copy the systemd service file
cp scripts/ack05-monitor.service /etc/systemd/system/

# Reload systemd
systemctl daemon-reload

# Enable and start
systemctl enable --now ack05-monitor.service

# Check status
systemctl status ack05-monitor.service

# View logs
journalctl -u ack05-monitor.service -f
```

The monitor should log: `Listening on 1 HID interface(s).`

---

## Kernel BPF Driver (Proxmox 9.x / kernel 6.3+)

Linux kernels 6.3+ ship a BPF HID driver (`XPPen__ACK05.bpf.c`) that auto-loads
when the ACK05 is detected. This driver may:

- Intercept vendor interface (0xFF0A) reports before hidraw exposes them
- Translate them into standard keyboard reports on the keyboard interface
- Potentially block the raw mode init command

**The updated `host_relay.py` handles this automatically:**

1. Tries the vendor interface first (raw mode, full control)
2. Falls back to the keyboard interface if vendor is unavailable
3. Decodes keyboard reports using the BPF-translated keycodes

**Testing interface availability:**

```bash
# Run host_relay.py in debug mode to see which interfaces are used
LOG_LEVEL=DEBUG /opt/xppen/venv/bin/python3 src/host_relay.py
```

Look for log lines like:
```
path=/dev/hidraw0  usage_page=0xff0a  -> vendor (all events)
path=/dev/hidraw1  usage_page=0x0001  -> keyboard (fallback)
```

If you see only keyboard interfaces, the BPF driver is active. This is fine —
the relay will still work, but dial press may not be available (the BPF driver
may not map it to a keycode).

**Disabling the BPF driver (optional):**

If you need full vendor interface access (e.g., for dial press), you can disable
the BPF driver by blacklisting it:

```bash
# Create a modprobe blacklist file
echo "blacklist hid_bpf" > /etc/modprobe.d/hid_bpf.conf

# Update initramfs
update-initramfs -u

# Reboot
reboot
```

After reboot, the vendor interface should be accessible.

---

## Udev rule (optional — stabilises device paths)

Create `/etc/udev/rules.d/99-ack05.rules` on the Proxmox host:

```
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="28bd", ATTRS{idProduct}=="0202", \
  SYMLINK+="ack05_hid%n", MODE="0660", GROUP="plugdev"
```

Reload rules:

```bash
udevadm control --reload-rules && udevadm trigger
```

The device will then appear at `/dev/ack05_hid0`, `/dev/ack05_hid1`, etc.,
regardless of boot order.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Relay logs "Device not found" | Check USB connection; run `lsusb \| grep 28bd` |
| Monitor logs "Device not found" | Check relay is running: `systemctl status ack05-relay` |
| Monitor logs "Connection refused" | Check firewall: `ufw allow 6789/tcp` on Proxmox host |
| No events in monitor logs | Run relay in debug mode: `LOG_LEVEL=DEBUG /opt/xppen/venv/bin/python3 src/host_relay.py` |
| Dial press not working | BPF driver may not map it; try disabling BPF (see above) |
| "Unknown combo" in relay logs | BPF driver mapped a new keycode; add it to `_BUTTON_MAP` in `host_relay.py` |

---

## Quick reference

| Component | Location | Service | Logs |
|---|---|---|---|
| Relay | Proxmox host | `ack05-relay.service` | `journalctl -u ack05-relay` |
| Monitor | LXC container | `ack05-monitor.service` | `journalctl -u ack05-monitor` |
| Config | LXC `/etc/ack05-monitor.env` | — | — |

---

## Alternative: USB HID passthrough into LXC

If you want to run the relay inside the LXC (not recommended), see the original
Option B documentation. This requires hidraw passthrough and is more complex.
