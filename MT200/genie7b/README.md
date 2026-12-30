# MT200 DeepSeek-7B W4A16 运行基线

2026-12-30。RG660MK 的 aicpe_demo.py 第 10 项通过 llm_gateway.py 请求笔记本 18091。lan_gateway.py 使用 guarded_hot.py 和 MT200 上的 dialog-stream。Genie 每问重置上下文，逐段输出。推理异常时停止本次请求，后续请求通过安全检查后可回退到 Ollama CPU。浏览器经 demo18099_proxy.py 的 18098 端口访问 RG660MK 8099。

## 恢复

1. 保留 MT200 的 /data/local/tmp/qnn、原版 5 片 DeepSeek-7B、tokenizer、QAIRT 2.39 和 DSP 库。两个 JSON 放在 deepseek-7b 目录。aiws-preload.patch 记录 AIWS 启动预载改为按需加载的差异。仓库不含模型、厂商库、凭证。
2. 在笔记本配置 SSH 别名 mt200 和 rg660mk，检查 ADB 序列号与 2222、18090 转发。运行 ./build.sh 只校验和编译，加 --install 更新 MT200 用户目录里的 dialog-stream。参考二进制 SHA256 为 771e706c063402a2f0d201abd5ee3a714997c610be131429465f092d1eb0518f。
3. 笔记本按 lan-gateway.service 的 WorkingDirectory 恢复 lan_gateway.py、guarded_hot.py、mt200-guard-device。代理在 ~/scripts，沿用原有令牌文件与趋势图。RG660MK 恢复 /data/ai_cpe/llm_gateway.py 和 /data/ai_cpe/hermes/home/aicpe_demo/aicpe_demo.py。在维护窗口配合板端计划重启启用新版。
4. python3 -m unittest test_gateway test_guard test_schedule 为离线测试。verify.py 从 RG660MK 复测，livecheck.py 和 browser.py 实测短答及原始回答。recheck10.py 会备份并更新第 10 项快照。measure.py 的 CDSP 非睡眠时间估算不能代表 TOPS 使用率。

浏览器首字 1.21–1.32 秒，原始 16 token 回答 2.54–2.62 秒，短答 9 token 约 1.93–2.08 秒。启动加载约 7.5 秒。以实际输出为准。

## 2026-12-30 常驻保护

默认 CDSP1，部署前确认已按下节准备独立配置。板端需要 flock 和 pgrep。网关在 .mt200-starts 下按板端启动 ID 登记，每个工作目录每次板端启动最多尝试加载一次。保留该目录，不要复制到其他设备。旧版 select_device.py 仅适用于历史版本。新版修改 mt200-guard-device 后要等下一个板端启动周期才会重新选择设备。

加载失败后不换核、不自动重载。即使单独重启网关，同一启动周期也可能只能使用 CPU。冷启动或 CPU 回退要求没有现存推理进程且 MemAvailable 大于 7,000,000 KiB。检查 /health 的 guard_version=1、npu_state、resident 和 active_cdsp。先做短问答，再串行验证。出现 QNN 1002 或释放错误 14003 时保留日志，停止测试。离线测试不代表真机长期稳定性。

## 2026-12-19 历史调度与流式输出

原始版本见 [28c818d](https://github.com/JedyYing/RG660MK-EU-AI-CPE/commit/28c818d59b034fcb0e7ff7f7983b9f0b0f9b879f)。先执行上面的第 1、2 步，再用 `ssh mt200 python3 < setup7.py` 为 CDSP1 创建独立配置，最后按第 3 步恢复服务。旧版默认 CDSP0，空闲时执行 `python3 select_device.py 1` 或 `python3 select_device.py 0` 切换，重新装载约 8 秒。首选设备初始化失败会尝试另一个设备。18091 的 /health 返回 active_cdsp 和 preferred_cdsp。

- 离线回归可运行 `python3 -m unittest test_gateway test_guard test_schedule test_schedule`。实机在 18098 选择 MT200 本地模式，用装有 Playwright 和 Chrome 的环境运行 `python3 test_live_stream.py`。每次从点击计时，到首次出现答案的 requestAnimationFrame 回调，近似浏览器首帧。页面支持 180 字以内自定义问题，每个问题独立推理。
- 无权重传输时，5 次热请求首帧依次约 1238、1230、1231、1214、1230 毫秒。16 token 完整回答 2.54 和 2.56 秒，9 token 短答 1.93 和 1.94 秒。输入和系统负载会改变结果。
- 在 CDSP1 上观察到 /dev/fastrpc-cdsp1 和对应睡眠计数变化，7B 原始回答 16 token 收全 2.62 秒。切回 CDSP0 后回答一致。把两个设备同时写进同一扩展配置未能分摊单次生成。
- 独立并发测试中，CDSP0 的 7B 耗时 2.52 秒，CDSP1 同时处理小卷积模型，共 5000 次成功。复测需要独立的 QAIRT 2.45 设备运行库、主机 QAIRT 2.44、onnx 和 numpy。设置 QNN_SDK_ROOT 后执行 `bash experiments/makeprobe.sh`，确认 7B 在 CDSP0，再执行 `python3 experiments/simultaneous.py`。

## QCS9075 上的 8B 测试限制

使用 [Qwen3-8B W4A16 v0.64.0](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/qwen3_8b/releases/v0.64.0/qwen3_8b-genie-w4a16-qualcomm_qcs9075.zip) 和 QAIRT 2.45.0.260326。ZIP SHA256 为 a0b3ea5d358c82078ca6132f40fbc38a4b3dd8e0b791bf55120870c210664020。experiments/provision.sh 在独立目录准备厂商运行库与模型，prepare8.py 只生成配置。二者均不启动模型。

单独释放 7B 后，4096/CDSP0、1024/CDSP1、512/CDSP0 都在第 5 片加载时报 QNN 1002。日志显示 contextId 5 的 IO guidance buffer 映射失败，大小 601882624 字节。关闭 IO 内存估算仍失败。另一次关闭图切换的实验超时后设备断开并枚举为 05c6:900e。尚未定位系统级故障原因。不要在演示机重试该配置。8B 未获得有效输出，网关只启用 7B 的 NPU 路径。Ollama 的同名 8B 使用 CPU。
