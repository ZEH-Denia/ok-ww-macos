#!/usr/bin/env python3
"""Summarise a long unattended OK-WW run from its logs.

Counts the things that decide whether a soak run passed:

* how many echoes were absorbed (and per hour)
* how often input had to be skipped because the game was not in front
* how often the ScreenCaptureKit stream stalled or was restarted
* the locked 16:9 canvas decision and the configured capture geometry
* task errors / recovery retries / screenshots written

Usage:
    ../.venv/bin/python scripts/soak_report.py
    ../.venv/bin/python scripts/soak_report.py --log logs/ok-script.log --since "18:00"
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]

TIMESTAMP = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})')
ECHO_COLLECTED = re.compile(r'echo collected: count=(\d+) per_hour=(\d+)')
CANVAS_LOCKED = re.compile(r'canvas locked mode=(\S+) chrome=(\d+) bars=(\{[^}]*\})')
STREAM_RESTART = re.compile(r'(ScreenCaptureKit frame stalled|restart the window stream)')
INPUT_SKIPPED = re.compile(r'macOS input skipped because the game is not foreground')
FOCUS_RECOVERED = re.compile(r'lost focus, activating it again')
TASK_ERROR = re.compile(r'(farm 4c error|TaskDisabledException|raise_not_in_combat|Exception:)')
RETRY = re.compile(r'(recovery|retry|re-enter|restart)', re.IGNORECASE)
SCREENSHOT = re.compile(r'(screenshot|已保存|saved to).*\.(png|jpg)', re.IGNORECASE)
FPS_REPORT = re.compile(r'measured ([0-9.]+) FPS')
INFO_SET = re.compile(r'info_set (\S+) (.*)$')


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', type=Path,
                        default=APP_DIR / 'logs' / 'ok-script.log',
                        help='log file to analyse (default: logs/ok-script.log)')
    parser.add_argument('--error-log', type=Path,
                        default=APP_DIR / 'logs' / 'ok-ww_error.log')
    parser.add_argument('--since', help='only lines at/after this HH:MM:SS or full timestamp')
    parser.add_argument('--until', help='only lines at/before this HH:MM:SS or full timestamp')
    return parser.parse_args()


def in_window(timestamp: datetime | None, since, until) -> bool:
    if timestamp is None:
        return True
    if since is not None and timestamp < since:
        return False
    if until is not None and timestamp > until:
        return False
    return True


def resolve_bound(value: str | None, reference: datetime | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    if len(value.split(':')) >= 3 and '-' in value:
        return datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
    parsed = datetime.strptime(value, '%H:%M:%S').time()
    base = reference or datetime.now()
    return datetime.combine(base.date(), parsed)


def load_lines(path: Path):
    if not path.is_file():
        raise SystemExit(f'log not found: {path}')
    return path.read_text(encoding='utf-8', errors='ignore').splitlines()


def main() -> int:
    args = parse_args()
    lines = load_lines(args.log)

    first_timestamp = None
    last_timestamp = None
    for line in lines:
        match = TIMESTAMP.match(line)
        if match:
            first_timestamp = datetime.strptime(match.group(1), '%Y-%m-%d %H:%M:%S')
            break
    for line in reversed(lines):
        match = TIMESTAMP.match(line)
        if match:
            last_timestamp = datetime.strptime(match.group(1), '%Y-%m-%d %H:%M:%S')
            break

    since = resolve_bound(args.since, first_timestamp)
    until = resolve_bound(args.until, first_timestamp)

    counter = Counter()
    echo_counts: list[int] = []
    per_hour: list[int] = []
    canvas_lock = None
    fps_samples: list[float] = []
    info_sets: Counter = Counter()

    for line in lines:
        match = TIMESTAMP.match(line)
        if match:
            timestamp = datetime.strptime(match.group(1), '%Y-%m-%d %H:%M:%S')
            if not in_window(timestamp, since, until):
                continue
        elif since or until:
            continue

        if found := ECHO_COLLECTED.search(line):
            echo_counts.append(int(found.group(1)))
            per_hour.append(int(found.group(2)))
        if found := CANVAS_LOCKED.search(line):
            canvas_lock = found.group(0)
        if STREAM_RESTART.search(line):
            counter['抓帧停滞/重启流'] += 1
        if INPUT_SKIPPED.search(line):
            counter['输入被跳过（非前台）'] += 1
        if FOCUS_RECOVERED.search(line):
            counter['自动抢回前台'] += 1
        if TASK_ERROR.search(line):
            counter['任务异常/中断'] += 1
        if RETRY.search(line):
            counter['重试/恢复'] += 1
        if SCREENSHOT.search(line):
            counter['截图'] += 1
        if found := FPS_REPORT.search(line):
            fps_samples.append(float(found.group(1)))
        if found := INFO_SET.search(line):
            info_sets[found.group(1)] = found.group(2).strip()

    duration = None
    if first_timestamp and last_timestamp:
        duration = last_timestamp - first_timestamp

    print('=' * 60)
    print(f'分析日志: {args.log}')
    if duration is not None:
        print(f'日志跨度: {first_timestamp} → {last_timestamp}  ({duration})')
    if since or until:
        print(f'时间过滤: since={since} until={until}')
    print('=' * 60)

    print('\n【声骸】')
    if echo_counts:
        print(f'  累积计数 : {max(echo_counts)}')
        print(f'  每小时   : {max(per_hour)}')
        print(f'  最后一条 : count={echo_counts[-1]} per_hour={per_hour[-1]}')
    else:
        print('  本次日志里没有 `echo collected` 记录（说明还没成功吸收过声骸）')

    print('\n【画布 / 抓帧】')
    print(f'  画布决策 : {canvas_lock or "未记录（未抓帧或未锁定）"}')
    if fps_samples:
        print(f'  实测帧率 : {sum(fps_samples) / len(fps_samples):.1f} FPS '
              f'(样本 {len(fps_samples)}, 最低 {min(fps_samples):.1f})')

    print('\n【运行质量】')
    if counter:
        for name, value in counter.most_common():
            print(f'  {name}: {value}')
    else:
        print('  无异常记录')

    if info_sets:
        print('\n【任务面板信息】')
        for name, value in info_sets.most_common(12):
            print(f'  {name} = {value}')

    if args.error_log.is_file():
        error_lines = args.error_log.read_text(encoding='utf-8', errors='ignore').strip().splitlines()
        print(f'\n【错误日志】{args.error_log} ({len(error_lines)} 行)')
        for line in error_lines[-5:]:
            print(f'  {line[:160]}')

    print('\n【判定建议】')
    absorbed = max(echo_counts) if echo_counts else 0
    skipped = counter['输入被跳过（非前台）']
    # A couple of skips can happen while a task starts (before the first
    # re-activation); a sustained stream of them means auto focus is not working.
    skipped_ok = skipped <= 3
    if duration and duration > timedelta(minutes=30) and absorbed >= 10 and skipped_ok:
        print('  ✅ 达到验收线：30 分钟以上、≥10 个声骸、输入跳过在容忍范围内')
        if skipped:
            print(f'     （期间有 {skipped} 次非前台跳过，属启动/切换窗口的正常抖动）')
    else:
        if absorbed < 10:
            print(f'  ⚠️  声骸数 {absorbed} < 10：还没达到 30 分钟 ≥10 个的验收线')
        if not skipped_ok:
            print(f'  ❌ 输入被跳过 {skipped} 次：前台抢占没生效，检查 macos.auto_focus')
        if duration and duration <= timedelta(minutes=30):
            print(f'  ⚠️  运行时长 {duration} 不足 30 分钟')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
