# macOS Development

Run the ACK05 monitor on macOS for local development and testing.

## When to Use
- Local development and testing
- Quick prototyping of new features
- Debugging HID device communication

## Prerequisites
- macOS 12+ (Monterey or later)
- Python 3.11+
- Home Assistant running and accessible
- ACK05 USB receiver plugged into your Mac

## Installation

### Step 1: Install Dependencies

```bash
# Install Python packages
pip3 install -r requirements.txt
pip3 install -r requirements-host.txt
```

### Step 2: Configure Environment

```bash
# Copy example environment file
cp .env.example .env

# Edit with your Home Assistant details
nano .env
```

Set these variables:
```bash
HA_HOST=192.168.1.100
HA_PORT=8123
HA_TOKEN=your_long_lived_access_token
LOG_LEVEL=INFO
```

## Running

### Start the Relay

The relay reads the USB device and broadcasts events over TCP:

```bash
python3 src/host_relay.py
```

You should see:
```
Relay listening on port 6789. Waiting for container clients…
Found 8 HID interface(s). Listening for button events.
  path=/dev/hidraw2  usage_page=0xff0a  -> vendor (all events)
Opened vendor HID path b'/dev/hidraw2'
Raw mode init sent — full raw decoding active
```

### Start the Monitor

In a separate terminal, run the monitor:

```bash
python3 src/monitor.py
```

You should see:
```
Loaded 3 media player(s) from config
Home Assistant client initialized: 192.168.1.100:8123
Scanning for XP-Pen ACK05 (VID 28BD / PID 0202)…
Listening on 1 HID interface(s). Press Ctrl-C to exit.
```

## Testing

### Verify Relay is Running

```bash
# Check if relay is listening
lsof -i :6789
```

You should see the Python process listening on port 6789.

### Test Button Presses

Press buttons on the ACK05 remote. You should see events in the relay terminal:

```
KEY 1 pressed
KEY 1 released
DIAL clockwise Δ+1
DIAL press
DIAL release
```

### Test Monitor Integration

Press buttons and check the monitor terminal for Home Assistant actions:

```
DEVICE SELECTED: LSX II
KEY 4 pressed (LSX II: play_pause)
DIAL clockwise Δ+1 (LSX II: volume_up)
```

### Test Home Assistant

Verify that your Home Assistant devices respond:
- Press Key 1 to select LSX II
- Press Key 4 to play/pause
- Rotate dial to adjust volume

## Stopping

Press `Ctrl+C` in each terminal to stop the relay and monitor.

## Troubleshooting

| Issue | Solution |
|-------|----------|
| "Device not found" | Check USB receiver is plugged in: `system_profiler SPUSBDataType \| grep -i ack05` |
| "Permission denied" on HID device | macOS may require accessibility permissions: System Preferences → Security & Privacy → Privacy → Accessibility |
| "Connection refused" to Home Assistant | Verify HA_HOST and HA_TOKEN in .env file |
| No events in relay | Try unplugging and replugging the USB receiver |
| Monitor can't connect to relay | Ensure relay is running first, then start monitor |

## Platform-Specific Notes

- **IOKit Exclusive Access**: macOS uses IOKit for HID devices, which prevents Docker containers from accessing the USB device directly. This is why the relay must run on the host.
- **No Service Management**: For development, we run processes manually. For production, use a proper deployment platform.
- **USB/IP Alternative**: If you need to test Docker deployment on macOS, see [host-setup.md](host-setup.md) for USB/IP configuration.

## Next Steps

- Review [key layout documentation](../../docs/key-layout.md) to understand button mappings
- Check [architecture documentation](../../docs/architecture.md) for system design details
- Use `scripts/diagnose_ha_sources.py` to test Home Assistant connectivity
