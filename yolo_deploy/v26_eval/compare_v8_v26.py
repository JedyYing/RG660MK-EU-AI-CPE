#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""YOLOv8n-pose vs YOLO26n-pose 同批场景图对比（ncnn，320）

指标：
  1) 单帧耗时（含预处理/推理/后处理）
  2) 人数一致性
  3) 关键点平均误差（像素，仅同序号对比）
  4) 坐姿标签一致率（沿用板上 C++ 的几何判据）
"""
import os, sys, time, statistics as st
import numpy as np
import cv2

SCENES = "/home/jedyying/RG660MK-EU-AI-CPE/yolo_deploy/results/baseline_pc/scenes"
M_V8 = "/home/jedyying/Downloads/yolov8n-pose_ncnn_model"
M_V26 = "/home/jedyying/RG660MK-EU-AI-CPE/yolo_deploy/v26_eval/yolo26n-pose_ncnn_model"
IMGSZ = 320

# C++ 侧判据（pose_detector.cpp）
SHOULDER_DEG = 10.0
HEAD_DROP = -0.15
HEAD_FWD = 0.35
TRUNK_DEG = 12.0


def letterbox(img, s=IMGSZ):
    h, w = img.shape[:2]
    r = min(s / w, s / h)
    nw, nh = int(round(w * r)), int(round(h * r))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    out = np.full((s, s, 3), 114, np.uint8)
    dx, dy = (s - nw) // 2, (s - nh) // 2
    out[dy:dy + nh, dx:dx + nw] = resized
    return out, r, dx, dy


def posture(kpts, thr=0.3):
    """kpts: (17,3) x,y,conf（已还原到原图坐标）"""
    try:
        ls, rs = kpts[5], kpts[6]
        lh, rh = kpts[11], kpts[12]
        nose = kpts[0]
        if not all(k[2] > thr for k in (ls, rs, lh, rh, nose)):
            return "unknown"
        import math
        ang = abs(math.degrees(math.atan2(rs[1] - ls[1], rs[0] - ls[0])))
        sw = max(1.0, math.hypot(rs[0] - ls[0], rs[1] - ls[1]))
        smx, smy = (ls[0] + rs[0]) / 2, (ls[1] + rs[1]) / 2
        fwd = (nose[0] - smx) / sw
        drop = (nose[1] - smy) / sw
        tmx, tmy = (lh[0] + rh[0]) / 2, (lh[1] + rh[1]) / 2
        trang = abs(math.degrees(math.atan2(tmx - smx, tmy - smy)))
        bad = []
        if ang > SHOULDER_DEG: bad.append("shoulder")
        if drop > HEAD_DROP: bad.append("head_drop")
        if abs(fwd) > HEAD_FWD: bad.append("head_fwd")
        if trang > TRUNK_DEG: bad.append("trunk")
        return "bad:" + ",".join(bad) if bad else "good"
    except Exception:
        return "error"


def run(model_dir, img_path):
    from ultralytics import YOLO
    m = YOLO(model_dir, task="pose")
    img = cv2.imread(img_path)
    lb, r, dx, dy = letterbox(img)
    t0 = time.perf_counter()
    res = m.predict(lb, imgsz=IMGSZ, verbose=False, conf=0.25)
    dt = (time.perf_counter() - t0) * 1000
    out = []
    for rr in res:
        if rr.keypoints is None:
            continue
        k = rr.keypoints.data.cpu().numpy()          # (n,17,3)
        b = rr.boxes.xyxy.cpu().numpy()
        for i in range(k.shape[0]):
            kk = k[i].copy()
            kk[:, 0] = (kk[:, 0] - dx) / r
            kk[:, 1] = (kk[:, 1] - dy) / r
            out.append((kk, b[i]))
    return dt, out


def main():
    files = sorted(f for f in os.listdir(SCENES) if f.lower().endswith((".jpg", ".png")))
    print(f"场景图 {len(files)} 张，输入 {IMGSZ}\n")
    tot = {"v8": [], "v26": []}
    same_person = 0
    kp_errs = []
    label_same = label_tot = 0
    rows = []

    for f in files:
        p = os.path.join(SCENES, f)
        d8, o8 = run(M_V8, p)
        d26, o26 = run(M_V26, p)
        tot["v8"].append(d8)
        tot["v26"].append(d26)
        n8, n26 = len(o8), len(o26)
        if n8 == n26:
            same_person += 1
        l8 = posture(o8[0][0]) if o8 else "none"
        l26 = posture(o26[0][0]) if o26 else "none"
        if o8 and o26:
            label_tot += 1
            if l8 == l26:
                label_same += 1
            e = float(np.linalg.norm(o8[0][0][:, :2] - o26[0][0][:, :2], axis=1).mean())
            kp_errs.append(e)
        else:
            e = float("nan")
        rows.append((f, n8, n26, d8, d26, l8, l26, e))

    print(f"{'场景':<26}{'人v8':>5}{'人v26':>6}{'v8ms':>8}{'v26ms':>8}  {'v8标签':<22}{'v26标签':<22}{'关键点误差':>10}")
    for f, n8, n26, d8, d26, l8, l26, e in rows:
        print(f"{f[:25]:<26}{n8:>5}{n26:>6}{d8:>8.1f}{d26:>8.1f}  {l8[:21]:<22}{l26[:21]:<22}{e:>10.2f}")

    print("\n=== 汇总 ===")
    for k, v in tot.items():
        print(f"  {k}: 中位 {st.median(v):.1f} ms  (min {min(v):.1f} / max {max(v):.1f})")
    print(f"  人数一致: {same_person}/{len(files)}")
    print(f"  坐姿标签一致: {label_same}/{label_tot}")
    if kp_errs:
        print(f"  关键点平均误差: 中位 {st.median(kp_errs):.2f} px  (max {max(kp_errs):.2f})")


if __name__ == "__main__":
    main()
