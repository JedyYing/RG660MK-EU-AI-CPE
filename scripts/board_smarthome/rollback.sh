#!/bin/sh
set -eu
cd /data/ai_cpe
test -f bulb-update-1230/before.tar
/etc/init.d/bulb-watch stop
/etc/init.d/bulb-watch disable
mv /etc/init.d/bulb-watch /etc/bulb-watch.disabled
mv tools/bulb_watch.py bulb-update-1230/disabled.py
mv tools/bulb-target.conf bulb-update-1230/disabled-target.conf
tar xf bulb-update-1230/before.tar
/etc/init.d/smarthome-agent restart
