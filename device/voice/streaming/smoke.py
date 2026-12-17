"""Offline end-to-end wake and VAD check. Never dispatch commands."""
import argparse
import wave

from stream_wake import ROOT, commands, listen, model_args, worker
from replay_wake import replay


def check(infer):
    positive = str(ROOT / 'positive.wav')
    negative = str(ROOT / 'negative.wav')
    pos = replay(infer, positive)
    neg = replay(infer, negative)
    print(pos, neg, flush=True)
    if len(pos['hits']) != 1 or neg['hits']:
        raise RuntimeError('unexpected wake events')
    with wave.open(positive) as f:
        def read():
            data = f.readframes(512)
            if len(data) != 1024:
                raise EOFError('no endpoint')
            return f.tell(), data
        def log(event, **fields):
            print(event, fields, flush=True)
        hit, prefix = listen(read, infer, log)
        audio = next(commands(hit, prefix, read, infer, log))
        if len(audio) < 32000:
            raise RuntimeError('unexpectedly short command')
    print('PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', default=str(ROOT / 'model') if (ROOT / 'model').is_dir() else '/data/ai_cpe/sherpa-onnx/model')
    parser.add_argument('--native')
    opt = parser.parse_args()
    glibc = '/data/ai_cpe/glibc'
    cmd = [opt.native] if opt.native else [glibc + '/ld-linux-aarch64.so.1',
            '--library-path', str(ROOT / 'sherpa_onnx/lib') + ':' + glibc, str(ROOT / 'wake_worker')]
    with worker(cmd + model_args(opt.model)) as infer:
        check(infer)
