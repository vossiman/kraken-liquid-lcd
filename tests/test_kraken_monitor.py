"""Unit tests for kraken_monitor (SafeKrakenZ3, HwmonSensorReader, StatsRenderer)."""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image
from liquidctl.driver.kraken3 import (
    KrakenX3,
    KrakenZ3,
    _COLOR_CHANNELS_KRAKEN2023,
    _HWMON_CTRL_MAPPING_KRAKENZ,
    _SPEED_CHANNELS_KRAKEN2023,
)
from liquidctl.error import ExpectationNotMet
from liquidctl.util import LazyHexRepr

from config import AppConfig, load_config
from kraken_driver import SafeKrakenZ3, pack_static_rgba0
from reactor_renderer import ReactorPortholeRenderer, liquid_style
from sensors import HwmonSensorReader, SystemTemperatures


class FakeHidDevice:
    """Minimal in-memory HID device simulating Kraken 2023 Elite replies."""

    def __init__(
        self,
        *,
        inject_status_reports: bool = False,
        setup_result: int = 0x01,
        switch_result: int = 0x01,
        orientation: int = 0,
        brightness: int = 80,
    ) -> None:
        self.vendor_id = 0x1E71
        self.product_id = 0x300C
        self.serial_number = "TESTSERIAL\x00"
        self.path = b"/dev/hidraw99"
        self.inject_status_reports = inject_status_reports
        self.setup_result = setup_result
        self.switch_result = switch_result
        self.orientation = orientation
        self.brightness = brightness
        self.reads: deque[list[int]] = deque()
        self.writes: list[list[int]] = []
        self.closed = False

    def open(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def clear_enqueued_reports(self) -> int:
        cleared = len(self.reads)
        self.reads.clear()
        return cleared

    def read(self, length: int) -> list[int]:
        if not self.reads:
            return []
        return self.reads.popleft()[:length]

    def write(self, data: list[int]) -> int:
        cmd = list(data)
        self.writes.append(cmd)

        if self.inject_status_reports:
            # Unsolicited 75 02 status report with 0x01 at byte 14 (masks bugs in stock liquidctl)
            status = [0] * 64
            status[0:2] = [0x75, 0x02]
            status[14] = 0x01
            self.reads.append(status)

        reply = [0] * 64
        reply[0:2] = [cmd[0] + 1, cmd[1]]

        if cmd[0:2] == [0x30, 0x01]:  # LCD info
            reply[0x18] = self.brightness
            reply[0x1A] = self.orientation
        elif cmd[0:2] == [0x30, 0x04]:  # query bucket
            reply[14] = cmd[2]
        elif cmd[0:2] == [0x32, 0x01]:  # setup bucket
            reply[14] = self.setup_result
        elif cmd[0:2] == [0x32, 0x02]:  # delete bucket
            reply[14] = 0x01
        elif cmd[0:2] == [0x36, 0x02]:  # end transfer
            reply[14] = 0x01
        elif cmd[0:2] == [0x38, 0x01]:  # switch bucket
            reply[14] = self.switch_result

        self.reads.append(reply)
        return len(cmd)


class FakeBulkDevice:
    def __init__(self) -> None:
        self.writes: list[tuple[int, bytes]] = []
        self.closed = False

    def write(self, endpoint: int, data) -> int:
        raw = bytes(data)
        self.writes.append((endpoint, raw))
        return len(raw)

    def close(self) -> None:
        self.closed = True


def _make_safe_kraken(hid: FakeHidDevice, bulk: FakeBulkDevice | None = None) -> SafeKrakenZ3:
    dev = SafeKrakenZ3.__new__(SafeKrakenZ3)
    KrakenX3.__init__(
        dev,
        hid,
        "NZXT Kraken 2023 Elite (broken)",
        speed_channels=_SPEED_CHANNELS_KRAKEN2023,
        color_channels=_COLOR_CHANNELS_KRAKEN2023,
        hwmon_ctrl_mapping=_HWMON_CTRL_MAPPING_KRAKENZ,
    )
    dev.bulk_device = bulk if bulk is not None else FakeBulkDevice()
    dev.bulk_buffer_size = 1024 * 1024 * 2
    dev.lcd_resolution = (640, 640)
    dev.orientation = 0
    dev.brightness = 50
    dev._lcd_info_loaded = False
    dev._active_bucket = None
    dev._slots_ready = False
    dev._occupied_slots = set()
    return dev


def test_query_buckets_skips_unsolicited_status_reports():
    hid = FakeHidDevice(inject_status_reports=True)
    dev = _make_safe_kraken(hid)

    buckets = dev._query_buckets()

    assert len(buckets) == 16
    assert [msg[0:2] for msg in buckets.values()] == [[0x31, 0x04]] * 16
    assert [msg[14] for msg in buckets.values()] == list(range(16))


def test_bucket_switch_failure_not_masked_by_status_or_stale_reply():
    hid = FakeHidDevice(inject_status_reports=True, switch_result=0x0A)
    dev = _make_safe_kraken(hid)

    # Enqueue a stale 37 02 reply with 0x01 at byte 14 ahead of the switch
    stale = [0] * 64
    stale[0:2] = [0x37, 0x02]
    stale[14] = 0x01
    hid.reads.append(stale)

    assert dev._switch_bucket(0) is False


def test_refused_bucket_setup_aborts_before_bulk_transfer():
    hid = FakeHidDevice(inject_status_reports=True, setup_result=0x00)
    bulk = FakeBulkDevice()
    dev = _make_safe_kraken(hid, bulk)

    img = Image.new("RGB", (640, 640), (10, 20, 30))
    with pytest.raises(ExpectationNotMet, match="refused bucket setup"):
        dev.set_screen_image(img)

    # Critical safety invariant (PR #927): zero bulk data sent when setup is refused
    assert bulk.writes == []


def test_failed_bucket_switch_raises_and_consumes_end_transfer():
    hid = FakeHidDevice(inject_status_reports=True, setup_result=0x01, switch_result=0x00)
    bulk = FakeBulkDevice()
    dev = _make_safe_kraken(hid, bulk)

    img = Image.new("RGB", (640, 640), (1, 2, 3))
    with pytest.raises(ExpectationNotMet, match="switch active LCD bucket"):
        dev.set_screen_image(img)

    # End-of-transfer command 36 02 immediately precedes the final bucket switch 38 01
    cmds = [w[0:2] for w in hid.writes]
    assert cmds[-2:] == [[0x36, 0x02], [0x38, 0x01]]


def test_set_screen_image_happy_path_and_disconnect():
    hid = FakeHidDevice(inject_status_reports=True, orientation=1, brightness=75)
    bulk = FakeBulkDevice()
    dev = _make_safe_kraken(hid, bulk)

    img = Image.new("RGB", (640, 640), (40, 80, 120))
    dev.set_screen_image(img)

    assert dev.brightness == 75
    assert dev.orientation == 1
    assert dev._active_bucket == 0
    assert len(bulk.writes) == 2  # 1 header + 1 payload chunk (640*640*4 = 1.6MB < 2MB)
    assert bulk.writes[0][0] == 0x2
    assert len(bulk.writes[0][1]) == 20  # 12-byte magic + 8-byte bulkInfo
    assert len(bulk.writes[1][1]) == 640 * 640 * 4

    dev.disconnect()
    assert bulk.closed is True
    assert hid.closed is True


def test_double_buffer_alternates_inactive_buckets_without_blanking():
    hid = FakeHidDevice(inject_status_reports=True)
    bulk = FakeBulkDevice()
    dev = _make_safe_kraken(hid, bulk)
    img = Image.new("RGB", (640, 640), (10, 20, 30))

    # Frame 1: one-time initial clear, then bucket 0 @ 0 KiB
    dev.set_screen_image(img)
    assert dev._active_bucket == 0
    hid.writes.clear()

    # Frame 2..20: strictly alternate 1 -> 0 -> 1..., never deleting active slot,
    # never querying all 16 buckets, never switching back to liquid mode (mode=2)
    expected_slot = 1
    for _ in range(19):
        active_before = dev._active_bucket
        dev.set_screen_image(img)
        assert dev._active_bucket == expected_slot

        # Never queried buckets (0x30 0x04) or switched to liquid view (0x38 0x01 0x02)
        assert all(w[0:2] != [0x30, 0x04] for w in hid.writes)
        assert all(w[0:3] != [0x38, 0x01, 0x02] for w in hid.writes)

        # Any bucket delete must ONLY target the inactive slot, never the live slot
        deletes = [w[2] for w in hid.writes if w[0:2] == [0x32, 0x02]]
        assert active_before not in deletes
        assert all(d == expected_slot for d in deletes)

        # Verify setup offset: 0 KiB for slot 0, 2048 KiB for slot 1
        setups = [w for w in hid.writes if w[0:2] == [0x32, 0x01]]
        assert len(setups) == 1
        offset_kib = int.from_bytes(setups[0][4:6], "little")
        assert offset_kib == (0 if expected_slot == 0 else 2048)

        hid.writes.clear()
        expected_slot = 1 - expected_slot


def test_pack_static_rgba0_matches_stock_liquidctl(tmp_path: Path):
    # Create a non-symmetric gradient image so rotation differences are caught
    img = Image.new("RGB", (16, 16))
    for y in range(16):
        for x in range(16):
            img.putpixel((x, y), (x * 16, y * 16, (x + y) * 8))
    img_path = tmp_path / "sample.png"
    img.save(img_path)

    stock_dev = KrakenZ3.__new__(KrakenZ3)
    stock_dev.lcd_resolution = (16, 16)

    for rotation in (0, 1, 2, 3):
        expected = bytes(stock_dev._prepare_static_file(str(img_path), rotation))
        actual = pack_static_rgba0(img, (16, 16), rotation)
        assert actual == expected

    # Confirm LazyHexRepr handles memoryview slices cleanly when debug logging is enabled
    assert repr(LazyHexRepr(memoryview(b"\x01\x02\x03"))) == "01:02:03"


def test_hwmon_sensor_reader_selects_discrete_gpu_and_handles_missing_kraken(tmp_path: Path):
    # CPU k10temp
    hw0 = tmp_path / "hwmon0"
    hw0.mkdir()
    (hw0 / "name").write_text("k10temp\n")
    (hw0 / "temp1_label").write_text("Tctl\n")
    (hw0 / "temp1_input").write_text("68500\n")

    # Integrated GPU (13:00.0) listed first
    igpu_dev = tmp_path / "pci_0000:13:00.0"
    igpu_dev.mkdir()
    hw1 = tmp_path / "hwmon1"
    hw1.mkdir()
    (hw1 / "name").write_text("amdgpu\n")
    (hw1 / "device").symlink_to(igpu_dev)
    (hw1 / "temp1_label").write_text("edge\n")
    (hw1 / "temp1_input").write_text("45000\n")

    # Discrete GPU (03:00.0) listed second
    dgpu_dev = tmp_path / "pci_0000:03:00.0"
    dgpu_dev.mkdir()
    hw2 = tmp_path / "hwmon2"
    hw2.mkdir()
    (hw2 / "name").write_text("amdgpu\n")
    (hw2 / "device").symlink_to(dgpu_dev)
    (hw2 / "temp1_label").write_text("edge\n")
    (hw2 / "temp1_input").write_text("57000\n")

    reader = HwmonSensorReader(hwmon_root=tmp_path, gpu_pci_hint="03:00.0")
    temps = reader.read_all()
    assert temps == SystemTemperatures(cpu_c=68.5, gpu_c=57.0, liquid_c=None)

    # Now simulate Kraken reconnecting on USB and creating hwmon3
    hw3 = tmp_path / "hwmon3"
    hw3.mkdir()
    (hw3 / "name").write_text("kraken2023elite\n")
    (hw3 / "temp1_input").write_text("29400\n")

    temps2 = reader.read_all()
    assert temps2 == SystemTemperatures(cpu_c=68.5, gpu_c=57.0, liquid_c=29.4)


def test_set_screen_gif_uses_gif_bulk_header_and_double_buffers():
    hid = FakeHidDevice(inject_status_reports=True, orientation=3)
    bulk = FakeBulkDevice()
    dev = _make_safe_kraken(hid, bulk)

    fake_gif = b"GIF89a" + b"\x00" * 4096
    dev.set_screen_gif(fake_gif)
    assert dev._active_bucket == 0
    # Header bytes: 12-byte magic + [0x01, 0, 0, 0] + little-endian payload length
    header = bulk.writes[0][1]
    assert header[12:16] == b"\x01\x00\x00\x00"
    assert int.from_bytes(header[16:20], "little") == len(fake_gif)
    assert bulk.writes[1][1] == fake_gif

    # Second GIF goes to inactive bucket 1 without clearing active bucket 0
    hid.writes.clear()
    dev.set_screen_gif(fake_gif)
    assert dev._active_bucket == 1
    assert all(w[0:3] != [0x38, 0x01, 0x02] for w in hid.writes)


def test_reactor_renderer_static_and_looping_gif():
    renderer = ReactorPortholeRenderer()
    temps = SystemTemperatures(cpu_c=68.6, gpu_c=54.2, liquid_c=28.4)
    now = datetime(2026, 12, 1, 23, 45, 12)

    img, state = renderer.render(temps, now)
    assert img.size == (640, 640)
    assert img.mode == "RGB"
    assert state == ("69", "54", "28.4", "23:45")

    gif_bytes, gif_state = renderer.render_gif(temps, now, rotation=3, num_frames=6, frame_duration_ms=90)
    assert gif_state == state
    assert gif_bytes.startswith(b"GIF89a")
    assert len(gif_bytes) < 2048 * 1024  # comfortably inside one 2048 KiB double-buffer slot

    # Fill level climbs monotonically with temperature
    fill_cool, c_cool, _ = liquid_style("cpu", 38.0)
    fill_hot, c_hot, _ = liquid_style("cpu", 86.0)
    assert fill_hot > fill_cool
    assert c_cool != c_hot


def test_config_loads_toml_and_respects_env_overrides(tmp_path: Path):
    # Missing file falls back cleanly to generic defaults
    missing_cfg = load_config(config_path=tmp_path / "missing.toml", env={})
    assert missing_cfg == AppConfig()

    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[device]\nmatch = "Kraken Z73"\ngpu_pci = "03:00.0"\n'
        '[display]\nclock_format = "%H:%M:%S"\nanimation_mode = "static"\ngif_frames = 8\n'
        '[timing]\npoll_interval = 2.0\nmin_push_interval = 4.5\n',
        encoding="utf-8",
    )

    loaded = load_config(config_path=cfg_file, env={})
    assert loaded.device_match == "Kraken Z73"
    assert loaded.gpu_pci == "03:00.0"
    assert loaded.clock_format == "%H:%M:%S"
    assert loaded.animation_mode == "static"
    assert loaded.gif_frames == 8
    assert loaded.poll_interval == 2.0
    assert loaded.min_push_interval == 4.5

    # Env vars override TOML values
    overridden = load_config(
        config_path=cfg_file,
        env={"KRAKEN_ANIMATION_MODE": "gif", "KRAKEN_GPU_PCI": "01:00.0", "KRAKEN_POLL_INTERVAL": "1.5"},
    )
    assert overridden.animation_mode == "gif"
    assert overridden.gpu_pci == "01:00.0"
    assert overridden.poll_interval == 1.5
    assert overridden.device_match == "Kraken Z73"
