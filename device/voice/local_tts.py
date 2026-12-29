# -*- coding: utf-8 -*-
"""本地 TTS（piper 优先 / sherpa-onnx 兜底）——替代 edge-tts 云端合成。
生成者：hermes 2026-10-24

piper：加载 1.4s + 推理 RTF≈0.76（A55），比 sherpa VITS 快约 4 倍。
"""
import os
import time
import re
import subprocess

LOADER = "/data/ai_cpe/glibc/ld-linux-aarch64.so.1"
LIBP = "/data/ai_cpe/glibc"

# ---- piper ----
PIPER_HOME = os.environ.get("PIPER_HOME", "/data/ai_cpe/piper")
PIPER_BIN = os.path.join(PIPER_HOME, "piper-bin")
PIPER_MODEL = os.environ.get("PIPER_MODEL", os.path.join(PIPER_HOME, "zh_CN-huayan-medium.onnx"))

# ---- sherpa 兜底 ----
BIN = "/data/ai_cpe/sherpa-onnx/bin/sherpa-onnx-offline-tts"

try:
    import tts_post
except Exception:
    tts_post = None

# ---- 统一参数来源（2026-12-29 修复：降级分支语速跳变）----
# 此前 piper 用 VOICE_TTS_LENGTH_SCALE(1.06)、sherpa 用 VOICE_TTS_SPEED(1.00)，
# 降级瞬间语速/音色一起跳；tts_config.py 号称“唯一参数来源”却从未被本模块读取。
# 现在两者都取 tts_config.LENGTH_SCALE，环境变量仍可显式覆盖（保留旧开关语义）。
try:
    import tts_config as _CFG
except Exception:
    _CFG = None
MODEL_DIR = os.environ.get("TTS_MODEL_DIR", "/data/ai_cpe/sherpa-onnx/vits-zh-aishell3")
MODEL = os.path.join(MODEL_DIR, "model.onnx")
TOKENS = os.path.join(MODEL_DIR, "tokens.txt")
LEXICON = os.path.join(MODEL_DIR, "lexicon.txt")
DICT = os.path.join(MODEL_DIR, "dict")

# ---- 统一语速（唯一来源，各模块不得自行设参）----
# 1.20 = 目标语速；VITS 的 length_scale 与速度成反比
TTS_SPEED = float(os.environ.get("VOICE_TTS_SPEED", "1.00"))
TTS_LENGTH_SCALE = round(1.0 / max(0.5, min(2.0, TTS_SPEED)), 4)

if _CFG is not None:
    # tts_config 是唯一来源：SPEED 1.25 -> LENGTH_SCALE 0.80
    TTS_SPEED = _CFG.SPEED
    TTS_LENGTH_SCALE = _CFG.LENGTH_SCALE
# 显式环境变量优先级最高（回退/调参用）
if os.environ.get("VOICE_TTS_SPEED"):
    TTS_SPEED = float(os.environ["VOICE_TTS_SPEED"])
    TTS_LENGTH_SCALE = round(1.0 / max(0.5, min(2.0, TTS_SPEED)), 4)
if os.environ.get("VOICE_TTS_LENGTH_SCALE"):
    TTS_LENGTH_SCALE = float(os.environ["VOICE_TTS_LENGTH_SCALE"])


def length_scale():
    """piper/sherpa 共用的 length_scale —— 降级时语速不再跳变。"""
    return TTS_LENGTH_SCALE


# ---- 百度 TTS（在线，标准中文女声；网络失败自动回落 piper）----
# ---- 小米 MiMo 云端 TTS（2026-12-22）----
MIMO_DIR = "/data/ai_cpe/mimo"
MIMO_CACHE = os.path.join(MIMO_DIR, "cache")
MIMO_KEY_FILE = "/data/ai_cpe/secrets/mimo_api_key"
MIMO_ENABLED = os.environ.get("VOICE_MIMO", "1") == "1"

_mimo_key_cache = {"k": None, "t": 0}


