#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RG660MK AT 终端 —— 类似 minicom 的终端式 AT 命令行工具。

特点：
  - 自动定位板子（192.168.1.1 / ZeroTier / SSH 探测），自动探测 AT 通道
  - 输入 AT 回车即发，回显原始响应；非 AT 开头的行当作 shell 命令给板子执行
  - 内置快捷命令（p=体检、r=射频、s=信号、n=网络）
  - 危险命令（CFUN=0/1、CGACT、COPS=）二次确认
  - 单独输入设备地址可切换目标
"""
import json
import os
import socket
import sys
import time

BOARD_PORT = 7001
CANDIDATES = ["192.168.1.1", "172.25.25.224"]

G, Y, R, B, D, X = "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[90m", "\033[0m"

DANGER_KEYS = ("CFUN=", "CGACT=", "CGDCONT=", "COPS=", "RESET", "EGMR", "QNWLOCK")

HELP = """
快捷命令
  p / probe    一键体检（射频/注册/信号/PDP/APN）
  s            信号摘要（CSQ + 5G 注册）
  n            网络摘要（CFUN + 注册 + PDP）
  r            射频状态（--nw_radio_state_get）
  c 命令       直接发一条 AT（例: c AT+CFUN?）
  board        切换/重连板子
  help         本帮助
  quit         退出

直接输入 AT 开头的内容即发送，例如:
  AT+CFUN?        AT+CSQ        AT+C5GREG?      AT+CGACT?
非 AT 开头且非快捷命令的行 → 当作 shell 在板子上执行（只读建议）
"""


class Client:
    def __init__(self):
        self.sock = None
        self.host = None
        self.f = None

    def connect(self):
        for host in CANDIDATES:
            try:
                s = socket.create_connection((host, BOARD_PORT), timeout=4)
                s.settimeout(120)
                f = s.makefile("rwb")
                banner = f.readline().decode("utf-8", "replace").strip()
                self.sock, self.host, self.f = s, host, f
                print("%s✓ 已连接 %s:7001%s" % (G, host, X))
                if banner:
                    print("%s  %s%s" % (D, banner, X))
                return True
            except Exception as e:
                last = e
        print("%s✗ 连不上 AT Agent (7001)%s" % (R, X))
        print("%s  %s%s" % (D, last, X))
        print("%s  提示：先在板子上跑 sh /tmp/start_at_agent.sh%s" % (D, X))
        return False

    def send(self, payload):
        if not self.f:
            return None
        try:
            self.f.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
            self.f.flush()
            line = self.f.readline()
            if not line:
                return None
            return json.loads(line.decode("utf-8", "replace"))
        except Exception as e:
            print("%s✗ 请求失败: %s%s" % (R, e, X))
            return None


def cmd_at(cli, cmd):
    lower = cmd.upper()
    if any(k in lower for k in DANGER_KEYS):
        print("%s⚠ 这条会改变射频/承载状态：%s%s" % (Y, cmd, X))
        ans = input("%s  确认发送? [y/N] %s" % (Y, X)).strip().lower()
        if ans not in ("y", "yes"):
            print("%s已取消%s" % (D, X))
            return
    resp = cli.send({"action": "at", "cmd": cmd})
    if not resp:
        print("%s✗ 无响应%s" % (R, X))
        return
    out = (resp.get("out") or "").strip()
    meta = resp.get("meta") or {}
    if out:
        for ln in out.splitlines():
            print("  " + ln)
    else:
        print("%s  (空响应)%s" % (D, X))
    print("%s  [%s %sms]%s" % (D, meta.get("method", "?"), meta.get("elapsed_ms", "?"), X))


def cmd_probe(cli):
    print("%s体检中…%s" % (D, X))
    resp = cli.send({"action": "probe"})
    if not resp:
        print("%s✗ 无响应%s" % (R, X))
        return
    print("%s通     道: %s%s" % (B, resp.get("port"), X))
    for r in resp.get("results", []):
        out = " ".join((r.get("out") or "").split())
        out = out.replace("AT response:", "").strip()
        print("  %s%-10s%s %s" % (Y, r.get("label"), X, out or "(空)"))


def cmd_radio(cli):
    cmd_at(cli, "AT+CFUN?")


def brief(cli, cmds):
    for c in cmds:
        resp = cli.send({"action": "at", "cmd": c})
        if resp:
            out = " ".join((resp.get("out") or "").split()).replace("AT response:", "").strip()
            print("  %s%-14s%s %s" % (B, c, X, out or "(空)"))


def main():
    os.system("")
    print("%s╔══════════════════════════════════════════╗" % B)
    print("║   RG660MK AT 终端   (输入 help 看用法)   ║")
    print("╚══════════════════════════════════════════╝%s" % X)

    cli = Client()
    if not cli.connect():
        input("回车退出")
        return

    while True:
        try:
            raw = input("%s%s AT> %s" % (G, cli.host, X)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not raw:
            continue

        low = raw.lower()
        if low in ("quit", "exit", "q"):
            break
        if low in ("help", "?", "h"):
            print(HELP)
        elif low in ("p", "probe"):
            cmd_probe(cli)
        elif low == "s":
            brief(cli, ["AT+CSQ", "AT+C5GREG?"])
        elif low == "n":
            brief(cli, ["AT+CFUN?", "AT+C5GREG?", "AT+CGACT?"])
        elif low == "r":
            cmd_at(cli, "AT+CFUN?")
        elif low == "board":
            cli.connect()
        elif low.startswith("c "):
            cmd_at(cli, raw[2:].strip())
        elif raw.upper().startswith("AT"):
            cmd_at(cli, raw)
        else:
            cmd_at(cli, raw)   # Agent 侧仍按 AT 处理，返回错误也直观

    try:
        cli.sock.close()
    except Exception:
        pass
    print("%s已退出%s" % (D, X))


if __name__ == "__main__":
    main()
