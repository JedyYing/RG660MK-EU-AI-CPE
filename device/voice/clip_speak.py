#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
片段拼接播报：动态内容用预生成片段拼接，0ms 延迟。

支持：
  时间    「现在是下午三点二十分」→ t_下午 + h_03 + 十分钟 + t_分
  天气    「上海今天多云，18度」  → c_上海今天 + w_多云 + 十八度
  设备数  「当前有六台设备连接」   → c_当前有 + n_6 + c_台设备连接
  下载速度「当前下载速度为每秒五百兆比特」→ c_当前下载速度为每秒 + 五百 + u_兆比特

对外：speak_dynamic(text) -> True/False（False 表示需回退实时合成）
"""
import os
import re
import sys
import wave
import subprocess

sys.path.insert(0, "/data/ai_cpe")

CLIP_DIR = "/data/ai_cpe/tts_clips"
PLAY_DEV = os.environ.get("VOICE_PLAY_DEV", "plughw:CARD=J710,DEV=0")
CN_NUM = "零一二三四五六七八九"


def _load(name):
    p = os.path.join(CLIP_DIR, name + ".wav")
    if not os.path.exists(p):
        return None
    with wave.open(p, "rb") as w:
        if w.getframerate() != 22050 or w.getnchannels() != 1:
            return None
        return w.readframes(w.getnframes())


def _trim(raw, rate=22050, thresh=500, head_ms=0, tail_ms=20):
    """去掉片段首尾静音，保留少量余量防吞字。"""
    import array
    a = array.array("h")
    a.frombytes(raw)
    if not a:
        return raw
    n = len(a)
    st = 0
    for i in range(n):
        if abs(a[i]) > thresh:
            st = max(0, i - int(rate * head_ms / 1000))
            break
    en = n
    for i in range(n - 1, -1, -1):
        if abs(a[i]) > thresh:
            en = min(n, i + int(rate * tail_ms / 1000))
            break
    if en <= st:
        return raw
    return a[st:en].tobytes()


def _num_cn(n):
    """0-999 → 中文读法片段名列表。"""
    n = int(n)
    out = []
    if n == 0:
        return ["n_0"]
    if n < 0:
        out.append("n_负")
        n = -n
    if n >= 100:
        h = n // 100
        out.append("n_%d" % h if h <= 10 else "n_10")
        out.append("n_百")
        n %= 100
    if n >= 10:
        t = n // 10
        if t > 1:
            out.append("n_%d" % t)
        out.append("n_十")
        n %= 10
    if n > 0:
        out.append("n_%d" % n)
    return out


def _time_clips(hour, minute, period):
    """时间 → 片段名列表。"""
    out = []
    pt = {"早上": "t_早上", "上午": "t_上午", "中午": "t_中午",
          "下午": "t_下午", "晚上": "t_晚上", "凌晨": "t_凌晨"}.get(period)
    if not pt:
        return None
    out.append(pt)
    h12 = hour % 12 or 12
    out.append("h_%02d" % h12)
    if minute:
        out += _num_cn(minute)
        out.append("t_分")
    return out


def parse(text):
    """把文本解析成片段名列表；解析不了返回 None。"""
    t = (text or "").strip()

    # 1. 时间
    m = re.fullmatch(r"现在是(早上|上午|中午|下午|晚上|凌晨)([0-9一二三四五六七八九十]{1,3})点(?:([0-9一二三四五六七八九十]{1,3})分)?", t)
    if m:
        h = _cn_to_int(m.group(2)); mi = _cn_to_int(m.group(3) or "0")
        if h is None or mi is None:
            return None
        return _time_clips(h, mi, m.group(1))

    # 2. 设备数
    m = re.fullmatch(r"当前有([一二三四五六七八九十\d]{1,3})台设备(连接|在线)", t)
    if m:
        n = _cn_to_int(m.group(1))
        if n is not None and m.group(2) == "连接":
            return ["c_00"] + _num_cn(n) + ["c_04"]    # 当前有 + N + 台设备连接
        if n is not None:
            return ["c_00"] + _num_cn(n) + ["c_05"]

    # 3. 天气
    m = re.fullmatch(r"(上海)(?:今天|现在)?([^，,]{1,4})，?(-?\d{1,2})度", t)
    if m:
        sky = m.group(2)
        # 找最匹配的天气片段
        for w in ["雷阵雨", "多云", "小雪", "中雨", "大雨", "小雨", "晴", "阴", "雪", "雾", "霾"]:
            if w in sky:
                pre = "c_03" if "现在" in t else "c_02"
                return [pre, "w_" + w] + _num_cn(int(m.group(3))) + ["u_度"]

    return None


def _cn_to_int(s):
    """中文数字（1-99）→ int。"""
    if s.isdigit():
        return int(s)
    s = s.replace("两", "二")
    if s in [CN_NUM[i] for i in range(10)]:
        return CN_NUM.index(s)
    if s == "十":
        return 10
    if "十" in s:
        a, _, b = s.partition("十")
        tens = CN_NUM.index(a) if a and a in CN_NUM else 1
        ones = CN_NUM.index(b) if b and b in CN_NUM else 0
        return tens * 10 + ones
    return None


def speak_dynamic(text):
    """尝试用片段拼接播报。成功返回 True。"""
    names = parse(text)
    if not names:
        return False
    frames = []
    for n in names:
        f = _load(n)
        if f is None:
            return False
        # 裁掉片段首尾静音，避免词间怪异停顿
        frames.append(_trim(f))
    body = b"".join(frames)
    out = "/tmp/clip_join.wav"
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(body)
    try:
        subprocess.run(["aplay", "-q", "-D", PLAY_DEV, out],
                       check=True, timeout=30)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    tests = [
        "现在是下午三点二十分",
        "现在是早上十点",
        "当前有六台设备连接",
        "上海现在多云，18度",
    ]
    for t in tests:
        names = parse(t)
        ok = "✓" if names else "✗ 需回退"
        print("%-22s %s  %s" % (t, ok, names[:8] if names else ""))
