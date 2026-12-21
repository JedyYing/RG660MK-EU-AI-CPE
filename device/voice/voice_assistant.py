#!/data/hermes/venv/bin/python
# -*- coding: utf-8 -*-
"""RG660MK 智能音箱语音对话助手（三路分流）
唤醒"你好小皮" -> 录音(绿联mic) -> whisper ASR -> 分流 -> TTS(3.5mm耳机口)
分流:
  1. 时间/日期    -> 本地即刻回答（不调 LLM/Hermes）
  2. 天气/灯泡/拍照 -> LLM function calling 工具查询，快速播报
  3. 复杂问题      -> 投递 Hermes，先播"请稍等"
"""
import os, subprocess, sys, time, math, wave, struct, json, urllib.request, urllib.parse, asyncio, datetime
import re, threading, itertools, hashlib, tempfile

os.environ.setdefault("HOME", "/data/hermes/home")

# 新疆口音近音纠错 + 热词偏置（设计《新疆口音识别优化 V1.0》§6.1/§6.3）。
# accent_correct.py 与本脚本同目录；缺失时口音优化整体降级为不启用，主链路照常。
try:
    import accent_correct
except ImportError:
    accent_correct = None

# 轻量 NLU：同义词、模糊匹配、ASR 纠错、置信度。
try:
    import nlu
except ImportError:
    nlu = None

# 小型意图+槽位模型（高置信度才接管规则未命中的句子）
try:
    from tiny_nlu.nlu_model import SmallNLU
    _small_nlu = SmallNLU()
except Exception as _e:
    _small_nlu = None
    print("[NLU_MODEL] unavailable: %s" % type(_e).__name__, flush=True)

# 真 VAD 语音端点检测（流式、说完即停）。vad.py 与本脚本同目录；
# 缺失时回退到固定时长录音 record()，保证降级环境也能跑。
try:
    import vad
except ImportError:
    vad = None

# 增强 VAD（2026-12-10）：自适应噪声底 + 谱平坦度，用于命令端点。
# 文档 V1.1 第 5 页要求换 Silero，但本机 sherpa-onnx 无 VAD 接口、
# aarch64+OpenWrt 上 onnxruntime 无可装 wheel，故先用多特征 VAD 顶上，
# 把 RMS+ZCR 的误触发压下去；vad_model 可得时只需替换 vad_adaptive.detect()。
try:
    import vad_adaptive
except ImportError:
    vad_adaptive = None

sys.path.insert(0, "/data/ai_cpe")
from local_tts import synthesize as local_synthesize  # noqa: E402
try:
    import fast_tts  # noqa: E402  播报优化：内存缓存 + 分句流水线
except Exception as _e:
    fast_tts = None
    print("[FAST-TTS] 未启用: %s" % _e, flush=True)
try:
    import voice_state as _vs  # noqa: E402  智能音箱状态（供看板读取）
except Exception:
    _vs = None

# ---- 路径与设备 ----
WHISPER = "/data/ai_cpe/whisper/whisper-cli"
WHISPER_LIB = "/data/ai_cpe/whisper/lib"
MODEL = "/data/ai_cpe/whisper/models/ggml-base.bin"
MPG123 = "/data/ai_cpe/bin/mpg123"
BULB = "/data/ai_cpe/smarthome.py"
SNAPSHOT = "/data/ai_cpe/hermes/home/diag/rg660mk_c270_snapshot"
VISION = "/data/ai_cpe/vision_control.py"
PIPELINE = "/data/ai_cpe/hermes/home/photo_pipeline.py"
BT_PLAY_URL = os.environ.get("BT_PLAY_URL", "http://172.25.25.240:7020/play")
FACE_RECOG = "/data/ai_cpe/face_recognize.py"
REC_DEV = os.environ.get("REC_DEV", "plughw:CARD=WEBCAM,DEV=0")
PLAY_DEV = os.environ.get("PLAY_DEV", "plughw:CARD=J710,DEV=0")

# ---- LLM ----
# 2026-10-24：qlitellm.phicotek.com 持续 502（实测），改用可用网关 ai.phicotek.com
LLM_URL = os.environ.get("VOICE_LLM_URL", "https://ai.phicotek.com/api/llmrouter/v1/chat/completions")
LLM_MODEL = os.environ.get("VOICE_LLM_MODEL", "deepseek-v4-flash")
VOICE = "zh-CN-XiaoxiaoNeural"

# ---- 参数 ----
RATE = 48000
LISTEN_SECS = 5
RMS_THRESHOLD = 200
# 用户 2026-11-06 定稿的交互：喊一次“你好小皮”进入连续对话，任意话题多轮，
# 直到说“小皮休息”退出。ACTIVE_TIMEOUT 只作为长期无人说话时的兜底退出（默认 10 分钟）。
ACTIVE_TIMEOUT = int(os.environ.get("VOICE_ACTIVE_TIMEOUT", "600"))
FOLLOWUP_TURNS = int(os.environ.get("VOICE_FOLLOWUP_TURNS", "-1"))   # -1 = 无限轮

# ---- 结构化语音日志（2026-11-02）：排查不再依赖 logread 的几分钟缓冲 ----
VOICE_LOG = os.environ.get("VOICE_LOG", "/data/ai_cpe/logs/voice.jsonl")


