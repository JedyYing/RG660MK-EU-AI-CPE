"""MT200 Genie NPU / Ollama CPU / Hermes / rules.
对外接口（保持与旧 local_llm 兼容）：
  ask(text) -> str
  ask_meta(text) -> (str, meta)
  chat(messages) -> str
  chat_meta(messages, max_tokens=None, timeout=None) -> (str, meta)
  describe() -> dict          # 给看板展示
  allowed_hosts() -> set      # 给看板的 HTTP 白名单用
  ModelError / LocalModelError（别名）
"""
import json
import re
import os
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

MODE_FILE = '/data/ai_cpe/local-model-mode.json'
ENV_FILE = '/data/hermes/.hermes/.env'

LOCAL_ENDPOINT = 'http://172.25.25.240:18091/v1/chat/completions'
LOCAL_MODEL = 'q3.gguf'          # 线上模型标识（llama-server 加载名，勿改）
PROFILE_PATH = '/data/ai_cpe/llm_profile.json'


def _profile():
    """读 MT200 实测档案（运维侧生成）。读不到就返回空，调用方自行降级。"""
    try:
        with open(PROFILE_PATH, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _local_desc():
    """返回 (模型展示名, 硬件, 算力, 量化, 上下文, 规格, 路径)。"""
    prof = _profile()
    models = prof.get('models') or {}
    h = gateway_status()
    hw = prof.get('hardware') or {}
    hardware = hw.get('soc') or 'MT200 · IQ-9075'
    tops = '%s TOPS（标称）' % (hw.get('tops_rated') or 100)
    suffix = ' · 已实测' if h.get('inference_verified') else ' · 待验证'
    if h.get('upstream_id')=='mt200-npu':
        return ('DeepSeek-7B',hardware,tops,'W4A16',1024,
                'Genie · QnnHtp NPU · W4A16 · ctx 1024'+suffix,
                'CPE → 18091 → SSH/ADB → MT200 Genie QnnHtp')
    if h.get('upstream_id')!='mt200-cpu':
        return ('离线',hardware,tops,'',0,'MT200 不可用','CPE → 18091 → MT200')
    name = 'q3.gguf'
    m = models.get(name) or {'name':'Qwen3-8B','ctx_runtime':4096}
    label = m.get('name') or name or 'MT200 本地模型'
    bits = []
    if m.get('params'):
        bits.append(m['params'])
    if m.get('quant'):
        bits.append(m['quant'])
    display = '%s（%s）' % (label, ' · '.join(bits)) if bits else label
    quant = '%s（GGUF，%.1f GB）' % (m.get('quant') or '?', m.get('size_gb') or 0)
    ctx = int(m.get('ctx_runtime') or m.get('ctx') or 0)
    spec_parts = ['Ollama · CPU 回退'+suffix]
    if m.get('prefill_tok_s'):
        spec_parts.append('prefill %.1f tok/s' % m['prefill_tok_s'])
    if m.get('decode_tok_s'):
        spec_parts.append('decode %.1f tok/s' % m['decode_tok_s'])
    spec = ' · '.join(spec_parts) + (' · ctx %d' % ctx if ctx else '')
    return display, hardware, tops, quant, ctx, spec, 'CPE → 局域网 18091 → ADB 转发 → MT200 Ollama'


LOCAL_MODEL_LABEL = 'MT200 本地模型'   # 仅用于页面/接口展示；真实名由 _local_desc() 提供
LOCAL_HOST = '192.168.1.244'
LOCAL_HOSTS = ['192.168.1.212', '192.168.1.244', '172.25.25.240']
_LOCAL_PICK = {'url': None, 't': 0.0}

ONLINE_ENDPOINT = 'https://ai.phicotek.com/api/llmrouter/v1/chat/completions'
ONLINE_MODEL = 'deepseek-v4-flash'
ONLINE_HOST = 'ai.phicotek.com'
ONLINE_KEY_NAME = 'PHICOTEK_API_KEY'

MODES = ('mt200-local', 'hermes', 'cpu-local')
ALIASES = {'local': 'mt200-local', 'mt200-local': 'mt200-local',
           'online': 'hermes', 'hermes': 'hermes', 'cloud': 'hermes',
           'cpu': 'cpu-local', 'cpu-local': 'cpu-local'}
LABELS = {'mt200-local': '端侧大模型', 'hermes': '云端大模型', 'cpu-local': '无大模型模式'}

# 本地模型 1024 token 上下文，短输入保守限额；在线模式可放宽。
LOCAL_CHAR_LIMIT = 600
LOCAL_MAX_TOKENS = 256
ONLINE_CHAR_LIMIT = 4000
ONLINE_MAX_TOKENS = 1024


class ModelError(RuntimeError):
    pass


# 兼容旧名
LocalModelError = ModelError


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ModelError('禁止重定向')


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _env_key(name=ONLINE_KEY_NAME):
    key = os.environ.get(name, '')
    if key:
        return key.strip()
    try:
        with open(ENV_FILE, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line.startswith(name + '='):
                    return line.split('=', 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ''


def normalize_mode(mode):
    m = ALIASES.get(str(mode or '').strip())
    if not m:
        raise ModelError('未知模式：%s' % str(mode)[:20])
    return m


def get_mode():
    """读模式文件；文件缺失=在线(hermes，历史默认)；内容非法=报错，不静默切换通道。"""
    try:
        with open(MODE_FILE, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return 'hermes'
    except (OSError, ValueError) as exc:
        raise ModelError('模式配置无效，停止处理，不自动切换通道') from exc
    if not isinstance(data, dict) or set(data) != {'mode'} or data['mode'] not in MODES:
        raise ModelError('模式配置无效，停止处理，不自动切换通道')
    return data['mode']


def set_mode(mode):
    mode = normalize_mode(mode)
    fd, tmp = None, None
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix='.model-mode-', dir=os.path.dirname(MODE_FILE))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'mode': mode}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, MODE_FILE)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return mode


def allowed_hosts():
    hosts = {'127.0.0.1', 'localhost', '::1', '192.168.1.1', '192.168.1.212', '192.168.1.244', '172.25.25.240'}
    try:
        if get_mode() == 'hermes':
            hosts.add(ONLINE_HOST)
    except ModelError:
        pass
    return hosts


def _check_messages(messages, char_limit):
    if not isinstance(messages, list) or not messages:
        raise ModelError('消息为空')
    for m in messages:
        if not isinstance(m, dict) or set(m) != {'role', 'content'} or \
                m['role'] not in ('system', 'user', 'assistant') or not isinstance(m['content'], str):
            raise ModelError('消息格式错误')
    chars = sum(len(m['content']) for m in messages)
    if chars > char_limit:
        raise ModelError('输入超过%s预算（%d/%d 字符），请缩短问题' %
                         ('本地短上下文' if char_limit == LOCAL_CHAR_LIMIT else '当前', chars, char_limit))
    return chars


def _post_json(url, body, headers, timeout, progress=None):
    if progress:
        headers['Accept']='application/x-ndjson' 
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode(),
                                 headers=headers)
    with OPENER.open(req, timeout=timeout) as response:
        if progress and response.headers.get_content_type()=='application/x-ndjson':
            for _ in range(512):
                line=response.readline(65537)
                if not line or len(line)>65536:
                    break
                frame=json.loads(line)
                if 'result' in frame:
                    return frame['result']
                if 'error' in frame:
                    raise ModelError('端侧推理失败')
                if frame.get('text'):
                    progress(frame['text'])
            raise ModelError('端侧输出中断')
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ModelError('模型响应过大')
    return json.loads(raw)



