"""输入情报整理：把多态 ``InfoObservation`` 归并为可计算的结构。"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.catalog import Quality
from nte_auction.models.valuation.contracts import (
    CellsAvg,
    InfoObservation,
    TierAvg,
    TierCells,
    TierCount,
    TierSetCount,
    TierSum,
    TotalCells,
    TotalCount,
)


@dataclass(frozen=True, slots=True)
class NormalizedInfos:
    """按类型/键整理后的情报集合（重复冲突取首次值并记录备注）。"""

    total_count: TotalCount | None
    total_cells: TotalCells | None
    tier_count: dict[Quality, int]
    tier_cells: dict[Quality, int]
    tier_sum: dict[Quality, int]
    tier_avg: dict[Quality, int]
    tier_set_count: tuple[TierSetCount, ...]
    cells_avg: dict[int, int]
    contradictory: bool
    notes: tuple[str, ...]

    def has_quality_count(self, quality: Quality) -> bool:
        return quality in self.tier_count or any(
            quality in info.qualities for info in self.tier_set_count
        )

    def has_quality_cells(self, quality: Quality) -> bool:
        return quality in self.tier_cells

    def has_quality_value(self, quality: Quality) -> bool:
        return quality in self.tier_sum or quality in self.tier_avg


def normalize_infos(infos: list[InfoObservation]) -> NormalizedInfos:
    notes: list[str] = []
    contradictory: bool = False

    total_count: TotalCount | None = None
    total_cells: TotalCells | None = None
    tier_count: dict[Quality, int] = {}
    tier_cells: dict[Quality, int] = {}
    tier_sum: dict[Quality, int] = {}
    tier_avg: dict[Quality, int] = {}
    tier_set_map: dict[frozenset[Quality], TierSetCount] = {}
    cells_avg: dict[int, int] = {}

    for info in infos:
        if isinstance(info, TotalCount):
            if total_count is None:
                total_count = info
            elif total_count.n != info.n:
                contradictory = True
                notes.append(f"TotalCount 冲突：{total_count.n} vs {info.n}，使用首次值")
        elif isinstance(info, TotalCells):
            if total_cells is None:
                total_cells = info
            elif total_cells.n != info.n:
                contradictory = True
                notes.append(f"TotalCells 冲突：{total_cells.n} vs {info.n}，使用首次值")
        elif isinstance(info, TierCount):
            if info.quality not in tier_count:
                tier_count[info.quality] = info.n
            elif tier_count[info.quality] != info.n:
                contradictory = True
                notes.append(
                    f"TierCount({info.quality.value}) 冲突：{tier_count[info.quality]} vs {info.n}，使用首次值"
                )
        elif isinstance(info, TierCells):
            if info.quality not in tier_cells:
                tier_cells[info.quality] = info.n
            elif tier_cells[info.quality] != info.n:
                contradictory = True
                notes.append(
                    f"TierCells({info.quality.value}) 冲突：{tier_cells[info.quality]} vs {info.n}，使用首次值"
                )
        elif isinstance(info, TierSum):
            if info.quality not in tier_sum:
                tier_sum[info.quality] = info.value
            elif tier_sum[info.quality] != info.value:
                contradictory = True
                notes.append(
                    f"TierSum({info.quality.value}) 冲突：{tier_sum[info.quality]} vs {info.value}，使用首次值"
                )
        elif isinstance(info, TierAvg):
            if info.quality not in tier_avg:
                tier_avg[info.quality] = info.value
            elif tier_avg[info.quality] != info.value:
                contradictory = True
                notes.append(
                    f"TierAvg({info.quality.value}) 冲突：{tier_avg[info.quality]} vs {info.value}，使用首次值"
                )
        elif isinstance(info, CellsAvg):
            if info.cells not in cells_avg:
                cells_avg[info.cells] = info.value
            elif cells_avg[info.cells] != info.value:
                contradictory = True
                notes.append(
                    f"CellsAvg({info.cells}) 冲突：{cells_avg[info.cells]} vs {info.value}，使用首次值"
                )
        elif isinstance(info, TierSetCount):
            key: frozenset[Quality] = frozenset(info.qualities)
            if key not in tier_set_map:
                tier_set_map[key] = info
            elif tier_set_map[key].n != info.n:
                contradictory = True
                notes.append(
                    f"TierSetCount({','.join(q.value for q in info.qualities)}) 冲突："
                    f"{tier_set_map[key].n} vs {info.n}，使用首次值"
                )
        else:
            notes.append(f"未识别的 InfoObservation 类型：{type(info).__name__}，已忽略")

    return NormalizedInfos(
        total_count=total_count,
        total_cells=total_cells,
        tier_count=tier_count,
        tier_cells=tier_cells,
        tier_sum=tier_sum,
        tier_avg=tier_avg,
        tier_set_count=tuple(tier_set_map.values()),
        cells_avg=cells_avg,
        contradictory=contradictory,
        notes=tuple(notes),
    )
