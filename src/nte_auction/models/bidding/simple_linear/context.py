"""出价输入上下文解析：回合、历史出价/名次、Pm 与 street_price。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import Reliability

from ..contracts import BiddingModelInput, Player


@dataclass(frozen=True, slots=True)
class BiddingContext:
    """从完整输入解析出的只读上下文。"""

    round_no: int
    factor: Decimal
    buff: FieldBuff
    is_dark: bool
    players: tuple[Player, ...]
    myself: Player
    own_previous_bid: int
    has_own_previous_bid: bool
    previous_max_bid: int
    previous_other_max_bid: int
    has_previous_other_bid: bool
    system_estimate: int
    grid_total_estimate: int
    known_value: int
    unknown_expected_value: int
    reliability: Reliability
    high_value_item_ids: tuple[int, ...]

    @property
    def completed_rounds(self) -> int:
        return self.round_no - 1


def build_context(model_input: BiddingModelInput) -> BiddingContext:
    """按 buff 解释已完成回合历史；天黑了时对手历史是名次而不是价格。"""
    myself: Player = _find_myself(model_input.players)
    is_dark: bool = model_input.buff is FieldBuff.DARK
    own_previous_bid: int = 0
    has_own_previous_bid: bool = False
    previous_max_bid: int = 0
    previous_other_max_bid: int = 0
    has_previous_other_bid: bool = False

    previous_index: int = model_input.round - 2
    if previous_index >= 0:
        own_bid: int = model_input.own_bidding_history[previous_index]
        if own_bid > 0:
            own_previous_bid = own_bid
            has_own_previous_bid = True
        if not is_dark:
            previous_max_bid, previous_other_max_bid, has_previous_other_bid = (
                _parse_normal_previous_round(
                    model_input.players,
                    previous_index,
                    myself,
                    own_bid,
                )
            )

    return BiddingContext(
        round_no=model_input.round,
        factor=Decimal(str(model_input.factor)),
        buff=model_input.buff,
        is_dark=is_dark,
        players=model_input.players,
        myself=myself,
        own_previous_bid=own_previous_bid,
        has_own_previous_bid=has_own_previous_bid,
        previous_max_bid=previous_max_bid,
        previous_other_max_bid=previous_other_max_bid,
        has_previous_other_bid=has_previous_other_bid,
        system_estimate=model_input.system_estimate,
        grid_total_estimate=model_input.grid_total_estimate,
        known_value=model_input.known_value,
        unknown_expected_value=model_input.unknown_expected_value,
        reliability=model_input.reliability,
        high_value_item_ids=model_input.high_value_item_ids,
    )


def _find_myself(players: tuple[Player, ...]) -> Player:
    for player in players:
        if player.is_myself:
            return player
    raise ValueError("players 中没有 is_myself=True 的玩家")


def _parse_normal_previous_round(
    players: tuple[Player, ...],
    previous_index: int,
    myself: Player,
    own_bid: int,
) -> tuple[int, int, bool]:
    """返回 (Pm, 其他未退出玩家最高价 street_price, street_price 是否可用)。"""
    highest: int = 0
    other_highest: int = 0
    has_other: bool = False
    for player in players:
        if player.has_exited:
            continue
        if player.is_myself:
            bid: int = own_bid
        else:
            bid = player.bidding_history[previous_index]
        if bid <= 0:
            continue
        if bid > highest:
            highest = bid
        if player is not myself:
            if not has_other or bid > other_highest:
                other_highest = bid
            has_other = True
    return highest, other_highest, has_other