def local_endpoint():
    """按可达性选本地模型入口：优先局域网 192.168.1.244，回退 ZeroTier 172.25.25.240。"""
    import socket
    now = time.time()
    pick = _LOCAL_PICK
    if pick['url'] and now - pick['t'] < 30:
        return pick['url']
    for h in LOCAL_HOSTS:
        try:
            sk = socket.create_connection((h, 18091), timeout=1.0)
            sk.close()
            url = 'http://%s:18091/v1/chat/completions' % h
            pick.update(url=url, t=now)
            return url
        except Exception:
            continue
    pick.update(url=None, t=now)
    return 'http://%s:18091/v1/chat/completions' % LOCAL_HOSTS[0]


def _post_local(body, timeout, progress=None):
    errs = []
    seen = set()
    for url in [local_endpoint()] + ['http://%s:18091/v1/chat/completions' % h for h in LOCAL_HOSTS]:
        if url in seen:
            continue
        seen.add(url)
        try:
            return _post_json(url, body, {'Content-Type': 'application/json'}, timeout, progress)
        except urllib.error.URLError as exc:
            errs.append(exc)
            _LOCAL_PICK['url'] = None
    if errs:
        raise errs[-1]
    raise ModelError('本地模型入口不可用')

def _local_chat(messages, max_tokens, timeout, progress=None):
    _check_messages(messages, LOCAL_CHAR_LIMIT)
    body = {'model': LOCAL_MODEL, 'messages': messages, 'stream': False,
            'max_tokens': min(int(max_tokens or 128), LOCAL_MAX_TOKENS)}
    deadline = time.monotonic() + timeout
    try:
        for attempt in range(42):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModelError('本地模型等待超时')
            try:
                data = _post_local(body, remaining, progress)
                break
            except urllib.error.HTTPError as exc:
                if exc.code != 429 or attempt == 41 or deadline - time.monotonic() < 0.15:
                    raise ModelError('本地模型HTTP错误：%s' % exc.code) from exc
                time.sleep(min(0.1 * (attempt+1), 0.8))
        else:
            raise ModelError('本地模型繁忙')
    except ModelError:
        raise
    except urllib.error.URLError as exc:
        import errno
        import socket
        reason = exc.reason
        code = getattr(reason, 'errno', None)
        if code == errno.ECONNREFUSED:
            detail = '连接被拒绝，请检查笔记本 18091 代理与 SSH 隧道'
        elif isinstance(reason, (TimeoutError, socket.timeout)) or code == errno.ETIMEDOUT:
            detail = '连接超时，请检查局域网模型链路'
        elif code in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            detail = '网络不可达，请检查有线连接'
        else:
            detail = '连接失败（%s）' % type(reason).__name__
        raise ModelError('本地模型不可用：' + detail) from exc
    except ValueError as exc:
        raise ModelError('本地模型返回非 JSON') from exc
    if data.get('model') != LOCAL_MODEL:
        raise ModelError('模型标识不一致（%s）' % str(data.get('model'))[:40])
    try:
        text = data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelError('本地模型响应结构异常') from exc
    if not isinstance(text, str) or not text.strip():
        raise ModelError('本地模型没有返回文本')
    return text.strip(), data.get('meta') or {}


