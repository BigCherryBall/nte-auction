"""模型共用图鉴：枚举、藏品条目、加载器与对象池筛选接口。

数据文件：``resources/models/catalog.json``（由 ``藏品大全.txt`` 生成）。
- 每个藏品有稳定数字 ``item_id``（追加新藏品时只追加新编号，不复用/重排旧编号）；
- 图鉴是只读不可变对象池：每件藏品只创建唯一 ``CatalogItem`` 对象，筛选结果返回池中对象引用；
- 模型侧从零散观测筛选候选统一使用 ``filter_collection(grid_item)``；
- 权重不放进 ``CatalogItem``：它是动态校准数据，由模型侧独立权重表加载。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, TypedDict

from nte_auction.common.resources import read_resource_text

from .geometry import GridShape

if TYPE_CHECKING:
    from .valuation.contracts import GridItem

CATALOG_RESOURCE_PATH: str = "models/catalog.json"
CATALOG_SCHEMA_VERSION: int = 1
UNKNOWN_ITEM_ID: int = 0
UNKNOWN_VALUE: int = 0


class CatalogError(ValueError):
    """图鉴数据加载/校验错误。"""


class Quality(Enum):
    """藏品品质（6 档 + 未知）。"""

    WHITE = "白色"
    GREEN = "绿色"
    BLUE = "蓝色"
    PURPLE = "紫色"
    GOLD = "金色"
    RED = "红色"
    UNKNOWN = "未知"


class ItemType(Enum):
    """藏品类型（6 类 + 未知）。"""

    ANTIQUE = "古董类"
    GEM = "宝石类"
    TECH = "科技类"
    FOOD = "食品类"
    DAILY = "日用品"
    ANOMALY = "异常残留物"
    UNKNOWN = "未知"


_QUALITY_BY_TEXT: dict[str, Quality] = {
    member.value: member for member in Quality if member is not Quality.UNKNOWN
}
_ITEM_TYPE_BY_TEXT: dict[str, ItemType] = {
    member.value: member for member in ItemType if member is not ItemType.UNKNOWN
}


@dataclass(frozen=True, slots=True)
class CatalogItem:
    """一条图鉴藏品（静态完整定义，图鉴对象池元素）。"""

    item_id: int
    name: str
    value: int
    quality: Quality
    item_type: ItemType
    shape: GridShape

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, int) or isinstance(self.item_id, bool) or self.item_id <= 0:
            raise ValueError(f"非法 item_id：{self.item_id}")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("藏品名称不能为空")
        if not isinstance(self.value, int) or isinstance(self.value, bool) or self.value <= 0:
            raise ValueError(f"非法藏品价值：{self.value}")
        if not isinstance(self.quality, Quality) or self.quality is Quality.UNKNOWN:
            raise ValueError("图鉴藏品的 quality 不能是 UNKNOWN")
        if not isinstance(self.item_type, ItemType) or self.item_type is ItemType.UNKNOWN:
            raise ValueError("图鉴藏品的 item_type 不能是 UNKNOWN")
        if not isinstance(self.shape, GridShape):
            raise ValueError("图鉴藏品的 shape 必须是 GridShape")

    @property
    def cells(self) -> int:
        return self.shape.cells


class CatalogView(ABC):
    """模型共用的只读图鉴对象池接口。"""

    @abstractmethod
    def filter_collection(self, grid_item: GridItem) -> list[CatalogItem]:
        """按 GridItem 的已知字段从对象池筛选候选，按图鉴顺序返回。"""
        raise NotImplementedError


class _RawCatalogItem(TypedDict):
    id: int
    name: str
    value: int
    quality: str
    item_type: str
    shape: list[int]


class _RawCatalogFile(TypedDict):
    schema_version: int
    items: list[_RawCatalogItem]


def _parse_quality(text: str) -> Quality:
    if text not in _QUALITY_BY_TEXT:
        raise CatalogError(f"未知品质：{text!r}")
    return _QUALITY_BY_TEXT[text]


def _parse_item_type(text: str) -> ItemType:
    if text not in _ITEM_TYPE_BY_TEXT:
        raise CatalogError(f"未知类型：{text!r}")
    return _ITEM_TYPE_BY_TEXT[text]


def _parse_catalog_text(text: str) -> list[CatalogItem]:
    try:
        raw: _RawCatalogFile = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"图鉴 JSON 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise CatalogError("图鉴根节点必须是对象")
    if "schema_version" not in raw or "items" not in raw:
        raise CatalogError("图鉴缺少 schema_version/items")
    schema_version: int = raw["schema_version"]
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise CatalogError("图鉴 schema_version 必须是 int")
    if schema_version != CATALOG_SCHEMA_VERSION:
        raise CatalogError(f"不支持的图鉴版本：{schema_version}")

    raw_items: list[_RawCatalogItem] = raw["items"]
    if not isinstance(raw_items, list):
        raise CatalogError("图鉴 items 必须是数组")
    items: list[CatalogItem] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            raise CatalogError("图鉴条目必须是对象")
        required: tuple[str, ...] = ("id", "name", "value", "quality", "item_type", "shape")
        for key in required:
            if key not in entry:
                raise CatalogError(f"图鉴条目缺少字段：{key}")
        raw_id: int = entry["id"]
        raw_name: str = entry["name"]
        raw_value: int = entry["value"]
        raw_quality: str = entry["quality"]
        raw_type: str = entry["item_type"]
        raw_shape: list[int] = entry["shape"]
        if not isinstance(raw_id, int) or isinstance(raw_id, bool):
            raise CatalogError("图鉴 id 必须是 int")
        if not isinstance(raw_name, str):
            raise CatalogError("图鉴 name 必须是 str")
        if not isinstance(raw_value, int) or isinstance(raw_value, bool):
            raise CatalogError("图鉴 value 必须是 int")
        if not isinstance(raw_quality, str):
            raise CatalogError("图鉴 quality 必须是 str")
        if not isinstance(raw_type, str):
            raise CatalogError("图鉴 item_type 必须是 str")
        if not isinstance(raw_shape, list) or len(raw_shape) != 2:
            raise CatalogError("图鉴 shape 必须是长度为 2 的数组")
        rows: int = raw_shape[0]
        cols: int = raw_shape[1]
        if not isinstance(rows, int) or isinstance(rows, bool):
            raise CatalogError("图鉴 shape[0] 必须是 int")
        if not isinstance(cols, int) or isinstance(cols, bool):
            raise CatalogError("图鉴 shape[1] 必须是 int")
        try:
            shape: GridShape = GridShape(rows=rows, cols=cols)
            item: CatalogItem = CatalogItem(
                item_id=raw_id,
                name=raw_name,
                value=raw_value,
                quality=_parse_quality(raw_quality),
                item_type=_parse_item_type(raw_type),
                shape=shape,
            )
        except ValueError as exc:
            raise CatalogError(f"图鉴条目非法：{exc}") from exc
        items.append(item)
    if not items:
        raise CatalogError("图鉴为空")
    return items


class JsonCatalog(CatalogView):
    """基于 JSON 图鉴数据的只读图鉴对象池实现。"""

    schema_version: int
    _pool: tuple[CatalogItem, ...]

    def __init__(self, items: Sequence[CatalogItem], schema_version: int = CATALOG_SCHEMA_VERSION) -> None:
        self.schema_version = schema_version
        self._pool = tuple(items)
        seen_ids: set[int] = set()
        seen_names: set[str] = set()
        for item in self._pool:
            if not isinstance(item, CatalogItem):
                raise CatalogError(f"图鉴对象池只能包含 CatalogItem：{item!r}")
            if item.item_id in seen_ids:
                raise CatalogError(f"重复 item_id：{item.item_id}")
            if item.name in seen_names:
                raise CatalogError(f"重复藏品名称：{item.name}")
            seen_ids.add(item.item_id)
            seen_names.add(item.name)

    @classmethod
    def from_text(cls, text: str) -> JsonCatalog:
        items: list[CatalogItem] = _parse_catalog_text(text)
        return cls(items)

    @classmethod
    def load_default(cls) -> JsonCatalog:
        return cls.from_text(read_resource_text(CATALOG_RESOURCE_PATH))

    @property
    def items(self) -> tuple[CatalogItem, ...]:
        """按图鉴资源顺序返回只读条目元组（供应用层摘要、统计与展示；P6 使用）。"""
        return self._pool

    def filter_collection(self, grid_item: GridItem) -> list[CatalogItem]:
        result: list[CatalogItem] = []
        for item in self._pool:
            if grid_item.item_id != UNKNOWN_ITEM_ID and item.item_id != grid_item.item_id:
                continue
            if grid_item.value != UNKNOWN_VALUE and item.value != grid_item.value:
                continue
            if grid_item.quality is not Quality.UNKNOWN and item.quality is not grid_item.quality:
                continue
            if grid_item.shape is not None and item.shape != grid_item.shape:
                continue
            if grid_item.item_type is not ItemType.UNKNOWN and item.item_type is not grid_item.item_type:
                continue
            result.append(item)
        return result
