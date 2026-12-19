"""最终出价安全门纯策略：原值 → 回合/重复/资产/时间检查 → FinalBidPlan。"""

from __future__ import annotations

from nte_auction.domain.decisions import FinalBidPlan
from nte_auction.domain.enums import BidGateRejection


def plan_final_bid(
    *,
    original_bid: int,
    assets: int,
    round_no: int,
    observed_round_no: int,
    already_attempted: bool,
    has_time: bool,
) -> FinalBidPlan:
    """构造最终出价计划；任何拒绝都返回 ``allowed=False`` 与明确原因。

    检查顺序：回合一致 → 本回合未尝试过 → 模型原值合法 → 资产足够 →
    剩余时间充足。模型原值大于资产时显式截断到资产，并记录
    ``clamped_by_assets=True``；资产为 0 或无法出价时拒绝而不是交给游戏截断。
    """
    if not isinstance(original_bid, int) or isinstance(original_bid, bool):
        raise ValueError("original_bid 必须是 int")
    if (
        not isinstance(assets, int)
        or isinstance(assets, bool)
        or assets < 0
    ):
        raise ValueError("assets 必须是非负 int")
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= 6
    ):
        raise ValueError(f"非法 round_no：{round_no!r}")
    if not isinstance(observed_round_no, int) or isinstance(
        observed_round_no, bool
    ):
        raise ValueError("observed_round_no 必须是 int")
    if not isinstance(already_attempted, bool) or not isinstance(has_time, bool):
        raise ValueError("already_attempted/has_time 必须是 bool")

    rejection: BidGateRejection | None
    if observed_round_no != round_no:
        rejection = BidGateRejection.STALE_ROUND
    elif already_attempted:
        rejection = BidGateRejection.ALREADY_ATTEMPTED
    elif original_bid < 1:
        rejection = BidGateRejection.INVALID_ORIGINAL_BID
    elif assets < 1:
        rejection = BidGateRejection.NO_ASSETS
    elif not has_time:
        rejection = BidGateRejection.INSUFFICIENT_TIME
    else:
        rejection = None

    if rejection is not None:
        return FinalBidPlan(
            round_no=round_no,
            original_bid=original_bid,
            assets=assets,
            final_bid=0,
            allowed=False,
            clamped_by_assets=False,
            rejection=rejection,
        )
    final_bid: int = min(original_bid, assets)
    return FinalBidPlan(
        round_no=round_no,
        original_bid=original_bid,
        assets=assets,
        final_bid=final_bid,
        allowed=True,
        clamped_by_assets=original_bid > assets,
        rejection=None,
    )
