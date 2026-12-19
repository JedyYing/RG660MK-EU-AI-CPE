#!/bin/bash
# Work in a fresh local directory containing the two official archives.
set -euo pipefail
sdk=${1:-v2.45.0.260326.zip}
model=${2:-qwen3_8b-genie-w4a16-qualcomm_qcs9075.zip}
dst=/data/tmp/aicpe8b
mkdir -p runtime/lib runtime/dsp model
for lib in genie-t2t-run qnn-net-run libGenie.so libQnnHtp.so libQnnHtpNetRunExtensions.so libQnnHtpV73Stub.so libQnnHtpV73CalculatorStub.so libQnnSystem.so; do
  unzip -jo "$sdk" "*/aarch64-oe-linux-gcc11.2/$lib" -d runtime/lib
done
unzip -jo "$sdk" '*/hexagon-v73/unsigned/libQnnHtpV73Skel.so' -d runtime/dsp
ln -sf libQnnHtpV73Skel.so runtime/dsp/libQnnHtpV73Skel.so.2
chmod +x runtime/lib/{genie-t2t-run,qnn-net-run}
unzip -jo "$model" '*/part?_of_5.bin' '*/metadata.json' '*/tokenizer.json' '*/htp_backend_ext_config.json' '*/genie_config.json' '*/sample_prompt.txt' -d model
sha256sum model/* runtime/lib/* runtime/dsp/*.so > hashes
ssh mt200 "mkdir -p $dst && test ! -e $dst/model"
tar cf - runtime model hashes | ssh mt200 "cd $dst && tar xf - && sha256sum -c hashes"
