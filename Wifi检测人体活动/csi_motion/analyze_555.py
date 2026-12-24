#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分析 5-5-5 验证数据：按时间戳切 A(走)/B(坐)/C(空房)，每段砍头尾 30s。

A: t0+0   ~ t0+300  (行走)
B: t0+300 ~ t0+600  (坐下)
C: t0+600 ~ t0+900  (离开/空房)
每段头尾各去 30s → 有效 240s
"""
import json
from collections import Counter

T0 = 1798074630.4488297   # 2026-12-24 09:10:30 板端时间戳
F = "/data/ai_cpe/csi_data/verify_555_20261224_091030.jsonl"
TRIM = 30.0   # 每段头尾砍掉 30 秒

rows = []
for line in open(F, encoding="utf-8"):
    line = line.strip()
    if not line:
        continue
    try:
        d = json.loads(line)
        if "t" in d and "err" not in d:
            rows.append(d)
    except json.JSONDecodeError:
        pass

print("总有效行数:", len(rows), "| t 范围: %.1f ~ %.1f" % (rows[0]["t"], rows[-1]["t"]))

SEGS = [("A 走动", 0, 300), ("B 坐下", 300, 600), ("C 空房", 600, 900)]

for name, a, b in SEGS:
    seg = [r for r in rows if a + TRIM <= r["t"] < b - TRIM]
    tot = len(seg)
    st = Counter(r.get("csi_state") for r in seg)
    vd = Counter(r.get("verdict") for r in seg)
    motion = st.get("motion", 0)
    unknown = st.get("unknown", 0)
    quiet = st.get("quiet", 0)
    print()
    print("=== %s  [%.0f~%.0f 秒，有效 %d 秒] ===" % (name, a, b, tot))
    print("  csi_state:", dict(st))
    print("  verdict:  ", dict(vd))
    if tot:
        print("  motion %d (%.1f%%) | quiet %d | unknown %d (%.1f%%)" % (
            motion, motion * 100.0 / tot, quiet, unknown, unknown * 100.0 / tot))
        valid_n = tot - unknown
        if valid_n > 0:
            print("  → 有效秒内 motion 占比: %.1f%% (%d/%d)" % (
                motion * 100.0 / valid_n, motion, valid_n))
