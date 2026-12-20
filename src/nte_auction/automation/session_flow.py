"""会话级流程：启动安全 → 预检/准备/开局 → 保存 → 返回主页/下一局。"""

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
    InstrumentId,
    PageKind,
    RunEndReason,
    SessionState,
)
from nte_auction.domain.observations import (
    PageObservation,
    PreflightReport,
    SaveResult,
    SetupObservation,
    SettlementObservation,
)
from nte_auction.domain.records import GameRecord

from .action_ledger import ActionLedgerError
from .ports import SetupPreparation
from .state_machine import RoundStateMachine

from .flow_types import (
    _AutomationAbort,
    _BlockedSignal,
    _RoundRunResult,
    _SAFE_BOOT_PAGES,
)

# P7：结算三页采集+遮罩识别成本高；连续失败时不再反复滚动结算网格。
_MAX_SETTLEMENT_OBSERVATION_FAILURES: int = 2


class SessionFlowMixin:
    """会话级流程块；由 AutomationEngine 与 RoundFlowMixin 组合。"""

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

        page: PageObservation | None = self._boot_observe_page()
        if page is None:
            raise _BlockedSignal(
                RunEndReason.OBSERVATION_TIMEOUT,
                "启动时无法确认稳定、可识别的当前页面，拒绝自动开始",
            )
        if page.page not in _SAFE_BOOT_PAGES:
            raise _BlockedSignal(
                RunEndReason.ACTIVE_ROUND_BLOCKED,
                f"当前页面是 {page.page.value}，仍处于活跃回合/弹窗；"
                "请先手动回到拍卖主页或大世界安全页面",
            )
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

    def _boot_observe_page(self) -> PageObservation | None:
        deadline: float = (
            self._clock.monotonic()
            + self._config.timing.observation_timeout_seconds
        )
        while True:
            self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if page.stable and page.window_ok and page.page is not PageKind.UNKNOWN:
                return page
            if self._clock.monotonic() >= deadline:
                return None
            self._sleep_poll()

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
        timing: TimingConfig = self._config.timing
        page: PageObservation | None = self._wait_for_stable_page(
            self._clock.monotonic() + timing.observation_timeout_seconds,
            check_stop=check_stop,
        )
        if page is None:
            raise _AutomationAbort(
                RunEndReason.OBSERVATION_TIMEOUT,
                "无法确认当前页面，不能盲目导航回拍卖主页",
            )
        for _attempt in range(timing.setup_max_attempts):
            if page.page is PageKind.AUCTION_HOME:
                return
            if page.page is PageKind.GAME_MAIN:
                kind: ActionKind = ActionKind.OPEN_AUCTION_HOME
                target: str = "auction_home"
            elif (
                page.page is PageKind.AUCTION_SETTLEMENT
                and allow_leave_settlement
            ):
                kind = ActionKind.LEAVE_SETTLEMENT
                target = "auction_home"
            else:
                raise _AutomationAbort(
                    RunEndReason.UNEXPECTED_PAGE,
                    f"页面 {page.page.value} 不是可安全导航回拍卖主页的页面",
                )
            if check_stop:
                self._checkpoint()
            attempt_id: str = self._new_attempt_id(kind, 0)
            try:
                if kind is ActionKind.OPEN_AUCTION_HOME:
                    receipt: InputReceipt = self._hand.open_auction_home(attempt_id)
                else:
                    receipt = self._hand.leave_settlement(attempt_id)
            except Exception as exc:
                raise _AutomationAbort(
                    RunEndReason.NAVIGATION_FAILED,
                    f"导航动作 {kind.value} 异常：{type(exc).__name__}: {exc}",
                ) from exc
            self._validate_receipt(
                receipt,
                kind=kind,
                attempt_id=attempt_id,
                round_no=0,
            )
            self._emit_action(receipt)
            next_page: PageObservation | None = self._wait_for_stable_page(
                self._clock.monotonic() + timing.action_timeout_seconds,
                check_stop=False,
            )
            if next_page is None:
                next_page = self._wait_for_stable_page(
                    self._clock.monotonic() + timing.observation_timeout_seconds,
                    check_stop=False,
                )
            if next_page is None:
                raise _AutomationAbort(
                    RunEndReason.NAVIGATION_FAILED,
                    "导航动作后页面仍无法稳定识别",
                )
            page = next_page
        raise _AutomationAbort(
            RunEndReason.NAVIGATION_FAILED,
            "多次导航后仍未能确认回到拍卖主页",
        )

    def _prepare_setup(self) -> None:
        if self._setup_preparer is not None:
            self._prepare_setup_live()
            return
        timing: TimingConfig = self._config.timing
        config: RunConfig = self._config
        attempt_id: str
        receipt: InputReceipt
        remaining_failures: int = timing.setup_max_attempts
        while remaining_failures > 0:
            self._checkpoint()
            setup: SetupObservation | None = self._poll_setup(
                lambda _obs: True,
                self._clock.monotonic() + timing.observation_timeout_seconds,
                check_stop=True,
            )
            if setup is None:
                raise _AutomationAbort(
                    RunEndReason.SETUP_FAILED,
                    "无法读取拍卖主页的场地/角色/仪器组信息",
                )
            if setup.assistant is not config.assistant:
                raise _AutomationAbort(
                    RunEndReason.ROLE_MISMATCH,
                    f"实际角色 {setup.assistant.value} 与配置 {config.assistant.value} "
                    "不一致；程序不自动切换角色，请先在游戏内选好",
                )
            if (
                config.required_min_assets > 0
                and setup.assets < config.required_min_assets
            ):
                raise _AutomationAbort(
                    RunEndReason.PREFLIGHT_FAILED,
                    f"当前资产 {setup.assets} 低于要求 {config.required_min_assets}",
                )

            if setup.venue is not config.venue:
                self._checkpoint()
                attempt_id = self._new_attempt_id(ActionKind.SELECT_VENUE, 0)
                try:
                    receipt = self._hand.select_venue(attempt_id, config.venue)
                except Exception as exc:
                    raise _AutomationAbort(
                        RunEndReason.SETUP_FAILED,
                        f"选择场地异常：{type(exc).__name__}: {exc}",
                    ) from exc
                self._validate_receipt(
                    receipt,
                    kind=ActionKind.SELECT_VENUE,
                    attempt_id=attempt_id,
                    round_no=0,
                )
                self._emit_action(receipt)
                if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
                    venue_changed: SetupObservation | None = self._poll_setup(
                        lambda obs: obs.venue is config.venue,
                        self._clock.monotonic() + timing.action_timeout_seconds,
                        check_stop=False,
                    )
                    if venue_changed is not None:
                        continue
                remaining_failures -= 1
                continue

            # 用户 bug1 口径：
            # 1) 眼睛每次都已点开仪器栏；主页有仪器组且出现“一键补全”=情况2。
            #    情况2 先补全“当前组”（即使它不是本次需要的组），再按第 4 步
            #    决定是换组还是直接开局。
            # 2) 主页未装备组（情况1）→ 选需要的组；有组且完整（情况3）→
            #    若组不对再换，否则直接开局。
            current_group: InstrumentGroup | None = setup.instrument_group
            current_instruments: tuple[InstrumentId, ...] = (
                current_group.instruments if current_group is not None else ()
            )
            if setup.needs_refill:
                # 情况2：眼睛只确认“一键补全”存在（不逐件判断已用/可用）；
                # 直接对当前组执行补全，补全后重读确认完整。
                missing_current = current_instruments
            else:
                missing_current = tuple(
                    instrument
                    for instrument in current_instruments
                    if instrument not in setup.available_instrument_ids
                )
            if missing_current:
                self._checkpoint()
                attempt_id = self._new_attempt_id(
                    ActionKind.REFILL_INSTRUMENTS, 0
                )
                try:
                    receipt = self._hand.refill_instruments(
                        attempt_id, missing_current
                    )
                except Exception as exc:
                    raise _AutomationAbort(
                        RunEndReason.SETUP_FAILED,
                        f"补充仪器异常：{type(exc).__name__}: {exc}",
                    ) from exc
                self._validate_receipt(
                    receipt,
                    kind=ActionKind.REFILL_INSTRUMENTS,
                    attempt_id=attempt_id,
                    round_no=0,
                )
                self._emit_action(receipt)
                if receipt.dispatch_status is DispatchStatus.NOT_SENT:
                    remaining_failures -= 1
                    continue
                else:
                    confirmed: SetupObservation | None = self._poll_setup(
                        lambda obs: (
                            obs.instrument_group is current_group
                            and all(
                                instrument in obs.available_instrument_ids
                                for instrument in current_instruments
                            )
                        ),
                        self._clock.monotonic() + timing.action_timeout_seconds,
                        check_stop=False,
                    )
                    if confirmed is None:
                        raise _AutomationAbort(
                            RunEndReason.SETUP_FAILED,
                            "补充仪器回执为 "
                            f"{receipt.dispatch_status.value}（SENT/UNCERTAIN 均视为"
                            "可能已购买或消耗次数），但未在超时内确认仪器组已补满；"
                        "不重复购买，请人工核对仪器与剩余次数后再开始",
                    )
                continue

            if setup.instrument_group is not config.instrument_group:
                self._checkpoint()
                attempt_id = self._new_attempt_id(
                    ActionKind.SELECT_INSTRUMENT_GROUP, 0
                )
                try:
                    receipt = self._hand.select_instrument_group(
                        attempt_id, config.instrument_group
                    )
                except Exception as exc:
                    raise _AutomationAbort(
                        RunEndReason.SETUP_FAILED,
                        f"选择仪器组异常：{type(exc).__name__}: {exc}",
                    ) from exc
                self._validate_receipt(
                    receipt,
                    kind=ActionKind.SELECT_INSTRUMENT_GROUP,
                    attempt_id=attempt_id,
                    round_no=0,
                )
                self._emit_action(receipt)
                if receipt.dispatch_status is DispatchStatus.NOT_SENT:
                    # 只有明确未发送才允许重试；选组可能购买/消耗次数，不能当
                    # 幂等导航反复调用。
                    remaining_failures -= 1
                    continue
                group_changed: SetupObservation | None = self._poll_setup(
                    lambda obs: obs.instrument_group
                    is config.instrument_group,
                    self._clock.monotonic() + timing.action_timeout_seconds,
                    check_stop=False,
                )
                if group_changed is None:
                    raise _AutomationAbort(
                        RunEndReason.SETUP_FAILED,
                        "选择仪器组回执为 "
                        f"{receipt.dispatch_status.value}（SENT/UNCERTAIN 均视为"
                        "可能已选中、购买或消耗次数），但未在超时内确认已切换到 "
                        f"{config.instrument_group.value}；不重复调用选组以免重复"
                        "购买，请人工核对当前仪器组与剩余次数后再开始",
                    )
                continue

            self._enter_session(
                SessionState.START_GAME, "场地/角色/仪器组核对通过，准备开局"
            )
            return
        raise _AutomationAbort(
            RunEndReason.SETUP_FAILED,
            "场地/仪器组/补充仪器的失败重试次数已耗尽，仍未达到配置要求",
        )

    def _prepare_setup_live(self) -> None:
        """P7 实时准备：由 LiveSetupController 完成单面板/先补全再换组后校验。"""
        self._checkpoint()
        preparation: SetupPreparation = self._setup_preparer.prepare(  # type: ignore[union-attr]
            self._config, checkpoint=self._checkpoint
        )
        if not isinstance(preparation, SetupPreparation):
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR,
                "实时准备编排没有返回 SetupPreparation",
            )
        allowed_actions = frozenset(
            {
                ActionKind.SELECT_VENUE,
                ActionKind.REFILL_INSTRUMENTS,
                ActionKind.PREVIEW_INSTRUMENT_GROUP,
                ActionKind.SELECT_INSTRUMENT_GROUP,
            }
        )
        for receipt in preparation.receipts:
            if receipt.action not in allowed_actions:
                raise _AutomationAbort(
                    RunEndReason.INTERNAL_ERROR,
                    f"实时准备返回了非预期动作回执：{receipt.action.value}",
                )
            self._validate_receipt(
                receipt,
                kind=receipt.action,
                attempt_id=receipt.attempt_id,
                round_no=0,
            )
            self._emit_action(receipt)
        self._checkpoint()
        if preparation.error is not None:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                f"实时准备失败：{preparation.error}",
            )
        setup: SetupObservation | None = preparation.setup
        if setup is None:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                "实时准备没有返回可核对的主页/仪器组观测",
            )
        config: RunConfig = self._config
        if setup.assistant is not config.assistant:
            raise _AutomationAbort(
                RunEndReason.ROLE_MISMATCH,
                f"实际角色 {setup.assistant.value} 与配置 {config.assistant.value} "
                "不一致；程序不自动切换角色，请先在游戏内选好",
            )
        if config.required_min_assets > 0 and setup.assets < config.required_min_assets:
            raise _AutomationAbort(
                RunEndReason.PREFLIGHT_FAILED,
                f"当前资产 {setup.assets} 低于要求 {config.required_min_assets}",
            )
        if setup.venue is not config.venue:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                f"实时准备结束后会场仍为 "
                f"{setup.venue.value if setup.venue is not None else '未知'}，"
                f"未能确认切换到 {config.venue.value}",
            )
        target: InstrumentGroup = config.instrument_group
        if setup.instrument_group is not target:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                f"实时准备结束后主页仪器组不是目标 {target.value}："
                f"{setup.instrument_group.value if setup.instrument_group is not None else '未确认'}",
            )
        if setup.needs_refill or tuple(setup.available_instrument_ids) != target.instruments:
            raise _AutomationAbort(
                RunEndReason.SETUP_FAILED,
                f"实时准备未确认 {target.value} 全部仪器可用（needs_refill="
                f"{setup.needs_refill}，可用数={len(setup.available_instrument_ids)}/"
                f"{len(target.instruments)}）",
            )
        self._enter_session(
            SessionState.START_GAME,
            "实时准备完成：场地/角色/仪器组核对通过，准备开局",
        )

    def _start_game(self) -> None:
        self._checkpoint()
        timing: TimingConfig = self._config.timing
        next_index: int = self._game_index + 1
        game_id: str = f"{self._run_id}-g{next_index:02d}"
        started_at: datetime = self._clock.utc_now()
        self._checkpoint()
        attempt_id: str = self._new_attempt_id(ActionKind.START_GAME, 0)
        self._checkpoint()
        try:
            receipt: InputReceipt = self._hand.start_game(attempt_id)
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.START_GAME_FAILED,
                f"点击开始异常：{type(exc).__name__}: {exc}",
            ) from exc
        self._validate_receipt(
            receipt,
            kind=ActionKind.START_GAME,
            attempt_id=attempt_id,
            round_no=0,
        )
        self._emit_action(receipt)
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _AutomationAbort(
                RunEndReason.START_GAME_FAILED,
                f"开始游戏输入未发送：{receipt.error or '无回执详情'}",
            )

        self._game_index = next_index
        self._game_id = game_id
        self._game_started_at = started_at
        self._current_round_records = []
        self._previous_snapshot = None
        self._used_instruments = set()
        self._known_exited_indices = set()
        self._current_round = None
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
        self._game_active = True
        self._await_round_page(
            1,
            deadline=self._clock.monotonic() + timing.observation_timeout_seconds,
            check_stop=False,
            failure_reason=RunEndReason.START_GAME_FAILED,
        )
        self._enter_session(
            SessionState.IN_GAME, "已确认进入第 1 回合，开始回合流程"
        )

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
            record = self._build_game_record(
                GameEndKind.SETTLED, settlement
            )
        else:
            record = self._build_game_record(GameEndKind.EXITED, None)
        self._enter_session(SessionState.PERSIST_GAME, "整局结束，一次性保存对局")
        self._persist_game_record(record)
        self._enter_session(SessionState.RETURN_HOME, "对局已保存，返回拍卖主页")
        self._navigate_to_home(
            allow_leave_settlement=True,
            check_stop=False,
        )

    def _read_settlement(self) -> SettlementObservation:
        deadline: float = (
            self._clock.monotonic()
            + self._config.timing.observation_timeout_seconds
        )
        attempts: int = 0
        while True:
            settlement: SettlementObservation | None = self._eye.read_settlement()
            if settlement is not None:
                return settlement
            attempts += 1
            if attempts >= _MAX_SETTLEMENT_OBSERVATION_FAILURES:
                raise _AutomationAbort(
                    RunEndReason.OBSERVATION_TIMEOUT,
                    f"连续 {attempts} 次未取得完整结算观测，停止重试，未保存不完整对局"
                    "（请查看运行日志中的真实眼睛诊断）",
                )
            if self._clock.monotonic() >= deadline:
                raise _AutomationAbort(
                    RunEndReason.OBSERVATION_TIMEOUT,
                    "结算页面观测超时，未保存不完整对局",
                )
            self._sleep_poll()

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
