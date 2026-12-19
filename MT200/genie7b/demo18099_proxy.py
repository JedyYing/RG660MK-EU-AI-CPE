#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""18099 演示代理：127.0.0.1:18099 → 板子 8099（默认走 ZeroTier，可回退局域网）
自动注入 X-Demo-Token（从 ~/.config/rg660/demo_token 读取），浏览器无需手工带 token。

2026-11-28：仅对 GET /（看板 HTML）做响应注入——在指标栏下加 2x2 信号趋势图。
注入内容放在 cpe_trend_inject.html（可单独改，无需动本文件）；其他所有请求仍为纯字节转发，
不改板子任何文件。板上页面若改版导致注入锚点找不到，则原样透传（页面不会坏）。
"""
import os
import socket
import threading
import time
from urllib.parse import urlsplit

LISTEN = ("127.0.0.1", 18099)
# 额外监听端口：18099 在你的 Chrome 里有历史污染（地址栏/缓存指向 /cgi-bin/luci），
# 换一个干净端口可彻底绕开。两个端口服务完全相同的代理。
EXTRA_PORTS = [18098]
# 2026-12-11：移除废弃的 ZeroTier 地址 172.25.25.224（用户已不用 ZT）。
# 2026-12-14：加阿里云备用路径，拔掉网线也能用。
#   板子 5G 侧已建反向隧道 -R 18099:192.168.1.1:8099 → 阿里云 127.0.0.1:18099，
#   本机再建 -L 18199:127.0.0.1:18099（见 scripts/demo.sh / 常驻服务）。
#   顺序：先局域网（8ms），失败自动落阿里云（约 1.2s）。
TARGETS = [("192.168.1.1", 8099), ("127.0.0.1", 18199)]
# 静态/巡检页在板上 uhttpd(80)，与演示 API(8099) 是两个服务
STATIC_TARGETS = [("192.168.1.1", 80), ("127.0.0.1", 18180)]  # 18180 = 到阿里云18080(板80)的隧道
# 后端健康缓存：某后端连续失败则进入冷却，冷却期内直接跳过，避免每次请求白等 3s 连接超时。
# 2026-12-09：ZT 掉线时整页 3.1s，加冷却后回落到 LAN 使首字节 <50ms。
CONNECT_TIMEOUT = 0.5          # 局域网后端连接超时
# 阿里云备用路径（经公网反向隧道）首字节约 1.2s，局域网级别的 0.5s 会误判为不可用。
CLOUD_TIMEOUT = 3.0
BACKEND_COOLDOWN = 120         # 失败后冷却秒数
CLOUD_COOLDOWN = 60            # 云路径冷却短一些，网络抖动后能较快恢复
_backend = {"dead_until": {}}
TOKEN_FILE = os.path.expanduser("~/.config/rg660/demo_token")
PAYLOAD_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cpe_trend_inject.html")

_payload = {"mtime": None, "css": b"", "html": b"", "js": b""}


def token():
    try:
        return open(TOKEN_FILE, encoding="utf-8").read().strip()
    except Exception:
        return ""


def payload():
    """读取注入片段（按 mtime 缓存）。三个区块由标记切分。"""
    try:
        st = os.stat(PAYLOAD_FILE)
        if _payload["mtime"] != st.st_mtime:
            raw = open(PAYLOAD_FILE, "rb").read()
            css = raw.split(b"<!-- @@CSS@@ -->", 1)[1].split(b"<!-- @@BODY@@ -->", 1)[0]
            body = raw.split(b"<!-- @@BODY@@ -->", 1)[1].split(b"<!-- @@JS@@ -->", 1)[0]
            js = raw.split(b"<!-- @@JS@@ -->", 1)[1]
            _payload.update(mtime=st.st_mtime, css=css, html=body, js=js)
    except Exception:
        pass
    return _payload


def inject_html(body):
    """在 </style> 前加样式、#cpewrap 后加图表容器、</body> 前加脚本。失败则原样返回。"""
    p = payload()
    if not p["html"] or b'id="sigtrend2"' in body:
        return body
    if b"</style>" not in body or b'<div id="cpewrap"></div>' not in body:
        return body
    try:
        out = body.replace(b"</style>", p["css"] + b"\n</style>", 1)
        out = out.replace(b'<div id="cpewrap"></div>',
                          b'<div id="cpewrap"></div>' + p["html"], 1)
        i = out.rfind(b"</body>")
        if i < 0:
            return body
        return out[:i] + p["js"] + out[i:]
    except Exception:
        return body


