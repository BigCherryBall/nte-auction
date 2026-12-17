"""估价模型的数据契约（输入/输出/观测/枚举）。

设计原则（详见 ``src/nte_auction/models/README.md`` 与 ``src/nte_auction/common/README.md``）：
- 网格输入为玩家看到的 ``list[GridItem]``，GridItem 是网格中的可见藏品观测；
- 图鉴对象是 ``CatalogItem``（完整静态定义），GridItem 与 CatalogItem 不继承；
- 参数字段统一名称与类型：quality、shape: GridShape|None、pos/display: GridPos|None、
  item_id、value、item_type；
- 框架只负责收集信息，不处理信息；场地 buff 是整场游戏级观测，放在模型输入顶层，由模型内部解释；
- 数值/计数类情报使用多态 ``InfoObservation`` 子类，带 ``is_public``；
- 输出包含点估计、总格数估算、分布摘要、已知/未知拆分、可靠性与理由。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from nte_auction.models.catalog import (
    UNKNOWN_ITEM_ID,
    UNKNOWN_VALUE,
    ItemType,
    Quality,
)
from nte_auction.models.geometry import (
    GRID_COLS,
    GRID_ROWS,
    GridPos,
    GridShape,
)

MIN_PRICE_ESTIMATE: int = 1314
MAX_PRICE_ESTIMATE: int = 50_000_000
MAX_WAREHOUSE_CELLS: int = GRID_ROWS * GRID_COLS
MIN_ROUND: int = 1
MAX_ROUND: int = 5

# 缺省/未知值常量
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
class GridItem:
    """对局网格中的一个可见藏品观测（唯一对应一件藏品）。

    - ``shape``：轮廓；未知为 None。轮廓已知时 ``pos`` 必须是左上角坐标；
    - ``pos``：轮廓已知时的左上角网格坐标；
    - ``display``：轮廓未知时的展示格坐标；
    - ``item_id``：已知时为正整数，未知为 ``UNKNOWN_ITEM_ID``；
    - ``value``：已知时为藏品价值（等于图鉴 value），未知为 ``UNKNOWN_VALUE``；
    - ``quality`` / ``item_type``：未知用对应枚举的 UNKNOWN。
    """

    pos: GridPos | None = None
    display: GridPos | None = None
    item_id: int = UNKNOWN_ITEM_ID
    value: int = UNKNOWN_VALUE
    quality: Quality = Quality.UNKNOWN
    shape: GridShape | None = None
    item_type: ItemType = ItemType.UNKNOWN

    def __post_init__(self) -> None:
        if self.pos is not None and not isinstance(self.pos, GridPos):
            raise ValueError(f"非法 GridItem.pos：{self.pos!r}")
        if self.display is not None and not isinstance(self.display, GridPos):
            raise ValueError(f"非法 GridItem.display：{self.display!r}")
        if self.shape is not None and not isinstance(self.shape, GridShape):
            raise ValueError(f"非法 GridItem.shape：{self.shape!r}")
        if not isinstance(self.item_id, int) or isinstance(self.item_id, bool) or self.item_id < UNKNOWN_ITEM_ID:
            raise ValueError(f"非法 GridItem.item_id：{self.item_id!r}")
        if not isinstance(self.value, int) or isinstance(self.value, bool) or self.value < UNKNOWN_VALUE:
            raise ValueError(f"非法 GridItem.value：{self.value!r}")
        if not isinstance(self.quality, Quality):
            raise ValueError(f"非法 GridItem.quality：{self.quality!r}")
        if not isinstance(self.item_type, ItemType):
            raise ValueError(f"非法 GridItem.item_type：{self.item_type!r}")

        shape_known: bool = self.shape is not None
        pos_known: bool = self.pos is not None
        if shape_known != pos_known:
            raise ValueError("轮廓已知时 pos/shape 必须同时提供；未知时必须同时为 None")
        if shape_known:
            if self.display is not None:
                raise ValueError("轮廓已知时 display 必须为 None")
            if self.pos.row + self.shape.rows > GRID_ROWS or self.pos.col + self.shape.cols > GRID_COLS:
                raise ValueError("轮廓超出网格范围")
        else:
            if self.display is None:
                raise ValueError("轮廓未知时必须提供 display")

        has_known_info: bool = (
            self.item_id != UNKNOWN_ITEM_ID
            or self.value != UNKNOWN_VALUE
            or self.quality is not Quality.UNKNOWN
            or shape_known
            or self.item_type is not ItemType.UNKNOWN
        )
        if not has_known_info:
            raise ValueError("GridItem 至少要有一条已知属性")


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
class EstimationModelInput:
    """估计模型的完整输入快照（每次 forward 传入截至当前的全部信息）。

    ``round`` 为当前回合序号，范围 ``[1, 5]``。
    ``buff`` 是整场游戏的场地条件（不是单个藏品的属性），框架只收集该信息，
    具体如何影响价值由模型内部解释。
    ``system_estimate`` 为游戏右上角「当前估价」读数；未提供用
    ``UNKNOWN_SYSTEM_ESTIMATE``。框架只收集该读数，是否/如何用于校验由模型内部决定。
    """

    grid: list[GridItem]
    round: int
    infos: list[InfoObservation] = field(default_factory=list)
    buff: FieldBuff = FieldBuff.STANDARD
    system_estimate: int = UNKNOWN_SYSTEM_ESTIMATE

    def __post_init__(self) -> None:
        if (
            not isinstance(self.round, int)
            or isinstance(self.round, bool)
            or not MIN_ROUND <= self.round <= MAX_ROUND
        ):
            raise ValueError(f"非法 round：{self.round!r}，必须在 [{MIN_ROUND}, {MAX_ROUND}]")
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
class EstimationModelOutput:
    """估计模型输出。"""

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
