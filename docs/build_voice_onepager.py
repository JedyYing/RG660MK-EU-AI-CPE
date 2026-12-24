#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一页纸 PPT：RG660MK 智能语音对话 部署与测试 · 20261224（V2 = 按版式反馈收紧留白）"""
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE
import os

OUT = "/home/jedyying/Desktop/RG660MK_智能语音对话_部署与测试一页纸_20261224.pptx"

NAVY = RGBColor(0x0B, 0x2D, 0x4D)
BLUE = RGBColor(0x14, 0x50, 0x7D)
CYAN = RGBColor(0x9F, 0xD8, 0xFF)
PALE = RGBColor(0xCF, 0xE4, 0xFA)
GREEN = RGBColor(0x31, 0xD1, 0x7A)
GREEN_D = RGBColor(0x1A, 0x8A, 0x4A)
DARK = RGBColor(0x24, 0x36, 0x46)
MUTED = RGBColor(0x5A, 0x7A, 0x99)
TINT = RGBColor(0xF2, 0xF8, 0xFF)
LINE = RGBColor(0xC0, 0xD8, 0xF0)
AMBER_BG = RGBColor(0xFF, 0xF6, 0xE0)
AMBER = RGBColor(0xB0, 0x6F, 0x00)
AMBER_LINE = RGBColor(0xE8, 0xA8, 0x20)
RED = RGBColor(0xC0, 0x39, 0x2B)

prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
slide = prs.slides.add_slide(prs.slide_layouts[6])
W = 13.333
FONT = "Noto Sans CJK SC"


def box(x, y, w, h, fill=None, line=None, radius=False, lw=1.0):
    sh = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,
        Inches(x), Inches(y), Inches(w), Inches(h))
    if radius:
        try: sh.adjustments[0] = 0.07
        except Exception: pass
    if fill is None: sh.fill.background()
    else: sh.fill.solid(); sh.fill.fore_color.rgb = fill
    if line is None: sh.line.fill.background()
    else: sh.line.color.rgb = line; sh.line.width = Pt(lw)
    sh.shadow.inherit = False
    sh.text_frame.word_wrap = True
    return sh


def text(x, y, w, h, paras, size=10, color=DARK, bold=False, align=PP_ALIGN.LEFT,
        anchor=MSO_ANCHOR.TOP, ls=1.14, sa=2):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame; tf.word_wrap = True
    tf.margin_left = 0; tf.margin_right = 0; tf.margin_top = 0; tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    ps = paras if isinstance(paras, list) else [(paras, {})]
    for i, (t, st) in enumerate(ps):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = st.get("align", align)
        p.line_spacing = st.get("ls", ls)
        p.space_after = Pt(st.get("sa", sa))
        r = p.add_run(); r.text = t
        r.font.size = Pt(st.get("size", size))
        r.font.bold = st.get("bold", bold)
        r.font.color.rgb = st.get("color", color)
        r.font.name = FONT
    return tb


def shape_text(shape, paras, size=9, color=DARK, anchor=MSO_ANCHOR.TOP, ls=1.16, sa=1):
    tf = shape.text_frame; tf.word_wrap = True
    tf.margin_left = Inches(0.11); tf.margin_right = Inches(0.09)
    tf.margin_top = Inches(0.055); tf.margin_bottom = Inches(0.04)
    tf.vertical_anchor = anchor
    for i, (t, st) in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = st.get("align", PP_ALIGN.LEFT)
        p.line_spacing = st.get("ls", ls)
        p.space_after = Pt(st.get("sa", sa))
        r = p.add_run(); r.text = t
        r.font.size = Pt(st.get("size", size))
        r.font.bold = st.get("bold", False)
        r.font.color.rgb = st.get("color", color)
        r.font.name = FONT
    return shape


# ===== 抬头带 =====
box(0, 0, 6.6, 0.98, fill=NAVY)
box(6.6, 0, 6.73, 0.98, fill=BLUE)
text(0.45, 0.12, 8.7, 0.44, "RG660MK 智能语音对话", size=25, color=RGBColor(0xFF, 0xFF, 0xFF), bold=True)
text(0.45, 0.63, 11.4, 0.32,
     "唤醒漏检根因修复 · 150 次真人实测 92.7% · 连续喊话场景机制已定位", size=11.5, color=PALE)
text(9.05, 0.14, 3.85, 0.28, "2026-12-24 实测 · V1", size=12, color=CYAN, bold=True, align=PP_ALIGN.RIGHT)
text(9.05, 0.50, 3.85, 0.26, "RG660MK · LAN 192.168.1.1", size=10, color=PALE, align=PP_ALIGN.RIGHT)

