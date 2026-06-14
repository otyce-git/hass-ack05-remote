# ACK05 Key Layout

This document describes the current key mapping for the XP-Pen ACK05 Wireless Shortcut Remote.

## Overview

Keys 1–3 select the active device. Keys 4–10 and the dial then act on that device.

## Key 1 selected — KEF LSX II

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

## Key 2 selected — Samsung TV *(planned)*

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

## Key 3 selected — *(reserved for future device)*

No mappings configured yet.

## Customization

Key mappings are defined in `src/ha_config.json`. To modify:

1. Edit the `key_mapping` section for button actions
2. Edit the `dial_mapping` section for dial actions
3. Restart the monitor service to apply changes

See the [architecture documentation](architecture.md) for details on how events flow through the system.
