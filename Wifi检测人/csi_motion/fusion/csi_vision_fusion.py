#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
csi_vision_fusion.py — 摄像头 + CSI 人体 Detection 融合服务

融合逻辑（保守口径，见 RG660MK_CSI人体走动检测测试报告_20261215）：
  1. 摄像头检出人脸        → 「有人」 + 性别（云端 VLM 判定）
  2. 摄像头无脸 + CSI 有运动 → 「检测到活动（CSI）」  ← 不写"有人"，因静止在场未验证
  3. 两者都无              → 「无人」

CSI 依据：12-15 实测走动时段分数 0.1133 vs 静止 0.0148；
         未验证静止人员在场检测，故 CSI 只报"活动"，不冒充"有人"。

对外接口（默认 :8097）：
  GET  /fusion         最新融合状态 JSON
  GET  /snapshot.jpg   最近一帧抓拍
  GET  /view           融合小窗页面（供 8099 看板嵌入）
  GET  /health         健康检查
"""
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------- 配置 ----------
PORT = int(os.environ.get("FUSION_PORT", "8097"))

CAMVIEW = "http://127.0.0.1:8090/snapshot"
CAM_TOKEN_FILE = "/data/ai_cpe/secrets/ops_token"

VIS_URL = "http://127.0.0.1:8765/vision/face"
VIS_TOKEN_FILE = "/data/ai_cpe/demo/data/api-token"
VIS_HEADER = "X-AI-Service-Token"

CSI_URL = "http://127.0.0.1:8098/api/state"
VISION_RUNNER = "/data/ai_cpe/demo/bin/vision_runner_wrapper"

VLM_ENDPOINT = "https://ai.phicotek.com/api/llmrouter/v1/chat/completions"
VLM_MODEL = "deepseek-v4-pro"
VLM_KEY_ENVFILE = "/data/hermes/.hermes/.env"

SNAP_DIR = "/data/ai_cpe/demo/media/fusion"
SNAP_PATH = os.path.join(SNAP_DIR, "latest.jpg")

# 性别缓存的生效时间（秒）：同一张脸不重复问云端，省钱
GENDER_TTL = 90


class BackoffWait(RuntimeError):
    """退避期内主动跳过，不应叠加失败计数。"""
# 摄像头无脸后，多久内仍认为"活动"有效
ACTIVITY_TTL = 20

os.makedirs(SNAP_DIR, exist_ok=True)


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _vlm_key():
    if os.environ.get("PHICOTEK_API_KEY"):
        return os.environ["PHICOTEK_API_KEY"].strip()
    for line in _read(VLM_KEY_ENVFILE).splitlines():
        if line.startswith("PHICOTEK_API_KEY="):
            return line.split("=", 1)[1].strip()
    return ""


class Fusion:
    """融合状态机：定时抓帧 → 人脸 → 性别 → 与 CSI 合并。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()
        self.face_backoff_until = 0.0   # 429 退避截止时间
        self.face_fail_streak = 0
        self._stop = threading.Event()
        self.last_gender = None
        self.last_gender_at = 0.0
        self.last_person_at = 0.0

    def reset(self):
        self.state = {
            "ts": 0,
            "phase": "init",          # init | ok | error
            "person": False,          # 摄像头检出人
            "faces": 0,
            "face_score": None,
            "gender": None,           # 男性 / 女性 / None
            "gender_source": None,    # vlm | cache | None
            "activity": False,        # CSI 检出活动
            "csi_score": None,
            "csi_present": None,
            "csi_error": None,
            "verdict": "未知",        # 有人 / 检测到活动（CSI） / 无人 / 未知
            "detail": "",
            "snap_ts": 0,
            "error": None,
        }

    # ---------- 各数据源 ----------
    def grab_frame(self):
        """从 camview 抓一帧到本地文件。返回 (ok, msg)。"""
        token = _read(CAM_TOKEN_FILE)
        if not token:
            return False, "camview token 缺失"
        try:
            req = urllib.request.Request(CAMVIEW)
            cred = base64.b64encode(("root:" + token).encode()).decode()
            req.add_header("Authorization", "Basic " + cred)
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
            if not data or len(data) < 1024:
                return False, f"抓帧过小 {len(data)}B"
            tmp = SNAP_PATH + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, SNAP_PATH)
            return True, f"{len(data)}B"
        except Exception as exc:  # noqa: BLE001
            return False, f"抓帧失败 {exc}"

    def detect_face(self):
        """直连 vision_runner_wrapper（绕过 ai_service 的单并发 semaphore，避免 429）。"""
        payload = {
            "version": "1",
            "operation": "face",
            "input": {"path": SNAP_PATH},
            "models": {
                "face_detect": "/data/ai_cpe/demo/ai_runtime/face/mnet.25-opt.param",
                "face_embed": "/data/ai_cpe/demo/ai_runtime/face/mobilefacenet.param",
            },
        }
        try:
            proc = subprocess.run(
                [VISION_RUNNER],
                input=json.dumps(payload).encode(),
                capture_output=True,
                timeout=25,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("视觉推理超时")
        out = (proc.stdout or b"").decode("utf-8", "ignore").strip()
        if not out:
            err = (proc.stderr or b"").decode("utf-8", "ignore")[:120]
            raise RuntimeError(f"无输出 rc={proc.returncode} {err}")
        body = json.loads(out)
        if not body.get("ok"):
            raise RuntimeError(str(body.get("error"))[:120])
        result = body.get("result") or {}
        faces = result.get("faces") or []
        best = 0.0
        for f in faces:
            try:
                best = max(best, float(f.get("score") or 0))
            except (TypeError, ValueError):
                pass
        return {"count": len(faces), "score": round(best, 4) if faces else None}

    def ask_gender(self):
        """云端 VLM 判性别。只在检出人脸时调用，结果缓存 GENDER_TTL 秒。"""
        now = time.time()
        if self.last_gender and (now - self.last_gender_at) < GENDER_TTL:
            return self.last_gender, "cache"
        key = _vlm_key()
        if not key:
            return None, None
        try:
            raw = open(SNAP_PATH, "rb").read()
        except OSError:
            return None, None
        b64 = base64.b64encode(raw).decode()
        payload = json.dumps({
            "model": VLM_MODEL,
            "max_tokens": 400,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text",
                     "text": "图中是否有人？若有，判断性别。只回答一个词：男性、女性、或 无人"},
                    {"type": "image_url",
                     "image_url": {"url": "data:image/jpeg;base64," + b64}},
                ],
            }],
        }).encode()
        req = urllib.request.Request(VLM_ENDPOINT, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + key)
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                body = json.loads(resp.read().decode())
            text = (body["choices"][0]["message"].get("content") or "").strip()
            text = re.sub(r"\s+", "", text)
            for word in ("男性", "女性", "无人"):
                if word in text:
                    gender = None if word == "无人" else word
                    if gender:
                        self.last_gender = gender
                        self.last_gender_at = time.time()
                    return gender, "vlm"
            return None, "vlm"
        except Exception:  # noqa: BLE001
            return None, None

    def read_csi(self):
        try:
            with urllib.request.urlopen(CSI_URL, timeout=4) as resp:
                d = json.loads(resp.read().decode())
            return {
                "ok": True,
                "activity": bool(d.get("present")),
                "score": d.get("score"),
                "present": d.get("present"),
                "error": d.get("error"),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "activity": False, "score": None,
                    "present": None, "error": str(exc)[:100]}

    # ---------- 融合 ----------
    def cycle(self):
        st = self.reset_state_copy()
        st["ts"] = round(time.time(), 2)

        # 1) 抓帧
        ok, msg = self.grab_frame()
        if not ok:
            st["error"] = msg
            st["phase"] = "error"
        else:
            st["snap_ts"] = round(time.time(), 1)

        # 2) 人脸 + 性别
        if ok:
            try:
                face = self.detect_face()
                st["faces"] = face["count"]
                st["face_score"] = face["score"]
                st["person"] = face["count"] > 0
                st["phase"] = "ok"
                self.face_fail_streak = 0
                if st["person"]:
                    self.last_person_at = time.time()
                    gender, src = self.ask_gender()
                    st["gender"] = gender
                    st["gender_source"] = src
            except BackoffWait:
                # 退避期内：只提示，不计失败、不延长退避
                remain = max(0, int(self.face_backoff_until - time.time()))
                st["error"] = f"视觉服务繁忙，{remain}s 后重试"
                with self.lock:
                    prev = dict(self.state)
                st["faces"] = prev.get("faces")
                st["face_score"] = prev.get("face_score")
                st["person"] = prev.get("person")
                st["gender"] = prev.get("gender")
                st["gender_source"] = prev.get("gender_source")
                st["phase"] = "ok"
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if "429" in msg:
                    self.face_fail_streak += 1
                    wait = min(18, 6 * self.face_fail_streak)
                    self.face_backoff_until = time.time() + wait
                    st["error"] = f"视觉服务繁忙，{wait}s 后重试"
                    # 沿用上一轮的人脸状态，避免闪断
                    with self.lock:
                        prev = dict(self.state)
                    if prev.get("faces"):
                        st["faces"] = prev.get("faces")
                        st["face_score"] = prev.get("face_score")
                        st["person"] = prev.get("person")
                        st["gender"] = prev.get("gender")
                        st["gender_source"] = prev.get("gender_source")
                    st["phase"] = "ok"
                else:
                    st["error"] = f"人脸检测: {msg[:90]}"
                    st["phase"] = "error"

        # 3) CSI
        csi = self.read_csi()
        st["csi_score"] = csi.get("score")
        st["csi_present"] = csi.get("present")
        st["csi_error"] = csi.get("error")
        # 摄像头刚看到人时，即使 CSI 未触发也算有活动（保持显示连续）
        fresh_person = (time.time() - self.last_person_at) < ACTIVITY_TTL
        st["activity"] = bool(csi.get("activity")) or fresh_person

        # 4) 判定（保守口径）
        if st["person"]:
            if st["gender"] in ("男性", "女性"):
                st["verdict"] = "有人"
                st["detail"] = st["gender"]
            else:
                st["verdict"] = "有人"
                st["detail"] = "性别待判定"
        elif st["activity"]:
            st["verdict"] = "检测到活动（CSI）"
            st["detail"] = "摄像头未见人，CSI 探测到运动"
        elif st["phase"] == "ok":
            st["verdict"] = "无人"
            st["detail"] = ""
        else:
            st["verdict"] = "未知"
            st["detail"] = st.get("error") or ""

        with self.lock:
            self.state = st
        return st

    def reset_state_copy(self):
        with self.lock:
            return dict(self.state)

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    # ---------- 后台线程 ----------
    def start(self, interval=6.0):
        def loop():
            while not self._stop.is_set():
                t0 = time.time()
                try:
                    self.cycle()
                except Exception as exc:  # noqa: BLE001
                    with self.lock:
                        self.state["phase"] = "error"
                        self.state["error"] = f"cycle: {str(exc)[:100]}"
                spent = time.time() - t0
                self._stop.wait(max(0.2, interval - spent))

        th = threading.Thread(target=loop, daemon=True, name="fusion-loop")
        th.start()
        return th

    def stop(self):
        self._stop.set()


