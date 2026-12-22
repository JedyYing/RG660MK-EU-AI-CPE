#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RG660MK 智能音箱播报优化（严格按 FIRST-AUDIO.md + 用户指定三条）

用户指定三条：
  1. 固定语句预生成到内存（唤醒应答、"好的"等）→ 唤醒时 <50ms 出声
  2. 长文本按标点拆句，逐句合成逐句播 → 首句先出声
  3. TTS 进程预热 → 避免首次调用慢

板端约束（实测）：
  - 无 Python sherpa-onnx，只有 sherpa-onnx-offline-tts C 二进制
  - 每次调用 = 新进程 + 模型加载 ≈ 450-500ms 固定开销
  - 音频设备 plughw:2,0（CM564），22050Hz 单声道 PCM16
  - /data 剩 435MB，不装新模型

回退：VOICE_FAST_TTS=0 一键关闭，走原链路
"""
import os, re, sys, json, time, wave, threading, subprocess, hashlib, queue, io, statistics

sys.path.insert(0, "/data/ai_cpe")

# ==================== 配置（可回退） ====================
CFG = {
    "enabled":         os.environ.get("VOICE_FAST_TTS", "1") == "1",
    "chunk_by_punct":  os.environ.get("VOICE_FAST_CHUNK", "1") == "1",
    "max_chunk":       int(os.environ.get("VOICE_FAST_MAXCHUNK", "16")),
    "num_threads":     int(os.environ.get("VOICE_FAST_THREADS", "4")),
    "preload":         os.environ.get("VOICE_FAST_PRELOAD", "1") == "1",
    "warmup":          os.environ.get("VOICE_FAST_WARMUP", "1") == "1",
}
PLAY_DEV   = os.environ.get("VOICE_PLAY_DEV", "plughw:2,0")
CACHE_DIR  = "/data/ai_cpe/tts_cache"
MEM_DIR    = "/data/ai_cpe/tts_mem"
FAST_DIR   = "/data/ai_cpe/tts_mem_fast"   # 快速应答：原速 1.00

# 固定语句（预生成到内存，任务①）
FIXED_PHRASES = [
    "好的", "在的", "收到", "好的，马上", "正在处理",
    "已连接", "已断开", "请稍等", "正在查询", "操作完成",
    "抱歉，没有听清", "请再说一遍", "已为您打开", "已为您关闭",
]

# ==================== 分句器（保护数字/IP/专名） ====================
_ATOM = re.compile(
    r"\d+\.\d+\.\d+\.\d+"
    r"|\d+\.\d+"
    r"|\d+[%‰]"
    r"|\d+\s*[kKmMgGtT][bB]?"
    r"|\d+\s*(?:毫秒|秒钟|分钟|小时|天|月|年|台|个|位|度|米|克|兆|GHz|MHz|Hz)"
    r"|[A-Za-z]+\d+[A-Za-z0-9\-]*"
    r"|\d+[A-Za-z]+"
)


def _safe_cut(text, limit):
    if len(text) <= limit:
        return len(text)
    spans = [(m.start(), m.end()) for m in _ATOM.finditer(text)]
    cut = limit
    while cut > 0:
        if not any(s < cut < e for s, e in spans):
            return cut
        for s, e in spans:
            if s < cut < e:
                cut = s
                break
        else:
            cut -= 1
    return max(1, limit)


def split_sentences(text, max_len=16, min_len=4):
    """按标点切句；数字/IP/单位/专名绝不切断。"""
    text = (text or "").strip()
    if not text:
        return []
    sents = [s.strip() for s in re.split(r"(?<=[。！？!?])", text) if s.strip()]
    out = []
    for sent in sents:
        if len(sent) <= max_len:
            out.append(sent)
            continue
        subs = [s for s in re.split(r"(?<=[，,、])", sent) if s.strip()]
        cur = ""
        for sub in subs:
            if not cur:
                cur = sub
            elif len(cur) + len(sub) <= max_len:
                cur += sub
            else:
                out.append(cur)
                cur = sub
        if cur:
            out.append(cur)
    final = []
    for seg in out:
        while len(seg) > max_len:
            cut = _safe_cut(seg, max_len)
            head, seg = seg[:cut], seg[cut:]
            if head.strip():
                final.append(head.strip())
        if seg.strip():
            final.append(seg.strip())
    merged = []
    for seg in final:
        if merged and len(seg) < min_len and len(merged[-1]) + len(seg) <= max_len * 1.5:
            merged[-1] += seg
        else:
            merged.append(seg)
    return merged or [text]


# ==================== 内存缓存（任务①） ====================
_mem = {}                 # key -> (wav_bytes, dur_s)
_mem_lock = threading.Lock()
PRELOAD_HITS = {"n": 0}   # 预加载命中计数


# 与 voice_assistant.prepare_tts 的 key 算法保持一致，否则缓存永远打不中
_VOICE_TAG = os.environ.get("VOICE_TAG", "zh-CN-XiaoxiaoNeural")


def _key(text):
    return hashlib.sha256((_VOICE_TAG + "\n" + text).encode()).hexdigest()


def load_to_mem(text, search_tts_cache=True):
    """查内存；没有则从磁盘载入（tts_mem 优先，其次 tts_cache）。"""
    k = _key(text)
    with _mem_lock:
        if k in _mem:
            return _mem[k]

    # 优先原速快速应答，再查 1.20 倍速其他，最后磁盘缓存
    dirs = []
    for d in (FAST_DIR, MEM_DIR, CACHE_DIR):
        if os.path.isdir(d):
            dirs.append(d)
    for d in dirs:
        fp = os.path.join(d, k + ".wav")
        if not os.path.exists(fp):
            continue
        try:
            data = open(fp, "rb").read()
            with wave.open(io.BytesIO(data), "rb") as w:
                dur = w.getnframes() / float(w.getframerate())
            with _mem_lock:
                _mem[k] = (data, dur)
            return _mem[k]
        except Exception:
            continue
    return None


def preload_fixed_phrases():
    """任务① + ③：把固定语句读进内存，并把它们预生成（首次要用时不现合成）。"""
    if not CFG["preload"]:
        return 0
    os.makedirs(MEM_DIR, exist_ok=True)
    n_hit = n_gen = 0
    t0 = time.monotonic()
    for t in FIXED_PHRASES:
        if load_to_mem(t, search_tts_cache=False):
            n_hit += 1
            continue
        # tts_mem 里没有 → 生成一次存进 tts_mem
        ok, data, _ = _synth_raw(t)
        if ok and data:
            try:
                open(os.path.join(MEM_DIR, _key(t) + ".wav"), "wb").write(data)
                with _mem_lock:
                    with wave.open(io.BytesIO(data), "rb") as w:
                        _mem[_key(t)] = (data, w.getnframes() / float(w.getframerate()))
                n_gen += 1
            except Exception:
                pass
    PRELOAD_HITS["n"] = n_hit + n_gen
    print("[FAST-TTS] 预加载固定语句: 命中 %d + 新生成 %d / 共 %d 条，耗时 %.1fs"
          % (n_hit, n_gen, len(FIXED_PHRASES), time.monotonic() - t0), flush=True)
    return n_hit + n_gen


# ==================== 播放（内存 → aplay stdin） ====================
def play_wav_bytes(data):
    """从内存直接喂 aplay stdin，不落盘。返回 (ok, 秒)。"""
    t0 = time.monotonic()
    try:
        p = subprocess.run(["aplay", "-D", PLAY_DEV, "-q"],
                           input=data, capture_output=True, timeout=60)
        return p.returncode == 0, time.monotonic() - t0
    except Exception as e:
        print("[FAST-TTS] 播放失败: %s" % e, flush=True)
        return False, 0.0


# ==================== 合成（串行，任务①③） ====================
_synth_lock = threading.Lock()


def _synth_raw(text, timeout=90):
    """底层合成：返回 (ok, wav_bytes, 秒)。不加锁，供内部调用。"""
    import tempfile
    t0 = time.monotonic()
    fd, tmp = tempfile.mkstemp(suffix=".wav", dir="/tmp")
    os.close(fd)
    try:
        from local_tts import synthesize
        ok, err = synthesize(text, tmp, timeout=timeout,
                             num_threads=CFG["num_threads"])
        if not ok:
            print("[FAST-TTS] 合成失败「%s」: %s" % (text[:12], err), flush=True)
            return False, None, time.monotonic() - t0
        data = open(tmp, "rb").read()
        return True, data, time.monotonic() - t0
    except Exception as e:
        print("[FAST-TTS] 合成异常: %s" % e, flush=True)
        return False, None, time.monotonic() - t0
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def synth_to_bytes(text, timeout=90):
    """串行合成（任务①：单个工作线程串行调用）。先查内存缓存。"""
    hit = load_to_mem(text)
    if hit:
        return True, hit[0], 0.0
    with _synth_lock:
        # 二次查（等锁期间可能别人已生成）
        hit = load_to_mem(text)
        if hit:
            return True, hit[0], 0.0
        return _synth_raw(text, timeout)


def warmup():
    """任务③：预热一次并丢弃结果（避免首次调用慢）。"""
    if not CFG["warmup"]:
        return
    t0 = time.monotonic()
    ok, _, _ = _synth_raw("预热")
    print("[FAST-TTS] 预热%s，耗时 %.0fms"
          % ("成功" if ok else "失败", (time.monotonic() - t0) * 1000), flush=True)


# ==================== 播报主逻辑（任务②） ====================
METRICS = {"first": [], "total": [], "chunks": []}


def speak(text, on_first_audio=None):
    """
    播报文本。
    固定语句 → 内存直放（<50ms）
    长文本   → 分句流水线，首句合成完立即播
    """
    if not CFG["enabled"]:
        return False

    t_start = time.monotonic()

    # ---- 固定语句：内存直放（任务①核心） ----
    hit = load_to_mem(text)
    if hit:
        data, dur = hit
        ms = (time.monotonic() - t_start) * 1000
        METRICS["first"].append(ms)
        if on_first_audio:
            try:
                on_first_audio(ms)
            except Exception:
                pass
        ok, play_s = play_wav_bytes(data)
        total = (time.monotonic() - t_start) * 1000
        METRICS["total"].append(total)
        print("[FAST-TTS] 内存命中「%s」首声 %.1fms 播放 %.2fs"
              % (text[:12], ms, play_s), flush=True)
        return ok

    # ---- 长文本：分句流水线（任务②） ----
    chunks = split_sentences(text, CFG["max_chunk"]) if CFG["chunk_by_punct"] else [text]
    if not chunks:
        return False

    q = queue.Queue()
    stop = threading.Event()

    def producer():
        for i, ch in enumerate(chunks):
            if stop.is_set():
                return
            ok, data, synth_s = synth_to_bytes(ch)
            q.put((i, data if ok else None, synth_s))
        q.put((-1, None, 0.0))

    th = threading.Thread(target=producer, daemon=True)
    th.start()

    first_done = False
    ok_any = False
    while True:
        try:
            idx, data, synth_s = q.get(timeout=120)
        except queue.Empty:
            break
        if idx < 0:
            break
        if data is None:
            continue

        if not first_done:
            first_ms = (time.monotonic() - t_start) * 1000
            METRICS["first"].append(first_ms)
            if on_first_audio:
                try:
                    on_first_audio(first_ms)
                except Exception:
                    pass
            print("[FAST-TTS] 首句「%s」出声 %.0fms（合成 %.0fms）"
                  % (chunks[idx][:10], first_ms, synth_s * 1000), flush=True)
            first_done = True

        played, play_s = play_wav_bytes(data)
        ok_any = ok_any or played
        METRICS["chunks"].append({
            "i": idx, "t": chunks[idx][:16],
            "synth_ms": round(synth_s * 1000, 1),
            "play_ms": round(play_s * 1000, 1),
        })

    stop.set()
    total = (time.monotonic() - t_start) * 1000
    METRICS["total"].append(total)
    print("[FAST-TTS] 整段完成 %.0fms（%d 段）" % (total, len(chunks)), flush=True)
    return ok_any


def speak_chunks(chunks):
    """
    分句流水线播放（任务②核心）：
      生产线程：按顺序合成后续句，放进队列
      主线程  ：取一段播一段，播完立即取下一段（已在队列里等着）
    首句合成完就出声，不必等全部合成。
    """
    if not chunks:
        return False

    q = queue.Queue()
    stop = threading.Event()
    t_start = time.monotonic()

    def producer():
        for i, ch in enumerate(chunks):
            if stop.is_set():
                return
            ok, data, synth_s = synth_to_bytes(ch)
            if stop.is_set():
                return
            q.put((i, data if ok else None, synth_s))
        q.put((-1, None, 0.0))

    th = threading.Thread(target=producer, daemon=True)
    th.start()

    first_done = False
    ok_any = False
    while True:
        try:
            idx, data, synth_s = q.get(timeout=120)
        except queue.Empty:
            break
        if idx < 0:
            break
        if data is None:
            continue

        if not first_done:
            first_ms = (time.monotonic() - t_start) * 1000
            METRICS["first"].append(first_ms)
            print("[FAST-TTS] 首句「%s」出声 %.0fms（合成 %.0fms）"
                  % (chunks[idx][:10], first_ms, synth_s * 1000), flush=True)
            first_done = True

        played, play_s = play_wav_bytes(data)
        ok_any = ok_any or played
        METRICS["chunks"].append({
            "i": idx, "t": chunks[idx][:16],
            "synth_ms": round(synth_s * 1000, 1),
            "play_ms": round(play_s * 1000, 1),
        })

    stop.set()
    total = (time.monotonic() - t_start) * 1000
    METRICS["total"].append(total)
    print("[FAST-TTS] 整段完成 %.0fms（%d 段）" % (total, len(chunks)), flush=True)
    return ok_any


def stats():
    def pct(v, p):
        if not v:
            return None
        s = sorted(v)
        return round(s[max(0, min(len(s) - 1, int(len(s) * p) - 1))], 1)
    return {
        "n": len(METRICS["total"]),
        "first_p50": pct(METRICS["first"], 0.50),
        "first_p95": pct(METRICS["first"], 0.95),
        "total_p50": pct(METRICS["total"], 0.50),
        "total_p95": pct(METRICS["total"], 0.95),
    }


if __name__ == "__main__":
    print("=== 配置 ===")
    print(json.dumps(CFG, ensure_ascii=False))
    preload_fixed_phrases()
    warmup()

    print("\n=== 测试固定语句（目标 <50ms）===")
    for t in ["好的", "在的", "收到", "已连接"]:
        t0 = time.monotonic()
        speak(t)
        print("  总耗时 %.1fms\n" % ((time.monotonic() - t0) * 1000))

    print("=== 测试长文本分句 ===")
    for t in [
        "网络已连接，当前有三台设备在线，信号良好，没有发现异常情况。",
        "当前WAN地址是192.168.1.100，延迟12毫秒。",
    ]:
        print("\n文本: %s" % t)
        speak(t)

    print("\n=== 汇总 ===")
    print(json.dumps(stats(), ensure_ascii=False, indent=2))
