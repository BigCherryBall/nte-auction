"""退出执行子流程：打开确认框 → 确认一次 → 等回安全页面；失败不回落到出价。"""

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
from nte_auction.domain.enums import PageKind, RoundOutcome, RunEndReason
from nte_auction.domain.observations import PageObservation

from .action_ledger import ActionLedgerError

from .flow_types import (
    _AutomationAbort,
    _EXIT_CONFIRMED_PAGES,
    _RoundAccumulator,
    _StopSignal,
)


class ExitFlowMixin:
    """退出执行子流程；确认只执行一次且不回落出价。"""

    def _exit_transaction(self, accumulator: _RoundAccumulator) -> None:
        timing: TimingConfig = self._config.timing
        expected_round: int = accumulator.round_no
        marked: ActionLedgerEntry
        self._checkpoint()
        page: PageObservation | None = self._wait_for_round_page(
            self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=True,
        )
        if page is None or page.round_no != expected_round:
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "退出前无法确认仍在同一回合，未执行退出且不出价",
            )
        self._checkpoint()

        open_id: str = self._new_attempt_id(
            ActionKind.OPEN_EXIT_CONFIRM, expected_round
        )
        try:
            open_receipt: InputReceipt = self._hand.open_exit_confirm(open_id)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                f"打开退出确认框异常：{type(exc).__name__}: {exc}",
            ) from exc
        self._validate_receipt(
            open_receipt,
            kind=ActionKind.OPEN_EXIT_CONFIRM,
            attempt_id=open_id,
            round_no=expected_round,
        )
        open_record: ActionRecord = self._emit_action(open_receipt)
        accumulator.exit_actions.append(open_record)
        if open_receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "点击退出图标未发送；不出价",
            )
        confirm_page: PageObservation | None = self._wait_for_page_kind(
            PageKind.EXIT_CONFIRM,
            self._clock.monotonic() + timing.observation_timeout_seconds,
            check_stop=False,
        )
        if confirm_page is None:
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "未确认出现退出确认框；不出价且不重试退出",
            )

        # 停止请求可以阻止新的不可撤销“确认退出”动作；此时停在确认框，不自动确认。
        self._checkpoint()
        confirm_id: str = self._new_attempt_id(
            ActionKind.CONFIRM_EXIT, expected_round
        )
        entry: ActionLedgerEntry = ActionLedgerEntry(
            attempt_id=confirm_id,
            run_id=self._run_id,
            game_id=self._game_id,
            round_no=expected_round,
            kind=ActionKind.CONFIRM_EXIT,
            target="confirm_exit",
            status=ActionLedgerStatus.PLANNED,
            updated_at=float(self._clock.monotonic()),
        )
        try:
            self._ledger.plan(entry)
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "退出确认意图落盘失败，未确认退出")
        if self._stop.is_requested():
            try:
                self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.FAILED,
                    "用户停止，尚未发送退出确认",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "取消未发送的退出确认失败")
            raise _StopSignal()
        hand_error: str | None = None
        confirm_receipt: InputReceipt | None = None
        try:
            confirm_receipt = self._hand.confirm_exit(confirm_id)
        except Exception as exc:
            hand_error = f"{type(exc).__name__}: {exc}"
        if confirm_receipt is None:
            now: float = self._clock.monotonic()
            try:
                marked = self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.UNCERTAIN,
                    f"退出确认调用异常，按可能已发送处理：{hand_error}",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记退出确认不确定失败")
            synthetic: InputReceipt = InputReceipt(
                attempt_id=confirm_id,
                action=ActionKind.CONFIRM_EXIT,
                target="confirm_exit",
                round_no=expected_round,
                dispatch_status=DispatchStatus.UNCERTAIN,
                sent_at=now,
                error=hand_error,
            )
            confirm_record: ActionRecord = self._emit_action(
                synthetic, ledger_status=marked.status
            )
            accumulator.exit_actions.append(confirm_record)
        else:
            self._validate_receipt(
                confirm_receipt,
                kind=ActionKind.CONFIRM_EXIT,
                attempt_id=confirm_id,
                round_no=expected_round,
            )
            if confirm_receipt.dispatch_status is DispatchStatus.NOT_SENT:
                try:
                    marked = self._ledger.mark_status(
                        confirm_id,
                        ActionLedgerStatus.FAILED,
                        confirm_receipt.error or "手明确未发送退出确认",
                    )
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "标记退出确认未发送失败")
                accumulator.exit_actions.append(
                    self._emit_action(
                        confirm_receipt, ledger_status=marked.status
                    )
                )
                raise _AutomationAbort(
                    RunEndReason.EXIT_NOT_CONFIRMED,
                    "退出确认输入未发送；已决定退出，不会回落到出价",
                )
            if confirm_receipt.dispatch_status is DispatchStatus.SENT:
                sent_at: float = (
                    confirm_receipt.sent_at
                    if confirm_receipt.sent_at > 0.0
                    else float(self._clock.monotonic())
                )
                try:
                    marked = self._ledger.mark_sent(confirm_id, sent_at)
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "标记退出确认已发送失败")
            else:
                try:
                    marked = self._ledger.mark_status(
                        confirm_id,
                        ActionLedgerStatus.UNCERTAIN,
                        confirm_receipt.error or "退出确认发送状态不确定",
                    )
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "标记退出确认不确定失败")
            accumulator.exit_actions.append(
                self._emit_action(
                    confirm_receipt, ledger_status=marked.status
                )
            )

        left_page: PageObservation | None = None
        deadline: float = (
            self._clock.monotonic() + timing.observation_timeout_seconds
        )
        while True:
            current: PageObservation = self._eye.sample_page()
            if (
                current.stable
                and current.window_ok
                and current.foreground
                and current.page in _EXIT_CONFIRMED_PAGES
            ):
                left_page = current
                break
            if self._clock.monotonic() >= deadline:
                break
            self._sleep_poll()
        if left_page is None:
            try:
                marked = self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.UNCERTAIN,
                    "退出确认已发出，但未确认离开当前对局",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记退出确认不确定失败")
            if accumulator.exit_actions:
                last: ActionRecord = accumulator.exit_actions[-1]
                accumulator.exit_actions[-1] = self._emit_action(
                    last.receipt,
                    ledger_status=marked.status,
                    effect_confirmed=False,
                )
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "退出确认已发出，但未确认返回大世界/拍卖主页；不会回落到出价",
            )

        try:
            marked = self._ledger.mark_status(
                confirm_id,
                ActionLedgerStatus.CONFIRMED,
                "眼睛确认已退出本局并返回安全页面",
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "确认退出结果时写账本失败")
        if accumulator.exit_actions:
            last = accumulator.exit_actions[-1]
            accumulator.exit_actions[-1] = self._emit_action(
                last.receipt,
                ledger_status=marked.status,
                effect_confirmed=True,
            )
        accumulator.outcome = RoundOutcome.EXITED
        self._finalize_round_record(accumulator)
