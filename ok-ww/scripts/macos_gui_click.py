"""Click a GUI control by its label, using the window image to find it.

Absolute screen coordinates go stale as soon as the window moves, which made earlier
checks report failures that were really misses. This resolves the window position and
the label position together.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / 'ok-script'))

HELPER = ROOT / 'cache' / 'macos' / 'ok-macos-helper'


def windows() -> list[dict]:
    out = subprocess.run([str(HELPER), 'list'], capture_output=True, text=True, timeout=25).stdout
    return json.loads(out or '[]')


def find_window(title_part: str) -> dict | None:
    for item in windows():
        if title_part in str(item.get('title', '')):
            return item
    return None


def activate_app(window: dict) -> None:
    """Bring the target window's app forward without routing through System Events.

    ``osascript -e 'tell application "System Events" to set frontmost of ...'`` makes
    LaunchServices launch System Events on every call, and the Dock appends an orphan
    tile for each of those launches (measured: 10 calls -> 10 tiles). On a farm loop
    that retries every ~2s this filled the Dock with hundreds of ghost icons and
    shrank every real icon to the minimum size. The helper's ``activate`` goes
    straight to NSRunningApplication, so no launch request is made.
    """
    pid = int(window['pid'])
    if subprocess.run([str(HELPER), 'activate', str(pid)],
                      capture_output=True).returncode == 0:
        return
    # NSRunningApplication activation is refused when the calling process is a known
    # TCC client without Accessibility, so fall back the way ok-script does:
    # LaunchServices activation needs no permission, and `open` on a bundle the Dock
    # already knows does not add a tile.
    bundle_id = window.get('bundleIdentifier')
    if bundle_id:
        subprocess.run(['open', '-b', str(bundle_id)], capture_output=True)


def grab(window: dict):
    """Window image via screencapture -l, falling back to the in-process capture.

    The Qt window comes back empty from the in-process path (measured), while
    screencapture reads it fine.
    """
    import tempfile

    import cv2

    from ok.platform.macos.cgwindow import capture_window_image

    path = Path(tempfile.mkdtemp()) / 'window.png'
    subprocess.run(['screencapture', '-x', '-l', str(window['windowID']), str(path)],
                   capture_output=True)
    if path.is_file():
        image = cv2.imread(str(path))
        if image is not None:
            return image
    return capture_window_image(int(window['windowID']))


def click_label(title_part: str, label: str, dry_run: bool = False, near: str | None = None) -> bool:
    from onnxocr.onnx_paddleocr import ONNXPaddleOcr

    window = find_window(title_part)
    if window is None:
        print(f'找不到窗口 {title_part}')
        return False
    image = grab(window)
    if image is None:
        print('抓帧失败')
        return False
    lib = ONNXPaddleOcr(use_npu=False, use_openvino=False)
    result = lib.ocr(image)
    items = result[0] if result and isinstance(result[0], list) and result[0] and isinstance(result[0][0], (list, tuple)) else result or []
    # With a row hint, pick the match on the same line as the hint text: task cards each
    # carry their own 开始 button, and clicking the first one runs the wrong task.
    row_y = None
    if near:
        for item in items:
            if near in str(item[1][0]):
                row_y = sum(point[1] for point in item[0]) / len(item[0])
                break
        if row_y is None:
            print(f'窗口里没找到行提示「{near}」')
            return False
    candidates = []
    for item in items:
        text = str(item[1][0])
        if label in text:
            y_center = sum(point[1] for point in item[0]) / len(item[0])
            if row_y is not None and abs(y_center - row_y) > 40:
                continue
            candidates.append((item, text, y_center))
    for item, text, _ in candidates:
            xs = [point[0] for point in item[0]]
            ys = [point[1] for point in item[0]]
            # The image is capture_scale times the point size of the window.
            scale_x, scale_y = image.shape[1] / window['width'], image.shape[0] / window['height']
            x = window['x'] + (sum(xs) / len(xs)) / scale_x
            y = window['y'] + (sum(ys) / len(ys)) / scale_y
            print(f'找到「{text}」@ 屏幕 ({x:.0f},{y:.0f})')
            if not dry_run:
                activate_app(window)
                time.sleep(0.8)
                subprocess.run([str(HELPER), 'mouse', 'click', str(round(x)), str(round(y))], capture_output=True)
            return True
    print(f'窗口里没找到「{label}」')
    return False


def click_ratio(title_part: str, ratio_x: float, ratio_y: float) -> bool:
    window = find_window(title_part)
    if window is None:
        print(f'找不到窗口 {title_part}')
        return False
    activate_app(window)
    time.sleep(0.6)
    x = window['x'] + window['width'] * ratio_x
    y = window['y'] + window['height'] * ratio_y
    print(f'点击窗口比例 ({ratio_x:.3f},{ratio_y:.3f}) → 屏幕 ({x:.0f},{y:.0f})')
    subprocess.run([str(HELPER), 'mouse', 'click', str(round(x)), str(round(y))], capture_output=True)
    return True


def focus_bundle() -> bool:
    """Bring our own window forward without LaunchServices launching a second copy.

    ``open -b com.okww.macos`` did launch a second instance, and ok-script's instance
    lock then killed the running one - which silently killed a live farm task. The pid
    of the running app is read from its lock file and activated directly instead.
    """
    lock = Path('/tmp/okww-app.lock')
    if lock.is_file():
        pid = lock.read_text().strip()
        if pid.isdigit():
            return subprocess.run([str(HELPER), 'activate', pid], capture_output=True).returncode == 0
    window = find_window('OK-WW')
    if window is None:
        return False
    activate_app(window)
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('label')
    parser.add_argument('--window', default='OK-WW')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--near', help='only click the match on the same row as this text')
    parser.add_argument('--ratio', help='click at window-relative x,y (e.g. 0.035,0.25)')
    parser.add_argument('--focus-bundle', action='store_true', help='activate our app bundle first')
    args = parser.parse_args()
    if args.focus_bundle:
        focus_bundle()
        time.sleep(1.0)
    if args.ratio:
        ratio_x, ratio_y = (float(value) for value in args.ratio.split(','))
        sys.exit(0 if click_ratio(args.window, ratio_x, ratio_y) else 1)
    sys.exit(0 if click_label(args.window, args.label, args.dry_run, args.near) else 1)
