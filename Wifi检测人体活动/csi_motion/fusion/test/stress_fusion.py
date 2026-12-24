#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CSI+摄像头融合服务压测：连续 N 轮采样，验证稳定性与判定正确性。"""
import json
import sys
import time
import urllib.request

URL = "http://127.0.0.1:8097/fusion"
N = int(sys.argv[1]) if len(sys.argv) > 1 else 30
INTERVAL = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0

results = []
errors = []
t0 = time.time()

for i in range(1, N + 1):
    try:
        with urllib.request.urlopen(URL, timeout=15) as r:
            d = json.loads(r.read().decode())
    except Exception as exc:
        errors.append(f"#{i} 请求失败: {exc}")
        print(f"[{i:02d}/{N}] FETCH-FAIL {exc}")
        time.sleep(INTERVAL)
        continue

    results.append(d)
    ph = d.get("phase")
    v = d.get("verdict")
    faces = d.get("faces")
    gender = d.get("gender")
    act = d.get("activity")
    score = d.get("csi_score")
    err = d.get("error")

    flag = ""
    if ph != "ok":
        flag = " ⚠PHASE"
    if err:
        flag += " ⚠ERR"

    print(f"[{i:02d}/{N}] {ph:4s} | {v:14s} | faces={faces} gender={gender or '-'} "
          f"act={act} csi={score} {flag}")
    if err:
        errors.append(f"#{i} error: {err}")
    time.sleep(INTERVAL)

elapsed = time.time() - t0

# ---------- 统计 ----------
print()
print("=" * 70)
print(f"压测完成：{len(results)}/{N} 轮成功，耗时 {elapsed:.1f}s")
print("=" * 70)

if not results:
    print("❌ 全部失败")
    sys.exit(1)

phases = {}
verdicts = {}
for d in results:
    phases[d.get("phase")] = phases.get(d.get("phase"), 0) + 1
    verdicts[d.get("verdict")] = verdicts.get(d.get("verdict"), 0) + 1

print("\nphase 分布:")
for k, v in sorted(phases.items(), key=lambda x: -x[1]):
    print(f"  {k:10s}: {v}")

print("\nverdict 分布:")
for k, v in sorted(verdicts.items(), key=lambda x: -x[1]):
    print(f"  {str(k):20s}: {v}")

# ---------- 一致性检查 ----------
print("\n" + "=" * 70)
print("逻辑一致性断言")
print("=" * 70)

fails = []

# 1. 每轮都必须 phase=ok
bad_phase = [d for d in results if d.get("phase") != "ok"]
if bad_phase:
    fails.append(f"phase 非 ok: {len(bad_phase)} 轮")
    print(f"❌ phase 非 ok: {len(bad_phase)} 轮")
else:
    print("✅ 所有轮次 phase=ok")

# 2. 有 error 字段即为异常
with_err = [d for d in results if d.get("error")]
if with_err:
    fails.append(f"有 error 字段: {len(with_err)} 轮")
    print(f"❌ 有 error: {len(with_err)} 轮 —— 样例: {with_err[0].get('error')}")
else:
    print("✅ 所有轮次无 error")

# 3. verdict 必须是三个合法值之一
LEGAL = {"有人", "检测到活动（CSI）", "无人"}
bad_v = [d for d in results if d.get("verdict") not in LEGAL]
if bad_v:
    fails.append(f"非法 verdict: {len(bad_v)} 轮")
    print(f"❌ 非法 verdict: {sorted({d.get('verdict') for d in bad_v})}")
else:
    print(f"✅ verdict 全部合法: {sorted(verdicts.keys())}")

# 4. 判定逻辑自洽：CSI 不应冒充"有人"
fake_person = [d for d in results
               if d.get("verdict") == "有人" and not d.get("person")]
if fake_person:
    fails.append(f"CSI 冒充有人: {len(fake_person)} 轮")
    print(f"❌ CSI 冒充『有人』: {len(fake_person)} 轮")
else:
    print("✅ CSI 未冒充『有人』")

# 5. person=True 时必须有 faces>0
inconsistent = [d for d in results
                if d.get("person") and (d.get("faces") or 0) <= 0]
if inconsistent:
    fails.append(f"person/faces 矛盾: {len(inconsistent)} 轮")
    print(f"❌ person=True 但 faces<=0: {len(inconsistent)} 轮")
else:
    print("✅ person 与 faces 一致")

# 6. 无脸时不应有性别判定（避免 VLM 瞎猜）
ghost_gender = [d for d in results
                if d.get("gender") in ("男性", "女性") and not d.get("person")]
if ghost_gender:
    fails.append(f"无脸却有性别: {len(ghost_gender)} 轮")
    print(f"❌ 无脸却判出性别: {len(ghost_gender)} 轮")
else:
    print("✅ 无脸时不判性别")

# 7. CSI 字段完整性
no_csi = [d for d in results if d.get("csi_score") is None]
if no_csi:
    fails.append(f"csi_score 缺失: {len(no_csi)} 轮")
    print(f"❌ csi_score 缺失: {len(no_csi)} 轮")
else:
    print("✅ csi_score 每轮都有值")

# 8. verdict 稳定性（当前场景应稳定）
if len(verdicts) == 1:
    print(f"✅ verdict 完全稳定（{list(verdicts.keys())[0]} × {len(results)}）")
else:
    print(f"⚠ verdict 有变化（可能镜头前有人走过）: {verdicts}")

print("\n" + "=" * 70)
if fails:
    print(f"❌ 失败 {len(fails)} 项:")
    for f in fails:
        print(f"   - {f}")
    print("=" * 70)
    sys.exit(1)
else:
    print("✅ 全部断言通过")
    print("=" * 70)
    sys.exit(0)
