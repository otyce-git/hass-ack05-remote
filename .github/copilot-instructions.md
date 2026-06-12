# Copilot Instructions — XP-Pen ACK05 Monitor

This file provides persistent context for AI sessions working in this repository.
Read it before making any changes.

---

## What this project does

Monitors all input from the **XP-Pen ACK05 Wireless Shortcut Remote**
(VID `0x28BD`, PID `0x0202`) and prints timestamped events:

- 10 programmable buttons (KEY 1–10 pressed/released)
- Dial clockwise / counter-clockwise (Δ±1 per tick)
- Dial center press (pressed/released)

---

## Architecture

The device cannot be read directly inside Docker Desktop on macOS (IOKit exclusive
access, no hidraw in LinuxKit). The solution is a **socket relay**:

```
macOS host                      Docker container
──────────────────────────────────────────────────────
src/host_relay.py               src/hid_reader.py  (relay mode)
  reads HID via hid library  →  connects TCP:6789       →  src/monitor.py
  broadcasts JSON lines          decodes JSON                prints events
```

### File roles

| File | Runs on | Purpose |
|---|---|---|
| `src/host_relay.py` | macOS host | Opens vendor HID interface, decodes 0xf0 reports, broadcasts JSON over TCP:6789 |
| `src/hid_reader.py` | Docker container | TCP client; parses JSON lines into `KeyEvent`/`DialEvent`/`DialPressEvent`; also has a legacy direct-HID path |
| `src/monitor.py` | Docker container | Entry point; prints events to stdout |

---

## Device protocol — vendor 0xf0 report layout

The ACK05 exposes three HID interfaces. **Only usage_page 0xFF0A (vendor) can be
opened on macOS** — the other two (0x0001 keyboard/mouse, 0x000D digitizer) are
claimed exclusively by macOS IOKit/HIDEventSystemServer.

All input is available from the vendor interface alone once raw mode is enabled.

### Raw mode init command

Must be sent on first open **and** on every reconnect (sub-type 0xf8):

```python
_RAW_MODE_CMD = bytes([0x02, 0xb0, 0x04, 0x00, 0x00] + [0x00] * 27)  # 32 bytes
dev.write(_RAW_MODE_CMD)
```

### 0xf0 report layout (8 bytes, after enabling raw mode)

```
data[0] = 0x02      report ID
data[1] = 0xf0      sub-type (raw mode report)
data[2]             buttons 1–8 bitmask  (bit 0 = btn 1, bit 7 = btn 8)
data[3] bit 0       button 9
data[3] bit 1       button 10
data[3] bit 2       dial center press  (0x04 = pressed, 0x00 = released)
data[7]             dial delta: 0x01 = CW (+1), 0x02 = CCW (−1)
```

Live examples:
```
02 f0 00 04 00 00 00 00   → dial center press DOWN
02 f0 00 00 00 00 00 00   → dial center press UP
02 f0 01 00 00 00 00 00   → button 1 pressed
02 f0 00 00 00 00 00 01   → dial CW
```

### 0xf8 reconnect report

When `data[1] == 0xf8`, `data[2] == 0x02`, `data[3] == 0x01` → device reconnected.
Re-send `_RAW_MODE_CMD` immediately.

### 0xf2 battery report

`data[2]` = battery % (0–100), `data[3]` = charging bool.

### Report 0x06 — standard keyboard report (macOS host_relay.py fallback)

The vendor interface also emits standard keyboard reports for button presses.
These are decoded via `_BUTTON_MAP` in `host_relay.py`:

```
data[0] = 0x06
data[1] = modifier bitmask  (0x01=LCtrl, 0x02=LShift, 0x04=LAlt)
data[2] = USB HID keycode (first non-zero)
```

Button-to-(modifier, keycode) mapping (sourced from `XPPen__ACK05.bpf.c`):

| Button | Modifier | Keycode | Meaning |
|---|---|---|---|
| 1 | 0x01 | 0x12 | LCtrl+o |
| 2 | 0x01 | 0x11 | LCtrl+n |
| 3 | 0x00 | 0x3e | F5 |
| 4 | 0x02 | 0x00 | LShift |
| 5 | 0x01 | 0x00 | LCtrl |
| 6 | 0x04 | 0x00 | LAlt |
| 7 | 0x01 | 0x16 | LCtrl+s |
| 8 | 0x01 | 0x1d | LCtrl+z |
| 9 | 0x00 | 0x2c | Space |
| 10 | 0x03 | 0x1d | LCtrl+LShift+z |
| Dial CW | 0x01 | 0x57 | LCtrl+Keypad+ |
| Dial CCW | 0x01 | 0x56 | LCtrl+Keypad− |

---

## TCP relay protocol

`host_relay.py` listens on `0.0.0.0:6789` (configurable via `ACK05_RELAY_PORT`).
Each connected client receives one JSON line per event, terminated by `\n`:

```json
{"type": "key",        "index": 3,  "action": "pressed",  "ts": 1780095118.364}
{"type": "key",        "index": 3,  "action": "released", "ts": 1780095118.564}
{"type": "dial",       "delta": 1,                         "ts": 1780095118.789}
{"type": "dial",       "delta": -1,                        "ts": 1780095119.010}
{"type": "dial_press", "action": "pressed",                "ts": 1780095120.100}
{"type": "dial_press", "action": "released",               "ts": 1780095120.300}
```

