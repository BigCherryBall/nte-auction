"""单回合流程编排：道具决策 → 收图/估价/举报 → 退出判定 → 调用子流程。"""

from __future__ import annotations

from collections.abc import Sequence

from nte_auction.adapter.inputs import (
    InputAssemblyError,
    build_bidding_input,
    build_estimation_input,
)
from nte_auction.domain.actions import (
    ActionKind,
    ActionRecord,
    DispatchStatus,
    InputReceipt,
)
from nte_auction.domain.config import InstrumentPolicy, TimingConfig
from nte_auction.domain.decisions import (
    BiddingRecord,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
    ReportCheckRecord,
    ReportSkipReason,
    ValuationRecord,
)
from nte_auction.domain.enums import (
    EventKind,
    InstrumentSkipReason,
    PageKind,
    RoundOutcome,
    RoundState,
    RunEndReason,
)
from nte_auction.domain.observations import (
    PageObservation,
    ReportObservation,
    RoundObservation,
)
from nte_auction.domain.records import RoundRecord
from nte_auction.models.bidding import (
    BiddingIntent,
    BiddingModelInput,
    BiddingModelOutput,
    Player,
)
from nte_auction.models.contracts import MAX_ROUND
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
    Reliability,
)

from .policies.exit import decide_exit
from .policies.instruments import decide_instrument
from .policies.players import effective_players, newly_exited_player_indices
from .time_budget import TimeBudget

from .flow_types import _AutomationAbort, _RoundAccumulator, _RoundRunResult


def _proven_actual_bid(record: RoundRecord, expected_round: int) -> int:
    """证明并返回一个已完成回合实际提交的出价金额。

    只用本局真实动作链：允许的 ``FinalBidPlan.final_bid``（已含资产截断）必须与
    金额输入/提交回执的目标金额一致；模型原值、OCR 历史或名次都不能当实际金额。
    任何一环缺失或对不上都抛 ``ValueError``，由调用方 fail-closed。
    """
    if record.round_no != expected_round:
        raise ValueError(
            f"已完成回合记录顺序异常：期望第 {expected_round} 回合，"
            f"实际是第 {record.round_no} 回合"
        )
    if record.outcome is not RoundOutcome.BID_CONFIRMED:
        raise ValueError(
            f"第 {expected_round} 回合不是已确认出价回合"
            f"（{record.outcome.value}），无法证明实际出价金额"
        )
    plan: FinalBidPlan | None = record.final_bid_plan
    if plan is None:
        raise ValueError(
            f"第 {expected_round} 回合缺少最终出价计划，无法证明实际出价金额"
        )
    if plan.round_no != expected_round:
        raise ValueError(
            f"第 {expected_round} 回合的最终出价计划回合号为 {plan.round_no}"
        )
    if not plan.allowed or plan.final_bid < 1:
        raise ValueError(
            f"第 {expected_round} 回合的最终出价计划未被允许或金额非正，"
            "无法证明实际出价金额"
        )
    if plan.assets != record.final_snapshot.assets:
        raise ValueError(
            f"第 {expected_round} 回合最终出价计划的资产 {plan.assets} "
            f"与回合快照资产 {record.final_snapshot.assets} 不一致"
        )
    if (
        record.bidding is None
        or record.bidding.bid_decision != plan.original_bid
    ):
        raise ValueError(
            f"第 {expected_round} 回合最终出价计划原值 {plan.original_bid} "
            "与出价模型记录不一致"
        )
    final_bid: int = plan.final_bid
    if final_bid != min(plan.original_bid, plan.assets):
        raise ValueError(
            f"第 {expected_round} 回合最终出价 {final_bid} 与计划的"
            f"原值 {plan.original_bid}/资产 {plan.assets} 不一致"
        )
    target: str = str(final_bid)
    entered: tuple[ActionRecord, ...] = tuple(
        action
        for action in record.bid_actions
        if action.receipt.action is ActionKind.ENTER_BID_AMOUNT
    )
    if not entered:
        raise ValueError(
            f"第 {expected_round} 回合缺少金额输入动作，无法证明实际出价金额"
        )
    for action in entered:
        receipt: InputReceipt = action.receipt
        if receipt.round_no != expected_round:
            raise ValueError(
                f"第 {expected_round} 回合金额输入动作的回合号为"
                f" {receipt.round_no}"
            )
        if receipt.target != target:
            raise ValueError(
                f"第 {expected_round} 回合金额输入动作金额 {receipt.target!r} "
                f"与最终出价 {final_bid} 不一致"
            )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise ValueError(
                f"第 {expected_round} 回合金额输入动作明确未发送，"
                "无法证明实际出价金额"
            )
    submits: tuple[ActionRecord, ...] = tuple(
        action
        for action in record.bid_actions
        if action.receipt.action is ActionKind.SUBMIT_BID
    )
    if len(submits) != 1:
        raise ValueError(
            f"第 {expected_round} 回合提交动作数量为 {len(submits)}，"
            "必须恰好一次才能证明实际出价金额"
        )
    submit: ActionRecord = submits[0]
    submit_receipt: InputReceipt = submit.receipt
    if submit_receipt.round_no != expected_round:
        raise ValueError(
            f"第 {expected_round} 回合提交动作的回合号为 {submit_receipt.round_no}"
        )
    if submit_receipt.target != target:
        raise ValueError(
            f"第 {expected_round} 回合提交动作金额 {submit_receipt.target!r} "
            f"与最终出价 {final_bid} 不一致"
        )
    if submit_receipt.dispatch_status is DispatchStatus.NOT_SENT:
        raise ValueError(
            f"第 {expected_round} 回合提交动作明确未发送，无法证明实际出价金额"
        )
    if not submit.effect_confirmed:
        raise ValueError(
            f"第 {expected_round} 回合提交动作没有通过下一回合/结算确认"
        )
    return final_bid


