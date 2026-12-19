"""候选出价生成：拿下阈值、预算边界、观望与黏人。

第一版不额外构造固定降幅的“装糖”候选；统一候选评估自然选中的低价候选
在 selection 阶段按行为标记为 DECOY。所有候选均满足 ``1 <= b <= bid_cap``。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from enum import Enum

from ..budget import BudgetView
from .context import BiddingContext
from .opponent import BidScenario
from ..value_view import ValueView


class CandidateSource(Enum):
    """候选来源（用于意图判定与调试，不直接作为输出）。"""

    WIN_THRESHOLD = "win_threshold"
    BID_CAP = "bid_cap"
    WAIT = "wait"
    STICK = "stick"


@dataclass(frozen=True, slots=True)
class BidCandidate:
    bid: int
    sources: tuple[CandidateSource, ...]


@dataclass(frozen=True, slots=True)
class StickOpportunity:
    available: bool
    price: int = 0


@dataclass(frozen=True, slots=True)
class CandidateSet:
    candidates: tuple[BidCandidate, ...]
    wait_price: int
    wait_from_previous_bid: bool
    stick: StickOpportunity


def build_candidates(
    context: BiddingContext,
    value_view: ValueView,
    budget: BudgetView,
    scenarios: tuple[BidScenario, ...],
) -> CandidateSet:
    bid_cap: int = budget.bid_cap
    source_map: dict[int, list[CandidateSource]] = {}

    # 拿下：每个 H 场景的严格大于目标价。
    for scenario in scenarios:
        factor_price: Decimal = context.factor * Decimal(scenario.h)
        threshold: int = (
            int(factor_price.to_integral_value(rounding=ROUND_FLOOR)) + 1
        )
        if 1 <= threshold <= bid_cap:
            _add_source(source_map, threshold, CandidateSource.WIN_THRESHOLD)

    # 预算边界候选（期望利润为 0，仅作硬上限边界参与统一评估）。
    _add_source(source_map, bid_cap, CandidateSource.BID_CAP)

    # 观望：保持上回合实际出价；无有效值时取 1；上回合价超过预算上限时压到上限。
    wait_from_previous_bid: bool = context.has_own_previous_bid
    wait_price: int
    if wait_from_previous_bid:
        wait_price = context.own_previous_bid
        if wait_price > bid_cap:
            wait_price = bid_cap
        if wait_price < 1:
            wait_price = 1
    else:
        wait_price = 1
    _add_source(source_map, wait_price, CandidateSource.WAIT)

    stick: StickOpportunity = find_stick_opportunity(context, value_view, budget)
    if stick.available:
        _add_source(source_map, stick.price, CandidateSource.STICK)

    candidates: list[BidCandidate] = []
    for bid in sorted(source_map):
        candidates.append(
            BidCandidate(bid=bid, sources=tuple(source_map[bid]))
        )
    return CandidateSet(
        candidates=tuple(candidates),
        wait_price=wait_price,
        wait_from_previous_bid=wait_from_previous_bid,
        stick=stick,
    )


def find_stick_opportunity(
    context: BiddingContext,
    value_view: ValueView,
    budget: BudgetView,
) -> StickOpportunity:
    """黏人：mean < Pm×factor < p90，且我上回合出价 < Pm，候选价 Pm+1。"""
    if context.is_dark or context.myself.has_exited:
        return StickOpportunity(available=False)
    if not context.has_own_previous_bid:
        return StickOpportunity(available=False)
    pm: int = context.previous_max_bid
    if pm <= 0 or context.own_previous_bid >= pm:
        return StickOpportunity(available=False)
    implied_price: Decimal = Decimal(pm) * context.factor
    if not (
        Decimal(value_view.mean) < implied_price < Decimal(value_view.potential_price)
    ):
        return StickOpportunity(available=False)
    price: int = pm + 1
    if price > budget.bid_cap or price < 1:
        return StickOpportunity(available=False)
    return StickOpportunity(available=True, price=price)


def _add_source(
    source_map: dict[int, list[CandidateSource]],
    bid: int,
    source: CandidateSource,
) -> None:
    sources: list[CandidateSource] = source_map.get(bid, [])
    if source not in sources:
        sources.append(source)
    source_map[bid] = sources
