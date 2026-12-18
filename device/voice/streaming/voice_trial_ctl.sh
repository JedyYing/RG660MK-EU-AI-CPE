#!/bin/sh
# RG660MK 本地语音试点 v1 —— 部署/回退脚本
#
# 试验链路完全独立于生产语音服务：
#   生产: /data/ai_cpe/streaming/{wake_worker,stream_wake.py,...}  ← 本脚本不触碰
#   试验: /data/ai_cpe/voice_trial_20261218/                       ← 本脚本只动这里
#
# 用法:
#   voice_trial_ctl.sh status    查看当前状态
#   voice_trial_ctl.sh deploy    部署（复制二进制与模型，创建目录）
#   voice_trial_ctl.sh revert    回退（删除整个试验目录）
#   voice_trial_ctl.sh verify    回退后核验生产服务未受影响
#
# 设计原则：试验不出现在任何开机自启、不被 cron 调用、不监听网络端口、
#           默认不运行。只有手动执行 replay_trial.py 才会启动。

TRIAL=/data/ai_cpe/voice_trial_20261218
PROD_WORKER=/data/ai_cpe/streaming/wake_worker
PROD_MODEL=/data/ai_cpe/streaming/model
PROD_VOICE=/data/ai_cpe/voice_assistant.py

ts() { date '+%Y-%m-%d %H:%M:%S'; }
say() { echo "$(ts) $*"; }

prod_running() {
    if pgrep -f "$PROD_VOICE" >/dev/null 2>&1; then
        echo "running"
    else
        echo "stopped"
    fi
}

case "$1" in
status)
    echo "=== 试验链路 ==="
    if [ -d "$TRIAL" ]; then
        echo "目录: $TRIAL (存在)"
        [ -f "$TRIAL/bin/voice_trial" ] && \
            echo "二进制: $(ls -l "$TRIAL/bin/voice_trial" | awk '{print $5" 字节, "$6" "$7" "$8}')" || \
            echo "二进制: 缺失"
        [ -d "$TRIAL/model/zh14m" ] && \
            echo "14M 模型: $(du -sh "$TRIAL/model/zh14m" 2>/dev/null | cut -f1)" || \
            echo "14M 模型: 缺失"
        echo "试验进程: $(pgrep -f "$TRIAL/bin/voice_trial" | wc -l | tr -d ' ') 个"
    else
        echo "目录: 不存在（未部署）"
    fi
    echo
    echo "=== 生产语音服务 ==="
    echo "voice_assistant: $(prod_running)"
    for p in wake_worker kws_server sherpa-onnx-offline-websocket-server; do
        n=$(pgrep -f "$p" 2>/dev/null | wc -l | tr -d ' ')
        echo "$p: $n 个进程"
    done
    echo
    echo "=== 磁盘 ==="
    df -h /data | tail -1
    ;;

deploy)
    if [ ! -d "$TRIAL" ]; then
        say "试验目录不存在，请先完整复制部署包到 $TRIAL"
        exit 1
    fi
    if [ ! -f "$TRIAL/bin/voice_trial" ]; then
        say "缺少可执行文件 $TRIAL/bin/voice_trial"
        exit 1
    fi
    chmod +x "$TRIAL/bin/voice_trial"
    say "部署完成。试验链路默认不启动，需手动运行:"
    say "  cd $TRIAL && /usr/bin/python3 replay_trial.py <wav>"
    ;;

revert)
    say "开始回退..."
    # 1) 停止任何试验进程
    for p in $(pgrep -f "$TRIAL/bin/voice_trial" 2>/dev/null); do
        kill "$p" 2>/dev/null && say "已停止试验进程 PID=$p"
    done
    sleep 1
    # 2) 删除试验目录
    if [ -d "$TRIAL" ]; then
        rm -rf "$TRIAL"
        say "已删除试验目录 $TRIAL"
    else
        say "试验目录本不存在"
    fi
    # 3) 核验生产服务
    say "核验生产服务..."
    sleep 2
    if [ "$(prod_running)" = "running" ]; then
        say "✓ voice_assistant 仍在运行"
    else
        say "✗ voice_assistant 未运行 —— 请检查！"
    fi
    if [ -f "$PROD_WORKER" ]; then
        say "✓ 生产 wake_worker 文件完好: $(sha256sum "$PROD_WORKER" | cut -c1-16)..."
    else
        say "✗ 生产 wake_worker 缺失 —— 请检查！"
    fi
    if [ -d "$PROD_MODEL" ]; then
        say "✓ 生产模型目录完好: $(ls "$PROD_MODEL" | wc -l | tr -d ' ') 个文件"
    else
        say "✗ 生产模型目录缺失 —— 请检查！"
    fi
    say "回退完成（原生产语音链路未做任何修改，无需恢复动作）"
    ;;

verify)
    echo "=== 基线哈希核验（生产模型未被改动）==="
    for f in encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx \
             decoder-epoch-13-avg-2-chunk-16-left-64.onnx \
             joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx \
             tokens.txt; do
        if [ -f "$PROD_MODEL/$f" ]; then
            printf "  %-46s %s\n" "$f" "$(sha256sum "$PROD_MODEL/$f" | cut -c1-16)"
        else
            printf "  %-46s 缺失\n" "$f"
        fi
    done
    echo
    echo "=== 期望值（2026-12-18 记录）==="
    echo "  encoder 408bbd740838c42d"
    echo "  decoder 63a22dd60f40fff0"
    echo "  joiner  190d4067b4cc20b7"
    echo "  tokens  2d3f32311f9b692b"
    echo
    echo "=== 生产服务进程 ==="
    echo "voice_assistant: $(prod_running)"
    ;;

*)
    echo "用法: $0 {status|deploy|revert|verify}"
    exit 1
    ;;
esac
