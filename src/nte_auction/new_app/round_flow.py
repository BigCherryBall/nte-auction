"""新中枢单回合流程：道具/观测/网格/估价/举报/退出/结算观测与记录收尾。"""

from __future__ import annotations

from collections.abc import Sequence

from nte_auction.adapter.inputs import (
    InputAssemblyError,
    build_bidding_input,
    build_estimation_input,
)
from nte_auction.adapter.perception import (
    PerceptionAssemblyError,
    round_observation_from_read,
    settlement_observation_from_read,
)
from nte_auction.domain.actions import (
    ActionKind,
    ActionLedgerEntry,
    ActionLedgerStatus,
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
    InstrumentId,
    InstrumentSkipReason,
    PageKind,
    RoundOutcome,
    RoundState,
    RunEndReason,
)
from nte_auction.domain.observations import (
    ReportObservation,
    RoundObservation,
    SettlementObservation,
)
from nte_auction.domain.records import RoundRecord
from nte_auction.models.bidding import (
    BiddingIntent,
    BiddingModelInput,
    BiddingModelOutput,
    Player,
)
from nte_auction.models.contracts import MAX_ROUND, FieldBuff
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
    Reliability,
)
from nte_auction.navigation import (
    ActionExecutionResult,
    NavigationResult,
    NavigationStatus,
    PageId,
    PageVisit,
)
from nte_auction.perception.frame import Frame
from nte_auction.perception.grid import (
    GridCaptureResult,
    GridReconciliationStatus,
)
from nte_auction.perception.hud import ScreenRead
from nte_auction.perception.observations import (
    RoundDisplayMode,
    RoundHudObservation,
)
from nte_auction.agent.layout import GridScrollTarget
from nte_auction.common.log import get_logger
from nte_auction.perception.page import RoundOverlay

from .budget import TimeBudget
from .flow_support import (
    bid_entry_page_id,
    round_page_id,
)
from .flow_types import (
    _AutomationAbort,
    _RoundAccumulator,
    _RoundRunResult,
    _StopSignal,
)
from .ledger import ActionLedgerError
from .observer import (
    RoundHudReading,
    SettlementHudReading,
)
from .policies import (
    decide_exit,
    decide_instrument,
    effective_players,
    newly_exited_player_indices,
)
from .setup import SetupStopped

_LOGGER = get_logger("new_app.round_flow")
_MAX_ROUND_OBSERVATION_FAILURES: int = 2
_MAX_SETTLEMENT_OBSERVATION_FAILURES: int = 2
_INSTRUMENT_EFFECT_SETTLE_SECONDS: float = 3.5
_SETTLEMENT_REQUIRED_FIELD_PREFIXES: tuple[str, ...] = (
    "winner_name:",
    "deal_price:",
    "actual_value:",
    "profit_loss:",
    "bonus:",
    "system_estimate:",
)


def _buff_system_undercount_accepted(grid: GridCaptureResult) -> bool:
    """加倍回合的“自算下界高于官方估价”折中放行。

    这是对官方当前估价少算未揭盲彩色轮廓加倍问题的**临时工程折中**；
    后续若搞清官方计算机制，可能回退或调整本函数及其调用处。

    仅用于 **回合观测**：GOLD_DOUBLE / PURPLE_DOUBLE 局，若识别转换与结构
    完整（``complete=True`` 且无任何 conversion issue）、没有不可计价项、
    对账为 MISMATCH，并且严格满足::

        system_estimate < lower_bound < 2 * system_estimate

    则按自算下界继续，不重新采样。结算不调用本函数，仍严格对账。
    """
    if not isinstance(grid, GridCaptureResult):
        raise TypeError("grid 必须是 GridCaptureResult")
    if grid.buff not in (FieldBuff.GOLD_DOUBLE, FieldBuff.PURPLE_DOUBLE):
        return False
    if not grid.complete or grid.conversion_issues:
        return False
    recon = grid.reconciliation
    if recon.status is not GridReconciliationStatus.MISMATCH:
        return False
    if recon.uncounted_items != 0:
        return False
    estimate: int = recon.system_estimate
    lower_bound: int = recon.lower_bound
    return estimate > 0 and estimate < lower_bound < 2 * estimate