def vlog(kind, **kw):
    try:
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind}
        rec.update(kw)
        line = json.dumps(rec, ensure_ascii=False)
        os.makedirs(os.path.dirname(VOICE_LOG), exist_ok=True)
        try:
            if os.path.getsize(VOICE_LOG) > 5 * 1024 * 1024:
                os.replace(VOICE_LOG, VOICE_LOG + ".1")
        except OSError:
            pass
        with open(VOICE_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

ASR_TIMEOUT = 8
# 热词 prompt 开关（whisper --prompt）：默认关。2026-09-20 晚真机 A/B 证据：
# 全量热词 prompt 会把含混的真实语音解码成热词碎片（"你好小皮"→"阿梅，鲁，河田"），
# 且每次转写固定 +2.2s（约基线2倍）。待真实口音命令录音 A/B 通过后再启用（VOICE_ASR_PROMPT=1）。
ASR_HOTWORD_PROMPT = os.environ.get("VOICE_ASR_PROMPT", "0") == "1"

# ---- ASR 引擎（whisper | paraformer）----
# 2026-09-21 新增：Paraformer（sherpa-onnx-offline + glibc 陪跑）作为可切换引擎。
# 默认 whisper 不变；切换：VOICE_ASR_ENGINE=paraformer（详见 麦克风切换与唤醒验证记录_20260921.md）。
ASR_ENGINE = os.environ.get("VOICE_ASR_ENGINE", "paraformer")  # 2026-11-05: whisper-cli/模型丢失，切常驻 paraformer(:6006)
SHERPA_GLIBC = "/data/ai_cpe/glibc/ld-linux-aarch64.so.1"
SHERPA_LIB = "/data/ai_cpe/glibc"
SHERPA_BIN = "/data/ai_cpe/sherpa-onnx/bin/sherpa-onnx-offline"
SHERPA_MODEL = os.environ.get("VOICE_SHERPA_MODEL",
                              "/data/ai_cpe/sherpa-onnx/paraformer-zh-small/model.int8.onnx")
SHERPA_TOKENS = os.environ.get("VOICE_SHERPA_TOKENS",
                               "/data/ai_cpe/sherpa-onnx/paraformer-zh-small/tokens.txt")
SHERPA_THREADS = os.environ.get("VOICE_SHERPA_THREADS", "2")
SHERPA_TIMEOUT = int(os.environ.get("VOICE_SHERPA_TIMEOUT", "30"))
# 常驻识别服务（sherpa-onnx-offline-websocket-server，由 /etc/init.d/sherpa-asr 管理）
SHERPA_WS = os.environ.get("VOICE_SHERPA_WS", "ws://127.0.0.1:6006")
TTS_TIMEOUT = 60   # 2026-10-24：本地 piper 合成，长句可达 30s+（原 edge-tts 5s）
TTS_TRIES = int(os.environ.get("VOICE_TTS_TRIES", "3"))   # 2026-10-08: edge-tts 端点偶发连接重置，多试几次再降级
TTS_CACHE = os.environ.get("VOICE_TTS_CACHE", "/data/ai_cpe/tts_cache")
FAST_TIMEOUT_TEXT = "这次处理有点慢，请再试一次。"
CACHED_SPEECH = {"在呢，请说", "我在听，请说", "请再说一下，我没听清",
                 # 2026-11-06：唤醒应答/常用短句必须命中缓存，否则每次现合成 3s+
                 "在呢", "我在听", "好的", "好的，开始工作", "好的，我休息了",
                 "好的，再见", "好的，先不打扰你了", "我走神了，再说一次", "2",
                 "已发送开灯指令。", "已发送关灯指令。",
                 "灯泡离线了，请检查灯泡电源和网络连接。", FAST_TIMEOUT_TEXT,
                 "天气服务暂时连接失败，请稍后再试。",
                 "行情服务暂时连接失败，请稍后再试。",
                 "没有找到这只股票，请换一个名称或代码。"}
WAKE_WORDS = ["小皮", "下皮", "小屁", "下屁", "小批", "小披", "小pipi", "你好小皮", "小皮皮", "下题",
              "小提", "下提", "小陈", "小晨", "小成", "小城"]
EXIT_WORDS = ["休息", "睡觉", "退下", "再见", "拜拜", "晚安"]
# ---- 休眠/启动流程（用户 2026-09-21 要求）----
# "小皮，休息" -> 休眠；休眠后不轻易启动，直到听到"你好小皮"（完整称呼）。
SLEEP_WORDS = ["休息", "睡觉", "退下"]
WORK_WORDS = ["启动工作", "开始工作"]

# ---- KWS 声学唤醒门（2026-10-06 加固）----
# 用 sherpa-onnx keyword-spotter 对「刚录到的那句」做声学匹配，命中才算唤醒；
# 不再依赖「整句 ASR 再比对文字」（慢且会被背景噪声误识别 ⇒ 自说自话）。
KWS_DIR = "/data/ai_cpe/sherpa-onnx/model"
KWS_KEYWORDS_FILE = os.environ.get("KWS_KEYWORDS", KWS_DIR + "/keywords_pipi.txt")
KWS_WAKEONLY_FILE = os.environ.get("KWS_WAKEONLY", KWS_DIR + "/keywords_wakeonly.txt")


def _to16k(src, dst="/tmp/kws16.wav"):
    """把录音转成 KWS 要求的 16kHz 单声道 S16 再检测（本机录音是 48kHz，不能直接喂）。"""
    import audioop
    with wave.open(src) as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        frames = w.readframes(w.getnframes())
    if ch > 1:
        frames = audioop.tomono(frames, sw, 0.5, 0.5)
    if sw != 2:
        frames = audioop.lin2lin(frames, sw, 2)
    if sr != 16000:
        frames, _ = audioop.ratecv(frames, 2, 1, sr, 16000, None)
    with wave.open(dst, "wb") as o:
        o.setnchannels(1); o.setsampwidth(2); o.setframerate(16000)
        o.writeframes(frames)
    return dst


# ---- 回声自激抑制（2026-10-06）：播放与录音同用 CM564，
# 音箱输出会被自己的麦克风收回，导致 ①永远等不到静音（录满 12s）②听见自己 ⇒ 自说自话。
MUTE_UNTIL = [0.0]
MUTE_TAIL_S = 0.8          # 播报结束后再静默多久才重新"开耳"（原 2.5s 太长，用户问句常被吞）


def mute_for(secs):
    MUTE_UNTIL[0] = max(MUTE_UNTIL[0], time.monotonic() + secs)


def mute_set(secs):
    """直接设定（可缩短）：播报结束用它把静音窗收紧回 MUTE_TAIL_S。"""
    MUTE_UNTIL[0] = time.monotonic() + secs


def wait_muted():
    """播放期间/刚播完，不录音（返回 True 表示刚才是静音窗）。"""
    now = time.monotonic()
    if now < MUTE_UNTIL[0]:
        time.sleep(min(1.0, MUTE_UNTIL[0] - now))
        return True
    return False


def is_garbage(text):
    """ASR 在噪声/回声上的幻觉判定（实测样本：'二告人人法法法法法法法法法人人人的法的的的'）。
    判据用“连续重复串占比”：正常中文极少出现同一字连续 ≥3 次，幻觉串里占比很高。"""
    t = re.sub(r"[\s，。,.!！?？、]", "", text or "")
    if len(t) < 4:
        return False                     # 短句交给路由（已知指令在那儿处理），此处不拦
    runs = 0
    i = 0
    while i < len(t):
        j = i
        while j + 1 < len(t) and t[j + 1] == t[i]:
            j += 1
        if j - i + 1 >= 3:
            runs += j - i + 1
        i = j + 1
    if runs / len(t) >= 0.4:
        return True
    from collections import Counter
    c = Counter(t)
    if len(c) <= 3 and len(t) >= 8:
        return True
    return False


def kws_hit(wav, keywords_file=None, timeout=10):
    """返回 True=这段音频里检出了唤醒词。失败/超时一律返回 False（宁可漏也不误启动）。"""
    kf = keywords_file or KWS_KEYWORDS_FILE
    if not os.path.exists(kf):
        return False
    try:
        w16 = _to16k(wav)
    except Exception as e:
        print("[KWS] resample err %s" % type(e).__name__, flush=True)
        return False
    try:
        r = subprocess.run(["/bin/sh", "/data/ai_cpe/kws_spot.sh", w16],
                           capture_output=True, text=True, timeout=timeout,
                           env=dict(os.environ, KWS_KEYWORDS=kf))
        return '"keyword"' in (r.stdout or "")
    except Exception as e:
        print("[KWS] err %s" % type(e).__name__, flush=True)
        return False

# ---- 双超时(设计文档 §4)----
WAIT_PROMPT_SECS = 30      # 30 秒仍无结果 -> 先播"请稍等。"
HARD_TIMEOUT_SECS = 60     # 60 秒仍无结果 -> 终止本轮并播"我还没有学会这个问题。"
WAIT_PROMPT_TEXT = "请稍等。"
GIVEUP_TEXT = "我还没有学会这个问题。"

TIME_PATTERN = re.compile(r"^(?:请问|告诉我|帮我查一下)?(?:今天|现在|都|那|在)?(?:是)?(?:几点(?:钟)?(?:了)?|几月几[日号]|几号|星期几|周几|什么日期|什么时间|什么日子|日期|时间)(?:了|呢|呀|啊|吗)?$")
WEATHER_KEYS = ["天气", "气温", "温度", "下雨", "下雪", "几度", "冷不冷", "热不热", "湿度", "空气质量"]

# ---- L1 实时行情(设计文档 §2.1 L1「实时联网」,与天气处理器同款形状)----
QUOTE_URL = "https://qt.gtimg.cn/q="
QUOTE_BACKUP_URL = "https://hq.sinajs.cn/list="
QUOTE_SUGGEST_URL = "https://smartbox.gtimg.cn/s3/"
QUOTE_FAIL_TEXT = "行情服务暂时连接失败，请稍后再试。"
QUOTE_NOTFOUND_TEXT = "没有找到这只股票，请换一个名称或代码。"
STOCK_KEYS = ["股价", "股票", "行情", "收盘", "开盘", "涨跌", "涨幅", "跌幅", "涨停",
              "跌停", "大盘", "成交量", "成交额", "市值", "市盈率", "换手率"]
# 本地别名表：覆盖主力用例与已观察到的 ASR 形近误听；其余名称走联网检索。
STOCK_ALIASES = {
    "移远通信": "sh603236", "移远通讯": "sh603236", "一元通信": "sh603236", "亿元通信": "sh603236",
    "以远通信": "sh603236", "以远通讯": "sh603236", "宜远通信": "sh603236",
    "意远通信": "sh603236", "义远通信": "sh603236", "一远通信": "sh603236",
    # 2026-11-25 现场日志新增：ASR 对“移远”的常见误听
    "怡远通信": "sh603236", "以变通信": "sh603236", "已远通信": "sh603236",
    "亿远通信": "sh603236", "依远通信": "sh603236", "易远通信": "sh603236",
    "上证指数": "sh000001", "上证综指": "sh000001", "沪指": "sh000001",
    "深证成指": "sz399001", "创业板指": "sz399006", "沪深300": "sh000300", "科创50": "sh000688",
}
# 显式代码:无交易所前缀时靠首位推断,推断不出(如"123456")就不当股票处理。
_STOCK_CODE = re.compile(r"(?<![0-9A-Za-z])(?:(sh|sz|bj|hk|us)\s*)?(\d{6})(?![0-9])", re.I)
# 疑问词不是股票名:"什么是股票"应转 Hermes 解释概念,不该去查行情。
_NAME_STOPWORDS = {"什么", "怎么", "如何", "哪些", "哪个", "多少", "为什么", "啥", "什么样"}

# ---- 「拒绝不得成为终答」(设计文档 §3.3/§11: 复杂问题必须稳定进入 Hermes)----
# 实测 deepseek-v4-flash 对实时数据的回绝措辞,见 2026-09-18 设备日志。
_REFUSAL_PATTERN = re.compile(
    r"我(?:暂时|这边)?(?:没法|无法|不能|查不了|查不到|没有|不具备)"
    r"|没有[^，。！？]{0,10}的功能"
    r"|帮不了|做不到"
    r"|建议(?:您|你)(?:打开|用|上|去|使用)"
    r"|只能帮(?:你|您)")
# 实时数据域：模型给不出实时值，编造一个数字比回绝更糟(§1.2 同一原则)。
LIVE_DOMAINS = ["股价", "股票", "行情", "收盘", "开盘", "汇率", "油价", "汽油", "柴油",
                "金价", "比分", "彩票", "快递", "航班", "限行", "新闻", "涨停", "涨跌",
                "天气", "气温", "温度", "空气质量", "雾霾", "降雨", "下雪"]
LIVE_MARKERS = ["今天", "现在", "最新", "实时", "当前", "刚刚", "多少", "几"]

SYSTEM_PROMPT = ("你是小皮，智能音箱助手。回答供语音播报，只用两三句中文，不超过100字，不用标题、列表或Markdown。"
                 "查天气、查股票行情、控制灯泡、拍照、人脸检测、坐姿检测时务必调用对应工具获取真实信息。"
                 "股价、汇率、油价、新闻、比分等实时数据一律不得凭记忆作答，没有工具就说明无法获取，绝不编造数字。"
                 "注意：语音转写可能不准（如'人脸'可能被听成'冷凉/人年/人联'，'坐姿'可能被听成'作子/坐支'，"
                 "'移远通信'可能被听成'亿元通信/一元通信'），"
                 "遇到'XX检测/检查'类命令时，优先判断用户是要人脸检测还是坐姿检测，调用 detect_face 或 detect_posture 工具。")

TOOLS = [
    {"type": "function", "function": {
        "name": "get_weather",
        "description": "查询指定城市的实时天气",
        "parameters": {"type": "object",
                       "properties": {"city": {"type": "string", "description": "城市名"}},
                       "required": ["city"]}}},
    {"type": "function", "function": {
        "name": "control_bulb",
        "description": "控制智能灯泡开关",
        "parameters": {"type": "object",
                       "properties": {"action": {"type": "string", "enum": ["on", "off", "toggle", "status"]}},
                       "required": ["action"]}}},
    {"type": "function", "function": {
        "name": "take_photo",
        "description": "用摄像头拍照",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_stock_quote",
        "description": "查询股票或指数的实时行情、收盘价、涨跌幅",
        "parameters": {"type": "object",
                       "properties": {"name": {"type": "string", "description": "股票名称或6位代码"}},
                       "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "detect_face",
        "description": "打开摄像头做人脸检测，判断画面里是否有人脸",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "detect_posture",
        "description": "打开摄像头做坐姿检测，分析坐姿是否良好",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
]


def load_api_key():
    try:
        for line in open("/data/hermes/.hermes/.env"):
            line = line.strip()
            if line.startswith("PHICOTEK_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        # 设备外(如本机离线测试)无 .env 时不崩,允许模块被 import
        pass
    return ""

API_KEY = load_api_key()


def record(secs, path="/tmp/voice_rec.wav"):
    if os.path.exists(path):
        os.unlink(path)
    subprocess.run(["arecord", "-D", REC_DEV, "-f", "S16_LE", "-r", str(RATE),
                    "-c", "1", "-d", str(secs), "-q", path],
                   check=True, stderr=subprocess.DEVNULL, timeout=secs + 5)
    boost(path)


def boost(path, factor=4.0):
    try:
        w = wave.open(path)
        n = w.getnframes()
        if n == 0:
            w.close(); return
        data = w.readframes(n)
        w.close()
        a = struct.unpack("<%dh" % n, data[:n * 2])
        a = [max(-32767, min(32767, int(x * factor))) for x in a]
        w = wave.open(path, "w")
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(struct.pack("<%dh" % n, *a))
        w.close()
    except Exception:
        pass


def rms(path):
    try:
        w = wave.open(path)
        n = w.getnframes()
        if n == 0:
            w.close(); return 0
        d = w.readframes(n)
        w.close()
        a = struct.unpack("<%dh" % n, d[:n * 2])
        return int(math.sqrt(sum(x * x for x in a) / n))
    except Exception:
        return 0


def vad_record(path="/tmp/voice_rec.wav", max_s=None, start_wait_s=None,
               end_sil_ms=None):
    """用真 VAD 录一句：流式端点检测，说完即停。返回 True=录到语音。
    vad 缺失时回退到固定 5 秒录音 + RMS 门限（兼容降级环境）。"""
    if vad is None:
        record(LISTEN_SECS, path)
        return rms(path) >= RMS_THRESHOLD
    got = vad.record_utterance(
        path, rate=RATE, dev=REC_DEV,
        max_s=max_s if max_s is not None else vad.MAX_UTTER_S,
        start_wait_s=start_wait_s if start_wait_s is not None else vad.START_WAIT_S,
        end_sil_ms=end_sil_ms if end_sil_ms is not None else vad.END_SIL_MS,
        gain=4.0)
    if got:
        boost(path)
    return got


FAN2JIAN = str.maketrans({
    "氣": "气", "溫": "温", "間": "间", "點": "点", "號": "号", "幾": "几",
    "時": "时", "現": "现", "樣": "样", "麼": "么", "嗎": "吗", "開": "开",
    "關": "关", "燈": "灯", "請": "请", "說": "说", "話": "话", "問": "问",
    "來": "来", "們": "们", "個": "个", "這": "这", "會": "会", "為": "为",
    "還": "还", "裡": "里", "後": "后", "對": "对", "過": "过", "電": "电",
    "腦": "脑", "網": "网", "攝": "摄", "頭": "头", "麼": "么", "瞭": "了",
    "沒": "没", "國": "国", "學": "学", "發": "发", "車": "车", "馬": "马",
    "風": "风", "雲": "云", "雨": "雨", "陽": "阳", "陰": "阴", "熱": "热",
    "冷": "冷", "乾": "干", "濕": "湿", "風": "风", "龍": "龙", "鳥": "鸟",
})


def to_simplified(text):
    return text.translate(FAN2JIAN)


def asr_context(path):
    # Whisper 音频上下文每秒约 50 个位置；留至少一秒余量。
    try:
        with wave.open(path) as wav:
            duration = wav.getnframes() / wav.getframerate()
        return min(1500, max(384, math.ceil((duration + 1) * 50 / 128) * 128))
    except (OSError, wave.Error):
        return 1500


def _paraformer_payload(path):
    """wav → 16k float32 载荷（8 字节头: 采样率+字节数，官方 ws 协议）。失败返回 None。"""
    try:
        import array
        import audioop
        import struct
        with wave.open(path) as w:
            sr = w.getframerate()
            frames = w.readframes(w.getnframes())
        if sr != 16000:
            frames, _ = audioop.ratecv(frames, 2, 1, sr, 16000, None)
            sr = 16000
        a = array.array("h")
        a.frombytes(frames)
        f32 = array.array("f", (x / 32768.0 for x in a))
        return struct.pack("<ii", sr, len(f32) * 4) + f32.tobytes()
    except Exception:
        return None


def _paraformer_ws_once(path):
    """常驻服务路径：模型只加载一次，单句毫秒级。失败抛异常，由上层回退。"""
    import asyncio
    import websockets

    payload = _paraformer_payload(path)
    if payload is None:
        raise RuntimeError("bad wav")

    async def _run():
        async with websockets.connect(SHERPA_WS, max_size=20 * 1024 * 1024,
                                      open_timeout=3) as ws:
            buf = payload
            while len(buf) > 10240:
                await ws.send(buf[:10240])
                buf = buf[10240:]
            if buf:
                await ws.send(buf)
            r = await asyncio.wait_for(ws.recv(), timeout=15)
            if isinstance(r, bytes):
                r = r.decode("utf-8", "replace")
            return json.loads(r).get("text", "")

    return asyncio.run(_run())


def _paraformer_oneshot(path):
    """回退路径：sherpa-onnx-offline 单次调用（含模型加载，慢但独立可用）。"""
    tmp16 = path + ".16k.wav"
    try:
        import audioop
        with wave.open(path) as w:
            sr = w.getframerate()
            frames = w.readframes(w.getnframes())
        if sr != 16000:
            frames, _ = audioop.ratecv(frames, 2, 1, sr, 16000, None)
        with wave.open(tmp16, "wb") as o:
            o.setnchannels(1)
            o.setsampwidth(2)
            o.setframerate(16000)
            o.writeframes(frames)
        cmd = [SHERPA_GLIBC, "--library-path", SHERPA_LIB, SHERPA_BIN,
               "--tokens=" + SHERPA_TOKENS,
               "--paraformer=" + SHERPA_MODEL,
               "--num-threads=" + SHERPA_THREADS,
               tmp16]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=SHERPA_TIMEOUT)
        text = ""
        for line in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    got = json.loads(line).get("text", "")
                    if got:
                        text = got
                except ValueError:
                    pass
        return to_simplified(text)
    except Exception as e:
        print("[ASR-PF] oneshot error=%s" % type(e).__name__, flush=True)
        return ""

    finally:
        try:
            os.unlink(tmp16)
        except OSError:
            pass


def _wav_rms(path):
    """快速计算 WAV 的 RMS，用于拦住纯静音导致的 ASR 幻觉。"""
    try:
        import audioop
        with wave.open(path) as w:
            frames = w.readframes(w.getnframes())
            width = w.getsampwidth()
        if not frames:
            return 0
        return audioop.rms(frames, width)
    except Exception:
        return None


def transcribe_paraformer(path):
    """Paraformer 引擎：优先常驻服务（ws://127.0.0.1:6006，毫秒级）；
    服务不可用时回退单次调用（慢但可用）。失败返回 ''（与 whisper 语义一致）。"""
    started = time.monotonic()
    rms = _wav_rms(path)
    # 纯静音片段常被 ASR 幻觉成“我们不知道/没有”等；低能量直接判空。
    if rms is not None and rms < 30:
        print("[ASR-PF] silence rms=%s" % rms, flush=True)
        return ""
    try:
        try:
            return to_simplified(_paraformer_ws_once(path))
        except Exception as e:
            print("[ASR-PF] ws fallback (%s)" % type(e).__name__, flush=True)
            return _paraformer_oneshot(path)

    finally:
        print("[LATENCY] asr_s=%.3f" % (time.monotonic() - started), flush=True)


def transcribe(path, use_prompt=None):
    if ASR_ENGINE == "paraformer":
        return transcribe_paraformer(path)
    if use_prompt is None:
        use_prompt = ASR_HOTWORD_PROMPT
    started = time.monotonic()
    env = dict(os.environ, LD_LIBRARY_PATH=WHISPER_LIB)
    try:
        # 热词偏置(设计 §6.1): 业务词表作为 whisper initial-prompt 上文提示。
        # 默认关闭(ASR_HOTWORD_PROMPT 开关)；唤醒/待机路径恒不带(use_prompt=False)。
        # 开启与否以真实口音录音 A/B 为准（当前实测为负面：污染解码 + 每次 +2.2s）。
        cmd = [WHISPER, "-m", MODEL, "-f", path, "-l", "zh",
               "--no-timestamps", "-np", "-ac", str(asr_context(path)),
               "-bs", "1", "-bo", "1", "-nf"]
        if accent_correct is not None and use_prompt:
            try:
                cmd += ["--prompt", accent_correct.whisper_prompt()]
            except Exception:
                pass
        r = subprocess.run(cmd,
                           capture_output=True, text=True, env=env, timeout=ASR_TIMEOUT)
        if r.returncode != 0:
            print("[ASR] failed rc=%s" % r.returncode, flush=True)
            return ""
        lines = []
        for line in r.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith(("whisper_", "main:", "system_info:", "read_audio",
                                "whisper_print", "ggml_", "CPU", "processing",
                                "[BLANK_AUDIO]")):
                continue
            # 括号里的音效/字幕是非语音标注，不能当成唤醒词或命令。
            if re.fullmatch(r"[（(\[].*[）)\]]", line):
                continue
            lines.append(line)
        return to_simplified("".join(lines))
    except Exception as e:
        print("[ASR] error=%s" % type(e).__name__, flush=True)
        return ""

    finally:
        print("[LATENCY] asr_s=%.3f" % (time.monotonic() - started), flush=True)


TIME_HEAD = re.compile(r"^(?:请问|告诉我|帮我查一下)?(?:今天|现在|都|那|在)?(?:是)?(?:几点|几月几[日号]|几号|星期几|周几|什么时间|什么日期)")


def get_time_now(query=""):
    """问“几点”只回时间（走预合成片段，毫秒级）；问日期/星期才带日期。"""
    now = datetime.datetime.now()
    if any(k in (query or "") for k in ("几号", "几日", "日期", "星期", "周几")):
        return "现在是%d月%d日，星期%s" % (
            now.month, now.day, ["一", "二", "三", "四", "五", "六", "日"][now.weekday()])
    # 2026-11-06：piper/espeak 把孤立的“上午”读成“中午/商务”，换成“早上”（实测读音正确）
    period = "早上" if now.hour < 12 else "下午"
    return "现在是%s%d点%d分" % (period, now.hour % 12 or 12, now.minute)


# ---- 本地计算器(设计文档 §3.1: 安全表达式解析,禁止 eval)----
_CN_NUM = {"零": "0", "〇": "0", "一": "1", "二": "2", "两": "2", "三": "3",
           "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
_CN_OP = {"加": "+", "减": "-", "乘": "*", "除以": "/", "除": "/",
          "×": "*", "÷": "/", "＋": "+", "－": "-", "x": "*", "X": "*"}




_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def _cn2num(seg):
    """把一段中文数字转成整数；无法解析返回 None。"""
    total = 0
    section = 0
    number = 0
    for ch in seg:
        if ch in _CN_DIGIT:
            number = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
            else:
                if number == 0:
                    number = 1
                section += number * unit
            number = 0
        else:
            return None
    return total + section + number


def _cn_num_replace(text):
    def _rep(m):
        v = _cn2num(m.group())
        return str(v) if v is not None else m.group()
    return re.sub(r"[零〇一二两三四五六七八九十百千万]+", _rep, text)

def _normalize_calc(text):
    """把中文算式口语归一成 ASCII 算术串。仅保留数字与 + - * / ( ) 和小数点。"""
    # 已观察到的 ASR 尾音误识别，仅在后续整串通过算式白名单时生效。
    text = re.sub(r"^一家一等(?:一集|[于於]几)$", "一加一等于几", text)
    t = re.sub(r"等一[節节]$", "等于几", text)
    t = _cn_num_replace(t)
    # 中文数字转换会把“一下”变成“1下”，先清掉前缀残留
    t = re.sub(r"^(?:1下|一下)", "", t)
    # 常见口语幂运算：3的平方、2的10次方（指数限制 0–10，避免大数）
    t = re.sub(r"(\d+)(?:的|得)平方", lambda m: "%s*%s" % (m.group(1), m.group(1)), t)
    t = re.sub(r"(\d+)(?:的|得)立方", lambda m: "%s*%s*%s" % (m.group(1), m.group(1), m.group(1)), t)
    def _pow_rep(m):
        base, exp = int(m.group(1)), int(m.group(2))
        if 0 <= exp <= 10:
            return "*".join([str(base)] * exp) if exp else "1"
        return m.group(0)
    t = re.sub(r"(\d+)(?:的|得)(\d+)次方", _pow_rep, t)
    # 多字运算符优先（乘以/除以），避免被单字 乘/除 抢先替换（2026-11-23）
    t = t.replace("乘以", "*").replace("除以", "/")
    for k, v in _CN_OP.items():
        t = t.replace(k, v)
    for k, v in _CN_NUM.items():
        t = t.replace(k, v)
    # 去掉"等于几/是多少/等于多少/得多少/结果"等尾巴与空白
    t = re.sub(r"(?:等[於于]?|=|得)(?:多少|几|是多少)?$|(?:是多少|多少|结果)$", "", t)
    t = re.sub(r"^(?:请问|帮我算(?:一下|1下)?|算一下|计算|1下|一下)", "", t)
    t = t.replace(" ", "").replace("（", "(").replace("）", ")")
    return t


def is_calc(text):
    """判断是否为纯算术问题。命中返回归一化表达式,否则 None。"""
    norm = _normalize_calc(text)
    # 必须含运算符,且整体只由 数字/运算符/括号/小数点 组成
    if not re.search(r"[+\-*/]", norm):
        return None
    if not re.fullmatch(r"[0-9+\-*/().]+", norm):
        return None
    if not re.search(r"\d", norm):
        return None
    return norm


def safe_calc(expr):
    """用 AST 白名单求值,绝不 eval 用户输入。返回口语化结果字符串或 None。"""
    import ast, operator
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}

    def _ev(node):
        if isinstance(node, ast.Expression):
            return _ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return node.value
            raise ValueError("bad const")
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](_ev(node.left), _ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](_ev(node.operand))
        raise ValueError("unsupported")

    try:
        tree = ast.parse(expr, mode="eval")
        val = _ev(tree)
        if isinstance(val, float):
            val = round(val, 6)
            if val == int(val):
                val = int(val)
        return "%s" % val
    except Exception:
        return None


_WEATHER_CACHE = {}


def get_weather_now(city):
    """优先 open-meteo（中文描述稳定；wttr.in 的 lang_zh 自 2026-10 起退化为英文）。
    失败回退 wttr.in；仍失败向上抛错由上层提示。"""
    _hit = _WEATHER_CACHE.get(city)
    if _hit and time.time() - _hit[0] < 300:
        return _hit[1]
    try:
        # 2026-11-06：中文城市名走 geocoding 要 1.7s（且偶发 403），常用城市内置坐标直接跳过
        coordinates = {
            "北京": (39.90, 116.41), "上海": (31.23, 121.47), "广州": (23.13, 113.26),
            "深圳": (22.54, 114.06), "杭州": (30.27, 120.16), "南京": (32.06, 118.80),
            "苏州": (31.30, 120.58), "成都": (30.57, 104.07), "重庆": (29.56, 106.55),
            "武汉": (30.59, 114.31), "西安": (34.34, 108.94), "天津": (39.08, 117.20),
            "青岛": (36.07, 120.38), "长沙": (28.23, 112.94), "郑州": (34.75, 113.63),
            "合肥": (31.82, 117.23), "福州": (26.07, 119.30), "厦门": (24.48, 118.09),
            "昆明": (25.04, 102.72), "贵阳": (26.65, 106.63), "南宁": (22.82, 108.32),
            "海口": (20.04, 110.20), "三亚": (18.25, 109.51), "济南": (36.65, 117.12),
            "沈阳": (41.81, 123.43), "大连": (38.91, 121.61), "哈尔滨": (45.80, 126.53),
            "长春": (43.82, 125.32), "石家庄": (38.04, 114.51), "太原": (37.87, 112.55),
            "兰州": (36.06, 103.83), "乌鲁木齐": (43.83, 87.62), "拉萨": (29.65, 91.14),
            "呼和浩特": (40.84, 111.75), "银川": (38.49, 106.23), "西宁": (36.62, 101.78),
            "南昌": (28.68, 115.86), "宁波": (29.87, 121.55), "无锡": (31.49, 120.31),
            "佛山": (23.02, 113.12), "东莞": (23.02, 113.75), "珠海": (22.27, 113.58),
        }
        if city in coordinates:
            lat, lon = coordinates[city]
        else:
            url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
                {"name": city, "count": 5, "language": "zh"})
            with urllib.request.urlopen(url, timeout=8) as response:
                places = json.load(response).get("results", [])
            place = next((p for p in places if p.get("country_code") in ("CN", "TW", "HK", "MO")), None)
            if place is None:
                return "没有查到这个城市的天气位置，请换一个城市名。"
            lat, lon = place["latitude"], place["longitude"]
        url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
            "latitude": lat, "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code",
            "timezone": "Asia/Shanghai"})
        with urllib.request.urlopen(url, timeout=4) as response:
            cur = json.load(response)["current"]
        descriptions = {0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "有雾", 48: "有雾凇",
                        51: "小毛毛雨", 53: "毛毛雨", 55: "较强毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
                        61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
                        71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒", 80: "阵雨", 81: "阵雨",
                        82: "强阵雨", 85: "阵雪", 86: "强阵雪", 95: "雷雨", 96: "雷雨伴冰雹", 99: "雷雨伴冰雹"}
        code = cur["weather_code"]
        values = [cur[k] for k in ("temperature_2m", "apparent_temperature", "relative_humidity_2m")]
        if code not in descriptions or any(v is None for v in values):
            raise ValueError("incomplete weather data")
        print("[WEATHER] source=open-meteo city=%s time=%s" % (city, cur["time"]), flush=True)
        # 短句优先：TTS 合成长度直接决定播报延迟（体感温度留在日志里）
        text = "%s现在%s，%d度" % (city, descriptions[code], round(values[0]))
        _WEATHER_CACHE[city] = (time.time(), text)
        return text
    except Exception as e:
        print("[WEATHER] open-meteo failed: %s" % e, flush=True)
    # ---- 回退：wttr.in（注意其 lang_zh 可能为英文）----
    url = "https://wttr.in/" + urllib.parse.quote(city) + "?format=j1&lang=zh"
    with urllib.request.urlopen(url, timeout=4) as response:
        cur = json.load(response)["current_condition"][0]
    desc = (cur.get("lang_zh") or cur["weatherDesc"])[0]["value"]
    return "%s现在%s，气温%s度，体感%s度，湿度百分之%s" % (
        city, desc, cur["temp_C"], cur["FeelsLikeC"], cur["humidity"])


