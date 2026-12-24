#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""csi_daemon — CSI 采集 + 活动感知服务（HTTP :8098）

用法:
  python3 csi_daemon.py --iface ra0 --port 8098 --window 4
  python3 csi_daemon.py --iface rai0 --port 8098 --frame-type 34 --fix-chain 0

API:
  GET  /                 看板页面
  GET  /api/state?since=N 增量状态（N 为上一帧 seq）
  GET  /api/events        事件列表
  GET  /api/health        健康检查
  POST /api/calibrate?sec=20  静默基线校准（需当前无人走动）
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from csilib import (CSICapture, MotionDetector, StateWriter, FRAME_TYPE_QOS_DATA)
from bk_state import BKDetector, BKConfig
from shadow import Shadow
from walking import Walking

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
STATIC_DIR = os.path.join(BASE, "static")
os.makedirs(DATA_DIR, exist_ok=True)


class App:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.tap = None
        self.walking_v4 = None
        if args.auto_peer and os.environ.get("CSI_WALK_V4") == "1":
            from walking_v4 import SustainedWalking
            self.walking_v4 = SustainedWalking()
        self.walking = Walking()
        self.history = None
        self.walking_v5 = None
        if args.auto_peer and os.environ.get("CSI_WALK_V5") == "1":
            from live_peer import fixed_phone
            from walking_v5 import AdaptiveWalking
            self.fixed_phone = fixed_phone()
            if not self.fixed_phone:
                raise ValueError("CSI_WALK_V5 requires CSI_FIXED_PHONE")
            from walk_history import WalkHistory
            self.walking_v5 = AdaptiveWalking()
            self.history = WalkHistory()
        self.shadow = Shadow()
        self.profile = None
        self.profile_channel = None
        self.channel_checked = 0
        if getattr(args, 'profile_ref', None):
            from channel_profile import Profile
            with open(args.profile_ref) as src:
                self.profile = Profile(json.load(src))
        self.rearm_count = 0
        self.valid_at = 0
        self.peer = None
        self.selected_rx = None
        self.seq = 0
        self.rows = []            # [(seq, ts, norm_amp rounded)]
        self.scores = []          # [(seq, ts, score, diff)]
        self.max_points = 900
        self.fps_win = []
        self.last_frame = None
        self.started = time.time()
        self.calibrating = False
        self.calib_msg = ""

        baseline = None
        bpath = os.path.join(DATA_DIR, f"baseline_{args.iface}.json")
        if os.path.exists(bpath):
            try:
                baseline = json.load(open(bpath, encoding="utf-8"))
            except Exception:  # noqa: BLE001
                baseline = None
        self.baseline_path = bpath
        self.algorithm = getattr(args, "algorithm", "bk")
        if self.algorithm == "bk":
            cfg = BKConfig.from_dict((baseline or {}).get("config"))
            if (baseline or {}).get("algorithm") == "bk" and (baseline or {}).get("threshold") is not None:
                cfg.thres1 = float(baseline["threshold"])
            self.det = BKDetector(config=cfg,
                                  baseline=(baseline or {}).get("vector"),
                                  threshold=cfg.thres1)
        else:
            self.det = MotionDetector(window_sec=args.window,
                                      threshold=(baseline or {}).get("threshold"),
                                      quiet_sec=args.quiet,
                                      baseline=baseline)
        self.cap = CSICapture(iface=args.iface, frame_type=args.frame_type,
                              fix_chain=args.fix_chain, configure=not args.no_config)
        if args.auto_peer:
            self.cap.rearm_interval = 0
            self.cap.fix_chain = 1
        self.writer = StateWriter(os.path.join(DATA_DIR, "state.json"))
        self.feature_f = open(os.path.join(DATA_DIR, f"features_{args.iface}.jsonl"), "a",
                              encoding="utf-8")
        self.event_f = open(os.path.join(DATA_DIR, f"events_{args.iface}.jsonl"), "a",
                            encoding="utf-8")
        self._last_persist = 0.0
        self._last_event_count = 0

    # ---------- 采集 ----------
    def switch_peer(self, peer):
        with self.lock:
            if self.profile:
                self.profile.reset()
            self.walking.reset()
            if self.walking_v4:
                self.walking_v4.reset()
            if self.walking_v5:
                self.walking_v5.reset()
            self.peer = peer
            self.shadow = Shadow()
            self.valid_at = 0
            self.last_frame = None
            self.selected_rx = None
            self.rows.clear()
            self.scores.clear()
            self.fps_win.clear()
            self.det = BKDetector()
            self._last_event_count = 0
            if self.history:
                self.history.new_session(time.monotonic())
                self.history.observe(time.monotonic(),self.quality())

    def on_frame(self, f):
        now = f["host_ts"]
        if not f.get("amp"):
            return
        amp = f.get("amp") or []
        from csilib import normalize_amp
        na = [round(x, 3) for x in normalize_amp(amp)]
        with self.lock:
            if self.args.auto_peer:
                if not self.peer or f.get("tx_mac") != self.peer[0]:
                    return
                eligible = (f.get("tx_path") == 0 and len(amp) == 64 and
                            f.get("rx_path") in (1, 2, 3) and f.get("rssi", -128) >= -75)
                if eligible and self.selected_rx is None:
                    self.selected_rx = f["rx_path"]
                accepted = eligible and self.selected_rx == f["rx_path"]
                if self.tap is not None:
                    self.tap.push(f, accepted, self.cap.frame_type, self.rearm_count)
                if not accepted:
                    return
            self.det.push(f)
            if self.args.auto_peer:
                self.shadow.push(f)
                if self.profile:
                    channel = self.profile_channel if time.monotonic()-self.channel_checked < 5 else None
                    self.profile.push(f, channel)
                blocked = self.profile and self.profile.result.get('reason') in ('link','channel')
                for model in (self.walking, self.walking_v4):
                    if model is not None:
                        if blocked:
                            model.reset()
                        else:
                            model.push(f)
                if self.walking_v5:
                    supported = (f.get('tx_mac') == self.fixed_phone and
                                 f.get('rx_path') == 1 and f.get('frame_mode') == 'VHT' and
                                 f.get('bw') == 20 and f.get('stream') == 65)
                    if blocked or not supported:
                        self.walking_v5.reset()
                    else:
                        self.walking_v5.push(f)
            self.valid_at = time.monotonic()
            self.cap.last_error = ""
            self.seq += 1
            self.rows.append((self.seq, round(now, 3), na))
            if len(self.rows) > self.max_points:
                self.rows = self.rows[-self.max_points:]
            self.scores.append((self.seq, round(now, 3),
                                round(self.det.last_score, 4), round(self.det.last_diff, 4)))
            if len(self.scores) > self.max_points:
                self.scores = self.scores[-self.max_points:]
            self.fps_win.append(now)
            self.fps_win = [t for t in self.fps_win if now - t <= 5.0]
            self.last_frame = f
            if self.history:
                self.history.observe(time.monotonic(),self.quality())
            # 事件落盘
            if len(self.det.events) > self._last_event_count:
                for ev in self.det.events[self._last_event_count:]:
                    self.event_f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                self.event_f.flush()
                self._last_event_count = len(self.det.events)
            # 每秒落一条特征
            if now - self._last_persist >= 1.0:
                self._last_persist = now
                self.feature_f.write(json.dumps({
                    "ts": round(now, 3), "iface": self.args.iface,
                    "rssi": f.get("rssi"), "snr": f.get("snr"), "bw": f.get("bw"),
                    "tx_mac": f.get("tx_mac"), "rx_path": f.get("rx_path"),
                    "score": round(self.det.last_score, 4),
                    "diff": round(self.det.last_diff, 4),
                    "algorithm": self.algorithm,
                    "state": getattr(self.det, "state", None),
                    "move_rate": getattr(self.det, "last_score", None),
                    "state_rate": getattr(self.det, "last_diff", None),
                    "present": self.det.present,
                    "fps": round(len(self.fps_win) / 5.0, 2),
                }, ensure_ascii=False) + "\n")
                self.feature_f.flush()
        if now - getattr(self, "_last_publish", 0) >= 1:
            self._last_publish = now
            self.publish()

    def quality(self):
        age = time.monotonic() - self.valid_at if self.valid_at else None
        reason = self.cap.last_error or None
        if self.args.auto_peer and not self.peer:
            reason = reason or "等待测试终端连接"
        elif age is None or (self.args.auto_peer and self.det.machine.frames_used < 2):
            reason = reason or "等待有效 CSI 帧"
        elif age > 3:
            reason = reason or "CSI 数据已中断"
        meta = {"age_s": round(age, 2) if age is not None else None,
                "frame_type": self.cap.frame_type, "error": reason}
        if self.args.auto_peer:
            meta["walking"] = (dict(state="unknown") if reason else
                               self.walking.snapshot(time.monotonic_ns()))
            meta["shadow"] = (dict(state="unknown", score=None) if reason else
                              self.shadow.snapshot(time.monotonic_ns()))
        if self.profile:
            if reason or time.monotonic()-self.channel_checked >= 5:
                meta['profile'] = dict(state='unknown', distance=None, reason='stale')
            else:
                meta['profile'] = self.profile.snapshot(time.monotonic_ns())
            if meta['profile'].get('reason') in ('link', 'channel', 'stale'):
                meta['walking'] = dict(state='unknown', reason='link')
        for name,model in (('walking_v4',self.walking_v4),('walking_v5',self.walking_v5)):
            if model is not None:
                if reason or meta['walking'].get('reason') == 'link':
                    meta[name] = dict(state='unknown')
                else:
                    meta[name] = model.snapshot(time.monotonic_ns())
        if reason:
            meta.update(score=None, present=False, state="unknown", fps=0.0,
                        move_rate=None, state_rate=None, diff=None)
        return meta

    def publish(self):
        f = self.last_frame or {}
        with self.lock:
            state = {
                "ts": time.time(),
                "uptime": round(time.time() - self.started, 1),
                "iface": self.args.iface,
                "seq": self.seq,
                "frames": self.cap.frames,
                "fps": round(len(self.fps_win) / 5.0, 2),
                "rssi": f.get("rssi"), "snr": f.get("snr"),
                "bw": f.get("bw"), "tx_mac": f.get("tx_mac"),
                "rx_path": f.get("rx_path"), "frame_mode": f.get("frame_mode"),
                "n_sub": f.get("n_sub"),
                "score": round(self.det.last_score, 4),
                "diff": round(self.det.last_diff, 4),
                "algorithm": self.algorithm,
                "state": getattr(self.det, "state", None),
                "move_rate": getattr(self.det, "last_score", None),
                "state_rate": getattr(self.det, "last_diff", None),
                "threshold": self.det.threshold,
                "present": self.det.present,
                "last_active_ago": round(time.time() - self.det.last_active_at, 1)
                if self.det.last_active_at else None,
                "baseline": self.det.baseline or None,
                "calibrating": self.calibrating,
                "calib_msg": self.calib_msg,
                "error": self.cap.last_error or None,
            }
            state.update(self.quality())
        self.writer.write(state)

    # ---------- 校准 ----------
    def calibrate(self, sec=20.0):
        self.calibrating = True
        self.calib_msg = f"采集中（{sec:.0f}s），请保持无人走动"
        t0 = time.time()
        if self.algorithm == "bk":
            # BK 的 calibration_cnt 是帧数；在线按 sec 采集，至少 40 帧。
            self.det.machine.start_calibration(max(40, int(sec * 20)))
        time.sleep(sec)
        vals = [s[2] for s in self.scores if s[1] >= t0 - 1 and s[2] > 0]
        self.calibrating = False
        if not vals:
            self.calib_msg = "校准失败：无 CSI 帧，请检查是否有终端流量"
            return {"ok": False, "msg": self.calib_msg}
        vals.sort()
        med = vals[len(vals) // 2]
        p95 = vals[max(0, int(len(vals) * 0.95) - 1)]
        if self.algorithm == "bk":
            vec = self.det.machine.finish_calibration()
            if not vec:
                self.calib_msg = "校准失败：未收集到足够的唯一 CSI 帧"
                return {"ok": False, "msg": self.calib_msg}
            # 保留 BK 默认阈值 5 作为下限，避免把噪声阈值抬得过高。
            thr = max(5.0, round(p95 * 1.5, 4))
            self.det.machine.baseline = vec
            self.det.machine.cfg.thres1 = thr
            self.det.baseline = vec
            self.det.threshold = thr
            base = {"noise_med": med, "noise_p95": p95, "threshold": thr,
                    "vector": vec, "config": self.det.machine.cfg.__dict__,
                    "samples": len(vals), "duration": sec,
                    "calibrated_at": time.time(), "iface": self.args.iface,
                    "algorithm": "bk"}
        else:
            thr = max(round(p95 * 2.5, 4), 0.01)
            base = {"noise_med": med, "noise_p95": p95, "threshold": thr,
                    "samples": len(vals), "duration": sec,
                    "calibrated_at": time.time(), "iface": self.args.iface,
                    "algorithm": "legacy"}
            self.det.baseline = base
            self.det.threshold = thr
        json.dump(base, open(self.baseline_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        self.calib_msg = f"校准完成：噪声p95={p95:.4f}，阈值={thr:.4f}（{len(vals)} 样本）"
        return {"ok": True, "baseline": base, "msg": self.calib_msg}

    def read_link(self):
        while not self.cap._stop.is_set():
            try:
                frames = self.cap.read_frames()
                for f in frames:
                    self.on_frame(f)
                if not frames:
                    self.cap._stop.wait(.01)
            except Exception as exc:
                self.cap.last_error = str(exc)
                self.cap._stop.wait(.3)

    def start(self):
        if self.args.auto_peer:
            from live_peer import manage
            if self.history:
                from walk_history import monitor
                threading.Thread(target=monitor, args=(self,), daemon=True).start()
            if self.profile:
                from channel_profile import watch_channel
                threading.Thread(target=watch_channel, args=(self,), daemon=True).start()
            if getattr(self.args, "trace_dir", None):
                try:
                    from csi_tap import Tap
                    self.tap = Tap(self.args.trace_dir)
                except (ImportError, OSError, RuntimeError) as exc:
                    print(f"CSI trace disabled: {exc}", flush=True)
            threading.Thread(target=manage, args=(self,), daemon=True).start()
            threading.Thread(target=self.read_link, daemon=True).start()
            return
        threading.Thread(target=self.cap.run, args=(self.on_frame,), daemon=True).start()

    def stop(self):
        self.cap.stop()
        if self.tap is not None:
            self.tap.close()
        try:
            self.feature_f.close()
            self.event_f.close()
        except Exception:  # noqa: BLE001
            pass


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "CSI-Sensing/1.0"

        def log_message(self, fmt, *args):  # 静默访问日志
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            if u.path in ("/", "/index.html"):
                p = os.path.join(STATIC_DIR, "index.html")
                if os.path.exists(p):
                    return self._send(200, open(p, "rb").read(), "text/html; charset=utf-8")
                return self._send(404, "no dashboard")
            if u.path == "/presence":
                with open(os.path.join(BASE, "presence.html"), "rb") as page:
                    return self._send(200, page.read(), "text/html; charset=utf-8")
            if u.path == "/api/health":
                return self._send(200, json.dumps({"ok": True, "ts": time.time()}))
            if u.path == "/api/walk-history" and app.history:
                with app.lock:
                    now = time.monotonic()
                    app.history.observe(now,app.quality())
                    history = app.history.snapshot(now,time.time())
                return self._send(200,json.dumps(history))
            if u.path == "/api/events":
                with app.lock:
                    evs = list(app.det.events)[-200:]
                return self._send(200, json.dumps(evs, ensure_ascii=False))
            if u.path == "/api/state":
                q = parse_qs(u.query)
                since = int((q.get("since") or ["0"])[0])
                with app.lock:
                    rows = [r for r in app.rows if r[0] > since]
                    scores = [s for s in app.scores if s[0] > since]
                    st = {
                        "seq": app.seq, "ts": time.time(),
                        "frames": app.cap.frames,
                        "fps": round(len(app.fps_win) / 5.0, 2),
                        "score": round(app.det.last_score, 4),
                        "diff": round(app.det.last_diff, 4),
                        "algorithm": app.algorithm,
                        "state": getattr(app.det, "state", None),
                        "move_rate": getattr(app.det, "last_score", None),
                        "state_rate": getattr(app.det, "last_diff", None),
                        "threshold": app.det.threshold,
                        "present": app.det.present,
                        "calibrating": app.calibrating,
                        "calib_msg": app.calib_msg,
                        "baseline": app.det.baseline,
                        "error": app.cap.last_error or None,
                        "last": {k: (app.last_frame or {}).get(k) for k in
                                 ("rssi", "snr", "bw", "tx_mac", "rx_path", "frame_mode", "n_sub")},
                        "rows": [[r[1], r[2]] for r in rows],
                        "scores": [[s[1], s[2], s[3]] for s in scores],
                    }
                    st.update(app.quality())
                    if app.history:
                        now = time.monotonic()
                        app.history.observe(now,st)
                        st['walk_sustained'] = app.history.sustained(now)
                return self._send(200, json.dumps(st, ensure_ascii=False))
            return self._send(404, json.dumps({"error": "not found"}))

        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            if u.path == "/api/calibrate":
                q = parse_qs(u.query)
                sec = float((q.get("sec") or ["20"])[0])
                res = app.calibrate(sec)
                return self._send(200, json.dumps(res, ensure_ascii=False))
            return self._send(404, json.dumps({"error": "not found"}))

    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="ra0", help="ra0/ra1 (2.4G) 或 rai0 (5G)")
    ap.add_argument("--port", type=int, default=8098)
    ap.add_argument("--window", type=float, default=4.0)
    ap.add_argument("--quiet", type=float, default=12.0)
    ap.add_argument("--frame-type", type=int, default=FRAME_TYPE_QOS_DATA)
    ap.add_argument("--fix-chain", type=int, default=0, help="固定上报链路（默认 0，避免多链混采）")
    ap.add_argument("--algorithm", choices=("bk", "legacy"), default="bk",
                    help="bk=BK7236 风格变化率状态机（默认）；legacy=原 4s 方差检测")
    ap.add_argument("--no-config", action="store_true", help="不自动配置 mwctl（仅读流）")
    ap.add_argument("--auto-peer", action="store_true")
    ap.add_argument("--trace-dir", default=os.getenv("CSI_TRACE_DIR"),
                    help="私有诊断套接字目录，仅支持 auto-peer")
    ap.add_argument("--profile-ref", default=os.getenv("CSI_PROFILE_REF"),
                    help="固定终端离开参考 JSON，仅用于并行对照")
    args = ap.parse_args()
    if args.profile_ref and not args.auto_peer:
        ap.error("--profile-ref requires --auto-peer")
    if args.trace_dir and not args.auto_peer:
        ap.error("--trace-dir requires --auto-peer")
    if args.auto_peer and (args.iface != "ra0" or args.algorithm != "bk" or args.no_config):
        ap.error("--auto-peer requires managed ra0 BK mode")

    app = App(args)
    app.start()
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(app))
    print(f"CSI daemon on :{args.port} iface={args.iface} frame_type={args.frame_type}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
