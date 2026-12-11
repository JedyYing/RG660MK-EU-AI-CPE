#!/usr/bin/env bash
# demo.sh —— 一键打开「AI CPE 十大功能演示」（避开地址栏历史补全到 /cgi-bin/luci 的坑）
set -u
URL="http://127.0.0.1:18098/"
ALT="http://localhost:18099/"

say() { printf '%s\n' "$*"; }

# 1) 确认代理在跑，不在就拉起
if ! curl -s -4 -m 3 -o /dev/null "http://127.0.0.1:18099/"; then
    say "· 18099 无响应，尝试启动代理 ..."
    if [ -x "$HOME/scripts/demo18099_proxy.py" ]; then
        setsid python3 -u "$HOME/scripts/demo18099_proxy.py" \
            >>"$HOME/.cache/board-view/proxy.log" 2>&1 &
        for _ in $(seq 1 12); do sleep 0.5; curl -s -4 -m 2 -o /dev/null "http://127.0.0.1:18099/" && break; done
    fi
fi

# 2) 确认板子直连可用（给个提示）
if curl -s -4 -m 2 -o /dev/null "http://192.168.1.1/8099" 2>/dev/null; then
    say "✔ 板子直连可达 (192.168.1.1)"
else
    say "⚠ 板子直连不可达，检查网线（演示页仍可能经代理可用）"
fi

CODE=$(curl -s -4 -m 8 -o /dev/null -w '%{http_code}' "$URL")
say "→ ${URL} [HTTP ${CODE}]"

if [ "$CODE" != "200" ]; then
    say "✘ 代理异常，试备用地址"
    URL="$ALT"
    CODE=$(curl -s -4 -m 8 -o /dev/null -w '%{http_code}' "$URL")
    say "→ ${URL} [HTTP ${CODE}]"
fi

if [ "$CODE" = "200" ]; then
    # 用 --new-window 新开窗口，避免复用已有标签触发历史补全
    if command -v google-chrome >/dev/null 2>&1; then
        google-chrome --new-window "$URL" >/dev/null 2>&1 &
    elif command -v google-chrome-stable >/dev/null 2>&1; then
        google-chrome-stable --new-window "$URL" >/dev/null 2>&1 &
    elif command -v chromium >/dev/null 2>&1; then
        chromium --new-window "$URL" >/dev/null 2>&1 &
    else
        xdg-open "$URL" >/dev/null 2>&1 &
    fi
    say "✔ 已打开演示页"
else
    say "✘ 演示页不可用"
    exit 1
fi
