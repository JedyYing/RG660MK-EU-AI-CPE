#!/usr/bin/env bash
# daily.sh —— 一键打开板上「每日巡检」页
#   1) 确保到阿里云(47.116.191.31)的 18180 隧道在跑（板 80 -> 阿里云 18080）
#   2) 确保本机 18099 代理在跑（/daily 已按路径转发到板 80）
#   3) 打开 http://127.0.0.1:18099/daily/
set -u

BOARD_LAN="192.168.1.1"
ALIYUN="47.116.191.31"
KEY_ALIYUN="$HOME/.ssh/id_ed25519_aliyun"
TUNNEL_PORT=18180          # 本机 -> 阿里云 127.0.0.1:18080 (= 板 80)
PROXY_PORT=18099
URL="http://127.0.0.1:${PROXY_PORT}/daily/"
LOG_DIR="$HOME/.cache/board-view"
mkdir -p "$LOG_DIR"

say() { printf '%s\n' "$*"; }

# ---------- 1. 直连探测：插着网线最快 ----------
if curl -s -4 -m 2 -o /dev/null "http://${BOARD_LAN}/daily/"; then
    say "✔ 直连板子可用 (${BOARD_LAN})"
    DIRECT=1
else
    say "· 直连板子不可用（网线没插？），改走阿里云"
    DIRECT=0
fi

# ---------- 2. 需要时才建阿里云隧道 ----------
tunnel_up() { curl -s -4 -m 2 -o /dev/null "http://127.0.0.1:${TUNNEL_PORT}/daily/"; }

if [ "$DIRECT" = "0" ]; then
    if tunnel_up; then
        say "✔ 阿里云隧道已在 (127.0.0.1:${TUNNEL_PORT})"
    else
        say "· 建立阿里云隧道 127.0.0.1:${TUNNEL_PORT} -> ${ALIYUN}:18080 ..."
        setsid ssh -N -L "127.0.0.1:${TUNNEL_PORT}:127.0.0.1:18080" \
            -i "$KEY_ALIYUN" -o BatchMode=yes -o StrictHostKeyChecking=no \
            -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 \
            -o ServerAliveCountMax=3 "root@${ALIYUN}" \
            >>"$LOG_DIR/tunnel.log" 2>&1 &
        for _ in $(seq 1 15); do
            sleep 0.5
            tunnel_up && break
        done
        if tunnel_up; then say "✔ 隧道已建立"; else
            say "✘ 隧道建立失败，见 $LOG_DIR/tunnel.log"; fi
    fi
fi

# ---------- 3. 确保 18099 代理在跑 ----------
if ! curl -s -4 -m 2 -o /dev/null "http://127.0.0.1:${PROXY_PORT}/"; then
    say "· 启动 127.0.0.1:${PROXY_PORT} 代理 ..."
    setsid python3 -u "$HOME/scripts/demo18099_proxy.py" >>"$LOG_DIR/proxy.log" 2>&1 &
    for _ in $(seq 1 15); do
        sleep 0.5
        curl -s -4 -m 2 -o /dev/null "http://127.0.0.1:${PROXY_PORT}/" && break
    done
fi

# ---------- 4. 验证并打开 ----------
CODE=$(curl -s -4 -m 8 -o /dev/null -w '%{http_code}' "$URL")
say "→ ${URL}  [HTTP ${CODE}]"
if [ "$CODE" = "200" ]; then
    say "✔ 每日巡检页可用"
    command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL" >/dev/null 2>&1 &
else
    say "✘ 页面异常，检查板子 80 端口：curl -v http://${BOARD_LAN}/daily/"
    exit 1
fi
