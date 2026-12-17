"""单格均价模型的先验统计与观测统计类型。"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.catalog import CatalogItem, CatalogView, Quality
from nte_auction.models.geometry import GridPos
from nte_auction.models.valuation.contracts import GridItem

from .weights import WeightTable

KNOWN_QUALITIES: tuple[Quality, ...] = (
    Quality.WHITE,
    Quality.GREEN,
    Quality.BLUE,
    Quality.PURPLE,
    Quality.GOLD,
    Quality.RED,
)


def effective_item_value(item: CatalogItem, gold_doubled: bool) -> int:
    """图鉴价值按场地 Buff 结算：仅 GOLD_DOUBLE 时金色 ×2。"""
    if gold_doubled and item.quality is Quality.GOLD:
        return item.value * 2
    return item.value


@dataclass(frozen=True, slots=True)
class PriorStatistics:
    """由图鉴 + 权重表派生的静态先验统计（按当前 buff 口径）。"""

    avg_value_per_cell: float
    avg_cells_per_item: float
    quality_value_per_cell: dict[Quality, float]
    quality_avg_cells_per_item: dict[Quality, float]
    quality_weight_mass: dict[Quality, float]
    quality_cells_share: dict[Quality, float]
    quality_cells_by_size_share: dict[Quality, dict[int, float]]
    size_quality_mass_share: dict[int, dict[Quality, float]]

    def quality_cells_for_size_share(self, quality: Quality, cells: int) -> float:
        return self.quality_cells_by_size_share.get(quality, {}).get(cells, 0.0)

    def size_quality_share(self, cells: int, quality: Quality) -> float:
        return self.size_quality_mass_share.get(cells, {}).get(quality, 0.0)


@dataclass(frozen=True, slots=True)
class ObservedQualityStatistics:
    """已观测/已剥离部分按品质分摊的统计。"""

    all_value: dict[Quality, float]
    all_cells: dict[Quality, float]
    all_count: dict[Quality, float]
    normal_value: dict[Quality, float]
    normal_cells: dict[Quality, float]
    normal_count: dict[Quality, float]


def build_prior_statistics(
    catalog: CatalogView, weights: WeightTable, gold_doubled: bool
) -> PriorStatistics:
    """遍历六种已知品质的图鉴对象，计算以权重加权的先验统计。"""
    items_by_quality: dict[Quality, list[CatalogItem]] = {}
    for quality in KNOWN_QUALITIES:
        probe: GridItem = GridItem(quality=quality, display=GridPos(0, 0))
        items_by_quality[quality] = catalog.filter_collection(probe)

    total_weight: float = 0.0
    total_value: float = 0.0
    total_cells: float = 0.0
    quality_weight_mass: dict[Quality, float] = {}
    quality_value_sum: dict[Quality, float] = {}
    quality_cells_sum: dict[Quality, float] = {}
    quality_cells_by_size: dict[Quality, dict[int, float]] = {}
    size_weight_mass: dict[int, float] = {}
    size_quality_mass: dict[int, dict[Quality, float]] = {}

    for quality in KNOWN_QUALITIES:
        weight_sum: float = 0.0
        value_sum: float = 0.0
        cells_sum: float = 0.0
        cells_by_size: dict[int, float] = {}
        for item in items_by_quality[quality]:
            weight: float = weights.get(item.item_id)
            value: float = float(effective_item_value(item, gold_doubled))
            cells: float = float(item.cells)
            weight_sum += weight
            value_sum += weight * value
            cells_sum += weight * cells
            cells_by_size[item.cells] = cells_by_size.get(item.cells, 0.0) + weight * cells
            size_weight_mass[item.cells] = size_weight_mass.get(item.cells, 0.0) + weight
            quality_mass: dict[Quality, float] = size_quality_mass.setdefault(item.cells, {})
            quality_mass[quality] = quality_mass.get(quality, 0.0) + weight
        quality_weight_mass[quality] = weight_sum
        quality_value_sum[quality] = value_sum
        quality_cells_sum[quality] = cells_sum
        quality_cells_by_size[quality] = cells_by_size
        total_weight += weight_sum
        total_value += value_sum
        total_cells += cells_sum

    quality_value_per_cell: dict[Quality, float] = {}
    quality_avg_cells_per_item: dict[Quality, float] = {}
    quality_cells_share: dict[Quality, float] = {}
    quality_cells_by_size_share: dict[Quality, dict[int, float]] = {}
    for quality in KNOWN_QUALITIES:
        cells_q: float = quality_cells_sum[quality]
        weight_q: float = quality_weight_mass[quality]
        quality_value_per_cell[quality] = (
            quality_value_sum[quality] / cells_q if cells_q > 0.0 else 0.0
        )
        quality_avg_cells_per_item[quality] = (
            cells_q / weight_q if weight_q > 0.0 else 0.0
        )
        quality_cells_share[quality] = cells_q / total_cells if total_cells > 0.0 else 0.0
        raw_size: dict[int, float] = quality_cells_by_size[quality]
        quality_cells_by_size_share[quality] = {
            cells_n: (value_n / cells_q if cells_q > 0.0 else 0.0)
            for cells_n, value_n in raw_size.items()
        }

    size_quality_mass_share: dict[int, dict[Quality, float]] = {}
    for cells_n, total_mass in size_weight_mass.items():
        if total_mass <= 0.0:
            continue
        raw_mass: dict[Quality, float] = size_quality_mass[cells_n]
        size_quality_mass_share[cells_n] = {
            quality: mass / total_mass for quality, mass in raw_mass.items()
        }

    return PriorStatistics(
        avg_value_per_cell=total_value / total_cells if total_cells > 0.0 else 0.0,
        avg_cells_per_item=total_cells / total_weight if total_weight > 0.0 else 0.0,
        quality_value_per_cell=quality_value_per_cell,
        quality_avg_cells_per_item=quality_avg_cells_per_item,
        quality_weight_mass=quality_weight_mass,
        quality_cells_share=quality_cells_share,
        quality_cells_by_size_share=quality_cells_by_size_share,
        size_quality_mass_share=size_quality_mass_share,
    )
