"""神经中枢门面：注入端口、驱动会话/回合流程块、统一终止与对外快照。

具体顺序分别位于 ``session_flow`` 与 ``round_flow``；共享等待/账本辅助在
``flow_support``；纯判定在 ``policies``；不直接依赖窗口、OCR 或数据库。
"""

from __future__ import annotations

from datetime import datetime

from nte_auction.domain.config import RunConfig, RunRequest
from nte_auction.domain.enums import (
    EventKind,
    InstrumentId,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
)
from nte_auction.domain.observations import RoundObservation
from nte_auction.domain.records import (
    GameRecord,
    RoundRecord,
    RunEvent,
    RunOutcome,
    RunRecord,
    RunSnapshot,
)

from .ports import (
    ActionLedgerPort,
    BiddingPort,
    ClockPort,
    EnvironmentPort,
    EyePort,
    GameStorePort,
    HandPort,
    SetupPreparationPort,
    ValuationPort,
)
from .state_machine import RoundStateMachine, SessionStateMachine, StateTransitionError
from .stop import StopToken

from .bid_flow import BidFlowMixin
from .exit_flow import ExitFlowMixin
from .flow_support import FlowSupportMixin
from .flow_types import (
    _AutomationAbort,
    _BlockedSignal,
    _RoundAccumulator,
    _StopSignal,
)
from .instrument_flow import InstrumentFlowMixin
from .round_flow import RoundFlowMixin
from .session_flow import SessionFlowMixin


