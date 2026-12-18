#!/bin/sh
# RG660MK camview(8090 摄像头预览)看门狗  v2
#
# 历史教训（2026-12-18）：
#   旧版三个缺陷导致故障未被自愈：
#     1) 用 /etc/init.d/camview 重启，但该文件不存在 → restart 永远失败
#     2) 用 /snapshot 探活，但 camview 的 /snapshot 需 Bearer 鉴权
#        无鉴权返回 38 字节 401，判定逻辑混乱
#     3) 只判断"有没有响应"，不判断"帧是否有变化"
#        camview 卡死时会一直吐同一帧，看起来完全正常 → watchdog 永不触发
#
# v2 做法：
#   - 直接抓 /stream 连续两段，比对 JPEG 内容是否变化（真正的活体检测）
#   - 鉴权用 Bearer + /data/ai_cpe/secrets/ops_token
#   - 重启不用 init.d，直接 kill + setsid 拉起
#   - 重启后复检，失败则记录待人工处理
#
# cron: */5 * * * * /data/camview/camview_watchdog.sh >/dev/null 2>&1
# 完全可逆：删本脚本 + 删 cron 条目即还原。

PROG=/data/camview/camview
PORT=8090
LOG=/data/camview/watchdog.log
TOKEN_FILE=/data/ai_cpe/secrets/ops_token
WORK=/tmp/camview_wd

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "$(ts) $1" >> "$LOG"; }

mkdir -p "$WORK"

TOKEN=$(cat "$TOKEN_FILE" 2>/dev/null | tr -d '\r\n')

# ---- 抓一小段流，返回其中 JPEG 的 md5 列表 ----
probe_md5() {
    rm -f "$WORK/probe.raw"
    curl -s -m 4 \
         -H "Authorization: Bearer $TOKEN" \
         "http://127.0.0.1:${PORT}/stream" \
         -o "$WORK/probe.raw" 2>/dev/null
    /usr/bin/python3 - "$WORK/probe.raw" <<'PY' 2>/dev/null
import sys, hashlib
try:
    d = open(sys.argv[1], "rb").read()
except Exception:
    print(""); sys.exit(0)
imgs, i = [], 0
while True:
    s = d.find(b"\xff\xd8", i)
    if s < 0: break
    e = d.find(b"\xff\xd9", s)
    if e < 0: break
    imgs.append(d[s:e+2]); i = e + 2
for im in imgs[:12]:
    print(hashlib.md5(im).hexdigest())
PY
}

PID=$(pgrep -f "$PROG" | head -1)
NEED=0
REASON=""

if [ -z "$PID" ]; then
    NEED=1; REASON="进程不存在"
elif ls -l /proc/$PID/fd 2>/dev/null | grep -qi 'usb.*(deleted)'; then
    NEED=1; REASON="USB句柄失效(deleted)"
else
    # 连续两轮抓流，判断帧是否在变化
    M1=$(probe_md5)
    N1=$(printf '%s\n' "$M1" | grep -c . )
    sleep 1
    M2=$(probe_md5)
    N2=$(printf '%s\n' "$M2" | grep -c . )

    if [ "${N1:-0}" -lt 2 ] || [ "${N2:-0}" -lt 2 ]; then
        NEED=1; REASON="出帧不足(${N1:-0}/${N2:-0} 帧)"
    else
        # 合并两轮所有 md5，若去重后只剩 1 个 → 画面冻结
        UNIQ=$(printf '%s\n%s\n' "$M1" "$M2" | grep . | sort -u | wc -l | tr -d ' ')
        if [ "${UNIQ:-0}" -le 1 ]; then
            NEED=1; REASON="画面冻结(连续${N1}+${N2}帧内容完全相同)"
        fi
    fi
fi

if [ "$NEED" = "1" ]; then
    log "异常:${REASON} → 重启 camview"
    [ -n "$PID" ] && kill "$PID" 2>/dev/null
    sleep 2
    pgrep -f "$PROG" >/dev/null 2>&1 && kill -9 $(pgrep -f "$PROG") 2>/dev/null
    sleep 1

    cd /data/camview || exit 1
    setsid ./camview --port "$PORT" >/tmp/camview.log 2>&1 < /dev/null &
    sleep 6

    NPID=$(pgrep -f "$PROG" | head -1)
    if [ -n "$NPID" ]; then
        # 复检：重启后帧必须真的在变
        R1=$(probe_md5); sleep 1; R2=$(probe_md5)
        RU=$(printf '%s\n%s\n' "$R1" "$R2" | grep . | sort -u | wc -l | tr -d ' ')
        if [ "${RU:-0}" -ge 2 ]; then
            log "已重启恢复,新PID=${NPID},帧变化数=${RU}"
        else
            log "重启后画面仍冻结(唯一帧数=${RU}),需人工排查(USB供电/摄像头)"
        fi
    else
        log "重启失败,进程未拉起,需人工排查"
    fi
fi

# 日志滚动:超过 200 行只保留最近 100 行
if [ -f "$LOG" ]; then
    LINES=$(wc -l < "$LOG" 2>/dev/null | tr -d ' ')
    if [ "${LINES:-0}" -gt 200 ]; then
        tail -100 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
    fi
fi

rm -rf "$WORK" 2>/dev/null
