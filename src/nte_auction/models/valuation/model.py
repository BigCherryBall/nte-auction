"""估计模型抽象与框架占位实现。

``EstimationModel`` 是估价模型的公开接口（``forward`` / ``config_apply`` /
``config_list`` / ``config_snapshot``）；``PlaceholderEstimationModel``
用于打通框架/配置/日志/调试链路，**不是**最终估值算法。
"""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path

from nte_auction.common.debug import DebugTrace, TraceLevel, current_trace
from nte_auction.common.log import get_logger
from nte_auction.models.base import BaseModel
from nte_auction.models.catalog import CatalogItem, CatalogView, JsonCatalog, Quality
from nte_auction.models.snapshot import ModelParameter, ModelSnapshot

from .config import (
    DEFAULT_CONFIG_NAME,
    ConfigError,
    PointEstimator,
    ValuationConfig,
    load_valuation_configs,
)
from .contracts import (
    UNKNOWN_ITEM_ID,
    UNKNOWN_SYSTEM_ESTIMATE,
    EstimationModelInput,
    EstimationModelOutput,
    FieldBuff,
    GridItem,
    Reliability,
    ValueDistribution,
    clamp_price_estimate,
)

_LOGGER_NAME: str = "models.valuation"


class EstimationModel(
    BaseModel[EstimationModelInput, EstimationModelOutput], ABC
):
    """估计模型抽象基类。

    统一接口：``forward`` / ``config_apply`` / ``config_list`` / ``config_snapshot``。
    """

    @abstractmethod
    def config_snapshot(self) -> ModelSnapshot:
        """返回模型装配时生效的只读配置/参数快照。

        用于 P5 ``RunProvenance.valuation_model`` 与 P6/P7 运行快照，在模型装配
        完成后、开始对局/落库之前调用。实现要求：

        - 快照取自当前激活配置与模型装配时实际生效的参数/权重（不是新建的默认值、
          不是界面草稿）；
        - 只读、不可变；确定性、无副作用、不读屏、不做 IO；
        - 可在任意时刻重复调用，每次可返回新对象，调用方不得依赖对象同一性；
        - 没有激活配置时抛 ``ConfigError``（不得返回空快照冒充已采集）。
        """
        raise NotImplementedError


class PlaceholderEstimationModel(EstimationModel):
    """框架占位实现：验证接口、配置切换、日志与调试轨迹链路。

    行为约定：
    - 汇总已知身份（item_id 已知）的藏品确定价值（由图鉴取值）；
    - 未知/空隙部分暂按 0 处理，真实推断由后续「单格均价」或「结构化贝叶斯」模型实现；
    - 可靠性标记 ``NOT_IMPLEMENTED``，避免调用方误把它当真实估值。
    """

    _catalog: CatalogView
    _configs: dict[str, ValuationConfig]
    _active_config: ValuationConfig | None
    _lock: threading.Lock
    _logger: logging.Logger

    def __init__(
        self,
        catalog: CatalogView | None = None,
        config_dir: Path | None = None,
        config_name: str | None = None,
    ) -> None:
        self._catalog = catalog if catalog is not None else JsonCatalog.load_default()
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
                data={"model": "placeholder_estimation", "config": config_name},
            )

    def current_config(self) -> ValuationConfig | None:
        with self._lock:
            return self._active_config

    def config_snapshot(self) -> ModelSnapshot:
        """返回当前激活配置的只读快照（6 个配置参数，固定顺序）。

        ``model_id="placeholder_estimation"``，``config_name`` 为当前激活配置的
        ``name``；无激活配置时与 ``forward`` 一致抛 ``ConfigError``。快照不读屏、
        不做 IO、无副作用。
        """
        with self._lock:
            config: ValuationConfig | None = self._active_config
        if config is None:
            raise ConfigError("没有可用配置：默认配置文件缺失或损坏")
        return ModelSnapshot(
            model_id="placeholder_estimation",
            config_name=config.name,
            parameters=_config_parameters(config),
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
                message="开始估价（占位实现）",
                data={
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
            "forward start config=%s round=%d grid=%d infos=%d",
            config.name,
            model_input.round,
            len(model_input.grid),
            len(model_input.infos),
        )

        known_value: int = self._compute_known_value(model_input)
        distribution: ValueDistribution = ValueDistribution(
            mean=known_value,
            p10=known_value,
            p25=known_value,
            p50=known_value,
            p75=known_value,
            p90=known_value,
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

        output: EstimationModelOutput = EstimationModelOutput(
            price_estimate=price_estimate,
            distribution=distribution,
            point_method=point_method,
            config_name=config.name,
            known_value=known_value,
            unknown_expected_value=0,
            reliability=Reliability.NOT_IMPLEMENTED,
            reason="占位模型：尚未实现真实推断；仅汇总已知藏品价值并返回框架输出。",
        )
        elapsed_ms: float = (time.perf_counter() - start_time) * 1000.0
        if trace is not None:
            trace.emit(
                category="valuation.forward.finish",
                message="估价完成（占位实现）",
                data={
                    "config": config.name,
                    "price_estimate": str(output.price_estimate),
                    "known_value": str(output.known_value),
                    "reliability": output.reliability.value,
                    "elapsed_ms": f"{elapsed_ms:.2f}",
                },
            )
        self._logger.debug(
            "forward done config=%s price=%d elapsed_ms=%.2f",
            config.name,
            output.price_estimate,
            elapsed_ms,
        )
        return output

    def _compute_known_value(self, model_input: EstimationModelInput) -> int:
        gold_doubled: bool = self._is_gold_doubled(model_input)
        known_value: int = 0
        for grid_item in model_input.grid:
            known_value += self._grid_item_known_value(grid_item, gold_doubled)
        return known_value

    def _is_gold_doubled(self, model_input: EstimationModelInput) -> bool:
        return model_input.buff is FieldBuff.GOLD_DOUBLE

    def _grid_item_known_value(self, grid_item: GridItem, gold_doubled: bool) -> int:
        if grid_item.item_id != UNKNOWN_ITEM_ID:
            candidates: list[CatalogItem] = self._catalog.filter_collection(grid_item)
            if not candidates:
                raise KeyError(f"图鉴中找不到匹配的 item_id：{grid_item.item_id}")
            item: CatalogItem = candidates[0]
            value: int = item.value
            if gold_doubled and item.quality is Quality.GOLD:
                value *= 2
            return value
        return 0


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


def _config_parameters(config: ValuationConfig) -> tuple[ModelParameter, ...]:
    """配置字段到快照参数的公共映射（占位与单格均价模型共用，固定顺序）。

    只包含参与报告/算法的配置字段：``config_schema_version``、``point_estimator``、
    ``report_quantile``、``bounds_min_estimate``、``bounds_max_estimate``、
    ``calibration_version``；不包含 ``name``（已在顶层 ``config_name``）、
    ``display_name``、``description``、``source``。
    """
    return (
        ModelParameter.from_int("config_schema_version", config.schema_version),
        ModelParameter.from_string(
            "point_estimator", config.report.point_estimator.value
        ),
        ModelParameter.from_float("report_quantile", config.report.quantile),
        ModelParameter.from_int("bounds_min_estimate", config.bounds.min_estimate),
        ModelParameter.from_int("bounds_max_estimate", config.bounds.max_estimate),
        ModelParameter.from_string(
            "calibration_version", config.prior.calibration_version
        ),
    )