def _mimo_key():
    """读密钥（宿主机文件注入，不写进代码/日志）。"""
    now = time.time()
    if _mimo_key_cache["k"] and now - _mimo_key_cache["t"] < 300:
        return _mimo_key_cache["k"]
    try:
        with open(MIMO_KEY_FILE, encoding="utf-8") as f:
            k = f.read().strip()
    except OSError:
        return ""
    if not k:
        return ""
    _mimo_key_cache["k"] = k
    _mimo_key_cache["t"] = now
    return k


_mimo_text_cache = {"m": None, "t": 0}


def _mimo_lines():
    try:
        import json
        with open(os.path.join(MIMO_DIR, "prompts.json"), encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return None


def _mimo_synth(text, out_path, timeout=30):
    """MiMo 云端合成。成功返回 (True,'')，否则 (False,err)。

    优先命中 45 条预生成缓存（按 prompts.json 反查 id），否则走 stream。
    """
    if not MIMO_ENABLED:
        return False, "mimo disabled"
    key = _mimo_key()
    if not key:
        return False, "no mimo key"
    lines = _mimo_lines()
    if not lines:
        return False, "prompts.json missing"
    # 1) 预生成缓存命中（文本 → id）
    ev_id = None
    for k, v in lines.items():
        if v == text:
            ev_id = k
            break
    if ev_id:
        src = os.path.join(MIMO_CACHE, ev_id + ".wav")
        if os.path.isfile(src) and os.path.getsize(src) > 1000:
            try:
                import shutil
                shutil.copyfile(src, out_path)
                return True, ""
            except OSError as e:
                return False, "cache copy: %s" % e
    # 2) 动态 stream 合成（复用 mimo.py 的请求构造 + 解码）
    try:
        import sys as _sys
        if MIMO_DIR not in _sys.path:
            _sys.path.insert(0, MIMO_DIR)
        import mimo as _mimo
        import http.client
        import base64
        import wave
        conn = http.client.HTTPSConnection("api.xiaomimimo.com", timeout=timeout)
        body = _mimo.request(text)
        conn.request("POST", "/v1/chat/completions",
                     _mimo.json.dumps(body, ensure_ascii=False).encode(),
                     {"Content-Type": "application/json",
                      "Authorization": "Bearer " + key,
                      "Accept": "text/event-stream"})
        with conn.getresponse() as r:
            if r.status != 200:
                err = r.read(200).decode("utf-8", "ignore")
                conn.close()
                return False, "mimo HTTP %d: %s" % (r.status, err[:100])
            chunks = []
            for b in _mimo.decode(r):
                chunks.append(b)
        conn.close()
        pcm = b"".join(chunks)
        if len(pcm) < 100:
            return False, "mimo empty audio"
        with wave.open(out_path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm)
        return True, ""
    except Exception as e:
        return False, "mimo %s: %s" % (type(e).__name__, str(e)[:80])


BAIDU_URL = "https://fanyi.baidu.com/gettts"
MPG123_BIN = os.environ.get("MPG123_BIN", "/data/ai_cpe/mpg123/usr/bin/mpg123")
MPG123_LIB = os.environ.get("MPG123_LIB", "/data/ai_cpe/mpg123/usr/lib")
BAIDU_SPD = os.environ.get("VOICE_BAIDU_SPD", "7")
TTS_ENGINE = os.environ.get("VOICE_TTS_ENGINE", "baidu")
BAIDU_CHUNK = 60


def _baidu_ready():
    return os.path.exists(MPG123_BIN)


def _piper_ready():
    return os.path.exists(PIPER_BIN) and os.path.exists(PIPER_MODEL)


def _sherpa_ready():
    return all(os.path.exists(p) for p in (LOADER, BIN, MODEL, TOKENS))


def available():
    return _piper_ready() or _sherpa_ready()


def engine():
    return "piper" if _piper_ready() else ("sherpa" if _sherpa_ready() else "none")


def _synth_piper(text, out_path, timeout):
    env = dict(os.environ)
    env["ESPEAK_DATA_PATH"] = PIPER_HOME
    env["LD_LIBRARY_PATH"] = PIPER_HOME + ":" + env.get("LD_LIBRARY_PATH", "")
    # 2026-12-29：改走 tts_config 统一样式（原硬编码 1.06 与 sherpa 分支不一致，
    # 降级瞬间语速跳一档）。环境变量 VOICE_TTS_LENGTH_SCALE 仍可覆盖。
    _ls = length_scale()
    cmd = [LOADER, "--library-path", LIBP + ":" + PIPER_HOME, PIPER_BIN,
           "--model", PIPER_MODEL, "--length_scale", str(_ls), "--output_file", out_path]
    r = subprocess.run(cmd, input=text.encode("utf-8"), capture_output=True,
                       timeout=timeout, env=env)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).decode("utf-8", "replace")[-200:]
    if not os.path.exists(out_path) or os.path.getsize(out_path) < 2000:
        return False, "empty audio"
    return True, ""


