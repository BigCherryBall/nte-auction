"""新神经中枢的纯策略判定：道具条件/分支、退出策略、玩家退出合并、出价安全门。

这些策略不读屏、不发输入、不写账本；从已验证口径独立复制改写到 ``new_app``，
不导入旧 ``automation`` 包。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace

from nte_auction.domain.config import ConditionRule, InstrumentPolicy
from nte_auction.domain.decisions import (
    ConditionEvaluation,
    ConditionOutcome,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
)
from nte_auction.domain.enums import (
    BidGateRejection,
    ConditionCombinator,
    ConditionKind,
    ExitDecisionReason,
    ExitStrategy,
    InstrumentBranch,
    InstrumentId,
    InstrumentPolicyMode,
    InstrumentSkipReason,
)
from nte_auction.domain.observations import ReportObservation, RoundObservation
from nte_auction.models.bidding import Player
from nte_auction.models.catalog import Quality
from nte_auction.models.total_cells import estimate_total_cells, select_last_grid_item
from nte_auction.models.valuation.contracts import TotalCells


# ── 道具条件与分支 ───────────────────────────────────────────────────────────
def evaluate_conditions(
    policy: InstrumentPolicy,
    *,
    round_no: int,
    previous: RoundObservation | None,
) -> ConditionEvaluation:
    if not isinstance(policy, InstrumentPolicy):
        raise ValueError("policy 必须是 InstrumentPolicy")
    if policy.mode is not InstrumentPolicyMode.CONDITIONAL:
        raise ValueError("只有 CONDITIONAL 策略需要评估条件")
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= 6
    ):
        raise ValueError(f"非法 round_no：{round_no!r}")
    if previous is not None:
        if not isinstance(previous, RoundObservation):
            raise ValueError("previous 必须是 RoundObservation 或 None")
        if previous.round_no != round_no - 1:
            raise ValueError("条件只能使用上一回合的最终快照")

    if previous is None:
        outcomes: list[ConditionOutcome] = []
        for index, rule in enumerate(policy.conditions):
            outcomes.append(
                ConditionOutcome(
                    rule_index=index,
                    kind=rule.kind,
                    enabled=rule.enabled,
                    satisfied=False,
                )
            )
        return ConditionEvaluation(
            round_no=round_no,
            previous_round=0,
            combinator=policy.combinator,
            outcomes=tuple(outcomes),
            satisfied=False,
            total_cells=0,
            total_cells_precise=False,
        )

    total_cells: int
    precise: bool
    total_cells, precise = _resolve_total_cells(previous)
    outcomes = []
    for index, rule in enumerate(policy.conditions):
        if not rule.enabled:
            satisfied: bool = False
        else:
            satisfied = _rule_satisfied(rule, previous, total_cells)
        outcomes.append(
            ConditionOutcome(
                rule_index=index,
                kind=rule.kind,
                enabled=rule.enabled,
                satisfied=satisfied,
            )
        )
    active: list[ConditionOutcome] = [
        outcome for outcome in outcomes if outcome.enabled
    ]
    if not active:
        overall: bool = True
    elif policy.combinator is ConditionCombinator.ALL:
        overall = all(outcome.satisfied for outcome in active)
    else:
        overall = any(outcome.satisfied for outcome in active)
    return ConditionEvaluation(
        round_no=round_no,
        previous_round=previous.round_no,
        combinator=policy.combinator,
        outcomes=tuple(outcomes),
        satisfied=overall,
        total_cells=total_cells,
        total_cells_precise=precise,
    )


def _resolve_total_cells(previous: RoundObservation) -> tuple[int, bool]:
    exact_values: list[int] = []
    for info in previous.infos:
        if isinstance(info, TotalCells):
            exact_values.append(info.n)
    unique_exact: set[int] = set(exact_values)
    if len(unique_exact) == 1:
        return (next(iter(unique_exact)), True)
    if len(unique_exact) > 1:
        return (0, False)
    estimated: int = estimate_total_cells(select_last_grid_item(previous.grid))
    return (estimated, False)


def _rule_satisfied(
    rule: ConditionRule,
    previous: RoundObservation,
    total_cells: int,
) -> bool:
    if rule.kind is ConditionKind.SHAPE_EXISTS:
        if not rule.shapes:
            return True
        for item in previous.grid:
            if item.shape is not None and item.shape in rule.shapes:
                return True
        return False
    if rule.kind is ConditionKind.QUALITY_EXISTS:
        if not rule.qualities:
            return True
        for item in previous.grid:
            if item.quality is not Quality.UNKNOWN and item.quality in rule.qualities:
                return True
        return False
    if rule.kind is ConditionKind.BOX_IS:
        if rule.box is None:
            return True
        return previous.box is rule.box
    if rule.kind is ConditionKind.BUFF_IS:
        if rule.buff is None:
            return True
        return previous.buff is rule.buff
    if rule.kind is ConditionKind.SYSTEM_ESTIMATE_ABOVE:
        if rule.threshold == 0:
            return True
        if previous.system_estimate == 0:
            return False
        return previous.system_estimate > rule.threshold
    if rule.kind is ConditionKind.TOTAL_CELLS_ABOVE:
        if rule.threshold == 0:
            return True
        if total_cells == 0:
            return False
        return total_cells > rule.threshold
    raise ValueError(f"未知条件类型：{rule.kind!r}")


def decide_instrument(
    policy: InstrumentPolicy,
    *,
    round_no: int,
    previous: RoundObservation | None,
    used_ids: Collection[InstrumentId],
) -> InstrumentDecision:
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


# ── 退出策略 ────────────────────────────────────────────────────────────────
def decide_exit(
    *,
    strategy: ExitStrategy,
    round_no: int,
    suggest_exit: bool,
    system_estimate: int,
    thresholds: Sequence[int],
) -> ExitDecision:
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


# ── 玩家退出合并 ────────────────────────────────────────────────────────────
def effective_players(
    players: Sequence[Player],
    round_no: int,
    report: ReportObservation | None = None,
    known_exited_player_indices: Collection[int] = (),
) -> tuple[Player, ...]:
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= 6
    ):
        raise ValueError(f"非法 round_no：{round_no!r}")
    if report is not None and not isinstance(report, ReportObservation):
        raise ValueError("report 必须是 ReportObservation 或 None")
    for index in known_exited_player_indices:
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or not 0 <= index < len(players)
        ):
            raise ValueError(f"非法 known_exited_player_indices：{index!r}")
    known_exited: set[int] = set(known_exited_player_indices)
    completed: int = round_no - 1
    report_zero: set[int] = set()
    if report is not None:
        for level in report.levels:
            if level.level == 0:
                report_zero.add(level.player_index)
    result: list[Player] = []
    for index, player in enumerate(players):
        exited_by_history: bool = any(
            player.bidding_history[round_index] == 0
            for round_index in range(completed)
        )
        exited_by_report: bool = (not player.is_myself) and index in report_zero
        exited: bool = (
            player.has_exited
            or exited_by_history
            or exited_by_report
            or index in known_exited
        )
        result.append(replace(player, has_exited=True) if exited else player)
    return tuple(result)


def newly_exited_player_indices(
    before: Sequence[Player],
    after: Sequence[Player],
) -> tuple[int, ...]:
    if len(before) != len(after):
        raise ValueError("before/after 玩家数量不一致")
    changed: list[int] = []
    for index, (old_player, new_player) in enumerate(zip(before, after, strict=True)):
        if not old_player.has_exited and new_player.has_exited:
            changed.append(index)
    return tuple(changed)


# ── 最终出价安全门 ──────────────────────────────────────────────────────────
def plan_final_bid(
    *,
    original_bid: int,
    assets: int,
    round_no: int,
    observed_round_no: int,
    already_attempted: bool,
    has_time: bool,
) -> FinalBidPlan:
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
    if not isinstance(observed_round_no, int) or isinstance(observed_round_no, bool):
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


__all__: list[str] = [
    "decide_exit",
    "decide_instrument",
    "effective_players",
    "evaluate_conditions",
    "newly_exited_player_indices",
    "plan_final_bid",
]
