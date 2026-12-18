// Persistent glibc worker for the musl Python host. One reply per request.
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "sherpa-onnx/c-api/c-api.h"

int main(int argc, char **argv) {
    if (argc != 10) return 2;
    SherpaOnnxKeywordSpotterConfig k = {0};
    k.feat_config.sample_rate = 16000;
    k.feat_config.feature_dim = 80;
    k.model_config.transducer.encoder = argv[1];
    k.model_config.transducer.decoder = argv[2];
    k.model_config.transducer.joiner = argv[3];
    k.model_config.tokens = argv[4];
    k.model_config.num_threads = 1;
    k.model_config.provider = "cpu";
    k.keywords_file = argv[5];
    k.keywords_threshold = atof(argv[7]);
    k.keywords_score = atof(argv[8]);
    k.num_trailing_blanks = atoi(argv[9]);
    k.max_active_paths = 4;
    const SherpaOnnxKeywordSpotter *kws = SherpaOnnxCreateKeywordSpotter(&k);
    SherpaOnnxVadModelConfig v = {0};
    v.sample_rate = 16000;
    v.num_threads = 1;
    v.provider = "cpu";
    v.silero_vad.model = argv[6];
    v.silero_vad.window_size = 512;
    v.silero_vad.threshold = 0.5f;
    v.silero_vad.min_silence_duration = 0.5f;
    v.silero_vad.min_speech_duration = 0.12f;
    v.silero_vad.max_speech_duration = 10;
    const SherpaOnnxVoiceActivityDetector *vad = SherpaOnnxCreateVoiceActivityDetector(&v, 15);
    if (!vad || !kws) return 3;
    const SherpaOnnxOnlineStream *stream = NULL;
    const SherpaOnnxOnlineStream *lamp = NULL;
    setbuf(stdout, NULL);
    putchar('R');
    int mode;
    while ((mode = getchar()) != EOF) {
        if (mode == 'R') {
            if (stream) SherpaOnnxDestroyOnlineStream(stream);
            stream = SherpaOnnxCreateKeywordStream(kws);
            if (!stream) return 4;
            SherpaOnnxVoiceActivityDetectorReset(vad);
            putchar('R');
            continue;
        }
        // Offline second opinion on one short command. Never arm lamp
        // keywords on the standby stream or reset the live VAD.
        if (mode == 'L') {
            if (lamp) SherpaOnnxDestroyOnlineStream(lamp);
            lamp = SherpaOnnxCreateKeywordStreamWithKeywords(
                kws, "k āi d ēng @开灯/g uān d ēng @关灯");
            if (!lamp) return 8;
            putchar('R');
            continue;
        }
        int16_t pcm[512];
        float x[512];
        if (!stream || fread(pcm, sizeof(int16_t), 512, stdin) != 512) return 5;
        for (int i = 0; i < 512; ++i) x[i] = pcm[i] / 32768.f;
        int result = '-';
        if (mode == 'K' || mode == 'B') {
            const SherpaOnnxOnlineStream *active = mode == 'K' ? stream : lamp;
            if (!active) return 9;
            SherpaOnnxOnlineStreamAcceptWaveform(active, 16000, x, 512);
            while (SherpaOnnxIsKeywordStreamReady(kws, active)) {
                SherpaOnnxDecodeKeywordStream(kws, active);
                const SherpaOnnxKeywordResult *r = SherpaOnnxGetKeywordResult(kws, active);
                if (!r) return 6;
                if (r->keyword) {
                    if (mode == 'K' && !strcmp(r->keyword, "你好小皮")) result = 'K';
                    if (mode == 'B' && !strcmp(r->keyword, "开灯")) result = 'O';
                    if (mode == 'B' && !strcmp(r->keyword, "关灯")) result = 'F';
                }
                SherpaOnnxDestroyKeywordResult(r);
            }
        } else if (mode == 'V') {
            SherpaOnnxVoiceActivityDetectorAcceptWaveform(vad, x, 512);
            if (SherpaOnnxVoiceActivityDetectorDetected(vad)) result = 'V';
            if (!SherpaOnnxVoiceActivityDetectorEmpty(vad)) {
                SherpaOnnxVoiceActivityDetectorPop(vad);
                result = 'E';
            }
        } else return 7;
        putchar(result);
    }
    if (stream) SherpaOnnxDestroyOnlineStream(stream);
    if (lamp) SherpaOnnxDestroyOnlineStream(lamp);
    SherpaOnnxDestroyVoiceActivityDetector(vad);
    SherpaOnnxDestroyKeywordSpotter(kws);
    return 0;
}
