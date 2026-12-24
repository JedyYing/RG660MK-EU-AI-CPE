"""Single-owner streaming wake path for RG660MK. PCM offsets are exclusive."""
import collections
import hashlib
import audioop
import os
from pathlib import Path
import queue
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
import wave
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parent
FRAME = 512
RATE = 16000
# 唤醒后等待用户讲话的超时（秒），可用 VOICE_WAKE_TIMEOUT 覆盖
WAKE_TIMEOUT_S = float(os.getenv('VOICE_WAKE_TIMEOUT', '5'))
WAKE = '你好小皮'


def model_args(folder, threshold='0.25'):
    suffix = '-epoch-13-avg-2-chunk-16-left-64'
    return [str(Path(folder) / (name + suffix + ext)) for name, ext in
            [('encoder', '.int8.onnx'), ('decoder', '.onnx'), ('joiner', '.int8.onnx')]] + [
        str(Path(folder) / 'tokens.txt'), str(ROOT / 'keywords.txt'),
        str(ROOT / 'silero.onnx'), threshold, '1.0', '1']


@contextmanager
def child(args, **kw):
    with subprocess.Popen(args, stdout=subprocess.PIPE, bufsize=0, **kw) as p:
        try:
            yield p
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()


@contextmanager
def worker(args):
    with child(args, stdin=subprocess.PIPE) as p:
        def exchange(request, timeout=2):
            if request and p.stdin.write(request) != len(request):
                raise IOError('short write')
            if not select.select([p.stdout], [], [], timeout)[0]:
                raise TimeoutError('inference')
            result = p.stdout.read(1)
            if result not in (b'R', b'K', b'V', b'E', b'O', b'F', b'-'):
                raise IOError('worker ended')
            return result
        if exchange(b'', 30) != b'R':
            raise IOError('worker startup')
        yield exchange


def read_pcm(p, frames, stopped, muted):
    # Never silently splice two sides of an overrun.
    buf = bytearray()
    zeros = end = 0
    peak = rms = 0
    last = time.monotonic()
    try:
        while not stopped.is_set():
            ready = select.select([p.stdout, p.stderr], [], [], 1)[0]
            if not ready:
                raise IOError('capture timeout')
            if p.stderr in ready:
                detail = p.stderr.read(256).lower()
                if b'overrun' in detail:
                    raise IOError('capture overrun')
                if b'busy' in detail:
                    raise IOError('capture device busy')
                if b'no such' in detail or b'disconnected' in detail:
                    raise IOError('capture device unavailable')
                raise IOError('ALSA capture error')
            part = p.stdout.read(2 * FRAME - len(buf))
            if not part:
                raise EOFError()
            buf.extend(part)
            if len(buf) < FRAME * 2:
                continue
            end += FRAME
            peak = max(peak, audioop.max(buf, 2))
            rms = max(rms, audioop.rms(buf, 2))
            if end % (FRAME * 32) == 0:
                # Diagnostic levels only. No PCM or recognized text.
                Path('/tmp/voice_levels').write_text('%d %d %d' % (end, peak, rms))
                peak = rms = 0
            zeros = zeros + FRAME if not any(buf) else 0
            if zeros >= RATE:
                raise IOError('digital mute')
            if not muted.is_set():
                try:
                    frames.put_nowait((end, bytes(buf)))
                except queue.Full:
                    # 播放/合成长文本时消费者跟不上：丢最旧帧，保住采集线程
                    try:
                        frames.get_nowait()
                        frames.put_nowait((end, bytes(buf)))
                    except (queue.Empty, queue.Full):
                        pass
            buf.clear()
            if time.monotonic() - last >= 5:
                Path('/tmp/voice_hb').write_text(str(int(time.time())))
                last = time.monotonic()
    except (OSError, EOFError) as exc:
        stopped.error = type(exc).__name__ + ':' + str(exc)[:60]
        stopped.set()


@contextmanager
def capture(device):
    # Apply a calibrated gain only to the named C270, including after USB re-enumeration.
    gain = os.getenv('VOICE_C270_GAIN')
    if gain and 'CARD=WEBCAM,' in device and 0 <= int(gain) <= 16:
        subprocess.run(['amixer', '-c', 'WEBCAM', 'sset', 'Mic', gain],
                       check=True, timeout=3, stdout=subprocess.DEVNULL)
    frames = queue.Queue(300)
    muted = threading.Event()
    stopped = threading.Event()
    stopped.error = 'capture stopped'
    with child(['arecord', '-q', '-D', device.replace('plughw:', 'hw:'),
                '-f', 'S16_LE', '-r', '16000', '-c', '1', '-t', 'raw'],
               stderr=subprocess.PIPE) as p:
        reader = threading.Thread(target=read_pcm, args=(p, frames, stopped, muted), daemon=True)
        reader.start()

        def next_frame():
            try:
                item = frames.get(timeout=1.5)
            except queue.Empty:
                raise IOError(stopped.error)
            if stopped.is_set():
                raise IOError(stopped.error)
            return item

        def discard():
            while not stopped.is_set():
                try:
                    frames.get_nowait()
                except queue.Empty:
                    return
            raise IOError(stopped.error)
        try:
            yield next_frame, discard, muted, frames.empty
        finally:
            stopped.set()
            reader.join(1.2)


