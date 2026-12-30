"""Read-only preflight for the RG660MK lamp."""
import json
import subprocess
import sys
import time
from pathlib import Path

def check():
    data = json.loads(Path("/tmp/bulb_health.json").read_text())
    age = int(time.monotonic()) - data["sample"]
    mem = next(int(x.split()[1]) for x in Path("/proc/meminfo").read_text().splitlines()
               if x.startswith("MemAvailable:"))
    print("采样距今 %ds，稳定状态 %s，最新探测 %s，可用内存 %.1f MiB" %
          (age, data["state"], data["detail"], mem / 1024))
    if not 0 <= age <= 75 or mem <= 300 * 1024:
        print("采样过期或可用内存不足，跳过 Matter 检查")
        return False
    p = subprocess.run([sys.executable, "/data/ai_cpe/smarthome.py", "status"],
                       timeout=30, stdout=subprocess.PIPE, text=True)
    r = json.loads(p.stdout)
    fields = {v["code"]:v["value"] for v in r.get("result", [])}
    print("驱动 %s，Matter %s，灯开关 %s，缓存年龄 %s" %
          (fields.get("driver"),r.get("matter_status"),fields.get("switch_led"),
           str(r["state_cache_age_s"])+"s" if r.get("state_cache_age_s") is not None else "无缓存标记"))
    return (p.returncode == 0 and r.get("success") and r.get("live")
            and fields.get("driver") == "matter" and r.get("matter_status") == "confirmed"
            and not fields.get("proxy") and data["state"] == data["raw"] == "online"
            and data["count"] >= 2 and (r.get("state_cache_age_s") or 0) < 60)

if __name__ == "__main__":
    try:
        ok = check()
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired, StopIteration) as e:
        print("检查异常", type(e).__name__)
        ok = False
    print("预检通过" if ok else "预检未通过")
    sys.exit(0 if ok else 1)
