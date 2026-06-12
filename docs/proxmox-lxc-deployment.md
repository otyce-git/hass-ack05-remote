# Proxmox LXC Deployment

Notes on running the ACK05 monitor stack when the USB receiver is plugged into a
PC running Proxmox (instead of the macOS machine used during development).

---

## Architecture recap

The stack has two layers:

| Layer | File | Responsibility |
|---|---|---|
| **Relay** | `src/host_relay.py` | Reads HID from the USB device, broadcasts JSON events over TCP:6789 |
| **Monitor** | `src/monitor.py` + `src/hid_reader.py` | Connects to relay, prints events |

The relay must run on a machine that has direct access to the USB HID device.
The monitor only needs TCP access to the relay — no USB required.

---

## Option A — Recommended: relay on Proxmox host, monitor in LXC

The Proxmox **host** runs Linux and can read `/dev/hidraw*` natively.
Run `host_relay.py` on the host; the LXC only connects over TCP.

### No LXC config changes needed.

**On Proxmox host** (one-time setup):
```bash
apt install python3 python3-pip libhidapi-hidraw0
pip3 install hid
```

**Start relay on Proxmox host:**
```bash
cd /path/to/xppen
python3 src/host_relay.py          # listens on 0.0.0.0:6789
```

**In the LXC** (Debian/Ubuntu):
```bash
apt install python3
# copy src/hid_reader.py and src/monitor.py (or clone the repo)
ACK05_RELAY_HOST=<proxmox-host-ip>:6789 python3 monitor.py
```

No USB passthrough, no extra cgroup config. Identical to the current Docker setup.

---

## Option B: USB HID passthrough directly into LXC

Use this only if `host_relay.py` must run *inside* the LXC.

### Step 1 — Find hidraw nodes on Proxmox host

Plug in the USB receiver, then:
```bash
ls -la /dev/hidraw*
# example output:
# crw------- 1 root root 249, 0 May 30 00:00 /dev/hidraw0
# crw------- 1 root root 249, 1 May 30 00:00 /dev/hidraw1
# crw------- 1 root root 249, 2 May 30 00:00 /dev/hidraw2
```
Note the **major number** (249 in this example — it will vary by kernel/boot).
The ACK05 exposes 3 HID interfaces, so expect 3 hidraw nodes.

### Step 2 — Edit LXC config on Proxmox host

Edit `/etc/pve/lxc/<CTID>.conf` (replace `249` with your actual major number):
```
lxc.cgroup2.devices.allow: c 249:0 rwm
lxc.cgroup2.devices.allow: c 249:1 rwm
lxc.cgroup2.devices.allow: c 249:2 rwm
lxc.mount.entry: /dev/hidraw0 dev/hidraw0 none bind,optional,create=file
lxc.mount.entry: /dev/hidraw1 dev/hidraw1 none bind,optional,create=file
lxc.mount.entry: /dev/hidraw2 dev/hidraw2 none bind,optional,create=file
```

Restart the LXC after editing.

> **Note:** The major device number can change across reboots if udev assigns it
> dynamically. Consider writing a udev rule to pin the hidraw nodes to a fixed
> path (e.g., `/dev/ack05_hid0`) and mounting that instead.

### Step 3 — Install dependencies in LXC

```bash
apt install python3 python3-pip libhidapi-hidraw0
pip3 install hid
```

### Step 4 — Run relay inside LXC

```bash
# Do NOT set ACK05_RELAY_HOST — direct HID mode
cd /path/to/xppen
python3 src/host_relay.py          # reads /dev/hidraw* directly
```

Then `monitor.py` can connect to this relay from any other container or machine.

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
regardless of boot order. Use these stable paths in the LXC mount entries.

---

## Quick reference

| Scenario | Where relay runs | LXC needs |
|---|---|---|
| macOS dev machine + Docker (current) | macOS host | TCP only |
| Proxmox host + LXC (Option A) | Proxmox host | TCP only |
| Everything inside LXC (Option B) | LXC | hidraw passthrough + hid library |
