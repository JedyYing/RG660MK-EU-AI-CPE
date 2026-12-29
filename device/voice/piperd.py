#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Piper 常驻 TTS 服务（piperd）

原理：piper-bin --json-input 支持 stdin 持续接收，模型只加载一次。
     本服务用 HTTP 暴露，端口 18421。

时间线：
  启动   → 加载模型 2.3s（一次性）
  请求   → 写 JSON 到 stdin，等 WAV 文件出现 → 返回路径

对比：
  旧方式  每次 subprocess 起进程 + 加载 → 8-9s
  常驻    模型已在内存 → 1.5-2.5s
"""
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sys as _sys
_sys.path.insert(0, "/data/ai_cpe")
try:
    import tts_config as CFG
except Exception:
    CFG = None

PIPER_HOME = "/data/ai_cpe/piper"
LOADER = "/data/ai_cpe/glibc/ld-linux-aarch64.so.1"
MODEL = os.path.join(PIPER_HOME, "zh_CN-huayan-medium.onnx")
ESPEAK = os.path.join(PIPER_HOME, "espeak-ng-data")

PORT = int(os.environ.get("PIPERD_PORT", "18421"))
# 统一配置：语速/静音全部来自 tts_config
if CFG:
    SPEED = CFG.SPEED
    LENGTH_SCALE = CFG.LENGTH_SCALE
    GAP_SEC = "%.3f" % (CFG.GAP_SHORT_MS / 1000.0)
else:
    SPEED = 1.20
    LENGTH_SCALE = 0.8333
    GAP_SEC = "0.100"
TMP_DIR = "/tmp/piperd"

# 2026-12-29：piperd 改为「按需启动 + 空闲自杀」。
# 之前被 cron 看护常驻，白占 ~88MB RSS（整机可用仅 ~220MB、无 swap，持续 lowmem）。
# 现在：只有 mimo 失败走到 piper 兜底时，local_tts 才把它拉起来；
# 空闲 IDLE_EXIT_S 秒没请求，自己退出，把内存还回去。
IDLE_EXIT_S = int(os.environ.get("PIPERD_IDLE_EXIT_S", "600"))
_LAST_USE = time.time()


class PiperResident:
    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()
        self.ready = False
        self.load_s = 0.0
        self.seq = 0

    def start(self):
        os.makedirs(TMP_DIR, exist_ok=True)
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = PIPER_HOME
        env["ESPEAK_DATA_PATH"] = PIPER_HOME

        cmd = [LOADER, "--library-path", "/data/ai_cpe/glibc:" + PIPER_HOME,
               os.path.join(PIPER_HOME, "piper-bin"),
               "--model", MODEL,
               "--espeak_data", ESPEAK,
               "--json-input",
               "--length_scale", "%.4f" % LENGTH_SCALE,
               "--sentence_silence", GAP_SEC,
               "--quiet"]

        t0 = time.monotonic()
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, env=env, text=True, bufsize=1)

        # 发一句空请求探测就绪（piper 启动后立刻可读 stdin，但模型加载在首句）
        probe = os.path.join(TMP_DIR, "_probe.wav")
        try:
            os.remove(probe)
        except OSError:
            pass
        self.proc.stdin.write('{"text":"预","output_file":"%s"}\n' % probe)
        self.proc.stdin.flush()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if os.path.exists(probe) and os.path.getsize(probe) > 1000:
                break
            time.sleep(0.05)
        self.load_s = time.monotonic() - t0
        self.ready = os.path.exists(probe)
        try:
            os.remove(probe)
        except OSError:
            pass
        return self.ready, self.load_s

    def restart(self):
        """自愈：杀掉僵死的 piper 子进程并重新 start()。返回 (ok, load_s)。

        2026-12-29 新增。原来子进程死了没人管，HTTP 层只能如实回 500，
        调用方(local_tts)再往下兜到很慢的 sherpa。这里就地拉起来。
        """
        try:
            self.ready = False
            if self.proc is not None:
                try:
                    if self.proc.poll() is None:
                        self.proc.kill()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=3)
                except Exception:
                    pass
            self.proc = None
            ok, load_s = self.start()
            print("[piperd] 自愈重启 piper 子进程: ok=%s load=%.2fs" % (ok, load_s),
                  flush=True)
            return ok, load_s
        except Exception as e:
            print("[piperd] 自愈重启失败: %s: %s" % (type(e).__name__, str(e)[:100]),
                  flush=True)
            return False, 0.0

    def synth(self, text, out_path=None):
        """返回 (ok, out_path, elapsed_ms)。

        2026-12-29：常驻 piper 子进程死掉时（proc.poll() 非 None / 未 ready），
        旧实现直接 return False -> HTTP 500 "synth failed"，服务活着但干不了活。
        现在先尝试自愈：重新 start() 一次再合成；仍失败才如实返回。
        """
        if not self.ready or self.proc is None or self.proc.poll() is not None:
            okp, load_s = self.restart()
            if not okp:
                return False, None, 0

        with self.lock:
            if self.proc is None or self.proc.poll() is not None or not self.ready:
                okp, load_s = self.restart()
                if not okp:
                    return False, None, 0
            self.seq += 1
            if out_path is None:
                out_path = os.path.join(
                    TMP_DIR, "p_%d_%d.wav" % (os.getpid(), self.seq))
            try:
                os.remove(out_path)
            except OSError:
                pass

            t0 = time.monotonic()
            try:
                line = '{"text":%s,"output_file":%s}\n' % (
                    json.dumps(text, ensure_ascii=False),
                    json.dumps(out_path, ensure_ascii=False))
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except Exception:
                return False, None, 0

            deadline = t0 + 120
            last_sz = -1
            while time.monotonic() < deadline:
                if os.path.exists(out_path):
                    sz = os.path.getsize(out_path)
                    if sz > 1000 and sz == last_sz:
                        break
                    last_sz = sz
                time.sleep(0.015)
            dt = (time.monotonic() - t0) * 1000
            ok = os.path.exists(out_path) and os.path.getsize(out_path) > 1000
            return ok, out_path, dt


PIPER = PiperResident()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {
                "ok": PIPER.ready,
                "load_s": round(PIPER.load_s, 2),
                "length_scale": LENGTH_SCALE,
                "speed": SPEED,
                "alive": PIPER.proc is not None and PIPER.proc.poll() is None,
            })
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/tts":
            self._json(404, {"error": "not found"})
            return
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if 0 < n < 8192 else {}
            text = (body.get("text") or "").strip()
            if not text:
                self._json(400, {"error": "empty text"})
                return
            out = body.get("out")
            ok, path, ms = PIPER.synth(text, out)
            try:
                global _LAST_USE
                _LAST_USE = time.time()
            except Exception:
                pass
            if not ok:
                self._json(500, {"ok": False, "error": "synth failed"})
                return
            self._json(200, {"ok": True, "path": path,
                             "synth_ms": round(ms, 1)})
        except Exception as e:
            self._json(500, {"ok": False,
                             "error": "%s: %s" % (type(e).__name__, str(e)[:100])})

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def _idle_watcher():
    """空闲 IDLE_EXIT_S 秒没 /tts 请求 → 自己退出，把 ~88MB 内存还回系统。"""
    while True:
        time.sleep(15)
        try:
            if time.time() - _LAST_USE > IDLE_EXIT_S:
                print("[piperd] 空闲 %ds，自动退出释放内存" % IDLE_EXIT_S, flush=True)
                try:
                    if PIPER.proc is not None and PIPER.proc.poll() is None:
                        PIPER.proc.kill()
                except Exception:
                    pass
                os._exit(0)
        except Exception:
            pass


def main():
    print("[piperd] 启动 Piper 常驻进程…", flush=True)
    ok, load_s = PIPER.start()
    if not ok:
        print("[piperd] 启动失败", flush=True)
        return 1
    print("[piperd] 就绪，加载 %.2fs，length_scale %.4f" % (load_s, LENGTH_SCALE), flush=True)
    print("[piperd] 监听 127.0.0.1:%d" % PORT, flush=True)
    threading.Thread(target=_idle_watcher, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    raise SystemExit(main() or 0)
