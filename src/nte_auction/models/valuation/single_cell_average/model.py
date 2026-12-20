"""单格均价基线估价模型实现（``EstimationModel`` 契约）。"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from nte_auction.common.debug import DebugTrace, TraceLevel, current_trace
from nte_auction.common.log import get_logger
from nte_auction.models.catalog import CatalogView, JsonCatalog
from nte_auction.models.snapshot import ModelParameter, ModelSnapshot
from nte_auction.models.valuation.config import (
    DEFAULT_CONFIG_NAME,
    ConfigError,
    PointEstimator,
    ValuationConfig,
    load_valuation_configs,
)
from nte_auction.models.valuation.contracts import (
    UNKNOWN_SYSTEM_ESTIMATE,
    EstimationModelInput,
    EstimationModelOutput,
    FieldBuff,
    Reliability,
    ValueDistribution,
    clamp_price_estimate,
)
from nte_auction.models.valuation.model import EstimationModel, _config_parameters

from .distribution import build_value_distribution
from .parameters import SingleCellAverageParameters
from .pipeline import SingleCellAverageAnalysis, analyze
from .weights import WeightTable

_LOGGER_NAME: str = "models.valuation"
_MODEL_NAME: str = "single_cell_average"


class SingleCellAverageModel(EstimationModel):
    """单格均价基线模型：所见即所得的轻量外推 + 情报修正。"""

    _catalog: CatalogView
    _weights: WeightTable
    _parameters: SingleCellAverageParameters
    _configs: dict[str, ValuationConfig]
    _active_config: ValuationConfig | None
    _lock: threading.Lock
    _logger: logging.Logger

    def __init__(
        self,
        catalog: CatalogView | None = None,
        weights: WeightTable | None = None,
        config_dir: Path | None = None,
        config_name: str | None = None,
        parameters: SingleCellAverageParameters | None = None,
    ) -> None:
        self._catalog = catalog if catalog is not None else JsonCatalog.load_default()
        self._weights = weights if weights is not None else WeightTable.load_default()
        self._parameters = (
            parameters if parameters is not None else SingleCellAverageParameters()
        )
        self._configs = load_valuation_configs(config_dir)
        self._lock = threading.Lock()
        self._logger = get_logger(_LOGGER_NAME)
        self._active_config = self._select_initial_config(config_name)

    def _select_initial_config(self, config_name: str | None) -> ValuationConfig | None:
        if not self._configs:
            return None
        if config_name is not None:
            if config_name not in self._configs:
                raise ConfigError(f"未知的配置名：{config_name}")
            return self._configs[config_name]
        if DEFAULT_CONFIG_NAME in self._configs:
            return self._configs[DEFAULT_CONFIG_NAME]
        first_name: str = sorted(self._configs)[0]
        self._logger.warning(
            "默认配置 %s 缺失，退回第一个可用配置 %s", DEFAULT_CONFIG_NAME, first_name
        )
        return self._configs[first_name]

    def config_list(self) -> list[str]:
        with self._lock:
            names: list[str] = sorted(self._configs.keys())
        return names

    def config_apply(self, config_name: str) -> None:
        with self._lock:
            if config_name not in self._configs:
                raise ConfigError(f"未知的配置名：{config_name}")
            self._active_config = self._configs[config_name]
        self._logger.info("估计模型配置切换为：%s", config_name)
        trace: DebugTrace | None = current_trace()
        if trace is not None:
            trace.emit(
                category="model.config.apply",
                message="切换估计模型配置",
                level=TraceLevel.INFO,
                data={"model": _MODEL_NAME, "config": config_name},
            )

    def current_config(self) -> ValuationConfig | None:
        with self._lock:
            return self._active_config

    def config_snapshot(self) -> ModelSnapshot:
        """返回装配时实际生效的配置/参数/权重摘要的只读快照。

        参数固定顺序：6 个配置字段（与占位模型相同）→ 特殊剥离与推断规则参数
        （每条 ``inference_rules`` 按原顺序展开 4 项）→ MC/隐藏参数 → 权重表
        SHA-256 摘要与显式权重项数。``config_name`` 只出现在顶层，不重复进参数；
        ``display_name`` / ``description`` / ``source`` 不参与算法，不进入快照。
        权重只保存摘要与数量，不保存裸权重表（复盘/重放需对应权重资源版本）。
        无激活配置时与 ``forward`` 一致抛 ``ConfigError``。
        """
        with self._lock:
            config: ValuationConfig | None = self._active_config
            parameters: SingleCellAverageParameters = self._parameters
            weights: WeightTable = self._weights
        if config is None:
            raise ConfigError("没有可用配置：默认配置文件缺失或损坏")

        snapshot_parameters: list[ModelParameter] = list(_config_parameters(config))
        snapshot_parameters.extend(
            (
                ModelParameter.from_int(
                    "special_value_threshold", parameters.special_value_threshold
                ),
                ModelParameter.from_int(
                    "special_per_cell_threshold",
                    parameters.special_per_cell_threshold,
                ),
                ModelParameter.from_int_tuple(
                    "explicit_special_item_ids",
                    tuple(sorted(parameters.explicit_special_item_ids)),
                ),
                ModelParameter.from_int(
                    "inference_rule_count", len(parameters.inference_rules)
                ),
            )
        )
        for index, rule in enumerate(parameters.inference_rules):
            prefix: str = f"inference_rules.{index}"
            snapshot_parameters.extend(
                (
                    ModelParameter.from_int(f"{prefix}.cells", rule.cells),
                    ModelParameter.from_int(
                        f"{prefix}.avg_threshold", rule.avg_threshold
                    ),
                    ModelParameter.from_int(
                        f"{prefix}.inferred_item_id", rule.inferred_item_id
                    ),
                    ModelParameter.from_string(
                        f"{prefix}.description", rule.description
                    ),
                )
            )
        snapshot_parameters.extend(
            (
                ModelParameter.from_int("mc_samples", parameters.mc_samples),
                ModelParameter.from_float(
                    "d_total_cells_std", parameters.d_total_cells_std
                ),
                ModelParameter.from_float(
                    "hidden_relative_std", parameters.hidden_relative_std
                ),
                ModelParameter.from_string(
                    "weights_digest", weights.digest_sha256()
                ),
                ModelParameter.from_int("weights_count", len(weights)),
            )
        )
        return ModelSnapshot(
            model_id=_MODEL_NAME,
            config_name=config.name,
            parameters=tuple(snapshot_parameters),
        )

    def forward(self, model_input: EstimationModelInput) -> EstimationModelOutput:
        start_time: float = time.perf_counter()
        trace: DebugTrace | None = current_trace()
        with self._lock:
            config: ValuationConfig | None = self._active_config
        if config is None:
            raise ConfigError("没有可用配置：默认配置文件缺失或损坏")

        if trace is not None:
            trace.emit(
                category="valuation.forward.start",
                message="开始估价（单格均价模型）",
                data={
                    "model": _MODEL_NAME,
                    "config": config.name,
                    "round": str(model_input.round),
                    "grid_count": str(len(model_input.grid)),
                    "info_count": str(len(model_input.infos)),
                    "buff": model_input.buff.value,
                    "has_system_estimate": str(
                        model_input.system_estimate != UNKNOWN_SYSTEM_ESTIMATE
                    ),
                },
            )
        self._logger.debug(
            "forward start model=%s config=%s round=%d grid=%d infos=%d",
            _MODEL_NAME,
            config.name,
            model_input.round,
            len(model_input.grid),
            len(model_input.infos),
        )

        analysis: SingleCellAverageAnalysis = analyze(
            model_input,
            self._catalog,
            self._weights,
            self._parameters,
        )
        gold_doubled: bool = model_input.buff is FieldBuff.GOLD_DOUBLE
        distribution: ValueDistribution = build_value_distribution(
            model_input,
            analysis.normal_aggregate,
            analysis.special_stripping,
            analysis.inference,
            analysis.d_estimate,
            analysis.f1,
            analysis.f2,
            self._parameters,
            gold_doubled,
        )

        raw_point: int
        point_method: str
        if config.report.point_estimator is PointEstimator.MEAN:
            raw_point = distribution.mean
            point_method = "mean"
        else:
            raw_point = _pick_quantile(distribution, config.report.quantile)
            point_method = f"quantile({config.report.quantile:g})"
        bounded_point: int = max(config.bounds.min_estimate, raw_point)
        bounded_point = min(config.bounds.max_estimate, bounded_point)
        price_estimate: int = clamp_price_estimate(bounded_point)

        unknown_expected_value: int = max(0, distribution.mean - analysis.known_value)
        reliability: Reliability = (
            Reliability.CONTRADICTORY if analysis.contradictory else Reliability.OK
        )
        reason: str = _build_reason(analysis)
        output: EstimationModelOutput = EstimationModelOutput(
            price_estimate=price_estimate,
            distribution=distribution,
            point_method=point_method,
            config_name=config.name,
            known_value=analysis.known_value,
            unknown_expected_value=unknown_expected_value,
            reliability=reliability,
            reason=reason,
        )

        if trace is not None:
            _emit_analysis_trace(trace, analysis, distribution)
        elapsed_ms: float = (time.perf_counter() - start_time) * 1000.0
        if trace is not None:
            trace.emit(
                category="valuation.forward.finish",
                message="估价完成（单格均价模型）",
                data={
                    "model": _MODEL_NAME,
                    "config": config.name,
                    "price_estimate": str(output.price_estimate),
                    "known_value": str(output.known_value),
                    "unknown_expected_value": str(output.unknown_expected_value),
                    "distribution_mean": str(distribution.mean),
                    "reliability": output.reliability.value,
                    "elapsed_ms": f"{elapsed_ms:.2f}",
                },
            )
        self._logger.debug(
            "forward done model=%s config=%s price=%d dist_mean=%d elapsed_ms=%.2f",
            _MODEL_NAME,
            config.name,
            output.price_estimate,
            distribution.mean,
            elapsed_ms,
        )
        return output


def _emit_analysis_trace(
    trace: DebugTrace,
    analysis: SingleCellAverageAnalysis,
    distribution: ValueDistribution,
) -> None:
    special = analysis.special_stripping
    trace.emit(
        category="valuation.sca.special_strip",
        message="特殊剥离结果",
        data={
            "special_value": str(special.special_value),
            "special_cells": str(special.special_cells),
            "special_item_count": str(len(special.special_items)),
            "special_group_count": str(len(special.special_groups)),
            "inferred_value": str(analysis.inference.value),
            "inferred_cells": str(analysis.inference.cells),
            "normal_count": str(len(special.normal_grid)),
            "known_value": str(analysis.known_value),
        },
    )
    trace.emit(
        category="valuation.sca.normal",
        message="普通候选加权汇总",
        data={
            "a_n": f"{analysis.f1.a_n:.2f}",
            "b_n": f"{analysis.f1.b_n:.2f}",
            "observation_count": str(len(analysis.normal_aggregate.observations)),
            "candidate_missing": str(analysis.normal_aggregate.candidate_missing),
        },
    )
    trace.emit(
        category="valuation.sca.total_cells",
        message="总格数 D 与 C_N",
        data={
            "d": str(analysis.d_estimate.total_cells),
            "published": str(analysis.d_estimate.published),
            "observed_cells": f"{analysis.d_estimate.observed_cells:.2f}",
            "c_n": f"{analysis.f1.c_n:.2f}",
        },
    )
    trace.emit(
        category="valuation.sca.f1",
        message="F1 外推结果",
        data={
            "f1": f"{analysis.f1.f1:.2f}",
            "a_n": f"{analysis.f1.a_n:.2f}",
            "b_n": f"{analysis.f1.b_n:.2f}",
            "c_n": f"{analysis.f1.c_n:.2f}",
            "hidden_density": f"{analysis.f1.hidden_density:.2f}",
            "fallback_used": str(analysis.f1.fallback_used),
            "special_value": str(analysis.f1.special_value),
        },
    )
    trace.emit(
        category="valuation.sca.f2",
        message="F2 情报修正结果",
        level=TraceLevel.WARNING if analysis.contradictory else TraceLevel.DEBUG,
        data={
            "f2": f"{analysis.f2.value:.2f}",
            "hidden_before_bound": f"{analysis.f2.hidden_value_before_bound:.2f}",
            "system_bound_applied": str(analysis.f2.system_bound_applied),
            "contradictory": str(analysis.contradictory),
            "corrections": "; ".join(analysis.f2.corrections),
            "notes": "; ".join(analysis.notes),
        },
    )
    trace.emit(
        category="valuation.sca.distribution",
        message="确定性蒙特卡洛分布",
        data={
            "mean": str(distribution.mean),
            "p10": str(distribution.p10),
            "p25": str(distribution.p25),
            "p50": str(distribution.p50),
            "p75": str(distribution.p75),
            "p90": str(distribution.p90),
        },
    )


def _build_reason(analysis: SingleCellAverageAnalysis) -> str:
    parts: list[str] = [
        f"单格均价模型：A_N={analysis.f1.a_n:.2f}, B_N={analysis.f1.b_n:.2f}, "
        f"special_value={analysis.f1.special_value}, "
        f"special_cells={analysis.special_stripping.special_cells}, "
        f"D={analysis.d_estimate.total_cells}"
        f"({'公布' if analysis.d_estimate.published else '估计'}), "
        f"C_N={analysis.f1.c_n:.2f}, F1={analysis.f1.f1:.2f}, "
        f"F2={analysis.f2.value:.2f}"
    ]
    if analysis.inference.inferred_specials:
        parts.append(
            f"推断特殊藏品 value={analysis.inference.value}, cells={analysis.inference.cells}"
        )
    if analysis.f2.corrections:
        parts.append("修正：" + "；".join(analysis.f2.corrections))
    if analysis.notes:
        parts.append("备注：" + "；".join(analysis.notes))
    return "。".join(parts)


def _pick_quantile(distribution: ValueDistribution, quantile: float) -> int:
    if quantile <= 0.10:
        return distribution.p10
    if quantile <= 0.25:
        return distribution.p25
    if quantile <= 0.50:
        return distribution.p50
    if quantile <= 0.75:
        return distribution.p75
    return distribution.p90