def command_text(text):
    # Preserve the decimal point in spoken arithmetic transcribed as digits.
    text = re.sub(r'[\s，。,!！?？、]', '', text or '')
    text = re.sub(r'(?<![0-9])\.|\.(?![0-9])', '', text)
    # Only applied after an acoustic hit. Never use these aliases to wake.
    text = re.sub(r'^(?:(?:你好|一好|您好|好)(?:小(?:皮皮?|提|蹄|屁|批|披|平|吉他|pi|p)|下(?:皮|提|题)|夏皮)[啊呀呢]?)+', '', text, flags=re.I)
    if re.fullmatch(r'(?:我在|在呢|你好小?|您好|小[皮提蹄平屁批披]|皮|p|啊|嗯|喂|哎|呀|哦)[啊呀吗呢]?', text, re.I):
        return ''
    return text


CONTEXT = 5  # 5 x 512 samples = 160 ms at 16 kHz
MAX_FRAMES = 10 * RATE // FRAME


class AudioFrames:
    """Peek past a VAD endpoint without eating the start of the next phrase."""
    def __init__(self, read):
        self.read = read
        self.pending = collections.deque()
        self.resync = False       # 静音恢复后允许一次帧号跳变

    def __call__(self):
        return self.pending.popleft() if self.pending else self.read()

    def padded(self, segment, end):
        count = min(CONTEXT, MAX_FRAMES - len(segment))
        while len(self.pending) < count:
            self.pending.append(self.read())
        result = list(segment)
        for i, (pos, pcm) in enumerate(self.pending, 1):
            if i > count:
                break
            # 帧号跳变（静音期间丢帧）不应中断播报，照常拼接
            result.append(pcm)
        return b''.join(result)


