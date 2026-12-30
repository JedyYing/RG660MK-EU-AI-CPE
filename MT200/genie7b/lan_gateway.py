"""MT200 Genie QnnHtp primary, Ollama CPU fallback.
对外契约不变（CPE 侧 llm_gateway 只发四个字段）：
  GET  /health
  POST /v1/chat/completions  {model, messages, stream:false, max_tokens}
  model ∈ {q3.gguf, deepseek-7b-npu}；单并发；body ≤ 8192B；消息 ≤6 条、总长 ≤600 字。
不转发任意 URL / 工具参数；不写入任何凭据。
"""
import json
from guarded_hot import Dialog, EmptyAnswer
from collections import deque
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ALLOWED_SOURCES = ('192.168.1.1', '192.168.1.244', '172.25.25.224', '127.0.0.1')
LOCK = threading.Lock()
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

import subprocess
import sys

NPU = dict(id='mt200-npu', label='MT200 · DeepSeek-7B（QnnHtp NPU）',
           transport='CPE → 18091 → SSH/ADB → MT200 Genie QnnHtp', ollama=False)
CPU = dict(id='mt200-cpu', label='MT200 · Qwen3-8B（Ollama CPU 回退）',
           url='http://127.0.0.1:18090/v1/chat/completions',
           transport='CPE → 18091 → ADB → MT200 Ollama', ollama=True)
LAST_OK = {'t': 0, 'upstream': ''}
import uuid
from pathlib import Path

# Probe only when no resident session exists. Never invoke the single-shot CLI.
SSH = ['ssh','-T','-oBatchMode=yes','-oConnectTimeout=3','mt200']
CHECK = """set -e
boot=$(cat /proc/sys/kernel/random/boot_id)
mem=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
if pgrep -x 'dialog-stream|genie-t2t-run' >/dev/null; then busy=1
else test "$?" = 1; busy=0; fi
echo "$boot $mem $busy"
"""
STATE = Path(__file__).resolve().parent / '.mt200-starts'
reason = 'starting'
board_boot = None
health = (None, [])
dialog = None
loading = False
last_init = None
PREFERENCE = Path(__file__).with_name("mt200-guard-device")
preferred = None

def preference():
    try:
        return 1 if PREFERENCE.read_text().strip()=="1" else 0
    except OSError:
        return 0

def active_device():
    current = dialog
    return current.device if current is not None and current.p.poll() is None else None
queries = deque(maxlen=500)

def resident():
    return active_device() is not None

def trip(cause):
    global dialog, reason, health
    reason = cause
    health = (None, [])
    LAST_OK.update(t=0, upstream='', metrics=None)
    old, dialog = dialog, None
    print(time.strftime('%F %T'), 'MT200 NPU paused', cause, board_boot,
          file=sys.stderr, flush=True)
    if old is not None:
        old.close()

def snapshot():
    boot, mem, busy = subprocess.check_output(
        SSH+[CHECK], timeout=6, text=True, stderr=subprocess.DEVNULL).split()
    if busy not in ('0','1'):
        raise ValueError('invalid process status')
    return str(uuid.UUID(boot)), int(mem), busy == '1'

def marker(boot):
    return STATE / str(uuid.UUID(boot))

def warm(boot):
    """Reserve one launch per MT200 boot, even across gateway restarts."""
    global dialog, loading, last_init, preferred, reason
    if dialog is not None:
        return
    preferred = preference()
    STATE.mkdir(mode=0o700, exist_ok=True)
    try:
        with marker(boot).open('x') as record:
            record.write(time.strftime('%F %T') + ' CDSP%d' % preferred)
    except FileExistsError:
        reason = 'boot_locked'
        return
    loading = True
    reason = 'loading'
    started = time.monotonic()
    try:
        dialog = Dialog(preferred, boot)
        last_init = round(time.monotonic()-started,3)
        reason = 'resident'
    except Exception as exc:
        trip('preload_failed_' + type(exc).__name__)
    finally:
        loading = False

def query_stats():
    now=time.monotonic()
    rows=list(queries)
    busy=sum(max(0,end-max(now-60,end-ms/1000)) for end,ms in rows)
    return dict(query_time_share_60s=round(busy/0.6,2),
                query_count_60s=sum(end>now-60 for end,ms in rows),
                hardware_utilization_pct=None)

def ollama(path):
    with OPENER.open('http://127.0.0.1:18090/api/'+path, timeout=1) as r:
        return json.load(r)['models']

