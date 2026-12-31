#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分析 PCM16 单声道录音的电平，用于麦克风对比。"""
import math
import struct
import sys

path = sys.argv[1]
sr = int(sys.argv[2]) if len(sys.argv) > 2 else 16000

data = open(path, "rb").read()
n = len(data) // 2
pcm = struct.unpack("<%dh" % n, data[:n * 2])

win = int(sr * 0.05)  # 50ms
segs = []
for i in range(0, len(pcm) - win, win):
    c = pcm[i:i + win]
    peak = max(abs(x) for x in c)
    rms = math.sqrt(sum(x * x for x in c) / len(c))
    segs.append((i / sr, peak, rms))

peaks = sorted(s[1] for s in segs)
cnt = len(segs)


def pct(a, p):
    return a[min(len(a) - 1, int(len(a) * p))]


def dbfs(x):
    return 20 * math.log10(max(x, 1) / 32768.0)


print("=" * 60)
print("录音电平分析:", path.split("/")[-1])
print("=" * 60)
print("  时长 %.2fs  段数 %d (每段50ms)" % (n / sr, cnt))
print()
print("  峰值: min=%d  p25=%d  中位=%d  p75=%d  p95=%d  max=%d"
      % (peaks[0], pct(peaks, .25), pct(peaks, .5), pct(peaks, .75), pct(peaks, .95), peaks[-1]))
print("  峰值 dBFS: 中位 %.1f  最大 %.1f" % (dbfs(pct(peaks, .5)), dbfs(peaks[-1])))
print()

# 噪声底 vs 语音：用 p10 作噪声底，p95 作语音峰
noise = pct(peaks, 0.10)
speech = pct(peaks, 0.95)
snr = 20 * math.log10(max(speech, 1) / max(noise, 1))
print("  噪声底(p10) = %d (%.1f dBFS)" % (noise, dbfs(noise)))
print("  语音峰(p95) = %d (%.1f dBFS)" % (speech, dbfs(speech)))
print("  估算 SNR    = %.1f dB" % snr)
print()

active = sum(1 for s in segs if s[1] > max(noise * 3, 800))
print("  有语音段(>噪声底3倍): %d/%d = %.0f%%" % (active, cnt, active / cnt * 100))
print()

# 时间轴
print("  时间轴 (每格50ms, 数字=峰值/1000, . = <1000):")
line = []
for s in segs:
    h = int(s[1] / 1000)
    line.append(str(min(h, 9)) if h else ".")
for i in range(0, len(line), 40):
    print("    " + "".join(line[i:i + 40]))
