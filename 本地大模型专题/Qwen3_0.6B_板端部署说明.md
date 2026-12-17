# Qwen3-0.6B 部署到 SM6115 (bengal_515) Android 板

> 状态：**已跑通**。llama.cpp CPU 推理，板端实测 prompt 29 t/s、生成 17 t/s。
> 编译机：`10.66.92.154`（Ubuntu 22.04，32 核，60 GB 内存）

## 1. 板子实况（adb 实测）

| 项 | 值 |
|---|---|
| 型号 | `Bengal for arm64` / QUALCOMM / `bengal_515` |
| 平台 | `ro.board.platform=bengal`，`ro.soc.model=SM6115`（骁龙 662 同平台） |
| 系统 | Android 14（SDK 34），`UKQ1.250303.001`，userdebug + test-keys |
| Root | `adb root` 可用（userdebug） |
| CPU | 8 核：cpu0-3 Cortex-A53 @1.80 GHz，cpu4-7 Cortex-A73 @2.02 GHz，governor `walt` |
| 内存 | 3.57 GiB 总，空闲约 2.3 GiB，swap 2 GB |
| GPU | Adreno 610（无 NPU，无 QNN/SNPE） |
| 存储 | `/data` 50 GB，空闲 34 GB |
| 网络 | **无**（只有 lo；Wi-Fi 未连，无蜂窝） |
| 页大小 | 4 KB；SELinux `Enforcing` |

结论：只有 CPU 一条路（SM6115 没有 Hexagon NPU）。`/data/local/tmp` 实测可执行（`nosuid,nodev` 但没有 `noexec`）。

## 2. 构建（在 10.66.92.154 上）

- NDK：`/home/lupy/projects/toolkit/android-ndk-r27c`（r27c，新下载的；原有 r19c 太老）
- 源码：`/home/lupy/projects/c_projects/llama.cpp`，commit `0bc838c75`（b13133）
- 产物：`/home/lupy/projects/c_projects/llama.cpp/build-android-static/bin/`

```bash
NDK=/home/lupy/projects/toolkit/android-ndk-r27c
SRC=/home/lupy/projects/c_projects/llama.cpp
BUILD=$SRC/build-android-static

cmake -S "$SRC" -B "$BUILD" -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 \
  -DANDROID_STL=c++_static -DBUILD_SHARED_LIBS=OFF \
  -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF \
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
  -DCMAKE_BUILD_TYPE=Release

cmake --build "$BUILD" --target llama-cli llama-server llama-bench -j 32
$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip --strip-unneeded \
  "$BUILD"/bin/llama-{cli,server,bench}
```

要点：
- **不要**加 `-DGGML_CPU_ARM_ARCH=armv8.2-a+dotprod+i8mm`：A73 是 ARMv8.0-A，会 SIGILL。用默认 armv8-a。
- `-DBUILD_SHARED_LIBS=OFF`：打成静态单文件，adb push 只需 3 个文件（16 MB / 16 MB / 6 MB）。
- `-DGGML_OPENMP=OFF`：NDK 没有 libomp。
- 编译机上有 32 核，约 2 分钟。

## 3. 部署

```powershell
$adb = "D:\platform-tools\adb.exe"
& $adb shell "mkdir -p /data/local/tmp/llm/model"
& $adb push build-android-static\bin\llama-cli    /data/local/tmp/llm/
& $adb push build-android-static\bin\llama-server /data/local/tmp/llm/
& $adb push build-android-static\bin\llama-bench  /data/local/tmp/llm/
& $adb push Qwen3-0.6B-Q4_K_M.gguf                /data/local/tmp/llm/model/
& $adb shell "chmod 755 /data/local/tmp/llm/llama-*"
```

模型：`unsloth/Qwen3-0.6B-GGUF` 的 `Qwen3-0.6B-Q4_K_M.gguf`，396,705,472 字节，md5 `45349ac9dec6a388775cbd720be5f8df`（板端已校验一致）。

## 4. 板端脚本

`/data/local/tmp/llm/serve.sh`（默认 2048 ctx / 8080 端口 / 4 线程，可用 `CTX=4096 PORT=9000` 覆盖）：