def _online_chat(messages, max_tokens, timeout):
    """在线模型对话。空文本 / 瞬时错误重试一次（2026-11-05：100 轮复测出现 1 次
    「在线模型没有返回文本」，网关偶发空响应；单次失败会把看板第 1 项打成 fail）。"""
    _check_messages(messages, ONLINE_CHAR_LIMIT)
    key = _env_key()
    if not key:
        raise ModelError('在线模型不可用：设备未配置 %s' % ONLINE_KEY_NAME)
    body = {'model': ONLINE_MODEL, 'messages': messages, 'stream': False,
            'max_tokens': min(int(max_tokens or 400), ONLINE_MAX_TOKENS)}
    headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key}
    last = ModelError('在线模型没有返回文本')
    for attempt in range(2):
        retryable = False
        try:
            data = _post_json(ONLINE_ENDPOINT, body, headers, timeout)
        except urllib.error.HTTPError as exc:
            last = ModelError('在线模型HTTP错误：%s' % exc.code)
            retryable = exc.code in (429, 500, 502, 503, 504)
            data = None
        except urllib.error.URLError as exc:
            last = ModelError('在线模型不可用：%s' % type(getattr(exc, 'reason', exc)).__name__)
            retryable = True
            data = None
        except ValueError as exc:
            last = ModelError('在线模型返回非 JSON')
            retryable = True
            data = None
        if data is not None:
            try:
                text = data['choices'][0]['message'].get('content') or ''
            except (KeyError, IndexError, TypeError):
                last = ModelError('在线模型响应结构异常')
                retryable = True
                text = ''
            if text.strip():
                return text.strip(), str(data.get('model') or ONLINE_MODEL)
            else:
                last = ModelError('在线模型没有返回文本')
        if attempt == 0:
            time.sleep(1.2)
            continue
        raise last
    raise last


