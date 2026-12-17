#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从现场语音日志抽取真实语料，供第 3 步模型标注/评估。

用法：
  python extract_real.py > real_corpus.jsonl
输出每行：{"text": "...", "current_intent": "...", "ts": "..."}
只抽 route/turn/direct 中有文本的记录，去重。
"""
import json
import os
import re
import sys

LOG = os.environ.get("VOICE_LOG", "/data/ai_cpe/logs/voice.jsonl")
KEEP = {"route", "turn", "direct"}
seen = set()
rows = []
for line in open(LOG, encoding="utf-8", errors="ignore"):
    try:
        d = json.loads(line)
    except Exception:
        continue
    if d.get("kind") not in KEEP:
        continue
    text = (d.get("text") or d.get("asr") or "").strip()
    if not text or len(text) > 120:
        continue
    text = re.sub(r"\s+", "", text)
    if text in seen:
        continue
    seen.add(text)
    rows.append({
        "text": text,
        "current_intent": d.get("intent", ""),
        "ts": d.get("ts", ""),
    })
for r in rows:
    print(json.dumps(r, ensure_ascii=False))
print("COUNT=%d" % len(rows), file=sys.stderr)
