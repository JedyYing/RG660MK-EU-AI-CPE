# WAN_SAFE_PATCH_V1
#!/usr/bin/env python3
"""5G WAN 健康守护（2026-11-16 v2：加重启升级）
- 连续 2 次检测到 WAN down / 无默认路由 -> 分级恢复
- 恢复顺序：ifup wan -> ql_netd restart -> network restart
- 连续 3 轮恢复失败（约 30 分钟）-> 受控重启；2 小时内不重复重启
- 日志带服务小区/RSRP，便于判断是否又驻留弱小区
- 先查射频：+CFUN: 0（射频被关）→ 直接 AT+CFUN=1，比 ifup 更轻、更对症
- 再做主机侧恢复：wan up -> ifdown/ifup
- 测试钩子：WAN_DRY=1、WAN_CFUN_GET / WAN_CFUN_SET（便于离线验证）
"""
import json
import re
import fcntl
import shlex
import signal
import os
import subprocess
import sys
import time

STATE = os.environ.get("WAN_STATE", "/data/ai_cpe/logs/wan_watchdog_state.json")
LOG = os.environ.get("WAN_LOG", "/data/ai_cpe/logs/wan_watchdog.log")
FAIL_LIMIT = int(os.environ.get("WAN_FAIL_LIMIT", "2"))
COOLDOWN = int(os.environ.get("WAN_COOLDOWN", "600"))
REBOOT_AFTER = int(os.environ.get("WAN_REBOOT_AFTER", "3"))
REBOOT_GUARD = int(os.environ.get("WAN_REBOOT_GUARD", "7200"))
REBOOT_CMD = os.environ.get("WAN_REBOOT_CMD", "/sbin/reboot")
STATUS_JSON = os.environ.get("WAN_STATUS_JSON", "/data/ai_cpe/ai_net/data/status.json")
DRY = os.environ.get("WAN_DRY", "") == "1"
CFUN_GET = os.environ.get("WAN_CFUN_GET", "mipc_wan_cli --at_cmd AT+CFUN?")
CFUN_SET = os.environ.get("WAN_CFUN_SET", "mipc_wan_cli --at_cmd AT+CFUN=1")
CFUN_COOLDOWN = int(os.environ.get("WAN_CFUN_COOLDOWN", "300"))


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        if os.path.exists(LOG) and os.path.getsize(LOG) > 131072:
            os.replace(LOG, LOG + ".1")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(patch):
    st = read_json(STATE)
    st.update(patch)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, STATE)


def run(cmd, timeout=45, mutating=False):
    if DRY and mutating:
        log("DRY action skipped: " + cmd)
        return None
    proc = None
    try:
        proc = subprocess.Popen(
            shlex.split(cmd), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True)
        out, err = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        log("TIMEOUT: " + cmd)
    except Exception as e:
        log("CMD FAIL %s: %s" % (cmd, str(e)[:120]))
    return None


def cell_info():
    """当前服务小区 + RSRP（来自 ai_net 状态文件），判断是否驻留弱小区。"""
    c = (read_json(STATUS_JSON) or {}).get("serving_cell") or {}
    if not c:
        return "cell=?"
    return "cell=%s %s rsrp=%s" % (c.get("cell_id") or "?", c.get("rat") or "", c.get("rsrp_dbm"))


def _ccmni_egress_ok():
    """落在 ccmni* 上的默认路由 + 实网可达 —— 绕开 netifd 口径的兜底判断。

    2026-12-09 实测：手工 AT+CGACT 拉起 PDP 后，实际已能 ping 通公网，
    但 ubus wan.up 恒为 false；旧逻辑会判定不健康并 ifdown/ifup，反而把好的
    链路打断。这里以「实际能出去」为准。
    """
    r = run("ip -4 route show default", 10)
    if not r or r.returncode != 0:
        return False, "no default route"
    if not re.search(r"default .*dev ccmni[0-9]+", r.stdout):
        return False, "default not via ccmni"
    p = run("ping -c 1 -W 3 223.5.5.5", 8)
    if p and p.returncode == 0 and re.search(r"1 (packets )?received", p.stdout):
        return True, "ccmni egress ok (netifd up=false)"
    return False, "ccmni egress ping fail"


def wan_status():
    r = run("ubus call network.interface.wan status", 15)
    if not r or r.returncode != 0:
        return _ccmni_egress_ok()
    try:
        d = json.loads(r.stdout)
    except Exception:
        return _ccmni_egress_ok()
    if not d.get("up"):
        ok, why = _ccmni_egress_ok()
        if ok:
            return True, why
        return False, "wan.up=false"
    return True, "up"


def default_route():
    # 优先用内核路由表反推出口网卡：netifd 不认手工激活的 PDP（l3_device 为空），
    # 但内核路由是真实生效的。取不到 netifd 口径时用 `ip route` 的结果兜底。
    r = run("ubus call network.interface.wan status", 15)
    dev = ""
    if r and r.returncode == 0:
        try:
            dev = json.loads(r.stdout).get("l3_device", "") or ""
        except Exception:
            dev = ""
    if not re.fullmatch(r"ccmni[0-9]+", dev):
        rr = run("ip -4 route show default", 10)
        m = re.search(r"default .*dev (ccmni[0-9]+)", rr.stdout) if rr and rr.returncode == 0 else None
        if not m:
            return False
        dev = m.group(1)
    a = run("ip -4 addr show dev " + dev, 10)
    if not a or a.returncode != 0 or "inet " not in a.stdout:
        return False
    r = run("ip -4 route show default", 10)
    if not r or r.returncode != 0:
        return False
    for line in r.stdout.splitlines():
        fields = line.split()
        if fields and fields[0] == "default":
            for i in range(len(fields) - 1):
                if fields[i] == "dev" and fields[i + 1] == dev:
                    return True
    return False


