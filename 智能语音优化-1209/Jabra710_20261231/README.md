# 2026 年 12 月 31 日 · RG660MK 智能音箱改进记录

[一页报告 PDF](../RG660MK_智能音箱改进报告_Jabra710_20261231.pdf) · [HTML 源文件](report.html) · [20 次应答记录 CSV](ack_events.csv)

本次将小皮的拾音从 Logitech C270 切换到已承担外放的 Jabra Speak 710。现场连续呼叫 20 次，用户确认每次均听到“我在”，板端有 20 条对应的播放完成事件。建议保持本次配置，继续观察日常使用。

## 变更和确认

| 项目 | 结果 |
|---|---|
| 唯一持久配置变更 | [device/voice/voice_rec_dev](../../device/voice/voice_rec_dev) 对应板端 /data/ai_cpe/voice_rec_dev |
| 原配置 | `plughw:CARD=WEBCAM,DEV=0` |
| 当前配置 | `plughw:CARD=J710,DEV=0` |
| 实际采音 | arecord 使用 `hw:CARD=J710,DEV=0`，S16_LE、单声道、16 kHz。WEBCAM 采音关闭 |
| 外放 | 保持 J710。拾音期间播放通道可打开，用户确认实际听到应答 |
| 启动与看门狗 | 读取同一配置文件。仅重启语音服务，未重启整机，未执行断电重启测试 |
| 算法与增益 | V1.1.9。切换前后启动脚本、主程序、流式识别脚本校验值相同，J710 和 C270 的混音器设置均无变化 |

## 统计口径与边界

北京时间 18:03:47 服务启动，18:03:52 进入待机。18:04:22 至 18:05:30 期间记录到两次 stream_hit 和会话内的再次检测。以 stream_ack_played 的 nth 序号 1 至 20 去重计数，不叠加 hit 和 rehit。测试窗口内未见应答失败、采音故障或服务重启。18:05:30 已回到待机。

本轮验证连续应答。没有同条件的 C270 对照，未量化提升幅度，也不能外推为独立冷唤醒、远距离、噪声下、长期误触发或灯控正确率。仅归档应答时间和事件信息，不含用户原声、转写或完整运行日志。

## 备份和回退

板端备份位于 `/data/ai_cpe/backup_j710_20261231_180324/`。如需回退，在确认 C270 已连接且声卡名为 WEBCAM 后，恢复备份的 voice_rec_dev，沿用现有方式重启语音服务。检查 arecord 回到 WEBCAM、J710 继续外放。未实际执行回退。

## 仓库与现场的已有差异

以 Git 基线 `9c16b9b` 为准，[现场差异补丁](preexisting-board.patch) 仅归档切换前已有的 voice_run.sh 和 streaming/stream_wake.py 差异，包括旧有的启动参数、天气策略和合成失败回退。补丁已在临时副本中用 `git apply --unidiff-zero` 还原并逐字节核对。它不参与此次部署，切换麦克风无需应用它。voice_assistant.py 与基线一致。

## 验证记录

在仓库的 device/voice/streaming 目录运行 `python3 -B -m unittest test_stream_wake`。基线和本次配置下各运行 38 项，均为 31 项通过、5 项断言失败、2 项运行错误。两次未通过的测试名称完全相同，涉及提示音回调、音频缺帧、短句复核及接话窗口。当前代码默认接话窗口为 5 秒，部分旧用例仍按 8 秒断言。本次未改生产算法或测试预期。

- `test_silent_wake_and_full_after_prompt_window` (ERROR)
- `test_gap` (ERROR)
- `test_prompt_audio_is_gated` (FAIL)
- `test_gap_in_tail_aborts` (FAIL)
- `test_short_retry_guard` (FAIL)
- `test_voice_start_at_boundary` (FAIL)
- `test_followup_timeout_and_new_wake` (FAIL)
