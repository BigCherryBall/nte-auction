"""只读查询的筛选条件、分页与摘要值对象。

这些类型只描述“对局数据”页的查询输入/输出，不参与写入，也不依赖 SQLite。
时间一律为带时区的 ``datetime``，筛选区间为闭区间。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from nte_auction.domain.enums import BoxType, GameEndKind, GameResult, Venue
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff

from .codecs import MAX_SQLITE_INT, MIN_SQLITE_INT

DEFAULT_PAGE_SIZE: int = 100
MAX_PAGE_SIZE: int = 500


class HistoryOutcome(Enum):
    """历史列表的“胜负/退出”合并筛选值；退出与正常结算互斥。"""

    SELF_WON = "self_won"
    OTHER_WON = "other_won"
    NO_SALE = "no_sale"
    EXITED = "exited"

    @property
    def is_settled(self) -> bool:
        return self is not HistoryOutcome.EXITED


@dataclass(frozen=True, slots=True)
class IntRange:
    """闭区间整数筛选；默认不设上下界，``0`` 是合法边界值。"""

    lower: int = 0
    upper: int = 0
    has_lower: bool = False
    has_upper: bool = False

    def __post_init__(self) -> None:
        for name, value in (("lower", self.lower), ("upper", self.upper)):
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"IntRange.{name} 必须是 int：{value!r}")
        for name, value in (
            ("has_lower", self.has_lower),
            ("has_upper", self.has_upper),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"IntRange.{name} 必须是 bool")
        if self.has_lower and self.has_upper and self.lower > self.upper:
            raise ValueError("IntRange.lower 不能大于 upper")
        if self.has_lower and not MIN_SQLITE_INT <= self.lower <= MAX_SQLITE_INT:
            raise ValueError(
                f"IntRange.lower 超出 SQLite signed 64-bit 范围：{self.lower!r}"
            )
        if self.has_upper and not MIN_SQLITE_INT <= self.upper <= MAX_SQLITE_INT:
            raise ValueError(
                f"IntRange.upper 超出 SQLite signed 64-bit 范围：{self.upper!r}"
            )

    @classmethod
    def all(cls) -> IntRange:
        return cls()

    @classmethod
    def between(cls, lower: int, upper: int) -> IntRange:
        return cls(
            lower=lower,
            upper=upper,
            has_lower=True,
            has_upper=True,
        )

    @classmethod
    def at_least(cls, lower: int) -> IntRange:
        return cls(lower=lower, has_lower=True)

    @classmethod
    def at_most(cls, upper: int) -> IntRange:
        return cls(upper=upper, has_upper=True)


@dataclass(frozen=True, slots=True)
class GameSettlement:
    """列表摘要中的结算字段；退出局没有本对象。"""

    result: GameResult
    winner_name: str
    deal_price: int
    actual_value: int
    profit_loss: int
    bonus: int

    def __post_init__(self) -> None:
        if not isinstance(self.result, GameResult):
            raise ValueError(f"非法 GameSettlement.result：{self.result!r}")
        if not isinstance(self.winner_name, str):
            raise ValueError("GameSettlement.winner_name 必须是 str")
        _ensure_non_negative_int("deal_price", self.deal_price)
        _ensure_non_negative_int("actual_value", self.actual_value)
        _ensure_int("profit_loss", self.profit_loss)
        _ensure_non_negative_int("bonus", self.bonus)
        if self.result is GameResult.NO_SALE and self.winner_name:
            raise ValueError("流拍时 winner_name 必须为空")
        if self.result is not GameResult.NO_SALE and not self.winner_name:
            raise ValueError("有胜者时 winner_name 不能为空")


@dataclass(frozen=True, slots=True)
class GameSummary:
    """“对局数据”列表的一行；完整回合与动作见 ``SqliteGameStore.get_game``。"""

    game_id: str
    run_id: str
    game_index: int
    started_at: datetime
    finished_at: datetime
    venue: Venue
    assistant: AssistantRole
    box: BoxType | None
    buff: FieldBuff | None
    valuation_model_id: str
    valuation_config: str
    bidding_model_id: str
    outcome: HistoryOutcome
    settlement: GameSettlement | None
    round_count: int

    def __post_init__(self) -> None:
        for name, value in (
            ("GameSummary.game_id", self.game_id),
            ("GameSummary.run_id", self.run_id),
            ("GameSummary.valuation_model_id", self.valuation_model_id),
            ("GameSummary.valuation_config", self.valuation_config),
            ("GameSummary.bidding_model_id", self.bidding_model_id),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} 必须是非空 str：{value!r}")
        if (
            not isinstance(self.game_index, int)
            or isinstance(self.game_index, bool)
            or self.game_index < 1
        ):
            raise ValueError(f"GameSummary.game_index 必须是正整数：{self.game_index!r}")
        _ensure_aware_datetime("GameSummary.started_at", self.started_at)
        _ensure_aware_datetime("GameSummary.finished_at", self.finished_at)
        if self.finished_at < self.started_at:
            raise ValueError("GameSummary.finished_at 不能早于 started_at")
        if not isinstance(self.venue, Venue):
            raise ValueError(f"非法 GameSummary.venue：{self.venue!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 GameSummary.assistant：{self.assistant!r}")
        if self.box is not None and not isinstance(self.box, BoxType):
            raise ValueError(f"非法 GameSummary.box：{self.box!r}")
        if self.buff is not None and not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 GameSummary.buff：{self.buff!r}")
        if not isinstance(self.outcome, HistoryOutcome):
            raise ValueError(f"非法 GameSummary.outcome：{self.outcome!r}")
        if not isinstance(self.round_count, int) or isinstance(self.round_count, bool):
            raise ValueError("GameSummary.round_count 必须是 int")
        if not 1 <= self.round_count <= 6:
            raise ValueError(f"GameSummary.round_count 必须在 1..6：{self.round_count}")
        if self.settlement is not None and not isinstance(
            self.settlement, GameSettlement
        ):
            raise ValueError("GameSummary.settlement 必须是 GameSettlement 或 None")
        if self.outcome is HistoryOutcome.EXITED:
            if self.settlement is not None:
                raise ValueError("退出局摘要不能带 settlement")
        else:
            if self.settlement is None:
                raise ValueError("已结算摘要必须带 settlement")
            if self.settlement.result.value != self.outcome.value:
                raise ValueError("GameSummary.outcome 与 settlement.result 不一致")

    @property
    def is_complete(self) -> bool:
        return self.outcome is not HistoryOutcome.EXITED

    @property
    def end_kind(self) -> GameEndKind:
        if self.outcome is HistoryOutcome.EXITED:
            return GameEndKind.EXITED
        return GameEndKind.SETTLED

    @property
    def result(self) -> GameResult | None:
        if self.settlement is None:
            return None
        return self.settlement.result


@dataclass(frozen=True, slots=True)
class GameFilter:
    """历史筛选；字段为 ``None`` 表示不限制，多个条件按 AND 组合。

    ``box`` / ``buff`` 的 ``None`` 表示不筛选；当前接口不支持只筛“未识别”。
    成交价/实际价值/收益区间只要不是 ``None``（包括 ``IntRange.all()``）就只命中
    正常结算局；退出局的 NULL 不参与比较。要包含退出局时不要传金额范围。
    """

    started_from: datetime | None = None
    started_to: datetime | None = None
    finished_from: datetime | None = None
    finished_to: datetime | None = None
    venue: Venue | None = None
    assistant: AssistantRole | None = None
    box: BoxType | None = None
    buff: FieldBuff | None = None
    valuation_model_id: str | None = None
    valuation_config: str | None = None
    bidding_model_id: str | None = None
    outcome: HistoryOutcome | None = None
    deal_price: IntRange | None = None
    actual_value: IntRange | None = None
    profit_loss: IntRange | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("started_from", self.started_from),
            ("started_to", self.started_to),
            ("finished_from", self.finished_from),
            ("finished_to", self.finished_to),
        ):
            if value is not None:
                _ensure_aware_datetime(f"GameFilter.{name}", value)
        if (
            self.started_from is not None
            and self.started_to is not None
            and self.started_from > self.started_to
        ):
            raise ValueError("GameFilter.started_from 不能晚于 started_to")
        if (
            self.finished_from is not None
            and self.finished_to is not None
            and self.finished_from > self.finished_to
        ):
            raise ValueError("GameFilter.finished_from 不能晚于 finished_to")
        if self.venue is not None and not isinstance(self.venue, Venue):
            raise ValueError(f"非法 GameFilter.venue：{self.venue!r}")
        if self.assistant is not None and not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 GameFilter.assistant：{self.assistant!r}")
        if self.box is not None and not isinstance(self.box, BoxType):
            raise ValueError(f"非法 GameFilter.box：{self.box!r}")
        if self.buff is not None and not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 GameFilter.buff：{self.buff!r}")
        for name, value in (
            ("valuation_model_id", self.valuation_model_id),
            ("valuation_config", self.valuation_config),
            ("bidding_model_id", self.bidding_model_id),
        ):
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"GameFilter.{name} 必须是非空 str 或 None")
        if self.outcome is not None and not isinstance(self.outcome, HistoryOutcome):
            raise ValueError(f"非法 GameFilter.outcome：{self.outcome!r}")
        for name, value in (
            ("deal_price", self.deal_price),
            ("actual_value", self.actual_value),
            ("profit_loss", self.profit_loss),
        ):
            if value is not None and not isinstance(value, IntRange):
                raise ValueError(f"GameFilter.{name} 必须是 IntRange 或 None")


@dataclass(frozen=True, slots=True)
class GamePage:
    """按完成时间倒序的一页历史摘要。"""

    items: tuple[GameSummary, ...]
    total: int
    limit: int
    offset: int

    def __post_init__(self) -> None:
        if not isinstance(self.items, tuple):
            raise ValueError("GamePage.items 必须是 tuple")
        for item in self.items:
            if not isinstance(item, GameSummary):
                raise ValueError("GamePage.items 元素必须是 GameSummary")
        for name, value in (
            ("total", self.total),
            ("limit", self.limit),
            ("offset", self.offset),
        ):
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"GamePage.{name} 必须是 int")
        if self.total < 0:
            raise ValueError("GamePage.total 不能为负")
        if not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise ValueError(f"GamePage.limit 必须在 1..{MAX_PAGE_SIZE}")
        if self.offset < 0:
            raise ValueError("GamePage.offset 不能为负")
        if len(self.items) > self.total:
            raise ValueError("GamePage.items 数量不能超过 total")


@dataclass(frozen=True, slots=True)
class ItemOccurrence:
    """正常结算局最终真值网格中的藏品出现次数（``item_id=0`` 已排除）。

    ``occurrence_count``：同一局重复出现分别计数；``game_count``：涉及的不同局数。
    只来自 ``game_items``（NO_SALE 有真值也计入；EXITED 无真值不贡献）。
    """

    item_id: int
    occurrence_count: int
    game_count: int

    def __post_init__(self) -> None:
        for name, value in (
            ("item_id", self.item_id),
            ("occurrence_count", self.occurrence_count),
            ("game_count", self.game_count),
        ):
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"ItemOccurrence.{name} 必须是 int")
        if self.item_id < 1:
            raise ValueError("ItemOccurrence.item_id 必须 >= 1")
        if self.game_count < 1:
            raise ValueError("ItemOccurrence.game_count 必须 >= 1")
        if self.occurrence_count < self.game_count:
            raise ValueError("ItemOccurrence.occurrence_count 不能小于 game_count")


def _ensure_aware_datetime(name: str, value: datetime) -> None:
    if not isinstance(value, datetime):
        raise ValueError(f"{name} 必须是 datetime：{value!r}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须带时区：{value!r}")


def _ensure_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int：{value!r}")


def _ensure_non_negative_int(name: str, value: int) -> None:
    _ensure_int(name, value)
    if value < 0:
        raise ValueError(f"{name} 不能为负：{value!r}")
