#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Matter（chip-tool）执行器驱动 —— 用本机 Matter 控制器直接控真灯，零涂鸦、零云。

2026-11-19 加固（Matter 失联修复）：
- 串行化：同一进程内所有 chip-tool 调用共用一把锁，避免并发子进程/并发 KVS 覆盖；
- 有界：Popen(start_new_session=True) + 超时 killpg，超时不再留下卡死 chip-tool 子进程；
- 退避：读取失败后短时冷却，避免每 46 秒无限重试、把灯/控制器拖死；
- 真实回读：写命令后必须读到实际 OnOff 才判成功，不再拿“命令提交成功”当灯已执行；
- toggle 不补发：超时后只回读，避免重复 Toggle。

前提：仓库 artifacts/matter-v1.6.0.0-rg660/chip-tool 已放到 CHIP_TOOL（本设备交叉编译版，静态链接），
且在 config.json 里配置了已配网（commissioned）的 node_id。
"""
import tempfile
import json, os, re, shutil, signal, subprocess, threading, time, fcntl

CHIP_TOOL = os.environ.get("CHIP_TOOL", "/data/ai_cpe/matter/bin/chip-tool")
KVS_DIR = os.environ.get("CHIP_KVS_DIR", "/data/ai_cpe/matter/kvs")
KVS_FILES = ("chip_tool_config.ini", "chip_tool_config.alpha.ini",
             "chip_config.ini", "chip_factory.ini", "chip_counters.ini")
STATE = "/data/ai_cpe/services/smarthome/state.json"
CHIP_LOCK = "/var/run/matter-chip-tool.lock"

READ_TIMEOUT = float(os.environ.get("MATTER_READ_TIMEOUT", "15"))
WRITE_TIMEOUT = float(os.environ.get("MATTER_WRITE_TIMEOUT", "20"))
FAIL_BACKOFF = float(os.environ.get("MATTER_FAIL_BACKOFF", "30"))
STATE_CACHE_TTL = float(os.environ.get("MATTER_STATE_CACHE_TTL", "60"))


class MatterDriver:
    name = "matter"

    def __init__(self, node_id=None, endpoint=1, timeout=50, state_file=STATE):
        self.node_id = node_id
        self.endpoint = int(endpoint or 1)
        self.timeout = float(timeout or 50)
        self.state_file = state_file
        self._lock = threading.RLock()
        self._blocked_until = 0.0
        self._last_state = None
        self._last_diag = None      # 最近一次根因诊断（供 agent 失败分支带出）
        self._generation = None
        self._last_read_ts = 0.0
        os.makedirs(KVS_DIR, exist_ok=True)

    # ---------------- 内部 ----------------
    def _chip(self, *args, timeout=None):
        """执行一次 chip-tool；跨进程 flock + 超时杀整个进程组并回收。"""
        cmd = [CHIP_TOOL] + [str(a) for a in args]
        tmo = float(timeout or self.timeout)
        out = ""
        lockf = None
        stage = "控制锁"
        try:
            lockf = open(CHIP_LOCK, "a+")
            # 等锁单独计时：排队时间不能吃掉命令本身的超时预算（2026-11-20）
            lock_wait = max(30.0, tmo)
            lock_deadline = time.time() + lock_wait
            while True:
                try:
                    fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() >= lock_deadline:
                        return 124, "等待跨进程 Matter 控制锁超时（%.0fs）" % lock_wait
                    time.sleep(0.1)
            stage = "KVS 恢复"
            self._restore()
            stage = "chip-tool 启动"
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, cwd="/data/ai_cpe/matter", start_new_session=True)
            try:
                out, _ = proc.communicate(timeout=max(1.0, tmo))
                rc = proc.returncode if proc.returncode is not None else 124
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    tail, _ = proc.communicate(timeout=3)
                    out += (tail or "")
                except Exception:
                    pass
                rc = 124
                _t = time.time()
                while time.time() - _t < 2.0:
                    try:
                        os.killpg(proc.pid, 0)
                    except OSError:
                        break
                    time.sleep(0.1)
                out += "\nchip-tool 超时（%ss，已杀进程组）" % tmo
            if rc == 0:
                stage = "KVS 保存"
                self._persist()
        except OSError as e:
            rc, out = 127, "Matter %s失败: %s" % (stage, e)
        finally:
            if lockf:
                try:
                    fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
                    lockf.close()
                except OSError:
                    pass
        return rc, out or ""

    @staticmethod
    def _atomic_copy(src, dst):
        # Never truncate the last good copy, even on ENOSPC or interrupted writes.
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(dst), delete=False) as tmp:
            name = tmp.name
            try:
                with open(src, "rb") as source:
                    shutil.copyfileobj(source, tmp)
                tmp.flush()
                if not tmp.tell():
                    raise OSError("empty KVS file: " + os.path.basename(src))
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(name, dst)
            finally:
                if os.path.exists(name):
                    os.unlink(name)

    def _restore(self):
        for n in KVS_FILES:
            src = os.path.join(KVS_DIR, n)
            if os.path.exists(src):
                self._atomic_copy(src, os.path.join("/tmp", n))
            elif n == "chip_tool_config.ini":
                raise FileNotFoundError(src)

    def _persist(self):
        for n in KVS_FILES:
            src = os.path.join("/tmp", n)
            if os.path.exists(src) or n == "chip_tool_config.ini":
                self._atomic_copy(src, os.path.join(KVS_DIR, n))

    def available(self):
        """chip-tool 在 + node_id 配了 + **实际探测能读到灯**。

        2026-12-19：原实现只判文件和 node_id，恒 True —— 而实测 KVS 虽报
        has_n/r/m=True，chip-tool 仍报 PersistentStorageOpCertStore
        "Incorrect state"（存储损坏，凭据不可用）。结果 auto 永远选 Matter，
        MQTT 兜底轮不到，演示第 5 项长期「控制面超时」。
        改为真实探测：起一次 chip-tool 读属性，成功才算可用；结果缓存 300s。
        """
        if not (os.path.exists(CHIP_TOOL) and bool(self.node_id)):
            return False
        now = time.time()
        cached = getattr(self, "_avail_cache", None)
        if cached and self._generation == self._network_generation() and 0 <= now - cached[0] < 300:
            return cached[1]
        # 选驱动时的真实读数可直接供紧随其后的状态请求使用。
        return not self.get_state(force=True).get("error")

    # ── 2026-12-14 修正：原正则 `^f/\d+/(n|r|m)/(\d+)$` 与实际 KVS 键格式不符，
    #    实测零命中 → present 恒为 False → 每次都误报「凭据丢失，需重配网」。
    #    实际 KVS 里 operational 条目的键形如：
    #      f/1/n=<blob>        节点 operational 数据集（无 node 号后缀）
    #      f/1/r=<blob>        节点 operational 凭据
    #      f/1/m=<blob>        节点 operational 元数据
    #      f/1/k/<hexnodeid>   每节点的密钥条目，node 号是十六进制（如 1a1 = 417）
    #    因此判定规则改为：只要存在 f/<idx>/n 或 f/<idx>/r 即视为该 fabric 有
    #    operational 条目；若只有 k/ 键，则按十六进制解析 node 号比对。
    NODE_KEY_RE = re.compile(r"^f/(\d+)/(n|r|m)$")
    NODE_K_RE = re.compile(r"^f/(\d+)/k/([0-9a-fA-F]+)$")

    def _kvs_nodes(self):
        """返回 KVS 里的 operational 条目信息。

        {'fabrics': {fabric_idx: {'has_n':bool,'has_r':bool,'has_m':bool}},
         'k_nodes': {fabric_idx: set(node_id_int)}}
        """
        path = os.environ.get("CHIP_KVS_INI", "/data/ai_cpe/matter/kvs/chip_tool_config.ini")
        fabrics = {}
        knodes = {}
        try:
            with open(path, "r", errors="ignore") as f:
                for line in f:
                    key = line.split("=", 1)[0].strip()
                    m = self.NODE_KEY_RE.match(key)
                    if m:
                        fi = int(m.group(1))
                        d = fabrics.setdefault(fi, {"has_n": False, "has_r": False, "has_m": False})
                        d["has_" + m.group(2)] = True
                        continue
                    m2 = self.NODE_K_RE.match(key)
                    if m2:
                        try:
                            knodes.setdefault(int(m2.group(1)), set()).add(int(m2.group(2), 16))
                        except ValueError:
                            pass
        except FileNotFoundError:
            return None
        return {"fabrics": fabrics, "k_nodes": knodes}

    def _diagnose_lookup(self):
        """区分 'operation 凭据缺失(需重配网)' 与 '灯端 Matter 协议栈死(需断电灯)'。

        2026-12-14：不再因为解析不到就断言「凭据丢失」。只有在**明确确认** KVS 里
        既无 fabric 的 n/r 条目、也无该 node 的 k/ 条目时才判 need_commission；
        其余情况一律如实报告观测到的键，verdict 记为 inconclusive，交由上层展示原始证据。
        """
        info = self._kvs_nodes()
        if info is None:
            return {"kvs": "missing", "verdict": "unknown"}
        fabrics = info["fabrics"]
        knodes = info["k_nodes"]
        target = int(str(self.node_id).split("@")[0])

        has_operational = any(d["has_n"] or d["has_r"] for d in fabrics.values())
        node_in_k = any(target in s for s in knodes.values())
        fabric_desc = ",".join(
            "%d(n=%d,r=%d,m=%d)" % (fi, d["has_n"], d["has_r"], d["has_m"])
            for fi, d in sorted(fabrics.items())
        ) or "none"
        k_desc = ";".join("%d:%s" % (fi, ",".join(str(x) for x in sorted(s)))
                          for fi, s in sorted(knodes.items())) or "none"

        if has_operational:
            # fabric 里有 n/r 条目 = operational 凭据存在，chip-tool 能建 CASE。
            # 实测：node_id 22 虽不在 k/<hex> 列表里（k 存的是其它 node），
            # 但 f/1/n + f/1/r 在，chip-tool onoff read 直接返回 OnOff: TRUE。
            verdict = "ok_credential_present"
        elif not fabrics and not knodes:
            verdict = "need_commission"     # KVS 里真的什么都没有
        elif node_in_k:
            verdict = "ok_credential_present"   # 有该 node 的密钥条目
        else:
            verdict = "need_commission"     # 有键但既无 n/r 也无该 node 的 k → 确实要重配网

        return {
            "kvs": "present",
            "fabrics": fabric_desc,
            "k_nodes": k_desc,
            "node_operational_entry": has_operational or node_in_k,
            "target_node": target,
            "verdict": verdict,
        }

    def _base_state(self):
        return {"power": "unknown", "brightness": None, "driver": self.name,
                "ts": int(time.time() * 1000), "node_id": self.node_id,
                "endpoint": self.endpoint}

    def _read_state_locked(self):
        st = self._base_state()
        rc, out = self._chip("onoff", "read", "on-off", self.node_id, self.endpoint,
                             timeout=min(self.timeout, READ_TIMEOUT))
        m = re.search(r"OnOff:\s*(TRUE|FALSE)", out, re.I)
        if rc == 0 and m:
            st["power"] = "on" if m.group(1).upper() == "TRUE" else "off"
            st["raw"] = m.group(0).strip()[:120]
        else:
            st["error"] = "读取失败(rc=%d): %s" % (rc, out.strip()[-240:])
            # 超时且 KVS 无该 node 的 operational 条目 → 根因是控制器凭据丢失，不是灯
            if rc in (124, 1) and re.search(r"node lookup|mDNS|Timeout", out, re.I):
                try:
                    st["diag"] = self._diagnose_lookup()
                except Exception as e:  # noqa: BLE001
                    st["diag"] = {"error": repr(e)[:120]}
            # 2026-12-13：记住最近一次诊断，agent 的 _fields 在失败分支也能取到
            self._last_diag = st.get("diag")
        return st

    # ---------------- 接口 ----------------
    def get_state(self, force=False):
        if not self.node_id or not os.path.exists(CHIP_TOOL):
            st = self._base_state()
            st["error"] = "Matter 未配置/控制器缺失"
            return st
        with self._lock:
            now = time.monotonic()
            # 断连、恢复后重新读。失败退避期间只返回错误，绝不回放旧成功。
            if not force and self._last_state and self._generation == self._network_generation():
                age = now - self._last_read_ts
                valid = (now < self._blocked_until if self._last_state.get("error")
                         else age < STATE_CACHE_TTL)
                if valid:
                    return dict(self._last_state, cache_age_s=round(age, 1))
            self._generation = self._network_generation()
            st = self._read_state_locked()
            self._remember(st)
            self._save(st)
            return st

    @staticmethod
    def _network_generation():
        try:
            return os.stat("/tmp/bulb_state").st_mtime_ns
        except OSError:
            return None

    def _remember(self, st):
        self._last_read_ts = time.monotonic()
        self._last_state = dict(st)
        if st.get("error"):
            self._blocked_until = self._last_read_ts + FAIL_BACKOFF
            self._avail_cache = None
        else:
            self._blocked_until = 0.0
            self._avail_cache = (time.time(), True)

    def set_power(self, action, brightness=None):
        if not self.node_id:
            raise RuntimeError("未配置 Matter node_id（先配网：services/smarthome/matter_commission.sh）")
        act = {"on": "on", "off": "off", "toggle": "toggle"}.get(action)
        if not act:
            raise ValueError("action 必须是 on/off/toggle")
        want = {"on": "on", "off": "off"}.get(act)   # toggle 不预设目标，禁止补发
        with self._lock:
            self._generation = self._network_generation()
            rc, out = self._chip("onoff", act, self.node_id, self.endpoint,
                                 timeout=min(self.timeout, WRITE_TIMEOUT))
            st = self._read_state_locked()
            # 写后回读允许最多 3 次短重试，覆盖灯端 OnOff 状态刷新滞后；
            # 仍不收敛则如实报错，绝不拿“命令提交成功”冒充执行成功。
            for _attempt in range(2):
                if (not st.get("error")) and (
                        (want and st.get("power") == want) or
                        (act == "toggle" and st.get("power") in ("on", "off"))):
                    break
                if st.get("error") and rc != 0:
                    break
                time.sleep(0.5)
                st = self._read_state_locked()
            ok = (not st.get("error")) and (
                (want and st.get("power") == want) or (act == "toggle" and st.get("power") in ("on", "off")))
            if ok:
                st["raw"] = "readback-ok" if rc == 0 else "readback-ok-after-command-error"
            else:
                st["error"] = st.get("error") or ("回读未收敛：期望 %s，实际 %s" % (want, st.get("power")))
            st["last_cmd"] = act
            st["last_rc"] = rc
            st["last_out"] = (out or "").strip()[-240:]
            st["driver"] = self.name
            self._remember(st)
            self._save(st)
            return st

    def _save(self, st):
        try:
            old = {}
            if os.path.exists(self.state_file):
                old = json.load(open(self.state_file, encoding="utf-8"))
            for key in ("error", "diag", "raw", "cache_age_s"):
                old.pop(key, None)
            old.update(st)
            open(self.state_file, "w", encoding="utf-8").write(json.dumps(old, ensure_ascii=False))
        except OSError:
            pass
