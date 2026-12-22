#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""replay_away.py — 把 away_baseline.py 的采集回放进 walking v3，统计无人段误报。

away_baseline.py 的格式与 csi_tap 不同（无 kind/accepted/start_ns），所以单独写适配：
  t_rel = rx_ts_ns - 首帧 rx_ts_ns；全部帧视为 accepted（选链已由 fix_chain=0 完成）。

输出：
  stdout  CSV 逐秒（segment,tick,state,valid,span_db,change,recent）
  stderr  汇总：状态分布、runs 段数、单次最长连续 walking 秒数
"""
import csv, gzip, json, sys
from pathlib import Path

from channel_profile import NS
from walking import Walking


def load(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        first = json.loads(fh.readline())
        frames = [json.loads(line) for line in fh if line.strip()]
    frames = [f for f in frames if "rx_ts_ns" in f]
    t0 = frames[0]["rx_ts_ns"]
    return [((f["rx_ts_ns"] - t0) / NS, f) for f in frames]


def runs(states):
    out, cur = [], 0
    for s in states:
        if s == "walking":
            cur += 1
        elif cur:
            out.append(cur); cur = 0
    if cur:
        out.append(cur)
    return out


def main():
    skip = float(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].replace('.', '').isdigit() else 0.0
    paths = [a for a in sys.argv[1:] if not a.replace('.', '').isdigit()]
    w = csv.DictWriter(sys.stdout, "segment tick state valid span_db change recent".split())
    w.writeheader()
    for p in paths:
        rows = [x for x in load(p) if x[0] >= skip]
        if not rows:
            print(p, "NO DATA", file=sys.stderr)
            continue
        det, i = Walking(), 0
        states, out = [], []
        end = int(rows[-1][0]) + 1
        for tick in range(1, end + 1):
            while i < len(rows) and rows[i][0] < tick:
                t, f = rows[i]
                det.push(dict(f, rx_ts_ns=int(t * NS)))
                i += 1
            snap = det.snapshot(tick * NS)
            rec = dict(segment=Path(p).name.split(".")[0], tick=tick,
                       state=snap["state"], valid=snap.get("valid"),
                       span_db=snap.get("span_db"), change=snap.get("change"),
                       recent=snap.get("recent"))
            out.append(rec); states.append(snap["state"])
        w.writerows(out)
        r = runs(states)
        from collections import Counter
        c = Counter(states)
        total = sum(c.values())
        print("%s frames=%d secs=%d near=%d runs=%d longest=%ds walking_s=%d unknown_s=%d "
              "false_per_hour=%.1f"
              % (Path(p).name, len(rows), total, c["not_walking"], len(r), max(r) if r else 0,
                 c["walking"], c["unknown"], (c["walking"] / total * 3600) if total else 0),
              file=sys.stderr)
        print("%s states=%s" % (Path(p).name,
              "".join({"walking": "W", "unknown": "?", "not_walking": "."}[s] for s in states)),
              file=sys.stderr)


if __name__ == "__main__":
    main()