# ===== 核心结论：5 张 KPI =====
text(0.45, 1.06, 6.2, 0.24, "核心结论（150 次真人喊话）", size=11.5, color=NAVY, bold=True)
kpis = [
    ("150", "真人喊话总数", "8 轮 · 15:46-17:14", BLUE),
    ("139", "成功唤醒", "应答「我在」", GREEN_D),
    ("11", "失败次数", "连续喊话段为主", AMBER),
    ("92.7%", "唤醒成功率", "修复前 2/10", GREEN_D),
    ("30dB", "C270 增益", "16 档，已回正", BLUE),
]
kw, kg = 2.42, 0.14
for i, (num, lab, sub, col) in enumerate(kpis):
    x = 0.45 + i * (kw + kg)
    box(x, 1.32, kw, 1.02, fill=RGBColor(0xFF, 0xFF, 0xFF), line=LINE, radius=True, lw=1.2)
    text(x + 0.12, 1.37, kw - 0.20, 0.42, num, size=22, color=col, bold=True)
    text(x + 0.12, 1.78, kw - 0.20, 0.22, lab, size=9.5, color=DARK, bold=True)
    text(x + 0.12, 2.00, kw - 0.20, 0.22, sub, size=7.9, color=MUTED)

# 架构条
arch = box(0.45, 2.42, 12.44, 0.62, fill=TINT, line=LINE, radius=True, lw=1.2)
shape_text(arch, [
    ("系统架构 · 六环节板内闭环：", {"size": 8.8, "bold": True, "color": NAVY, "sa": 0}),
    ("C270 采音 16k（card1）→ KWS + Silero → paraformer ASR :6006 → 规则 NLU / 三档大模型 → MiMo TTS（Piper 兜底）→ Jabra 放音（card2）", {"size": 8.6, "color": DARK, "sa": 0}),
    ("端口：ASR 6006 · piperd 18421 · 看板 8099 · 演示代理 18098 · AT 7000/7001", {"size": 7.9, "color": MUTED, "sa": 0}),
], size=8.6, anchor=MSO_ANCHOR.MIDDLE, ls=1.08)

# ===== 左：2 周改动表 =====
text(0.45, 3.13, 8.2, 0.24, "最近 2 周主要修改（问题 → 改法 → 实测效果）", size=11.5, color=NAVY, bold=True)
rows = [
    ("12-21～22", "连续唤醒 + 打断 + 播报提速 + 状态机精简", "支持 rehit 连续唤醒、播报/思考期可打断；等命令 5 秒窗口"),
    ("12-22", "TTS 统一走 MiMo 云端（音色茉莉）+ 修连接复用 + 关 clip 快路径", "固定句缓存 19ms、动态 2039ms（首包 740-1094ms）；音色不再忽变"),
    ("12-22", "5G 模组僵死根修（RIL 重启 + 射频 + PDP）+ 性别 3 帧稳定 + CSI 接回 8096", "5G ping 223.5.5.5 19ms / 0% 丢包；性别不乱跳；CSI score=1.0"),
    ("12-24", "唤醒漏检修复：C270 增益 62%→16 档(30dB)、voice_guard 改 card1、keywords :1.8", "150 次 139 成功；正常节奏 10/10、20/20、20/20、20/20 满分"),
]
t = slide.shapes.add_table(len(rows) + 1, 3, Inches(0.45), Inches(3.34), Inches(8.2), Inches(1.62)).table
for i, w in enumerate([0.82, 3.20, 4.18]):
    t.columns[i].width = Inches(w)
t.rows[0].height = Inches(0.26)
for i in range(1, len(rows) + 1):
    t.rows[i].height = Inches(0.34)

def style_cell(c, txt, size, color, bold=False, fill=None, align=PP_ALIGN.LEFT):
    c.text = ""
    if fill is not None:
        c.fill.solid(); c.fill.fore_color.rgb = fill
    c.vertical_anchor = MSO_ANCHOR.MIDDLE
    c.margin_left = Inches(0.06); c.margin_right = Inches(0.05)
    c.margin_top = Inches(0.02); c.margin_bottom = Inches(0.02)
    p = c.text_frame.paragraphs[0]
    p.alignment = align
    r = p.add_run(); r.text = txt
    r.font.size = Pt(size); r.font.bold = bold; r.font.color.rgb = color; r.font.name = FONT

for j, h in enumerate(["日期", "改动", "实测效果"]):
    style_cell(t.cell(0, j), h, 9.2, NAVY, True, RGBColor(0xE8, 0xF2, 0xFE))
for i, row in enumerate(rows, 1):
    bg = RGBColor(0xFF, 0xFF, 0xFF) if i % 2 else RGBColor(0xF8, 0xFB, 0xFF)
    for j, v in enumerate(row):
        style_cell(t.cell(i, j), v, 8.2, DARK if j else NAVY, j == 0, bg)

