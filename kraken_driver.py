"""Safe in-process NZXT Kraken LCD driver built on liquidctl.

Applies four critical upstream reliability & flicker fixes (not yet in liquidctl 1.16.0):
  1. Prefix-matched HID reply reads with queue drain (liquidctl PR #916 / #935):
     Prevents unsolicited 75 02 pump status packets and stale 37 02 replies from
     desynchronizing bucket commands and bucket switches.
  2. Double-buffered bucket allocation (liquidctl issue #774 "safe buckets"):
     Alternates strictly between two fixed slots (bucket 0 @ 0 KiB and bucket 1
     @ 2048 KiB), always deleting/writing the *inactive* bucket and atomically
     switching to it. Eliminates the 16-bucket query loop, prevents deleting the
     live framebuffer, and avoids periodic _delete_all_buckets() black flashes.
  3. Abort before bulk transfer when bucket setup is refused (liquidctl PR #927):
     On refusal, clears once and retries slot 0; if refused again, aborts before
     streaming ~1.6 MB into an unallocated bucket (which can wedge the MCU).
  4. Clean end-of-transfer reply consumption, proper USB bulk interface release
     on disconnect, NUL-tolerant serial matching (PR #915), and fast C-level
     Pillow RGB0 pixel packing (~50x faster than liquidctl's Python pixel loop).
"""

from __future__ import annotations

import logging
import math
import sys
from typing import Optional

from PIL import Image
from liquidctl.driver.kraken3 import KrakenX3, KrakenZ3, _MAX_READ_ATTEMPTS
from liquidctl.driver.usb import PyUsbDevice
from liquidctl.error import ExpectationNotMet, NotSupportedByDriver

_LOGGER = logging.getLogger(__name__)


