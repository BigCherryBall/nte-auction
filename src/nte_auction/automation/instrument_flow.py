"""道具使用子流程：意图落盘 → 发送一次 → 确认/不确认 → 记入本局已用。"""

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
from nte_auction.domain.enums import (
    EventKind,
    InstrumentId,
    InstrumentSkipReason,
    PageKind,
    RunEndReason,
)
from nte_auction.domain.observations import PageObservation, RoundObservation

from .action_ledger import ActionLedgerError

from .flow_types import _AutomationAbort, _RoundAccumulator, _StopSignal


# P7 实机 2026-12-20 21:45 截图时序：use_instrument 返回（倒计时 00:39）后，
# 仪器卡先滑入（+1.9s 时估价仍是旧值 950、网格还是旧轮廓），约 +3.05s 才看到
# 新估价 87,805 与 6 件真身；若立即 read_round，初始 HUD 是旧估价 310,760，
# 三页滚动却已采到新状态 430,386，对账 delta=-119,626，白费一次三页读取。
# 等效果动画落地后再进行确认读取；最多取动作超时的 1/4（避免测试短超时被拖慢）。
_INSTRUMENT_EFFECT_SETTLE_SECONDS: float = 3.5


class InstrumentFlowMixin:
    """道具使用与确认子流程；绝不自动重试。"""

    def _apply_instrument(
        self,
        accumulator: _RoundAccumulator,
        instrument_id: InstrumentId,
    ) -> tuple[RoundObservation | None, bool]:
        """发送一次仪器使用；返回 (确认后的新快照|None, 是否可能已发出)。"""
        self._checkpoint()
        timing: TimingConfig = self._config.timing
        page: PageObservation | None = self._wait_for_round_page(
            self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=True,
        )
        if page is None:
            raise _AutomationAbort(
                RunEndReason.OBSERVATION_TIMEOUT,
                "使用道具前无法确认仍在当前回合，未创建道具意图",
            )
        if page.round_no != accumulator.round_no:
            raise _AutomationAbort(
                RunEndReason.ROUND_SEQUENCE_VIOLATION,
                f"使用道具前回合从 {accumulator.round_no} 变为 {page.round_no}",
            )
        self._checkpoint()
        marked: ActionLedgerEntry
        attempt_id: str = self._new_attempt_id(
            ActionKind.USE_INSTRUMENT, accumulator.round_no
        )
        entry: ActionLedgerEntry = ActionLedgerEntry(
            attempt_id=attempt_id,
            run_id=self._run_id,
            game_id=self._game_id,
            round_no=accumulator.round_no,
            kind=ActionKind.USE_INSTRUMENT,
            target=instrument_id.value,
            status=ActionLedgerStatus.PLANNED,
            instrument_id=instrument_id,
            updated_at=float(self._clock.monotonic()),
        )
        try:
            self._ledger.plan(entry)
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "道具意图落盘失败，未发送")
        if self._stop.is_requested():
            try:
                self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.FAILED,
                    "用户停止，尚未发送道具",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "取消道具意图失败")
            raise _StopSignal()

        hand_error: str | None = None
        receipt: InputReceipt | None = None
        try:
            receipt = self._hand.use_instrument(
                attempt_id,
                instrument_id,
                used_instruments=frozenset(self._used_instruments),
            )
        except Exception as exc:
            hand_error = f"{type(exc).__name__}: {exc}"
        if receipt is None:
            now: float = self._clock.monotonic()
            try:
                marked: ActionLedgerEntry = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.UNCERTAIN,
                    f"手调用异常，按可能已发送处理：{hand_error}",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记道具结果不确定失败")
            synthetic: InputReceipt = InputReceipt(
                attempt_id=attempt_id,
                action=ActionKind.USE_INSTRUMENT,
                target=instrument_id.value,
                round_no=accumulator.round_no,
                dispatch_status=DispatchStatus.UNCERTAIN,
                sent_at=now,
                error=hand_error,
            )
            accumulator.instrument_action = self._emit_action(
                synthetic, ledger_status=marked.status
            )
            self._used_instruments.add(instrument_id)
            return (
                self._confirm_instrument(accumulator, instrument_id, attempt_id),
                True,
            )

        self._validate_receipt(
            receipt,
            kind=ActionKind.USE_INSTRUMENT,
            attempt_id=attempt_id,
            round_no=accumulator.round_no,
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.FAILED,
                    receipt.error or "手明确未发送道具",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记道具未发送失败")
            accumulator.instrument_action = self._emit_action(
                receipt, ledger_status=marked.status
            )
            accumulator.instrument_skip_reason = InstrumentSkipReason.NOT_SENT
            return (None, False)
        if receipt.dispatch_status is DispatchStatus.SENT:
            sent_at: float = (
                receipt.sent_at
                if receipt.sent_at > 0.0
                else float(self._clock.monotonic())
            )
            try:
                marked = self._ledger.mark_sent(attempt_id, sent_at)
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记道具已发送失败")
        else:
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.UNCERTAIN,
                    receipt.error or "手无法确认道具是否发出",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记道具不确定失败")
        accumulator.instrument_action = self._emit_action(
            receipt, ledger_status=marked.status
        )
        self._used_instruments.add(instrument_id)
        return (
            self._confirm_instrument(accumulator, instrument_id, attempt_id),
            True,
        )

    def _confirm_instrument(
        self,
        accumulator: _RoundAccumulator,
        instrument_id: InstrumentId,
        attempt_id: str,
    ) -> RoundObservation | None:
        timing: TimingConfig = self._config.timing
        settle_seconds: float = min(
            _INSTRUMENT_EFFECT_SETTLE_SECONDS,
            max(0.0, timing.action_timeout_seconds * 0.25),
        )
        if settle_seconds > 0.0:
            # 不在等待期间检查 STOP：道具已发送，先等确认读取完成并收尾账本；
            # 否则会留下未决动作、挡住下一次运行（既有停止语义）。
            self._clock.sleep(settle_seconds)
        deadline: float = (
            self._clock.monotonic() + timing.action_timeout_seconds
        )
        confirmed_observation: RoundObservation | None = None
        while True:
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is PageKind.AUCTION_ROUND
                and page.round_no == accumulator.round_no
            ):
                observation: RoundObservation | None = self._eye.read_round()
                if (
                    observation is not None
                    and observation.round_no == accumulator.round_no
                    and observation.used_instrument_this_round is instrument_id
                    and observation.buff is not None
                ):
                    confirmed_observation = observation
                    break
            if self._clock.monotonic() >= deadline:
                break
            self._sleep_poll()
        action: ActionRecord | None = accumulator.instrument_action
        marked: ActionLedgerEntry
        if action is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "缺少道具动作记录"
            )
        if confirmed_observation is not None:
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.CONFIRMED,
                    "眼睛确认本回合已使用该仪器",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "确认道具结果时写账本失败")
            accumulator.instrument_action = self._emit_action(
                action.receipt,
                ledger_status=marked.status,
                effect_confirmed=True,
            )
            return confirmed_observation
        try:
            marked = self._ledger.mark_status(
                attempt_id,
                ActionLedgerStatus.UNCERTAIN,
                "道具使用已发出，但未确认效果；本局后续不再使用",
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "标记道具结果不确定失败")
        accumulator.instrument_action = self._emit_action(
            action.receipt,
            ledger_status=marked.status,
            effect_confirmed=False,
        )
        self._emit(
            EventKind.WARNING,
            f"道具 {instrument_id.value} 发送后未确认效果，按可能已用处理，不重试",
        )
        return None

    def _upgrade_instrument_confirmation(
        self,
        accumulator: _RoundAccumulator,
        final_snapshot: RoundObservation,
        chosen: InstrumentId | None,
    ) -> None:
        if chosen is None or accumulator.instrument_action is None:
            return
        if final_snapshot.used_instrument_this_round is not chosen:
            return
        action: ActionRecord = accumulator.instrument_action
        if action.effect_confirmed:
            return
        attempt_id: str | None = self._find_attempt_id(
            accumulator, ActionKind.USE_INSTRUMENT
        )
        if attempt_id is None:
            return
        marked: ActionLedgerEntry
        try:
            marked = self._ledger.mark_status(
                attempt_id,
                ActionLedgerStatus.CONFIRMED,
                "最终快照确认本回合已使用该仪器",
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "补记道具确认状态失败")
        accumulator.instrument_action = self._emit_action(
            action.receipt,
            ledger_status=marked.status,
            effect_confirmed=True,
        )