class RoundFlowMixin:
    """单回合与回合内子流程（道具、观测、结算）；由 NewAppEngine 组合。"""

    # ── 回合主流程 ─────────────────────────────────────────────────────────
    def _run_round(self, round_no: int) -> _RoundRunResult:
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
        self._await_round_page(
            round_no,
            deadline=self._clock.monotonic()
            + timing.observation_timeout_seconds,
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
        policy: InstrumentPolicy = self._config.round_instrument_policies[
            round_no - 1
        ]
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
                    f"第 {round_no} 回合：时间预算不足，跳过可选道具",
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
            final_snapshot = after_use_observation
        else:
            final_snapshot = self._await_round_observation(
                round_no,
                deadline=self._clock.monotonic()
                + timing.observation_timeout_seconds,
                check_stop=True,
                failure_reason=RunEndReason.OBSERVATION_TIMEOUT,
                used_instrument=(
                    decision.chosen if instrument_was_sent else None
                ),
            )
            if decision.chosen is not None and instrument_was_sent:
                self._upgrade_instrument_confirmation(
                    accumulator, final_snapshot, decision.chosen
                )
        accumulator.final_snapshot = final_snapshot
        accumulator.round_read = self._last_round_read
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

    # ── 回合完整观测/网格采样 ──────────────────────────────────────────────
    def _round_observation_ready(
        self, reading: RoundHudReading, round_no: int
    ) -> tuple[bool, str]:
        read: ScreenRead = reading.read
        hud: RoundHudObservation = reading.hud
        if read.page.page is not PageKind.AUCTION_ROUND:
            return (False, f"当前页面不是回合页：{read.page.page.value}")
        if read.page.round_no != round_no or hud.round_no != round_no:
            return (
                False,
                f"页面回合号不一致：page={read.page.round_no}, hud={hud.round_no}, "
                f"期望={round_no}",
            )
        if hud.overlay is not RoundOverlay.NONE:
            return (False, f"回合页存在弹层 {hud.overlay.value}")
        if hud.display_mode is not RoundDisplayMode.NORMAL:
            return (False, f"回合页处于公示/非正常布局：{hud.display_mode.value}")
        if not hud.history_complete:
            return (False, "回合历史槽未读完整")
        if hud.buff is None:
            return (False, "回合 HUD 未读到 buff")
        if hud.venue is None:
            return (False, "回合 HUD 未读到会场")
        if hud.system_estimate <= 0:
            return (False, "当前估价未读到（system_estimate=0）")
        blocking: list[str] = [
            issue
            for issue in read.issues
            if not issue.startswith("assistant:")
        ]
        if blocking:
            return (False, "回合 HUD 存在未解决质量问题：" + "；".join(blocking[:4]))
        return (True, "")

    def _sample_grid_pages(self, round_no: int) -> list[Frame] | None:
        batch_id: int = self._observer.begin_batch()
        flush_id: str = self._new_attempt_id(ActionKind.SCROLL_GRID, round_no)
        flush_receipt: InputReceipt = self._hand.flush_grid_scrollbar(
            flush_id, round_no=round_no
        )
        self._validate_receipt(
            flush_receipt,
            kind=ActionKind.SCROLL_GRID,
            attempt_id=flush_id,
            round_no=round_no,
        )
        if flush_receipt.dispatch_status is not DispatchStatus.SENT:
            self._last_observation_error = (
                "网格预滚未成功发送："
                + (flush_receipt.error or flush_receipt.dispatch_status.value)
            )
            return None
        frames: list[Frame] = []
        for target in (
            GridScrollTarget.TOP,
            GridScrollTarget.MIDDLE,
            GridScrollTarget.BOTTOM,
        ):
            scroll_id: str = self._new_attempt_id(
                ActionKind.SCROLL_GRID, round_no
            )
            receipt: InputReceipt = self._hand.scroll_grid(
                scroll_id, target, round_no=round_no
            )
            self._validate_receipt(
                receipt,
                kind=ActionKind.SCROLL_GRID,
                attempt_id=scroll_id,
                round_no=round_no,
            )
            if receipt.dispatch_status is not DispatchStatus.SENT:
                self._last_observation_error = (
                    f"网格滚动 {target.value} 未成功发送："
                    + (receipt.error or receipt.dispatch_status.value)
                )
                return None
            frame: Frame | None = None
            for capture_attempt in range(2):
                frame = self._observer.capture_grid_frame(batch_id)
                if frame is not None:
                    break
                if capture_attempt == 0:
                    self._sleep_poll()
            if frame is None:
                self._last_observation_error = (
                    f"网格滚动 {target.value} 后未取得可信稳定截图："
                    + (self._observer.last_error or "unknown")
                )
                return None
            frames.append(frame)
        return_id: str = self._new_attempt_id(ActionKind.SCROLL_GRID, round_no)
        top_receipt: InputReceipt = self._hand.scroll_grid(
            return_id, GridScrollTarget.TOP, round_no=round_no
        )
        self._validate_receipt(
            top_receipt,
            kind=ActionKind.SCROLL_GRID,
            attempt_id=return_id,
            round_no=round_no,
        )
        if top_receipt.dispatch_status is not DispatchStatus.SENT:
            self._last_observation_error = (
                "网格采样后回顶未成功发送："
                + (top_receipt.error or top_receipt.dispatch_status.value)
            )
            return None
        return frames

    def _read_round_snapshot(
        self,
        reading: RoundHudReading,
        round_no: int,
        *,
        used_instrument: InstrumentId | None,
    ) -> RoundObservation | None:
        frames: list[Frame] | None = self._sample_grid_pages(round_no)
        if frames is None:
            return None
        grid: GridCaptureResult | None = self._observer.merge_grid(
            frames,
            system_estimate=reading.hud.system_estimate,
            buff=reading.hud.buff,
            round_no=round_no,
            tag="round-grid",
            base_frame=reading.frame,
        )
        if grid is None:
            self._last_observation_error = (
                "网格三页合并失败：" + (self._observer.last_error or "unknown")
            )
            return None
        accepted_undercount: bool = _buff_system_undercount_accepted(grid)
        try:
            observation: RoundObservation = round_observation_from_read(
                reading.read,
                grid,
                assistant=self._assistant,
                require_verified=not accepted_undercount,
                used_instrument_this_round=used_instrument,
            )
        except (PerceptionAssemblyError, ValueError) as exc:
            self._last_observation_error = f"回合观测适配失败：{exc}"
            return None
        if accepted_undercount:
            recon = grid.reconciliation
            self._emit(
                EventKind.WARNING,
                f"第 {round_no} 回合加倍局对账折中：自算下界 "
                f"{recon.lower_bound} 高于系统估价 {recon.system_estimate}"
                f"（<2×系统估价），按自算下界继续，不重新采样",
            )
        self._last_observation_error = None
        return observation

    def _remember_round_reading(
        self, reading: RoundHudReading, round_no: int, observation: RoundObservation
    ) -> None:
        self._last_round_read = reading.read
        self._last_round_no = round_no
        self._last_round_buff = observation.buff
        for player in observation.players:
            if player.is_myself:
                self._self_name = player.name
                break

    def _await_round_observation(
        self,
        round_no: int,
        *,
        deadline: float,
        check_stop: bool,
        failure_reason: RunEndReason,
        used_instrument: InstrumentId | None = None,
    ) -> RoundObservation:
        read_failures: int = 0
        last_error: str = "未取得完整回合观测"
        while True:
            if check_stop:
                self._checkpoint()
            reading: RoundHudReading | None = self._observer.read_round_hud()
            if reading is None:
                last_error = (
                    self._observer.last_error or "完整回合 HUD 读取失败"
                )
                read_failures += 1
            else:
                if reading.hud.round_no != round_no:
                    raise _AutomationAbort(
                        RunEndReason.ROUND_SEQUENCE_VIOLATION,
                        "页面回合号与回合快照回合号不一致："
                        f"hud={reading.hud.round_no}, 期望={round_no}",
                    )
                ready: bool
                problem: str
                ready, problem = self._round_observation_ready(reading, round_no)
                if not ready:
                    last_error = problem
                    read_failures += 1
                else:
                    observation: RoundObservation | None = (
                        self._read_round_snapshot(
                            reading,
                            round_no,
                            used_instrument=used_instrument,
                        )
                    )
                    if observation is not None:
                        self._remember_round_reading(
                            reading, round_no, observation
                        )
                        return observation
                    last_error = (
                        self._last_observation_error
                        or self._observer.last_error
                        or "回合观测构造失败"
                    )
                    read_failures += 1
            if read_failures >= _MAX_ROUND_OBSERVATION_FAILURES:
                raise _AutomationAbort(
                    failure_reason,
                    f"连续 {read_failures} 次未取得完整回合观测，停止重试："
                    f"{last_error}",
                )
            if self._clock.monotonic() >= deadline:
                raise _AutomationAbort(
                    failure_reason,
                    f"等待第 {round_no} 回合完整稳定观测超时：{last_error}",
                )
            self._sleep_poll()

    # ── 道具使用子流程 ─────────────────────────────────────────────────────
    def _apply_instrument(
        self,
        accumulator: _RoundAccumulator,
        instrument_id: InstrumentId,
    ) -> tuple[RoundObservation | None, bool]:
        self._checkpoint()
        timing: TimingConfig = self._config.timing
        self._await_round_page(
            accumulator.round_no,
            deadline=self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=True,
            failure_reason=RunEndReason.OBSERVATION_TIMEOUT,
        )
        self._checkpoint()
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

        # 打开仪器列表属于页面跳转，统一走 static navigation。
        open_result: NavigationResult = self._execute_transition_raw(
            f"round_{accumulator.round_no}_to_instrument_list"
        )
        if open_result.status is NavigationStatus.STOPPED:
            self._mark_use_failed_best_effort(attempt_id, "用户停止，尚未发送道具")
            raise _StopSignal()
        if open_result.status is not NavigationStatus.REACHED:
            self._mark_use_failed_best_effort(
                attempt_id,
                "打开局内仪器列表失败，尚未发送道具："
                + (open_result.error or open_result.status.value),
            )
            raise _AutomationAbort(
                RunEndReason.OBSERVATION_TIMEOUT,
                "打开局内仪器列表失败：status="
                f"{open_result.status.value}，error={open_result.error or '无详情'}",
            )
        self._checkpoint()

        hand_error: str | None = None
        receipt: InputReceipt | None = None
        try:
            receipt = self._hand.use_instrument_in_open_list(
                attempt_id,
                instrument_id,
                round_no=accumulator.round_no,
                used_instruments=frozenset(self._used_instruments),
            )
        except Exception as exc:
            hand_error = f"{type(exc).__name__}: {exc}"
        if receipt is None:
            now: float = float(self._clock.monotonic())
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
            self._await_instrument_list_use_result(accumulator)
            return (
                self._confirm_instrument(
                    accumulator, instrument_id, attempt_id
                ),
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
            # 仪器列表已由导航打开；手明确未发送时列表可能仍开着，保持当前页为
            # 列表页，后续完整回合观测会失败并安全中止。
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
        self._await_instrument_list_use_result(accumulator)
        return (
            self._confirm_instrument(accumulator, instrument_id, attempt_id),
            True,
        )

    def _await_instrument_list_use_result(
        self, accumulator: _RoundAccumulator
    ) -> None:
        """使用仪器后走静态纯等待边确认自动关闭并回到当前回合。

        “点击仪器行/使用按钮”是业务流程动作，游戏会自动关闭仪器列表；本方法只
        执行 ``round_N_instrument_list_use_result``（action=None）等待并验证目标
        页面，当前页由导航结果 ``visit`` 更新，不手工改 ``_current_page``。
        """
        result: NavigationResult = self._execute_transition_raw(
            f"round_{accumulator.round_no}_instrument_list_use_result"
        )
        if result.status is NavigationStatus.REACHED:
            return
        detail: str = result.error or result.status.value
        action: ActionRecord | None = accumulator.instrument_action
        if action is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "缺少道具动作记录"
            )
        try:
            marked: ActionLedgerEntry = self._ledger.mark_status(
                action.receipt.attempt_id,
                ActionLedgerStatus.UNCERTAIN,
                "道具已发出或可能已发出，但未确认自动关闭仪器列表返回回合："
                f"{detail}",
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "标记道具返回未确认失败")
        accumulator.instrument_action = self._emit_action(
            action.receipt,
            ledger_status=marked.status,
            effect_confirmed=False,
        )
        if result.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        raise _AutomationAbort(
            RunEndReason.OBSERVATION_TIMEOUT,
            "使用仪器后未确认返回当前回合：status="
            f"{result.status.value}，error={detail}",
        )

    def _mark_use_failed_best_effort(self, attempt_id: str, detail: str) -> None:
        try:
            self._ledger.mark_status(
                attempt_id, ActionLedgerStatus.FAILED, detail
            )
        except ActionLedgerError:
            pass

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
            self._clock.sleep(settle_seconds)
        deadline: float = self._clock.monotonic() + timing.action_timeout_seconds
        confirmed_observation: RoundObservation | None = None
        while True:
            reading: RoundHudReading | None = self._observer.read_round_hud()
            if reading is not None and reading.hud.round_no == accumulator.round_no:
                ready: bool
                _problem: str
                ready, _problem = self._round_observation_ready(
                    reading, accumulator.round_no
                )
                if ready:
                    observation: RoundObservation | None = (
                        self._read_round_snapshot(
                            reading,
                            accumulator.round_no,
                            used_instrument=instrument_id,
                        )
                    )
                    if observation is not None:
                        self._remember_round_reading(
                            reading, accumulator.round_no, observation
                        )
                        confirmed_observation = observation
                        break
            if self._clock.monotonic() >= deadline:
                break
            self._sleep_poll()
        action: ActionRecord | None = accumulator.instrument_action
        if action is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "缺少道具动作记录"
            )
        marked: ActionLedgerEntry
        if confirmed_observation is not None:
            try:
                marked = self._ledger.mark_status(
                    attempt_id,
                    ActionLedgerStatus.CONFIRMED,
                    "观察确认本回合已使用该仪器",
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
        attempt_id: str = action.receipt.attempt_id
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

    # ── 估价 ────────────────────────────────────────────────────────────────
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
            output: EstimationModelOutput = self._valuation.forward(model_input)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.VALUATION_FAILED,
                f"估价模型异常：{type(exc).__name__}: {exc}",
            ) from exc
        if not isinstance(output, EstimationModelOutput):
            raise _AutomationAbort(
                RunEndReason.VALUATION_FAILED,
                "估价模型没有返回 EstimationModelOutput",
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

    # ── 举报检查 ────────────────────────────────────────────────────────────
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
        confirmed_page: PageVisit | None = self._try_wait_round_page(
            accumulator.round_no,
            timeout_seconds=timing.action_timeout_seconds,
            check_stop=True,
        )
        if confirmed_page is None:
            accumulator.report_check = ReportCheckRecord(
                performed=False,
                skip_reason=ReportSkipReason.PAGE_NOT_CONFIRMED,
            )
            return
        self._checkpoint()
        open_result: NavigationResult = self._execute_transition_raw(
            f"round_{accumulator.round_no}_to_report"
        )
        if open_result.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        open_action: ActionExecutionResult | None = open_result.action_result
        if open_result.status is NavigationStatus.ACTION_FAILED:
            if (
                open_action is not None
                and open_action.dispatch_status is DispatchStatus.NOT_SENT
            ):
                accumulator.report_check = ReportCheckRecord(
                    performed=False,
                    skip_reason=ReportSkipReason.NOT_SENT,
                )
                return
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                "打开举报界面失败："
                + (open_result.error or "无详情"),
            )
        if open_result.status is not NavigationStatus.REACHED:
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                "举报界面未确认打开，不能安全继续出价："
                + (open_result.error or open_result.status.value),
            )
        levels_observation: ReportObservation | None = None
        read_deadline: float = (
            self._clock.monotonic() + timing.action_timeout_seconds
        )
        while True:
            if self._last_round_read is None:
                break
            levels_observation = self._observer.read_report(
                self._last_round_read
            )
            if levels_observation is not None:
                break
            if self._clock.monotonic() >= read_deadline:
                break
            self._sleep_poll()
        close_result: NavigationResult = self._execute_transition_raw(
            "report_to_round_close"
        )
        if close_result.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        if close_result.status is not NavigationStatus.REACHED:
            raise _AutomationAbort(
                RunEndReason.REPORT_CHECK_FAILED,
                "关闭举报界面失败："
                + (close_result.error or close_result.status.value),
            )
        returned_page: PageId | None = (
            None if close_result.visit is None else close_result.visit.page_id
        )
        if returned_page is not round_page_id(accumulator.round_no):
            raise _AutomationAbort(
                RunEndReason.ROUND_SEQUENCE_VIOLATION,
                f"举报检查后页面为 {returned_page.value if returned_page else '未知'}，"
                f"不是第 {accumulator.round_no} 回合",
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
            index for index, player in enumerate(after) if player.has_exited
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

    # ── 出价模型 ────────────────────────────────────────────────────────────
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
            index for index, player in enumerate(players) if player.has_exited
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
            output: BiddingModelOutput = self._bidding.forward(model_input)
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
        _LOGGER.info(
            "第 %d 回合出价模型返回：系统估价=%d，估价模型估价=%d，出价模型出价=%d",
            accumulator.round_no,
            final_snapshot.system_estimate,
            valuation_output.price_estimate,
            output.bid_decision,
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

    # ── 退出执行子流程 ─────────────────────────────────────────────────────
    def _exit_transaction(self, accumulator: _RoundAccumulator) -> None:
        timing: TimingConfig = self._config.timing
        marked: ActionLedgerEntry
        expected_round: int = accumulator.round_no
        self._checkpoint()
        self._await_round_page(
            expected_round,
            deadline=self._clock.monotonic() + timing.action_timeout_seconds,
            check_stop=True,
            failure_reason=RunEndReason.EXIT_NOT_CONFIRMED,
        )
        self._checkpoint()
        open_id: str = self._new_attempt_id(
            ActionKind.OPEN_EXIT_CONFIRM, expected_round
        )
        open_result: NavigationResult = self._execute_transition_raw(
            f"round_{expected_round}_to_exit_confirm"
        )
        open_action: ActionExecutionResult | None = open_result.action_result
        open_receipt: InputReceipt | None = _receipt_from_action(
            open_action,
            attempt_id=open_id,
            kind=ActionKind.OPEN_EXIT_CONFIRM,
            target="round_exit",
            round_no=expected_round,
        )
        if open_receipt is not None:
            accumulator.exit_actions.append(self._emit_action(open_receipt))
        if open_result.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        if open_result.status is not NavigationStatus.REACHED:
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "打开退出确认框失败："
                + (open_result.error or open_result.status.value),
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

        result: NavigationResult = self._execute_transition_raw(
            "exit_confirm_to_safe_confirm"
        )
        action_result: ActionExecutionResult | None = result.action_result
        receipt: InputReceipt | None = _receipt_from_action(
            action_result,
            attempt_id=confirm_id,
            kind=ActionKind.CONFIRM_EXIT,
            target="confirm_exit",
            round_no=expected_round,
        )
        if receipt is None:
            try:
                self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.FAILED,
                    "退出确认动作未发出",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记退出确认失败状态失败")
            if result.status is NavigationStatus.STOPPED:
                raise _StopSignal()
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "退出确认动作未发出："
                + (result.error or result.status.value),
            )

        if result.status is NavigationStatus.STOPPED:
            if receipt.dispatch_status is DispatchStatus.SENT:
                try:
                    marked = self._ledger.mark_sent(
                        confirm_id,
                        _sent_at_or_now(receipt.sent_at, self._clock.monotonic()),
                    )
                    marked = self._ledger.mark_status(
                        confirm_id,
                        ActionLedgerStatus.UNCERTAIN,
                        "退出确认已发出，但等待期间停止，未确认离开当前对局",
                    )
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "标记退出确认停止状态失败")
                accumulator.exit_actions.append(
                    self._emit_action(
                        receipt,
                        ledger_status=marked.status,
                        effect_confirmed=False,
                    )
                )
                raise _StopSignal()
            try:
                marked = self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.FAILED,
                    "停止期间退出确认未发送",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记退出确认失败状态失败")
            accumulator.exit_actions.append(
                self._emit_action(receipt, ledger_status=marked.status)
            )
            raise _StopSignal()

        if result.status is NavigationStatus.REACHED:
            if receipt.dispatch_status is not DispatchStatus.SENT:
                # 到达目标页但回执不是 SENT：按实际回执保守落账，不确认效果。
                try:
                    marked = self._ledger.mark_status(
                        confirm_id,
                        ActionLedgerStatus.UNCERTAIN
                        if receipt.dispatch_status is DispatchStatus.UNCERTAIN
                        else ActionLedgerStatus.FAILED,
                        "退出确认回执与到达结果不一致，未确认效果",
                    )
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "标记退出确认异常回执失败")
                accumulator.exit_actions.append(
                    self._emit_action(
                        receipt, ledger_status=marked.status
                    )
                )
                raise _AutomationAbort(
                    RunEndReason.EXIT_NOT_CONFIRMED,
                    "退出确认回执不是 SENT，未确认退出效果",
                )
            sent_at: float = _sent_at_or_now(
                receipt.sent_at, self._clock.monotonic()
            )
            try:
                marked = self._ledger.mark_sent(confirm_id, sent_at)
                marked = self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.CONFIRMED,
                    "观察确认已退出本局并返回安全页面",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "确认退出结果时写账本失败")
            accumulator.exit_actions.append(
                self._emit_action(
                    receipt,
                    ledger_status=marked.status,
                    effect_confirmed=True,
                )
            )
            accumulator.outcome = RoundOutcome.EXITED
            self._finalize_round_record(accumulator)
            return

        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            try:
                marked = self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.FAILED,
                    receipt.error or "手明确未发送退出确认",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记退出确认未发送失败")
            accumulator.exit_actions.append(
                self._emit_action(receipt, ledger_status=marked.status)
            )
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "退出确认输入未发送；已决定退出，不会回落到出价",
            )
        if receipt.dispatch_status is DispatchStatus.UNCERTAIN:
            try:
                marked = self._ledger.mark_status(
                    confirm_id,
                    ActionLedgerStatus.UNCERTAIN,
                    receipt.error or "退出确认发送状态不确定",
                )
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "标记退出确认不确定失败")
            accumulator.exit_actions.append(
                self._emit_action(receipt, ledger_status=marked.status)
            )
            raise _AutomationAbort(
                RunEndReason.EXIT_NOT_CONFIRMED,
                "退出确认发送状态不确定；不会回落出价",
            )
        sent_at = _sent_at_or_now(receipt.sent_at, self._clock.monotonic())
        try:
            self._ledger.mark_sent(confirm_id, sent_at)
            marked = self._ledger.mark_status(
                confirm_id,
                ActionLedgerStatus.UNCERTAIN,
                "退出确认已发出，但未确认离开当前对局："
                + (result.error or result.status.value),
            )
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "标记退出确认未确认失败")
        accumulator.exit_actions.append(
            self._emit_action(
                receipt,
                ledger_status=marked.status,
                effect_confirmed=False,
            )
        )
        raise _AutomationAbort(
            RunEndReason.EXIT_NOT_CONFIRMED,
            "退出确认已发出，但未确认返回大世界/拍卖主页；不会回落到出价",
        )

    # ── 结算读取 ────────────────────────────────────────────────────────────
    def _settlement_blocking_issues(
        self, hud: SettlementHudObservation
    ) -> tuple[str, ...]:
        return tuple(
            issue
            for issue in hud.issues
            if any(
                issue.startswith(prefix)
                for prefix in _SETTLEMENT_REQUIRED_FIELD_PREFIXES
            )
        )

    def _read_settlement(self) -> SettlementObservation:
        deadline: float = (
            self._clock.monotonic()
            + self._config.timing.observation_timeout_seconds
        )
        attempts: int = 0
        last_error: str = "未取得完整结算观测"
        skip_attempted: bool = False
        while True:
            settlement: SettlementObservation | None
            skipped_now: bool
            settlement, skipped_now = self._read_settlement_once(
                allow_skip=not skip_attempted
            )
            if skipped_now:
                skip_attempted = True
            if settlement is not None:
                return settlement
            last_error = self._last_observation_error or last_error
            attempts += 1
            if attempts >= _MAX_SETTLEMENT_OBSERVATION_FAILURES:
                raise _AutomationAbort(
                    RunEndReason.OBSERVATION_TIMEOUT,
                    f"连续 {attempts} 次未取得完整结算观测，停止重试，未保存不完整"
                    f"对局：{last_error}",
                )
            if self._clock.monotonic() >= deadline:
                raise _AutomationAbort(
                    RunEndReason.OBSERVATION_TIMEOUT,
                    f"结算页面观测超时，未保存不完整对局：{last_error}",
                )
            self._sleep_poll()

    def _read_settlement_once(
        self, *, allow_skip: bool = True
    ) -> tuple[SettlementObservation | None, bool]:
        """读取一次结算；返回（结算观测或 None，本次是否尝试过跳过动画）。"""
        self._last_observation_error = None
        skipped: bool = False
        reading: SettlementHudReading | None = (
            self._observer.read_settlement_hud()
        )
        if reading is None:
            self._last_observation_error = (
                self._observer.last_error or "未取得结算 HUD"
            )
            return None, skipped
        blocking: tuple[str, ...] = self._settlement_blocking_issues(reading.hud)
        if blocking:
            if not allow_skip:
                self._last_observation_error = (
                    "跳过动画已发送，结算 HUD 仍不完整：" + "；".join(blocking)
                )
                return None, skipped
            skip_id: str = self._new_attempt_id(
                ActionKind.SKIP_SETTLEMENT_ANIMATION, self._last_round_no
            )
            # 每次结算最多尝试一次“跳过动画”；无论回执是否 SENT，后续只重读，
            # 不再重复点击。是否成功由回执与后续 HUD 字段读取判定。
            skipped = True
            skip_receipt: InputReceipt = self._hand.skip_settlement_animation(
                skip_id, round_no=self._last_round_no
            )
            self._validate_receipt(
                skip_receipt,
                kind=ActionKind.SKIP_SETTLEMENT_ANIMATION,
                attempt_id=skip_id,
                round_no=self._last_round_no,
            )
            self._emit_action(skip_receipt)
            if skip_receipt.dispatch_status is not DispatchStatus.SENT:
                self._last_observation_error = (
                    "跳过结算动画未成功发送："
                    + (skip_receipt.error or skip_receipt.dispatch_status.value)
                )
                return None, skipped
            reading2: SettlementHudReading | None = (
                self._observer.read_settlement_hud()
            )
            if reading2 is None:
                self._last_observation_error = (
                    self._observer.last_error or "跳过动画后未取得结算 HUD"
                )
                return None, skipped
            blocking2: tuple[str, ...] = self._settlement_blocking_issues(
                reading2.hud
            )
            if blocking2:
                self._last_observation_error = (
                    "跳过动画后结算 HUD 仍不完整："
                    + "；".join(blocking2)
                )
                return None, skipped
            reading = reading2
        if (
            self._last_round_no < 1
            or self._self_name is None
            or self._last_round_buff is None
        ):
            self._last_observation_error = (
                "缺少上一回合本人昵称/回合号/场地条件，不能构造结算真值"
            )
            return None, skipped
        expected_round: int = self._last_round_no
        frames: list[Frame] | None = self._sample_grid_pages(expected_round)
        if frames is None:
            self._last_observation_error = (
                self._last_observation_error
                or "结算网格三页采样失败"
            )
            return None, skipped
        grid: GridCaptureResult | None = self._observer.merge_grid(
            frames,
            system_estimate=reading.hud.system_estimate,
            buff=self._last_round_buff,
            round_no=expected_round,
            tag="settlement-grid",
            base_frame=reading.frame,
        )
        if grid is None:
            self._last_observation_error = (
                "结算网格三页合并失败："
                + (self._observer.last_error or "unknown")
            )
            return None, skipped
        try:
            observation: SettlementObservation = settlement_observation_from_read(
                reading.read,
                grid,
                self_name=self._self_name,
                require_verified_grid=True,
                expected_round=expected_round,
            )
        except (PerceptionAssemblyError, ValueError) as exc:
            self._last_observation_error = f"结算观测适配失败：{exc}"
            return None, skipped
        return observation, skipped