# ---- L1 实时行情(设计文档 §2.1,与 get_weather_now 同款主备结构)----
def _unescape_u(text):
    """smartbox 把中文名写成 ASCII 的 \\uXXXX 转义,不是 GBK。"""
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)


def _infer_prefix(code):
    head = code[0]
    if head in "569":
        return "sh"
    if head in "023":
        return "sz"
    if head in "48":
        return "bj"
    return None


def _code_to_symbol(code, market=None):
    if market:
        market = market.lower()
        return ("sh" if market == "ss" else market) + code
    prefix = _infer_prefix(code)
    return prefix + code if prefix else None


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _trim_num(value):
    return ("%.2f" % value).rstrip("0").rstrip(".") or "0"


def _market_closed(stamp):
    """行情时间戳 YYYYMMDDHHMMSS:当日 15:00 后,或已是更早的日期,都算已收盘。"""
    try:
        moment = datetime.datetime.strptime(stamp, "%Y%m%d%H%M%S")
    except (ValueError, TypeError):
        return True
    return moment.date() < datetime.datetime.now().date() or moment.hour >= 15


def _format_quote(name, price, change, percent, stamp):
    if change > 0:
        move = "涨%s元，涨幅百分之%s" % (_trim_num(change), _trim_num(percent))
    elif change < 0:
        move = "跌%s元，跌幅百分之%s" % (_trim_num(-change), _trim_num(-percent))
    else:
        move = "与上一交易日收盘持平"
    return "%s今天%s%s元，%s。" % (
        name, "收盘" if _market_closed(stamp) else "最新价", _trim_num(price), move)


