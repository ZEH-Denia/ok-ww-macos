#!/usr/bin/env python3
"""Measure the two CPU-bound halves of the ok-ww echo-farm loop on macOS.

1. ONNX YOLOv8 echo detection (assets/echo_model/echo.onnx)
2. ONNXPaddleOcr (ppocrv5) text recognition on a 1080p CJK UI crop

Run:  ../.venv/bin/python tools/macos_perf_probe.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OK_SCRIPT = ROOT / "ok-script"
OK_WW = ROOT / "ok-ww"
sys.path.insert(0, str(OK_SCRIPT))
sys.path.insert(0, str(OK_WW))
os.chdir(OK_WW)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402

result: dict = {
    "onnxruntime": ort.__version__,
    "providers": ort.get_available_providers(),
    "cpu_count": os.cpu_count(),
}

# ----------------------------------------------------------------- yolo
from src.OnnxYolo8Detect import OnnxYolo8Detect  # noqa: E402

try:
    from ok import og

    og.use_dml = False
except Exception as exc:  # pragma: no cover
    result["og_init_error"] = repr(exc)

weights = str(OK_WW / "assets" / "echo_model" / "echo.onnx")
frame = np.random.randint(0, 255, (1080, 1920, 3), dtype=np.uint8)

start = time.perf_counter()
detector = OnnxYolo8Detect(weights=weights)
result["yolo_load_s"] = round(time.perf_counter() - start, 3)

detector.detect(frame, threshold=0.6)
times = []
for _ in range(10):
    t0 = time.perf_counter()
    detector.detect(frame, threshold=0.6)
    times.append(time.perf_counter() - t0)
result["yolo_1080p_ms"] = round(float(np.mean(times)) * 1000, 1)
result["yolo_1080p_fps"] = round(1.0 / float(np.mean(times)), 1)

# ----------------------------------------------------------------- ocr
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

img = Image.new("RGB", (1920, 1080), (18, 20, 24))
draw = ImageDraw.Draw(img)
font_path = "/System/Library/Fonts/PingFang.ttc"
font = ImageFont.truetype(font_path, 30) if Path(font_path).exists() else ImageFont.load_default()
draw.text((80, 60), "声骸强化 吸收声骸 怒涛级 无音区 · 传送 数据坞", font=font, fill=(235, 235, 235))
draw.text((80, 160), "F 拾取 挑战等级 80", font=font, fill=(230, 200, 120))
draw.text((80, 260), "系统设置 退出游戏 确认", font=font, fill=(200, 200, 200))
ui_frame = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

from onnxocr.onnx_paddleocr import ONNXPaddleOcr  # noqa: E402

start = time.perf_counter()
ocr = ONNXPaddleOcr(use_angle_cls=False, use_npu=False, use_openvino=False)
result["ocr_init_s"] = round(time.perf_counter() - start, 3)

ocr.ocr(ui_frame)
ocr_times = []
for _ in range(5):
    t0 = time.perf_counter()
    out = ocr.ocr(ui_frame)
    ocr_times.append(time.perf_counter() - t0)
result["ocr_1080p_full_ms"] = round(float(np.mean(ocr_times)) * 1000, 1)
texts = []
try:
    for line in (out or []):
        if isinstance(line, (list, tuple)) and len(line) > 1:
            texts.append(line[1][0])
        elif isinstance(line, dict):
            texts.extend(line.get("rec_texts") or [])
except Exception as exc:
    result["ocr_parse_error"] = repr(exc)
result["ocr_sample_text"] = texts

# small crop, the shape most task code uses (0.3 x 0.12 window)
crop = ui_frame[40:220, 60:900]
crop_times = []
for _ in range(10):
    t0 = time.perf_counter()
    ocr.ocr(crop)
    crop_times.append(time.perf_counter() - t0)
result["ocr_crop_860x180_ms"] = round(float(np.mean(crop_times)) * 1000, 1)

print(json.dumps(result, ensure_ascii=False, indent=2))
