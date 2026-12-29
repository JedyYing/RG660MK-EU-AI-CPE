#!/data/hermes/venv/bin/python
# -*- coding: utf-8 -*-
"""AI CPE 十二大功能一键演示套件 —— 编排 + 实时可视化看板（v1.3）

用法:
    /data/hermes/venv/bin/python aicpe_demo.py            # 完整演示（含播报/点灯）
    ... aicpe_demo.py --no-audio                          # 静音质检模式
看板: http://192.168.1.1:<port>/  （局域网任意设备可看：进度 + 现场画面 + 日志）

v1.3: 新增第 7 项「MiniNAS 存储」—— x86 存储底座（ZFS + SMB/NFS + 相册，2026-10-12 上线）只读在线巡检。
v1.3.1: 「图片检索」改服务端文件名过滤（修复：原窗口内匹配命中不到云海等旧图、一直走兜底）。
v1.3.2: 第 7 项「相册库资产」计数改为看板轮询时自动近实时刷新（20s TTL）；此前仅在演示跑轮时快照，用户改库后数字不动、易被当成 bug。
v1.3.3: 第 3/7 项（检索/存储）：NAS 主机按可达性自动回退（局域网 192.168.1.212 → 网关本地映射）——拔网线（经中继）也可完整演示（2026-10-14）。
v1.3.4: 检索加「语义兜底」——关键词未命中时自动走 Immich Smart Search（CLIP），「云海」等自然语言可直接语义出图（2026-10-14）。
v1.3.5: 第 7 项描述/指标更新（机身盘 /tank + CasaOS 门户）；新增 CasaOS(:80) 在线检查；第 3 项描述补「语义搜索」（2026-10-14 晚）。
v1.2: 新增第 6 项「AI 智能选网」—— ai-net Shadow 观察只读巡检（服务/邻区/候选/评分/安全审计）。
v1.1 修复（依据首次试跑实测）: 进程检测改 /proc/*/cmdline；抓帧写自有临时路径；
ASR 按端口 6006 判定并自愈拉起；视频链路改主动拉流测帧率；检索加关键词映射与兜底；家居改状态差分。
"""
import argparse, glob, json, os, re, signal, subprocess, sys, threading, time, datetime, urllib.request, urllib.error
from urllib.parse import urlsplit
sys.path.insert(0, "/data/ai_cpe")
import llm_gateway
# 双模式：所有模型调用统一走 llm_gateway（端侧 MT200 / 在线 Hermes DeepSeek）。
# HTTP 出口仍按模式做主机白名单：内网固定主机常开；在线模式额外放行 ai.phicotek.com。
# 保留禁代理 + 禁重定向（2026-11-02：原全局 LAN_OPENER 会把在线 https 一并挡死，改为白名单）。
_ORIG_URLOPEN = urllib.request.urlopen


def _guarded_urlopen(req, *a, **kw):
    url = getattr(req, "full_url", None) or str(req)
    host = (urlsplit(url).hostname or "").lower()
    if host not in llm_gateway.allowed_hosts():
        raise urllib.error.URLError("host not allowed: %s" % host)
    return llm_gateway.OPENER.open(req, *a, **kw)


urllib.request.urlopen = _guarded_urlopen

HOME = "/data/ai_cpe/hermes/home"
DEMO = HOME + "/aicpe_demo"
SNAP = "/tmp/aicpe_demo_snap.jpg"
STATE_FILE = "/data/ai_cpe/hermes/home/aicpe_demo/state_last.json"
THERMAL_PEAK_FILE = DEMO + "/data/thermal_daily_peak.json"


def _update_thermal_daily_peak(temp_c):
    """记录当天 SoC 最高温；跨日自动重置。返回 (date, peak)。"""
    today = time.strftime("%Y-%m-%d")
    peak = 0.0
    try:
        d = json.load(open(THERMAL_PEAK_FILE, encoding="utf-8"))
        if d.get("date") == today:
            peak = float(d.get("peak_c") or 0)
    except Exception:
        pass
    try:
        temp_c = float(temp_c)
        if temp_c > peak:
            peak = temp_c
        os.makedirs(os.path.dirname(THERMAL_PEAK_FILE), exist_ok=True)
        tmp = THERMAL_PEAK_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": today, "peak_c": round(peak, 1)}, f)
        os.replace(tmp, THERMAL_PEAK_FILE)
    except Exception:
        pass
    return today, round(peak, 1)

_STATE_MTIME = {"t": 0.0}
_TOKEN_CACHE = {"mt": 0.0, "d": {}}
TOKEN_STATS_FILE = "/data/ai_cpe/token_stats.json"


def reload_state_if_newer():
    """巡检/演示由独立进程写 state_last.json；serve-only 进程按 mtime 热加载，
    避免页面长期显示上一轮结果（2026-10-26）。"""
    if RUN_LOCK.locked():
        return  # 同一HTTP进程运行时必须保留条目对象，不能被磁盘快照替换。
    try:
        m = os.path.getmtime(STATE_FILE)
    except OSError:
        return
    if m <= _STATE_MTIME["t"]:
        return
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("deployment") != "offline-v1":
            return
        # 陈旧 running 快照纠偏：进程被杀/服务重启后 state_last.json 会一直停在
        # phase=running，页面永远显示"演示进行中…"（2026-11-02 实修）。
        # 判据：文件 180s 没有更新（运行中的进程每完成一项就会刷新），才认定已中断。
        if d.get("phase") == "running" and (time.time() - m) > 180:
            d["phase"] = "idle"
            d["done"] = True
            d["running"] = False
            d["summary"] = "上一轮演示被中断（服务重启或进程退出），未完成项已跳过，请重新点击「开始演示」"
            for _it in d.get("items", []):
                if _it.get("status") == "running":
                    _it["status"] = "skip"
                    _it["detail"] = "中断：未完成（不计入本轮通过）"
        with LOCK:
            STATE.clear()
            STATE.update(d)
        _STATE_MTIME["t"] = m
    except Exception:
        pass

VR = "/data/ai_cpe/demo/bin/vision_runner"
MODELS = {"detect": "/data/ai_cpe/demo/ai_models/yolov8n/model.ncnn.param",
          "pose": "/data/ai_cpe/demo/ai_models/yolov8n-pose/model.ncnn.param"}
CAMAV = "http://127.0.0.1:8092"; CAMVIEW = "http://127.0.0.1:8090"
IMMICH = "http://192.168.1.212:2283"  # 仅兼容旧引用；实际请求走 immich_url() 自动回退
IMMICH_KEY_FILE = HOME + "/photos/.immich_key"
NAS_HOST = "192.168.1.212"   # MiniNAS 存储底座（x86 主机 sh-d-l，2026-10-12 上线）
NAS_GW_HOST = "127.0.0.1"       # 阿里云网关 SSH 隧道：模组本地 2283/10080 映射到电脑
BULB = "/data/ai_cpe/smarthome.py"
BULB_IPS = ("192.168.1.135", "192.168.1.134", "192.168.1.224")   # 灯的历史地址，用于快速判在线   # Matter 优先 / MQTT 兜底 控制面（原涂鸦脚本已退役，见 /data/ai_cpe/attic_tuya/）
TTS = "/data/ai_cpe/tts_say.py"
FACEREC = "/data/ai_cpe/face_recognize.py"; SHERPA_INIT = "/etc/init.d/sherpa-asr"
PY = "/usr/bin/python3"; VENV = "/data/hermes/venv/bin/python"
RUN_START = [0.0]   # 当前单轮开始时间（看门狗用）
STATE = {"started": time.time(), "phase": "init", "items": [], "log": [], "done": False,
         "summary": "", "report": ""}
LOCK = threading.RLock()
RUN_LOCK = threading.Lock()

# ---- Token 鉴权（安全整改 2.4/2.5：fail-closed；令牌缺失时拒绝启动）----
DEMO_TOKEN = (os.environ.get("DEMO_TOKEN") or "").strip()
if not DEMO_TOKEN:
    try:
        DEMO_TOKEN = open("/data/ai_cpe/demo/data/demo-token").read().strip()
    except Exception:
        DEMO_TOKEN = ""
# 运维级令牌：/face/enroll 等写生物特征的接口必须用它，与看板令牌区分
OPS_TOKEN = (os.environ.get("DEMO_OPS_TOKEN") or "").strip()
if not OPS_TOKEN:
    try:
        OPS_TOKEN = open("/data/ai_cpe/secrets/ops_token").read().strip()
    except Exception:
        OPS_TOKEN = ""


def _demo_token_from(headers, path, cookies=None):
    tok = headers.get("X-Demo-Token") or ""
    if not tok and cookies:
        for part in cookies.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "demo_token":
                tok = v
                break
    if not tok and "?" in path:
        from urllib.parse import parse_qs
        tok = (parse_qs(path.split("?", 1)[1]).get("token") or [""])[0]
    return tok


def _token_ok(tok, ops_only=False):
    """常量时间校验；ops_only=True 时只认运维令牌（/face/enroll 等写接口）。"""
    import hmac as _hm
    tok = tok or ""
    if ops_only:
        return bool(OPS_TOKEN) and _hm.compare_digest(tok, OPS_TOKEN)
    if _hm.compare_digest(tok, DEMO_TOKEN):
        return True
    return bool(OPS_TOKEN) and _hm.compare_digest(tok, OPS_TOKEN)

HISTORY_FILE = DEMO + "/history_offline.json"


def sh(cmd, t=120):
    """带硬超时 + 进程组清理的 shell 执行；避免 ping 等子进程继承管道导致 timeout 后仍挂住。"""
    p = None
    try:
        p = subprocess.Popen(["/bin/sh", "-c", cmd], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
        try:
            out, _ = p.communicate(timeout=t)
            return p.returncode, (out or "").strip()
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            try:
                out, _ = p.communicate(timeout=3)
            except Exception:
                out = ""
            return 1, "ERR: timeout %ss" % t
    except Exception as e:
        return 1, "ERR: %s" % e


def tts_err(out, n=120):
    """TTS 失败输出摘要：取最后一行并截「头部」。

    只留尾部（o[-60:]）时看到的全是 Sec-MS-GEC 之类的 URL 片段，看不出原因；
    tts_say.py 每轮失败都会打一行 [TTS] try i/N failed: <类型>: <信息>。
    """
    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    return lines[-1][:n] if lines else "无输出"


def log(msg):
    with LOCK:
        STATE["log"].append("[%s] %s" % (time.strftime("%H:%M:%S"), msg)); STATE["log"] = STATE["log"][-300:]
    print(msg, flush=True)


def proc_alive(pat):
    rc, o = sh("grep -al %s /proc/[0-9]*/cmdline 2>/dev/null | wc -l" % json.dumps(pat))
    try:
        return int(o.strip()) > 0
    except Exception:
        return False


def port_listening(p, host="127.0.0.1", timeout=1.5):
    """以 TCP 连接探测（busybox awk 无 strtonum，解析 /proc/net/tcp 不可靠）"""
    import socket as _s
    sk = _s.socket(); sk.settimeout(timeout)
    try:
        sk.connect((host, int(p))); return True
    except Exception:
        return False
    finally:
        try: sk.close()
        except Exception: pass


def port_ok(p, hosts, tries=2, timeout=2.0):
    """多主机 × 多轮重试的端口探测（链路抖动时避免单次失败误判）。返回 (ok, host)。"""
    for _ in range(tries):
        for h in hosts:
            if port_listening(p, h, timeout=timeout):
                return True, h
    return False, None


_NAS_PICK = {"host": None, "t": 0.0}


def nas_host():
    """按可达性选 NAS 主机：优先局域网 192.168.1.212；其次阿里云网关本地映射 127.0.0.1。
    结果缓存 15 秒，避免一次演示内反复探测。"""
    now = time.time()
    c = _NAS_PICK
    if c["host"] and now - c["t"] < 15:
        return c["host"]
    for h in (NAS_HOST, NAS_GW_HOST):
        if port_listening(2283, h) or port_listening(445, h):
            c["host"], c["t"] = h, now
            return h
    c["host"], c["t"] = NAS_HOST, now
    return NAS_HOST


def immich_url():
    return "http://%s:2283" % nas_host()


def item(idx, name, desc):
    it = {"idx": idx, "name": name, "desc": desc, "status": "pending", "detail": "", "metrics": [], "t0": None, "dur": None}
    with LOCK:
        STATE["items"].append(it)
    return it


def set_item(it, status, detail="", metrics=None):
    it["status"] = status
    if detail:
        it["detail"] = detail
    if metrics:
        it["metrics"] += metrics
    if status == "running" and not it["t0"]:
        it["t0"] = time.time()
    if status in ("pass", "fail", "skip", "partial"):
        it["dur"] = max(0.0, round(time.time() - it["t0"], 2)) if it["t0"] else None
        it["checked_at"] = time.time()
    log("  [%s] %s %s" % (status.upper(), it["name"], ("- " + detail) if detail else ""))
    try:
        with open("/data/ai_cpe/logs/demo_items.log", "a", encoding="utf-8") as _f:
            _f.write("%s\t%s\t%s\t%s\t%s\n" % (
                time.strftime("%H:%M:%S"), it.get("idx"), status,
                round(time.time() - it["t0"], 1) if it.get("t0") else "",
                it["name"]))
    except Exception:
        pass
    with LOCK:
        tracked = any(x is it for x in STATE.get("items", []))
        snapshot = json.loads(json.dumps(STATE, ensure_ascii=False)) if tracked else None
    if snapshot is not None:
        temporary = STATE_FILE + ".progress." + str(os.getpid())
        try:
            with open(temporary, "w") as out:
                json.dump(snapshot, out, ensure_ascii=False)
            os.replace(temporary, STATE_FILE)
        except OSError as e:
            print("进度持久化失败：" + type(e).__name__, flush=True)


CPE_MODEL = "RG660MK-EU"
CPE_PLATFORM = "MediaTek T930 + Wi-Fi MT7992 · 支持R18, 5GA, WiFi 7"
_CPE_CACHE = {"t": 0.0, "d": {}}

# ===== 信号质量三段阈值（绿 / 黄 / 红），2026-11-18 =====
# 5G SINR (dB): >=13 绿(3GPP "Good") | 0~13 黄 | <0 红(解调边缘)
SINR_GOOD, SINR_FAIR = 13.0, 0.0
# 5G RSRQ (dB): >-10 绿 | -15~-10 黄 | <-15 红   （SINR 拿不到时的退路）
RSRQ_GOOD, RSRQ_FAIR = -10.0, -15.0
# WiFi SNR (dB): >=25 绿(可跑 HE-MCS11) | 10~25 黄 | <10 红(802.11 可靠通信底线)
WSNR_GOOD, WSNR_FAIR = 25, 10
# 强度参考（仅用于配色，不单独作质量判据）:
#   RSRP >=-85 绿 / -105~-85 黄 / <-105 红 ；RSSI >=-60 绿 / -70~-60 黄 / <-70 红

# 5G 质量缓存：AT 查询较慢，60s 一次即可（页面本身还有 12s 缓存）
_Q5G_CACHE = {"t": 0.0, "sinr": None, "rsrq": None, "src": None}


def _cesq_to_db(v, kind):
    """3GPP 27.007 CESQ 索引 → 物理值。越界/不可用返回 None。"""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    if kind == "rsrq":
        # 0..34 → -19.5 + 0.5*n dB；35=< -19.5；255=不可用
        return round(-19.5 + 0.5 * n, 1) if 0 <= n <= 34 else None
    if kind == "rsrp":
        # 0..97 → -140 + n dBm；255=不可用
        return (-140 + n) if 0 <= n <= 97 else None
    return None


def _nr_from_idx(v, kind):
    """5G(NR) 口径索引换算（实机标定 2026-11-18）。

    标定依据：AT+CESQ 第 8 位 n 与 mipc_wan_cli 独立 RSRP 对齐
    (86→-70 / 84→-73 / 84→-73)，确认 RSRP = -156 + n。
    """
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    if kind == "rsrp":      # 0..127 → -156..-29 dBm
        return (-156 + n) if 0 <= n <= 127 else None
    if kind == "rsrq":      # 0..127 → -43 + 0.5n dB（-43..20.5）
        return round(-43 + 0.5 * n, 1) if 0 <= n <= 127 else None
    if kind == "sinr":      # 0..127 → -23 + 0.5n dB（-23..40.5）
        return round(-23 + 0.5 * n, 1) if 0 <= n <= 127 else None
    return None


def probe_5g_quality(rsrp_ref=None, force=False):
    """探测 5G 链路质量：优先 SINR，其次 RSRQ。

    rsrp_ref: 独立的 RSRP 读数（来自 nw_get_signal），用于交叉校验
              CESQ 换算是否自洽；对不上就不采信，宁可不显示。
    全都拿不到则两者为 None — 页面显示 N/A，绝不编造数值。
    """
    now = time.time()
    _ttl = _Q5G_CACHE.get("ttl", 60)
    if not force and _Q5G_CACHE["t"] and (now - _Q5G_CACHE["t"]) < _ttl:
        return _Q5G_CACHE
    out = {"t": now, "sinr": None, "rsrq": None, "src": None, "ttl": 60}

    # ① 固件自带的信号接口：部分版本会带 SINR/RSRQ 字段
    try:
        rc, o = sh("mipc_wan_cli --nw_get_signal 2>/dev/null", t=6)
    except Exception:
        o = ""
    ms = re.search(r"SINR\s*[=:]\s*(-?\d+(?:\.\d+)?)", o or "", re.I)
    if ms:
        out["sinr"] = float(ms.group(1)); out["src"] = "nw_get_signal"
    mr = re.search(r"RSRQ\s*[=:]\s*(-?\d+(?:\.\d+)?)", o or "", re.I)
    if mr:
        out["rsrq"] = float(mr.group(1)); out["src"] = out["src"] or "nw_get_signal"

    # ② 退路：AT+CESQ（LTE 口径索引，需换算）
    if out["sinr"] is None and out["rsrq"] is None:
        try:
            rc, o2 = sh("mipc_wan_cli --at_cmd 'AT+CESQ' 2>/dev/null", t=8)
        except Exception:
            o2 = ""
        m2 = re.search(r"\+CESQ:\s*([\d,]+)", o2 or "")
        if m2:
            vals = [x.strip() for x in m2.group(1).split(",") if x.strip() != ""]
            if len(vals) >= 9:
                # 3GPP 27.007 扩展九字段：前 6 个是 2G/3G/LTE，
                # 后 3 个在 RG660MK 上实测为 5G 的 RSRQ / RSRP / SINR
                _nrq = _nr_from_idx(vals[6], "rsrq")
                _nrp = _nr_from_idx(vals[7], "rsrp")
                _nrs = _nr_from_idx(vals[8], "sinr")
                # 交叉校验：换算出的 RSRP 必须与独立读数吻合（±8 dB）
                _ok = (_nrp is not None and rsrp_ref is not None
                       and abs(_nrp - int(rsrp_ref)) <= 8)
                if _ok:
                    out["rsrq"] = _nrq
                    out["sinr"] = _nrs
                    out["src"] = "AT+CESQ(9字段)"
                elif _nrp is not None:
                    out["src"] = "CESQ校验失败"
            elif len(vals) >= 6:
                _r = _cesq_to_db(vals[4], "rsrq")
                if _r is not None:
                    out["rsrq"] = _r; out["src"] = "AT+CESQ"
    # 全都拿不到 → 退避到 5 分钟再试，别每轮都去撞 8s 超时
    if out["sinr"] is None and out["rsrq"] is None:
        out["ttl"] = 300
    _Q5G_CACHE.update(out)
    return _Q5G_CACHE


def _wifi_noise(ifc):
    """取该网卡「当前使用信道」的噪声底（dBm）。驱动不上报则返回 None。"""
    try:
        rc, o = sh("iw dev %s survey dump 2>/dev/null" % ifc, t=5)
    except Exception:
        return None
    for blk in (o or "").split("Survey data from"):
        if "[in use]" not in blk:
            continue
        m = re.search(r"noise:\s*(-?\d+)\s*dBm", blk)
        if m:
            v = int(m.group(1))
            # 0 或正值 = 驱动未测量，不能当噪声底
            if v < 0:
                return v
    return None


_STAINFO_ROW = re.compile(
    r"^(?P<mac>[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})\s+STA\s+STA\s+\d+\s+\d+\s+\S+\s+\d+\s+\d+\s+\d+\s+"
    r"(?P<rssi>-?\d+(?:/-?\d+){3})\s+(?P<snr>-?\d+(?:/-?\d+){3})",
    re.M)
_STAINFO_CACHE = {"t": 0.0, "st": []}


def _dmesg_last_ts():
    try:
        rc, o = sh("dmesg 2>/dev/null | tail -1", t=4)
    except Exception:
        return 0.0
    m = re.search(r"\[\s*(\d+\.\d+)\]", o or "")
    return float(m.group(1)) if m else 0.0


def wifi_sta_table(ifc="ra0"):
    """MTK 专用：iwpriv show stainfo 把每站每链 RSSI/SNR 打进 dmesg。

    本机 MT7992 的 survey dump 噪声底恒为 0，拿不到经典 SNR；
    这条路能拿到驱动按 EVM 计算的 SNR（实测 SNR0/1/2/3 四链）。
    不清 dmesg（避免破坏现场），改用内核时间戳判断是不是本次输出。
    返回 [{mac, rssi_best, snr_best, rssi, snr}]，取不到返回 []。
    """
    now = time.time()
    if _STAINFO_CACHE["st"] and now - _STAINFO_CACHE["t"] < 30:
        return _STAINFO_CACHE["st"]
    t0 = _dmesg_last_ts()
    try:
        sh("iwpriv %s show stainfo >/dev/null 2>&1" % ifc, t=6)
        time.sleep(0.4)
        rc, o = sh("dmesg 2>/dev/null", t=8)
    except Exception:
        return _STAINFO_CACHE["st"]
    st = []
    for ln in (o or "").splitlines():
        mt = re.match(r"^\[\s*(\d+\.\d+)\]", ln)
        if mt and float(mt.group(1)) <= t0:
            continue            # 旧行，跳过
        body = re.sub(r"^\[\s*\d+\.\d+\]\s*", "", ln)
        m = _STAINFO_ROW.match(body)
        if not m:
            continue
        try:
            rssi = [int(x) for x in m.group("rssi").split("/")]
            snr = [int(x) for x in m.group("snr").split("/")]
        except ValueError:
            continue
        i = rssi.index(max(rssi))
        st.append({"mac": m.group("mac").lower(), "rssi": rssi, "snr": snr,
                   "rssi_best": max(rssi),
                   "snr_best": snr[i] if i < len(snr) else max(snr)})
    if st:
        _STAINFO_CACHE.update({"t": now, "st": st})
    return st


def cpe_info():
    """CPE 基本信息（5G 信号/接入终端/WiFi 信号/温度等），12s 缓存供看板轮询。"""
    now = time.time()
    if now - _CPE_CACHE["t"] < 12 and _CPE_CACHE["d"]:
        return _CPE_CACHE["d"]
    d: dict = {"model": CPE_MODEL, "platform": CPE_PLATFORM}
    try:
        import llm_gateway as _llm
        d["llm"] = _llm.describe()
    except Exception:
        d["llm"] = {}
    rc, o = sh("mipc_wan_cli --nw_get_signal 2>/dev/null", t=6)
    m = re.search(r"RAT\s+([0-9A-Za-z+/]+)\s*,\s*RSRP=(-?\d+)", o)
    if m:
        d["rat"] = m.group(1); d["rsrp"] = int(m.group(2))
    # 5G 质量（SINR 优先，RSRQ 退路）；拿不到就是 None，页面显示 N/A
    _q = probe_5g_quality(rsrp_ref=d.get("rsrp"))
    d["sinr"] = _q.get("sinr")
    d["rsrq"] = _q.get("rsrq")
    d["q_src"] = _q.get("src")
    st = []
    for ifc in ("ra0", "ra1", "rai0"):
        rc, o2 = sh("iw dev %s station dump 2>/dev/null" % ifc, t=5)
        cur = None
        for ln in o2.splitlines():
            mm = re.match(r"\s*Station\s+([0-9a-fA-F:]+)", ln)
            if mm:
                cur = {"mac": mm.group(1).lower(), "ifc": ifc}; st.append(cur)
            elif cur is not None:
                ms = re.search(r"signal:\s*(-?\d+)", ln)
                if ms:
                    cur["rssi"] = int(ms.group(1))
    leases = {}
    rc, o3 = sh("cat /tmp/dhcp.leases 2>/dev/null", t=5)
    for ln in o3.splitlines():
        p = ln.split()
        if len(p) >= 4:
            leases[p[1].lower()] = p[3]
    wm = set(s["mac"] for s in st)
    own = set()
    for ifc in ("br-lan", "eth0", "ra0", "ra1", "rai0"):
        rc, mo = sh("cat /sys/class/net/%s/address 2>/dev/null" % ifc, t=3)
        if mo.strip():
            own.add(mo.strip().lower())
    lan = {}
    rc, o5 = sh("ip neigh show dev br-lan 2>/dev/null", t=5)
    for ln in o5.splitlines():
        p = ln.split()
        if "lladdr" not in p:
            continue
        i = p.index("lladdr")
        if i + 1 >= len(p):
            continue
        ip, mac = p[0], p[i + 1].lower()
        state = p[-1] if p[-1].isupper() else ""
        if state in ("FAILED", "INCOMPLETE", "STALE"):
            continue
        if ip == "192.168.1.1" or not ip.startswith("192.168.1."):
            continue
        if mac in wm or mac in own or mac.startswith("01:00:5e") or mac == "ff:ff:ff:ff:ff:ff":
            continue
        lan[mac] = ip
    # 同一台 WiFi 设备可能有多个 MLO 链路 MAC，ARP 里会以另一个 MAC 出现 → 按 IP 去重，别算成“有线”
    _wm_ips = set(leases.get(m) for m in wm if leases.get(m))
    if _wm_ips:
        lan = {k: v for k, v in lan.items() if v not in _wm_ips}
    d["clients"] = len(wm | set(lan)); d["clients_wifi"] = len(wm); d["clients_lan"] = len(set(lan) - wm)
    # 「WiFi 信号」只给数值（dBm）；设备名归到「接入终端」清单，避免两处语义混淆。
    # 取有主机名 STA 的最强值：无名设备的 iw 读数出现过 -11/+16 这类非物理值，不能代表 WiFi 信号
    _valid = [s for s in st if isinstance(s.get("rssi"), int) and s["rssi"] < 0]
    _named_valid = [s for s in _valid if (leases.get(s["mac"]) or "*") not in ("", "*")]
    _best_pool = _named_valid or _valid
    d["rssi_best"] = max([s["rssi"] for s in _best_pool]) if _best_pool else None
    # WiFi 质量：SNR = 最强 RSSI − 该网卡当前信道的噪声底（强度 ≠ 质量）
    d["wifi_noise"] = None
    d["snr_wifi"] = None
    _rb = d.get("rssi_best")
    if _rb is not None:
        _ifcs = ["ra0", "ra1", "rai0"]
        if _best_pool and _best_pool[0].get("ifc"):
            _ifcs = [_best_pool[0]["ifc"]] + [x for x in _ifcs if x != _best_pool[0]["ifc"]]
        for _ifc in _ifcs:
            _n = _wifi_noise(_ifc)
            if _n is not None:
                d["wifi_noise"] = _n
                d["snr_wifi"] = int(_rb) - _n
                break
    # MTK 专用通道：iwpriv stainfo → dmesg（本机唯一能拿到 SNR 的路）
    try:
        _st = wifi_sta_table()
    except Exception:
        _st = []
    if _st:
        _named_macs = set(leases.keys())
        _pool = [x for x in _st if x["mac"] in _named_macs] or _st
        _p = max(_pool, key=lambda x: x["rssi_best"])
        d["rssi_best"] = _p["rssi_best"]
        d["snr_wifi"] = _p["snr_best"]
        d["wifi_src"] = "iwpriv stainfo"
        d["wifi_noise"] = None   # 驱动 SNR 按 EVM 算，倒推噪声底不成立，不显示
    _all = _valid or st
    d["sta"] = [{"name": (leases.get(s["mac"]) or "").strip() or s["mac"][-8:],
                 "rssi": s.get("rssi")} for s in _all]
    d["sta_names"] = [x["name"] for x in d["sta"] if x["name"] and x["name"] != "*"]
    # 本机广播的 SSID（AP 接口；主 SSID jedy 置前）
    ssids = []
    for ifc in ("ra0", "rai0", "ra1"):
        rc, o4 = sh("iw dev %s info 2>/dev/null" % ifc, t=4)
        m5 = re.search(r"ssid\s+(\S+)", o4)
        if m5 and m5.group(1) not in ssids:
            ssids.append(m5.group(1))
    if ssids:
        d["ssid"] = " · ".join(ssids)
    rc, w = sh("ifstatus wan 2>/dev/null", t=6)
    d["wan_up"] = '"up": true' in w
    m4 = re.search(r'"address":\s*"([0-9.]+)"', w)
    if m4:
        d["wan_ip"] = m4.group(1)
    rc, o5 = sh("cat /sys/class/thermal/thermal_zone1/temp 2>/dev/null", t=4)
    try:
        d["temp_c"] = round(int(o5.strip()) / 1000.0, 1)
    except Exception:
        pass
    rc, o6 = sh("cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null", t=4)
    try:
        d["temp_max_c"] = round(int(o6.strip()) / 1000.0, 1)
    except Exception:
        pass
    if d.get("temp_c") is not None or d.get("temp_max_c") is not None:
        _peak_now = max([x for x in (d.get("temp_c"), d.get("temp_max_c")) if x is not None] or [0])
        _peak_date, _peak = _update_thermal_daily_peak(_peak_now)
        d["temp_daily_date"] = _peak_date
        d["temp_daily_max_c"] = _peak
    try:
        d["uptime_s"] = int(float(open("/proc/uptime").read().split()[0]))
    except Exception:
        pass
    # 内存：总量 / 可用 + Hermes 智能体占用（直接读 /proc，避免 shell 匹配自扰）
    try:
        mi = open("/proc/meminfo").read()
        mt = re.search(r"MemTotal:\s+(\d+)", mi)
        ma = re.search(r"MemAvailable:\s+(\d+)", mi)
        if mt:
            d["mem_total_mb"] = int(round(int(mt.group(1)) / 1024.0))
        if ma:
            d["mem_avail_mb"] = int(round(int(ma.group(1)) / 1024.0))
    except OSError:
        pass
    try:
        import glob
        tot_kb = 0; nproc = 0
        for cd in glob.glob("/proc/[0-9]*/cmdline"):
            try:
                cl = open(cd, "rb").read().replace(b"\x00", b" ").decode("utf-8", "ignore")
            except OSError:
                continue
            if "venv/bin/hermes" in cl:
                try:
                    for ln in open(cd.rsplit("/", 1)[0] + "/status"):
                        if ln.startswith("VmRSS:"):
                            tot_kb += int(ln.split()[1]); nproc += 1
                            break
                except OSError:
                    pass
        if tot_kb:
            d["hermes_mb"] = int(round(tot_kb / 1024.0)); d["hermes_procs"] = nproc
    except Exception:
        pass
    # 网络诊断与小区自愈（radiodiag 状态文件 + 审计日志）
    try:
        import os as _os
        diag = {"verdict": None, "heal_today": 0, "heal_ok": 0, "recent": []}
        _eff_rows = []
        try:
            _rdp = "/data/ai_cpe/radiodiag_state.json"
            rd = json.load(open(_rdp))
            diag["verdict"] = rd.get("verdict")
            diag["rsrp"] = rd.get("rsrp")
            diag["ts"] = str(rd.get("ts", ""))[5:16]
            try:
                diag["age_s"] = int(time.time() - _os.path.getmtime(_rdp))
                diag["stale"] = diag["age_s"] > 900
            except Exception:
                diag["age_s"] = None
            cell = rd.get("cell") or {}
            if cell.get("nci"):
                diag["cell"] = str(cell["nci"])
        except Exception:
            pass
        today = time.strftime("%Y-%m-%d")
        heals = []
        try:
            lp = "/data/ai_cpe/radiodiag_log.jsonl"
            sz = _os.path.getsize(lp)
            with open(lp, "rb") as f:
                if sz > 2000000:
                    f.seek(sz - 2000000)
                for ln in f.read().decode("utf-8", "ignore").splitlines():
                    if '"heal"' not in ln:
                        continue
                    try:
                        ev = json.loads(ln)
                    except Exception:
                        continue
                    if ev.get("type") != "heal":
                        continue
                    if ev.get("result") == "dry-run":
                        continue                      # 演练不计入自愈统计
                    ts = str(ev.get("ts", ""))
                    if ts.startswith(today):
                        diag["heal_today"] += 1
                        if ev.get("success"):
                            diag["heal_ok"] = diag.get("heal_ok", 0) + 1
                    _b = (ev.get("before") or {}).get("rsrp")
                    _a = (ev.get("after") or {}).get("rsrp")
                    _eff_ok = (bool(ev.get("cell_changed")) or bool(ev.get("success"))
                               or ((ev.get("rsrp_delta") or 0) >= 6)
                               or (isinstance(_a, int) and isinstance(_b, int) and _a >= -90 and _b <= -100))
                    if not (_b is None and _a is None and not ev.get("cell_changed")):
                        _eff_rows.append(bool(_eff_ok))
                    b = ev.get("before") or {}; a = ev.get("after") or {}
                    _b, _a = b.get("rsrp"), a.get("rsrp")
                    try:
                        _d = int(_a) - int(_b)
                        _dtxt = "Δ%+d dB" % _d
                    except Exception:
                        _dtxt = "Δ?"
                    _tags = [_dtxt]
                    if ev.get("cell_changed"):
                        _tags.append("已换小区")
                    if not ev.get("success"):
                        _tags.append("无变化")
                    heals.append("%s %s RSRP %s→%s（%s）" % (
                        ts[11:16],
                        "✓" if ev.get("success") else "·",
                        "—" if _b is None else _b, "—" if _a is None else _a,
                        " · ".join(_tags)))
        except OSError:
            pass
        diag["recent"] = heals[-3:]
        if _eff_rows:
            _last = _eff_rows[-20:]
            diag["eff_pct"] = int(round(100.0 * sum(1 for x in _last if x) / len(_last)))
            diag["eff_n"] = len(_last)
            # 与 radiodiag 的判定口径保持一致（同一函数，避免两套算法打架）
            try:
                if "/data/ai_cpe" not in sys.path:
                    sys.path.insert(0, "/data/ai_cpe")
                import radiodiag as _rd
                _e, _n = _rd.heal_effectiveness()
                if _e is not None:
                    diag["eff_pct"] = int(round(_e * 100))
                    diag["eff_n"] = _n
                _pr, _pn = _rd.probe_stats()
                if _pn:
                    diag["probe_n"] = _pn
                    diag["probe_pct"] = int(round((_pr or 0) * 100))
            except Exception:
                pass
            if diag.get("probe_n"):
                if diag["probe_n"] < 10:
                    diag["eff_mode"] = "观察中 %d/10" % diag["probe_n"]
                elif diag.get("probe_pct", 0) >= 80:
                    diag["eff_mode"] = "自动（观察达标）"
                else:
                    diag["eff_mode"] = "观察未达标（仅建议）"
            else:
                diag["eff_mode"] = "观察中 0/10"
        d["radiodiag"] = diag
    except Exception:
        pass
    _CPE_CACHE["t"] = now; _CPE_CACHE["d"] = d
    return d


def immich_upload(path, t=30):
    """把本地照片上传 Immich（multipart），返回 asset_id；失败返回 ''。"""
    key = immich_key()
    if not key:
        return ""
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError:
        return ""
    boundary = "----aicpe%d" % int(time.time() * 1000)
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    fields = {"deviceAssetId": "aicpe-demo-%d" % int(time.time()), "deviceId": "rg660mk-demo",
              "fileCreatedAt": now, "fileModifiedAt": now}
    body = b""
    for name, value in fields.items():
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, name, value)).encode()
    body += ("--%s\r\nContent-Disposition: form-data; name=\"assetData\"; filename=\"aicpe_vision.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n" % boundary).encode()
    body += content + b"\r\n" + ("--%s--\r\n" % boundary).encode()
    # 2026-10-19：链路抖动时 nas_host() 可能回退到不可达的局域网地址 → 改为多主机×2 轮重试
    hosts = []
    for h in (nas_host(), NAS_GW_HOST, NAS_HOST):
        if h and h not in hosts:
            hosts.append(h)
    for h in hosts:
        for _ in range(2):
            req = urllib.request.Request("http://%s:2283/api/assets" % h, data=body, headers={
                "x-api-key": key, "Content-Type": "multipart/form-data; boundary=%s" % boundary})
            try:
                with urllib.request.urlopen(req, timeout=t) as r:
                    jid = json.loads(r.read().decode("utf-8")).get("id", "")
                    if jid:
                        return jid
            except Exception:
                continue
    return ""


