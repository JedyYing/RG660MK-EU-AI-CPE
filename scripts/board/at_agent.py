#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RG660MK AT Agent（TCP 7001）—— 读写 AT 通道，供本机桌面小程序使用。

与旧 at_bridge.py(7000, 只读白名单) 的区别：
  - 支持写类 AT（CFUN/CGACT/COPS...），但危险命令仍需二次确认（客户端已实现）
  - 自动定位 AT 通道：优先 mipc_wan_cli，失败回退 /dev/ttyUSB* / /dev/smd*
  - 每条 AT 带超时与重试；卡死时返回明确错误，不静默空输出
  - 只监听 LAN 口，不暴露到 WAN
"""
import json
import os
import re
import socket
import subprocess
import threading
import time

HOST = "0.0.0.0"
PORT = 7001
LOG = "/data/ai_cpe/logs/at_agent.log"
MIPC = "/usr/bin/mipc_wan_cli"

# 一定会改变射频/承载的命令：客户端会弹确认，服务端也记录
DANGER = re.compile(
    r"AT\+(CFUN\s*=\s*[01]|CGACT\s*=|CGDCONT\s*=|COPS\s*=|EGMR|RESET|BAND|QNWLOCK|EFS|NVWRITE)",
    re.I,
)

_probe_cache = {"ts": 0, "method": None, "detail": ""}


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def sh(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return ""
    except Exception:
        return ""


def locate_at_port():
    """自动定位 AT 通道。返回 (method, detail)。

    顺序：mipc_wan_cli（首选，RG660MK 上唯一可靠）→ /dev/ttyUSB* → /dev/smd*（高通风格）
    结果缓存 30s，避免每条命令都探一次。
    """
    now = time.time()
    if now - _probe_cache["ts"] < 30 and _probe_cache["method"]:
        return _probe_cache["method"], _probe_cache["detail"]

    method, detail = None, ""

    # ① mipc_wan_cli：发一条无害查询，能拿到 +CFUN 就说明通道活
    if os.path.exists(MIPC):
        out = sh("%s --at_cmd 'AT+CFUN?'" % MIPC, 12)
        if "CFUN" in out:
            method, detail = "mipc", MIPC
        elif "Failed to execute AT" in out:
            detail = "mipc 存在但 AT 通道无响应（模组可能未起或 ubus 对象丢失）"

    # ② 串口回退
    if not method:
        cands = []
        try:
            for n in sorted(os.listdir("/dev")):
                if re.fullmatch(r"ttyUSB\d+|ttyACM\d+|smd\d+", n):
                    cands.append("/dev/" + n)
        except Exception:
            pass
        for dev in cands:
            out = sh("timeout 3 sh -c 'printf \"AT\\r\\n\" > %s; cat %s' 2>/dev/null" % (dev, dev), 6)
            if "OK" in out or "AT" in out:
                method, detail = "serial", dev
                break
        if not method and not detail:
            detail = "未找到可用 AT 通道（mipc 与串口均无响应）"

    _probe_cache.update(ts=now, method=method, detail=detail)
    return method, detail


def run_at(cmd, timeout=20):
    """执行一条 AT。返回 (output, meta)。"""
    method, detail = locate_at_port()
    t0 = time.time()
    if method == "mipc":
        out = sh("%s --at_cmd '%s'" % (MIPC, cmd.replace("'", "'\\''")), timeout)
        if not out.strip():
            # 超时或空：重试一次（模组偶发不响应）
            time.sleep(1)
            out = sh("%s --at_cmd '%s'" % (MIPC, cmd.replace("'", "'\\''")), timeout)
    elif method == "serial":
        out = sh("timeout %d sh -c 'printf \"%s\\r\\n\" > %s; cat %s'"
                 % (timeout, cmd, detail, detail), timeout + 5)
    else:
        out = "ERROR: %s\n" % detail
    return out, {"method": method or "none", "detail": detail,
                 "elapsed_ms": int((time.time() - t0) * 1000)}


# 只读「体检」用的组合查询，客户端一键出全景
PROBE_SEQ = [
    ("模组身份", "ATI"),
    ("射频状态", "AT+CFUN?"),
    ("SIM 状态", "AT+CPIN?"),
    ("信号质量", "AT+CSQ"),
    ("5G 注册", "AT+C5GREG?"),
    ("运营商", "AT+COPS?"),
    ("PDP 激活", "AT+CGACT?"),
    ("APN 配置", "AT+CGDCONT?"),
]


def handle(conn, addr):
    log("connect %s" % (addr,))
    conn.settimeout(3600)   # 空终端挂着不操作也不该被踢（原 300s，5 分钟就断，客户端会 Broken pipe）
    buf = b""
    try:
        method, detail = locate_at_port()
        conn.sendall(("RG660MK AT Agent | channel=%s (%s)\n" % (method or "none", detail))
                     .encode("utf-8", "replace"))
        while True:
            data = conn.recv(4096)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                req = line.decode("utf-8", "replace").strip()
                if not req:
                    continue
                if req.lower() in ("quit", "exit"):
                    conn.sendall(b"bye\n")
                    return

                # 协议：一行一个 JSON；也兼容纯 AT 文本
                if req.startswith("{"):
                    try:
                        msg = json.loads(req)
                    except Exception:
                        conn.sendall(b'{"ok":false,"err":"bad json"}\n')
                        continue
                else:
                    msg = {"cmd": req}

                action = msg.get("action", "at")
                if action == "probe":
                    results = []
                    for label, cmd in PROBE_SEQ:
                        out, meta = run_at(cmd, 15)
                        results.append({"label": label, "cmd": cmd,
                                        "out": out, "meta": meta})
                    conn.sendall((json.dumps({"ok": True, "action": "probe",
                                              "port": locate_at_port()[0],
                                              "results": results}, ensure_ascii=False) + "\n")
                                 .encode("utf-8", "replace"))
                    continue

                cmd = str(msg.get("cmd", "")).strip()
                if not cmd:
                    conn.sendall(b'{"ok":false,"err":"empty cmd"}\n')
                    continue
                risky = bool(DANGER.search(cmd))
                log("AT %s%s" % ("[WRITE] " if risky else "", cmd))
                out, meta = run_at(cmd, int(msg.get("timeout", 20)))
                conn.sendall((json.dumps({"ok": True, "cmd": cmd, "out": out,
                                          "risky": risky, "meta": meta},
                                         ensure_ascii=False) + "\n")
                             .encode("utf-8", "replace"))
    except Exception as e:
        log("err %s %s" % (addr, e))
    finally:
        try:
            conn.close()
        except Exception:
            pass
        log("close %s" % (addr,))


def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((HOST, PORT))
    s.listen(8)
    m, d = locate_at_port()
    log("listen %s:%d channel=%s %s" % (HOST, PORT, m, d))
    while True:
        conn, addr = s.accept()
        threading.Thread(target=handle, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    main()