def _own_bidding_history_from_completed_rounds(
    completed_rounds: Sequence[RoundRecord],
    round_no: int,
) -> tuple[int, ...]:
    """由本局已完成回合的真实出价计划/记录构造长度 6 的本人实际出价历史。

    已完成回合取 ``final_bid_plan.final_bid``（含资产截断后的值）；当前/未来回合
    占位 0。记录缺失、轮次缺口/乱序、退出回合或动作金额对不上时抛 ``ValueError``，
    绝不拿 OCR 名次、模型原值或 0 冒充实际金额。
    """
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= MAX_ROUND
    ):
        raise ValueError(f"当前回合号非法：{round_no!r}")
    records: tuple[RoundRecord, ...] = tuple(completed_rounds)
    expected_count: int = round_no - 1
    if len(records) != expected_count:
        raise ValueError(
            f"第 {round_no} 回合前应恰有 {expected_count} 条已完成回合记录，"
            f"实际 {len(records)} 条"
        )
    history: list[int] = [0] * MAX_ROUND
    for expected_round, record in enumerate(records, start=1):
        if not isinstance(record, RoundRecord):
            raise ValueError(
                f"第 {expected_round} 条已完成回合记录类型非法："
                f"{type(record).__name__}"
            )
        history[expected_round - 1] = _proven_actual_bid(record, expected_round)
    return tuple(history)


