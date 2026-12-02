# kraken-liquid-lcd

Lightweight Linux daemon for **NZXT Kraken Elite (2023 / 640×640 LCD)** coolers that turns the pump face into an animated **three-liquid Reactor Porthole** showing live CPU, GPU, and AIO liquid temperatures plus time — designed to coexist cleanly with the Linux `nzxt_kraken3` kernel driver and [CoolerControl](https://gitlab.com/coolercontrol/coolercontrol).

<p align="center">
  <img src="assets/preview_cool.gif" width="220" alt="Cool / Idle state" />
  <img src="assets/preview_warm.gif" width="220" alt="Warm / Gaming state" />
  <img src="assets/preview_hot.gif" width="220" alt="Hot / Heavy Load state" />
</p>

Each chamber keeps its own distinct cool color and smoothly fills up and shifts toward alarming hues as temperature climbs:
- **CPU:** Electric Cyan → Hot Amber → Molten Red-Orange
- **GPU:** Bio Emerald → Acid Lime-Gold → Blazing Orange-Red
- **AIO (Coolant):** Plasma Violet → Hot Magenta → Alarm Crimson

---

## Highlights

- **Smooth hardware GIF animation (~11 FPS) with minimal USB traffic:** Renders a seamless 12-frame looping GIF (~90–170 KiB — roughly **10× smaller** over USB than a single 1.6 MiB raw static frame) that animates nonstop on the Kraken's display controller while only re-uploading when displayed temperatures or the clock minute change.
- **Flicker-free double-buffered bucket swaps:** Alternates strictly between two dedicated memory slots (`bucket 0 @ 0 KiB` and `bucket 1 @ 2048 KiB`), always deleting and writing only the *inactive* bucket while the live frame stays on screen, then switching atomically.
- **Race-safe HID framing & MCU wedge protection:** Subclasses `liquidctl`'s `KrakenZ3` in-process with four upstream fixes not yet merged in `liquidctl v1.16.0`:
  1. **Prefix-matched HID reply reads + queue drain** ([PR #916](https://github.com/liquidctl/liquidctl/pull/916) / [PR #935](https://github.com/liquidctl/liquidctl/pull/935)) — skips unsolicited `75 02` pump status packets and leftover `37 02` replies so bucket commands never desync.
  2. **Double-buffered "safe buckets"** ([Issue #774](https://github.com/liquidctl/liquidctl/issues/774)) — avoids the 16-bucket query loop, never deletes the live framebuffer, and avoids periodic `_delete_all_buckets()` flashes.
  3. **Abort before bulk transfer on refused bucket setup** ([PR #927](https://github.com/liquidctl/liquidctl/pull/927)) — clears and retries slot 0 once; if refused again, aborts before streaming megabytes into an unallocated bucket (which can wedge the Kraken USB MCU).
  4. **NUL-tolerant serial matching** ([PR #915](https://github.com/liquidctl/liquidctl/pull/915)), clean `37 02` reply consumption, proper USB bulk interface release on disconnect, and fast C-level Pillow RGB0 packing (`~8 ms` per 640×640 static frame).
- **Zero subprocesses & zero HID status polling:** Reads CPU (`k10temp` / `coretemp`), GPU (`amdgpu`, auto-selecting the discrete GPU when an iGPU is also present), and AIO coolant (`nzxt_kraken3`) directly from `/sys/class/hwmon`. No `sensors` or `liquidctl status` shelling, no disk writes during normal operation, and exponential backoff (`5s` → `30s`) when USB is unavailable.

---

## Quick Start

### 1. Prerequisites
- Python **3.11+** (uses stdlib `tomllib`)
- `libusb-1.0` and `libhidapi-hidraw0`
- Linux udev permissions for NZXT Kraken (`1e71:300c`), e.g. from `liquidctl`'s `71-liquidctl.rules`:
  ```udev
  SUBSYSTEMS=="usb", ATTRS{idVendor}=="1e71", ATTRS{idProduct}=="300c", TAG+="uaccess"
  KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="1e71", ATTRS{idProduct}=="300c", MODE="0660", GROUP="plugdev"
  ```

### 2. Install as a systemd service (Debian/Ubuntu)
```bash
git clone https://github.com/vossiman/kraken-liquid-lcd.git
cd kraken-liquid-lcd
cp config.example.toml config.toml   # optional: customize local settings
sudo ./install.sh
```

`install.sh` creates a local venv (`kraken_lcd_env`), installs `liquidctl>=1.16.0` and `Pillow`, renders `kraken-lcd.service` with your user and install path into `/etc/systemd/system/kraken-lcd.service`, and starts it.

### 3. Manual / local test run (no USB required for previews)
```bash
python3 -m venv kraken_lcd_env
./kraken_lcd_env/bin/pip install -r requirements.txt

# Render a live preview GIF or PNG from your current sensors without touching USB
./kraken_lcd_env/bin/python main.py --save-gif /tmp/preview.gif
./kraken_lcd_env/bin/python main.py --save-preview /tmp/preview.png

# Push one frame/GIF to the Kraken and exit
./kraken_lcd_env/bin/python main.py --once

# Run unit tests
./kraken_lcd_env/bin/pip install pytest
./kraken_lcd_env/bin/pytest -v
```

---

## Configuration

Copy [`config.example.toml`](config.example.toml) to `config.toml` (gitignored so local settings stay private). Any option can also be overridden via environment variables (`Defaults < config.toml < KRAKEN_* env vars < CLI flags`):

| `config.toml` key | Environment variable | Default | Description |
| --- | --- | --- | --- |
| `device.match` | `KRAKEN_MATCH` | `NZXT Kraken 2023 Elite` | Substring matched against `liquidctl` device descriptions |
| `device.gpu_pci` | `KRAKEN_GPU_PCI` | `""` | Optional PCI hint (e.g. `03:00.0`) when multiple AMD GPUs exist; empty auto-detects the discrete GPU |
| `display.clock_format` | `KRAKEN_CLOCK_FORMAT` | `%H:%M` | Clock `strftime` format (`%H:%M:%S` adds seconds) |
| `display.animation_mode` | `KRAKEN_ANIMATION_MODE` | `gif` | `gif` (looping hardware GIF on change) or `static` (stepped static frames) |
| `display.gif_frames` | `KRAKEN_GIF_FRAMES` | `12` | Frames per seamless looping GIF |
| `display.gif_frame_ms` | `KRAKEN_GIF_FRAME_MS` | `90` | Milliseconds per GIF frame (~11 FPS) |
| `display.static_phase_steps` | `KRAKEN_STATIC_PHASE_STEPS` | `8` | Wave cycle steps in `static` mode |
| `timing.poll_interval` | `KRAKEN_POLL_INTERVAL` | `3.0` | Seconds between `/sys/class/hwmon` polls |
| `timing.min_push_interval` | `KRAKEN_MIN_PUSH_INTERVAL` | `5.0` | Minimum seconds between USB LCD uploads |
| `timing.reconnect_min_backoff` | `KRAKEN_RECONNECT_MIN` | `5.0` | Initial reconnect backoff (seconds) |
| `timing.reconnect_max_backoff` | `KRAKEN_RECONNECT_MAX` | `30.0` | Maximum reconnect backoff (seconds) |

---

## Architecture & Technical Notes

- **[`kraken_driver.py`](kraken_driver.py):** Self-contained `SafeKrakenZ3(KrakenZ3)` + `KrakenDisplayClient`. Reusable directly in other Python projects that need flicker-free, race-safe Kraken Z / 2023 Elite LCD uploads over `liquidctl`.
- **[`reactor_renderer.py`](reactor_renderer.py):** Pure-Pillow 640×640 circular renderer with cached static chrome/masks and seamless periodic waves + rising bubbles.
- **[`sensors.py`](sensors.py):** Dynamic `/sys/class/hwmon` reader resilient to `hwmonN` renumbering across boots and USB reconnects.
- **[`drafts/render_drafts.py`](drafts/render_drafts.py):** Generator script for three alternative visual layout concepts (Alchemist Vials, Reactor Porthole, Containment Pods).

### Coexisting with CoolerControl & `nzxt_kraken3`
- On Linux 6.10+, the kernel `nzxt_kraken3` driver exposes pump/fan speeds and coolant temperature via `hwmon`, so **CoolerControl** can manage pump/fan curves through `hwmon` while `kraken-liquid-lcd` drives only the LCD over USB (zero competing HID status polling).
- Note that older distro packages (e.g. Ubuntu 24.04's `liquidctl 1.13.0-2`) do not support Kraken 2023 Elite (`1e71:300c`); installing `liquidctl>=1.16.0` inside this project's own virtual environment avoids touching system Python packages.

### Troubleshooting: USB MCU wedged (`error -71` / missing from `lsusb`)
If an older `liquidctl` script or interrupted bulk upload ever wedged your Kraken's USB microcontroller (`usb ...: device descriptor read/64, error -71` / `unable to enumerate USB device`):
- Warm reboots keep 5V/SATA standby power on the pump MCU, so it will remain stuck across normal reboots.
- **Recovery:** Shut down completely, flip the PSU switch off (or unplug AC) for ~30 seconds, then power back on and verify with `lsusb | grep 1e71`.

---

## License

Licensed under the [GNU General Public License v3.0](LICENSE) (matching `liquidctl`).
