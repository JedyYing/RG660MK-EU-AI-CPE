#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻量 NLU：同义词归一、常见 ASR 纠错、模糊意图匹配、置信度。

设计原则：
- 只做“规则之外的补强”，不替代 voice_assistant.classify 的既有优先级；
- 所有纠错都保留原文和修正记录，便于回滚与日志；
- 低置信度不猜，交给上层决定“LLM 兜底”还是“请用户再说一遍”。
"""
import difflib
import re

# 常见 ASR 形近误听。只改带上下文的形式，避免把正常的“等”改坏。
_ASR_RULES = [
    (r"开(?:等|登|灯灯)", "开灯"),
    (r"关(?:等|登|灯灯)", "关灯"),
    (r"把(?:等|登)", "把灯"),
    (r"(?:打|点)开(?:等|登)", "打开灯"),
    (r"天(?:汽|启|气)", "天气"),
    (r"(?:股|骨|古|谷)(?:漂|票|飘)", "股票"),
    (r"茅台骨架", "茅台股价"),
    (r"骨[家架]", "股价"),
    (r"沪深三百", "沪深300"),
    (r"(?:坐|做|座)(?:子|支|姿)", "坐姿"),
    (r"人(?:年|联|脸)", "人脸"),
    (r"摄(?:相|像)头", "摄像头"),
    (r"蓝(?:牙|芽)", "蓝牙"),
    (r"什么实践", "什么时间"),
    (r"星期[疾即急]", "星期几"),
    (r"兴气挤牙", "星期几呀"),
    (r"适度多少", "湿度多少"),
    (r"阿尔德", "二的"),
]

# 同义词组：canonical -> variants。只在规则未命中时使用，避免覆盖既有优先级。
_SYNONYMS = {
    "bulb_on": [
        "开灯", "打开灯", "把灯打开", "点亮灯", "灯打开", "开一下灯",
        "开个灯", "开客厅灯", "把客厅灯打开", "灯开一下", "开灯吧",
    ],
    "bulb_off": [
        "关灯", "关闭灯", "把灯关掉", "关掉灯", "熄灭灯", "熄灯",
        "关一下灯", "灯关掉", "把客厅灯关掉", "关灯吧",
    ],
    "bulb_status": [
        "灯状态", "灯亮着吗", "灯开着吗", "看看灯", "灯关了没",
        "灯是什么状态", "检查一下灯",
    ],
    "weather": [
        "天气", "天气怎么样", "天气如何", "今天天气", "明天天气",
        "气温", "温度", "几度", "下雨吗", "会下雨吗", "下雪吗",
        "冷不冷", "热不热", "要带伞吗", "空气质量", "雾霾", "湿度",
    ],
    "stock": [
        "股价", "股票", "行情", "收盘", "开盘", "涨跌", "涨幅",
        "跌幅", "涨停", "跌停", "大盘", "成交量", "成交额",
        "市值", "市盈率", "换手率",
    ],
    "time": [
        "几点", "几点了", "现在几点", "什么时间", "今天几号",
        "今天星期几", "日期", "时间",
    ],
}

# 常见城市；与 voice_assistant.CITIES 保持独立，避免循环 import。
_CITIES = [
    "上海", "北京", "广州", "深圳", "杭州", "南京", "成都", "重庆",
    "武汉", "西安", "天津", "苏州", "长沙", "郑州", "青岛", "沈阳",
    "大连", "厦门", "福州", "合肥", "昆明", "哈尔滨", "济南", "宁波",
    "无锡", "香港", "澳门", "台北", "乌鲁木齐", "喀什", "伊犁",
    "克拉玛依", "吐鲁番", "阿克苏", "和田", "库尔勒", "昌吉", "哈密",
    "石河子", "阿勒泰", "博乐", "奎屯",
]


def normalize(text):
    """统一空白和常见标点，不改写语义。"""
    text = (text or "").strip()
    text = re.sub(r"\s+", "", text)
    return text.strip("，,。.!！?？；;：: ")


def correct_asr(text):
    """常见 ASR 形近纠错；返回 (纠正后文本, 修正记录)。"""
    original = text
    fixes = []
    for pattern, replacement in _ASR_RULES:
        new = re.sub(pattern, replacement, text)
        if new != text:
            fixes.append({"from": text, "to": new, "pattern": pattern})
            text = new
    return text, ([] if text == original else fixes)


def extract_city(text):
    for city in _CITIES:
        if city in text:
            return city
    return None


def _fuzzy_match(text, phrase, threshold=0.82):
    """仅对短句做模糊比较，避免长句误命中。"""
    if not text or len(text) > 12:
        return False
    return difflib.SequenceMatcher(None, text, phrase).ratio() >= threshold


def _find_group(text, group, threshold=0.82):
    """先精确包含，再对短句做模糊匹配。"""
    for phrase in _SYNONYMS.get(group, []):
        if phrase in text:
            return phrase, 0.92
    for phrase in _SYNONYMS.get(group, []):
        if _fuzzy_match(text, phrase, threshold):
            return phrase, 0.80
    return None, 0.0


def match_intent(text):
    """规则之外的补强匹配。

    返回 (intent, slots, confidence) 或 None。
    置信度 0.80–0.92：可执行；低于 0.65 不返回，交给上层。
    """
    text = normalize(text)
    if not text:
        return None

    # 灯泡：补“灯”字不明显但语义明确的说法
    action = None
    phrase, conf = _find_group(text, "bulb_on")
    if phrase:
        action = "on"
    else:
        phrase, conf = _find_group(text, "bulb_off")
        if phrase:
            action = "off"
    if action:
        return "DEVICE_CONTROL", {
            "tool": "control_bulb",
            "action": action,
            "nlu_confidence": conf,
            "nlu_source": "synonym",
        }
    phrase, conf = _find_group(text, "bulb_status")
    if phrase:
        return "DEVICE_CONTROL", {
            "tool": "control_bulb",
            "action": "status",
            "nlu_confidence": conf,
            "nlu_source": "synonym",
        }

    # 天气：补“带伞/空气质量”等未在原关键词表里的说法
    phrase, conf = _find_group(text, "weather")
    if phrase:
        return "WEATHER", {
            "city": extract_city(text),
            "nlu_confidence": conf,
            "nlu_source": "synonym",
        }

    # 股票：补同义词；具体代码/别名仍交给原解析器
    phrase, conf = _find_group(text, "stock")
    if phrase:
        return "STOCK_QUOTE", {
            "query": text,
            "nlu_confidence": conf,
            "nlu_source": "synonym",
        }

    # 时间：补“现在几点”等礼貌说法
    phrase, conf = _find_group(text, "time")
    if phrase:
        return "LOCAL_DATE_TIME", {
            "nlu_confidence": conf,
            "nlu_source": "synonym",
        }

    # 短句且与已知命令高度相似时，给出低置信度候选；
    # 由上层决定是否调用 LLM 或请求复述。
    best = None
    for group, intent in (
        ("bulb_on", "DEVICE_CONTROL"),
        ("bulb_off", "DEVICE_CONTROL"),
        ("weather", "WEATHER"),
        ("stock", "STOCK_QUOTE"),
    ):
        for phrase in _SYNONYMS[group]:
            if len(text) <= 8:
                ratio = difflib.SequenceMatcher(None, text, phrase).ratio()
                if best is None or ratio > best[0]:
                    best = (ratio, group, intent)
    if best and best[0] >= 0.65:
        ratio, group, intent = best
        # 低置信度只作为“疑似意图”交给上层，不直接执行设备动作。
        return "LLM_OR_HERMES", {
            "nlu_candidate": intent,
            "nlu_candidate_group": group,
            "nlu_confidence": ratio * 0.7,
            "nlu_source": "fuzzy_low",
        }
    return None
