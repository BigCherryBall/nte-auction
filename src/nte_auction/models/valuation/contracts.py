"""估价模型的数据契约（输入/输出/观测/枚举）。

设计原则（详见 ``docs/估价模型规范.md``）：
- 网格输入为玩家看到的 ``list[Collection]``，Collection 字段平铺；
- 缺省/未知状态使用全局 int 常量（``UNKNOWN_*``），不在调用处直接写魔法数字；
- 框架只负责收集信息，不处理信息；场地 buff 是整场游戏级观测，放在模型输入顶层，由模型内部解释；
- 数值/计数类情报使用多态 ``InfoObservation`` 子类，带 ``is_public``；
- 输出包含点估计、总格数估算、分布摘要、已知/未知拆分、可靠性与理由。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from nte_auction.models.catalog import ItemType, Quality
from nte_auction.models.geometry import (
    GRID_COLS,
    GRID_ROWS,
    MAX_SHAPE_SIZE,
    MIN_SHAPE_SIZE,
)

MIN_PRICE_ESTIMATE: int = 1314
MAX_PRICE_ESTIMATE: int = 50_000_000
MAX_WAREHOUSE_CELLS: int = GRID_ROWS * GRID_COLS

# 缺省/未知值常量（Collection 平铺字段使用）
UNKNOWN_ITEM_ID: int = 0
UNKNOWN_SHAPE_SIZE: int = 0
UNKNOWN_POS: int = -1
UNKNOWN_DISPLAY: int = -1
UNKNOWN_SYSTEM_ESTIMATE: int = -1


class Reliability(Enum):
    """模型输出的可靠性标记。"""

    OK = "ok"
    DEGRADED = "degraded"
    CONTRADICTORY = "contradictory"
    NOT_IMPLEMENTED = "not_implemented"


class FieldBuff(Enum):
    """场地 Buff 枚举（游戏内场地条件）。"""

    STANDARD = "标准对局"
    DARK = "天黑了"
    ONE_INTEL = "一首情报"
    PURPLE_DOUBLE = "加倍！"
    GOLD_DOUBLE = "加倍！！！"
    SHINING_HEART = "闪耀之心"
    WELFARE = "福利多多"


@dataclass(frozen=True, slots=True)
class Collection:
    """玩家在网格中看到的一个独立对象（唯一对应一件藏品）。

    字段平铺；坐标行/列沿用草稿约定：``*_x`` 为行、``*_y`` 为列。
    - ``pos_x/pos_y``：左上角位置，仅轮廓已知时有效；未知为 ``UNKNOWN_POS``；
    - ``display_x/display_y``：展示格，仅轮廓未知时有效；无效为 ``UNKNOWN_DISPLAY``；
    - ``shape_x/shape_y``：行高/列宽；未知为 ``UNKNOWN_SHAPE_SIZE``；
    - ``id``：图鉴编号；未知为 ``UNKNOWN_ITEM_ID``；
    - ``color`` / ``type``：未知用对应枚举的 UNKNOWN。
    """

    pos_x: int = UNKNOWN_POS
    pos_y: int = UNKNOWN_POS
    display_x: int = UNKNOWN_DISPLAY
    display_y: int = UNKNOWN_DISPLAY
    id: int = UNKNOWN_ITEM_ID
    color: Quality = Quality.UNKNOWN
    shape_x: int = UNKNOWN_SHAPE_SIZE
    shape_y: int = UNKNOWN_SHAPE_SIZE
    type: ItemType = ItemType.UNKNOWN

    def __post_init__(self) -> None:
        pos_known_x: bool = self.pos_x != UNKNOWN_POS
        pos_known_y: bool = self.pos_y != UNKNOWN_POS
        if pos_known_x != pos_known_y:
            raise ValueError("pos_x/pos_y 必须同时未知或同时已知")
        pos_known: bool = pos_known_x

        display_known_x: bool = self.display_x != UNKNOWN_DISPLAY
        display_known_y: bool = self.display_y != UNKNOWN_DISPLAY
        if display_known_x != display_known_y:
            raise ValueError("display_x/display_y 必须同时无效或同时有效")
        display_known: bool = display_known_x

        shape_known_x: bool = self.shape_x != UNKNOWN_SHAPE_SIZE
        shape_known_y: bool = self.shape_y != UNKNOWN_SHAPE_SIZE
        if shape_known_x != shape_known_y:
            raise ValueError("shape_x/shape_y 必须同时未知或同时已知")
        shape_known: bool = shape_known_x

        if not isinstance(self.id, int) or isinstance(self.id, bool) or self.id < UNKNOWN_ITEM_ID:
            raise ValueError(f"非法 Collection.id：{self.id}")
        if self.id != UNKNOWN_ITEM_ID and self.id <= 0:
            raise ValueError(f"Collection.id 未知用 {UNKNOWN_ITEM_ID}，已知时必须为正整数")

        if pos_known:
            if not 0 <= self.pos_x < GRID_ROWS or not 0 <= self.pos_y < GRID_COLS:
                raise ValueError("pos_x/pos_y 超出网格范围")
            if display_known:
                raise ValueError("pos 已知时 display_x/display_y 必须无效")
        if display_known:
            if not 0 <= self.display_x < GRID_ROWS or not 0 <= self.display_y < GRID_COLS:
                raise ValueError("display_x/display_y 超出网格范围")

        if shape_known:
            if not MIN_SHAPE_SIZE <= self.shape_x <= MAX_SHAPE_SIZE:
                raise ValueError(f"shape_x 超出 1..{MAX_SHAPE_SIZE}：{self.shape_x}")
            if not MIN_SHAPE_SIZE <= self.shape_y <= MAX_SHAPE_SIZE:
                raise ValueError(f"shape_y 超出 1..{MAX_SHAPE_SIZE}：{self.shape_y}")

        if pos_known:
            if not shape_known:
                raise ValueError("pos 已知时 shape 也必须已知")
            if self.pos_x + self.shape_x > GRID_ROWS:
                raise ValueError("轮廓超出网格行范围")
            if self.pos_y + self.shape_y > GRID_COLS:
                raise ValueError("轮廓超出网格列范围")
        if not pos_known and not display_known:
            raise ValueError("轮廓未知时必须提供 display_x/display_y")

        has_known_info: bool = (
            self.id != UNKNOWN_ITEM_ID
            or self.color is not Quality.UNKNOWN
            or shape_known
            or pos_known
            or self.type is not ItemType.UNKNOWN
        )
        if not has_known_info:
            raise ValueError("Collection 至少要有一条已知属性")


class InfoObservation:
    """数值/计数/情报类观测的公共基类。"""

    is_public: bool


@dataclass(frozen=True, slots=True)
class TotalCount(InfoObservation):
    n: int
    is_public: bool

    def __post_init__(self) -> None:
        _ensure_non_negative_int("TotalCount.n", self.n)


@dataclass(frozen=True, slots=True)
class TierCount(InfoObservation):
    quality: Quality
    n: int
    is_public: bool

    def __post_init__(self) -> None:
        _ensure_known_quality(self.quality)
        _ensure_non_negative_int("TierCount.n", self.n)


@dataclass(frozen=True, slots=True)
class TierSetCount(InfoObservation):
    qualities: tuple[Quality, ...]
    n: int
    is_public: bool

    def __post_init__(self) -> None:
        if not self.qualities:
            raise ValueError("TierSetCount.qualities 不能为空")
        for quality in self.qualities:
            _ensure_known_quality(quality)
        if len(set(self.qualities)) != len(self.qualities):
            raise ValueError("TierSetCount.qualities 不能重复")
        _ensure_non_negative_int("TierSetCount.n", self.n)


@dataclass(frozen=True, slots=True)
class TotalCells(InfoObservation):
    n: int
    is_public: bool

    def __post_init__(self) -> None:
        _ensure_non_negative_int("TotalCells.n", self.n)
        if self.n > MAX_WAREHOUSE_CELLS:
            raise ValueError(f"TotalCells.n 超过仓库格数上限：{self.n}")


@dataclass(frozen=True, slots=True)
class TierCells(InfoObservation):
    quality: Quality
    n: int
    is_public: bool

    def __post_init__(self) -> None:
        _ensure_known_quality(self.quality)
        _ensure_non_negative_int("TierCells.n", self.n)


@dataclass(frozen=True, slots=True)
class TierSum(InfoObservation):
    quality: Quality
    value: int
    is_public: bool

    def __post_init__(self) -> None:
        _ensure_known_quality(self.quality)
        _ensure_non_negative_int("TierSum.value", self.value)


@dataclass(frozen=True, slots=True)
class TierAvg(InfoObservation):
    quality: Quality
    value: int
    is_public: bool

    def __post_init__(self) -> None:
        _ensure_known_quality(self.quality)
        _ensure_non_negative_int("TierAvg.value", self.value)


@dataclass(frozen=True, slots=True)
class CellsAvg(InfoObservation):
    cells: int
    value: int
    is_public: bool

    def __post_init__(self) -> None:
        if not isinstance(self.cells, int) or isinstance(self.cells, bool) or self.cells <= 0:
            raise ValueError(f"非法 CellsAvg.cells：{self.cells}")
        _ensure_non_negative_int("CellsAvg.value", self.value)


def _ensure_non_negative_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} 必须是非负 int，实际：{value!r}")


def _ensure_known_quality(quality: Quality) -> None:
    if quality is Quality.UNKNOWN:
        raise ValueError("此处 quality 不能是 UNKNOWN")


@dataclass(slots=True)
class NteAuctionModelInput:
    """估价模型的完整输入快照（每次 forward 传入截至当前的全部信息）。

    ``buff`` 是整场游戏的场地条件（不是单个藏品的属性），框架只收集该信息，
    具体如何影响价值由模型内部解释。
    ``system_estimate`` 为游戏右上角「当前估价」读数；未提供用
    ``UNKNOWN_SYSTEM_ESTIMATE``。框架只收集该读数，是否/如何用于校验由模型内部决定。
    """

    grid: list[Collection]
    infos: list[InfoObservation] = field(default_factory=list)
    buff: FieldBuff = FieldBuff.STANDARD
    system_estimate: int = UNKNOWN_SYSTEM_ESTIMATE

    def __post_init__(self) -> None:
        if not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 buff：{self.buff!r}")
        if (
            not isinstance(self.system_estimate, int)
            or isinstance(self.system_estimate, bool)
            or self.system_estimate < UNKNOWN_SYSTEM_ESTIMATE
        ):
            raise ValueError(f"非法 system_estimate：{self.system_estimate}")


@dataclass(frozen=True, slots=True)
class ValueDistribution:
    """后验价值分布摘要（整数口径）。"""

    mean: int
    p10: int
    p25: int
    p50: int
    p75: int
    p90: int

    def __post_init__(self) -> None:
        values: tuple[int, ...] = (
            self.mean,
            self.p10,
            self.p25,
            self.p50,
            self.p75,
            self.p90,
        )
        for value in values:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"分布数值必须是非负 int：{value!r}")
        if not (self.p10 <= self.p25 <= self.p50 <= self.p75 <= self.p90):
            raise ValueError("分位数必须单调不减")


@dataclass(frozen=True, slots=True)
class NteAuctionModelOutput:
    """估价模型输出。"""

    price_estimate: int
    grid_total_estimate: int
    distribution: ValueDistribution
    point_method: str
    config_name: str
    known_value: int
    unknown_expected_value: int
    reliability: Reliability
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.price_estimate, int) or isinstance(self.price_estimate, bool):
            raise ValueError("price_estimate 必须是 int")
        if not MIN_PRICE_ESTIMATE <= self.price_estimate <= MAX_PRICE_ESTIMATE:
            raise ValueError(
                f"price_estimate 超出范围：{self.price_estimate} "
                f"[{MIN_PRICE_ESTIMATE}, {MAX_PRICE_ESTIMATE}]"
            )
        _ensure_non_negative_int("grid_total_estimate", self.grid_total_estimate)
        _ensure_non_negative_int("known_value", self.known_value)
        _ensure_non_negative_int("unknown_expected_value", self.unknown_expected_value)
        if not isinstance(self.point_method, str) or not self.point_method:
            raise ValueError("point_method 不能为空")
        if not isinstance(self.config_name, str) or not self.config_name:
            raise ValueError("config_name 不能为空")


def clamp_price_estimate(value: int) -> int:
    """把价格估计钳制在 [MIN_PRICE_ESTIMATE, MAX_PRICE_ESTIMATE] 兜底范围内。"""
    if value < MIN_PRICE_ESTIMATE:
        return MIN_PRICE_ESTIMATE
    if value > MAX_PRICE_ESTIMATE:
        return MAX_PRICE_ESTIMATE
    return value
