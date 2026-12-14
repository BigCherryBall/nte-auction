"""刷新（生成）模型：先定总件数 N，再逐件独立抽取（有放回，可重复）。

这是"先验"的唯一来源。参数（N 的分布、每件藏品的权重）官方未给出，
按玩家统计粗校准（见下方常量注释）；拿到结算截图后用观测频率正式拟合（M6）。

条件采样说明：
- 件数类约束（单档/组合）→ 按档质量做多项式拆分（sample_ordered）；
- 总格数约束 → DP 精确条件采样（sample_with_total_cells，避免硬筛灭绝）。
"""

from __future__ import annotations

import random
from typing import Mapping

from . import config
from .catalog import Item

# 品质档的总体权重。粗校准自玩家统计：中位仓 ≈108w、均值 ≈130w、
# 大红局 ≈1/148（配合 VALUE_SKEW 与 JACKPOT_PENALTY 三个参数一起命中）。
# TODO(M6): 拿到结算截图后用观测频率正式拟合。
GUESS_TIER_WEIGHTS = {
    "白色": 1.0, "绿色": 1.0, "蓝色": 1.0,
    "紫色": 1.0, "金色": 0.6, "红色": 0.85,
}

# 大红（≥500w 藏品）的相对权重惩罚：把"含大红局"频率压到 ≈1/150 量级。
JACKPOT_THRESHOLD = 5_000_000
JACKPOT_PENALTY = 0.011

# 档内价值偏斜：件权重 ×= (PAD/(value+PAD))^BETA —— "低价件更常见"。
# 存在的意义：不加偏斜时，1×1 的贵价红（永恒之心等）没被惩罚，会让模型认为
# "格数少的仓库反而更富"——与实战口径（小仓/蓝仓=烂仓）方向相反（见
# examples/combine_info.py 的诊断）。BETA=0 即关闭。数值随网格校准迭代。
VALUE_SKEW_PAD = 40_000
VALUE_SKEW_BETA = 0.0

# 每局总件数范围
DEFAULT_N_RANGE = (24, 40)


def _value_modifier(item: Item) -> float:
    """件权重的价值修正（价值偏斜 × 大红惩罚）；模块级函数，便于校准脚本整体替换常量。"""
    m = 1.0
    if VALUE_SKEW_BETA:
        m = (VALUE_SKEW_PAD / (item.value + VALUE_SKEW_PAD)) ** VALUE_SKEW_BETA
    if item.value >= JACKPOT_THRESHOLD:
        m *= JACKPOT_PENALTY
    return m


