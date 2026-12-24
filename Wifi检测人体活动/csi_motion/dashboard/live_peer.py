"""RG660MK demonstration link selection. Only probe the two lab peers."""
import ipaddress
import os
import re
import subprocess
import time
from pathlib import Path

from csilib import mwctl

PHONE = '92:77:ac:52:6a:d0'
BULB = 'd8:fc:92:b8:b1:41'


def fixed_phone():
    mac = os.getenv('CSI_FIXED_PHONE','').lower()
    if mac and not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',mac):
        raise ValueError('Invalid CSI_FIXED_PHONE')
    return mac


def links(stations, leases, arp):
    associated = {l.split()[1].lower() for l in stations.splitlines() if l.startswith('Station ')}
    addresses = {}
    for line in leases.splitlines():
        words = line.split()
        if len(words) >= 4:
            addresses[words[1].lower()] = words[2]
    for line in arp.splitlines():
        words = line.split()
        if len(words) >= 6 and words[2] == '0x2' and words[5] == 'br-lan':
            addresses[words[3].lower()] = words[0]
    fixed = fixed_phone()
    peers = ((fixed,34),) if fixed else ((PHONE,34),(BULB,2))
    return [(mac, str(ipaddress.IPv4Address(addresses[mac])), frame_type)
            for mac, frame_type in peers
            if mac in associated and mac in addresses]


def candidates():
    stations = subprocess.check_output(['iw', 'dev', 'ra0', 'station', 'dump'],
                                       text=True, timeout=3)
    leases = Path('/tmp/dhcp.leases')
    return links(stations, leases.read_text() if leases.exists() else '',
                 Path('/proc/net/arp').read_text())


def manage(app):
    # The proc read can block before the first matching PPDU. Keep the
    # traffic generator and recovery timer independent of the reader.
    cap = app.cap
    stop = cap._stop
    ping = current = None
    deadline = retry = refresh = 0
    blocked = {}
    options = []
    try:
        while not stop.wait(.15):
            now = time.monotonic()
            if now >= refresh:
                try:
                    options = candidates()
                except (OSError, ValueError, subprocess.SubprocessError):
                    options = []
                refresh = now + 3
            if current and now >= deadline and now-app.valid_at > 6:
                blocked[current] = now + 30
            target = next((x for x in options if blocked.get(x,0) <= now), None)
            if current != target:
                if ping is not None and ping.poll() is None:
                    ping.terminate()
                    ping.wait(timeout=2)
                ping = None
                app.switch_peer(None)
                current = None
                if target is None:
                    mwctl(cap.iface, 'csi=0')
                    continue
                mac, ip, ft = target
                cap.frame_type = ft
                ok, msg = cap.setup()
                if not ok or f'frame_type({ft}) rc=0' not in msg:
                    cap.last_error = msg
                    blocked[target] = now + 30
                    continue
                cap.last_error = ''
                app.switch_peer(target)
                current = target
                deadline, retry = now + 8, now + 1
            if current is None:
                continue
            if ping is None or ping.poll() is not None:
                # A bounded subprocess prevents orphan traffic after daemon exit.
                ping = subprocess.Popen(['ping','-q','-i','0.2','-s','160','-w','6',current[1]],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if now >= retry and now - app.valid_at > .75:
                app.rearm_count += 1
                rc, msg = mwctl(cap.iface, 'csi=1')
                if rc:
                    cap.last_error = msg
                retry = now + .8
    finally:
        if ping is not None and ping.poll() is None:
            ping.terminate()
            ping.wait(timeout=2)
        app.switch_peer(None)
        cap.teardown()
