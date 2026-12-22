#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RG660MK TTS 统一配置 —— 唯一参数来源。

所有模块（piperd / local_tts / 预生成脚本 / 播放）必须从这里读取，
禁止各自硬编码语速、采样率、静音参数。

环境变量优先级最高（便于回退与调参）：
  VOICE_TTS_SPEED       语速倍率 1.00~1.35，默认 1.20
  VOICE_TTS_RATE        目标采样率，默认 22050
  VOICE_TTS_SIL         静音阈值（幅度），默认 250
  VOICE_TTS_PAD_HEAD    首部保留 ms，默认 15
  VOICE_TTS_PAD_TAIL    尾部保留 ms，默认 60
  VOICE_TTS_GAP         分句间停顿 ms，默认 200
  VOICE_TTS_GAP_SHORT   短句间停顿 ms，默认 100
  VOICE_TTS_POST        后处理开关，默认 1
"""
import os

SPEED_MIN, SPEED_MAX = 1.00, 1.35


def _f(name, default, lo=None, hi=None):
    try:
        v = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        v = float(default)
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _i(name, default, lo=None, hi=None):
    try:
        v = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        v = int(default)
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


# ---- 唯一配置 ----
SPEED = _f("VOICE_TTS_SPEED", "1.25", SPEED_MIN, SPEED_MAX)
RATE = _i("VOICE_TTS_RATE", "22050", 8000, 48000)

# Piper length_scale 与语速成反比：1.20 倍速 → 1/1.20 = 0.8333
LENGTH_SCALE = round(1.0 / SPEED, 4)

# 静音与停顿
SIL_THRESH = _i("VOICE_TTS_SIL", "250", 50, 5000)
PAD_HEAD_MS = _i("VOICE_TTS_PAD_HEAD", "15", 0, 200)
PAD_TAIL_MS = _i("VOICE_TTS_PAD_TAIL", "60", 0, 300)
GAP_MS = _i("VOICE_TTS_GAP", "200", 0, 500)          # 句间 150-250
GAP_SHORT_MS = _i("VOICE_TTS_GAP_SHORT", "100", 0, 300)  # 短句 80-150

# 开关
POST_ENABLED = os.environ.get("VOICE_TTS_POST", "1") == "1"
RESIDENT_ENABLED = os.environ.get("VOICE_TTS_RESIDENT", "1") == "1"

# 引擎（当前唯一：Piper 常驻）
PIPER_HOME = "/data/ai_cpe/piper"
PIPER_MODEL = os.path.join(PIPER_HOME, "zh_CN-huayan-medium.onnx")
PIPER_BIN = os.path.join(PIPER_HOME, "piper-bin")
ESPEAK_DATA = os.path.join(PIPER_HOME, "espeak-ng-data")
PIPERD_URL = "http://127.0.0.1:18421/tts"

# 目录
MEM_DIR = "/data/ai_cpe/tts_mem"
CLIP_DIR = "/data/ai_cpe/tts_clips"
PROMPT_DIR = "/data/ai_cpe/streaming/prompts"
PHRASE_DIR = "/data/ai_cpe/streaming/phrases"
SUM_DIR = "/data/ai_cpe/streaming/sums"
CACHE_DIR = "/data/ai_cpe/tts_cache"


def summary():
    return {
        "speed": SPEED,
        "length_scale": LENGTH_SCALE,
        "rate": RATE,
        "sil_thresh": SIL_THRESH,
        "pad_head_ms": PAD_HEAD_MS,
        "pad_tail_ms": PAD_TAIL_MS,
        "gap_ms": GAP_MS,
        "gap_short_ms": GAP_SHORT_MS,
        "post": POST_ENABLED,
        "resident": RESIDENT_ENABLED,
        "piper_model": os.path.basename(PIPER_MODEL),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(summary(), ensure_ascii=False, indent=2))
