#!/usr/bin/env python3
"""Find and click game UI text by OCR.

Some of ok-ww's menu templates are older than the installed client (the F2 book
entries and boss buttons match nothing on this build), which makes menu driven
flows flaky. This tool gives a template free way to drive those screens: it reads
the live frame with the same OCR engine the tasks use, finds the requested text and
clicks its centre, going through the normal canvas -> frame -> window point -> global
point conversion.

    ../.venv/bin/python scripts/macos_menu_click.py --list
    ../.venv/bin/python scripts/macos_menu_click.py --text 无音清剿
    ../.venv/bin/python scripts/macos_menu_click.py --text 单人挑战 --click --wait 2
"""

from __future__ import annotations

import argparse
import os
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
    parser.add_argument('--text', help='text to look for (substring match)')
    parser.add_argument('--list', action='store_true', help='print every recognised text and exit')
    parser.add_argument('--click', action='store_true', help='click the match')
    parser.add_argument('--wait', type=float, default=1.0, help='seconds to wait after the click')
    parser.add_argument('--min-score', type=float, default=0.5)
    parser.add_argument('--key', help='send this key first (e.g. f2 to open the book)')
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
        centre = (sum(point[0] for point in box) / 4, sum(point[1] for point in box) / 4)
        parsed.append((str(text), float(score), centre))
    return parsed


def main() -> int:
    args = parse_args()
    from ok.device.DeviceManager import DeviceManager
    from ok.platform.macos.helper import MacOSHelper
    from ok.util.handler import ExitEvent
    from onnxocr.onnx_paddleocr import ONNXPaddleOcr

    exit_event = ExitEvent()
    manager = DeviceManager(okww_config.config, exit_event=exit_event)
    manager.do_refresh(True)
    manager.do_start(notify=False)
    capture = manager.capture_method
    window = manager.hwnd_window
    helper = MacOSHelper()

    try:
        if args.key:
            window.bring_to_front()
            time.sleep(0.4)
            helper.run('key', 'press', args.key, 25, timeout=5)
            time.sleep(max(1.0, args.wait))

        for _ in range(6):
            frame = capture.do_get_frame()
        lib = ONNXPaddleOcr(use_npu=False, use_openvino=False)
        items = ocr_items(lib, frame)
        transform = capture.canvas_transform
        print(f'画布 {frame.shape[1]}x{frame.shape[0]} 模式 {transform["mode"]} '
              f'content_rect {transform["content_rect"]}  识别 {len(items)} 段文字')

        if args.list or not args.text:
            for text, score, (cx, cy) in items:
                print(f'  {score:4.2f}  ({cx:5.0f},{cy:5.0f})  {text}')
            return 0

        matches = [(text, score, centre) for text, score, centre in items
                   if args.text in text and score >= args.min_score]
        if not matches:
            print(f'没有找到「{args.text}」')
            return 1
        matches.sort(key=lambda item: -item[1])
        text, score, (cx, cy) = matches[0]
        global_x, global_y = capture.get_abs_cords(cx, cy)
        print(f'找到「{text}」置信度 {score:.2f}，画布中心 ({cx:.0f},{cy:.0f}) → 全局 ({global_x:.0f},{global_y:.0f})')
        if args.click:
            window.bring_to_front()
            time.sleep(0.3)
            helper.run('mouse', 'click', global_x, global_y, 'left', 30, timeout=5)
            time.sleep(max(0.5, args.wait))
            print('已点击')
        return 0
    finally:
        manager.close()
        window.stop()
        exit_event.set()


if __name__ == '__main__':
    raise SystemExit(main())
