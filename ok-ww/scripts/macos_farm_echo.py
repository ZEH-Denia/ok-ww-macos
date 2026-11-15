#!/usr/bin/env python3
"""One command echo farming for macOS: enter a tacet field and start the loop.

Several of ok-ww's F2 book templates are older than the installed client, so the
upstream "teleport to boss" route cannot drive the menus here. This entry uses OCR
(the same engine the tasks use, which reads this client's Chinese UI at ~1.00
confidence) to walk the book, then hands over to the normal FarmEchoTask loop:

    F2 book -> 无音清剿 -> 直接挑战 -> 开启挑战 -> FarmEchoTask

    ../.venv/bin/python scripts/macos_farm_echo.py --minutes 30
    ../.venv/bin/python scripts/macos_farm_echo.py --minutes 30 --skip-enter   # already inside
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

# (label, key to press first, text to click, seconds to wait afterwards)
BOOK_STEPS = (
    ('打开图鉴', 'f2', None, 2.5),
    ('进入无音清剿页', None, '无音清剿', 2.5),
    ('选择副本', None, '直接挑战', 3.0),
    ('开始挑战', None, '开启挑战', 14.0),
)
IN_DOMAIN_HINT = '清理无音区'


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes', type=float, default=30.0)
    parser.add_argument('--skip-enter', action='store_true', help='assume the character is already inside')
    parser.add_argument('--log', type=Path, default=APP_DIR / 'logs' / 'ok-script.log')
    return parser.parse_args()


def ocr_items(lib, frame):
    result = lib.ocr(frame)
    items = result[0] if result and isinstance(result[0], list) and result[0] and isinstance(result[0][0], (list, tuple)) else result
    parsed = []
    for item in items or []:
        try:
            box, (text, score) = item[0], item[1]
        except (IndexError, TypeError, ValueError):
            continue
        parsed.append((str(text), float(score),
                       (sum(point[0] for point in box) / 4, sum(point[1] for point in box) / 4)))
    return parsed


class Driver:
    def __init__(self, manager, helper, lib):
        self.manager = manager
        self.capture = manager.capture_method
        self.window = manager.hwnd_window
        self.helper = helper
        self.lib = lib

    def frame(self):
        for _ in range(6):
            frame = self.capture.do_get_frame()
        return frame

    def texts(self, frame=None):
        return ocr_items(self.lib, frame if frame is not None else self.frame())

    def find(self, needle, frame=None):
        matches = [item for item in self.texts(frame) if needle in item[0] and item[1] >= 0.5]
        if not matches:
            return None
        matches.sort(key=lambda item: -item[1])
        return matches[0]

    def press(self, key, wait=1.0):
        self.window.bring_to_front()
        time.sleep(0.3)
        self.helper.run('key', 'press', key, 25, timeout=5)
        time.sleep(wait)

    def click(self, needle, wait=1.5):
        match = self.find(needle)
        if match is None:
            return False
        text, score, (canvas_x, canvas_y) = match
        global_x, global_y = self.capture.get_abs_cords(canvas_x, canvas_y)
        self.window.bring_to_front()
        time.sleep(0.3)
        self.helper.run('mouse', 'click', global_x, global_y, 'left', 30, timeout=5)
        print(f'    点击「{text}」({score:.2f}) 画布({canvas_x:.0f},{canvas_y:.0f}) → 全局({global_x:.0f},{global_y:.0f})')
        time.sleep(wait)
        return True

    def in_domain(self):
        return self.find(IN_DOMAIN_HINT) is not None


def enter_domain(driver: Driver) -> bool:
    if driver.in_domain():
        print('  已经在无音区里，跳过进入流程')
        return True
    for label, key, text, wait in BOOK_STEPS:
        print(f'  {label}…')
        if key:
            driver.press(key, wait=wait)
        if text and not driver.click(text, wait=wait):
            print(f'    找不到「{text}」，进入流程中断')
            return False
    if driver.in_domain():
        print('  ✅ 已进入无音区')
        return True
    print('  ⚠️  没检测到「清理无音区」提示，可能还在加载或被拦住了（检查游戏内是否有弹窗）')
    return False


def main() -> int:
    args = parse_args()
    started_at = time.time()
    from ok import OK, og
    from ok.device.DeviceManager import DeviceManager
    from ok.platform.macos.helper import MacOSHelper
    from ok.util.handler import ExitEvent
    from onnxocr.onnx_paddleocr import ONNXPaddleOcr

    exit_event = ExitEvent()
    manager = DeviceManager(okww_config.config, exit_event=exit_event)
    manager.do_refresh(True)
    manager.do_start(notify=False)
    driver = Driver(manager, MacOSHelper(), ONNXPaddleOcr(use_npu=False, use_openvino=False))

    try:
        if not args.skip_enter:
            print('进入无音区（OCR 导航，不依赖模板）：')
            if not enter_domain(driver):
                print('进本失败，仍然尝试直接开任务（若已在副本内可加 --skip-enter）')
    finally:
        manager.close()
        driver.window.stop()
        exit_event.set()

    headless = dict(okww_config.config)
    headless.pop('gui', None)
    headless['use_gui'] = False
    headless['trigger_tasks'] = []           # 只用一次性任务，避免触发任务抢输入
    headless['onetime_tasks'] = [['src.task.FarmEchoTask', 'FarmEchoTask']]

    print(f'\n启动刷声骸任务，最多 {args.minutes:.1f} 分钟（F9 或左上角可随时停）')
    from ok import run_task

    thread = threading.Thread(
        target=lambda: run_task(headless, task='FarmEchoTask'), name='farm', daemon=True)
    thread.start()

    deadline = started_at + args.minutes * 60
    last = 0.0
    while time.time() < deadline and thread.is_alive():
        time.sleep(2)
        now = time.time()
        if now - last >= 60:
            last = now
            echoes = read_echoes(args.log, started_at)
            print(f'  t={now - started_at:5.0f}s  已吸声骸 {len(echoes)} 个'
                  + (f'（最近：{echoes[-1][:80]}）' if echoes else ''), flush=True)

    if thread.is_alive():
        executor = getattr(og, 'executor', None)
        if executor is not None:
            executor.stop()
        thread.join(timeout=10)

    echoes = read_echoes(args.log, started_at)
    print('\n' + '=' * 62)
    print(f'刷声骸结束：本次运行 {(time.time() - started_at) / 60:.1f} 分钟，吸到 {len(echoes)} 个声骸')
    for line in echoes[-5:]:
        print(f'  {line.strip()[:120]}')
    if not echoes:
        print('  没有声骸记录：确认副本已通关（清完 4 波）且「Echo Pickup Method」能被识别')
    return 0


def read_echoes(log_path: Path, started_at: float) -> list[str]:
    if not log_path.is_file():
        return []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started_at))
    return [line for line in log_path.read_text(encoding='utf-8', errors='ignore').splitlines()
            if line[:19] >= stamp and 'echo collected' in line]


if __name__ == '__main__':
    raise SystemExit(main())
