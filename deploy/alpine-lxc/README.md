# Alpine LXC Deployment

Run the ACK05 monitor in an Alpine Linux LXC container with OpenRC.

## When to Use
- Production deployment in Proxmox LXC
- Minimal footprint (~50MB)
- Security-focused environment
- OpenRC init system preference

## Prerequisites
- Alpine Linux 3.19+ LXC container
- Relay running on Proxmox host (see [Proxmox Host](../proxmox-host/README.md))
- Network connectivity to relay host on port 6789
- Home Assistant running and accessible

## Installation

### Step 1: Install System Dependencies

```bash
# Update package list
apk update

# Install Python and venv
apk add python3 py3-pip py3-virtualenv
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

### Step 5: Install OpenRC Service

```bash
# Copy init script
cp scripts/ack05-monitor.initd /etc/init.d/ack05-monitor

# Make executable
chmod +x /etc/init.d/ack05-monitor

# Enable auto-start at boot
rc-update add ack05-monitor default

# Start the service
rc-service ack05-monitor start
```

## Service Management

### Start/Stop/Restart

```bash
# Start
rc-service ack05-monitor start

# Stop
rc-service ack05-monitor stop

# Restart
rc-service ack05-monitor restart

# Status
rc-service ack05-monitor status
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
rc-update del ack05-monitor default
```

## Testing

### Verify Service is Running

```bash
rc-service ack05-monitor status
```

You should see "started".

### Test Relay Connection

```bash
# Install netcat if not present
apk add netcat-openbsd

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
| "Environment file not found" | Verify /etc/ack05-monitor.env exists and is readable |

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

**OpenRC Service Errors:**
```bash
# Check service syntax
rc-service ack05-monitor --dry-run

# View service script
cat /etc/init.d/ack05-monitor

# Check dependencies
rc-status
```

**Home Assistant Actions Not Working:**
```bash
# Test HA connectivity
curl -H "Authorization: Bearer $HA_TOKEN" http://$HA_HOST:$HA_PORT/api/

# Run diagnostic
cd /opt/xppen
venv/bin/python3 scripts/diagnose_ha_sources.py
```

## Platform-Specific Notes

- **OpenRC**: Uses OpenRC init system instead of systemd
- **musl libc**: Alpine uses musl libc instead of glibc (rarely an issue for Python)
- **Minimal Footprint**: Alpine base image is ~5MB, total deployment ~50MB
- **No USB Access**: LXC containers don't have direct USB access. The relay must run on the Proxmox host.
- **File-Based Logging**: Logs to `/var/log/ack05-monitor.log`
- **Root User**: Service runs as root by default (can be changed to a dedicated user)

## Advanced Configuration

### Run as Non-Root User

Create a dedicated user:
```bash
adduser -D -s /bin/false ack05
chown -R ack05:ack05 /opt/xppen
```

Edit the init script:
```bash
nano /etc/init.d/ack05-monitor
```

Add to `start_pre()`:
```bash
command_user="ack05"
```

Then:
```bash
rc-service ack05-monitor restart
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

Install logrotate:
```bash
apk add logrotate
```

### Multiple Monitors

You can run multiple monitor instances (e.g., for different Home Assistant instances):

1. Copy the init script:
```bash
cp /etc/init.d/ack05-monitor /etc/init.d/ack05-monitor-2
```

2. Edit the new init script to use a different environment file and log file:
```bash
nano /etc/init.d/ack05-monitor-2
```

Change:
```bash
output_log="/var/log/ack05-monitor-2.log"
error_log="/var/log/ack05-monitor-2.log"
```

And in `start_pre()`:
```bash
. /etc/ack05-monitor-2.env
```

3. Create the second environment file and enable the service:
```bash
cp /etc/ack05-monitor.env /etc/ack05-monitor-2.env
nano /etc/ack05-monitor-2.env
chmod +x /etc/init.d/ack05-monitor-2
rc-update add ack05-monitor-2 default
rc-service ack05-monitor-2 start
```

## Next Steps

- Review [key layout documentation](../../docs/key-layout.md) to understand button mappings
- Check [architecture documentation](../../docs/architecture.md) for system design details
- Use `scripts/diagnose_ha_sources.py` to test Home Assistant connectivity
