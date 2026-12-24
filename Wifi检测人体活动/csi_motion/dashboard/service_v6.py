"""Single-reader RG660MK service. No raw CSI is persisted."""
import collections
import ipaddress
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from walking_v6 import MultiRx, CHAINS, NS

BASE = Path(__file__).resolve().parent
LIMITS = {int(k):v for k,v in json.loads((BASE/'v6_thresholds.json').read_text()).items()}
BIND = '192.168.1.1'
PORT = 8096


def busy():
    for path in Path('/proc').glob('[0-9]*'):
        if path.name == str(os.getpid()):
            continue
        try:
            argv = (path/'cmdline').read_bytes().split(b'\0')
            if any(arg.split(b'/')[-1] in (b'csi_record.py', b'csi_daemon.py') for arg in argv):
                return True
            for fd in (path/'fd').iterdir():
                try:
                    if os.readlink(fd).endswith('/net/wlan/csi_data_0'):
                        return True
                except OSError:
                    pass
        except OSError:
            pass
    return False


def address(peer):
    info = subprocess.check_output(['iw','dev','ra0','station','dump'],text=True,timeout=3)
    if not any(line.lower().startswith('station '+peer+' ') for line in info.splitlines()):
        return None
    for file,mi,ii in [('/proc/net/arp',3,0),('/tmp/dhcp.leases',1,2)]:
        if not Path(file).exists():
            continue
        for line in Path(file).read_text().splitlines():
            s = line.split()
            if len(s)<=max(mi,ii) or s[mi].lower()!=peer:
                continue
            if mi==3 and (s[2]!='0x2' or s[-1]!='br-lan'):
                continue
            addr = ipaddress.IPv4Address(s[ii])
            if addr in ipaddress.IPv4Network('192.168.1.0/24') and 1<int(s[ii].split('.')[-1])<255:
                return str(addr)
    return None


class Monitor:
    def __init__(self, peer):
        self.det = MultiRx(peer,LIMITS)
        self.lock = threading.Lock()
        self.history = collections.deque(maxlen=600)
        self.count = collections.Counter()
        self.total = 0
        self.reason = 'starting'
        self.result = {}
        self.updated = 0

    def push(self,f):
        if (f.get('tx_mac')!=self.det.peer or f.get('rx_path') not in CHAINS
                or f.get('frame_mode')!='HE-SU' or f.get('bw')!=20 or f.get('iface')!='ra0'):
            return
        with self.lock:
            self.det.push(f)
            self.count[f['rx_path']] += 1
            self.total += 1

    def tick(self):
        with self.lock:
            t = time.monotonic_ns()
            r = self.det.step(t)
            if self.reason:
                r = dict(state='unknown',valid=0,votes=[],rx={})
            r.update(ts=round(time.time(),3),frames=self.total,
                     per_rx=[self.count[k] for k in CHAINS],version=6,
                     reason=self.reason or ('coverage' if r['state']=='unknown' else None))
            self.count.clear()
            self.history.append((r['ts'],r['state']))
            self.result,self.updated = r,t

    def get(self, history=False):
        with self.lock:
            r = dict(self.result)
            if self.reason or time.monotonic_ns()-self.updated>2*NS:
                r.update(state='unknown',reason=self.reason or 'stale',votes=[],valid=0,rx={})
            if history:
                r['history'] = list(self.history)
            return r


def reader(m, cap, stop):
    while not stop.is_set():
        try:
            frames = cap.read_frames()
            for f in frames:
                m.push(f)
            if not frames:
                stop.wait(.005)
        except Exception as exc:
            print('reader:',exc,flush=True)
            stop.wait(.5)


def handler(m):
    class API(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_GET(self):
            route = self.path.split('?')[0]
            kind = 'application/json'
            if route in ('/','/presence'):
                payload = (BASE/'presence_v6.html').read_bytes()
                kind = 'text/html'
            elif route in ('/api/state','/api/health','/api/history'):
                data = m.get(route=='/api/history')
                payload = json.dumps(data,allow_nan=False).encode()
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Type',kind+'; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
    return API


def main():
    from csilib import CSICapture
    peer = sys.argv[1].lower()
    m = Monitor(peer)
    srv = ThreadingHTTPServer((BIND,PORT),handler(m))
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    stop = threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,lambda *_:stop.set())
    def clock():
        while not stop.wait(1):
            m.tick()
    threading.Thread(target=clock,daemon=True).start()
    cap = ping = None
    try:
        while not stop.is_set():
            try:
                ip = address(peer)
                occupied = busy()
            except (OSError, ValueError,subprocess.SubprocessError):
                ip,occupied = None,False
            if occupied or not ip:
                m.reason = 'busy' if occupied else 'peer_offline'
                if cap:
                    break
                stop.wait(3)
                continue
            if not cap:
                cap = CSICapture(iface='ra0',frame_type=34,fix_chain=0)
                ok,msg = cap.setup()
                print('capture:',msg,flush=True)
                if not ok:
                    raise RuntimeError(msg)
                threading.Thread(target=reader,args=(m,cap,stop),daemon=True).start()
            m.reason = None
            if not ping or ping.poll() is not None:
                ping = subprocess.Popen(['ping','-q','-i','0.1','-s','160','-w','6',ip],
                                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            stop.wait(1)
    finally:
        stop.set()
        if ping and ping.poll() is None:
            ping.terminate()
        if cap and not busy():
            cap.teardown()
        srv.shutdown()
        srv.server_close()


if __name__=='__main__':
    main()