def listen(next_frame, infer, log, follow=None):
    if not isinstance(next_frame, AudioFrames):
        next_frame = AudioFrames(next_frame)
    # KWS stays active while a short, local follow-up is possible.
    remaining = int(WAKE_TIMEOUT_S * RATE) // FRAME if follow else 0
    # Supplement Silero only in the bounded, local follow-up window.
    levels = collections.deque(maxlen=48)
    loud = collections.deque(maxlen=6)
    energy = False
    quiet = attempts = window_peak = 0
    segment = []
    infer(b'R')
    ring = collections.deque(maxlen=2 * RATE // FRAME)
    # 漏检取证：滚动保留最近 8 秒 PCM，响亮但未唤醒时落盘
    _miss_ring = collections.deque(maxlen=12 * RATE // FRAME)
    _miss_last = [0.0]
    _miss_loud = [0]
    _miss_quiet = [0]
    previous = None
    peak = rms = 0
    resync = getattr(next_frame, 'resync', False)
    while True:
        end, pcm = next_frame()
        if previous is not None and end != previous + FRAME:
            # 静音/丢帧导致的不连续：只记录，不中断整轮回采
            log('resync', gap=end - previous - FRAME)
            resync = False
            next_frame.resync = False
        previous = end
        peak = max(peak, audioop.max(pcm, 2))
        level = audioop.rms(pcm, 2)
        rms = max(rms, level)
        if end % (FRAME * 625) == 0:
            log('progress', end=end, peak=peak, rms_max=rms)
            peak = rms = 0
        ring.append(pcm)
        _miss_ring.append(pcm)
        if level >= 1200:
            _miss_loud[0] += 1
            _miss_quiet[0] = 0
        else:
            _miss_quiet[0] += 1
        if infer(b'K' + pcm) == b'K':
            _miss_loud[0] = 0
            log('hit', end=end)
            if follow:
                infer(b'R')  # Replay the prefix with a clean VAD.
            return end, list(ring)
        if (_miss_loud[0] >= 25 and _miss_quiet[0] >= 25
                and time.monotonic() - _miss_last[0] >= 2.0):
            _miss_last[0] = time.monotonic()
            _miss_loud[0] = 0
            _miss_quiet[0] = 0
            try:
                _mp = '/tmp/wake_miss_%d.wav' % int(time.time())
                with wave.open(_mp, 'wb') as _w:
                    _w.setnchannels(1); _w.setsampwidth(2); _w.setframerate(RATE)
                    _w.writeframes(b''.join(_miss_ring))
                log('miss_audio', path=_mp)
            except Exception:
                pass
        if not remaining and not segment:
            continue
        remaining = max(0, remaining - 1)
        state = infer(b'V' + pcm)
        window_peak = max(window_peak, level)
        if not segment:
            levels.append(level)
            floor = sorted(levels)[len(levels) // 4] if len(levels) >= 5 else 350
            threshold = max(120, int(floor * 1.65))
            loud.append(level >= threshold)
            if state == b'V' or (attempts < 2 and sum(loud) >= 4):
                energy = state != b'V'
                segment = list(ring)[-(10 + CONTEXT):]
                quiet = 0
        else:
            segment.append(pcm)
            if state == b'V':
                energy = False
            quiet = quiet + 1 if level < max(95, int(floor * 1.38)) else 0
        # Give VAD priority whenever it detects speech. A brief impulse or
        # sustained background noise must not trigger an energy-only request.
        expired = energy and len(segment) >= 5 * RATE // FRAME
        if segment and (state == b'E' or (energy and quiet >= 24) or
                        expired or len(segment) >= MAX_FRAMES):
            if energy:
                attempts += 1
            if not expired:
                log('followup_segment', detector='energy' if energy else 'vad',
                    frames=len(segment), max_rms=window_peak, threshold=threshold)
                text = follow(next_frame.padded(segment, end)) if follow else None
                if text:
                    log('followup_match')
                    return None, text
                log('followup_ignored')
            else:
                log('followup_noise')
            segment = []
            loud.clear()
            energy = False
        if not remaining and not segment:
            log('followup_end', max_rms=window_peak, energy_attempts=attempts)
            log('idle')


_last_ack = {"t": 0.0}   # 上次播放「在」的时刻，用于去重


def commands(hit, prefix, next_frame, infer, log, acknowledge=None):
    # Keep post-hit audio queued while ASR checks a wake-only segment.
    if not isinstance(next_frame, AudioFrames):
        next_frame = AudioFrames(next_frame)
    end = hit - len(prefix) * FRAME
    deadline = hit + int(WAKE_TIMEOUT_S * RATE)
    ack_done = False        # 本次唤醒是否已应答过（防死循环）
    pre = collections.deque(maxlen=8 + CONTEXT)
    segment = []
    pending = collections.deque(prefix)
    while True:
        if pending:
            end += FRAME
            pcm = pending.popleft()
        else:
            pos, pcm = next_frame()
            if end is None:
                # The mic was deliberately gated during the spoken prompt.
                deadline = pos - FRAME + int(WAKE_TIMEOUT_S * RATE)
            elif pos != end + FRAME:
                log("resync", gap=pos - end - FRAME)
            end = pos
        # 连续唤醒：等待命令期间也持续检测唤醒词，命中立即重播并重置窗口
        if infer(b'K' + pcm) == b'K':
            now = time.monotonic()
            if now - _last_ack["t"] < 1.5:
                # 1.5 秒内重复命中：视为同一次唤醒的余音，不重播
                log('rehit_suppressed', gap=round(now - _last_ack["t"], 2))
                infer(b'R')
                segment = []
                pre.clear()
                continue
            log('rehit')
            if acknowledge:
                acknowledge(force=True)
                _last_ack["t"] = now
            ack_done = True
            infer(b'R')
            deadline = end + int(WAKE_TIMEOUT_S * RATE)
            segment = []
            pre.clear()
            continue
        state = infer(b'V' + pcm)
        if not segment:
            pre.append(pcm)
            if state == b'V':
                segment = list(pre)
                pre.clear()
        else:
            segment.append(pcm)
        if segment and (state == b'E' or len(segment) >= MAX_FRAMES):
            start = end - len(segment) * FRAME
            # Silero emits the endpoint after ~500 ms of silence. An overlapping
            # segment ending before 480 ms has no sustained post-hit speech.
            # Keep listening for the next phrase instead of treating the wake
            # transcript (sometimes a homophone) as a question.
            if start <= hit and 0 < end - hit < 15 * FRAME:
                log('wake_only', end=end)
            elif end > hit:
                log('command_asr', start=start, end=end)
                yield next_frame.padded(segment, end)
            segment = []
        # 本次唤醒只应答一次（ack_done 防死循环）
        if (not segment and acknowledge and not ack_done
                and not next_frame.pending and end >= hit + 12 * FRAME):
            if acknowledge(force=True):
                ack_done = True
                _last_ack["t"] = time.monotonic()
                pre.clear()
                infer(b'R')
        if not segment and end >= deadline:
            log('timeout', end=end)
            return


WAKE_COUNT = {"n": 0, "last": 0.0}   # 连续唤醒计数（60 秒内累加）


def _ack_wav():
    """每次唤醒都回「在」。生成的文件优先，否则回退 ack.wav。"""
    import os as _os
    now = time.monotonic()
    if now - WAKE_COUNT["last"] > 60:
        WAKE_COUNT["n"] = 0
    WAKE_COUNT["last"] = now
    WAKE_COUNT["n"] += 1
    # 播报用的 wav 文件名（预先合成在 tts_mem）
    try:
        import fast_tts
        word = "我在"   # 用户定稿：「在」被 Piper 读出拖音，改用「我在」
        k = fast_tts._key(word) + ".wav"
        # 优先原速快速应答目录，再查 1.20 倍速目录
        for d in ("/data/ai_cpe/tts_mem_fast", "/data/ai_cpe/tts_mem"):
            fp = _os.path.join(d, k)
            if _os.path.exists(fp):
                return fp, word
    except Exception:
        pass
    return None, ""


def play_ack(device, muted, caught_up, log, frames=None, force=False):
    # force=True 时不检查队列（连续唤醒场景，队列里必然有积压帧）
    if not force and not caught_up():
        return False
    # 不静音麦克风：ack 只 0.5 秒，静音会导致漏掉紧接着的唤醒词
    try:
        _fp, _word = _ack_wav()
        _target = _fp if _fp else str(ROOT / 'ack.wav')
        # 连续播放时声卡可能还没释放，短暂等待后重试一次
        rc = None
        for attempt in (0, 1):
            r = subprocess.run(['aplay', '-q', '-D', device, _target],
                               capture_output=True, timeout=5)
            rc = r.returncode
            if rc == 0:
                break
            if attempt == 0:
                err = (r.stderr or b'')[:80].decode('utf-8', 'replace')
                log('ack_retry', rc=rc, err=err)
                time.sleep(0.15)
        if rc == 0:
            log('ack_played', word=_word, nth=WAKE_COUNT["n"])
            time.sleep(.12)
        else:
            log('ack_failed', rc=rc)
    except (OSError, subprocess.SubprocessError) as exc:
        log('ack_failed', error=type(exc).__name__)
    finally:
        # 静音期间丢帧，恢复后帧号会跳变 → 标记一次重同步
        if frames is not None:
            try:
                frames.resync = True
            except Exception:
                pass
    return True


@contextmanager
def feedback(log):
    led = Path('/sys/class/leds/5g_evb_voice/brightness')
    old = None
    try:
        old = led.read_text().strip()
        led.write_text('1' if old == '0' else '0')
        log('led_write')
    except OSError:
        log('led_failed')
    try:
        yield
    finally:
        if old is not None:
            try:
                led.write_text(old)
            except OSError:
                log('led_restore_failed')


def recognize(va, pcm):
    with tempfile.NamedTemporaryFile(dir='/tmp', suffix='.wav') as f:
        with wave.open(f.name, 'wb') as out:
            out.setparams((1, 2, RATE, 0, 'NONE', ''))
            out.writeframes(pcm)
        return command_text(va.transcribe_paraformer(f.name))


def spoken_calculation(expression, value):
    digits = '零一二三四五六七八九'
    operations = {'+': '加', '-': '减', '*': '乘以', '/': '除以'}
    result = str(value)
    if re.fullmatch(r'-?[0-9](?:[.][0-9]+)?', result):
        result = result.translate(str.maketrans('0123456789-.', digits + '负点'))
    elif re.fullmatch(r'1[0-9]', result):
        result = '十' + (digits[int(result[1])] if result[1] != '0' else '')
    # Repeat both operands only when there is no ambiguity about precedence.
    pair = re.fullmatch(r'([0-9])([+*/-])([0-9])', expression)
    if pair:
        left, op, right = pair.groups()
        return digits[int(left)] + operations[op] + digits[int(right)] + '等于' + result + '。'
    return '答案是' + result + '。'


def model_reply(text, mode_query=False):
    # Same live configuration and provider selection as the 18098 dashboard.
    # Never send PCM, a fallback prompt or an unsupported device action.
    try:
        import llm_gateway as gateway
    except ImportError:
        return '模型服务未安装，报时和计算仍可使用。'
    try:
        mode = gateway.get_mode()
    except (gateway.ModelError, OSError):
        return '暂时无法读取模型设置。'
    if mode_query:
        return '当前是' + gateway.LABELS[mode] + '。'
    if mode == 'cpu-local':
        return '这个问题我还不会。你可以问我时间、日期或算术。'
    try:
        answer, _ = gateway.ask_meta(text, timeout=12)
    except (gateway.ModelError, OSError, ValueError):
        return gateway.LABELS[mode] + '暂时无法回答，请稍后再试。'
    return (answer or '').strip()[:100] or '没有收到回答，请再试一次。'


def bulb_action(text):
    verb = r'(打开|开启|开|关掉|关闭|关上|关)'
    lamp = r'(?:电灯|灯泡|灯|台灯)'
    text = re.sub(r'^(?:请|麻烦|帮我|给我|你)+', '', text)
    text = re.sub(r'(?:一下|吧|好不好|好吗)$', '', text)
    match = re.fullmatch(verb + r'(?:一下|个|一下子)?' + lamp, text)
    if not match:
        match = re.fullmatch(r'(?:把|将)?' + lamp + verb, text)
    if match:
        return 'off' if '关' in match[1] else 'on'
    if re.fullmatch(lamp + r'(?:的?状态|亮着吗|开着吗|开了吗|关了吗)', text):
        return 'status'


def lamp_keyword(infer, pcm):
    # Replay on a separate decoder, keeping standby KWS and live VAD intact.
    infer(b'L')
    hits = set()
    for pos in range(0, len(pcm), 2 * FRAME):
        value = infer(b'B' + pcm[pos:pos+2*FRAME].ljust(2*FRAME, b'\0'))
        if value in (b'O', b'F'):
            hits.add(value)
    if len(hits) == 1:
        return 'on' if b'O' in hits else 'off'


def read_command(va, pcm, log, infer=None):
    text = recognize(va, pcm)
    log('asr_text', text=text, n=len(pcm))
    if text and va.is_garbage(text):
        log('asr_rejected', reason='repetition')
        return ''
    # ---- 噪声过滤：误转写的碎片不送大模型 ----
    _t = (text or '').strip()
    if _t:
        # 1) 纯英文单词（ASR 偶发把中文音转英文）
        if re.fullmatch(r'[A-Za-z]{1,15}', _t):
            log('asr_rejected', reason='english_noise', text=_t)
            return ''
        # 2) 重复碎片（好的好的我的我的）
        if re.search(r'(.{1,3})\1{1,}', _t) and len(_t) <= 20:
            log('asr_rejected', reason='repeat_fragment', text=_t)
            return ''
        # 3) 无中文无数字
        if not re.search(r'[\u4e00-\u9fff0-9]', _t):
            log('asr_rejected', reason='no_content', text=_t)
            return ''
        # 4) 极短且无提问/命令特征
        _ask = re.search(r'(吗|呢|什么|怎么|多少|几点|几号|哪里|哪|谁|为什么|'
                         r'开|关|查|看|播|放|停|来|去|设|定|提醒|叫|说)', _t)
        _cn = len(re.findall(r'[\u4e00-\u9fff]', _t))
        if _cn < 3 and not _ask and not re.search(r'[0-9]', _t):
            log('asr_rejected', reason='too_short_no_intent', text=_t)
            return ''
    if bulb_action(text) or len(pcm) > RATE * 2 * 3:
        return text
    # Only explicit near-command patterns can be repaired. A keyword
    # embedded in a longer sentence (including a negative) grants nothing.
    hint = re.fullmatch(
        r'(?:开|关)灯灯+|台灯|灯泡?|开等|开登|关方|k[eai]+down|guandeng|kaideng|'
        r'[开关]灯[啊嗯]|[开关](?:do)?down|(?:打|把|关|开|台)?灯(?:泡)?(?:嗯|啊|开|关角|关掉|呀)', text, re.I)
    # Paraformer occasionally switches languages on noisy short Chinese
    # commands. Check acoustics before treating those as a new topic.
    if text and not hint and not re.fullmatch(r'[a-z]{2,12}', text, re.I):
        return text
    if not infer:
        return '灯' if hint else text
    direction = lamp_keyword(infer, pcm)
    if not hint and not direction:
        if not text:
            log('asr_rejected', reason='empty')
        return text
    trim = CONTEXT * FRAME * 2
    alt = recognize(va, pcm[trim:-trim]) if len(pcm) > 3 * trim else ''
    action = bulb_action(alt)
    # Require a matching verb, acoustic keyword and an exact second ASR.
    # A bare noun like 台灯 never authorizes a switch.
    verb = {'开': 'on', '关': 'off'}.get(text[:1])
    agreed = bool(direction and direction == action == verb)
    log('short_retry', keyword=direction or 'none', agreed=agreed)
    return alt if agreed else '灯'


def followup_text(va, pcm, log=lambda *a, **kw: None, infer=None):
    text = read_command(va, pcm, log, infer)
    if not text:
        return ''
    if bulb_action(text) or text == '灯':
        return text
    if re.fullmatch(r'(?:现在)?(?:几点了?|几点钟|几月几号|星期几)', text):
        return text
    if re.fullmatch(r'[零一二三四五六七八九十百千万两点0-9.]+(?:加|减|乘以?|除以?|[+*/-])[零一二三四五六七八九十百千万两点0-9.]+(?:等于几|等于多少|是多少)?', text):
        return text
    city = va.extract_city(text)
    # 容错：ASR 常把「天气」听成「天汽/天启/天器/天齐」，归一后再匹配
    norm = (text.replace('天汽', '天气').replace('天启', '天气')
                .replace('天器', '天气').replace('天齐', '天气'))
    if city and re.fullmatch(r'(?:今天|现在)?' + re.escape(city) +
                             r'(?:市)?(?:今天|现在)?(?:什么天气|天气怎么样|天气如何|天气|几度|气温多少)', norm):
        return norm
    # 未报城市名时用默认城市（例如「今天天气怎么样」）
    if not city and re.fullmatch(
            r'(?:今天|现在)?(?:的)?(?:什么天气|天气怎么样|天气如何|天气|几度|气温多少)', norm):
        log('weather_default_city', city=getattr(va, 'DEFAULT_CITY', '上海'))
        return norm
    if city and re.fullmatch(r'(?:今天|现在)?' + re.escape(city) + r'(?:什么天|天气怎|天气怎么)', text):
        log('clarify', reason='partial_weather')
        return REPEAT
    return ''


REPEAT = object()


def weather(va, city, text, log):
    if any(w in text for w in ('明天', '后天', '昨天', '周末', '预报', '下周')):
        return '我目前只能查现在的天气。'
    if not city:
        return '请说城市名和天气，比如上海天气。'
    try:
        import llm_gateway
        if llm_gateway.get_mode() != 'hermes':
            return '当前模式未启用联网天气。'
        return va.get_weather_now(city) or '暂时查不到天气。'
    except Exception as exc:
        log('weather_failed', error=type(exc).__name__)
        return '暂时查不到天气。'


def reply(va, text, log=lambda *args, **kwargs: None, followup=False):
    if text is REPEAT:
        return '请再说一遍。'
    text = command_text(text)
    if not text:
        return ''
    action = bulb_action(text)
    if action:
        log('route', route='bulb_' + action)
        return va.dispatch('DEVICE_CONTROL', {'tool': 'control_bulb', 'action': action}, text)[0]
    if '灯' in text or text in ('开等', '开登'):
        log('route', route='clarify_bulb')
        return '请说打开灯或关灯。'
    if re.fullmatch(r'(?:你|小皮)?(?:是|叫)(?:谁|什么名字)|(?:请)?介绍(?:一下)?你?自己', text):
        return '我是小皮，你的智能音箱助手。'
    if text in ('你能做什么', '你会什么', '你有什么功能', '帮助'):
        return '我会报时、查日期、做计算，还能控制灯光。'
    if text in ('你在吗', '在吗', '能听到吗', '能听见吗'):
        return '我在，请说。'
    if re.fullmatch(r'(?:你|现在|当前|你现在|你当前|目前|你目前)?(?:是|用的?是?|使用的?是?)?(?:什么|哪种|哪个|哪一个|啥)?(?:大模型模式|模型模式|模式|大模型|模型)(?:呢|啊|吗)?', text):
        return model_reply(text, mode_query=True)
    if any(w in text for w in va.EXIT_WORDS):
        return '好的，我休息了'
    if text in va.WORK_WORDS:
        return '好的，开始工作'
    intent, slots = va.classify(text)
    log('route', route=intent)
    if followup and intent not in ('LOCAL_DATE_TIME', 'LOCAL_CALCULATOR', 'WEATHER'):
        return ''
    if intent == 'LOCAL_DATE_TIME':
        return va.get_time_now(text)
    if intent == 'LOCAL_CALCULATOR':
        value = va.safe_calc(slots['expr'])
        if value is None:
            return '这道算式无法计算，请再说一遍。'
        return spoken_calculation(slots['expr'], value)
    if intent == 'DEVICE_CONTROL' and slots.get('tool') == 'control_bulb':
        return '请说打开灯或关灯。'
    if intent == 'EMPTY':
        return ''
    if intent == 'LLM_OR_HERMES':
        return model_reply(text)
    if intent == 'WEATHER':
        return weather(va, slots.get('city'), text, log)
    if intent == 'STOCK_QUOTE':
        return '这项实时查询暂时不可用。'
    return '这项操作暂时不支持。'


def level_speech(data, rate):
    # Adjust the whole utterance once, preserving dynamics and peak headroom.
    step = 2 * (rate // 50)
    peak = audioop.max(data, 2)
    if peak < 300:
        return data
    levels = [audioop.rms(data[i:i+step], 2) for i in range(0, len(data), step)]
    active = [v for v in levels if v > max(100, peak // 50)]
    if not active:
        return data
    rms = (sum(v*v for v in active) / len(active)) ** .5
    return audioop.mul(data, 2, min(24500 / peak, 3.0, 3100 / rms))


def write_voice(target, data, rate=RATE):
    with wave.open(str(target), 'wb') as out:
        out.setparams((1, 2, rate, 0, 'NONE', ''))
        out.writeframes(data)


def phrase_audio(answer, target):
    # Only exact, validated values may select a local fragment.
    clock = re.fullmatch(r'现在是(早上|上午|下午|晚上|凌晨)([0-9]{1,2})点([0-9]{1,2})分', answer)
    weather = re.fullmatch(r'(上海)现在([一-鿿]{1,6})，(-?[0-9]{1,2})度', answer)
    if clock:
        period, hour, minute = clock.groups()
        if not (1 <= int(hour) <= 12 and 0 <= int(minute) < 60):
            return None
        hour24 = int(hour) % 12 + (12 if period in ('下午','晚上') else 0)
        names = ['h%02d' % hour24]
        if int(minute):
            names.append('m%02d' % int(minute))
        pause = 0
        source = 'clock_voice'
    elif weather:
        city, sky, temp = weather.groups()
        names = [city + sky, 't%d' % int(temp)]
        pause = 120
        source = 'weather_voice'
    else:
        return None
    parts = []
    try:
        for name in names:
            with wave.open(str(ROOT / 'phrases' / (name + '.wav')), 'rb') as src:
                if src.getparams()[:3] != (1, 2, RATE):
                    return None
                raw = src.readframes(src.getnframes())
                if len(raw) != src.getnframes()*2 or audioop.max(raw, 2) < 300:
                    return None
                parts.append(raw)
    except (OSError, EOFError, wave.Error):
        return None
    gap = bytes(2 * RATE * pause // 1000)
    write_voice(target, gap.join(parts) + bytes(3200))
    return source


def time_audio(va, answer, target):
    # Use the same clip numbering as voice_assistant.play_time_fast.
    match = re.fullmatch(r'现在是(早上|上午|下午|晚上|凌晨)([0-9]+)点([0-9]+)分', answer)
    if not match or not getattr(va, 'TIME_CLIP_DIR', None):
        return False
    period, hour, minute = match.groups()
    hour, minute = int(hour), int(minute)
    if not (1 <= hour <= 12 and 0 <= minute < 60):
        return False
    first = {'早上': 1, '上午': 1, '下午': 2, '晚上': 3, '凌晨': 4}[period]
    pieces = []
    try:
        for index in (first, 4 + hour, 17 + minute):
            path = Path(va.TIME_CLIP_DIR) / ('%03d.wav' % index)
            with wave.open(str(path), 'rb') as src:
                if src.getparams()[:3] != (1, 2, 16000):
                    return False
                raw = src.readframes(src.getnframes())
                if audioop.max(raw, 2) < 300:
                    return False
                pieces.append(va._trim_frames(raw))
    except (OSError, EOFError, wave.Error):
        return False
    with wave.open(target, 'wb') as out:
        out.setparams((1, 2, 16000, 0, 'NONE', ''))
        out.writeframes(bytes(1600).join(pieces))
    return True


def play_local(va, answer, frame_fn=None, infer=None, on_wake=None):
    """frame_fn/infer/on_wake 给出时，播放期间检测唤醒词并支持打断。"""
    # ---- 快速路径：片段拼接（动态内容 0ms，不用实时合成）----
    if _clip is not None and os.environ.get("VOICE_CLIP_FAST", "0") == "1":
        try:
            if _clip.speak_dynamic(answer):
                return "clip_join"
        except Exception:
            pass
    prompt = {'已发送开灯指令。': 'on', '已发送关灯指令。': 'off',
              '请说打开灯或关灯。': 'confirm', '暂时查不到天气。': 'err',
              '请再说一遍。': 'repeat'}.get(answer)
    def _play(path, tmo):
        """统一播放入口：带帧源时走可中断播放。"""
        if _play_int and frame_fn is not None and infer is not None:
            return _play_int(va.PLAY_DEV, path, infer, frame_fn, on_wake, timeout=tmo)
        subprocess.run(['aplay', '-q', '-D', va.PLAY_DEV, str(path)],
                       check=True, timeout=tmo)
        return 'played'

    if prompt and (ROOT / 'prompts' / (prompt + '.wav')).is_file():
        _play(ROOT / 'prompts' / (prompt + '.wav'), 8)
        return 'prompt_' + prompt
    if re.fullmatch(r'[零一二三四五六七八九]加[零一二三四五六七八九]等于[零一二三四五六七八九十]{1,2}。', answer):
        clip = ROOT / 'sums' / (answer + '.wav')
        if clip.is_file():
            _play(clip, 8)
            return 'sum_clip'
    with tempfile.TemporaryDirectory(dir='/tmp') as directory:
        target = str(Path(directory) / 'answer.wav')
        source = phrase_audio(answer, target)
        if not source and time_audio(va, answer, target):
            source = 'time_clip'
        if not source:
            ok, _ = va.local_synthesize(answer, target, timeout=25)
            if not ok:
                raise IOError('local synthesis failed')
            source = 'synthesis'
            with wave.open(target, 'rb') as src:
                if src.getparams()[:2] == (1, 2):
                    rate = src.getframerate()
                    data = src.readframes(src.getnframes())
                    target = str(Path(directory) / 'balanced.wav')
                    write_voice(target, level_speech(data, rate), rate)
        _play(target, 25)
        return source


try:
    sys.path.insert(0, "/data/ai_cpe")
    import voice_state as _vs
except Exception:
    _vs = None

try:
    from barge_in import play_interruptible as _play_int
except Exception:
    _play_int = None

try:
    import clip_speak as _clip
except Exception:
    _clip = None


def _set_state(st, detail=""):
    if _vs:
        try:
            _vs.set_state(st, detail)
        except Exception:
            pass


def run(va):
    va.SHERPA_WS = 'ws://127.0.0.1:6006'
    va.SG_NLU_URL = ""
    import local_tts
    local_tts.TTS_ENGINE = "piper"  # The legacy module reads its setting at import time.
    va.PLAY_DEV = os.getenv("PLAY_DEV", "plughw:CARD=J710,DEV=0")
    os.environ.update(TTS_OUTPUT='local', VOICE_TTS_ENGINE='piper', TTS_BACKEND='local')
    args = model_args(ROOT / 'model' if (ROOT / 'model').is_dir() else va.KWS_DIR, os.getenv("VOICE_KWS_THRESHOLD", "0.15"))
    glibc = '/data/ai_cpe/glibc'
    cmd = [glibc + '/ld-linux-aarch64.so.1', '--library-path',
           str(ROOT / 'sherpa_onnx/lib') + ':' + glibc, str(ROOT / 'wake_worker')] + args
    faults = 0
    epoch = 0

    def log(event, **fields):
        va.vlog('stream_' + event, monotonic=time.monotonic(), epoch=epoch, **fields)

    log('config', version='1.1.9', device=va.REC_DEV, params=args[-3:], sherpa='1.13.4',
        hashes={Path(f).name: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in args[:-3]})
    fault_since = None
    _set_state("sleep", "待机，等待唤醒词")
    while True:
        try:
            with worker(cmd) as infer, capture(va.REC_DEV) as (get, discard, muted, caught_up):
                _frames_holder = {"f": None}

                def acknowledge(force=False):
                    return play_ack(va.PLAY_DEV, muted, caught_up, log,
                                    _frames_holder["f"], force=force)

                epoch += 1
                # Confirm capture is advancing before announcing recovery.
                first = get()
                if fault_since is not None:
                    log('recovered', seconds=time.monotonic() - fault_since)
                    fault_since = None
                initial = collections.deque([first])
                follow = None
                while True:
                    log('followup' if follow else 'idle')
                    _set_state("sleep", "等待唤醒词" if not follow else "等待追问")
                    # 追问窗口也显示待唤醒
                    def receive():
                        return initial.popleft() if initial else get()
                    frames = AudioFrames(receive)
                    _frames_holder["f"] = frames
                    _was_follow = follow
                    hit, prefix = listen(frames, infer, log, follow)
                    follow = None          # 无论结果如何都清空追问态
                    if hit is None and prefix is None:
                        # 超时/静默退出：回到待唤醒
                        _set_state("sleep", "静默超时，回到待唤醒")
                    if hit is not None:
                        _set_state("asr", "已唤醒，识别中")
                    follow = None
                    text = ''
                    if hit is None:
                        text = prefix
                    else:
                        with feedback(log):
                            for pcm in commands(hit, prefix, frames, infer, log, acknowledge):
                                _set_state("asr", "识别命令中")
                                text = read_command(va, pcm, log, infer)
                                if text:
                                    break
                                log('unrecognized')
                                text = ''
                    if text:
                        # 不静音：播放期间继续采集，才能被「你好小皮」打断
                        try:
                            discard()
                            log('executing')
                            _set_state("thinking", "思考/查询中")

                            # 思考/合成期间也持续读帧检测唤醒词
                            _think_barge = {"v": False}
                            _res = {"answer": None, "err": None}

                            def _do_reply():
                                try:
                                    _res["answer"] = reply(va, text, log,
                                                           followup=hit is None)
                                except Exception as e:
                                    _res["err"] = e

                            _th = threading.Thread(target=_do_reply, daemon=True)
                            _th.start()
                            _t0 = time.monotonic()
                            while _th.is_alive():
                                if time.monotonic() - _t0 > 60:
                                    break
                                try:
                                    _e, _pcm = get()
                                except Exception:
                                    break
                                if _pcm and infer(b'K' + _pcm) == b'K':
                                    log('barge_in_thinking')
                                    _think_barge["v"] = True
                                    infer(b'R')
                                    try:
                                        play_ack(va.PLAY_DEV, muted, caught_up,
                                                 log, None, force=True)
                                    except Exception:
                                        pass
                                    break
                            _th.join(timeout=2)
                            if _think_barge["v"]:
                                text = ''
                                hit = None
                                answer = None
                            elif _res["err"]:
                                raise _res["err"]
                            else:
                                answer = _res["answer"]
                            if answer:
                                _set_state("speaking", "播报中")

                                _barged = {"v": False}

                                def _on_wake():
                                    """播放中被唤醒：停播 + 立刻应答「在」+ 回到待唤醒。"""
                                    _barged["v"] = True
                                    log('barge_in')
                                    _set_state("asr", "播放中被打断，识别中")
                                    infer(b'R')
                                    # 立刻播「在」，让用户知道打断了
                                    try:
                                        play_ack(va.PLAY_DEV, muted, caught_up,
                                                 log, None, force=True)
                                    except Exception:
                                        pass

                                source = play_local(va, answer,
                                                    frame_fn=get,
                                                    infer=infer,
                                                    on_wake=_on_wake)
                                log('played', source=source,
                                    barged=_barged["v"])
                                if _barged["v"]:
                                    # 被打断：不追问，回到待唤醒
                                    text = ''
                                    hit = None
                                elif text is REPEAT or not any(w in text for w in va.EXIT_WORDS):
                                    follow = lambda pcm: followup_text(va, pcm, log, infer)
                        except Exception as exc:
                            log('reply_failed', error=type(exc).__name__)
                            try:
                                play_local(va, '请再说一遍。')
                                follow = lambda pcm: followup_text(va, pcm, log, infer)
                            except (OSError, subprocess.SubprocessError):
                                log('prompt_failed')
                        finally:
                            muted.clear()
                    discard()
        except (OSError, EOFError, subprocess.SubprocessError) as exc:
            if fault_since is None:
                fault_since = time.monotonic()
            faults += 1
            log('fault', count=faults, error=str(exc)[:90])
            time.sleep(2)
