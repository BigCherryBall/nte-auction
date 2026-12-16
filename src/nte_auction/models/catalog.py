"""模型共用图鉴：枚举、藏品条目、加载器与查询接口。

数据文件：``resources/models/catalog.json``（由 ``藏品大全.txt`` 生成）。
- 每个藏品有稳定数字 ``item_id``（追加新藏品时只追加新编号，不复用/重排旧编号）；
- 图鉴存在少量重复价值的低价值藏品（当前 227 件中有 214 个唯一价值、10 组重复价值）；
  按价值检索时按图鉴顺序返回第一个匹配项（游戏内黑羽价值标签用于最高品质，实际不会落到重复的低价值藏品上）。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TypedDict

from nte_auction.common.resources import read_resource_text

from .geometry import GridShape

CATALOG_RESOURCE_PATH: str = "models/catalog.json"
CATALOG_SCHEMA_VERSION: int = 1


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
    """一条图鉴藏品。"""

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
        if self.quality is Quality.UNKNOWN:
            raise ValueError("图鉴藏品的 quality 不能是 UNKNOWN")
        if self.item_type is ItemType.UNKNOWN:
            raise ValueError("图鉴藏品的 item_type 不能是 UNKNOWN")

    @property
    def cells(self) -> int:
        return self.shape.cells


class CatalogView(ABC):
    """模型共用的图鉴查询接口。"""

    @abstractmethod
    def get(self, item_id: int) -> CatalogItem:
        """按编号取藏品；不存在时抛 KeyError。"""
        raise NotImplementedError

    @abstractmethod
    def find_by_name(self, name: str) -> CatalogItem | None:
        """按名称查藏品；不存在返回 None。"""
        raise NotImplementedError

    @abstractmethod
    def find_by_value(self, value: int) -> CatalogItem | None:
        """按价值查藏品（重复价值按图鉴顺序返回第一个匹配；不存在返回 None）。"""
        raise NotImplementedError

    @abstractmethod
    def all_items(self) -> tuple[CatalogItem, ...]:
        raise NotImplementedError

    @abstractmethod
    def __len__(self) -> int:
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
    """基于 JSON 图鉴数据的只读图鉴实现。"""

    schema_version: int
    _items: tuple[CatalogItem, ...]
    _by_id: dict[int, CatalogItem]
    _by_name: dict[str, CatalogItem]
    _by_value: dict[int, CatalogItem]

    def __init__(self, items: Sequence[CatalogItem], schema_version: int = CATALOG_SCHEMA_VERSION) -> None:
        self.schema_version = schema_version
        self._items = tuple(items)
        self._by_id = {}
        self._by_name = {}
        self._by_value = {}
        for item in self._items:
            if item.item_id in self._by_id:
                raise CatalogError(f"重复 item_id：{item.item_id}")
            if item.name in self._by_name:
                raise CatalogError(f"重复藏品名称：{item.name}")
            self._by_id[item.item_id] = item
            self._by_name[item.name] = item
            if item.value not in self._by_value:
                self._by_value[item.value] = item

    @classmethod
    def from_text(cls, text: str) -> JsonCatalog:
        items: list[CatalogItem] = _parse_catalog_text(text)
        return cls(items)

    @classmethod
    def load_default(cls) -> JsonCatalog:
        return cls.from_text(read_resource_text(CATALOG_RESOURCE_PATH))

    def get(self, item_id: int) -> CatalogItem:
        if item_id not in self._by_id:
            raise KeyError(f"未知 item_id：{item_id}")
        return self._by_id[item_id]

    def find_by_name(self, name: str) -> CatalogItem | None:
        return self._by_name.get(name)

    def find_by_value(self, value: int) -> CatalogItem | None:
        return self._by_value.get(value)

    def all_items(self) -> tuple[CatalogItem, ...]:
        return self._items

    def __len__(self) -> int:
        return len(self._items)
