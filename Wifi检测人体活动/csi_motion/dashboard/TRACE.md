# RG660MK 原始 CSI 旁路诊断

本工具用于 ra0 的 BK 自动选端模式。默认关闭。启用后仍由原守护进程独占读取 CSI，沿用当前的 ping、恢复策略、选链和检测阈值。不要同时运行 capture.py。诊断只记录当前目标 MAC 的已解析幅度帧，包括被软件过滤的 TX、RX 和弱信号帧。无法恢复驱动未上报的数据。

## 启用与回退

首次启用需要在维护窗口重启一次用户态 CSI 服务，会短暂中断看板数据。先备份板端 /data/ai_cpe/csi_sensing 下的 csi_daemon.py、live_peer.py 及已有的 csi_tap.py、shadow.py，再同步本目录这四个文件。保留板上 csilib.py、bk_state.py 和 run.sh。无需安装新模块、修改开机配置或操作内核。以下命令仅在原实例退出后执行。原 run.sh stop 会操作两个频段的 CSI，避免在其他采集任务运行时调用。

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

每次 1–600 秒，帧数据上限 64 MiB，通过本地 Unix 套接字和 SSH 传回工作站，不写入板端闪存。记录线程使用 256 帧队列，满时只丢诊断副本。客户端非零退出、尾行缺失、reason 非 complete、dropped 非零或无帧均不能作为完整实验。SSH 断开后最迟在本次限时结束时释放记录。建议先测 10 秒，核对帧数、IQ 和时间覆盖，再采正式样本。短测通过后，建议把静坐、走动和回座纳入一次连续采集。以 360 秒为例，先静坐 60 秒，沿垂直于 CPE 和老人机连线的方向来回横穿 180 秒，最后 120 秒用于回程和静坐。单独记录提示时间、真实起步、停步与落座时刻。终端、位置、朝向和门的状态尽量固定，排除人员进出时段。

## 输出与判读

- JSONL 首尾是 start/end，帧行保留解析器字段，包括原始 i、q、amp、RSSI、SNR、rx_mcs、stream、pkt_sn、fw_ts_us 及主机读取时间（字段以实际上报为准）。accepted 表示通过看板软件筛选，BK 仍可能去重。requested_type 是配置值。rearm_count 是重发 csi=1 的尝试次数。trace_seq 是诊断序号，不代表空口包序号。
- summary.json 按会话、终端、收发链、带宽、帧模式、请求类型、主信道索引和向量长度分组。fps 用全段时长作分母。检查 frames、accepted、iq_frames、gaps 和 fw_time_nonzero。帧间隔基于主机单调读取时间，同批可能相同，不能推算空口漏包率。
- frames.csv 逐帧列出原始幅度均方根差 raw_rms、归一化幅度均方根差 norm_rms、帧均值之比的 20 倍常用对数 scale_db。归一化除以全帧均值，差值只计本组非恒零子载波。零幅度帧及跨越 0.6 秒以上的帧对不参与差值，可调 --max-gap。scale_db 反映采集值的比例，没有增益校准，不能当作实际路径损耗。
- --threshold 0.15 仅用于标注 norm_rms 尖峰，与 BK 阈值无关。changes 给出元数据变化与尖峰同时出现的次数。比较 changed_spikes / observed_spikes 与 changed / observed，分母为零时无结论。相关性不能证明尖峰原因。跨场景比较先核对同一终端、同链、同模式和相近帧率。
- --vectors 额外生成 vectors.jsonl，用 index 关联 CSV，包含归一化幅度及 atan2(Q,I) 弧度相位。零幅度点和缺失 I/Q 的相位留空。相位未校正。原始记录保留不变。热力图的子载波索引不能定位直射路径。

## 离线复现

```sh
python3 -B -m unittest -v test_trace test_shadow
python3 -B analyze_trace.py ../validation_frames.jsonl.gz replay
# 在板端临时测试目录或具有相同依赖的环境运行
PYTHONPATH=/data/ai_cpe/csi_sensing python3 -B -m unittest -v test_live_peer
```

只依赖 Python 3.10+ 标准库和看板原有依赖。历史幅度样本使用 t_rel，缺少 I/Q 和精确会话时长时不报告相位或全段帧率。输出目录必须是新目录。

## 12 月 18 日并行算法

在自动选端模式，GET /api/state?since=999999999 的 shadow 包含并行算法结果，原有顶层状态和事件仍由 BK 产生。看板未增加独立显示。shadow.py 是启动所需文件。套接字以当前进程 PID 为准，旧 PID 对应的残留文件不能连接。诊断环境变量只对本次启动生效。

[分档实验、并行回放与限制](../bench_20261218/README.md)

## 12 月 19 日固定参考对照