def _synth_sherpa(text, out_path, timeout, num_threads=4):
    cmd = [LOADER, "--library-path", LIBP, BIN,
           "--vits-model=" + MODEL, "--vits-tokens=" + TOKENS,
           "--vits-lexicon=" + LEXICON,
           "--output-filename=" + out_path,
           "--num-threads=%d" % num_threads,
           "--vits-length-scale=%.4f" % TTS_LENGTH_SCALE,
           text]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).decode("utf-8", "replace")[-200:]
    if not os.path.exists(out_path) or os.path.getsize(out_path) < 2000:
        return False, "empty audio"
    return True, ""




# ---- 长文本分块（piper 在 A55 上合成长句会吃满内存被 OOM 杀掉，2026-10-24 实测 rc=137） ----
MAX_CHUNK = 24


def _chunk_text(text, max_len=MAX_CHUNK):
    """按标点优先切分，单块不超过 max_len 字。"""
    parts = re.split(r"(?<=[，。！？；：、,.!?;:])", text)
    chunks, cur = [], ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        while len(part) > max_len:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(part[:max_len])
            part = part[max_len:]
        if len(cur) + len(part) <= max_len:
            cur += part
        else:
            if cur:
                chunks.append(cur)
            cur = part
    if cur:
        chunks.append(cur)
    return chunks or [text[:max_len]]


def _concat_wavs(paths, out_path):
    """把同参数 wav 顺序拼接（piper 输出参数固定）。"""
    import wave as _w
    with _w.open(paths[0], "rb") as w0:
        params = w0.getparams()
    with _w.open(out_path, "wb") as out:
        out.setparams(params)
        for p in paths:
            with _w.open(p, "rb") as w:
                out.writeframes(w.readframes(w.getnframes()))


def _synth_sherpa_long(text, out_path, timeout, num_threads=4):
    """长文本分块合成后拼接（sherpa 单次合成长句内存峰值高）。

    2026-12-29：timeout 是**整体预算**，不是每块各给一份。旧实现 21 块 × timeout
    最坏可卡 21 倍；调用方（stream_wake 25s / prepare_tts 60s）会直接放弃。
    每块按剩余预算动态分配，预算耗尽立刻失败并交代是哪块。
    """
    import time as _t
    deadline = _t.monotonic() + max(1.0, float(timeout))
    chunks = _chunk_text(text)
    tmp = []
    try:
        for i, c in enumerate(chunks):
            left = deadline - _t.monotonic()
            if left <= 0.5:
                return False, "budget exhausted at chunk%d/%d (%.0fs)" % (
                    i, len(chunks), float(timeout))
            part = "%s.part%d.wav" % (out_path, i)
            ok, err = _synth_sherpa(c, part, left, num_threads=num_threads)
            if not ok:
                if "timeout" in str(err).lower():
                    return False, "chunk%d timeout (budget %.0fs, %d/%d done)" % (
                        i, float(timeout), i, len(chunks))
                return False, "chunk%d %s" % (i, str(err)[-120:])
            tmp.append(part)
        _concat_wavs(tmp, out_path)
        return True, ""
    except subprocess.TimeoutExpired:
        # 单块 subprocess 超时：按预算语义给一句能看懂的交代，别把整条 cmdline 带给调用方
        return False, "sherpa timeout (budget %.0fs, at chunk%d/%d)" % (
            float(timeout), min(len(tmp), len(chunks) - 1), len(chunks))
    except Exception as e:
        return False, "long %s: %s" % (type(e).__name__, str(e)[:80])
    finally:
        for t in tmp:
            try:
                os.unlink(t)
            except OSError:
                pass


