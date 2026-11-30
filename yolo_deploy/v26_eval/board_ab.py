#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板上真机 A/B：v8@640(生产) vs v26@640(/tmp)，交替测量抵消负载漂移"""
import json, subprocess, time, statistics as st, os

VR = "/data/ai_cpe/demo/bin/vision_runner"
CFG = [
    ("v8@640(生产)", "/data/ai_cpe/demo/ai_models/yolov8n-pose/model.ncnn.param"),
    ("v26@640(/tmp)", "/tmp/yolo_eval/m640v26/model.ncnn.param"),
]
SCENES = "/tmp/yolo_eval/scenes"
FIXED = os.path.join(SCENES, "02_person_upright.jpg")


def call(param, img, conf=0.25, threads=4):
    req = {"version": 1, "operation": "pose", "input": {"path": img},
           "models": {"pose": param},
           "options": {"confidence": conf, "num_threads": threads}}
    t0 = time.perf_counter()
    r = subprocess.run([VR], input=json.dumps(req) + "\n",
                       capture_output=True, text=True, timeout=180)
    wall = (time.perf_counter() - t0) * 1000
    o = json.loads(r.stdout) if r.stdout else {}
    return wall, o


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))]


N = 15
print(f"=== 1) 交替测量 {N} 轮（同一张图），取中位 ===")
data = {t: {"wall": [], "inf": []} for t, _ in CFG}
for _ in range(3):                      # 预热两侧
    for t, p in CFG:
        call(p, FIXED)
for i in range(N):
    for t, p in CFG:
        w, o = call(p, FIXED)
        res = o.get("result", {})
        data[t]["wall"].append(w)
        data[t]["inf"].append(float(res.get("inference_ms", 0) or 0))
    if (i + 1) % 5 == 0:
        print(f"  ...{i+1}/{N}")

print(f"\n{'配置':<16}{'推理中位':>10}{'推理P95':>10}{'端到端中位':>12}{'固定开销':>10}")
summ = {}
for t, _ in CFG:
    im = st.median(data[t]["inf"])
    ip95 = pct(data[t]["inf"], 0.95)
    wm = st.median(data[t]["wall"])
    summ[t] = (im, wm)
    print(f"{t:<16}{im:>10.1f}{ip95:>10.1f}{wm:>12.1f}{wm-im:>10.1f}")

a, b = CFG[0][0], CFG[1][0]
if summ[b][0] > 0 and summ[a][0] > 0:
    print(f"\n加速比：纯推理 {summ[a][0]/summ[b][0]:.2f}×   端到端 {summ[a][1]/summ[b][1]:.2f}×")

print(f"\n=== 2) 10 张场景图（各 1 次）：人数 / 最高置信度 / 推理ms ===")
print(f"{'场景':<26}{'v8@640':<22}{'v26@640':<22}")
names = [f for f in sorted(os.listdir(SCENES)) if f.endswith(".jpg")]
diffs = []
for f in names:
    img = os.path.join(SCENES, f)
    row = []
    for t, p in CFG:
        _, o = call(p, img)
        r = o.get("result", {}) or {}
        ps = r.get("persons", []) or []
        cf = max([d.get("score", 0) for d in ps], default=0)
        row.append((len(ps), cf, float(r.get("inference_ms", 0) or 0)))
    if row[0][0] != row[1][0]:
        diffs.append(f)
    print(f"{f[:25]:<26}{f'{row[0][0]}/{row[0][1]:.3f}/{row[0][2]:.0f}':<22}{f'{row[1][0]}/{row[1][1]:.3f}/{row[1][2]:.0f}':<22}")

print(f"\n人数不一致：{diffs if diffs else '无'}")
print(f"空场景 01_empty：v8={'-'} 见上表")
