"""新中枢会话级流程：启动安全 → 预检/回主页/准备/开局 → 保存 → 返回主页/下一局。"""

from __future__ import annotations

from datetime import datetime

from nte_auction.domain.actions import (
    ActionKind,
    ActionLedgerEntry,
    ActiveGameMarker,
    DispatchStatus,
    InputReceipt,
)
from nte_auction.domain.config import RunConfig, TimingConfig
from nte_auction.domain.enums import (
    EventKind,
    GameEndKind,
    GameResult,
    InstrumentGroup,
    RunEndReason,
    SessionState,
)
from nte_auction.domain.observations import (
    PreflightReport,
    SaveResult,
    SetupObservation,
    SettlementObservation,
)
from nte_auction.domain.records import GameRecord, RoundRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.navigation import (
    PAGE_GRAPH,
    ActionExecutionResult,
    NavigationResult,
    NavigationStatus,
    PageId,
    PageWaitResult,
    PageWaitStatus,
)

from .flow_types import (
    _AutomationAbort,
    _BlockedSignal,
    _RoundRunResult,
    _StopSignal,
)
from .ledger import ActionLedgerError
from .setup import SetupFailure, SetupOutcome, SetupStopped
from .state import RoundStateMachine

_GAME_MAIN_SAFE_PAGES: tuple[PageId, ...] = (
    PageId.GAME_MAIN_WORLD,
    PageId.GAME_MAIN_MAP,
    PageId.GAME_MAIN_CITY_LIFE,
)


