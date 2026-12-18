// RG660MK 本地语音试点 v1 —— 双 Zipformer 测试链路
//
// 设计要点（对应 START.md）：
//   - 待机：Zipformer 3M KWS 持续接收音频，不用 VAD 放行
//   - 触发：记录音频位置，从触发位置前 500ms 回取
//   - 识别：Streaming Zipformer 14M，边解码边检查端点
//   - 端点：rule1 尾部静音 4.0s / rule2 有输出后 0.8s / rule3 最长 12s
//   - 缓存：2 秒环形缓冲区，单调采样序号定位
//   - 安全：只写本地日志，不执行任何真实控制
//
// 协议（stdin/stdout 逐帧交互，与 wake_worker 一致）：
//   输入：每帧 512 个 int16 样本（LE）
//   输出：每帧一个字符
//     'K' 唤醒命中  'C' 命令完成（下一行输出 JSON）  '-' 无事件
//
// 用法：
//   voice_trial kws_enc kws_dec kws_join kws_tokens keywords \
//               asr_enc asr_dec asr_join asr_tokens
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "sherpa-onnx/c-api/c-api.h"

#define FRAME 512
#define RING_MS 2000
#define PRE_ROLL_MS 500
#define WAIT_CMD_MS 4000
#define MAX_SESSION_MS 12000

#define RING_FRAMES 62
#define PREROLL_FRAMES 9

typedef struct {
    int16_t buf[RING_FRAMES][FRAME];
    int head;                 // 下一个写入位置
    long long seq;            // 单调帧序号
} ring_t;

static ring_t g_ring;

static void ring_push(const int16_t *pcm) {
    memcpy(g_ring.buf[g_ring.head], pcm, FRAME * sizeof(int16_t));
    g_ring.head = (g_ring.head + 1) % RING_FRAMES;
    g_ring.seq++;
}

// 从当前写头往前取 n 帧，按时间顺序送到 out（n 帧 × FRAME）
static int ring_tail(int n, int16_t *out) {
    if (n > RING_FRAMES) n = RING_FRAMES;
    for (int i = 0; i < n; i++) {
        int idx = (g_ring.head - n + i + RING_FRAMES * 2) % RING_FRAMES;
        memcpy(out + i * FRAME, g_ring.buf[idx], FRAME * sizeof(int16_t));
    }
    return n;
}

