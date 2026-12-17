#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻量意图分类模型训练（纯标准库，可在模组/SG885G 上运行）。

模型：字符 1–3 gram + 词片段的 Multinomial Naive Bayes。
- 输入：用户原话
- 输出：intent + 置信度
- 槽位（城市/股票/动作）仍由规则抽取，避免小模型编造参数。

注意：当前训练集是模板生成的合成数据，只能证明管线可跑；
真实上线前必须用现场语料做训练/验证集，不能拿本报告准确率当产品指标。
"""
import json
import math
import os
import random
import re
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(BASE, "model.json")
CITIES = ["上海", "北京", "广州", "深圳", "杭州", "南京", "成都", "重庆", "武汉", "西安"]
STOCKS = ["茅台", "移远通信", "宁德时代", "上证指数", "沪深300"]

TEMPLATES = {
    "DEVICE_CONTROL": [
        "开灯", "关灯", "把客厅灯打开", "把卧室灯关掉", "帮我开一下灯",
        "灯亮着吗", "看一下灯的状态", "关掉客厅的灯", "打开房间的灯",
        "灯关了没有", "请把灯打开", "麻烦关灯", "客厅灯开一下",
    ],
    "WEATHER": [
        "{city}天气怎么样", "今天{city}天气如何", "{city}今天几度",
        "{city}会下雨吗", "{city}冷不冷", "{city}空气质量怎么样",
        "明天{city}天气", "{city}要带伞吗", "查一下{city}的天气",
        "外面下雨了吗", "今天热不热",
    ],
    "STOCK_QUOTE": [
        "{stock}股价", "{stock}现在多少钱", "查一下{stock}行情",
        "{stock}今天涨了吗", "{stock}收盘价", "{stock}涨幅",
        "看一下{stock}的股价", "{stock}行情怎么样",
    ],
    "LOCAL_DATE_TIME": [
        "现在几点", "几点了", "今天几号", "今天星期几", "现在什么时间",
        "告诉我日期", "今天是什么日子",
    ],
    "LOCAL_CALCULATOR": [
        "135乘235等于多少", "帮我算一下15乘25", "100加200是多少",
        "计算12乘以8", "3的平方是多少",
    ],
    "PHOTO": [
        "拍张照", "拍照", "帮我拍一张", "拍照上传到相册", "拍个照片",
        "照一张相", "拍张照片发给我",
    ],
    "VISION": [
        "看看摄像头有人吗", "画面里有什么", "看一眼客厅", "描述一下画面",
        "摄像头里在干什么", "看看家里",
    ],
    "CHAT": [
        "请简单介绍一下你自己", "介绍一下你自己", "你叫什么名字",
        "为什么天是蓝的", "我有点累", "帮我写一段周报",
        "解释一下什么是机器学习", "今天心情不好", "讲个笑话",
        "陪我聊聊天", "解释一下这段代码", "你觉得我该怎么办",
        "今天适合穿什么", "告诉我一些有趣的事情",
    ],
}


def normalize(text):
    return re.sub(r"\s+", "", (text or "").strip().lower())


def features(text):
    """字符 1–3 gram + 连续中文词片段。纯标准库，便于在 SG885G 上跑。"""
    text = normalize(text)
    c = Counter()
    for n in (1, 2, 3):
        for i in range(len(text) - n + 1):
            c["c" + text[i:i + n]] += 1
    for w in re.findall(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{1,4}", text):
        c["w" + w] += 1
    return c


def build_rows():
    rows = []
    for intent, templates in TEMPLATES.items():
        for tpl in templates:
            if "{city}" in tpl:
                for c in CITIES:
                    rows.append((tpl.format(city=c), intent))
            elif "{stock}" in tpl:
                for s in STOCKS:
                    rows.append((tpl.format(stock=s), intent))
            else:
                rows.append((tpl, intent))
    # 让模型见过少量 ASR 形近噪声
    rows += [
        ("开等", "DEVICE_CONTROL"), ("关登", "DEVICE_CONTROL"),
        ("天汽怎么样", "WEATHER"), ("股漂怎么样", "STOCK_QUOTE"),
        ("几点了呀", "LOCAL_DATE_TIME"), ("拍招片", "PHOTO"),
        ("看看摄像偷有人吗", "VISION"), ("介绍下你自己", "CHAT"),
    ]
    return rows


def train(rows):
    classes = sorted({y for _, y in rows})
    counts = {c: Counter() for c in classes}
    prior = Counter()
    vocab = set()
    for text, label in rows:
        f = features(text)
        counts[label].update(f)
        prior[label] += 1
        vocab.update(f)
    model = {
        "classes": classes,
        "prior": dict(prior),
        "counts": {c: dict(counts[c]) for c in classes},
        "vocab_size": len(vocab),
        "meta": {
            "train": len(rows),
            "algorithm": "multinomial naive bayes (char 1-3 gram + word chunks)",
            "note": "synthetic template dataset; real accuracy needs field utterances",
        },
    }
    return model


def predict(model, text):
    f = features(text)
    vocab_size = model["vocab_size"]
    total = sum(model["prior"].values())
    best = ("UNKNOWN", float("-inf"))
    for c in model["classes"]:
        score = math.log((model["prior"].get(c, 0) + 1) / (total + len(model["classes"])))
        denom = sum(model["counts"][c].values()) + vocab_size
        for k, v in f.items():
            score += v * math.log((model["counts"][c].get(k, 0) + 1) / denom)
        if score > best[1]:
            best = (c, score)
    # 用 softmax 近似置信度，便于上层设阈值
    scores = []
    for c in model["classes"]:
        score = math.log((model["prior"].get(c, 0) + 1) / (total + len(model["classes"])))
        denom = sum(model["counts"][c].values()) + vocab_size
        for k, v in f.items():
            score += v * math.log((model["counts"][c].get(k, 0) + 1) / denom)
        scores.append((c, score))
    mx = max(s for _, s in scores)
    exps = [(c, math.exp(s - mx)) for c, s in scores]
    z = sum(v for _, v in exps) or 1.0
    probs = sorted(((c, v / z) for c, v in exps), key=lambda x: x[1], reverse=True)
    return best[0], probs


def main():
    rows = build_rows()
    random.Random(42).shuffle(rows)
    cut = int(len(rows) * 0.8)
    train_rows, test_rows = rows[:cut], rows[cut:]
    model = train(train_rows)
    correct = 0
    for text, label in test_rows:
        pred, _ = predict(model, text)
        correct += pred == label
    model["meta"].update({
        "test": len(test_rows),
        "accuracy": round(correct / len(test_rows), 4),
    })
    with open(MODEL, "w", encoding="utf-8") as f:
        json.dump(model, f, ensure_ascii=False, separators=(",", ":"))
    print(json.dumps(model["meta"], ensure_ascii=False, indent=2))
    print("saved", MODEL, os.path.getsize(MODEL), "bytes")


if __name__ == "__main__":
    main()
