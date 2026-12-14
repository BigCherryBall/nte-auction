"""游戏行为模拟：从真值仓库出发，生成"玩家会看到的观测"（开发与回测用）。

这些函数模拟的是"游戏会展示什么"；M2 的完整对局模拟器会在此之上
叠加四人出价、滚动信息释放等。
"""

from __future__ import annotations

import random

from .observations import (
    Observation,
    QualityCell,
    TierCount,
    TierSetCount,
    TotalCells,
    ValueSum,
)
from .warehouse import Warehouse

# 达芙蒂尔技能涉及的三个品质（注意：她给的是三者的"合计件数"）
TOP_QUALITIES = ("紫色", "金色", "红色")


def reveal_pgr_count(wh: Warehouse) -> Observation:
    """达芙蒂尔：开局展示 紫+金+红 的合计件数（不分档）。"""
    return TierSetCount(TOP_QUALITIES, sum(wh.count_of(q) for q in TOP_QUALITIES))


def reveal_tier_count(wh: Warehouse, quality: str) -> Observation:
    """单品质的精确件数（紫品计数 / 金品计数仪器）。"""
    return TierCount(quality, wh.count_of(quality))


def reveal_total_cells(wh: Warehouse) -> Observation:
    """拍卖师/仪器：本局总占格数。"""
    return TotalCells(wh.total_cells)


def reveal_gold_total(wh: Warehouse) -> Observation:
    """金色总额仪器。注意：精确数值校验需要 M1 的条件采样支撑。"""
    s = sum(p.item.value for p in wh.placed if p.item.quality == "金色")
    return ValueSum("金色", s)


def reveal_quality_cells(rng: random.Random, wh: Warehouse, k: int) -> list[Observation]:
    """品质揭示 ×k：随机抽 k 件（模拟轮廓未知），各在其占位区域内随机一格。

    TODO(M1): 若该藏品轮廓此前已知，游戏会整块着色——需要玩家视图层区分。
    """
    obs: list[Observation] = []
    for p in rng.sample(wh.placed, min(k, len(wh.placed))):
        y = rng.randrange(p.y, p.y + p.rows)
        x = rng.randrange(p.x, p.x + p.cols)
        obs.append(QualityCell(y, x, p.item.quality))
    return obs
