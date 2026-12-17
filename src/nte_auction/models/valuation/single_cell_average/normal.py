"""普通 GridItem 的候选筛选与加权价值/格数计算（步骤 3）。"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.catalog import CatalogItem, CatalogView, Quality
from nte_auction.models.valuation.contracts import GridItem

from .statistics import KNOWN_QUALITIES, effective_item_value
from .weights import WeightTable


@dataclass(frozen=True, slots=True)
class QualityContribution:
    """单个普通观测的候选权重按品质分摊后的贡献。"""

    quality: Quality
    value: float
    cells: float
    probability: float


@dataclass(frozen=True, slots=True)
class NormalObservationResult:
    """一个普通 GridItem 的候选加权中间结果。"""

    grid_item: GridItem
    candidates: tuple[CatalogItem, ...]
    candidate_weights: tuple[float, ...]
    weight_sum: float
    value: float
    cells: float
    contributions: tuple[QualityContribution, ...]


@dataclass(frozen=True, slots=True)
class NormalAggregateResult:
    """步骤 3 汇总：A_N / B_N 与逐观测结果。"""

    observations: tuple[NormalObservationResult, ...]
    a_n: float
    b_n: float
    candidate_missing: int
    notes: tuple[str, ...]


def aggregate_normal_grid(
    normal_grid: tuple[GridItem, ...],
    catalog: CatalogView,
    weights: WeightTable,
    gold_doubled: bool,
) -> NormalAggregateResult:
    """对剥离后的普通 GridItem 调用 filter_collection 并加权汇总 V/S。"""
    observations: list[NormalObservationResult] = []
    notes: list[str] = []
    candidate_missing: int = 0
    a_n: float = 0.0
    b_n: float = 0.0

    for grid_item in normal_grid:
        candidates: list[CatalogItem] = catalog.filter_collection(grid_item)
        if not candidates:
            candidate_missing += 1
            notes.append(
                f"普通观测无候选：item_id={grid_item.item_id}, value={grid_item.value}, "
                f"quality={grid_item.quality.value}，已跳过"
            )
            continue

        candidate_weights_list: list[float] = []
        weight_sum: float = 0.0
        for candidate in candidates:
            weight: float = weights.get(candidate.item_id)
            candidate_weights_list.append(weight)
            weight_sum += weight

        value_total: float = 0.0
        cells_total: float = 0.0
        quality_value: dict[Quality, float] = {}
        quality_cells: dict[Quality, float] = {}
        quality_probability: dict[Quality, float] = {}
        for candidate, weight in zip(candidates, candidate_weights_list):
            effective_value: float = float(effective_item_value(candidate, gold_doubled))
            cells: float = float(candidate.cells)
            value_total += weight * effective_value
            cells_total += weight * cells
            quality: Quality = candidate.quality
            quality_value[quality] = quality_value.get(quality, 0.0) + weight * effective_value
            quality_cells[quality] = quality_cells.get(quality, 0.0) + weight * cells
            quality_probability[quality] = quality_probability.get(quality, 0.0) + weight

        value: float = value_total / weight_sum
        cells: float = cells_total / weight_sum
        contributions_list: list[QualityContribution] = []
        for quality in KNOWN_QUALITIES:
            if quality not in quality_value:
                continue
            contributions_list.append(
                QualityContribution(
                    quality=quality,
                    value=quality_value[quality] / weight_sum,
                    cells=quality_cells[quality] / weight_sum,
                    probability=quality_probability[quality] / weight_sum,
                )
            )

        observations.append(
            NormalObservationResult(
                grid_item=grid_item,
                candidates=tuple(candidates),
                candidate_weights=tuple(candidate_weights_list),
                weight_sum=weight_sum,
                value=value,
                cells=cells,
                contributions=tuple(contributions_list),
            )
        )
        a_n += value
        b_n += cells

    return NormalAggregateResult(
        observations=tuple(observations),
        a_n=a_n,
        b_n=b_n,
        candidate_missing=candidate_missing,
        notes=tuple(notes),
    )
