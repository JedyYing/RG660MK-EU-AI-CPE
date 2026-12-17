# RG660MK 本地连续唤醒

此目录用于板上 /data/ai_cpe/voice_assistant.py。旧版现场脚本与仓库版本不同，integrate.py 只插入互斥入口并备份现场脚本。未创建 enabled 文件时仍运行原逻辑。切换后每次用完整的“你好小皮”唤醒，一次处理一条指令。仅开放报时、日期、计算、灯控、休息和启动确认。保留原版供需要连续对话、在线问答等功能时回切。

## 构建和验证

在空目录放入本目录源码，运行 sh build_wake.sh。需要 aarch64-linux-gnu-gcc 或通过 CC 指定面向 Linux glibc 的交叉编译器。脚本固定并校验 sherpa-onnx-core 1.13.4 和 Silero 模型。运行 python3 -m unittest test_stream_wake。板端沿用 /data/ai_cpe/glibc。优先使用包内 model 目录的 2025-12-20 中英双语 epoch-13 chunk-16 模型和配套词表。不要仅凭文件名认定板上 model_zh 与它相同。关键词文件仅包含完整称呼。

解包运行包到板上空目录，先校验清单，再用获得授权的 16 kHz 单声道 S16 WAV 离线回放。此步骤不采音、不控制设备。可分别加 --threshold 0.15、0.25、0.40，保持同一批录音。hits 是回调对应的样本末位置，rtf 是处理耗时与录音时长之比。回放不补尾部静音，录音需留出模型延迟。

```sh
cd /tmp/streaming
sha256sum -c SHA256SUMS
/data/hermes/venv/bin/python smoke.py
/data/hermes/venv/bin/python replay_wake.py model /path/to/test.wav
```

## 切换与回退

确认库加载、正负例回放、磁盘余量及本地灯控后，在设备维护窗口执行。首次安装的目标目录应不存在。保留原 voice_run.sh、voice_rec_dev 和模型配置的快照。配置文件在服务启动时读取。

```sh
cd /data/ai_cpe
test ! -e streaming && cp -R /tmp/streaming ./streaming || exit 1
/data/hermes/venv/bin/python streaming/integrate.py voice_assistant.py || exit 1
touch streaming/enabled
```

按现场原有服务管理方式重启语音服务。回退时将 streaming/enabled 改名为 streaming/disabled 后重启。首次插入入口前的脚本保存在 voice_assistant.py.pre_stream。不要并行启动两个采音进程。

C270 直接用 hw:CARD=WEBCAM,DEV=0 采原生 16 kHz，避免二次重采样。默认沿用启动后的增益，可在启动环境设置 VOICE_C270_GAIN 为实测标定档位 0 至 16，重连按 WEBCAM 名称重设。默认播放走 plughw:CARD=Audio,DEV=0，可用 PLAY_DEV 指定。命中时通过 Audio 播放 120 毫秒提示音并切换 5g_evb_voice 灯。led_write 仅表示写入成功。验证命中后约两秒回读、等待五秒、单段上限十秒、播报屏蔽和 USB 重连。日志 stream_progress 每约二十秒给出样本位置，epoch 随采集重建递增。模型故障会重试，不转入待机 ASR。采音音频仅在内存滚动，命令转写与语音合成用临时文件。

## 验证范围

开发机以一个合成音色、每条前置五秒静音测试。你好小皮、连说打开灯、现在几点、关灯各命中一次。小皮、你好小平、你好小均未触发。7 条模型包中文示例均未触发。真实 Silero 和 Paraformer 回放得到完整三条命令，单独唤醒的“你好小 p”经清理为空。旧滑窗以已封顶的缓存长度判定新音频，另起录音会丢失连说首字。新链路不依赖旧滑窗和 /tmp/kws.sock。

这些是功能回归。需另做现场新旧同源对照、360 次独立真人测试、60 小时无目标词误报统计、24 小时稳定性、灯光延迟、拔插、断 WAN 冷启和网关共载测试。没有据此调整硬件增益或宣称达标。

运行包附带 VITS 合成的 positive.wav（你好小皮打开灯）和 negative.wav（你好小平）。smoke.py 校验两条的命中数量及正例 VAD 分句，不执行灯控。开发机 QEMU ARM64 下用随包二进制和开发机同名模型回放，正例在样本 104960 触发一次，负例零次。模拟器使用 Ubuntu glibc，无法证明板端库兼容或实时性。

## 2026-12-16 现场修复

服务仍在采音时，旧窗口文件自 12:12 起未更新。原播放配置 plughw:2,0 指向只有采音能力的 C270。现场直接由 aicpe-boot 启动 voice_assistant.py，不能仅修改 voice_run.sh。原脚本备份位于 /data/ai_cpe/voice_assistant.py.pre_stream，其他现场配置保存在 /data/ai_cpe/wakecheck_1216。原模型目录未改动。

板上 model_zh 在 0.25 和 0.15 均漏掉合成正例。改用包内配套权重和词表后，在 0.25 下合成正例命中一次、近音负例零次，正例 RTF 0.157。Paraformer 从同一分句识别出“打开灯”，未执行控制。本地合成成功，LED 写入及 aplay 均成功，实际可听性需由现场确认。包内 model 文件来自 sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20 的 encoder、decoder、joiner 与 tokens.txt。自行构建时同步复制这四个文件并用 smoke.py 校验。

/tmp/voice_levels 每 1.024 秒覆盖一次，三列为累计采样数、窗口峰值、最大帧 RMS。未保存现场录音。扬声器播放报时测试句经空气回听尚未触发，需真人核验。

## 12 月 16 日晚现场复测

现场两次单喊均记录到唤醒和提示音，另两次唤醒后完成指令处理，用户确认均听到了语音回答。日志不保留原话或答复文本。后续优化让个位数答案读成完整短句，报时优先拼接现有 16 kHz 单声道时间片段，缺失时回退本地合成。板端三次拼接耗时 28～60 毫秒，不包含识别和扬声器播放。测试覆盖整点、59 分和 01 分。

## 计算播报更新 1.1.3

两项个位数四则运算会复述听到的算式及实际计算结果。复合表达式只读结果。保留阿拉伯数字之间的小数点。部署到已有 1.1.2 的设备只需备份并更新 streaming/stream_wake.py，按原服务管理方式重启，再核验日志中的 stream_idle 与 stream_progress。

已随包提供 95 条经 Paraformer 回识别与目标文本完全匹配的个位数加法本地合成语音，其余回退本地 TTS。对话先由本地计算器求值，按完整答句选取音频。播放来源记在 stream_played 的 source 字段，不记录原始发声或用户算式。升级时需同时安装 sums 子目录。板端测试使用合成提问，未保存现场录音。
