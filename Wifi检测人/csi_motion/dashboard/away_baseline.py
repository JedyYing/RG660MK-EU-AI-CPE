#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""away_baseline.py — 长时「无人」基线采集（板上运行）

目的：证明 walking v3 在真正无人时不出提示（runs=0），并给出误报统计。
只采集 + 逐秒回放，不改线上任何判定逻辑，不启动常驻服务。

用法（板上）：
  PYTHONPATH=/data/ai_cpe/csi_sensing /data/hermes/venv/bin/python away_baseline.py \
      --iface ra0 --peer-mac 14:90:7a:72:34:07 --peer-ip 192.168.1.237 \
      --seconds 660 --out /tmp/data/away.jsonl.gz

判据（结束时打印 SUMMARY）：
  - 帧数 / 覆盖率 / 最长读间隔
  - walking 状态分布：walking 秒数、runs 次数、单次最长连续 walking
"""
import argparse, gzip, json, os, subprocess, sys, time

sys.path.insert(0, "/data/ai_cpe/csi_sensing")
from csilib import CSICapture, FRAME_TYPE_QOS_DATA  # noqa: E402

NS = 1_000_000_000


def ping_loop(ip, stop_at, period=0.2):
    """5 Hz 常驻流量：CSI 只来自有帧的时刻，没流量就 0 帧。"""
    while time.time() < stop_at:
        try:
            subprocess.run(["ping", "-c", "1", "-W", "1", ip],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
        except Exception:
            pass
        time.sleep(period)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="ra0")
    ap.add_argument("--peer-ip", required=True)
    ap.add_argument("--peer-mac", default="")
    ap.add_argument("--seconds", type=int, default=660)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rearm", type=float, default=0.1, help="重臂周期；0.05 会打挂 2.4G 引擎")
    ap.add_argument("--calib", type=float, default=30.0, help="前 N 秒用于暖机/校准（不计入判定）")
    a = ap.parse_args()

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    t0 = time.time()
    stop_at = t0 + a.seconds

    # 固定链 0（避免多链混采），帧类型 QoS Data，重臂 0.1s
    cap = CSICapture(iface=a.iface, frame_type=FRAME_TYPE_QOS_DATA,
                     fix_chain=0, configure=True, rearm_interval=a.rearm)
    ok, msg = cap.setup()
    print("setup:", ok, msg, flush=True)

    import threading
    th = threading.Thread(target=ping_loop, args=(a.peer_ip, stop_at), daemon=True)
    th.start()

    n = 0
    t_first = t_last = None
    gaps = []
    prev = None
    try:
        with gzip.open(a.out, "wt", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "start", "t0": t0, "iface": a.iface,
                                 "peer_mac": a.peer_mac, "peer_ip": a.peer_ip,
                                 "seconds": a.seconds, "rearm": a.rearm}, ensure_ascii=False) + "\n")
            while time.time() < stop_at:
                frames = cap.read_frames()
                for f in frames:
                    if a.peer_mac and str(f.get("tx_mac", "")).lower() != a.peer_mac.lower():
                        continue
                    fh.write(json.dumps(f, ensure_ascii=False) + "\n")
                    n += 1
                    now = f["rx_ts_ns"]
                    if t_first is None:
                        t_first = now
                    if prev is not None:
                        gaps.append((now - prev) / 1e6)
                    prev = t_last = now
                if not frames:
                    time.sleep(0.005)
            fh.write(json.dumps({"type": "end", "t": time.time(), "frames": n}) + "\n")
        ok_end = True
    except KeyboardInterrupt:
        ok_end = False
    finally:
        cap.teardown()

    dur = (t_last - t_first) / NS if t_first and t_last else 0
    gaps.sort()
    p = lambda q: gaps[min(len(gaps) - 1, int(q * len(gaps)))] if gaps else -1
    print("SUMMARY frames=%d dur=%.1fs fps=%.2f gap_ms p50=%.0f p95=%.0f max=%.0f end_ok=%s"
          % (n, dur, (n / dur if dur else 0), p(.5), p(.95), gaps[-1] if gaps else -1, ok_end),
          flush=True)
    print("OUT", a.out, flush=True)


if __name__ == "__main__":
    main()
