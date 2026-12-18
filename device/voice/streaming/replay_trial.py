#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回放 WAV 到 voice_trial worker，验证双 Zipformer 链路。

用法: replay_trial.py <wav> [--json]
worker 协议：逐帧送 512 个 int16，每帧读 1 字符。
  'K' 唤醒命中   'C' 命令完成（紧跟一行 JSON）   '-' 无事件
"""
import json
import struct
import subprocess
import sys
import time
import wave

TRIAL = "/data/ai_cpe/voice_trial_20261218/bin/voice_trial"
LOADER = "/data/ai_cpe/glibc/ld-linux-aarch64.so.1"
LIBS = "/data/ai_cpe/streaming/sherpa_onnx/lib:/data/ai_cpe/glibc"
KWS = "/data/ai_cpe/streaming/model"
ASR = "/data/ai_cpe/voice_trial_20261218/model/zh14m"
KEYWORDS = "/data/ai_cpe/streaming/keywords.txt"

FRAME = 512


def main():
    wav = sys.argv[1]
    args = [
        LOADER, "--library-path", LIBS, TRIAL,
        KWS + "/encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx",
        KWS + "/decoder-epoch-13-avg-2-chunk-16-left-64.onnx",
        KWS + "/joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx",
        KWS + "/tokens.txt",
        KEYWORDS,
        ASR + "/encoder-epoch-99-avg-1.int8.onnx",
        ASR + "/decoder-epoch-99-avg-1.onnx",
        ASR + "/joiner-epoch-99-avg-1.int8.onnx",
        ASR + "/tokens.txt",
    ]

    with wave.open(wav, "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, 16000):
            raise SystemExit("需要单声道 16kHz PCM16")
        n = f.getnframes()
        pcm = f.readframes(n)

    # 末尾补 1 秒静音，排空解码器
    pcm += b"\x00\x00" * 16000
    total_frames = len(pcm) // (FRAME * 2)

    t0 = time.time()
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, bufsize=0)
    # 等 worker 初始化完成（首字符 'R'）
    ready = p.stdout.read(1)
    init_ms = (time.time() - t0) * 1000

    events = []
    wake_at = None
    for i in range(total_frames):
        chunk = pcm[i * FRAME * 2:(i + 1) * FRAME * 2]
        if len(chunk) < FRAME * 2:
            break
        p.stdin.write(chunk)
        p.stdin.flush()
        c = p.stdout.read(1)
        if not c:
            break
        ch = c.decode("utf-8", "ignore")
        ms = int((i + 1) * FRAME * 1000 / 16000)
        if ch == "K":
            wake_at = ms
            events.append({"event": "wake", "at_ms": ms})
        elif ch == "C":
            # 紧跟 2 字节小端长度 + JSON
            hdr = b""
            while len(hdr) < 2:
                b = p.stdout.read(1)
                if not b:
                    break
                hdr += b
            if len(hdr) < 2:
                break
            ln = hdr[0] | (hdr[1] << 8)
            raw = b""
            while len(raw) < ln:
                b = p.stdout.read(1)
                if not b:
                    break
                raw += b
            try:
                info = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                info = {"raw": raw.decode("utf-8", "ignore")}
            info["event"] = "command"
            info["at_ms"] = ms
            if wake_at is not None:
                info["latency_ms"] = ms - wake_at
            events.append(info)
            wake_at = None

    p.stdin.close()
    p.wait(timeout=15)

    elapsed = time.time() - t0
    audio_ms = n * 1000 // 16000
    print(json.dumps({
        "wav": wav.split("/")[-1],
        "audio_ms": audio_ms,
        "init_ms": round(init_ms, 1),
        "elapsed_ms": round(elapsed * 1000, 1),
        "rtf": round(elapsed * 1000 / audio_ms, 4),
        "events": events,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