def rewrite_response(c, upstream, rhead, rbody):
    """尝试注入；成功则已发送响应并返回 (True, b"")，否则返回 (False, 已读到的 body)。"""
    p = payload()
    if not p["html"]:
        return False, rbody
    lines = rhead.split(b"\r\n")
    status = lines[0] if lines else b""
    if b" 200 " not in status:
        return False, rbody
    hdrs = []
    for ln in lines[1:]:
        k, _, v = ln.partition(b":")
        hdrs.append((k.strip().lower(), ln, v.strip()))
    hmap = {k: v for k, _, v in hdrs}
    if b"text/html" not in hmap.get(b"content-type", b"").lower():
        return False, rbody
    if b"content-encoding" in hmap or b"transfer-encoding" in hmap:
        return False, rbody
    try:
        need = int(hmap[b"content-length"])
    except Exception:
        return False, rbody
    try:
        while len(rbody) < need:
            d = upstream.recv(min(65536, need - len(rbody)))
            if not d:
                return False, rbody
            rbody += d
    except Exception:
        return False, rbody
    body = rbody[:need]
    extra = rbody[need:]
    new = inject_html(body)
    if new is body:
        return False, rbody
    head_out = [lines[0]]
    for k, ln, _v in hdrs:
        if k == b"content-length":
            head_out.append(b"Content-Length: " + str(len(new)).encode())
        else:
            head_out.append(ln)
    c.sendall(b"\r\n".join(head_out) + b"\r\n\r\n" + new)
    if extra:
        c.sendall(extra)
    return True, b""


def ordered_targets():
    """后端尝试顺序：局域网优先；冷却中的排后面（全部冷却时也返回全部，做真实兜底）。"""
    now = time.time()
    cooled = [t for t in TARGETS if _backend["dead_until"].get(t, 0) > now]
    live = [t for t in TARGETS if t not in cooled]
    # 冷却中的排在最后，但仍然尝试一遍（网络恢复时才能自愈）
    return live + cooled


def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except Exception:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except Exception:
            pass


