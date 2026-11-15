#!/usr/bin/env python3
"""Run ok-ww's trigger tasks (auto combat + auto pick) in the open world and roam.

This is the macOS acceptance path that needs no game-side setup: instead of the
4C boss loop, it enables the trigger tasks the GUI would run, then walks the
character around so that open-world enemies are met, auto-combat fights them and
auto-pick absorbs whatever drops. Echo pickups land in the log as
``echo collected: count=...`` which ``scripts/soak_report.py`` turns into a verdict.

    ../.venv/bin/python scripts/macos_world_farm.py --minutes 10
    ../.venv/bin/python scripts/macos_world_farm.py --minutes 10 --no-roam
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for candidate in (REPO_ROOT / 'ok-script', APP_DIR):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
os.chdir(APP_DIR)

import config as okww_config  # noqa: E402

WALK_KEY = 'w'


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes', type=float, default=10.0)
    parser.add_argument('--no-roam', action='store_true', help='do not send movement keys')
    parser.add_argument('--log', type=Path, default=APP_DIR / 'logs' / 'ok-script.log')
    return parser.parse_args()


def log_lines_since(path: Path, started_at: float) -> list[str]:
    if not path.is_file():
        return []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started_at))
    return [line for line in path.read_text(encoding='utf-8', errors='ignore').splitlines()
            if line[:19] >= stamp]


def count(lines: list[str], *needles: str) -> int:
    return sum(1 for line in lines if any(n.lower() in line.lower() for n in needles))


def roam(helper, stop_event: threading.Event) -> None:
    """Walk around with occasional turns so open-world enemies are met."""
    while not stop_event.is_set():
        direction = random.choice(['w', 'w', 'w', 'a', 'd'])
        duration = random.uniform(1.5, 3.5)
        helper.run('key', 'down', direction, 25, timeout=5)
        time.sleep(duration)
        helper.run('key', 'up', direction, 25, timeout=5)
        if random.random() < 0.35:
            helper.run('key', 'press', 'space', 25, timeout=5)   # climb / dash
        time.sleep(0.4)


def main() -> int:
    args = parse_args()
    from ok import OK, og

    started_at = time.time()
    deadline = started_at + args.minutes * 60

    headless = dict(okww_config.config)
    headless.pop('gui', None)
    headless['use_gui'] = False

    print(f'大世界挂机：启用触发器任务（自动战斗/自动拾取等），最多 {args.minutes:.1f} 分钟')
    app = OK(headless)
    stop_event = threading.Event()

    def start_tasks():
        try:
            app.headless_app.start_controller.do_start(None)
        except BaseException as error:  # noqa: BLE001
            print(f'任务启动失败: {type(error).__name__}: {error}')

    threading.Thread(target=start_tasks, name='world-farm', daemon=True).start()

    helper = None
    if not args.no_roam:
        from ok.platform.macos.helper import MacOSHelper

        helper = MacOSHelper()
        threading.Thread(target=roam, args=(helper, stop_event), name='roam', daemon=True).start()

    last_report = 0.0
    while time.time() < deadline:
        time.sleep(2)
        now = time.time()
        if now - last_report >= 30:
            last_report = now
            lines = log_lines_since(args.log, started_at)
            fights = count(lines, 'combat', 'in_combat')
            picks = count(lines, 'echo collected', 'absorb', 'pick')
            print(f'  t={now - started_at:5.0f}s  战斗相关日志 {fights:4d}  拾取/声骸 {picks:3d}  '
                  f'（最近：{lines[-1][:80] if lines else "无"}）', flush=True)

    stop_event.set()
    if helper is not None:
        for key in ('w', 'a', 's', 'd', 'space'):
            helper.run('key', 'up', key, 25, timeout=5)
    try:
        executor = getattr(og, 'executor', None)
        if executor is not None:
            executor.stop()
    except Exception as error:  # noqa: BLE001
        print(f'停止任务失败: {error}')

    lines = log_lines_since(args.log, started_at)
    print('\n' + '=' * 62)
    print(f'大世界挂机小结（{args.minutes:.1f} 分钟，{len(lines)} 行新日志）')
    print('=' * 62)
    for label, needles in (
        ('进入战斗', ('in_combat', 'combat start', 'has_target')),
        ('战斗动作', ('attack', 'skill', 'liberation', 'dodge')),
        ('拾取声骸', ('echo collected', 'absorb', 'pick_')),
        ('移动决策', ('direction', 'walk', 'canvas')),
        ('异常', ('Traceback', 'Exception:', 'ERROR')),
    ):
        print(f'  {label}: {count(lines, *needles)} 次')
    echoes = [line for line in lines if 'echo collected' in line]
    print(f'\n声骸掉落记录 {len(echoes)} 条：')
    for line in echoes[-5:]:
        print(f'  {line.strip()[:140]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
