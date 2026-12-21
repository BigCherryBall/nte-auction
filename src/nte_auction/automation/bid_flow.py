"""出价子流程：安全门 → 意图落盘 → 清空/输入/回读 → 提交一次 → 等结果确认。"""

from __future__ import annotations


from nte_auction.domain.actions import (
    ActionKind,
    ActionLedgerEntry,
    ActionLedgerStatus,
    ActionRecord,
    DispatchStatus,
    InputReceipt,
)
from nte_auction.domain.config import TimingConfig
from nte_auction.domain.decisions import FinalBidPlan
from nte_auction.domain.enums import (
    EventKind,
    PageKind,
    RoundOutcome,
    RoundState,
    RunEndReason,
)
from nte_auction.domain.observations import (
    BidAmountObservation,
    PageObservation,
    RoundObservation,
)
from nte_auction.models.bidding import BiddingModelOutput

from .action_ledger import ActionLedgerError
from .policies.bid_gate import plan_final_bid
from .time_budget import TimeBudget

from .flow_types import (
    _AutomationAbort,
    _RoundAccumulator,
    _RoundRunResult,
    _StopSignal,
)


class BidFlowMixin:
    """出价安全门、金额回读与一次性提交子流程。"""

    def _find_attempt_id(
        self, accumulator: _RoundAccumulator, kind: ActionKind
    ) -> str | None:
        for action in reversed(accumulator.bid_actions):
            if action.receipt.action is kind:
                return action.receipt.attempt_id
        for action in reversed(accumulator.exit_actions):
            if action.receipt.action is kind:
                return action.receipt.attempt_id
        if (
            accumulator.instrument_action is not None
            and accumulator.instrument_action.receipt.action is kind
        ):
            return accumulator.instrument_action.receipt.attempt_id
        return None

    def _bid_transaction(
        self,
        accumulator: _RoundAccumulator,
        round_deadline: float,
    ) -> _RoundRunResult:
        timing: TimingConfig = self._config.timing
        expected_round: int = accumulator.round_no
        final_snapshot: RoundObservation | None = accumulator.final_snapshot
        bidding_output: BiddingModelOutput | None = accumulator.bidding_output
        if final_snapshot is None or bidding_output is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "出价前缺少快照或模型输出"
            )
        self._checkpoint()
        page: PageObservation | None = self._wait_for_round_page(
            self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=True,
        )
        if page is None:
            raise _AutomationAbort(
                RunEndReason.BID_GATE_REJECTED,
                "出价前无法确认仍在当前回合页面，未创建出价意图",
            )
        if page.round_no != expected_round:
            raise _AutomationAbort(
                RunEndReason.ROUND_SEQUENCE_VIOLATION,
                f"出价前回合从 {expected_round} 变为 {page.round_no}",
            )
        has_time: bool = (
            TimeBudget(self._clock, round_deadline).remaining_seconds
            > timing.bid_reserve_seconds
        )
        try:
            already_attempted: bool = (
                accumulator.bid_attempted
                or self._ledger.has_action(
                    self._game_id, expected_round, ActionKind.SUBMIT_BID
                )
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "查询本回合出价账本失败")
        plan: FinalBidPlan = plan_final_bid(
            original_bid=bidding_output.bid_decision,
            assets=final_snapshot.assets,
            round_no=expected_round,
            observed_round_no=page.round_no,
            already_attempted=already_attempted,
            has_time=has_time,
        )
        accumulator.final_bid_plan = plan
        self._emit(
            EventKind.DECISION,
            f"最终出价计划：原值 {plan.original_bid}，资产 {plan.assets}，"
            f"final={plan.final_bid}，allowed={plan.allowed}, "
            f"clamped={plan.clamped_by_assets}",
        )
        if not plan.allowed:
            rejection: str = (
                plan.rejection.value if plan.rejection is not None else "unknown"
            )
            raise _AutomationAbort(
                RunEndReason.BID_GATE_REJECTED,
                f"出价安全门拒绝：{rejection}；不进入金额输入",
            )
        if plan.clamped_by_assets:
            self._emit(
                EventKind.WARNING,
                f"模型原值 {plan.original_bid} 超过资产 {plan.assets}，"
                f"显式截断为 {plan.final_bid}",
            )

        self._checkpoint()
        attempt_id: str = self._new_attempt_id(
            ActionKind.SUBMIT_BID, expected_round
        )
        intent_planned: bool = False
        try:
            entry: ActionLedgerEntry = ActionLedgerEntry(
                attempt_id=attempt_id,
                run_id=self._run_id,
                game_id=self._game_id,
                round_no=expected_round,
                kind=ActionKind.SUBMIT_BID,
                target=str(plan.final_bid),
                status=ActionLedgerStatus.PLANNED,
                amount=plan.final_bid,
                original_amount=plan.original_bid,
                updated_at=float(self._clock.monotonic()),
            )
            try:
                self._ledger.plan(entry)
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "出价意图落盘失败，未发送")
            intent_planned = True
            accumulator.bid_attempted = True
            self._enter_round(
                RoundState.ENTER_AMOUNT,
                f"第 {expected_round} 回合：出价意图已落盘，清空并输入金额",
            )
            self._prepare_bid_amounts(
                accumulator,
                plan.final_bid,
                expected_round,
                round_deadline,
            )
            self._checkpoint()
            if self._clock.monotonic() >= round_deadline:
                raise _AutomationAbort(
                    RunEndReason.BID_GATE_REJECTED,
                    "金额回读后回合时间预算已耗尽，不提交",
                )
            self._enter_round(
                RoundState.SUBMIT_BID,
                f"第 {expected_round} 回合：金额回读一致，准备一次性提交",
            )
        except Exception:
            if intent_planned:
                try:
                    self._ledger.mark_status(
                        attempt_id,
                        ActionLedgerStatus.FAILED,
                        "提交前中止/停止，出价明确未发送",
                    )
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "取消未提交的出价意图失败")
            raise

        receipt, _record = self._submit_bid(
            accumulator,
            attempt_id,
            plan.final_bid,
            expected_round,
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _AutomationAbort(
                RunEndReason.BID_NOT_SENT,
                f"出价确认未发送：{receipt.error or '手明确未发送'}；不会重试",
            )
        self._enter_round(
            RoundState.WAIT_RESULT,
            f"第 {expected_round} 回合：出价已发出一次，等待公示/下一回合/结算",
        )
        return self._wait_result(accumulator, attempt_id, expected_round)

    def _prepare_bid_amounts(
        self,
        accumulator: _RoundAccumulator,
        final_bid: int,
        round_no: int,
        round_deadline: float,
    ) -> None:
        timing: TimingConfig = self._config.timing
        for attempt_index in range(timing.amount_entry_max_attempts):
            self._checkpoint()
            if self._clock.monotonic() >= round_deadline:
                raise _AutomationAbort(
                    RunEndReason.BID_GATE_REJECTED,
                    "输入金额前回合时间预算已耗尽，不提交",
                )
            page: PageObservation | None = self._wait_for_round_page(
                min(
                    self._clock.monotonic() + timing.action_timeout_seconds,
                    round_deadline,
                ),
                check_stop=True,
            )
            if page is None or page.round_no != round_no:
                raise _AutomationAbort(
                    RunEndReason.AMOUNT_VERIFY_FAILED,
                    "输入金额前无法确认仍在当前回合",
                )
            clear_id: str = self._new_attempt_id(
                ActionKind.CLEAR_BID_AMOUNT, round_no
            )
            try:
                clear_receipt: InputReceipt = self._hand.clear_bid_amount(
                    clear_id, open_panel=(attempt_index == 0)
                )
            except Exception as exc:
                raise _AutomationAbort(
                    RunEndReason.AMOUNT_VERIFY_FAILED,
                    f"清空金额异常：{type(exc).__name__}: {exc}",
                ) from exc
            self._validate_receipt(
                clear_receipt,
                kind=ActionKind.CLEAR_BID_AMOUNT,
                attempt_id=clear_id,
                round_no=round_no,
            )
            accumulator.bid_actions.append(self._emit_action(clear_receipt))
            if clear_receipt.dispatch_status is DispatchStatus.NOT_SENT:
                raise _AutomationAbort(
                    RunEndReason.BID_NOT_SENT,
                    "清空金额未发送；不继续输入或提交",
                )
            if clear_receipt.dispatch_status is DispatchStatus.UNCERTAIN:
                raise _AutomationAbort(
                    RunEndReason.AMOUNT_VERIFY_FAILED,
                    "清空金额发送状态不确定；不继续输入或提交",
                )
            self._checkpoint()
            enter_id: str = self._new_attempt_id(
                ActionKind.ENTER_BID_AMOUNT, round_no
            )
            try:
                enter_receipt: InputReceipt = self._hand.enter_bid_amount(
                    enter_id, final_bid
                )
            except Exception as exc:
                raise _AutomationAbort(
                    RunEndReason.AMOUNT_VERIFY_FAILED,
                    f"输入金额异常：{type(exc).__name__}: {exc}",
                ) from exc
            self._validate_receipt(
                enter_receipt,
                kind=ActionKind.ENTER_BID_AMOUNT,
                attempt_id=enter_id,
                round_no=round_no,
            )
            accumulator.bid_actions.append(self._emit_action(enter_receipt))
            if enter_receipt.dispatch_status is DispatchStatus.NOT_SENT:
                raise _AutomationAbort(
                    RunEndReason.BID_NOT_SENT,
                    "输入金额未发送；不提交",
                )
            # 输入金额为 SENT/UNCERTAIN 都交给眼睛回读精确金额确认；只有回读与
            # final_bid 完全一致才进入提交，金额不对则由上面的重试/中止处理。
            self._enter_round(
                RoundState.VERIFY_AMOUNT,
                f"第 {round_no} 回合：提交前回读金额",
            )
            verified: bool = self._verify_amount(
                accumulator,
                final_bid,
                round_no,
                min(
                    self._clock.monotonic() + timing.action_timeout_seconds,
                    round_deadline,
                ),
            )
            if verified:
                return
            if attempt_index + 1 < timing.amount_entry_max_attempts:
                self._enter_round(
                    RoundState.ENTER_AMOUNT,
                    f"第 {round_no} 回合：金额回读不一致，清空重输",
                )
                continue
            raise _AutomationAbort(
                RunEndReason.AMOUNT_VERIFY_FAILED,
                "金额回读多次与最终出价不一致，不提交",
            )
        raise _AutomationAbort(
            RunEndReason.AMOUNT_VERIFY_FAILED, "未完成金额输入与回读"
        )

    def _verify_amount(
        self,
        accumulator: _RoundAccumulator,
        final_bid: int,
        round_no: int,
        deadline: float,
    ) -> bool:
        while True:
            self._checkpoint()
            observation: BidAmountObservation | None = self._eye.read_bid_amount()
            if observation is not None and observation.is_trustworthy:
                if observation.page is not PageKind.AUCTION_ROUND:
                    raise _AutomationAbort(
                        RunEndReason.AMOUNT_VERIFY_FAILED,
                        "金额回读时页面不是拍卖回合页，不提交",
                    )
                if observation.round_no != round_no:
                    raise _AutomationAbort(
                        RunEndReason.ROUND_SEQUENCE_VIOLATION,
                        f"金额回读回合 {observation.round_no} 与预期 {round_no} 不一致",
                    )
                if observation.amount == final_bid:
                    return True
                self._emit(
                    EventKind.WARNING,
                    f"金额回读为 {observation.amount}，目标 {final_bid}",
                )
                return False
            if self._clock.monotonic() >= deadline:
                raise _AutomationAbort(
                    RunEndReason.AMOUNT_VERIFY_FAILED,
                    "金额回读超时，未提交",
                )
            self._sleep_poll()

    def _submit_bid(
        self,
        accumulator: _RoundAccumulator,
        attempt_id: str,
        final_bid: int,
        round_no: int,
    ) -> tuple[InputReceipt, ActionRecord]:
        if self._stop.is_requested():
            try:
                self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.FAILED,
                    "用户停止，尚未发送出价确认",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "取消未提交的出价意图失败")
            raise _StopSignal()
        hand_error: str | None = None
        receipt: InputReceipt | None = None
        try:
            receipt = self._hand.submit_bid(attempt_id, final_bid)
        except Exception as exc:
            hand_error = f"{type(exc).__name__}: {exc}"
        if receipt is None:
            now: float = self._clock.monotonic()
            try:
                marked: ActionLedgerEntry = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.UNCERTAIN,
                    f"提交调用异常，按可能已发送处理：{hand_error}",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记出价不确定失败")
            synthetic: InputReceipt = InputReceipt(
                attempt_id=attempt_id,
                action=ActionKind.SUBMIT_BID,
                target=str(final_bid),
                round_no=round_no,
                dispatch_status=DispatchStatus.UNCERTAIN,
                sent_at=now,
                error=hand_error,
            )
            record: ActionRecord = self._emit_action(
                synthetic, ledger_status=marked.status
            )
            accumulator.bid_actions.append(record)
            return (synthetic, record)
        self._validate_receipt(
            receipt,
            kind=ActionKind.SUBMIT_BID,
            attempt_id=attempt_id,
            round_no=round_no,
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.FAILED,
                    receipt.error or "手明确未发送出价确认",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记出价未发送失败")
            record = self._emit_action(
                receipt, ledger_status=marked.status
            )
            accumulator.bid_actions.append(record)
            return (receipt, record)
        if receipt.dispatch_status is DispatchStatus.SENT:
            sent_at: float = (
                receipt.sent_at
                if receipt.sent_at > 0.0
                else float(self._clock.monotonic())
            )
            try:
                marked = self._ledger.mark_sent(attempt_id, sent_at)
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记出价已发送失败")
        else:
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.UNCERTAIN,
                    receipt.error or "出价发送状态不确定",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记出价不确定失败")
        record = self._emit_action(receipt, ledger_status=marked.status)
        accumulator.bid_actions.append(record)
        return (receipt, record)

    def _wait_result(
        self,
        accumulator: _RoundAccumulator,
        attempt_id: str,
        expected_round: int,
    ) -> _RoundRunResult:
        timing: TimingConfig = self._config.timing
        deadline: float = (
            self._clock.monotonic() + timing.result_timeout_seconds
        )
        while True:
            page: PageObservation = self._eye.sample_page()
            if page.stable and page.window_ok and page.foreground:
                if page.page is PageKind.AUCTION_ROUND:
                    if page.round_no == expected_round:
                        pass
                    elif page.round_no == expected_round + 1:
                        return self._confirm_bid_result(
                            accumulator,
                            attempt_id,
                            next_round=page.round_no,
                        )
                    else:
                        self._mark_bid_uncertain(
                            accumulator,
                            attempt_id,
                            f"出价后出现非预期回合 {page.round_no}",
                        )
                        raise _AutomationAbort(
                            RunEndReason.ROUND_SEQUENCE_VIOLATION,
                            f"出价后回合号从 {expected_round} 跳到 {page.round_no}",
                        )
                elif page.page is PageKind.AUCTION_SETTLEMENT:
                    return self._confirm_bid_result(
                        accumulator, attempt_id, next_round=0
                    )
            if self._clock.monotonic() >= deadline:
                self._mark_bid_uncertain(
                    accumulator,
                    attempt_id,
                    "等待公示/下一回合/结算超时，出价结果未确认",
                )
                raise _AutomationAbort(
                    RunEndReason.BID_NOT_CONFIRMED,
                    "提交后未在超时内确认出价结果；不重发，账本保留未决状态",
                )
            self._sleep_poll()

    def _mark_bid_uncertain(
        self,
        accumulator: _RoundAccumulator,
        attempt_id: str,
        detail: str,
    ) -> None:
        action: ActionRecord | None = None
        for candidate in reversed(accumulator.bid_actions):
            if candidate.receipt.action is ActionKind.SUBMIT_BID:
                action = candidate
                break
        if action is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "缺少出价提交记录"
            )
        marked: ActionLedgerEntry
        if action.ledger_status in (
            ActionLedgerStatus.SENT,
            ActionLedgerStatus.UNCERTAIN,
        ):
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.UNCERTAIN,
                    detail,
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记出价未确认失败")
            updated: ActionRecord = self._emit_action(
                action.receipt,
                ledger_status=marked.status,
                effect_confirmed=False,
            )
            accumulator.bid_actions[-1] = updated
            self._emit(
                EventKind.WARNING,
                "出价结果未确认；账本保留未决状态，绝不自动重发",
            )

    def _confirm_bid_result(
        self,
        accumulator: _RoundAccumulator,
        attempt_id: str,
        *,
        next_round: int,
    ) -> _RoundRunResult:
        try:
            marked: ActionLedgerEntry = self._ledger.mark_status(
                attempt_id,
                ActionLedgerStatus.CONFIRMED,
                "观察到下一回合/结算：出价回合已结束，不再重试（未独立校验出价记录）",
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "确认出价结果时写账本失败")
        action: ActionRecord | None = None
        for candidate in reversed(accumulator.bid_actions):
            if candidate.receipt.action is ActionKind.SUBMIT_BID:
                action = candidate
                break
        if action is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "缺少出价提交记录"
            )
        updated: ActionRecord = self._emit_action(
            action.receipt,
            ledger_status=marked.status,
            effect_confirmed=True,
        )
        if accumulator.bid_actions:
            accumulator.bid_actions[-1] = updated
        accumulator.outcome = RoundOutcome.BID_CONFIRMED
        self._finalize_round_record(accumulator)
        if next_round == 0:
            return _RoundRunResult.SETTLEMENT
        self._round_no = next_round
        self._update_marker_round(next_round)
        self._enter_round(
            RoundState.ROUND_SYNC,
            f"第 {accumulator.round_no} 回合出价已确认，进入第 {next_round} 回合",
        )
        if self._stop.is_requested():
            raise _StopSignal()
        return _RoundRunResult.NEXT_ROUND
