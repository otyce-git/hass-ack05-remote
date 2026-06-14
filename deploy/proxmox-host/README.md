# Proxmox Host Deployment

Run the ACK05 relay on a Proxmox VE host with direct USB access.

## When to Use
- Production deployment on Proxmox VE
- Direct USB device access (no passthrough needed)
- Relay component for LXC/Docker monitor deployments

## Prerequisites
- Proxmox VE 8.x or later
- ACK05 USB receiver plugged into Proxmox host
- Network connectivity to monitor (LXC or Docker container)
- Root access to Proxmox host

## Installation

### Step 1: Install System Dependencies

```bash
# Update package list
apt update

# Install Python, venv, and HID library
apt install -y python3 python3-venv python3-full libhidapi-hidraw0
```

### Step 2: Deploy Code

```bash
# Create directory
mkdir -p /opt/xppen
cd /opt/xppen

# Copy project files from your development machine
# Option 1: scp from your Mac
scp -r src/ scripts/ requirements-host.txt root@<proxmox-ip>:/opt/xppen/

# Option 2: git clone (if repo is accessible)
git clone <repo-url> /opt/xppen
```

### Step 3: Create Virtual Environment

```bash
cd /opt/xppen
python3 -m venv venv
venv/bin/pip install -r requirements-host.txt
```

### Step 4: Verify USB Device

```bash
# Check device is detected
venv/bin/python3 -c "import hid; print(hid.enumerate(0x28BD, 0x0202))"
```

You should see a list of HID interfaces. If empty, check the USB connection.

### Step 5: Install Systemd Service

```bash
# Copy service file
cp scripts/ack05-relay.service /etc/systemd/system/

# Reload systemd
systemctl daemon-reload

# Enable auto-start at boot
systemctl enable ack05-relay.service

# Start the service
systemctl start ack05-relay.service
```

## Service Management

### Start/Stop/Restart

```bash
# Start
systemctl start ack05-relay.service

# Stop
systemctl stop ack05-relay.service

# Restart
systemctl restart ack05-relay.service

# Status
systemctl status ack05-relay.service
```

### View Logs

```bash
# Follow logs in real-time
tail -f /var/log/ack05-relay.log

# View last 100 lines
tail -n 100 /var/log/ack05-relay.log
```

### Disable Auto-Start

```bash
systemctl disable ack05-relay.service
```

## Testing

### Verify Service is Running

```bash
systemctl status ack05-relay.service
```

You should see "active (running)".

### Check Relay is Listening

```bash
ss -tlnp | grep 6789
```

You should see:
```
LISTEN 0 8 0.0.0.0:6789 0.0.0.0:* users:(("python3",pid=...))
```

### Test Button Presses

Watch the logs while pressing buttons:

```bash
tail -f /var/log/ack05-relay.log
```

You should see:
```
KEY 1 pressed
KEY 1 released
DIAL clockwise Δ+1
DIAL press
DIAL release
```

### Test TCP Connectivity

From another machine (LXC or Docker host):

```bash
nc <proxmox-host-ip> 6789
```

Press buttons on the ACK05 remote. You should see JSON events:
```json
{"type": "key", "index": 1, "action": "pressed", "ts": 1718367478.832}
{"type": "key", "index": 1, "action": "released", "ts": 1718367478.982}
```

### Test with Monitor

Deploy a monitor (see [Debian LXC](../debian-lxc/README.md) or [Alpine LXC](../alpine-lxc/README.md)) and verify it receives events and triggers Home Assistant actions.

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Service won't start | Check logs: `tail -n 50 /var/log/ack05-relay.log` |
| "Device not found" | Verify USB receiver is plugged in: `lsusb \| grep -i ack05` |
| "Permission denied" on HID device | Run as root (service already does this) |
| Port 6789 already in use | Check for conflicting processes: `ss -tlnp \| grep 6789` |
| Monitor can't connect | Check firewall: `ufw allow 6789/tcp` |
| No events in logs | Try unplugging and replugging USB receiver |

### Common Issues

**Kernel BPF Driver (Proxmox 9.x / kernel 6.3+):**
Linux kernels 6.3+ include a BPF HID driver for the ACK05 that may interfere with raw mode. If you see "Unknown combo" messages in logs, the BPF driver is active.

Solution: Disable the BPF driver:
```bash
# Blacklist the BPF driver
echo "blacklist hid_bpf" > /etc/modprobe.d/hid_bpf.conf
update-initramfs -u
reboot
```

**Firewall Blocking Connections:**
If monitors can't connect to the relay:
```bash
# Allow port 6789
ufw allow 6789/tcp

# Or with iptables
iptables -A INPUT -p tcp --dport 6789 -j ACCEPT
```

**USB Device Not Detected:**
```bash
# Check USB devices
lsusb

# Check HID devices
ls -la /dev/hidraw*

# Check kernel messages
dmesg | grep -i hid
```

## Platform-Specific Notes

- **Direct USB Access**: Proxmox host has direct access to USB devices, no passthrough needed
- **Systemd Service**: Uses systemd for process management and auto-start
- **File-Based Logging**: Logs to `/var/log/ack05-relay.log` (not journalctl due to Proxmox's MaxLevelStore=warning)
- **Root User**: Service runs as root to access HID devices
- **Network Binding**: Relay listens on all interfaces (0.0.0.0:6789) by default

## Advanced Configuration

### Change Relay Port

Edit the service file:
```bash
nano /etc/systemd/system/ack05-relay.service
```

Add environment variable:
```ini
Environment=ACK05_RELAY_PORT=7000
```

Then:
```bash
systemctl daemon-reload
systemctl restart ack05-relay.service
```

### Bind to Specific Interface

Edit `src/host_relay.py` and change the bind address:
```python
server_sock.bind(("192.168.1.151", RELAY_PORT))  # Specific IP
```

### Log Rotation

Create `/etc/logrotate.d/ack05-relay`:
```
/var/log/ack05-relay.log {
    daily
    rotate 7
    compress
    delaycompress
    missingok
    notifempty
    create 0644 root root
}
```

## Next Steps

- Deploy a monitor: [Debian LXC](../debian-lxc/README.md) or [Alpine LXC](../alpine-lxc/README.md)
- Review [key layout documentation](../../docs/key-layout.md) to understand button mappings
- Check [architecture documentation](../../docs/architecture.md) for system design details
