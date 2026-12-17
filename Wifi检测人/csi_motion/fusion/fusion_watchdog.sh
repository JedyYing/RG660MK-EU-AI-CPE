#!/bin/sh
# CSI + 摄像头融合服务看护（2026-12-17 修正 ash 兼容性）
# 修正点：板子 busybox 无 flock、无 pkill —— 改用 mkdir 原子锁 + /proc 精确匹配
PIDF=/tmp/fusion.pid
LOCKDIR=/tmp/fusion.lock.d
LOG=/data/ai_cpe/logs/fusion_service.log
SCRIPT=/data/ai_cpe/csi_vision_fusion.py
PY=/usr/bin/python3

mkdir -p /data/ai_cpe/logs

# 进程是否在跑（PID 文件 + kill -0）
is_running() {
  [ -f "$PIDF" ] || return 1
  pid=$(cat "$PIDF" 2>/dev/null)
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  return 0
}

# 用 /proc 数真实 python 实例数
count_py() {
  n=0
  for d in /proc/[0-9]*; do
    [ -r "$d/cmdline" ] || continue
    c=$(tr '\0' ' ' < "$d/cmdline" 2>/dev/null)
    case "$c" in
      /usr/bin/python3\ /data/ai_cpe/csi_vision_fusion.py*) n=$((n+1)) ;;
    esac
  done
  echo "$n"
}

kill_all() {
  for d in /proc/[0-9]*; do
    [ -r "$d/cmdline" ] || continue
    c=$(tr '\0' ' ' < "$d/cmdline" 2>/dev/null)
    case "$c" in
      /usr/bin/python3\ /data/ai_cpe/csi_vision_fusion.py*) kill -9 "${d#/proc/}" 2>/dev/null ;;
    esac
  done
}

start() {
  if is_running; then
    echo "already running pid=$(cat "$PIDF")"
    return 0
  fi
  if netstat -tln 2>/dev/null | grep -q ":8097 "; then
    echo "port 8097 busy, waiting"
    sleep 3
  fi
  cd /data/ai_cpe || exit 1
  nohup "$PY" "$SCRIPT" >> "$LOG" 2>&1 &
  echo $! > "$PIDF"
  echo "$(date '+%F %T') started pid=$(cat $PIDF)" >> "$LOG"
  echo "started pid=$(cat $PIDF)"
}

stop() {
  [ -f "$PIDF" ] && kill -9 "$(cat "$PIDF")" 2>/dev/null
  kill_all
  rm -f "$PIDF"
  echo "$(date '+%F %T') stopped" >> "$LOG"
  echo "stopped"
}

status() {
  n=$(count_py)
  if is_running; then
    echo "running pid=$(cat "$PIDF") python_instances=$n"
  elif [ "$n" -gt 0 ]; then
    echo "running (no pidfile) python_instances=$n"
  else
    echo "stopped"
  fi
}

# 互斥：用 mkdir 原子性（busybox 支持）
ensure() {
  if ! mkdir "$LOCKDIR" 2>/dev/null; then
    # 锁已存在，超时 120s 视为死锁并清理
    age=$(( $(date +%s) - $(date -r "$LOCKDIR" +%s 2>/dev/null || echo 0) ))
    [ "$age" -gt 120 ] && rmdir "$LOCKDIR" 2>/dev/null
    exit 0
  fi
  trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

  n=$(count_py)
  if [ "$n" -eq 0 ]; then
    start
  elif [ "$n" -gt 1 ]; then
    echo "$(date '+%F %T') found $n instances, cleaning" >> "$LOG"
    stop
    sleep 2
    start
  fi
  rmdir "$LOCKDIR" 2>/dev/null
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  restart) stop; sleep 2; start ;;
  status) status ;;
  ensure) ensure ;;
  *) echo "usage: $0 {start|stop|restart|status|ensure}"; exit 1 ;;
esac
