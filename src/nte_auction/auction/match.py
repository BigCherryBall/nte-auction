"""对局上下文：会场 + 场地条件 → 价值倍率。

目前只实现价值类场地条件（加倍！/加倍！！！）。
TODO(M1/M2): 闪耀之心（1×1 转随机宝石）、天黑了（信息受限）、
一首情报（额外公开情报）、福利多多（补偿系数 30%）。
"""

from __future__ import annotations

from .catalog import Item

VENUES = {
    "海贝场": {"assets": 0, "entry_fee": 0},
    "珊瑚场": {"assets": 1_000_000, "entry_fee": 5_000},
    "真珠场": {"assets": 5_000_000, "entry_fee": 20_000},
}

# 场地条件 → 价值翻倍的品质
VALUE_BUFFS = {"加倍！": "紫色", "加倍！！！": "金色"}


class MatchContext:
    def __init__(self, venue: str = "真珠场", conditions: tuple[str, ...] = ()):
        self.venue = venue
        self.conditions = tuple(conditions)

    def item_value(self, item: Item) -> int:
        v = item.value
        for cond, q in VALUE_BUFFS.items():
            if cond in self.conditions and item.quality == q:
                v *= 2
        return v
