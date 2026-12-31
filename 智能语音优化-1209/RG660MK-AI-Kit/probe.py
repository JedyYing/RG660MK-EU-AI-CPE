"""Local, read-only model checks and isolated WAV smoke tests. No CPE actions."""
import argparse
import hashlib
import json
import sys
import wave
from pathlib import Path


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def verify(path):
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"missing or empty file: {path}")
    h = hashlib.sha256()
    with path.open("rb") as f:
        head = f.read(256)
        if head.lstrip().lower().startswith((b"<!doctype html", b"<html", b"version https://git-lfs")):
            raise ValueError(f"not a model asset: {path}")
        h.update(head)
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    emit(file=str(path), size_bytes=path.stat().st_size, sha256=h.hexdigest())
    return str(path)


def replay(engine, kind, wav, rate, frame_ms):
    import numpy as np
    stream = engine.create_stream()
    events = []
    with wave.open(str(wav), "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getcomptype()) != (1, 2, rate, "NONE") or not f.getnframes():
            raise ValueError(f"{wav}: expected nonempty mono PCM16 at {rate} Hz")
        n = f.getnframes()
        samples = np.frombuffer(f.readframes(n), dtype="<i2").astype(np.float32) / 32768.0
        if len(samples) != n:
            raise ValueError(f"{wav}: truncated")
    # File-only padding lets the decoder drain the last chunk.
    audio = np.pad(samples, (0, rate))
    step = rate * frame_ms // 1000
    for start in range(0, len(audio), step):
        end = min(start + step, len(audio))
        stream.accept_waveform(rate, audio[start:end])
        if end == len(audio):
            stream.input_finished()
        while engine.is_ready(stream):
            engine.decode_stream(stream)
            if kind == "kws":
                keyword = engine.get_result(stream)
                if keyword:
                    events.append(dict(keyword=keyword, input_ms=end*1000//rate, in_padding=end>n))
                    engine.reset_stream(stream)
            elif engine.is_endpoint(stream):
                events.append(dict(text=engine.get_result(stream), input_ms=end*1000//rate,
                                   in_padding=end>n, reason="endpoint"))
                engine.reset(stream)
    if kind == "asr":
        rest = engine.get_result(stream)
        if rest:
            events.append(dict(text=rest, reason="file_end"))
    emit(stage=kind, wav=wav.name, duration_ms=n*1000//rate, padding_ms=1000, events=events)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["check", "kws", "asr"])
    p.add_argument("--profile", type=Path, default=Path(__file__).with_name("profile.json"))
    p.add_argument("--models", type=Path, default=Path("models"))
    p.add_argument("--keywords", type=Path)
    p.add_argument("wav", nargs="*", type=Path)
    a = p.parse_intermixed_args()
    cfg = json.loads(a.profile.read_text(encoding="utf-8-sig"))
    rate = cfg["audio"]["sample_rate"]
    step = cfg["audio"]["frame_ms"]
    if rate != 16000 or not 1 <= step <= 100:
        raise ValueError("check profile sample_rate and frame_ms")
    if a.mode != "check" and not a.wav:
        p.error("provide one or more WAV files")
    if a.mode == "kws" and not a.keywords:
        p.error("--keywords required for kws")
    for kind in (["kws","asr"] if a.mode=="check" else [a.mode]):
        model = cfg[kind]
        folder = a.models / model["package"]
        files = {k:verify(folder/v) for k,v in model["files"].items()}
        if kind == "kws" and a.keywords:
            files["keywords_file"] = verify(a.keywords)
        if a.mode == "check":
            continue
        import sherpa_onnx as so
        emit(runtime=getattr(so,"__version__","unknown"), mode=kind)
        factory = so.KeywordSpotter if kind == "kws" else so.OnlineRecognizer.from_transducer
        engine = factory(sample_rate=rate, **cfg["common"], **files, **model["params"])
        for wav in a.wav:
            replay(engine, kind, wav, rate, step)
    if a.mode == "check":
        emit(status="file_check_only", note="No inference or authenticity check performed")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