def _quote_from_tencent(symbol):
    with urllib.request.urlopen(QUOTE_URL + symbol, timeout=4) as response:
        body = response.read().decode("gbk", "replace")
    match = re.search(r'="([^"]*)"', body)
    if not match:
        raise ValueError("bad quote payload")
    field = match.group(1).split("~")
    if len(field) < 33 or not field[1]:
        raise ValueError("short quote payload")
    name, price = field[1], _num(field[3])
    if price <= 0:
        return "暂时查不到%s的行情，可能停牌或代码不正确。" % name
    return _format_quote(name, price, _num(field[31]), _num(field[32]), field[30])


def _quote_from_sina(symbol):
    req = urllib.request.Request(QUOTE_BACKUP_URL + symbol,
                                 headers={"Referer": "https://finance.sina.com.cn"})
    with urllib.request.urlopen(req, timeout=4) as response:
        body = response.read().decode("gbk", "replace")
    match = re.search(r'="([^"]*)"', body)
    if not match:
        raise ValueError("bad quote payload")
    field = match.group(1).split(",")
    if len(field) < 32 or not field[0]:
        raise ValueError("short quote payload")
    name, price, previous = field[0], _num(field[3]), _num(field[2])
    if price <= 0:
        return "暂时查不到%s的行情，可能停牌或代码不正确。" % name
    change = price - previous
    stamp = re.sub(r"\D", "", field[30] + field[31])[:14]
    return _format_quote(name, price, change,
                         (change / previous * 100) if previous else 0.0, stamp)


def get_stock_quote(symbol):
    try:
        return _quote_from_tencent(symbol)
    except Exception as e:
        print("[QUOTE] primary failed: %s" % type(e).__name__, flush=True)
    try:
        return _quote_from_sina(symbol)
    except Exception as e:
        print("[QUOTE] backup failed: %s" % type(e).__name__, flush=True)
    return QUOTE_FAIL_TEXT


def _name_candidates(text):
    """剥掉问法与行情词,取出剩余的中文串作为候选股票名。"""
    stripped = text
    for word in ("请查看", "帮我查一下", "帮我查", "查一下", "请问", "告诉我", "看看",
                 "的", "是", "现在", "今天", "最新", "实时", "多少", "多少钱", "怎么样") + tuple(STOCK_KEYS):
        stripped = stripped.replace(word, " ")
    return [c for c in re.findall(r"[一-鿿]{2,8}", stripped) if c not in _NAME_STOPWORDS]


def _suggest_symbol(name):
    """联网把名称解析成代码;优先精确同名,再按 A股/港股/指数 顺序取。"""
    url = QUOTE_SUGGEST_URL + "?" + urllib.parse.urlencode({"q": name, "t": "all"})
    with urllib.request.urlopen(url, timeout=4) as response:
        body = response.read().decode("ascii", "ignore")
    if '"' not in body:
        return None
    hints = []
    for item in body.split('"')[1].split("^"):
        field = item.split("~")
        if len(field) < 5 or field[0] not in ("sh", "sz", "bj", "hk") or not field[1].isdigit():
            continue
        hints.append((field[4], _unescape_u(field[2]), field[0] + field[1]))
    for kind, label, symbol in hints:
        if label == name:
            return symbol, label
    for want in ("GP-A", "GP", "ZS", "ETF"):
        for kind, label, symbol in hints:
            if kind == want:
                return symbol, label
    return None


def _explicit_symbol(text):
    match = _STOCK_CODE.search(text)
    return _code_to_symbol(match.group(2), match.group(1)) if match else None


def resolve_symbol(text):
    """口语名/代码 -> 行情接口代码。返回 (symbol, 名称) 或 None。
    顺序: 显式代码 -> 本地别名 -> 联网检索。"""
    symbol = _explicit_symbol(text)
    if symbol:
        return symbol, None
    for name, symbol in STOCK_ALIASES.items():
        if name in text:
            return symbol, name
    for candidate in _name_candidates(text):
        try:
            found = _suggest_symbol(candidate)
        except Exception as e:
            print("[QUOTE] suggest failed: %s" % type(e).__name__, flush=True)
            continue
        if found:
            return found
    return None


def is_stock_query(text):
    if any(key in text for key in STOCK_KEYS):
        return True
    if any(name in text for name in STOCK_ALIASES):
        return True
    return _explicit_symbol(text) is not None


def is_capability_refusal(reply):
    """模型说"我查不了"并不等于回答了问题,不得作为终答(设计文档 §3.3/§11)。"""
    return bool(_REFUSAL_PATTERN.search(reply or ""))


def needs_live_data(text):
    """实时数据类问题:模型不带工具作答就有编造数字的风险,强制升级 Hermes。"""
    if not any(key in text for key in LIVE_DOMAINS):
        return False
    return any(key in text for key in LIVE_MARKERS)


_BOX_FRAME = re.compile(r"^\s*[┌└│├─┐┘┤]+")


def _cjk_ratio(text):
    return sum(1 for c in text if "一" <= c <= "鿿") / len(text) if text else 0.0


def extract_hermes_answer(output, min_ratio=0.3, max_chars=300):
    """抽取 Hermes stdout 末尾的最终中文答案。
    实测(2026-09-28)新版式：英文推理行与答案之间可能只有单换行、可能无 session_id 行，
    旧的分段法会连坐失手。改为：从末尾逐行向上收中文行，遇非中文行即停（最多并 2 行）。"""
    lines = [ln.strip() for ln in (output or "").splitlines()]
    lines = [ln for ln in lines if ln and not _BOX_FRAME.match(ln) and not ln.startswith("session_id:")]
    picked = []
    for ln in reversed(lines):
        if len(picked) >= 2:
            break
        cjk = sum(1 for c in ln if "一" <= c <= "鿿")
        if _cjk_ratio(ln) >= min_ratio or (not picked and cjk >= 2):
            picked.append(ln)
        else:
            break
    return "".join(reversed(picked))[:max_chars]


def bulb_reply(action, result):
    """把现有灯控 CLI 输出转成可播报结果；不将空输出视为成功。"""
    output = (result.stdout or result.stderr or "").strip()
    payload = None
    start = output.find("{")
    if start >= 0:
        try:
            payload = json.loads(output[start:])
        except (ValueError, TypeError):
            pass
    if not isinstance(payload, dict):
        payload = {}
    if "device is offline" in output.lower():
        return "灯泡离线了，请检查灯泡电源和网络连接。"
    # 2026-11-11：不把“未知状态”报成已发送；Matter/Tuya 未接入时必须明确提示
    _raw = None
    for _it in (payload.get("result") or []):
        if isinstance(_it, dict) and _it.get("code") == "raw":
            _raw = _it.get("value") or {}
    if payload.get("success") is False or (isinstance(_raw, dict) and str(_raw.get("power")) == "unknown"):
        return "灯泡没有响应，请检查灯泡是否已接入模组的控制面。"
    # 秒回模式回执（smarthome.py --nowait）：只表示指令已发出，不等物理确认
    if payload.get("sent") is True:
        return {"on": "已发送开灯指令。", "off": "已发送关灯指令。",
                "toggle": "已发送切换指令。"}.get(action, "已发送指令。")
    if result.returncode != 0 or payload.get("success") is False:
        print("[BULB] failed rc=%s code=%s" % (result.returncode, payload.get("code")), flush=True)
        return "灯泡控制失败，请稍后再试。"
    if action == "status":
        if payload.get("success") is True and isinstance(payload.get("result"), list):
            for item in payload["result"]:
                if isinstance(item, dict) and item.get("code") == "switch_led" and isinstance(item.get("value"), bool):
                    return "灯泡当前是开着的。" if item["value"] else "灯泡当前是关着的。"
        return "暂时无法确认灯泡的开关状态。"
    # 新版 smarthome.py(MQTT)：success=true 且回执含 switch_led 状态值
    if payload.get("success") is True and isinstance(payload.get("result"), list):
        for item in payload["result"]:
            if isinstance(item, dict) and item.get("code") == "switch_led" and isinstance(item.get("value"), bool):
                return "已发送开灯指令。" if item["value"] else "已发送关灯指令。"
    # 兼容已有 CLI 的明确成功标记，不声称已确认物理状态。
    if "已发送开灯指令" in output:
        return "已发送开灯指令。"
    if "已发送关灯指令" in output:
        return "已发送关灯指令。"
    return "没有收到灯泡的有效确认，请稍后再试。"


def execute_tool(name, args):
    try:
        if name == "get_weather":
            return get_weather_now(args.get("city", "上海"))
        elif name == "get_stock_quote":
            found = resolve_symbol(args.get("name", ""))
            return get_stock_quote(found[0]) if found else QUOTE_NOTFOUND_TEXT
        elif name == "control_bulb":
            action = args.get("action", "status")
            if action in ("on", "off", "toggle"):
                # 秒回：仅发送指令，不等待 Matter 物理确认（确认需 12~19s 会拖慢播报；
                # 旧 6s 超时会在确认前掐断子进程 → 误报"设备操作失败"，2026-09-28 修）
                r = subprocess.run(["python3", BULB, action, "--nowait"],
                                   capture_output=True, text=True, timeout=8)
            else:
                r = subprocess.run(["python3", BULB, "status"], capture_output=True, text=True, timeout=15)
            return bulb_reply(action, r)
        elif name == "take_photo":
            r = subprocess.run([SNAPSHOT], capture_output=True, text=True, timeout=30)
            return "拍照完成，" + (r.stdout or "").strip()
        elif name == "detect_face":
            r = subprocess.run(["python3", VISION, "face"], capture_output=True, text=True, timeout=60)
            return (r.stdout or r.stderr).strip() or "人脸检测完成"
        elif name == "detect_posture":
            r = subprocess.run(["python3", VISION, "posture"], capture_output=True, text=True, timeout=60)
            return (r.stdout or r.stderr).strip() or "坐姿检测完成"
        elif name == "photo_upload":
            r = subprocess.run(["python3", PIPELINE], capture_output=True, text=True, timeout=90)
            out = (r.stdout or r.stderr).strip()
            if r.returncode == 0 and "[FAIL]" not in out:
                return "拍照并上传到服务器完成"
            return "拍照上传失败"
        elif name == "face_recognize":
            r = subprocess.run(["python3", FACE_RECOG], capture_output=True, text=True, timeout=90)
            return (r.stdout or r.stderr).strip() or "人脸识别完成"
    except Exception as e:
        print("[TOOL_ERROR] tool=%s error=%s" % (name, e), flush=True)
        if name == "get_weather":
            return "天气服务暂时连接失败，请稍后再试。"
        if name == "get_stock_quote":
            return QUOTE_FAIL_TEXT
        return "设备操作失败，请稍后再试。"
    return "未知工具"