int main(int argc, char **argv) {
    if (argc != 10) {
        fprintf(stderr, "usage: %s kws_enc kws_dec kws_join kws_tokens keywords "
                        "asr_enc asr_dec asr_join asr_tokens\n", argv[0]);
        return 2;
    }

    // ---------- 1) 唤醒：Zipformer 3M ----------
    static SherpaOnnxKeywordSpotterConfig kc;
    memset(&kc, 0, sizeof(kc));
    kc.feat_config.sample_rate = 16000;
    kc.feat_config.feature_dim = 80;
    kc.model_config.transducer.encoder = argv[1];
    kc.model_config.transducer.decoder = argv[2];
    kc.model_config.transducer.joiner  = argv[3];
    kc.model_config.tokens = argv[4];
    kc.model_config.num_threads = 1;
    kc.model_config.provider = "cpu";
    kc.keywords_file = argv[5];
    kc.keywords_threshold = 0.25f;
    kc.keywords_score = 1.0f;
    kc.num_trailing_blanks = 1;
    kc.max_active_paths = 4;
    const SherpaOnnxKeywordSpotter *kws = SherpaOnnxCreateKeywordSpotter(&kc);
    if (!kws) { fprintf(stderr, "kws create failed\n"); return 3; }

    // ---------- 2) 识别：Streaming Zipformer 14M + 端点 ----------
    static SherpaOnnxOnlineRecognizerConfig rc;
    memset(&rc, 0, sizeof(rc));
    rc.feat_config.sample_rate = 16000;
    rc.feat_config.feature_dim = 80;
    rc.model_config.transducer.encoder = argv[6];
    rc.model_config.transducer.decoder = argv[7];
    rc.model_config.transducer.joiner  = argv[8];
    rc.model_config.tokens = argv[9];
    rc.model_config.num_threads = 1;
    rc.model_config.provider = "cpu";
    rc.decoding_method = "greedy_search";
    rc.enable_endpoint = 1;
    rc.rule1_min_trailing_silence = 4.0f;
    rc.rule2_min_trailing_silence = 0.8f;
    rc.rule3_min_utterance_length = 12.0f;
    const SherpaOnnxOnlineRecognizer *asr = SherpaOnnxCreateOnlineRecognizer(&rc);
    if (!asr) { fprintf(stderr, "asr create failed\n"); return 4; }

    // ---------- 3) 状态 ----------
    const SherpaOnnxOnlineStream *kws_stream = SherpaOnnxCreateKeywordStream(kws);
    const SherpaOnnxOnlineStream *asr_stream = NULL;
    if (!kws_stream) { fprintf(stderr, "kws stream failed\n"); return 5; }

    int in_session = 0;          // 是否已唤醒、正在收命令
    long long wake_frame = 0;    // 唤醒时刻的帧序号
    int frames_after_wake = 0;
    int preroll_done = 0;
    int got_text = 0;
    int last_cmd_ms = 0;
    char latest[4096] = {0};

    memset(&g_ring, 0, sizeof(g_ring));
    setbuf(stdout, NULL);
    putchar('R');

    static int16_t pcm[FRAME];
    static float x[FRAME];

    while (fread(pcm, sizeof(int16_t), FRAME, stdin) == FRAME) {
        // 1) 存入环形缓冲
        ring_push(pcm);
        for (int i = 0; i < FRAME; i++) x[i] = pcm[i] / 32768.f;

        char out = '-';

        // 2) KWS 全程持续接收音频（任务书：不因停顿清空状态；
        //    会话期间也继续，保证说完命令立刻再喊也能唤醒）
        SherpaOnnxOnlineStreamAcceptWaveform(kws_stream, 16000, x, FRAME);
        while (SherpaOnnxIsKeywordStreamReady(kws, kws_stream)) {
            SherpaOnnxDecodeKeywordStream(kws, kws_stream);
            const SherpaOnnxKeywordResult *r =
                SherpaOnnxGetKeywordResult(kws, kws_stream);
            if (r) {
                int hit = (r->keyword && r->keyword[0]);
                fprintf(stderr, "[KWS] kw='%s' in_session=%d f=%d\n",
                        r->keyword ? r->keyword : "", in_session, frames_after_wake);
                SherpaOnnxDestroyKeywordResult(r);
                if (hit) {
                    /* 官方示例：检测到关键词后立即 reset_stream，否则该流
                       停留在"已命中"状态，后续不再产生 ready（连唤必失败）。 */
                    SherpaOnnxResetKeywordStream(kws, kws_stream);
                    /* 无论当前是否在会话中，命中唤醒词都开启新一轮会话 */
                    in_session = 1;
                    got_text = 0;
                    latest[0] = 0;
                    wake_frame = g_ring.seq;
                    frames_after_wake = 0;
                    preroll_done = 0;
                    out = 'K';
                    if (asr_stream) SherpaOnnxDestroyOnlineStream(asr_stream);
                    asr_stream = SherpaOnnxCreateOnlineStream(asr);
                }
            }
        }

        // 3) 会话中：先回补 500ms 历史，再送当前帧
        if (!in_session) {
            putchar(out);
            continue;
        }
        if (!preroll_done) {
            static int16_t pre[PREROLL_FRAMES * FRAME];
            int n = ring_tail(PREROLL_FRAMES, pre);
            for (int f = 0; f < n; f++) {
                static float y[FRAME];
                for (int i = 0; i < FRAME; i++) y[i] = pre[f * FRAME + i] / 32768.f;
                SherpaOnnxOnlineStreamAcceptWaveform(asr_stream, 16000, y, FRAME);
                while (SherpaOnnxIsOnlineStreamReady(asr, asr_stream)) {
                    SherpaOnnxDecodeOnlineStream(asr, asr_stream);
                }
            }
            preroll_done = 1;
        }

        SherpaOnnxOnlineStreamAcceptWaveform(asr_stream, 16000, x, FRAME);
        while (SherpaOnnxIsOnlineStreamReady(asr, asr_stream)) {
            SherpaOnnxDecodeOnlineStream(asr, asr_stream);
        }
        frames_after_wake++;

        // 4) 端点检查
        int ended = SherpaOnnxOnlineStreamIsEndpoint(asr, asr_stream);
        if (ended) {
            const SherpaOnnxOnlineRecognizerResult *res =
                SherpaOnnxGetOnlineStreamResult(asr, asr_stream);
            char ep_text[4096] = {0};
            if (res) {
                const char *t = res->text ? res->text : "";
                snprintf(ep_text, sizeof(ep_text), "%s", t);
                SherpaOnnxDestroyOnlineRecognizerResult(res);
            }
            fprintf(stderr, "[EP] f=%d text='%s'\n", frames_after_wake, ep_text);

            // 去掉开头的唤醒词（任务书：仅移除开头匹配到的唤醒词）
            char *clean = ep_text;
            const char *wakes[] = {"你好小皮", "小皮"};
            for (size_t w = 0; w < sizeof(wakes) / sizeof(wakes[0]); w++) {
                size_t wl = strlen(wakes[w]);
                if (strncmp(clean, wakes[w], wl) == 0) {
                    clean += wl;
                    /* 跳过空格与中英文逗号（中文逗号 UTF-8: EF BC 8C） */
                    while (*clean) {
                        if (*clean == ' ' || *clean == ',') { clean++; continue; }
                        if ((unsigned char)clean[0] == 0xEF &&
                            (unsigned char)clean[1] == 0xBC &&
                            (unsigned char)clean[2] == 0x8C) { clean += 3; continue; }
                        break;
                    }
                    break;
                }
            }

            if (clean[0]) {
                // 有有效命令内容
                snprintf(latest, sizeof(latest), "%s", clean);
                got_text = 1;
                out = 'C';
                // 输出后重置识别流，等待同一轮内的下一条命令
                SherpaOnnxOnlineStreamReset(asr, asr_stream);
                last_cmd_ms = frames_after_wake * 32;
            } else {
                // 仅唤醒词或空：重置识别流，继续在剩余等待期内监听
                SherpaOnnxOnlineStreamReset(asr, asr_stream);
            }
        }

        // 5) 超时保护（任务书：首条命令最多 4 秒，整轮最多 12 秒）
        int elapsed = frames_after_wake * 32;
        int idle_ms = elapsed - last_cmd_ms;
        if (in_session && (elapsed >= MAX_SESSION_MS ||
                           (!got_text && idle_ms >= WAIT_CMD_MS))) {
            if (!got_text) {
                // 超时未取得命令：记失败
                snprintf(latest, sizeof(latest), "__TIMEOUT__");
            } else {
                snprintf(latest, sizeof(latest), "__END__");
            }
            in_session = 0;
            out = 'C';
            /* 会话结束复位 KWS 流，清掉本轮的检测路径，便于下一轮唤醒 */
            SherpaOnnxResetKeywordStream(kws, kws_stream);
        }

        putchar(out);
        if (out == 'C') {
            /* 定长 256 字节 JSON 行（不含中文换行歧义），供宿主按长度读取 */
            char line[256];
            int len = snprintf(line, sizeof(line),
                     "{\"text\":\"%s\",\"frames\":%d,\"preroll\":%d}",
                     latest, frames_after_wake, PREROLL_FRAMES);
            if (len < 0) len = 0;
            if (len > 254) len = 254;
            unsigned char hdr[2];
            hdr[0] = (unsigned char)(len & 0xff);
            hdr[1] = (unsigned char)((len >> 8) & 0xff);
            fwrite(hdr, 1, 2, stdout);
            fwrite(line, 1, len, stdout);
            fflush(stdout);
        }
    }

    if (kws_stream) SherpaOnnxDestroyOnlineStream(kws_stream);
    if (asr_stream) SherpaOnnxDestroyOnlineStream(asr_stream);
    SherpaOnnxDestroyKeywordSpotter(kws);
    SherpaOnnxDestroyOnlineRecognizer(asr);
    return 0;
}