def handle(c):
    upstream = None
    try:
        head = b""
        c.settimeout(10)
        while b"\r\n\r\n" not in head and len(head) < 65536:
            d = c.recv(4096)
            if not d:
                return
            head += d
        # 诊断/兜底：若浏览器带着历史上污染过的路径（/cgi-bin/luci 等）访问根域，
        # 直接 302 回干净的根路径，避免用户被困在 LuCI 页面。
        _fp = ""
        _fl0 = ""
        try:
            _fl0 = head.split(b"\r\n")[0].decode("latin1", "replace")
        except Exception:
            pass
        if "/cgi-bin/" in _fl0 and ("GET " in _fl0 or "POST " in _fl0):
            try:
                c.sendall(b"HTTP/1.1 302 Found\r\n"
                          b"Location: /\r\n"
                          b"Content-Length: 0\r\n"
                          b"Connection: close\r\n\r\n")
                return
            except Exception:
                return
        head_only = head.split(b"\r\n\r\n", 1)[0]
        rest = head.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in head else b""
        tok = token()
        lines = head_only.split(b"\r\n")
        if tok and not any(l.lower().startswith(b"x-demo-token:") for l in lines):
            lines.append(b"X-Demo-Token: " + tok.encode())
        new_head = b"\r\n".join(lines) + b"\r\n\r\n"

        # 只对看板 HTML（GET / 或 /index.html）做注入，其余请求保持纯转发
        first = lines[0].decode("latin1", "replace").split() if lines else []
        do_inject = False
        path = ""
        if len(first) >= 2 and first[0] == "GET":
            try:
                path = urlsplit(first[1]).path
            except Exception:
                path = ""
            do_inject = path in ("/", "/index.html")

        # /daily* 在板上 uhttpd(80)；其余(含 /cam /snap 等演示资源)全部走 8099
        # 例外：/cgi-bin/luci 是板上 uhttpd 的默认首页跳转目标，直接拦住，避免被带去 OpenWrt 后台
        static_path = path.startswith("/daily")
        targets = STATIC_TARGETS if static_path else ordered_targets()

        for host, port in targets:
            cooling = _backend["dead_until"].get((host, port), 0) > time.time()
            # 云路径（本机隧道端口）给更长的连接超时；局域网仍用 0.5s 保证快切
            is_cloud = (host == "127.0.0.1")
            ctmo = CLOUD_TIMEOUT if is_cloud else CONNECT_TIMEOUT
            ccd = CLOUD_COOLDOWN if is_cloud else BACKEND_COOLDOWN
            try:
                upstream = socket.create_connection((host, port), timeout=ctmo)
                # 隧道可能接受 TCP 后立即断开。仅对首页 GET 在收到首字节前允许重试。
                if do_inject:
                    upstream.settimeout(CLOUD_TIMEOUT)
                    upstream.sendall(new_head + rest)
                    if not upstream.recv(1, socket.MSG_PEEK):
                        raise ConnectionError("empty dashboard response")
                _backend["dead_until"].pop((host, port), None)
                break
            except OSError:
                if upstream is not None:
                    upstream.close()
                upstream = None
                # 冷却中失败不再续期，避免浏览器反复刷新把冷却无限延长
                if not cooling:
                    _backend["dead_until"][(host, port)] = time.time() + ccd
        if upstream is None:
            c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        if not do_inject:
            upstream.sendall(new_head + rest)

        if do_inject:
            buf = b""
            try:
                upstream.settimeout(60)
                while b"\r\n\r\n" not in buf and len(buf) < 1 << 20:
                    d = upstream.recv(65536)
                    if not d:
                        break
                    buf += d
            except Exception:
                pass
            rhead, sep, rbody = buf.partition(b"\r\n\r\n")
            if sep and rhead:
                try:
                    handled, rbody = rewrite_response(c, upstream, rhead, rbody)
                    if handled:
                        c.settimeout(None)
                        upstream.settimeout(None)
                        pipe(upstream, c)   # 正常应无剩余；keep-alive 时继续转发
                        return
                except Exception:
                    pass
            if sep and rhead:
                c.sendall(rhead + b"\r\n\r\n" + rbody)
            else:
                c.sendall(buf)
            c.settimeout(None)
            upstream.settimeout(None)
            pipe(upstream, c)
            return

        c.settimeout(None)
        upstream.settimeout(None)
        t1 = threading.Thread(target=pipe, args=(c, upstream), daemon=True)
        t2 = threading.Thread(target=pipe, args=(upstream, c), daemon=True)
        t1.start(); t2.start()
        t1.join(); t2.join()
    except Exception:
        pass
    finally:
        for s in (c, upstream):
            try:
                s.close()
            except Exception:
                pass


def main():
    def serve(addr):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(addr)
        srv.listen(32)
        print("demo proxy on %s:%d -> %s (inject=%s)" % (
            addr[0], addr[1], TARGETS, os.path.basename(PAYLOAD_FILE)), flush=True)
        while True:
            c, _ = srv.accept()
            threading.Thread(target=handle, args=(c,), daemon=True).start()

    for p in EXTRA_PORTS:
        threading.Thread(target=serve, args=((LISTEN[0], p),), daemon=True).start()
    serve(LISTEN)


if __name__ == "__main__":
    main()
