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

CSI_URL = "http://192.168.1.1:8096/api/state"   # 2026-12-22: 改接 csi_walk_v6 (8096)，老 8098 已停
VISION_RUNNER = "/data/ai_cpe/demo/bin/vision_runner_wrapper"

VLM_ENDPOINT = "https://ai.phicotek.com/api/llmrouter/v1/chat/completions"
VLM_MODEL = "deepseek-v4-pro"
VLM_KEY_ENVFILE = "/data/hermes/.hermes/.env"

SNAP_DIR = "/data/ai_cpe/demo/media/fusion"
SNAP_PATH = os.path.join(SNAP_DIR, "latest.jpg")

# ai_service：含身份库匹配的人脸接口（身份识别的唯一权威来源）
AI_FACE_API = "http://127.0.0.1:8765/vision/face"
AI_TOKEN_FILE = "/data/ai_cpe/demo/data/api-token"

# 性别缓存的生效时间（秒）：同一张脸不重复问云端，省钱
GENDER_TTL = 90


class BackoffWait(RuntimeError):
    """退避期内主动跳过，不应叠加失败计数。"""
# 摄像头无脸后，多久内仍认为"活动"有效
ACTIVITY_TTL = 20
# CSI v6 短保持窗口（秒）：本次 unknown 但链路正常时，沿用上次有效状态的最大时长
CSI_HOLD_TTL = 10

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
        # 2026-12-29：CSI v6 每秒结算时偶发 coverage 不足（valid<2）→ state=unknown 1 秒。
        # 链路正常、只是这一秒采样窗没凑够时，沿用上一次有效状态（默认最多保持 10 秒），
        # 避免看板把 1 秒抖动报成「CSI 数据不足」。超过保持期才落回「未知」，且文案标明原因。
        self.last_csi_present = None
        self.last_csi_state = None
        self.last_csi_ok_at = 0.0

    def reset(self):
        self.state = {
            "ts": 0,
            "phase": "init",          # init | ok | error
            "person": False,          # 摄像头检出人
            "faces": 0,
            "face_score": None,
            "face_rows": [],          # 多脸明细：[{label,who,matched}]，最多 5 行
            "gender": None,           # 男性 / 女性 / None
            "gender_source": None,    # vlm | cache | None
            "activity": False,        # CSI 检出活动
            "csi_score": None,
            "csi_present": None,
            "csi_error": None,
            "csi_hold": False,        # True = 本次 unknown 但沿用上次有效状态（短保持）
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

    def _detect_face_via_service(self):
        """调 ai_service /vision/face：含身份库匹配，返回 subject_id/matched。"""
        payload = json.dumps({"input": {"path": SNAP_PATH}}).encode()
        req = urllib.request.Request(AI_FACE_API, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with open(AI_TOKEN_FILE, "rb") as fh:
                tok = fh.read().decode("utf-8", "ignore").strip()
        except OSError:
            tok = ""
        if tok:
            req.add_header("X-AI-Service-Token", tok)
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.loads(r.read().decode())
        if not body.get("ok"):
            err = body.get("error") or {}
            raise RuntimeError(str(err.get("code") or err)[:120])
        return body.get("result") or {}

    def detect_face(self):
        """优先走 ai_service（含身份匹配）；失败再回落直连 vision_runner。"""
        try:
            return self._pack_faces(self._detect_face_via_service())
        except Exception as exc:  # noqa: BLE001
            self._face_svc_err = str(exc)[:100]
        return self._detect_face_bare()

    def _detect_face_bare(self):
        """直连 vision_runner_wrapper：只做人脸检测，不含身份库匹配。"""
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
        return self._pack_faces(result)

    def _pack_faces(self, result):
        """把 ai_service / vision_runner 的 faces 统一成融合服务内部结构。"""
        faces = result.get("faces") or []
        best = 0.0
        detail_faces = []
        for idx, f in enumerate(faces, 1):
            try:
                sc = float(f.get("score") or 0)
            except (TypeError, ValueError):
                sc = 0.0
            best = max(best, sc)
            sid = (f.get("subject_id") or "").strip()
            matched = bool(f.get("matched")) or (sid not in ("", "unknown"))
            detail_faces.append({
                "idx": idx,
                "subject_id": sid if matched else None,
                "matched": matched,
                "score": round(sc, 4),
            })
        return {"count": len(faces), "score": round(best, 4) if faces else None,
                "list": detail_faces}

    def invalidate_gender(self):
        """清空性别缓存，下一次判定必然问云端。"""
        self.last_gender = None
        self.last_gender_at = 0.0

    def ask_gender(self, force=False):
        """云端 VLM 判性别。只在检出人脸时调用，结果缓存 GENDER_TTL 秒。

        force=True 时跳过缓存，强制重新问云端（用于现场验证判定是否准确）。
        """
        now = time.time()
        if not force and self.last_gender and (now - self.last_gender_at) < GENDER_TTL:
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
        """读 CSI 服务状态。兼容两套字段：
        旧 (8098 csi_daemon): {present, score, error}
        新 (8096 csi_walk_v6): {state: 'motion'|'quiet'|'unknown', valid, votes, rx}
        """
        try:
            with urllib.request.urlopen(CSI_URL, timeout=4) as resp:
                d = json.loads(resp.read().decode())
            if d.get("version") == 6:
                state = d["state"]
                if state not in ("motion", "quiet", "unknown"):
                    raise ValueError("invalid CSI state")
                reason = d.get("reason")
                if time.time() - d["ts"] > 10:
                    state, reason = "unknown", "stale"
                return {
                    "ok": True, "version": 6, "state": state,
                    "activity": state == "motion", "score": None,
                    "present": None if state == "unknown" else state == "motion",
                    "valid": d["valid"], "votes": len(d.get("votes", [])),
                    "reason": reason, "ts": d["ts"], "error": None,
                }
            if "present" not in d:
                raise ValueError("unsupported CSI response")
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
                    # 2026-12-24：性别显示全部关闭（用户决定）—— 不再调 VLM 判性别。
                    # 多脸明细改为「人脸N · 姓名|未录入」（无性别）。
                    st["gender"] = None
                    st["gender_source"] = None
                    face_list = face.get("list") or []
                    rows = []
                    for item in face_list[:5]:          # 最多显示 5 行
                        if item.get("matched") and item.get("subject_id"):
                            who = item["subject_id"]
                        else:
                            who = "未录入"
                        rows.append({
                            "label": "人脸%d" % (item.get("idx") or len(rows) + 1),
                            "who": who,
                            "matched": bool(item.get("matched")),
                        })
                    st["face_rows"] = rows
                else:
                    st["face_rows"] = []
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
        raw_state = csi.get("state")
        raw_reason = csi.get("reason")
        st["csi_score"] = csi.get("score")
        st["csi_present"] = csi.get("present")
        st["csi_error"] = csi.get("error")
        for key in ("version", "state", "valid", "votes", "reason", "ts"):
            st["csi_" + key] = csi.get(key)
        # 2026-12-29：CSI v6 每秒结算偶尔 valid<2（coverage）→ unknown 1 秒，链路其实正常。
        # 「短保持」：本次 unknown 且无连接错误、距上次有效状态 <= CSI_HOLD_TTL 时，
        # 沿用上次 present / state，避免把 1 秒采样抖动误报成「CSI 数据不足」。
        if csi.get("present") is None and not csi.get("error"):
            hold_age = time.time() - self.last_csi_ok_at
            if self.last_csi_present is not None and hold_age <= CSI_HOLD_TTL:
                st["csi_present"] = self.last_csi_present
                st["csi_state"] = self.last_csi_state or raw_state
                st["csi_hold"] = True
                st["csi_reason"] = "hold(%.0fs):%s" % (hold_age, raw_reason or raw_state)
                print("[fusion] CSI hold %.0fs (%s) → keep present=%s" % (
                    hold_age, raw_reason or raw_state, self.last_csi_present), flush=True)
                csi = dict(csi, present=self.last_csi_present,
                           activity=bool(self.last_csi_present),
                           state=self.last_csi_state or raw_state)
            else:
                st["csi_hold"] = False
                if self.last_csi_present is None:
                    st["csi_reason"] = raw_reason or "coverage"
                else:
                    st["csi_reason"] = "hold_exceeded:%s" % (raw_reason or raw_state)
        elif csi.get("present") is not None and not csi.get("error"):
            self.last_csi_present = csi.get("present")
            self.last_csi_state = raw_state
            self.last_csi_ok_at = time.time()
            st["csi_hold"] = False
            st["csi_reason"] = raw_reason
        # 摄像头刚看到人时，即使 CSI 未触发也算有活动（保持显示连续）
        fresh_person = (time.time() - self.last_person_at) < ACTIVITY_TTL
        st["activity"] = bool(csi.get("activity")) or fresh_person

        # 4) 判定（保守口径）
        if st["person"]:
            st["verdict"] = "有人"
            st["detail"] = "摄像头检测到人脸"
        elif csi.get("activity"):
            # CSI 检测到活动 → 结合摄像头交叉验证（2026-12-23）
            #   摄像头近期（ACTIVITY_TTL 内）也拍到过人 → 铁证「有人活动」（红）
            #   摄像头一直没拍到 → 只有无线侧线索 → 「CSI 检测到人体活动」（黄）
            if fresh_person:
                st["verdict"] = "有人活动"
                st["detail"] = "CSI 检测到活动且摄像头近期拍到人（交叉验证）"
            else:
                st["verdict"] = "CSI 检测到人体活动"
                st["detail"] = "CSI 检测到活动，但摄像头未见人（未确认）"
        elif fresh_person:
            st["verdict"] = "近期有人活动"
            st["detail"] = "摄像头近期检测到人"
        elif csi.get("present") is None:
            st["verdict"] = "未知"
            if csi.get("error"):
                st["detail"] = "CSI 连接异常"
            else:
                # 2026-12-29：不再笼统写「数据不足」——区分 coverage（这一秒链路覆盖不够）
                # 与持续失联（hold 超期），方便定位是抖动还是真故障。
                st["detail"] = ("CSI 采样不足（超出 %.0fs 保持）" % CSI_HOLD_TTL
                                if str(st.get("csi_reason") or "").startswith("hold_exceeded")
                                else "CSI 采样不足（本秒覆盖 < 2 链）")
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

    def snapshot(self, force=False):
        with self.lock:
            return dict(self.state)

    def force_next_gender(self):
        """标记：下一次判定绕过缓存，强制问云端。"""
        self.force_gender_next = True
        self.invalidate_gender()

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
    <div>CSI 状态 <b id="csis">-</b></div>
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
    document.getElementById('csis').textContent=d.csi_version===6?'V6 '+d.csi_state:(d.csi_score===null||d.csi_score===undefined)?'-':d.csi_score;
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
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if (qs.get("fresh") or ["0"])[0] in ("1", "true", "yes"):
                FUSION.force_next_gender()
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
