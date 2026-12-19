# MT200 DeepSeek-7B W4A16 运行基线

2026-12-19。RG660MK 的 aicpe_demo.py 第 10 项通过 llm_gateway.py 请求笔记本 18091。lan_gateway.py 使用 hot.py 和 MT200 上的 dialog-stream。Genie 每问重置上下文，逐段输出。异常时保留 mt200_genie.py 单次推理和 Ollama CPU 回退。浏览器经 demo18099_proxy.py 的 18098 端口访问 RG660MK 8099。

## 恢复

1. 保留 MT200 的 /data/local/tmp/qnn、原版 5 片 DeepSeek-7B、tokenizer、QAIRT 2.39 和 DSP 库。两个 JSON 放在 deepseek-7b 目录。aiws-preload.patch 记录 AIWS 启动预载改为按需加载的差异。仓库不含模型、厂商库、凭证。
2. 在笔记本配置 SSH 别名 mt200 和 rg660mk，检查 ADB 序列号与 2222、18090 转发。运行 ./build.sh 只校验和编译，加 --install 更新 MT200 用户目录里的 dialog-stream。参考二进制 SHA256 为 771e706c063402a2f0d201abd5ee3a714997c610be131429465f092d1eb0518f。
3. 笔记本按 lan-gateway.service 的 WorkingDirectory 恢复 lan_gateway.py、hot.py、mt200_genie.py。代理在 ~/scripts，沿用原有令牌文件与趋势图。RG660MK 恢复 /data/ai_cpe/llm_gateway.py 和 /data/ai_cpe/hermes/home/aicpe_demo/aicpe_demo.py。重启 lan-gateway 和 aicpe-board。
4. python3 -m unittest test_gateway 为离线测试。verify.py 从 RG660MK 复测，livecheck.py 和 browser.py 实测短答及原始回答。recheck10.py 会备份并更新第 10 项快照。measure.py 的 CDSP 非睡眠时间估算不能代表 TOPS 使用率。

浏览器首字 1.21–1.32 秒，原始 16 token 回答 2.54–2.62 秒，短答 9 token 约 1.93–2.08 秒。启动加载约 7.5 秒。以实际输出为准。
