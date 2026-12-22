#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总 Hermes token 用量与人民币费用（模组 + 笔记本两套库），供看板展示。

- 今日：当天 00:00 起
- 近 30 天：今天往前 29 天
- 口径沿用 hermes-usage-stats 技能：用量=input+output，cache 单列，峰谷价按消息时刻加权
- 输出 /data/ai_cpe/token_stats.json
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

USAGE = "/home/jedyying/work_cpe_board/tools/usage_stats.py"
PY = "/usr/bin/python3"
LOCAL_DB = "/home/jedyying/.hermes/state.db"
OUT = "/tmp/token_stats_local.json"

# 设备端 ssh 是 dropbear 客户端：不支持 -o 选项（-o BatchMode=yes 会直接报错），
# 用 -y（自动接受 host key）+ -T（不分配 tty），公钥在 /root/.ssh/id_ed25519_hermes。
KEY = "/root/.ssh/id_ed25519_hermes"
REMOTE_USER = "jedyying"
# 笔记本 LAN IP 由 DHCP 下发会变（曾 .244 → .212），优先从本机 DHCP 租约里按 MAC 取。
LAPTOP_MAC = "00:e0:4c:55:75:98"
LAPTOP_FALLBACK = "192.168.1.212"
ZT_FALLBACK = "172.25.25.240"   # 无网线（ZeroTier）

REMOTE_PY = "/usr/bin/python3"
REMOTE_SCRIPT = "/home/jedyying/work_cpe_board/tools/usage_stats.py"
REMOTE_DBS = []
SECOND_LOCAL = "/home/jedyying/.hermes/profiles/phicoteklegacy/state.db"


def laptop_ip():
    """从本机 dnsmasq 租约里按 MAC 找笔记本当前 IP。"""
    try:
        with open("/tmp/dhcp.leases", encoding="utf-8", errors="ignore") as f:
            for line in f:
                p = line.split()
                if len(p) >= 4 and p[1].lower() == LAPTOP_MAC:
                    return p[2]
    except OSError:
        pass
    return LAPTOP_FALLBACK


def _port_open(host, port=22, timeout=1.5):
    import socket
    try:
        sk = socket.create_connection((host, port), timeout=timeout)
        sk.close()
        return True
    except Exception:
        return False


def _best_laptop_ip():
    lan = laptop_ip()
    if _port_open(lan):
        return lan
    if _port_open(ZT_FALLBACK):
        return ZT_FALLBACK
    return lan


def run_local(db, start):
    r = subprocess.run([PY, USAGE, db, start], capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-200:])
    return json.loads(r.stdout.strip().splitlines()[-1])


def run_remote(db, start):
    cmd = "%s %s %s %s" % (REMOTE_PY, REMOTE_SCRIPT, db, start)
    ssh = ["ssh", "-y", "-T", "-i", KEY, "%s@%s" % (REMOTE_USER, _best_laptop_ip())]
    r = subprocess.run(ssh + [cmd], capture_output=True, text=True, timeout=180,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-200:])
    return json.loads(r.stdout.strip().splitlines()[-1])


def merge(items):
    tot_use = 0.0
    tot_cost = 0.0
    tot_cache = 0.0
    ok = 0
    for d in items:
        if not isinstance(d, dict) or not d.get("ok"):
            continue
        ok += 1
        t = d.get("tot") or {}
        tot_use += float(t.get("inp", 0)) + float(t.get("out", 0))
        tot_cache += float(t.get("cache", 0))
        tot_cost += float(t.get("cost", 0))
    return {"tokens": round(tot_use), "cache_tokens": round(tot_cache),
            "cny": round(tot_cost, 2), "sources_ok": ok}


def _usable(db, label, res):
    """本地库若损坏直接跳过，不在结果里留假数据（板上 state.db 长期 malformed）。"""
    if not os.path.exists(db):
        res["errors"].append("%s local %s 不存在" % (label, db))
        return False
    try:
        import sqlite3
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        c.execute("select count(*) from session_model_usage").fetchone()
        c.close()
        return True
    except Exception as e:
        res["errors"].append("%s local %s 不可用: %s" % (label, db, str(e)[:60]))
        return False


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    start30 = (datetime.now() - timedelta(days=29)).strftime("%Y-%m-%d")
    ip = laptop_ip()
    res = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "laptop_ip": ip,
           "today": None, "m30": None, "errors": []}

    for label, start in (("today", today), ("m30", start30)):
        items = []
        for db in [LOCAL_DB]:
            if not _usable(db, label, res):
                continue
            try:
                items.append(run_local(db, start))
            except Exception as e:
                res["errors"].append("%s local %s" % (label, str(e)[:80]))
        for db in ([SECOND_LOCAL] if SECOND_LOCAL else []):
            if not os.path.exists(db) or not _usable(db, label, res):
                continue
            try:
                items.append(run_remote(db, start))
            except Exception as e:
                res["errors"].append("%s remote %s" % (label, str(e)[:80]))
        res[label] = merge(items)
        res[label]["window_start"] = start

    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