def llm_tools(text):
    """LLM function calling：处理天气/灯泡/拍照。返回 (reply, used_tool)。used_tool=False 表示复杂问题需转 Hermes。"""
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text}]
    body = json.dumps({"model": LLM_MODEL, "messages": messages,
                       "tools": TOOLS, "max_tokens": 200})
    req = urllib.request.Request(LLM_URL, data=body.encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + API_KEY})
    r = json.loads(urllib.request.urlopen(req, timeout=40).read())
    msg = r["choices"][0]["message"]
    if not msg.get("tool_calls"):
        return (msg.get("content") or "").strip(), False
    # 执行工具
    messages.append({"role": "assistant", "content": msg.get("content") or "",
                     "tool_calls": msg["tool_calls"]})
    for tc in msg["tool_calls"]:
        fn = tc["function"]
        args = json.loads(fn.get("arguments") or "{}")
        result = execute_tool(fn["name"], args)
        print("[tool] %s(%s) => %s" % (fn["name"], fn.get("arguments"), result), flush=True)
        messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
    # 二次调用生成自然语言回复
    body2 = json.dumps({"model": LLM_MODEL, "messages": messages, "max_tokens": 200})
    req2 = urllib.request.Request(LLM_URL, data=body2.encode(),
                                  headers={"Content-Type": "application/json",
                                           "Authorization": "Bearer " + API_KEY})
    r2 = json.loads(urllib.request.urlopen(req2, timeout=40).read())
    return (r2["choices"][0]["message"].get("content") or "").strip(), True


def hermes_ask(text):
    env = dict(os.environ, HOME="/data/hermes/home", HERMES_HOME="/data/hermes/.hermes")
    try:
        r = subprocess.run(["/data/hermes/venv/bin/hermes", "chat", "-q",
                            text + "（请用两三句话简洁回答。只输出回答本身，不要复述提示词或思考过程。）",
                            "-Q", "-m", LLM_MODEL],
                           capture_output=True, text=True, env=env, timeout=180)
        output = r.stdout.strip()
        if r.returncode != 0 or re.search(r"HTTP [45]\d\d|Invalid model|Traceback", output, re.I):
            print("[HERMES] failed rc=%s" % r.returncode, flush=True)
            return "问答服务暂时不可用，请稍后再试。"
        # stdout 里带着推理框,必须先抽出最终中文答案,否则会被播报层当成乱码过滤掉。
        answer = extract_hermes_answer(output)
        print("[HERMES] raw=%d chars -> answer=%d chars | tail=%r" % (len(output), len(answer), output.strip()[-90:]), flush=True)
        return answer or "问答服务暂时没有返回结果，请稍后再试。"
    except subprocess.TimeoutExpired:
        return "抱歉，这个问题我想得有点久，你换个说法试试"
    except Exception:
        return ""


def prepare_tts(text, timeout=TTS_TIMEOUT):
    """本地 sherpa-onnx 合成（wav），固定句缓存；不再走云端 TTS。"""
    os.makedirs(TTS_CACHE, exist_ok=True)
    key = hashlib.sha256((VOICE + "\n" + text).encode()).hexdigest()
    # 2026-11-06：<=40 字的短句也落盘缓存（天气/股价这类重复问法第二次直接秒回）
    cached = text in CACHED_SPEECH or len(text) <= 40
    target = os.path.join(TTS_CACHE, key + ".wav")
    if cached and os.path.exists(target) and os.path.getsize(target) > 0:
        return target, False
    fd, temporary = tempfile.mkstemp(suffix=".wav", dir=TTS_CACHE)
    os.close(fd)
    last_err = None
    for _try in range(max(1, TTS_TRIES)):
        ok, err = local_synthesize(text, temporary, timeout=timeout)
        if ok:
            if cached:
                os.replace(temporary, target)
                return target, False
            return temporary, True
        last_err = err
        print("[TTS] try %d/%d failed: %s" % (_try + 1, TTS_TRIES, err), flush=True)
        time.sleep(0.4)
    try:
        os.unlink(temporary)
    except OSError:
        pass
    raise RuntimeError("local tts failed: %s" % last_err)


TIME_CLIP_DIR = os.environ.get("VOICE_TIME_CLIPS", "/data/ai_cpe/tts_time")


DATE_CLIP_DIR = os.environ.get("VOICE_DATE_CLIPS", "/data/ai_cpe/tts_date")


def _trim_frames(raw):
    """去掉片段首尾静音（piper 每段前后各带 ~0.3s），留 20ms 余量。"""
    import array
    a = array.array("h")
    a.frombytes(raw)
    step = 441          # 20ms @22050
    idx = [i for i in range(0, len(a) - step, step)
           if max(abs(x) for x in a[i:i + step]) > 300]
    if not idx:
        return raw
    st = max(0, idx[0] - 441)
    en = min(len(a), idx[-1] + step + 441)
    if en <= st:
        return raw
    return a[st:en].tobytes()


