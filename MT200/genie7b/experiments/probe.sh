#!/bin/bash
set -eu
D=$HOME/aicpe/dsp
mkdir -p "$D"
cd "$D"
export LD_LIBRARY_PATH=/data/tmp/aicpe8b/runtime/lib ADSP_LIBRARY_PATH=/data/tmp/aicpe8b/runtime/dsp
id=$1
printf 'image:=image.raw\n' > input$id
echo '{"devices":[{"device_id":'"${id}"',"cores":[{"core_id":0,"perf_profile":"burst","rpc_control_latency":100}]}]}' > ext$id.json
echo '{"backend_extensions":{"shared_library_path":"libQnnHtpNetRunExtensions.so","config_file_path":"'"$PWD"'/ext'"$id"'.json"}}' > config$id.json
ulimit -c 0
/data/tmp/aicpe8b/runtime/lib/qnn-net-run --backend libQnnHtp.so --retrieve_context dsp.bin --input_list input$id --config_file config$id.json --output_dir out$id --num_inferences ${2:-15} --keep_num_outputs 1 --log_level info >run$id.log 2>&1 || { tail -16 run$id.log; exit 1; }
tail -6 run$id.log
