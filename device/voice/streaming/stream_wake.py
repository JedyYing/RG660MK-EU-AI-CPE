"""Single-owner streaming wake path for RG660MK. PCM offsets are exclusive."""
import collections
import hashlib
import math
import array
import audioop
import os
from pathlib import Path
import queue
import re
import select
import subprocess
import tempfile
import threading
import time
import wave
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parent
FRAME = 512
RATE = 16000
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
            if result not in (b'R', b'K', b'V', b'E', b'-'):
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
            if not ready or p.stderr in ready:
                raise IOError('capture timeout or ALSA error')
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
                frames.put_nowait((end, bytes(buf)))
            buf.clear()
            if time.monotonic() - last >= 5:
                Path('/tmp/voice_hb').write_text(str(int(time.time())))
                last = time.monotonic()
    except (OSError, EOFError, queue.Full) as exc:
        stopped.error = type(exc).__name__ + ':' + str(exc)[:60]
        stopped.set()


@contextmanager
def capture(device):
    # Apply a calibrated gain only to the named C270, including after USB re-enumeration.
    gain = os.getenv('VOICE_C270_GAIN')
    if gain and 'CARD=WEBCAM,' in device and 0 <= int(gain) <= 16:
        subprocess.run(['amixer', '-c', 'WEBCAM', 'sset', 'Mic', gain],
                       check=True, timeout=3, stdout=subprocess.DEVNULL)
    frames = queue.Queue(96)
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
            yield next_frame, discard, muted
        finally:
            stopped.set()
            reader.join(1.2)


def command_text(text):
    # Preserve the decimal point in spoken arithmetic transcribed as digits.
    text = re.sub(r'[\s，。,!！?？、]', '', text or '')
    text = re.sub(r'(?<![0-9])\.|\.(?![0-9])', '', text)
    text = re.sub(r"^你好小[pP]", WAKE, text)
    while text.startswith(WAKE):
        text = text[len(WAKE):]
    if text in ("在呢", "你好小批", "你好小屁", "你好小披", "p", "P", "皮", "你好", '你好小', '小皮', '小平', '你好小平', '小屁', '你好小屁'):
        return ''
    return text


