"""退出策略纯判定：NEVER / 模型建议 / 每回合系统估价阈值。"""

from __future__ import annotations

from collections.abc import Sequence

from nte_auction.domain.decisions import ExitDecision
from nte_auction.domain.enums import ExitDecisionReason, ExitStrategy


def decide_exit(
    *,
    strategy: ExitStrategy,
    round_no: int,
    suggest_exit: bool,
    system_estimate: int,
    thresholds: Sequence[int],
) -> ExitDecision:
    """产生唯一的 ``exit_decision``。

    - ``NEVER`` 恒为假，即使模型建议退出；
    - ``MODEL_SUGGESTION`` 直接取模型的 ``suggest_exit``；
    - ``THRESHOLD_PER_ROUND`` 用严格小于比较；阈值 0 或系统估价 0（未知）
      都不触发退出，模型建议不影响该模式。
    """
    if not isinstance(strategy, ExitStrategy):
        raise ValueError("strategy 必须是 ExitStrategy")
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= 6
    ):
        raise ValueError(f"非法 round_no：{round_no!r}")
    if not isinstance(suggest_exit, bool):
        raise ValueError("suggest_exit 必须是 bool")
    if (
        not isinstance(system_estimate, int)
        or isinstance(system_estimate, bool)
        or system_estimate < 0
    ):
        raise ValueError("system_estimate 必须是非负 int")
    if len(thresholds) != 6:
        raise ValueError("thresholds 必须包含 6 个回合")
    threshold: int = thresholds[round_no - 1]
    if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 0:
        raise ValueError("当前回合 threshold 必须是非负 int")

    if strategy is ExitStrategy.NEVER:
        return ExitDecision(
            round_no=round_no,
            strategy=strategy,
            suggest_exit=suggest_exit,
            system_estimate=system_estimate,
            threshold=threshold,
            requested=False,
            reason=ExitDecisionReason.POLICY_NEVER,
        )
    if strategy is ExitStrategy.MODEL_SUGGESTION:
        return ExitDecision(
            round_no=round_no,
            strategy=strategy,
            suggest_exit=suggest_exit,
            system_estimate=system_estimate,
            threshold=threshold,
            requested=suggest_exit,
            reason=(
                ExitDecisionReason.MODEL_SUGGESTED
                if suggest_exit
                else ExitDecisionReason.MODEL_DECLINED
            ),
        )
    if threshold == 0:
        return ExitDecision(
            round_no=round_no,
            strategy=strategy,
            suggest_exit=suggest_exit,
            system_estimate=system_estimate,
            threshold=threshold,
            requested=False,
            reason=ExitDecisionReason.THRESHOLD_DISABLED,
        )
    if system_estimate == 0:
        return ExitDecision(
            round_no=round_no,
            strategy=strategy,
            suggest_exit=suggest_exit,
            system_estimate=system_estimate,
            threshold=threshold,
            requested=False,
            reason=ExitDecisionReason.ESTIMATE_UNKNOWN,
        )
    requested: bool = system_estimate < threshold
    return ExitDecision(
        round_no=round_no,
        strategy=strategy,
        suggest_exit=suggest_exit,
        system_estimate=system_estimate,
        threshold=threshold,
        requested=requested,
        reason=(
            ExitDecisionReason.THRESHOLD_TRIGGERED
            if requested
            else ExitDecisionReason.THRESHOLD_NOT_MET
        ),
    )