import collections

LAST_STATS = {'ts': 0, 'elapsed_ms': None, 'model': None, 'chars': 0, 'ok': False}
# 近 60s 的推理调用记录（时间戳, 耗时ms）——用于计算 NPU 占空比（实测口径，非硬件计数器）
CALLS = collections.deque(maxlen=512)
CALL_LOG = os.environ.get("LLM_CALL_LOG", "/data/ai_cpe/logs/llm_calls.jsonl")



def _cpu_reply(messages):
    """纯本地 CPU 规则应答：不联网、不加载模型、不产生任何 token。"""
    text = ""
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "user":
            text = (m.get("content") or "").strip()
            break
    q = re.sub(r"[\s，。！？、,.!?]", "", text)
    now = time.strftime("%Y年%m月%d日 %H点%M分")
    if re.search(r"(几点|时间|日期|几号|星期)", q):
        return "设备时间：%s。本回答由本地 CPU 规则生成，未调用任何大模型。" % now
    if re.search(r"(你是谁|什么模型|在哪|本地|CPU|cpu)", q):
        return "我是运行在 RG660MK 上的本地规则引擎，纯 CPU 应答，不调用任何大模型。"
    if re.search(r"(你好|您好|hi|hello)", q.lower()):
        return "你好，本地规则引擎在线，所有回答由 CPU 规则生成，零 token 消耗。"
    if q:
        return "本地 CPU 规则引擎已收到「%s」；当前为无大模型模式，只做确定性应答。" % text[:20]
    return "本地 CPU 规则引擎待命，未调用任何大模型。"


def chat_meta(messages, max_tokens=None, timeout=None, progress=None):
    mode = get_mode()
    if progress and mode!='mt200-local':
        raise ModelError('仅支持端侧模式')
    t0 = time.monotonic()
    try:
        if mode == 'cpu-local':
            text = _cpu_reply(messages)
            model = 'cpu-rules'
        elif mode == 'mt200-local':
            text, local = _local_chat(messages, max_tokens, timeout or 180, progress)
            model = local.get('model') or LOCAL_MODEL
        else:
            text, model = _online_chat(messages, max_tokens, timeout or 60)
    except Exception:
        LAST_STATS.update({'ts': time.time(), 'ok': False})
        raise
    elapsed = round((time.monotonic() - t0) * 1000)
    # 只记录可实测的量（端到端耗时 / 输出字符数），不编造 NPU 硬件利用率。
    LAST_STATS.update({'ts': time.time(), 'elapsed_ms': elapsed,
                       'model': model,
                       'chars': len(text or ''), 'ok': True})
    if mode != 'cpu-local':
        CALLS.append((time.time(), elapsed))
    try:
        if mode == 'cpu-local':
            raise RuntimeError('skip-log')
        os.makedirs(os.path.dirname(CALL_LOG), exist_ok=True)
        with open(CALL_LOG, "a", encoding="utf-8") as _f:
            _f.write(json.dumps({"t": time.time(), "ms": elapsed, "model": model}) + "\n")
        if os.path.getsize(CALL_LOG) > 2 * 1024 * 1024:
            os.replace(CALL_LOG, CALL_LOG + ".1")
    except Exception:
        pass
    return text, {'inference': local if mode=='mt200-local' else {}, 'backend': mode, 'label': LABELS[mode],
                  'model': model,
                  'elapsed_ms': elapsed}


def stats():
    """最近一次推理 + 近 60s 占空比（可实测口径）。"""
    d = dict(LAST_STATS)
    now = time.time()
    recent = []
    # 跨进程汇总：语音助手与看板各自调用 LLM，占空比必须合并统计
    try:
        with open(CALL_LOG, encoding="utf-8") as f:
            for ln in f.readlines()[-300:]:
                try:
                    o = json.loads(ln)
                except Exception:
                    continue
                if now - float(o.get("t", 0)) <= 60:
                    recent.append((float(o["t"]), float(o.get("ms", 0))))
    except Exception:
        recent = []
    if not recent:
        recent = [(t, e) for t, e in list(CALLS) if now - t <= 60]
    busy_ms = sum(e for _, e in recent)
    d['calls_60s'] = len(recent)
    d['busy_ms_60s'] = busy_ms
    # 占空比：近 60s 内推理实际占用时长 / 60s（估算口径，不是硬件计数器）
    d['util_60s'] = round(min(100.0, busy_ms / 600.0), 1)
    d['idle'] = not recent
    d['last_ts'] = max((t for t, _ in recent), default=0)
    d['mode'] = get_mode()
    return d


