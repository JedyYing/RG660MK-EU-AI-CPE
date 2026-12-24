"""Local, bounded CSI trace stream. No access to procfs or radio controls."""
import argparse
import json
import os
import queue
import socket
import stat
import sys
import threading
import time
from pathlib import Path

LIMIT = 64 * 1024 * 1024
MAX_SECONDS = 600


def duration_request(seconds):
    if not 1 <= seconds <= MAX_SECONDS:
        raise ValueError(f'duration must be 1..{MAX_SECONDS} seconds')
    # Preserve the original 1-byte request for existing clients.
    if seconds <= 150:
        return bytes([seconds])
    return b'\xff' + seconds.to_bytes(2, 'big')


def read_duration(conn):
    data = conn.recv(1)
    if data == b'\xff':
        data = b''
        while len(data) < 2:
            part = conn.recv(2 - len(data))
            if not part:
                raise ValueError('incomplete duration')
            data += part
    return int.from_bytes(data, 'big')


def line(data):
    return (json.dumps(data, separators=(',', ':'), allow_nan=False) + '\n').encode()


class Tap:
    def __init__(self, directory, limit=LIMIT):
        directory = Path(directory)
        directory.mkdir(mode=0o700, exist_ok=True)
        st = directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PermissionError('CSI trace directory must be private (0700)')
        self.path = directory / ('trace-%d.sock' % os.getpid())
        self.limit = limit
        self.active = None
        self.stop = threading.Event()
        self.server = socket.socket(socket.AF_UNIX)
        try:
            self.server.bind(str(self.path))
            self.server.listen(1)
            self.server.settimeout(.25)
        except Exception:
            self.server.close()
            raise
        self.worker = threading.Thread(target=self.serve, daemon=True)
        self.worker.start()

    def push(self, frame, accepted, frame_type, rearm):
        session = self.active
        if session is None:
            return
        session['seen'] += 1
        try:
            session['q'].put_nowait((session['seen'], frame, accepted, frame_type, rearm))
        except queue.Full:
            session['dropped'] += 1

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            with conn:
                try:
                    conn.settimeout(2)
                    seconds = read_duration(conn)
                    if 1 <= seconds <= MAX_SECONDS:
                        self.record(conn, seconds)
                except (OSError, ValueError, TypeError) as exc:
                    print('CSI trace:', exc, file=sys.stderr)
                finally:
                    self.active = None

    def record(self, conn, seconds):
        session = dict(q=queue.Queue(256), seen=0, dropped=0)
        start = time.monotonic_ns()
        deadline = start + seconds * 10**9
        conn.sendall(line(dict(kind='start', version=1, seconds=seconds,
                               host_ts=time.time(), start_ns=start)))
        self.active = session
        written = size = 0
        reason = 'complete'
        while True:
            left = (deadline - time.monotonic_ns()) / 1e9
            if self.stop.is_set():
                reason = 'stopped'
                break
            if left <= 0:
                self.active = None
            try:
                seq, frame, accepted, ft, rearm = session['q'].get(timeout=max(0, min(.2, left)))
            except queue.Empty:
                if left <= 0:
                    break
                continue
            row = line(dict(frame, kind='frame', trace_seq=seq, accepted=accepted,
                            requested_type=ft, rearm_count=rearm))
            if size + len(row) > self.limit:
                reason = 'limit'
                break
            conn.sendall(row)
            size += len(row)
            written += 1
        self.active = None
        conn.sendall(line(dict(kind='end', reason=reason, frames=written,
                               dropped=session['dropped'], seen=session['seen'])))

    def close(self):
        self.stop.set()
        self.worker.join(3)
        self.server.close()
        self.path.unlink(missing_ok=True)


def collect(path, seconds, out):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(seconds + 6)
        client.connect(str(path))
        client.sendall(duration_request(seconds))
        with client.makefile('rb') as stream:
            for raw in stream:
                out.write(raw)
                if raw.startswith(b'{"kind":"end"'):
                    end = json.loads(raw)
                    return end['reason'] == 'complete' and end['frames'] > 0 and not end['dropped']
    raise IOError('incomplete CSI trace')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('socket')
    parser.add_argument('seconds', type=int)
    args = parser.parse_args()
    if not 1 <= args.seconds <= MAX_SECONDS:
        parser.error(f'duration must be 1..{MAX_SECONDS} seconds')
    sys.exit(0 if collect(args.socket, args.seconds, sys.stdout.buffer) else 2)
