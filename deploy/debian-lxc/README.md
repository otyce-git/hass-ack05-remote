# Debian LXC Deployment

Run the ACK05 monitor in a Debian/Ubuntu LXC container.

## When to Use
- Production deployment in Proxmox LXC
- Standard Linux environment with systemd
- Isolated monitor component

## Prerequisites
- Debian 12+ or Ubuntu 22.04+ LXC container
- Relay running on Proxmox host (see [Proxmox Host](../proxmox-host/README.md))
- Network connectivity to relay host on port 6789
- Home Assistant running and accessible

## Installation

### Step 1: Install System Dependencies

```bash
# Update package list
apt update

# Install Python and venv
apt install -y python3 python3-venv python3-full
```

### Step 2: Deploy Code

```bash
# Create directory
mkdir -p /opt/xppen
cd /opt/xppen

# Copy project files from your development machine
# Option 1: scp from your Mac
scp -r src/ scripts/ requirements.txt .env.example root@<lxc-ip>:/opt/xppen/

# Option 2: git clone (if repo is accessible)
git clone <repo-url> /opt/xppen
```

### Step 3: Create Virtual Environment

```bash
cd /opt/xppen
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

### Step 4: Configure Environment

```bash
# Copy example environment file
cp .env.example /etc/ack05-monitor.env

# Edit with your configuration
nano /etc/ack05-monitor.env
```

Set these variables:
```bash
HA_HOST=192.168.1.100
HA_PORT=8123
HA_TOKEN=your_long_lived_access_token
ACK05_RELAY_HOST=192.168.1.151
ACK05_RELAY_PORT=6789
LOG_LEVEL=INFO
```

**Important**: Set `ACK05_RELAY_HOST` to the IP address of your Proxmox host running the relay.

### Step 5: Install Systemd Service

```bash
# Copy service file
cp scripts/ack05-monitor.service /etc/systemd/system/

# Reload systemd
systemctl daemon-reload

# Enable auto-start at boot
systemctl enable ack05-monitor.service

# Start the service
systemctl start ack05-monitor.service
```

## Service Management

### Start/Stop/Restart

```bash
# Start
systemctl start ack05-monitor.service

# Stop
systemctl stop ack05-monitor.service

# Restart
systemctl restart ack05-monitor.service

# Status
systemctl status ack05-monitor.service
```

### View Logs

```bash
# Follow logs in real-time
tail -f /var/log/ack05-monitor.log

# View last 100 lines
tail -n 100 /var/log/ack05-monitor.log
```

### Disable Auto-Start

```bash
systemctl disable ack05-monitor.service
```

## Testing

### Verify Service is Running

```bash
systemctl status ack05-monitor.service
```

You should see "active (running)".

### Test Relay Connection

```bash
# Install netcat if not present
apt install -y netcat-openbsd

# Test TCP connection to relay
nc <proxmox-host-ip> 6789
```

Press buttons on the ACK05 remote. You should see JSON events:
```json
{"type": "key", "index": 1, "action": "pressed", "ts": 1718367478.832}
```

### Test Button Presses

Watch the logs while pressing buttons:

```bash
tail -f /var/log/ack05-monitor.log
```

You should see:
```
DEVICE SELECTED: LSX II
KEY 4 pressed (LSX II: play_pause)
DIAL clockwise Δ+1 (LSX II: volume_up)
```

### Test Home Assistant Integration

Press buttons and verify your Home Assistant devices respond:
- Press Key 1 to select LSX II
- Press Key 4 to play/pause
- Rotate dial to adjust volume

### Run Diagnostic Tool

```bash
cd /opt/xppen
venv/bin/python3 scripts/diagnose_ha_sources.py
```

This will test Home Assistant connectivity and source availability.

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Service won't start | Check logs: `tail -n 50 /var/log/ack05-monitor.log` |
| "Connection refused" to relay | Verify relay is running on Proxmox host and ACK05_RELAY_HOST is correct |
| "Connection refused" to Home Assistant | Verify HA_HOST and HA_TOKEN in /etc/ack05-monitor.env |
| No events in logs | Check relay is running and broadcasting events |
| "Device not found" | Monitor doesn't need USB access - check relay connection instead |
| Service crashes repeatedly | Check environment file exists and has all required variables |

### Common Issues

**Can't Connect to Relay:**
```bash
# Test connectivity
ping <proxmox-host-ip>
nc -v <proxmox-host-ip> 6789

# Check firewall on Proxmox host
ssh <proxmox-host> ufw status
ssh <proxmox-host> ufw allow 6789/tcp
```

**Environment File Not Loaded:**
Verify the service file references the correct path:
```bash
grep EnvironmentFile /etc/systemd/system/ack05-monitor.service
```

Should show: `EnvironmentFile=/etc/ack05-monitor.env`

**Home Assistant Actions Not Working:**
```bash
# Test HA connectivity
curl -H "Authorization: Bearer $HA_TOKEN" http://$HA_HOST:$HA_PORT/api/

# Run diagnostic
cd /opt/xppen
venv/bin/python3 scripts/diagnose_ha_sources.py
```

## Platform-Specific Notes

- **No USB Access**: LXC containers don't have direct USB access. The relay must run on the Proxmox host.
- **Systemd Service**: Uses systemd for process management and auto-start
- **File-Based Logging**: Logs to `/var/log/ack05-monitor.log` (not journalctl due to Proxmox's MaxLevelStore=warning)
- **Root User**: Service runs as root by default (can be changed to a dedicated user)
- **Network Only**: Monitor only needs TCP connectivity to relay, no special device access

## Advanced Configuration

### Run as Non-Root User

Create a dedicated user:
```bash
useradd -r -s /bin/false ack05
chown -R ack05:ack05 /opt/xppen
```

Edit the service file:
```bash
nano /etc/systemd/system/ack05-monitor.service
```

Change:
```ini
User=ack05
Group=ack05
```

Then:
```bash
systemctl daemon-reload
systemctl restart ack05-monitor.service
```

### Log Rotation

Create `/etc/logrotate.d/ack05-monitor`:
```
/var/log/ack05-monitor.log {
    daily
    rotate 7
    compress
    delaycompress
    missingok
    notifempty
    create 0644 root root
}
```

### Multiple Monitors

You can run multiple monitor instances (e.g., for different Home Assistant instances):

1. Copy the service file:
```bash
cp /etc/systemd/system/ack05-monitor.service /etc/systemd/system/ack05-monitor-2.service
```

2. Edit the new service file to use a different environment file:
```ini
EnvironmentFile=/etc/ack05-monitor-2.env
```

3. Create the second environment file and enable the service:
```bash
cp /etc/ack05-monitor.env /etc/ack05-monitor-2.env
nano /etc/ack05-monitor-2.env
systemctl enable ack05-monitor-2.service
systemctl start ack05-monitor-2.service
```

## Next Steps

- Review [key layout documentation](../../docs/key-layout.md) to understand button mappings
- Check [architecture documentation](../../docs/architecture.md) for system design details
- Use `scripts/diagnose_ha_sources.py` to test Home Assistant connectivity
