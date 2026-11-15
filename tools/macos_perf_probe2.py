#!/usr/bin/env python3
"""Second probe: CoreML EP speedup for YOLO + template-match cost per resolution."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ok-script"))
sys.path.insert(0, str(ROOT / "ok-ww"))
os.chdir(ROOT / "ok-ww")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402

out: dict = {}

# ---- YOLO with explicit providers -------------------------------------------------
weights = str(ROOT / "ok-ww" / "assets" / "echo_model" / "echo.onnx")
frame = np.random.randint(0, 255, (1080, 1920, 3), dtype=np.uint8)


def bench(providers, label):
    opts = ort.SessionOptions()
    try:
        sess = ort.InferenceSession(weights, sess_options=opts, providers=providers)
    except Exception as exc:
        return {"error": repr(exc)}
    used = sess.get_providers()
    inp = sess.get_inputs()[0].name
    x = cv2.resize(frame, (640, 640))
    x = cv2.cvtColor(x, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    x = np.transpose(x, (2, 0, 1))[None, ...]
    for _ in range(2):
        sess.run(None, {inp: x})
    ts = []
    for _ in range(10):
        t0 = time.perf_counter()
        sess.run(None, {inp: x})
        ts.append(time.perf_counter() - t0)
    return {"providers_used": used, "ms": round(float(np.mean(ts)) * 1000, 1),
            "fps": round(1 / float(np.mean(ts)), 1)}


out["yolo_raw_cpu"] = bench(["CPUExecutionProvider"], "cpu")
out["yolo_raw_coreml"] = bench(["CoreMLExecutionProvider", "CPUExecutionProvider"], "coreml")

# ---- template matching cost ------------------------------------------------------
template = np.random.randint(0, 255, (90, 220, 3), dtype=np.uint8)
for w, h in [(1728, 1117), (1920, 1080), (3456, 2234), (3840, 2160)]:
    big = np.random.randint(0, 255, (h, w, 3), dtype=np.uint8)
    cv2.matchTemplate(big, template, cv2.TM_CCOEFF_NORMED)
    ts = []
    for _ in range(3):
        t0 = time.perf_counter()
        cv2.matchTemplate(big, template, cv2.TM_CCOEFF_NORMED)
        ts.append(time.perf_counter() - t0)
    out[f"matchTemplate_{w}x{h}_ms"] = round(float(np.mean(ts)) * 1000, 1)

# ---- BGRA -> BGR frame conversion cost -------------------------------------------
for w, h in [(1920, 1080), (3456, 2234), (3840, 2160)]:
    raw = np.random.randint(0, 255, (h, w, 4), dtype=np.uint8)
    ts = []
    for _ in range(3):
        t0 = time.perf_counter()
        bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
        ts.append(time.perf_counter() - t0)
    out[f"bgra2bgr_{w}x{h}_ms"] = round(float(np.mean(ts)) * 1000, 1)
    out[f"bgra2bgr_{w}x{h}_mb"] = round(raw.nbytes / 1024 / 1024, 1)

print(json.dumps(out, ensure_ascii=False, indent=2))
