"""从实际模型实例生成只读参数快照与 ``RunProvenance``。

P6/P7 装配职责在这里收口：
- 估价/出价模型由显式 ``ModelCatalog`` 构造，快照取自实际实例；
- 图鉴内容摘要使用规范化 JSON（按 item_id 排序）计算 SHA-256；
- 顶层权重大摘要与校准版本复用估价快照中的同名 STRING 参数，保证 P5 的
  一致性校验不是靠两处手填；
- 布局版本取 P4 的 ``CALIBRATION_VERSION``。

未装配/未采集时 ``RunConfig.provenance`` 保持 ``None``；本模块不会用默认参数
冒充未采集的历史信息。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TypedDict

from nte_auction.agent.layout import CALIBRATION_VERSION
from nte_auction.domain.provenance import RunProvenance
from nte_auction.models.bidding.simple_linear import (
    SimpleLinearBiddingModel,
    SimpleLinearSettings,
)
from nte_auction.models.catalog import JsonCatalog
from nte_auction.models.snapshot import (
    ModelParameter,
    ModelSnapshot,
    ParameterKind,
)
from nte_auction.models.valuation.single_cell_average import SingleCellAverageModel

from .model_catalog import ModelCatalog
from .version import APP_VERSION


class _CatalogDigestItem(TypedDict):
    id: int
    name: str
    value: int
    quality: str
    item_type: str
    shape: list[int]


class _CatalogDigestPayload(TypedDict):
    schema_version: int
    items: list[_CatalogDigestItem]


@dataclass(frozen=True, slots=True)
class ModelAssembly:
    """一次装配的实际模型对象与不可变溯源；P7 可把同一组模型注入引擎。"""

    valuation_model: SingleCellAverageModel
    bidding_model: SimpleLinearBiddingModel
    valuation_snapshot: ModelSnapshot
    bidding_snapshot: ModelSnapshot
    provenance: RunProvenance


def snapshot_string_parameter(snapshot: ModelSnapshot, name: str) -> str:
    """读取快照中的 STRING 参数；缺失或类型不符时抛 ``ValueError``。"""
    for parameter in snapshot.parameters:
        if parameter.name != name:
            continue
        if parameter.kind is not ParameterKind.STRING:
            raise ValueError(
                f"模型快照 {snapshot.model_id!r} 的参数 {name!r} 不是 STRING"
            )
        return parameter.string_value
    raise ValueError(
        f"模型快照 {snapshot.model_id!r} 缺少 STRING 参数 {name!r}"
    )


def catalog_digest_sha256(catalog: JsonCatalog) -> str:
    """图鉴内容规范摘要（64 位小写 hex SHA-256）。

    规范形式：``{"schema_version": int, "items": [...]}``，items 按 item_id 升序，
    每条仅含 ``id/name/value/quality/item_type/shape``；``quality``/``item_type``
    用稳定中文枚举值，``shape`` 为 ``[rows, cols]``。用 UTF-8、紧凑分隔符
    （``separators=(",", ":")``）、``ensure_ascii=False``、键排序后编码取 SHA-256。
    摘要与资源排版/文件路径无关，内容或集合变化会改变摘要。
    """
    items: list[_CatalogDigestItem] = []
    for item in sorted(catalog.items, key=lambda entry: entry.item_id):
        items.append(
            {
                "id": item.item_id,
                "name": item.name,
                "value": item.value,
                "quality": item.quality.value,
                "item_type": item.item_type.value,
                "shape": [item.shape.rows, item.shape.cols],
            }
        )
    payload: _CatalogDigestPayload = {
        "schema_version": catalog.schema_version,
        "items": items,
    }
    encoded: bytes = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def assemble_models(
    catalog: ModelCatalog,
    *,
    valuation_model_id: str,
    valuation_config: str,
    bidding_model_id: str,
    bidding_settings: SimpleLinearSettings,
    app_version: str = APP_VERSION,
    layout_version: str = CALIBRATION_VERSION,
) -> ModelAssembly:
    """构造实际模型实例并生成与其实参数一致的 ``RunProvenance``。"""
    if not isinstance(catalog, ModelCatalog):
        raise TypeError("catalog 必须是 ModelCatalog")
    if not isinstance(bidding_settings, SimpleLinearSettings):
        raise ValueError("bidding_settings 必须是 SimpleLinearSettings")

    valuation_model: SingleCellAverageModel = catalog.build_valuation_model(
        valuation_model_id, valuation_config
    )
    bidding_model: SimpleLinearBiddingModel = catalog.build_bidding_model(
        bidding_model_id, bidding_settings
    )
    valuation_snapshot: ModelSnapshot = valuation_model.config_snapshot()
    bidding_snapshot: ModelSnapshot = bidding_model.config_snapshot()
    if valuation_snapshot.model_id != valuation_model_id:
        raise ValueError(
            f"估价模型实例 id {valuation_snapshot.model_id!r} 与所选 {valuation_model_id!r} 不一致"
        )
    if valuation_snapshot.config_name != valuation_config:
        raise ValueError(
            f"估价模型快照配置 {valuation_snapshot.config_name!r} 与所选 {valuation_config!r} 不一致"
        )
    if bidding_snapshot.model_id != bidding_model_id:
        raise ValueError(
            f"出价模型实例 id {bidding_snapshot.model_id!r} 与所选 {bidding_model_id!r} 不一致"
        )
    if bidding_model_id == "simple_linear" and bidding_snapshot.config_name != "":
        raise ValueError("simple_linear 出价模型快照的 config_name 必须为空串")

    weights_digest: str = catalog.weights.digest_sha256()
    snapshot_weights_digest: str = snapshot_string_parameter(
        valuation_snapshot, "weights_digest"
    )
    if snapshot_weights_digest != weights_digest:
        raise ValueError(
            "估价模型快照的 weights_digest 与已装配权重表的摘要不一致"
        )
    calibration_version: str = snapshot_string_parameter(
        valuation_snapshot, "calibration_version"
    )
    option = catalog.valuation_config(valuation_model_id, valuation_config)
    if option.config.prior.calibration_version != calibration_version:
        raise ValueError(
            "估价配置的 calibration_version 与模型快照不一致"
        )

    provenance: RunProvenance = RunProvenance(
        app_version=app_version,
        catalog_schema_version=catalog.catalog.schema_version,
        catalog_digest=catalog_digest_sha256(catalog.catalog),
        weights_digest=weights_digest,
        calibration_version=calibration_version,
        layout_version=layout_version,
        valuation_model=valuation_snapshot,
        bidding_model=bidding_snapshot,
    )
    return ModelAssembly(
        valuation_model=valuation_model,
        bidding_model=bidding_model,
        valuation_snapshot=valuation_snapshot,
        bidding_snapshot=bidding_snapshot,
        provenance=provenance,
    )