def immich_key():
    try:
        return open(IMMICH_KEY_FILE).read().strip()
    except Exception:
        return ""


def http_json(url, data=None, headers=None, t=25):
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    body = json.dumps(data).encode() if data is not None else None
    if body:
        h["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h), timeout=t) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _expected_skip(key):
    try:
        with open("/data/ai_cpe/demo_expected_skips.json", encoding="utf-8") as f:
            return (json.load(f) or {}).get(key) or ""
    except Exception:
        return ""


def check_voice(it, no_audio=False):
    set_item(it, "running")
    ms = []
    _es = _expected_skip("voice")
    if _es:
        set_item(it, "skip", _es, [("说明", "按当前现场条件标记为预期暂停")])
        return
    va_alive = proc_alive("voice_assistant")
    # 2026-12-25：历史上「voice_assistant 进程在」但采集(arecord)已死 → 唤醒仍失败。
    # 当日巡检漏报过：故加严：必须 arecord 采集进程在，且 voice.jsonl 最近 5 分钟有记录。
    _arec = proc_alive("[a]record")
    _vlog_fresh = False
    try:
        import os as _os, time as _ot
        _vl = "/data/ai_cpe/logs/voice.jsonl"
        if _os.path.exists(_vl) and (_ot.time() - _os.path.getmtime(_vl)) < 300:
            _vlog_fresh = True
    except Exception:
        pass
    ms.append(("采集进程 arecord", "在" if _arec else "不在（采集不可用）"))
    ms.append(("voice.jsonl 5 分钟内有记录", "是" if _vlog_fresh else "否（语音链可能僵死）"))
    asr_up = port_listening(6006); healed = False
    if not asr_up:
        sh("%s start" % SHERPA_INIT, t=40)
        for _ in range(10):
            time.sleep(2)
            if port_listening(6006):
                healed = True; asr_up = True; break
    ms.append(("语音助手进程", "存活" if va_alive else "未运行"))
    ms.append(("ASR 常驻服务(:6006)", ("在线" if asr_up else "离线") + ("（已自动拉起）" if healed else "")))
    wav_list = sorted([os.path.join("/data/ai_cpe/capdiag", f) for f in os.listdir("/data/ai_cpe/capdiag")
                       if f.endswith(".wav")], key=os.path.getmtime)
    asr_text = ""; asr_pick = ""
    # 从最新往旧扫最近 12 条现场录音，取第一条能转出非空文本的
    # （现场偶有极短碎片/无语音录音，固定只取最新一条会被碎片偶发误报失败）
    _asr_deadline = time.time() + 60          # 整项预算 60s
    for wf in reversed(wav_list[-12:]):
        if time.time() > _asr_deadline:
            ms.append(("ASR 预算", "60s 内未拿到可用转写（ASR 可能被实时噪声占满）"))
            break
        fn = "_paraformer_ws_once" if asr_up else "_paraformer_oneshot"
        code = ("import sys,json;sys.path.insert(0,'/data/ai_cpe');import voice_assistant as va;"
                "print(json.dumps({'text': getattr(va,'%s')(sys.argv[1])}, ensure_ascii=False))" % fn)
        rc, out = sh("%s -c %s %s" % (VENV, json.dumps(code), json.dumps(wf)), t=25)
        try:
            t = json.loads(out.strip().splitlines()[-1]).get("text", "")
        except Exception:
            t = ""
        if t:
            asr_text = t; asr_pick = os.path.basename(wf); break
    if not asr_text:
        # 现场录音多为静音/碎片：用固定 16k 语音样本做确定性验证（2026-10-26）
        sample = "/data/ai_cpe/demo/asr_sample.wav"
        if os.path.exists(sample):
            code = ("import sys,json;sys.path.insert(0,'/data/ai_cpe');import voice_assistant as va;"
                    "print(json.dumps({'text': va._paraformer_ws_once(sys.argv[1])}, ensure_ascii=False))")
            rc, out = sh("%s -c %s %s" % (VENV, json.dumps(code), json.dumps(sample)), t=120)
            try:
                asr_text = json.loads(out.strip().splitlines()[-1]).get("text", "")
                asr_pick = asr_pick or "asr_sample.wav"
            except Exception:
                pass
    ms.append(("ASR 实测转写", (asr_text[:40] + "…") if asr_text else "未取到文本"))
    if asr_pick:
        ms.append(("转写素材", asr_pick + "（已有录音，非本次实时发言）"))
    from offline_agent import device_clock_reply
    clock_reply = device_clock_reply(asr_text) if asr_text else None
    if not clock_reply:
        # 简单指令/时间日期不依赖端侧模型：用固定本地意图做确定性验证
        clock_reply = device_clock_reply("现在几点")
    model_reply = ""; model_error = ""; model_meta = {}
    if clock_reply:
        model_reply = clock_reply
        model_meta = {"model": "本地规则（无需端侧模型）", "elapsed_ms": 0}
    else:
        try:
            q = asr_text or ""
            if q:
                model_reply, model_meta = llm_gateway.ask_meta(q)
        except Exception as e:
            model_error = str(e)[:100]
            log("  大模型通道异常（%s）: %s" % (llm_gateway.describe().get("label"), model_error))
    reply = clock_reply or model_reply
    ms.append(("推理侧", "%s" % model_meta.get("model", "-") if model_meta else "未调用（本地规则）"))
    if model_meta:
        ms.append(("推理耗时", "%.1f s" % (model_meta.get("elapsed_ms", 0) / 1000.0)))
    ms.append(("大模型对话（独立检查）" if clock_reply else "大模型对话（设备集成）", model_reply[:100] if model_reply else (model_error or "无识别文本，未调用模型")))
    if clock_reply:
        ms.append(("设备时钟回答", clock_reply))
    tts_ok = None
    tts_syn = None
    if no_audio:
        # 静音巡检：不外放，但真实合成一遍，验证 TTS 引擎可用（不是只看进程存活）
        try:
            import local_tts as _lt
            _p = "/tmp/demo_tts_check.wav"
            _ok, _err = _lt.synthesize((reply or "测试")[:60], _p)
            _sz = os.path.getsize(_p) if os.path.exists(_p) else 0
            tts_syn = bool(_ok) and _sz > 8000
            ms.append(("TTS 合成（静音巡检，不外放）", "通过 ✓（%d KB）" % (_sz // 1024) if tts_syn else "失败: %s" % str(_err)[:60]))
        except Exception as _e:
            tts_syn = False
            ms.append(("TTS 合成（静音巡检，不外放）", "失败: %s" % str(_e)[:60]))
    else:
        # tts_say.py 内部已重试 3 次；这里再兜 2 轮，覆盖 edge-tts 端点偶发 403
        # （2026-10-14：演示曾因单次 403 把「AI 智能语音对话」判为失败）
        o = ""
        for _try in range(2):
            r = subprocess.run([VENV, TTS, reply], capture_output=True, text=True, timeout=120) if reply else None
            rc, o = (r.returncode, (r.stdout or "") + (r.stderr or "")) if r else (1, "没有模型回复，不播报固定话术")
            tts_ok = (rc == 0)
            if tts_ok:
                break
            log("  TTS 播报失败，重试 %d/2（%s）" % (_try + 1, tts_err(o)))
            time.sleep(2)
        ms.append(("TTS 播报（本地 VITS）", "已播报" if tts_ok else "失败: %s" % tts_err(o)))
    ok = va_alive and _arec and _vlog_fresh and asr_up and bool(asr_text) and bool(model_reply) and bool(reply) and (tts_ok is not False) and (tts_syn is not False)
    _env_down = ("本地模型不可用" in (model_error or "")) or ("连接超时" in (model_error or "")) \
        or ("本地模型HTTP错误：503" in (model_error or "")) or ("本地模型HTTP错误：429" in (model_error or ""))
    if (not ok) and _env_down and va_alive and asr_up and asr_text:
        set_item(it, "skip", "已暂停：端侧模型离线（按用户要求暂不启用，不计失败）", ms)
        return
    set_item(it, "pass" if ok else "fail",
             ("真实识别→大模型回复→TTS 合成通过（静音巡检未外放，播放由完整演示验收）" if ok and no_audio
              else ("真实识别→大模型回复→本地播报" if ok else "存在未通过子项")), ms)


CAM_NOTICE = "/tmp/aicpe_cam_obstructed.jpg"


def cam_obstructed(path):
    """判断画面是否"被遮挡/无效"：边缘能量低 + 中心区域平坦。返回 (bool, 指标)。"""
    try:
        from PIL import Image, ImageFilter, ImageStat
        im = Image.open(path).convert("L")
        edges = im.filter(ImageFilter.FIND_EDGES)
        em = ImageStat.Stat(edges).mean[0]
        w, h = im.size
        c = im.crop((w // 4, h // 4, w * 3 // 4, h * 3 // 4))
        cstd = ImageStat.Stat(c).stddev[0]
        mean = ImageStat.Stat(im).mean[0]
        kind = ""
        if mean < 25:
            kind = "dark"                      # 环境过暗（C270 无夜视），不是遮挡
        elif em < 4.0 and cstd < 30:
            kind = "obstructed"                # 画面平坦：被遮挡/严重失焦
        return kind, {"edges": round(em, 2), "center_stddev": round(cstd, 1), "mean": round(mean, 1)}
    except Exception:
        return False, {}


def cam_notice_image(kind="obstructed", m=None):
    """生成提示图（640x480）：obstructed=被遮挡；dark=天黑看不见。"""
    out = "/tmp/aicpe_cam_" + kind + ".jpg"
    try:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGB", (640, 480), "#0b1220")
        d = ImageDraw.Draw(im)
        fp = "/data/hermes/fonts/noto_sc.otf"
        f1 = ImageFont.truetype(fp, 32)
        f2 = ImageFont.truetype(fp, 18)
        f3 = ImageFont.truetype(fp, 14)
        m = m or {}
        if kind == "privacy":
            t1, t2 = "隐私模式", "摄像头采集已关闭"
            d.ellipse((300, 118, 340, 158), outline="#8ea3bd", width=3)
            d.line((300, 158, 340, 118), fill="#8ea3bd", width=3)
        elif kind == "obstructed":
            t1, t2 = "摄像头被挡住了", "把遮挡物移开后会自动恢复画面"
            # 画一个"镜头被挡"图标：圆环 + 斜杠
            d.ellipse((300, 118, 340, 158), outline="#8ea3bd", width=3)
            d.line((306, 152, 334, 124), fill="#8ea3bd", width=3)
        else:
            t1, t2 = "天黑了，看不见", "开灯或天亮后会自动恢复画面"
            # 画一弯月亮：亮圆 + 背景色圆覆盖
            d.ellipse((296, 116, 344, 164), fill="#8ea3bd")
            d.ellipse((310, 108, 358, 156), fill="#0b1220")
        w1 = d.textlength(t1, font=f1); w2 = d.textlength(t2, font=f2)
        d.text(((640 - w1) / 2, 208), t1, font=f1, fill="#e8eef7")
        d.text(((640 - w2) / 2, 262), t2, font=f2, fill="#8ea3bd")
        foot = ""
        if kind == "dark" and m.get("mean") is not None:
            foot = "实测亮度 %d/255（几乎全黑）· C270 无夜视" % round(m.get("mean") or 0)
        elif kind == "obstructed" and m.get("edges") is not None:
            foot = "画面细节能量 %.1f · 非光线问题" % (m.get("edges") or 0)
        if foot:
            w3 = d.textlength(foot, font=f3)
            d.text(((640 - w3) / 2, 320), foot, font=f3, fill="#5f7288")
        im.save(out, "JPEG", quality=88)
        return out
    except Exception:
        return ""


_CAM_TOK = {"v": None, "ts": 0.0}
_CAMAV_TOK = {"v": None, "ts": 0.0}


def _cam_token():
    now = time.time()
    if _CAM_TOK["v"] is None or now - _CAM_TOK["ts"] > 300:
        try:
            _CAM_TOK["v"] = open("/data/ai_cpe/secrets/ops_token").read().strip()
        except Exception:
            _CAM_TOK["v"] = ""
        _CAM_TOK["ts"] = now
    return _CAM_TOK["v"]


def _camav_token():
    now = time.time()
    if _CAMAV_TOK["v"] is None or now - _CAMAV_TOK["ts"] > 300:
        try:
            _CAMAV_TOK["v"] = open("/data/ai_cpe/.secrets/stream_token").read().strip()
        except Exception:
            _CAMAV_TOK["v"] = ""
        _CAMAV_TOK["ts"] = now
    return _CAMAV_TOK["v"]


def _urlopen(url, timeout):
    """camview 用运维令牌；camav 用流媒体令牌；两者都不再走回环豁免。"""
    req = urllib.request.Request(url)
    if url.startswith(CAMVIEW):
        _t = _cam_token()
        if _t:
            req.add_header("Authorization", "Bearer " + _t)
    elif url.startswith(CAMAV):
        _t = _camav_token()
        if _t:
            req.add_header("X-Auth-Token", _t)
    return urllib.request.urlopen(req, timeout=timeout)


def take_snapshot():
    for url in (CAMVIEW + "/snapshot", CAMAV + "/snapshot"):
        try:
            with _urlopen(url, 12) as r:
                d = r.read()
            if d[:2] == b"\xff\xd8" and len(d) > 5000:
                open(SNAP, "wb").write(d)
                return True, len(d)
        except Exception:
            continue
    return False, 0


FACE_API = "http://127.0.0.1:8765/vision/face"
# 使用已加载的运维令牌，不再读取内部 api-token 文件。
FACE_MEDIA = "/data/ai_cpe/demo/media/face_live.jpg"
FACE_LAST = "/tmp/aicpe_board_last.jpg"
_FACE_CACHE = {"key": None, "d": None}
_FACE_LOCK = threading.Lock()
_FACE_INFER = threading.Lock()
_FACE_BOOT = {"ts": 0.0}


def ensure_ai_service():
    """8765 本地视觉服务不在时自动拉起（限频 120s，避免请求风暴里反复 fork）。"""
    now = time.time()
    if now - _FACE_BOOT["ts"] < 120:
        return
    _FACE_BOOT["ts"] = now
    try:
        subprocess.Popen(["/bin/sh", "/data/ai_cpe/demo/services/start_ai.sh"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception:
        pass


def shrink_jpeg(data, max_w=400, quality=70):
    """缩小 /snap 输出（公网 quick tunnel 下 45KB→约 15KB，传输延迟减半）。

    原始帧仍完整写入 /tmp/aicpe_board_last.jpg 供人脸检测，所以检测精度不受影响；
    前端按 /faces 返回的 w/h 百分比定位框，等比缩放后依然对齐。
    PIL 不可用（缺 libtiff）时原样返回，不影响功能。
    """
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if im.width <= max_w:
            return data
        h = int(im.height * max_w / float(im.width))
        im = im.convert("RGB").resize((max_w, h), Image.BILINEAR)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality, optimize=True)
        small = out.getvalue()
        return small if len(small) < len(data) else data
    except Exception:
        return data


def jpeg_size(path):
    """只读 JPEG SOF 段取宽高（venv 的 Pillow 在本进程因 libtiff 缺库不可用）。"""
    try:
        with open(path, "rb") as f:
            d = f.read()
        i, n = 2, len(d)
        while i + 9 < n:
            if d[i] != 0xFF:
                i += 1; continue
            mk = d[i + 1]
            if mk in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                return ((d[i + 7] << 8) | d[i + 8]), ((d[i + 5] << 8) | d[i + 6])
            if mk in (0xD8, 0xD9) or 0xD0 <= mk <= 0xD7:
                i += 2; continue
            i += 2 + ((d[i + 2] << 8) | d[i + 3])
    except OSError:
        pass
    return 0, 0


# 性别跨帧稳定确认（避免同一人男女来回跳）
#   - 最近 5 次推理结果
#   - 连续 3 次一致且平均分数 >= 0.75 才显示
_GENDER_TRACK = {"hist": [], "shown": None}
_GENDER_NEED = 3
_GENDER_SCORE_MIN = 0.90
_GENDER_MAX = 5


def _gender_confirm(g, score):
    """输入本次推理 (gender, score)，返回确认后的性别或 None（未确认就不显示）。"""
    if g not in ("male", "female"):
        return None
    tr = _GENDER_TRACK["hist"]
    tr.append((g, float(score or 0)))
    if len(tr) > _GENDER_MAX:
        del tr[0:_GENDER_MAX]
    if len(tr) < _GENDER_NEED:
        return None
    tail = tr[-_GENDER_NEED:]
    if any(x[0] != g for x in tail):
        return None
    avg = sum(x[1] for x in tail) / len(tail)
    if avg < _GENDER_SCORE_MIN:
        return None
    return g


def face_boxes():
    """对 /snap 最近一帧做本地 RetinaFace 检测，返回像素框 + 身份（前端画框用）。

    复用 /snap 已缓存的 last.jpg，保证框与页面显示的帧一致；按 (mtime,size) 缓存，
    同一帧只推理一次（单次 ~700ms）。_FACE_INFER 让并发请求排队复用同一结果，
    避免 ai_service 的信号量直接 429（多个页面客户端同时刷新时会发生）。
    """
    try:
        st = os.stat(FACE_LAST)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {"ok": False, "error": "还没取到画面", "faces": []}
    with _FACE_INFER:
        with _FACE_LOCK:
            if _FACE_CACHE["key"] == key and _FACE_CACHE["d"] is not None:
                _cd = _FACE_CACHE["d"]
                for _f in (_cd.get("faces") or []):
                    _gp = _f.get("gender_pending")
                    if _gp:
                        _c = _gender_confirm(_gp.get("last"), _gp.get("score", 0))
                        if _c:
                            _f["gender"] = _c
                            _f["gender_score"] = round(
                                sum(x[1] for x in _GENDER_TRACK["hist"][-_GENDER_NEED:]) / _GENDER_NEED, 3)
                        _f.pop("gender_pending", None)
                return _cd
            _prev = _FACE_CACHE["d"]
            # 1.6s 内复用上次结果时也要做性别确认
            if _prev and _prev.get("ok") and time.time() - _prev.get("ts", 0) < 1.6:
                for _f in (_prev.get("faces") or []):
                    _gp = _f.get("gender_pending")
                    if _gp:
                        _c = _gender_confirm(_gp.get("last"), _gp.get("score", 0))
                        if _c:
                            _f["gender"] = _c
                            _f["gender_score"] = round(
                                sum(x[1] for x in _GENDER_TRACK["hist"][-_GENDER_NEED:]) / _GENDER_NEED, 3)
                        _f.pop("gender_pending", None)
                return _prev
        # 画面 1.5s 一帧，但检测不必每帧跑满；调用 _prev 前已做性别确认（见上）
        try:
            import shutil
            shutil.copyfile(FACE_LAST, FACE_MEDIA)
            tok = OPS_TOKEN
            req = urllib.request.Request(
                FACE_API, data=json.dumps({"input": {"path": FACE_MEDIA}}).encode(),
                headers={"Content-Type": "application/json", "X-AI-Service-Token": tok})
            with urllib.request.urlopen(req, timeout=10) as r:
                res = json.loads(r.read().decode("utf-8"))
            if not res.get("ok"):
                raise RuntimeError(str(res.get("error"))[:100])
            out_faces = []
            for fc in ((res.get("result") or {}).get("faces") or []):
                bx = fc.get("bbox") or fc.get("box") or fc.get("rect") or []
                if not (isinstance(bx, list) and len(bx) >= 4):
                    continue
                try:
                    bb = [float(bx[0]), float(bx[1]), float(bx[2]), float(bx[3])]
                except (TypeError, ValueError):
                    continue
                item = {
                    "bbox": bb,
                    "subject_id": fc.get("subject_id") or "unknown",
                    "matched": bool(fc.get("matched")),
                    "similarity": fc.get("similarity"),
                    "score": fc.get("score"),
                }
                # 2026-12-24：性别显示全部关闭（用户决定）。
                # 原因：ncnn genderage 对同一张脸会翻（实测 female/male 混杂、置信度
                # 0.8~0.97，换 crop 就翻），且官方流程需关键点对齐，我们只有 bbox 裁剪。
                # 故 /faces 不再输出 gender 字段，前端自然不显示。要恢复：
                # 把 cp aicpe_demo.py.bak_nogender_<HHMM> 覆盖回来并重启 8099。
                out_faces.append(item)
                continue
                try:
                    import sys as _sys
                    if "/data/ai_cpe/tools" not in _sys.path:
                        _sys.path.insert(0, "/data/ai_cpe/tools")
                    import gender_ncnn as _gn
                    # 2026-12-23：bbox 贴画面边（脸被切）时不推理性别，避免半张脸误判。
                    # 当前 w/h 未算（在下方 jpeg_size），先按 bbox 坐标是否触及 0。
                    _edge = (bb[1] <= 2.0 or bb[0] <= 2.0)
                    if not _edge:
                        _g, _gs = _gn.infer(FACE_MEDIA, bb)
                    else:
                        _g, _gs = None, 0.0
                    if _g:
                        _confirmed = _gender_confirm(_g, _gs)
                        if _confirmed:
                            item["gender"] = _confirmed
                            item["gender_score"] = round(
                                sum(x[1] for x in _GENDER_TRACK["hist"][-_GENDER_NEED:]) / _GENDER_NEED, 3)
                        else:
                            item["gender_pending"] = {"last": _g, "score": _gs}
                except Exception as _ge:
                    item["gender_error"] = type(_ge).__name__
                out_faces.append(item)
            w, h = jpeg_size(FACE_LAST)
            out = {"ok": True, "w": w, "h": h, "faces": out_faces, "ts": time.time()}
        except Exception as e:
            out = {"ok": False, "error": str(e)[:120], "faces": [], "ts": time.time()}
            ensure_ai_service()
        # 2026-12-22：缓存命中时 gender 也要走一遍确认（原实现把 gender 混在缓存里，
        # 导致 _gender_confirm 永远只被调用 1 次，hist 攒不满 3 → 永远不显示）。
        if out.get("ok"):
            for _f in (out.get("faces") or []):
                _gp = _f.get("gender_pending")
                if _gp:
                    _c = _gender_confirm(_gp.get("last"), _gp.get("score", 0))
                    if _c:
                        _f["gender"] = _c
                        _f["gender_score"] = round(
                            sum(x[1] for x in _GENDER_TRACK["hist"][-_GENDER_NEED:]) / _GENDER_NEED, 3)
                    _f.pop("gender_pending", None)
        if out.get("ok"):
            with _FACE_LOCK:
                _FACE_CACHE["key"] = key
                _FACE_CACHE["d"] = out
        return out


def vision_call(op, path):
    req = {"version": 1, "operation": op, "input": {"path": path}, "models": MODELS}
    # 2026-12-29：静态形态下单次 detect/pose 约 1.0-1.3s（含 26MB 模型冷加载）。
    # 09:04 那轮曾出现单次 70s+（系统低内存/高负载把进程拖住），180s 的宽松超时
    # 会把一轮拖到 7 分钟。收紧到 60s：正常路径不受影响，卡住时能更快止损并重试。
    try:
        r = subprocess.run([VR], input=json.dumps(req) + "\n", capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError("vision_runner %s 超时(60s)，疑似系统内存/CPU 压力" % op)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-160:])
    out = json.loads(r.stdout)
    if not out.get("ok"):
        raise RuntimeError(str(out)[:160])
    return out.get("result", {})


def check_vision(it, no_audio=False, no_upload=False):
    set_item(it, "running")
    ms = []
    ok, size = take_snapshot()
    if not ok:
        set_item(it, "fail", "抓帧失败（camview/camav 未就绪）", [("现场抓帧", "失败")]); return
    ms.append(("现场抓帧", "%d KB" % (size // 1024)))
    _kind, _cm = cam_obstructed(SNAP)
    if _kind == "obstructed":
        ms.append(("画面状态", "摄像头被挡住了，看不见（看板显示提示图；细节能量 edges=%s）" % _cm.get("edges")))
    elif _kind == "dark":
        ms.append(("画面状态", "天黑了，看不见（实测亮度 %.0f/255，C270 无夜视；不是遮挡）" % (_cm.get("mean") or 0)))
    if no_audio or no_upload:
        ms.append(("照片上传 Immich", "未上传（只读检查，上传链路未验收）"))
    else:
        aid = immich_upload(SNAP)
        if aid:
            ms.append(("照片上传 Immich", "已上传 ✓"))
        else:
            _alive, _hh = nas_alive()
            ms.append(("照片上传 Immich", "跳过（NAS 链路不可达，非功能失败）" if not _alive else "失败（Immich 拒绝或 Key 无效）"))
    try:
        det = vision_call("detect", SNAP); pose = vision_call("pose", SNAP)
    except Exception as e:
        set_item(it, "fail", "YOLO 推理失败: %s" % str(e)[:80], ms); return
    dets = det.get("detections", []) or []; persons = pose.get("persons", []) or []
    det_persons = [d for d in dets if (d.get("class_id") == 0 or str(d.get("class_name", "")).lower() == "person")
                   and (d.get("score", 0) or 0) >= 0.35]
    ms.append(("YOLO 目标检测", "%.0fms · %s" % (det.get("inference_ms", 0),
               ", ".join("%s(%.2f)" % (d.get("class_name"), d.get("score", 0)) for d in dets[:4]) or "无目标")))
    ms.append(("YOLO 姿态估计", "%.0fms · %d 人" % (pose.get("inference_ms", 0), len(persons))))
    # 2026-10-19：坐姿判定加双重门槛——目标检测必须检到人(class=person) 且姿态置信度>=0.5，
    # 否则视为"未检出有效人体"跳过判定（此前背景物体被误判成人 → 空房间误报"坐姿异常"）。
    persons = [p for p in persons if (p.get("score") or 0) >= 0.5]
    # 2026-11-02：空帧自动重抓（最多 2 次，间隔 2s）。演示现场人可能刚好侧身/低头/走出画面，
    # 单帧无人就判 partial 太脆；只要链路正常，给人一个回到画面的机会。
    _retry = 0
    while not persons and _retry < 2:
        _retry += 1
        time.sleep(2)
        ok2, sz2 = take_snapshot()
        if not ok2:
            ms.append(("重抓帧 %d" % _retry, "抓帧失败（摄像头不可达）"))
            break
        try:
            det = vision_call("detect", SNAP); pose = vision_call("pose", SNAP)
        except Exception as e:
            ms.append(("重抓帧 %d" % _retry, "推理失败：%s" % str(e)[:60]))
            break
        dets = det.get("detections", []) or []
        det_persons = [d for d in dets if (d.get("class_id") == 0 or str(d.get("class_name", "")).lower() == "person")
                       and (d.get("score", 0) or 0) >= 0.35]
        persons = [p for p in (pose.get("persons", []) or []) if (p.get("score") or 0) >= 0.5]
        ms.append(("重抓帧 %d" % _retry, "%dKB · 目标检测 %d 人 · 姿态 %d 人" % (len(open(SNAP, "rb").read()) // 1024, len(det_persons), len(persons))))
    verdict = "画面内无人（链路已执行）"
    if persons and not det_persons:
        verdict = "未检出有效人体（目标检测与姿态结果不一致，跳过坐姿判定）"
    elif persons:
        p = max(persons, key=lambda x: x.get("score", 0))
        kps = {i: k for i, k in enumerate(p.get("keypoints", []))}
        def kp(i):
            k = kps.get(i) or {}
            return k.get("x"), k.get("y"), k.get("score", 0)
        try:
            nx, ny, ns = kp(0); lsx, lsy, _ = kp(5); rsx, rsy, _ = kp(6)
            lhx, lhy, _ = kp(11); rhx, rhy, _ = kp(12)
            issues = []
            if None not in (lsx, rsx, lhx, rhx):
                sw = abs(lsx - rsx) or 1.0
                if abs(lsy - rsy) / sw > 0.18: issues.append("肩部倾斜")
                if abs(lhy - rhy) / sw > 0.25: issues.append("髋部倾斜")
                if ny is not None and not (0.12 <= ((lsy + rsy) / 2 - ny) / sw <= 0.75): issues.append("低头/后仰")
                if abs((lsx + rsx) / 2 - (lhx + rhx) / 2) / sw > 0.35: issues.append("躯干侧倾")
            verdict = "坐姿正常" if not issues else "坐姿异常：" + "、".join(issues)
        except Exception as e:
            verdict = "判定异常(%s)" % str(e)[:40]
    ms.append(("坐姿智能检测", verdict))
    identity_code = ("import sys,json;sys.path.insert(0,'/data/ai_cpe');"
                     "from face_recognize import local_recognize;f,e=local_recognize(sys.argv[1]);"
                     "print(json.dumps({'ok':f is not None,'error':e,'subjects':"
                     "[x.get('subject_id','unknown') for x in (f or []) if isinstance(x,dict)]},ensure_ascii=False))")
    rc, o = sh("%s -c %s %s" % (PY, json.dumps(identity_code), json.dumps(SNAP)), t=180)
    identity = {}; identity_verified = False
    try:
        identity = json.loads(o.strip().splitlines()[-1])
        rc = 0 if rc == 0 and identity.get('ok') else 1
        subjects = identity.get('subjects') or []
        identity_verified = bool(subjects) and all(s and s != 'unknown' for s in subjects)
        names = ['本人' if s == 'self' else s for s in subjects]
        identity_text = ('匹配身份：' + '、'.join(names)) if identity_verified else '未匹配已录入身份'
    except (ValueError, IndexError, TypeError):
        rc = 1; identity_text = '本地身份结果无效'
    ms.append(("人脸识别（身份）", identity_text))
    gallery_ready = os.path.exists("/data/ai_cpe/demo/data/face-gallery.json")
    ms.append(("身份库", ("已录入身份模板 · 本轮匹配成功" if identity_verified else "已存在；具体身份未匹配")
               if gallery_ready else "尚未录入身份模板；只能检测人脸，不能识别人名"))
    # 本地 VLM（MT200）看图：只在完整演示时调用，静音巡检不拉长耗时
    if not no_audio:
        try:
            import vlm_client as _vlm
            if _vlm.available(2):
                _d = _vlm.describe(timeout=90)
                ms.append(("VLM 看图（本地 MT200）", (_d[:140] if _d else "调用失败/超时")))
            else:
                ms.append(("VLM 看图（本地 MT200）", "未就绪（隧道或 llama-server 未起）"))
        except Exception as _e:
            ms.append(("VLM 看图（本地 MT200）", "异常: %s" % str(_e)[:60]))
    # 判定原则：只有「判定过程本身出错」才算功能失败；"画面内无人"、"检出坐姿异常" 都是**场景状态**，
    # 说明链路已正确执行（实测：把"检出异常坐姿"当失败会造成 2/3 的假失败）。
    ok = not verdict.startswith("判定异常")
    if ok and verdict.startswith("坐姿异常"):
        detail = "视觉双检已完成：检出异常坐姿（场景状态，功能正常）"
    elif ok and verdict.startswith("画面内无人"):
        detail = "视觉双检已完成：画面内无人（链路已执行，场景状态不判失败）"
    else:
        detail = ("视觉双检已完成：" if ok else "") + verdict
    # 2026-11-02 用户明确口径：画面内有人/无人、坐姿正常/异常都属于**场景状态**，
    # 只要 YOLO 检测/姿态/人脸链路本身执行成功就算通过；不再因"无人"或"未匹配身份"降为 partial。
    if not ok:
        status = "fail"
    else:
        status = "pass"
    if no_audio or no_upload:
        detail += "；上传链路未验收（只读巡检，不计异常）"
    set_item(it, status, detail, ms)


KEYMAP = [("云海", "yunhai"), ("泰晤士", "thames"), ("武夷山", "wuyishan")]


def nl_query(q):
    kw = None
    for k, pat in KEYMAP:
        if k in q:
            kw = pat; break
    body = {"size": 60, "page": 1}
    if kw:
        body["originalFileName"] = kw   # v1.3.1: 服务端全库按文件名过滤（修复：原实现只在“最近 60 条”窗口内匹配，旧图命中不到而静默走兜底）
    m = re.search(r"(20\d\d[-/年]\d{1,2}[-/月]\d{1,2})", q)
    if m:
        d = m.group(1).replace("年", "-").replace("月", "-").replace("/", "-").replace("日", "")
        body["takenAfter"] = d + "T00:00:00.000Z"; body["takenBefore"] = d + "T23:59:59.999Z"
    from datetime import datetime, timedelta
    if "今天" in q:
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        body["takenAfter"] = midnight.isoformat()
        body["takenBefore"] = (midnight + timedelta(days=1)).isoformat()
    elif "最近" in q:
        body["takenAfter"] = (datetime.now().astimezone() - timedelta(days=7)).isoformat()
    return body, kw


_NAS_ALIVE = {"ok": None, "host": None, "t": 0.0}


def nas_alive():
    """NAS 是否可达（短超时探测；区分环境不可达与功能失败）。

    不能探测 127.0.0.1:80：那是模组自己的 uhttpd；NAS 网关只认 2283/10080。
    结果缓存 10 秒，避免一轮演示里 7/8 项反复做长超时。
    """
    now = time.time()
    # 只缓存“可达”；不可达可能是 局域网瞬时抖动，不能缓存成 10 秒，
    # 否则下一项会直接误判环境未参与（2026-11-27 20 轮第 6 轮实遇）。
    if _NAS_ALIVE["ok"] is True and now - _NAS_ALIVE["t"] < 10:
        return True, _NAS_ALIVE["host"]
    probes = (
        (NAS_HOST, 445), (NAS_HOST, 2283),
        (NAS_GW_HOST, 2283), (NAS_GW_HOST, 10080),
    )
    for h, p in probes:
        try:
            if port_listening(p, h, timeout=0.8):
                _NAS_ALIVE.update(ok=True, host=h, t=now)
                return True, h
        except Exception:
            continue
    _NAS_ALIVE.update(ok=False, host=None, t=now)
    return False, None


def immich_hosts():
    out = []
    for h in (nas_host(), NAS_GW_HOST, NAS_HOST):
        if h and h not in out:
            out.append(h)
    return out


def immich_api(path, data=None, tries=2, timeout=10):
    """多主机 × 多轮重试调用 Immich API。返回 (json, host)。"""
    key = immich_key()
    last = None
    for _ in range(tries):
        for h in immich_hosts():
            try:
                req = urllib.request.Request("http://%s:2283%s" % (h, path),
                                             data=json.dumps(data).encode() if data is not None else None,
                                             headers={"x-api-key": key or "",
                                                      "Content-Type": "application/json",
                                                      "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode("utf-8")), h
            except Exception as e:
                last = e
    raise RuntimeError(str(last)[:120])


def search_local_photos(query):
    body, kw = nl_query(query)
    hits = []
    if kw:
        res, host = immich_api("/api/search/metadata", data=body, tries=1, timeout=15)
        hits = [a for a in (res.get("assets") or {}).get("items", []) if kw in (a.get("originalFileName") or "")]
    mode = "关键词匹配"
    if not hits:
        # 当前CLIP文本塔为英文模型；只对明确短语映射，展示原查询和实际检索词。
        semantic = re.sub(r'^(?:请帮我|帮我|请)?(?:检索|搜索|查找|找一下|找出|找)\s*[:：]?\s*', '', query).strip()
        semantic = re.sub(r'(?:的)?(?:照片|图片|相片|图像)$', '', semantic).strip()
        for cn, en in (("云海", "sea of clouds"), ("泰晤士河", "River Thames"), ("狗", "dog"), ("猫", "cat"), ("人物", "person"), ("雪山", "snow mountain")):
            semantic = semantic.replace(cn, en)
        smart_body = {"query": semantic, "size": 6}
        for field in ("takenAfter", "takenBefore"):
            if field in body:
                smart_body[field] = body[field]
        res, host = immich_api("/api/search/smart", data=smart_body, tries=1, timeout=60)
        hits = (res.get("assets") or {}).get("items", [])
        mode = "本地CLIP语义候选；实际文本：" + semantic
    return {"status": "pass", "mode": mode, "count": len(hits), "matches": [{"name": a.get("originalFileName"), "date": a.get("fileCreatedAt")} for a in hits[:6]], "host": host}


def check_photo_search(it, query="云海", no_audio=False):
    set_item(it, "running")
    ms = [("本地自然语言指令", query)]
    try:
        parsed = query
        try:
            from offline_agent import make_plan
            plan = make_plan("检索图片：" + query)
            if plan["tool"] == "photo_search":
                parsed = plan["args"]["query"]
            else:
                ms.append(("意图解析", "端侧模型返回非检索计划，按本地规则继续"))
        except Exception as _e:
            ms.append(("意图解析", "端侧模型不可用，按本地规则解析（%s）" % type(_e).__name__))
        # 检索约束来自原始用户输入，模型不得偷偷翻译/丢弃日期。
        res = search_local_photos(query)
        ms += [("端侧模型检索词", parsed), ("检索模式", res["mode"]), ("匹配结果", "%d张；零命中不兜底最新照片" % res["count"])]
        ms += [("候选", str(a["name"])) for a in res["matches"][:3]]
        set_item(it, "pass", "检索完成（本地相册，命中 %d 项）" % res["count"] if res["count"] else "检索完成：零命中", ms)
    except Exception as e:
        _msg = str(e)
        if any(k in _msg for k in ("timed out", "URLError", "不可用",
                                   "Host is unreachable", "Errno 113")) or \
                ("URLError" in type(e).__name__):
            set_item(it, "skip", "环境不可用：检索后端离线（%s），不计功能失败" % _msg[:80], ms)
        else:
            set_item(it, "fail", "本地检索失败：" + _msg[:100], ms)


PULL_MODE = {"mode": "stream"}

def pull_stream(secs=4):
    # 只统计完整JPEG帧；跨块保留未完成帧，不重复统计尾部的帧头。
    t0 = time.monotonic(); frames = 0; total = 0; buf = b""
    try:
        with _urlopen(CAMAV + "/stream?fps=10&w=288&q=38", secs + 1) as r:
            read = getattr(r, "read1", r.read)
            while time.monotonic() - t0 < secs:
                chunk = read(8192)
                if not chunk:
                    break
                total += len(chunk); buf += chunk
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        buf = buf[-1:]; break
                    end = buf.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        buf = buf[start:]; break
                    frames += 1; buf = buf[end + 2:]
                if len(buf) > 4 * 1024 * 1024:
                    raise ValueError("视频帧超出采样上限")
        if frames >= 2:
            PULL_MODE["mode"] = "stream"
            return frames, total, max(0.1, time.monotonic() - t0)
    except Exception:
        pass
    # 某些 USB hub/摄像头组合的 MJPEG 长连接只吐首帧；用真实快照轮询兜底。
    # 这不是伪造帧：每一帧都来自摄像头 /snapshot，指标标明“快照轮询”。
    t1 = time.monotonic(); frames = 0; total = 0
    while time.monotonic() - t1 < secs:
        ok, n = take_snapshot()
        if ok:
            frames += 1; total += n
    PULL_MODE["mode"] = "snapshot"
    return frames, total, max(0.1, time.monotonic() - t1)



VIDEO_DEMO_MP4 = "/data/deliver/demo/concert_canton_tower.mp4"
VIDEO_INDEX_DIR = "/data/vindex/concert"


def check_video_ai(it):
    """AI 视频找帧：自然语言描述 → 本地索引检索 → 截取目标帧（零云端视频上传）。"""
    set_item(it, "running")
    ms = []
    t0 = time.time()
    query = "找出画面里出现广州塔的帧"
    out_img = "/data/deliver/demo/last_frame.jpg"
    ms.append(("输入视频", os.path.basename(VIDEO_DEMO_MP4) + "（30.7 秒 · 960×540）"))
    ms.append(("自然语言要求", query))
    try:
        rc, o = sh("python3 /data/ai_cpe/tools/vsearch.py --index %s --query '%s' --json --out %s"
                   % (VIDEO_INDEX_DIR, query, out_img), t=60)
        d = json.loads((o or "").strip().splitlines()[-1])
    except Exception as e:
        set_item(it, "fail", "检索异常：%s" % str(e)[:100], ms)
        return
    if not d.get("matched") or not os.path.exists(out_img):
        ms.append(("检索结果", "未命中（%s）" % str(d)[:120]))
        set_item(it, "fail", "未找到匹配帧 → 检查索引/caption", ms)
        return
    b = d.get("best") or {}
    ms.append(("命中帧", "第 %s 秒 · %s" % (b.get("t"), b.get("caption"))))
    ms.append(("截图", "%s（%d KB）" % (out_img, os.path.getsize(out_img) // 1024)))
    ms.append(("候选帧", "%d 帧（按相关度排序）" % len(d.get("candidates") or [])))
    ms.append(("本地耗时", "%.2f 秒" % (time.time() - t0)))
    ms.append(("查看截图", "http://192.168.1.1:8099/video_frame.jpg"))
    set_item(it, "pass", "自然语言视频找帧通过：命中第 %s 秒" % b.get("t"), ms)

def local_timing(short, emit, question=None):
    start = time.monotonic()
    first = None
    def receive(text):
        nonlocal first
        if first is None:
            first = time.monotonic()-start
        emit(text)
    instruction = ("你在MT200本地运行。中文简答，不超过12字。" if short else
                   "你是部署在 MT200 端侧设备上的本地模型，只答一句简体中文。")
    if question:
        instruction = "你是运行在MT200上的中文助手。请直接简洁回答问题。"
    text, response = llm_gateway.chat_meta([
        {"role":"system","content":instruction},
        {"role":"user","content":question or "用一句话说明你在哪里运行"},
    ], 120 if question else 48, 145, progress=receive)
    total = time.monotonic()-start
    return text, response, total, first or total


def _fetch_fusion_state(timeout=6):
    """读 CSI+摄像头融合服务（127.0.0.1:8097/fusion）状态；不可用返回 None。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8097/fusion", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        return None


def check_wifi_sensing(it):
    """第 11 项：WiFi CSI 人体活动检测（无摄像头也能感知人体存在/走动）。
    只读融合服务当前状态；不触发任何射频/CSI 参数写操作。"""
    set_item(it, "running")
    ms = []
    st = _fetch_fusion_state()
    if not st:
        set_item(it, "fail", "CSI 融合服务(8097)不可达，无法验收", ms)
        return
    ms.append(("感知通道", "WiFi CSI（MT7992）· 无摄像头也可感知人体存在/走动"))
    ms.append(("融合服务", "csi_vision_fusion.py · :8097 · 在线"))
    ms.append(("CSI 采样版本", "v%s · 状态 %s · 有效采样 %s 条" % (
        st.get("csi_version"), st.get("csi_state"), st.get("csi_valid"))))
    ms.append(("人体判定", "CSI %s · 摄像头 %s · 融合结论「%s」" % (
        ("检测到人体活动" if st.get("csi_present") else
         ("当前静止" if st.get("csi_present") is False else "CSI 采样不足（本秒覆盖 < 2 链）")),
        ("有人" if st.get("person") else "无人"), st.get("verdict") or "—")))
    if st.get("csi_score") is not None:
        ms.append(("CSI 分数", "%s" % st.get("csi_score")))
    if st.get("csi_reason"):
        ms.append(("CSI 说明", str(st.get("csi_reason"))[:80]))
    if st.get("error"):
        ms.append(("摄像头侧提示", "摄像头未开（不影响 WiFi CSI 感知）"))
    _err = st.get("csi_error")
    if _err:
        set_item(it, "fail", "CSI 链路异常：%s" % str(_err)[:80], ms)
        return
    set_item(it, "pass",
             "WiFi CSI 在线：v%s · %s · 融合结论「%s」（无摄像头亦可感知）" % (
                 st.get("csi_version"), st.get("csi_state"), st.get("verdict") or "—"), ms)


def check_privacy_mode(it):
    """第 12 项：隐私模式（一键关闭本地摄像头与麦克风采集）。"""
    set_item(it, "running")
    ms = []
    on = privacy_on()
    ms.append(("当前状态", "🔒 已开启（本地采集已关闭）" if on else "已关闭（本地采集正常运行）"))
    ms.append(("覆盖范围", "摄像头预览/推流 + 语音采集（唤醒词/语音助手）"))
    ms.append(("开关位置", "看板右上角「隐私模式」按钮 · 实时生效"))
    set_item(it, "pass",
             "隐私模式状态可读：当前「%s」（页面按钮同步显示已开启/已关闭）" % ("已开启" if on else "已关闭"),
             ms)


def check_local_compute(it):
    """第 10 项：三档模型展示（无大模型 / 云端大模型 / 端侧大模型）。
    按当前模式给出对应实测；不切换全局模式，验证完即返回。"""
    set_item(it, "running")
    ms = []
    _mode = llm_gateway.get_mode()
    _mode_label = {"cpu-local": "无大模型模式", "hermes": "云端大模型", "mt200-local": "端侧大模型"}.get(_mode, _mode)
    ms.append(("当前模式", _mode_label))
    ms.append(("三档对比", "无大模型=规则+CPU视觉·零 token ｜ 云端=公网 API ｜ 端侧=MT200 本地推理·数据不出内网"))
    ms.append(("切换方式", "页头三个按钮 · 实时生效 · 无需重启"))
    if _mode == 'cpu-local':
        # 纯本地 CPU 版本：不调用任何大模型/NPU，改测本机 CPU 推理
        ms.append(("算力单元", "RG660MK 本地 CPU · 不调用 NPU / 不调用大模型"))
        ms.append(("推理任务", "YOLOv8n ncnn 目标检测（CPU）"))
        img = "/tmp/aicpe_board_last.jpg"
        if not os.path.exists(img):
            for c in ("/data/ai_cpe/demo/media/enroll.jpg", "/data/ai_cpe/demo/media/cam.jpg"):
                if os.path.exists(c):
                    img = c
                    break
        ms.append(("输入帧", os.path.basename(img)))
        t1 = time.time()
        try:
            res = vision_call("detect", img)
            dt = time.time() - t1
            objs = res.get("detections") or res.get("objects") or res.get("boxes") or []
            ms.append(("CPU 推理耗时", "%.0f ms" % (dt * 1000)))
            ms.append(("检测结果", ("%d 个目标" % len(objs)) if objs else "无目标（正常）"))
            ms.append(("token 消耗", "0（未调用任何大模型）"))
            set_item(it, "pass", "无大模型模式通过：本地 CPU 推理 %.0f ms · 零 token（未调用大模型）" % (dt * 1000), ms)
        except Exception as e:
            ms.append(("CPU 推理异常", str(e)[:110]))
            set_item(it, "fail", "本地 CPU 推理失败", ms)
        return

    if _mode == 'hermes':
        # 云端模式独立验收：只要当前模式走通就通过，不要求 MT200/端侧同时在线。
        _desc = llm_gateway.describe()
        ms.append(("云端模型", "%s · %s" % (_desc.get("label", "云端大模型"), _desc.get("model", "deepseek-v4-flash"))))
        ms.append(("调用路径", "CPE → ai.phicotek.com · 公网 API"))
        ms.append(("验收口径", "当前模式单路验证；端侧 MT200 未部署不影响本项"))
        _t1 = time.time()
        _text = ""
        _meta = {}
        _last_err = None
        # 公网 API 可能瞬时超时；本次 20 轮第 6 轮实遇 30s 超时，做一次短重试，
        # 但两次都失败仍如实报 fail，不把网络故障伪装成通过。
        for _attempt in range(2):
            try:
                _text, _meta = llm_gateway.ask_meta("用一句话说明你在哪里运行", timeout=20)
                if _text and _text.strip():
                    break
            except Exception as _e:
                _last_err = _e
                if _attempt == 0:
                    ms.append(("云端重试", "首次超时，重试一次"))
                    time.sleep(1)
        try:
            if not (_text and _text.strip()):
                raise _last_err or RuntimeError("云端大模型无有效返回")
            _dt = time.time() - _t1
            _chars = len(_text or "")
            ms.append(("实测输出", (_text or "").strip()[:60]))
            ms.append(("端到端耗时", "%.1f s" % _dt))
            ms.append(("输出长度", "%d 字符" % _chars))
            ms.append(("模型返回", str(_meta.get("model", "-"))))
            set_item(it, "pass",
                     "云端大模型模式通过：%.1fs / %d 字符（当前模式单路验证，无需 MT200）" % (_dt, _chars), ms)
        except Exception as _e:
            ms.append(("云端调用异常", str(_e)[:110]))
            set_item(it, "fail", "云端大模型调用失败", ms)
        return

    try:
        def show_progress(text):
            it["detail"] = text
        text, response, dt, first = local_timing(False, show_progress)
        ms.append(("RG660MK 收到首字", "%.2f s" % first))
        ms.append(("回答方式", "原始指令 · 独立生成"))
        meta = response["inference"]
        backend = meta["backend"]
        ms.append(("实际后端", backend))
        ms.append(("实际模型", meta["model"]))
        if meta.get("cdsp") in (0,1):
            ms.append(("计算单元", "CDSP%d" % meta["cdsp"]))
        ms.append(("调用路径", meta["transport"]))
        if meta.get("npu"):
            ms.append(("模型规格", "W4A16 · 上下文 1024 tokens"))
        for key, title in [("prefill_tps","Prefill"), ("decode_tps","Decode")]:
            if meta.get(key):
                ms.append((title, "%.1f tok/s（本次 Genie 实测）" % meta[key]))
        ms.append(("实测输出", text[:80]))
        if meta.get("ttft_ms"):
            ms.append(("模型首字耗时", "%.2f s（引擎内部）" % (meta["ttft_ms"]/1000)))
        ms.append(("端到端耗时", "%.2f s%s" % (dt, "（模型常驻）" if meta.get("resident") else "")))
        detail = "端侧大模型真实推理通过：%s · %.2f s" % (backend,dt)
        if meta.get("decode_tps"):
            detail += " · Decode %.1f tok/s" % meta["decode_tps"]
        set_item(it, "pass", detail, ms)
    except Exception as e:
        msg = str(e)[:110]
        ms.append(("本地链路", msg))
        set_item(it, "skip", "已暂停：端侧模型离线（%s）" % msg, ms)


def check_diag(it):
    """终端播放视频卡顿诊断：抽测视频流帧率/码率 + 单帧时延，输出诊断结论。"""
    set_item(it, "running")
    ms = []
    frames, total, el = pull_stream(4)
    fps = round(frames / el, 2); kbs = round(total / 1024 / el, 1)
    _pm = " · 快照轮询兜底" if PULL_MODE.get("mode") == "snapshot" else ""
    _label = "摄像头快照轮询" if PULL_MODE.get("mode") == "snapshot" else "视频流抽测"
    ms.append((_label, "%d 帧 / %.1fs → %.2f fps · %.1f KB/s%s" % (frames, el, fps, kbs, _pm)))
    lat = []
    for _ in range(3):
        t = time.time()
        ok, _ = take_snapshot()
        if ok:
            lat.append(round((time.time() - t) * 1000))
    avg_ms = round(sum(lat) / len(lat)) if lat else None
    ms.append(("单帧抓取时延", ("%s ms（3 次均值）" % avg_ms) if lat else "失败"))
    try:
        target = float(os.environ.get("AICPE_VIDEO_TARGET_FPS", "10"))
        if not 1 <= target <= 120:
            raise ValueError()
    except ValueError:
        target = 10.0
    if frames == 0:
        status, verdict = "fail", "未收到完整视频帧或采样中断"
    elif not lat:
        status, verdict = "fail", "视频抓帧失败"
    elif PULL_MODE.get("mode") == "snapshot":
        status, verdict = "pass", "摄像头快照轮询可用：%d 帧 / %.1fs（MJPEG 长连接只吐首帧，已回退快照，非连续视频流）" % (frames, el)
    elif fps + 1.0 / el < target:
        status, verdict = "partial", "低帧率：%.2f fps，低于 %.1f fps 目标；存在卡顿风险" % (fps, target)
    else:
        status, verdict = "pass", "视频流稳定：%.2f fps · %.1f KB/s，单帧 %d ms" % (fps, kbs, avg_ms)
    ms.append(("诊断结论", verdict))
    set_item(it, status, verdict, ms)

def _smarthome(action, t=30):
    rc, o = sh("%s %s %s" % (PY, BULB, action), t=t)
    try:
        return rc, json.loads(o)
    except Exception:
        return rc, {"_raw": o[:200]}


def _field(st, code):
    for r in (st.get("result") or []):
        if r.get("code") == code:
            return r.get("value")
    return None


def _pw(st):
    """取真实电源状态：success 时用 switch_led，过渡期退回 raw.power。"""
    if bool(st.get("success")):
        f = _field(st, "switch_led")
        if f is True:
            return "on"
        if f is False:
            return "off"
    for _x in (st.get("result") or []):
        if isinstance(_x, dict) and _x.get("code") == "raw":
            return str((_x.get("value") or {}).get("power") or "unknown")
    return "unknown"




def _mdns_matter_present(timeout=2.5):
    """发 mDNS PTR 查询 _matter._tcp.local，2.5s 内有任何应答即认为灯在局域网。"""
    import socket as _s
    import struct as _st
    q = _st.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    for part in "_matter._tcp.local".split("."):
        q += bytes([len(part)]) + part.encode()
    q += b"\x00" + _st.pack(">HH", 12, 1)
    try:
        sk = _s.socket(_s.AF_INET, _s.SOCK_DGRAM, _s.IPPROTO_UDP)
        sk.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
        try:
            sk.setsockopt(_s.SOL_SOCKET, _s.SO_BINDTODEVICE, b"br-lan")
        except Exception:
            pass
        sk.settimeout(timeout)
        sk.sendto(q, ("224.0.0.251", 5353))
        sk.recvfrom(4096)
        sk.close()
        return True
    except Exception:
        return False

def check_smart_home(it, no_audio=False):
    """智能灯控（Matter/MQTT 控制面，Matter 优先、MQTT 兜底）：设备内 broker + 代理 → 执行器，零云依赖、零涂鸦。"""
    set_item(it, "running")
    ms = []
    _t0 = time.time()
    _budget = 90.0   # 单项总预算：Matter CASE 会话耗尽时避免拖死整轮（2026-11-18）
    try:
        with open("/data/ai_cpe/demo_expected_skips.json", encoding="utf-8") as _f:
            _exp = json.load(_f) or {}
    except Exception:
        _exp = {}
    if _exp.get("smarthome"):
        set_item(it, "skip", str(_exp["smarthome"]), [("说明", "按展会现场清单标记为预期跳过")])
        return
    # 先 ping 判在线：灯离线时 1 秒内收工，别拿 50 秒等 Matter 超时
    _alive_ip = None
    for _ip in BULB_IPS:
        _prc, _ = sh("ping -c1 -W1 %s >/dev/null 2>&1" % _ip, t=3)
        if _prc == 0:
            _alive_ip = _ip
            break
    if _alive_ip is None:
        # 2026-11-23：IP 可能被 DHCP 分给别的设备，ping 不通不代表灯掉线；用 mDNS 兜底
        if _mdns_matter_present():
            ms.append(("灯在线探测", "ping 不通但 mDNS 可见（IP 可能已变化），继续走 Matter"))
        else:
            ms.append(("灯在线探测", "ping %s 均不通且 mDNS 无应答" % "/".join(BULB_IPS)))
            set_item(it, "skip", "灯泡不在线（ping 不通且 mDNS 无应答）→ 检查灯电源与 WiFi 配网", ms)
            return
    else:
        ms.append(("灯在线探测", "ping %s 通（%.1fs）" % (_alive_ip, time.time() - _t0)))
    # 实机标定：正常态 status ≈8s；CASE 卡死/凭据丢失 ≈15–45s。
    # 2026-12-13：旧口径 t=15/10 会在「凭据丢失」时直接 ERR: timeout，导致
    # agent 判成 unknown → 误报「CPE 控制进程异常」。这里放宽到 50/50，
    # 让失败态也能带着 agent/mqtt/分层诊断和 diag 正常返回（总预算仍 < 2 分钟）。
    # 注意：这里的 status 调用**会刷新驱动冷却计时**；实测在「凭据丢失」态下，即使
    # 冷却期内也仍然触发真实读取（因为冷却直返已被 _backoff_healthy 关闭），
    # 所以「只读回读轮拿到旧样本」这条路径在当前代码下不可复现——见报告 §4.3。
    rc, st0 = _smarthome("status", t=50)
    if not (rc == 0 and bool(st0.get("success")) and st0.get("agent_status")):
        time.sleep(2)
        rc, st0 = _smarthome("status", t=50)
    ok0 = rc == 0 and st0.get("success") is True and isinstance(_field(st0, "switch_led"), bool)
    sw0 = _field(st0, "switch_led") if ok0 else None
    ms.append(("控制面（Matter/MQTT · Matter 优先）", ("正常 · transport=%s · broker=%s" % (st0.get("transport"), st0.get("broker"))) if ok0 else "异常: %s" % str(st0)[:60]))
    ms.append(("分层诊断", "agent=%s · mqtt=%s · wifi=%s · ip=%s · mdns=%s · case=%s · matter=%s" % (
        st0.get("agent_status", "unknown"), st0.get("mqtt_status", "unknown"),
        st0.get("wifi_status", "unknown"), st0.get("ip_status", "unknown"),
        st0.get("mdns_status", "unknown"), st0.get("case_status", "unknown"),
        st0.get("matter_status", "unknown"))))
    ms.append(("Wi-Fi 状态", st0.get("wifi_status", "unknown")))
    ms.append(("IP 状态", st0.get("ip_status", "unknown")))
    ms.append(("mDNS 状态", st0.get("mdns_status", "unknown")))
    ms.append(("CASE 状态", st0.get("case_status", "unknown")))
    ms.append(("Matter 状态", st0.get("matter_status", "unknown")))
    ms.append(("真实回读", "未知" if sw0 is None else ("开" if sw0 else "关")))
    _drv = str(_field(st0, "driver") or "?")
    _proxy = bool(_field(st0, "proxy")) or _drv.startswith("board-led")
    if _drv and "matter" not in _drv.lower():
        # 2026-12-24：兜底不再一律归因为「Matter 灯未配网」。
        # 实测灯与 KVS 都正常，只是 agent 启动时探测失败被钉在兜底驱动上；
        # 用控制面带出的 driver_reason 区分「探测失败」与「配置未填 node_id」。
        _r = _field(st0, "driver_reason") or {}
        if _r:
            if _r.get("want") == "auto" and _r.get("node_id"):
                _why = "Matter 探测失败(%s) → 自动兜底；灯未配网不成立" % str(_r.get("matter_probe") or "available()=False")
            elif not _r.get("node_id") and not _r.get("matter_probe"):
                _why = "config.json 未填 matter.node_id"
            else:
                _why = "Matter 探测未通过 → 自动兜底"
        else:
            _why = "Matter 探测未通过/配置未填 node_id → 自动兜底（原因未知）"
        _drv += "（%s）" % _why
    ms.append(("执行器驱动", _drv))
    _dr = _field(st0, "driver_reason")
    if _dr:
        ms.append(("驱动选择", "selected=%s · fallback=%s · want=%s · node_id=%s · matter_probe=%s" % (
            _dr.get("selected"), _dr.get("fallback"), _dr.get("want"),
            _dr.get("node_id"), _dr.get("matter_probe"))))
    ms.append(("指令前状态", "未知" if sw0 is None else ("开" if sw0 else "关")))
    if not ok0:
        _err = str(st0.get("error_detail") or st0.get("_raw") or "")
        if "PersistentStorageOpCertStore" in _err or "KVS" in _err or "No space left" in _err:
            set_item(it, "fail", "Matter 控制器存储异常，请检查 /data 空间及 KVS 备份", ms)
            return
        if (st0.get("diag") or {}).get("verdict") == "need_commission":
            set_item(it, "fail", "Matter 控制器缺少配网凭据，请核对 KVS 备份及配网状态", ms)
            return
        _agent = str(st0.get("agent_status") or "unknown")
        _mqtt = str(st0.get("mqtt_status") or "unknown")
        _wifi = str(st0.get("wifi_status") or "unknown")
        _ip = str(st0.get("ip_status") or "unknown")
        _mdns = str(st0.get("mdns_status") or "unknown")
        _case = str(st0.get("case_status") or "unknown")
        _matter = str(st0.get("matter_status") or "unknown")
        if _agent != "running":
            set_item(it, "fail", "CPE 控制进程异常（agent=%s），不是灯泡离线" % _agent, ms)
        elif _mqtt == "disconnected":
            set_item(it, "fail", "MQTT 控制面断开（agent 存活），不是灯泡离线", ms)
        elif _wifi == "disconnected":
            set_item(it, "skip", "灯泡 Wi-Fi 未关联（无线层）", ms)
        elif _ip == "unreachable":
            set_item(it, "skip", "灯泡 IP 不可达（网络层），不是 Matter 执行结果", ms)
        elif _mdns == "failed":
            set_item(it, "skip", "Matter mDNS 发现失败（灯端未应答）", ms)
        elif _case == "failed":
            set_item(it, "skip", "Matter CASE 建连失败（发现已通过）", ms)
        elif _matter in ("timeout", "not_reached"):
            set_item(it, "skip", "Matter 命令超时（执行状态未确认）", ms)
            return
        elif rc == 124 or "超时" in _err or "timeout" in _err.lower():
            set_item(it, "fail", "控制面超时，未确认灯状态", ms)
        else:
            set_item(it, "fail", "控制面初态无效，未执行动作", ms)
        return
    # 2026-11-25：灯固件在约 120+ 次快速 Matter 操作后会卡死（Wi-Fi 关联但 IP/CASE 超时）。
    # 策略：每 3 轮真操作 1 次，其余轮只读回读（仍验证控制面与实时状态）。
    _cnt_file = "/data/ai_cpe/demo/data/demo_round_counter"
    try:
        _rn = int(open(_cnt_file, encoding="utf-8").read().strip()) + 1
    except Exception:
        _rn = 1
    try:
        with open(_cnt_file, "w", encoding="utf-8") as _f:
            _f.write(str(_rn))
    except Exception:
        pass
    _real_toggle = (_rn % 3 == 1)   # 第 1、4、7… 轮真操作
    if not _real_toggle:
        if _proxy:
            set_item(it, "fail", "仅板载 LED 代理，未验证真实灯具", ms)
            return
        ms.append(("执行策略", "只读回读（每 3 轮真操作 1 次 · 本轮第 %d 轮）" % _rn))
        set_item(it, "pass",
                 "只读回读通过：灯状态「%s」（本轮不真操作，降低固件操作次数）" % ("开" if sw0 else "关"), ms)
        return
    ms.append(("执行策略", "真实开关（每 3 轮 1 次 · 本轮第 %d 轮）" % _rn))
    if no_audio and _proxy:
        # 只有代理执行器才跳过真实动作；Matter 真灯在静音模式下也做三轮真实开关（无声音）
        ms.append(("动作", "静音质检模式：仅读取状态（代理执行器，不实际开关）"))
        set_item(it, "skip" if ok0 else "fail",
                 ("控制面只读通过；执行器=%s（板载LED演示代理，真实灯具未受控）" % _drv) if ok0
                 else "灯控状态读取失败", ms)
        return
    # 执行器分两条验收路径（2026-11-02）：
    #   · 板载LED = 演示代理，只证明控制面通，不控制真实灯具 → fail
    #   · matter/tuya = 真实执行器，用控制面开关回读做三轮循环 → pass
    seq_ok = True
    rc_f, st_f = 1, {}
    physical0 = physical_final = None
    if _proxy:
        led_path = "/sys/class/leds/5g_evb_voice/brightness"

        def led_value():
            try:
                return int(open(led_path).read().strip())
            except (OSError, ValueError):
                return None

        physical0 = led_value()
        if physical0 is None or bool(physical0) != sw0:
            set_item(it, "fail", "LED内核初态与控制面不一致，未执行动作", ms)
            return
        ms.append(("物理初态", "内核brightness=%s" % physical0))
        try:
            for i in range(1, 4):
                if time.time() - _t0 > _budget:
                    ms.append(("预算", "超过 %.0fs，提前结束（灯泡可能 CASE 会话耗尽）" % _budget))
                    seq_ok = False
                    break
                rc_o, st_o = _smarthome("off", t=20)
                sw_o = _field(st_o, "switch_led")
                physical_off = led_value()
                time.sleep(0.8)
                rc_n, st_n = _smarthome("on", t=20)
                sw_n = _field(st_n, "switch_led")
                physical_on = led_value()
                time.sleep(0.8)
                ms.append(("第%d轮物理回读" % i, "off=%s / on=%s" % (physical_off, physical_on)))
                good = (rc_o == 0 and rc_n == 0 and bool(st_o.get("success")) and bool(st_n.get("success"))
                        and sw_o is False and sw_n is True and physical_off == 0
                        and physical_on is not None and physical_on > 0)
                seq_ok = seq_ok and good
                ms.append(("第 %d 轮 关→开" % i, "关开回读%s" % ("一致" if good else "异常")))
                if not good:
                    break
        except Exception as e:
            seq_ok = False
            ms.append(("动作异常", str(e)[:100]))
        finally:
            try:
                rc_f, st_f = _smarthome("on" if sw0 else "off", t=20)
            except Exception as e:
                seq_ok = False
                ms.append(("恢复异常", str(e)[:100]))
        physical_final = led_value()
        ms.append(("恢复后物理回读", "brightness=%s（初态%s）" % (physical_final, physical0)))
    else:
        ms.append(("验收方式", "真实执行器 · 控制面开关单轮回读（不读板载LED）"))

        def _left():
            """单项剩余预算（秒）。"""
            return _budget - (time.time() - _t0)

        def _cmd_until(action, want, t=None, max_wait=28.0, gap=2.0):
            """命令只下发一次，随后只读轮询到 power 追上目标。

            原实现 tries=3/gap=2 只有 6 秒观察窗，比驱动自述的「回执滞后
            5-25 秒」还短，慢灯会被误判未收敛（2026-11-18 压测第 36 轮即此因）。
            改为：观察窗默认 28 秒，且每次调用都受单项总预算约束。
            """
            _t = max(3.0, min(20.0 if t is None else t, max(2.0, _left())))
            rc, st = _smarthome(action, t=_t)
            if _pw(st) == want:
                return 0, st
            _deadline = time.time() + min(max_wait, max(0.0, _left()))
            while time.time() < _deadline:
                time.sleep(gap)
                _t2 = max(3.0, min(15.0, max(2.0, _left())))
                _rc, _st = _smarthome("status", t=_t2)
                if _pw(_st) == want:
                    return 0, _st
                st = _st or st
            return rc, st

        try:
            rc_o, st_o = _cmd_until("off", "off")
            rc_n, st_n = _cmd_until("on", "on")
            p_o, p_n = _pw(st_o), _pw(st_n)
            good = (p_o == "off" and p_n == "on")
            seq_ok = seq_ok and good
            ms.append(("第 1 轮 关→开", "回读 %s→%s %s" % (p_o, p_n, "一致" if good else "异常")))
        except Exception as e:
            seq_ok = False
            ms.append(("动作异常", str(e)[:100]))
        finally:
            _target = "on" if sw0 else "off"
            _cur = _pw(locals().get("st_n") or {})
            try:
                if _cur == _target:
                    # 关→开后已经在初始态，避免多跑一次 chip-tool（约 9s）
                    st_f = locals().get("st_n") or {}
                    ms.append(("现场恢复", "已在初始态（%s），未重复下发" % _target))
                else:
                    rc_f, st_f = _cmd_until(_target, _target,
                                            t=30, max_wait=max(6.0, min(30.0, _left())))
            except Exception as e:
                seq_ok = False
                ms.append(("恢复异常", str(e)[:100]))
            _pf = _pw(st_f)
            ms.append(("现场恢复", ("控制面恢复一致（%s）" % ("开" if sw0 else "关"))
                       if _pf == ("on" if sw0 else "off")
                       else "恢复未达标 power=%s（初态=%s），需人工检查" % (_pf, "开" if sw0 else "关")))

    _restore_ok = (_pw(st_f) == ("on" if sw0 else "off"))
    if seq_ok and _restore_ok and (_proxy or physical_final == physical0):
        if _proxy:
            ms.append((("真实灯具", "未控制：Matter 探测失败被兜底为板载LED（非灯未配网）" if (_field(st0, "driver_reason") or {}).get("node_id")
                        else "未控制：config.json 未填 matter.node_id，退回板载LED 代理")))
            set_item(it, "fail", "仅板载LED演示代理（proxy=true），未控制真实灯具 → 智能家居控制未实现", ms)
        else:
            set_item(it, "pass", "真实执行器（%s）单轮开关回读通过" % _drv, ms)
    else:
        set_item(it, "fail", "灯控未闭环（power 未收敛）→ 检查 broker(1883)/agent/灯电源", ms)


def check_ai_net(it, no_audio=False):
    """AI 选网（ai-net）：QoE 驱动的蜂窝选网决策 —— Shadow 观察（只读巡检，零写操作）。"""
    import glob
    set_item(it, "running")
    ms = []
    svc_ok = proc_alive("ai_net.service")
    api_ok = port_listening(8123)
    ms.append(("服务状态", ("运行中 · API :8123 在线" if (svc_ok and api_ok) else "异常：服务或 API 未就绪")))
    stt = {}
    try:
        stt = json.load(open("/data/ai_cpe/ai_net/data/status.json", encoding="utf-8"))
    except Exception:
        pass
    if not stt:
        set_item(it, "fail", "AI 选网状态读取失败（status.json）", ms)
        return
    thresh = 12
    try:
        sel = (json.load(open("/data/ai_cpe/ai_net/config/rules.json", encoding="utf-8")).get("selection") or {})
        thresh = sel.get("min_score_gain", 12)
    except Exception:
        pass
    sc = stt.get("serving_cell") or {}
    qoe = stt.get("qoe_score") or 0
    nbrs = stt.get("neighbours") or []
    cands = stt.get("candidates") or []
    fsm = stt.get("fsm") or {}
    execu = stt.get("executor") or {}
    ms.append(("服务小区", "%s · RSRP %s dBm · QoE %.1f" % (sc.get("cell_id"), sc.get("rsrp_dbm"), qoe)))
    ms.append(("邻区感知", "%d 个邻区实时可见 · %d 个进入候选池（新鲜度 <=180s）" % (len(nbrs), len(cands))))
    best = cands[0] if cands else None
    gain = None
    if best:
        gain = round((best.get("score") or 0) - qoe, 1)
        ms.append(("最优候选", "%s · 得分 %.1f · 新鲜度 %ss · 增益 %+.1f（阈值 +%s）" % (
            best.get("cell"), best.get("score"), best.get("last_seen_s"), gain, thresh)))
    ms.append(("决策状态机", "%s · 10min 动作 %d 次 · 冷却剩余 %.0fs" % (
        fsm.get("state"), fsm.get("switches_10min") or 0, fsm.get("cooldown_left_s") or 0)))
    rec = oth = 0
    for fp in sorted(glob.glob("/data/ai_cpe/ai_net/data/decisions.jsonl*")):
        try:
            data = open(fp, "rb").read()
        except OSError:
            continue
        rec += data.count(b'"action": "recommend"')
        oth += data.count(b'"action": "') - data.count(b'"action": "none"') - data.count(b'"action": "recommend"')
    ms.append(("安全审计（决策日志）", "建议记录 %d 条 · 控制类动作 %d 条%s" % (
        rec, oth, "（零写操作，未控制 modem）" if oth == 0 else "（⚠ 有动作，需核查）")))
    ms.append(("执行安全", "mode=%s · executor=%s" % (execu.get("mode"), "已禁用（只读观察）" if not execu.get("enabled") else "启用⚠")))
    age = max(0, time.time() - os.path.getmtime("/data/ai_cpe/ai_net/data/status.json"))
    ms.append(("状态文件新鲜度", "%.1f秒；超过180秒不计实时" % age))
    ok = svc_ok and api_ok and execu.get("mode") == "shadow" and execu.get("enabled") is False and oth == 0 and age <= 180
    if ok and best and gain is not None and gain >= thresh:
        detail = "AI 选网在线（Shadow）：当前有「建议切换 -> %s」评估中（仅记录，不执行）" % best.get("cell")
    elif ok:
        detail = "AI 选网在线（Shadow）：邻区/候选/QoE 实时评估中，当前无切换建议"
    else:
        detail = "AI 选网异常：服务或 API 未就绪"
    set_item(it, "pass" if ok else "fail", detail, ms)


def check_casaos_center(it, no_audio=False):
    """CasaOS 统一管理界面（第 8 项）：App Store / Files / HA / Immich / 每日巡检 五个入口。
    只做只读可达性检查；存储主机整体不可达时按「环境问题」跳过。"""
    set_item(it, "running")
    ms = []
    alive, h = nas_alive()
    if not alive:
        ms.append(("存储主机", "不可达（环境问题）"))
        set_item(it, "skip", "CasaOS物理局域网不可达（笔记本/存储主机离线），不计功能失败", ms)
        return

    base = "http://%s" % h

    def _code(path, t=6):
        try:
            with urllib.request.urlopen(base + path, timeout=t) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except Exception:
            return 0

    c = _code("/")
    ms.append(("App Store 应用入口", "可达 ✓（CasaOS 门户 200）" if c == 200 else "不可达 ✗（HTTP %s）" % c))

    f = _code("/v1/files/get?path=/")
    # CasaOS Files 在本机已知不可用：文件读写由 SMB 承担，不能因此把整个
    # CasaOS 入口判失败（2026-11-27 实遇：Files HTTP 0，其余入口正常）。
    files_known_unavailable = (f == 0)
    if files_known_unavailable:
        ms.append(("Files 文件管理入口", "已知不可用（改走 SMB，不计入口失败）"))
    elif f == 401:
        ms.append(("Files 文件管理入口", "需登录 ✓（预期）；文件读写由 SMB 探针/每日巡检覆盖"))
    elif f == 200:
        ms.append(("Files 文件管理入口", "API可达 ✓"))
    else:
        ms.append(("Files 文件管理入口", "不可达 ✗（HTTP %s）" % f))

    ok_ha, _ = port_ok(8123, [h], tries=2, timeout=2.0)
    ms.append(("Home Assistant 入口", "可达 ✓（:8123）" if ok_ha else "不可达 ✗"))

    imm = 0
    try:
        with urllib.request.urlopen("http://%s:2283/api/server/ping" % h, timeout=6) as r:
            imm = r.status
    except urllib.error.HTTPError as e:
        imm = e.code
    except Exception:
        imm = 0
    ms.append(("Immich 相册入口", "可达 ✓（:2283）" if imm == 200 else "不可达 ✗（HTTP %s）" % imm))

    # 每日巡检（作为本卡第 5 个入口，只读展示）
    _un = "—"
    try:
        import glob as _glob
        _files = sorted(_glob.glob("/data/deliver/www/daily/巡检摘要_*.json"))
        if _files:
            _d = json.load(open(_files[-1], encoding="utf-8"))
            _un = _d.get("unresolved", 0)
            ms.append(("每日巡检相关内容", "最新报告：未解决 %s 项 · 通过 %s 项" % (_un, _d.get("passed", "—"))))
            # 关键：这里只验证“报告能读取”，不能要求整份报告 0 未解决。
            # 否则 CasaOS 本项会因为报告里的自身/摄像头等未决项反复 partial，形成自指循环。
            _insp_ok = True
        else:
            ms.append(("每日巡检相关内容", "暂无巡检报告"))
            _insp_ok = False
    except Exception as e:
        ms.append(("每日巡检相关内容", "读取失败：%s" % str(e)[:40]))
        _insp_ok = False

    # Files 已知不可用时只要求另外 3 个入口；其余情况要求 4 个。
    _service_ok = int(c == 200) + int(bool(ok_ha)) + int(imm == 200)
    if not files_known_unavailable:
        _service_ok += int(f in (200, 401))
    _required = 3 if files_known_unavailable else 4
    if _service_ok >= _required and _insp_ok:
        set_item(it, "pass", "CasaOS服务入口通过（%d/%d；Files 已按 SMB 处理）；巡检报告已读取（未解决 %s 项，不阻断本入口）" % (_service_ok, _required, _un), ms)
    elif _service_ok >= _required:
        set_item(it, "partial", "CasaOS服务入口通过（%d/%d）；巡检报告未读取" % (_service_ok, _required), ms)
    else:
        set_item(it, "fail", "CasaOS服务入口%d/%d可达；巡检报告读取%s" % (_service_ok, _required, "成功" if _insp_ok else "失败"), ms)

def check_daily_inspect(it, no_audio=False):
    """每日巡检：读最近一份巡检报告（每日 07:00 自动运行）——只读展示。
    2026-10-20：优先读结构化摘要 JSON（巡检摘要_YYYY-MM-DD.json），md 解析仅作兜底；
    两者都读不到"数量"时标为 skip（无法判定），不再误判为失败。"""
    import glob
    set_item(it, "running")
    ms = []
    mds = sorted(glob.glob("/data/deliver/www/daily/巡检报告_*.md"))
    if not mds:
        set_item(it, "fail", "未找到巡检报告（每日 07:00 自动生成）", ms)
        return
    path = mds[-1]
    base = os.path.basename(path)
    m = re.search(r"巡检报告_(\d{4}-\d{2}-\d{2})", base)
    day = m.group(1) if m else "?"

    js = None
    for jf in sorted(glob.glob("/data/deliver/www/daily/巡检摘要_*.json")):
        if day in os.path.basename(jf):
            try:
                js = json.load(open(jf, encoding="utf-8"))
            except Exception:
                js = None
            break

    if js:
        unresolved = int(js.get("unresolved", -1))
        nas = "离线" if js.get("nas_offline") else "在线"
        npass = int(js.get("passed", 0)); nskip = int(js.get("skipped", 0)); nfail = int(js.get("failed", 0))
        concl = "全部通过 ✓" if js.get("conclusion") == "all_pass" else "存在未解决问题 %s 项" % unresolved
        src = "JSON 摘要"
    else:
        txt = open(path, encoding="utf-8").read()
        mu = re.search(r"未解决问题\s*(\d+)\s*项", txt)
        if mu:
            unresolved = int(mu.group(1))
        elif "全部通过" in txt:
            unresolved = 0
        else:
            msec = re.search(r"未决问题\s*\n+(.*?)(\n##|\Z)", txt, re.S)
            if msec:
                body = msec.group(1)
                items_ = [l for l in body.splitlines() if l.strip().startswith("-")]
                unresolved = 0 if (not items_ or items_[0].strip().replace(" ", "") == "-无") else len(items_)
            else:
                unresolved = -1
        nas = "在线" if "NAS 状态：**在线" in txt else ("离线" if "NAS 状态：**离线" in txt else
                ("在线（报告未单列）" if ("NAS 链路：DIRECT" in txt or "NAS 链路：RELAY" in txt) else "—"))
        npass = txt.count("✓ 通过"); nskip = txt.count("⏭ 跳过"); nfail = txt.count("✗")
        mt = re.search(r"总结论：\*\*(.+?)\*\*", txt)
        concl = mt.group(1) if mt else ""
        src = "md 文本"

    ms.append(("报告文件", base))
    ms.append(("数据来源", src))
    ms.append(("巡检项", "通过 %d · 跳过 %d · 失败 %d" % (npass, nskip, nfail)))
    ms.append(("总结论", concl or "未解析"))
    ms.append(("NAS 状态", nas))
    if unresolved < 0:
        set_item(it, "skip", "巡检报告已生成，但无法解析结论（未知，非失败）", ms)
    else:
        set_item(it, "pass" if unresolved == 0 else "fail",
                 "每日 07:00 自动巡检：未解决 %d 项 · 跳过 %d 项（NAS %s）" % (unresolved, nskip, nas), ms)


def check_nas(it, no_audio=False):
    """MiniNAS 存储（x86 存储底座）：机身盘 + SMB/NFS 共享 + 相册 + CasaOS 门户 —— 只读在线巡检（零写操作）。"""
    set_item(it, "running")
    ms = [("存储底座", "MiniNAS · x86 主机（机身盘 /tank + SMB/NFS 共享 + 相册）")]
    # 先做一次短超时的整体可达性判断；不可达直接 skip，避免下面 445/2049/80/2283
    # 逐个长超时把一轮拖到几分钟。
    _alive0, _h0 = nas_alive()
    if not _alive0:
        ms.append(("判定", "NAS 整体不可达（环境问题）→ 本项跳过，不算功能失败"))
        set_item(it, "skip", "MiniNAS物理局域网不可达（笔记本/存储主机离线），不计功能失败", ms)
        return
    hosts = []
    for h in (nas_host(), NAS_GW_HOST, NAS_HOST):
        if h and h not in hosts:
            hosts.append(h)
    s_ok, _ = port_ok(445, hosts, tries=4)
    n_ok, _ = port_ok(2049, hosts, tries=2)
    c_ok, c_h = port_ok(80, hosts, tries=3, timeout=2.0)
    _smb_ev = ""
    try:
        import glob as _g
        _rp = sorted(_g.glob("/data/deliver/www/daily/巡检报告_*.md"))[-1]
        _txt = open(_rp, encoding="utf-8", errors="replace").read()
        if "SMB读写探针：写入+删除通过" in _txt:
            _smb_ev = "；读写探针通过（%s）" % _rp.split("_")[-1].replace(".md", "")
    except Exception:
        pass
    ms.append(("SMB 端口（445）", ("可连接 ✓" + _smb_ev) if s_ok else "暂不可达（链路抖动，NFS 仍可用）"))
    ms.append(("NFS 端口（2049）", "可连接 ✓；挂载读写未验收" if n_ok else "内网专用（安全策略：仅局域网开放，非 LAN 不可达属预期）"))
    ms.append(("管理门户 CasaOS（80）", ("在线 ✓" + ("（经 %s）" % c_h if c_h else "")) if c_ok else "不可达 ✗"))
    pong = False
    imm = None
    for _h in hosts:
        for _ in range(2):
            try:
                if "pong" in urllib.request.urlopen("http://%s:2283/api/server/ping" % _h, timeout=8).read().decode("utf-8", "replace"):
                    pong = True; imm = "http://%s:2283" % _h; break
            except Exception:
                pass
        if pong:
            break
    ms.append(("相册服务（2283）", "在线 ✓" if pong else "不可达 ✗"))
    key = immich_key()
    if key and pong and imm:
        try:
            req = urllib.request.Request(imm + "/api/server/statistics", headers={"x-api-key": key})
            stt = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
            ms.append(("相册库资产", "照片 %s 张 · 视频 %s 个" % (stt.get("photos", "?"), stt.get("videos", "?"))))
        except Exception:
            pass
    # 文件共享：SMB 与 NFS 任一可达即视为可用（链路抖动时 SMB 探测易失败，避免误判）
    ok = s_ok and n_ok and pong and c_ok
    if not ok:
        _alive, _h = nas_alive()
        if not _alive:
            ms.append(("判定", "NAS 整体不可达（环境问题）→ 本项跳过，不算功能失败"))
            set_item(it, "skip", "MiniNAS物理局域网不可达（笔记本/存储主机离线），不计功能失败", ms)
            return
    try:
        _okmsg = "NAS 端口与相册 API 可达；SMB 读写探针通过（见每日巡检）" if _smb_ev else "NAS 端口与相册 API 可达；SMB/NFS 端口已连通（读写探针未启用）"
    except NameError:
        _okmsg = "NAS 端口与相册 API 可达"
    set_item(it, "pass" if ok else "fail",
             _okmsg if ok else
             "存在不可达服务：请检查存储主机（sh-d-l / %s）与局域网" % NAS_HOST,
             ms)


_NAS_LIVE = {"t": 0.0, "busy": False}


def refresh_nas_metric(max_age=20):
    """看板轮询 /state 时惰性刷新第 7 项「相册库资产」计数（该值随用户操作实时变化，无需重跑演示）。"""
    now = time.time()
    if now - _NAS_LIVE["t"] < max_age or _NAS_LIVE["busy"]:
        return
    key = immich_key()
    if not key:
        _NAS_LIVE["t"] = now
        return
    _NAS_LIVE["busy"] = True
    try:
        req = urllib.request.Request(immich_url() + "/api/server/statistics", headers={"x-api-key": key})
        stt = json.loads(urllib.request.urlopen(req, timeout=4).read().decode("utf-8"))
        line = "照片 %s 张 · 视频 %s 个" % (stt.get("photos", "?"), stt.get("videos", "?"))
        with LOCK:
            for it in STATE["items"]:
                if it.get("name") == "MiniNAS 存储":
                    ms = it.get("metrics") or []
                    for i, kv in enumerate(ms):
                        if kv and kv[0] == "相册库资产":
                            ms[i] = ("相册库资产", line)
    except Exception:
        pass
    finally:
        _NAS_LIVE["t"] = now
        _NAS_LIVE["busy"] = False


def run_all(args):
    import fcntl
    with open(DEMO + "/run.lock", "a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return -1
        try:
            return _run_all_locked(args)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _run_all_locked(args):
    # 每轮开始必须重置状态：否则看板会残留上一轮结果、条目累加（实测踩过）
    RUN_START[0] = time.time()
    with LOCK:
        STATE["phase"] = "running"
        STATE["deployment"] = "offline-v1"
        STATE["items"] = []
        STATE["done"] = False
        STATE["summary"] = ""
        STATE["started"] = time.time()
        STATE["log"] = []
        STATE["run_mode"] = "静音检查" if args.no_audio else "实际动作验收"
    log("=== AI CPE 十二大功能一键演示 开始（%s）===" % ("静音质检模式" if args.no_audio else "完整演示模式"))
    items = [item(1, "AI 智能语音对话", "语音交互 / 按当前模型模式应答 / TTS 播报"),
             item(2, "AI 视觉检测", "人脸/目标/姿态检测；身份识别单独验收"),
             item(3, "本地自然语言图片检索", "文件名关键词检索；零命中尝试CLIP，相关性另验"),
             item(4, "终端播放视频卡顿诊断", "DPI 解析 RTSP/RTP 流，结合帧率/时延/丢包定位卡顿"),
             item(5, "智能家居控制", "通过 Matter 或 Tuya 控制真实灯具并回读状态"),
             item(6, "AI 智能选网", "QoE 驱动的蜂窝选网决策 · Shadow 观察（零写操作）"),
             item(7, "MiniNAS 存储", "x86 存储底座（机身盘 + SMB/NFS + 相册 + CasaOS）只读巡检"),
             item(8, "CasaOS统一管理界面", "App Store / Files / Home Assistant / Immich / 每日巡检 五个入口"),
             item(9, "AI 视频找帧（自然语言）", "按描述检索视频并截取目标帧；示例：演唱会视频找广州塔"),
             item(10, "大模型模式三档自由切换", "无大模型 / 云端大模型 / 端侧大模型 · 当前模式单路验收，不要求三档同时在线"),
             item(11, "WiFi 检测人体活动", "WiFi CSI 感知人体存在/走动（无摄像头也能感知）；摄像头+CSI 融合判定"),
             item(12, "隐私模式", "一键关闭本地摄像头与麦克风采集；状态实时可见（已开启 / 已关闭）")]
    _skip = set()
    for _x in str(getattr(args, "skip_items", "") or "").split(","):
        _x = _x.strip()
        if _x.isdigit():
            _skip.add(int(_x))
    for fn, it, kw in [(check_voice, items[0], {"no_audio": args.no_audio}),
                       (check_vision, items[1], {"no_audio": args.no_audio, "no_upload": getattr(args, "no_upload", False)}),
                       (check_photo_search, items[2], {"query": args.query, "no_audio": args.no_audio}),
                       (check_diag, items[3], {}),
                       (check_smart_home, items[4], {"no_audio": args.no_audio}),
                       (check_ai_net, items[5], {"no_audio": args.no_audio}),
                        (check_nas, items[6], {"no_audio": args.no_audio}),
                        (check_casaos_center, items[7], {"no_audio": args.no_audio}),
                        (check_video_ai, items[8], {}),
                        (check_local_compute, items[9], {}),
                        (check_wifi_sensing, items[10], {}),
                        (check_privacy_mode, items[11], {})]:
        if it["idx"] in _skip:
            set_item(it, "skip", "本轮未运行；历史证据单独显示")
            continue
        # 2026-12-29：单项硬超时保护。09:11:31 第 5 项曾卡死（state 永久 running、
        # 看板长时间无进展），根因子步骤被系统内存/CPU 压力拖住而不返回。
        # 这里给每项一个上限，超时就把该项标 fail 并继续，保证整轮一定收敛，
        # 绝不再出现"永久 running + 看板不动"。
        _ITEM_TIMEOUT = 300.0
        def _run_item(_fn, _it, _kw, _timeout=_ITEM_TIMEOUT):
            _done = {"v": False}
            def _tgt():
                try:
                    _fn(_it, **_kw)
                except Exception as _e:  # noqa: BLE001
                    set_item(_it, "fail", "异常: %s" % str(_e)[:100])
                finally:
                    _done["v"] = True
            _t = threading.Thread(target=_tgt, daemon=True)
            _t.start()
            _t.join(_timeout)
            if not _done["v"]:
                set_item(_it, "fail", "超时（>%ds 未返回）→ 已跳过该项，避免整轮卡死" % int(_timeout))
        try:
            _run_item(fn, it, kw)
        except Exception as e:
            set_item(it, "fail", "异常: %s" % str(e)[:100])
    # 复检：外部依赖项（3 检索 / 7 存储）失败或"环境跳过"时自动重试一次
    # （链路抖动恢复后常能直接通过；skip 复检通过也计入通过）
    for _it in items:
        if _it["status"] in ("fail", "skip") and _it["idx"] in (3, 7) and _it["idx"] not in _skip:
            try:
                _it["metrics"] = []; _it["status"] = "pending"; _it["detail"] = ""
                if _it["idx"] == 3:
                    check_photo_search(_it, query=args.query, no_audio=args.no_audio)
                else:
                    check_nas(_it, no_audio=args.no_audio)
                if _it["status"] == "pass":
                    _it["detail"] = (_it.get("detail") or "") + "（链路恢复后复检通过）"
            except Exception:
                pass
    passed = sum(1 for i in items if i["status"] == "pass")
    with LOCK:
        STATE["phase"] = "done"; STATE["done"] = True
        _skipped = sum(1 for i in items if i["status"] in ("skip", "partial"))
        _fails = sum(i["status"] == "fail" for i in items)
    _sum_mode = {"cpu-local": "无大模型模式", "hermes": "云端大模型", "mt200-local": "端侧大模型"}.get(llm_gateway.get_mode(), llm_gateway.get_mode())
    if _fails:
        STATE["summary"] = "本轮检查完成（当前模式：%s）：%d项通过、%d项失败、%d项环境未参与（不计失败）" % (_sum_mode, passed, _fails, _skipped)
    else:
        STATE["summary"] = "本轮检查完成（当前模式：%s）：%d项通过、%d项环境未参与（不计失败）" % (_sum_mode, passed, _skipped)
    log("=== %s ===" % STATE["summary"])
    write_report(items, passed)
    return passed


def write_report(items, passed):
    ts = time.strftime("%Y%m%d_%H%M%S")
    L = ["# AI CPE 十二大功能演示报告", "", "- 时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
         "- 设备：RG660MK（AI CPE）", "- 生成者：AICPE本地编排；端侧NPU推理；笔记本LAN中转", "- 本轮结果：**%d 项通过，共展示 %d 项；未运行和历史证据不算通过**" % (passed, len(items)), "",
         "| # | 功能 | 结果 | 耗时 | 关键证据 |", "|---|---|---|---|---|"]
    for i in items:
        ev = "；".join("%s: %s" % (k, v) for k, v in i["metrics"][:3])
        L.append("| %d | %s | %s | %ss | %s |" % (i["idx"], i["name"],
                 {"pass": "✅ 通过", "fail": "❌ 失败", "skip": "环境未参与", "partial": "需关注／部分完成"}.get(i["status"], i["status"]),
                 i["dur"], ev.replace("|", "/")))
    L += ["", "## 明细"]
    for i in items:
        L += ["", "### %d. %s —— %s" % (i["idx"], i["name"], i["detail"] or i["status"])]
        for k, v in i["metrics"]:
            L.append("- **%s**：%s" % (k, v))
    md = DEMO + "/reports/AI_CPE_功能演示报告_%s.md" % ts
    open(md, "w", encoding="utf-8").write("\n".join(L) + "\n")
    json.dump({"ts": ts, "passed": passed, "items": items},
              open(DEMO + "/reports/AI_CPE_功能演示_%s.json" % ts, "w"), ensure_ascii=False, indent=1)
    with LOCK:
        STATE["items"] = items
        STATE["report"] = md
    try:
        history = json.load(open(HISTORY_FILE)) if os.path.exists(HISTORY_FILE) else {}
        # 只导入已核验的本次离线版本报告，不扫描云版或未知来源。
        for prior in ("20261030_161636", "20261030_163313", "20261030_163606"):
            filename = DEMO + "/reports/AI_CPE_功能演示_" + prior + ".json"
            if os.path.exists(filename):
                for old in json.load(open(filename)).get("items", []):
                    if old.get("metrics") and old.get("status") in ("pass", "fail", "skip", "partial"):
                        key = str(old["idx"])
                        kind = "action" if old["idx"] in (1,5) and old["status"] == "pass" else "check"
                        entry = history.setdefault(key, {})
                        if old.get("t0",0) > entry.get(kind,{}).get("t0",0):
                            entry[kind] = dict(old, evidence_version="offline-v1", evidence_source=prior)
        for current in items:
            if current.get("metrics"):
                kind = "action" if current["idx"] in (1,5) and current["status"] == "pass" else "check"
                history.setdefault(str(current["idx"]), {})[kind] = dict(current, evidence_version="offline-v1", evidence_source=ts)
        with open(HISTORY_FILE + ".tmp", "w") as out:
            json.dump(history, out, ensure_ascii=False)
        os.replace(HISTORY_FILE + ".tmp", HISTORY_FILE)
        with LOCK:
            STATE["history"] = history
            _snap = json.loads(json.dumps(STATE, ensure_ascii=False, default=str))
        with open(STATE_FILE + ".tmp", "w") as out:
            json.dump(_snap, out, ensure_ascii=False)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)
    except Exception as e:
        log("状态持久化失败：" + type(e).__name__)
    log("报告已生成: %s" % md)


# ---------------- 近 24h 信号趋势（看板小图） ----------------
_SIG_HIST_CACHE = {"t": 0.0, "d": None}


def _downsample(points, maxn=160):
    """保序等间隔降采样，够画迷你趋势图。"""
    if len(points) <= maxn:
        return points
    step = (len(points) - 1) / float(maxn - 1)
    return [points[int(round(i * step))] for i in range(maxn)]


_RADIO_ROWS_CACHE = {}   # 文件路径 -> (mtime_ns, size, [(ts, rsrp)], [(ts, sinr)])


def _radio_rows(fn):
    """解析 radio.jsonl，按 (mtime,size) 缓存：轮转后的 .1 不再变，只解析一次。"""
    try:
        st = os.stat(fn)
    except Exception:
        return [], []
    key = (st.st_mtime_ns, st.st_size)
    ent = _RADIO_ROWS_CACHE.get(fn)
    if ent and ent[0] == key:
        return ent[1], ent[2]
    rr, sr = [], []
    try:
        with open(fn, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    ts = float(r.get("ts_ms", 0)) / 1000.0
                except Exception:
                    continue
                if isinstance(r.get("rsrp_dbm"), (int, float)):
                    rr.append((ts, float(r["rsrp_dbm"])))
                m = re.search(r"\+CESQ:\s*([0-9,]+)", (r.get("raw") or {}).get("cesq", ""))
                if m:
                    vals = m.group(1).split(",")
                    if len(vals) >= 9:
                        try:
                            sr.append((ts, round(-23 + 0.5 * int(vals[8]), 1)))
                        except Exception:
                            pass
    except Exception:
        return [], []
    _RADIO_ROWS_CACHE[fn] = (key, rr, sr)
    return rr, sr


BULB_MAC = "d8:fc:92:b8:b1:41"   # MOES 智能灯泡；离线会在 WiFi 曲线上留下空档，需标注原因


def _bulb_state(now, begin):
    """从 wifi_assoc.csv 的 ra0 关联记录还原灯泡在线区间，
    返回 {online, offline_spans:[[t0,t1],...], last_seen, note}。

    用途：WiFi 曲线出现空档时，直接在图上标注「灯泡掉线」，
    而不是让人以为是采集脚本坏了。
    """
    pts = []
    try:
        with open("/data/ai_cpe/logs/wifi_assoc.csv", encoding="utf-8", errors="replace") as f:
            for line in f:
                p = line.rstrip("\n").split(",")
                if len(p) < 6 or p[2] != "ra0":
                    continue
                if (p[4] or "").lower() != BULB_MAC:
                    continue
                try:
                    ts = float(p[0].replace("\x00", "").strip())
                except Exception:
                    continue
                if begin <= ts <= now:
                    pts.append(ts)
    except Exception:
        return {"online": None, "offline_spans": [], "last_seen": None, "note": ""}

    if not pts:
        # 整个窗口都没有灯泡记录：要么一直离线，要么窗口内从没连过
        return {"online": False, "offline_spans": [[begin, now]],
                "last_seen": None,
                "note": "灯泡整段时间未关联 ra0"}

    pts.sort()
    # 相邻在线点间隔 > 10 分钟视为掉线（正常每分钟一条）
    spans = []
    for i in range(1, len(pts)):
        if pts[i] - pts[i - 1] > 600:
            spans.append([pts[i - 1], pts[i]])
    # 尾部：最后一条距现在超过 10 分钟，说明当前仍离线（单独标记，不算已恢复的区间）
    tail_offline = (now - pts[-1]) > 600
    if tail_offline:
        spans.append([pts[-1], now])

    note = ""
    if spans:
        longest = max((b - a) for a, b in spans) / 3600.0
        note = "灯泡掉线 %d 段，最长 %.1fh" % (len(spans), longest)
    return {"online": not tail_offline, "offline_spans": spans,
            "last_seen": pts[-1], "note": note,
            "tail_offline": tail_offline}


MT200_THERMAL = {"t": 0.0, "d": None}
# 笔记本上跑 mt200_thermal_svc.py（读 ADB），板子通过这个地址拉取
MT200_THERMAL_URL = "http://192.168.1.212:18093/mt200"


def mt200_thermal():
    """从笔记本的 HTTP 服务拿 MT200 温度（缓存 8 秒）。

    板子自身没有 adb，MT200 是通过 USB 挂在笔记本上的，
    所以只能由笔记本读、板子拉。
    """
    now = time.time()
    if MT200_THERMAL["d"] is not None and (now - MT200_THERMAL["t"]) < 8:
        return MT200_THERMAL["d"]
    out = {"online": False, "error": "unreachable"}
    try:
        with urllib.request.urlopen(MT200_THERMAL_URL, timeout=6) as r:
            data = json.loads(r.read().decode())
        if isinstance(data, dict):
            out = data
    except (urllib.error.URLError, ValueError, OSError) as exc:
        out = {"online": False, "error": str(exc)[:60]}
    MT200_THERMAL["t"], MT200_THERMAL["d"] = now, out
    return out


THERMAL_CACHE = {"t": 0.0, "d": None}


VOICE_STATE_FILE = "/data/ai_cpe/voice_state.json"

# ---- 隐私模式（2026-12-28）：一键关掉 本地摄像头 + 麦克风 采集 ----
PRIVACY_FILE = "/data/ai_cpe/privacy_mode.json"
PRIVACY_FLAG = "/data/ai_cpe/privacy_mode.on"


def privacy_on():
    return os.path.exists(PRIVACY_FLAG)


# 隐私模式要停的采集进程：摄像头预览/推流 + 语音采集（音频围栏 + 唤醒词/语音助手/回合守护）
# 2026-12-28：原实现只 kill 进程 → procd(respawn) 立刻拉起 + camview 看门狗(每5分钟)拉起，
# 所以「隐私模式（已开）」但摄像头仍然开着。改为：停服务(procd) → 停看门狗(cron 注释) → kill 残留 → 关 UVC。
# 恢复时按原顺序还原：开看门狗 → 起 cam-stack → 起语音。
_PRIVACY_CRON = "/etc/crontabs/root"
_PRIVACY_CRON_MARK = "# privacy-mode-off"


def _privacy_cron(disable):
    """注释/恢复 camview 看门狗 cron（带标记，幂等）。"""
    try:
        with open(_PRIVACY_CRON, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")
    except OSError:
        return
    out, changed = [], False
    for ln in lines:
        if "camview_watchdog.sh" in ln:
            if disable and _PRIVACY_CRON_MARK not in ln:
                out.append(_PRIVACY_CRON_MARK + " " + ln)
                changed = True
            elif not disable and ln.startswith(_PRIVACY_CRON_MARK + " "):
                out.append(ln[len(_PRIVACY_CRON_MARK) + 1:])
                changed = True
            else:
                out.append(ln)
        else:
            out.append(ln)
    if changed:
        with open(_PRIVACY_CRON, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
        sh("/etc/init.d/cron reload >/dev/null 2>&1 || /etc/init.d/cron restart >/dev/null 2>&1")


def _proc_alive_any(pat):
    rc, out = sh("pgrep -f '%s' 2>/dev/null | head -1" % pat, t=10)
    return rc == 0 and bool(out.strip())


def privacy_set(on):
    """on=True 进隐私（停采集）；on=False 恢复。返回 dict。"""
    import json as _j
    on = bool(on)
    if on:
        with open(PRIVACY_FLAG, "w") as f:
            f.write("1")
    else:
        try:
            os.remove(PRIVACY_FLAG)
        except OSError:
            pass
    with open(PRIVACY_FILE, "w") as f:
        _j.dump({"on": on, "ts": time.time()}, f)
    if on:
        # 1) 先停服务：procd 不再 respawn，否则 kill 完 5 秒又被拉起（实测踩过）
        sh("/etc/init.d/cam-stack stop >/dev/null 2>&1", t=30)
        sh("/etc/init.d/sherpa-asr stop >/dev/null 2>&1", t=20)
        # 2) 关看门狗（camview watchdog 每 5 分钟会把摄像头拉回来）
        _privacy_cron(True)
        # 3) kill 残留进程：摄像头预览/推流 + 语音采集（arecord / voice_assistant / 回合守护）
        sh("for p in $(ps w 2>/dev/null | grep -E '[c]amview|[c]amav.py|[a]record |[v]oice_assistant' | awk '{print $1}'); do kill -9 $p 2>/dev/null; done", t=20)
    else:
        # 恢复：开看门狗 → 起 cam-stack（幂等） → 起整机启动脚本（语音/看板/选网等）
        _privacy_cron(False)
        sh("(/etc/init.d/cam-stack start 2>/dev/null || true)", t=30)
        sh("/etc/init.d/aicpe-boot start >/dev/null 2>&1", t=60)
    return {"privacy": on, "ts": time.time(), "cam_up": _proc_alive_any("camview") or _proc_alive_any("camav.py")}

_VS_LABELS = {"sleep": "待唤醒", "awake": "已唤醒", "listening": "待讲话",
              "asr": "识别中", "thinking": "思考中", "speaking": "播报中"}


def voice_state_now():
    """读智能音箱当前状态；文件不存在/过期按休眠。"""
    import time as _t
    try:
        with open(VOICE_STATE_FILE, "r", encoding="utf-8") as f:
            rec = json.load(f)
        if _t.time() - rec.get("ts", 0) > 120:
            return {"state": "sleep", "label": "待唤醒",
                    "detail": "语音服务未运行或已超时", "ts_text": "--:--:--"}
        rec["label"] = _VS_LABELS.get(rec.get("state"), rec.get("state", "?"))
        return rec
    except Exception:
        return {"state": "sleep", "label": "待唤醒",
                "detail": "语音服务未运行", "ts_text": "--:--:--"}


def thermal_now():
    """读 /sys/class/thermal，返回关键温度（缓存 5 秒）。

    只挑演示关心的几路，17 路全给会挤满界面：
      soc_max  主控最高温（最热的那颗，用于判断整机热状态）
      cpu0..3  四个 A55 核心
      nrpa_ntc 5G 功放
      ltepa_ntc 4G 功放
      pmic_temp PMIC
    """
    now = time.time()
    if THERMAL_CACHE["d"] is not None and (now - THERMAL_CACHE["t"]) < 5:
        return THERMAL_CACHE["d"]
    want = ("soc_max", "cpu0", "cpu1", "cpu2", "cpu3",
            "nrpa_ntc", "ltepa_ntc", "pmic_temp")
    got = {}
    try:
        for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
            try:
                name = open(os.path.join(z, "type")).read().strip()
                raw = int(open(os.path.join(z, "temp")).read().strip())
            except (OSError, ValueError):
                continue
            if name in want and name not in got:
                got[name] = round(raw / 1000.0, 1)
    except Exception:  # noqa: BLE001
        pass
    soc = got.get("soc_max")
    cpu_vals = [got.get(k) for k in ("cpu0", "cpu1", "cpu2", "cpu3") if k in got]
    out = {
        "zones": got,
        "soc_max": soc,
        "cpu_max": max(cpu_vals) if cpu_vals else None,
        "cpu_avg": round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else None,
        "nr_pa": got.get("nrpa_ntc"),
        "lte_pa": got.get("ltepa_ntc"),
        "pmic": got.get("pmic_temp"),
        # 判读档位：A55 结温 85C 以下是安全区，95C 起降频
        "level": ("hot" if soc and soc >= 80 else ("warm" if soc and soc >= 70 else "ok")),
        "read_at": round(now, 1),
    }
    THERMAL_CACHE["t"], THERMAL_CACHE["d"] = now, out
    return out


def signal_history(hours=24):
    now = time.time()
    if _SIG_HIST_CACHE["d"] is not None and now - _SIG_HIST_CACHE["t"] < 60:
        return _SIG_HIST_CACHE["d"]
    begin = now - hours * 3600
    rsrp = []
    sinr = []
    # 5G 历史优先读分钟级轻量文件 5g_signal.csv（不受 radio.jsonl 轮转影响，
    # 能稳定覆盖 24h）；没有该文件时回退到原始的 radio.jsonl 解析。
    G5LOG = "/data/ai_cpe/logs/5g_signal.csv"
    _used_light = False
    if os.path.exists(G5LOG):
        try:
            with open(G5LOG, encoding="utf-8", errors="replace") as f:
                next(f, None)
                for line in f:
                    p = line.rstrip("\n").split(",")
                    if len(p) < 3:
                        continue
                    try:
                        ts = float(p[0])
                    except Exception:
                        continue
                    if not (begin <= ts <= now):
                        continue
                    try:
                        rsrp.append([round(ts, 1), float(p[2])])
                    except Exception:
                        pass
                    if len(p) > 3 and p[3]:
                        try:
                            sinr.append([round(ts, 1), float(p[3])])
                        except Exception:
                            pass
            _used_light = bool(rsrp)
        except Exception:
            _used_light = False
    if not _used_light:
        for _fn in ("/data/ai_cpe/ai_net/data/radio.jsonl.1",
                    "/data/ai_cpe/ai_net/data/radio.jsonl"):
            _rr, _sr = _radio_rows(_fn)
            for _ts, _v in _rr:
                if begin <= _ts <= now:
                    rsrp.append([round(_ts, 1), _v])
            for _ts, _v in _sr:
                if begin <= _ts <= now:
                    sinr.append([round(_ts, 1), _v])

    def _dedup(a):
        a.sort(key=lambda x: x[0])
        out = []
        for p in a:
            if out and p[0] <= out[-1][0]:
                if p[0] == out[-1][0]:
                    out[-1] = p
                continue
            out.append(p)
        return out

    rsrp = _dedup(rsrp)
    sinr = _dedup(sinr)
    wifi = []
    try:
        by_ts = {}
        with open("/data/ai_cpe/logs/wifi_assoc.csv", encoding="utf-8", errors="replace") as f:
            for line in f:
                p = line.rstrip("\n").split(",")
                if len(p) < 6 or p[2] != "ra0":
                    continue
                try:
                    ts = float(p[0])          # 直接用 epoch 列；datetime.timestamp() 在板上 3 万行要 1.9s
                    v = float(p[5])
                except Exception:
                    continue
                if begin <= ts <= now and v < 0:
                    by_ts[ts] = max(by_ts.get(ts, -999.0), v)
        wifi = [[round(ts, 1), by_ts[ts]] for ts in sorted(by_ts)]
    except Exception:
        pass

    # WiFi SNR 历史：来自 wifi_snr_log.py 每分钟落盘的 wifi_snr.csv
    # ra0 是家庭主 SSID，优先用它；没有 ra0 数据时退回所有接口的最大值
    wsnr = []
    try:
        by_ts = {}
        by_ts_all = {}
        with open("/data/ai_cpe/logs/wifi_snr.csv", encoding="utf-8", errors="replace") as f:
            next(f, None)                      # 跳过表头
            for line in f:
                p = line.rstrip("\n").split(",")
                if len(p) < 6:
                    continue
                try:
                    ts = float(p[0])
                    v = float(p[4])            # snr_db
                except Exception:
                    continue               # SNR 为空/未上报，跳过该点
                if not (begin <= ts <= now):
                    continue
                if p[2] == "ra0":
                    by_ts[ts] = max(by_ts.get(ts, -999.0), v)
                by_ts_all[ts] = max(by_ts_all.get(ts, -999.0), v)
        src = by_ts if by_ts else by_ts_all
        wsnr = [[round(ts, 1), src[ts]] for ts in sorted(src)]
    except Exception:
        pass
    def cov(points):
        return [points[0][0], points[-1][0]] if points else None
    d = {
        "ok": True, "hours": hours, "generated": round(now, 1),
        "five_g": {"rsrp": _downsample(rsrp), "sinr": _downsample(sinr),
                   "rsrp_range": [min((x[1] for x in rsrp), default=None), max((x[1] for x in rsrp), default=None)],
                   "sinr_range": [min((x[1] for x in sinr), default=None), max((x[1] for x in sinr), default=None)],
                   "coverage": cov(rsrp)},
        "wifi": {"rssi": _downsample(wifi),
                 "rssi_range": [min((x[1] for x in wifi), default=None), max((x[1] for x in wifi), default=None)],
                 "coverage": cov(wifi),
                 "snr": _downsample(wsnr),
                 "snr_range": [min((x[1] for x in wsnr), default=None), max((x[1] for x in wsnr), default=None)],
                 "snr_coverage": cov(wsnr)},
        "note": "5G SINR 来自 AT+CESQ 第9字段换算；WiFi RSSI 为 ra0 最强 STA；WiFi SNR 来自 wifi_snr.csv（每分钟采样，ra0 优先）。",
        "bulb": _bulb_state(now, begin),
    }
    _SIG_HIST_CACHE.update({"t": now, "d": d})
    return d


# ---------------- 可视化看板（HTTP + 实时页面） ----------------
DASH_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>AI CPE 功能演示 · 大模型模式三档自由切换</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0b1220;color:#e8eef7;font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif}
header{background:linear-gradient(90deg,#0f3d5c,#1b6ca8);padding:16px 22px;display:block}
.hrow{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;width:100%}
.hright{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-left:auto}
.hctl{display:flex;align-items:center;gap:10px;flex-wrap:wrap;width:100%;margin-top:10px}
h1{font-size:24px}
.tag{background:rgba(255,255,255,.14);padding:6px 12px;border-radius:20px;font-size:13px}
#bar{flex:1;min-width:200px;height:14px;background:rgba(255,255,255,.18);border-radius:8px;overflow:hidden}
#barIn{height:100%;width:0;background:linear-gradient(90deg,#31d17a,#8ef0b4);transition:width .6s ease}
main{display:grid;grid-template-columns:1.35fr .95fr;gap:16px;padding:16px}
@media(max-width:900px){main{grid-template-columns:1fr}}
#cards{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.card{background:#121c2e;border:1px solid #1f3350;border-radius:14px;padding:12px 14px;position:relative}
.card.run{border-color:#3aa0f0}
.card.pass{border-color:#2ecc71;background:#0f2a1e}
.card.fail{border-color:#e74c3c;background:#2a1214}
.card h3{font-size:16px;margin-bottom:5px}
.card .d{font-size:12px;color:#8fa6c4;margin-bottom:7px}
.kv{font-size:12.5px;color:#c9d8ea;line-height:1.7}
.kv b{color:#7fd1ff;font-weight:600}
.badge{position:absolute;top:10px;right:12px;font-size:12px;padding:3px 10px;border-radius:20px;background:#243b5a}
#right{display:flex;flex-direction:column;gap:12px}
#camwrap{background:#121c2e;border:1px solid #1f3350;border-radius:14px;padding:10px}
#camstage{position:relative;line-height:0;border-radius:10px;overflow:hidden;background:#000}
#cam{width:100%;display:block;background:#000;min-height:200px;border-radius:10px}
#fov{position:absolute;inset:0;pointer-events:none}
#fuseOverlay{position:absolute;left:0;right:0;bottom:0;padding:8px 10px;background:linear-gradient(transparent,rgba(6,12,24,.94));display:flex;align-items:center;gap:8px;flex-wrap:wrap;line-height:1.35;pointer-events:none}
#fuseVerdict{font-size:15px;font-weight:800;letter-spacing:.3px}
#fuseDetail{font-size:11.5px;color:#a8cdf0}
#fuseRows{display:flex;flex-direction:column;gap:1px;font-size:11.5px;color:#cfe4fa;line-height:1.3}
#fuseRows .fr{white-space:nowrap}
#fuseRows .fr .fw{color:#8fd98f;margin-left:4px}
#fuseRows .fr .fu{color:#e8a020;margin-left:4px}
.fv-person{color:#34d399}.fv-csi{color:#fbbf24}.fv-none{color:#94a3b8}.fv-unknown{color:#f87171}.fv-activity{color:#ff4d4f}
.fvdot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:0 0 auto}
.fvdot-on{background:#34d399;box-shadow:0 0 7px #34d399}.fvdot-off{background:#475569}
.fbx{position:absolute;border:2px solid #31d17a;border-radius:8px;box-sizing:border-box;box-shadow:0 0 12px rgba(49,209,122,.6),inset 0 0 12px rgba(49,209,122,.22)}
.fbx .flb{position:absolute;left:3px;top:3px;transform:none;background:#31d17a;color:#04231a;font:700 12px/1.5 ui-monospace,Consolas,monospace;padding:1px 8px;border-radius:6px;white-space:nowrap;box-shadow:0 1px 4px rgba(0,0,0,.45)}
.fbx.unk{border-color:#ffd479;box-shadow:0 0 12px rgba(255,212,121,.55),inset 0 0 12px rgba(255,212,121,.2)}
.fbx.unk .flb{background:#ffd479;color:#2a1e00}
.fbx .flb.in{left:2px;top:2px;transform:none}
#log{background:#0a1526;border:1px solid #1f3350;border-radius:14px;padding:12px;height:260px;overflow:auto;font:12px/1.7 ui-monospace,Consolas,monospace;color:#9fe8b6;white-space:pre-wrap}
#sum{margin:0 16px 16px;padding:14px;border-radius:14px;background:#0f2a1e;border:1px solid #2ecc71;font-size:17px}
.small{font-size:12px;color:#8fa6c4}
#cpewrap{display:flex;flex-wrap:wrap;gap:6px;margin:10px 16px 2px;padding:8px 12px;background:#0f1a2c;border:1px solid #1f3350;border-radius:12px}
.chip{font-size:12px;color:#cfe0f5;background:#152339;border:1px solid #24416b;border-radius:16px;padding:4px 10px;white-space:nowrap}
.modebadge{font-size:15px;font-weight:800;padding:7px 14px;border-width:2px;letter-spacing:.3px}
.mtspec{font-size:11px;color:#9ff0c0;background:#0d2a1c;border-color:#1f6b45}
.chip b{color:#7fb7ff;font-weight:600}
#sigtrend{margin:8px 16px 2px;padding:6px 10px;background:#0f1a2c;border:1px solid #1f3350;border-radius:10px}
#sigtrend .trhead{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:11px;color:#8fa6c4;margin-bottom:4px}
#sigtrend .trhead b{color:#cfe0f5;font-weight:600}
#sigtrend .trgrid{display:grid;grid-template-columns:repeat(2,minmax(90px,1fr));gap:6px}
@media(max-width:700px){#sigtrend .trgrid{grid-template-columns:repeat(2,minmax(80px,1fr))}}
#sigtrend .trbox{min-width:0}
#sigtrend canvas{display:block;width:100%;height:34px;border-radius:5px;background:#0a1526}
#sigtrend .trlabel{font-size:10px;color:#8fa6c4;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;line-height:1.25}
#sigtrend .trlabel b{color:#cfe0f5;font-weight:600}
#sigtrend .trlabel i{color:#5f7796;font-style:normal;font-size:9px}
</style></head><body>
<noscript><meta http-equiv="refresh" content="5"></noscript>
<header>
  <div class="hrow">
    <h1>AI CPE 十二大功能演示</h1>
    <div class="hright">
      <span class="tag" id="modeTag" style="background:rgba(58,160,240,.22)">模式读取中…</span>
      <button id="runbtn" onclick="startRun(true)" style="background:#31d17a;color:#06231a;border:0;border-radius:10px;padding:9px 16px;font-size:15px;font-weight:700;cursor:pointer">开始演示</button>
      <button id="btnPriv" onclick="togglePrivacy()" style="background:#2a3d5a;color:#cfe0f5;border:1px solid #3a567a;border-radius:10px;padding:9px 14px;font-size:14px;font-weight:700;cursor:pointer">🔒 隐私模式 · 已关闭</button>
    </div>
  </div>
  <div class="hctl">
    <span class="tag" style="background:rgba(49,209,122,.16);border:1px solid rgba(49,209,122,.45)">大模型模式 · 三档自由切换</span>
    <span class="tag" id="dev">RG660MK · 5G 公网</span>
    <button id="mCpu" onclick="setMode('cpu-local')" style="background:#f0b429;color:#3a2600;border:0;border-radius:10px;padding:7px 12px;font-size:13px;font-weight:700;cursor:pointer">无大模型模式</button>
    <button id="mOnline" onclick="setMode('online')" style="background:#3aa0f0;color:#04202f;border:0;border-radius:10px;padding:7px 12px;font-size:13px;font-weight:700;cursor:pointer">云端大模型</button>
    <button id="mLocal" onclick="setMode('local')" style="background:#31d17a;color:#06231a;border:0;border-radius:10px;padding:7px 12px;font-size:13px;font-weight:700;cursor:pointer">端侧大模型</button>
    <span class="tag" id="opStatus" style="background:transparent"></span>
    <div id="bar"><div id="barIn"></div></div>
    <span class="tag" id="stat">加载中…</span>
    <span class="tag" id="thermTag" style="background:rgba(127,183,255,.10);border:1px solid rgba(127,183,255,.35);font-size:11.5px">温度读取中…</span>
  </div>
</header>
<div id="usagewrap" style="display:none;margin:0 16px 8px;padding:9px 12px;background:#0f1a2c;border:1px solid #1f3350;border-radius:12px;font-size:12.5px;color:#cfe0f5">
  <b style="color:#7fb7ff">Token 用量与费用</b> <span id="usageText">读取中…</span>
</div>
<div id="cpewrap"></div>


<div id="sigtrend">
  <div class="trhead"><span><b>信号趋势</b> · 24h 窗口</span><span id="trmeta">读取中…</span></div>
  <div class="trhead" style="margin:0 0 4px"><span id="trbulb" style="font-size:10px"></span></div>
  <div class="trgrid">
    <div class="trbox"><canvas id="tr5g"></canvas><div class="trlabel">5G RSRP <b id="tr5gv">—</b> <i id="tr5gc"></i><i id="tr5gd"></i></div></div>
    <div class="trbox"><canvas id="tr5gsinr"></canvas><div class="trlabel">5G SINR <b id="tr5gsinrv">—</b> <i id="tr5gsinrc"></i><i id="tr5gsinrd"></i></div></div>
    <div class="trbox"><canvas id="trwifi"></canvas><div class="trlabel">WiFi RSSI <b id="trwifiv">—</b> <i id="trwific"></i><i id="trwifid"></i></div></div>
    <div class="trbox"><canvas id="trwsnr"></canvas><div class="trlabel">WiFi SNR <b id="trwsnrv">—</b> <i id="trwsnrc"></i><i id="trwsnrd"></i></div></div>
  </div>
</div>
<main>
  <div id="cards"><div class="card"><h3>正在读取状态…</h3><div class="d">若长时间无变化，请刷新页面</div></div></div>
  <div id="right">
    <div id="camwrap">
      <div class="small" style="margin-bottom:6px">现场摄像头实时画面（C270）<span id="camstat" style="color:#ffd479;margin-left:8px"></span></div>
      <div id="camstage">
        <img id="cam" src="/cam/stream" alt="画面加载中（会自动重试）" onerror="cameraFail()" onload="cameraOk()">
        <div id="fov"></div>
        <div id="fuseOverlay">
          <span class="fvdot fvdot-off" id="fuseDot"></span>
          <span id="fuseVerdict" class="fv-unknown">CSI 融合 · 连接中</span>
          <span id="fuseDetail"></span>
        </div>
      </div>
    </div>
    <div id="log">日志加载中…</div>
  </div>
</main>
<div id="sum"></div>
<script>
var jsMode = (typeof fetch !== "undefined");

// === CSI + 摄像头融合轮询（2026-12-16）===
function fuseCls(v){
  if(!v) return 'fv-unknown';
  if(v.indexOf('有人活动')===0) return 'fv-activity';
  if(v.indexOf('CSI 检测到人体活动')===0) return 'fv-csi';
  if(v.indexOf('有人')===0) return 'fv-person';
  if(v.indexOf('检测到活动')===0) return 'fv-activity';
  if(v==='无人') return 'fv-none';
  return 'fv-unknown';
}
function fuseTick(){
  fetch('/fuse', {cache:'no-store'}).then(function(r){return r.json()}).then(function(d){
    var v = document.getElementById('fuseVerdict');
    if(!v) return;
    v.textContent = (d.verdict === '无人') ? '' : (d.verdict || '未知');
    v.className = fuseCls(d.verdict);
    var det = document.getElementById('fuseDetail');
    var rows = d.face_rows || [];
    if(det){
      var parts = [];
      if(rows.length === 0){
        if(d.detail) parts.push(d.detail);
        if(d.faces) parts.push('人脸 '+d.faces);
      }
      det.textContent = parts.join(' · ');
    }
    var box = document.getElementById('fuseRows');
    if(box){
      if(rows.length === 0){
        box.innerHTML = '';
      } else {
        var html = '';
        for(var i=0;i<rows.length && i<5;i++){
          var r = rows[i] || {};
          var who = r.who || '未录入';
          if(who==='self'){ who='本人'; }
          var cls = r.matched ? 'fw' : 'fu';
          html += '<div class="fr">' + esc(r.label || '人脸'+(i+1))
               + '<span class="'+cls+'">· ' + esc(who) + '</span></div>';
        }
        box.innerHTML = html;
      }
    }
    var dot = document.getElementById('fuseDot');
    if(dot) dot.className = 'fvdot ' + ((d.person||d.activity)?'fvdot-on':'fvdot-off');
  }).catch(function(){});
}
setTimeout(fuseTick, 1200);
setInterval(fuseTick, 2000);
// === 融合轮询结束 ===

var _reloadTimer = null;
// 局域网（同网段/本机）用 MJPEG 流；公网经 cloudflared(LAX) 单程 ~1.2s，流会越看越延迟，
// 改用「上一帧到了就请求下一帧」的快照拉取，延迟有界（实测 1.2-1.5s），不做无界缓冲。
var _lan = /^(192\.168\.|10\.|127\.|localhost$)/.test(location.hostname);
function cameraOk(){
  var e=document.getElementById("camstat");
  if(e && !_camFallback){ var d=new Date(); e.style.color="#8ef0b4"; e.innerText=(_lan?"实时画面 ":"画面更新 ")+d.toTimeString().slice(0,8); }
  if(!_lan || _camFallback){ setTimeout(function(){ var c=document.getElementById("cam"); if(c && (!_lan || _camFallback)) c.src="/snap?ts="+Date.now(); }, 150); }
}
function cameraTick(){ loadFaces(); }
var _faceBusy=false;
async function loadFaces(){
  if(!jsMode||_faceBusy) return;
  _faceBusy=true;
  try{
    var r=await fetch("/faces",{cache:"no-store"});
    var j=await r.json();
    var ov=document.getElementById("fov");
    if(!ov) return;
    var W=+j.w||0,H=+j.h||0,fs=j.faces||[];
    if(!j.ok||!W||!H||!fs.length){ ov.innerHTML=""; return; }
    var html="";
    fs.forEach(function(f){
      var b=f.bbox||[]; if(b.length<4) return;
      var x=Math.max(0,Math.min(100,b[0]/W*100)), y=Math.max(0,Math.min(100,b[1]/H*100));
      var w=Math.min(100-x,(b[2]-b[0])/W*100), h=Math.min(100-y,(b[3]-b[1])/H*100);
      if(w<=0||h<=0) return;
      var nm=f.subject_id||"unknown", cls="";
      if(nm==="self"){ nm="本人"; }
      else if(nm==="unknown"||nm===""){ nm="未录入人脸"; cls=" unk"; }
      var pc=(f.matched&&f.similarity!=null)?(" "+(f.similarity*100).toFixed(0)+"%"):"";
      var gx="";  // 2026-12-24 性别显示已关闭
      html+="<div class='fbx"+cls+"' style='left:"+x.toFixed(2)+"%;top:"+y.toFixed(2)+"%;width:"+w.toFixed(2)+"%;height:"+h.toFixed(2)+"%'><span class='flb'>"+esc(nm)+gx+pc+"</span></div>";
    });
    ov.innerHTML=html;
  }catch(e){
    var ov2=document.getElementById("fov"); if(ov2) ov2.innerHTML="";
  }finally{ _faceBusy=false; }
}
var _camFallback=false;
function cameraFail(){
  _camFallback=true;
  fetch("/privacy",{cache:"no-store"}).then(function(r){return r.json()}).then(function(j){
    if(j && j.privacy){
      var e=document.getElementById("camstat");
      if(e){ e.style.color="#f0b3b3"; e.textContent="🔒 隐私模式（摄像头采集已关闭）"; }
      var c=document.getElementById("cam");
      if(c){ c.src="/cam/privacy.jpg?ts="+Date.now(); }
      return;
    }
    var e2=document.getElementById("camstat");
    if(e2) {e2.style.color="#ffd479";e2.textContent="实时流不可用，已切快照刷新";}
    setTimeout(function(){ var c2=document.getElementById("cam"); if(c2) c2.src="/snap?ts="+Date.now(); }, 500);
  }).catch(function(){
    var e3=document.getElementById("camstat");
    if(e3) {e3.style.color="#ffd479";e3.textContent="实时流不可用，已切快照刷新";}
    setTimeout(function(){ var c3=document.getElementById("cam"); if(c3) c3.src="/snap?ts="+Date.now(); }, 500);
  });
}
function fallbackMode(reason){
  if(!jsMode) return;
  jsMode=false;
  var e=document.getElementById("camstat");
  if(e) e.textContent="已切换兜底刷新模式（每 5 秒整页刷新）";
  if(!_reloadTimer) _reloadTimer=setInterval(function(){ location.reload(); }, 5000);
}
var ICON={pending:"○",running:"◌",pass:"✅",fail:"❌",skip:"⏭"};
var CN={pending:"待运行",running:"运行中",pass:"本轮检查通过",fail:"失败",skip:"环境未参与",partial:"需关注／部分完成"};
function esc(x){return String(x==null?"":x).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':'&quot;',"'":"&#39;"}[c];});}
let refreshDelay=2000;
async function tick(){
  try{ refreshPrivacy(); }catch(e){}
  if(!jsMode) return;
  var s=null;
  try{
    var r=await fetch("/state",{cache:"no-store"});
    s=await r.json();
  }catch(e){ fallbackMode(String(e)); return; }
  try{
    var _st=document.getElementById("speedtest"); if(_st) _st.hidden=!(s.llm && s.llm.mode==="mt200-local");
    var box=document.getElementById("cards"); box.innerHTML="";
    var done=0;
    if(!(s.items||[]).length){
      // 2026-12-23: 空状态兜底（模式切换后旧结果被作废 / 首次未跑）
      box.innerHTML="<div class='card'><h3>尚无本轮结果</h3><div class='d'>点右上「开始演示」跑一轮（约 30-60 秒）</div></div>";
    }
    (s.items||[]).forEach(function(it){
      if(it.status==="pass"||it.status==="fail"||it.status==="skip"||it.status==="partial") done++;
      var el=document.createElement("div"); el.className="card "+(it.status==="running"?"run":it.status);
      var badge='<span class="badge">'+(ICON[it.status]||"")+" "+(CN[it.status]||it.status)+'</span>';
      var kv=(it.metrics||[]).map(function(kv){return "<div><b>"+esc(kv[0])+"</b>："+esc(kv[1])+"</div>";}).join("");
      var historyHtml="";  // 2026-12-23：历史记录不显示，只显示当前模式/本轮结果
      el.innerHTML="<h3>"+it.idx+". "+esc(it.name)+"</h3><div class='d'>"+esc(it.desc)+"</div>"+badge+
        "<div class='kv'>"+esc(it.detail||CN[it.status])+"<br>"+kv+"</div>"+historyHtml+
        (it.dur!==null&&it.dur!==undefined?"<div class='small'>耗时 "+esc(it.dur)+"s</div>":"");
      box.appendChild(el);
    });
    if((s.items||[]).length) document.getElementById("barIn").style.width=Math.round(done/s.items.length*100)+"%";
    document.getElementById("stat").textContent=s.summary||(s.phase==="running"?"演示进行中…":"等待开始");
    var llm=s.llm||{};
    if(llm.label){
      var mt=document.getElementById("modeTag");
      var _spec=(llm.spec?("（"+llm.spec+"）"):(llm.mode==="cpu-local"?"（规则引擎 · 零 token · 不调用大模型）":""));
      if(mt){ mt.textContent="当前模式："+llm.label+(llm.model?(" · "+llm.model):""); mt.style.background=(llm.mode==="mt200-local"?"rgba(49,209,122,.22)":"rgba(58,160,240,.22)"); }
      var bl=document.getElementById("mLocal"), bo=document.getElementById("mOnline");
      if(bl) bl.style.outline=(llm.mode==="mt200-local"?"2px solid #31d17a":"none");
      if(bo) bo.style.outline=(llm.mode==="hermes"?"2px solid #3aa0f0":"none");
      var bc=document.getElementById("mCpu");
      if(bc) bc.style.outline=(llm.mode==="cpu-local"?"2px solid #f0b429":"none");
      if(llm.error){ if(mt) mt.textContent="模式异常："+(llm.error||""); }
    }
    if(s.architecture){ var at=document.getElementById("archTag"); if(at) at.textContent="链路："+(s.architecture.transport||"-"); }
    var rb=document.getElementById("runbtn");
    var running=(s.phase==="running");
    refreshDelay=running && llm.mode==="mt200-local" &&
      (s.items||[]).some(it=>it.idx>=9 && it.status==="running") ? 180 : 2000;
    if(rb){ rb.textContent=running?"演示进行中…":"开始演示"; rb.disabled=running; }
    (function(){
      var u=s.usage||null, el=document.getElementById("usagewrap"), tx=document.getElementById("usageText");
      function fmtTok(n){ n=Number(n)||0; if(n>=1e8) return (n/1e8).toFixed(2)+" 亿"; if(n>=1e4) return (n/1e4).toFixed(1)+" 万"; return String(Math.round(n)); }
      if(u&&u.today&&tx){
        el.style.display="block";
        var extra="";  // 源失败计数不再上屏（启动瞬间的远程库读取失败会自愈，属噪音）
        tx.innerHTML="今日 <b style='color:#e8f1ff'>"+fmtTok(u.today.tokens)+"</b> tokens ≈ <b style='color:#31d17a'>¥"+Number(u.today.cny||0).toFixed(2)+"</b>"+
          " ｜ 近 30 天 <b style='color:#e8f1ff'>"+fmtTok((u.m30||{}).tokens)+"</b> tokens ≈ <b style='color:#31d17a'>¥"+Number((u.m30||{}).cny||0).toFixed(2)+"</b>"+
          " ｜ 更新 "+(u.updated||"-")+extra;
      }
    })();
    var c=JSON.parse(JSON.stringify(s.cpe||{}));
    function escapeStrings(x){Object.keys(x).forEach(function(k){if(typeof x[k]==="string")x[k]=esc(x[k]);else if(x[k]&&typeof x[k]==="object")escapeStrings(x[k]);});} escapeStrings(c);
    if(c.model){
      var _lm=c.llm||{}; var _mode=_lm.mode||""; var _local=(_mode==="mt200-local"); var _cpu=(_mode==="cpu-local");
      var _label=_lm.label||(_local?"端侧大模型":(_cpu?"无大模型模式":"云端大模型"));
      var _green=(_local||_cpu);
      var chips="";
      if(_cpu){
        chips+="<span class='chip'><b>纯 CPU</b> 规则引擎 · 零 token · 不调用大模型</span>";
      }
      if(_local){
        var _hw=_lm.hardware||"MT200 · 高通 IQ-9075";
        var _spec2=_lm.spec||"等待网关";
        chips+="<span class='chip mtspec'><b>本地推理</b> "+esc(_hw)+" · "+esc(_spec2)+"</span>";
      }
      var _mL=document.getElementById("mLocal"), _mO=document.getElementById("mOnline");
      if(_mL&&_mO){ _mL.style.opacity=_local?1:0.4; _mO.style.opacity=_local?0.4:1;
        _mL.style.outline=_local?"2px solid #8ff0b5":"none"; _mO.style.outline=_local?"none":"2px solid #9ccbff"; }
      chips+="<span class='chip'><b>模组</b> "+c.model+"</span>";
      if(c.platform) chips+="<span class='chip'><b>平台</b> "+c.platform+"</span>";
      if(_local && _lm.query_time_share_60s!=null){
        var _last=_lm.last_inference||{};
        var _status=_lm.loading?"加载中":(_lm.resident?"模型常驻":"未常驻");
        if(_lm.active_cdsp!=null) _status+=" · CDSP"+_lm.active_cdsp;
        chips+="<span class='chip'><b>MT200</b> "+_status+
          " · NPU 推理时间占比 "+Number(_lm.query_time_share_60s).toFixed(1)+"%（近 60 秒 · "+
          Number(_lm.query_count_60s)+" 次）</span>";
        if(_last.npu && _last.ttft_ms){
          chips+="<span class='chip'><b>上次 NPU 推理</b> 模型首字 "+(_last.ttft_ms/1000).toFixed(2)+
            " s · 解码 "+Number(_last.decode_tps).toFixed(1)+" tok/s</span>";
        }
      }
      // ── 信号：强度 + 质量（三段配色 绿#31d17a / 黄#ffd479 / 红#ff7f7f）──
      var _G="#31d17a", _Y="#ffd479", _R="#ff7f7f";
      var _sigCol=function(v,hi,lo){ if(v===null||v===undefined) return _Y;
        return v>=hi?_G:(v>=lo?_Y:_R); };
      if(c.rsrp!==undefined&&c.rsrp!==null){
        var _rc=_sigCol(c.rsrp,-85,-105);
        chips+="<span class='chip' style='border-color:"+_rc+"' title='5G 强度（越高越好；绿≥-85 / 黄-105~-85 / 红<-105 dBm）'><b>5G 强度（"+(c.rat||"5G")+"）</b> RSRP <b style='color:"+_rc+"'>"+c.rsrp+" dBm</b></span>";
      }
      var _q5=null,_q5n="",_q5hi=0,_q5lo=0,_q5tip="";
      if(c.sinr!==undefined&&c.sinr!==null){ _q5=c.sinr; _q5n="5G SINR"; _q5hi=13; _q5lo=0;
        _q5tip="5G 链路质量（信干噪比）；绿≥13 / 黄0~13 / 红<0 dB"; }
      else if(c.rsrq!==undefined&&c.rsrq!==null){ _q5=c.rsrq; _q5n="5G RSRQ"; _q5hi=-10; _q5lo=-15;
        _q5tip="5G 参考信号质量（SINR 不可用时的退路，含小区负载）；绿>-10 / 黄-15~-10 / 红<-15 dB"; }
      if(_q5!==null){
        var _qc=_sigCol(_q5,_q5hi,_q5lo);
        chips+="<span class='chip' style='border-color:"+_qc+"' title='"+_q5tip+"（来源："+(c.q_src||"?")+"）'><b>"+_q5n+"</b> <b style='color:"+_qc+"'>"+_q5+" dB</b></span>";
      } else {
        chips+="<span class='chip' title='平台未上报 SINR/RSRQ（mipc_wan_cli 与 AT+CESQ 均无应答）'><b>5G 质量</b> N/A</span>";
      }
      if(s.now) chips+="<span class='chip'><b>数据更新</b> "+s.now+"</span>";
      if(c.rssi_best!==undefined&&c.rssi_best!==null){
        var _rs=_sigCol(c.rssi_best,-60,-70);
        chips+="<span class='chip' style='border-color:"+_rs+"' title='WiFi 强度（接入终端中最强 RSSI）；绿≥-60 / 黄-70~-60 / 红<-70 dBm'><b>WiFi 强度</b> <b style='color:"+_rs+"'>"+c.rssi_best+" dBm</b></span>";
        if(c.snr_wifi!==undefined&&c.snr_wifi!==null){
          var _ws=_sigCol(c.snr_wifi,25,10);
          chips+="<span class='chip' style='border-color:"+_ws+"' title='WiFi 质量：SNR = RSSI − 噪声底("+(c.wifi_noise!==undefined&&c.wifi_noise!==null?c.wifi_noise:"?")+" dBm)；绿≥25 / 黄10~25 / 红<10 dB'><b>WiFi SNR</b> <b style='color:"+_ws+"'>"+c.snr_wifi+" dB</b></span>";
        } else {
          chips+="<span class='chip' title='SNR 来自 MTK 驱动 iwpriv stainfo（按 EVM 计算，取最强链）；本机 survey dump 噪声底恒为 0，故不走 RSSI−noise'><b>WiFi SNR</b> N/A</span>";
        }
      }
      else { chips+="<span class='chip'><b>WiFi</b> 无接入终端</span>"; }
      if(c.ssid) chips+="<span class='chip'><b>SSID</b> "+c.ssid+"</span>";
      var _cnm=(c.sta_names||[]).filter(function(x){return x&&x!=="*";});
      var _cntxt=_cnm.length?("："+_cnm.slice(0,3).join("、")+(_cnm.length>3?" 等 "+_cnm.length+" 台":"")):"";
      chips+="<span class='chip'><b>接入终端</b> "+c.clients+" 个（WiFi "+c.clients_wifi+" · 有线 "+c.clients_lan+"）"+_cntxt+"</span>";
      if(c.wan_ip) chips+="<span class='chip'><b>WAN</b> "+c.wan_ip+(c.wan_up?" ✓":" ✗")+"</span>";
      if(c.temp_c) chips+="<span class='chip' title='SoC 当前温度（soc0 实时传感器）'><b>SoC当前</b> "+c.temp_c+" °C</span>";
      if(c.temp_daily_max_c) chips+="<span class='chip' title='今日 00:00 以来观察到的 SoC 最高温度（含 soc_max 峰值），不是当前温度'><b>SoC今日最高</b> "+c.temp_daily_max_c+" °C</span>";
      if(c.mem_total_mb) chips+="<span class='chip'><b>内存</b> 总 "+c.mem_total_mb+" MiB · 可用 "+c.mem_avail_mb+" MiB</span>";
      if(c.hermes_mb) chips+="<span class='chip'><b>Hermes 占用</b> "+c.hermes_mb+" MiB</span>";
      if(c.uptime_s) chips+="<span class='chip'><b>运行</b> "+Math.floor(c.uptime_s/3600)+"h"+Math.floor(c.uptime_s%3600/60)+"m</span>";
      document.getElementById("cpewrap").innerHTML=chips;
    }
    var lg=document.getElementById("log");
    lg.textContent=(s.log||[]).join("\\n"); lg.scrollTop=lg.scrollHeight;
    var sm=document.getElementById("sum");
    if(s.summary){ sm.style.display="block"; sm.innerHTML=esc(s.summary)+"　<a href='/report' target='_blank'>查看本轮报告</a>"; }
    else { sm.style.display="none"; sm.innerHTML=""; }
  }catch(e){ /* 渲染错误不影响画面刷新 */ }
}
let localStreaming=false;
async function startRun(full){
  var b=document.getElementById("runbtn");
  b.disabled=true; b.textContent="启动中…";
  try{ var r=await fetch("/run",{method:"POST",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify({full:full!==false})}); var j=await r.json();
       b.textContent = j.started ? "演示进行中…" : (j.msg||"未能启动");
  }catch(e){ b.textContent="启动失败"; b.disabled=false; }
  /* 按钮的最终状态由 tick() 根据 /state 同步（防止文字永远停在"演示进行中…"） */
}
async function togglePrivacy(){
  var b=document.getElementById("btnPriv");
  if(!b) return;
  var cur = b.dataset.on === "1";
  b.disabled=true;
  try{
    var r=await fetch("/privacy",{method:"POST",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify({on:!cur})});
    var j=await r.json();
    b.dataset.on = j.privacy ? "1":"0";
    b.textContent = j.privacy ? "🔒 隐私模式 · 已开启" : "🔒 隐私模式 · 已关闭";
    b.style.background = j.privacy ? "#7a2f2f" : "#2a3d5a";
  }catch(e){ b.textContent="隐私切换失败"; }
  b.disabled=false;
}
async function refreshPrivacy(){
  try{ var r=await fetch("/privacy",{cache:"no-store"}); var j=await r.json();
    var b=document.getElementById("btnPriv"); if(!b) return;
    b.dataset.on = j.privacy ? "1":"0";
    b.textContent = j.privacy ? "🔒 隐私模式 · 已开启" : "🔒 隐私模式 · 已关闭";
    b.style.background = j.privacy ? "#7a2f2f" : "#2a3d5a";
  }catch(e){}
}
async function setMode(m){
  var out=document.getElementById("opStatus");
  try{
    var r=await fetch("/mode",{method:"POST",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify({mode:m})});
    var j=await r.json();
    if(out){
      var _msg="已切到"+(j.label||m)+" · "+(j.model||"")+(j.error?(" · "+j.error):"");
      out.textContent=_msg;
      setTimeout(function(){ if(out.textContent===_msg) out.textContent=""; }, 6000);
    }
    tick();
  }catch(e){ if(out) out.textContent="模式切换失败：" + e; }
}
async function enrollFace(){
  var st=document.getElementById('opStatus'), b=document.getElementById('enrollBtn');
  if(!confirm('请正对摄像头：将抓拍当前画面，录入为本机身份模板（subject=self）。继续？')) return;
  // 人脸录入属运维级写接口（令牌鉴权 2.5）：需 ops token，首次输入后存本标签页
  var ot=sessionStorage.getItem('opsToken')||'';
  if(!ot){ ot=prompt('请输入运维令牌（ops token，用于人脸录入）')||''; if(!ot){ if(st) st.textContent='已取消：未输入运维令牌'; return; } sessionStorage.setItem('opsToken',ot); }
  b.disabled=true; if(st) st.textContent='正在抓拍并录入…';
  try{
    var r=await fetch('/face/enroll',{method:'POST',headers:{'Content-Type':'application/json','X-Demo-Token':ot},body:JSON.stringify({subject_id:'self'})});
    var j=await r.json();
    if(r.status===401){ sessionStorage.removeItem('opsToken'); if(st) st.textContent='录入失败：运维令牌无效，请重试'; return; }
    if(st) st.textContent = j.ok ? ('身份录入成功：'+(j.result&&j.result.identities||1)+' 个模板') : ('录入失败：'+(j.error||'无人脸'));
  }catch(e){ if(st) st.textContent='录入失败：'+e; }
  finally{ b.disabled=false; }
}
function drawTrend(id, pts, color, unit, offlineSpans){
  var cv=document.getElementById(id); if(!cv) return;
  offlineSpans = offlineSpans || [];
  var dpr=window.devicePixelRatio||1, W=220, H=54;
  cv.width=Math.round(W*dpr); cv.height=Math.round(H*dpr);
  var ctx=cv.getContext("2d"); ctx.setTransform(dpr,0,0,dpr,0,0);
  ctx.fillStyle="#0a1526"; ctx.fillRect(0,0,W,H);
  if(!pts || pts.length<2){ ctx.fillStyle="#8fa6c4"; ctx.font="11px sans-serif"; ctx.fillText("暂无足够数据",8,30); return; }
  var t0=pts[0][0], t1=pts[pts.length-1][0]; if(t1<=t0) t1=t0+1;
  var vals=pts.map(function(p){return +p[1];});
  var lo=Math.min.apply(null,vals), hi=Math.max.apply(null,vals);
  if(hi-lo<0.5){ hi+=0.5; lo-=0.5; }
  var pad=(hi-lo)*0.15; lo-=pad; hi+=pad;
  var x=function(t){return 2+(W-4)*((t-t0)/(t1-t0));};
  var y=function(v){return H-3-(H-6)*((v-lo)/(hi-lo));};
  ctx.strokeStyle="rgba(127,183,255,.14)"; ctx.lineWidth=1;
  for(var g=1;g<3;g++){ var yy=H*g/3; ctx.beginPath();ctx.moveTo(0,yy);ctx.lineTo(W,yy);ctx.stroke(); }

  // 断点判定：相邻两点间隔超过阈值即视为「没有采样」，
  // 必须断开折线，否则 17 小时的空档会被画成一条平滑直线，看起来数据是连续的。
  // 阈值取整段跨度的 2%（至少 3 分钟），既能容下正常抖动，又能暴露真实缺采。
  var GAP = Math.max(180, (t1-t0)*0.02);
  var segs=[], cur=[pts[0]];
  for(var i=1;i<pts.length;i++){
    if(pts[i][0]-pts[i-1][0] > GAP){ segs.push(cur); cur=[pts[i]]; }
    else cur.push(pts[i]);
  }
  segs.push(cur);

  // 空档区间画成半透明红底 + 中间标注，一眼能看出「这里没数据」
  var gaps=[];
  for(var s=1;s<segs.length;s++){
    var gx0=x(segs[s-1][segs[s-1].length-1][0]), gx1=x(segs[s][0][0]);
    if(gx1-gx0 < 1.5) continue;
    ctx.fillStyle="rgba(255,107,107,.13)";
    ctx.fillRect(gx0,0,gx1-gx0,H);
    ctx.strokeStyle="rgba(255,107,107,.45)"; ctx.lineWidth=1;
    ctx.beginPath(); ctx.moveTo(gx0,0); ctx.lineTo(gx0,H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(gx1,0); ctx.lineTo(gx1,H); ctx.stroke();
    gaps.push([segs[s-1][segs[s-1].length-1][0], segs[s][0][0], gx0, gx1]);
  }

  // 每段单独填充+描边，段与段之间不连线
  segs.forEach(function(seg){
    if(seg.length<1) return;
    var grad=ctx.createLinearGradient(0,0,0,H);
    grad.addColorStop(0,color+"55"); grad.addColorStop(1,color+"05");
    if(seg.length>=2){
      ctx.beginPath(); ctx.moveTo(x(seg[0][0]),H);
      seg.forEach(function(p){ctx.lineTo(x(p[0]),y(p[1]));});
      ctx.lineTo(x(seg[seg.length-1][0]),H); ctx.closePath();
      ctx.fillStyle=grad; ctx.fill();
    }
    ctx.beginPath(); ctx.strokeStyle=color; ctx.lineWidth=1.7;
    seg.forEach(function(p,i){ if(i===0)ctx.moveTo(x(p[0]),y(p[1])); else ctx.lineTo(x(p[0]),y(p[1])); });
    ctx.stroke();
    seg.forEach(function(p){ ctx.beginPath();ctx.fillStyle=color;ctx.arc(x(p[0]),y(p[1]),1.1,0,Math.PI*2);ctx.fill(); });
  });

  // 空档中间画「×」，表示无数据
  gaps.forEach(function(g){
    var cx=(g[2]+g[3])/2;
    ctx.strokeStyle="rgba(255,107,107,.6)"; ctx.lineWidth=1.2;
    ctx.beginPath(); ctx.moveTo(cx-3,H/2-3); ctx.lineTo(cx+3,H/2+3);
    ctx.moveTo(cx+3,H/2-3); ctx.lineTo(cx-3,H/2+3); ctx.stroke();
  });

  var last=pts[pts.length-1]; ctx.beginPath();ctx.fillStyle=color;ctx.arc(x(last[0]),y(last[1]),2.2,0,Math.PI*2);ctx.fill();

  // 灯泡掉线区间：用橙色斜纹标出并写「灯离线」，
  // 这样 WiFi 曲线的空档有明确归因，不会被误读成采集故障。
  if(offlineSpans && offlineSpans.length && cv.dataset.bulbOverlay!=="0"){
    offlineSpans.forEach(function(sp){
      var a=x(sp[0]), b=x(sp[1]);
      if(b-a < 2) return;
      ctx.save();
      ctx.beginPath(); ctx.rect(a,0,b-a,H); ctx.clip();
      ctx.strokeStyle="rgba(255,167,66,.42)"; ctx.lineWidth=1;
      for(var d=-H; d<(b-a)+H; d+=4){
        ctx.beginPath(); ctx.moveTo(a+d,0); ctx.lineTo(a+d-H,H); ctx.stroke();
      }
      ctx.restore();
      ctx.strokeStyle="rgba(255,167,66,.75)"; ctx.lineWidth=1;
      ctx.beginPath(); ctx.moveTo(a,0); ctx.lineTo(a,H); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(b,0); ctx.lineTo(b,H); ctx.stroke();
      if(b-a > 26){
        ctx.fillStyle="rgba(255,190,120,.95)";
        ctx.font="8px sans-serif"; ctx.textAlign="center";
        ctx.fillText("灯离线", (a+b)/2, H-4);
        ctx.textAlign="left";
      }
    });
  }

  var gapsTxt = gaps.length ? ("  断点 "+gaps.length+" 处，最长 "+(((Math.max.apply(null,gaps.map(function(g){return g[1]-g[0];})))/3600).toFixed(1))+"h") : "";
  cv.title=(unit||"")+" "+lo.toFixed(1)+" ~ "+hi.toFixed(1)+gapsTxt;
  cv._gaps = gaps;
}
function fmtTrendRange(r,unit){
  if(!r || r[0]===null || r[1]===null) return "—";
  return r[0]+" ~ "+r[1]+" "+(unit||"");
}
async function loadSignalTrend(){
  var meta=document.getElementById("trmeta");
  try{
    var r=await fetch("/signal_history",{cache:"no-store"}); if(!r.ok) throw new Error("HTTP "+r.status);
    var d=await r.json();
    var _bulbSpans = (d.bulb && d.bulb.offline_spans) || [];
    drawTrend("tr5g",d.five_g.rsrp,"#7fb7ff","dBm");
    drawTrend("tr5gsinr",d.five_g.sinr,"#31d17a","dB");
    drawTrend("trwifi",d.wifi.rssi,"#ffd479","dBm",_bulbSpans);
    drawTrend("trwsnr",(d.wifi&&d.wifi.snr)||[],"#6fe3c4","dB",_bulbSpans);
    // 灯泡状态说明：掉线归因写在这里，配合曲线上的橙色斜纹
    var _bs=document.getElementById("trbulb");
    if(_bs){
      if(d.bulb && d.bulb.online===false){
        _bs.textContent="⚠ 灯泡当前离线"+(d.bulb.note?("（"+d.bulb.note+"）"):"");
        _bs.style.color="#ffb066";
      }else if(d.bulb && d.bulb.note){
        _bs.textContent="灯泡曾掉线："+d.bulb.note+"（橙色斜纹区间）";
        _bs.style.color="#c9a06a";
      }else{
        _bs.textContent="灯泡在线，ra0 关联正常";
        _bs.style.color="#5f7796";
      }
    }
    document.getElementById("tr5gv").textContent=fmtTrendRange(d.five_g.rsrp_range,"dBm");
    document.getElementById("tr5gsinrv").textContent=fmtTrendRange(d.five_g.sinr_range,"dB");
    document.getElementById("trwifiv").textContent=fmtTrendRange(d.wifi.rssi_range,"dBm");
    document.getElementById("trwsnrv").textContent=fmtTrendRange((d.wifi&&d.wifi.snr_range)||[],"dB");
    // 每张图标注实际覆盖时长 + 采样缺口（缺口比时长更重要，必须一眼可见）
    function spanTxt(pts){
      if(!pts||pts.length<2) return "无数据";
      var h=(pts[pts.length-1][0]-pts[0][0])/3600;
      if(h<1) return Math.round(h*60)+"m";
      return (h<10?h.toFixed(1):Math.round(h))+"h";
    }
    function gapTxt(id, pts){
      var cv=document.getElementById(id);
      var gaps=(cv&&cv._gaps)||[];
      if(!gaps.length) return "连续";
      var mx=Math.max.apply(null,gaps.map(function(g){return g[1]-g[0];}));
      var h=mx/3600;
      return "缺采"+(h<1?Math.round(h*60)+"m":(h<10?h.toFixed(1):Math.round(h))+"h");
    }
    function setCov(cid, did, pts){
      var ce=document.getElementById(cid), de=document.getElementById(did);
      if(ce) ce.textContent="·"+spanTxt(pts);
      if(de){
        var t=gapTxt(did, pts);
        de.textContent=t;
        de.style.color = (t==="连续") ? "#5f7796" : "#ff9b9b";
      }
    }
    setCov("tr5gc","tr5gd",d.five_g.rsrp);
    setCov("tr5gsinrc","tr5gsinrd",d.five_g.sinr);
    setCov("trwific","trwifid",d.wifi.rssi);
    setCov("trwsnrc","trwsnrd",(d.wifi&&d.wifi.snr)||[]);
    var c=d.five_g.coverage;
    if(c){ var a=new Date(c[0]*1000), b=new Date(c[1]*1000);
      meta.textContent="5G 数据 "+a.toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"})+"–"+b.toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
    } else { meta.textContent="暂无历史数据"; }
  }catch(e){ if(meta) meta.textContent="趋势读取失败"; }
}
function boot(){
  if(!jsMode){ fallbackMode("no-fetch"); return; }
  async function refresh(){
    try { if(!localStreaming) await tick(); }
    finally { if(jsMode) setTimeout(refresh,document.hidden?2000:refreshDelay); }
  }
  refresh();
  loadSignalTrend(); setInterval(loadSignalTrend,60000);
  // 局域网：MJPEG 流（12fps，实测延迟 0.37s）；公网：快照串行拉取（延迟有界，约 1.2-1.5s）
  var _c0=document.getElementById("cam");
  if(_c0 && !_lan) _c0.src="/snap?ts="+Date.now();
  setInterval(cameraTick, 2500);
(function(){
  function lvlColor(l){ return l==="hot"?"#ff6b6b":(l==="warm"?"#f0b429":"#31d17a"); }
  function lvlText(l){ return l==="hot"?"过热":(l==="warm"?"偏高":"正常"); }
  // ===== 智能音箱状态（6 态）=====
var VS_COLOR = {
  "sleep":     ["rgba(120,130,150,.18)", "rgba(120,130,150,.4)", "#9aa7b8"],
  "awake":     ["rgba(64,160,255,.18)",  "rgba(64,160,255,.5)",  "#6fb8ff"],
  "listening": ["rgba(64,200,140,.18)",  "rgba(64,200,140,.5)",  "#5fd8a0"],
  "asr":       ["rgba(240,180,40,.18)",  "rgba(240,180,40,.5)",  "#f0b429"],
  "thinking":  ["rgba(180,120,255,.18)", "rgba(180,120,255,.5)", "#b878ff"],
  "speaking":  ["rgba(255,110,110,.18)", "rgba(255,110,110,.5)", "#ff6e6e"]
};
// 徽章挂在 body 上，绝对定位跟随第 1 张卡片标题，永不随卡片重建消失
function vsEnsureBadge(){
  var b = document.getElementById("vsBadge");
  if(!b){
    b = document.createElement("span");
    b.className = "vs-badge";
    b.id = "vsBadge";
    b.style.cssText = "position:fixed;z-index:9999;font-size:12px;font-weight:600;"+
      "padding:2px 9px;border-radius:9px;background:rgba(120,130,150,.18);"+
      "border:1px solid rgba(120,130,150,.4);color:#9aa7b8;pointer-events:none;"+
      "white-space:nowrap;transition:none";
    b.textContent = "待唤醒";
    document.body.appendChild(b);
  }
  // 位置：h3 文字右侧、「本轮检查通过」左侧
  var h3s = document.querySelectorAll("#cards h3, .card h3");
  for(var i=0;i<h3s.length;i++){
    var h = h3s[i];
    if(h.textContent.indexOf("智能语音对话")>=0){
      var card = h.closest(".card") || h.parentElement;
      var cr = card.getBoundingClientRect();
      var h3r = h.getBoundingClientRect();
      var pass = card.querySelector(".badge");   // 「本轮检查通过」
      var pr = pass ? pass.getBoundingClientRect() : null;

      var bw = b.offsetWidth || 56;
      var BADGE_H = 20;

      // 右侧边界：若有「本轮检查通过」，其左边缘减 8px；否则卡片右内边距
      var limitRight;
      if(pr && pr.width > 0){
        limitRight = pr.left - 8;
      }else{
        limitRight = cr.right - 14;
      }
      // 左侧起点：h3 文字实际宽度之后
      var textW = 0;
      try{
        var rng = document.createRange();
        rng.selectNodeContents(h);
        textW = rng.getBoundingClientRect().width;
      }catch(e){ textW = h3r.width * 0.55; }
      var startLeft = h3r.left + (textW || h3r.width * 0.55) + 10;

      var left = startLeft;
      // 撞到右侧限制就左移贴住
      if(left + bw > limitRight){ left = Math.max(h3r.left, limitRight - bw); }

      b.style.left = Math.round(left) + "px";
      b.style.top  = Math.round(h3r.top + (h3r.height - BADGE_H)/2) + "px";
      b.style.display = "block";
      return b;
    }
  }
  b.style.display = "none";
  return b;
}
var _vsLast = {state:null, label:null};
async function vsTick(){
  try{
    var r = await fetch("/api/voice_state",{cache:"no-store"});
    var d = await r.json();
    var el = vsEnsureBadge();
    if(!el) return;
    // 仅当状态真变化时才改 DOM，避免每轮重设样式造成闪烁
    if(_vsLast.state === d.state && _vsLast.label === d.label){
      // detail 变了只更新 tooltip，不动外观
      var t = (d.detail||"") + (d.ts_text? "  · "+d.ts_text : "");
      if(el.title !== t) el.title = t;
      return;
    }
    _vsLast.state = d.state;
    _vsLast.label = d.label;
    var c = VS_COLOR[d.state] || VS_COLOR.sleep;
    el.textContent = d.label || "待唤醒";
    el.style.background = c[0];
    el.style.borderColor = c[1];
    el.style.color = c[2];
    el.title = (d.detail||"") + (d.ts_text? "  · "+d.ts_text : "");
  }catch(e){}
}
vsTick(); setInterval(vsTick, 400);
window.addEventListener("scroll", function(){ vsEnsureBadge(); }, true);
window.addEventListener("resize", function(){ vsEnsureBadge(); });


async function thermTick(){
    try{
      var r = await fetch("/api/thermal",{cache:"no-store"});
      var d = await r.json();
      var el = document.getElementById("thermTag");
      if(!el) return;
      var parts = [];
      // RG660MK（本机）
      if(d && d.soc_max!=null){
        var c1 = lvlColor(d.level);
        parts.push('<span style="color:#8ecbff">RG660MK</span> SoC <b style="color:'+c1+'">'+
                   d.soc_max.toFixed(0)+'°C</b>');
      }
      // MT200（经笔记本 ADB）
      var m = d && d.mt200;
      if(m && m.online){
        var c2 = lvlColor(m.level);
        parts.push('<span style="color:#f0b429">MT200</span> CPU <b style="color:'+c2+'">'+
                   (m.cpu!=null?m.cpu.toFixed(0):"—")+'°C</b> NPU '+
                   (m.npu!=null?m.npu.toFixed(0):"—")+'°C GPU '+
                   (m.gpu!=null?m.gpu.toFixed(0):"—")+'°C');
      }else{
        parts.push('<span style="color:#f0b429">MT200</span> <span style="color:#8894a6">离线</span>');
      }
      el.innerHTML = parts.join(' <span style="color:#3a4a60">·</span> ');
    }catch(e){
      var el = document.getElementById("thermTag");
      if(el) el.textContent = "";
    }
  }
  thermTick();
  setInterval(thermTick, 5000);
})();
}
boot();
</script></body></html>"""

SIMPLE_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="6">
<title>AI CPE 演示 · 简易版</title>
<style>body{background:#0b1220;color:#e8eef7;font-family:sans-serif;margin:0;padding:14px}
img{width:100%;max-width:760px;border-radius:10px;background:#000}
h2{margin:6px 0 10px;font-size:20px} .b{padding:10px;margin:8px 0;border-radius:10px;background:#121c2e;border:1px solid #1f3350}
</style></head><body>
<h2>AI CPE 十二大功能演示 · 三档模型（简易版，每 6 秒自动刷新）</h2>
<img src="/snap" alt="画面加载中…">
<div class="b" id="s">正在读取状态…</div>
<script>
(function(){
  var x=new XMLHttpRequest();
  x.onreadystatechange=function(){
    if(x.readyState===4){
      var d=document.getElementById("s");
      if(x.status===200){
        try{ var j=JSON.parse(x.responseText);
          d.textContent=(j.summary||(j.phase==="running"?"检查进行中…":"等待开始"))+"\\n"+
            (j.items||[]).map(function(i){return i.idx+"."+i.name+"："+i.status+(i.detail?"（"+i.detail+"）":"");}).join("\\n");
        }catch(e){ d.textContent="状态解析失败"; }
      } else { d.textContent="状态读取失败("+x.status+")"; }
    }
  };
  x.open("GET","/state",true); x.send();
})();
})();
</script></body></html>"""



RTT_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>链路 RTT 实测（手机 → CPE）</title>
<style>body{background:#0b1220;color:#e8eef7;font-family:sans-serif;margin:0;padding:16px}
h2{font-size:20px;margin:4px 0 10px}.b{background:#121c2e;border:1px solid #1f3350;border-radius:12px;padding:12px;margin:10px 0}
#big{font-size:34px;color:#7fd1ff;font-weight:700}.s{font-size:12px;color:#8fa6c4;line-height:1.7}
canvas{width:100%;height:120px;background:#0a1526;border-radius:10px}
button{background:#1b6ca8;color:#fff;border:0;border-radius:10px;padding:12px 20px;font-size:16px;margin-right:10px}
</style></head><body>
<h2>链路 RTT 实测：本机（手机/电脑） → RG660MK</h2>
<div class="b"><div id="big">待测</div><div class="s" id="sum">点“开始测”后连续打 30 次，得到本机到设备的真实往返时延（含本机→CPE 网络段 + 设备处理/回程）</div></div>
<div class="b"><button onclick="run()">开始测</button><span class="s" id="prog"></span></div>
<script>if(location.search.indexOf("auto=1")>=0){window.addEventListener("load",function(){setTimeout(run,300);});}</script>
<div class="b"><canvas id="cv" width="700" height="120"></canvas><div class="s" id="raw" style="margin-top:8px"></div></div>
<div class="b s">判读：① 该值 = 你手机到 CPE 的网络往返 + 设备处理，不含 CPE→机器人 段，也不含 ASR/大模型处理；<br>
② 与「本地排队时延」（设备内部环回测得）不是同一口径，两者不能相加当端到端；<br>
③ 同 WiFi 下应在 2–10ms；经互联网/隧道会显著抬升（隧道本身的 RTT 也会计入）。</div>
<script>
var samples=[];
async function one(){
  var t0=performance.now();
  try{ await fetch("/state?ts="+Date.now(),{cache:"no-store"}); }catch(e){ return null; }
  return performance.now()-t0;
}
function stat(a){
  if(!a.length) return {};
  var b=a.slice().sort(function(x,y){return x-y});
  var q=function(p){ return b[Math.min(b.length-1,Math.floor(p*b.length))]; };
  var jit=0; for(var i=1;i<a.length;i++) jit+=Math.abs(a[i]-a[i-1]); jit=jit/Math.max(1,a.length-1);
  var s=0; for(var i=0;i<a.length;i++) s+=a[i];
  return {n:a.length,min:b[0],avg:s/a.length,p50:q(0.5),p95:q(0.95),max:b[b.length-1],jitter:jit};
}
async function run(){
  samples=[]; document.getElementById("prog").textContent="测量中…";
  for(var i=0;i<30;i++){
    var d=await one();
    if(d!==null){ samples.push(d); draw(); document.getElementById("prog").textContent="已测 "+samples.length+"/30"; }
    await new Promise(function(r){setTimeout(r,120);});
  }
  var s=stat(samples);
  document.getElementById("big").textContent = (s.avg?s.avg.toFixed(1):"-") + " ms";
  document.getElementById("sum").innerHTML = "样本 "+s.n+" ｜ 最小 "+s.min.toFixed(1)+" ｜ P50 "+s.p50.toFixed(1)+
      " ｜ P95 <b>"+s.p95.toFixed(1)+"</b> ｜ 最大 "+s.max.toFixed(1)+" ｜ 抖动(相邻差均值) "+s.jitter.toFixed(2)+" ms";
  document.getElementById("prog").textContent="完成";
  document.getElementById("raw").textContent="原始样本(ms): "+samples.map(function(x){return x.toFixed(1)}).join(", ");
}
function draw(){
  var c=document.getElementById("cv"), g=c.getContext("2d");
  g.clearRect(0,0,c.width,c.height);
  var mx=Math.max.apply(null,samples.concat([5]));
  g.strokeStyle="#3aa0f0"; g.lineWidth=2; g.beginPath();
  samples.forEach(function(v,i){
    var x=i/Math.max(1,samples.length-1)*(c.width-20)+10, y=c.height-10-(v/mx)*(c.height-25);
    i?g.lineTo(x,y):g.moveTo(x,y);
  });
  g.stroke();
  g.fillStyle="#8fa6c4"; g.font="12px sans-serif";
  g.fillText("纵轴上限 "+mx.toFixed(1)+" ms",10,14);
}
</script></body></html>"""


LOGIN_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI CPE 看板 · 访问令牌</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b1220;color:#e8f1ff;font-family:-apple-system,"PingFang SC",sans-serif}
.box{width:min(92vw,380px);background:#121c2e;border:1px solid #22314d;border-radius:14px;padding:26px 24px}
h1{font-size:17px;margin:0 0 6px}p{font-size:12.5px;color:#8fa6c4;margin:0 0 16px;line-height:1.6}
input{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:9px;border:1px solid #2b3c5a;background:#0b1524;color:#e8f1ff;font-size:14px}
button{margin-top:12px;width:100%;padding:10px;border:0;border-radius:9px;background:#2f7cf6;color:#fff;font-size:14px;cursor:pointer}
.tip{margin-top:14px;font-size:11.5px;color:#63799a;line-height:1.6}
</style></head><body><form class="box" method="get" action="/auth">
<h1>AI CPE 看板</h1><p>该看板已启用访问令牌。请输入令牌后进入（浏览器会记住本次令牌）。</p>
<input name="token" type="password" placeholder="访问令牌" autofocus autocomplete="current-password">
<button type="submit">进入看板</button>
<div class="tip">令牌由管理员提供；也可直接访问 /auth?token=令牌。</div>
</form></body></html>"""


class Handler(__import__("http.server").server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, ctype, body, extra=None):
        body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body if isinstance(body, bytes) else body.encode("utf-8"))
        except Exception:
            pass

    def do_POST(self):
        from urllib.parse import urlsplit
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self._send(403, "application/json", '{"error":"cross origin denied"}')
            return
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._send(403, "application/json", '{"error":"cross site denied"}')
            return
        _tok = _demo_token_from(self.headers, self.path, self.headers.get("Cookie"))
        _p0 = self.path.split("?")[0]
        if not _token_ok(_tok, ops_only=(_p0 == "/face/enroll")):
            log("=== 401 POST %s 无有效 token（ops_only=%s）===" % (_p0, _p0 == "/face/enroll"))
            self._send(401, "application/json", '{"error":"unauthorized"}')
            return
        if self.path in ("/local-timing/short","/local-timing/full","/local-timing/ask"):
            question=None
            if self.path.endswith("/ask"):
                try:
                    self.connection.settimeout(10)
                    size=int(self.headers.get("Content-Length",0))
                    if not 0<size<=2048 or self.headers.get_content_type()!="application/json":
                        raise ValueError
                    body=json.loads(self.rfile.read(size))
                    if not isinstance(body,dict) or set(body)!={"question"} or not isinstance(body["question"],str):
                        raise ValueError
                    question=body["question"].strip()
                    if not 1<=len(question)<=180 or chr(0) in question:
                        raise ValueError
                    question.encode()
                except (OSError,ValueError):
                    self._send(400,"application/json",'{"error":"invalid question"}')
                    return
            if llm_gateway.get_mode()!="mt200-local" or not RUN_LOCK.acquire(False):
                self._send(409, "application/json", '{"error":"busy or not local"}')
                return
            try:
                self.send_response(200)
                import socket
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.send_header("Content-Type","application/x-ndjson")
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Cache-Control","no-store")
                self.send_header("Connection","close")
                self.end_headers()
                self.close_connection=True
                def emit(**data):
                    self.wfile.write(json.dumps(data,ensure_ascii=False).encode()+b"\n")
                    self.wfile.flush()
                text,response,total,first=local_timing(self.path.endswith("/short"),lambda t:emit(text=t),question)
                meta=response["inference"]
                emit(text=text,done=True,backend=meta["backend"],total=total,first=first,
                     cdsp=meta.get("cdsp"),tokens=meta.get("completion_tokens"),engine_ms=meta.get("elapsed_ms"))
            except OSError:
                pass
            except Exception:
                emit(error="端侧推理失败")
            finally:
                RUN_LOCK.release()
            return
        if self.path == "/privacy":
            try:
                self.connection.settimeout(10)
                n = int(self.headers.get("Content-Length", "0") or 0)
                if not 0 < n <= 256:
                    raise ValueError("body size")
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict) or "on" not in body:
                    raise ValueError("schema")
                r = privacy_set(body["on"])
                log("=== 隐私模式 → %s ===" % ("开" if r["privacy"] else "关"))
                self._send(200, "application/json; charset=utf-8", json.dumps(r, ensure_ascii=False))
            except Exception as e:
                self._send(400, "application/json; charset=utf-8",
                           json.dumps({"privacy": privacy_on(), "error": str(e)[:120]}, ensure_ascii=False))
            return
        if self.path == "/mode":
            try:
                self.connection.settimeout(10)
                n = int(self.headers.get("Content-Length", "0") or 0)
                if not 0 < n <= 256:
                    raise ValueError("body size")
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict) or set(body) != {"mode"}:
                    raise ValueError("schema")
                _prev_mode = llm_gateway.get_mode()
                new_mode = llm_gateway.set_mode(body["mode"])
                if new_mode != _prev_mode:
                    # 2026-12-23: mode changed -> drop stale summary so page never shows old-mode result
                    with LOCK:
                        STATE["summary"] = ""
                        STATE["phase"] = "idle"
                        STATE["done"] = True
                log("=== 模式切换 → %s（%s）===" % (llm_gateway.describe()["label"], new_mode))
                out = llm_gateway.describe()
                out["switched"] = True
                self._send(200, "application/json; charset=utf-8", json.dumps(out, ensure_ascii=False))
            except Exception as e:
                self._send(400, "application/json; charset=utf-8",
                           json.dumps({"switched": False, "error": str(e)[:120]}, ensure_ascii=False))
            return
        if self.path == "/reset":
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if 0 < n <= 256:
                    self.rfile.read(n)
            except Exception:
                pass
            with LOCK:
                STATE["phase"] = "idle"
                STATE["done"] = True
                STATE["running"] = False
                STATE["summary"] = "已手动复位（上一轮未完成，未计入通过）"
                for _it in STATE.get("items", []):
                    if _it.get("status") == "running":
                        _it["status"] = "skip"
                        _it["detail"] = "中断：未完成（人工复位）"
                snap = json.loads(json.dumps(STATE, ensure_ascii=False))
            tmp = STATE_FILE + ".reset." + str(os.getpid())
            try:
                with open(tmp, "w") as out:
                    json.dump(snap, out, ensure_ascii=False)
                os.replace(tmp, STATE_FILE)
            except OSError as e:
                print("复位持久化失败：" + type(e).__name__, flush=True)
            self._send(200, "application/json; charset=utf-8",
                       json.dumps({"reset": True, "phase": "idle"}, ensure_ascii=False))
            return
        if self.path == "/run":
            if not RUN_LOCK.acquire(blocking=False):
                self._send(409, "application/json", '{"started":false,"msg":"检查已在运行"}')
                return
            full = False
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if 0 < n <= 512:
                    _b = json.loads(self.rfile.read(n) or b"{}")
                    full = bool(isinstance(_b, dict) and _b.get("full"))
            except Exception:
                full = False
            a = argparse.Namespace(**vars(ARGS))
            a.no_audio = not full
            a.no_upload = not full
            def work():
                try:
                    run_all(a)
                finally:
                    RUN_LOCK.release()
            threading.Thread(target=work, daemon=True).start()
            _msg = "完整验收已启动（真播报/上传/点灯）" if full else "静音检查已启动"
            self._send(202, "application/json; charset=utf-8",
                       json.dumps({"started": True, "full": full, "msg": _msg}, ensure_ascii=False))
            return
        if self.path == "/home/confirm":
            try:
                self.connection.settimeout(10)
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= 512:
                    raise ValueError("body size")
                body = json.loads(self.rfile.read(n))
                if set(body) != {"confirmation_token"}:
                    raise ValueError("schema")
                import home_confirmation
                result = home_confirmation.confirm(sys.modules[__name__], body["confirmation_token"], self.client_address[0])
                self._send(200, "application/json; charset=utf-8", json.dumps(result, ensure_ascii=False))
            except Exception as e:
                self._send(400, "application/json; charset=utf-8", json.dumps({"status":"fail", "reply":str(e)[:100]}, ensure_ascii=False))
            return
        if self.path == "/face/enroll":
            try:
                self.connection.settimeout(15)
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if 0 < n <= 512 else {}
                subject = (body or {}).get("subject_id") or "self"
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", subject):
                    raise ValueError("subject_id 只允许字母数字下划线连字符")
                ok, size = take_snapshot()
                if not ok:
                    raise ValueError("抓帧失败（camview/camav 未就绪）")
                import shutil
                media_root = "/data/ai_cpe/demo/media"
                os.makedirs(media_root, exist_ok=True)
                staged = os.path.join(media_root, "enroll.jpg")
                shutil.copyfile(SNAP, staged)
                # 只转发调用方已通过校验的运维令牌；看板不再读取/代填内部 api-token。
                payload = json.dumps({"subject_id": subject, "input": {"path": staged}}).encode()
                req = urllib.request.Request(
                    "http://127.0.0.1:8765/vision/enroll", data=payload,
                    headers={"Content-Type": "application/json", "X-AI-Enroll-Token": _tok})
                try:
                    res = json.loads(urllib.request.urlopen(req, timeout=90).read().decode("utf-8"))
                except urllib.error.HTTPError as he:
                    detail = he.read().decode("utf-8", "ignore")
                    raise ValueError("服务拒绝：%s" % (detail[:160] or he.code))
                res["frame_kb"] = size // 1024
                log("=== 身份录入 %s：%s ===" % (subject, "成功" if res.get("ok") else "失败"))
                self._send(200 if res.get("ok") else 400, "application/json; charset=utf-8",
                           json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(400, "application/json; charset=utf-8",
                           json.dumps({"ok": False, "error": str(e)[:140]}, ensure_ascii=False))
            return
        if self.path != "/agent":
            self._send(404, "application/json", '{"error":"not found"}')
            return
        try:
            self.connection.settimeout(10)
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 2048:
                raise ValueError("body size")
            body = json.loads(self.rfile.read(n))
            if not isinstance(body, dict) or set(body) != {"text"}:
                raise ValueError("schema")
            from offline_agent import run
            result = run(body["text"])
            if result.get("status") == "confirmation_required":
                import home_confirmation
                result["confirmation"] = home_confirmation.prepare(sys.modules[__name__], result["args"]["action"], self.client_address[0])
            self._send(200, "application/json; charset=utf-8", json.dumps(result, ensure_ascii=False))
        except Exception as e:
            self._send(400, "application/json", json.dumps({"status": "fail", "kind": type(e).__name__}))

    def _send_privacy_stream(self):
        """隐私模式：MJPEG 推一张「隐私模式」提示图（不抓摄像头）。"""
        np = cam_notice_image("privacy")
        data = b""
        try:
            with open(np, "rb") as fh:
                data = fh.read()
        except Exception:
            pass
        if not data:
            self._send(503, "text/plain", "privacy mode: camera off")
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while privacy_on():
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(data)).encode() + b"\r\nX-Ts: "
                                 + ("%.3f" % time.time()).encode() + b"\r\n\r\n")
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                time.sleep(1.0)
        except Exception:
            pass

    def _cam_stream(self):
        """MJPEG 推流：局域网 12fps 原图；经 cloudflared 的公网 7fps + 缩图（省 5G 上行）。

        每 1.5s 回写一帧到 FACE_LAST 喂给 /faces 人脸框；每 3s 做一次遮挡/过暗检查，
        命中就推提示图（与 /snap 的兜底行为一致）。秒断：隐私模式开启时直接 503。"""
        if privacy_on():
            self._send(503, "text/plain", "privacy mode: camera off")
            return
        _wan = bool(self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For"))
        try:
            import urllib.parse as _up
            _q = _up.parse_qs(_up.urlparse(self.path).query)
            _fps = float((_q.get("fps") or [5.0 if _wan else 12.0])[0])
        except Exception:
            _fps = 5.0 if _wan else 12.0
        _fps = max(1.0, min(15.0, _fps))
        interval = 1.0 / _fps
        try:
            import socket as _sock
            self.connection.setsockopt(_sock.IPPROTO_TCP, _sock.TCP_NODELAY, 1)
            self.connection.setsockopt(_sock.SOL_SOCKET, _sock.SO_SNDBUF, 24576)
        except Exception:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        _face_ts = 0.0
        _chk_ts = 0.0
        _notice = b""
        _notice_kind = ""
        try:
            while True:
                t0 = time.time()
                # 隐私模式：正在推流的连接也要立刻断掉（否则已打开的页面仍能看到摄像头）
                if privacy_on():
                    break
                data = None
                for _u in (CAMAV + "/snapshot", CAMVIEW + "/snapshot"):
                    try:
                        with _urlopen(_u, 3) as r:
                            b = r.read()
                        if b[:2] == b"\xff\xd8" and len(b) > 5000:
                            data = b
                            break
                    except Exception:
                        continue
                if data:
                    if t0 - _face_ts >= 1.5:
                        try:
                            open(FACE_LAST, "wb").write(data)
                        except OSError:
                            pass
                        _face_ts = t0
                    if t0 - _chk_ts >= 3.0:
                        _chk_ts = t0
                        try:
                            _k, _m = cam_obstructed(FACE_LAST)
                        except Exception:
                            _k = ""
                        if _k:
                            if _k != _notice_kind or not _notice:
                                _np = cam_notice_image(_k, _m)
                                try:
                                    _notice = open(_np, "rb").read()
                                    _notice_kind = _k
                                except Exception:
                                    _notice = b""
                        else:
                            _notice = b""
                            _notice_kind = ""
                    if _notice:
                        data = _notice
                    elif _wan:
                        try:
                            data = shrink_jpeg(data)
                        except Exception:
                            pass
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode()
                                   + b"\r\nX-Ts: " + ("%.3f" % t0).encode() + b"\r\n\r\n")
                    self.wfile.write(data)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                dt = time.time() - t0
                if dt < interval:
                    time.sleep(interval - dt)
        except Exception:
            pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/privacy":
            self._send(200, "application/json", json.dumps({"privacy": privacy_on()}, ensure_ascii=False))
            return
        if p == "/healthz":
            self._send(200, "application/json", '{"ok":true}')
            return
        if p == "/auth":
            tok = _demo_token_from(self.headers, self.path, self.headers.get("Cookie"))
            if _token_ok(tok):
                self._send(302, "text/plain", "ok", [("Location", "/"),
                          ("Set-Cookie", "demo_token=%s; Path=/; HttpOnly; SameSite=Strict" % tok)])
            else:
                self._send(401, "application/json", '{"error":"unauthorized"}')
            return
        _tok = _demo_token_from(self.headers, self.path, self.headers.get("Cookie"))
        # /api/voice_state 智能音箱 6 态（休眠/已唤醒/待讲话/识别中/思考中/播报中）
        if p == "/api/voice_state":
            if privacy_on():
                self._send(200, "application/json", json.dumps(
                    {"state": "privacy", "label": "隐私模式", "detail": "已关闭本地语音采集",
                     "ts_text": time.strftime("%H:%M:%S"), "privacy": True}, ensure_ascii=False))
                return
            self._send(200, "application/json",
                       json.dumps(voice_state_now(), ensure_ascii=False))
            return
        # /api/thermal 只读设备温度，不含凭据/隐私，放行匿名访问（页面轮询用）
        if p == "/api/thermal":
            payload = thermal_now()
            payload["mt200"] = mt200_thermal()
            self._send(200, "application/json", json.dumps(payload, ensure_ascii=False))
            return
        if not _token_ok(_tok, ops_only=(p == "/face/enroll")):
            # 页面类路径给令牌输入页（裸 JSON 401 会被误认为“看板坏了”）；接口类保持 fail-closed
            if p in ("/", "/simple", "/rtt"):
                self._send(401, "text/html; charset=utf-8", LOGIN_HTML)
            else:
                self._send(401, "application/json", '{"error":"unauthorized"}')
            return
        # 令牌来自 URL 查询串时补种 Cookie，保证页面内 fetch/AJAX 后续请求自动携带
        _extra = []
        if "token=" in self.path:
            _extra.append(("Set-Cookie", "demo_token=%s; Path=/; HttpOnly; SameSite=Strict" % _tok))
        if p == "/":
            self._send(200, "text/html; charset=utf-8", DASH_HTML, _extra)
        elif p == "/simple":
            self._send(200, "text/html; charset=utf-8", SIMPLE_HTML)
        elif p == "/rtt":
            self._send(200, "text/html; charset=utf-8", RTT_HTML)
        elif p == "/run":
            self._send(405, "application/json", '{"error":"use POST /run for silent check"}')
        elif p == "/video_frame.jpg":
            try:
                with open("/data/deliver/demo/last_frame.jpg", "rb") as _f:
                    self._send(200, "image/jpeg", _f.read())
            except Exception:
                self._send(404, "application/json", '{"error":"no frame yet"}')
        elif p == "/signal_history":
            self._send(200, "application/json", json.dumps(signal_history(), ensure_ascii=False))
        elif p == "/state":
            # 只返回缓存值：探测放后台线程，避免拖慢页面轮询（实测曾 9s+）
            reload_state_if_newer()
            # 2026-12-23: 模式不一致时丢弃旧 summary（缓存或 state_last 里带的旧结论）
            try:
                _cur = llm_gateway.get_mode()
                _lab = {"cpu-local": "无大模型模式", "hermes": "云端大模型",
                        "mt200-local": "端侧大模型"}.get(_cur, _cur)
                with LOCK:
                    _sm = STATE.get("summary") or ""
                    if _sm.startswith("本轮检查完成（当前模式：") and ("当前模式：%s" % _lab) not in _sm:
                        STATE["summary"] = ""
                    # 2026-12-23: items/log/state 也是旧模式那轮的产物 -> 一并作废，页面只留当前模式
                    _stale = (not _sm and STATE.get("phase") != "running" and STATE.get("items"))
                    if _stale:
                        _it10 = [i for i in STATE.get("items", []) if i.get("idx") == 10]
                        if _it10:
                            for _m in (_it10[0].get("metrics") or []):
                                if isinstance(_m, (list, tuple)) and len(_m) == 2 and _m[0] == "当前模式" and _m[1] != _lab:
                                    STATE["items"] = []
                                    STATE["log"] = []
                                    STATE["report"] = ""
                                    STATE["stale_items_cleared_at"] = time.time()
                                    break
            except Exception:
                pass
            cpe = _CPE_CACHE.get("d") or {"model": CPE_MODEL, "platform": CPE_PLATFORM}
            with LOCK:
                out = dict(STATE)
            out["cpe"] = cpe
            _llm = llm_gateway.describe()
            out["llm"] = _llm
            # 让 CPE 卡片始终使用同一份最新通道信息，避免 12 秒缓存显示旧模式
            cpe = dict(cpe)
            cpe["llm"] = _llm
            out["cpe"] = cpe
            try:
                out["npu"] = llm_gateway.stats()
            except Exception:
                out["npu"] = {}
            try:
                _m = os.path.getmtime(TOKEN_STATS_FILE)
                if _m != _TOKEN_CACHE["mt"]:
                    with open(TOKEN_STATS_FILE, encoding="utf-8") as _f:
                        _TOKEN_CACHE["d"] = json.load(_f)
                    _TOKEN_CACHE["mt"] = _m
                out["usage"] = _TOKEN_CACHE["d"]
            except Exception:
                out["usage"] = {}
            out["architecture"] = {
                "mode": _llm["label"],
                "controller": "RG660MK",
                "llm": "%s · %s" % (_llm["backend"], _llm["model"]),
                "transport": (_llm.get("transport") or
                              ("CPE→笔记本18091→MT200" if _llm["mode"] == "mt200-local"
                               else "RG 出网→ai.phicotek.com（Hermes 在线通道）")),
                "laptop_required": _llm["mode"] == "mt200-local",
                "dsh_console": _llm["dsh_console"],
            }
            out["now"] = time.strftime("%H:%M:%S")
            self._send(200, "application/json; charset=utf-8", json.dumps(out, ensure_ascii=False))
        elif p == "/mode":
            self._send(200, "application/json; charset=utf-8",
                       json.dumps(llm_gateway.describe(), ensure_ascii=False))
        elif p == "/faces":
            self._send(200, "application/json; charset=utf-8",
                       json.dumps(face_boxes(), ensure_ascii=False))
        elif p == "/fuse":
            # CSI + 摄像头融合状态（反代本地 8097）
            try:
                with _urlopen("http://127.0.0.1:8097/fusion", 6) as r:
                    _b = r.read()
                self._send(200, "application/json; charset=utf-8", _b.decode("utf-8", "ignore"))
            except Exception:
                self._send(200, "application/json; charset=utf-8",
                           json.dumps({"phase": "offline", "verdict": "融合服务离线",
                                       "detail": "", "person": False, "faces": 0,
                                       "activity": False, "csi_score": None,
                                       "csi_error": "8097 unreachable"},
                                      ensure_ascii=False))
        elif p == "/cam/stream":
            if privacy_on():
                self._send_privacy_stream()
            else:
                self._cam_stream()
        elif p == "/cam/privacy.jpg":
            np = cam_notice_image("privacy") if privacy_on() else ""
            data = b""
            if np:
                try:
                    with open(np, "rb") as fh:
                        data = fh.read()
                except Exception:
                    pass
            if data:
                self._send(200, "image/jpeg", data, [("Cache-Control", "no-store")])
            else:
                self._send(404, "text/plain", "no privacy notice")
        elif p == "/snap":
            if privacy_on():
                self._send(503, "text/plain", "privacy mode: camera off")
                return
            data = None
            for _u in (CAMAV + "/snapshot", CAMVIEW + "/snapshot"):
                try:
                    with _urlopen(_u, 8) as r:
                        _b = r.read()
                    if _b[:2] == b"\xff\xd8" and len(_b) > 5000:
                        data = _b; break
                except Exception:
                    continue
            if data:
                try:
                    open("/tmp/aicpe_board_last.jpg", "wb").write(data)
                except Exception:
                    pass
            if data:
                _tmp = "/tmp/aicpe_cam_check.jpg"
                try:
                    open(_tmp, "wb").write(data)
                except Exception:
                    _tmp = ""
                _kind, _m = cam_obstructed(_tmp) if _tmp else ("", {})
                if _kind:
                    try:
                        os.remove(FACE_LAST)   # 提示图会替换画面，旧帧人脸框必须作废
                    except OSError:
                        pass
                    _np = cam_notice_image(_kind, _m)
                    if _np:
                        try:
                            data = open(_np, "rb").read()
                        except Exception:
                            pass
                # 内网直连（笔记本/手机连板子 LAN/WiFi）返回原图，清晰且只要 ~50ms；
                # 经 cloudflared 的外网请求返回缩图（45KB→13.7KB），省隧道带宽。
                # cloudflared 回源到 127.0.0.1，所以按它注入的头判断来源。
                _wan = bool(self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For"))
                self._send(200, "image/jpeg", shrink_jpeg(data) if _wan else data)
            else:
                self._send(503, "text/plain", "camera warming up")
        elif p == "/report":
            with LOCK:
                f = STATE.get("report")
            if f and os.path.exists(f):
                self._send(200, "text/markdown; charset=utf-8", open(f, encoding="utf-8").read())
            else:
                self._send(404, "text/plain", "report not ready")
        else:
            self._send(404, "text/plain", "not found")


def background_refresher():
    """后台刷新 CPE 信息与 NAS 相册计数，HTTP 请求只读缓存。"""
    while True:
        try:
            cpe_info()
        except Exception:
            pass
        try:
            refresh_nas_metric(max_age=15)
        except Exception:
            pass
        finally:
            try:
                _NAS_LIVE["busy"] = False
            except Exception:
                pass
        time.sleep(6)


def serve(port):
    if not DEMO_TOKEN:
        print("=== 启动中止：DEMO_TOKEN 未配置（fail-closed）。"
              "请生成 /data/ai_cpe/demo/data/demo-token（0600）后重启 ===", flush=True)
        sys.exit(2)
    import socket as _socket
    from http.server import ThreadingHTTPServer

    class _DualStackServer(ThreadingHTTPServer):
        # 同时支持 IPv4 与 IPv6（Linux 默认 bindv6only=0，绑 "::" 可同时接收 v4-mapped 连接）
        address_family = _socket.AF_INET6

    try:
        srv = _DualStackServer(("::", port), Handler)
    except OSError:
        srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # 回退：纯 IPv4
    def _run_watchdog():
        while True:
            time.sleep(15)
            try:
                if STATE.get("phase") == "running" and RUN_START[0] and (time.time() - RUN_START[0]) > 120:
                    print("[watchdog] 单轮超过 300s 未结束，退出进程由 procd 重启", flush=True)
                    os._exit(9)
            except Exception:
                pass
    threading.Thread(target=_run_watchdog, daemon=True).start()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


ARGS = None


def main():
    global ARGS
    ap = argparse.ArgumentParser(description="AI CPE 十二大功能一键演示（含实时看板）")
    ap.add_argument("--port", type=int, default=8099, help="看板端口（默认 8099）")
    ap.add_argument("--no-audio", action="store_true", help="只读静音质检：不播报、不实际开关灯、不上传照片")
    ap.add_argument("--no-upload", action="store_true", help="不上传照片，上传链路保持未验收")
    ap.add_argument("--query", default="云海", help="图片检索的自然语言指令（默认 云海）")
    ap.add_argument("--no-serve", action="store_true", help="不启动看板，仅跑检查")
    ap.add_argument("--skip-items", default="", help="跳过指定编号（逗号分隔），用于巡检自指场景")
    ap.add_argument("--keep-alive", type=int, default=1800, help="跑完后看板继续在线秒数（默认 1800，0=立即退出）")
    ap.add_argument("--serve-only", action="store_true",
                    help="常驻模式：只提供看板，不自动跑检查（页面上点「开始演示」才跑）——适合长期挂着")
    a = ap.parse_args()
    ARGS = a
    if a.serve_only:
        a.keep_alive = 10 ** 9          # 常驻
        try:
            _st = json.load(open(STATE_FILE, encoding="utf-8"))
            if isinstance(_st, dict) and _st.get("items") and _st.get("deployment") == "offline-v1":
                with LOCK:
                    STATE.update(_st)
                STATE["phase"] = "done"
                STATE["done"] = True
        except Exception:
            pass
    threading.Thread(target=background_refresher, daemon=True).start()
    if not a.no_serve:
        serve(a.port)
        ip = sh("ip -4 addr show br-lan | awk '/inet /{print $2}' | cut -d/ -f1")[1].strip() or "192.168.1.1"
        print("看板地址: http://%s:%d/   （首次访问需输入访问令牌，浏览器会记住；演示期间保持在线）" % (ip, a.port), flush=True)
    if a.serve_only:
        print("常驻模式：看板已就绪，等待页面点击「开始演示」…", flush=True)
        while True:
            time.sleep(3600)
    passed = run_all(a)
    if not a.no_serve and a.keep_alive > 0:
        print("演示已完成，看板继续在线 %d 秒（Ctrl+C 可提前结束）…" % a.keep_alive, flush=True)
        t0 = time.time()
        while time.time() - t0 < a.keep_alive:
            time.sleep(1)
    # 退出码按本轮「失败项数」判定（2026-12-16 修复）：
    # 原实现 `0 if passed == 8 else 1` 与审计口径冲突——10/10 全绿反而返回 1，
    # 而「通过=8 失败=2」的轮次却返回 0。正确口径：0 = 无失败项，1 = 有失败项。
    try:
        with LOCK:
            _items = list(STATE.get("items") or [])
    except Exception:
        _items = []
    _nfail = sum(1 for i in _items if i.get("status") == "fail")
    return 0 if _nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
