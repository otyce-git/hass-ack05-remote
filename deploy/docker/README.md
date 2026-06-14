# Docker Deployment

Run the ACK05 monitor in a Docker container.

## When to Use
- Containerized deployment
- Isolated environment
- Easy updates and rollbacks
- Cross-platform portability

## Prerequisites
- Docker 20.10+ installed
- Relay running on a host machine (see [Proxmox Host](../proxmox-host/README.md) or [macOS](../macos/README.md))
- Network connectivity to relay host on port 6789
- Home Assistant running and accessible

## Installation

### Step 1: Build the Docker Image

```bash
# From the project root
docker build -t ack05-monitor:latest .
```

### Step 2: Configure Environment

Create a `.env` file:

```bash
cp .env.example .env
nano .env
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

**Important**: Set `ACK05_RELAY_HOST` to the IP address of the machine running the relay.

### Step 3: Run the Container

```bash
docker run -d \
  --name ack05-monitor \
  --restart unless-stopped \
  --env-file .env \
  ack05-monitor:latest
```

Or use docker-compose:

```bash
docker-compose up -d
```

## Service Management

### Start/Stop/Restart

```bash
# Start
docker start ack05-monitor

# Stop
docker stop ack05-monitor

# Restart
docker restart ack05-monitor
```

### View Logs

```bash
# Follow logs in real-time
docker logs -f ack05-monitor

# View last 100 lines
docker logs --tail 100 ack05-monitor
```

### Update to New Version

```bash
# Pull latest code
git pull

# Rebuild image
docker build -t ack05-monitor:latest .

# Recreate container
docker stop ack05-monitor
docker rm ack05-monitor
docker run -d \
  --name ack05-monitor \
  --restart unless-stopped \
  --env-file .env \
  ack05-monitor:latest
```

### Remove Container

```bash
docker stop ack05-monitor
docker rm ack05-monitor
```

## Testing

### Verify Container is Running

```bash
docker ps | grep ack05-monitor
```

You should see the container with status "Up".

### Test Relay Connection

```bash
# From inside the container
docker exec -it ack05-monitor nc <relay-host-ip> 6789
```

Press buttons on the ACK05 remote. You should see JSON events.

### Test Button Presses

Watch the container logs while pressing buttons:

```bash
docker logs -f ack05-monitor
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

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Container exits immediately | Check logs: `docker logs ack05-monitor` |
| "Connection refused" to relay | Verify ACK05_RELAY_HOST is correct and relay is running |
| "Connection refused" to Home Assistant | Verify HA_HOST and HA_TOKEN in .env file |
| No events in logs | Check relay is running and broadcasting events |
| Container can't reach relay | Ensure firewall allows port 6789 between container and relay host |

### Common Issues

**Container can't connect to relay on localhost:**
If the relay is running on the same machine as Docker, use `host.docker.internal` instead of `localhost`:
```bash
ACK05_RELAY_HOST=host.docker.internal
```

**Network connectivity issues:**
Test from inside the container:
```bash
docker exec -it ack05-monitor sh
# Inside container:
ping <relay-host-ip>
nc -v <relay-host-ip> 6789
```

## Platform-Specific Notes

- **No USB Access**: The Docker container cannot access the USB device directly. The relay must run on a host machine with USB access.
- **Network Mode**: By default, the container uses bridge networking. If you need host networking, add `--network host` to the docker run command.
- **Volume Mounts**: The container doesn't require any volume mounts. All configuration is via environment variables.
- **Resource Usage**: The monitor is lightweight (~50MB RAM, minimal CPU).

## Advanced Configuration

### Custom Docker Network

```bash
# Create a custom network
docker network create ack05-network

# Run container on custom network
docker run -d \
  --name ack05-monitor \
  --network ack05-network \
  --restart unless-stopped \
  --env-file .env \
  ack05-monitor:latest
```

### Docker Compose with Relay

If you want to run both relay and monitor in Docker (relay on host network):

```yaml
version: '3.8'
services:
  ack05-relay:
    build: .
    command: python3 src/host_relay.py
    network_mode: host
    devices:
      - /dev/hidraw0:/dev/hidraw0
      - /dev/hidraw1:/dev/hidraw1
      - /dev/hidraw2:/dev/hidraw2
    restart: unless-stopped

  ack05-monitor:
    build: .
    env_file: .env
    environment:
      - ACK05_RELAY_HOST=host.docker.internal
    depends_on:
      - ack05-relay
    restart: unless-stopped
```

## Next Steps

- Review [key layout documentation](../../docs/key-layout.md) to understand button mappings
- Check [architecture documentation](../../docs/architecture.md) for system design details
- Use `scripts/diagnose_ha_sources.py` to test Home Assistant connectivity
