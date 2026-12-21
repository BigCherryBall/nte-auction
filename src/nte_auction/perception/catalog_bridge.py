"""旧 vendor 物品缓存 → 新图鉴的确定性桥接（感知层内部适配）。

背景：
- 旧 ``vendor/assets/items_cache.json`` 的物品名与 227 件新图鉴（
  ``resources/models/catalog.json``）存在 13 个名称差异；其中 11 个可按
  ``(品质, 价值, 旧形状)`` 唯一匹配，另 2 个用名称包含关系唯一确定。
- ``自由数据线`` 名称一致，但旧缓存/模板是 3 宽 × 1 高（old w=3,h=1），新图鉴
  ``shape=[3,1]`` 按新口径是 rows=3, cols=1，方向不一致。这里不修改图鉴，
  而是通过 ``CatalogLookup.shape_matches=False`` 与 issues 如实暴露。
- 最低价索引只读图鉴自身，供 ``grid.reconcile_grid`` 计算对账下界。
- 本模块是感知层与第三方 ``ItemDatabase`` 的唯一接线点；该第三方对象只在感知
  内部使用，不得出现在业务层数据结构中。
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from nte_auction.models.catalog import (
    UNKNOWN_ITEM_ID,
    CatalogItem,
    JsonCatalog,
    Quality,
)
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import GridItem

if TYPE_CHECKING:
    from nte_auction.perception.vendor.grid_recognizer import ItemDatabase


def _default_vendor_assets_dir() -> Path:
    """vendor 资产目录：开发态相对源码；PyInstaller 冻结态在 ``_MEIPASS`` 下。"""
    if bool(getattr(sys, "frozen", False)):
        bundle_dir: str | None = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            frozen: Path = (
                Path(bundle_dir)
                / "nte_auction"
                / "perception"
                / "vendor"
                / "assets"
            )
            if frozen.is_dir():
                return frozen
    return Path(__file__).resolve().parent / "vendor" / "assets"


VENDOR_ASSETS_DIR: Path = _default_vendor_assets_dir()
VENDOR_ITEMS_CACHE_PATH: Path = VENDOR_ASSETS_DIR / "items_cache.json"
VENDOR_ITEMS_XLSX_PATH: Path = VENDOR_ASSETS_DIR / "items.xlsx"
VENDOR_TEMPLATES_DIR: Path = VENDOR_ASSETS_DIR / "templates"


class CatalogBridgeError(ValueError):
    """图鉴桥数据加载/校验错误。"""


class LookupMethod(Enum):
    """旧名映射到新图鉴时采用的确定性规则。"""

    EXACT_NAME = "exact_name"
    NORMALIZED_NAME = "normalized_name"
    QUALITY_VALUE_SHAPE = "quality_value_shape"
    NAME_CONTAINS = "name_contains"
    UNRESOLVED = "unresolved"


_VENDOR_QUALITY_BY_TEXT: dict[str, Quality] = {
    "白色": Quality.WHITE,
    "绿色": Quality.GREEN,
    "蓝色": Quality.BLUE,
    "紫色": Quality.PURPLE,
    "金色": Quality.GOLD,
    "红色": Quality.RED,
    "特殊红色": Quality.RED,
}

_NON_NAME_CHARACTERS: re.Pattern[str] = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")
_LEGACY_SIZE_PATTERN: re.Pattern[str] = re.compile(r"^\s*(\d+)\s*[xX×*]\s*(\d+)\s*$")


@dataclass(frozen=True, slots=True)
class MinValueResult:
    """图鉴最低价查询结果。

    值类型不能为空（见 ``docs/代码规范.md``），用 ``found`` 表达有无候选；
    无候选时 ``value=0`` 且 ``item_ids=()``。有候选时 ``value`` 为最低图鉴价值，
    ``item_ids`` 为所有达到该最低价的图鉴编号（升序、稳定）。
    """

    found: bool
    value: int = 0
    item_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.found, bool):
            raise CatalogBridgeError("MinValueResult.found 必须是 bool")
        if not isinstance(self.value, int) or isinstance(self.value, bool) or self.value < 0:
            raise CatalogBridgeError(f"MinValueResult.value 必须是非负 int：{self.value!r}")
        if not isinstance(self.item_ids, tuple):
            raise CatalogBridgeError("MinValueResult.item_ids 必须是 tuple")
        for item_id in self.item_ids:
            if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id <= 0:
                raise CatalogBridgeError(f"MinValueResult.item_ids 含非法编号：{item_id!r}")
        if self.found and (self.value <= 0 or not self.item_ids):
            raise CatalogBridgeError("MinValueResult.found=True 时必须有正价值与候选编号")
        if not self.found and (self.value != 0 or self.item_ids):
            raise CatalogBridgeError("MinValueResult.found=False 时 value 必须为 0 且无候选编号")


@dataclass(frozen=True, slots=True)
class CatalogLookup:
    """一个旧名到新图鉴的查询结果。

    ``item`` 为 ``None`` 表示无法解析（不抛异常）；``shape_matches`` 表示旧缓存
    尺寸（按新口径 rows=旧高度、cols=旧宽度）是否等于新图鉴 ``shape``。
    ``自由数据线`` 会返回 ``item`` 但 ``shape_matches=False`` 并在 ``issues`` 说明。
    """

    legacy_name: str
    item: CatalogItem | None
    matched_by: LookupMethod
    legacy_shape: GridShape | None = None
    shape_matches: bool = False
    issues: tuple[str, ...] = ()

    @property
    def found(self) -> bool:
        return self.item is not None


@dataclass(frozen=True, slots=True)
class _LegacyEntry:
    """旧缓存的一行（已校验后的强类型视图）。"""

    name: str
    color_text: str
    quality: Quality
    price: int
    width: int
    height: int
    shape: GridShape


type _RawLegacyRow = list[str | None]
type _RawLegacyCache = list[_RawLegacyRow]


def normalize_catalog_name(name: str) -> str:
    """NFKC + 去标点/空白 + 大小写折叠；用于旧名与新图鉴名的同名判断。"""
    if not isinstance(name, str):
        raise CatalogBridgeError(f"藏品名必须是 str：{name!r}")
    normalized: str = unicodedata.normalize("NFKC", name)
    return _NON_NAME_CHARACTERS.sub("", normalized).casefold()


def quality_from_vendor_text(text: str) -> Quality:
    """把 vendor 的颜色文字映射为 Quality；``特殊红色`` → 红色。"""
    if not isinstance(text, str):
        raise CatalogBridgeError(f"旧品质文字必须是 str：{text!r}")
    stripped: str = text.strip()
    mapped: Quality | None = _VENDOR_QUALITY_BY_TEXT.get(stripped)
    if mapped is not None:
        return mapped
    if "特殊红色" in stripped:
        return Quality.RED
    raise CatalogBridgeError(f"无法识别的旧品质文字：{text!r}")


def _parse_positive_int(text: str, label: str) -> int:
    try:
        value: int = int(text)
    except ValueError as exc:
        raise CatalogBridgeError(f"{label} 不是整数：{text!r}") from exc
    if value <= 0:
        raise CatalogBridgeError(f"{label} 必须是正整数：{value}")
    return value


def _parse_legacy_size(text: str, row_index: int) -> tuple[int, int]:
    matched: re.Match[str] | None = _LEGACY_SIZE_PATTERN.match(text)
    if matched is None:
        raise CatalogBridgeError(f"旧缓存第 {row_index} 行的尺寸非法：{text!r}")
    width: int = _parse_positive_int(matched.group(1), f"旧缓存第 {row_index} 行宽度")
    height: int = _parse_positive_int(matched.group(2), f"旧缓存第 {row_index} 行高度")
    return (width, height)


def _load_legacy_entries(path: Path) -> tuple[_LegacyEntry, ...]:
    """读取并校验旧 ``items_cache.json``（数字用 parse_int/parse_float 转成 str）。"""
    try:
        text: str = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogBridgeError(f"读取旧物品缓存失败：{path}：{exc}") from exc
    try:
        raw: _RawLegacyCache = json.loads(text, parse_int=str, parse_float=str)
    except json.JSONDecodeError as exc:
        raise CatalogBridgeError(f"旧物品缓存 JSON 解析失败：{path}：{exc}") from exc
    if not isinstance(raw, list):
        raise CatalogBridgeError(f"旧物品缓存根节点必须是数组：{path}")
    entries: list[_LegacyEntry] = []
    seen_names: set[str] = set()
    for row_index, row in enumerate(raw):
        if not isinstance(row, list) or len(row) < 5:
            raise CatalogBridgeError(f"旧物品缓存第 {row_index} 行必须是至少 5 列的数组")
        fields: list[str] = []
        for column in range(5):
            field_value: str | None = row[column]
            if not isinstance(field_value, str):
                raise CatalogBridgeError(
                    f"旧物品缓存第 {row_index} 行第 {column} 列必须是字符串：{field_value!r}"
                )
            fields.append(field_value)
        color_text: str = fields[0].strip()
        name: str = fields[2].strip()
        if not color_text or not name:
            raise CatalogBridgeError(f"旧物品缓存第 {row_index} 行颜色/名称不能为空")
        if name in seen_names:
            raise CatalogBridgeError(f"旧物品缓存名称重复：{name!r}")
        seen_names.add(name)
        price: int = _parse_positive_int(fields[3].strip(), f"旧缓存第 {row_index} 行价格")
        width, height = _parse_legacy_size(fields[4], row_index)
        try:
            shape: GridShape = GridShape(rows=height, cols=width)
        except ValueError as exc:
            raise CatalogBridgeError(f"旧缓存第 {row_index} 行尺寸超出 1..5：{fields[4]!r}") from exc
        entries.append(
            _LegacyEntry(
                name=name,
                color_text=color_text,
                quality=quality_from_vendor_text(color_text),
                price=price,
                width=width,
                height=height,
                shape=shape,
            )
        )
    if not entries:
        raise CatalogBridgeError(f"旧物品缓存为空：{path}")
    return tuple(entries)


def _catalog_items(catalog: JsonCatalog) -> tuple[CatalogItem, ...]:
    """通过公开的 ``filter_collection`` 取出对象池中的全部图鉴项。

    ``JsonCatalog`` 没有公开的迭代接口；逐品质查询（每个图鉴项都有已知品质）
    不会重复，最后按 item_id 排序，得到稳定顺序。
    """
    collected: list[CatalogItem] = []
    for quality in Quality:
        if quality is Quality.UNKNOWN:
            continue
        collected.extend(
            catalog.filter_collection(
                GridItem(display=GridPos(row=0, col=0), quality=quality)
            )
        )
    collected.sort(key=lambda item: item.item_id)
    if not collected:
        raise CatalogBridgeError("图鉴对象池为空")
    return tuple(collected)


class LegacyCatalogBridge:
    """确定性的旧名 → 新图鉴映射 + 图鉴最低价索引。"""

    _catalog: JsonCatalog
    _items: tuple[CatalogItem, ...]
    _items_by_id: dict[int, CatalogItem]
    _items_by_name: dict[str, CatalogItem]
    _items_by_normalized_name: dict[str, CatalogItem]
    _legacy_entries: dict[str, _LegacyEntry]
    _legacy_lookups: dict[str, CatalogLookup]
    _min_by_shape: dict[GridShape, int]
    _min_by_quality_shape: dict[tuple[Quality, GridShape], int]
    _min_by_quality: dict[Quality, int]

    def __init__(
        self,
        catalog: JsonCatalog | None = None,
        *,
        cache_path: Path | None = None,
    ) -> None:
        self._catalog = catalog if catalog is not None else JsonCatalog.load_default()
        effective_cache_path: Path = (
            cache_path if cache_path is not None else VENDOR_ITEMS_CACHE_PATH
        )
        entries: tuple[_LegacyEntry, ...] = _load_legacy_entries(effective_cache_path)
        items: tuple[CatalogItem, ...] = _catalog_items(self._catalog)
        self._items = items

        by_id: dict[int, CatalogItem] = {}
        by_name: dict[str, CatalogItem] = {}
        by_normalized_name: dict[str, CatalogItem] = {}
        for item in items:
            by_id[item.item_id] = item
            by_name[item.name] = item
            normalized: str = normalize_catalog_name(item.name)
            if not normalized:
                raise CatalogBridgeError(f"图鉴名归一化后为空：{item.name!r}")
            existing: CatalogItem | None = by_normalized_name.get(normalized)
            if existing is not None:
                raise CatalogBridgeError(
                    f"图鉴名归一化后冲突：{existing.name!r} / {item.name!r} -> {normalized!r}"
                )
            by_normalized_name[normalized] = item
        self._items_by_id = by_id
        self._items_by_name = by_name
        self._items_by_normalized_name = by_normalized_name

        min_by_shape: dict[GridShape, int] = {}
        min_by_quality_shape: dict[tuple[Quality, GridShape], int] = {}
        min_by_quality: dict[Quality, int] = {}
        for item in items:
            if item.shape not in min_by_shape or item.value < min_by_shape[item.shape]:
                min_by_shape[item.shape] = item.value
            combo: tuple[Quality, GridShape] = (item.quality, item.shape)
            if combo not in min_by_quality_shape or item.value < min_by_quality_shape[combo]:
                min_by_quality_shape[combo] = item.value
            if item.quality not in min_by_quality or item.value < min_by_quality[item.quality]:
                min_by_quality[item.quality] = item.value
        self._min_by_shape = min_by_shape
        self._min_by_quality_shape = min_by_quality_shape
        self._min_by_quality = min_by_quality

        legacy_entries: dict[str, _LegacyEntry] = {}
        legacy_lookups: dict[str, CatalogLookup] = {}
        for entry in entries:
            legacy_entries[entry.name] = entry
            legacy_lookups[entry.name] = self._resolve_entry(entry)
        self._legacy_entries = legacy_entries
        self._legacy_lookups = legacy_lookups

    @classmethod
    def load_default(cls) -> LegacyCatalogBridge:
        """加载默认图鉴（``resources/models/catalog.json``）与旧缓存。"""
        return cls()

    @property
    def catalog_size(self) -> int:
        return len(self._items)

    @property
    def legacy_name_count(self) -> int:
        return len(self._legacy_entries)

    @property
    def legacy_names(self) -> tuple[str, ...]:
        """旧缓存中的全部旧名（保持旧缓存顺序）。"""
        return tuple(self._legacy_entries.keys())

    @property
    def unresolved_legacy_names(self) -> tuple[str, ...]:
        return tuple(
            name for name, lookup in self._legacy_lookups.items() if lookup.item is None
        )

    @property
    def items(self) -> tuple[CatalogItem, ...]:
        """图鉴对象池（按 item_id 升序）。"""
        return self._items

    def item_for_id(self, item_id: int) -> CatalogItem | None:
        """按 item_id 查图鉴；非法编号或不存在返回 None。"""
        if not isinstance(item_id, int) or isinstance(item_id, bool):
            raise CatalogBridgeError(f"item_id 必须是 int：{item_id!r}")
        if item_id <= UNKNOWN_ITEM_ID:
            return None
        return self._items_by_id.get(item_id)

    def lookup(self, item_name: str) -> CatalogLookup:
        """旧名（也兼容直接传新图鉴名）→ 图鉴；无法解析时返回 item=None，不抛。"""
        if not isinstance(item_name, str):
            return CatalogLookup(
                legacy_name=repr(item_name),
                item=None,
                matched_by=LookupMethod.UNRESOLVED,
                issues=(f"物品名必须是字符串：{item_name!r}",),
            )
        name: str = item_name.strip()
        if not name:
            return CatalogLookup(
                legacy_name=name,
                item=None,
                matched_by=LookupMethod.UNRESOLVED,
                issues=("物品名为空，无法映射图鉴",),
            )
        legacy_lookup: CatalogLookup | None = self._legacy_lookups.get(name)
        if legacy_lookup is not None:
            return legacy_lookup
        exact_item: CatalogItem | None = self._items_by_name.get(name)
        if exact_item is not None:
            return CatalogLookup(
                legacy_name=name,
                item=exact_item,
                matched_by=LookupMethod.EXACT_NAME,
                legacy_shape=None,
                shape_matches=True,
                issues=(),
            )
        normalized: str = normalize_catalog_name(name)
        normalized_item: CatalogItem | None = (
            self._items_by_normalized_name.get(normalized) if normalized else None
        )
        if normalized_item is not None:
            return CatalogLookup(
                legacy_name=name,
                item=normalized_item,
                matched_by=LookupMethod.NORMALIZED_NAME,
                legacy_shape=None,
                shape_matches=True,
                issues=(),
            )
        return CatalogLookup(
            legacy_name=name,
            item=None,
            matched_by=LookupMethod.UNRESOLVED,
            issues=(f"无法把物品名映射到新图鉴：{name!r}",),
        )

    def quality_from_vendor_text(self, text: str) -> Quality:
        """实例方法形式的颜色文字映射（等价于模块级函数）。"""
        return quality_from_vendor_text(text)

    def min_value_any_quality(self, shape: GridShape) -> MinValueResult:
        """同形状、任意品质的最低图鉴价值（“灰轮廓最低价”）。"""
        if not isinstance(shape, GridShape):
            raise CatalogBridgeError(f"shape 必须是 GridShape：{shape!r}")
        if shape not in self._min_by_shape:
            return MinValueResult(found=False)
        minimum: int = self._min_by_shape[shape]
        ids: tuple[int, ...] = tuple(
            item.item_id
            for item in self._items
            if item.shape == shape and item.value == minimum
        )
        return MinValueResult(found=True, value=minimum, item_ids=ids)

    def min_value_quality_shape(self, quality: Quality, shape: GridShape) -> MinValueResult:
        """同品质、同形状的最低图鉴价值；无候选时 found=False。"""
        if not isinstance(quality, Quality):
            raise CatalogBridgeError(f"quality 必须是 Quality：{quality!r}")
        if not isinstance(shape, GridShape):
            raise CatalogBridgeError(f"shape 必须是 GridShape：{shape!r}")
        if quality is Quality.UNKNOWN:
            return MinValueResult(found=False)
        combo: tuple[Quality, GridShape] = (quality, shape)
        if combo not in self._min_by_quality_shape:
            return MinValueResult(found=False)
        minimum: int = self._min_by_quality_shape[combo]
        ids: tuple[int, ...] = tuple(
            item.item_id
            for item in self._items
            if item.quality is quality and item.shape == shape and item.value == minimum
        )
        return MinValueResult(found=True, value=minimum, item_ids=ids)

    def min_value_quality(self, quality: Quality) -> MinValueResult:
        """仅按品质取全图鉴最低价值；无候选时 found=False。

        这是通用查询，**不是** 1×1 品质彩格的对账口径：彩格按同品质 1×1 的
        ``min_value_quality_shape(quality, GridShape(rows=1, cols=1))`` 计
        （例：红色全形状最低 29,977，但红色 1×1 最低 50,000）。
        """
        if not isinstance(quality, Quality):
            raise CatalogBridgeError(f"quality 必须是 Quality：{quality!r}")
        if quality is Quality.UNKNOWN:
            return MinValueResult(found=False)
        if quality not in self._min_by_quality:
            return MinValueResult(found=False)
        minimum: int = self._min_by_quality[quality]
        ids: tuple[int, ...] = tuple(
            item.item_id
            for item in self._items
            if item.quality is quality and item.value == minimum
        )
        return MinValueResult(found=True, value=minimum, item_ids=ids)

    def _resolve_entry(self, entry: _LegacyEntry) -> CatalogLookup:
        normalized: str = normalize_catalog_name(entry.name)

        exact_item: CatalogItem | None = self._items_by_name.get(entry.name)
        if exact_item is not None:
            return self._build_lookup(entry, exact_item, LookupMethod.EXACT_NAME)

        normalized_item: CatalogItem | None = self._items_by_normalized_name.get(normalized)
        if normalized_item is not None:
            return self._build_lookup(entry, normalized_item, LookupMethod.NORMALIZED_NAME)

        combo_candidates: list[CatalogItem] = [
            item
            for item in self._items
            if item.quality is entry.quality
            and item.value == entry.price
            and item.shape == entry.shape
        ]
        if len(combo_candidates) == 1:
            return self._build_lookup(
                entry, combo_candidates[0], LookupMethod.QUALITY_VALUE_SHAPE
            )

        contains_candidates: list[CatalogItem] = []
        for candidate in combo_candidates:
            candidate_normalized: str = normalize_catalog_name(candidate.name)
            if not normalized or not candidate_normalized:
                continue
            if normalized in candidate_normalized or candidate_normalized in normalized:
                contains_candidates.append(candidate)
        if len(contains_candidates) == 1:
            return self._build_lookup(entry, contains_candidates[0], LookupMethod.NAME_CONTAINS)

        return CatalogLookup(
            legacy_name=entry.name,
            item=None,
            matched_by=LookupMethod.UNRESOLVED,
            legacy_shape=entry.shape,
            shape_matches=False,
            issues=(
                "无法把旧名映射到新图鉴："
                f"{entry.name!r}（品质={entry.quality.value}，价值={entry.price}，"
                f"旧形状 rows={entry.shape.rows},cols={entry.shape.cols}，"
                f"候选数={len(combo_candidates)}）",
            ),
        )

    def _build_lookup(
        self,
        entry: _LegacyEntry,
        item: CatalogItem,
        method: LookupMethod,
    ) -> CatalogLookup:
        shape_matches: bool = item.shape == entry.shape
        issue_list: list[str] = []
        if not shape_matches:
            issue_list.append(
                "形状方向不一致（shape_matches=False）："
                f"旧缓存 {entry.name!r} 为 {entry.width} 宽×{entry.height} 高"
                f"（按新口径 rows={entry.shape.rows},cols={entry.shape.cols}），"
                f"新图鉴 {item.name!r} 为 rows={item.shape.rows},cols={item.shape.cols}；"
                "身份仍按名称映射，不修改图鉴，检测形状以实际 w/h 为准"
            )
        if item.quality is not entry.quality:
            issue_list.append(
                f"品质不一致：旧缓存 {entry.name!r}={entry.quality.value}，"
                f"新图鉴 {item.name!r}={item.quality.value}（以新图鉴为准）"
            )
        if item.value != entry.price:
            issue_list.append(
                f"价值不一致：旧缓存 {entry.name!r}={entry.price}，"
                f"新图鉴 {item.name!r}={item.value}（以新图鉴为准）"
            )
        return CatalogLookup(
            legacy_name=entry.name,
            item=item,
            matched_by=method,
            legacy_shape=entry.shape,
            shape_matches=shape_matches,
            issues=tuple(issue_list),
        )


def create_vendor_database() -> ItemDatabase:
    """构造旧 vendor ``ItemDatabase``（模板目录 + 1080p 模板集）。

    返回的是第三方弱类型对象，只应被感知层内部（``grid.py``）持有和消费；
    不得进入业务层数据结构。``ItemDatabase`` 在没有 items.xlsx 时会自动回退到
    同目录的 ``items_cache.json``。
    """
    from nte_auction.perception.vendor.grid_recognizer import ItemDatabase

    return ItemDatabase(str(VENDOR_ITEMS_XLSX_PATH), str(VENDOR_TEMPLATES_DIR))
