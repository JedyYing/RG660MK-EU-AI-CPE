#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""干净基准：模型只加载一次 + 预热 + N 次取中位（排除加载开销）"""
import os, time, statistics as st
import numpy as np, cv2

SCENES = "/home/jedyying/RG660MK-EU-AI-CPE/yolo_deploy/results/baseline_pc/scenes"
MODELS = {
    "v8n-pose": "/home/jedyying/Downloads/yolov8n-pose_ncnn_model",
    "v26n-pose": "/home/jedyying/RG660MK-EU-AI-CPE/yolo_deploy/v26_eval/yolo26n-pose_ncnn_model",
}
IMGSZ, WARM, N = 320, 8, 40


def letterbox(img, s=IMGSZ):
    h, w = img.shape[:2]
    r = min(s / w, s / h)
    nw, nh = int(round(w * r)), int(round(h * r))
    out = np.full((s, s, 3), 114, np.uint8)
    dx, dy = (s - nw) // 2, (s - nh) // 2
    out[dy:dy + nh, dx:dx + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    return out


def bench(name, path, img):
    from ultralytics import YOLO
    t0 = time.perf_counter()
    m = YOLO(path, task="pose")
    load_ms = (time.perf_counter() - t0) * 1000
    for _ in range(WARM):
        m.predict(img, imgsz=IMGSZ, verbose=False, conf=0.25)
    ts = []
    for _ in range(N):
        t = time.perf_counter()
        r = m.predict(img, imgsz=IMGSZ, verbose=False, conf=0.25)
        ts.append((time.perf_counter() - t) * 1000)
    n = len(r[0].boxes) if r and r[0].boxes is not None else 0
    return load_ms, st.median(ts), min(ts), max(ts), n


def main():
    files = ["02_person_upright.jpg", "06_person_occ_bottom.jpg", "10_two_persons.jpg"]
    print(f"预热 {WARM} 次，计时 {N} 次取中位；输入 {IMGSZ}\n")
    print(f"{'场景':<26}{'模型':<11}{'加载ms':>9}{'中位ms':>9}{'min':>8}{'max':>8}{'人数':>5}")
    for f in files:
        img = letterbox(cv2.imread(os.path.join(SCENES, f)))
        for name, path in MODELS.items():
            lm, md, mn, mx, n = bench(name, path, img)
            print(f"{f[:25]:<26}{name:<11}{lm:>9.0f}{md:>9.1f}{mn:>8.1f}{mx:>8.1f}{n:>5}")


if __name__ == "__main__":
    main()
