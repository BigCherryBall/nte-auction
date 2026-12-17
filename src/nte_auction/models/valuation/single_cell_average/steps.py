"""单格均价模型的分步纯计算：观测统计、总格数 D、F1、F2 修正。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from nte_auction.models.catalog import Quality
from nte_auction.models.geometry import GRID_COLS
from nte_auction.models.valuation.contracts import (
    UNKNOWN_SYSTEM_ESTIMATE,
    EstimationModelInput,
    TotalCells,
)

from .infos import NormalizedInfos
from .normal import NormalAggregateResult
from .parameters import MAX_D_CELLS, SingleCellAverageParameters
from .special import (
    InferenceDetectionResult,
    SpecialStrippingResult,
)
from .statistics import (
    KNOWN_QUALITIES,
    ObservedQualityStatistics,
    PriorStatistics,
)


def round_half_up(value: float) -> int:
    """非负数四舍五入到整数（避免银行家舍入带来的不可预期结果）。"""
    return int(math.floor(value + 0.5))


@dataclass(frozen=True, slots=True)
class DEstimateResult:
    """步骤 4：总格数 D 与下界信息。"""

    total_cells: int
    published: bool
    lower_bound: int
    observed_cells: float
    prior_total_cells: float
    round_weight: float
    from_total_count: bool
    contradictory: bool
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class F1Result:
    """步骤 5：F1 中间结果。"""

    a_n: float
    b_n: float
    d: int
    c_n: float
    hidden_density: float
    fallback_used: bool
    special_value: int
    inferred_value: int
    inferred_cells: int
    normal_extrapolated: float
    f1: float


@dataclass(frozen=True, slots=True)
class F2Result:
    """步骤 6：情报修正后的 F2 结果。"""

    value: float
    hidden_value_before_bound: float
    hidden_value_by_quality: dict[Quality, float]
    hidden_cells_by_quality: dict[Quality, float]
    corrections: tuple[str, ...]
    notes: tuple[str, ...]
    contradictory: bool
    system_bound_applied: bool


def build_observed_quality_statistics(
    normal_aggregate: NormalAggregateResult,
    special_stripping: SpecialStrippingResult,
    inference: InferenceDetectionResult,
    prior_stats: PriorStatistics,
) -> ObservedQualityStatistics:
    """汇总普通观测、特殊剥离和推断特殊藏品的品质级统计。"""
    all_value: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}
    all_cells: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}
    all_count: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}
    normal_value: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}
    normal_cells: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}
    normal_count: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}

    for observation in normal_aggregate.observations:
        for contribution in observation.contributions:
            quality: Quality = contribution.quality
            all_value[quality] += contribution.value
            all_cells[quality] += contribution.cells
            all_count[quality] += contribution.probability
            normal_value[quality] += contribution.value
            normal_cells[quality] += contribution.cells
            normal_count[quality] += contribution.probability

    for special_item in special_stripping.special_items:
        quality = special_item.catalog_item.quality
        all_value[quality] += float(special_item.value)
        all_cells[quality] += float(special_item.cells)
        all_count[quality] += 1.0

    for group in special_stripping.special_groups:
        for group_item in group.items:
            quality = group_item.quality
            if quality is Quality.UNKNOWN:
                shares: dict[Quality, float] = prior_stats.size_quality_mass_share.get(
                    group_item.cells, {}
                )
                for share_quality, share in shares.items():
                    all_value[share_quality] += float(group_item.value) * share
                    all_cells[share_quality] += float(group_item.cells) * share
                    all_count[share_quality] += share
            else:
                all_value[quality] += float(group_item.value)
                all_cells[quality] += float(group_item.cells)
                all_count[quality] += 1.0

    for inferred in inference.inferred_specials:
        quality = inferred.catalog_item.quality
        all_value[quality] += float(inferred.value)
        all_cells[quality] += float(inferred.cells)
        all_count[quality] += 1.0

    return ObservedQualityStatistics(
        all_value=all_value,
        all_cells=all_cells,
        all_count=all_count,
        normal_value=normal_value,
        normal_cells=normal_cells,
        normal_count=normal_count,
    )


def estimate_total_cells(
    model_input: EstimationModelInput,
    normalized_infos: NormalizedInfos,
    b_n: float,
    special_cells: int,
    inferred_cells: int,
    parameters: SingleCellAverageParameters,
    prior_stats: PriorStatistics,
) -> DEstimateResult:
    """步骤 4：确定总占格数 D（公布值优先，否则按回合/下界/观测/件数估计）。"""
    notes: list[str] = []
    contradictory: bool = False
    observed_cells: float = b_n + float(special_cells) + float(inferred_cells)
    outline_lower_bound: int = 0
    for grid_item in model_input.grid:
        if grid_item.pos is not None and grid_item.shape is not None:
            bound: int = (
                grid_item.pos.row * GRID_COLS
                + grid_item.pos.col
                + grid_item.shape.cells
            )
            if bound > outline_lower_bound:
                outline_lower_bound = bound
    observed_lower_bound: int = int(math.ceil(max(0.0, observed_cells) - 1e-9))
    lower_bound: int = max(outline_lower_bound, observed_lower_bound)
    round_weight: float = parameters.round_weight(model_input.round)

    total_cells_info: TotalCells | None = normalized_infos.total_cells
    if total_cells_info is not None:
        published_d: int = total_cells_info.n
        if float(published_d) + 1e-9 < observed_cells:
            contradictory = True
            notes.append(
                f"公布总格数 {published_d} 小于已观测格数 {observed_cells:.2f}"
            )
        return DEstimateResult(
            total_cells=published_d,
            published=True,
            lower_bound=lower_bound,
            observed_cells=observed_cells,
            prior_total_cells=parameters.prior_total_cells,
            round_weight=round_weight,
            from_total_count=False,
            contradictory=contradictory,
            notes=tuple(notes),
        )

    from_total_count: bool = False
    blended: float
    avg_cells_est: float = prior_stats.avg_cells_per_item
    total_count_info = normalized_infos.total_count
    if total_count_info is not None:
        from_total_count = True
        observed_item_count: int = len(model_input.grid)
        if total_count_info.n < observed_item_count:
            contradictory = True
            notes.append(
                f"总件数 {total_count_info.n} 小于已观测对象数 {observed_item_count}"
            )
        effective_count: int = max(total_count_info.n, observed_item_count)
        if observed_item_count > 0:
            observed_avg_cells: float = observed_cells / float(observed_item_count)
            avg_cells_est = (
                prior_stats.avg_cells_per_item * (1.0 - round_weight)
                + observed_avg_cells * round_weight
            )
        blended = float(effective_count) * avg_cells_est
    else:
        if len(model_input.grid) == 0:
            blended = parameters.prior_total_cells
        else:
            blended = (
                parameters.prior_total_cells * (1.0 - round_weight)
                + float(lower_bound) * round_weight
            )
        blended = min(parameters.prior_total_cells_max, max(float(parameters.prior_total_cells_min), blended))

    total_float: float = max(float(lower_bound), blended)
    total_float = max(float(parameters.prior_total_cells_min), total_float)
    total_float = min(float(MAX_D_CELLS), total_float)
    total_cells: int = round_half_up(total_float)
    if total_cells < parameters.prior_total_cells_min:
        total_cells = parameters.prior_total_cells_min
    if total_cells > MAX_D_CELLS:
        total_cells = MAX_D_CELLS
    if observed_cells > float(MAX_D_CELLS) + 1e-9:
        contradictory = True
        notes.append(f"已观测格数 {observed_cells:.2f} 超过仓库格数上限 {MAX_D_CELLS}")

    return DEstimateResult(
        total_cells=total_cells,
        published=False,
        lower_bound=lower_bound,
        observed_cells=observed_cells,
        prior_total_cells=parameters.prior_total_cells,
        round_weight=round_weight,
        from_total_count=from_total_count,
        contradictory=contradictory,
        notes=tuple(notes),
    )


def compute_f1(
    a_n: float,
    b_n: float,
    total_cells: int,
    special_value: int,
    special_cells: int,
    inferred_value: int,
    inferred_cells: int,
    prior_stats: PriorStatistics,
) -> F1Result:
    """步骤 5：计算普通部分隐藏格数 C_N 与 F1。"""
    c_n: float = max(
        0.0,
        float(total_cells) - b_n - float(special_cells) - float(inferred_cells),
    )
    fallback_used: bool = b_n <= 0.0
    if fallback_used:
        hidden_density: float = prior_stats.avg_value_per_cell
        normal_extrapolated: float = hidden_density * c_n
    else:
        hidden_density = a_n / b_n
        normal_extrapolated = a_n + hidden_density * c_n
    f1: float = float(special_value) + normal_extrapolated
    return F1Result(
        a_n=a_n,
        b_n=b_n,
        d=total_cells,
        c_n=c_n,
        hidden_density=hidden_density,
        fallback_used=fallback_used,
        special_value=special_value,
        inferred_value=inferred_value,
        inferred_cells=inferred_cells,
        normal_extrapolated=normal_extrapolated,
        f1=f1,
    )


def apply_f2_corrections(
    f1_result: F1Result,
    normalized_infos: NormalizedInfos,
    observed_stats: ObservedQualityStatistics,
    prior_stats: PriorStatistics,
    system_estimate: int,
) -> F2Result:
    """步骤 6：按品质/格数层情报修正隐藏部分价值并应用系统估价下界。"""
    corrections: list[str] = []
    notes: list[str] = []
    contradictory: bool = normalized_infos.contradictory
    c_n: float = f1_result.c_n

    claims: dict[Quality, float] = {q: 0.0 for q in KNOWN_QUALITIES}
    cell_constrained: set[Quality] = set()

    for quality in KNOWN_QUALITIES:
        if quality not in normalized_infos.tier_cells:
            continue
        total_cells_q: int = normalized_infos.tier_cells[quality]
        observed_cells_q: float = observed_stats.all_cells[quality]
        if float(total_cells_q) + 1e-9 < observed_cells_q:
            contradictory = True
            notes.append(
                f"TierCells({quality.value})={total_cells_q} 小于已观测格数 {observed_cells_q:.2f}，隐藏格数按 0"
            )
        claims[quality] = max(0.0, float(total_cells_q) - observed_cells_q)
        cell_constrained.add(quality)
        corrections.append(
            f"TierCells({quality.value})={total_cells_q} ⇒ 隐藏格数 {claims[quality]:.2f}"
        )

    for quality, total_count_q in normalized_infos.tier_count.items():
        observed_count_q: float = observed_stats.all_count[quality]
        if float(total_count_q) + 1e-9 < observed_count_q:
            contradictory = True
            notes.append(
                f"TierCount({quality.value})={total_count_q} 小于已观测件数 {observed_count_q:.2f}，隐藏件数按 0"
            )
        hidden_count_q: float = max(0.0, float(total_count_q) - observed_count_q)
        avg_cells_q: float = _quality_avg_cells(quality, observed_stats, prior_stats)
        expected_cells_q: float = hidden_count_q * avg_cells_q
        if quality in cell_constrained:
            if abs(expected_cells_q - claims[quality]) > max(1.0, 0.2 * max(expected_cells_q, claims[quality])):
                notes.append(
                    f"TierCount({quality.value}) 推出的隐藏格数 {expected_cells_q:.2f} "
                    f"与 TierCells 约束 {claims[quality]:.2f} 不一致，以 TierCells 为准"
                )
        else:
            claims[quality] = expected_cells_q
            cell_constrained.add(quality)
            corrections.append(
                f"TierCount({quality.value})={total_count_q} ⇒ 隐藏格数 {claims[quality]:.2f}"
            )

    for set_count in normalized_infos.tier_set_count:
        group_qualities: tuple[Quality, ...] = tuple(
            q for q in KNOWN_QUALITIES if q in set_count.qualities
        )
        observed_group_count: float = sum(
            observed_stats.all_count[q] for q in group_qualities
        )
        if float(set_count.n) + 1e-9 < observed_group_count:
            contradictory = True
            notes.append(
                f"TierSetCount({','.join(q.value for q in group_qualities)})={set_count.n} "
                f"小于已观测件数 {observed_group_count:.2f}，隐藏件数按 0"
            )
        hidden_group_count: float = max(0.0, float(set_count.n) - observed_group_count)
        free_qualities: list[Quality] = [
            q for q in group_qualities if q not in cell_constrained
        ]
        if not free_qualities:
            notes.append(
                f"TierSetCount({','.join(q.value for q in group_qualities)}) 的组内品质均已被单独计数/格数约束覆盖，未重复应用"
            )
            continue
        mass_total: float = sum(prior_stats.quality_weight_mass[q] for q in free_qualities)
        for quality in free_qualities:
            if mass_total > 0.0:
                share: float = prior_stats.quality_weight_mass[quality] / mass_total
            else:
                share = 1.0 / float(len(free_qualities))
            hidden_count_q = hidden_group_count * share
            avg_cells_q = _quality_avg_cells(quality, observed_stats, prior_stats)
            claims[quality] = hidden_count_q * avg_cells_q
            cell_constrained.add(quality)
            corrections.append(
                f"TierSetCount({','.join(q.value for q in group_qualities)})={set_count.n} "
                f"⇒ {quality.value} 分配隐藏件数 {hidden_count_q:.2f}"
            )

    total_claims: float = sum(claims.values())
    if total_claims > c_n + 1e-9 and total_claims > 0.0:
        scale: float = c_n / total_claims if c_n > 0.0 else 0.0
        for quality in KNOWN_QUALITIES:
            claims[quality] *= scale
        contradictory = True
        notes.append(
            f"品质隐藏格数约束合计 {total_claims:.2f} 超过 C_N={c_n:.2f}，已按比例截断"
        )

    residual: float = max(0.0, c_n - sum(claims.values()))
    if residual > 1e-9:
        free_cells_qualities: list[Quality] = [
            q for q in KNOWN_QUALITIES if q not in cell_constrained
        ]
        if not free_cells_qualities:
            free_cells_qualities = list(KNOWN_QUALITIES)
            notes.append("所有品质均有格数约束但仍有剩余隐藏格，按先验份额补入")
        share_total: float = sum(
            prior_stats.quality_cells_share[q] for q in free_cells_qualities
        )
        for quality in free_cells_qualities:
            if share_total > 0.0:
                share = prior_stats.quality_cells_share[quality] / share_total
            else:
                share = 1.0 / float(len(free_cells_qualities))
            claims[quality] += residual * share

    hidden_value_by_quality: dict[Quality, float] = {
        q: 0.0 for q in KNOWN_QUALITIES
    }
    for quality in KNOWN_QUALITIES:
        hidden_cells_q: float = claims[quality]
        avg_cells_q = _quality_avg_cells(quality, observed_stats, prior_stats)
        if quality in normalized_infos.tier_sum:
            target_total: float = float(normalized_infos.tier_sum[quality])
            hidden_value: float = max(0.0, target_total - observed_stats.all_value[quality])
            if target_total + 1e-9 < observed_stats.all_value[quality]:
                contradictory = True
                notes.append(
                    f"TierSum({quality.value})={target_total:.0f} 小于已观测价值 "
                    f"{observed_stats.all_value[quality]:.2f}，隐藏价值按 0"
                )
            corrections.append(
                f"TierSum({quality.value})={int(target_total)} ⇒ 隐藏价值 {hidden_value:.2f}"
            )
        elif quality in normalized_infos.tier_avg:
            tier_avg_value: float = float(normalized_infos.tier_avg[quality])
            if quality in normalized_infos.tier_count:
                target_total = tier_avg_value * float(normalized_infos.tier_count[quality])
                hidden_value = max(
                    0.0, target_total - observed_stats.all_value[quality]
                )
                if target_total + 1e-9 < observed_stats.all_value[quality]:
                    contradictory = True
                    notes.append(
                        f"TierAvg({quality.value})×TierCount 小于已观测价值，隐藏价值按 0"
                    )
            else:
                hidden_count_est: float = (
                    hidden_cells_q / avg_cells_q if avg_cells_q > 0.0 else 0.0
                )
                hidden_value = hidden_count_est * tier_avg_value
            corrections.append(
                f"TierAvg({quality.value})={int(tier_avg_value)} ⇒ 隐藏价值 {hidden_value:.2f}"
            )
        elif quality in cell_constrained:
            quality_density: float = _quality_density(
                quality, observed_stats, prior_stats
            )
            hidden_value = hidden_cells_q * quality_density
            corrections.append(
                f"{quality.value} 品质隐藏密度 {quality_density:.2f} × {hidden_cells_q:.2f} 格"
            )
        else:
            hidden_value = hidden_cells_q * f1_result.hidden_density
            for cells_n, avg_item_value in normalized_infos.cells_avg.items():
                share = prior_stats.quality_cells_for_size_share(quality, cells_n)
                if share <= 0.0:
                    continue
                n_cells_hidden: float = hidden_cells_q * share
                n_density: float = float(avg_item_value) / float(cells_n)
                hidden_value += n_cells_hidden * (n_density - f1_result.hidden_density)
                corrections.append(
                    f"CellsAvg({cells_n})={avg_item_value} ⇒ {quality.value} "
                    f"{n_cells_hidden:.2f} 格按单格 {n_density:.2f} 修正"
                )
        hidden_value_by_quality[quality] = hidden_value

    hidden_total: float = sum(hidden_value_by_quality.values())
    f2_model_value: float = (
        float(f1_result.special_value)
        + float(f1_result.inferred_value)
        + f1_result.a_n
        + hidden_total
    )
    system_bound_applied: bool = False
    final_value: float = f2_model_value
    if (
        system_estimate != UNKNOWN_SYSTEM_ESTIMATE
        and system_estimate >= 0
        and final_value + 1e-9 < float(system_estimate)
    ):
        final_value = float(system_estimate)
        system_bound_applied = True
        corrections.append(f"system_estimate 下界 {system_estimate} 抬高 F2")

    return F2Result(
        value=final_value,
        hidden_value_before_bound=f2_model_value,
        hidden_value_by_quality=hidden_value_by_quality,
        hidden_cells_by_quality=claims,
        corrections=tuple(corrections),
        notes=tuple(notes),
        contradictory=contradictory,
        system_bound_applied=system_bound_applied,
    )


def _quality_avg_cells(
    quality: Quality,
    observed_stats: ObservedQualityStatistics,
    prior_stats: PriorStatistics,
) -> float:
    observed_count: float = observed_stats.normal_count[quality]
    observed_cells: float = observed_stats.normal_cells[quality]
    if observed_count > 1e-9 and observed_cells > 0.0:
        return observed_cells / observed_count
    return prior_stats.quality_avg_cells_per_item[quality]


def _quality_density(
    quality: Quality,
    observed_stats: ObservedQualityStatistics,
    prior_stats: PriorStatistics,
) -> float:
    observed_cells: float = observed_stats.normal_cells[quality]
    observed_value: float = observed_stats.normal_value[quality]
    if observed_cells > 1e-9:
        return observed_value / observed_cells
    return prior_stats.quality_value_per_cell[quality]
