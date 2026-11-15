#!/usr/bin/env python3
"""Soak the macOS capture path and report stability numbers.

Runs the real backend against the live game for a fixed period and samples FPS,
process memory, capture failures and canvas geometry, so long unattended runs can
be judged on evidence instead of hope. It touches no input, so it works before the
Accessibility permission is granted.

    ../.venv/bin/python scripts/macos_capture_soak.py --minutes 10
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for candidate in (REPO_ROOT / 'ok-script', APP_DIR):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
os.chdir(APP_DIR)

import config as okww_config  # noqa: E402


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes', type=float, default=10.0)
    parser.add_argument('--sample-seconds', type=float, default=10.0)
    return parser.parse_args()


def rss_mb() -> float:
    try:
        import psutil

        return psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
    except Exception:  # noqa: BLE001
        return float('nan')


def main() -> int:
    args = parse_args()
    deadline = time.time() + args.minutes * 60

    from ok.device.DeviceManager import DeviceManager
    from ok.util.handler import ExitEvent

    exit_event = ExitEvent()
    manager = DeviceManager(okww_config.config, exit_event=exit_event)
    manager.do_refresh(True)
    manager.do_start(notify=False)
    backend = type(manager.capture_method).__name__
    window = manager.hwnd_window
    print(f'抓帧长跑: 后端 {backend}, 窗口 {window.window_id} {window.width}x{window.height} point, '
          f'{args.minutes:.1f} 分钟')

    samples: list[tuple[float, float, float, float]] = []   # fps, rss, failures, elapsed
    started = time.time()
    while time.time() < deadline:
        sample_started = time.time()
        frames = 0
        failures = getattr(manager.capture_method, '_capture_failures', 0)
        while time.time() - sample_started < args.sample_seconds and time.time() < deadline:
            if manager.capture_method.do_get_frame() is not None:
                frames += 1
        elapsed = time.time() - sample_started
        fps = frames / elapsed if elapsed else 0
        transform = manager.capture_method.canvas_transform
        samples.append((fps, rss_mb(), failures, time.time() - started))
        print(f'  t={time.time() - started:6.0f}s  {fps:5.1f} FPS  RSS {rss_mb():7.1f} MB  '
              f'画布 {transform["canvas_size"][0]}x{transform["canvas_size"][1]} '
              f'({transform["mode"]})  抓帧失败累计 {failures}')

    manager.close()
    window.stop()
    exit_event.set()

    if not samples:
        print('没有采样')
        return 1
    fps_values = [sample[0] for sample in samples]
    rss_values = [sample[1] for sample in samples]
    print('\n' + '=' * 62)
    print(f'长跑小结（{args.minutes:.1f} 分钟, {len(samples)} 次采样）')
    print('=' * 62)
    print(f'  FPS     : 平均 {statistics.mean(fps_values):.1f}  中位 {statistics.median(fps_values):.1f}  '
          f'最低 {min(fps_values):.1f}  最高 {max(fps_values):.1f}')
    print(f'  内存    : 起 {rss_values[0]:.1f} MB → 终 {rss_values[-1]:.1f} MB  '
          f'增长 {rss_values[-1] - rss_values[0]:+.1f} MB')
    print(f'  抓帧失败: {samples[-1][2]:.0f} 次')
    growth = rss_values[-1] - rss_values[0]
    if growth > 200:
        print('  ⚠️  内存增长偏大，长跑可能不稳定')
    else:
        print('  ✅ 内存稳定')
    if statistics.mean(fps_values) < 15:
        print('  ⚠️  平均帧率低于 15，战斗识别可能不够用')
    else:
        print('  ✅ 帧率可用')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
