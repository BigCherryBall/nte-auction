"""新神经中枢门面：独立编排会话/回合流程，输出既有 UI/存储契约的快照与事件。

所有页面跳转经独立 ``navigation`` 静态页面网络；业务观察经 ``BusinessObserver``；
业务动作经 ``BusinessHand``；不可逆动作先写独立的 ``NewAppActionLedger``。
不导入、不修改旧 ``app``/旧 ``automation``/旧 ``GameEye``/旧 ``GameHand``。
"""

from __future__ import annotations

import threading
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
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff
from nte_auction.navigation import (
    PageId,
    PageNavigationInterpreter,
    PageNavigationService,
)
from nte_auction.perception.hud import ScreenRead

from .bid_flow import BidFlowMixin
from .flow_support import FlowSupportMixin
from .flow_types import (
    _AutomationAbort,
    _BlockedSignal,
    _RoundAccumulator,
    _RoundRunResult,
    _StopSignal,
)
from .hand import BusinessHand
from .ledger import NewAppActionLedger
from .observer import BusinessObserver
from .ports import (
    BiddingPort,
    EnvironmentPort,
    GameStorePort,
    RuntimeClockPort,
    ValuationPort,
)
from .round_flow import RoundFlowMixin
from .session_flow import SessionFlowMixin
from .setup import NewAppSetupController
from .state import RoundStateMachine, SessionStateMachine, StateTransitionError
from .stop import StopFlag


class NewAppEngine(
    SessionFlowMixin,
    RoundFlowMixin,
    BidFlowMixin,
    FlowSupportMixin,
):
    """一次运行的新神经中枢：所有副作用经新中枢组件，顺序由显式状态机掌控。"""

    _request: RunRequest
    _config: RunConfig
    _observer: BusinessObserver
    _hand: BusinessHand
    _navigation: PageNavigationService
    _interpreter: PageNavigationInterpreter
    _setup_controller: NewAppSetupController
    _environment: EnvironmentPort
    _valuation: ValuationPort
    _bidding: BiddingPort
    _store: GameStorePort
    _ledger: NewAppActionLedger
    _clock: RuntimeClockPort
    _stop: StopFlag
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
    _current_page: PageId
    _assistant: AssistantRole
    _self_name: str | None
    _last_round_read: ScreenRead | None
    _last_round_no: int
    _last_round_buff: FieldBuff | None
    _last_observation_error: str | None
    _state_lock: threading.RLock

    def __init__(
        self,
        request: RunRequest,
        *,
        observer: BusinessObserver,
        hand: BusinessHand,
        navigation: PageNavigationService,
        interpreter: PageNavigationInterpreter,
        environment: EnvironmentPort,
        valuation: ValuationPort,
        bidding: BiddingPort,
        store: GameStorePort,
        ledger: NewAppActionLedger,
        clock: RuntimeClockPort,
        stop: StopFlag | None = None,
        setup_controller: NewAppSetupController | None = None,
    ) -> None:
        if not isinstance(request, RunRequest):
            raise ValueError("request 必须是 RunRequest")
        if not isinstance(observer, BusinessObserver):
            raise TypeError("observer 必须是 BusinessObserver")
        if not isinstance(hand, BusinessHand):
            raise TypeError("hand 必须是 BusinessHand")
        if not isinstance(navigation, PageNavigationService):
            raise TypeError("navigation 必须是 PageNavigationService")
        if not isinstance(interpreter, PageNavigationInterpreter):
            raise TypeError("interpreter 必须是 PageNavigationInterpreter")
        if not isinstance(environment, EnvironmentPort):
            raise TypeError("environment 必须是 EnvironmentPort")
        if not isinstance(valuation, ValuationPort):
            raise TypeError("valuation 必须是 ValuationPort")
        if not isinstance(bidding, BiddingPort):
            raise TypeError("bidding 必须是 BiddingPort")
        if not isinstance(store, GameStorePort):
            raise TypeError("store 必须是 GameStorePort")
        if not isinstance(ledger, NewAppActionLedger):
            raise TypeError("ledger 必须是 NewAppActionLedger")
        if not isinstance(clock, RuntimeClockPort):
            raise TypeError("clock 必须是 RuntimeClockPort")
        if stop is not None and not isinstance(stop, StopFlag):
            raise TypeError("stop 必须是 StopFlag 或 None")

        self._request = request
        self._config = request.config
        self._observer = observer
        self._hand = hand
        self._navigation = navigation
        self._interpreter = interpreter
        self._environment = environment
        self._valuation = valuation
        self._bidding = bidding
        self._store = store
        self._ledger = ledger
        self._clock = clock
        self._stop = stop if stop is not None else StopFlag()
        self._setup_controller = (
            setup_controller
            if setup_controller is not None
            else NewAppSetupController(
                navigation=navigation,
                observer=observer,
                hand=hand,
                clock=clock,
                stop=self._stop,
                run_id=request.run_id,
            )
        )
        self._session = SessionStateMachine()
        self._round_machine = None
        self._run_id = request.run_id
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
        self._current_page = PageId.AUCTION_HOME
        self._assistant = AssistantRole.UNKNOWN
        self._self_name = None
        self._last_round_read = None
        self._last_round_no = 0
        self._last_round_buff = None
        self._last_observation_error = None
        self._state_lock = threading.RLock()
        self._snapshot = self._make_snapshot()

    # ── RunSession 兼容只读接口 ────────────────────────────────────────────
    def snapshot(self) -> RunSnapshot:
        with self._state_lock:
            return self._snapshot

    def events(self) -> tuple[RunEvent, ...]:
        with self._state_lock:
            return tuple(self._events)

    def game_records(self) -> tuple[GameRecord, ...]:
        with self._state_lock:
            return tuple(self._saved_games)

    def run_record(self) -> RunRecord:
        with self._state_lock:
            record: RunRecord | None = self._run_record
        if record is None:
            raise RuntimeError("运行尚未结束，没有 RunRecord")
        return record

    def request_stop(self) -> None:
        """请求停止：只停后续自动操作，不自动 ESC；已发动作等待确认后收尾。"""
        self._stop.request()

    @property
    def eye_last_error(self) -> str | None:
        """最近一次业务观察失败原因（诊断用）。"""
        return self._observer.last_error

    # ── 主运行入口 ─────────────────────────────────────────────────────────
    def run(self) -> RunOutcome:
        if self._started:
            raise RuntimeError("同一个 NewAppEngine 只能 run() 一次")
        self._started = True
        self._started_at = self._clock.utc_now()
        self._emit(EventKind.STATE_CHANGED, "运行开始（new_app 新神经中枢）")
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

    # ── 快照/事件/状态 ─────────────────────────────────────────────────────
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
        with self._state_lock:
            self._snapshot = self._make_snapshot()

    def _emit(self, kind: EventKind, message: str) -> None:
        with self._state_lock:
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
            self._snapshot = self._make_snapshot()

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
        record: RunRecord = RunRecord(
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
        outcome: RunOutcome = RunOutcome(
            run_id=self._run_id,
            status=status,
            reason=reason,
            message=message,
            saved_games=len(self._saved_games),
        )
        with self._state_lock:
            self._run_record = record
            self._outcome = outcome
            self._snapshot = self._make_snapshot()
        return outcome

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


__all__: list[str] = ["NewAppEngine"]
