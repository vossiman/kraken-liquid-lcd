"""Direct Linux sysfs (/sys/class/hwmon) temperature sensor reader.

Reads CPU (k10temp), discrete GPU (amdgpu), and NZXT Kraken liquid
temperatures directly from kernel hwmon files without spawning external
subprocesses or polling the Kraken over USB HID.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DEFAULT_HWMON_ROOT = Path("/sys/class/hwmon")


@dataclass(frozen=True)
class SystemTemperatures:
    cpu_c: Optional[float]
    gpu_c: Optional[float]
    liquid_c: Optional[float]


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_temp_c(path: Path) -> Optional[float]:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw) / 1000.0
    except ValueError:
        return None


def _find_labeled_temp_input(hwmon_dir: Path, preferred_label: str) -> Optional[Path]:
    """Return tempN_input matching preferred_label, or temp1_input as fallback."""
    target = preferred_label.lower()
    for label_file in sorted(hwmon_dir.glob("temp*_label")):
        label = _read_text(label_file)
        if label and label.lower() == target:
            input_file = label_file.with_name(label_file.name.replace("_label", "_input"))
            if input_file.exists():
                return input_file

    fallback = hwmon_dir / "temp1_input"
    return fallback if fallback.exists() else None


def _resolve_pci_hint(hwmon_dir: Path) -> str:
    device_link = hwmon_dir / "device"
    try:
        return str(device_link.resolve())
    except OSError:
        return ""


class HwmonSensorReader:
    """Reads CPU, GPU, and Kraken AIO temperatures from sysfs hwmon."""

    def __init__(
        self,
        hwmon_root: Path = DEFAULT_HWMON_ROOT,
        gpu_pci_hint: str = "",
    ) -> None:
        self.hwmon_root = Path(hwmon_root)
        self.gpu_pci_hint = gpu_pci_hint.lower()
        self._cpu_path: Optional[Path] = None
        self._gpu_path: Optional[Path] = None
        self._liquid_path: Optional[Path] = None

    def _iter_hwmons(self) -> list[tuple[Path, str]]:
        if not self.hwmon_root.is_dir():
            return []
        entries: list[tuple[Path, str]] = []
        for entry in sorted(self.hwmon_root.iterdir()):
            if not entry.is_dir():
                continue
            name = _read_text(entry / "name")
            if name:
                entries.append((entry, name))
        return entries

    def _discover_cpu_path(self) -> Optional[Path]:
        for hwmon_dir, name in self._iter_hwmons():
            if name == "k10temp":
                return _find_labeled_temp_input(hwmon_dir, "Tctl")
        for hwmon_dir, name in self._iter_hwmons():
            if name in ("coretemp", "zenpower"):
                return _find_labeled_temp_input(hwmon_dir, "Package id 0")
        return None

    def _discover_gpu_path(self) -> Optional[Path]:
        amdgpu_dirs = [d for d, name in self._iter_hwmons() if name == "amdgpu"]
        if not amdgpu_dirs:
            return None

        # 1. Exact PCI address hint (e.g. discrete GPU at 0000:03:00.0)
        if self.gpu_pci_hint:
            for d in amdgpu_dirs:
                if self.gpu_pci_hint in _resolve_pci_hint(d).lower():
                    return _find_labeled_temp_input(d, "edge")

        # 2. Prefer discrete GPU (typically exposes a fan or junction sensor)
        for d in amdgpu_dirs:
            if (d / "fan1_input").exists() or (d / "temp2_label").exists():
                return _find_labeled_temp_input(d, "edge")

        # 3. Fallback to first amdgpu device
        return _find_labeled_temp_input(amdgpu_dirs[0], "edge")

    def _discover_liquid_path(self) -> Optional[Path]:
        for hwmon_dir, name in self._iter_hwmons():
            lowered = name.lower()
            if "kraken" in lowered or "nzxt" in lowered:
                temp_path = _find_labeled_temp_input(hwmon_dir, "Coolant temp")
                if temp_path is not None:
                    return temp_path
        return None

    def _read_cached(self, attr: str, discover_fn) -> Optional[float]:
        path: Optional[Path] = getattr(self, attr)
        if path is not None:
            val = _read_temp_c(path)
            if val is not None:
                return val
            setattr(self, attr, None)

        path = discover_fn()
        setattr(self, attr, path)
        if path is None:
            return None
        return _read_temp_c(path)

    def read_all(self) -> SystemTemperatures:
        """Read CPU, GPU, and Kraken liquid temperatures in °C."""
        return SystemTemperatures(
            cpu_c=self._read_cached("_cpu_path", self._discover_cpu_path),
            gpu_c=self._read_cached("_gpu_path", self._discover_gpu_path),
            liquid_c=self._read_cached("_liquid_path", self._discover_liquid_path),
        )