def _receipt_from_action(
    action_result: ActionExecutionResult | None,
    *,
    attempt_id: str,
    kind: ActionKind,
    target: str,
    round_no: int,
) -> InputReceipt | None:
    if action_result is None:
        return None
    dispatch: DispatchStatus = action_result.dispatch_status
    sent_at: float = 0.0 if dispatch is DispatchStatus.NOT_SENT else float(action_result.sent_at)
    return InputReceipt(
        attempt_id=attempt_id,
        action=kind,
        target=target,
        round_no=round_no,
        dispatch_status=dispatch,
        sent_at=sent_at,
        error=action_result.error,
    )


def _sent_at_or_now(sent_at: float, now: float) -> float:
    return float(sent_at) if sent_at > 0.0 else float(now)


def _proven_actual_bid(record: RoundRecord, expected_round: int) -> int:
    """证明并返回一个已完成回合实际提交的出价金额（与既有安全口径一致）。"""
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
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= MAX_ROUND
    ):
        raise ValueError(f"当前回合号非法：{round_no!r}")
    expected_count: int = round_no - 1
    if len(completed_rounds) != expected_count:
        raise ValueError(
            f"第 {round_no} 回合前应恰有 {expected_count} 条已完成回合记录，"
            f"实际 {len(completed_rounds)} 条"
        )
    history: list[int] = [0] * MAX_ROUND
    for expected_round, record in enumerate(completed_rounds, start=1):
        if not isinstance(record, RoundRecord):
            raise ValueError(
                f"第 {expected_round} 条已完成回合记录类型非法："
                f"{type(record).__name__}"
            )
        history[expected_round - 1] = _proven_actual_bid(record, expected_round)
    return tuple(history)


__all__: list[str] = ["RoundFlowMixin"]
