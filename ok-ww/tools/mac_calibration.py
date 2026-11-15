#!/usr/bin/env python3
"""Decide the macOS 16:9 canvas mode by measuring template match quality.

The templates in `assets/coco_annotations.json` were authored for a 16:9 game
viewport. A Mac runs the client at the display's own ratio (16:10.3 on a
MacBook), so the capture layer maps the window onto a 16:9 canvas. Which mapping
is correct depends on how the game renders that window:

* it letterboxes (black bars)   -> `crop_bars`
* it fills the whole window     -> `pad_16_9`
* the window already is 16:9    -> `none`

This tool measures that instead of guessing: it feeds one real frame through each
mapping and reports the anchor-feature hit rate and best scores.

Usage:
    # live capture (needs Screen Recording permission + the game running)
    ../.venv/bin/python tools/mac_calibration.py

    # or from an existing screenshot (no permission needed)
    ../.venv/bin/python tools/mac_calibration.py --image /tmp/okww.png
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for candidate in (REPO_ROOT / 'ok-script', APP_DIR):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
os.chdir(APP_DIR)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import config  # noqa: E402

# Anchor features spread across the screen: edges, centre and HUD corners. These
# are all used by short, low-risk flows (login/dialog/menu), so a mapping that
# finds them is trustworthy for the task layer as a whole.
ANCHOR_FEATURES = [
    'login_close',
    'claim_stamina_sign',
    'btn_dialog_close',
    'message_dialog',
    'mouse_forte',
    'e_forte',
    'gray_teleport',
    'skip_dialog_check',
    'revive_confirm_hcenter_vcenter',
    'confirm_btn_hcenter_vcenter',
]


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, help='use this PNG instead of live capture')
    parser.add_argument('--fps', type=int, default=30)
    parser.add_argument('--threshold', type=float, default=0.8)
    parser.add_argument('--seconds', type=float, default=3.0, help='live capture sampling window')
    parser.add_argument('--save-frames', type=Path, help='write each candidate canvas to this folder')
    return parser.parse_args()


def grab_frame(args):
    if args.image:
        frame = cv2.imread(str(args.image.expanduser().resolve()))
        if frame is None:
            raise SystemExit(f'could not read image: {args.image}')
        return frame, 'image'

    import threading

    from ok.device.capture_methods.macos import MacScreenCaptureMethod
    from ok.platform.macos.window import MacWindow

    macos_config = config.config.get('macos') or {}
    window = MacWindow(
        threading.Event(),
        bundle_id=macos_config.get('bundle_id'),
        owner_name=macos_config.get('owner_name'),
        auto_focus=False,
    )
    if not window.exists:
        raise SystemExit('game window not found: start the game, or pass --image <screenshot.png>')

    capture = MacScreenCaptureMethod(
        window,
        threading.Event(),
        fps=args.fps,
        capture_scale=float(macos_config.get('capture_scale', 1.0) or 0.0),
        canvas_mode='none',
    )
    try:
        import time

        frame = None
        deadline = time.time() + 8
        while time.time() < deadline:
            frame = capture.do_get_frame()
            if frame is not None:
                break
            time.sleep(0.2)
        if frame is None:
            raise SystemExit('no frame captured: check the Screen Recording permission')
        return frame, 'live'
    finally:
        capture.close()
        window.stop()


def build_feature_set(width, height):
    from ok.feature.FeatureSet import FeatureSet

    matching = config.config.get('template_matching') or {}
    feature_set = FeatureSet(
        False,
        matching.get('coco_feature_json'),
        default_horizontal_variance=matching.get('default_horizontal_variance', 0.002),
        default_vertical_variance=matching.get('default_vertical_variance', 0.002),
        default_threshold=matching.get('default_threshold', 0.8),
        feature_processor=matching.get('feature_processor'),
        hcenter_features=matching.get('hcenter_features'),
        vcenter_features=matching.get('vcenter_features'),
    )
    feature_set.check_size(np.zeros((height, width, 3), dtype=np.uint8))
    return feature_set


def score_canvas(feature_set, frame, threshold):
    hits = []
    for name in ANCHOR_FEATURES:
        try:
            boxes = feature_set.find_feature(frame, name, threshold=threshold)
        except Exception as error:  # noqa: BLE001 - report per-feature failures
            hits.append((name, None, f'{type(error).__name__}: {error}'))
            continue
        if boxes:
            best = max(float(box.confidence) for box in boxes)
            hits.append((name, best, ''))
        else:
            hits.append((name, None, ''))
    scored = [hit for hit in hits if hit[1] is not None]
    hit_rate = len(scored) / max(1, len(ANCHOR_FEATURES))
    average = float(np.mean([hit[1] for hit in scored])) if scored else 0.0
    return hit_rate, average, hits


def apply_canvas(frame, mode):
    """Reuse the capture backend's mapping so calibration matches runtime."""
    from ok.device.capture_methods.macos import MacScreenCaptureMethod

    capture = MacScreenCaptureMethod.__new__(MacScreenCaptureMethod)
    capture.canvas_mode = mode
    capture._canvas_candidate_size = (0, 0)
    capture._canvas_decision = ''
    capture._canvas_vote = ''
    capture._canvas_vote_streak = 0
    capture._canvas_votes_seen = 0
    capture._content_top_rows = 0
    capture._canvas_transform = {
        'mode': 'none', 'crop_x': 0, 'crop_y': 0, 'offset_x': 0, 'offset_y': 0,
        'raw_size': (frame.shape[1], frame.shape[0]),
        'canvas_size': (frame.shape[1], frame.shape[0]),
    }
    canvas = None
    for _ in range(4):  # a few frames so the auto vote can lock
        canvas = capture._normalize_content_frame(frame)
    return canvas, capture.canvas_transform


