"""特殊物品剥离与情报推断特殊藏品（均在普通候选加权之前完成）。"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.catalog import (
    UNKNOWN_ITEM_ID,
    CatalogItem,
    CatalogView,
    Quality,
)
from nte_auction.models.geometry import GridPos
from nte_auction.models.valuation.contracts import GridItem

from .infos import NormalizedInfos
from .parameters import SingleCellAverageParameters
from .statistics import effective_item_value


@dataclass(frozen=True, slots=True)
class SpecialItemResult:
    """按已知身份/高价值阈值直接剥离出的特殊藏品。"""

    grid_item: GridItem
    catalog_item: CatalogItem
    value: int
    cells: int
    reason: str


@dataclass(frozen=True, slots=True)
class SpecialGroupItemResult:
    """特殊情报轮廓组中的单个观测。"""

    grid_item: GridItem
    value: int
    cells: int
    quality: Quality


@dataclass(frozen=True, slots=True)
class SpecialGroupResult:
    """被 CellsAvg(n) 情报命中的 n 格轮廓组。"""

    cells_per_item: int
    avg_value: int
    items: tuple[SpecialGroupItemResult, ...]
    value: int
    cells: int
    known_id_count: int


@dataclass(frozen=True, slots=True)
class SpecialStrippingResult:
    """步骤 2：特殊剥离结果与剩余普通 GridItem。"""

    special_items: tuple[SpecialItemResult, ...]
    special_groups: tuple[SpecialGroupResult, ...]
    normal_grid: tuple[GridItem, ...]
    special_value: int
    special_cells: int
    contradictory: bool
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InferredSpecialResult:
    """由情报推断存在、但尚未被直接观测到的特殊藏品。"""

    catalog_item: CatalogItem
    value: int
    cells: int
    reason: str


@dataclass(frozen=True, slots=True)
class InferenceDetectionResult:
    inferred_specials: tuple[InferredSpecialResult, ...]
    value: int
    cells: int
    notes: tuple[str, ...]


def resolve_catalog_item(catalog: CatalogView, item_id: int) -> CatalogItem | None:
    """通过统一图鉴接口按 item_id 定位对象池条目（身份解析用）。"""
    if item_id == UNKNOWN_ITEM_ID:
        return None
    probe: GridItem = GridItem(item_id=item_id, display=GridPos(0, 0))
    candidates: list[CatalogItem] = catalog.filter_collection(probe)
    if not candidates:
        return None
    return candidates[0]


def strip_specials(
    grid: list[GridItem],
    catalog: CatalogView,
    normalized_infos: NormalizedInfos,
    parameters: SingleCellAverageParameters,
    gold_doubled: bool,
) -> SpecialStrippingResult:
    """步骤 2：在普通候选加权之前剥离特殊藏品/轮廓组。"""
    special_items: list[SpecialItemResult] = []
    groups_map: dict[int, list[SpecialGroupItemResult]] = {}
    normal_grid: list[GridItem] = []
    notes: list[str] = []
    contradictory: bool = False

    for grid_item in grid:
        resolved: CatalogItem | None = None
        if grid_item.item_id != UNKNOWN_ITEM_ID:
            candidates: list[CatalogItem] = catalog.filter_collection(grid_item)
            if not candidates:
                contradictory = True
                notes.append(f"图鉴中找不到 item_id={grid_item.item_id}，该观测按普通项保留但不会计入")
            else:
                resolved = candidates[0]

        if resolved is not None:
            effective_value: int = effective_item_value(resolved, gold_doubled)
            catalog_cells: int = resolved.shape.cells
            if grid_item.shape is not None and grid_item.shape.cells != catalog_cells:
                contradictory = True
                notes.append(
                    f"item_id={resolved.item_id} 的观测轮廓 {grid_item.shape.cells} 格"
                    f"与图鉴 {catalog_cells} 格不一致，按图鉴处理"
                )
            reason: str = _special_item_reason(
                grid_item, effective_value, catalog_cells, parameters
            )
            if reason:
                special_items.append(
                    SpecialItemResult(
                        grid_item=grid_item,
                        catalog_item=resolved,
                        value=effective_value,
                        cells=catalog_cells,
                        reason=reason,
                    )
                )
                continue

        cells_for_group: int = 0
        has_group_shape: bool = False
        if grid_item.shape is not None:
            cells_for_group = grid_item.shape.cells
            has_group_shape = True
        elif resolved is not None:
            cells_for_group = resolved.shape.cells
            has_group_shape = True

        if has_group_shape and cells_for_group in normalized_infos.cells_avg:
            avg_value: int = normalized_infos.cells_avg[cells_for_group]
            if resolved is not None:
                group_item_value: int = effective_item_value(resolved, gold_doubled)
                group_item_quality: Quality = resolved.quality
            else:
                group_item_value = avg_value
                group_item_quality = grid_item.quality
            group_entry: SpecialGroupItemResult = SpecialGroupItemResult(
                grid_item=grid_item,
                value=group_item_value,
                cells=cells_for_group,
                quality=group_item_quality,
            )
            groups_map.setdefault(cells_for_group, []).append(group_entry)
            continue

        normal_grid.append(grid_item)

    special_groups: list[SpecialGroupResult] = []
    for cells_per_item, avg_value in normalized_infos.cells_avg.items():
        group_entries: list[SpecialGroupItemResult] = groups_map.get(cells_per_item, [])
        if not group_entries:
            continue
        group_value: int = 0
        known_id_count: int = 0
        for entry in group_entries:
            group_value += entry.value
            if entry.grid_item.item_id != UNKNOWN_ITEM_ID:
                known_id_count += 1
        special_groups.append(
            SpecialGroupResult(
                cells_per_item=cells_per_item,
                avg_value=avg_value,
                items=tuple(group_entries),
                value=group_value,
                cells=cells_per_item * len(group_entries),
                known_id_count=known_id_count,
            )
        )

    special_value: int = 0
    special_cells: int = 0
    for item_result in special_items:
        special_value += item_result.value
        special_cells += item_result.cells
    for group in special_groups:
        special_value += group.value
        special_cells += group.cells

    return SpecialStrippingResult(
        special_items=tuple(special_items),
        special_groups=tuple(special_groups),
        normal_grid=tuple(normal_grid),
        special_value=special_value,
        special_cells=special_cells,
        contradictory=contradictory,
        notes=tuple(notes),
    )


def detect_inferred_specials(
    grid: list[GridItem],
    catalog: CatalogView,
    normalized_infos: NormalizedInfos,
    parameters: SingleCellAverageParameters,
    gold_doubled: bool,
) -> InferenceDetectionResult:
    """步骤 2/4 辅助：由 CellsAvg 情报推断至少存在的特殊藏品并预留格数。"""
    observed_ids: set[int] = {
        grid_item.item_id
        for grid_item in grid
        if grid_item.item_id != UNKNOWN_ITEM_ID
    }
    inferred: list[InferredSpecialResult] = []
    notes: list[str] = []
    inferred_ids: set[int] = set()

    for rule in parameters.inference_rules:
        if rule.cells not in normalized_infos.cells_avg:
            continue
        avg_value: int = normalized_infos.cells_avg[rule.cells]
        if avg_value <= rule.avg_threshold:
            continue
        if rule.inferred_item_id in observed_ids:
            notes.append(
                f"{rule.description}：item_id={rule.inferred_item_id} 已被直接观测，不重复计入"
            )
            continue
        if rule.inferred_item_id in inferred_ids:
            continue
        catalog_item: CatalogItem | None = resolve_catalog_item(catalog, rule.inferred_item_id)
        if catalog_item is None:
            notes.append(
                f"{rule.description}：图鉴中找不到 item_id={rule.inferred_item_id}，跳过推断"
            )
            continue
        inferred_ids.add(rule.inferred_item_id)
        inferred.append(
            InferredSpecialResult(
                catalog_item=catalog_item,
                value=effective_item_value(catalog_item, gold_doubled),
                cells=catalog_item.shape.cells,
                reason=rule.description,
            )
        )
        notes.append(f"{rule.description}：推断 item_id={rule.inferred_item_id}，预留 {catalog_item.shape.cells} 格")

    inferred_value: int = 0
    inferred_cells: int = 0
    for inferred_item in inferred:
        inferred_value += inferred_item.value
        inferred_cells += inferred_item.cells
    return InferenceDetectionResult(
        inferred_specials=tuple(inferred),
        value=inferred_value,
        cells=inferred_cells,
        notes=tuple(notes),
    )


def _special_item_reason(
    grid_item: GridItem,
    effective_value: int,
    cells: int,
    parameters: SingleCellAverageParameters,
) -> str:
    if grid_item.item_id in parameters.explicit_special_item_ids:
        return f"显式特殊身份 item_id={grid_item.item_id}"
    if effective_value > parameters.special_value_threshold:
        return f"价值 {effective_value} > {parameters.special_value_threshold}"
    if effective_value > parameters.special_per_cell_threshold * cells:
        return (
            f"单格价值 {effective_value}/{cells} > "
            f"{parameters.special_per_cell_threshold}"
        )
    return ""
