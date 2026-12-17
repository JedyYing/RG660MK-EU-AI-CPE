"""Bounded proc validation for the candidate mt_wifi driver. No userspace rearm."""
import argparse
import collections
import ipaddress
import json
import os
import struct
import subprocess
import time
from pathlib import Path


def get_stamp(raw):
    if raw[:4] != bytes.fromhex("aabbccdd") or len(raw) < 6:
        raise ValueError("invalid header")
    end = 6 + int.from_bytes(raw[4:6], "little")
    if len(raw) != end:
        raise ValueError("unexpected record length")
    pos = 6
    stamp = None
    while pos < end:
        if end - pos < 3:
            raise ValueError("short TLV")
        tag, length = struct.unpack_from("<BH", raw, pos)
        pos += 3
        if pos + length > end:
            raise ValueError("short value")
        if tag == 0xe1:
            if length != 8 or stamp is not None:
                raise ValueError("invalid timestamp")
            stamp, = struct.unpack_from("<Q", raw, pos)
        pos += length
    return stamp


def main():
    from csilib import parse_frame, mwctl
    p = argparse.ArgumentParser()
    p.add_argument("ip", type=ipaddress.IPv4Address)
    p.add_argument("mac")
    p.add_argument("--recover", action="store_true")
    p.add_argument("--seconds", type=int, default=30, choices=range(5, 121))
    args = p.parse_args()
    dbg = Path("/proc/net/wlan/csi_debug_0")
    if "DISABLE" not in dbg.read_text():
        raise SystemExit("busy")
    if "Station " + args.mac.lower() + " " not in subprocess.check_output(
            ["iw", "dev", "ra0", "station", "dump"], text=True):
        raise SystemExit("peer offline")
    bins = collections.Counter()
    counts = collections.Counter()
    last = 0
    fd = None
    try:
        for val in ("2-3-0-34", "1-1-16-200" if args.recover else "1-1-16-0"):
            rc, msg = mwctl("ra0", "csi="+val)
            if rc:
                raise RuntimeError(msg)
        if "csi_v3:" not in dbg.read_text():
            raise RuntimeError("candidate module not active")
        fd = os.open("/proc/net/wlan/csi_data_0", os.O_RDONLY | os.O_NONBLOCK)
        with subprocess.Popen(["ping","-q","-s","1200","-i","0.02","-w",str(args.seconds),
                               str(args.ip)]) as ping:
            try:
                start = time.monotonic()
                while time.monotonic() - start < args.seconds:
                    try:
                        data = os.read(fd, 8192)
                    except BlockingIOError:
                        data = b""
                    if not data:
                        time.sleep(.002)
                        continue
                    t = time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)
                    frame = parse_frame(data)
                    if not frame or frame.get("tx_mac") != args.mac.lower():
                        continue
                    ns = get_stamp(data)
                    bins[int(time.monotonic()-start)] += 1
                    counts["records"] += 1
                    if not frame.get("fw_ts_us"):
                        counts["zero_fw"] += 1
                    if not ns or ns < last or ns > t:
                        counts["invalid_kernel_time"] += 1
                    else:
                        last = ns
                        counts["max_queue_to_read_ns"] = max(counts["max_queue_to_read_ns"], t-ns)
            finally:
                if ping.poll() is None:
                    ping.terminate()
        print(dbg.read_text())
        print(json.dumps(dict(counts=counts, seconds=bins)))
        if counts["invalid_kernel_time"] or any(not bins[i] for i in range(args.seconds)):
            raise SystemExit("gaps or invalid clock")
    finally:
        if fd is not None:
            os.close(fd)
        mwctl("ra0", "csi=0")


if __name__ == "__main__":
    main()