def restore_ports():
    serial = "d59986b4"
    adb = ["adb","-s",serial]
    ports = subprocess.check_output(adb+["forward","--list"],timeout=3,text=True)
    if serial not in subprocess.check_output(["adb","devices"],timeout=3,text=True):
        return
    for src,dst in [(2222,22),(18090,11434)]:
        if ("tcp:%s " % src) not in ports:
            subprocess.run(adb+["forward","--no-rebind","tcp:%d"%src,"tcp:%d"%dst],timeout=3,check=True)

def publish(npu=False, cpu=False):
    global health
    health = (NPU if npu else CPU if cpu else None, [
        dict(id=u['id'], label=u['label'], up=ok)
        for u,ok in ((NPU,npu),(CPU,cpu))])

def inspect_idle():
    global board_boot, reason
    if resident():
        publish(npu=True)
        return
    if dialog is not None:
        trip('resident_exit')
    publish()
    boot, mem, busy = snapshot()
    if boot != board_boot:
        board_boot, reason = boot, 'checking'
    if busy or mem <= 7000000:
        reason = 'other_session' if busy else 'low_memory'
        return
    if marker(boot).exists():
        if not reason.startswith(('preload_failed','query_failed','resident_exit')):
            reason = 'boot_locked'
        publish(cpu=any(m['name'].split(':')[0]=='q3.gguf' for m in ollama('tags')))
        return
    try:
        if any(m['size'] > 3000000000 for m in ollama('ps')):
            reason = 'cpu_loaded'
            return
    except (OSError, ValueError, KeyError):
        # Ollama is optional. Memory and process checks still apply.
        pass
    warm(boot)
    publish(npu=resident())

def probe():
    global reason
    while True:
        try:
            restore_ports()
        except Exception:
            pass
        if LOCK.acquire(False):
            try:
                inspect_idle()
            except Exception as exc:
                reason = 'probe_failed_' + type(exc).__name__
                publish(npu=resident())
            finally:
                LOCK.release()
        time.sleep(5)

def _pick(force=False):
    pick, rows = health
    if (pick is NPU and not resident()) or (pick is CPU and dialog is not None):
        return None, [dict(row,up=False) for row in rows]
    return pick, rows

def infer(pick, data, progress=None):
    if pick is NPU:
        if not resident():
            raise RuntimeError('NPU unavailable')
        try:
            return NPU, dialog.completion(data,progress)
        except EmptyAnswer:
            raise  # Frame consumed. Keep the model resident.
        except Exception as exc:
            trip('query_failed_' + type(exc).__name__)
            raise
    if pick is not CPU or dialog is not None:
        raise RuntimeError('unsafe fallback')
    boot, mem, busy = snapshot()
    if busy or mem <= 7000000 or boot != board_boot or not marker(boot).exists():
        raise RuntimeError('CPU fallback blocked')
    body = dict(data, model='q3.gguf', reasoning_effort='none', keep_alive=0)
    req = urllib.request.Request(CPU['url'], data=json.dumps(body).encode(),
                                 headers={'Content-Type':'application/json'})
    with OPENER.open(req, timeout=120) as response:
        return CPU, json.loads(response.read(65537))