class KrakenProtocolError(ExpectationNotMet):
    """ExpectationNotMet subclass that preserves its diagnostic message in str()."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "Kraken protocol error"

_BULK_HEADER_PREFIX = bytes(
    [
        0x12,
        0xFA,
        0x01,
        0xE8,
        0xAB,
        0xCD,
        0xEF,
        0x98,
        0x76,
        0x54,
        0x32,
        0x10,
    ]
)

# Double-buffer geometry: 640x640x4 + 20-byte header = 1601 KiB <= 2048 KiB per slot
_BUCKET_A = 0
_BUCKET_B = 1
_SLOT_SIZE_KIB = 2048
_SLOT_OFFSET_KIB = {_BUCKET_A: 0, _BUCKET_B: _SLOT_SIZE_KIB}


def pack_static_rgba0(image: Image.Image, lcd_resolution: tuple[int, int], rotation: int) -> bytes:
    """Pack a PIL Image into Kraken's [R, G, B, 0] byte stream using Pillow C code.

    Produces output byte-for-byte identical to KrakenZ3._prepare_static_file().
    """
    if image.size != lcd_resolution:
        work = image.resize(lcd_resolution)
    else:
        work = image
    if rotation:
        work = work.rotate(rotation * -90)
    rgba = work.convert("RGBA")
    rgba.putalpha(0)
    return rgba.tobytes()


class SafeKrakenZ3(KrakenZ3):
    """KrakenZ3 subclass with race-safe HID framing, bucket-abort protection, and fast packing."""

    def __init__(
        self,
        device,
        description,
        speed_channels,
        color_channels,
        bulk_buffer_size,
        lcd_resolution,
        **kwargs,
    ):
        # Call KrakenX3.__init__ directly so we can tolerate NUL-padded serials (PR #915)
        KrakenX3.__init__(self, device, description, speed_channels, color_channels, **kwargs)

        self.bulk_device = None
        if sys.platform == "win32":
            from winusbcdc import WinUsbPy

            self.bulk_device = WinUsbPy()
            if not self._find_winusb_device(
                device.vendor_id, device.product_id, self.device.serial_number
            ):
                self.bulk_device = None
        else:
            target_serial = (self.device.serial_number or "").rstrip("\x00")
            self.bulk_device = next(
                (
                    handle
                    for handle in PyUsbDevice.enumerate(self.vendor_id, self.product_id)
                    if (handle.serial_number or "").rstrip("\x00") == target_serial
                ),
                None,
            )
            if self.bulk_device:
                self.bulk_device.open()

        self.bulk_buffer_size = bulk_buffer_size
        self.lcd_resolution = lcd_resolution
        self.orientation = 0
        self.brightness = 50
        self._lcd_info_loaded = False
        self._active_bucket: Optional[int] = None
        self._slots_ready = False
        self._occupied_slots: set[int] = set()

    def _read_until_first_match(self, parsers):
        for _ in range(_MAX_READ_ATTEMPTS):
            msg = self._read()
            if not msg:
                raise KrakenProtocolError("timed out waiting for HID reply from Kraken")
            prefix = bytes(msg[0:2])
            func = parsers.pop(prefix, None)
            if func:
                return func(msg)
            if not parsers:
                return None
        raise KrakenProtocolError(
            f"missing expected HID reply after {_MAX_READ_ATTEMPTS} reads"
        )

    def _write_then_read(self, data):
        """Send command [a, b, ...] and return its matching [a+1, b, ...] reply.

        Drains stale enqueued reports first so repeated commands with identical
        reply prefixes (like _query_buckets' 16x 0x31 0x04) cannot shift, then
        skips any unsolicited status reports (0x75 0x02) that arrive before
        the reply.
        """
        self.device.clear_enqueued_reports()
        self._write(data)
        prefix = bytes([data[0] + 1, data[1]])
        return self._read_until_first_match({prefix: lambda msg: msg})

    def _bulk_write(self, data):
        if sys.platform == "win32":
            data = bytes(data)
        self.bulk_device.write(0x2, data)

    def _refresh_lcd_info(self) -> None:
        msg = self._write_then_read([0x30, 0x01])
        self.brightness = msg[0x18]
        self.orientation = msg[0x1A]
        self._lcd_info_loaded = True

    def _is_2023_fw_version2(self) -> bool:
        if self.device.product_id == 0x300E:
            self._get_fw_version()
            return self._fw[0] == 2
        return False

    def _prepare_static_file(self, path, rotation):
        with Image.open(path) as img:
            return pack_static_rgba0(img, self.lcd_resolution, rotation)

    def _delete_bucket(self, bucketIndex):
        response = self._write_then_read([0x32, 0x02, bucketIndex])
        return response[14] == 0x1

    def _switch_bucket(self, bucketIndex, mode=0x4):
        ok = super()._switch_bucket(bucketIndex, mode)
        if ok:
            self._active_bucket = bucketIndex if mode == 0x4 else None
        return ok

    def _delete_all_buckets(self):
        super()._delete_all_buckets()
        self._active_bucket = None
        self._slots_ready = True
        self._occupied_slots.clear()

    def _send_data(self, data, bulkInfo):
        """Double-buffered, race-safe LCD frame upload.

        Always deletes and writes into the *inactive* bucket (alternating
        between bucket 0 @ 0 KiB and bucket 1 @ 2048 KiB) while the currently
        displayed frame stays untouched on screen, then switches atomically.
        """
        if not self.bulk_device:
            raise KrakenProtocolError("Cannot find Kraken USB bulk out interface")

        self._write_then_read([0x36, 0x03])

        header = _BULK_HEADER_PREFIX + bytes(bulkInfo)
        data_bytes = data if isinstance(data, (bytes, bytearray, memoryview)) else bytes(data)
        data_size = math.ceil((len(header) + len(data_bytes)) / 1024)
        if data_size > _SLOT_SIZE_KIB:
            raise KrakenProtocolError(
                f"frame size {data_size} KiB exceeds double-buffer slot {_SLOT_SIZE_KIB} KiB"
            )
        data_size_bytes = list(data_size.to_bytes(2, "little"))

        # One-time clean slate on connect so slots 0 and 1 own [0, 4096) KiB outright.
        if not self._slots_ready:
            _LOGGER.debug("Claiming LCD double-buffer slots (one-time clear)")
            self._delete_all_buckets()

        target = _BUCKET_B if self._active_bucket == _BUCKET_A else _BUCKET_A
        offset_bytes = list(_SLOT_OFFSET_KIB[target].to_bytes(2, "little"))

        # Delete only the inactive slot before reusing it (never touches active slot).
        if target in self._occupied_slots:
            self._delete_bucket(target)
            self._occupied_slots.discard(target)

        # PR #927: verify bucket setup BEFORE streaming bulk data.
        if not self._setup_bucket(target, target + 1, offset_bytes, data_size_bytes):
            _LOGGER.warning(
                "Kraken refused bucket setup for slot %d; clearing slots and retrying once",
                target,
            )
            self._delete_all_buckets()
            target = _BUCKET_A
            if not self._setup_bucket(target, target + 1, [0x0, 0x0], data_size_bytes):
                raise KrakenProtocolError(
                    "device refused bucket setup twice; aborting before bulk transfer"
                )

        self._write_then_read([0x36, 0x01, target])  # start data transfer
        self._bulk_write(header)

        view = memoryview(data_bytes)
        for offset in range(0, len(view), self.bulk_buffer_size):
            self._bulk_write(view[offset : offset + self.bulk_buffer_size])

        # Consume the 0x37 0x02 end-of-transfer reply cleanly (don't leave it queued).
        self._write_then_read([0x36, 0x02])

        if not self._switch_bucket(target):
            raise KrakenProtocolError(f"device failed to switch active LCD bucket to {target}")

        self._occupied_slots.add(target)

    def set_screen_image(self, image: Image.Image) -> None:
        """Upload an in-memory PIL Image to the Kraken LCD without touching disk."""
        if not self._lcd_info_loaded:
            self._refresh_lcd_info()

        if self._is_2023_fw_version2():
            raise NotSupportedByDriver(
                "in-memory image upload is implemented for Kraken Z / 2023 Elite RGBX path"
            )

        data = pack_static_rgba0(image, self.lcd_resolution, self.orientation)
        bulk_info = [0x02, 0x0, 0x0, 0x0] + list(len(data).to_bytes(4, "little"))
        self._send_data(data, bulk_info)

    def set_screen_gif(self, gif_bytes: bytes) -> None:
        """Upload a pre-rotated, seamless-looping animated GIF to the Kraken LCD."""
        if not self._lcd_info_loaded:
            self._refresh_lcd_info()

        if self._is_2023_fw_version2():
            raise NotSupportedByDriver(
                "gif images are not supported on Kraken 2023 non-Elite firmware 2.x"
            )

        bulk_info = [0x01, 0x0, 0x0, 0x0] + list(len(gif_bytes).to_bytes(4, "little"))
        self._send_data(gif_bytes, bulk_info)

    def disconnect(self, **kwargs):
        """Release both the USB bulk interface and the HID handle cleanly."""
        bulk = self.bulk_device
        self.bulk_device = None
        if bulk is not None:
            try:
                if sys.platform == "win32":
                    bulk.close_winusb_device()
                else:
                    bulk.close()
            except Exception as err:
                _LOGGER.debug("ignoring error closing bulk USB device: %s", err)
        try:
            super().disconnect(**kwargs)
        except Exception as err:
            _LOGGER.debug("ignoring error disconnecting HID device: %s", err)


class KrakenDisplayClient:
    """Manages a persistent SafeKrakenZ3 connection with clean reconnects."""

    def __init__(self, match: str = "NZXT Kraken 2023 Elite") -> None:
        self.match = match
        self._dev: Optional[SafeKrakenZ3] = None

    @property
    def connected(self) -> bool:
        return self._dev is not None

    @property
    def lcd_resolution(self) -> tuple[int, int]:
        if self._dev is not None:
            return self._dev.lcd_resolution
        return (640, 640)

    @property
    def orientation(self) -> int:
        if self._dev is not None:
            return self._dev.orientation
        return 0

    def connect(self) -> bool:
        """Find and open the matching Kraken LCD device. Returns True if connected."""
        if self._dev is not None:
            return True

        match_lower = self.match.lower()
        candidates = [
            dev
            for dev in SafeKrakenZ3.find_supported_devices()
            if match_lower in dev.description.lower()
        ]
        if not candidates:
            return False

        dev = candidates[0]
        try:
            dev.connect()
            dev._refresh_lcd_info()
        except Exception:
            dev.disconnect()
            raise

        self._dev = dev
        _LOGGER.info(
            "Connected to %s (resolution=%sx%s, brightness=%s%%, orientation=%s°)",
            dev.description,
            dev.lcd_resolution[0],
            dev.lcd_resolution[1],
            dev.brightness,
            dev.orientation * 90,
        )
        return True

    def close(self) -> None:
        if self._dev is not None:
            dev = self._dev
            self._dev = None
            dev.disconnect()

    def push_image(self, image: Image.Image) -> None:
        """Push an in-memory PIL image; disconnects on error so next tick reconnects."""
        if self._dev is None and not self.connect():
            raise KrakenProtocolError(f"No matching Kraken device found for '{self.match}'")
        assert self._dev is not None
        try:
            self._dev.set_screen_image(image)
        except Exception:
            self.close()
            raise

    def push_gif(self, gif_bytes: bytes) -> None:
        """Push an in-memory looping GIF; disconnects on error so next tick reconnects."""
        if self._dev is None and not self.connect():
            raise KrakenProtocolError(f"No matching Kraken device found for '{self.match}'")
        assert self._dev is not None
        try:
            self._dev.set_screen_gif(gif_bytes)
        except Exception:
            self.close()
            raise