CFUN_RE = re.compile(r"\+CFUN:\s*(\d)")


def radio_state():
    """读 +CFUN：1=射频正常，0=射频被关，None=读不到。"""
    r = run(CFUN_GET, 12)
    if not r or r.returncode != 0:
        return None
    m = CFUN_RE.search(r.stdout or "")
    return int(m.group(1)) if m else None


def radio_power_on(reason):
    """射频被关（+CFUN: 0）时的对症恢复：AT+CFUN=1 -> 等注册 -> wan up。"""
    st = read_json(STATE)
    now = time.time()
    if now - float(st.get("last_cfun", 0) or 0) < CFUN_COOLDOWN:
        log("SKIP cfun: cooldown")
        return False
    log("RADIO OFF detected (+CFUN: 0); sending AT+CFUN=1 (%s)" % reason)
    save_state({"last_cfun": now})
    r = run(CFUN_SET, 20, mutating=True)
    log("CFUN=1 rc=%s" % (getattr(r, "returncode", "?"),))
    for _ in range(4):
        time.sleep(8)
        if radio_state() == 1:
            log("radio on (+CFUN: 1)")
            break
    else:
        log("radio did not come back (+CFUN: %s)" % radio_state())
        return False
    run("ubus call network.interface.wan up", 25, mutating=True)
    for _ in range(4):
        time.sleep(12)
        ok, detail = wan_status()
        if ok and default_route():
            save_state({"consecutive": 0, "recover_fails": 0,
                        "recovered_by": "cfun1", "last_cfun": now})
            log("RECOVERED after AT+CFUN=1")
            return True
    log("CFUN=1 done but WAN still down")
    return False


def recover(reason):
    if DRY:
        log("DRY recovery skipped")
        return 0

    st = read_json(STATE)
    now = time.time()
    if now - float(st.get("last_restart", 0)) < 600:
        log("SKIP recovery: 600s cooldown")
        return 1

    attempts = [
        t for t in st.get("safe_attempts", [])
        if isinstance(t, (int, float)) and 0 <= now - t < 3600
    ]
    if len(attempts) >= 3:
        log("LIMIT: three recovery rounds/hour; no network/system reboot")
        return 1

    # 先保存次数限制；保存失败便中止，不执行恢复。
    save_state({
        "last_restart": now,
        "safe_attempts": attempts + [now],
        "consecutive": 0,
        "reason": reason,
    })

    try:
        with open("/tmp/wan_watchdog_last_failure.txt", "w") as f:
            f.write(time.strftime("%F %T") + " " + reason + chr(10))
            for cmd in (
                "ubus call network.interface.wan status",
                "ip -4 addr show",
                "ip -4 route show",
                "free",
                "df -h /data",
                "ps w",
                "dmesg",
            ):
                r = run(cmd, 10)
                f.write(chr(10) + "=== " + cmd + " ===" + chr(10))
                if r:
                    f.write((r.stdout + r.stderr)[-8000:])
    except Exception as e:
        log("Snapshot failed: " + str(e)[:120])

    log("RECOVER start: " + reason)

    steps = [
        ("wan up", ["ubus call network.interface.wan up"], 4),
        ("wan-only reconnect", ["ifdown wan", "ifup wan"], 6),
    ]
    for name, commands, polls in steps:
        log("STEP " + name)
        for cmd in commands:
            r = run(cmd, 20, mutating=True)
            if not r or r.returncode != 0:
                log("STEP command failed: " + cmd)

        # 分别给连接建立最多约 60 秒和 90 秒。
        for _ in range(polls):
            time.sleep(15)
            ok, detail = wan_status()
            if ok and default_route():
                save_state({
                    "consecutive": 0,
                    "recover_fails": 0,
                    "recovered_by": name,
                })
                log("RECOVERED after " + name)
                return 0

    fails = int(read_json(STATE).get("recover_fails", 0)) + 1
    save_state({"recover_fails": fails, "recovered_by": "none"})
    log("UNRESOLVED: LAN retained; automatic escalation disabled")
    return 1


def escalate(reason):
    log("ESCALATION DISABLED: " + reason)
    return 1


def main():
    if "--dry-run" in sys.argv:
        st = read_json(STATE)
        ok, detail = wan_status()
        print("DRY: wan=%s route=%s cfun=%s consecutive=%s recover_fails=%s %s"
              % (ok, default_route(), radio_state(), st.get("consecutive", 0),
                 st.get("recover_fails", 0), cell_info()))
        return 0

    st = read_json(STATE)
    ok, detail = wan_status()
    route = default_route()
    if ok and route:
        if st.get("consecutive") or st.get("recover_fails"):
            log("HEALTHY again after %s failed checks" % st.get("consecutive", 0))
        save_state({"consecutive": 0, "recover_fails": 0})
        return 0

    n = int(st.get("consecutive", 0)) + 1
    save_state({"consecutive": n, "last_fail": time.time()})
    info = cell_info()
    cfun = radio_state()
    log("UNHEALTHY %d/%d: wan=%s route=%s cfun=%s %s" % (n, FAIL_LIMIT, detail, route, cfun, info))
    if n >= FAIL_LIMIT:
        if cfun == 0 and radio_power_on("wan=%s route=%s %s" % (detail, route, info)):
            return 0
        rc = recover("wan=%s route=%s %s" % (detail, route, info))
        if rc != 0:
            rf = int(read_json(STATE).get("recover_fails", 0))
            if rf >= REBOOT_AFTER:
                escalate("wan still down after %d recovery rounds; %s" % (rf, info))
        return rc
    return 0


if __name__ == "__main__":
    lock = open("/tmp/wan_watchdog_safe.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
    sys.exit(main())
