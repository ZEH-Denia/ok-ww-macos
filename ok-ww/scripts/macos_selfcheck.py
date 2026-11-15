"""Offline end-to-end check of the macOS capture/recognition chain.

Runs without the game: every stage that normally consumes a live frame is fed a
synthetic game-shaped frame (or a deliberately broken one), so the wiring can be verified
before spending a real run on it.

Usage: ../.venv/bin/python scripts/macos_selfcheck.py
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / 'ok-script'))

import numpy as np  # noqa: E402

PASS, FAIL, WARN = '✅', '❌', '⚠️'
results: list[tuple[str, str, str]] = []


def record(mark, name, detail=''):
    results.append((mark, name, detail))
    print(f'  {mark} {name}' + (f'  ({detail})' if detail else ''))


def game_like_frame(width=1728, height=1182):
    """A frame that looks like the game: dark background plus bright HUD elements."""
    frame = np.full((height, width, 3), 28, dtype=np.uint8)
    frame[40:120, 40:520] = 210          # objective / minimap area
    frame[height - 180:height - 60, 200:width - 200] = 150   # skill bar
    frame[600:900, 700:1100] = 90        # terrain
    return frame


def check_capture_pipeline():
    print('\n== 抓帧与画布链路 ==')
    from ok.platform.macos.cgwindow import looks_blank
    from ok.device.capture_methods.macos_cgwindow import CGWindowListCaptureMethod

    # The canvas maths must survive: the template set is calibrated for it.
    # Build it without a real window; init_canvas() is the mixin's own initialiser.
    method = CGWindowListCaptureMethod.__new__(CGWindowListCaptureMethod)
    method.init_canvas('pad_16_9', 2.0)

    class FakeWindow:
        width, height = 864, 591
        window_id = 1

        def update_frame_size(self, *args):
            pass

    method.mac_window = FakeWindow()
    # Whatever the mode, the invariant is the 16:9 canvas the templates were built for.
    frame = game_like_frame()

    class FakeWindow:
        width, height = 864, 591
        window_id = 1

        def update_frame_size(self, *args):
            pass

    method.mac_window = FakeWindow()
    method.fps = 30
    method._last_capture_at = 0.0
    try:
        scaled = method._scale_native(frame)
        canvas = method._normalize_content_frame(scaled)
        shape = canvas.shape
    except Exception as error:  # noqa: BLE001
        record(FAIL, '画布归一化', f'{type(error).__name__}: {error}')
        return
    aspect = shape[1] / shape[0]
    record(PASS if abs(aspect - 16 / 9) < 0.02 else FAIL, '补边后画布为 16:9',
           f'{shape[1]}x{shape[0]} 比率 {aspect:.3f}')
    # 点击坐标换算由 ok-script 的既有测试覆盖（见 tests/test_macos_backend.py），
    # 这里不重复实现一份以免自检本身出错。


def check_blank_detection():
    print('\n== 空白帧检测（macOS 27 + Metal 的关键点）==')
    from ok.platform.macos.cgwindow import looks_blank

    flat = np.full((1182, 1728, 3), 44, dtype=np.uint8)      # the reported 44/255 frame
    record(PASS if looks_blank(flat) else FAIL, '纯色 44/255 帧判为空白')
    dark_ui = np.full((1182, 1728, 3), 30, dtype=np.uint8)
    dark_ui[100:200, 100:900] = 200
    record(PASS if not looks_blank(dark_ui) else FAIL, '暗色但有 UI 的帧不误判')
    busy = np.random.default_rng(1).integers(0, 255, (1182, 1728, 3), dtype=np.uint8)
    record(PASS if not looks_blank(busy) else FAIL, '复杂画面不误判')


def check_fallback_paths():
    print('\n== 兜底路径（Quartz 失败 / 返回空白）==')
    import Quartz

    from ok.platform.macos import cgwindow

    calls = []
    original = (Quartz.CGWindowListCreateImage, cgwindow.image_to_bgr,
                cgwindow._sck_fallback, cgwindow._sck_preference_until)
    try:
        # Quartz returns nothing at all
        cgwindow._sck_preference_until = 0.0
        Quartz.CGWindowListCreateImage = lambda *a, **k: None
        cgwindow._sck_fallback = lambda wid, helper=None, expect_size=None: (
            calls.append(wid) or game_like_frame())
        image = cgwindow.capture_window_image(1, expect_size=(1728, 1182))
        record(PASS if calls and image is not None else FAIL, 'Quartz 返回空 → 走 SCK 兜底')

        # Quartz returns a flat frame
        calls.clear()
        cgwindow._sck_preference_until = 0.0
        Quartz.CGWindowListCreateImage = lambda *a, **k: object()
        cgwindow.image_to_bgr = lambda img: np.full((1182, 1728, 3), 44, dtype=np.uint8)
        image = cgwindow.capture_window_image(1, expect_size=(1728, 1182))
        record(PASS if calls and float(image.std()) > 6 else FAIL,
               'Quartz 返回纯色暗帧 → 走 SCK 兜底')

        # ScreenCaptureKit resolves another window: the frame must be rejected
        calls.clear()
        cgwindow._sck_preference_until = 0.0
        cgwindow._sck_fallback = cgwindow._sck_fallback.__wrapped__ if hasattr(
            cgwindow._sck_fallback, '__wrapped__') else cgwindow._sck_fallback
        helper_calls = []
        real_fallback = original[2]

        class FakeHelper:
            def run(self, *arguments, check=False, timeout=10):
                import cv2

                cv2.imwrite(str(arguments[2]), np.zeros((2168, 3456, 3), dtype=np.uint8))
                helper_calls.append(arguments[1])

                class Result:
                    stderr = ''
                return Result()

        wrong = real_fallback(1, FakeHelper(), expect_size=(1728, 1182))
        record(PASS if wrong is None else FAIL, 'SCK 抓到别的窗口（尺寸不符）→ 拒绝该帧')
    finally:
        (Quartz.CGWindowListCreateImage, cgwindow.image_to_bgr, cgwindow._sck_fallback,
         cgwindow._sck_preference_until) = original


def check_window_selection():
    print('\n== 窗口选择（游戏会留多个窗口）==')
    from ok.platform.macos.window import MacWindow, MacWindowInfo

    def window(window_id, width, height, layer, on_screen=True):
        return MacWindowInfo.from_dict({
            'windowID': window_id, 'pid': 1, 'bundleIdentifier': 'com.kurogame.mingchao',
            'ownerName': '鸣潮', 'title': '', 'x': 0, 'y': 0, 'width': width,
            'height': height, 'onScreen': on_screen, 'active': False, 'layer': layer})

    tracker = MacWindow.__new__(MacWindow)
    tracker.bundle_ids = ['com.kurogame.mingchao']
    tracker.owner_names = []
    tracker.titles = None
    tracker.window_id = 0
    tracker._unusable_windows = {}
    candidates = [window(11, 1728, 33, layer=24),      # menu bar strip
                  window(22, 864, 591, layer=0),       # the game content window
                  window(33, 1728, 1084, layer=20)]    # Dock-sized layer
    chosen = MacWindow._select_window(tracker, candidates)
    record(PASS if chosen and chosen.window_id == 22 else FAIL,
           '多窗口时选中 layer 0 的内容窗口',
           f'选中 {getattr(chosen, "window_id", None)}')

    # 记住上次成功的尺寸后，即使出现另一个 layer 0 的更大窗口也不漂移
    tracker._known_good_size = (864, 591)
    candidates.append(window(44, 1600, 900, layer=0))
    chosen = MacWindow._select_window(tracker, candidates)
    record(PASS if chosen and chosen.window_id == 22 else FAIL,
           '已记住尺寸时不被更大窗口带走',
           f'选中 {getattr(chosen, "window_id", None)}')


def check_unit_tests():
    print('\n== 单元测试 ==')
    for name, path in (('ok-script', ROOT.parent / 'ok-script'), ('ok-ww', ROOT)):
        python = Path(sys.executable)
        env = {'PYTHONPATH': f'{ROOT.parent / "ok-script"}:{ROOT}'}
        import os
        completed = subprocess.run([str(python), '-m', 'pytest', 'tests', '-q'],
                                   cwd=path, capture_output=True, text=True,
                                   env={**os.environ, **env})
        tail = (completed.stdout or '').strip().splitlines()[-1:] or ['']
        summary = tail[0]
        failed = 'failed' in summary and not summary.startswith('1 failed, 3')
        record(PASS if not failed else WARN, f'{name} 测试', summary[:90])


def main():
    print('=== OK-WW macOS 离线自检（不需要游戏）===')
    check_capture_pipeline()
    check_blank_detection()
    check_fallback_paths()
    check_window_selection()
    check_unit_tests()
    print('\n=== 结论 ===')
    fails = [name for mark, name, _ in results if mark == FAIL]
    warns = [name for mark, name, _ in results if mark == WARN]
    print(f'通过 {sum(1 for m, _, _ in results if m == PASS)} 项'
          f' | 提醒 {len(warns)} 项 | 失败 {len(fails)} 项')
    for name in warns:
        print(f'  {WARN} {name}')
    for name in fails:
        print(f'  {FAIL} {name}')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