# ===== 左：今日实测表 =====
text(0.45, 5.22, 8.2, 0.24, "今日实测（按轮次 · 成功判定 = stream_ack_played）", size=11.5, color=NAVY, bold=True)
res = [
    ("13:11", "10", "8", "2", "修复前（21dB）：第 2、第 10 次漏检"),
    ("15:46", "10", "10", "0", "修复后第 1 轮，延迟约 1s"),
    ("16:37", "20", "20", "0", "第 2 轮，稳定每 2.8s"),
    ("16:39", "20", "20", "0", "第 3 轮"),
    ("16:41～45", "30", "25", "5", "连续喊话段失败：第 6 / 7 / 9 次"),
    ("17:09", "20", "20", "0", "复测 nth 1→20"),
    ("17:13", "30", "29", "1", "第 6 次失败：unrecognized → timeout"),
]
t2 = slide.shapes.add_table(len(res) + 1, 5, Inches(0.45), Inches(5.30), Inches(8.2), Inches(1.30)).table
for i, w in enumerate([0.95, 0.62, 0.62, 0.62, 5.39]):
    t2.columns[i].width = Inches(w)
t2.rows[0].height = Inches(0.23)
for i in range(1, len(res) + 1):
    t2.rows[i].height = Inches(0.18)
for j, h in enumerate(["时间", "次数", "成功", "失败", "说明"]):
    style_cell(t2.cell(0, j), h, 8.8, NAVY, True, RGBColor(0xE8, 0xF2, 0xFE),
               PP_ALIGN.CENTER if j in (1, 2, 3) else PP_ALIGN.LEFT)
for i, row in enumerate(res, 1):
    bg = RGBColor(0xFF, 0xFF, 0xFF) if i % 2 else RGBColor(0xF8, 0xFB, 0xFF)
    for j, v in enumerate(row):
        bad = (j == 3 and v != "0")
        style_cell(t2.cell(i, j), v, 8.0, RED if bad else DARK, j == 0 or bad, bg,
                   PP_ALIGN.CENTER if j in (1, 2, 3) else PP_ALIGN.LEFT)

# ===== 右：模型栈 =====
text(8.82, 3.13, 4.06, 0.24, "当前模型栈", size=11.5, color=NAVY, bold=True)
mb = box(8.78, 3.34, 4.11, 1.62, fill=RGBColor(0xFF, 0xFF, 0xFF), line=LINE, radius=True, lw=1.0)
shape_text(mb, [
    ("唤醒 KWS　Zipformer epoch-13（int8）· 词表 :1.8 / #0.15", {"size": 8.2}),
    ("VAD　Silero", {"size": 8.2}),
    ("指令 ASR　paraformer-zh-small（int8，:6006）", {"size": 8.2}),
    ("TTS 主　MiMo mimo-v2.5-tts「茉莉」24k", {"size": 8.2}),
    ("TTS 兜底　Piper huayan-medium / VITS aishell3", {"size": 8.2}),
    ("端侧大模型　Qwen3-8B Q4_K_M @MT200（Ollama 11434）", {"size": 8.2}),
    ("云端大模型　llmrouter（hermes 通道）", {"size": 8.2}),
], size=8.2, anchor=MSO_ANCHOR.MIDDLE, ls=1.14)

# ===== 右：优化 =====
text(8.82, 5.10, 4.06, 0.24, "还有优化空间吗？→ 有", size=11.5, color=NAVY, bold=True)
opt = box(8.78, 5.34, 4.11, 1.26, fill=AMBER_BG, line=AMBER_LINE, radius=True, lw=1.2)
shape_text(opt, [
    ("根因：失败全部在连续唤醒态，前兆都是 timeout→idle（等命令 5 秒窗口到期）", {"size": 8.0, "color": DARK}),
    ("① 超时 5s→8s（WAKE_TIMEOUT_S，环境变量可试）", {"size": 8.0, "bold": True, "color": AMBER}),
    ("② timeout 后 1s 内不立刻 idle，留 1-2 帧缓冲；③ 空转写段再喂一次 ASR", {"size": 8.0, "color": DARK}),
    ("预期：先做 ① 可把失败率压到 1% 内，再 20-30 次复测", {"size": 7.8, "color": MUTED}),
], size=8.0, anchor=MSO_ANCHOR.MIDDLE, ls=1.10)

text(8.82, 6.72, 4.06, 0.26,
     "复测计划：改超时后 20-30 次/轮，对比失败点是否消失", size=7.8, color=MUTED)

# ===== 页脚 =====
box(0.45, 7.04, 12.44, 0.008, fill=LINE)
text(0.45, 7.10, 12.44, 0.26,
     "RG660MK（MT7988 4×A55 · OpenWrt 5.15.134）· 测试 2026-12-24 15:46-17:14 · "
     "数据源 /data/ai_cpe/logs/voice.jsonl · 成功=stream_ack_played · 端口 6006 ASR / 18421 TTS / 8099 看板 / 18098 代理",
     size=7.6, color=MUTED)

prs.save(OUT)
print("saved", OUT, os.path.getsize(OUT))
