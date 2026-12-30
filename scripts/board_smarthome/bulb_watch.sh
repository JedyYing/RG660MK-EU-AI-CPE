#!/bin/sh
# cron 仍作后备。常驻巡检持锁时不启动第二个解释器。
exec 9>/var/run/bulb-watch.lock
flock -n 9 || exit 0
exec /usr/bin/python3 -S /data/ai_cpe/tools/bulb_watch.py "$@"
