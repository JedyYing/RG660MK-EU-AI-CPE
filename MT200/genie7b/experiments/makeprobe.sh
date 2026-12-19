#!/bin/bash
set -eu
cd "$(dirname "$0")"
python3 makeprobe.py
: "${QNN_SDK_ROOT:?Set QNN_SDK_ROOT to QAIRT 2.44 on the host}"
export PATH="$QNN_SDK_ROOT/bin/x86_64-linux-clang:$PATH"
export LD_LIBRARY_PATH=$QNN_SDK_ROOT/lib/x86_64-linux-clang
export PYTHONPATH=$QNN_SDK_ROOT/lib/python
qairt-converter --input_network dsp.onnx --output_path dsp.dlc
echo '{"devices":[{"soc_model":77,"dsp_arch":"v73"}]}' > target.json
echo '{"backend_extensions":{"shared_library_path":"libQnnHtpNetRunExtensions.so","config_file_path":"target.json"}}' > config.json
qnn-context-binary-generator --backend libQnnHtp.so --model libQnnModelDlc.so --dlc_path dsp.dlc --config_file config.json --binary_file dsp --output_dir .
tar cf - dsp.bin image.raw probe.sh | ssh mt200 'mkdir -p ~/aicpe/dsp && cd ~/aicpe/dsp && tar xf -'
