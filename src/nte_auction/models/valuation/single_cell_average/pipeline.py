"""单格均价模型的分步分析管线（不依赖具体模型类/配置）。"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.catalog import (
    UNKNOWN_ITEM_ID,
    CatalogItem,
    CatalogView,
)
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    FieldBuff,
)

from .infos import NormalizedInfos, normalize_infos
from .normal import NormalAggregateResult, aggregate_normal_grid
from .parameters import SingleCellAverageParameters
from .special import (
    InferenceDetectionResult,
    SpecialStrippingResult,
    detect_inferred_specials,
    resolve_catalog_item,
    strip_specials,
)
from .statistics import (
    ObservedQualityStatistics,
    PriorStatistics,
    build_prior_statistics,
    effective_item_value,
)
from .steps import (
    DEstimateResult,
    F1Result,
    F2Result,
    apply_f2_corrections,
    build_observed_quality_statistics,
    compute_f1,
    estimate_total_cells,
)
from .weights import WeightTable


@dataclass(frozen=True, slots=True)
class SingleCellAverageAnalysis:
    """单格均价模型从输入到 F2 的全部中间结果。"""

    normalized_infos: NormalizedInfos
    special_stripping: SpecialStrippingResult
    inference: InferenceDetectionResult
    normal_aggregate: NormalAggregateResult
    observed_stats: ObservedQualityStatistics
    prior_stats: PriorStatistics
    d_estimate: DEstimateResult
    f1: F1Result
    f2: F2Result
    known_value: int
    notes: tuple[str, ...]
    contradictory: bool


def analyze(
    model_input: EstimationModelInput,
    catalog: CatalogView,
    weights: WeightTable,
    parameters: SingleCellAverageParameters,
) -> SingleCellAverageAnalysis:
    """按固定步骤执行：整理情报 → 特殊剥离 → 普通加权 → D → F1 → F2。"""
    gold_doubled: bool = model_input.buff is FieldBuff.GOLD_DOUBLE

    # 步骤 1：输入与情报整理
    normalized_infos: NormalizedInfos = normalize_infos(model_input.infos)
    prior_stats: PriorStatistics = build_prior_statistics(
        catalog, weights, gold_doubled
    )

    # 步骤 2：特殊剥离（必须在普通候选加权/filter_collection 之前）
    special_stripping: SpecialStrippingResult = strip_specials(
        model_input.grid,
        catalog,
        normalized_infos,
        parameters,
        gold_doubled,
    )
    inference: InferenceDetectionResult = detect_inferred_specials(
        model_input.grid,
        catalog,
        normalized_infos,
        parameters,
        gold_doubled,
    )

    # 步骤 3：普通 GridItem 候选加权
    normal_aggregate: NormalAggregateResult = aggregate_normal_grid(
        special_stripping.normal_grid,
        catalog,
        weights,
        gold_doubled,
    )
    observed_stats: ObservedQualityStatistics = build_observed_quality_statistics(
        normal_aggregate,
        special_stripping,
        inference,
        prior_stats,
    )

    # 步骤 4：总格数 D 与 C_N
    d_estimate: DEstimateResult = estimate_total_cells(
        model_input,
        normalized_infos,
        normal_aggregate.b_n,
        special_stripping.special_cells,
        inference.cells,
        parameters,
        prior_stats,
    )

    # 步骤 5：F1
    f1: F1Result = compute_f1(
        normal_aggregate.a_n,
        normal_aggregate.b_n,
        d_estimate.total_cells,
        special_stripping.special_value,
        special_stripping.special_cells,
        inference.value,
        inference.cells,
        prior_stats,
    )

    # 步骤 6：F2 情报/约束修正
    f2: F2Result = apply_f2_corrections(
        f1,
        normalized_infos,
        observed_stats,
        prior_stats,
        model_input.system_estimate,
    )

    known_value: int = 0
    for grid_item in model_input.grid:
        if grid_item.item_id == UNKNOWN_ITEM_ID:
            continue
        resolved: CatalogItem | None = resolve_catalog_item(catalog, grid_item.item_id)
        if resolved is not None:
            known_value += effective_item_value(resolved, gold_doubled)

    notes_list: list[str] = []
    notes_list.extend(normalized_infos.notes)
    notes_list.extend(special_stripping.notes)
    notes_list.extend(inference.notes)
    notes_list.extend(normal_aggregate.notes)
    notes_list.extend(d_estimate.notes)
    notes_list.extend(f2.notes)

    contradictory: bool = (
        normalized_infos.contradictory
        or special_stripping.contradictory
        or normal_aggregate.candidate_missing > 0
        or d_estimate.contradictory
        or f2.contradictory
    )

    return SingleCellAverageAnalysis(
        normalized_infos=normalized_infos,
        special_stripping=special_stripping,
        inference=inference,
        normal_aggregate=normal_aggregate,
        observed_stats=observed_stats,
        prior_stats=prior_stats,
        d_estimate=d_estimate,
        f1=f1,
        f2=f2,
        known_value=known_value,
        notes=tuple(notes_list),
        contradictory=contradictory,
    )