def _synth_piper_long(text, out_path, timeout):
    chunks = _chunk_text(text)
    tmp = []
    try:
        for i, c in enumerate(chunks):
            part = "%s.part%d.wav" % (out_path, i)
            ok, err = _synth_piper(c, part, timeout)
            if not ok:
                return False, "chunk%d %s" % (i, err)
            tmp.append(part)
        _concat_wavs(tmp, out_path)
        return True, ""
    finally:
        for t in tmp:
            try:
                os.unlink(t)
            except OSError:
                pass


def _synth_baidu_one(text, out_path, timeout):
    """百度 TTS：GET 拿 MP3，mpg123 转 WAV。返回 (ok, err)。"""
    import urllib.parse
    import urllib.request
    import tempfile
    qs = urllib.parse.urlencode({"lan": "zh", "text": text, "spd": BAIDU_SPD, "source": "web"})
    with urllib.request.urlopen(BAIDU_URL + "?" + qs, timeout=min(6, timeout)) as r:
        data = r.read()
    if len(data) < 1500 or data[:1] == b"{":
        return False, "bad response %d bytes" % len(data)
    fd, tmp_mp3 = tempfile.mkstemp(suffix=".mp3", dir="/tmp")
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = MPG123_LIB + ":" + env.get("LD_LIBRARY_PATH", "")
    try:
        r2 = subprocess.run([MPG123_BIN, "-q", "-w", out_path, tmp_mp3],
                            capture_output=True, timeout=10, env=env)
    finally:
        try:
            os.unlink(tmp_mp3)
        except OSError:
            pass
    if r2.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 2000:
        return False, "mpg123 rc=%d %s" % (r2.returncode, (r2.stderr or b"")[-120:])
    return True, ""


def _synth_baidu_long(text, out_path, timeout):
    chunks = _chunk_text(text, BAIDU_CHUNK)
    tmp = []
    try:
        for i, c in enumerate(chunks):
            part = "%s.bt%d.wav" % (out_path, i)
            ok, err = _synth_baidu_one(c, part, timeout)
            if not ok:
                return False, "chunk%d %s" % (i, err)
            tmp.append(part)
        _concat_wavs(tmp, out_path)
        return True, ""
    finally:
        for t in tmp:
            try:
                os.unlink(t)
            except OSError:
                pass


PIPERD_URL = os.environ.get("PIPERD_URL", "http://127.0.0.1:18421/tts")
RESIDENT = os.environ.get("VOICE_TTS_RESIDENT", "1") == "1"


def _piperd_health(timeout=2.0):
    """返回 True 表示 piperd HTTP 服务活着且 piper 子进程 alive。"""
    try:
        import json as _j
        import urllib.request as _u
        with _u.urlopen("http://127.0.0.1:18421/health", timeout=timeout) as r:
            d = _j.loads(r.read())
        return bool(d.get("ok")) and bool(d.get("alive"))
    except Exception:
        return False