def _meta_for(up, result):
    """把上游 timings 变成可审计的实测 meta；不伪造速度。"""
    t = result.get('timings') or {}
    meta = {
        'backend': up['label'],
        'cdsp': result.get('cdsp',0) if up is NPU else None,
        'model': result.get('model', ''),
        'transport': up['transport'],
        'npu': not up['ollama'],
        'usage_basis': 'GenieProfile QnnHtp' if t else 'upstream estimate, not measured tokens',
    }
    if t:
        try:
            meta.update({
                'prompt_tokens': t.get('prompt_n'),
                'completion_tokens': t.get('predicted_n'),
                'prefill_tps': round(float(t.get('prompt_per_second') or 0), 2),
                'decode_tps': round(float(t.get('predicted_per_second') or 0), 2),
                'elapsed_ms': round(float(t.get('prompt_ms') or 0) + float(t.get('predicted_ms') or 0)),
            })
        except (TypeError, ValueError):
            pass
    return meta


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    disable_nagle_algorithm = True

    def frame(self, data):
        try:
            self.wfile.write(json.dumps(data,ensure_ascii=False).encode()+b'\n')
            self.wfile.flush()
        except OSError:
            pass

    def send_json(self, code, data):
        if getattr(self,'progress',False):
            self.frame({'result':data} if code==200 else {'error':data.get('error','failed')})
            return
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.client_address[0] not in ALLOWED_SOURCES:
            self.send_json(403, {'error': 'source denied'}); return
        if self.path != '/health':
            self.send_json(404, {'error': 'not found'}); return
        pick, rows = _pick(force=True)
        self.send_json(200, {
            'mode': 'local-model-gateway',
            'busy': LOCK.locked(), 'npu_state': reason, 'guard_version': 1,
            'preferred_cdsp': preferred, 'active_cdsp': active_device(),
            'resident': resident(), 'loading': loading, 'init_seconds': last_init,
            'last_inference': LAST_OK.get('metrics'), **query_stats(),
            'upstream': (pick or {}).get('label', 'NONE'),
            'upstream_id': (pick or {}).get('id', 'none'),
            'upstreams': rows,
            'npu': bool(pick and not pick['ollama']),
            'model': ('deepseek-7b-npu' if pick is NPU else 'q3.gguf' if pick else ''),
            'inference_verified': bool(pick and LAST_OK['upstream']==pick['id']),
            'last_ok_ago_s': (round(time.time() - LAST_OK['t'], 1) if LAST_OK['t'] else None),
            'laptop_required': True,
        })

    def do_POST(self):
        if self.client_address[0] not in ALLOWED_SOURCES:
            self.send_json(403, {'error': 'source denied'}); return
        if self.path != '/v1/chat/completions':
            self.send_json(404, {'error': 'not found'}); return
        acquired = False
        pick = None
        try:
            self.connection.settimeout(10)
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 8192:
                raise ValueError('body size')
            data = json.loads(self.rfile.read(length))
            if set(data) - {'model', 'messages', 'stream', 'max_tokens'}:
                raise ValueError('unsupported fields')
            if data.get('model') not in ('deepseek-7b-npu', 'q3.gguf') or data.get('stream') is not False:
                raise ValueError('model or streaming')
            messages = data.get('messages')
            if not isinstance(messages, list) or not 1 <= len(messages) <= 6:
                raise ValueError('messages')
            for m in messages:
                if not isinstance(m, dict) or set(m) != {'role', 'content'} or m['role'] not in ('system', 'user', 'assistant') or not isinstance(m['content'], str):
                    raise ValueError('message schema')
            if sum(len(m['content']) for m in messages) > 600:
                raise ValueError('short context limit')
            pick, rows = _pick(force=True)
            if pick is None:
                self.send_json(503, {'error': 'no local upstream', 'upstreams': rows}); return
            acquired = LOCK.acquire(blocking=False)
            if not acquired:
                self.send_json(429, {'error': 'local model busy; no automatic retry'}); return
            data.setdefault('max_tokens',128)
            if type(data['max_tokens']) is not int or not 1 <= data['max_tokens'] <= 256:
                raise ValueError('token limit')
            pick,_ = _pick()
            if pick is None:
                self.send_json(503,{'error':'offline'})
                return
            was_hot = resident()
            progress=None
            if self.headers.get('Accept')=='application/x-ndjson':
                self.send_response(200)
                self.send_header('Content-Type','application/x-ndjson')
                self.send_header('Cache-Control','no-store')
                self.send_header('Connection','close')
                self.end_headers()
                self.close_connection=True
                self.progress=True
                progress=lambda text:self.frame({'text':text})
            pick, result = infer(pick, data, progress)
            result['meta'] = _meta_for(pick, result)
            result['model'] = data['model']  # historical clients validate echoed alias
            if pick is NPU:
                meta=result['meta']
                meta.update(resident=was_hot and resident(),ttft_ms=round(result['timings']['prompt_ms']))
                queries.append((time.monotonic(),meta['elapsed_ms']))
            LAST_OK.update(t=time.time(), upstream=pick['id'],metrics=result['meta'])
            self.send_json(200, result)
        except (ValueError, TypeError, KeyError):
            self.send_json(400, {'error': 'invalid bounded request'})
        except Exception as exc:
            self.send_json(503, {'error': 'local model unavailable',
                                 'upstream': (pick or {}).get('id', 'none'),
                                 'kind': type(exc).__name__})
        finally:
            if acquired:
                LOCK.release()


if __name__ == '__main__':
    with ThreadingHTTPServer(('0.0.0.0', 18091), Handler) as server:
        threading.Thread(target=probe,daemon=True).start()
        server.serve_forever()
