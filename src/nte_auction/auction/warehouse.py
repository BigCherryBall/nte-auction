"""仓库：一组已落位藏品（真值或假设），支持价值/计数/覆盖查询。

在粒子滤波里，一个 Warehouse 实例 = 一个"仓库假设"（一个粒子）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .catalog import Item
from .grid import Grid
from .match import MatchContext
from .spawn import SpawnModel


@dataclass(frozen=True)
class PlacedItem:
    item: Item
    y: int
    x: int

    @property
    def rows(self) -> int:
        return self.item.rows

    @property
    def cols(self) -> int:
        return self.item.cols

    def covers(self, y: int, x: int) -> bool:
        return self.y <= y < self.y + self.rows and self.x <= x < self.x + self.cols


@dataclass
class Warehouse:
    placed: list[PlacedItem] = field(default_factory=list)
    skipped: int = 0  # 放不下而未落位的件数（正常应为 0，用于诊断）

    @classmethod
    def generate(
        cls,
        spawn: SpawnModel,
        rng: random.Random,
        n: int | None = None,
        tier_counts: dict[str, int] | None = None,
        group_counts: dict[tuple[str, ...], int] | None = None,
        pins: list[tuple[int, int, int, int, str | None, str | None]] | None = None,
        includes: list[str] | None = None,
        total_cells: int | None = None,
        tier_cells: dict[str, int] | None = None,
    ) -> "Warehouse":
        """生成一个仓库假设（信念层的采样器）。

        pins: (rows, cols, y, x, quality, name) —— 结构约束：在该位置钉住一件
              形状匹配的藏品；给 name 则身份确定，否则身份按形状候选采样（先验加权）；
        includes: 必须包含的藏品名（无位置的身份揭示）；
        total_cells: 本局总占格数（精确条件采样，见 SpawnModel.sample_with_total_cells）；
        tier_cells: 某品质的总格数（金品/蓝品占格仪器）；需与 total_cells 一起使用
              （二维精确条件采样；先抽引脚/揭盲件的身份、再对剩余部分条件采样——
              组合近似，M1 会做完整的联合条件化）。
        其余藏品按先验抽取并从左上贪心落位。
        """
        pins = list(pins or [])
        includes = list(includes or [])
        by_name = {it.name: it for it in spawn.catalog.items}
        forced = [by_name[name] for name in includes if name in by_name]
        pin_items = []
        for (rows, cols, _y, _x, quality, name) in pins:
            if name is not None:
                it = by_name.get(name)
                if it is None or it.shape != (rows, cols):
                    return cls([], skipped=1)
                pin_items.append(it)
                continue
            cands = [it for it in spawn.catalog.placeable(quality) if it.shape == (rows, cols)]
            if not cands:
                return cls([], skipped=1)
            # 身份未知：按先验权重采样（大红权重被压低，不能按候选均匀抽）
            pin_items.append(rng.choices(
                cands, weights=[spawn.item_weight(it) for it in cands], k=1)[0])

        if total_cells is not None or tier_cells:
            if total_cells is None:
                raise ValueError("tier_cells 需要与 total_cells 一起使用（二维条件采样）")
            known = sum(it.cells for it in pin_items) + sum(it.cells for it in forced)
            remaining = total_cells - known
            if remaining < 0:
                return cls([], skipped=1)
            try:
                if tier_cells:
                    if len(tier_cells) != 1:
                        raise ValueError("tier_cells 暂只支持单品质")
                    q, tval = next(iter(tier_cells.items()))
                    known_q = sum(it.cells for it in pin_items + forced if it.quality == q)
                    rem_t = tval - known_q
                    if rem_t < 0 or rem_t > remaining:
                        return cls([], skipped=1)
                    items = spawn.sample_with_total_and_tier_cells(
                        rng, remaining, q, rem_t)
                else:
                    items = spawn.sample_with_total_cells(rng, remaining)
            except ValueError:
                return cls([], skipped=1)
        else:
            extra = len(pins) + len(includes)
            n_remaining = None if n is None else max(n - extra, 0)
            items = spawn.sample_ordered(rng, n=n_remaining, tier_counts=tier_counts,
                                         group_counts=group_counts)

        grid = Grid()
        placed: list[PlacedItem] = []
        skipped = 0
        for it, (_rows, _cols, y, x, _q, _n) in zip(pin_items, pins):
            if not grid.place_at(it.rows, it.cols, y, x):
                return cls([], skipped=1)  # 引脚互相冲突 → 无效样本
            placed.append(PlacedItem(it, y, x))
        for it in items + forced:
            pos = grid.place(*it.shape)
            if pos is None:
                skipped += 1
            else:
                placed.append(PlacedItem(it, pos[0], pos[1]))
        return cls(placed, skipped)

    # ---- 查询接口（供观测校验使用） ----

    def value(self, ctx: MatchContext | None = None) -> int:
        ctx = ctx or MatchContext()
        return sum(ctx.item_value(p.item) for p in self.placed)

    def count_of(self, quality: str) -> int:
        return sum(1 for p in self.placed if p.item.quality == quality)

    def count_with_cells(self, cells: int) -> int:
        return sum(1 for p in self.placed if p.item.cells == cells)

    @property
    def total_cells(self) -> int:
        return sum(p.item.cells for p in self.placed)

    def covering(self, y: int, x: int) -> list[PlacedItem]:
        return [p for p in self.placed if p.covers(y, x)]

    def names(self) -> set[str]:
        return {p.item.name for p in self.placed}