def chat(messages, max_tokens=None, timeout=None):
    return chat_meta(messages, max_tokens=max_tokens, timeout=timeout)[0]


SYSTEM_PROMPT = ('你是部署在%s的语音助手小皮。只用简体中文口语短答，一到两句话，不超过60字；不声称访问云端，不编造实时数据。')


def ask_meta(text, timeout=None):
    mode = get_mode()
    if '介绍' in text and ('自己' in text or '你' in text):
        sysmsg = ('你是运行在 MT200 端侧设备上的语音助手小皮。请用 3 句话介绍自己：'
                  '名字、端侧本地运行不外传数据、能做什么（聊天问答、报时、算术、控制灯光）。不超过 100 字。')
    else:
        sysmsg = SYSTEM_PROMPT % ('MT200（%s）' % _local_desc()[0] if mode == 'mt200-local' else 'RG660MK（在线模型）')
    return chat_meta([{'role': 'system', 'content': sysmsg},
                      {'role': 'user', 'content': text}], max_tokens=120, timeout=timeout)


def ask(text, timeout=None):
    return ask_meta(text, timeout=timeout)[0]


_health = {}
def gateway_status():
    if time.monotonic() >= _health.get('expires',0):
        try:
            url = local_endpoint().split('/v1/')[0]+'/health'
            with OPENER.open(url, timeout=0.6) as response:
                data = json.load(response)
        except Exception:
            data = {}
        _health.update(expires=time.monotonic()+4, data=data)
    return _health['data']


def describe():
    """给看板/接口展示的当前通道信息；不含任何凭据。"""
    try:
        mode = get_mode()
        err = ''
    except ModelError as exc:
        mode, err = 'hermes', str(exc)
    info = {
        'mode': mode,
        'label': LABELS.get(mode, mode),
        'backend': (gateway_status().get('upstream','MT200') if mode == 'mt200-local'
                    else ('本地 CPU 规则引擎' if mode == 'cpu-local' else '在线 DeepSeek')),
        'model': (LOCAL_MODEL_LABEL if mode == 'mt200-local'
                  else ('cpu-rules' if mode == 'cpu-local' else ONLINE_MODEL)),
        'endpoint': (local_endpoint() if mode == 'mt200-local'
                     else ('' if mode == 'cpu-local' else ONLINE_ENDPOINT)),
        'dsh_console': 'http://127.0.0.1:3081/',
        'error': err,
    }
    if mode == 'mt200-local':
        h = gateway_status()
        info.update(active_cdsp=h.get("active_cdsp"), resident=h.get('resident',False), loading=h.get('loading',False),
                    query_time_share_60s=h.get('query_time_share_60s'),
                    query_count_60s=h.get('query_count_60s'),
                    last_inference=h.get('last_inference'),
                    hardware_utilization_pct=h.get('hardware_utilization_pct'))
        _d = _local_desc()
        info.update({
            'model': _d[0], 'verified': bool(gateway_status().get('inference_verified')),
            'hardware': _d[1],
            'tops': _d[2],
            'quant': _d[3],
            'context': _d[4],
            'spec': _d[5],
            'transport': _d[6],
        })
    elif mode == 'cpu-local':
        info.update({
            'hardware': 'RG660MK CPU',
            'tops': '无 NPU',
            'quant': '规则引擎',
            'context': 0,
            'spec': '零 token · 不调用大模型',
            'transport': '本机规则引擎',
        })
    else:
        info.update({
            'hardware': '云端',
            'tops': '云端算力',
            'quant': 'DeepSeek V4 Flash',
            'context': 0,
            'spec': '云端 API · 非本地权重',
            'transport': 'RG → ai.phicotek.com',
        })
    if mode == 'hermes':
        info['key_present'] = bool(_env_key())
    return info
