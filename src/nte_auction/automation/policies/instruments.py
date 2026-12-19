"""每回合道具分支选择纯策略（最多一件、R6 禁用、已用项不重复）。"""

from __future__ import annotations

from collections.abc import Collection

from nte_auction.domain.config import InstrumentPolicy
from nte_auction.domain.decisions import ConditionEvaluation, InstrumentDecision
from nte_auction.domain.enums import (
    InstrumentBranch,
    InstrumentId,
    InstrumentPolicyMode,
    InstrumentSkipReason,
)
from nte_auction.domain.observations import RoundObservation

from .conditions import evaluate_conditions


def decide_instrument(
    policy: InstrumentPolicy,
    *,
    round_no: int,
    previous: RoundObservation | None,
    used_ids: Collection[InstrumentId],
) -> InstrumentDecision:
    """按策略与历史选择本回合最多一件未使用仪器。

    本函数只做选择，不发动作；“发出过但未确认”的仪器也应由调用方放进
    ``used_ids``，从而不会在后续回合再次选择。第 6 回合无论策略如何都
    不会选中仪器。
    """
    if not isinstance(policy, InstrumentPolicy):
        raise ValueError("policy 必须是 InstrumentPolicy")
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= 6
    ):
        raise ValueError(f"非法 round_no：{round_no!r}")
    if previous is not None and previous.round_no != round_no - 1:
        raise ValueError("previous 必须是上一回合快照")

    conditions: ConditionEvaluation | None = None
    if policy.mode is InstrumentPolicyMode.CONDITIONAL:
        conditions = evaluate_conditions(
            policy,
            round_no=round_no,
            previous=previous,
        )
    if round_no == 6:
        return InstrumentDecision(
            round_no=round_no,
            mode=policy.mode,
            branch=InstrumentBranch.NONE,
            chosen=None,
            skip_reason=InstrumentSkipReason.ROUND_SIX_FORBIDDEN,
            conditions=conditions,
        )
    if policy.mode is InstrumentPolicyMode.NONE:
        return InstrumentDecision(
            round_no=round_no,
            mode=policy.mode,
            branch=InstrumentBranch.NONE,
            chosen=None,
            skip_reason=InstrumentSkipReason.POLICY_DISABLED,
            conditions=None,
        )
    if policy.mode is InstrumentPolicyMode.DIRECT:
        chosen: InstrumentId | None = _first_unused(policy.primary_order, used_ids)
        return InstrumentDecision(
            round_no=round_no,
            mode=policy.mode,
            branch=InstrumentBranch.PRIMARY,
            chosen=chosen,
            skip_reason=(
                None if chosen is not None else InstrumentSkipReason.PRIMARY_EXHAUSTED
            ),
            conditions=None,
        )

    if conditions is None:
        raise RuntimeError("条件策略缺少评估结果")
    if conditions.satisfied:
        branch: InstrumentBranch = InstrumentBranch.PRIMARY
        order: tuple[InstrumentId, ...] = policy.primary_order
        skip: InstrumentSkipReason = InstrumentSkipReason.PRIMARY_EXHAUSTED
    else:
        branch = InstrumentBranch.FALLBACK
        order = policy.fallback_order
        skip = InstrumentSkipReason.FALLBACK_EXHAUSTED
    chosen = _first_unused(order, used_ids)
    return InstrumentDecision(
        round_no=round_no,
        mode=policy.mode,
        branch=branch,
        chosen=chosen,
        skip_reason=None if chosen is not None else skip,
        conditions=conditions,
    )


def _first_unused(
    order: tuple[InstrumentId, ...],
    used_ids: Collection[InstrumentId],
) -> InstrumentId | None:
    for instrument in order:
        if instrument not in used_ids:
            return instrument
    return None
