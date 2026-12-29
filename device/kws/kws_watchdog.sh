#!/bin/sh
# 2026-12-29：停用该看护。
# 原因：kws_server 加载的是旧英文模型 /data/ai_cpe/sherpa-onnx/model（epoch-12），
# 而生产唤醒已切到 streaming/ 的中文 zipformer（wake_worker，epoch-13）。
# 两套并存白占 ~30MB RSS（整机可用内存仅 ~220MB、无 swap，持续 lowmem）。
# 生产唤醒走 wake_worker，不依赖本进程；wake_shadow 对 kws.sock 有 try/except 兜底。
# 保留脚本做归档，若真需要旧路径：还原 kws_watchdog.sh.bak_20261229_oldkws。
exit 0