def _piperd_ensure(timeout=25.0):
    """2026-12-29：piperd 改为「按需启动」。

    TTS 首选是 mimo（云），piper 只是兜底；此前 piperd 被 cron 看护常驻，
    白占 88MB RSS（整机可用仅 ~220MB / 无 swap，持续 lowmem）。
    现在：只有走到 piper 这条兜底路径时，才在这里把 piperd 拉起来。
    """
    if _piperd_health():
        return True
    for _ in range(int(timeout)):
        # 用 start_new_session 脱离父进程，父死子不死
        try:
            subprocess.Popen(["/data/hermes/venv/bin/python", "/data/ai_cpe/piperd.py"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd="/data/ai_cpe", start_new_session=True)
            break
        except Exception:
            time.sleep(1)
    for _ in range(int(timeout)):
        time.sleep(1)
        if _piperd_health():
            return True
    return False


def _synth_resident(text, out_path, timeout=60):
    """走 piperd 常驻服务。返回 (ok, err)。

    2026-12-29：piperd 不再常驻保活，第一次走到这里时按需拉起。
    """
    if not RESIDENT:
        return False, "resident disabled"
    if not _piperd_health():
        if not _piperd_ensure():
            return False, "resident 按需启动失败"
    try:
        import json as _j
        import urllib.request as _u
        body = _j.dumps({"text": text, "out": out_path}).encode()
        req = _u.Request(PIPERD_URL, data=body,
                         headers={"Content-Type": "application/json"})
        with _u.urlopen(req, timeout=timeout) as r:
            d = _j.loads(r.read())
        if d.get("ok") and os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            return True, ""
        return False, "resident empty"
    except Exception as e:
        return False, "resident %s" % type(e).__name__


def synthesize(text, out_path, timeout=90, num_threads=4):
    """
    统一 TTS 入口。

    引擎优先级：
      1. piperd 常驻服务（模型常驻，1.5-3s，22050Hz）  ← 首选
      2. sherpa-onnx 命令行（每次加载，~9s）            ← 兜底

    后处理：去首尾静音 + 采样率统一到 22050Hz（语速已在引擎侧设定）
    """
    text = (text or "").strip()
    if not text:
        return False, "empty text"
    try:
        os.unlink(out_path)
    except OSError:
        pass

    last = "no engine"

    # ---- 引擎开关（2026-12-29 真正接线）----
    # 历史 bug：TTS_ENGINE 读 VOICE_TTS_ENGINE，但 synthesize() 从不看它，
    # stream_wake.run() 里 `local_tts.TTS_ENGINE = "piper"` 是空操作。
    # 现在它真正决定“允不允许用这个引擎”，默认 baidu 语义保持兼容（不影响生产）。
    _eng = (TTS_ENGINE or "baidu").strip().lower()
    _allow_piper = _eng in ("piper", "baidu", "auto")
    _allow_sherpa = _eng in ("sherpa", "piper", "baidu", "auto")

    # ---- 0. 小米 MiMo 云端优先（2026-12-22）----
    if MIMO_ENABLED and _eng != "local":
        _ok, _err = _mimo_synth(text, out_path, timeout=min(timeout, 30))
        if _ok:
            if tts_post is not None:
                try:
                    tts_post.postprocess(out_path)
                except Exception:
                    pass
            return True, ""
        last = "mimo: " + _err

    # ---- 1. piperd 常驻 ----
    ok_r, err_r = (False, "engine %s: piper disabled" % _eng) if not _allow_piper else \
        _synth_resident(text, out_path, timeout=min(timeout, 60))
    if ok_r:
        if tts_post is not None:
            try:
                tts_post.postprocess(out_path)
            except Exception:
                pass
        return True, ""
    last = err_r

    # ---- 2. sherpa 兜底 ----
    if not _allow_sherpa:
        return False, last + " / sherpa disabled by engine=%s" % _eng
    if not _sherpa_ready():
        return False, last + " / sherpa unavailable"

    if len(text) > MAX_CHUNK:
        ok, last = _synth_sherpa_long(text, out_path, timeout, num_threads)
    else:
        try:
            ok, last = _synth_sherpa(text, out_path, timeout,
                                     num_threads=num_threads)
        except subprocess.TimeoutExpired:
            return False, "sherpa timeout"
        except Exception as e:
            return False, "sherpa %s: %s" % (type(e).__name__, str(e)[:100])
    if not ok:
        return False, "sherpa " + str(last)

    if tts_post is not None:
        try:
            tts_post.postprocess(out_path)
        except Exception:
            pass
    return True, ""


