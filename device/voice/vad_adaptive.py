#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""增强 VAD（文档 V1.1 · 第 5 页 命令端点）

背景
----
文档推荐 Silero VAD，但本机条件限制：
  · sherpa-onnx 这版不带 VAD 接口
  · aarch64 + OpenWrt 上 onnxruntime 无可用 wheel（实测 pip 无匹配版本）
因此先实现一个「多特征 + 自适应噪声」的 VAD，把 RMS+ZCR 的误判压下去，
同时保留 Silero 接入点（vad_model 一旦可得，替换 detect() 即可）。

与原 vad.py 的差别
----------------
原实现：固定阈值 RMS_ON/RMS_OFF + 过零率，环境一变就误触发。
本实现：
  1. 自适应噪声底：跟踪背景 RMS 的低分位，阈值随环境浮动（文档 3.4 要求）
  2. 双门限滞回：起始门槛高于维持门槛，抑制抖动
  3. 频谱平坦度：区分人声（有共振峰）与风扇/白噪（谱平坦）
  4. 最小语音时长：吃掉键盘、碰撞这类短脉冲

不追求超越 Silero，只求比原实现稳。
"""
from __future__ import annotations

import array
import math

# ---- 参数（文档第 5 页初始标定值）----
FRAME_MS = 30
START_PROB = 0.5          # 起始概率门槛
END_SIL_MS = 500          # 句尾静音
PRE_ROLL_MS = 250         # 回补，保住首字

# ---- 自适应门限 ----
NOISE_TRACK_ALPHA = 0.05  # 噪声底跟踪速度
START_SNR_DB = 9.0        # 起始：高于噪声底 9 dB
HOLD_SNR_DB = 5.0         # 维持：高于噪声底 5 dB
MIN_SPEECH_MS = 120       # 短于此时长不算语音
FLATNESS_MAX = 0.62       # 谱平坦度上限，越低越像人声


def _rms(seg):
    n = len(seg)
    if not n:
        return 0.0
    return math.sqrt(sum(x * x for x in seg) / n)


def _zcr(seg):
    n = len(seg)
    if n < 2:
        return 0.0
    c = 0
    prev = seg[0]
    for x in seg[1:]:
        if (x >= 0) != (prev >= 0):
            c += 1
        prev = x
    return c / float(n)


def _flatness(seg):
    """谱平坦度近似：用一阶差分的能量比代替 FFT（省算力）。
    人声有明显共振峰起伏，差分会更剧烈；白噪接近平滑。
    返回值越接近 1 越平坦（噪声），越小越像语音。"""
    n = len(seg)
    if n < 4:
        return 1.0
    e = sum(x * x for x in seg) / n
    if e <= 0:
        return 1.0
    d = sum((seg[i] - seg[i - 1]) ** 2 for i in range(1, n)) / (n - 1)
    return min(1.0, d / e)


class AdaptiveVAD:
    """流式 VAD：喂 PCM，返回是否处于语音段。"""

    def __init__(self, rate=16000, frame_ms=FRAME_MS):
        self.rate = rate
        self.frame_len = max(1, int(rate * frame_ms / 1000))
        self.noise_rms = 0.0
        self.inited = False
        self._hist = []
        self._speaking = False
        self._sil_ms = 0
        self._speech_ms = 0
        self.last_meta = {}

    def _update_noise(self, rms):
        if not self.inited:
            self.noise_rms = max(1.0, rms)
            self.inited = True
            return
        # 只在「明显安静」的帧上更新噪声底，避免语音把底噪抬高
        if rms < self.noise_rms * 1.6:
            self.noise_rms = (1 - NOISE_TRACK_ALPHA) * self.noise_rms + \
                NOISE_TRACK_ALPHA * rms
        else:
            self.noise_rms = max(1.0, self.noise_rms * 0.9995)

    def detect(self, pcm_bytes):
        """返回 (is_speech, meta)。pcm_bytes 为 16bit LE 单声道。"""
        n = len(pcm_bytes) // 2
        if n == 0:
            return self._speaking, {}
        seg = array.array("h")
        seg.frombytes(pcm_bytes[: n * 2])

        rms = _rms(seg)
        zcr = _zcr(seg)
        flat = _flatness(seg)
        self._update_noise(rms)

        noise = max(1.0, self.noise_rms)
        snr_db = 20 * math.log10(max(rms, 1e-9) / noise)

        start_gate = snr_db >= START_SNR_DB
        hold_gate = snr_db >= HOLD_SNR_DB
        spectral_ok = flat <= FLATNESS_MAX
        # 过零率兜底：人声 zcr 一般在 0.05–0.35，过高是噪声
        zcr_ok = 0.02 <= zcr <= 0.45

        if not self._speaking:
            if start_gate and spectral_ok and zcr_ok:
                self._speech_ms += FRAME_MS
                if self._speech_ms >= MIN_SPEECH_MS:
                    self._speaking = True
                    self._sil_ms = 0
            else:
                self._speech_ms = 0
        else:
            if hold_gate and zcr_ok:
                self._sil_ms = 0
            else:
                self._sil_ms += FRAME_MS
                if self._sil_ms >= END_SIL_MS:
                    self._speaking = False
                    self._speech_ms = 0

        self.last_meta = {
            "rms": int(rms), "noise": int(noise), "snr_db": round(snr_db, 1),
            "zcr": round(zcr, 3), "flat": round(flat, 3),
            "speaking": self._speaking,
        }
        return self._speaking, self.last_meta

    def reset(self):
        self._speaking = False
        self._speech_ms = 0
        self._sil_ms = 0


# ---- 自测 ----
def _selftest():
    import subprocess
    dev = open("/data/ai_cpe/voice_rec_dev").read().strip() \
        if __import__("os").path.exists("/data/ai_cpe/voice_rec_dev") \
        else "plughw:CARD=WEBCAM,DEV=0"
    vad = AdaptiveVAD()
    p = subprocess.Popen(["arecord", "-D", dev, "-f", "S16_LE", "-r", "16000",
                          "-c", "1", "-t", "raw", "-q"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    frame_bytes = vad.frame_len * 2
    print("[vad-selftest] 说话 8 秒，观察 speaking 翻转")
    import time
    t0 = time.time()
    while time.time() - t0 < 8:
        b = p.stdout.read(frame_bytes)
        if not b:
            break
        sp, meta = vad.detect(b)
        if sp:
            print("  SPEECH %s" % meta, flush=True)
    p.kill()
    print("[vad-selftest] done, noise_rms=%.0f" % vad.noise_rms)


if __name__ == "__main__":
    _selftest()
