#!/usr/bin/env python3
"""One command acceptance run for the macOS port.

Does what a user would do by hand, in the order that matters, and ends with the
pass/fail numbers instead of a wall of logs:

1. pre-flight: the same doctor checks the launcher runs (permissions, window,
   capture, canvas)
2. optional navigation to a farm spot, driven by OCR because several of ok-ww's
   menu templates are older than the installed client
3. a timed farm run of the real task stack
4. a verdict from the logs: echoes absorbed and per hour, skipped input, frame
   stalls, canvas decision

    ../.venv/bin/python scripts/macos_acceptance.py --minutes 30 --target domain
    ../.venv/bin/python scripts/macos_acceptance.py --minutes 30 --target boss
    ../.venv/bin/python scripts/macos_acceptance.py --minutes 30 --target none   # farm here
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for _candidate in (REPO_ROOT / 'ok-script', APP_DIR, APP_DIR / 'scripts'):
    if str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

import config as okww_config  # noqa: E402


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes', type=float, default=30.0)
    parser.add_argument('--target', choices=('none', 'domain', 'boss'), default='none')
    parser.add_argument('--task', default='FarmEchoTask')
    parser.add_argument('--skip-preflight', action='store_true')
    parser.add_argument('--log', type=Path, default=APP_DIR / 'logs' / 'ok-script.log')
    return parser.parse_args()


def preflight(seconds: float = 2.0) -> bool:
    print('① 自检…')
    completed = subprocess.run(
        [sys.executable, str(APP_DIR / 'scripts' / 'macos_doctor.py'), '--seconds', str(seconds)],
        capture_output=True, text=True, cwd=str(APP_DIR))
    output = (completed.stdout or '') + (completed.stderr or '')
    verdict = [line for line in output.splitlines() if line.startswith('结论')]
    blockers = [line for line in output.splitlines() if line.strip().startswith('❌')]
    print('   ' + (verdict[0] if verdict else '自检没有输出结论'))
    for line in blockers[:6]:
        print('   ' + line.strip())
    if any('未授权' in line for line in blockers):
        print('   先按自检提示授权后重跑')
        return False
    return True


def navigate(target: str) -> bool:
    if target == 'none':
        print('② 不导航（就在当前位置刷）')
        return True
    print(f'② OCR 导航到{"无音区" if target == "domain" else "世界 boss"}…')
    from macos_ui import Driver

    driver = Driver.open()
    try:
        ok = driver.enter_tacet_field() if target == 'domain' else driver.enter_boss_challenge()
    finally:
        driver.close()
    print('   ' + ('✅ 已就位' if ok else '⚠️  没确认到位，仍然继续（任务自己会再找）'))
    return True


def farm(args, started_at: float) -> None:
    print(f'③ 开始挂机 {args.minutes:.0f} 分钟（任务 {args.task}，F9 / 左上角可随时停）')
    from ok import og, run_task

    # run_task builds its own headless app; creating one here as well leaves two apps
    # fighting over the executor state (the task then never leaves the paused state).
    def run():
        try:
            run_task(dict(okww_config.config), task=args.task)
        except BaseException as error:  # noqa: BLE001
            print(f'   任务提前结束: {type(error).__name__}: {error}')

    thread = threading.Thread(target=run, name='acceptance', daemon=True)
    thread.start()

    deadline = started_at + args.minutes * 60
    last = 0.0
    while time.time() < deadline and thread.is_alive():
        time.sleep(2)
        if time.time() - last >= 60:
            last = time.time()
            echoes = read_echoes(args.log, started_at)
            print(f'   t={(time.time() - started_at) / 60:5.1f} 分钟  已吸声骸 {len(echoes)} 个'
                  + (f'  最近：{echoes[-1].strip()[-60:]}' if echoes else ''))

    if thread.is_alive():
        executor = getattr(og, 'executor', None)
        if executor is not None:
            executor.stop()
        thread.join(timeout=10)


def read_echoes(log_path: Path, started_at: float) -> list[str]:
    if not log_path.is_file():
        return []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started_at))
    return [line for line in log_path.read_text(encoding='utf-8', errors='ignore').splitlines()
            if line[:19] >= stamp and 'echo collected' in line]


def verdict(since: str) -> None:
    print('④ 验收判定…')
    completed = subprocess.run(
        [sys.executable, str(APP_DIR / 'scripts' / 'soak_report.py'), '--since', since],
        capture_output=True, text=True, cwd=str(APP_DIR))
    print(completed.stdout or completed.stderr)


def main() -> int:
    args = parse_args()
    started_at = time.time()
    since = time.strftime('%H:%M:%S', time.localtime(started_at))

    if not args.skip_preflight and not preflight():
        return 1
    navigate(args.target)
    farm(args, started_at)
    verdict(since)

    echoes = read_echoes(args.log, started_at)
    print('=' * 62)
    if len(echoes) >= 10:
        print(f'🎉 验收通过：{args.minutes:.0f} 分钟内吸到 {len(echoes)} 个声骸')
    elif echoes:
        print(f'⚠️  吸到 {len(echoes)} 个声骸，不足 10 个（延长时长或换掉落更高的目标）')
    else:
        print('❌ 本次没有声骸记录：确认已经进到副本/boss 场地并且完成了击杀')
    return 0 if len(echoes) >= 10 else 1


if __name__ == '__main__':
    raise SystemExit(main())