```bash
cd /data/local/tmp/llm && nohup ./serve.sh > server.log 2>&1 &
```

`/data/local/tmp/llm/chat.sh`：单轮对话。

```bash
adb shell "cd /data/local/tmp/llm && ./chat.sh -p '用一句话说明什么是KV cache。/no_think' -n 96"
```

PC 侧接 OpenAI 接口（本机 8080 被占用，所以转发到 18080）：

```powershell
& $adb forward tcp:18080 tcp:8080
curl.exe http://127.0.0.1:18080/v1/chat/completions -H "Content-Type: application/json" `
  -d '{\"messages\":[{\"role\":\"user\",\"content\":\"你好，/no_think\"}],\"max_tokens\":128}'
```

浏览器打开 `http://127.0.0.1:18080` 还有自带 Web UI。

## 5. 实测性能（llama-bench，r=2~3）

| 配置 | pp128 (t/s) | tg64 (t/s) |
|---|---|---|
| `-t 4` | 29.13 | **16.98** |
| `-t 8`（全部核） | **39.74** | 16.26 |
| `-t 4 -fa 1` | 29.16 | 16.97 |

- 生成 17 t/s ≈ 每秒 17 个字，0.6B 在 A73×4 上已经算不错了。
- prompt 处理用 8 线程快 36%（39.7 vs 29.1），生成反而略降；`llama-server`/`llama-cli` 里可以给 `-t 4 -tb 8`（生成 4 线程、batch 8 线程）兼顾两头，`llama-bench` 没有 `-tb` 参数。
- `-fa 1` 在这里没有差异（KV 太小，瓶颈是权重带宽）。
- 服务端常驻内存 680 MB（2048 ctx），跑起来后系统还剩 2.27 GB 可用。

## 6. 踩过的坑

1. **`pkill -f llama-server` 会杀掉自己**：adb shell 的命令行里就含这个字符串。用 `pkill -x llama-server`。
2. **toybox 的 taskset 语法和 util-linux 不同**：`taskset -c 4-7` 不支持，`taskset 240` 能设掩码但实测会让 bench 卡死（10 分钟没结果），**建议不用 taskset**，靠 `-t 4` 就够了。
3. 脚本别用 PowerShell 双引号 here-string 写：`$MODEL`/`${CTX:-2048}` 会被 PowerShell 展开，落盘变成空值。用单引号 here-string 或数组 join `\n`。
4. 板子完全没网，模型和二进制只能 `adb push`；Termux 虽装了但没编译器、也没法 `pkg install`。
5. `Qwen3` 的 chat template 默认开 thinking，0.6B 上又慢又啰嗦，prompt 里加 `/no_think` 或 `--chat-template-kwargs '{"enable_thinking":false}'`。

## 7. 还能怎么优化

- 想更准：换 `Q8_0`（约 640 MB），生成速度会掉到约 10 t/s。
- 想更省内存：加 `-ctk q8_0 -ctv q8_0`（需配合 `-fa`），2048 ctx 的 KV 从 ~230 MB 降到 ~115 MB。
- 开机自启：`/data/local/tmp` 重启不丢，可写 `init.d` 或 `Magisk` 服务；userdebug 板更简单，丢进 `/vendor/bin` 或做个 `rc`。
- 集成进 App：用 `examples/llama.android` 的 JNI 封装，把 `libllama.so` 打进 APK。
- 想再快只有换板子：这平台单通道 LPDDR4x，17 t/s 基本到顶了。

## 8. 文件位置

| 内容 | 位置 |
|---|---|
| 交叉编译产物（PC 备份） | `bin/llama-{cli,server,bench}` |
| 模型（PC 备份） | `models/Qwen3-0.6B-Q4_K_M.gguf` |
| 远程脚本 | `.remote/*.sh` |
| SSH 密钥 | `id_ed25519_llm`（已写入远程 `~/.ssh/authorized_keys`，也配在 `~/.ssh/config`） |
| 远程构建目录 | `10.66.92.154:/home/lupy/projects/c_projects/llama.cpp/build-android-static` |
| 板端目录 | `/data/local/tmp/llm/` |
