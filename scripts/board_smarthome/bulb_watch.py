"""RG660MK network reachability. Never change lamp power or AP association."""
import json
import subprocess
import sys
import time
from pathlib import Path

MAC = IPV4 = IPV6 = None
ROOT = Path("/data/ai_cpe")
LOG = ROOT / "logs/bulb_watch.log"
STATE = Path("/tmp/bulb_state")
INFO = Path("/tmp/bulb_health.json")
LAST = Path("/tmp/bulb_autorun_ts")


def read(path, default=""):
    try:
        return path.read_text().strip()
    except OSError:
        return default


def write(path, value):
    tmp = path.with_suffix(".new")
    tmp.write_text(value + "\n")
    tmp.replace(path)


def log(msg):
    try:
        with LOG.open("a") as f:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, file=f)
        if LOG.stat().st_size > 131072:
            write(LOG, "\n".join(read(LOG).splitlines()[-500:]))
    except OSError:
        print(msg, file=sys.stderr)


def run(*args, timeout=3):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout, text=True)
        return p.returncode, p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None, ""


def probe():
    rc, sta = run("hostapd_cli", "-i", "ra0", "sta", MAC)
    if rc != 0:
        return "unknown", "hostapd_error"
    if sta == "FAIL":
        return "offline", "absent"
    if not sta.lower().startswith(MAC) or "flags=" not in sta:
        return "unknown", "invalid_sta"
    if "[ASSOC]" not in sta:
        return "offline", "unassociated"
    v4 = run("ping", "-c1", "-W1", IPV4)[0]
    if v4 == 0:
        return "online", "ipv4"
    v6 = run("ping6", "-I", "br-lan", "-c1", "-W1", IPV6)[0]
    if v6 == 0:
        return "online", "ipv6_only"
    if v4 == v6 == 1:
        return "wifi_only", "no_echo"
    return "unknown", "probe_error"


def advance(old, sample, now):
    gap = now - old.get("sample", now)
    if gap > 75 or gap < 0:
        old = {"state": old["state"]}
    state = old["state"]
    count = old.get("count", 0) + 1 if sample == old.get("raw") else 1
    if sample != "unknown" and count >= 2:
        state = sample
    since = old["since"] if count > 1 else now
    warn = sample == "wifi_only" and now - since >= 300 and not old.get("warned")
    return dict(state=state, sample=now, raw=sample, count=count, since=since,
                warned=warn or (count > 1 and old.get("warned", False))), warn


def autorun():
    now = int(time.time())
    if now - int(read(LAST, "0") or 0) < 600:
        return
    token = read(ROOT / "demo/data/demo-token")
    if not token:
        return
    write(LAST, str(now))
    rc, ack = run("curl", "-s", "-m", "8", "-H", "X-Demo-Token: " + token,
                  "-H", "Content-Type: application/json", "-d", "{}",
                  "http://127.0.0.1:8099/run", timeout=10)
    log("AUTORUN rc=%s %s" % (rc, ack[:120]))


def tick():
    try:
        old = json.loads(read(INFO, "{}"))
    except ValueError:
        old = {}
    prev = old["state"] = read(STATE, "unknown")
    sample, detail = probe()
    now = int(time.monotonic())
    mem = next((int(x.split()[1]) for x in read(Path("/proc/meminfo")).splitlines()
                if x.startswith("MemAvailable:")), 0)
    data, warn = advance(old, sample, now)
    state = data["state"]
    low = mem < 150 * 1024
    data.update(detail=detail, available_kb=mem, low=low, timestamp=int(time.time()))
    if state != prev:
        write(STATE, state)
        log(prev + " -> " + state)
    if now - old.get("sample", now) > 75:
        log("GAP %ds" % (now - old["sample"]))
    if warn:
        log("WARN 连续五分钟已关联但双栈 ping 无响应，请核对 Matter 读回与供电")
    if low != old.get("low", False):
        log("MEM low=%s available_kb=%d" % (low, mem))
    data["heartbeat"] = old.get("heartbeat", -120)
    if detail != old.get("detail") or now - data["heartbeat"] >= 120:
        log("%s raw=%s %s available_kb=%d" % (state, sample, detail, mem))
        data["heartbeat"] = now
    write(INFO, json.dumps(data))
    if state == "online" and prev in ("wifi_only", "offline"):
        if mem > 300 * 1024:
            autorun()
        else:
            log("AUTORUN skipped: low memory")


if __name__ == "__main__":
    MAC, IPV4, IPV6 = (ROOT / "tools/bulb-target.conf").read_text().lower().split()
    while True:
        tick()
        if "--loop" not in sys.argv:
            break
        time.sleep(30)
