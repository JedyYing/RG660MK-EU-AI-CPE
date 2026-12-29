#!/bin/sh
# piperd 看护（cron 每分钟调用一次，单次检查后退出）
#
# 2026-12-22 改造：原本是 while true 常驻循环，从未加进 cron/自启，
#              导致 piperd 挂掉后无人拉起 → local_tts 走 sherpa 兜底
#              → 音色从 Piper 变成 sherpa aishell3（用户听到"音色不一致"）。
# 现在改为单次检查：健康就静默退出，不健康才重启。
LOG=/tmp/piperd_wd.log

# 2026-12-29：原判据只看 "ok": true（HTTP 服务活着），但 piper 子进程死了
# health 仍回 {"ok": true, "alive": false} -> 看护永远认为健康、不重启，
# 实际 /tts 全部 500 "synth failed"。必须同时要求 alive 为真。
H=$(curl -s --max-time 3 http://127.0.0.1:18421/health 2>/dev/null)
if echo "$H" | grep -q '\"ok\": *true' && echo "$H" | grep -q '\"alive\": *true'; then
    exit 0
fi

echo "[$(date '+%F %T')] piperd 不可用(health=$H)，重启" >> "$LOG"
PID=$(ps w | grep "[p]iperd.py" | awk '{print $1}' | head -1)
[ -n "$PID" ] && kill -9 "$PID" 2>/dev/null
sleep 2

# 用 busybox 的 setsid 或 nohup 脱离父进程
cd /data/ai_cpe || exit 1
nohup /data/hermes/venv/bin/python piperd.py >> /tmp/piperd.log 2>&1 &
sleep 20

if curl -s --max-time 3 http://127.0.0.1:18421/health 2>/dev/null | grep -q '"ok": *true'; then
    echo "[$(date '+%F %T')] 重启成功" >> "$LOG"
else
    echo "[$(date '+%F %T')] 重启失败，下轮重试" >> "$LOG"
fi
