"""退出建议（模型不执行退出，是否采用由编排层的 ExitPolicy 决定）。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from nte_auction.models.valuation.contracts import ValueDistribution

from .context import BiddingContext
from .settings import SimpleLinearSettings
from ..value_view import ValueView


@dataclass(frozen=True, slots=True)
class ExitAssessment:
    suggest_exit: bool
    reason: str
    conditions: tuple[str, ...] = ()


def evaluate_exit(
    context: BiddingContext,
    value_view: ValueView,
    settings: SimpleLinearSettings,
) -> ExitAssessment:
    """第一版退出建议：正常局且存在可用的其他玩家历史出价时按条件 A/B 判断。"""
    if context.is_dark:
        return ExitAssessment(
            suggest_exit=False,
            reason="天黑了不做价格型退出判断",
        )
    if not context.has_previous_other_bid:
        return ExitAssessment(
            suggest_exit=False,
            reason="没有其他玩家历史出价，不做退出判断",
        )

    distribution: ValueDistribution = value_view.distribution
    street_price: int = context.previous_other_max_bid
    condition_a: bool = (
        0 < context.grid_total_estimate < settings.exit_small_grid_max
        and distribution.mean < settings.exit_low_mean_max
        and street_price >= distribution.mean + settings.exit_street_premium
    )
    unknown_limit: Decimal = (
        Decimal(str(settings.exit_unknown_ratio)) * Decimal(distribution.mean)
    )
    condition_b: bool = street_price > distribution.mean and (
        Decimal(context.unknown_expected_value) <= unknown_limit
        or distribution.p90 <= street_price
    )

    conditions: list[str] = []
    if condition_a:
        conditions.append("A")
    if condition_b:
        conditions.append("B")
    if conditions:
        return ExitAssessment(
            suggest_exit=True,
            reason=f"满足退出条件 {'/'.join(conditions)}",
            conditions=tuple(conditions),
        )
    return ExitAssessment(
        suggest_exit=False,
        reason="未满足退出条件",
    )
