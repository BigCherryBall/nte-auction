"""道具条件纯判定：所有条件只读取上一已完成回合的最终快照。"""

from __future__ import annotations

from nte_auction.domain.config import ConditionRule, InstrumentPolicy
from nte_auction.domain.decisions import ConditionEvaluation, ConditionOutcome
from nte_auction.domain.enums import ConditionCombinator, ConditionKind, InstrumentPolicyMode
from nte_auction.domain.observations import RoundObservation
from nte_auction.models.catalog import Quality
from nte_auction.models.total_cells import estimate_total_cells, select_last_grid_item
from nte_auction.models.valuation.contracts import TotalCells


def evaluate_conditions(
    policy: InstrumentPolicy,
    *,
    round_no: int,
    previous: RoundObservation | None,
) -> ConditionEvaluation:
    """评估条件使用策略。

    - 第一回合没有上一回合快照：无论条件是否为空，整体直接判为不满足；
    - 第二回合起，条件只读取 ``previous``（必须是上一回合最终快照）；
    - 没有任何启用条件时第二回合起视为成立；
    - 轮廓/品质/箱子/场地/系统估价/总格数缺失或矛盾时，相应正阈值/限定行
      判为不成立；阈值为 0、空多选和 None 表示不限制，该行成立。
    """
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
    """返回 (用于条件判断的总格数, 是否精确)。

    精确 TotalCells 优先；多个值矛盾时不采用任何精确值，也不采用估算值
    （返回 0 让正阈值行不成立）。无精确情报时使用公共末件估算接口。
    """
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
    # 精确与估算都通过同一个 total_cells 数值参与严格大于比较；精确与否
    # 只用于结果记录。多个精确 TotalCells 矛盾时 _resolve_total_cells 返回 0，
    # 正阈值行会保守判为不成立。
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
