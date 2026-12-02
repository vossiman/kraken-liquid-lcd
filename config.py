"""Configuration loader for kraken-liquid-lcd.

Precedence (lowest to highest):
  1. Built-in defaults (generic, works out-of-the-box on any Linux desktop)
  2. Local config.toml (gitignored; override path via --config or KRAKEN_CONFIG)
  3. Environment variables (KRAKEN_*)
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.toml"


@dataclass(frozen=True)
class AppConfig:
    # [device]
    device_match: str = "NZXT Kraken 2023 Elite"
    gpu_pci: str = ""

    # [display]
    clock_format: str = "%H:%M"
    animation_mode: str = "gif"
    gif_frames: int = 12
    gif_frame_ms: int = 90
    static_phase_steps: int = 8

    # [timing]
    poll_interval: float = 3.0
    min_push_interval: float = 5.0
    reconnect_min_backoff: float = 5.0
    reconnect_max_backoff: float = 30.0


def _pick_str(
    env: Mapping[str, str], env_key: str, section: Mapping[str, Any], toml_key: str, default: str
) -> str:
    if env_key in env:
        return env[env_key]
    if toml_key in section:
        return str(section[toml_key])
    return default


def _pick_int(
    env: Mapping[str, str], env_key: str, section: Mapping[str, Any], toml_key: str, default: int
) -> int:
    if env_key in env:
        return int(env[env_key])
    if toml_key in section:
        return int(section[toml_key])
    return default


def _pick_float(
    env: Mapping[str, str], env_key: str, section: Mapping[str, Any], toml_key: str, default: float
) -> float:
    if env_key in env:
        return float(env[env_key])
    if toml_key in section:
        return float(section[toml_key])
    return default


def load_config(
    config_path: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> AppConfig:
    """Load AppConfig from optional TOML file + environment overrides."""
    environ = os.environ if env is None else env
    path = config_path
    if path is None:
        env_path = environ.get("KRAKEN_CONFIG")
        path = Path(env_path) if env_path else DEFAULT_CONFIG_PATH

    raw: dict[str, Any] = {}
    if path.is_file():
        with path.open("rb") as fh:
            raw = tomllib.load(fh)

    dev = raw.get("device", {}) if isinstance(raw.get("device"), dict) else {}
    disp = raw.get("display", {}) if isinstance(raw.get("display"), dict) else {}
    timing = raw.get("timing", {}) if isinstance(raw.get("timing"), dict) else {}

    defaults = AppConfig()
    mode = _pick_str(
        environ, "KRAKEN_ANIMATION_MODE", disp, "animation_mode", defaults.animation_mode
    ).strip().lower()
    if mode not in ("gif", "static"):
        mode = defaults.animation_mode

    return AppConfig(
        device_match=_pick_str(environ, "KRAKEN_MATCH", dev, "match", defaults.device_match),
        gpu_pci=_pick_str(environ, "KRAKEN_GPU_PCI", dev, "gpu_pci", defaults.gpu_pci),
        clock_format=_pick_str(
            environ, "KRAKEN_CLOCK_FORMAT", disp, "clock_format", defaults.clock_format
        ),
        animation_mode=mode,
        gif_frames=_pick_int(environ, "KRAKEN_GIF_FRAMES", disp, "gif_frames", defaults.gif_frames),
        gif_frame_ms=_pick_int(
            environ, "KRAKEN_GIF_FRAME_MS", disp, "gif_frame_ms", defaults.gif_frame_ms
        ),
        static_phase_steps=_pick_int(
            environ,
            "KRAKEN_STATIC_PHASE_STEPS",
            disp,
            "static_phase_steps",
            defaults.static_phase_steps,
        ),
        poll_interval=_pick_float(
            environ, "KRAKEN_POLL_INTERVAL", timing, "poll_interval", defaults.poll_interval
        ),
        min_push_interval=_pick_float(
            environ,
            "KRAKEN_MIN_PUSH_INTERVAL",
            timing,
            "min_push_interval",
            defaults.min_push_interval,
        ),
        reconnect_min_backoff=_pick_float(
            environ,
            "KRAKEN_RECONNECT_MIN",
            timing,
            "reconnect_min_backoff",
            defaults.reconnect_min_backoff,
        ),
        reconnect_max_backoff=_pick_float(
            environ,
            "KRAKEN_RECONNECT_MAX",
            timing,
            "reconnect_max_backoff",
            defaults.reconnect_max_backoff,
        ),
    )
