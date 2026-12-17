#!/bin/sh
set -eu
# Run in a staging directory containing wake_worker.c
wheel=sherpa_onnx_core-1.13.4-py3-none-manylinux2014_aarch64.whl
[ -f "$wheel" ] || python3 -m pip download --no-deps --platform manylinux2014_aarch64 --python-version 311 --only-binary=:all: sherpa-onnx-core==1.13.4
[ -f silero.onnx ] || curl -fLsS -o silero.onnx https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
echo "b4e4d17eb0d5c569bf4c9effcbc3daef57cf7e2b8418e07ae90f90c9b60b35d5  $wheel
9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6  silero.onnx" | sha256sum -c -
unzip -oq "$wheel"
${CC:-aarch64-linux-gnu-gcc} -O2 -Wall -Isherpa_onnx/include wake_worker.c -Lsherpa_onnx/lib -lsherpa-onnx-c-api -Wl,--allow-shlib-undefined -o wake_worker