class RoundFlowMixin:
    """单回合编排块：组合道具、退出与出价子流程。"""

    def _run_round(
        self,
        round_no: int,
    ) -> _RoundRunResult:
        if self._round_machine is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "回合状态机尚未初始化"
            )
        if self._round_machine.state is not RoundState.ROUND_SYNC:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "进入回合时状态机不在 ROUND_SYNC"
            )
        self._checkpoint()
        timing: TimingConfig = self._config.timing
        # 回合同步只确认页面与回合号，不读网格/完整快照；所有条件只读上一回合。
        self._await_round_page(
            round_no,
            deadline=self._clock.monotonic() + timing.observation_timeout_seconds,
            check_stop=True,
            failure_reason=RunEndReason.OBSERVATION_TIMEOUT,
        )
        self._round_no = round_no
        self._update_marker_round(round_no)
        accumulator: _RoundAccumulator = _RoundAccumulator(round_no=round_no)
        self._current_round = accumulator
        round_deadline: float = (
            self._clock.monotonic() + timing.round_time_budget_seconds
        )
        self._enter_round(
            RoundState.INSTRUMENT_DECIDE,
            f"第 {round_no} 回合：基于上一回合快照判断道具",
        )
        policy: InstrumentPolicy = self._config.round_instrument_policies[round_no - 1]
        decision: InstrumentDecision = decide_instrument(
            policy,
            round_no=round_no,
            previous=self._previous_snapshot,
            used_ids=frozenset(self._used_instruments),
        )
        accumulator.instrument_decision = decision
        accumulator.condition_evaluation = decision.conditions
        self._emit(
            EventKind.DECISION,
            f"第 {round_no} 回合道具决策：branch={decision.branch.value}, "
            f"chosen={decision.chosen.value if decision.chosen else '无'}, "
            f"skip={decision.skip_reason.value if decision.skip_reason else '无'}",
        )

        after_use_observation: RoundObservation | None = None
        instrument_was_sent: bool = False
        if decision.chosen is None:
            accumulator.instrument_skip_reason = decision.skip_reason
            self._enter_round(
                RoundState.COLLECT_FINAL,
                f"第 {round_no} 回合：未使用道具，采集最终完整快照",
            )
        else:
            self._checkpoint()
            budget: TimeBudget = TimeBudget(self._clock, round_deadline)
            enough_for_instrument: bool = budget.can_afford(
                timing.instrument_apply_budget_seconds,
                timing.bid_reserve_seconds,
            )
            if not enough_for_instrument:
                accumulator.instrument_skip_reason = (
                    InstrumentSkipReason.INSUFFICIENT_TIME
                )
                self._enter_round(
                    RoundState.COLLECT_FINAL,
                    f"第 {round_no} 回合：时间预算不足，跳过可选道具并采集最终快照",
                )
            else:
                self._enter_round(
                    RoundState.INSTRUMENT_APPLY,
                    f"第 {round_no} 回合：准备使用 {decision.chosen.value}",
                )
                after_use_observation, instrument_was_sent = (
                    self._apply_instrument(accumulator, decision.chosen)
                )
                self._enter_round(
                    RoundState.COLLECT_FINAL,
                    f"第 {round_no} 回合：采集最终完整快照",
                )

        final_snapshot: RoundObservation
        if after_use_observation is not None:
            # 道具使用后确认时读到的完整快照即最终快照，再读一次没有意义。
            final_snapshot = after_use_observation
        else:
            final_snapshot = self._await_round_observation(
                round_no,
                deadline=self._clock.monotonic()
                + timing.observation_timeout_seconds,
                check_stop=True,
                failure_reason=RunEndReason.OBSERVATION_TIMEOUT,
            )
            if decision.chosen is not None and instrument_was_sent:
                self._upgrade_instrument_confirmation(
                    accumulator, final_snapshot, decision.chosen
                )
        accumulator.final_snapshot = final_snapshot
        self._previous_snapshot = final_snapshot
        self._checkpoint()
        self._enter_round(
            RoundState.VALUATION,
            f"第 {round_no} 回合：调用估价模型",
        )
        self._valuate(accumulator)
        self._checkpoint()
        if self._config.report_check_enabled:
            self._enter_round(
                RoundState.REPORT_CHECK,
                f"第 {round_no} 回合：可选路人逃跑判定",
            )
            self._report_check(accumulator, round_deadline)
            self._enter_round(
                RoundState.BIDDING,
                f"第 {round_no} 回合：调用出价模型",
            )
        else:
            accumulator.report_check = ReportCheckRecord(
                performed=False,
                skip_reason=ReportSkipReason.DISABLED,
            )
            self._enter_round(
                RoundState.BIDDING,
                f"第 {round_no} 回合：调用出价模型",
            )
        self._bid(accumulator)
        return self._exit_and_bid(accumulator, round_deadline)


    def _valuate(self, accumulator: _RoundAccumulator) -> None:
        final_snapshot: RoundObservation | None = accumulator.final_snapshot
        if final_snapshot is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "估价前缺少最终回合快照"
            )
        try:
            model_input: EstimationModelInput = build_estimation_input(
                final_snapshot
            )
        except (InputAssemblyError, ValueError) as exc:
            raise _AutomationAbort(
                RunEndReason.VALUATION_FAILED, f"估价输入装配失败：{exc}"
            ) from exc
        try:
            output: EstimationModelOutput = self._valuation.estimate(model_input)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.VALUATION_FAILED,
                f"估价模型异常：{type(exc).__name__}: {exc}",
            ) from exc
        if not isinstance(output, EstimationModelOutput):
            raise _AutomationAbort(
                RunEndReason.VALUATION_FAILED, "估价模型没有返回 EstimationModelOutput"
            )
        if output.reliability not in (Reliability.OK, Reliability.DEGRADED):
            raise _AutomationAbort(
                RunEndReason.VALUATION_NOT_RELIABLE,
                f"估价可靠性为 {output.reliability.value}，不出价",
            )
        accumulator.valuation_output = output
        try:
            accumulator.valuation = ValuationRecord(
                price_estimate=output.price_estimate,
                distribution=output.distribution,
                point_method=output.point_method,
                config_name=output.config_name,
                known_value=output.known_value,
                unknown_expected_value=output.unknown_expected_value,
                reliability=output.reliability,
            )
        except ValueError as exc:
            raise _AutomationAbort(
                RunEndReason.VALUATION_FAILED, f"估价记录结构非法：{exc}"
            ) from exc
        self._emit(
            EventKind.DECISION,
            f"第 {accumulator.round_no} 回合估价：mean={output.distribution.mean}, "
            f"reliability={output.reliability.value}",
        )
        if output.reliability is Reliability.DEGRADED:
            self._emit(EventKind.WARNING, "估价模型返回 DEGRADED，继续但标记降级")

    def _report_check(
        self,
        accumulator: _RoundAccumulator,
        round_deadline: float,
    ) -> None:
        timing: TimingConfig = self._config.timing
        self._checkpoint()
        budget: TimeBudget = TimeBudget(self._clock, round_deadline)
        if not budget.can_afford(
            timing.report_check_budget_seconds,
            timing.bid_reserve_seconds,
        ):
            accumulator.report_check = ReportCheckRecord(
                performed=False,
                skip_reason=ReportSkipReason.INSUFFICIENT_TIME,
            )
            self._emit(EventKind.WARNING, "时间预算不足，跳过可选路人逃跑判定")
            return
        page: PageObservation | None = self._wait_for_round_page(
            self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=True,
        )
        if page is None or page.round_no != accumulator.round_no:
            accumulator.report_check = ReportCheckRecord(
                performed=False,
                skip_reason=ReportSkipReason.PAGE_NOT_CONFIRMED,
            )
            return
        self._checkpoint()
        open_id: str = self._new_attempt_id(ActionKind.OPEN_REPORT, accumulator.round_no)
        try:
            open_receipt: InputReceipt = self._hand.open_report(open_id)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                f"打开举报界面异常：{type(exc).__name__}: {exc}",
            ) from exc
        self._validate_receipt(
            open_receipt,
            kind=ActionKind.OPEN_REPORT,
            attempt_id=open_id,
            round_no=accumulator.round_no,
        )
        self._emit_action(open_receipt)
        if open_receipt.dispatch_status is DispatchStatus.NOT_SENT:
            accumulator.report_check = ReportCheckRecord(
                performed=False,
                skip_reason=ReportSkipReason.NOT_SENT,
            )
            return
        report_page: PageObservation | None = self._wait_for_page_kind(
            PageKind.REPORT,
            self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=False,
        )
        if report_page is None:
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                "举报界面未确认打开，不能安全继续出价",
            )
        levels_observation: ReportObservation | None = None
        read_deadline: float = (
            self._clock.monotonic() + timing.action_timeout_seconds
        )
        while True:
            levels_observation = self._eye.read_report()
            if levels_observation is not None:
                break
            if self._clock.monotonic() >= read_deadline:
                break
            self._sleep_poll()
        close_id: str = self._new_attempt_id(
            ActionKind.CLOSE_REPORT, accumulator.round_no
        )
        try:
            close_receipt: InputReceipt = self._hand.close_report(close_id)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                f"关闭举报界面异常：{type(exc).__name__}: {exc}",
            ) from exc
        self._validate_receipt(
            close_receipt,
            kind=ActionKind.CLOSE_REPORT,
            attempt_id=close_id,
            round_no=accumulator.round_no,
        )
        self._emit_action(close_receipt)
        returned: PageObservation | None = self._wait_for_round_page(
            self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=False,
        )
        if returned is None:
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                "关闭举报界面后未确认回到拍卖回合页，不能继续出价",
            )
        if returned.round_no != accumulator.round_no:
            raise _AutomationAbort(
                RunEndReason.ROUND_SEQUENCE_VIOLATION,
                f"举报检查后回合从 {accumulator.round_no} 变为 {returned.round_no}",
            )
        if levels_observation is None:
            accumulator.report_check = ReportCheckRecord(
                performed=False,
                skip_reason=ReportSkipReason.READ_FAILED,
            )
            return
        accumulator.report_observation = levels_observation
        current_snapshot: RoundObservation | None = accumulator.final_snapshot
        if current_snapshot is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "举报判定前缺少最终快照"
            )
        before: tuple[Player, ...] = effective_players(
            current_snapshot.players,
            accumulator.round_no,
            None,
            self._known_exited_indices,
        )
        after: tuple[Player, ...] = effective_players(
            current_snapshot.players,
            accumulator.round_no,
            levels_observation,
            self._known_exited_indices,
        )
        newly_exited: tuple[int, ...] = newly_exited_player_indices(before, after)
        self._known_exited_indices.update(
            index
            for index, player in enumerate(after)
            if player.has_exited
        )
        accumulator.report_check = ReportCheckRecord(
            performed=True,
            levels=levels_observation.levels,
            newly_exited_player_indices=newly_exited,
        )
        self._emit(
            EventKind.DECISION,
            f"举报等级读取完成：新增退出玩家索引 {newly_exited}",
        )

    def _bid(self, accumulator: _RoundAccumulator) -> None:
        self._checkpoint()
        final_snapshot: RoundObservation | None = accumulator.final_snapshot
        valuation_output: EstimationModelOutput | None = (
            accumulator.valuation_output
        )
        if final_snapshot is None or valuation_output is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "出价前缺少最终快照或估价输出"
            )
        players: tuple[Player, ...] = effective_players(
            final_snapshot.players,
            accumulator.round_no,
            accumulator.report_observation,
            self._known_exited_indices,
        )
        myself: Player | None = None
        for player in players:
            if player.is_myself:
                myself = player
                break
        if myself is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "有效玩家列表缺少自己"
            )
        if myself.has_exited:
            raise _AutomationAbort(
                RunEndReason.SELF_ALREADY_EXITED,
                "已完成回合或举报证据显示自己已退出，不再构造/提交出价",
            )
        self._known_exited_indices.update(
            index
            for index, player in enumerate(players)
            if player.has_exited
        )
        accumulator.effective_players = players
        try:
            own_bidding_history: tuple[int, ...] = (
                _own_bidding_history_from_completed_rounds(
                    self._current_round_records, accumulator.round_no
                )
            )
        except ValueError as exc:
            raise _AutomationAbort(
                RunEndReason.BIDDING_FAILED,
                f"本人实际出价历史不可用，拒绝构造/提交第 "
                f"{accumulator.round_no} 回合出价：{exc}",
            ) from exc
        try:
            model_input: BiddingModelInput = build_bidding_input(
                final_snapshot,
                valuation_output,
                self._config.budget_rule,
                players,
                own_bidding_history=own_bidding_history,
            )
        except (InputAssemblyError, ValueError) as exc:
            raise _AutomationAbort(
                RunEndReason.BIDDING_FAILED, f"出价输入装配失败：{exc}"
            ) from exc
        try:
            output: BiddingModelOutput = self._bidding.bid(model_input)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.BIDDING_FAILED,
                f"出价模型异常：{type(exc).__name__}: {exc}",
            ) from exc
        if not isinstance(output, BiddingModelOutput):
            raise _AutomationAbort(
                RunEndReason.BIDDING_FAILED,
                "出价模型没有返回 BiddingModelOutput",
            )
        accumulator.bidding_output = output
        try:
            accumulator.bidding = BiddingRecord(
                bid_decision=output.bid_decision,
                suggest_exit=output.suggest_exit,
                intent=output.intent,
            )
        except ValueError as exc:
            raise _AutomationAbort(
                RunEndReason.BIDDING_FAILED, f"出价记录结构非法：{exc}"
            ) from exc
        self._emit(
            EventKind.DECISION,
            f"第 {accumulator.round_no} 回合出价模型：bid={output.bid_decision}, "
            f"suggest_exit={output.suggest_exit}, intent={output.intent.value}",
        )
        if output.intent is BiddingIntent.FALLBACK:
            self._emit(EventKind.WARNING, "出价模型使用 FALLBACK 兜底输出")

    def _exit_and_bid(
        self,
        accumulator: _RoundAccumulator,
        round_deadline: float,
    ) -> _RoundRunResult:
        self._checkpoint()
        final_snapshot: RoundObservation | None = accumulator.final_snapshot
        bidding_output: BiddingModelOutput | None = accumulator.bidding_output
        if final_snapshot is None or bidding_output is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "退出判定前缺少快照或出价输出"
            )
        self._enter_round(
            RoundState.EXIT_GATE,
            f"第 {accumulator.round_no} 回合：统一退出策略判定",
        )
        decision: ExitDecision = decide_exit(
            strategy=self._config.exit_strategy,
            round_no=accumulator.round_no,
            suggest_exit=bidding_output.suggest_exit,
            system_estimate=final_snapshot.system_estimate,
            thresholds=self._config.round_exit_thresholds,
        )
        accumulator.exit_decision = decision
        self._emit(
            EventKind.DECISION,
            f"退出策略 {decision.strategy.value}：exit_decision={decision.requested}, "
            f"reason={decision.reason.value}",
        )
        if decision.requested:
            self._enter_round(
                RoundState.EXIT_APPLY,
                f"第 {accumulator.round_no} 回合：执行退出，不进入出价分支",
            )
            self._exit_transaction(accumulator)
            return _RoundRunResult.EXITED
        self._enter_round(
            RoundState.BID_PLAN,
            f"第 {accumulator.round_no} 回合：构造最终出价计划",
        )
        return self._bid_transaction(accumulator, round_deadline)

    def _finalize_round_record(self, accumulator: _RoundAccumulator) -> None:
        if accumulator.recorded:
            return
        if (
            accumulator.final_snapshot is None
            or accumulator.instrument_decision is None
            or accumulator.outcome is None
        ):
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "回合记录缺少必要字段"
            )
        try:
            record: RoundRecord = RoundRecord(
                round_no=accumulator.round_no,
                final_snapshot=accumulator.final_snapshot,
                condition_evaluation=accumulator.condition_evaluation,
                instrument_decision=accumulator.instrument_decision,
                instrument_skip_reason=accumulator.instrument_skip_reason,
                instrument_action=accumulator.instrument_action,
                valuation=accumulator.valuation,
                report_check=accumulator.report_check,
                bidding=accumulator.bidding,
                exit_decision=accumulator.exit_decision,
                exit_actions=tuple(accumulator.exit_actions),
                final_bid_plan=accumulator.final_bid_plan,
                bid_actions=tuple(accumulator.bid_actions),
                outcome=accumulator.outcome,
            )
        except ValueError as exc:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, f"回合记录结构校验失败：{exc}"
            ) from exc
        accumulator.recorded = True
        self._current_round_records.append(record)
