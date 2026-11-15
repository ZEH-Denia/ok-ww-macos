#!/usr/bin/env python3
"""Verify the ok-ww macOS device chain without granting TCC permissions.

Checks:
  1. DeviceManager selects the macOS device path (ScreenCaptureKit + MacForeground)
  2. the configured capture_scale / fps reach the capture backend
  3. the ScreenCaptureKit stream command that would be spawned
  4. every task registered in config imports on this platform

Run from the ok-ww checkout:
    PYTHONPATH="../ok-script:$PWD" ../.venv/bin/python scripts/macos_device_check.py
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "ok-script") not in sys.path:
    sys.path.insert(0, str(ROOT / "ok-script"))

from ok.util.handler import ExitEvent  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tasks",
        action="store_true",
        help="also import every task registered in config.py",
    )
    args = parser.parse_args()

    from config import config as app_config
    from ok.device.DeviceManager import DeviceManager

    macos = app_config.get("macos")
    if not macos:
        print("config.py has no 'macos' block; the macOS device path is disabled.")
        return 2

    exit_event = ExitEvent()
    started = time.perf_counter()
    device_manager = DeviceManager(app_config, exit_event=exit_event)
    report = {
        "device_manager_init_s": round(time.perf_counter() - started, 2),
        "macos_config": macos,
        "capture_backend": type(device_manager.capture_method).__name__,
        "capture_fps": getattr(device_manager.capture_method, "fps", None),
        "capture_scale": getattr(device_manager.capture_method, "capture_scale", None),
        "interaction_backend": type(device_manager.interaction).__name__
        if device_manager.interaction
        else None,
        "window_tracker": str(device_manager.hwnd_window),
    }

    window = device_manager.hwnd_window
    if window is not None:
        try:
            window.do_update_window_size()
        except Exception as error:  # noqa: BLE001 - reported below
            report["window_refresh_error"] = f"{type(error).__name__}: {error}"
        report["window_found"] = bool(window.window_id)
        report["window_geometry"] = (
            f"{window.width}x{window.height} points @ ({window.x}, {window.y})"
            if window.window_id
            else None
        )
        capture = device_manager.capture_method
        if window.window_id and capture is not None:
            stream_fps = capture.fps
            command = capture.helper.command("stream", window.window_id, stream_fps)
            if capture.capture_scale > 0:
                command.append(f"{capture.capture_scale:g}")
            report["stream_command"] = " ".join(
                Path(part).name if part == command[0] else str(part) for part in command
            )

    if args.tasks:
        failures = []
        for entry in (*app_config["onetime_tasks"], *app_config["trigger_tasks"]):
            try:
                importlib.import_module(entry[0])
            except Exception as error:  # noqa: BLE001
                failures.append(f"{entry[1]}: {type(error).__name__}: {error}")
        report["task_import_failures"] = failures
        report["registered_tasks"] = [
            entry[1]
            for entry in (*app_config["onetime_tasks"], *app_config["trigger_tasks"])
        ]

    print(json.dumps(report, ensure_ascii=False, indent=2))

    # DeviceManager spawns non-daemon worker threads (window polling, handler);
    # without releasing them the interpreter hangs in threading._shutdown.
    try:
        device_manager.close()
    except Exception:  # noqa: BLE001 - teardown must not mask the report
        pass
    window = device_manager.hwnd_window
    if window is not None:
        window.stop()
    exit_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
