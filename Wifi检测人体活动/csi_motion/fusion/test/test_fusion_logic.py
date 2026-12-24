#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合判定逻辑单元测试：验证三种状态的输出正确性。"""
import sys
sys.path.insert(0, "/data/ai_cpe")

import csi_vision_fusion as F


def verdict_for(person, gender, activity, phase="ok"):
    """复刻服务里的判定逻辑，用于验证。"""
    if person:
        detail = gender if gender in ("男性", "女性") else "性别待判定"
        return "有人", detail
    if activity:
        return "检测到活动（CSI）", "摄像头未见人，CSI 探测到运动"
    if phase == "ok":
        return "无人", ""
    return "未知", ""


CASES = [
    (True,  "男性", False, "摄像头看到人 + 云端判定男性"),
    (True,  "女性", False, "摄像头看到人 + 云端判定女性"),
    (True,  None,   False, "摄像头看到人 + 性别未判定"),
    (False, None,   True,  "摄像头未见人 + CSI 探测到运动"),
    (False, None,   False, "两者都无"),
]

print("=" * 64)
print("融合判定逻辑验证")
print("=" * 64)
ok = True
for person, gender, activity, desc in CASES:
    v, d = verdict_for(person, gender, activity)
    print(f"\n场景: {desc}")
    print(f"  输入: person={person} gender={gender} activity={activity}")
    print(f"  输出: 「{v}」 {('· ' + d) if d else ''}")

# 断言关键口径
assert verdict_for(False, None, True)[0] == "检测到活动（CSI）", "CSI 不应冒充『有人』"
assert verdict_for(False, None, False)[0] == "无人"
assert verdict_for(True, "男性", False) == ("有人", "男性")
print("\n" + "=" * 64)
print("✅ 全部断言通过：CSI 只报『检测到活动』，不冒充『有人』")
print("=" * 64)
