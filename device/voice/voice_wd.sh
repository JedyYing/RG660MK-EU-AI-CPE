#!/bin/sh
# 语音服务看护：进程死了或状态卡住超过 60 秒就重启
LOG=/tmp/voice_wd.log
STATE=/data/ai_cpe/voice_state.json

while true; do
  PID=$(ps w | grep "[v]oice_assistant.py" | awk '{print $1}' | head -1)
  if [ -z "$PID" ]; then
    echo "[$(date '+%F %T')] 进程死亡，重启" >> "$LOG"
    cd /data/ai_cpe && nohup /data/hermes/venv/bin/python voice_assistant.py >> /tmp/voice.log 2>&1 &
    sleep 20
    continue
  fi

  if [ -f "$STATE" ]; then
    TS=$(sed -n 's/.*"ts": \([0-9]*\)\..*/\1/p' "$STATE" 2>/dev/null | head -1)
    NOW=$(date +%s)
    if [ -n "$TS" ]; then
      AGE=$((NOW - TS))
      if [ "$AGE" -gt 90 ]; then
        echo "[$(date '+%F %T')] 状态卡住 ${AGE}s，重启 PID=$PID" >> "$LOG"
        kill -9 "$PID" 2>/dev/null
        sleep 3
        cd /data/ai_cpe && nohup /data/hermes/venv/bin/python voice_assistant.py >> /tmp/voice.log 2>&1 &
        sleep 20
        continue
      fi
    fi
  fi

  sleep 30
done
