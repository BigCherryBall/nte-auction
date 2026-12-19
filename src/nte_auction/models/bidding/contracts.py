"""出价模型的数据契约（角色、意图、玩家、输入/输出）。

约定：
- 所有固定长度历史字段长度均为 ``MAX_ROUND``（6），索引 ``round - 1`` 对应 R1~R6；
- ``bidding_history`` 只表示已发生的回合：当前/未来回合占位 0；已完成回合中 0 表示退出；
- 非 ``天黑了`` 时 ``bidding_history`` 是出价金额；``天黑了`` 时是名次（0..4，可并列）；
- ``own_bidding_history`` 始终是本人实际出价金额，不受 ``天黑了`` 影响；
- 角色、仪器字段第一版仅保留，不参与计算。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from nte_auction.models.contracts import MAX_ROUND, MIN_ROUND, FieldBuff
from nte_auction.models.valuation.contracts import Reliability, ValueDistribution

from .budget import BudgetRule


class AssistantRole(Enum):
    """竞拍帮手（角色）枚举。"""

    ADLER = "阿德勒"
    HANIYA = "哈尼娅"
    JIUYUAN = "九原"
    XIAOZHI = "小吱"
    HASOER = "哈索尔"
    EDGAR = "埃德嘉"
    DAFUTIER = "达芙蒂尔"
    XUN = "浔"
    HEIYU = "黑羽"
    UNKNOWN = "未知"


class BiddingIntent(Enum):
    """出价目的。"""

    WIN = "win"
    STICK = "stick"
    DECOY = "decoy"
    WAIT = "wait"
    ESTIMATE_RATIO = "estimate_ratio"
    FALLBACK = "fallback"


@dataclass(frozen=True, slots=True)
class Player:
    """一名玩家（含自己），按楼层 1~4 排列。"""

    name: str
    assistant: AssistantRole
    is_myself: bool
    has_exited: bool
    bidding_history: tuple[int, ...]
    instrument_history: tuple[int, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise ValueError(f"非法 Player.name：{self.name!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 Player.assistant：{self.assistant!r}")
        _ensure_bool("Player.is_myself", self.is_myself)
        _ensure_bool("Player.has_exited", self.has_exited)
        _ensure_history("Player.bidding_history", self.bidding_history)
        _ensure_history("Player.instrument_history", self.instrument_history)


@dataclass(slots=True)
class BiddingModelInput:
    """出价模型的完整输入快照（每次 forward 传入截至当前的全部信息）。"""

    round: int
    factor: float
    value_distribution: ValueDistribution
    system_estimate: int
    players: tuple[Player, ...]
    buff: FieldBuff
    high_value_item_ids: tuple[int, ...]
    budget_rule: BudgetRule
    own_bidding_history: tuple[int, ...]
    grid_total_estimate: int
    known_value: int
    unknown_expected_value: int
    reliability: Reliability

    def __post_init__(self) -> None:
        if (
            not isinstance(self.round, int)
            or isinstance(self.round, bool)
            or not MIN_ROUND <= self.round <= MAX_ROUND
        ):
            raise ValueError(
                f"非法 round：{self.round!r}，必须在 [{MIN_ROUND}, {MAX_ROUND}]"
            )
        if not isinstance(self.factor, float):
            raise ValueError(f"factor 必须是 float：{self.factor!r}")
        if not math.isfinite(self.factor) or self.factor <= 0.0:
            raise ValueError(f"factor 必须是有限正浮点数：{self.factor!r}")
        if not isinstance(self.value_distribution, ValueDistribution):
            raise ValueError("value_distribution 必须是 ValueDistribution")
        _ensure_int("system_estimate", self.system_estimate, 0)

        if not isinstance(self.players, tuple) or len(self.players) != 4:
            raise ValueError(f"players 必须是长度为 4 的 tuple：{self.players!r}")
        myself_count: int = 0
        for player in self.players:
            if not isinstance(player, Player):
                raise ValueError(f"players 元素必须是 Player：{player!r}")
            if player.is_myself:
                myself_count += 1
        if myself_count != 1:
            raise ValueError(f"players 必须恰好包含 1 名 is_myself=True 的玩家：{myself_count}")

        if not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 buff：{self.buff!r}")
        if not isinstance(self.high_value_item_ids, tuple):
            raise ValueError("high_value_item_ids 必须是 tuple")
        for item_id in self.high_value_item_ids:
            _ensure_int("high_value_item_ids 元素", item_id, 1)
        if not isinstance(self.budget_rule, BudgetRule):
            raise ValueError(f"budget_rule 必须是 BudgetRule：{self.budget_rule!r}")
        if not isinstance(self.own_bidding_history, tuple):
            raise ValueError("own_bidding_history 必须是 tuple")
        _ensure_history("own_bidding_history", self.own_bidding_history)

        _ensure_int("grid_total_estimate", self.grid_total_estimate, 0)
        _ensure_int("known_value", self.known_value, 0)
        _ensure_int("unknown_expected_value", self.unknown_expected_value, 0)
        if not isinstance(self.reliability, Reliability):
            raise ValueError(f"非法 reliability：{self.reliability!r}")

        # 当前/未来回合是占位 0；已完成回合按 buff 解释。
        for index in range(self.round - 1, MAX_ROUND):
            if self.own_bidding_history[index] != 0:
                raise ValueError(
                    f"own_bidding_history[{index}] 是当前/未来回合占位，必须为 0"
                )
            for player in self.players:
                if player.bidding_history[index] != 0:
                    raise ValueError(
                        f"Player.bidding_history[{index}] 是当前/未来回合占位，必须为 0"
                    )
                if player.instrument_history[index] != 0:
                    raise ValueError(
                        f"Player.instrument_history[{index}] 是当前/未来回合占位，必须为 0"
                    )
        if self.buff is FieldBuff.DARK:
            for player in self.players:
                for index in range(self.round - 1):
                    rank: int = player.bidding_history[index]
                    if rank > 4:
                        raise ValueError(
                            f"天黑了时 bidding_history 是名次（0..4），"
                            f"实际 Player({player.name}).bidding_history[{index}]={rank}"
                        )


@dataclass(frozen=True, slots=True)
class BiddingModelOutput:
    """出价模型输出；正常输出的 ``bid_decision`` 必须 ``>= 1``。"""

    bid_decision: int
    suggest_exit: bool
    intent: BiddingIntent = BiddingIntent.WAIT
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.bid_decision, int) or isinstance(self.bid_decision, bool):
            raise ValueError(f"bid_decision 必须是 int：{self.bid_decision!r}")
        if self.bid_decision < 1:
            raise ValueError(f"bid_decision 必须 >= 1：{self.bid_decision!r}")
        _ensure_bool("suggest_exit", self.suggest_exit)
        if not isinstance(self.intent, BiddingIntent):
            raise ValueError(f"非法 intent：{self.intent!r}")
        if not isinstance(self.reason, str):
            raise ValueError(f"reason 必须是 str：{self.reason!r}")


def _ensure_bool(name: str, value: bool) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{name} 必须是 bool：{value!r}")


def _ensure_int(name: str, value: int, minimum: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} 必须是 >= {minimum} 的 int：{value!r}")


def _ensure_history(name: str, history: tuple[int, ...]) -> None:
    if not isinstance(history, tuple):
        raise ValueError(f"{name} 必须是 tuple")
    if len(history) != MAX_ROUND:
        raise ValueError(f"{name} 长度必须为 {MAX_ROUND}：{len(history)}")
    for value in history:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{name} 元素必须是非负 int：{value!r}")
