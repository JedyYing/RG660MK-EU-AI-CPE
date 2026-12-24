#!/bin/sh
# CSI 活动感知服务控制脚本
#   ./run.sh start [iface] [frame_type] [port]
#   ./run.sh stop
#   ./run.sh status
#   ./run.sh rollback      # 关闭 CSI 采集并恢复默认
set -u
BASE=/data/ai_cpe/csi_sensing
PY=/data/hermes/venv/bin/python
PIDF=$BASE/data/daemon.pid
LOG=$BASE/data/daemon.log
IFACE=${2:-ra0}
FTYPE=${3:-34}
PORT=${4:-8098}
ALG=${5:-bk}

start() {
  mkdir -p "$BASE/data"
  if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then
    echo "already running pid=$(cat "$PIDF")"; exit 0
  fi
  cd "$BASE" || exit 1
  auto=""
  if [ "$IFACE" = ra0 ] && [ "$FTYPE" = 34 ] && [ "$ALG" = bk ] && [ "${CSI_AUTO_PEER:-1}" = 1 ]; then
    auto="--auto-peer"
  fi
  nohup "$PY" csi_daemon.py --iface "$IFACE" --port "$PORT" --frame-type "$FTYPE" --algorithm "$ALG" $auto \
      >>"$LOG" 2>&1 &
  echo $! > "$PIDF"
  sleep 2
  if kill -0 "$(cat "$PIDF")" 2>/dev/null; then
    echo "started pid=$(cat "$PIDF") iface=$IFACE frame_type=$FTYPE port=$PORT algorithm=$ALG"
    curl -s "http://127.0.0.1:$PORT/api/health" || true
    echo
  else
    echo "FAILED, log:"; tail -20 "$LOG"; exit 1
  fi
}

stop() {
  if [ -f "$PIDF" ]; then
    PID=$(cat "$PIDF")
    kill "$PID" 2>/dev/null
    sleep 1
    kill -9 "$PID" 2>/dev/null
    rm -f "$PIDF"
    echo "stopped pid=$PID"
  else
    echo "not running"
  fi
  mwctl ra0 set csi=0 2>/dev/null
  mwctl rai0 set csi=0 2>/dev/null
}

status() {
  if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then
    echo "running pid=$(cat "$PIDF")"
  else
    echo "not running"
  fi
  echo "--- csi_debug_0 ---"; cat /proc/net/wlan/csi_debug_0 2>/dev/null | head -8
  echo "--- api ---"; curl -s "http://127.0.0.1:${PORT}/api/state" 2>/dev/null | head -c 300; echo
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  rollback) stop; echo "rolled back (csi off)" ;;
  *) echo "usage: $0 {start|stop|status|rollback} [iface] [frame_type] [port] [algorithm bk|legacy]"; exit 1 ;;
esac