class AutomationEngine(
    SessionFlowMixin,
    RoundFlowMixin,
    InstrumentFlowMixin,
    ExitFlowMixin,
    BidFlowMixin,
    FlowSupportMixin,
):
    """一次运行的神经中枢：所有副作用都经端口，顺序由显式状态机掌控。"""

    _request: RunRequest
    _config: RunConfig
    _eye: EyePort
    _hand: HandPort
    _setup_preparer: SetupPreparationPort | None
    _environment: EnvironmentPort
    _valuation: ValuationPort
    _bidding: BiddingPort
    _store: GameStorePort
    _ledger: ActionLedgerPort
    _clock: ClockPort
    _stop: StopToken
    _session: SessionStateMachine
    _round_machine: RoundStateMachine | None
    _run_id: str
    _status: RunStatus
    _end_reason: RunEndReason
    _message: str
    _event_seq: int
    _events: list[RunEvent]
    _started: bool
    _finished: bool
    _started_at: datetime | None
    _finished_at: datetime | None
    _game_index: int
    _saved_games: list[GameRecord]
    _unsaved_game: GameRecord | None
    _game_active: bool
    _game_id: str
    _game_started_at: datetime | None
    _current_round_records: list[RoundRecord]
    _previous_snapshot: RoundObservation | None
    _used_instruments: set[InstrumentId]
    _known_exited_indices: set[int]
    _round_no: int
    _attempt_seq: int
    _current_round: _RoundAccumulator | None
    _outcome: RunOutcome | None
    _run_record: RunRecord | None
    _snapshot: RunSnapshot


    def __init__(
        self,
        request: RunRequest,
        *,
        eye: EyePort,
        hand: HandPort,
        environment: EnvironmentPort,
        valuation: ValuationPort,
        bidding: BiddingPort,
        store: GameStorePort,
        ledger: ActionLedgerPort,
        clock: ClockPort,
        stop_token: StopToken | None = None,
        setup_preparer: SetupPreparationPort | None = None,
    ) -> None:
        if not isinstance(request, RunRequest):
            raise ValueError("request 必须是 RunRequest")
        if setup_preparer is not None and not callable(
            getattr(setup_preparer, "prepare", None)
        ):
            raise TypeError("setup_preparer 必须提供 prepare(config, checkpoint)")
        self._request = request
        self._config = request.config
        self._run_id = request.run_id
        self._eye = eye
        self._hand = hand
        self._setup_preparer = setup_preparer
        self._environment = environment
        self._valuation = valuation
        self._bidding = bidding
        self._store = store
        self._ledger = ledger
        self._clock = clock
        self._stop = stop_token if stop_token is not None else StopToken()
        self._session = SessionStateMachine()
        self._round_machine = None
        self._status = RunStatus.RUNNING
        self._end_reason = RunEndReason.NONE
        self._message = "等待开始"
        self._event_seq = 0
        self._events = []
        self._started = False
        self._finished = False
        self._started_at = None
        self._finished_at = None
        self._game_index = 0
        self._saved_games = []
        self._unsaved_game = None
        self._game_active = False
        self._game_id = ""
        self._game_started_at = None
        self._current_round_records = []
        self._previous_snapshot = None
        self._used_instruments = set()
        self._known_exited_indices = set()
        self._round_no = 0
        self._attempt_seq = 0
        self._current_round = None
        self._outcome = None
        self._run_record = None
        self._snapshot = self._make_snapshot()

    def snapshot(self) -> RunSnapshot:
        return self._snapshot

    def events(self) -> tuple[RunEvent, ...]:
        return tuple(self._events)

    def game_records(self) -> tuple[GameRecord, ...]:
        return tuple(self._saved_games)

    def run_record(self) -> RunRecord:
        if self._run_record is None:
            raise RuntimeError("运行尚未结束，没有 RunRecord")
        return self._run_record

    def request_stop(self) -> None:
        """请求停止：只停后续自动操作，不自动 ESC；已发动作等待确认后收尾。"""
        self._stop.request()

    def run(self) -> RunOutcome:
        if self._started:
            raise RuntimeError("同一个 AutomationEngine 只能 run() 一次")
        self._started = True
        self._started_at = self._clock.utc_now()
        self._emit(EventKind.STATE_CHANGED, "运行开始")
        try:
            self._boot()
            while True:
                self._run_preflight()
                self._ensure_auction_home()
                self._prepare_setup()
                self._start_game()
                self._play_game()
                self._checkpoint()
                if (
                    self._config.max_games > 0
                    and len(self._saved_games) >= self._config.max_games
                ):
                    return self._finish(
                        RunStatus.COMPLETED,
                        RunEndReason.MAX_GAMES_REACHED,
                        f"已完成 {len(self._saved_games)} 局（达到本次运行局数上限）",
                    )
                self._enter_session(SessionState.PREFLIGHT, "开始下一局预检")
        except _StopSignal:
            return self._finish_stop()
        except _BlockedSignal as blocked:
            return self._finish(
                RunStatus.BLOCKED,
                blocked.reason,
                blocked.message,
                EventKind.WARNING,
            )
        except _AutomationAbort as abort:
            return self._finish(
                RunStatus.FAILED,
                abort.reason,
                abort.message,
                EventKind.ERROR,
            )
        except StateTransitionError as exc:
            return self._finish(
                RunStatus.FAILED,
                RunEndReason.INTERNAL_ERROR,
                f"状态机迁移错误：{exc}",
                EventKind.ERROR,
            )
        except Exception as exc:
            return self._finish(
                RunStatus.FAILED,
                RunEndReason.INTERNAL_ERROR,
                f"未预期异常 {type(exc).__name__}: {exc}",
                EventKind.ERROR,
            )

    def _make_snapshot(self) -> RunSnapshot:
        round_state: RoundState | None = (
            None if self._round_machine is None else self._round_machine.state
        )
        return RunSnapshot(
            run_id=self._run_id,
            status=self._status,
            session_state=self._session.state,
            round_state=round_state,
            round_no=self._round_no,
            game_index=self._game_index,
            saved_games=len(self._saved_games),
            event_seq=self._event_seq,
            message=self._message,
            end_reason=self._end_reason,
            updated_at=float(self._clock.monotonic()),
        )

    def _refresh_snapshot(self) -> None:
        self._snapshot = self._make_snapshot()

    def _emit(self, kind: EventKind, message: str) -> None:
        self._event_seq += 1
        self._message = message
        round_state: RoundState | None = (
            None if self._round_machine is None else self._round_machine.state
        )
        event: RunEvent = RunEvent(
            run_id=self._run_id,
            seq=self._event_seq,
            at=float(self._clock.monotonic()),
            kind=kind,
            message=message,
            session_state=self._session.state,
            round_state=round_state,
            round_no=self._round_no,
        )
        self._events.append(event)
        self._refresh_snapshot()

    def _enter_session(self, target: SessionState, message: str) -> None:
        self._session.transition(target)
        self._emit(EventKind.STATE_CHANGED, message)

    def _enter_round(self, target: RoundState, message: str) -> None:
        if self._round_machine is None:
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "回合状态机尚未初始化"
            )
        self._round_machine.transition(target)
        self._emit(EventKind.STATE_CHANGED, message)

    def _finish(
        self,
        status: RunStatus,
        reason: RunEndReason,
        message: str,
        event_kind: EventKind | None = None,
    ) -> RunOutcome:
        if self._finished:
            raise RuntimeError("一次运行不能重复收尾")
        target: SessionState
        if status is RunStatus.BLOCKED:
            target = SessionState.BLOCKED
        elif status is RunStatus.FAILED:
            target = SessionState.FAILED
        elif status is RunStatus.STOPPED:
            target = SessionState.STOPPED
        elif status is RunStatus.COMPLETED:
            target = SessionState.COMPLETED
        else:
            raise ValueError(f"不能以运行中状态收尾：{status!r}")
        if self._session.state is not target:
            self._session.transition(target)
        finished_at: datetime = self._clock.utc_now()
        self._finished_at = finished_at
        self._status = status
        self._end_reason = reason
        self._message = message
        self._finished = True
        started_at: datetime = (
            self._started_at if self._started_at is not None else finished_at
        )
        resolved_event_kind: EventKind
        if event_kind is not None:
            resolved_event_kind = event_kind
        elif status is RunStatus.STOPPED:
            resolved_event_kind = EventKind.STOP_REQUESTED
        elif status is RunStatus.FAILED:
            resolved_event_kind = EventKind.ERROR
        elif status is RunStatus.BLOCKED:
            resolved_event_kind = EventKind.WARNING
        else:
            resolved_event_kind = EventKind.STATE_CHANGED
        self._emit(resolved_event_kind, message)
        self._run_record = RunRecord(
            run_id=self._run_id,
            config=self._config,
            started_at=started_at,
            finished_at=finished_at,
            status=status,
            reason=reason,
            message=message,
            games=tuple(self._saved_games),
            unsaved_game=self._unsaved_game,
        )
        self._outcome = RunOutcome(
            run_id=self._run_id,
            status=status,
            reason=reason,
            message=message,
            saved_games=len(self._saved_games),
        )
        return self._outcome

    def _finish_stop(self) -> RunOutcome:
        if self._game_active:
            return self._finish(
                RunStatus.STOPPED,
                RunEndReason.USER_STOPPED_ACTIVE_ROUND,
                "已请求停止：已发出的原子动作已收尾；本局未保存，页面保持现状，"
                "请手动打完或退出本局并回到安全页面后再开始",
            )
        return self._finish(
            RunStatus.STOPPED,
            RunEndReason.USER_STOPPED,
            "已请求停止；当前没有未完成对局",
        )
