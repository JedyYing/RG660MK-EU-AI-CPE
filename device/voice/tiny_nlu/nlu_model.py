#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻量 NLU 推理：加载 model.json，输出 intent/置信度/候选槽位。

安全边界：
- 只在置信度 >= 0.80 且 margin >= 0.15 时返回“可执行”意图；
- 否则返回 UNKNOWN/LOW_CONFIDENCE，由上层走规则或 LLM；
- 槽位仍由规则抽取，模型不能生成 URL、命令或任意参数。
"""
import json
import math
import os
import re

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE, "model.json")
CITIES = ["上海", "北京", "广州", "深圳", "杭州", "南京", "成都", "重庆", "武汉", "西安"]
STOCK_ALIASES = [
    "茅台", "移远通信", "以远通信", "怡远通信", "以变通信",
    "宁德时代", "上证指数", "沪深300",
]


def _normalize(text):
    return re.sub(r"\s+", "", (text or "").strip().lower())


def _features(text):
    text = _normalize(text)
    from collections import Counter
    c = Counter()
    for n in (1, 2, 3):
        for i in range(len(text) - n + 1):
            c["c" + text[i:i + n]] += 1
    for w in re.findall(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{1,4}", text):
        c["w" + w] += 1
    return c


class SmallNLU:
    def __init__(self, path=MODEL_PATH):
        with open(path, encoding="utf-8") as f:
            self.model = json.load(f)
        self.classes = self.model["classes"]
        self.prior = self.model["prior"]
        self.counts = self.model["counts"]
        self.vocab_size = self.model["vocab_size"]
        self.total = sum(self.prior.values())

    def _scores(self, text):
        f = _features(text)
        scores = []
        for c in self.classes:
            score = math.log((self.prior.get(c, 0) + 1) / (self.total + len(self.classes)))
            denom = sum(self.counts[c].values()) + self.vocab_size
            for k, v in f.items():
                score += v * math.log((self.counts[c].get(k, 0) + 1) / denom)
            scores.append((c, score))
        return scores

    def predict(self, text):
        scores = self._scores(text)
        mx = max(s for _, s in scores)
        exps = [(c, math.exp(s - mx)) for c, s in scores]
        z = sum(v for _, v in exps) or 1.0
        probs = sorted(((c, v / z) for c, v in exps), key=lambda x: x[1], reverse=True)
        top = probs[0]
        second = probs[1][1] if len(probs) > 1 else 0.0
        return top[0], round(top[1], 4), round(top[1] - second, 4), probs

    def extract_slots(self, text):
        slots = {}
        for city in CITIES:
            if city in text:
                slots["city"] = city
                break
        for stock in STOCK_ALIASES:
            if stock in text:
                slots["stock"] = stock
                break
        if re.search(r"开|打开|点亮", text) and "灯" in text:
            slots["action"] = "on"
        elif re.search(r"关|关闭|关掉|熄灭", text) and "灯" in text:
            slots["action"] = "off"
        return slots

    def route(self, text):
        intent, conf, margin, _ = self.predict(text)
        if conf < 0.80 or margin < 0.15:
            return "LOW_CONFIDENCE", {"confidence": conf, "margin": margin}
        return intent, {"confidence": conf, "margin": margin, "slots": self.extract_slots(text)}


def main():
    import sys
    nlu = SmallNLU()
    text = " ".join(sys.argv[1:]) or "上海天气怎么样"
    print(json.dumps({"text": text, "route": nlu.route(text)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
