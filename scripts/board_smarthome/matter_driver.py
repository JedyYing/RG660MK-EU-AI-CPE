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
        self._backoff_healthy = True  # 冷却期是否可直返旧样本
        self._last_read_ts = 0.0
        os.makedirs(KVS_DIR, exist_ok=True)

    # ---------------- 内部 ----------------
    def _chip(self, *args, timeout=None):
        """执行一次 chip-tool；跨进程 flock + 超时杀整个进程组并回收。"""
        cmd = [CHIP_TOOL] + [str(a) for a in args]
        tmo = float(timeout or self.timeout)
        out = ""
        lockf = None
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
            self._restore()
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
        except OSError as e:
            rc, out = 127, "chip-tool 不可用: %s" % e
        finally:
            try:
                self._persist()
            except Exception:
                pass
            if lockf:
                try:
                    fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
                    lockf.close()
                except OSError:
                    pass
        return rc, out or ""

    # ---- 持久化（/tmp 是 tmpfs，重启即丢）----
    def _restore(self):
        for n in KVS_FILES:
            src = os.path.join(KVS_DIR, n)
            if os.path.exists(src) and os.path.getsize(src) > 0:
                try:
                    shutil.copyfile(src, os.path.join("/tmp", n))
                except OSError:
                    pass

    def _persist(self):
        try:
            os.makedirs(KVS_DIR, exist_ok=True)
        except OSError:
            pass
        for n in KVS_FILES:
            src = os.path.join("/tmp", n)
            if os.path.exists(src):
                try:
                    shutil.copyfile(src, os.path.join(KVS_DIR, n))
                except OSError:
                    pass

    def available(self):
        return os.path.exists(CHIP_TOOL) and bool(self.node_id)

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
        if not self.available():
            st = self._base_state()
            st["error"] = "Matter 未配置/控制器缺失"
            return st
        with self._lock:
            now = time.time()
            # 2026-12-13：冷却期只在「冷却起点时灯端确实有响应」时才允许直返，
            # 否则会把「凭据丢失/超时」期间的旧样本当实时状态回给看板（假数据源）。
            if (not force and now < self._blocked_until and self._last_state
                    and self._backoff_healthy):
                # 冷却期直接返回上次结果，不再启动 chip-tool
                return dict(self._last_state)
            # 成功状态短缓存：轮次之间状态刚读过，避免重复 4.5s CASE；
            # 写命令的回读走 _read_state_locked，不经过这里。
            if (not force and self._last_state and not self._last_state.get("error")
                    and now - self._last_read_ts < STATE_CACHE_TTL):
                cached = dict(self._last_state)
                cached["cache_age_s"] = round(now - self._last_read_ts, 1)
                return cached
            st = self._read_state_locked()
            self._last_read_ts = time.time()
            self._last_state = st
            if st.get("error"):
                self._blocked_until = now + FAIL_BACKOFF
                self._backoff_healthy = False
            else:
                self._blocked_until = 0.0
                self._backoff_healthy = True
            self._save(st)
            return st

    def set_power(self, action, brightness=None):
        if not self.node_id:
            raise RuntimeError("未配置 Matter node_id（先配网：services/smarthome/matter_commission.sh）")
        act = {"on": "on", "off": "off", "toggle": "toggle"}.get(action)
        if not act:
            raise ValueError("action 必须是 on/off/toggle")
        want = {"on": "on", "off": "off"}.get(act)   # toggle 不预设目标，禁止补发
        with self._lock:
            # 写操作本身重试一次：只对明确的 on/off 补发，toggle 绝不补发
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
                self._blocked_until = 0.0
            else:
                st["error"] = st.get("error") or ("回读未收敛：期望 %s，实际 %s" % (want, st.get("power")))
                self._blocked_until = time.time() + FAIL_BACKOFF
            st["last_cmd"] = act
            st["last_rc"] = rc
            st["last_out"] = (out or "").strip()[-240:]
            st["driver"] = self.name
            self._last_state = st
            self._last_read_ts = time.time()
            self._save(st)
            return st

    def _save(self, st):
        try:
            old = {}
            if os.path.exists(self.state_file):
                old = json.load(open(self.state_file, encoding="utf-8"))
            old.update(st)
            open(self.state_file, "w", encoding="utf-8").write(json.dumps(old, ensure_ascii=False))
        except OSError:
            pass
