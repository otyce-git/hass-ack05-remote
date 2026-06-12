# Host Setup: USB/IP Server for XP-Pen ACK05

The dev container uses [USB/IP](https://docs.docker.com/desktop/features/usbip/) to
access the ACK05 USB receiver. You need to build and run the `jiegec/usbip` host server
on your Mac **before** opening the dev container.

---

## One-time build

```bash
# Install Rust (skip if already installed)
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"

# Clone and build the USB/IP host server
git clone https://github.com/jiegec/usbip ~/usbip
cd ~/usbip
cargo build --release --example host
```

The compiled binary will be at `~/usbip/target/release/examples/host`.

---

## Every time you want to use the dev container

1. **Plug in** the ACK05 USB receiver.
2. **Start the USB/IP server** (keep this terminal open):

   ```bash
   cd ~/usbip
   RUST_LOG=info ./target/release/examples/host
   ```

   You should see output like:
   ```
   [INFO  usbip] Listening on 0.0.0.0:3240
   ```

3. **Open the dev container** in VS Code (`Reopen in Container`).
   The `postStartCommand` will automatically discover and attach the ACK05.

4. **Run the monitor** inside the container terminal:

   ```bash
   python src/monitor.py
   ```

---

## Verify the device is attached (inside the container)

```bash
# List hidraw devices
ls /dev/hidraw*

# Check which one is the ACK05
for f in /dev/hidraw*; do
    python -c "import hid; print('$f', hid.enumerate())"
done

# Or use usbip to confirm
nsenter --mount=/proc/1/ns/mnt -- usbip list -r host.docker.internal
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `attach-device.sh` says server not reachable | Start `~/usbip/target/release/examples/host` on the Mac first |
| ACK05 not in the export list | Replug the USB receiver; macOS may have reclaimed it |
| `/dev/hidraw*` not created | Check `dmesg` inside the container for USB enumeration errors |
| `hid.enumerate()` returns empty list | Device not attached — re-run `scripts/attach-device.sh` manually |
