#!/bin/sh
set -eu
cd /data/ai_cpe
d=bulb-update-1230
driver=services/smarthome/drivers/matter_driver.py
test ! -e "$d/before.tar"
test ! -e tools/bulb-target.conf
python3 - "$d/bulb-target.conf" <<'CHECK'
import ipaddress, re, sys
from pathlib import Path
mac, v4, v6 = Path(sys.argv[1]).read_text().split()
if not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", mac):
    sys.exit("Invalid MAC")
ipaddress.IPv4Address(v4)
ipaddress.IPv6Address(v6)
CHECK
test ! -e /etc/init.d/bulb-watch
test ! -e tools/bulb_watch.py
test "$(sha256sum "$driver" | cut -d' ' -f1)" = ed75cd89afcc13db08e6322e9d57a9e43826bc1e2aded1e6ea811b0b8c5d3fcb
test "$(sha256sum tools/bulb_watch.sh | cut -d' ' -f1)" = dc1155286a855ef9141f33b3b617b347abba0c6ee341a2520ddcb01b5b0817c6
tar cf "$d/before.tar" tools/bulb_watch.sh "$driver"
chmod 755 "$d/bulb_watch.sh" "$d/bulb-watch"
cp "$d/bulb-watch" /etc/init.d/bulb-watch
cp "$d/bulb_watch.py" "$d/bulb-target.conf" tools/
cp "$d/bulb_watch.sh" tools/bulb_watch.sh.new
mv tools/bulb_watch.sh.new tools/bulb_watch.sh
/etc/init.d/bulb-watch enable
/etc/init.d/bulb-watch start
sleep 4
cat /tmp/bulb_health.json
cp "$d/matter_driver.py" "$driver.new"
mv "$driver.new" "$driver"
/etc/init.d/smarthome-agent restart
