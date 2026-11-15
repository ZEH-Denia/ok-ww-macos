#!/usr/bin/env python3
"""Replay ok-ww's combat detections on a captured frame, with upstream's arguments.

Generic feature measurements are misleading: several templates are binarised at load
time and only match when the *frame* goes through the same processor, and some are
searched inside a specific box with a target height. This tool calls the same
functions with the same arguments the combat code uses, so it answers the question
that matters: can the combat AI see what it needs on this client?

    ../.venv/bin/python scripts/macos_combat_probe.py --image /tmp/combat.png
    ../.venv/bin/python scripts/macos_combat_probe.py              # capture live
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for _candidate in (REPO_ROOT / 'ok-script', APP_DIR):
    if str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))
os.chdir(APP_DIR)

import config as okww_config  # noqa: E402


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, help='use a saved frame instead of capturing')
    parser.add_argument('--threshold', type=float, default=0.6, help='target-detection threshold')
    parser.add_argument('--live', type=float, default=0.0,
                        help='fight for N seconds with auto combat and probe sampled frames')
    parser.add_argument('--sample-seconds', type=float, default=3.0)
    return parser.parse_args()


CHECKS = (
    ('f_break_full', dict(threshold=0.92)),
    ('f_break', dict(target_height=720)),
    ('boss_break_shield', dict(threshold=0.6)),
    ('boss_break_lock', dict(threshold=0.6)),
    ('has_target', dict(threshold=0.6, box='box_target_enemy_long')),
    ('mouse_forte', dict(threshold=0.6, binarize=True)),
    ('e_forte', dict(threshold=0.6, binarize='220')),
)


def evaluate(feature_set, frame, binarize_for_matching, box_getter):
    """Run every combat check the AI depends on and return name -> best score."""
    results = {}
    for name, options in CHECKS:
        kwargs = {}
        if 'threshold' in options:
            kwargs['threshold'] = options['threshold']
        if 'target_height' in options:
            kwargs['target_height'] = options['target_height']
        if 'box' in options:
            kwargs['box'] = box_getter(options['box'])
        if options.get('binarize') is True:
            kwargs['frame_processor'] = binarize_for_matching
        elif options.get('binarize'):
            cutoff = int(options['binarize'])
            kwargs['frame_processor'] = lambda img, cutoff=cutoff: binarize_for_matching(img, cutoff)
        if name == 'mouse_forte':
            kwargs.setdefault('horizontal_variance', 0.025)
            kwargs.setdefault('vertical_variance', 0.015)
        if name == 'e_forte':
            kwargs.setdefault('horizontal_variance', 0.025)
        try:
            found = feature_set.find_feature(frame, name, **kwargs)
        except Exception:  # noqa: BLE001
            found = None
        results[name] = max((float(item.confidence) for item in found), default=0.0)
    return results


def main() -> int:
    args = parse_args()
    import cv2

    from ok import current_canvas_content_rect, og
    from ok.feature.FeatureSet import FeatureSet
    from src.task.BaseWWTask import binarize_for_matching

    manager = None
    if args.image:
        frame = cv2.imread(str(args.image))
        if frame is None:
            print(f'读不到 {args.image}')
            return 1
        transform = {'mode': 'pad_16_9', 'crop_x': 0, 'crop_y': 64, 'offset_x': 130, 'offset_y': 0,
                     'raw_size': (1728, 1182), 'canvas_size': (frame.shape[1], frame.shape[0]),
                     'content_rect': (130, 0, frame.shape[1] - 260, frame.shape[0])}
    else:
        from ok.device.DeviceManager import DeviceManager
        from ok.util.handler import ExitEvent

        exit_event = ExitEvent()
        manager = DeviceManager(okww_config.config, exit_event=exit_event)
        manager.do_refresh(True)
        manager.do_start(notify=False)
        capture = manager.capture_method
        frame = None
        for _ in range(8):
            frame = capture.do_get_frame()
        if frame is None:
            print('抓不到帧：确认游戏在前台（如果是自己在编辑器里看，请用 --image）')
            return 1
        transform = capture.canvas_transform

    matching = okww_config.config['template_matching']
    feature_set = FeatureSet(
        False, matching['coco_feature_json'],
        default_horizontal_variance=matching['default_horizontal_variance'],
        default_vertical_variance=matching['default_vertical_variance'],
        default_threshold=matching['default_threshold'],
        feature_processor=matching['feature_processor'],
        hcenter_features=matching['hcenter_features'],
        vcenter_features=matching['vcenter_features'],
    )
    og.device_manager = type('D', (), {'capture_method': type('C', (), {'canvas_transform': transform})()})()
    feature_set.content_rect_provider = current_canvas_content_rect
    feature_set.check_size(frame)
    feature_set.process_data(None)

    width, height = frame.shape[1], frame.shape[0]
    print(f'帧 {width}x{height}  画布模式 {transform["mode"]}  content_rect {transform["content_rect"]}\n')

    def report(label, boxes, extra=''):
        if not boxes:
            print(f'  ❌ {label:34s} 无匹配   {extra}')
            return
        best = max(boxes, key=lambda item: float(item.confidence)) if isinstance(boxes, list) else boxes
        print(f'  ✅ {label:34s} {float(best.confidence):.3f} @ ({int(best.x)},{int(best.y)})   {extra}')

    print('战斗关键检测（按上游调用参数重放）：')
    report('f_break_full (0.92)', feature_set.find_feature(frame, 'f_break_full', threshold=0.92))
    search_box = type('B', (), {})()
    from ok.feature.Box import Box

    short = Box(round(width * 0.2), round(height * 0.2), round(width * 0.75), round(height * 0.8), 1, 'f_break_area')
    report('f_break (box+720p)', feature_set.find_feature(frame, 'f_break', box=short, target_height=720))
    report('boss_break_shield', feature_set.find_feature(frame, 'boss_break_shield', threshold=0.6))
    report('boss_break_lock', feature_set.find_feature(frame, 'boss_break_lock', threshold=0.6))

    # has_target() 的链：目标名模板 + 目标框
    for box_name in ('box_target_enemy', 'box_target_enemy_long', 'target_box_long2', 'target_box_short'):
        if box_name not in feature_set.box_dict:
            print(f'  ⚠️  {box_name:34s} 无此框定义')
            continue
        box = feature_set.box_dict[box_name].scale(1.1)
        best = None
        for candidate in ('has_target', 'no_target'):
            if candidate not in feature_set.box_dict:
                continue
            found = feature_set.find_feature(frame, candidate, box=box, threshold=args.threshold)
            for item in found:
                if best is None or float(item.confidence) > float(best.confidence):
                    best = item
        report(f'has_target in {box_name}', [best] if best else None, f'threshold={args.threshold}')

    print('\n共鸣/技能检测（上游的 find_mouse_forte / find_e_forte）：')
    report('mouse_forte (0.6, binarize)',
           feature_set.find_feature(frame, 'mouse_forte', horizontal_variance=0.025, vertical_variance=0.015,
                                    threshold=0.6, frame_processor=binarize_for_matching))
    report('e_forte (0.6, binarize 220)',
           feature_set.find_feature(frame, 'e_forte', horizontal_variance=0.025, threshold=0.6,
                                    frame_processor=lambda img: binarize_for_matching(img, 220)))

    if manager is None:
        return 0

    if args.live > 0:
        live_probe(args, manager, feature_set, binarize_for_matching)

    manager.close()
    manager.hwnd_window.stop()
    return 0


def live_probe(args, manager, feature_set, binarize_for_matching) -> None:
    """Fight for a while and report how each combat check behaves on real frames."""
    import threading
    import time

    from ok import og

    def box_getter(name):
        return feature_set.box_dict[name].scale(1.1)

    print(f'\n实战采样：{args.live:.0f} 秒，每 {args.sample_seconds:.0f} 秒一帧')

    def run():
        from ok import OK

        headless = dict(okww_config.config)
        headless.pop('gui', None)
        headless['use_gui'] = False
        app = OK(headless)
        app.headless_app.start_controller.do_start(None)

    threading.Thread(target=run, name='probe-fight', daemon=True).start()

    samples = []
    deadline = time.time() + args.live
    index = 0
    while time.time() < deadline:
        frame = manager.capture_method.do_get_frame()
        if frame is not None:
            index += 1
            scores = evaluate(feature_set, frame, binarize_for_matching, box_getter)
            samples.append(scores)
            passing = [f'{name}={score:.2f}' for name, score in scores.items() if score >= 0.6]
            print(f'  样本 {index:3d}: 过阈 ' + (', '.join(passing) if passing else '（无）'))
        time.sleep(args.sample_seconds)

    executor = getattr(og, 'executor', None)
    if executor is not None:
        executor.stop()

    if not samples:
        print('没有采到帧')
        return
    print(f'\n{len(samples)} 帧统计（每项：命中率 / 最高分）：')
    for name, _ in CHECKS:
        values = [sample[name] for sample in samples]
        hits = sum(1 for value in values if value >= 0.6)
        print(f'  {name:20s} 过阈 {hits:3d}/{len(values)}  最高 {max(values):.3f}  中位 {sorted(values)[len(values) // 2]:.3f}')


if __name__ == '__main__':
    raise SystemExit(main())
