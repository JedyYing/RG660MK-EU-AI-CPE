#!/system/bin/sh
# SG885G NLU 服务启动脚本（Termux Python，CPU 推理）
export LD_LIBRARY_PATH=/data/data/com.termux/files/usr/lib
export PATH=/data/data/com.termux/files/usr/bin:/system/bin:/system/xbin
export HOME=/data/data/com.termux/files/home
cd /data/local/tmp/nlu || exit 1
exec /data/data/com.termux/files/usr/bin/python3 sg_nlu_server.py
