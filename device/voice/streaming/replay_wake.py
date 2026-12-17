"""Replay mono S16/16k WAVs without touching capture, playback or controls."""
import argparse
import json
import time
import wave

from stream_wake import ROOT, model_args, worker


def replay(infer, path):
    with wave.open(path) as w:
        if w.getparams()[:3] != (1, 2, 16000):
            raise ValueError('expected mono S16 16 kHz')
        infer(b'R')
        start = time.monotonic()
        hits = []
        end = 0
        while True:
            data = w.readframes(512)
            if not data:
                break
            end += len(data) // 2
            if infer(b'K' + data.ljust(1024, b'\0')) == b'K':
                hits.append(end)
                infer(b'R')
        return dict(file=path, samples=end, hits=hits,
                    rtf=round((time.monotonic() - start) * 16000 / max(1, end), 4))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('model')
    parser.add_argument('wav', nargs='+')
    parser.add_argument('--native')
    parser.add_argument('--threshold', default='0.25')
    opt = parser.parse_args()
    glibc = '/data/ai_cpe/glibc'
    cmd = [opt.native] if opt.native else [glibc + '/ld-linux-aarch64.so.1',
            '--library-path', str(ROOT / 'sherpa_onnx/lib') + ':' + glibc, str(ROOT / 'wake_worker')]
    with worker(cmd + model_args(opt.model, opt.threshold)) as infer:
        for path in opt.wav:
            print(json.dumps(replay(infer, path)))