`hid_reader.py` in the container reads with `sock.recv(4096)` and splits on `\n`
manually (NOT `TextIOWrapper` — that caused `CLOSE_WAIT` stalls on reconnect).

---

## hid library API quirks (macOS)

```python
# CORRECT — timeout keyword argument
data = dev.read(64, timeout=50)

# WRONG — causes TypeError
data = dev.read(64, timeout_ms=50)
```

Package version: `hid==1.0.9` wrapping `hidapi 0.15.0`.

---

## Docker workflow

> **CRITICAL**: Source code is baked into the Docker image (`COPY src/ /app/src/`).
> There is **no volume mount** for `src/`. After any change to `src/*.py`,
> you **must** rebuild:

```bash
docker compose build --no-cache
docker compose up -d
```

Without `--no-cache`, Docker may reuse a cached layer and the container will run
stale code — bugs appear fixed in `host_relay.py` but the container still misbehaves.

### Environment variables used by the container

| Variable | Default | Description |
|---|---|---|
| `ACK05_RELAY_HOST` | — | `host:port` of the relay (e.g. `host.docker.internal:6789`) |
| `ACK05_RELAY_PORT` | `6789` | Port the relay listens on (set on host side) |
| `LOG_LEVEL` | `INFO` | Python logging level |

### docker-compose.yml key settings

```yaml
extra_hosts:
  - "host.docker.internal:host-gateway"   # lets container reach macOS host
environment:
  - ACK05_RELAY_HOST=host.docker.internal:6789
```

---

## USB/IP setup (macOS + Docker Desktop)

Docker Desktop has built-in USB/IP support:
<https://docs.docker.com/desktop/features/usbip/>

The container does **not** have direct USB access on macOS. The USB receiver
must be attached via USB/IP first using the Docker Desktop UI or CLI before the
container can see it.

The host-side relay (`host_relay.py`) bypasses this entirely — it reads the
device from macOS directly via the `hid` library and forwards over TCP. USB/IP
is only needed if you want the raw device inside the container (not our approach).

---

## Current state (as of session 578c5125)

### Working ✅
- All 10 buttons + dial reporting correctly
- Long-press detection (≥0.5s) on keys 8-10 for secondary KEF sources
- Volume control via dial (2% increments, optimistic cache)
- Toggle mute via dial center press
- KEF LSX II source selection via `media_player.select_source` (entity: `media_player.lsxii`)
- HA client guard: `_ha_client` None-check on all action paths
- Broadcast loop thread safety: snapshot-then-send, `conn.settimeout(1.0)`

### Not yet implemented 🔲
- **Per-device key mapping**: keys 4-10 + dial should switch context when device changes
  - Key 1 (LSX II) → KEF source/media controls
  - Key 2 (TV) → Samsung TV navigation (`remote.send_command`)
  - Key 3 (Kitchen) → generic media controls
- **`remote_command` action type**: `ha_client.remote_command(remote_entity_id, command)`
  calls `remote.send_command`; needed for TV navigation (KEY_NETFLIX, KEY_UP, etc.)

Plan saved at: `docs/tv-navigation-plan.md`

---

## Critical entity IDs

| Entity | Integration | Notes |
|--------|-------------|-------|
| `media_player.lsxii` | hass-kef-connector (HACS) | **NOT** `media_player.lsx` (old built-in, source_list=None, returns 500) |
| `media_player.tv` | Samsung Smart TV (built-in) | — |
| `remote.tv` | Samsung Smart TV (built-in) | Created automatically; needed for KEY_* commands |

KEF LSX II source names (as returned by hass-kef-connector, all lowercase):
`wifi`, `bluetooth`, `tv`, `optical`, `analog`, `usb`
No `coaxial` input exists on LSX II.

---

The dial center press was the last input to work. Diagnosis steps (for future reference):

1. Added `0xf0 raw:` log dump to every vendor report — confirmed relay received
   `02 f0 00 04 00 00 00 00` on press (data[3] bit 2 = dial press).
2. Relay was correctly emitting `dial_press` JSON — but container was silent.
3. Root cause: container was running a **stale Docker image** pre-dating the
   `DialPressEvent` dataclass addition in `hid_reader.py`.
4. Fix: `docker compose build --no-cache && docker compose up -d`.

Lesson: always rebuild after code changes.

---

## Proxmox LXC deployment

If the USB receiver is connected to a Proxmox host instead of a Mac, see:

```
docs/proxmox-lxc-deployment.md
```

**Option A (recommended)**: run `host_relay.py` on the Proxmox host; LXC
connects via TCP — no device passthrough needed.

**Option B**: pass `/dev/hidrawN` into LXC via cgroup2 + mount entries.

---

## Key source references

- `src/host_relay.py` — all constants, report layout, button map at top of file
- `docs/proxmox-lxc-deployment.md` — Proxmox LXC deployment options
- Linux kernel `drivers/hid/bpf/progs/XPPen__ACK05.bpf.c` — authoritative button map source
- XP-Pen product page: <https://www.xp-pen.com/product/ack05-wireless-shortcut-remote.html>
