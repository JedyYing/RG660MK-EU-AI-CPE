"""Bounded RG660MK test. Uses the device's csilib parser and mwctl."""
import argparse
import sys
import ipaddress
import json
import subprocess
import time
from pathlib import Path

from csilib import CSICapture, mwctl


def capture(seconds, peer, output, refresh, callback=None):
    if not 1 <= seconds <= 150:
        raise ValueError("duration outside 1..150 s")
    if "DISABLE" not in Path("/proc/net/wlan/csi_debug_0").read_text():
        raise RuntimeError("CSI already active")
    mac = next(line.split()[3] for line in Path("/proc/net/arp").read_text().splitlines()
               if line.split()[0] == str(peer))
    stations = subprocess.check_output(["iw", "dev", "ra0", "station", "dump"], text=True)
    if "Station " + mac + " " not in stations:
        raise ValueError("peer is not associated on ra0")
    c = CSICapture(iface="ra0", rearm_interval=0)
    with open(output, "x") as dst, open(output + ".ping", "x") as log:
        with subprocess.Popen(["ping", "-i", "0.02", "-s", "1200", "-w", str(seconds),
                               str(peer)], stdout=log, stderr=log) as ping:
            try:
                ok, msg = c.setup()
                if not ok or "frame_type(34) rc=0" not in msg:
                    raise RuntimeError(msg)
                start = time.monotonic_ns()
                print("start", time.time(), mac, flush=True, file=sys.stderr)
                epoch = 0
                while True:
                    elapsed = (time.monotonic_ns() - start) / 1e9
                    if elapsed >= seconds:
                        break
                    if refresh and int(elapsed * 5) > epoch:
                        epoch = int(elapsed * 5)
                        rc, msg = mwctl("ra0", "csi=1")
                        if rc:
                            raise RuntimeError(msg)
                    frames = c.read_frames()
                    if c.last_error:
                        raise RuntimeError(c.last_error)
                    for f in frames:
                        if f.get("tx_mac") != mac:
                            continue
                        f["t_rel"] = (f["rx_ts_ns"] - start) / 1e9
                        f["epoch"] = epoch
                        for key in ("i", "q"):
                            f.pop(key, None)
                        if "amp" in f:
                            f["amp"] = [round(x, 3) for x in f["amp"]]
                        dst.write(json.dumps(f, separators=(",", ":")) + "\n")
                        if callback:
                            callback(f["t_rel"], f)
                    if callback:
                        callback((time.monotonic_ns() - start) / 1e9, None)
                    if not frames:
                        time.sleep(.002)
            finally:
                c.teardown()
                if ping.poll() is None:
                    ping.terminate()
    print("end", time.time(), c.frames, flush=True, file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("peer", type=ipaddress.IPv4Address)
    parser.add_argument("output")
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    capture(args.seconds, args.peer, args.output, args.refresh)