class SessionFlowMixin:
    """会话级流程块；由 NewAppEngine 组合。"""

    def _boot(self) -> None:
        self._checkpoint()
        try:
            pending: tuple[ActionLedgerEntry, ...] = self._ledger.pending_actions()
            marker: ActiveGameMarker | None = self._ledger.active_game()
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "读取启动安全账本失败")
        if pending and not self._request.confirm_pending_clear:
            raise _BlockedSignal(
                RunEndReason.PENDING_ACTIONS_BLOCKED,
                f"发现 {len(pending)} 条未决动作，必须先人工核对旧回合/对局并"
                "显式确认，不能自动重发",
            )

        self._boot_observe_safe_page()
        if pending:
            try:
                resolved: int = self._ledger.resolve_pending_by_user()
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "确认未决动作时写账本失败")
            self._emit(
                EventKind.WARNING,
                f"用户已确认离开旧活跃回合；{resolved} 条未决动作已标记为人工核对",
            )
        if marker is not None:
            try:
                self._ledger.clear_active_game()
            except ActionLedgerError as exc:
                self._abort_ledger(exc, "清理旧的活跃对局标记失败")
            self._emit(
                EventKind.WARNING,
                f"当前已在安全页面，清理旧活跃对局标记 {marker.game_id}",
            )
        self._enter_session(SessionState.PREFLIGHT, "启动安全检查通过，开始预检")

    def _boot_observe_safe_page(self) -> None:
        timeout: float = self._config.timing.observation_timeout_seconds
        result: PageWaitResult = self._interpreter.wait_for(
            tuple(PAGE_GRAPH.safe_pages),
            timeout_seconds=timeout,
        )
        if result.status is PageWaitStatus.REACHED and result.visit is not None:
            self._current_page = result.visit.page_id
            return
        if result.status is PageWaitStatus.STOPPED:
            raise _StopSignal()
        if (
            result.status is PageWaitStatus.TIMEOUT_KNOWN_PAGE
            and result.visit is not None
        ):
            raise _BlockedSignal(
                RunEndReason.ACTIVE_ROUND_BLOCKED,
                f"当前页面是 {result.visit.page_id.value}，仍处于活跃回合/弹窗；"
                "请先手动回到大世界/地图/都市闲趣/拍卖主页安全页面",
            )
        detail: str = result.error or (
            "启动时无法确认稳定、可识别的当前页面，拒绝自动开始"
        )
        raise _BlockedSignal(RunEndReason.OBSERVATION_TIMEOUT, detail)

    def _run_preflight(self) -> None:
        self._checkpoint()
        try:
            report: PreflightReport = self._environment.preflight(self._config)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.PREFLIGHT_FAILED,
                f"预检执行异常 {type(exc).__name__}: {exc}",
            ) from exc
        if not isinstance(report, PreflightReport):
            raise _AutomationAbort(
                RunEndReason.PREFLIGHT_FAILED, "预检没有返回 PreflightReport"
            )
        if not report.ok:
            raise _AutomationAbort(
                RunEndReason.PREFLIGHT_FAILED,
                "预检未通过：" + "；".join(report.blockers),
            )
        self._enter_session(
            SessionState.ENSURE_AUCTION_HOME, "预检通过，确认拍卖主页"
        )

    def _ensure_auction_home(self) -> None:
        self._navigate_to_home(
            allow_leave_settlement=False,
            check_stop=True,
        )
        self._enter_session(
            SessionState.PREPARE_SETUP, "已确认拍卖主页，准备场地/仪器组"
        )

    def _navigate_to_home(
        self, *, allow_leave_settlement: bool, check_stop: bool
    ) -> None:
        if check_stop:
            self._checkpoint()
        if self._current_page is PageId.AUCTION_HOME:
            return
        if self._current_page in _GAME_MAIN_SAFE_PAGES:
            self._navigate_to_targets(
                (PageId.AUCTION_HOME,),
                failure_reason=RunEndReason.NAVIGATION_FAILED,
            )
            if self._current_page is PageId.AUCTION_HOME:
                return
            raise _AutomationAbort(
                RunEndReason.NAVIGATION_FAILED,
                "从大世界/地图/都市闲趣导航后仍未确认回到拍卖主页",
            )
        if (
            self._current_page is PageId.AUCTION_SETTLEMENT
            and allow_leave_settlement
        ):
            result: NavigationResult = self._execute_transition_raw(
                "settlement_leave_to_safe"
            )
            if result.status is NavigationStatus.STOPPED:
                raise _StopSignal()
            if result.status is not NavigationStatus.REACHED:
                raise _AutomationAbort(
                    RunEndReason.NAVIGATION_FAILED,
                    "离开结算页失败：status="
                    f"{result.status.value}，error={result.error or '无详情'}",
                )
            if self._current_page is PageId.AUCTION_HOME:
                return
            if self._current_page in _GAME_MAIN_SAFE_PAGES:
                self._navigate_to_targets(
                    (PageId.AUCTION_HOME,),
                    failure_reason=RunEndReason.NAVIGATION_FAILED,
                )
                if self._current_page is PageId.AUCTION_HOME:
                    return
                raise _AutomationAbort(
                    RunEndReason.NAVIGATION_FAILED,
                    "离开结算并回到大世界/地图/都市闲趣后未能继续回到拍卖主页",
                )
            raise _AutomationAbort(
                RunEndReason.UNEXPECTED_PAGE,
                f"离开结算后落在非预期页面 {self._current_page.value}",
            )
        raise _AutomationAbort(
            RunEndReason.UNEXPECTED_PAGE,
            f"页面 {self._current_page.value} 不是可安全导航回拍卖主页的页面",
        )

    def _prepare_setup(self) -> None:
        self._checkpoint()
        is_first_game: bool = self._game_index == 0
        outcome: SetupOutcome
        try:
            outcome = self._setup_controller.prepare(
                self._config,
                checkpoint=self._checkpoint,
                game_index=self._game_index,
            )
        except SetupStopped as exc:
            raise _StopSignal() from exc
        except SetupFailure as exc:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED, f"实时准备失败：{exc}"
            ) from exc
        except _StopSignal:
            raise
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                f"实时准备异常：{type(exc).__name__}: {exc}",
            ) from exc

        for event_text in outcome.events:
            self._emit(EventKind.ACTION, f"准备：{event_text}")
        for receipt in outcome.receipts:
            if receipt.round_no != 0:
                raise _AutomationAbort(
                    RunEndReason.INTERNAL_ERROR,
                    f"准备阶段回执回合号非 0：{receipt.round_no}",
                )
            self._emit_action(receipt)
        self._checkpoint()
        if outcome.error is not None:
            failure_reason: RunEndReason = (
                outcome.reason
                if outcome.reason is not None
                else RunEndReason.SETUP_FAILED
            )
            raise _AutomationAbort(
                failure_reason, f"实时准备失败：{outcome.error}"
            )
        setup: SetupObservation | None = outcome.setup
        if setup is None:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                "实时准备没有返回可核对的主页/仪器组观测",
            )
        config: RunConfig = self._config
        if setup.venue is not config.venue:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                f"实时准备结束后会场仍为 {setup.venue.value}，"
                f"未能确认切换到 {config.venue.value}",
            )
        if is_first_game:
            if setup.assistant is not config.assistant:
                raise _AutomationAbort(
                    RunEndReason.ROLE_MISMATCH,
                    f"实际角色 {setup.assistant.value} 与配置 {config.assistant.value} "
                    "不一致；程序不自动切换角色，请先在游戏内选好",
                )
            target: InstrumentGroup = config.instrument_group
            if setup.instrument_group is not target:
                raise _AutomationAbort(
                    RunEndReason.SETUP_FAILED,
                    f"实时准备结束后主页仪器组不是目标 {target.value}："
                    f"{setup.instrument_group.value if setup.instrument_group is not None else '未确认'}",
                )
            if tuple(setup.available_instrument_ids) != target.instruments:
                raise _AutomationAbort(
                    RunEndReason.SETUP_FAILED,
                    f"实时准备未确认 {target.value} 全部仪器可用（可用数="
                    f"{len(setup.available_instrument_ids)}/{len(target.instruments)}）",
                )
            self._assistant = setup.assistant
        self._enter_session(
            SessionState.START_GAME,
            (
                "实时准备完成：场地/角色/仪器组核对通过，准备开局"
                if is_first_game
                else "实时准备完成：资产/场地/仪器核对通过，准备开局"
            ),
        )

    def _start_game(self) -> None:
        self._checkpoint()
        timing: TimingConfig = self._config.timing
        next_index: int = self._game_index + 1
        game_id: str = f"{self._run_id}-ng{next_index:02d}"
        started_at: datetime = self._clock.utc_now()
        self._checkpoint()
        confirm_open: NavigationResult = self._execute_transition_raw(
            "home_to_start_confirm"
        )
        if confirm_open.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        if confirm_open.status is not NavigationStatus.REACHED:
            raise _AutomationAbort(
                RunEndReason.START_GAME_FAILED,
                "打开开始匹配确认框失败：status="
                f"{confirm_open.status.value}，error={confirm_open.error or '无详情'}",
            )
        self._checkpoint()

        marker: ActiveGameMarker = ActiveGameMarker(
            run_id=self._run_id,
            game_id=game_id,
            game_index=next_index,
            round_no=0,
            started_at=started_at,
        )
        try:
            self._ledger.set_active_game(marker)
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "写入活跃对局标记失败")
        self._checkpoint()

        result: NavigationResult = self._execute_transition_raw(
            "start_confirm_to_round_1"
        )
        action_sent_or_uncertain: bool = False
        action_result: ActionExecutionResult | None = result.action_result
        if action_result is not None:
            action_sent_or_uncertain = action_result.dispatch_status in (
                DispatchStatus.SENT,
                DispatchStatus.UNCERTAIN,
            )
            self._emit(
                EventKind.ACTION,
                "动作 start_game：回执 "
                f"{action_result.dispatch_status.value}",
            )

        if result.status is NavigationStatus.REACHED:
            self._register_new_game(next_index, game_id, started_at)
            self._game_active = True
            self._enter_session(
                SessionState.IN_GAME, "已确认进入第 1 回合，开始回合流程"
            )
            return

        if result.status is NavigationStatus.STOPPED:
            if action_sent_or_uncertain:
                self._register_new_game(next_index, game_id, started_at)
                self._game_active = True
            else:
                self._clear_marker_best_effort()
            raise _StopSignal()

        if action_sent_or_uncertain:
            self._register_new_game(next_index, game_id, started_at)
            self._game_active = True
            detail_reason: RunEndReason = (
                RunEndReason.OBSERVATION_TIMEOUT
                if result.status is NavigationStatus.WAIT_FAILED
                else RunEndReason.START_GAME_FAILED
            )
            raise _AutomationAbort(
                detail_reason,
                "确认开始后未能确认进入第 1 回合：status="
                f"{result.status.value}，error={result.error or '无详情'}",
            )
        self._clear_marker_best_effort()
        raise _AutomationAbort(
            RunEndReason.START_GAME_FAILED,
            "开始匹配确认未发送或失败：status="
            f"{result.status.value}，error={result.error or '无详情'}",
        )

    def _register_new_game(
        self, game_index: int, game_id: str, started_at: datetime
    ) -> None:
        self._game_index = game_index
        self._game_id = game_id
        self._game_started_at = started_at
        self._current_round_records = []
        self._previous_snapshot = None
        self._used_instruments = set()
        self._known_exited_indices = set()
        self._self_name = None
        self._last_round_read = None
        self._last_round_no = 0
        self._last_round_buff = None
        self._current_round = None

    def _clear_marker_best_effort(self) -> None:
        try:
            self._ledger.clear_active_game()
        except ActionLedgerError:
            pass

    def _play_game(self) -> None:
        self._round_machine = RoundStateMachine()
        self._round_no = 1
        expected_round: int = 1
        result: _RoundRunResult
        while True:
            result = self._run_round(expected_round)
            if result is _RoundRunResult.NEXT_ROUND:
                expected_round += 1
                continue
            break

        record: GameRecord
        if result is _RoundRunResult.SETTLEMENT:
            self._enter_session(SessionState.SETTLEMENT, "进入结算，读取结算观测")
            settlement: SettlementObservation = self._read_settlement()
            record = self._build_game_record(GameEndKind.SETTLED, settlement)
        else:
            record = self._build_game_record(GameEndKind.EXITED, None)
        self._enter_session(SessionState.PERSIST_GAME, "整局结束，一次性保存对局")
        self._persist_game_record(record)
        self._enter_session(SessionState.RETURN_HOME, "对局已保存，返回拍卖主页")
        self._navigate_to_home(
            allow_leave_settlement=True,
            check_stop=False,
        )

    def _build_game_record(
        self,
        end_kind: GameEndKind,
        settlement: SettlementObservation | None,
    ) -> GameRecord:
        if self._game_started_at is None or not self._game_id:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "缺少当前对局基础标识"
            )
        result_value: GameResult | None = (
            None if settlement is None else settlement.result
        )
        try:
            return GameRecord(
                run_id=self._run_id,
                game_id=self._game_id,
                game_index=self._game_index,
                config=self._config,
                started_at=self._game_started_at,
                finished_at=self._clock.utc_now(),
                end_kind=end_kind,
                result=result_value,
                rounds=tuple(self._current_round_records),
                settlement=settlement,
            )
        except ValueError as exc:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, f"对局记录结构校验失败：{exc}"
            ) from exc

    def _persist_game_record(self, record: GameRecord) -> None:
        timing: TimingConfig = self._config.timing
        last_error: str = "未知保存错误"
        for attempt in range(1, timing.save_max_attempts + 1):
            try:
                result: SaveResult = self._store.save_game(record)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self._emit(
                    EventKind.WARNING,
                    f"保存对局第 {attempt} 次异常：{last_error}",
                )
                continue
            if not isinstance(result, SaveResult):
                last_error = "存储端没有返回 SaveResult"
                self._emit(EventKind.WARNING, last_error)
                continue
            if result.ok:
                self._saved_games.append(record)
                self._unsaved_game = None
                try:
                    self._ledger.clear_game(record.game_id)
                    self._ledger.clear_active_game()
                except ActionLedgerError as exc:
                    self._abort_ledger(exc, "对局已保存，但清理安全账本失败")
                self._game_active = False
                self._emit(
                    EventKind.GAME_SAVED,
                    f"对局 {record.game_id} 已保存（第 {len(self._saved_games)} 局）",
                )
                return
            last_error = result.error or "未知保存错误"
            self._emit(
                EventKind.WARNING,
                f"保存对局第 {attempt} 次失败：{last_error}",
            )
        self._unsaved_game = record
        raise _AutomationAbort(
            RunEndReason.SAVE_FAILED,
            f"对局保存连续 {timing.save_max_attempts} 次失败，已阻止开始下一局："
            f"{last_error}",
        )


__all__: list[str] = ["SessionFlowMixin"]
