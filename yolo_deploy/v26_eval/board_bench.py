#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板上实测：v8@640(生产) vs v8@320(/tmp)，只读，不替换任何生产文件

输出两类数：
  wall_ms      = 整个进程（启动 + 加载模型 + 推理 + 输出）
  inference_ms = vision_runner 自报的纯推理段
差值 = 固定开销（进程启动 + ncnn 加载）
"""
import json, subprocess, time, statistics as st, os

VR = "/data/ai_cpe/demo/bin/vision_runner"
CFG = [
    ("v8@640(生产)", "/data/ai_cpe/demo/ai_models/yolov8n-pose/model.ncnn.param"),
    ("v8@320(/tmp)", "/tmp/yolo_eval/m320/model.ncnn.param"),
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
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-200:])
    return wall, json.loads(r.stdout)


def summarize(ts):
    ts = sorted(ts)
    return st.median(ts), ts[0], ts[int(len(ts) * 0.95)]


print("=== 1) 单帧重复（同一张图，20 次，取中位）===")
print(f"{'配置':<16}{'wall中位':>10}{'wall min':>10}{'wall P95':>10}{'推理中位':>10}{'固定开销':>10}")
main_res = {}
for tag, p in CFG:
    walls, infs = [], []
    for _ in range(3):
        call(p, FIXED)
    for _ in range(20):
        w, o = call(p, FIXED)
        walls.append(w)
        infs.append(float(o.get("result", {}).get("inference_ms", 0)))
    wm, wmin, wp95 = summarize(walls)
    im = st.median(infs)
    main_res[tag] = (wm, im, wm - im)
    print(f"{tag:<16}{wm:>10.1f}{wmin:>10.1f}{wp95:>10.1f}{im:>10.1f}{wm-im:>10.1f}")

print("\n=== 2) 10 张场景图：检出与耗时 ===")
print(f"{'场景':<26}{'v8@640 人/conf/推理':<26}{'v8@320 人/conf/推理':<26}")
diff = []
for f in sorted(os.listdir(SCENES)):
    if not f.endswith(".jpg"):
        continue
    img = os.path.join(SCENES, f)
    row = []
    for tag, p in CFG:
        _, o = call(p, img)
        r = o.get("result", {})
        ps = r.get("persons", []) or []
        cf = max([d.get("score", 0) for d in ps], default=0)
        row.append(f"{len(ps)}/{cf:.3f}/{r.get('inference_ms',0):.0f}ms")
    if row[0].split("/")[0] != row[1].split("/")[0]:
        diff.append(f)
    print(f"{f[:25]:<26}{row[0]:<26}{row[1]:<26}")

print(f"\n=== 3) 汇总 ===")
for tag, (wm, im, ov) in main_res.items():
    print(f"  {tag}: 端到端 {wm:.0f} ms = 推理 {im:.0f} + 固定开销 {ov:.0f} ms")
a = main_res["v8@640(生产)"]
b = main_res["v8@320(/tmp)"]
print(f"  加速比: 端到端 {a[0]/b[0]:.2f}×   纯推理 {a[1]/b[1]:.2f}×")
print(f"  人数不一致的场景: {diff if diff else '无'}")
