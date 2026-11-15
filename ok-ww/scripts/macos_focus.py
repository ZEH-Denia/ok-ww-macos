"""Bring the game (or the OK-WW window) to the front - the one blessed way.

Never call System Events for this: every ``osascript`` invocation launches a System
Events process, and each one leaves an orphan tile in the user's Dock (measured: 10
calls -> 10 tiles). The order below uses the helper, then LaunchServices, then a click
on the title bar - none of them add tiles.

Usage:
    python scripts/macos_focus.py             # focus the game window
    python scripts/macos_focus.py --gui       # focus the OK-WW GUI window
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'cache' / 'macos' / 'ok-macos-helper'


def windows() -> list[dict]:
    out = subprocess.run([str(HELPER), 'list'], capture_output=True, text=True, timeout=25).stdout
    return json.loads(out or '[]')


def pick(kind: str) -> dict | None:
    for item in windows():
        title = str(item.get('title', ''))
        bundle = str(item.get('bundleIdentifier', '')).lower()
        if kind == 'gui' and 'OK-WW' in title:
            return item
        if kind == 'game' and 'kuro' in bundle:
            return item
    return None


def focus(kind: str = 'game') -> bool:
    window = pick(kind)
    if window is None:
        print(f'找不到{"OK-WW 界面" if kind == "gui" else "游戏"}窗口')
        return False
    pid, window_id = int(window['pid']), int(window['windowID'])
    # 1) the helper talks to NSRunningApplication directly
    if subprocess.run([str(HELPER), 'activate', str(pid)], capture_output=True).returncode == 0:
        print(f'已用 helper 激活 pid={pid}')
        return True
    # 2) LaunchServices activation of a registered bundle (no new Dock tile)
    bundle_id = window.get('bundleIdentifier')
    if bundle_id and subprocess.run(['open', '-b', str(bundle_id)], capture_output=True).returncode == 0:
        print(f'已用 open -b {bundle_id} 激活')
        return True
    # 3) a click on the title bar brings the window forward for windows without a bundle
    x = round(window['x'] + window['width'] / 2)
    y = round(window['y'] + 6)
    subprocess.run([str(HELPER), 'mouse', 'click', str(x), str(y)], capture_output=True)
    time.sleep(0.4)
    active = any(item.get('active') and int(item.get('windowID', 0)) == window_id for item in windows())
    print('已点标题栏激活' if active else '标题栏点击后仍未激活')
    return active


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--gui', action='store_true', help='focus the OK-WW window instead of the game')
    args = parser.parse_args()
    sys.exit(0 if focus('gui' if args.gui else 'game') else 1)
