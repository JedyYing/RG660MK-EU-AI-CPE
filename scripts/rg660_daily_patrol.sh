#!/bin/bash
# RG660MK 每日巡检：07:00 起对 http://127.0.0.1:18099/ 连打 10 次，失败自动修复。
# 由 systemd timer rg660-daily-patrol.timer 触发（不依赖用户是否登录 shell）。
# 设计要点：
#   - 18099 是本机 user service（rg660-demo-18099.service），不是板子服务
#   - 板子 8099 需要 X-Demo-Token；代理自动注入，所以只验本机 18099
#   - 修复顺序：重启代理 → 等板子 22/8099 可达 → 刷新直连网卡 IP → SSH 重启板侧服务
#   - 全部动作写 journal（journalctl --user -u rg660-daily-patrol）和日志文件
set -u
LISTEN_URL="http://127.0.0.1:18099/"
N=${PATROL_N:-10}
BOARD_IP="${BOARD_IP:-192.168.1.1}"
LAN_IF="${LAN_IF:-enx00e04c557598}"
LOGDIR="$HOME/rg660_diag/patrol"
LOG="$LOGDIR/patrol_$(date +%Y%m).log"
mkdir -p "$LOGDIR"

say() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }

# 只探 HTTP，不打印 token
probe() {
  curl -s -m 10 -o /dev/null -w '%{http_code}' "$LISTEN_URL" 2>/dev/null
}

wait_http() { # $1=期望秒数
  local deadline=$(( $(date +%s) + ${1:-30} )) code
  while [ "$(date +%s)" -lt "$deadline" ]; do
    code=$(probe)
    [ "$code" = "200" ] && return 0
    sleep 2
  done
  return 1
}

board_ok() {
  timeout 5 bash -c "echo > /dev/tcp/$BOARD_IP/8099" 2>/dev/null
}

fix_sequence() {
  say "FIX 1/4 重启本机 18099 代理"
  systemctl --user restart rg660-demo-18099.service >>"$LOG" 2>&1
  wait_http 30 && { say "FIX 1/4 OK 代理已恢复"; return 0; }
  say "FIX 1/4 失败，继续下一层"

  say "FIX 2/5 检查 Hermes gateway 是否在跑（cron 全靠它调度）"
  ssh -o BatchMode=yes -o ConnectTimeout=8 "$BOARD_IP" \
    'pgrep -f "hermes gateway run" >/dev/null || { export HOME=/data/hermes; nohup /data/hermes/venv/bin/hermes gateway run >>/data/hermes/.hermes/logs/gateway-console.log 2>&1 & }' \
    >>"$LOG" 2>&1 || say "FIX 2/5 SSH 不通，跳过"

  say "FIX 2/4 检查板子 8099 端口 $BOARD_IP:8099"
  local i
  for i in 1 2 3 4 5 6; do
    board_ok && break
    sleep 5
  done
  if ! board_ok; then
    say "FIX 2/4 板子 8099 不可达，尝试刷新直连网卡"
    sudo -n ip addr flush dev "$LAN_IF" >/dev/null 2>&1
    sudo -n dhclient -1 -v "$LAN_IF" >>"$LOG" 2>&1 || say "FIX 2/4 dhclient 失败（无 sudo 免密，跳过）"
    sleep 5
  fi
  board_ok && say "FIX 2/4 OK 板子 8099 可达" || say "FIX 2/4 板子 8099 仍不可达"

  wait_http 20 && { say "FIX 3/4 OK 链路已恢复"; return 0; }

  say "FIX 3/4 SSH 到板子，尝试重起板侧 8099 服务"
  if ssh -o BatchMode=yes -o ConnectTimeout=8 "$BOARD_IP" \
       'curl -s -m 5 -o /dev/null -w "%{http_code}" http://127.0.0.1:8099/ | grep -qE "200|401"' 2>>"$LOG"; then
    say "FIX 3/4 板子 8099 本地正常，问题在本机转发层"
  else
    ssh -o BatchMode=yes -o ConnectTimeout=8 "$BOARD_IP" \
      'for s in /data/ai_cpe/aicpe_local_demo.py; do pkill -f "$s" 2>/dev/null; done
       ls /data/ai_cpe/*.sh 2>/dev/null | grep -i demo | head -1' >>"$LOG" 2>&1 || say "FIX 3/4 SSH 失败"
  fi

  wait_http 30 && { say "FIX 4/4 OK 已恢复"; return 0; }
  return 1
}

say "===== 巡检开始：$LISTEN_URL x$N ====="
fails=0
declare -a rounds
for r in $(seq 1 "$N"); do
  t0=$(date +%s%N)
  code=$(probe)
  ms=$(( ($(date +%s%N) - t0) / 1000000 ))
  rounds+=("$r:$code:${ms}ms")
  if [ "$code" != "200" ]; then
    fails=$((fails + 1))
    say "第 $r/$N 次失败 http=$code ${ms}ms → 触发修复"
    if fix_sequence; then
      code=$(probe)
      say "第 $r/$N 次修复后复测 http=$code"
      [ "$code" = "200" ] && { fails=$((fails - 1)); rounds+=("R$r:FIXED"); }
    fi
  else
    say "第 $r/$N 次 OK http=200 ${ms}ms"
  fi
  sleep 1
done

say "===== 巡检结束：失败 ${fails}/${N} ====="
say "明细：${rounds[*]}"

# 板子盘/内存顺带看一眼（只读，不做全量 /proc 扫描）
ssh -o BatchMode=yes -o ConnectTimeout=8 "$BOARD_IP" \
  'df -h /data / 2>/dev/null | tail -n +2; free -m | sed -n 2p; uptime' >>"$LOG" 2>&1 || say "板子状态采集失败"

# ---- 巡检覆盖率校验：确认板子 Hermes 每日全量巡检今天真的跑过 ----
TODAY_MD="/data/hermes/home/Desktop/每日巡检/巡检报告_$(date +%F).md"
if ssh -o BatchMode=yes -o ConnectTimeout=8 "$BOARD_IP" "test -f '$TODAY_MD'" 2>/dev/null; then
  say "OK 板子每日全量巡检报告已生成：$TODAY_MD"
else
  say "WARN 板子每日全量巡检(0 7 * * *)未生成今日报告 —— 多半是 gateway 在 07:00 前后重启把它吞了"
  say "     补救：ssh 板子执行 export HOME=/data/hermes; venv/bin/python .hermes/scripts/daily_inspect.py"
fi

[ "$fails" -eq 0 ] && exit 0
exit 1