class SpawnModel:
    def __init__(
        self,
        catalog: Catalog,
        n_range: tuple[int, int] = DEFAULT_N_RANGE,
        tier_weights: Mapping[str, float] | None = None,
    ):
        self.catalog = catalog
        self.n_range = n_range
        self.tier_weights = dict(tier_weights or GUESS_TIER_WEIGHTS)
        # 每件权重 = 档权重 / 档内件数 × 价值修正；档质量（tier mass）用于条件拆档
        self._pool: dict[str, list[Item]] = {}
        self._pool_weights: dict[str, list[float]] = {}
        self._tier_mass: dict[str, float] = {}
        for q in config.QUALITIES:
            items = catalog.placeable(q)
            base = self.tier_weights.get(q, 1.0) / max(len(items), 1)
            weights = [base * _value_modifier(it) for it in items]
            self._pool[q] = items
            self._pool_weights[q] = weights
            self._tier_mass[q] = sum(weights)
        self._cells_dp_cache: dict[tuple[int, int], tuple] = {}
        self._cells2_dp_cache: dict[tuple, tuple] = {}

    def item_weight(self, item: Item) -> float:
        """单件藏品的先验权重（含价值修正）。

        条件生成里"轮廓已知、身份未知"时必须按此采样——若按形状候选均匀抽，
        会把被压低权重的大红（如金锦鲤）当成 1/3 概率抽进来，后验直接翻十几倍。
        """
        n = len(self._pool.get(item.quality, []))
        base = self.tier_weights.get(item.quality, 1.0) / max(n, 1)
        return base * _value_modifier(item)

    def _cells_dp(self, target_cells: int, k_max: int) -> tuple:
        """构建（并缓存）格数和条件的 DP 表。

        ways[k][s] = 抽 k 件、格数和 s 的加权路数；同一个 (目标格数, 件数上限)
        只算一次——粒子重建时几千个粒子共享同一张表。
        """
        key = (target_cells, k_max)
        cached = self._cells_dp_cache.get(key)
        if cached is not None:
            return cached
        items_by_cells: dict[int, list[Item]] = {}
        weights_by_cells: dict[int, list[float]] = {}
        mass: dict[int, float] = {}
        for q in config.QUALITIES:
            for it, w in zip(self._pool[q], self._pool_weights[q]):
                items_by_cells.setdefault(it.cells, []).append(it)
                weights_by_cells.setdefault(it.cells, []).append(w)
                mass[it.cells] = mass.get(it.cells, 0.0) + w
        cell_values = sorted(mass)
        ways: list[dict[int, float]] = [dict() for _ in range(k_max + 1)]
        ways[0][0] = 1.0
        for k in range(1, k_max + 1):
            prev, cur = ways[k - 1], ways[k]
            for s, v in prev.items():
                for c in cell_values:
                    ns = s + c
                    if ns <= target_cells:
                        cur[ns] = cur.get(ns, 0.0) + v * mass[c]
        tables = (cell_values, mass, items_by_cells, weights_by_cells, ways)
        self._cells_dp_cache[key] = tables
        return tables

    def sample_with_total_cells(self, rng: random.Random, target_cells: int,
                                n: int | None = None) -> list[Item]:
        """精确条件采样：总格数 = target_cells 的多重集合（对 iid 逐件抽取模型精确）。

        用途：拍卖师公布「本局藏品总占格数」时直接按该约束生成粒子——若靠事后
        硬筛，单条精确等式的命中率约 1/(√2π·σ)（≈1~3%），粒子会瞬间灭绝。
        方法：DP 求 ways[k][s]（k 件、格数和 s 的加权路数，见 _cells_dp），
        再逐件按 ∝ 件权重 × ways[剩余] 采样。
        """
        k_max = n if n is not None else self.n_range[1]
        cell_values, mass, items_by_cells, weights_by_cells, ways = self._cells_dp(
            target_cells, k_max)

        if n is not None:
            k = n
            if ways[k].get(target_cells, 0.0) <= 0:
                raise ValueError(f"件数 {k} 凑不出总格数 {target_cells}")
        else:
            lo, hi = self.n_range
            feasible = [kk for kk in range(lo, hi + 1) if ways[kk].get(target_cells, 0.0) > 0]
            if not feasible:
                raise ValueError(f"没有可行的件数组合能凑出总格数 {target_cells}")
            k = rng.choices(feasible, weights=[ways[kk][target_cells] for kk in feasible], k=1)[0]

        drawn: list[Item] = []
        s = target_cells
        for kk in range(k, 0, -1):
            choices, wts = [], []
            for c in cell_values:
                if c > s:
                    continue
                w = mass[c] * ways[kk - 1].get(s - c, 0.0)
                if w > 0:
                    choices.append(c)
                    wts.append(w)
            c = rng.choices(choices, weights=wts, k=1)[0]
            drawn.append(rng.choices(items_by_cells[c], weights=weights_by_cells[c], k=1)[0])
            s -= c
        rng.shuffle(drawn)
        return drawn

    def sample_with_total_and_tier_cells(self, rng: random.Random, target_total: int,
                                         quality: str, target_tier: int,
                                         n: int | None = None) -> list[Item]:
        """二维精确条件采样：总格数 = target_total 且 quality 品质的格数和 = target_tier。

        用于"总格数 + 金品/蓝品占格"的联合约束（如"总格数 91、蓝色占 57"）——
        这正是"烂仓识别"类推理的核心证据。DP 状态 (s, b)：s=总格数、b=目标品质
        格数；逐件按 ∝ 件权重 × ways[剩余] 采样。表按约束缓存（见 _cells2_dp_cache）。
        """
        key = (target_total, quality, target_tier,
               n if n is not None else self.n_range[1])
        tables = self._cells2_dp_cache.get(key)
        if tables is None:
            k_max = n if n is not None else self.n_range[1]
            # 类别 = (格数, 是否目标品质) -> [items, weights, mass]
            cats: dict[tuple[int, bool], list] = {}
            for q in config.QUALITIES:
                for it, w in zip(self._pool[q], self._pool_weights[q]):
                    cat = cats.setdefault((it.cells, q == quality), [[], [], 0.0])
                    cat[0].append(it)
                    cat[1].append(w)
                    cat[2] += w
            ways: list[dict[tuple[int, int], float]] = [dict() for _ in range(k_max + 1)]
            ways[0][(0, 0)] = 1.0
            for k in range(1, k_max + 1):
                prev, cur = ways[k - 1], ways[k]
                for (s, b), v in prev.items():
                    for (c, is_t), (_items, _w, mass) in cats.items():
                        ns, nb = s + c, b + (c if is_t else 0)
                        if ns <= target_total and nb <= target_tier:
                            cur[(ns, nb)] = cur.get((ns, nb), 0.0) + v * mass
            tables = (cats, ways)
            self._cells2_dp_cache[key] = tables
        cats, ways = tables

        if n is not None:
            k = n
            if ways[k].get((target_total, target_tier), 0.0) <= 0:
                raise ValueError("件数凑不出该格数组合")
        else:
            lo, hi = self.n_range
            feasible = [kk for kk in range(lo, hi + 1)
                        if ways[kk].get((target_total, target_tier), 0.0) > 0]
            if not feasible:
                raise ValueError("没有可行的件数组合能凑出该格数组合")
            k = rng.choices(feasible,
                            weights=[ways[kk][(target_total, target_tier)] for kk in feasible],
                            k=1)[0]

        drawn: list[Item] = []
        s, b = target_total, target_tier
        for kk in range(k, 0, -1):
            choices, wts = [], []
            for (c, is_t), (_items, _w, mass) in cats.items():
                nb = b - (c if is_t else 0)
                if c > s or nb < 0:
                    continue
                w = mass * ways[kk - 1].get((s - c, nb), 0.0)
                if w > 0:
                    choices.append((c, is_t))
                    wts.append(w)
            c, is_t = rng.choices(choices, weights=wts, k=1)[0]
            _items, wts_i, _m = cats[(c, is_t)]
            drawn.append(rng.choices(_items, weights=wts_i, k=1)[0])
            s -= c
            if is_t:
                b -= c
        rng.shuffle(drawn)
        return drawn

    def sample_ordered(
        self,
        rng: random.Random,
        n: int | None = None,
        tier_counts: Mapping[str, int] | None = None,
        group_counts: Mapping[tuple[str, ...], int] | None = None,
    ) -> list[Item]:
        """采样一个"刷新序列"（顺序随机，可含重复藏品）。

        tier_counts: 单个品质的精确件数（紫品计数 / 金品计数仪器）。
        group_counts: 一组品质的合计件数（达芙蒂尔：紫+金+红合计），
                      组内按档权重拆分；不同约束不允许在同一品质上重叠。
        """
        tier_counts = dict(tier_counts or {})
        group_counts = dict(group_counts or {})
        need = sum(tier_counts.values()) + sum(group_counts.values())
        for q, k in tier_counts.items():
            if k > 0 and not self._pool.get(q):
                raise ValueError(f"{q} 的落位池为空（形状未录入？）")

        if n is not None:
            if n < need:
                raise ValueError(f"N={n} 小于已知件数 {need}")
            total = n
        else:
            for _ in range(1000):
                total = rng.randint(*self.n_range)
                if total >= need:
                    break
            else:
                raise ValueError("n_range 与给定件数矛盾")

        # 组约束：把每组合计件数拆到组内各档（按档质量做多项式拆分）
        counts = dict(tier_counts)
        for group, k in group_counts.items():
            for q in group:
                if q in counts:
                    raise ValueError(f"约束重叠：{q}")
                if not self._pool.get(q):
                    raise ValueError(f"{q} 的落位池为空（形状未录入？）")
                counts.setdefault(q, 0)  # 组内档位固定，不再参与自由分配
            if k > 0:
                ws = [self._tier_mass.get(q, 0.0) for q in group]
                for _ in range(k):
                    q = rng.choices(list(group), weights=ws, k=1)[0]
                    counts[q] += 1

        # 未指定的档：按档质量做多项式分配剩余件数
        free = [q for q in config.QUALITIES if q not in counts and self._pool[q]]
        remaining = total - sum(counts.values())
        if remaining > 0:
            if not free:
                raise ValueError("没有可分配的品质档")
            probs = [self._tier_mass.get(q, 0.0) for q in free]
            for _ in range(remaining):
                q = rng.choices(free, weights=probs, k=1)[0]
                counts[q] = counts.get(q, 0) + 1

        # 各档内独立抽取（有放回），最后打乱顺序（刷新顺序随机）
        drawn: list[Item] = []
        for q, k in counts.items():
            if k <= 0:
                continue
            drawn.extend(rng.choices(self._pool[q], weights=self._pool_weights[q], k=k))
        rng.shuffle(drawn)
        return drawn
