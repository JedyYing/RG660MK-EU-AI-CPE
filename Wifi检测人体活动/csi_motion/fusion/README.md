# CSI + 摄像头融合感知（fusion）

**上线日期**：2026-12-17
**状态**：✅ 已上线运行，227 次采样实测通过

---

## 这是什么

在 AI CPE 看板（8099）的**摄像头小窗底部**叠加显示融合感知结果，
把「摄像头人脸识别」和「Wi-Fi CSI 活动检测」两个独立能力合到一起：

| 条件 | 显示 |
|---|---|
| 摄像头检出人脸 | 有人 · 男性/女性（绿色） |
| 摄像头无脸 + CSI 有运动 | 检测到活动（CSI）（黄色） |
| 都没检测到 | 无人（灰色） |

**设计口径**：CSI 只报「活动」，不冒充「有人」。
原因见 `01_设计文档.md` 第 1.3 节 —— 静止在场检测未经验证。

---

## 文件说明

```
fusion/
├── csi_vision_fusion.py     融合服务主程序（:8097）   ← 核心
├── fusion_watchdog.sh       看护脚本（cron 每分钟 ensure）
├── patch_dashboard.py       8099 看板补丁（幂等，可重复执行）
├── 01_设计文档.md            架构 / 设计决策 / 接口定义
├── 02_测试方案与实测报告.md   227 次压测 / 8 项断言 / 5 个已修缺陷
├── 03_部署与运维手册.md       部署步骤 / 故障排查 / 回滚
├── README_融合版.md          交付包原始 README
└── test/
    ├── stress_fusion.py      稳定性压测（N 轮采样）
    ├── scenario_test.py      三场景交叉测试
    └── test_fusion_logic.py  判定逻辑单元测试
```

---

## 与上级目录的关系

本目录属于 `Wifi检测人/csi_motion/`，是 CSI 项目的一个上层应用：

```
csi_motion/
├── capture.py, detect.py, plot.py   ← CSI 原始采集与活动检测（既有）
├── driver/                          ← CSI 驱动相关
├── empty_20261216/, field_20261216/ ← 12-15/16 现场实测数据
└── fusion/                          ← 本目录：融合应用（新增 12-17）
```

**依赖关系**：

```
fusion (:8097)
  ├─ csi_motion/detect.py 的产物 → CSI daemon (:8098) /api/state
  ├─ camview (:8090) /snapshot   → 抓帧
  ├─ vision_runner (subprocess)  → 人脸检测
  └─ 云端 VLM                    → 性别判断
```

---

## 快速验证

```bash
# 服务状态
ssh rg660mk '/data/ai_cpe/fusion_watchdog.sh status'
# 期望: running pid=xxx python_instances=1

# 融合结果
curl -s http://127.0.0.1:18099/fuse | python3 -m json.tool
```

期望输出包含 `"phase": "ok"`、`"verdict": "无人"`（无人场景）、`"error": null`。

---

## 部署位置对照

仓库路径 → 板上路径：

| 仓库 | 板上 |
|---|---|
| `fusion/csi_vision_fusion.py` | `/data/ai_cpe/csi_vision_fusion.py` |
| `fusion/fusion_watchdog.sh` | `/data/ai_cpe/fusion_watchdog.sh` |
| `fusion/patch_dashboard.py` | 执行后修改 `/data/ai_cpe/hermes/home/aicpe_demo/aicpe_demo.py` |

---

## 已知限制

| 限制 | 说明 |
|---|---|
| CSI 未验证静止在场 | 只能检测运动，不能确认"有人坐着不动" |
| CSI 需要 WiFi 流量 | 无客户端通信时 `csi_score=0`（正常现象） |
| VLM 需联网 | 断网降级为「性别待判定」 |
| VLM 会误判空画面 | 已加保护：仅检出人脸才问云端 |

---

## 变更记录

| 日期 | 变更 |
|---|---|
| 2026-12-17 | 首次上线：融合服务 + 看板叠加层 + 看护脚本；227 次压测通过 |