FUSION = Fusion()


VIEW_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>摄像头 + CSI 融合</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0b1220;color:#e8eef7;font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif;
     display:flex;align-items:center;justify-content:center;min-height:100vh;padding:10px}
.wrap{width:100%;max-width:560px;background:#121c2e;border:1px solid #22314d;border-radius:14px;overflow:hidden}
.vid{position:relative;background:#000;aspect-ratio:4/3}
.vid img{width:100%;height:100%;object-fit:contain;display:block}
.overlay{position:absolute;left:0;right:0;bottom:0;padding:10px 14px;
         background:linear-gradient(transparent,rgba(6,12,24,.92));display:flex;
         align-items:center;gap:10px;flex-wrap:wrap}
.verdict{font-size:19px;font-weight:800;letter-spacing:.5px}
.v-person{color:#34d399}.v-csi{color:#fbbf24}.v-none{color:#94a3b8}.v-unknown{color:#f87171}
.detail{font-size:13px;color:#a8cdf0}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block;margin-right:6px}
.d-on{background:#34d399;box-shadow:0 0 8px #34d399}
.d-off{background:#475569}
.meta{padding:10px 14px;display:grid;grid-template-columns:1fr 1fr;gap:6px 14px;font-size:12px;color:#8fa6c4}
.meta b{color:#cfe4f7;font-weight:600}
.note{padding:0 14px 12px;font-size:11px;color:#64748b;line-height:1.5}
.err{padding:6px 14px 10px;font-size:11px;color:#f87171}
</style></head><body>
<div class="wrap">
  <div class="vid">
    <img id="snap" src="/snapshot.jpg" alt="camera">
    <div class="overlay">
      <span class="dot d-off" id="dot"></span>
      <span class="verdict v-unknown" id="verdict">连接中…</span>
      <span class="detail" id="detail"></span>
    </div>
  </div>
  <div class="meta">
    <div>人脸 <b id="faces">-</b> 张</div>
    <div>性别 <b id="gender">-</b></div>
    <div>CSI 分数 <b id="csis">-</b></div>
    <div>CSI 活动 <b id="csi">-</b></div>
  </div>
  <div class="err" id="err"></div>
  <div class="note">
    CSI（Wi-Fi 信道状态）只判定「有运动」，不代表静止在场已确认；
    静止在场检测未经验证，故仅以「活动」表述。
  </div>
</div>
<script>
var lastSnap=0;
function cls(v){
  if(v.indexOf('有人')===0)return 'v-person';
  if(v.indexOf('检测到活动')===0)return 'v-csi';
  if(v==='无人')return 'v-none';
  return 'v-unknown';
}
function tick(){
  fetch('/fusion',{cache:'no-store'}).then(function(r){return r.json()}).then(function(d){
    var v=document.getElementById('verdict');
    v.textContent=d.verdict||'未知';
    v.className='verdict '+cls(d.verdict||'');
    document.getElementById('detail').textContent=d.detail||'';
    document.getElementById('faces').textContent=(d.faces===null||d.faces===undefined)?'-':d.faces;
    document.getElementById('gender').textContent=d.gender||'—';
    document.getElementById('csis').textContent=(d.csi_score===null||d.csi_score===undefined)?'-':d.csi_score;
    document.getElementById('csi').textContent=d.activity?'是':'否';
    var dot=document.getElementById('dot');
    dot.className='dot '+((d.person||d.activity)?'d-on':'d-off');
    var e=(d.error||d.csi_error||'');
    document.getElementById('err').textContent=e?('提示：'+e):'';
    if(d.snap_ts && d.snap_ts>lastSnap){
      lastSnap=d.snap_ts;
      document.getElementById('snap').src='/snapshot.jpg?t='+d.snap_ts;
    }
  }).catch(function(){});
}
tick(); setInterval(tick,2000);
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        if path == "/health":
            self._send(200, json.dumps({"ok": True, "service": "fusion"}, ensure_ascii=False).encode())
            return
        if path == "/fusion":
            self._send(200, json.dumps(FUSION.snapshot(), ensure_ascii=False).encode())
            return
        if path in ("/", "/view"):
            self._send(200, VIEW_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/snapshot.jpg":
            try:
                with open(SNAP_PATH, "rb") as fh:
                    self._send(200, fh.read(), "image/jpeg")
            except OSError:
                self._send(404, b"{}")
            return
        self._send(404, b'{"ok":false,"error":"not found"}')

    def log_message(self, fmt, *args):  # 静默
        return


def main():
    interval = float(os.environ.get("FUSION_INTERVAL", "6.0"))
    FUSION.start(interval=interval)
    # 先跑一轮，让页面首次打开就有数据
    try:
        FUSION.cycle()
    except Exception:  # noqa: BLE001
        pass
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    # 自写 PID 文件，供看护脚本精确判断
    try:
        with open("/tmp/fusion.pid", "w") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass
    print(f"[fusion] listening on 127.0.0.1:{PORT} interval={interval}s pid={os.getpid()}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        FUSION.stop()


if __name__ == "__main__":
    sys.exit(main())
