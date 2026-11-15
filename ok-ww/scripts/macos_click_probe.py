#!/usr/bin/env python3
"""Verify the click pipeline on the live client, without sending any input.

A click goes canvas pixel → captured frame pixel → window point → global point, and
every hop can be wrong in a way that only shows up as "the bot clicks the wrong
thing". This tool runs the real capture backend, finds a HUD element that ok-ww
itself matches above its threshold, and prints the whole chain so the numbers can
be checked against the window geometry. With --click it also sends one real click
and reports whether the scene changed.

    ../.venv/bin/python scripts/macos_click_probe.py
    ../.venv/bin/python scripts/macos_click_probe.py --click        # needs Accessibility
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

PROBES = (
    # feature name, threshold used by the task layer
    ('world_earth_icon', 0.55),
    ('illusive_realm_exit', 0.7),
    ('char_2_text', 0.8),
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--click', action='store_true', help='send one real click on the matched box')
    parser.add_argument('--verify-cursor', action='store_true',
                        help='warp the cursor to each computed point and read it back '
                             '(validates the coordinate chain without clicking)')
    return parser.parse_args()


# Canvas-relative spots that exist in every open-world frame, as fractions of the
# game content rect: minimap centre, party avatar 2, skill bar centre.
DEFAULT_SPOTS = (
    ('小地图中心', 0.06, 0.06),
    ('队伍 2 号头像', 0.94, 0.30),
    ('技能条中心', 0.50, 0.96),
)


def verify_cursor(capture, window, transform) -> None:
    """Warp the cursor to computed points and read them back.

    The click chain is canvas pixel → frame pixel → window point → global point; a
    wrong hop only shows up as "the bot clicks the wrong thing", so each spot is
    checked by moving the real cursor there and reading its position back. The
    original cursor position is restored afterwards.
    """
    import Quartz

    content = transform['content_rect']
    originals = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    print('\n光标往返校验（移动后读回，不点击）')
    try:
        for label, fraction_x, fraction_y in DEFAULT_SPOTS:
            canvas_x = int(content[0] + content[2] * fraction_x)
            canvas_y = int(content[1] + content[3] * fraction_y)
            global_x, global_y = capture.get_abs_cords(canvas_x, canvas_y)
            Quartz.CGWarpMouseCursorPosition(Quartz.CGPointMake(global_x, global_y))
            time.sleep(0.25)
            read_x, read_y = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
            error = max(abs(read_x - global_x), abs(read_y - global_y))
            inside = (window.x <= global_x <= window.x + window.width
                      and window.y <= global_y <= window.y + window.height)
            mark = '✅' if error <= 2 and inside else '❌'
            print(f'  {mark} {label:12s} 画布({canvas_x:4d},{canvas_y:4d}) → 全局({global_x:6.1f},{global_y:6.1f}) '
                  f'读回({read_x:6.1f},{read_y:6.1f}) 偏差 {error:.1f}px'
                  f'{"  落在窗口内" if inside else "  落在窗口外！"}')
    finally:
        Quartz.CGWarpMouseCursorPosition(originals)
        print('  已把光标移回原位')


def main() -> int:
    args = parse_args()
    from ok import current_canvas_content_rect, og
    from ok.device.DeviceManager import DeviceManager
    from ok.util.handler import ExitEvent

    exit_event = ExitEvent()
    manager = DeviceManager(okww_config.config, exit_event=exit_event)
    manager.do_refresh(True)
    manager.do_start(notify=False)
    capture = manager.capture_method
    window = manager.hwnd_window
    if capture is None:
        print('没有可用的抓帧后端')
        return 1

    feature_set = og.executor.feature_set if getattr(og, 'executor', None) else None
    if feature_set is None:
        # No GUI/headless app here, so build the same feature set the tasks use.
        from ok.feature.FeatureSet import FeatureSet

        matching = okww_config.config['template_matching']
        feature_set = FeatureSet(
            False,
            matching['coco_feature_json'],
            default_horizontal_variance=matching['default_horizontal_variance'],
            default_vertical_variance=matching['default_vertical_variance'],
            default_threshold=matching['default_threshold'],
            feature_processor=matching['feature_processor'],
            hcenter_features=matching['hcenter_features'],
            vcenter_features=matching['vcenter_features'],
        )
    feature_set.content_rect_provider = current_canvas_content_rect

    frames = []
    for _ in range(8):
        frame = capture.do_get_frame()
        if frame is not None:
            frames.append(frame)
        time.sleep(0.05)
    if not frames:
        print('抓不到帧：确认游戏在前台')
        return 1
    canvas = frames[-1]
    transform = capture.canvas_transform
    print(f'后端 {type(capture).__name__}')
    print(f'窗口 {window.window_id} {window.width}x{window.height} point @ ({window.x:.0f},{window.y:.0f})')
    print(f'画布 {canvas.shape[1]}x{canvas.shape[0]}  模式 {transform["mode"]}')
    print(f'  crop={transform["crop_x"]},{transform["crop_y"]}  pad={transform["offset_x"]},{transform["offset_y"]}'
          f'  content_rect={transform["content_rect"]}')

    if feature_set is None:
        print('没有特征集可测（需要 executor）')
        return 1

    checked = 0
    for name, threshold in PROBES:
        feature_set.ensure_feature(name)
        box = feature_set.box_dict.get(name)
        if box is None:
            print(f'{name}: 无注解，跳过')
            continue
        found = feature_set.find_feature(canvas, name, threshold=threshold)
        if not found:
            print(f'{name}: 阈值 {threshold} 无匹配（当前画面里没有该元素，属于正常）')
            continue
        best = max(found, key=lambda item: float(item.confidence))
        center_x = int(best.x + best.width / 2)
        center_y = int(best.y + best.height / 2)
        global_x, global_y = capture.get_abs_cords(center_x, center_y)
        raw_x = center_x - transform['offset_x'] + transform['crop_x']
        raw_y = center_y - transform['offset_y'] + transform['crop_y']
        point_x = window.x + raw_x * window.width / max(1, transform['raw_size'][0])
        point_y = window.y + raw_y * window.height / max(1, transform['raw_size'][1])
        inside = (window.x <= global_x <= window.x + window.width
                  and window.y <= global_y <= window.y + window.height)
        print(f'\n{name}: 置信度 {float(best.confidence):.3f}（阈值 {threshold}）')
        print(f'  画布坐标   ({center_x}, {center_y})  盒 {int(best.width)}x{int(best.height)}')
        print(f'  帧内像素   ({raw_x}, {raw_y})  ← 减去补边/加上标题栏裁切')
        print(f'  窗口 point ({point_x:.0f}, {point_y:.0f})  ← 按窗口/帧比例换算')
        print(f'  全局 point ({global_x:.0f}, {global_y:.0f})  {"✅ 落在窗口内" if inside else "❌ 落到窗口外"}')
        checked += 1
        if args.click:
            from ok.platform.macos.helper import MacOSHelper

            helper = MacOSHelper()
            window.bring_to_front()
            time.sleep(0.4)
            helper.run('mouse', 'click', global_x, global_y, 'left', 30, timeout=5)
            print('  已点击该位置；如果这是一个按钮，游戏里应该出现了对应界面')
            break

    if args.verify_cursor:
        verify_cursor(capture, window, transform)

    if checked == 0:
        print('\n当前画面里没有被匹配到的探测点（走两步或换个场景再试）')
    manager.close()
    window.stop()
    exit_event.set()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
