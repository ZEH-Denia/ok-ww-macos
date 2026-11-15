#!/usr/bin/env python3
"""Dry-run an ok-ww task against the live game and report what it recognised.

Runs the real headless stack (device manager, capture backend, feature matching,
task state machine) for a bounded number of seconds and then prints a summary of
what the task saw and did. It is the fastest way to verify that the task layer
understands the live client before letting a farming loop run unattended, and it
works even when the Accessibility permission (synthetic input) is still missing:
input is then skipped and only the recognition half is exercised.

    ../.venv/bin/python scripts/macos_dry_run.py --task FarmEchoTask --seconds 45
    ../.venv/bin/python scripts/macos_dry_run.py --task AutoCombatTask --seconds 30
"""

from __future__ import annotations

import argparse
import os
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

MARKERS = (
    ('在世界里', ('in_world', 'in_team_and_world', 'enter world', 'in the world')),
    ('进入战斗', ('in_combat', 'combat_start', 'enter combat')),
    ('战斗结束', ('combat end', 'out of combat', 'combat_end')),
    ('被跳过输入', ('input skipped', 'not foreground')),
    ('识别失败', ('cannot find', "can't find", 'CannotFindException')),
    ('任务异常', ('Traceback', 'Exception:', 'error')),
    ('传送', ('teleport',)),
    ('吸收声骸', ('echo collected', 'absorb', '吸收')),
)


def count_echoes(log_path: Path, since: float) -> list[str]:
    if not log_path.is_file():
        return []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since))
    return [line for line in log_path.read_text(encoding='utf-8', errors='ignore').splitlines()
            if line[:19] >= stamp and 'echo collected' in line]


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', default='FarmEchoTask', help='task name to dry-run')
    parser.add_argument('--seconds', type=float, default=45.0, help='how long to run')
    parser.add_argument('--log', type=Path, default=APP_DIR / 'logs' / 'ok-script.log')
    parser.add_argument('--restart-delay', type=float, default=5.0,
                        help='seconds to wait before restarting a task that stopped')
    return parser.parse_args()


def summarise(log_path: Path, started_at: float, task_name: str) -> None:
    if not log_path.is_file():
        print('没有找到日志文件，任务可能根本没启动')
        return
    lines = log_path.read_text(encoding='utf-8', errors='ignore').splitlines()
    recent = [line for line in lines if line[:19] >= time.strftime('%Y-%m-%d %H:%M:%S',
                                                                 time.localtime(started_at))]
    print('\n' + '=' * 62)
    print(f'干跑小结（{task_name}，{len(recent)} 行日志）')
    print('=' * 62)
    for label, needles in MARKERS:
        hits = [line for line in recent if any(needle.lower() in line.lower() for needle in needles)]
        print(f'  {label:12s}: {len(hits):4d} 次')
        for hit in hits[:2]:
            print(f'      {hit.strip()[:150]}')
    print('\n最近 8 行：')
    for line in recent[-8:]:
        print(f'  {line.strip()[:150]}')


def wait_for_game_foreground(timeout: float = 20.0) -> bool:
    """Block until the game window owns the foreground.

    Input is foreground-only on macOS, so a task started while another window has
    focus does nothing at all - the executor pauses and the character just stands
    there. Waiting here turns that silent no-op into a visible, reported wait.
    """
    import threading
    import time as _time

    import config as okww_config
    from ok.platform.macos.helper import MacOSHelper
    from ok.platform.macos.window import MacWindow

    config = okww_config.config.get('macos') or {}
    window = MacWindow(threading.Event(), bundle_id=config.get('bundle_id'),
                       owner_name=config.get('owner_name'), poll_interval=0.5)
    helper = MacOSHelper()
    deadline = _time.time() + timeout
    try:
        while _time.time() < deadline:
            if window.is_foreground():
                return True
            print('  等待游戏窗口回到前台（macOS 只能向前台窗口发按键）…')
            window.bring_to_front()
            _time.sleep(2.0)
        return window.is_foreground()
    finally:
        window.stop()


def main() -> int:
    args = parse_args()
    task_name = args.task
    print(f'干跑任务 {task_name}，最多 {args.seconds:.0f} 秒（只做识别，不做无人值守）')

    from ok import og, run_task

    if not wait_for_game_foreground():
        print('⚠️ 游戏一直不在前台：任务不会发按键（先把游戏切到前台）')

    started_at = time.time()
    result = {'error': None}

    def run():
        # A task can stop on its own (a WaitFailedException after a few rounds, a
        # monthly-card detour). Farming means running for hours, so the runner
        # restarts it instead of giving up - that is what "farm repeatedly" needs.
        attempts = 0
        consecutive_failures = 0
        deadline_local = time.time() + args.seconds
        while time.time() < deadline_local:
            attempts += 1
            run_started = time.time()
            try:
                # run_task builds its own headless OK instance; creating one here as
                # well would leave two apps fighting over the executor state.
                run_task(dict(okww_config.config), task=task_name)
            except SystemExit:
                return
            except BaseException as error:  # noqa: BLE001 - reported below
                result['error'] = f'{type(error).__name__}: {error}'
            if time.time() >= deadline_local:
                return
            duration = time.time() - run_started
            # A run that got somewhere (a minute of work) resets the failure streak; a
            # run that dies instantly (no game window, no capture) must not be retried
            # in a tight loop - measured: 10 pointless restarts in 30 seconds once the
            # game window was gone.
            consecutive_failures = 0 if duration > 60 else consecutive_failures + 1
            if consecutive_failures >= 5:
                print(f'   连续 {consecutive_failures} 次任务立刻失败（游戏窗口可能已关闭），停止重试')
                if result['error']:
                    print(f'   原因: {result["error"]}')
                return
            delay = min(60.0, max(3.0, args.restart_delay) * consecutive_failures)
            print(f'   任务第 {attempts} 次结束（运行 {duration:.0f}s），{delay:.0f} 秒后自动重开…')
            if result['error']:
                print(f'   原因: {result["error"]}')
            time.sleep(delay)

    thread = threading.Thread(target=run, name='dry-run', daemon=True)
    thread.start()

    deadline = time.time() + args.seconds
    while time.time() < deadline and thread.is_alive():
        time.sleep(0.5)
        if args.seconds >= 300 and int(time.time()) % 300 == 0:
            echoes = count_echoes(args.log, started_at)
            print(f'   已运行 {(time.time() - started_at) / 60:.1f} 分钟，声骸 {len(echoes)} 个')

    if thread.is_alive():
        print('到时，正在停止任务…')
        try:
            executor = getattr(og, 'executor', None)
            if executor is not None:
                executor.stop()
        except Exception as error:  # noqa: BLE001
            print(f'停止任务失败: {error}')
        thread.join(timeout=10)

    if result['error']:
        print(f"\n任务提前结束: {result['error']}")
    summarise(args.log, started_at, task_name)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