打开 [实时并行看板](http://192.168.1.1:8098/presence)。原有看板和顶层 BK 状态保持原样。shadow 表示两秒波动，profile 表示相对指定时段的信道变化。两者都不直接证明有无人员。页面使用已有 /api/state ，每秒查询，断开时清空当前读数。

使用本目录的 csi_daemon.py、channel_profile.py、presence.html 和此前的看板依赖。生成参考时，使用确认离开、终端固定的原始诊断记录，指定当时 ra0 的实际信道。压缩脱敏样本的 MAC 已替换成别名，仅可离线回放。板端临时 live_peer.py 的 PHONE 当前为 K-Touch，仓库默认测试手机不同。重新部署须确认自动选端列表包含实际参考终端。换信道、位置、天线或设备时重新采样。切勿用未确认状态的最新数据自动覆盖参考。

```sh
umask 077
python3 channel_profile.py away.jsonl --channel 6 > next_reference.json
# 仅在服务退出后启动，启动前确认上一步成功
CSI_PROFILE_REF="$PWD/next_reference.json" CSI_TRACE_DIR=/tmp/csi-trace sh run.sh start
```

本轮使用 /tmp/csi-office.KOklKD/reference.json，原程序备份在其下的 profile.oEoPnb/original.py。只在临时目录部署，重启后需重新部署。停用并行检测时去掉 CSI_PROFILE_REF 后重新启动用户态服务。参考文件含终端标识，仅保存在私有目录。

### 算法与离线验证

固定取离开样本前 30 秒，检查 6 个五秒段有足够数据且各段与整体的差异小于 0.08。使用 64 点帧均值归一化，排除 extra 掩码 0x1e 命中的帧。每次评估最近 5 秒，分秒取子载波中位数后跨秒再取中位数，与参考向量求均方根差。至少 8 帧、覆盖 4 个时间格。约每秒评估一次，连续三次达到 0.15 确认 changed，连续三次低于或等于 0.08 确认 reference，中间区域持续三次转为 unknown。确认过程中可短暂维持上次状态。数据中断、换链、参考信道不匹配时无法判断。实际信道由 procfs 约每 2 秒检查一次。

```sh
p=../office_20261219
python3 replay_profile.py "$p"/ktouch_away*.gz "$p"/ktouch_walk*.gz "$p"/ktouch_rest.jsonl.gz "$p"/ktouch_return*.gz "$p"/ktouch_probe.jsonl.gz --channel 6 --csv /tmp/profile_ticks.csv
```

[逐秒回放](../office_20261219/profile_ticks.csv)从各段空状态开始，离开段跳过校准部分。参考后的 90 秒是同一次离开的连续记录。阈值为本次试验值，开发时已观察过这批数据。启动期和不确定状态计入 unknown。probe 与上线抽查无人员标签，不用于判断检测准确率。

## 12 月 19 日走动实验

部署新版 csi_daemon.py 还需要同目录的 walking.py、channel_profile.py 和 shadow.py。独立走动结果见 /api/state 的 walking 字段与 /presence 顶部。[走动实验记录与复现](../office_20261219/WALKING.md)

## 长时记录与确认时长

板端与客户端均使用新版 csi_tap.py 时，1 至 150 秒沿用单字节请求，151 至 600 秒使用 0xff 后跟两个大端字节。旧版服务不能执行扩展请求。仍限制每次 64 MiB，数据保留在工作站。临时部署目录为 /tmp/csi-office.KOklKD，前版备份为 duration.eObhai/previous.py。

```sh
umask 077
out=$(mktemp /tmp/csi_long.XXXXXX.jsonl)
ssh rg660mk 'cd /tmp/csi-office.KOklKD && /data/hermes/venv/bin/python csi_tap.py "/tmp/csi-trace/trace-$(cat data/daemon.pid).sock" 360' > "$out" &&
python3 -B replay_walk.py "$out" > "$out.ticks.csv"
```

[确认时长回放结果](../office_20261219/duration.csv)由 review_duration.py 生成。它在第三版逐秒结果上额外要求连续多个整秒命中才提示，连续若干个整秒未命中才解除。数据不足立即重置，不追溯补计此前的提示。confirm_ticks 和 release_ticks 均为 1 时复现当前逐秒判定。runs 为窗口内连续提示段数，first_tick 为窗口内首次提示所在秒，post_alerts_s 为提示停止后的累计报警秒数，含走回工位的时间。没有修改线上判定逻辑。

```sh
p=../office_20261219
python3 -B review_duration.py "$p"/walk_*.jsonl.gz "$p"/seated_v3_*.jsonl.gz "$p"/ktouch_rest.jsonl.gz "$p"/ktouch_return_*.jsonl.gz "$p"/ktouch_away_*.jsonl.gz > "$p/duration.csv"
```