def _play_clips(clip_dir, ids):
    """把若干片段拼成一句播放；缺文件返回 False（调用方回落正常 TTS）。"""
    if not os.path.isdir(clip_dir):
        return False
    try:
        frames = []
        rate = 22050
        for i in ids:
            fp = os.path.join(clip_dir, "%03d.wav" % i)
            if not os.path.exists(fp):
                return False
            with wave.open(fp, "rb") as w:
                rate = w.getframerate()       # 片段可能是 piper 22.05k 或百度 16k
                frames.append(_trim_frames(w.readframes(w.getnframes())))
        gap = b"\x00\x00" * int(rate * 0.05)  # 50ms 静音
        body = gap.join(frames)
        out = "/tmp/voice_fast.wav"
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(body)
        dur = len(body) / 2.0 / 22050.0
        mute_for(dur + 0.8)
        subprocess.run(["aplay", "-D", PLAY_DEV, "-q", out],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        return True
    except Exception as e:
        print("[TTS] fast_clip failed: %s" % e, flush=True)
        return False


def play_time_fast(period, hour12, minute):
    """“上午10点24分” —— 不念“现在是”，少一段更快。"""
    pi = {"早上": 1, "上午": 1, "下午": 2, "晚上": 3, "凌晨": 4}.get(period)
    if pi is None:
        return False
    if minute == 0:
        mi = 17
    elif minute < 10:
        mi = 18 + minute - 1
    else:
        mi = 27 + (minute - 10)
    return _play_clips(TIME_CLIP_DIR, (pi, 5 + (hour12 - 1), mi))


def play_date_fast(month, day, weekday_cn):
    """“11月6日，星期五” 片段拼接。"""
    wi = "一二三四五六日".find(weekday_cn)
    if wi < 0:
        return False
    return _play_clips(DATE_CLIP_DIR, (0, month, 13 + day - 1, 44 + wi))


def remote_play(path):
    """把 TTS 音频推到笔记本，由笔记本用蓝牙 A2DP 播到小米音箱。"""
    try:
        data = open(path, "rb").read()
        ctype = "audio/mpeg" if str(path).endswith(".mp3") else "audio/wav"
        req = urllib.request.Request(BT_PLAY_URL, data=data, headers={"Content-Type": ctype}, method="POST")
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status == 200
    except Exception as e:
        print("[TTS] bt_play failed: %s" % type(e).__name__, flush=True)
        return False




def _split_speech(text, max_parts=3):
    """按标点切成 1-3 段，便于首段先播（2026-11-23 降首包延迟）。"""
    parts = [x.strip() for x in re.split(r"[。！？；，、]", text) if x.strip()]
    if not parts:
        return [text]
    if len(parts) <= max_parts:
        return parts
    per = (len(parts) + max_parts - 1) // max_parts
    return ["，".join(parts[i:i + per]) for i in range(0, len(parts), per)][:max_parts]

def speak(text):
    if not text:
        return
    if _vs:
        _vs.set_state("speaking", text[:20])
    text = text.strip()
    # 跳过开头非中文（模型偶发英文思考残留），避免整条被误判"无法播报"（2026-09-21 实测）。
    _cn = re.search(r'[\u4e00-\u9fff]', text)
    if _cn and _cn.start() > 0:
        text = text[_cn.start():]
    text = text.strip()[:120]
    cn = len(re.findall(r'[\u4e00-\u9fff]', text))
    if len(text) > 10 and cn / len(text) < 0.3:
        text = "回复内容暂时无法播报，请稍后再试。"
    _m = re.match(r"^现在是(早上|上午|下午|晚上|凌晨)(\d{1,2})点(\d{1,2})分$", text)
    if _m and play_time_fast(_m.group(1), int(_m.group(2)), int(_m.group(3))):
        print("[LATENCY] time_fast_ok text=%r" % text, flush=True)
        return
    _d = re.match(r"^现在是(\d{1,2})月(\d{1,2})日，星期([一二三四五六日])$", text)
    if _d and play_date_fast(int(_d.group(1)), int(_d.group(2)), _d.group(3)):
        print("[LATENCY] date_fast_ok text=%r" % text, flush=True)
        return
    # === 播报优化②：分句流水线（首句合成完立即播，后续边播边合成）===
    if (fast_tts is not None and fast_tts.CFG["enabled"]
            and fast_tts.CFG["chunk_by_punct"]
            and len(text) > fast_tts.CFG["max_chunk"]):
        _chunks = fast_tts.split_sentences(text, fast_tts.CFG["max_chunk"])
        if len(_chunks) > 1:
            mute_for(30.0)
            try:
                if fast_tts.speak_chunks(_chunks):
                    return
            except Exception as _e:
                print("[FAST-TTS] 流水线失败，回退: %s" % _e, flush=True)

    # 旧逻辑保留作回退（VOICE_FAST_CHUNK=0 时生效）
    if len(text) > 24 and os.environ.get("VOICE_TTS_CHUNK", "1") == "1":
        _parts = _split_speech(text)
        if len(_parts) > 1:
            for _p in _parts:
                speak(_p)
            return
    # === 播报优化：内存缓存直放（任务①：固定语句 <50ms 出声）===
    if fast_tts is not None and fast_tts.CFG["enabled"]:
        _hit = fast_tts.load_to_mem(text)
        if _hit is not None:
            _data, _dur = _hit
            mute_for(_dur + 0.8)
            _t0 = time.monotonic()
            _ok, _play_s = fast_tts.play_wav_bytes(_data)
            if _ok:
                print("[LATENCY] fast_mem_hit_s=%.4f text=%r"
                      % (time.monotonic() - _t0, text), flush=True)
                return

    started = time.monotonic()
    disposable = False
    mp3 = None
    mute_for(30.0)          # 播报期间不开耳（结束后再收紧为 MUTE_TAIL_S）
    try:
        try:
            mp3, disposable = prepare_tts(text)
        except Exception as e:
            print("[TTS] synthesis failed: %s" % type(e).__name__, flush=True)
            # 已预热的本地提示，无需再等待网络。
            mp3, disposable = prepare_tts(FAST_TIMEOUT_TEXT)
        print("[LATENCY] tts_ready_s=%.3f text=%r" % (time.monotonic() - started, text), flush=True)
        if os.environ.get("TTS_OUTPUT", "bt") != "local" and remote_play(mp3):
            print("[TTS] played via BT speaker", flush=True)
            return
        if str(mp3).endswith(".wav"):
            p2 = subprocess.Popen(["aplay", "-D", PLAY_DEV, "-q", mp3],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                p2.wait(timeout=25)
            except subprocess.TimeoutExpired:
                p2.kill()
                p2.wait()
                raise
        else:
            p1 = subprocess.Popen([MPG123, "-q", "-s", "--rate", "48000", mp3],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                p2 = subprocess.Popen(["aplay", "-D", PLAY_DEV, "-f", "S16_LE", "-r", "48000",
                                       "-c", "1", "-q"], stdin=p1.stdout, stderr=subprocess.DEVNULL)
                p1.stdout.close()
                try:
                    p2.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    p2.kill()
                    p2.wait()
                    raise
            finally:
                if p1.poll() is None:
                    p1.terminate()
                p1.wait(timeout=2)
    except Exception as e:
        print("speak error:", e, flush=True)
    finally:
        mute_set(MUTE_TAIL_S)      # 播完立刻收紧（不能用 max，否则会聋 30 秒）
        if disposable and mp3:
            os.unlink(mp3)


def respond(clean):
    if _vs:
        _vs.set_state("thinking", clean[:20])
    """一轮回答：本地意图(时间/计算/天气/灯控)优先本地直答，其余按模式走模型通道。

    2026-11-02 根因修复：旧版在 mode=='mt200-local' 时无条件 return，导致
    下面的 classify/本地快路径全部变成死代码，且 hard_secs=180，简单问题也会等 3 分钟。
    """
    from model_mode import get_mode, bind_handler, ModeError
    try:
        mode = get_mode()
    except ModeError as exc:
        speak(str(exc))
        return None

    intent, slots = classify(clean)
    vlog("route", text=clean, intent=intent, mode=mode)

    simple = intent in ('LOCAL_DATE_TIME', 'LOCAL_CALCULATOR', 'WEATHER', 'EMPTY') or (
        intent == 'DEVICE_CONTROL' and slots.get('tool') == 'control_bulb')
    if simple:
        # 本地意图不经过模型，直接本地 handler（毫秒级返回）
        handler = _hermes_turn_handler
        hard, giveup = 7, FAST_TIMEOUT_TEXT
    else:
        handler = bind_handler(mode, _hermes_turn_handler, _local_turn_handler)
        hard = 45 if mode == 'mt200-local' else HARD_TIMEOUT_SECS
        giveup = GIVEUP_TEXT
    return handle_turn(clean, handler, speak, hard_secs=hard, wait_secs=30, giveup_text=giveup)


# 仅识别句首完整称呼；保留“你好”的兼容入口，去掉单字误触发。
# 2026-09-21：用户口音下 paraformer 稳定把“小皮”听成“小提”（设备实测 2 次），
# 必须把小提/下提/小蹄纳入变体，否则“你好小提”会被剥成残句“小提”当命令送问答。
_WAKE_PREFIX = re.compile(r"^(?:你好[，,、\s]*(?:(?:小吉他|小吉它|小皮皮|小pipi|小皮|小提|下提|小蹄|下皮|下题|小屁|下屁|小批|小披|夏丁|下爹|夏皮|小陈|小晨|小成|小城))?|小吉他|小吉它|小皮皮|小pipi|小皮|小提|下提|小蹄|下皮|下题|小屁|下屁|小批|小披|小陈|小晨|小成|小城)[，,。.!！?？\s]*", re.I)


def is_idle_command(text):
    """待机态允许直接说的高置信短命令（避免必须每次喊唤醒词）。

    2026-11-02：用户反馈“连续说开灯没反应”——对话窗口 12s 过后回到只认唤醒词，
    裸命令被丢弃。这里只放行长度 <=12 且模式明确的灯控/时间/天气，降低误触发。
    """
    s = (text or "").strip()
    if not s:
        return False
    if is_calc(s):
        return True
    # 2026-11-23：自然提问（不带唤醒词）也要能答；限定疑问词 + 长度，避免电视噪声误触发
    if len(s) <= 25 and re.search(r"(怎么回事|为什么|是什么|什么是|介绍|怎么样|如何|是谁|在哪|多少|能不能|可以吗|吗[？?]?$)", s):
        return True
    if len(s) > 12:
        return False
    if re.search(r"(打开|关闭|开|关).{0,2}灯|灯.{0,2}(打开|关闭|开|关)", s):
        return True
    if re.search(r"^(现在)?几点(了|钟)?$|^(现在)?(什么)?时间$", s):
        return True
    # 2026-11-06：现场直接问“广州什么天气”被丢（没喊小皮又不在白名单）——补城市+天气句式；
    # 同时收紧“今天天气不错”这类陈述，避免旁人闲聊触发
    if re.search(r"^今天.{0,6}天气(怎么样|如何|咋样|好吗)?$", s):
        return True
    if re.search(r"^天气(怎么样|如何|咋样)$", s):
        return True
    if re.search(r"^[\u4e00-\u9fff]{2,6}(什么|咋样)?天气(怎么样|如何|咋样)?$", s):
        return True
    if re.search(r"^(看看|看一眼|有人吗|画面|摄像头)", s) or "画面里" in s or "在干什么" in s:
        return True
    return False


def _wake_norm(text):
    """ASR 截断容错：'好小皮' / '好小屁' 这类丢了开头'你'的，补回去再匹配。"""
    t = (text or "").strip()
    # ASR 变体：小 p / 小 pi / 中间插空格 -> 小皮
    t = re.sub(r"小\s*[pP][iI]?", "小皮", t)
    t = re.sub(r"\s+", "", t)
    if t.startswith("好小") or t.startswith("好下"):
        t = "你" + t
    return t


def is_wake(text):
    return bool(_WAKE_PREFIX.match(_wake_norm(text)))


def strip_wake(text):
    """剥离开头唤醒词。ASR 循环输出（如"你好下皮"×70）全部剥掉：
    剥完为空 = 纯唤醒呼叫（按"在呢/我在听"处理），避免循环垃圾被当成命令送后端。"""
    s = _wake_norm(text).strip().strip("，,。.!！?？ ")
    while s:
        s2 = _WAKE_PREFIX.sub("", s, count=1).strip("，,。.!！?？ ")
        if s2 == s:
            break
        s = s2
    return s


# 休眠态唤醒：必须带"你好"+小皮族称呼（不接受裸"你好"/裸"小皮"，避免轻易启动）。
_SLEEP_WAKE = re.compile(r"^(?:你好[，,、\s]*(?:小皮皮|小pipi|小皮|小提|下提|小蹄|下皮|下题|小屁|下屁|小批|小披|夏丁|下爹|夏皮|小陈|小晨|小成|小城))", re.I)


def is_sleep_wake(text):
    return bool(_SLEEP_WAKE.match(_wake_norm(text)))


SLEEP_EXACT = ("休息", "休息吧", "睡觉", "退下")


def _is_sleep_cmd(raw_text, clean):
    """休眠口令判定(2026-09-28 加固)：唤醒词引导的短口令，或极短的明确口令。
    会议/嘈杂环境里长句串词（如"那我们先休息一下吧"）不再误触发休眠。"""
    if not any(w in clean for w in SLEEP_WORDS):
        return False
    k = clean.strip("，,。.!！?？ ")
    if k in SLEEP_EXACT:
        return True
    return len(k) <= 8 and is_wake(raw_text)

# 默认城市：用户只说「今天天气怎么样」而没报城市名时使用（可用 VOICE_DEFAULT_CITY 覆盖）
DEFAULT_CITY = os.environ.get("VOICE_DEFAULT_CITY", "上海")

CITIES = ["上海", "北京", "广州", "深圳", "杭州", "南京", "成都", "重庆", "武汉",
          "西安", "天津", "苏州", "长沙", "郑州", "青岛", "沈阳", "大连", "厦门",
          "福州", "合肥", "昆明", "哈尔滨", "济南", "宁波", "无锡", "香港", "澳门", "台北",
          # 新疆地名（口音优化设计 §6.1：加入实际业务需要的地名）
          "乌鲁木齐", "喀什", "伊犁", "克拉玛依", "吐鲁番", "阿克苏",
          "和田", "库尔勒", "昌吉", "哈密", "石河子", "阿勒泰", "博乐", "奎屯"]


def extract_city(text):
    for c in CITIES:
        if c in text:
            return c
    return None


# SG885G 上的 NLU HTTP 服务；失败时回退到本机 tiny_nlu
SG_NLU_URL = os.environ.get("SG_NLU_URL", "http://172.25.25.240:18094/nlu")


def _small_nlu_route(text):
    """优先本机模型；SG885G 服务作为远程备用/验证。

    远程 ZT 路径实测约 1.5s，不能作为语音主路径；本机约 10ms。
    设置 SG_NLU_FIRST=1 可临时强制远程优先（仅测试用）。
    """
    force_remote = os.environ.get("SG_NLU_FIRST", "0") == "1"
    if not force_remote and _small_nlu is not None:
        try:
            label, meta = _small_nlu.route(text)
            if label and label != "LOW_CONFIDENCE":
                return label, meta
        except Exception:
            pass
    if SG_NLU_URL:
        try:
            url = SG_NLU_URL + "?text=" + urllib.parse.quote(text)
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                data = json.load(resp)
            label = data.get("intent")
            meta = data.get("meta") or {}
            if label and label != "LOW_CONFIDENCE":
                meta = dict(meta)
                meta["runtime"] = "sg885g"
                return label, meta
        except Exception:
            pass
    if not force_remote and _small_nlu is not None:
        try:
            return _small_nlu.route(text)
        except Exception:
            return None
    return None


def _small_nlu_classify(text):
    """小型模型 fallback：只在原规则/NLU 补强都没命中时调用。

    高置信度才返回可执行意图；CHAT 映射为 LLM_OR_HERMES，低置信度返回 None。
    """
    if len(text) < 4:
        return None
    try:
        label, meta = _small_nlu_route(text)
    except Exception:
        return None
    if label == "LOW_CONFIDENCE":
        return None
    conf = meta.get("confidence", 0.0)
    slots = meta.get("slots") or {}
    base = {"nlu_confidence": conf, "nlu_source": "small_model",
            "nlu_runtime": meta.get("runtime", "local")}
    if label == "CHAT":
        return "LLM_OR_HERMES", dict(base)
    if label == "DEVICE_CONTROL":
        # 安全闸：小模型不能把“没有没有”之类噪声判成灯控；必须有灯相关的明确词。
        if "灯" not in text:
            return None
        action = slots.get("action")
        if action not in ("on", "off", "status"):
            action = "on" if "开" in text else ("off" if "关" in text else "status")
        out = dict(base)
        out.update({"tool": "control_bulb", "action": action})
        return "DEVICE_CONTROL", out
    if label == "WEATHER":
        if not any(k in text for k in WEATHER_KEYS):
            return None
        out = dict(base)
        out["city"] = slots.get("city")
        return "WEATHER", out
    if label == "STOCK_QUOTE":
        if not any(k in text for k in STOCK_KEYS) and not any(k in text for k in STOCK_ALIASES) and not slots.get("stock"):
            return None
        out = dict(base)
        out["query"] = text
        return "STOCK_QUOTE", out
    if label == "LOCAL_DATE_TIME":
        if not (TIME_HEAD.match(text) or re.search(r"几点|时间|日期|星期|几号|周几", text)):
            return None
        return "LOCAL_DATE_TIME", dict(base)
    if label == "LOCAL_CALCULATOR":
        expr = is_calc(text)
        if expr:
            out = dict(base)
            out["expr"] = expr
            return "LOCAL_CALCULATOR", out
        return None
    if label == "PHOTO":
        if not any(k in text for k in ("拍照", "照相", "拍张", "拍个", "照一张", "照张")):
            return None
        out = dict(base)
        out["tool"] = "take_photo"
        return "DEVICE_CONTROL", out
    if label == "VISION":
        if not any(k in text for k in ("画面", "摄像头", "有人吗", "看看", "看一眼", "看见什么", "在干什么", "在做什么")):
            return None
        return "VLM_VIEW", dict(base)
    return None


def classify(text, _accent_tried=False):
    """纯逻辑意图分类(无副作用,可离线测试)。返回 (intent, slots)。
    优先级(设计文档 §2.2): DEVICE_CONTROL > WEATHER > LOCAL_DATE_TIME > LOCAL_CALCULATOR > (LLM兜底) > HERMES
    关键: WEATHER 必须先于 LOCAL_DATE_TIME,否则"今天上海什么天气"里的"今天"会误命中时间。
    """
    text = to_simplified(text).strip().strip("，,。!！?？ ")
    if not text:
        return "EMPTY", {}
    # 轻量 NLU 预处理：先修正常见 ASR 形近误听，再做同义词/模糊补强。
    nlu_fixes = []
    if nlu is not None:
        text, nlu_fixes = nlu.correct_asr(text)
        text = nlu.normalize(text)
        if nlu_fixes:
            print("[NLU] asr_fix=%r" % (nlu_fixes,), flush=True)
    # 1. 设备控制(最高优先级): 灯泡 / 拍照 / 检测
    if "灯" in text:
        action = "on" if "开" in text else ("off" if "关" in text else "status")
        return "DEVICE_CONTROL", {"tool": "control_bulb", "action": action}
    if any(k in text for k in ["拍照", "照相", "拍一张", "拍个照", "拍个照片",
                               "拍张照", "拍张相", "照一张", "照张相", "拍一下"]):
        if any(k in text for k in ["上传", "传到", "服务器", "immich", "相册", "同步", "保存"]):
            return "DEVICE_CONTROL", {"tool": "photo_upload"}
        return "DEVICE_CONTROL", {"tool": "take_photo"}
    # 残句兜底：只听到"上传/immich"而丢了"拍照"时也要能兜住（2026-09-21 实测漏失）。
    if any(k in text for k in ["上传", "传到", "同步"]) and any(
            k in text for k in ["照片", "相片", "immich", "相册", "拍"]):
        return "DEVICE_CONTROL", {"tool": "photo_upload"}
    # 场景③ 找照片（2026-10-15）：找/搜/查/看 + 照片类词 → Immich 检索推送
    if any(k in text for k in ["找", "搜", "查", "看"]) and any(
            k in text for k in ["照片", "相片", "图片", "相册"]):
        return "DEVICE_CONTROL", {"tool": "find_photos", "query": text}
    # 本地 VLM 看图（MT200 边缘推理，不上云）
    if any(k in text for k in ["画面", "摄像头", "有人吗", "看看", "看一眼", "看见什么",
                               "描述一下", "在干什么", "在做什么", "拍到什么", "看看家"]):
        return "VLM_VIEW", {}
    if any(k in text for k in ["坐姿", "姿势", "体态", "座姿", "做姿", "坐子"]):
        return "DEVICE_CONTROL", {"tool": "detect_posture"}
    if any(k in text for k in ["识别", "是谁", "谁在", "脸识别"]):
        return "DEVICE_CONTROL", {"tool": "face_recognize"}
    if any(k in text for k in ["人脸", "脸检测"]):
        return "DEVICE_CONTROL", {"tool": "detect_face"}
    if any(k in text for k in ["检测", "檢查", "检查"]):
        return "DEVICE_CONTROL", {"tool": "detect_face"}
    # 2. 天气/实时(必须先于时间,处理"今天...天气"的关键词重叠)
    if any(k in text for k in WEATHER_KEYS):
        return "WEATHER", {"city": extract_city(text)}
    # 2b. 实时行情(同属 §2.2 的 REALTIME 带,故先于时间/计算器)。
    #     这里只做纯关键词判定,代码解析(可能联网)留给 dispatch。
    if is_stock_query(text):
        return "STOCK_QUOTE", {"query": text}
    # 3. 时间/日期
    # 2026-11-05：paraformer 常把环境音拼在问句后面（实测“现在几点朋友后面上次很多人…”），
    # 原来 fullmatch 直接漏掉，落到大模型后回答“没有查时间的工具”。句首命中且总长≤30 即按时间处理。
    if TIME_PATTERN.fullmatch(text) or (len(text) <= 30 and TIME_HEAD.match(text)):
        return "LOCAL_DATE_TIME", {}
    # 4. 本地计算器
    expr = is_calc(text)
    if expr:
        return "LOCAL_CALCULATOR", {"expr": expr}
    # 4b. 轻量 NLU 补强：同义词、模糊匹配、常见 ASR 纠错后的意图。
    #     只补规则未命中的部分；命中后仍由 dispatch 统一执行。
    if nlu is not None:
        hit = nlu.match_intent(text)
        if hit:
            _intent, _slots = hit
            _slots = dict(_slots)
            _slots.setdefault("nlu_fixes", nlu_fixes)
            return _intent, _slots
    # 4c. 小型意图+槽位模型兜底：只在规则/NLU 都没命中时使用；
    #     置信度不足或模型缺失时保持原 LLM/澄清路径。
    _model_hit = _small_nlu_classify(text)
    if _model_hit:
        _intent, _slots = _model_hit
        _slots = dict(_slots)
        _slots.setdefault("nlu_fixes", nlu_fixes)
        print("[NLU_MODEL] %r -> %s %.3f" % (text, _intent, _slots.get("nlu_confidence", 0)), flush=True)
        return _intent, _slots
    # 5. 新疆口音近音纠错(设计 §6.3): 前面都没命中时,才尝试把疑似"口音误识别的
    #    控制命令"拉回已知设备命令,再分类一次。只在此兜底位置触发 => 标准普通话
    #    已在上面命中的意图绝不会被纠错改写,保护基线不退化(设计 §2)。
    if accent_correct is not None and not _accent_tried:
        fix = accent_correct.correct_command(text)
        if fix is not None:
            fixed_intent, fixed_slots = classify(fix["corrected"], _accent_tried=True)
            if fixed_intent == "DEVICE_CONTROL":
                fixed_slots = dict(fixed_slots)
                fixed_slots["accent_fix"] = fix  # 保留纠错溯源,便于日志与回滚
                print("[ACCENT] %r -> %r (dist=%d)" % (text, fix["corrected"], fix["distance"]), flush=True)
                return fixed_intent, fixed_slots
    # 6. 交给上层: 先 LLM 函数调用兜底,再 Hermes
    # 2026-09-21 实测：≤3 字的碎片(嗯/哦/好好/喂你好/奥特曼)送问答必空转 19 秒+乱答，
    # 本地快速回“请再说一下”体验更好（已知指令如“开灯/几点/坐姿”都在前面已命中）。
    if len(text) <= 3:
        return "EMPTY", {}
    return "LLM_OR_HERMES", {
        "nlu_confidence": 0.0,
        "nlu_source": "none",
        "nlu_fixes": nlu_fixes,
    }


def dispatch(intent, slots, text):
    """按分类结果执行(有副作用)。返回 (reply, need_hermes)。"""
    if intent == "EMPTY":
        return "", False        # 静默（用户要求：平时不要乱说话）
    if intent == "DEVICE_CONTROL":
        tool = slots["tool"]
        if tool == "control_bulb":
            return execute_tool("control_bulb", {"action": slots["action"]}), False
        if tool == "find_photos":
            try:
                import photo_find
                return photo_find.handle(slots.get("query", text)), False
            except Exception as e:
                print("[FINDPHOTOS] error: %s" % str(e)[:120], flush=True)
                return "照片检索出错，请稍后再试", False
        return execute_tool(tool, {}), False
    if intent == "VLM_VIEW":
        try:
            import vlm_client
            r = vlm_client.describe(None, timeout=90)
            if r:
                return r, False
            return "本地视觉模型暂时不可用（MT200 推理服务未就绪），画面本身是正常的。", False
        except Exception as e:
            print("[VLM] error: %s" % str(e)[:120], flush=True)
            return "本地视觉模型暂时不可用。", False
    if intent == "WEATHER":
        city = slots.get("city")
        if not city:
            return "你想查哪个城市的天气呢？", False
        return execute_tool("get_weather", {"city": city}), False
    if intent == "STOCK_QUOTE":
        found = resolve_symbol(slots.get("query", text))
        if not found:
            return "暂时查不到这只股票的行情，可能名称听错了。", False
        try:
            _q = get_stock_quote(found[0])
        except Exception:
            _q = ""
        if not (_q or "").strip():
            return "暂时查不到实时行情，请稍后再试。", False
        return _q, False
    if intent == "LOCAL_DATE_TIME":
        return get_time_now(text), False
    if intent == "LOCAL_CALCULATOR":
        val = safe_calc(slots["expr"])
        if val is not None:
            return "%s" % val, False
        # 解析失败则兜底给 LLM/Hermes
        intent = "LLM_OR_HERMES"
    # LLM 函数调用兜底(抗误听)。注意:模型的"我查不了"不是答案,
    # 实时数据类问题不带工具作答也有编造风险 —— 两种都必须转 Hermes(§3.3/§11)。
    try:
        reply, used_tool = llm_tools(text)
        if reply and not is_capability_refusal(reply) and (used_tool or not needs_live_data(text)):
            return reply, False
        if reply:
            print("[ROUTE] escalate reason=%s reply=%r" % (
                "refusal" if is_capability_refusal(reply) else "live-data", reply[:40]), flush=True)
    except Exception:
        pass
    return None, True


def route(text):
    """分流(保持原签名向后兼容)。返回 (reply, need_hermes)。"""
    intent, slots = classify(text)
    return dispatch(intent, slots, text)


# ======================================================================
# Conversation Manager: turn_id 隔离 + 30/60 秒双超时(设计文档 §4/§5/§7)
# ======================================================================
_turn_seq = itertools.count(1000)
_current_turn_id = None       # 全局"当前有效轮",用于迟到结果丢弃
_turn_lock = threading.Lock()


class Turn:
    """单轮对话状态。每轮全新创建 = 每轮状态重置(§5.1)。"""
    __slots__ = ("id", "text", "start", "wait_prompt_played",
                 "expired", "cancelled", "done", "result")

    def __init__(self, text, clock):
        self.id = next(_turn_seq)
        self.text = text
        self.start = clock()
        self.wait_prompt_played = False
        self.expired = False
        self.cancelled = False
        self.done = False
        self.result = None


def new_turn(text, clock=time.monotonic):
    """开启新一轮:分配 turn_id 并设为当前有效轮(§5:新问题优先,取消旧轮)。"""
    global _current_turn_id
    turn = Turn(text, clock)
    with _turn_lock:
        _current_turn_id = turn.id
    return turn


def accept_result(turn, response):
    """进入 TTS 前的统一校验(§4.1/§5.3):turn_id/expired/cancelled 三态,任一不符即丢弃。"""
    if response is None:
        return False
    if turn.expired or turn.cancelled:
        print("[TURN=%d] DISCARD reason=expired/cancelled" % turn.id, flush=True)
        return False
    with _turn_lock:
        if turn.id != _current_turn_id:
            print("[TURN=%d] DISCARD reason=stale current=%s" % (turn.id, _current_turn_id), flush=True)
            return False
    return True


def handle_turn(text, handler, tts,
                clock=time.monotonic, sleep=time.sleep,
                wait_secs=WAIT_PROMPT_SECS, hard_secs=HARD_TIMEOUT_SECS,
                poll=0.2, giveup_text=GIVEUP_TEXT):
    """最外层轮管理(§7 状态机的非阻塞实现)。
      handler(text, turn) -> reply 字符串 (在后台线程执行,可能耗时/联网/调 Hermes)
      tts(text)          -> 播报
    计时起点 = 进入本函数(对应 ASR 得到最终文本)。返回本轮 Turn 对象(便于测试断言)。
    """
    turn = new_turn(text, clock)
    print("[TURN=%d] ROUTER text=%r" % (turn.id, text), flush=True)

    box = {}
    def _work():
        try:
            box["result"] = handler(text, turn)
        except Exception as e:
            box["error"] = e
        finally:
            turn.done = True

    th = threading.Thread(target=_work, daemon=True)
    th.start()

    while not turn.done:
        elapsed = clock() - turn.start
        if elapsed >= hard_secs:
            # 60 秒:强制结束本轮,迟到结果后续会被 accept_result 丢弃
            turn.expired = True
            turn.cancelled = True
            print("[TURN=%d] TIMEOUT hard=%ds -> giveup" % (turn.id, hard_secs), flush=True)
            tts(giveup_text)
            return turn
        if elapsed >= wait_secs and not turn.wait_prompt_played:
            # 30 秒:仅一次"请稍等。",不标记完成,后台继续
            turn.wait_prompt_played = True
            print("[TURN=%d] WAIT_PROMPT at=%ds" % (turn.id, wait_secs), flush=True)
            tts(WAIT_PROMPT_TEXT)
        sleep(poll)

    # 后台已完成:再次校验才允许进入 TTS
    reply = box.get("result")
    if "error" in box:
        print("[TURN=%d] HANDLER_ERROR %s" % (turn.id, box["error"]), flush=True)
    if accept_result(turn, reply):
        print("[TURN=%d] RESPONSE=%r" % (turn.id, reply), flush=True)
        print("[TURN=%d] TTS_START" % turn.id, flush=True)
        tts(reply)
        print("[TURN=%d] TTS_DONE" % turn.id, flush=True)
        vlog("tts", text=str(reply)[:80], ok=True)
    turn.result = reply
    return turn


def _hermes_turn_handler(clean, turn):
    """真实业务 handler:本地/天气/计算立即返回;复杂问题走在线通道。

    2026-11-02：在线模式优先走 llm_gateway 的在线通道（与 Hermes 同一 provider/key，
    免去每次起 `hermes chat` 子进程的 10s+ 开销）；网关异常时回退原 CLI 路径。
    """
    reply, need_hermes = route(clean)
    if need_hermes:
        try:
            from llm_gateway import ask as _gw_ask
            reply = _gw_ask(clean, timeout=45)
        except Exception:
            reply = hermes_ask(clean)
    if not (reply or "").strip():
        reply = "我在，请说。"
    return reply

def _local_turn_handler(clean, turn):
    from offline_agent import run
    from model_mode import get_mode
    if needs_live_data(clean):
        return "当前为离线模式，不能查询实时天气或行情。"
    # 普通知识问答无需模型生成工具JSON；设备请求仍严格走受限Agent。
    intent, slots = classify(clean)
    mode = get_mode()
    # 第 4 步：无大模型模式不做 LLM 兜底；低置信度请求澄清。
    if intent == 'EMPTY':
        return ""
    if intent == 'LLM_OR_HERMES' and mode == 'cpu-local':
        cand = slots.get('nlu_candidate')
        if cand:
            return "我听到的意图不太确定（可能是%s），请再说一遍。" % cand
        return "这个我还没完全听懂；当前是无大模型模式，请换个说法。"
    tool_words = ('照片', '图片', '相册', '视觉', '人脸', '坐姿', '摄像', '视频',
                  '网络', '选网', '存储', '文件', 'NAS', 'CasaOS', '灯', '设备')
    if intent == 'LLM_OR_HERMES' and not any(word.lower() in clean.lower() for word in tool_words):
        from llm_gateway import ask, ModelError as LocalModelError
        try:
            return ask(clean, timeout=120)
        except LocalModelError:
            return '本地模型暂不可用，没有调用云端。'
    if intent == 'LOCAL_DATE_TIME':
        return get_time_now()
    # NLU 已明确识别出的设备控制/计算/视觉任务，直接走统一 dispatch，
    # 不再让 offline_agent 的旧正则重判一遍（否则“把客厅灯打开”这类同义说法会漏掉）。
    if intent in ('DEVICE_CONTROL', 'LOCAL_CALCULATOR', 'VLM_VIEW'):
        try:
            reply, need = dispatch(intent, slots, clean)
            if reply:
                return reply
        except Exception as e:
            print("[NLU] dispatch error: %s" % str(e)[:120], flush=True)
    result = run(clean)
    reply = (result or {}).get("reply") or "本地任务未完成。"
    return reply

def _turn_handler(clean, turn):
    from model_mode import get_mode, bind_handler
    return bind_handler(get_mode(), _hermes_turn_handler, _local_turn_handler)(clean, turn)



def main():
    if os.path.isfile("/data/ai_cpe/streaming/enabled"):
        from streaming.stream_wake import run
        return run(sys.modules[__name__])
    print("voice_assistant started: rec=%s play=%s vad=%s asr=%s" % (REC_DEV, PLAY_DEV, vad is not None, ASR_ENGINE), flush=True)
    try:
        open("/tmp/voice_hb", "w").write(str(int(time.time())))
    except Exception:
        pass
    asleep = False  # 休眠态：只认完整"你好小皮"才启动（用户 2026-09-21 流程要求）
    if _vs:
        _vs.set_state("sleep", "服务已启动，等待唤醒")

    # ---- 连续 KWS 监听（文档 V1.1 · P1）----
    # 旧逻辑：VAD 切句 → 存 WAV → 送 KWS，切早了会吃掉"皮"、切晚了混入杂音。
    # 新逻辑：连续消费全部音频、滑动窗送 KWS，命中后用缓冲回读，不依赖切句质量。
    # 用 VOICE_CONTINUOUS_KWS=0 可一键回退到旧的 VAD 切句路径。
    _ckws = None
    if os.environ.get("VOICE_CONTINUOUS_KWS", "1") == "1":
        try:
            import wake_listener as _wl
            _ckws = _wl.WakeListener(dev=REC_DEV).start()
            print("[CKWS] continuous KWS enabled: %s" % _ckws.dev, flush=True)
        except Exception as _e:
            print("[CKWS] init failed (%s: %s), fallback to VAD-path"
                  % (type(_e).__name__, _e), flush=True)
            _ckws = None

    while True:
        # IDLE/休眠: 监听唤醒词
        if wait_muted():
            if _ckws:
                _ckws.pause()
            time.sleep(0.3)
            continue

        if _ckws is not None:
            # —— 连续 KWS 路径 ——
            if _ckws.health().get("paused"):
                _ckws.resume()
            _hit = _ckws.wait(timeout=1.0)
            if not _hit:
                # 心跳：让 voice_guard 知道采音在推进
                try:
                    open("/tmp/voice_hb", "w").write(str(int(time.time())))
                except Exception:
                    pass
                continue
            print(">>> CKWS HIT %r %dms" % (_hit.keyword, _hit.kws_ms), flush=True)
            vlog("ckws_hit", kw=_hit.keyword, ms=_hit.kws_ms)
            # 把命中前后的音频落盘，便于复核（含回读窗口，保命令首字）
            try:
                with wave.open("/tmp/voice_wake_hit.wav", "wb") as _w:
                    _w.setnchannels(1)
                    _w.setsampwidth(2)
                    _w.setframerate(16000)
                    _w.writeframes(_hit.audio)
            except Exception:
                pass
            # KWS 已命中唤醒词，直接进入命令录音（不再走 ASR 兜底）
            _ckws.pause()
            if _vs:
                _vs.set_state("asr", "采集语音")
            if not vad_record("/tmp/voice_rec.wav", max_s=5,
                              start_wait_s=3.0, end_sil_ms=700):
                # 只有唤醒词、没有后续命令 → 应答"在呢"
                text = _hit.keyword
            else:
                text = transcribe("/tmp/voice_rec.wav", use_prompt=False) or ""
                # 若命令里自带唤醒词，去掉
                text = strip_wake(text) or text
            print("[CKWS] cmd=%r" % text, flush=True)
        else:
            # —— 旧 VAD 路径（回退用）——
            # 尾部静音放宽到 1400ms：容忍“你好…小皮”中间的停顿（用户反馈第一遍常被切掉）
            if not vad_record("/tmp/voice_rec.wav", max_s=5, start_wait_s=86400, end_sil_ms=700):
                continue
        # 取证：每次 VAD 切出的片段都留一份，便于事后用 KWS/ASR 复核
        # 为什么：不落盘就无法判断"没听到"还是"切错了"；保留最近 30 个
        try:
            import shutil as _shutil, glob as _glob, os as _os
            _cap = "/tmp/va_cap_%d.wav" % int(time.time() * 1000)
            _shutil.copy("/tmp/voice_rec.wav", _cap)
            _old = sorted(_glob.glob("/tmp/va_cap_*.wav"))
            for _f in _old[:-30]:
                try:
                    _os.remove(_f)
                except Exception:
                    pass
        except Exception:
            pass
        if wait_muted():
            continue
        # 连续 KWS 路径已在上面的分支里确定了 text（KWS 命中 + 命令录音），
        # 这里直接跳到统一的收尾处理，不再走旧的 ASR 兜底判定。
        if _ckws is not None:
            pass
        elif asleep:
            # 休眠态：KWS 只认完整“你好小皮”（keywords_wakeonly 表里只有完整称呼），其余一律静默无视。
            if not kws_hit("/tmp/voice_rec.wav", KWS_WAKEONLY_FILE):
                _t = transcribe("/tmp/voice_rec.wav", use_prompt=False)
                print("[miss] sleep kws=miss asr=%r" % _t, flush=True)
                if not is_sleep_wake(_t):
                    continue
                text = _t
                print(">>> WAKE(sleep,asr)", flush=True)
            else:
                text = transcribe("/tmp/voice_rec.wav", use_prompt=False)
                print(">>> WAKE(sleep)", flush=True)
        else:
            # 平时（非休眠）：KWS 声学门为主，未命中时用 ASR 文本兜底（严格：须含完整“你好小皮”）
            if not kws_hit("/tmp/voice_rec.wav", KWS_KEYWORDS_FILE):
                # 未命中留证：给下一次排查用（保留最近 3 条）
                try:
                    import shutil as _sh
                    _rm = audioop.rms(open("/tmp/voice_rec.wav", "rb").read()[-2000:], 2)
                    _dur = 0.0
                    with wave.open("/tmp/voice_rec.wav") as _w:
                        _dur = _w.getnframes() / float(_w.getframerate() or 1)
                    print("[miss] dur=%.1fs kws=miss" % _dur, flush=True)
                    _sh.copy("/tmp/voice_rec.wav", "/tmp/va_miss_%d.wav" % int(time.time()))
                except Exception:
                    pass
                _t = transcribe("/tmp/voice_rec.wav", use_prompt=False)
                print("[miss] asr=%r" % _t, flush=True)
                vlog("miss", asr=_t)     # 带时间戳留存，便于事后判断“没听到”还是“没匹配”
                if not (is_wake(_t) or is_sleep_wake(_t)):
                    if is_idle_command(_t):
                        text = _t
                        vlog("direct", asr=_t)
                        print(">>> DIRECT(cmd) %r" % _t, flush=True)
                    else:
                        continue
                else:
                    text = _t
                    print(">>> WAKE(asr-fallback)", flush=True)
            else:
                text = transcribe("/tmp/voice_rec.wav", use_prompt=False)
                print("[wake-asr] %r" % text, flush=True)
        clean = strip_wake(text)
        # 2026-11-05：唤醒后必须退出休眠态。此前 asleep 只置 True 从未置 False，
        # 一旦说过“小皮休息”，之后每句话都被当休眠态静默，表现为“喊一次不响应/要喊两次”。
        asleep = False
        if _vs:
            _vs.set_state("awake", clean[:20])
        vlog("wake", asr=text, clean=clean)
        # "小皮，休息" -> 休眠（"不要轻易启动"，直到再次听到"你好小皮"）
        if clean and any(w in clean for w in SLEEP_WORDS):
            speak("好的")
            asleep = True
            if _vs:
                _vs.set_state("sleep", "用户要求休眠")
            continue
        # 只喊唤醒词（含 '小皮你好小皮小' 剥离后的残渣）⇒ 应答“在呢，请说”，不要送去问答
        if len(clean) <= 2:
            vlog("wake_prompt")
            speak("在呢")
        # "你好小皮，启动工作" -> 工作确认
        elif any(w in clean for w in WORK_WORDS):
            speak("好的，开始工作")
        else:
            respond(clean)
        _drop = [0]
        while True:
            # VAD 录一句；ACTIVE_TIMEOUT 内无人说话则自动退出对话
            if wait_muted():
                continue
            vlog("listen_start")
            if _vs:
                _vs.set_state("listening", "等待用户讲话")
            if not vad_record("/tmp/voice_rec.wav", start_wait_s=ACTIVE_TIMEOUT):
                # 静默退场（不播报）
                vlog("listen_timeout")
                if _vs:
                    _vs.set_state("sleep", "对话超时回休眠")
                break
            t = transcribe("/tmp/voice_rec.wav")
            print("[TURN? ] ASR_TEXT=%r" % t, flush=True)
            vlog("turn", asr=t)
            if is_garbage(t):
                _drop[0] += 1
                vlog("drop", asr=t)
                print("[drop] 幻觉/杂音 %r (第%d次)" % (t[:24], _drop[0]), flush=True)
                if _drop[0] >= 2:
                    break          # 连续捡到垃圾 ⇒ 静默退场，回到只认唤醒词的待机
                # 2026-11-06 用户要求：噪声/幻觉片段不要自说自话（场馆嘈杂常误触发）
                continue
            _drop[0] = 0
            if not t:
                # 静默（用户要求：不要自说自话）
                continue
            # 休息指令：进入休眠（不轻易启动），与普通告别区分
            if any(w in t for w in SLEEP_WORDS):
                speak("好的，我休息了")
                asleep = True
                break
            if any(w in t for w in EXIT_WORDS):
                speak("好的，再见")
                break
            if any(w in t for w in WORK_WORDS):
                speak("好的，开始工作")
                continue
            clean = strip_wake(t)
            if not clean:
                break          # 静默退场
            # 2026-12-07 用户追 4 次无响应：ASR 把“你好小皮”截成“你好小”，
            # strip_wake 剥掉“你好”后只剩“小”(1 个汉字) -> 被下面的 drop_short 静默丢弃，
            # 用户体感 = 喊了几次完全没反应。规则：只要原始文本 t 命中了唤醒词族
            # （含被截断的“你好小/你好小p”），就当作“又在喊它”，重播应答并重置对话计时。
            if is_wake(t):
                # clean 只剩唤醒词的残渣（如“你好小平”剥成“小平”、“你好小”剥成“小”）
                # 就当作“又在喊它”，绝不能送 LLM 当命令（否则会答非所问）
                if re.fullmatch(r"[\u4e00-\u9fff]?小?[平皮屁批披提蹄陈晨成城平下]?", clean):
                    vlog("rewake", asr=t, clean=clean)
                    print("[rewake] 截断唤醒词 %r -> 应答并继续听" % t[:24], flush=True)
                    speak("在呢")
                    continue
            # 2026-11-06 用户定稿：连续对话内“任意话题”都回答，不再按本地意图过滤。
            # 只保留极短语气词过滤（“嗯/啊”这类噪声），避免环境音触发一轮空对话。
            if len(re.findall(r"[\u4e00-\u9fff]", clean)) < 2:
                vlog("drop_short", asr=clean)
                print("[drop] 过短片段 %r" % clean[:16], flush=True)
                continue
            try:
                # 每轮独立: turn_id 隔离 + 30/60 秒双超时统一在 handle_turn 内管理
                respond(clean)
            except Exception as e:
                print("route error:", e, flush=True)
                vlog("error", where="route", err=str(e)[:200])
                speak("我走神了，再说一次")


if __name__ == "__main__":
    main()
