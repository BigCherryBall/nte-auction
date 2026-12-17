"""单格均价模型的确定性蒙特卡洛分布近似（步骤 7）。"""

from __future__ import annotations

import hashlib
import math
import random

from nte_auction.models.catalog import CatalogItem
from nte_auction.models.valuation.contracts import (
    UNKNOWN_SYSTEM_ESTIMATE,
    EstimationModelInput,
    ValueDistribution,
)

from .normal import NormalAggregateResult, NormalObservationResult
from .parameters import MAX_D_CELLS, SingleCellAverageParameters
from .special import InferenceDetectionResult, SpecialStrippingResult
from .statistics import effective_item_value
from .steps import DEstimateResult, F1Result, F2Result, round_half_up

_MODEL_SEED_TAG: str = "nte.single_cell_average.v1"


def input_seed(model_input: EstimationModelInput) -> int:
    """由完整输入派生稳定随机种子（不依赖 Python 内置随机化 hash）。"""
    parts: list[str] = [_MODEL_SEED_TAG]
    header: str = (
        f"|r={model_input.round}|b={model_input.buff.value}"
        f"|s={model_input.system_estimate}|g={len(model_input.grid)}"
        f"|i={len(model_input.infos)}"
    )
    parts.append(header)
    for grid_item in model_input.grid:
        pos_text: str = (
            f"{grid_item.pos.row},{grid_item.pos.col}" if grid_item.pos is not None else "-"
        )
        display_text: str = (
            f"{grid_item.display.row},{grid_item.display.col}"
            if grid_item.display is not None
            else "-"
        )
        shape_text: str = (
            f"{grid_item.shape.rows},{grid_item.shape.cols}"
            if grid_item.shape is not None
            else "-"
        )
        item_text: str = (
            f"|g:{pos_text};{display_text};{grid_item.item_id};{grid_item.value};"
            f"{grid_item.quality.value};{shape_text};{grid_item.item_type.value}"
        )
        parts.append(item_text)
    for info in model_input.infos:
        parts.append(f"|i:{repr(info)}")
    payload: bytes = "".join(parts).encode("utf-8")
    digest: bytes = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big")


def build_value_distribution(
    model_input: EstimationModelInput,
    normal_aggregate: NormalAggregateResult,
    special_stripping: SpecialStrippingResult,
    inference: InferenceDetectionResult,
    d_result: DEstimateResult,
    f1_result: F1Result,
    f2_result: F2Result,
    parameters: SingleCellAverageParameters,
    gold_doubled: bool,
) -> ValueDistribution:
    """生成与配置档无关的确定性后验价值分布摘要。"""
    rng: random.Random = random.Random(input_seed(model_input))
    special_total: float = float(special_stripping.special_value) + float(inference.value)
    deterministic_hidden_value: float = (
        f2_result.hidden_value_before_bound - special_total - f1_result.a_n
    )
    adjusted_hidden_density: float = (
        max(0.0, deterministic_hidden_value / f1_result.c_n)
        if f1_result.c_n > 1e-9
        else 0.0
    )

    d_floor: int = max(
        d_result.lower_bound,
        int(math.ceil(max(0.0, d_result.observed_cells) - 1e-9)),
    )
    d_floor = min(MAX_D_CELLS, max(0, d_floor))
    system_floor: float = 0.0
    if (
        model_input.system_estimate != UNKNOWN_SYSTEM_ESTIMATE
        and model_input.system_estimate >= 0
    ):
        system_floor = float(model_input.system_estimate)

    raw_samples: list[float] = []
    for _ in range(parameters.mc_samples):
        normal_value: float = 0.0
        normal_cells: float = 0.0
        for observation in normal_aggregate.observations:
            selected: CatalogItem = _sample_candidate(rng, observation)
            normal_value += float(effective_item_value(selected, gold_doubled))
            normal_cells += float(selected.cells)

        d_sample: float
        if d_result.published:
            d_sample = float(d_result.total_cells)
        else:
            d_raw: float = rng.gauss(
                float(d_result.total_cells), parameters.d_total_cells_std
            )
            d_clamped: float = max(float(d_floor), min(float(MAX_D_CELLS), d_raw))
            d_sample = float(max(d_floor, round_half_up(d_clamped)))

        hidden_cells_sample: float = max(
            0.0,
            d_sample
            - normal_cells
            - float(special_stripping.special_cells)
            - float(inference.cells),
        )
        if parameters.hidden_relative_std > 0.0:
            hidden_noise: float = max(
                0.05, rng.gauss(1.0, parameters.hidden_relative_std)
            )
        else:
            hidden_noise = 1.0
        hidden_value_sample: float = (
            adjusted_hidden_density * hidden_cells_sample * hidden_noise
        )
        sample_value: float = special_total + normal_value + hidden_value_sample
        if sample_value < system_floor:
            sample_value = system_floor
        raw_samples.append(sample_value)

    target: float = max(0.0, f2_result.value)
    samples: list[float] = raw_samples
    if system_floor > 0.0 and target <= system_floor + 0.5:
        # 下界保护把均值固定在 L 时，所有样本都只能等于 L。
        samples = [system_floor for _ in raw_samples]
    else:
        for _ in range(4):
            current_mean: float = sum(samples) / float(len(samples))
            delta: float = target - current_mean
            if abs(delta) < 0.5:
                break
            shifted: list[float] = []
            for sample in samples:
                value: float = sample + delta
                if value < system_floor:
                    value = system_floor
                shifted.append(value)
            samples = shifted

    sorted_values: list[float] = sorted(samples)
    mean_value: int = max(0, round_half_up(sum(sorted_values) / float(len(sorted_values))))
    return ValueDistribution(
        mean=mean_value,
        p10=_quantile(sorted_values, 0.10),
        p25=_quantile(sorted_values, 0.25),
        p50=_quantile(sorted_values, 0.50),
        p75=_quantile(sorted_values, 0.75),
        p90=_quantile(sorted_values, 0.90),
    )


def _sample_candidate(
    rng: random.Random, observation: NormalObservationResult
) -> CatalogItem:
    indices: list[int] = list(range(len(observation.candidates)))
    choice_index: int = rng.choices(
        indices, weights=observation.candidate_weights, k=1
    )[0]
    return observation.candidates[choice_index]


def _quantile(sorted_values: list[float], quantile: float) -> int:
    if not sorted_values:
        return 0
    position: float = (float(len(sorted_values)) - 1.0) * quantile
    lower_index: int = int(math.floor(position))
    upper_index: int = min(lower_index + 1, len(sorted_values) - 1)
    fraction: float = position - float(lower_index)
    interpolated: float = (
        sorted_values[lower_index] * (1.0 - fraction)
        + sorted_values[upper_index] * fraction
    )
    return max(0, round_half_up(interpolated))
