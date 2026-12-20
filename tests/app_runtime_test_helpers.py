"""P6 应用运行宿主测试支撑：可编排的假 RunSession、工厂桩、事件构造器与等待辅助。

全部为离线、确定性对象，不依赖 Qt、真实游戏或真实时钟。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from nte_auction.app.assembly import ModelAssembly
from nte_auction.app.run_worker import RunSession, WorkerUpdate
from nte_auction.domain.config import RunRequest
from nte_auction.domain.enums import (
    EventKind,
    RunEndReason,
    RunStatus,
    SessionState,
)
from nte_auction.domain.records import RunEvent, RunOutcome, RunSnapshot
from tests.automation_test_helpers import make_config


def make_request(run_id: str = "run-1") -> RunRequest:
    """构造最小的合法 RunRequest（复用 P2 测试配置构造器）。"""
    return RunRequest(run_id=run_id, config=make_config())


def make_event(
    run_id: str,
    seq: int,
    message: str,
    *,
    kind: EventKind = EventKind.STATE_CHANGED,
    session_state: SessionState = SessionState.IN_GAME,
    round_no: int = 0,
) -> RunEvent:
    """构造一条合法 RunEvent（at 用 seq 的浮点值代替单调时钟）。"""
    return RunEvent(
        run_id=run_id,
        seq=seq,
        at=float(seq),
        kind=kind,
        message=message,
        session_state=session_state,
        round_state=None,
        round_no=round_no,
    )


def wait_until(predicate: Callable[[], bool], *, timeout_seconds: float = 3.0) -> bool:
    """短间隔等待谓词成立（仅测试同步用）；返回最终是否成立。"""
    deadline: float = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def require_snapshot(update: WorkerUpdate) -> RunSnapshot:
    """取出非空快照；为空即断言失败（供测试安全访问可空字段）。"""
    snapshot: RunSnapshot | None = update.snapshot
    if snapshot is None:
        raise AssertionError("期望 WorkerUpdate.snapshot 非空")
    return snapshot


def require_outcome(update: WorkerUpdate) -> RunOutcome:
    """取出非空 outcome；为空即断言失败。"""
    outcome: RunOutcome | None = update.outcome
    if outcome is None:
        raise AssertionError("期望 WorkerUpdate.outcome 非空")
    return outcome


def require_error(update: WorkerUpdate) -> str:
    """取出非空 error；为空即断言失败。"""
    error: str | None = update.error
    if error is None:
        raise AssertionError("期望 WorkerUpdate.error 非空")
    return error


def _session_state_for_terminal(status: RunStatus) -> SessionState:
    """假会话终态对应的会话状态机状态。"""
    if status is RunStatus.COMPLETED:
        return SessionState.COMPLETED
    if status is RunStatus.STOPPED:
        return SessionState.STOPPED
    if status is RunStatus.BLOCKED:
        return SessionState.BLOCKED
    if status is RunStatus.FAILED:
        return SessionState.FAILED
    raise ValueError(f"不能以 RUNNING 作为假会话终态：{status!r}")


def _event_kind_for_terminal(status: RunStatus) -> EventKind:
    """假会话终态事件的类型（与 P2 引擎的收尾口径一致）。"""
    if status is RunStatus.STOPPED:
        return EventKind.STOP_REQUESTED
    if status is RunStatus.FAILED:
        return EventKind.ERROR
    if status is RunStatus.BLOCKED:
        return EventKind.WARNING
    if status is RunStatus.COMPLETED:
        return EventKind.STATE_CHANGED
    raise ValueError(f"不能以 RUNNING 作为假会话终态：{status!r}")


class FakeRunSession:
    """可编排的假 RunSession：线程安全地累计不可变快照/累计事件，按脚本决定 run() 行为。

    - ``script`` 为空时：发一条“运行开始”事件，返回 COMPLETED / MAX_GAMES_REACHED。
    - ``script`` 可调用 ``emit()`` 发事件、``finish()`` 产终态，也可等待事件或抛异常。
    - ``snapshot()`` / ``events()`` 在 run() 执行期间可被其他线程只读调用（内部加锁复制）。
    - ``run_started`` / ``run_finished`` / ``stop_requested`` 供测试做确定性同步。
    """

    run_id: str
    run_started: threading.Event
    run_finished: threading.Event
    stop_requested: threading.Event
    thread_id: int
    stop_call_count: int
    stop_seen_before_run: bool
    _script: Callable[[FakeRunSession], RunOutcome] | None
    _lock: threading.Lock
    _events: list[RunEvent]
    _snapshot: RunSnapshot
    _status: RunStatus
    _end_reason: RunEndReason
    _session_state: SessionState
    _round_no: int
    _saved_games: int
    _message: str
    _event_seq: int

    def __init__(
        self,
        run_id: str,
        script: Callable[[FakeRunSession], RunOutcome] | None = None,
    ) -> None:
        self.run_id = run_id
        self.run_started = threading.Event()
        self.run_finished = threading.Event()
        self.stop_requested = threading.Event()
        self.thread_id = 0
        self.stop_call_count = 0
        self.stop_seen_before_run = False
        self._script = script
        self._lock = threading.Lock()
        self._events = []
        self._status = RunStatus.RUNNING
        self._end_reason = RunEndReason.NONE
        self._session_state = SessionState.BOOT
        self._round_no = 0
        self._saved_games = 0
        self._message = "尚未开始"
        self._event_seq = 0
        self._snapshot = self._build_snapshot_locked()

    def _build_snapshot_locked(self) -> RunSnapshot:
        """按当前字段构造新的不可变快照（调用方必须持有 _lock 或处于 __init__）。"""
        return RunSnapshot(
            run_id=self.run_id,
            status=self._status,
            session_state=self._session_state,
            round_state=None,
            round_no=self._round_no,
            game_index=0,
            saved_games=self._saved_games,
            event_seq=self._event_seq,
            message=self._message,
            end_reason=self._end_reason,
            updated_at=float(self._event_seq),
        )

    def emit(
        self,
        message: str,
        *,
        kind: EventKind = EventKind.STATE_CHANGED,
        session_state: SessionState = SessionState.IN_GAME,
        round_no: int = 0,
    ) -> RunEvent:
        """追加一条带递增 seq 的事件并刷新快照；线程安全。"""
        with self._lock:
            self._event_seq += 1
            self._message = message
            self._session_state = session_state
            self._round_no = round_no
            event: RunEvent = make_event(
                self.run_id,
                self._event_seq,
                message,
                kind=kind,
                session_state=session_state,
                round_no=round_no,
            )
            self._events.append(event)
            self._snapshot = self._build_snapshot_locked()
            return event

    def finish(
        self,
        status: RunStatus,
        reason: RunEndReason,
        message: str,
        *,
        saved_games: int = 0,
    ) -> RunOutcome:
        """写入终态快照、追加一条终态事件并返回对应 RunOutcome；不得传 RUNNING。"""
        if status is RunStatus.RUNNING:
            raise ValueError("假会话 finish 不能使用 RunStatus.RUNNING")
        terminal_state: SessionState = _session_state_for_terminal(status)
        terminal_kind: EventKind = _event_kind_for_terminal(status)
        with self._lock:
            self._status = status
            self._end_reason = reason
            self._message = message
            self._session_state = terminal_state
            self._saved_games = saved_games
            self._event_seq += 1
            event: RunEvent = make_event(
                self.run_id,
                self._event_seq,
                message,
                kind=terminal_kind,
                session_state=terminal_state,
                round_no=self._round_no,
            )
            self._events.append(event)
            self._snapshot = self._build_snapshot_locked()
        return RunOutcome(
            run_id=self.run_id,
            status=status,
            reason=reason,
            message=message,
            saved_games=saved_games,
        )

    def run(self) -> RunOutcome:
        """按脚本同步执行；记录调用线程并在返回/抛异常前设置 run_finished。"""
        self.thread_id = threading.get_ident()
        self.stop_seen_before_run = self.stop_requested.is_set()
        self.run_started.set()
        script: Callable[[FakeRunSession], RunOutcome] | None = self._script
        try:
            if script is None:
                self.emit("运行开始")
                return self.finish(
                    RunStatus.COMPLETED,
                    RunEndReason.MAX_GAMES_REACHED,
                    "假会话正常完成",
                    saved_games=1,
                )
            return script(self)
        finally:
            self.run_finished.set()

    def snapshot(self) -> RunSnapshot:
        """只读返回最近一次不可变快照；可在 run() 执行期间从其他线程调用。"""
        with self._lock:
            return self._snapshot

    def events(self) -> tuple[RunEvent, ...]:
        """只读返回累计事件元组；可在 run() 执行期间从其他线程调用。"""
        with self._lock:
            return tuple(self._events)

    def request_stop(self) -> None:
        """登记停止请求（可被 UI 线程或工作线程调用）；只设置事件并计数，不杀线程。"""
        with self._lock:
            self.stop_call_count += 1
        self.stop_requested.set()


class SessionFactoryStub:
    """记录调用的假 RunSessionFactory；可配置返回前等待 gate 或抛异常，用于竞态/失败测试。"""

    requests: list[RunRequest]
    assemblies: list[ModelAssembly | None]
    call_thread_ids: list[int]
    returned: list[RunSession]
    entered: threading.Event
    gate: threading.Event | None
    error: Exception | None
    builder: Callable[[RunRequest], RunSession] | None

    def __init__(
        self,
        builder: Callable[[RunRequest], RunSession] | None = None,
    ) -> None:
        self.requests = []
        self.assemblies = []
        self.call_thread_ids = []
        self.returned = []
        self.entered = threading.Event()
        self.gate = None
        self.error = None
        self.builder = builder

    def __call__(
        self, request: RunRequest, assembly: ModelAssembly | None = None
    ) -> RunSession:
        """记录请求/线程；可选在 gate 等待（最多 5 秒防挂死）后抛错或构造会话。"""
        self.requests.append(request)
        self.assemblies.append(assembly)
        self.call_thread_ids.append(threading.get_ident())
        self.entered.set()
        gate: threading.Event | None = self.gate
        if gate is not None:
            gate.wait(5.0)
        error: Exception | None = self.error
        if error is not None:
            raise error
        builder: Callable[[RunRequest], RunSession] | None = self.builder
        session: RunSession
        if builder is None:
            session = FakeRunSession(request.run_id)
        else:
            session = builder(request)
        self.returned.append(session)
        return session


def stop_aware_script(session: FakeRunSession) -> RunOutcome:
    """等待 request_stop 后发出“安全检查点”终态事件并返回 STOPPED（不杀线程）。"""
    session.emit("运行中")
    if not session.stop_requested.wait(5.0):
        session.emit("等待停止超时", kind=EventKind.WARNING)
        return session.finish(
            RunStatus.FAILED,
            RunEndReason.INTERNAL_ERROR,
            "假会话等待停止超时",
        )
    session.emit("已到安全检查点")
    return session.finish(RunStatus.STOPPED, RunEndReason.USER_STOPPED, "已请求停止")
