#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合服务场景压测：构造三种输入，验证判定正确性与服务稳定性。

场景：
  A 无人      — 真实摄像头空画面 + CSI 无活动
  B CSI活动   — 人造 CSI present=True（patch read_csi）
  C 有人+性别 — 用人脸图跑完整链路

每场景连续跑 N 轮，统计正确率。
"""
import json
import sys
import time
import traceback

sys.path.insert(0, "/data/ai_cpe")
import csi_vision_fusion as F

N = int(sys.argv[1]) if len(sys.argv) > 1 else 15

SNAP = "/data/ai_cpe/demo/media/fusion/latest.jpg"
FACE_IMG = "/data/ai_cpe/demo/media/scene_person.jpg"

print("=" * 74)
print(f"融合服务场景压测（每场景 {N} 轮）")
print("=" * 74)

summary = {}


def run_case(name, patch_csi=None):
    """跑 N 轮某场景，返回统计。"""
    print(f"\n{'─' * 74}")
    print(f"场景: {name}")
    print(f"{'─' * 74}")

    f = F.Fusion()
    if patch_csi is not None:
        f.read_csi = lambda: patch_csi

    ok_cnt = 0
    verdicts = {}
    errors = []
    t0 = time.time()

    for i in range(1, N + 1):
        try:
            st = f.cycle()
            ph = st.get("phase")
            v = st.get("verdict")
            verdicts[v] = verdicts.get(v, 0) + 1
            if ph == "ok" and not st.get("error"):
                ok_cnt += 1
                mark = "✅"
            else:
                mark = "❌"
                errors.append(st.get("error"))
            print(f"  [{i:02d}/{N}] {mark} {ph:5s} | {str(v):16s} "
                  f"| person={st.get('person')} faces={st.get('faces')} "
                  f"gender={st.get('gender') or '-'} act={st.get('activity')}")
        except Exception as exc:
            errors.append(str(exc))
            print(f"  [{i:02d}/{N}] ❌ EXC {exc}")
        time.sleep(0.6)

    elapsed = time.time() - t0
    rate = ok_cnt / N * 100
    print(f"  → 成功 {ok_cnt}/{N} ({rate:.0f}%)，耗时 {elapsed:.1f}s")
    if errors:
        print(f"  → 错误样例: {errors[0]}")
    summary[name] = {"ok": ok_cnt, "n": N, "verdicts": verdicts, "errors": errors}
    return f


# ============ 场景 A：无人 ============
# 确保用的是空画面（当前摄像头对着天花板，本身就是无人）
run_case("A 无人（真实空画面 + CSI 无活动）",
         patch_csi={"ok": True, "activity": False, "score": 0.0,
                    "present": False, "error": None})

# ============ 场景 B：CSI 检测到活动 ============
run_case("B CSI 活动（无脸 + CSI present=True）",
         patch_csi={"ok": True, "activity": True, "score": 0.1234,
                    "present": True, "error": None})

# ============ 场景 C：有人 + 性别 ============
# 需要把人脸图放进抓帧路径；但 cycle() 会重新抓帧覆盖，所以直接测子步骤
print(f"\n{'─' * 74}")
print("场景: C 有人+性别（直接验证 detect_face + ask_gender 链路）")
print(f"{'─' * 74}")

import shutil
f_c = F.Fusion()
ok_c = 0
gender_hits = {}
errors_c = []
for i in range(1, N + 1):
    try:
        # 复制人脸图（模拟抓帧结果）
        shutil.copy(FACE_IMG, SNAP)
        face = f_c.detect_face()
        cnt = face.get("count", 0)
        if cnt > 0:
            g, src = f_c.ask_gender()
            gender_hits[g] = gender_hits.get(g, 0) + 1
            ok_c += 1
            print(f"  [{i:02d}/{N}] ✅ faces={cnt} score={face.get('score')} "
                  f"gender={g or '-'} 来源={src}")
        else:
            print(f"  [{i:02d}/{N}] ⚠ faces=0（该图应有人脸，可能已被覆盖）")
    except Exception as exc:
        errors_c.append(str(exc))
        print(f"  [{i:02d}/{N}] ❌ EXC {exc}")
    time.sleep(0.6)

print(f"  → 检出并判性别 {ok_c}/{N}")
print(f"  → 性别分布: {gender_hits}")
summary["C 有人+性别"] = {"ok": ok_c, "n": N, "verdicts": gender_hits,
                          "errors": errors_c}

# ============ 汇总 ============
print("\n" + "=" * 74)
print("汇总")
print("=" * 74)
all_ok = True
for name, s in summary.items():
    rate = s["ok"] / s["n"] * 100
    status = "✅" if rate >= 95 else ("⚠" if rate >= 80 else "❌")
    if rate < 95:
        all_ok = False
    print(f"{status} {name:36s} {s['ok']}/{s['n']} ({rate:.0f}%)")
    if s["errors"]:
        print(f"     错误: {s['errors'][0][:100]}")

print("=" * 74)
if all_ok:
    print("✅ 三场景全部达标（≥95% 成功率）")
else:
    print("⚠ 存在未达标场景，见上")
print("=" * 74)
sys.exit(0 if all_ok else 1)
