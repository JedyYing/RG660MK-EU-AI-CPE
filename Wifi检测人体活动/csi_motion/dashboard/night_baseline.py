"""Record V6 features for the Beijing 21:00–07:00 empty-office window."""
import fcntl
import gzip
import json
import shutil
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path('/data/ai_cpe/csi_data')
URL = 'http://192.168.1.1:8096/api/state'


def night(ts):
    local = datetime.fromtimestamp(ts, BJ)
    if 7 <= local.hour < 21:
        return None
    return (local - timedelta(hours=7)).strftime('%Y%m%d')


def flush(path, batch):
    if shutil.disk_usage(path.parent).free < 64 * 1024**2:
        raise OSError('CSI baseline paused: less than 64 MiB free')
    block = gzip.compress(b''.join(batch), compresslevel=3)
    with path.open('ab') as out:
        out.write(block)
    batch.clear()


def collect():
    key = night(time.time())
    if not key:
        return
    ROOT.mkdir(exist_ok=True, parents=True)
    with (ROOT / '.night.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        path = ROOT / ('empty_overnight_' + key + '_2100_0700.jsonl.gz')
        batch = []
        target = time.monotonic()
        while night(time.time()) == key:
            now = time.time()
            try:
                with urllib.request.urlopen(URL, timeout=2) as response:
                    record = json.load(response)
                ts = record.get('ts')
                if not ts or night(ts) != key or now - ts > 2:
                    record = dict(ts=now, state='unknown', reason='stale')
            except (OSError, ValueError) as exc:
                record = dict(ts=now, state='unknown', reason='api_error',
                              error=type(exc).__name__)
            if night(time.time()) != key:
                break
            record['poll_ts'] = round(now, 3)
            batch.append((json.dumps(record, separators=(',', ':')) + '\n').encode())
            if len(batch) >= 60:
                flush(path, batch)
            target = max(target + 1, time.monotonic())
            time.sleep(max(0, target - time.monotonic()))
        if batch:
            flush(path, batch)


if __name__ == '__main__':
    collect()
