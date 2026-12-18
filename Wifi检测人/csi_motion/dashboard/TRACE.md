# RG660MK 原始 CSI 旁路诊断

本工具用于 ra0 的 BK 自动选端模式。默认关闭。启用后仍由原守护进程独占读取 CSI，沿用当前的 ping、恢复策略、选链和检测阈值。不要同时运行 capture.py。诊断只记录当前目标 MAC 的已解析幅度帧，包括被软件过滤的 TX、RX 和弱信号帧。无法恢复驱动未上报的数据。

## 启用与回退

首次启用需要在维护窗口重启一次用户态 CSI 服务，会短暂中断看板数据。先备份板端 /data/ai_cpe/csi_sensing 下的 csi_daemon.py、live_peer.py 及已有的 csi_tap.py，再同步本目录这三个文件。保留板上 csilib.py、bk_state.py 和 run.sh。无需安装新模块、修改开机配置或操作内核。以下命令仅在原实例退出后执行。原 run.sh stop 会操作两个频段的 CSI，避免在其他采集任务运行时调用。

```sh
cd /data/ai_cpe/csi_sensing
CSI_TRACE_DIR=/tmp/csi-trace sh run.sh start ra0 34 8098 bk
sh run.sh status
ls -l /tmp/csi-trace
```

目录须归服务用户所有且权限 0700，新目录自动创建。若无法创建套接字，检查 data/daemon.log 中的 CSI trace disabled。回退时在维护窗口退出实例并恢复备份，用原启动命令启动，去掉 CSI_TRACE_DIR 即可关闭记录功能。

## 采样

在工作站本目录执行。一次仅启动一个客户端。计时从服务接收到请求开始，等待命令退出再切换场景。每段使用新文件，包含终端 MAC 和时间，请限制读取权限。无需每次重启服务。

```sh
umask 077
name="trial-$(date +%Y%m%d-%H%M%S)"
ssh rg660mk 'cd /data/ai_cpe/csi_sensing && /data/hermes/venv/bin/python csi_tap.py "/tmp/csi-trace/trace-$(cat data/daemon.pid).sock" 60' > "$name.jsonl" &&
python3 -B analyze_trace.py "$name.jsonl" "$name" --vectors
```

每次 1–150 秒，帧数据上限 64 MiB，通过本地 Unix 套接字和 SSH 传回工作站，不写入板端闪存。记录线程使用 256 帧队列，满时只丢诊断副本。客户端非零退出、尾行缺失、reason 非 complete、dropped 非零或无帧均不能作为完整实验。SSH 断开后最迟在本次限时结束时释放记录。建议先测 10 秒，核对帧数、IQ 和时间覆盖，再采正式样本。稳定后依次采无人、横穿收发连线、远离连线走动、静坐、操作电脑，每段 60 秒，重复三轮，单独记下场景及起止时间。终端、位置、朝向和门的状态尽量固定，排除人员进出时段。

## 输出与判读

- JSONL 首尾是 start/end，帧行保留解析器字段，包括原始 i、q、amp、RSSI、SNR、rx_mcs、stream、pkt_sn、fw_ts_us 及主机读取时间（字段以实际上报为准）。accepted 表示通过看板软件筛选，BK 仍可能去重。requested_type 是配置值。rearm_count 是重发 csi=1 的尝试次数。trace_seq 是诊断序号，不代表空口包序号。
- summary.json 按会话、终端、收发链、带宽、帧模式、请求类型、主信道索引和向量长度分组。fps 用全段时长作分母。检查 frames、accepted、iq_frames、gaps 和 fw_time_nonzero。帧间隔基于主机单调读取时间，同批可能相同，不能推算空口漏包率。
- frames.csv 逐帧列出原始幅度均方根差 raw_rms、归一化幅度均方根差 norm_rms、帧均值之比的 20 倍常用对数 scale_db。归一化除以全帧均值，差值只计本组非恒零子载波。零幅度帧及跨越 0.6 秒以上的帧对不参与差值，可调 --max-gap。scale_db 反映采集值的比例，没有增益校准，不能当作实际路径损耗。
- --threshold 0.15 仅用于标注 norm_rms 尖峰，与 BK 阈值无关。changes 给出元数据变化与尖峰同时出现的次数。比较 changed_spikes / observed_spikes 与 changed / observed，分母为零时无结论。相关性不能证明尖峰原因。跨场景比较先核对同一终端、同链、同模式和相近帧率。
- --vectors 额外生成 vectors.jsonl，用 index 关联 CSV，包含归一化幅度及 atan2(Q,I) 弧度相位。零幅度点和缺失 I/Q 的相位留空。相位未校正。原始记录保留不变。热力图的子载波索引不能定位直射路径。

## 离线复现

```sh
python3 -B -m unittest -v test_trace
python3 -B analyze_trace.py ../validation_frames.jsonl.gz replay
# 在板端临时测试目录或具有相同依赖的环境运行
PYTHONPATH=/data/ai_cpe/csi_sensing python3 -B -m unittest -v test_live_peer
```

只依赖 Python 3.10+ 标准库和看板原有依赖。历史幅度样本使用 t_rel，缺少 I/Q 和精确会话时长时不报告相位或全段帧率。输出目录必须是新目录。
