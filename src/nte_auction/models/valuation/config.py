"""估价模型配置：JSON 预置配置的加载、校验与类型化。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypedDict

from nte_auction.common.log import get_logger
from nte_auction.common.resources import list_resource_json_names, read_resource_text

from .contracts import MAX_PRICE_ESTIMATE, MIN_PRICE_ESTIMATE

CONFIG_RESOURCE_DIR: str = "models/valuation/configs"
DEFAULT_CONFIG_NAME: str = "standard"
CONFIG_SCHEMA_VERSION: int = 1

_logger = get_logger("models.valuation.config")


class ConfigError(ValueError):
    """模型配置加载/校验错误。"""


class PointEstimator(Enum):
    MEAN = "mean"
    QUANTILE = "quantile"


@dataclass(frozen=True, slots=True)
class ReportConfig:
    point_estimator: PointEstimator
    quantile: float

    def __post_init__(self) -> None:
        if not 0.0 <= self.quantile <= 1.0:
            raise ConfigError(f"quantile 越界：{self.quantile}")


@dataclass(frozen=True, slots=True)
class BoundsConfig:
    min_estimate: int = MIN_PRICE_ESTIMATE
    max_estimate: int = MAX_PRICE_ESTIMATE

    def __post_init__(self) -> None:
        if not isinstance(self.min_estimate, int) or isinstance(self.min_estimate, bool):
            raise ConfigError("bounds.min_estimate 必须是 int")
        if not isinstance(self.max_estimate, int) or isinstance(self.max_estimate, bool):
            raise ConfigError("bounds.max_estimate 必须是 int")
        if self.min_estimate < MIN_PRICE_ESTIMATE or self.max_estimate > MAX_PRICE_ESTIMATE:
            raise ConfigError("bounds 超出全局硬边界 [1, 50000000]")
        if self.min_estimate > self.max_estimate:
            raise ConfigError("bounds.min_estimate 不能大于 max_estimate")


@dataclass(frozen=True, slots=True)
class PriorConfig:
    calibration_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.calibration_version, str) or not self.calibration_version:
            raise ConfigError("prior.calibration_version 不能为空")


@dataclass(frozen=True, slots=True)
class ValuationConfig:
    schema_version: int
    name: str
    display_name: str
    description: str
    report: ReportConfig
    bounds: BoundsConfig
    prior: PriorConfig
    source: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            raise ConfigError("配置 name 不能为空")
        if not self.display_name:
            raise ConfigError("配置 display_name 不能为空")


class _RawReport(TypedDict):
    point_estimator: str
    quantile: float


class _RawBounds(TypedDict):
    min_estimate: int
    max_estimate: int


class _RawPrior(TypedDict):
    calibration_version: str


class _RawValuationConfig(TypedDict):
    schema_version: int
    name: str
    display_name: str
    description: str
    report: _RawReport
    bounds: _RawBounds
    prior: _RawPrior


def _require_str(data: _RawValuationConfig, key: str) -> str:
    if key not in data:
        raise ConfigError(f"配置缺少字段：{key}")
    value: str = data[key]
    if not isinstance(value, str):
        raise ConfigError(f"配置字段 {key} 必须是 str")
    return value


def parse_valuation_config(text: str, source: str = "") -> ValuationConfig:
    try:
        raw: _RawValuationConfig = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置 JSON 解析失败（{source}）：{exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"配置根节点必须是对象（{source}）")
    required: tuple[str, ...] = (
        "schema_version",
        "name",
        "display_name",
        "description",
        "report",
        "bounds",
        "prior",
    )
    for key in required:
        if key not in raw:
            raise ConfigError(f"配置缺少字段：{key}（{source}）")

    schema_version: int = raw["schema_version"]
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise ConfigError("schema_version 必须是 int")
    if schema_version != CONFIG_SCHEMA_VERSION:
        raise ConfigError(f"不支持的配置版本：{schema_version}")

    name: str = _require_str(raw, "name")
    display_name: str = _require_str(raw, "display_name")
    description: str = _require_str(raw, "description")

    raw_report: _RawReport = raw["report"]
    if not isinstance(raw_report, dict):
        raise ConfigError("report 必须是对象")
    if "point_estimator" not in raw_report or "quantile" not in raw_report:
        raise ConfigError("report 缺少 point_estimator/quantile")
    estimator_text: str = raw_report["point_estimator"]
    if not isinstance(estimator_text, str):
        raise ConfigError("report.point_estimator 必须是 str")
    try:
        estimator: PointEstimator = PointEstimator(estimator_text)
    except ValueError as exc:
        raise ConfigError(f"未知的 point_estimator：{estimator_text!r}") from exc
    quantile_raw: float = raw_report["quantile"]
    if isinstance(quantile_raw, bool) or not isinstance(quantile_raw, (int, float)):
        raise ConfigError("report.quantile 必须是数字")
    report: ReportConfig = ReportConfig(
        point_estimator=estimator, quantile=float(quantile_raw)
    )

    raw_bounds: _RawBounds = raw["bounds"]
    if not isinstance(raw_bounds, dict):
        raise ConfigError("bounds 必须是对象")
    if "min_estimate" not in raw_bounds or "max_estimate" not in raw_bounds:
        raise ConfigError("bounds 缺少 min_estimate/max_estimate")
    min_estimate: int = raw_bounds["min_estimate"]
    max_estimate: int = raw_bounds["max_estimate"]
    if not isinstance(min_estimate, int) or isinstance(min_estimate, bool):
        raise ConfigError("bounds.min_estimate 必须是 int")
    if not isinstance(max_estimate, int) or isinstance(max_estimate, bool):
        raise ConfigError("bounds.max_estimate 必须是 int")
    bounds: BoundsConfig = BoundsConfig(
        min_estimate=min_estimate, max_estimate=max_estimate
    )

    raw_prior: _RawPrior = raw["prior"]
    if not isinstance(raw_prior, dict):
        raise ConfigError("prior 必须是对象")
    if "calibration_version" not in raw_prior:
        raise ConfigError("prior 缺少 calibration_version")
    calibration_version: str = raw_prior["calibration_version"]
    if not isinstance(calibration_version, str):
        raise ConfigError("prior.calibration_version 必须是 str")
    prior: PriorConfig = PriorConfig(calibration_version=calibration_version)

    return ValuationConfig(
        schema_version=schema_version,
        name=name,
        display_name=display_name,
        description=description,
        report=report,
        bounds=bounds,
        prior=prior,
        source=source,
    )


def _config_names_from_dir(config_dir: Path) -> list[str]:
    if not config_dir.is_dir():
        return []
    names: list[str] = []
    for entry in config_dir.iterdir():
        if entry.is_file() and entry.name.endswith(".json"):
            names.append(entry.name)
    names.sort()
    return names


def load_valuation_configs(config_dir: Path | None = None) -> dict[str, ValuationConfig]:
    """加载预置配置，按配置名（JSON 内 ``name``）建索引。

    - 单个损坏配置会记录警告并跳过；
    - 目录不存在/没有配置返回空字典（``config_list`` 对空配置返回 ``[]``）。
    """
    configs: dict[str, ValuationConfig] = {}
    if config_dir is not None:
        file_names: list[str] = _config_names_from_dir(config_dir)
        for file_name in file_names:
            path: Path = config_dir / file_name
            try:
                text: str = path.read_text(encoding="utf-8")
                config: ValuationConfig = parse_valuation_config(text, source=file_name)
            except (OSError, ConfigError) as exc:
                _logger.warning("跳过无效模型配置 %s: %s", path, exc)
                continue
            if config.name in configs:
                _logger.warning("跳过重名模型配置 %s: %s", path, config.name)
                continue
            configs[config.name] = config
        return configs

    resource_names: list[str] = list_resource_json_names(CONFIG_RESOURCE_DIR)
    for file_name in resource_names:
        try:
            text: str = read_resource_text(f"{CONFIG_RESOURCE_DIR}/{file_name}")
            config: ValuationConfig = parse_valuation_config(text, source=file_name)
        except (OSError, ConfigError) as exc:
            _logger.warning("跳过无效模型配置 %s: %s", file_name, exc)
            continue
        if config.name in configs:
            _logger.warning("跳过重名模型配置 %s: %s", file_name, config.name)
            continue
        configs[config.name] = config
    return configs
