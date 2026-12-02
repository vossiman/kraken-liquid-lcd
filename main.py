#!/usr/bin/env python3
"""
kraken-liquid-lcd - Updates NZXT Kraken Elite LCD with an animated
three-liquid Reactor Porthole display (CPU, GPU, AIO + clock).

Reads temperatures directly from Linux hwmon sysfs and uploads seamless looping
animated GIFs (default) or stepped static frames over a persistent, race-safe,
double-buffered liquidctl connection.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import AppConfig, load_config
from kraken_driver import KrakenDisplayClient
from reactor_renderer import ReactorPortholeRenderer
from sensors import HwmonSensorReader

LCD_RESOLUTION = (640, 640)  # Kraken 2023 Elite LCD resolution

_LOGGER = logging.getLogger("kraken_monitor")


def _sleep_interruptible(seconds: float, stop_flag: list[bool]) -> None:
    deadline = time.monotonic() + seconds
    while not stop_flag[0]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 0.5))


def run_daemon(
    reader: HwmonSensorReader,
    renderer: ReactorPortholeRenderer,
    client: KrakenDisplayClient,
    cfg: AppConfig,
    *,
    once: bool = False,
) -> int:
    stop_flag = [False]

    def _handle_signal(signum, _frame):
        _LOGGER.info("Received signal %s, shutting down cleanly...", signum)
        stop_flag[0] = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    _LOGGER.info(
        "Kraken LCD Reactor Display started (mode=%s, poll=%.1fs, min_push=%.1fs, clock=%s)",
        cfg.animation_mode,
        cfg.poll_interval,
        cfg.min_push_interval,
        cfg.clock_format,
    )

    last_pushed_state: Optional[tuple[str, str, str, str]] = None
    last_push_time = 0.0
    backoff = cfg.reconnect_min_backoff
    missing_logged = False
    static_step = 0

    try:
        while not stop_flag[0]:
            if not client.connected:
                try:
                    found = client.connect()
                except Exception as err:
                    _LOGGER.warning("Kraken connect failed (%s); retrying in %.0fs", err, backoff)
                    if once:
                        return 1
                    _sleep_interruptible(backoff, stop_flag)
                    backoff = min(backoff * 2.0, cfg.reconnect_max_backoff)
                    continue

                if not found:
                    if not missing_logged:
                        _LOGGER.warning(
                            "Kraken device '%s' not found on USB; waiting with %.0fs-%.0fs backoff",
                            client.match,
                            cfg.reconnect_min_backoff,
                            cfg.reconnect_max_backoff,
                        )
                        missing_logged = True
                    if once:
                        return 1
                    _sleep_interruptible(backoff, stop_flag)
                    backoff = min(backoff * 2.0, cfg.reconnect_max_backoff)
                    continue

                backoff = cfg.reconnect_min_backoff
                missing_logged = False
                last_pushed_state = None  # force fresh render after (re)connect

            temps = reader.read_all()
            now = datetime.now()
            state = renderer.format_state(temps, now)
            elapsed = time.monotonic() - last_push_time

            if cfg.animation_mode == "static":
                should_push = last_pushed_state is None or elapsed >= cfg.min_push_interval
            else:
                should_push = state != last_pushed_state and (
                    last_pushed_state is None or elapsed >= cfg.min_push_interval
                )

            if should_push:
                try:
                    if cfg.animation_mode == "gif":
                        gif_bytes, state = renderer.render_gif(
                            temps,
                            now,
                            rotation=client.orientation,
                            num_frames=cfg.gif_frames,
                            frame_duration_ms=cfg.gif_frame_ms,
                        )
                        client.push_gif(gif_bytes)
                        detail = f"gif={len(gif_bytes) / 1024:.0f}KiB"
                    else:
                        steps = max(1, cfg.static_phase_steps)
                        progress = (static_step % steps) / steps
                        image, state = renderer.render(temps, now, anim_progress=progress)
                        client.push_image(image)
                        static_step += 1
                        detail = "static"

                    last_pushed_state = state
                    last_push_time = time.monotonic()
                    backoff = cfg.reconnect_min_backoff
                    _LOGGER.info(
                        "Updated LCD (%s): CPU=%s°C GPU=%s°C AIO=%s°C time=%s",
                        detail,
                        state[0],
                        state[1],
                        state[2],
                        state[3],
                    )
                except Exception as err:
                    _LOGGER.warning("LCD upload failed (%s); backing off %.0fs", err, backoff)
                    last_pushed_state = None
                    if once:
                        return 1
                    _sleep_interruptible(backoff, stop_flag)
                    backoff = min(backoff * 2.0, cfg.reconnect_max_backoff)
                    continue

            if once:
                return 0

            _sleep_interruptible(cfg.poll_interval, stop_flag)
    finally:
        client.close()
        _LOGGER.info("Kraken LCD Reactor Display stopped.")

    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="NZXT Kraken Elite LCD Reactor stats monitor")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML config file (default: ./config.toml if present)",
    )
    parser.add_argument(
        "--save-preview",
        type=Path,
        default=None,
        help="Render a single PNG frame to this path and exit (does not touch USB)",
    )
    parser.add_argument(
        "--save-gif",
        type=Path,
        default=None,
        help="Render a looping animated GIF to this path and exit (does not touch USB)",
    )
    parser.add_argument(
        "--mode",
        choices=("gif", "static"),
        default=None,
        help="Override animation mode: looping hardware GIF or stepped static frames",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Push a single update to the Kraken LCD and exit",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = load_config(config_path=args.config)
    if args.mode is not None:
        cfg = AppConfig(**{**cfg.__dict__, "animation_mode": args.mode})

    reader = HwmonSensorReader(gpu_pci_hint=cfg.gpu_pci)
    renderer = ReactorPortholeRenderer(resolution=LCD_RESOLUTION, clock_format=cfg.clock_format)

    if args.save_preview is not None:
        temps = reader.read_all()
        image, state = renderer.render(temps)
        image.save(args.save_preview)
        _LOGGER.info(
            "Saved PNG preview to %s (CPU=%s°C GPU=%s°C AIO=%s°C time=%s)",
            args.save_preview,
            *state,
        )
        return 0

    if args.save_gif is not None:
        temps = reader.read_all()
        gif_bytes, state = renderer.render_gif(
            temps,
            rotation=0,
            num_frames=cfg.gif_frames,
            frame_duration_ms=cfg.gif_frame_ms,
        )
        args.save_gif.write_bytes(gif_bytes)
        _LOGGER.info(
            "Saved GIF preview to %s (%.1f KiB; CPU=%s°C GPU=%s°C AIO=%s°C time=%s)",
            args.save_gif,
            len(gif_bytes) / 1024,
            *state,
        )
        return 0

    client = KrakenDisplayClient(match=cfg.device_match)
    return run_daemon(reader, renderer, client, cfg, once=args.once)


if __name__ == "__main__":
    sys.exit(main())