def listen(next_frame, infer, log):
    infer(b'R')
    ring = collections.deque(maxlen=2 * RATE // FRAME)
    previous = None
    while True:
        end, pcm = next_frame()
        if previous is not None and end != previous + FRAME:
            raise IOError('sample gap')
        previous = end
        if end % (FRAME * 625) == 0:
            log('progress', end=end)
        ring.append(pcm)
        if infer(b'K' + pcm) == b'K':
            log('hit', end=end)
            return end, list(ring)


def commands(hit, prefix, next_frame, infer, log):
    # Keep post-hit audio queued while ASR checks a wake-only segment.
    end = hit - len(prefix) * FRAME
    pre = collections.deque(maxlen=8)
    segment = []
    pending = collections.deque(prefix)
    while True:
        if pending:
            end += FRAME
            pcm = pending.popleft()
        else:
            pos, pcm = next_frame()
            if pos != end + FRAME:
                raise IOError('sample gap')
            end = pos
        state = infer(b'V' + pcm)
        if not segment:
            pre.append(pcm)
            if state == b'V':
                segment = list(pre)
                pre.clear()
        else:
            segment.append(pcm)
        if segment and (state == b'E' or len(segment) >= 10 * RATE // FRAME):
            start = end - len(segment) * FRAME
            if end > hit:
                log('command_asr', start=start, end=end)
                yield b''.join(segment)
            segment = []
        if not segment and end >= hit + 5 * RATE:
            log('timeout', end=end)
            return


@contextmanager
def feedback(log, device):
    # Short, low-level cue. Do not block consumption of a connected command.
    def chime():
        try:
            frames = array.array('h')
            for i in range(5760):
                envelope = min(1, i / 480, (5760 - i) / 960)
                value = int(3200 * envelope * math.sin(2 * math.pi * 880 * i / 48000))
                frames.extend((value, value))
            subprocess.run(['aplay', '-D', device, '-q', '-t', 'raw', '-f', 'S16_LE',
                            '-c', '2', '-r', '48000'], input=frames.tobytes(),
                           check=True, timeout=2)
            log('cue_played')
        except (OSError, subprocess.SubprocessError) as exc:
            log('cue_failed', error=type(exc).__name__)

    cue = threading.Thread(target=chime, daemon=True)
    cue.start()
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
        cue.join(2.2)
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


def reply(va, text):
    if any(w in text for w in va.EXIT_WORDS):
        return '好的，我休息了'
    if text in va.WORK_WORDS:
        return '好的，开始工作'
    intent, slots = va.classify(text)
    if intent == 'LOCAL_DATE_TIME':
        return va.get_time_now(text)
    if intent == 'LOCAL_CALCULATOR':
        value = va.safe_calc(slots['expr'])
        if value is None:
            return '这道算式无法计算，请再说一遍。'
        return spoken_calculation(slots['expr'], value)
    if intent == 'DEVICE_CONTROL' and slots.get('tool') == 'control_bulb':
        return va.dispatch(intent, slots, text)[0]
    return '当前为本地模式，请试试报时或计算。'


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


def play_local(va, answer):
    # Pre-rendered math only. Never persist user speech or arbitrary answers.
    if re.fullmatch(r'[零一二三四五六七八九]加[零一二三四五六七八九]等于[零一二三四五六七八九十]{1,2}。', answer):
        clip = ROOT / 'sums' / (answer + '.wav')
        if clip.is_file():
            subprocess.run(['aplay', '-q', '-D', va.PLAY_DEV, str(clip)],
                           check=True, timeout=8)
            return 'sum_clip'
    with tempfile.TemporaryDirectory(dir='/tmp') as directory:
        target = str(Path(directory) / 'answer.wav')
        fast = time_audio(va, answer, target)
        if not fast:
            ok, _ = va.local_synthesize(answer, target, timeout=25)
            if not ok:
                raise IOError('local synthesis failed')
        subprocess.run(['aplay', '-q', '-D', va.PLAY_DEV, target],
                       check=True, timeout=25)
        return "time_clip" if fast else "synthesis"


def run(va):
    va.SHERPA_WS = 'ws://127.0.0.1:6006'
    va.SG_NLU_URL = ""
    import local_tts
    local_tts.TTS_ENGINE = "piper"  # The legacy module reads its setting at import time.
    va.PLAY_DEV = os.getenv('PLAY_DEV', 'plughw:CARD=Audio,DEV=0')
    os.environ.update(TTS_OUTPUT='local', VOICE_TTS_ENGINE='piper', TTS_BACKEND='local')
    args = model_args(ROOT / 'model' if (ROOT / 'model').is_dir() else va.KWS_DIR, os.getenv('VOICE_KWS_THRESHOLD', '0.25'))
    glibc = '/data/ai_cpe/glibc'
    cmd = [glibc + '/ld-linux-aarch64.so.1', '--library-path',
           str(ROOT / 'sherpa_onnx/lib') + ':' + glibc, str(ROOT / 'wake_worker')] + args
    faults = 0
    epoch = 0

    def log(event, **fields):
        va.vlog('stream_' + event, monotonic=time.monotonic(), epoch=epoch, **fields)

    log('config', device=va.REC_DEV, params=args[-3:], sherpa='1.13.4',
        hashes={Path(f).name: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in args[:-3]})
    fault_since = None
    while True:
        try:
            with worker(cmd) as infer, capture(va.REC_DEV) as (get, discard, muted):
                epoch += 1
                # Confirm capture is advancing before announcing recovery.
                first = get()
                if fault_since is not None:
                    log('recovered', seconds=time.monotonic() - fault_since)
                    fault_since = None
                initial = collections.deque([first])
                while True:
                    log('idle')
                    def receive():
                        return initial.popleft() if initial else get()
                    hit, prefix = listen(receive, infer, log)
                    text = ''
                    with feedback(log, va.PLAY_DEV):
                        for pcm in commands(hit, prefix, get, infer, log):
                            text = recognize(va, pcm)
                            if text and not va.is_garbage(text):
                                break
                            text = ''
                    if text:
                        muted.set()
                        try:
                            discard()  # Abort before dispatch if capture failed during ASR.
                            log('executing')
                            answer = reply(va, text)
                            if answer:
                                source = play_local(va, answer)
                                log('played', source=source)
                        except Exception as exc:
                            log('reply_failed', error=type(exc).__name__)
                        finally:
                            time.sleep(.8)
                            muted.clear()
                    discard()
        except (OSError, EOFError, subprocess.SubprocessError) as exc:
            if fault_since is None:
                fault_since = time.monotonic()
            faults += 1
            log('fault', count=faults, error=str(exc)[:90])
            time.sleep(2)
