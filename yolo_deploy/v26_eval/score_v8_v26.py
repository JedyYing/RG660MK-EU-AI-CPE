#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按用户打分表做 V8 vs V26 dry-run（本地静态图，验证方法可行性）

覆盖：case 1/2/3/4/6/10（其余需视频或道具，标注"待上机"）
评分规则（把主观描述落成可复算的公式，总分 10）：
  检出正确（人数==期望）      4 分
  平均置信度  ≥0.80→3 / ≥0.60→2 / <0.60→1
  关键点可见率 ≥0.80→2 / ≥0.50→1 / <0.50→0
  无多余框（空场景=0 框）     1 分
"""
import os, time, statistics as st
import numpy as np, cv2
from ultralytics import YOLO

SCENES = "/home/jedyying/RG660MK-EU-AI-CPE/yolo_deploy/results/baseline_pc/scenes"
MODELS = {
    "v8": "/home/jedyying/Downloads/yolov8n-pose_ncnn_model",
    "v26": "/home/jedyying/RG660MK-EU-AI-CPE/yolo_deploy/v26_eval/yolo26n-pose_ncnn_model",
}
IMGSZ = 320

# case_id -> (标题, 场景图, 期望人数)
CASES = {
    1: ("单人正面正常，光照充足", "02_person_upright.jpg", 1),
    2: ("半遮挡（仅上半身）", "06_person_occ_bottom.jpg", 1),
    3: ("弱光环境", "08_person_dark.jpg", 1),
    4: ("双人同框", "10_two_persons.jpg", 2),
    6: ("空场景不误检（背景干扰替代）", "01_empty.jpg", 0),
}


def letterbox(img, s=IMGSZ):
    h, w = img.shape[:2]
    r = min(s / w, s / h)
    nw, nh = int(round(w * r)), int(round(h * r))
    out = np.full((s, s, 3), 114, np.uint8)
    out[(s - nh) // 2:(s - nh) // 2 + nh, (s - nw) // 2:(s - nw) // 2 + nw] = cv2.resize(img, (nw, nh))
    return out


def measure(m, img):
    ts = []
    r = None
    for _ in range(3):
        m.predict(img, imgsz=IMGSZ, verbose=False, conf=0.25)
    for _ in range(15):
        t = time.perf_counter()
        r = m.predict(img, imgsz=IMGSZ, verbose=False, conf=0.25)
        ts.append((time.perf_counter() - t) * 1000)
    res = r[0]
    n = 0 if res.boxes is None else len(res.boxes)
    conf = 0.0 if n == 0 else float(res.boxes.conf.mean())
    vis = 0.0
    if n and res.keypoints is not None:
        k = res.keypoints.data.cpu().numpy()
        vis = float((k[0][:, 2] > 0.5).sum()) / k.shape[1]
    return dict(n=n, conf=conf, vis=vis, ms=st.median(ts))


def score(mx, expect):
    s = 4 if mx["n"] == expect else 0
    s += 3 if mx["conf"] >= 0.8 else (2 if mx["conf"] >= 0.6 else 1)
    if expect == 0:
        s += 2 if mx["n"] == 0 else 0
    else:
        s += 2 if mx["vis"] >= 0.8 else (1 if mx["vis"] >= 0.5 else 0)
    s += 1 if (expect == 0 and mx["n"] == 0) else (1 if expect else 0)
    return min(10, s)


def main():
    ms = {k: YOLO(v, task="pose") for k, v in MODELS.items()}
    print(f"{'case':<6}{'场景':<26}{'模型':<6}{'人数':>5}{'期望':>5}{'conf':>7}{'可见率':>8}{'ms':>8}{'得分':>5}")
    tot = {"v8": 0, "v26": 0}
    for cid, (title, f, exp) in CASES.items():
        img = letterbox(cv2.imread(os.path.join(SCENES, f)))
        for tag, m in ms.items():
            mx = measure(m, img)
            sc = score(mx, exp)
            tot[tag] += sc
            print(f"{cid:<6}{title[:25]:<26}{tag:<6}{mx['n']:>5}{exp:>5}{mx['conf']:>7.3f}{mx['vis']:>8.2f}{mx['ms']:>8.1f}{sc:>5}")
    # case 10：稳定性/帧率
    img = letterbox(cv2.imread(os.path.join(SCENES, "02_person_upright.jpg")))
    for tag, m in ms.items():
        for _ in range(10):
            m.predict(img, imgsz=IMGSZ, verbose=False)
        ts = []
        for _ in range(60):
            t = time.perf_counter()
            m.predict(img, imgsz=IMGSZ, verbose=False)
            ts.append((time.perf_counter() - t) * 1000)
        p95 = sorted(ts)[int(len(ts) * 0.95)]
        jitter = p95 - st.median(ts)
        sc = 10 if jitter < 10 else (7 if jitter < 20 else (4 if jitter < 40 else 2))
        tot[tag] += sc
        print(f"{10:<6}{'稳定性/帧率（60 次）':<26}{tag:<6}{'—':>5}{'—':>5}{'—':>7}{'—':>8}{st.median(ts):>8.1f}{sc:>5}  (中位 {st.median(ts):.1f}ms P95 {p95:.1f} jitter {jitter:.1f})")
    print(f"\n=== 已测 6 个 case 合计（满分 60）===")
    for k, v in tot.items():
        print(f"  {k}: {v}/60")
    print("  未测: case 5(远距小目标) 7(人形静物) 8(运动模糊) 9(多类别,需 detect 模型) — 需视频/道具，上机补")


if __name__ == "__main__":
    main()
