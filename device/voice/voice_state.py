#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智能音箱状态机 —— 供看板读取（/api/voice_state）

状态只有 6 种（用户指定）：
  sleep     休眠
  awake     已唤醒
  listening 待讲话
  asr       识别中
  thinking  思考中
  speaking  播报中

写文件 /data/ai_cpe/voice_state.json，原子替换，看板轮询。
失败不抛异常（绝不影响语音主流程）。
"""
import os, time, json, tempfile

STATE_FILE = os.environ.get("VOICE_STATE_FILE", "/data/ai_cpe/voice_state.json")

LABELS = {
    "sleep":     "待唤醒",
    "awake":     "已唤醒",
    "listening": "待讲话",
    "asr":       "识别中",
    "thinking":  "思考中",
    "speaking":  "播报中",
}

_last = {"state": None, "ts": 0.0}


def set_state(state, detail=""):
    """写状态。同状态 300ms 内不重复写盘，避免频繁 IO。"""
    if state not in LABELS:
        return
    now = time.monotonic()
    if state == _last["state"] and (now - _last["ts"]) < 0.3:
        return
    _last["state"] = state
    _last["ts"] = now
    rec = {
        "state": state,
        "label": LABELS[state],
        "detail": (detail or "")[:80],
        "ts": time.time(),
        "ts_text": time.strftime("%H:%M:%S"),
        "pid": os.getpid(),
    }
    try:
        d = os.path.dirname(STATE_FILE) or "."
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass


def read_state():
    """看板侧调用：读当前状态。文件不存在或过期(>120s)按休眠处理。"""
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            rec = json.load(f)
        if time.time() - rec.get("ts", 0) > 120:
            rec["state"] = "sleep"
            rec["label"] = LABELS["sleep"]
            rec["detail"] = "状态过期（语音服务可能未运行）"
        return rec
    except Exception:
        return {
            "state": "sleep", "label": LABELS["sleep"],
            "detail": "语音服务未运行", "ts": 0, "ts_text": "--:--:--",
        }