def main() -> int:
    args = parse_args()
    raw, source = grab_frame(args)
    print(f'源帧（{source}）: {raw.shape[1]}x{raw.shape[0]} px  宽高比 {raw.shape[1] / raw.shape[0]:.4f}')
    print(f'窗口宽高比 16:9 = 1.7778\n')

    candidates = ['auto', 'none', 'crop_bars', 'pad_16_9']
    if args.save_frames:
        args.save_frames.mkdir(parents=True, exist_ok=True)

    results = []
    for mode in candidates:
        canvas, transform = apply_canvas(raw, mode)
        if args.save_frames:
            cv2.imwrite(str(args.save_frames / f'{mode}.png'), canvas)
        feature_set = build_feature_set(canvas.shape[1], canvas.shape[0])
        hit_rate, average, hits = score_canvas(feature_set, canvas, args.threshold)
        results.append((mode, canvas, transform, hit_rate, average, hits))
        print(f'[{mode:9}] 画布 {canvas.shape[1]}x{canvas.shape[0]} '
              f'({canvas.shape[1] / canvas.shape[0]:.4f})  '
              f'命中率 {hit_rate * 100:5.1f}%  平均分 {average:.3f}  {transform["mode"]}')

    best = max(results, key=lambda item: (item[3], item[4]))
    print('\n各锚点特征明细（命中阈值 %.2f）:' % args.threshold)
    for mode, _, _, hit_rate, _, hits in results:
        detail = ' '.join(
            f'{name}={score:.2f}' if score is not None else f'{name}=✗'
            for name, score, _ in hits
        )
        print(f'  {mode:9}: {detail}')

    mode, canvas, transform, hit_rate, average, _ = best
    print('\n' + '=' * 62)
    print(f'建议: macos.canvas = "{transform["mode"]}"  (候选 {mode})')
    print(f'      命中率 {hit_rate * 100:.1f}%，平均分 {average:.3f}')
    if hit_rate >= 0.7 and average >= args.threshold:
        print('      ✅ 该映射下模板匹配可靠，可以开始跑任务')
    else:
        print('      ⚠️  命中率/平均分偏低：优先把游戏改成 16:9 窗口化（1600x900 或 1920x1080）重测；')
        print('         仍不行说明该分辨率下模板需要重新标定（把本输出发给开发者）')
    print('=' * 62)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
