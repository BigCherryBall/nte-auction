"""候选出价的胜率 / 期望利润评估、排序与意图判定。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..budget import BudgetView
from .candidates import CandidateSet, CandidateSource
from .context import BiddingContext
from ..contracts import BiddingIntent
from .opponent import BidScenario
from ..value_view import ValueView


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    """单个候选的评估结果（全为确定性 Decimal）。"""

    bid: int
    sources: tuple[CandidateSource, ...]
    win_probability: Decimal
    expected_profit: Decimal
    loss_risk: Decimal


@dataclass(frozen=True, slots=True)
class SelectionResult:
    """最终出价、目的与可解释理由。"""

    bid_decision: int
    intent: BiddingIntent
    reason: str
    selected: CandidateEvaluation


def compute_win_probability(
    bid: int,
    factor: Decimal,
    scenarios: tuple[BidScenario, ...],
) -> Decimal:
    """严格比较 ``bid > factor × h``，用十进制避免二进制浮点误差。"""
    bid_decimal: Decimal = Decimal(bid)
    total: Decimal = Decimal(0)
    for scenario in scenarios:
        if bid_decimal > factor * Decimal(scenario.h):
            total += scenario.probability
    return total


def evaluate_candidates(
    candidate_set: CandidateSet,
    scenarios: tuple[BidScenario, ...],
    factor: Decimal,
    budget: BudgetView,
    value_view: ValueView,
) -> tuple[CandidateEvaluation, ...]:
    evaluations: list[CandidateEvaluation] = []
    for candidate in candidate_set.candidates:
        if not 1 <= candidate.bid <= budget.bid_cap:
            raise ValueError(f"候选出价越过预算范围：{candidate.bid}")
        win_probability: Decimal = compute_win_probability(
            candidate.bid, factor, scenarios
        )
        expected_profit: Decimal = (
            Decimal(budget.bid_cap - candidate.bid) * win_probability
        )
        loss_risk: Decimal = value_view.loss_probability(candidate.bid)
        evaluations.append(
            CandidateEvaluation(
                bid=candidate.bid,
                sources=candidate.sources,
                win_probability=win_probability,
                expected_profit=expected_profit,
                loss_risk=loss_risk,
            )
        )
    return tuple(evaluations)


def select_bid(
    candidate_set: CandidateSet,
    evaluations: tuple[CandidateEvaluation, ...],
    context: BiddingContext,
) -> SelectionResult:
    if not evaluations:
        raise ValueError("候选评估为空")
    by_bid: dict[int, CandidateEvaluation] = {}
    for evaluation in evaluations:
        by_bid[evaluation.bid] = evaluation

    positive: list[CandidateEvaluation] = [
        evaluation for evaluation in evaluations if evaluation.expected_profit > 0
    ]
    if positive:
        best: CandidateEvaluation = positive[0]
        for evaluation in positive[1:]:
            if _is_better(evaluation, best):
                best = evaluation
        intent: BiddingIntent
        reason: str
        stats: str = (
            f"胜率 {_format_probability(best.win_probability)}，"
            f"期望利润 {best.expected_profit:.0f}"
        )
        if CandidateSource.WAIT in best.sources:
            intent = BiddingIntent.WAIT
            reason = f"观望：维持上回合出价 {best.bid} 即为正期望利润最优（{stats}）"
        elif CandidateSource.STICK in best.sources:
            intent = BiddingIntent.STICK
            reason = f"黏人：Pm+1={best.bid} 即为正期望利润最优（{stats}）"
        elif (
            context.has_own_previous_bid
            and best.bid < context.own_previous_bid
        ):
            intent = BiddingIntent.DECOY
            reason = (
                f"装糖：自然低价候选 {best.bid} 低于上回合出价 "
                f"{context.own_previous_bid}（{stats}）"
            )
        else:
            intent = BiddingIntent.WIN
            reason = f"拿下：期望利润最优候选 {best.bid}（{stats}）"
        return SelectionResult(
            bid_decision=best.bid,
            intent=intent,
            reason=reason,
            selected=best,
        )

    if candidate_set.stick.available:
        selected: CandidateEvaluation = by_bid[candidate_set.stick.price]
        reason = (
            f"黏人：无正期望利润候选，按 Pm+1={candidate_set.stick.price} 出价"
            f"（Pm={context.previous_max_bid}）"
        )
        return SelectionResult(
            bid_decision=selected.bid,
            intent=BiddingIntent.STICK,
            reason=reason,
            selected=selected,
        )

    selected = by_bid[candidate_set.wait_price]
    wait_reason: str
    if not candidate_set.wait_from_previous_bid:
        if context.round_no == 1:
            wait_reason = (
                "观望：R1 无上回合出价，无正期望利润候选，取最小合法出价 1"
            )
        else:
            wait_reason = "观望：无有效上回合出价，无正期望利润候选，取最小合法出价 1"
    elif candidate_set.wait_price < context.own_previous_bid:
        wait_reason = (
            f"观望：无正期望利润候选；上回合出价 {context.own_previous_bid} "
            f"超过出价上限，取 {candidate_set.wait_price}"
        )
    else:
        wait_reason = (
            f"观望：无正期望利润候选，维持上回合出价 {candidate_set.wait_price}"
        )
    return SelectionResult(
        bid_decision=selected.bid,
        intent=BiddingIntent.WAIT,
        reason=wait_reason,
        selected=selected,
    )


def _is_better(candidate: CandidateEvaluation, incumbent: CandidateEvaluation) -> bool:
    """期望利润更高优先；平手时更低出价，再看风险近似更低。"""
    if candidate.expected_profit != incumbent.expected_profit:
        return candidate.expected_profit > incumbent.expected_profit
    if candidate.bid != incumbent.bid:
        return candidate.bid < incumbent.bid
    return candidate.loss_risk < incumbent.loss_risk


def _format_probability(probability: Decimal) -> str:
    return f"{probability * Decimal(100):.1f}%"
